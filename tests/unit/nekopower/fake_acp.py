"""A stand-in for any agent that speaks ACP v1, for the tests of the generic driver (``nekopower/acp/``).

Run as ``python fake_acp.py``. It speaks ACP on its standard input and output
with the standard library only, and is switched by its environment to take
the shapes the agents of the catalog take (design ``02``, section 12):

* ``FAKE_ACP_HOME`` (required): where it keeps what it was asked
  (``fake-record.jsonl``) and the sessions it has (``fake-sessions``),
  so that another process can take them up.
* ``FAKE_ACP_VERSION``: the protocol version it answers with (default 1).
* ``FAKE_ACP_SESSIONS``: the session capabilities it declares, of
  ``resume``, ``load``, ``close``, ``list`` (default ``resume,close``).
* ``FAKE_ACP_MCP``: ``http``, ``stdio`` or ``both`` (default ``http``): the
  MCP transports it declares. It always takes stdio, as ACP has every
  agent do; ``http`` is declared or not.
* ``FAKE_ACP_IMAGES=1``: it takes pictures in a prompt.
* ``FAKE_ACP_OPTIONS``: the ids of its permission options, as
  ``allow_once=<id>,allow_always=<id>,reject_once=<id>,reject_always=<id>``;
  a kind left out is not offered (default: all four, with ids of its own).
* ``FAKE_ACP_BUSY``: ``reject`` (a prompt while one is under way is refused,
  the default) or ``queue``.
* ``FAKE_ACP_MODES``: the modes it has, the one it starts in first.
* ``FAKE_ACP_REFUSED_ENDS=1``: it ends its turn as ``cancelled`` once a call is refused.
* ``FAKE_ACP_AUTH=required``: every ``session/new`` fails as not signed in.
* ``FAKE_ACP_ACCOUNT``: a directory it keeps a sign-in in: ``who.json`` is
  what it answers when asked who is signed in (nobody, without that file),
  ``quota.json`` what is left. Without the variable it knows neither question.
  With ``late`` there, it answers that it does not know who is signed in, and tells it a moment later.
* ``FAKE_ACP_MODEL_URL``, ``FAKE_ACP_MODEL_TOKEN``, ``FAKE_ACP_MODEL_INTERFACE`` (``chat`` or ``messages``): the model
  it asks for ``!ask``, and in what.
* ``FAKE_ACP_STEPS``: the steps (a JSON list, as below) of a prompt that has none.
* ``FAKE_ACP_TURNS=<file>``: a JSON list of such lists, one for each prompt that has none, taken from
  the file as they are used; a test may write it anew as it goes. With none left, ``FAKE_ACP_STEPS``.
* ``FAKE_ACP_ECHO_SECONDS``: how long a prompt without steps takes.
* ``FAKE_ACP_FAIL_FIRST=1``: the first prompt without steps it is sent
  (in its home, whatever process) says a word, then fails.
* ``FAKE_ACP_IGNORE_CANCEL=1``: it does not stop a turn when told to.
* ``FAKE_ACP_CANCEL_ERROR=1``: a turn it is told to stop ends in an error, not ``cancelled``.
* ``FAKE_ACP_BEGINS_WITH=<file>``: a turn begins once that file is there (a minute at most); one
  stopped before that is answered ``cancelled`` like any other.
* ``FAKE_ACP_REFUSES=<words>``: the first prompt with these words is answered with an error, without a
  word of it; with ``FAKE_ACP_REFUSES_ONCE_IN=<file>`` once that file is there (a minute at most), and
  with ``FAKE_ACP_REFUSES_SAYING=<text>`` it says that as a reply first, as Codex and Claude Code do.
* ``FAKE_ACP_EXIT_SECONDS``: how long it takes to exit once its input ends.
* ``FAKE_ACP_CLOSE_FAILS=1``: ``session/close`` fails, and the session stays.
* ``FAKE_ACP_CLOSE_SECONDS``: how long ``session/close`` takes to answer; the session stays till then.

What a prompt does is scripted by the prompt itself. Each line that starts
with ``!`` is a step, carried out in order::

    !say <text>              a reply, with a message id of its own
    !say-in <id> <text>      a piece of the reply with that id
    !say-bare <text>         a piece of a reply, with no message id
    !think <text>            a thought
    !call <json>             a tool call: ``{"kind", "title", "name",
                             "locations": [paths], "rawInput", "ask": bool,
                             "rawOutput", "diff": [path, old, new],
                             "progress": [texts], "end_bare": bool, "after_end": text,
                             "asked": {what the request says of it besides}}``;
                             announced, asked about where ``ask`` (default true), then
                             carried out; ``after_end`` is shown in an update after its end
    !host <tool> <json>      a call of a tool of the MCP server named "host"
    !host-async <tool> <json>  the same, not waited for (as by an agent whose turn is stopped meanwhile)
    !update <json>           an update as it is given
    !plan <json entries>     a plan
    !mode <id>               it changed its mode by itself
    !usage <used> <size>     how full its context is
    !offline <times>         it cannot reach its service and tries again that often, saying so each time as Codex does
    !offline-between <times>  the same as OpenCode does: which try comes next, gone again as it makes that one
    !gives-up                it says so of an error it does not try again after
    !sleep <seconds>         wait; a cancel ends it
    !until <file>            wait until that file is there (a minute at most); a cancel ends it
    !stop                    it ends the turn as ``cancelled``, though nobody told it to
    !fail <message>          the prompt fails with that message
    !write <name> <text>     it writes a file in the directory its session works in, asking first (a call of kind ``edit``)
    !error <json>            it fails with that error: ``{"code", "message", "data"}``
    !quota <json>            it tells what is left of its account's quota, unasked
    !ask <json>              it asks its model, ``{"times": 1, "words": "hello"}`` at once, and says what that wrote; refused,
                             it says so and ends its turn, as OpenCode and Claude Code do
    !ask-later <seconds>     something it left running asks its model that much later, whatever becomes of the turn
    !crash                   the process exits at once

A prompt without steps is answered with ``echo: <the prompt>``.
"""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

HOME = Path(os.environ["FAKE_ACP_HOME"])
RECORD = HOME / "fake-record.jsonl"
# A file for each: several of these may be up at once, and each writes only what it has itself.
KNOWN = HOME / "fake-sessions"

_write_lock = threading.Lock()
_record_lock = threading.Lock()
_pending: dict[int, tuple[threading.Event, dict[str, Any]]] = {}
_next_request = [1000]
_sessions: dict[str, dict[str, Any]] = {}

_DEFAULT_OPTIONS = "allow_once=fake-yes,allow_always=fake-forever,reject_once=fake-no,reject_always=fake-never"


@contextlib.contextmanager
def _alone() -> Iterator[None]:
    """Hold the record against the other processes that note in it: on Windows two that append at once write over each other.

    The system lets go of it for one that is killed meanwhile.
    """
    with RECORD.with_suffix(".lock").open("a+b") as handle:
        if os.name == "nt":
            import msvcrt

            while True:
                handle.seek(0)
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    time.sleep(0.002)
        else:
            import fcntl

            fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def record(kind: str, **fields: Any) -> None:
    with _record_lock, _alone():
        with RECORD.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"kind": kind, "pid": os.getpid(), **fields}, ensure_ascii=False) + "\n")


def send(message: dict[str, Any]) -> None:
    with _write_lock:
        sys.stdout.buffer.write(json.dumps(message, ensure_ascii=False).encode("utf-8") + b"\n")
        sys.stdout.buffer.flush()


def ask_client(method: str, params: dict[str, Any]) -> dict[str, Any]:
    with _write_lock:
        _next_request[0] += 1
        request_id = _next_request[0]
    done = threading.Event()
    box: dict[str, Any] = {}
    _pending[request_id] = (done, box)
    send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
    done.wait()
    return box


def update(session_id: str, body: dict[str, Any]) -> None:
    send({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": session_id, "update": body}})


def known_sessions() -> dict[str, Any]:
    known: dict[str, Any] = {}
    for file in sorted(KNOWN.glob("*.json")):
        try:
            known[file.stem] = json.loads(file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
    return known


def remember(session_id: str, cwd: str, said: list[str] | None = None) -> None:
    entry = known_sessions().get(session_id) or {"said": []}
    entry["cwd"] = cwd
    if said:
        entry["said"] = [*entry.get("said", []), *said]
    KNOWN.mkdir(exist_ok=True)
    (KNOWN / f"{session_id}.json").write_text(json.dumps(entry), encoding="utf-8")


def options() -> list[dict[str, Any]]:
    offered = []
    for pair in (os.environ.get("FAKE_ACP_OPTIONS") or _DEFAULT_OPTIONS).split(","):
        kind, _, option_id = pair.partition("=")
        if kind and option_id:
            offered.append({"optionId": option_id, "name": kind, "kind": kind})
    return offered


def session_capabilities() -> set[str]:
    return {item for item in (os.environ.get("FAKE_ACP_SESSIONS") or "resume,close").split(",") if item}


def modes() -> list[str]:
    return [item for item in (os.environ.get("FAKE_ACP_MODES") or "").split(",") if item]


class RpcError(Exception):
    def __init__(self, code: int, message: str, data: Any = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data


class Service:
    """One MCP server a session was handed: over HTTP, or a process it starts."""

    def __init__(self, declared: dict[str, Any]) -> None:
        self.name = declared["name"]
        self.transport = declared.get("type") or "stdio"
        self.tools: list[str] = []
        self._id = 0
        self._lock = threading.Lock()
        if self.transport == "http":
            self.url = declared["url"]
            self.headers = {item["name"]: item["value"] for item in declared.get("headers") or []}
        else:
            env = {**os.environ, **{item["name"]: item["value"] for item in declared.get("env") or []}}
            self.process = subprocess.Popen(
                [declared["command"], *(declared.get("args") or [])],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env,
            )

    def rpc(self, method: str, params: dict[str, Any] | None = None, timeout: float = 60.0) -> dict[str, Any]:
        with self._lock:
            self._id += 1
            body: dict[str, Any] = {"jsonrpc": "2.0", "id": self._id, "method": method}
            if params is not None:
                body["params"] = params
            if self.transport == "http":
                request = urllib.request.Request(
                    self.url, data=json.dumps(body).encode("utf-8"),
                    headers={"Content-Type": "application/json", **self.headers}, method="POST",
                )
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                try:
                    with opener.open(request, timeout=timeout) as answer:
                        return json.loads(answer.read().decode("utf-8"))
                except urllib.error.HTTPError as exc:
                    raise RuntimeError(f"HTTP {exc.code}") from exc
            assert self.process.stdin is not None and self.process.stdout is not None
            self.process.stdin.write(json.dumps(body).encode("utf-8") + b"\n")
            self.process.stdin.flush()
            line = self.process.stdout.readline()
            if not line:
                raise RuntimeError("the server's process ended")
            return json.loads(line.decode("utf-8"))

    def connect(self) -> None:
        answer = self.rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "fake-acp"}})
        if "tools" in answer["result"]["capabilities"]:
            self.tools = [tool["name"] for tool in self.rpc("tools/list")["result"]["tools"]]

    def close(self) -> None:
        if self.transport != "http":
            try:
                self.process.stdin.close()  # type: ignore[union-attr]
                self.process.wait(timeout=10)
            except Exception:  # noqa: BLE001 - a test fake
                self.process.kill()


def connect_services(declared: list[dict[str, Any]]) -> dict[str, Service]:
    services = {}
    http = (os.environ.get("FAKE_ACP_MCP") or "http") in ("http", "both")
    for item in declared:
        if item.get("type") == "http" and not http:
            raise RpcError(-32602, f"Invalid params: http MCP servers are not supported: {item.get('name')}")
        service = Service(item)
        try:
            service.connect()
        except Exception as exc:  # noqa: BLE001 - reported as a failed request
            raise RpcError(-32603, f"mcp server {service.name} could not be connected: {exc}") from exc
        services[service.name] = service
    return services


def asked(session_id: str, call: dict[str, Any]) -> str:
    """Ask the client about a call; returns the kind of the option chosen, or ``cancelled``."""
    offered = options()
    answer = ask_client("session/request_permission", {"sessionId": session_id, "toolCall": call, "options": offered})
    decided = (answer.get("result") or {}).get("outcome") or {}
    if decided.get("outcome") == "selected":
        chosen = next((option for option in offered if option["optionId"] == decided.get("optionId")), None)
        return chosen["kind"] if chosen else f"unknown:{decided.get('optionId')}"
    return "cancelled"


def next_turn() -> list[str]:
    """The steps of the next turn a test scripted (``FAKE_ACP_TURNS``); none where it scripted no more."""
    if not os.environ.get("FAKE_ACP_TURNS"):
        return []
    with _record_lock, _alone():
        script = Path(os.environ["FAKE_ACP_TURNS"])
        turns = json.loads(script.read_text(encoding="utf-8")) if script.exists() else []
        if turns:
            script.write_text(json.dumps(turns[1:]), encoding="utf-8")
    return turns[0] if turns else []


def steps_of(text: str) -> list[str]:
    steps = [line[1:].strip() for line in text.splitlines() if line.startswith("!")]
    return steps or next_turn() or json.loads(os.environ.get("FAKE_ACP_STEPS") or "[]")


def ask_model(session_id: str, words: str) -> tuple[int, str]:
    """Ask the model it is pointed at, streamed; returns the status and what was written."""
    messages = os.environ.get("FAKE_ACP_MODEL_INTERFACE") == "messages"
    body = {"model": "whatever it calls it", "stream": True, "max_tokens": 1000, "messages": [{"role": "user", "content": words}]}
    token = os.environ["FAKE_ACP_MODEL_TOKEN"]
    request = urllib.request.Request(
        os.environ["FAKE_ACP_MODEL_URL"] + ("/messages" if messages else "/chat/completions"), data=json.dumps(body).encode(),
        headers={"content-type": "application/json", **(
            {"x-api-key": token, "anthropic-version": "2023-06-01", "anthropic-beta": "a-feature"} if messages
            else {"authorization": f"Bearer {token}"}
        )},
    )
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=60) as answer:
            status, raw = answer.status, answer.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        status, raw = exc.code, exc.read().decode("utf-8")
    except OSError as exc:
        status, raw = 0, str(exc)
    written = raw
    if status == 200:
        events = [json.loads(line[5:]) for line in raw.splitlines() if line.startswith("data:") and "[DONE]" not in line]
        written = "".join(
            str((event.get("delta") or {}).get("text") or "") if messages
            else "".join(str((choice.get("delta") or {}).get("content") or "") for choice in event.get("choices") or [])
            for event in events
        )
    record("model-answer", session=session_id, words=words, status=status, written=written)
    return status, written


def run_prompt(session_id: str, session: dict[str, Any], text: str, steps: list[str]) -> dict[str, Any]:
    cancel: threading.Event = session["cancel"]
    cancel.clear()
    refuses, refused = os.environ.get("FAKE_ACP_REFUSES"), HOME / "fake-refused"
    if refuses and refuses in text and not refused.exists():
        refused.touch()
        once_in, deadline = os.environ.get("FAKE_ACP_REFUSES_ONCE_IN"), time.monotonic() + 60
        while once_in and not Path(once_in).exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        saying = os.environ.get("FAKE_ACP_REFUSES_SAYING")
        if saying:
            update(session_id, {"sessionUpdate": "agent_message_chunk", "messageId": uuid.uuid4().hex, "content": {"type": "text", "text": saying}})
        raise RpcError(-32603, "Internal error: the service is busy")
    begins_with = os.environ.get("FAKE_ACP_BEGINS_WITH")
    deadline = time.monotonic() + 60
    while begins_with and not Path(begins_with).exists() and time.monotonic() < deadline:
        if cancel.wait(0.02):
            return {"stopReason": "cancelled"}
    said: list[str] = []
    # It ended the turn by itself: what it said till then is kept as of any other.
    stopped = False
    failed_first = HOME / "fake-failed-first"
    if not steps and os.environ.get("FAKE_ACP_FAIL_FIRST") == "1" and not failed_first.exists():
        failed_first.touch()
        update(session_id, {"sessionUpdate": "agent_message_chunk", "messageId": uuid.uuid4().hex, "content": {"type": "text", "text": "looking"}})
        raise RpcError(-32603, "Internal error: the disk is full")
    if not steps:
        # ``FAKE_ACP_ECHO_SECONDS``: a turn without steps takes that long (a cancel ends it).
        cancel.wait(float(os.environ.get("FAKE_ACP_ECHO_SECONDS") or 0))
        reply = f"echo: {text}"
        said.append(reply)
        update(session_id, {"sessionUpdate": "agent_message_chunk", "messageId": uuid.uuid4().hex, "content": {"type": "text", "text": reply}})
    for number, step in enumerate(steps):
        if cancel.is_set() or session["closed"]:
            break
        verb, _, rest = step.partition(" ")
        rest = rest.strip()
        if verb == "say":
            said.append(rest)
            update(session_id, {"sessionUpdate": "agent_message_chunk", "messageId": uuid.uuid4().hex, "content": {"type": "text", "text": rest}})
        elif verb == "say-in":
            message_id, _, piece = rest.partition(" ")
            update(session_id, {"sessionUpdate": "agent_message_chunk", "messageId": message_id, "content": {"type": "text", "text": piece}})
        elif verb == "say-bare":
            update(session_id, {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": rest}})
        elif verb == "think":
            update(session_id, {"sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": rest}})
        elif verb == "update":
            update(session_id, json.loads(rest))
        elif verb == "ask":
            spec = json.loads(rest or "{}")
            answers: list[tuple[int, str]] = []
            asking = [
                threading.Thread(target=lambda: answers.append(ask_model(session_id, spec.get("words", "hello"))), daemon=True)
                for _ in range(spec.get("times", 1))
            ]
            for each in asking:
                each.start()
            for each in asking:
                each.join()
            away = next((answer for answer in answers if answer[0] != 200), None)
            reply = f"API Error: {away[0]} {away[1]}" if away else answers[0][1]
            said.append(reply)
            update(session_id, {"sessionUpdate": "agent_message_chunk", "messageId": uuid.uuid4().hex, "content": {"type": "text", "text": reply}})
            if away:
                break
        elif verb == "ask-later":
            threading.Timer(float(rest), ask_model, (session_id, "left running")).start()
        elif verb == "stop":
            stopped = True
            break
        elif verb == "call":
            spec = json.loads(rest)
            call_id = spec.get("id") or f"call-{session_id[:4]}-{number}"
            call: dict[str, Any] = {"toolCallId": call_id, "title": spec.get("title", "a tool"), "status": "pending"}
            for key in ("kind", "name", "rawInput"):
                if key in spec:
                    call[key] = spec[key]
            if "locations" in spec:
                call["locations"] = [{"path": path} for path in spec["locations"]]
            if spec.get("announce", True):
                update(session_id, {"sessionUpdate": "tool_call", **call})
            outcome = asked(session_id, {
                "toolCallId": call_id, **({} if spec.get("announce", True) else call), **(spec.get("asked") or {}),
            }) if spec.get("ask", True) else "unasked"
            record("call", session=session_id, call=call_id, outcome=outcome)
            for piece in spec.get("progress") or []:
                update(session_id, {"sessionUpdate": "tool_call_update", "toolCallId": call_id, "status": "in_progress",
                                    "content": [{"type": "content", "content": {"type": "text", "text": piece}}]})
            done: dict[str, Any] = {"sessionUpdate": "tool_call_update", "toolCallId": call_id}
            if outcome in ("allow_once", "allow_always", "unasked"):
                content: list[dict[str, Any]] = [{"type": "content", "content": {"type": "text", "text": f"did {call['title']}"}}]
                if spec.get("diff"):
                    path, old, new = spec["diff"]
                    content.append({"type": "diff", "path": path, "oldText": old, "newText": new})
                done.update(status="completed", content=content)
                if "rawOutput" in spec:
                    done["rawOutput"] = spec["rawOutput"]
            else:
                done.update(status="failed", content=[{"type": "content", "content": {"type": "text", "text": f"not allowed ({outcome})"}}])
            if spec.get("end_bare"):
                # What it shows comes in an update of its own; the last one says only that it is over.
                update(session_id, {key: value for key, value in done.items() if key != "status"} | {"status": "in_progress"})
                done = {"sessionUpdate": "tool_call_update", "toolCallId": call_id, "status": done["status"]}
            update(session_id, done)
            if done["status"] == "failed" and os.environ.get("FAKE_ACP_REFUSED_ENDS") == "1":
                stopped = True
                break
            if spec.get("after_end"):
                update(session_id, {"sessionUpdate": "tool_call_update", "toolCallId": call_id,
                                    "content": [{"type": "content", "content": {"type": "text", "text": spec["after_end"]}}]})
        elif verb == "host":
            tool, _, raw = rest.partition(" ")
            arguments = json.loads(raw or "{}")
            call_id = f"call-{session_id[:4]}-{number}"
            update(session_id, {"sessionUpdate": "tool_call", "toolCallId": call_id, "title": f"host: {tool}", "name": f"mcp__host__{tool}",
                                "kind": "other", "rawInput": arguments, "status": "in_progress"})
            service = session["services"].get("host")
            try:
                if service is None:
                    raise RuntimeError("no service named host")
                answer = service.rpc("tools/call", {"name": tool, "arguments": arguments})
                result = answer.get("result") or {"isError": True, "content": [{"type": "text", "text": json.dumps(answer.get("error"))}]}
                failed = bool(result.get("isError"))
                body = "\n".join(part.get("text", "") for part in result.get("content") or [] if part.get("type") == "text")
            except Exception as exc:  # noqa: BLE001 - what an agent shows of a failed call
                failed, body = True, f"Error: {exc}"
            record("host-call", session=session_id, tool=tool, failed=failed, text=body, transport=service.transport if service else None)
            update(session_id, {"sessionUpdate": "tool_call_update", "toolCallId": call_id, "status": "failed" if failed else "completed",
                                "content": [{"type": "content", "content": {"type": "text", "text": body}}]})
        elif verb == "host-async":
            tool, _, raw = rest.partition(" ")
            arguments = json.loads(raw or "{}")
            service = session["services"].get("host")

            def call_in_background(tool: str = tool, arguments: dict[str, Any] = arguments, service: Any = service) -> None:
                answer = service.rpc("tools/call", {"name": tool, "arguments": arguments}) if service is not None else {}
                result = answer.get("result") or {}
                body = "\n".join(part.get("text", "") for part in result.get("content") or [] if part.get("type") == "text")
                record("host-call", session=session_id, tool=tool, failed=bool(result.get("isError")), text=body)

            threading.Thread(target=call_in_background, daemon=True).start()
        elif verb == "write":
            name, _, text_of_file = rest.partition(" ")
            path = Path(session["cwd"]) / name
            call = {"toolCallId": f"call-{session_id[:4]}-{number}", "title": f"Write {name}", "kind": "edit", "status": "pending",
                    "locations": [{"path": str(path)}], "rawInput": {"file_path": str(path), "content": text_of_file}}
            update(session_id, {"sessionUpdate": "tool_call", **call})
            outcome = asked(session_id, call)
            record("write", session=session_id, path=str(path), outcome=outcome)
            if outcome == "allow_once":
                path.write_text(text_of_file, encoding="utf-8")
            update(session_id, {"sessionUpdate": "tool_call_update", "toolCallId": call["toolCallId"],
                                "status": "completed" if outcome == "allow_once" else "failed", "content": []})
        elif verb == "error":
            raise RpcError(**json.loads(rest))
        elif verb == "quota":
            send({"jsonrpc": "2.0", "method": "quota/status_update", "params": json.loads(rest)})
        elif verb == "plan":
            update(session_id, {"sessionUpdate": "plan", "entries": json.loads(rest)})
        elif verb == "mode":
            update(session_id, {"sessionUpdate": "current_mode_update", "currentModeId": rest})
        elif verb == "usage":
            used, _, size = rest.partition(" ")
            update(session_id, {"sessionUpdate": "usage_update", "used": int(used), "size": int(size)})
        elif verb == "offline":
            for tried in range(1, int(rest) + 1):
                update(session_id, _codex_error(f"Reconnecting... {tried}/{rest}", will_retry=True))
        elif verb == "gives-up":
            update(session_id, _codex_error("exceeded retry limit", will_retry=False))
        elif verb == "offline-between":
            for tried in range(1, int(rest) + 1):
                update(session_id, _opencode_retry(tried))
                # As it makes that try, and whatever comes of it.
                update(session_id, _opencode_retry(None))
        elif verb == "sleep":
            cancel.wait(float(rest or "1"))
        elif verb == "until":
            let_go, deadline = Path(rest), time.monotonic() + 60
            while not let_go.exists() and time.monotonic() < deadline and not cancel.wait(0.02):
                pass
        elif verb == "fail":
            raise RpcError(-32603, f"turn failed: {rest}")
        elif verb == "crash":
            os._exit(3)
    remember(session_id, session["cwd"], said)
    if cancel.is_set() and os.environ.get("FAKE_ACP_CANCEL_ERROR") == "1":
        raise RpcError(-32603, "aborted")
    return {"stopReason": "cancelled" if stopped or cancel.is_set() or session["closed"] else "end_turn"}


def _codex_error(message: str, *, will_retry: bool) -> dict[str, Any]:
    """An error of its service, as Codex's adapter tells it (codex-acp 2.17.0, 2026-12-24)."""
    return {"sessionUpdate": "session_info_update", "_meta": {"codex": {"error": {
        "message": message, "additionalDetails": "the service cannot be reached", "misalignment": None, "turnId": "turn-1",
        "codexErrorInfo": {"responseStreamDisconnected": {"httpStatusCode": None}}, "willRetry": will_retry,
    }}}}


def _opencode_retry(attempt: int | None) -> dict[str, Any]:
    """Which try comes next, or that none is waited for, as OpenCode tells it (2.6.7, 2026-12-25)."""
    return {"sessionUpdate": "session_info_update", "_meta": {"opencode/retry": None if attempt is None else {
        "attempt": attempt, "error": {"type": "provider.transport", "message": "the service cannot be reached"}, "nextRetryAt": "2026-12-25T00:00:00.000Z",
    }}}


def handle(message: dict[str, Any]) -> None:
    method = message["method"]
    params = message.get("params") or {}
    request_id = message.get("id")
    try:
        result = dispatch(method, params)
    except RpcError as exc:
        if method == "session/prompt":
            record("prompt-failed", session=params.get("sessionId"))
        data = {} if exc.data is None else {"data": exc.data}
        send({"jsonrpc": "2.0", "id": request_id, "error": {"code": exc.code, "message": exc.message, **data}})
        return
    except Exception as exc:  # noqa: BLE001 - a bug in the fake is shown to the test
        send({"jsonrpc": "2.0", "id": request_id, "error": {"code": -32603, "message": f"fake acp: {type(exc).__name__}: {exc}"}})
        return
    send({"jsonrpc": "2.0", "id": request_id, "result": result})


def _mode_state() -> dict[str, Any] | None:
    available = modes()
    if not available:
        return None
    return {"currentModeId": available[0], "availableModes": [{"id": mode, "name": mode} for mode in available]}


def dispatch(method: str, params: dict[str, Any]) -> dict[str, Any]:
    capabilities = session_capabilities()
    if method == "initialize":
        record("initialize", params=params, cwd=os.getcwd(), argv=sys.argv[1:], settings=os.environ.get("FAKE_ACP_SETTINGS"), env={
            name: os.environ[name] for name in os.environ if name.startswith("FAKE_ACP_SEEN_")
        })
        declared: dict[str, Any] = {name: {} for name in capabilities & {"resume", "close", "list"}}
        mcp = os.environ.get("FAKE_ACP_MCP") or "http"
        return {
            "protocolVersion": int(os.environ.get("FAKE_ACP_VERSION") or 1),
            "agentInfo": {"name": "fake-acp", "version": "9.9.9"},
            "agentCapabilities": {
                "loadSession": "load" in capabilities,
                "mcpCapabilities": {"http": mcp in ("http", "both")},
                "promptCapabilities": {"image": os.environ.get("FAKE_ACP_IMAGES") == "1"},
                "sessionCapabilities": declared,
            },
            "authMethods": [{"id": "fake-login", "name": "Sign in"}],
        }
    if method in ("auth/status", "quota/status") and os.environ.get("FAKE_ACP_ACCOUNT"):
        record(method)
        name, nothing = ("who.json", {"state": "unauthenticated"}) if method == "auth/status" else ("quota.json", {"pools": []})
        try:
            answer = json.loads((Path(os.environ["FAKE_ACP_ACCOUNT"]) / name).read_text(encoding="utf-8"))
        except FileNotFoundError:
            answer = nothing
        if method == "auth/status" and (Path(os.environ["FAKE_ACP_ACCOUNT"]) / "late").exists():
            for said in ({"state": "unknown"}, answer):
                threading.Timer(0.1, send, [{"jsonrpc": "2.0", "method": "auth/status_update", "params": said}]).start()
            return {"state": "unknown"}
        return answer
    if method in ("session/new", "session/resume", "session/load"):
        cwd = params["cwd"]
        if not os.path.isabs(cwd):
            raise RpcError(-32602, f"Invalid params: cwd must be an absolute path: {cwd}")
        if method == "session/new":
            if os.environ.get("FAKE_ACP_AUTH") == "required":
                raise RpcError(-32000, "Authentication required")
            session_id = str(uuid.uuid4())
        else:
            session_id = params["sessionId"]
            record("take-up", method=method, session=session_id)
            if method.removeprefix("session/") not in capabilities:
                raise RpcError(-32601, f"Method not found: {method}")
            known = known_sessions().get(session_id)
            if known is None:
                raise RpcError(-32002, f"Resource not found: {session_id}")
            if session_id in _sessions:
                raise RpcError(-32602, f"Invalid params: session is already active: {session_id}")
        services = connect_services(params.get("mcpServers") or [])
        _sessions[session_id] = {
            "cwd": cwd, "services": services, "cancel": threading.Event(), "closed": False, "busy": False,
            "queue": threading.Lock(), "mode": (modes() or [""])[0],
        }
        if method == "session/load":
            # The history, replayed before the answer.
            for text in known_sessions()[session_id].get("said") or []:
                update(session_id, {"sessionUpdate": "agent_message_chunk", "messageId": uuid.uuid4().hex, "content": {"type": "text", "text": text}})
        remember(session_id, cwd)
        record(method, session=session_id, cwd=cwd, services={name: service.tools for name, service in services.items()},
               transports={name: service.transport for name, service in services.items()}, meta=params.get("_meta"))
        answer: dict[str, Any] = {"sessionId": session_id} if method == "session/new" else {}
        mode_state = _mode_state()
        if mode_state is not None:
            answer["modes"] = mode_state
        return answer
    session_id = params.get("sessionId")
    session = _sessions.get(session_id)
    if session is None:
        raise RpcError(-32602, f"Invalid params: unknown session: {session_id}")
    if method == "session/set_mode":
        if params.get("modeId") not in modes():
            raise RpcError(-32602, f"Invalid params: unknown mode {params.get('modeId')}")
        session["mode"] = params["modeId"]
        record(method, session=session_id, mode=params["modeId"])
        return {}
    if method == "session/close":
        if "close" not in capabilities:
            raise RpcError(-32601, "Method not found: session/close")
        if os.environ.get("FAKE_ACP_CLOSE_FAILS") == "1":
            raise RpcError(-32603, "Internal error: the session is busy")
        time.sleep(float(os.environ.get("FAKE_ACP_CLOSE_SECONDS") or 0))
        session["closed"] = True
        session["cancel"].set()
        for service in session["services"].values():
            service.close()
        _sessions.pop(session_id, None)
        record(method, session=session_id)
        return {}
    if method == "session/prompt":
        busy = os.environ.get("FAKE_ACP_BUSY") or "reject"
        if session["busy"] and busy == "reject":
            raise RpcError(-32602, "Invalid params: a prompt is already in flight for this session")
        with session["queue"]:
            session["busy"] = True
            try:
                blocks = params.get("prompt") or []
                text = "".join(block.get("text", "") for block in blocks if block.get("type") == "text")
                images = [block.get("mimeType") for block in blocks if block.get("type") == "image"]
                # What it does is settled before it is told of: whoever sees it at this turn may script the next.
                steps = steps_of(text)
                record(method, session=session_id, text=text, images=images, mode=session["mode"])
                return run_prompt(session_id, session, text, steps)
            finally:
                session["busy"] = False
    raise RpcError(-32601, f"Method not found: {method}")


def main() -> None:
    HOME.mkdir(parents=True, exist_ok=True)
    for raw in sys.stdin.buffer:
        if not raw.strip():
            continue
        message = json.loads(raw.decode("utf-8"))
        if "method" not in message:
            waiting = _pending.pop(message.get("id"), None)
            if waiting is not None:
                waiting[1].update(message)
                waiting[0].set()
            else:
                record("late-answer", result=message.get("result"), error=message.get("error"))
            continue
        if "id" not in message:
            if message["method"] == "session/cancel":
                session = _sessions.get((message.get("params") or {}).get("sessionId"))
                if os.environ.get("FAKE_ACP_IGNORE_CANCEL") == "1":
                    record("ignored-cancel")
                    continue
                if session is not None:
                    record("session/cancel", session=message["params"]["sessionId"])
                    session["cancel"].set()
                    for request_id in list(_pending):
                        waiting = _pending.pop(request_id, None)
                        if waiting is not None:
                            waiting[1].update({"result": {"outcome": {"outcome": "cancelled"}}})
                            waiting[0].set()
            continue
        threading.Thread(target=handle, args=(message,), daemon=True).start()
    for session in list(_sessions.values()):
        for service in session["services"].values():
            service.close()
    time.sleep(float(os.environ.get("FAKE_ACP_EXIT_SECONDS") or 0))
    record("exit")


if __name__ == "__main__":
    main()
