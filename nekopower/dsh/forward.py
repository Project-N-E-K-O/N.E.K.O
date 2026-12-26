# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""The model requests of sessions outside the host's own runtime, forwarded to the model each is configured with.

dsh is given one provider, this forwarder, and a fixed set of model names
(``profile.slot_model``). A session is bound to one of them while it lives,
so the name in a request says which session made it. The request is then
sent on to that session's real endpoint:

* with the real model name and key, which dsh never sees;
* with what the endpoint's provider needs beyond plain chat completions,
  taken from the same registry the built-in runtime's model client uses
  (``config.providers``): the body fields that switch thinking, the field
  the output cap goes by, the provider's cache header;
* unchanged otherwise, and the answer is passed back as it arrives.

Two things are done here because only the forwarder sees every request:

* **Usage.** ACP tells a client how full the context is, not what a request
  cost. The usage the endpoint reports is read from each answer and handed
  to the driver, which makes the ``usage`` event of it.
* **The request after a final report is not made.** In the built-in
  runtime a ``report`` that ends the turn stops the loop. dsh knows no such
  tool and would ask the model once more with the report's result. When the
  report said the commission is done (``ready``) or cannot be done
  (``failed``), that request is recognised by its last messages and
  answered here with a fixed word, so a commission does not pay a model
  request to say nothing. The word goes into dsh's record of the session as
  a reply of the model's, which it is not; that is why it is done for these
  two only, after which the commission is over. After ``waiting`` and
  ``blocked``, which a commission goes on from, the model is asked.

Of dsh only endpoints that speak chat completions are forwarded; a session
whose model is reached through the Anthropic Messages API is not started on
dsh (``unsupported_reason``).

The programs of other makers that use the model the user set up with the host
(``nekopower/acp``) come by here as well. Each of them is a process of its
own for one session, so all a process asks is that session's, whatever model
it names (``ANY_MODEL``). They are asked in the interface the model is
reached through, chat completions or Messages, and nothing is translated.
Whatever such a session runs as a command finds the token of its process, so
each request is let by only once the host said it may be made (``gate``), and
only so many of a process are under way at once (``AT_ONCE``): what a request
used is known only when it was answered.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
import logging
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

from nekopower.runtime.protocol import ModelConfig
from utils.asyncio_executor import finish_through_cancellation

logger = logging.getLogger(__name__)

# How much of a refused request's answer is read for what it says of the model's window.
_REFUSAL_READ_BYTES = 4096
# The statuses a request that is too long is refused with
# (``nekopower.runtime.model.OVERFLOW_STATUSES``; a test keeps the two the same).
_OVERFLOW_STATUSES = (400, 413, 422)

# ``report`` statuses after which a commission is over: done, or not to be done.
FINAL_REPORT_STATUSES = frozenset({"ready", "failed"})
# How the result of a delivered report begins (same module).
REPORT_DELIVERED_PREFIX = "report delivered"
_ERROR_BODY_MAX_BYTES = 1_000_000

Send = Callable[[dict[str, Any]], Awaitable[None]]
Receive = Callable[[], Awaitable[dict[str, Any]]]

# The interfaces a request may come in, and go on in.
CHAT = "chat"
MESSAGES = "messages"
# In the place of a slot: whatever model a process names (``ModelForwarder.bind``).
ANY_MODEL = ""
# How many requests of one process that is let by ``gate`` are under way at once. The others wait.
AT_ONCE = 8


@dataclass(frozen=True, slots=True)
class Refused:
    """Why a request is not sent on, as whoever asked is answered.

    402: both of the programs this is for end their turn at that, and do not
    ask again; of 403 and 429 they say that nobody is signed in, or go on
    asking (tried on 2026-12-26).
    """

    message: str
    code: str
    status: int = 402


@dataclass(frozen=True, slots=True)
class Took:
    """How long one request took, and how long the first of its answer took to come; the latter only where it was streamed."""

    duration_ms: int
    first_output_ms: int | None = None


# Called with the session, the usage one answer reported, as the endpoint wrote it, and how long the request took.
UsageListener = Callable[[str, dict[str, Any], Took], None]


def unsupported_reason(model: ModelConfig) -> str | None:
    """Return why a session with this model cannot run on dsh, or None when it can."""
    from utils.llm_client import _is_anthropic_endpoint

    if not model.base_url:
        return "the model has no address to forward its requests to"
    if _is_anthropic_endpoint(provider_type=model.provider_type, dialect=model.api_protocol):
        return "the model is reached through the Anthropic Messages API, which is not forwarded for dsh"
    if str(model.provider_type or "").strip().lower() == "chatgpt":
        # Sign in with ChatGPT: OAuth plus the Responses API, held by the host's
        # client; dsh forwards Chat Completions with an API key.
        return "the model is reached through the ChatGPT subscription, which is not forwarded for dsh"
    return None


@dataclass(frozen=True, slots=True)
class Route:
    """Where the requests of one slot of one dsh process go."""

    session_id: str
    model: ModelConfig
    # Who is told what they used, where it is not the forwarder's own listener.
    on_usage: UsageListener | None = None


def _text_of(content: Any) -> str:
    """Return the text of a chat message's content, a string or a list of parts."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            str(part.get("text") or "") for part in content if isinstance(part, dict) and part.get("type") == "text"
        )
    return ""


def follows_final_report(messages: Any, report_tool: str) -> bool:
    """Return whether a request was made only to answer a report that finished the commission.

    True when the conversation ends in the results of the last reply's tool
    calls, every one of those calls was the report tool with a status that
    finishes the commission, and every one was delivered.
    """
    if not isinstance(messages, list):
        return False
    results: list[dict[str, Any]] = []
    index = len(messages) - 1
    while index >= 0 and isinstance(messages[index], dict) and messages[index].get("role") == "tool":
        results.append(messages[index])
        index -= 1
    if not results or index < 0:
        return False
    reply = messages[index]
    calls = reply.get("tool_calls") if isinstance(reply, dict) and reply.get("role") == "assistant" else None
    if not isinstance(calls, list) or not calls or len(calls) != len(results):
        return False
    answered = {str(result.get("tool_call_id")) for result in results}
    for call in calls:
        function = call.get("function") if isinstance(call, dict) else None
        if not isinstance(function, dict) or function.get("name") != report_tool:
            return False
        if str(call.get("id")) not in answered:
            return False
        try:
            arguments = json.loads(function.get("arguments") or "{}")
        except (TypeError, ValueError):
            return False
        if not isinstance(arguments, dict) or arguments.get("status") not in FINAL_REPORT_STATUSES:
            return False
    return all(_text_of(result.get("content")).lstrip().startswith(REPORT_DELIVERED_PREFIX) for result in results)


def is_makers_own(model: ModelConfig) -> bool:
    """Whether a model is asked for at Anthropic's own service, by the provider the user chose.

    Claude Code knows how much each of those reads and writes, and is told nothing of it (``acp/accounts.py``). So it is
    not held to anything here either: cut shorter than what it means to think alone, a request would be refused.
    """
    from config.providers import normalize_api_dialect

    # (Its protocol by itself is spoken by many a service.)
    return normalize_api_dialect(model.api_protocol) == "claude"


def _no_longer_than_set(payload: dict[str, Any], model: ModelConfig, interface: str) -> dict[str, Any]:
    """Return a request that asks for no longer an answer than a familiar's model writes at once (``max_output_tokens``).

    The program is told that length and keeps to it. A command it runs finds
    the token as well, and need not.
    """
    names = ("max_completion_tokens", "max_tokens")
    asked = [payload[name] for name in names if type(payload.get(name)) is int]
    rest = {name: value for name, value in payload.items() if name not in names}
    return {**rest, "max_tokens" if interface == MESSAGES else names[0]: min([model.max_output_tokens, *asked])}


def prepare_request(payload: dict[str, Any], model: ModelConfig) -> tuple[str, dict[str, str], dict[str, Any]]:
    """Return the address, headers and body of a request as the real endpoint gets it.

    Mirrors what ``utils.llm_client.ChatOpenAI`` does for the same slot:
    provider-specific shaping is looked up by the slot's request dialect
    (``model.api_protocol``), not by the address.
    """
    from config.providers import (
        apply_api_protocol_thinking,
        get_cache_kwargs,
        get_extra_body,
        get_token_limit_field,
        rewrite_router_reasoning,
    )
    from utils.http_client import ensure_user_agent

    base_url = str(model.base_url or "")
    dialect = model.api_protocol
    body = dict(payload)
    body["model"] = model.model
    limit = body.pop("max_completion_tokens", None)
    older = body.pop("max_tokens", None)
    limit = limit if limit is not None else older
    if limit is not None:
        body[get_token_limit_field(dialect)] = limit
    if model.extra_body is not None:
        extra: dict[str, Any] | None = dict(model.extra_body)
    elif model.auto_extra_body:
        extra = get_extra_body(model.model, dialect) or None
    else:
        extra = None
    extra, effort = rewrite_router_reasoning(dialect, model.model, extra)
    if effort is not None:
        body["reasoning_effort"] = effort
    if extra:
        # As the OpenAI client does with ``extra_body``: merged into the body.
        body.update(extra)
    # The slot's interface protocol, as the OpenAI client applies it to its
    # extra_body; here on the whole body, so a thinking switch the request
    # already carries (top level or in chat_template_kwargs) is the explicit one.
    # dsh has no Focus turns: anything not said is thinking off.
    body = apply_api_protocol_thinking(model.api_protocol, body) or body
    messages = body.get("messages")
    if isinstance(messages, list):
        # Most providers reject the newer "developer" role; N.E.K.O never sends
        # it upstream, so dsh's instructions go out as a system message. Done on
        # the final body, after anything merged in above.
        body["messages"] = [
            {**message, "role": "system"}
            if isinstance(message, dict) and message.get("role") == "developer"
            else message
            for message in messages
        ]
    headers: dict[str, Any] = dict(get_cache_kwargs(dialect).get("default_headers") or {})
    headers = ensure_user_agent(headers)
    key = model.api_key if model.api_key is not None else "sk-placeholder"
    headers["Authorization"] = f"Bearer {key}"
    headers["Content-Type"] = "application/json"
    # Uncompressed: the answer is passed on as it arrives and read for its usage.
    headers["Accept-Encoding"] = "identity"
    return f"{base_url.rstrip('/')}/chat/completions", {str(k): str(v) for k, v in headers.items()}, body


# What a program says of the interface it speaks, which goes on with its request.
_MESSAGES_HEADERS = ("anthropic-version", "anthropic-beta")


def prepare_messages(payload: dict[str, Any], model: ModelConfig, asked: Mapping[str, str]) -> tuple[str, dict[str, str], dict[str, Any]]:
    """Return the address, headers and body of a request in Anthropic's Messages, as the real endpoint gets it.

    As the host's own client sends one (``utils.llm_client``, ``create_chat_llm``
    and ``ChatAnthropic``): to the address it works out, with the key in the
    header it uses, and with what the provider needs besides. The body is the
    program's own but for the model.
    """
    from config.providers import KIMI_CODE_USER_AGENT, get_cache_kwargs, is_kimi_code_dialect
    from utils.http_client import ensure_user_agent
    from utils.llm_client.anthropic_client import _anthropic_sdk_base_url_query, _normalize_anthropic_sdk_base_url

    base_url = str(_normalize_anthropic_sdk_base_url(model.base_url, model.api_protocol) or "").rstrip("/")
    query = _anthropic_sdk_base_url_query(model.base_url, model.api_protocol)
    given: dict[str, Any] = dict(get_cache_kwargs(model.api_protocol, model=model.model).get("default_headers") or {})
    if is_kimi_code_dialect(model.api_protocol):
        given.setdefault("User-Agent", KIMI_CODE_USER_AGENT)
    headers = ensure_user_agent({**given, **{name: asked[name] for name in _MESSAGES_HEADERS if asked.get(name)}})
    headers.setdefault("anthropic-version", "2023-06-01")
    headers["x-api-key"] = model.api_key if model.api_key is not None else "sk-placeholder"
    headers["Content-Type"] = "application/json"
    headers["Accept-Encoding"] = "identity"
    address = f"{base_url}/v1/messages" + (f"?{urlencode(query)}" if query else "")
    return address, {str(name): str(value) for name, value in headers.items()}, {**payload, "model": model.model}


# Where an answer in chat completions, or a piece of one, holds what the model wrote. (Some endpoints send its name
# and the like ahead.) Of its thinking some send the same under more than one name.
_THOUGHT_FIELDS = ("reasoning_content", "reasoning", "reasoning_details")
_WRITTEN_FIELDS = ("content", "tool_calls", "function_call")


def _written_parts(event: Any) -> list[Any]:
    """Return the parts of an answer, or of a piece of one, that the model wrote, in either interface."""
    if not isinstance(event, dict):
        return []
    kind = event.get("type")
    if kind in ("content_block_start", "content_block_delta", "message"):
        return [event.get({"content_block_start": "content_block", "content_block_delta": "delta", "message": "content"}[kind])]
    found: list[Any] = []
    choices = event.get("choices")
    for choice in choices if isinstance(choices, list) else ():
        said = (choice.get("delta") or choice.get("message")) if isinstance(choice, dict) else None
        if isinstance(said, dict):
            thought = next((said[name] for name in _THOUGHT_FIELDS if said.get(name)), None)
            found += [part for part in (thought, *(said.get(name) for name in _WRITTEN_FIELDS)) if part]
    return found


class _UsageReader:
    """Finds the usage in an answer as it streams by, without holding the answer."""

    def __init__(self, streamed: bool, *, keep: bool = False) -> None:
        self._streamed = streamed
        # What the model wrote, and nothing else of the answer, where it may have to be told from that what it used
        # (``written``). Read out of each piece as it comes: with a word in each, the pieces are a hundred times that.
        self._texts: list[str] | None = [] if keep else None
        self._pending = b""
        self._whole: list[bytes] = []
        self._size = 0
        self.usage: dict[str, Any] | None = None
        # Messages told what went in, and not yet what came out: the answer broke off before its end.
        self.half_told = False
        # Before anything was written it said that it is an error, though it began like an answer.
        self.refused = False
        # Whether the model has begun to write. An endpoint may open the answer long before that.
        self.begun = False

    def feed(self, chunk: bytes) -> None:
        if not self._streamed:
            if self._size <= _ERROR_BODY_MAX_BYTES * 8:
                self._whole.append(chunk)
                self._size += len(chunk)
            return
        data = self._pending + chunk
        lines = data.split(b"\n")
        self._pending = lines.pop()
        for line in lines:
            self._line(line)

    def _line(self, line: bytes) -> None:
        line = line.strip()
        if not line.startswith(b"data:") or (self._texts is None and self.begun and b'"usage"' not in line):
            return
        try:
            event = json.loads(line[5:].decode("utf-8"))
        except (ValueError, RecursionError):
            return
        parts = _written_parts(event)
        self.begun = self.begun or bool(parts)
        if self._texts is not None:
            _written_in(parts, self._texts)
        if not isinstance(event, dict):
            return
        self.refused = self.refused or not self.begun and bool(event.get("error"))
        # Messages tells what went in as the answer begins, and what came out as it ends.
        begins = event.get("message") if event.get("type") == "message_start" else None
        usage = begins.get("usage") if isinstance(begins, dict) else event.get("usage")
        if isinstance(usage, dict):
            in_parts = isinstance(event.get("type"), str)
            self.half_told = isinstance(begins, dict)
            told = {name: value for name, value in usage.items() if value is not None}
            self.usage = {**(self.usage or {}), **told} if in_parts else usage

    def finish(self) -> dict[str, Any] | None:
        if self._streamed:
            if self._pending:
                self._line(self._pending)
            return self.usage
        try:
            answer = json.loads(b"".join(self._whole).decode("utf-8"))
        except (ValueError, RecursionError):
            return None
        if not isinstance(answer, dict):
            return None
        self.refused = bool(answer.get("error"))
        self.begun = bool(_written_parts(answer))
        usage = answer.get("usage")
        return usage if isinstance(usage, dict) else None

    def written(self) -> str:
        """Return what the model wrote: its text, its thinking and what it called tools with. Blocking."""
        texts = list(self._texts or ())
        if not self._streamed:
            _written_in(_written_parts(_as_far_as_it_came(b"".join(self._whole).decode("utf-8", "ignore"))), texts)
        return "".join(texts)


def _as_far_as_it_came(text: str) -> Any:
    """Return what the JSON of an answer says, also of one that broke off (or is longer than is kept): closed where it ends then. Blocking."""
    with contextlib.suppress(ValueError, RecursionError):
        return json.loads(text)
    open_, quoted, escape = [], False, -2
    for at, sign in enumerate(text):
        if quoted:
            if at == escape + 1:
                continue
            if sign == "\\":
                escape = at
            quoted = sign != '"'
        elif sign == '"':
            quoted = True
        elif sign in "{[":
            open_.append("}" if sign == "{" else "]")
        elif sign in "}]" and open_:
            open_.pop()
    if quoted:
        # (Without a sign that was begun: a backslash, or some of ``\\u1234``.)
        if escape == len(text) - 1 or text[escape + 1:escape + 2] == "u" and len(text) < escape + 6:
            text = text[:escape]
        ends = [f'{text}"', f'{text}":null']
    else:
        # After a value, a colon, a name, a comma, or in the middle of a number or a word.
        begun = re.search(r"[\w.+-]*$", text[-32:])
        ends = [text, f"{text}null", f"{text}:null", f'{text}"":null', text[:len(text) - len(begun[0] if begun else "")] + "null"]
    for end in ends:
        with contextlib.suppress(ValueError, RecursionError):
            return json.loads(end + "".join(reversed(open_)))
    return None


# What of those parts is no word of the model's.
_NOT_WRITTEN = frozenset({"id", "type", "index", "signature", "data", "format"})


def _written_in(value: Any, parts: list[str]) -> None:
    """Collect the texts in what the model wrote, whatever they are called."""
    if isinstance(value, str):
        parts.append(value)
    elif isinstance(value, list):
        for item in value:
            _written_in(item, parts)
    elif isinstance(value, dict):
        for name, item in value.items():
            if name == "input" and isinstance(item, (dict, list)):
                # What it called a tool with is its own altogether, names and numbers too. (Chat completions has that as text.)
                parts.append(json.dumps(item, ensure_ascii=False) if item else "")
            elif name not in _NOT_WRITTEN:
                _written_in(item, parts)


# Where a file goes along with what is said, in either interface: what holds it in a part of that type, and by which name.
_FILES = {"document": ("source", "data"), "file": ("file", "file_data"), "input_audio": ("input_audio", "data")}
# How many signs of it (base64) come to about one token: a page is some 2,000 of those, and some 20 to 40 KB.
_SIGNS_OF_A_FILE = 16


def _without_files(value: Any) -> tuple[Any, int]:
    """Return what was sent without the files in it, and about how many tokens those are. (Pictures are left: they are counted by themselves.)"""
    if isinstance(value, list):
        each = [_without_files(item) for item in value]
        return [item for item, _tokens in each], sum(tokens for _item, tokens in each)
    if not isinstance(value, dict):
        return value, 0
    holds, name = _FILES.get(str(value.get("type")), ("", ""))
    inside = value.get(holds)
    if isinstance(inside, dict) and isinstance(inside.get(name), str) and inside.get("type") != "text":
        return {**value, holds: {**inside, name: ""}}, len(inside[name]) // _SIGNS_OF_A_FILE
    if value.get("type") == "tool_use":
        # What a tool was called with is nobody's file, whatever it looks like.
        return value, 0
    found = {key: _without_files(item) for key, item in value.items()}
    return {key: item for key, (item, _tokens) in found.items()}, sum(tokens for _item, tokens in found.values())


class _Cost:
    """What one request that is sent on is counted for: the one place that decides whether, and for how much.

    By how far it came, and by nothing else. What ended it (whoever asked hung
    up, their process or their session is gone, the endpoint broke off, the
    host shuts down) changes nothing of what it may have cost:

    - the whole of it did not go out: nothing;
    - it was refused, by a status that is none of success or by an answer
      that is an error: nothing;
    - else what the endpoint said it used, and what of that it did not say as
      about what it was. An endpoint that has all of a request may have
      worked on it, though it never answered.

    dsh, whose work nobody limits here, is told of what the endpoint said
    and of nothing else (``limited``).
    """

    def __init__(self, body: dict[str, Any], reader: _UsageReader, *, limited: bool) -> None:
        self._body = body
        self._reader = reader
        self._limited = limited
        # The whole of it went out, on the connection it is on now.
        self._out = self._its_own = False
        # What it was answered with, once it was.
        self.status: int | None = None

    async def note(self, event: str, info: Mapping[str, Any]) -> None:
        """Hear from the HTTP client how far it is (its ``trace``)."""
        if event.endswith((".connect_tcp.started", ".send_request_headers.started")):
            # Also once more, where the connection it went out on was gone already. And by way of
            # a proxy a request of the proxy's own goes first.
            self._out = False
            self._its_own = getattr(info.get("request"), "method", b"") == b"POST"
        elif event.endswith(".send_request_body.complete"):
            self._out = self._its_own

    def settled(self) -> tuple[dict[str, Any] | None, bool]:
        """Return what the endpoint said it used, and whether some of that is to be estimated (``estimated``)."""
        from nekopower.runtime.model import usage_from_metadata

        told = self._reader.finish()
        if not self._limited:
            return told, False
        said = usage_from_metadata(told or {})
        went_in, came_out = said.input or said.cache_read or said.cache_write, said.output
        if not (went_in or came_out) and (
            not self._out if self.status is None
            else not 200 <= self.status < 300 or self._reader.refused and not self._reader.begun
        ):
            return None, False
        # (That nothing came out is true of an answer that is whole, where nothing was written.)
        return told, not went_in or self._reader.half_told or not came_out and self._reader.begun

    def estimated(self, told: dict[str, Any] | None) -> dict[str, Any]:
        """Return what it used, with what was not said as about what it was. Blocking.

        Some services never tell, and a program may ask them not to. Left at
        nothing, work that is limited by what it uses would have no limit.
        """
        from nekopower.runtime.model import _estimate_wire_tokens, usage_from_metadata
        from utils.tokenize import count_tokens

        said = usage_from_metadata(told or {})
        # Of an answer that broke off, no less than was said when it began.
        came_out = said.output if said.output and not self._reader.half_told else max(
            count_tokens(self._reader.written()), said.output
        )
        if said.input or said.cache_read or said.cache_write:
            # (By that name in either interface: it is the one that is looked for first.)
            return {**{name: value for name, value in (told or {}).items() if name != "total_tokens"}, "completion_tokens": came_out}
        messages = self._body.get("messages")
        sent, of_files = _without_files([{"system": self._body.get("system")}, *(messages if isinstance(messages, list) else ())])
        return {"input_tokens": _estimate_wire_tokens(sent, self._body.get("tools")) + of_files, "output_tokens": came_out}


def _ms_since(moment: float) -> int:
    return int((time.monotonic() - moment) * 1000)


def _error(message: str, kind: str = "nekopower_forward_error") -> dict[str, Any]:
    # (``type``: as an error is told in Messages; in chat completions nobody looks at it.)
    return {"type": "error", "error": {"message": message, "type": kind, "code": kind}}


async def respond_json(send: Send, status: int, payload: Any) -> None:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(data)).encode())],
        }
    )
    await send({"type": "http.response.body", "body": data})


class ModelForwarder:
    """Sends the model requests of dsh sessions to their real endpoints."""

    def __init__(
        self,
        on_usage: UsageListener,
        *,
        report_tool: str = "",
        transport: Any = None,
        on_local_reply: Callable[[str], None] | None = None,
        on_window: Callable[[str, int, str], None] | None = None,
        gate: Callable[[str], Awaitable[Refused | None]] | None = None,
    ) -> None:
        self._on_usage = on_usage
        # Asked before each request of a session is sent on, whether it may be; None lets every one by.
        self._gate = gate
        # By process, where there is a ``gate``: how many of its requests may be under way, and those that are (``end``).
        self._at_once: dict[str, asyncio.Semaphore] = {}
        self._under_way: dict[str, set[asyncio.Future[None]]] = {}
        # Told the session, the number of tokens and what was said, when a
        # model endpoint refuses a request as too long and states its window.
        self._on_window = on_window
        self._report_tool = report_tool
        # Told the session whose request is about to be answered here, with
        # a fixed word in the model's place, instead of being forwarded.
        self._on_local_reply = on_local_reply
        # An ``httpx`` transport, for tests; None uses the network.
        self._transport = transport
        # By dsh process and slot. Every process numbers its sessions' slots
        # from zero, so the name of a slot alone does not tell the session.
        self._routes: dict[tuple[str, str], Route] = {}
        self._client: Any = None
        self._client_lock = asyncio.Lock()

    def _learn_window(self, route: Route, refusal: bytes) -> None:
        """Hand on the window a model endpoint stated when it refused a request as too long.

        dsh is told the refusal as it came and deals with it as it does.
        What the endpoint said of its window is for the host: sessions it
        starts for this model later are managed for that window.
        """
        if self._on_window is None:
            return
        found = _stated_window(refusal)
        if found is None:
            return
        try:
            # With the model the request went to: under the session's id
            # there may be another session by now, with another model.
            self._on_window(route.session_id, route.model, found[0], found[1])
        except Exception:  # noqa: BLE001 - learning must not fail the request
            logger.exception("handing on the window a model endpoint stated failed")

    # -- routes -----------------------------------------------------------

    def bind(
        self, process: str, slot: str, session_id: str, model: ModelConfig, on_usage: UsageListener | None = None,
    ) -> None:
        """Send the requests of ``process`` that name ``slot`` to ``model``, on behalf of ``session_id``.

        ``process`` is whatever tells the dsh processes apart for whoever
        calls ``serve``: the token a process sends with its requests.
        """
        self._routes[(process, slot)] = Route(session_id, model, on_usage)

    def release(self, process: str, slot: str) -> None:
        self._routes.pop((process, slot), None)
        if slot == ANY_MODEL:
            self._at_once.pop(process, None)

    def route(self, process: str, slot: str) -> Route | None:
        return self._routes.get((process, slot)) or self._routes.get((process, ANY_MODEL))

    async def end(self, process: str) -> None:
        """Give up what is under way for a process whose session is over; returns once what that used was told."""
        while under_way := self._under_way.get(process):
            for request in under_way:
                request.cancel()
            await asyncio.wait(set(under_way))

    async def _http(self) -> Any:
        async with self._client_lock:
            if self._client is None:
                import httpx2 as httpx

                from utils.http.pool_utils import (
                    DEFAULT_HTTP_KEEPALIVE_EXPIRY_SECONDS,
                    install_stale_connection_retry,
                )
                from utils.llm_client.lifecycle import _get_default_ssl_context

                options: dict[str, Any] = {"follow_redirects": False}
                if self._transport is not None:
                    options["transport"] = self._transport
                else:
                    options["verify"] = await asyncio.to_thread(_get_default_ssl_context)
                    options["limits"] = httpx.Limits(
                        max_connections=100,
                        max_keepalive_connections=20,
                        keepalive_expiry=DEFAULT_HTTP_KEEPALIVE_EXPIRY_SECONDS,
                    )
                self._client = install_stale_connection_retry(
                    httpx.AsyncClient(**options),
                    label="DSH Forward HTTP",
                )
            return self._client

    async def aclose(self) -> None:
        client, self._client = self._client, None
        self._routes.clear()
        self._at_once.clear()
        if client is not None:
            await client.aclose()

    # -- one request ------------------------------------------------------

    async def serve(
        self, process: str, body: bytes, receive: Receive, send: Send, *, interface: str = CHAT,
        asked: Mapping[str, str] | None = None,
    ) -> None:
        """Answer one model request of the process ``process`` (an ASGI request whose body was read).

        ``interface``: what it was asked in, which is what the model is
        reached through. ``asked``: the headers it came with, by their names
        in small letters.
        """
        try:
            payload = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            await respond_json(send, 400, _error("the request body is not JSON"))
            return
        route = self.route(process, str(payload.get("model"))) if isinstance(payload, dict) else None
        # dsh, whose requests nobody is asked about, has the one interface it always had, whatever its model is set up as.
        fits = route is not None and interface == (MESSAGES if self._gate is not None and _is_messages(route.model) else CHAT)
        if route is None or not fits:
            await respond_json(send, 404, _error("no session is bound to this model name", "model_not_found"))
            return
        streamed = bool(payload.get("stream"))
        if self._report_tool and follows_final_report(payload.get("messages"), self._report_tool):
            if self._on_local_reply is not None:
                self._on_local_reply(route.session_id)
            await _answer_locally(send, str(payload.get("model")), streamed)
            return
        try:
            if self._gate is not None and not is_makers_own(route.model):
                payload = _no_longer_than_set(payload, route.model, interface)
            if interface == MESSAGES:
                url, headers, upstream_body = prepare_messages(payload, route.model, asked or {})
            else:
                url, headers, upstream_body = prepare_request(payload, route.model)
        except Exception as exc:  # noqa: BLE001 - reported to dsh as a failed request
            logger.exception("preparing a forwarded model request failed")
            await respond_json(send, 500, _error(f"{type(exc).__name__}: {exc}"))
            return
        work = asyncio.ensure_future(self._let_by(process, route, url, headers, upstream_body, streamed, send))
        if self._gate is not None:
            under_way = self._under_way.setdefault(process, set())
            under_way.add(work)

            def over(done: asyncio.Future[None]) -> None:
                under_way.discard(done)
                if not under_way and self._under_way.get(process) is under_way:
                    del self._under_way[process]

            work.add_done_callback(over)
        gone = asyncio.ensure_future(_wait_disconnect(receive))
        try:
            await asyncio.wait({work, gone}, return_when=asyncio.FIRST_COMPLETED)
            if not work.done():
                # dsh gave the request up (its turn was stopped): so do we.
                work.cancel()
                await asyncio.gather(work, return_exceptions=True)
                return
            if work.cancelled():
                # Its session is over (``end``).
                return
            work.result()
        finally:
            gone.cancel()
            if not work.done():
                work.cancel()

    async def _let_by(
        self, process: str, route: Route, url: str, headers: dict[str, str], body: dict[str, Any], streamed: bool, send: Send
    ) -> None:
        """Send a request on once it may be: its turn has come, and ``gate`` said so."""
        if self._gate is None:
            await self._forward(route, url, headers, body, streamed, send)
            return
        async with self._at_once.setdefault(process, asyncio.Semaphore(AT_ONCE)):
            refused = await self._gate(route.session_id)
            if refused is None and route not in self._routes.values():
                # Its process ended meanwhile.
                refused = Refused("the session is over", "session_over")
            if refused is not None:
                await respond_json(send, refused.status, _error(refused.message, refused.code))
                return
            await self._forward(route, url, headers, body, streamed, send)

    async def _forward(
        self, route: Route, url: str, headers: dict[str, str], body: dict[str, Any], streamed: bool, send: Send
    ) -> None:
        import httpx2 as httpx

        from config.nekopower_settings import DSH_FORWARD_CONNECT_SECONDS

        client = await self._http()
        timeout = httpx.Timeout(
            connect=DSH_FORWARD_CONNECT_SECONDS,
            read=route.model.request_timeout_seconds,
            write=DSH_FORWARD_CONNECT_SECONDS,
            pool=DSH_FORWARD_CONNECT_SECONDS,
        )
        started = False
        counting: asyncio.Future[None] | None = None
        asked_at = time.monotonic()
        first_output_ms: int | None = None
        # Fed only with an answer that is no error, so an error counts as no request.
        reader = _UsageReader(streamed, keep=self._gate is not None)
        cost = _Cost(body, reader, limited=self._gate is not None)
        # The beginning of what a request was refused with, as far as it may
        # say that the input was too long.
        refusal = bytearray()

        async def count() -> None:
            """Hand on what the request cost (``_Cost``), once."""
            nonlocal counting
            if counting is None:
                counting = asyncio.ensure_future(hand_on(Took(_ms_since(asked_at), first_output_ms)))
            # To its end, though whoever asked hangs up meanwhile: it was used all the same.
            await finish_through_cancellation(counting)

        async def hand_on(took: Took) -> None:
            try:
                usage, in_part = cost.settled()
                if in_part:
                    try:
                        usage = await asyncio.to_thread(cost.estimated, usage)
                    except Exception:  # noqa: BLE001 - what was said is counted all the same
                        logger.exception("estimating what a model request used failed")
                if usage is not None:
                    (route.on_usage or self._on_usage)(route.session_id, usage, took)
            except Exception:  # noqa: BLE001 - counting must not fail the request
                logger.exception("handing on the usage of a model request failed")

        try:
            async with client.stream(
                "POST", url, headers=headers, content=json.dumps(body, ensure_ascii=False).encode("utf-8"), timeout=timeout,
                extensions={"trace": cost.note} if self._gate is not None else None,
            ) as answer:
                cost.status = answer.status_code
                content_type = answer.headers.get("content-type") or "application/json"
                await send(
                    {
                        "type": "http.response.start",
                        "status": answer.status_code,
                        "headers": [(b"content-type", content_type.encode("latin-1")), (b"cache-control", b"no-cache")],
                    }
                )
                started = True
                async for chunk in answer.aiter_bytes():
                    if not chunk:
                        continue
                    if answer.status_code < 400:
                        reader.feed(chunk)
                        if first_output_ms is None and reader.begun:
                            first_output_ms = _ms_since(asked_at)
                    elif answer.status_code in _OVERFLOW_STATUSES and len(refusal) < _REFUSAL_READ_BYTES:
                        refusal.extend(chunk[: _REFUSAL_READ_BYTES - len(refusal)])
                    await send({"type": "http.response.body", "body": chunk, "more_body": True})
                # Counted before the last piece is sent: with that piece the
                # request is over for dsh, the connection is reported as gone,
                # and whatever this was still doing is given up.
                await count()
                self._learn_window(route, bytes(refusal))
                await send({"type": "http.response.body", "body": b"", "more_body": False})
        except httpx.HTTPError as exc:
            # The address is the user's own configuration; the key is not in it.
            logger.warning("a forwarded model request failed: %s", type(exc).__name__)
            await count()
            if not started:
                await respond_json(send, 502, _error(f"the model endpoint could not be reached: {type(exc).__name__}: {exc}"))
            else:
                # Cut off in the middle: dsh sees a broken stream and repeats the request.
                await send({"type": "http.response.body", "body": b"", "more_body": False})
        finally:
            # Whatever ended it. Most of all that dsh hung up: it does so as soon as it has what it
            # needs, which may be before the endpoint ends the answer, and what the answer had told
            # of its cost by then was spent all the same.
            await count()


def _is_messages(model: ModelConfig) -> bool:
    from utils.llm_client import _is_anthropic_endpoint

    return _is_anthropic_endpoint(provider_type=model.provider_type, dialect=model.api_protocol)


def _stated_window(refusal: bytes) -> tuple[int, str] | None:
    """Return the window a model endpoint stated when it refused a request as too long, and what it said."""
    # Imported here: the model client is not needed to forward a request.
    from nekopower.runtime.model import says_context_overflow, window_from_overflow

    if not refusal:
        return None
    said = " ".join(refusal.decode("utf-8", "replace").split())
    if not says_context_overflow(said):
        return None
    stated = window_from_overflow(said)
    return None if stated is None else (stated, said)


async def _answer_locally(send: Send, model: str, streamed: bool) -> None:
    """Answer a request with a fixed word instead of sending it to the model."""
    from config.prompts.prompts_nekopower_dsh import DSH_AFTER_REPORT_REPLY

    base = {"id": "chatcmpl-nekopower-local", "created": 0, "model": model}
    usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    if not streamed:
        message = {"role": "assistant", "content": DSH_AFTER_REPORT_REPLY}
        await respond_json(
            send,
            200,
            {
                **base,
                "object": "chat.completion",
                "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
                "usage": usage,
            },
        )
        return
    chunk = {**base, "object": "chat.completion.chunk"}
    events = [
        {**chunk, "choices": [{"index": 0, "delta": {"role": "assistant", "content": DSH_AFTER_REPORT_REPLY}, "finish_reason": None}]},
        {**chunk, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
        {**chunk, "choices": [], "usage": usage},
    ]
    data = b"".join(b"data: " + json.dumps(event).encode("utf-8") + b"\n\n" for event in events) + b"data: [DONE]\n\n"
    await send(
        {
            "type": "http.response.start",
            "status": 200,
            "headers": [(b"content-type", b"text/event-stream"), (b"cache-control", b"no-cache")],
        }
    )
    await send({"type": "http.response.body", "body": data})


async def _wait_disconnect(receive: Receive) -> None:
    while True:
        message = await receive()
        if message["type"] == "http.disconnect":
            return
