"""What the stack under test sends out, counted from inside the child process.

Three things need this:

- **Fast-forward** must not jump the clock while a model call is in flight, so
  it asks :meth:`CallTracker.busy_reason`.
- **The run record** wants every outbound call on the NEKO side: where to,
  which model, how long, what status, and for model calls the prompt, the
  reply, the product's own call type and the simulated time
  (``record/neko_llm_calls.jsonl`` with a one-line-per-call index next to it).
- **Evidence** that nothing unexpected was contacted (no speech synthesis, no
  telemetry): every host name the process resolved and every address it
  connected to.

The HTTP layer is wrapped where the libraries meet the network, for both HTTPX generations
(``httpx.AsyncClient.send``, ``httpx.Client.send``,
``aiohttp.ClientSession._request``, ``requests.Session.send``); the product is
not edited. Host names come from an audit hook on ``socket.getaddrinfo`` and
``socket.connect``, which sees every library.

Standard library only at import. Library modules are imported inside
:func:`install`, which the child entry calls before any product module.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import sys
import threading
import time
from collections import Counter
from typing import Any
from urllib.parse import urlsplit

from tests.nekobox.stack import LOCAL_CALLS_PREFIX, LOCAL_FAILED_PREFIX

_real_monotonic = time.monotonic  # bound before the simulated clock replaces the name

#: Real seconds to hold fast-forward after an outbound call that was rate
#: limited or failed, so the caller's retry wait happens in real time.
HOLD_AFTER_RATE_LIMIT = 15.0
HOLD_AFTER_ERROR = 5.0
#: A call in flight for longer than this (real seconds) is a response nobody
#: closed, not work: the longest timeout in the product is the 180 s stream read.
IN_FLIGHT_STALE_AFTER = 900.0

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "[::1]"})
_CHAT_PATH_SUFFIXES = ("/chat/completions", "/responses", "/messages", "/embeddings")
_MAX_RECORDED_TEXT = 20000
#: Most bytes of one streamed reply that are kept for the record.
_MAX_STREAM_CAPTURE = 2_000_000
LLM_CALLS_FILE = "neko_llm_calls.jsonl"
LLM_CALLS_INDEX_FILE = "neko_llm_calls.index.jsonl"
_IMAGE_DATA_PREFIX = "data:image/"


def _truncate(value: Any, limit: int = _MAX_RECORDED_TEXT) -> Any:
    """Shorten long strings anywhere inside a JSON-like value; pictures become a one-line stub."""
    if isinstance(value, str):
        if value.startswith(_IMAGE_DATA_PREFIX) and len(value) > 256:
            # A picture is megabytes of base64 that nobody reads in a record.
            # Its kind, size and a digest say which picture it was.
            digest = hashlib.sha256(value.encode("ascii", errors="replace")).hexdigest()[:16]
            return f"<{value[5:value.find(';')] if ';' in value[:40] else 'image'}, {len(value)} base64 chars, sha256 {digest}>"
        return value if len(value) <= limit else value[:limit] + f"...<{len(value) - limit} more chars>"
    if isinstance(value, list):
        return [_truncate(item, limit) for item in value]
    if isinstance(value, dict):
        return {key: _truncate(item, limit) for key, item in value.items()}
    return value


def _last_recorded_seq(index_path: str) -> int:
    """The highest call number in an index file left by an earlier start of the stack; 0 if none.

    The whole file is read, once per start of the stack. Calls are written
    when they finish, so the highest number need not be on the last line, nor
    within any fixed distance of it; an index is a line of a couple of
    hundred bytes per call.
    """
    highest = 0
    try:
        with open(index_path, "rb") as handle:
            for raw in handle:
                try:
                    highest = max(highest, int(json.loads(raw)["seq"]))
                except (ValueError, KeyError, TypeError):
                    continue  # a line torn by a kill
    except OSError:
        return 0
    return highest


def _open_for_lines(path: str):
    """Open a file to append lines to it, after ending a line that a killed process left unfinished.

    Appended to as it is, the first new line would be joined to the torn one
    and neither could be read.
    """
    handle = open(path, "a+b")  # noqa: SIM115 - kept open for the life of the process
    handle.seek(0, os.SEEK_END)
    if handle.tell():
        handle.seek(-1, os.SEEK_END)
        if handle.read(1) != b"\n":
            handle.write(b"\n")
            handle.flush()
    return handle


def _current_call_type() -> str:
    """The product's own label for the model call being made in this context.

    The token tracker keeps it in a context variable that the calling code
    sets (``conversation``, ``emotion``, ``memory_fact_extraction`` ...). Read,
    never set, and only once the product has imported the module itself.
    """
    module = sys.modules.get("utils.token_tracker.call_context")
    variable = getattr(module, "_current_call_type", None)
    if variable is None:
        return "unknown"
    try:
        return str(variable.get("unknown"))
    except Exception:  # noqa: BLE001 - a label is not worth failing a request for
        return "unknown"


def _as_text(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def _message_blocks(content: Any) -> dict[str, Any]:
    """Text, thinking and tool calls in the content blocks of an Anthropic-style message."""
    reply: dict[str, Any] = {"text": ""}
    thinking: list[str] = []
    calls: list[dict[str, Any]] = []
    for block in content if isinstance(content, list) else []:
        if not isinstance(block, dict):
            continue
        kind = block.get("type")
        if kind == "text" and isinstance(block.get("text"), str):
            reply["text"] += block["text"]
        elif kind == "thinking" and isinstance(block.get("thinking"), str):
            thinking.append(block["thinking"])
        elif kind == "tool_use":
            calls.append({"name": str(block.get("name") or ""), "arguments": _as_text(block.get("input") or {})})
    if thinking:
        reply["reasoning"] = "".join(thinking)
    if calls:
        reply["tool_calls"] = calls
    return reply


def _response_items(output: Any) -> dict[str, Any]:
    """Text, reasoning summary and function calls in the output items of a Responses-style response."""
    reply: dict[str, Any] = {"text": ""}
    reasoning: list[str] = []
    calls: list[dict[str, Any]] = []
    for item in output if isinstance(output, list) else []:
        if not isinstance(item, dict):
            continue
        kind = item.get("type")
        if kind == "message":
            for part in item.get("content") or []:
                if isinstance(part, dict) and part.get("type") in ("output_text", "refusal"):
                    reply["text"] += str(part.get("text") or part.get("refusal") or "")
        elif kind == "reasoning":
            for part in item.get("summary") or []:
                if isinstance(part, dict) and isinstance(part.get("text"), str):
                    reasoning.append(part["text"])
        elif kind == "function_call":
            calls.append({"name": str(item.get("name") or ""), "arguments": _as_text(item.get("arguments") or "")})
    if reasoning:
        reply["reasoning"] = "".join(reasoning)
    if calls:
        reply["tool_calls"] = calls
    return reply


def reply_from_json(data: Any) -> dict[str, Any] | None:
    """What a non-streamed model call answered, in the record's shape.

    The recorder keeps calls in the three wire formats the product speaks, and
    each says its answer differently: chat completions in ``choices``,
    Anthropic messages in ``content`` blocks, Responses in ``output`` items.
    """
    if not isinstance(data, dict):
        return None
    reply: dict[str, Any] = {}
    choices = data.get("choices")
    if isinstance(choices, list) and choices and isinstance(choices[0], dict):
        message = choices[0].get("message")
        if isinstance(message, dict):
            content = message.get("content")
            reply["text"] = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False) if content else ""
            if message.get("reasoning_content"):
                reply["reasoning"] = message["reasoning_content"]
            if message.get("tool_calls"):
                reply["tool_calls"] = message["tool_calls"]
        reply["finish_reason"] = choices[0].get("finish_reason")
    elif data.get("type") == "message" and isinstance(data.get("content"), list):
        reply.update(_message_blocks(data["content"]))
        reply["finish_reason"] = data.get("stop_reason")
    elif isinstance(data.get("output"), list):
        reply.update(_response_items(data["output"]))
        reply["finish_reason"] = data.get("status")
    if isinstance(data.get("usage"), dict):
        reply["usage"] = data["usage"]
    if isinstance(data.get("error"), (dict, str)):
        reply["error"] = data["error"]
    return reply or None


_ANTHROPIC_EVENTS = frozenset({
    "message_start", "content_block_start", "content_block_delta", "content_block_stop", "message_delta",
    "message_stop", "ping",
})
_RESPONSE_ENDS = frozenset({"response.completed", "response.incomplete", "response.failed"})


class _StreamedReply:
    """What the events of one streamed reply add up to, in whichever of the three wire formats they came."""

    def __init__(self) -> None:
        self.text: list[str] = []
        self.reasoning: list[str] = []
        self.tool_calls: dict[int, dict[str, Any]] = {}
        self.fields: dict[str, Any] = {}
        self.understood = 0

    def _call(self, index: Any) -> dict[str, Any]:
        try:
            slot = int(index or 0)
        except (TypeError, ValueError):
            slot = 0
        return self.tool_calls.setdefault(slot, {"name": "", "arguments": ""})

    def _usage(self, usage: Any) -> None:
        # Added to, not replaced: Anthropic counts the input in its first event and the output in a later one.
        if isinstance(usage, dict):
            self.fields["usage"] = {**self.fields.get("usage", {}), **usage}

    def take(self, chunk: dict[str, Any]) -> None:
        """Add one event. It counts as understood only when an answer, or the end of one, was read from it."""
        kind = chunk.get("type")
        choices = chunk.get("choices")
        read = False
        if isinstance(chunk.get("usage"), dict):
            # How much was used is not what was answered: an event that says only that is not a reply read.
            self._usage(chunk["usage"])
        if isinstance(chunk.get("error"), (dict, str)):
            self.fields["error"] = chunk["error"]
            read = True
        elif kind == "error":
            # The Responses format says an error at the top of the event, not under a key of that name.
            self.fields["error"] = {key: chunk[key] for key in ("code", "message") if chunk.get(key)}
            read = True
        if isinstance(choices, list):
            if choices and isinstance(choices[0], dict):
                read = self._chat_completion(choices[0]) or read
        elif isinstance(kind, str) and kind.startswith("response."):
            read = self._responses(kind, chunk) or read
        elif isinstance(kind, str) and kind in _ANTHROPIC_EVENTS:
            read = self._anthropic(kind, chunk) or read
        self.understood += read

    def _chat_completion(self, choice: dict[str, Any]) -> bool:
        """Read one chat-completions choice. True when it brought part of the answer or said that it had ended."""
        read = False
        if choice.get("finish_reason"):
            self.fields["finish_reason"] = choice["finish_reason"]
            read = True
        delta = choice.get("delta")
        if not isinstance(delta, dict):
            return read
        # A piece with nothing in it (the opening event names the role and says no more) is no part of an answer.
        if isinstance(delta.get("content"), str):
            self.text.append(delta["content"])
            read = read or bool(delta["content"])
        if isinstance(delta.get("reasoning_content"), str):
            self.reasoning.append(delta["reasoning_content"])
            read = read or bool(delta["reasoning_content"])
        for call in delta.get("tool_calls") or []:
            if not isinstance(call, dict):
                continue
            slot = self._call(call.get("index"))
            function = call.get("function") if isinstance(call.get("function"), dict) else {}
            slot["name"] += str(function.get("name") or "")
            slot["arguments"] += str(function.get("arguments") or "")
            read = True
        return read

    def _anthropic(self, kind: str, chunk: dict[str, Any]) -> bool:
        """Read one Anthropic event. True when it brought part of the answer or said that it had ended."""
        if kind == "message_start":
            message = chunk.get("message")
            if isinstance(message, dict):
                self._usage(message.get("usage"))
            return False
        if kind == "content_block_start":
            block = chunk.get("content_block")
            if not isinstance(block, dict):
                return False
            if block.get("type") == "tool_use":
                slot = self._call(chunk.get("index"))
                slot["name"] = str(block.get("name") or "")
                if block.get("input"):
                    slot["arguments"] = _as_text(block["input"])
                return True
            if block.get("type") == "text" and isinstance(block.get("text"), str):
                self.text.append(block["text"])
                return bool(block["text"])
            if block.get("type") == "thinking" and isinstance(block.get("thinking"), str):
                self.reasoning.append(block["thinking"])
                return bool(block["thinking"])
            return False
        if kind == "content_block_delta":
            delta = chunk.get("delta")
            if not isinstance(delta, dict):
                return False
            if delta.get("type") == "text_delta" and isinstance(delta.get("text"), str):
                self.text.append(delta["text"])
                return bool(delta["text"])
            if delta.get("type") == "thinking_delta" and isinstance(delta.get("thinking"), str):
                self.reasoning.append(delta["thinking"])
                return bool(delta["thinking"])
            if delta.get("type") == "input_json_delta" and isinstance(delta.get("partial_json"), str):
                self._call(chunk.get("index"))["arguments"] += delta["partial_json"]
                return True
            return False
        if kind == "message_delta":
            delta = chunk.get("delta")
            if isinstance(delta, dict) and delta.get("stop_reason"):
                self.fields["finish_reason"] = delta["stop_reason"]
            return isinstance(delta, dict)
        return kind == "message_stop"

    def _responses(self, kind: str, chunk: dict[str, Any]) -> bool:
        """Read one Responses event. True when it brought part of the answer or said that it had ended."""
        delta = chunk.get("delta")
        if kind in ("response.output_text.delta", "response.refusal.delta"):
            if isinstance(delta, str):
                self.text.append(delta)
            return isinstance(delta, str) and bool(delta)
        if kind in ("response.reasoning_summary_text.delta", "response.reasoning_text.delta"):
            if isinstance(delta, str):
                self.reasoning.append(delta)
            return isinstance(delta, str) and bool(delta)
        if kind == "response.output_item.added":
            item = chunk.get("item")
            if not (isinstance(item, dict) and item.get("type") == "function_call"):
                return False
            slot = self._call(chunk.get("output_index"))
            slot["name"] = str(item.get("name") or "")
            slot["arguments"] = _as_text(item.get("arguments") or "")
            return True
        if kind == "response.function_call_arguments.delta":
            if isinstance(delta, str):
                self._call(chunk.get("output_index"))["arguments"] += delta
            return isinstance(delta, str)
        if kind in _RESPONSE_ENDS:
            response = chunk.get("response")
            if not isinstance(response, dict):
                return False
            self._usage(response.get("usage"))
            if response.get("status"):
                self.fields["finish_reason"] = response["status"]
            if isinstance(response.get("error"), (dict, str)):
                self.fields["error"] = response["error"]
            # The last event carries the whole answer. The product reads the
            # function calls from it, so they are taken from it here too; the
            # text and the reasoning only where no earlier event brought them.
            whole = _response_items(response.get("output"))
            if whole["text"] and not any(self.text):
                self.text.append(whole["text"])
            if whole.get("reasoning") and not any(self.reasoning):
                self.reasoning.append(whole["reasoning"])
            if whole.get("tool_calls"):
                self.tool_calls = dict(enumerate(whole["tool_calls"]))
            return True
        # Any other event of this format (created, in progress, a kind of content not known here).
        return False

    def reply(self) -> dict[str, Any]:
        reply = dict(self.fields)
        reply["text"] = "".join(self.text)
        if self.reasoning:
            reply["reasoning"] = "".join(self.reasoning)
        if self.tool_calls:
            reply["tool_calls"] = [self.tool_calls[index] for index in sorted(self.tool_calls)]
        return reply


def _raw_preview(raw: bytes) -> str:
    """The beginning of a body that could not be read as a reply, for the record.

    Cut with the mark every other cut in the record carries. Whoever reads
    the record out goes by that mark to take away what stands right before
    a cut and may be most of a key.
    """
    return _truncate(raw.decode("utf-8", errors="replace"), 2000)


def reply_from_stream(raw: bytes, *, truncated: bool = False) -> dict[str, Any] | None:
    """What a streamed model call answered, put together from its server-sent events.

    Chat completions, Anthropic messages and Responses each stream in events
    of their own shape; all three are read (see ``reply_from_json``).
    """
    if not raw:
        return None
    built = _StreamedReply()
    events = 0
    for line in raw.decode("utf-8", errors="replace").splitlines():
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if not data or data == "[DONE]":
            continue
        try:
            chunk = json.loads(data)
        except ValueError:
            continue
        if not isinstance(chunk, dict):
            continue
        events += 1
        built.take(chunk)
    if not events:
        # Not server-sent events after all (an error page, a plain JSON body).
        try:
            return reply_from_json(json.loads(raw))
        except ValueError:
            return {"raw": _raw_preview(raw)}
    reply = built.reply()
    if not built.understood:
        # Events, and not one in a format known here. What came is kept as it
        # came: an answer that could not be read must not be on record as an
        # answer that said nothing.
        reply["undecoded"] = True
        reply["raw"] = _raw_preview(raw)
    if truncated:
        reply["capture_truncated"] = True
    return reply


class _StreamCapture:
    """Keeps a copy of the bytes a caller reads from a streamed response, up to a limit."""

    __slots__ = ("chunks", "size", "truncated")

    def __init__(self) -> None:
        self.chunks: list[bytes] = []
        self.size = 0
        self.truncated = False

    def add(self, chunk: bytes) -> None:
        if self.size >= _MAX_STREAM_CAPTURE:
            self.truncated = True
            return
        self.chunks.append(chunk)
        self.size += len(chunk)

    def reply(self) -> dict[str, Any] | None:
        raw = b"".join(self.chunks)
        try:
            return reply_from_stream(raw, truncated=self.truncated)
        except Exception as exc:  # noqa: BLE001 - asked for as the product's own call is closed, which must end as it would
            return {"undecoded": True, "raw": _raw_preview(raw), "read_error": f"{type(exc).__name__}: {exc}"[:200]}


class _Ending:
    """Ends the tracking of a streamed call once, and not before the last piece of its body was handed over.

    HTTPX closes a response when its raw stream runs out, and only then hands
    over what its decoder and its chunker still hold. A reply put on record
    at that close lacks that last piece: all of it, when the caller reads in
    chunks larger than the body. So a close that comes while a reader is
    fetching its next piece is acted on when that reader is through. A close
    that comes at any other time (a caller that stopped reading and closed)
    is acted on at once.
    """

    __slots__ = ("_end", "reading", "_wanted", "_done")

    def __init__(self, end) -> None:
        self._end = end
        self.reading = False
        self._wanted = False
        self._done = False

    def closed(self) -> None:
        if self.reading:
            self._wanted = True
        else:
            self._finish()

    def reader_through(self) -> None:
        if self._wanted:
            self._finish()

    def _finish(self) -> None:
        if not self._done:
            self._done = True
            self._end()


class CallTracker:
    """Counts outbound calls in flight and keeps a log of finished ones."""

    def __init__(
        self,
        *,
        own_ports: set[int],
        record_dir: str | None,
        record_prompts: bool,
        boot: int = 1,
        seq_base: int = 0,
    ) -> None:
        self._own_ports = set(own_ports)
        self._lock = threading.Lock()
        #: Which start of the stack this is within its run; 1 for the first.
        self.boot = boot
        self._seq = seq_base
        self._inflight: dict[int, dict[str, Any]] = {}
        self._hold_until = 0.0
        self.calls: list[dict[str, Any]] = []
        self.totals: Counter[str] = Counter()
        self._record_prompts = record_prompts
        self._prompt_file = None
        self._index_file = None
        #: Called (from any thread) whenever a call finishes; the child entry
        #: points it at the loop so a waiting fast-forward looks again at once.
        self.on_change = None
        if record_dir and record_prompts:
            os.makedirs(record_dir, exist_ok=True)
            calls_path = os.path.join(record_dir, LLM_CALLS_FILE)
            index_path = os.path.join(record_dir, LLM_CALLS_INDEX_FILE)
            # A stack started again within the same run numbers its calls on
            # from the last one on file, so a number names one call of the run.
            self._seq = max(self._seq, _last_recorded_seq(index_path))
            # Binary append: the index stores byte offsets into the calls file.
            self._prompt_file = _open_for_lines(calls_path)
            self._index_file = _open_for_lines(index_path)

    # ------------------------------------------------------------ classification

    def _describe(self, method: str, url: str) -> dict[str, Any]:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        port = parts.port or (443 if parts.scheme in ("https", "wss") else 80)
        loopback = host in _LOOPBACK_HOSTS
        return {
            "method": method.upper(),
            "scheme": parts.scheme,
            "host": host,
            "port": port,
            "path": parts.path,
            "loopback": loopback,
            # Calls between the two servers of this stack are work in flight;
            # other loopback targets (a user_plugin service nobody runs, the
            # dead port the social base is pointed at) are not.
            "counts_as_busy": (not loopback) or port in self._own_ports,
        }

    # --------------------------------------------------------------- begin/end

    def begin(self, method: str, url: str, body: bytes | None = None) -> int:
        info = self._describe(method, url)
        info["started_real"] = _real_monotonic()
        info["started_sim"] = time.time()
        if body and not info["loopback"] and info["path"].endswith(_CHAT_PATH_SUFFIXES):
            try:
                payload = json.loads(body)
            except (ValueError, UnicodeDecodeError):
                payload = None
            if isinstance(payload, dict):
                info["model"] = payload.get("model")
                info["stream"] = bool(payload.get("stream"))
                info["call_type"] = _current_call_type()
                if self._prompt_file is not None:
                    info["_payload"] = payload
        with self._lock:
            self._seq += 1
            token = self._seq
            self._inflight[token] = info
        return token

    def end(
        self,
        token: int,
        *,
        status: int | None = None,
        error: str | None = None,
        usage: Any = None,
        reply: dict[str, Any] | None = None,
    ) -> None:
        now_real = _real_monotonic()
        with self._lock:
            info = self._inflight.pop(token, None)
            if info is None:
                return
            failed = error is not None or (status is not None and status >= 500)
            limited = status == 429
            if not info["loopback"]:
                if limited:
                    self._hold_until = max(self._hold_until, now_real + HOLD_AFTER_RATE_LIMIT)
                elif failed:
                    self._hold_until = max(self._hold_until, now_real + HOLD_AFTER_ERROR)
            payload = info.pop("_payload", None)
            if usage is None and isinstance(reply, dict) and isinstance(reply.get("usage"), dict):
                usage = reply["usage"]
            record = {
                "seq": token,
                "boot": self.boot,
                "call_type": info.get("call_type"),
                "sim_time": info["started_sim"],
                "method": info["method"],
                "host": info["host"],
                "port": info["port"],
                "path": info["path"],
                "loopback": info["loopback"],
                "model": info.get("model"),
                "stream": info.get("stream"),
                "status": status,
                "error": error,
                "duration_ms": int((now_real - info["started_real"]) * 1000),
            }
            if isinstance(usage, dict):
                record["usage"] = usage
            key = "loopback" if info["loopback"] else "external"
            self.totals[f"{key}_calls"] += 1
            if limited:
                self.totals["rate_limited"] += 1
            if failed:
                self.totals[f"{key}_failed"] += 1
            if info["loopback"]:
                # Calls to this machine are not recorded one by one (there are tens of thousands a
                # day to services the sandbox does not start). Counted per port, they still say which.
                self.totals[f"{LOCAL_CALLS_PREFIX}{info['port']}"] += 1
                if failed:
                    self.totals[f"{LOCAL_FAILED_PREFIX}{info['port']}"] += 1
            if not info["loopback"]:
                self.calls.append(record)
            prompt_file = self._prompt_file if payload is not None else None
            if prompt_file is not None:
                self._write_llm_call(prompt_file, token, info, payload, record, reply)
        notify = self.on_change
        if notify is not None:
            notify()

    def _write_llm_call(
        self, prompt_file: Any, token: int, info: dict[str, Any], payload: dict[str, Any],
        record: dict[str, Any], reply: dict[str, Any] | None,
    ) -> None:
        """One model call: the whole of it to the calls file, one short line to the index. Lock held."""
        sim_iso = dt.datetime.fromtimestamp(info["started_sim"]).isoformat(timespec="seconds")
        request = _truncate(payload)
        response = _truncate(reply) if reply is not None else None
        body = json.dumps(
            {
                "seq": token,
                "boot": self.boot,
                "sim_time": sim_iso,
                "sim_epoch": round(info["started_sim"], 3),
                "call_type": info.get("call_type") or "unknown",
                "host": info["host"],
                "path": info["path"],
                "model": info.get("model"),
                "stream": info.get("stream"),
                "status": record["status"],
                "error": record["error"],
                "duration_ms": record["duration_ms"],
                "request": request,
                "response": response,
            },
            ensure_ascii=False,
        ).encode("utf-8") + b"\n"
        offset = prompt_file.tell()
        prompt_file.write(body)
        prompt_file.flush()
        index_file = self._index_file
        if index_file is None:
            return
        reply_text = response.get("text") if isinstance(response, dict) else None
        index_file.write(
            json.dumps(
                {
                    "seq": token,
                    "boot": self.boot,
                    "sim_time": sim_iso,
                    "call_type": info.get("call_type") or "unknown",
                    "model": info.get("model"),
                    "status": record["status"],
                    # Failed in transport, or answered 200 with the provider's own error inside the reply.
                    "error": bool(record["error"]) or bool(isinstance(response, dict) and response.get("error")),
                    "duration_ms": record["duration_ms"],
                    "request_chars": len(json.dumps(request, ensure_ascii=False)),
                    "reply_chars": len(reply_text) if isinstance(reply_text, str) else 0,
                    "offset": offset,
                    "length": len(body),
                },
                ensure_ascii=False,
            ).encode("utf-8") + b"\n"
        )
        index_file.flush()

    # -------------------------------------------------------------------- busy

    def busy_reason(self) -> str:
        now = _real_monotonic()
        with self._lock:
            for info in self._inflight.values():
                if info["counts_as_busy"] and now - info["started_real"] < IN_FLIGHT_STALE_AFTER:
                    return "http"
            if now < self._hold_until:
                return "hold"
        return ""

    def inflight(self) -> list[dict[str, Any]]:
        now = _real_monotonic()
        with self._lock:
            return [
                {
                    "host": info["host"],
                    "port": info["port"],
                    "path": info["path"],
                    "age_real": round(now - info["started_real"], 3),
                    "counts_as_busy": info["counts_as_busy"],
                }
                for info in self._inflight.values()
            ]

    def calls_since(self, index: int) -> dict[str, Any]:
        with self._lock:
            entries = self.calls[index:]
            return {"next": index + len(entries), "calls": entries, "totals": dict(self.totals)}


class NetAudit:
    """Every host name resolved and every address connected to, with counts."""

    def __init__(self) -> None:
        self.resolved: Counter[str] = Counter()
        self.connected: Counter[str] = Counter()
        self._lock = threading.Lock()

    def hook(self, event: str, args: tuple) -> None:
        if event == "socket.getaddrinfo":
            try:
                host, port = args[0], args[1]
                key = f"{host}:{port}"
            except Exception:  # noqa: BLE001 - an audit hook must never break the call it observes
                return
            with self._lock:
                self.resolved[key] += 1
        elif event == "socket.connect":
            try:
                address = args[1]
                key = f"{address[0]}:{address[1]}" if isinstance(address, tuple) else str(address)
            except Exception:  # noqa: BLE001 - same
                return
            with self._lock:
                self.connected[key] += 1

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {"resolved": dict(self.resolved), "connected": dict(self.connected)}


def _patch_httpx(tracker: CallTracker) -> None:
    import httpx2

    _patch_httpx_module(tracker, httpx2)
    # Some third-party clients still import the original HTTPX.
    try:
        import httpx
    except ModuleNotFoundError as exc:
        if exc.name != "httpx":
            raise
        return
    if httpx is not httpx2:
        _patch_httpx_module(tracker, httpx)


def _patch_httpx_module(tracker: CallTracker, httpx: Any) -> None:
    original_async_send = httpx.AsyncClient.send
    original_sync_send = httpx.Client.send

    def _body_of(request) -> bytes | None:
        try:
            return request.content
        except Exception:  # noqa: BLE001 - a streaming request body has no content yet
            return None

    def _reply_of(response) -> dict[str, Any] | None:
        try:
            if "json" in response.headers.get("content-type", ""):
                return reply_from_json(response.json())
        except Exception:  # noqa: BLE001 - the body is the caller's to read; never fail on it here
            return None
        return None

    def _is_model_call(request) -> bool:
        return str(request.url.path).endswith(_CHAT_PATH_SUFFIXES)

    async def async_send(self, request, *args, stream=False, **kwargs):
        token = tracker.begin(request.method, str(request.url), _body_of(request))
        try:
            response = await original_async_send(self, request, *args, stream=stream, **kwargs)
        except BaseException as exc:
            tracker.end(token, error=f"{type(exc).__name__}: {exc}"[:300])
            raise
        if not stream or response.is_closed:
            tracker.end(token, status=response.status_code, reply=_reply_of(response))
            return response
        # A streamed response is in flight until its body is closed.
        original_aclose = response.aclose
        capture = _StreamCapture() if _is_model_call(request) else None
        broke_off: list[str] = []
        ending = _Ending(
            lambda: tracker.end(
                token,
                status=response.status_code,
                error=broke_off[0] if broke_off else None,
                reply=capture.reply() if capture is not None else None,
            )
        )
        if capture is not None:
            # Every way of reading the body goes through aiter_bytes(); the
            # caller gets the same chunks, the record gets a copy.
            original_aiter_bytes = response.aiter_bytes

            async def aiter_bytes(chunk_size=None):
                pieces = original_aiter_bytes(chunk_size).__aiter__()
                try:
                    while True:
                        ending.reading = True
                        try:
                            chunk = await pieces.__anext__()
                        except StopAsyncIteration:
                            break
                        finally:
                            ending.reading = False
                        capture.add(chunk)
                        yield chunk
                except Exception as exc:
                    # The body broke off under the caller (a read that timed out, a connection that was
                    # reset). The caller gets the exception as it would; the record keeps it, or what
                    # came before the break would be on record as a whole answer to a call that went well.
                    broke_off.append(f"{type(exc).__name__}: {exc}"[:300])
                    raise
                finally:
                    ending.reader_through()

            response.aiter_bytes = aiter_bytes

        async def aclose():
            try:
                await original_aclose()
            finally:
                ending.closed()

        response.aclose = aclose
        return response

    def sync_send(self, request, *args, stream=False, **kwargs):
        token = tracker.begin(request.method, str(request.url), _body_of(request))
        try:
            response = original_sync_send(self, request, *args, stream=stream, **kwargs)
        except BaseException as exc:
            tracker.end(token, error=f"{type(exc).__name__}: {exc}"[:300])
            raise
        if not stream or response.is_closed:
            tracker.end(token, status=response.status_code, reply=_reply_of(response))
            return response
        original_close = response.close
        capture = _StreamCapture() if _is_model_call(request) else None
        broke_off: list[str] = []
        ending = _Ending(
            lambda: tracker.end(
                token,
                status=response.status_code,
                error=broke_off[0] if broke_off else None,
                reply=capture.reply() if capture is not None else None,
            )
        )
        if capture is not None:
            original_iter_bytes = response.iter_bytes

            def iter_bytes(chunk_size=None):
                pieces = iter(original_iter_bytes(chunk_size))
                try:
                    while True:
                        ending.reading = True
                        try:
                            chunk = next(pieces)
                        except StopIteration:
                            break
                        finally:
                            ending.reading = False
                        capture.add(chunk)
                        yield chunk
                except Exception as exc:
                    # As in the asynchronous case: kept for the record, and raised to the caller.
                    broke_off.append(f"{type(exc).__name__}: {exc}"[:300])
                    raise
                finally:
                    ending.reader_through()

            response.iter_bytes = iter_bytes

        def close():
            try:
                original_close()
            finally:
                ending.closed()

        response.close = close
        return response

    httpx.AsyncClient.send = async_send
    httpx.Client.send = sync_send


def _patch_aiohttp(tracker: CallTracker) -> None:
    try:
        import aiohttp
    except ImportError:
        return
    original_request = aiohttp.ClientSession._request

    async def _request(self, method, str_or_url, **kwargs):
        token = tracker.begin(str(method), str(str_or_url))
        try:
            response = await original_request(self, method, str_or_url, **kwargs)
        except BaseException as exc:
            tracker.end(token, error=f"{type(exc).__name__}: {exc}"[:300])
            raise
        # Headers are in; the body (or the upgraded websocket) is the caller's.
        tracker.end(token, status=response.status)
        return response

    aiohttp.ClientSession._request = _request


def _patch_requests(tracker: CallTracker) -> None:
    try:
        import requests
    except ImportError:
        return
    original_send = requests.Session.send

    def send(self, request, **kwargs):
        body = request.body if isinstance(request.body, (bytes, bytearray)) else None
        token = tracker.begin(request.method or "GET", request.url or "", bytes(body) if body else None)
        try:
            response = original_send(self, request, **kwargs)
        except BaseException as exc:
            tracker.end(token, error=f"{type(exc).__name__}: {exc}"[:300])
            raise
        tracker.end(token, status=response.status_code)
        return response

    requests.Session.send = send


def install(
    *, own_ports: set[int], record_dir: str | None, record_prompts: bool, boot: int = 1, seq_base: int = 0
) -> tuple[CallTracker, NetAudit]:
    """Wrap the HTTP libraries and arm the network audit hook. Call once."""
    tracker = CallTracker(
        own_ports=own_ports, record_dir=record_dir, record_prompts=record_prompts, boot=boot, seq_base=seq_base
    )
    audit = NetAudit()
    sys.addaudithook(audit.hook)
    _patch_httpx(tracker)
    _patch_aiohttp(tracker)
    _patch_requests(tracker)
    return tracker, audit


__all__ = [
    "CallTracker",
    "LLM_CALLS_FILE",
    "LLM_CALLS_INDEX_FILE",
    "NetAudit",
    "install",
    "reply_from_json",
    "reply_from_stream",
]
