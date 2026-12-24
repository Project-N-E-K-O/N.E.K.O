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

"""ZCode as an agent that speaks ACP: what stands between the driver and ZCode's own ``app-server``.

ZCode has no ACP of its own. Its desktop app drives it over ``zcode
app-server --stdio``: requests, answers and notifications, one JSON object a
line, much like JSON-RPC, except that a message which says ``jsonrpc`` is
refused, and that nothing has to be said first. ``translated`` is given that
process as it is started, and has its input and output speak ACP v1 instead,
so that ``driver.py`` needs nothing of ZCode. It is done on threads of the
host: a packaged build has no Python to run a process of its own with.

Written from ZCode 4.2.0 as published (Apache-2.0, ``zai-org/ZCode`` at
``82a618d43999f50b22115cfba5d602ec2c6b9e8b``: ``packages/shared/src/zcode-protocol/index.ts``,
``apps/zcode-cli/packages/bootstrap/src/zcode-protocol/``) on 2026-12-24. Not
tried on a real computer. What an ACP agent over it has to look out for (a
question that is asked again until it is answered, the end of a turn, a turn
of its own after something ended in the background) was learned from the
documents of ``william0wang/zcode-acp`` (Apache-2.0); none of its code is here.

**What it may do.** A session is begun in ZCode's mode ``build``, which asks
before a file is written and before a command that is not known to only read,
and one that is taken up is put into it before anything is sent. No mode that
asks less can be set through here. What it asks about goes to the driver.

**What has no place in ACP.** A question with answers to choose from, and one
a service asks (``interaction/requestUserInput``), is answered as not
answered, with the reason. Leaving its plan mode is asked for as a change of
mode: it goes back to ``build``. Anything else ZCode asks of its host (a
browser, a credential) is refused as unknown, as it is by an older host.

**Signing in.** Over ``app-server`` ZCode uses models with an API key in its
settings. For an account that was signed in to (a coding plan), it asks its
host for what goes with each request, and only its own desktop app can give
that: such a session is refused as not signed in. No sign-in is read here.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
import threading
import time
import uuid
from collections.abc import Callable, Iterable, Iterator, Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

APP_SERVER = ("app-server", "--stdio")
# The mode that asks before it writes or runs anything (``permission/service.ts``, ``checkBuildMode``).
CAREFUL_MODE = "build"
# What can be set through here: ``plan`` writes nothing at all. The others ask less.
_MODES = {CAREFUL_MODE: "Build", "plan": "Plan"}

# What ZCode answers with, besides the codes of JSON-RPC: no such session (or not one that is up), something is
# under way in it, and no model that can be used.
SESSION_UNAVAILABLE = -32004
BUSY = -32010
NO_MODEL = -32031
AUTH_REQUIRED = -32000
RESOURCE_NOT_FOUND = -32002
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603
# As ACP has them. That it does not know a parameter says nothing of the session: the driver takes ``INVALID_PARAMS``
# for a session that is gone.
_AS_ACP = {
    SESSION_UNAVAILABLE: RESOURCE_NOT_FOUND, NO_MODEL: AUTH_REQUIRED, INVALID_PARAMS: INTERNAL_ERROR,
}

# How long a prompt waits for a turn ZCode began itself (it tells of something that ended in the background), and how
# often it asks meanwhile, in seconds.
_BUSY_SECONDS = 180.0
_BUSY_RETRY_SECONDS = 1.0
# A turn ends twice: with how it ended, and with the session being free again. Where the second is not told, how
# long it has to be quiet, in seconds.
_SETTLE_SECONDS = 30.0
# How long ZCode has to go once its input ends. It gives itself 1.5 seconds.
_EXIT_SECONDS = 2.5
_PAGE = 200
_LISTED = 1000
# A call of a tool of a service may wait for the user: the host answers well before.
_SERVICE_TIMEOUT_MS = 600_000
_CREATE_NO_WINDOW = 0x08000000

_NO_MODEL = (
    "ZCode has no model it can use here. Driven by another program it uses models with an API key in its settings only; "
    "an account signed in to in its desktop app is used by that app alone"
)
_NOT_ANSWERED = "Nobody can be shown this question here. Go on with what you know, or say in your reply what you need to know."

_KINDS = {
    "Read": "read", "Glob": "search", "Grep": "search", "Edit": "edit", "Write": "edit", "ApplyPatch": "edit",
    "Bash": "execute", "WebFetch": "fetch", "WebSearch": "fetch", "Agent": "think",
    "EnterPlanMode": "switch_mode", "ExitPlanMode": "switch_mode",
}
_PATCHED = re.compile(r"^\*\*\* (?:Add File|Update File|Delete File|Move to): (.+?)\s*$", re.MULTILINE)
_EXIT_CODE = re.compile(r"Exit code (\d+)\b")


class Refused(Exception):
    """A request came to nothing: with the code and the words of whoever refused it."""

    def __init__(self, code: int, message: str, data: Any = None) -> None:
        self.code, self.message, self.data = code, message or "it did not say why", data
        super().__init__(self.message)


def _of(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _word(value: Any) -> str:
    return value if isinstance(value, str) else ""


# -- the two ends -------------------------------------------------------------


class _Answer:
    def __init__(self) -> None:
        self.there = threading.Event()
        self.result: Any = None
        self.refused: Refused | None = None

    def settle(self, result: Any = None, refused: Refused | None = None) -> None:
        self.result, self.refused = result, refused
        self.there.set()

    @property
    def taken(self) -> bool:
        return self.there.is_set() and self.refused is None

    def wait(self) -> Any:
        self.there.wait()
        if self.refused is not None:
            raise self.refused
        return self.result


class _End:
    """What is written to one side, and what it was asked and has not answered."""

    def __init__(self, output: Any, *, says_jsonrpc: bool) -> None:
        self._output = output
        self._says = {"jsonrpc": "2.0"} if says_jsonrpc else {}
        self._lock = threading.Lock()
        self._asked: dict[int, _Answer] = {}
        self._count = 0
        self._gone: Refused | None = None

    def send(self, message: Mapping[str, Any]) -> None:
        line = json.dumps({**self._says, **message}, separators=(",", ":")).encode("ascii") + b"\n"
        with self._lock:
            try:
                self._output.write(line)
                self._output.flush()
            except (OSError, ValueError):
                # It is gone: whoever reads what it says notices.
                pass

    def tell(self, method: str, params: Mapping[str, Any]) -> None:
        self.send({"method": method, "params": params})

    def begin(self, method: str, params: Mapping[str, Any], answer: _Answer | None = None) -> _Answer:
        """Send a request; ``answer`` is where what it is answered with goes, if somebody else has to see that too."""
        answer = answer or _Answer()
        with self._lock:
            self._count += 1
            number, gone = self._count, self._gone
            if gone is None:
                self._asked[number] = answer
        if gone is not None:
            answer.settle(refused=gone)
        else:
            self.send({"id": number, "method": method, "params": params})
        return answer

    def ask(self, method: str, params: Mapping[str, Any]) -> Any:
        """Send a request, wait for its answer and return it; raises ``Refused``."""
        return self.begin(method, params).wait()

    @property
    def gone(self) -> Refused | None:
        """Why nothing is answered any more; None while it is."""
        return self._gone

    def settle(self, message: Mapping[str, Any]) -> None:
        """Take the answer to a request."""
        number = message.get("id")
        with self._lock:
            answer = self._asked.pop(number, None) if type(number) is int else None
        if answer is None:
            return
        error = message.get("error")
        if isinstance(error, dict):
            code = error.get("code")
            answer.settle(refused=Refused(
                code if type(code) is int else INTERNAL_ERROR, str(error.get("message") or ""), error.get("data"),
            ))
        else:
            answer.settle(message.get("result"))

    def end(self, why: Refused) -> None:
        """Nothing more is answered: what waits is told so, and what is asked from now on."""
        with self._lock:
            self._gone = why
            waiting, self._asked = list(self._asked.values()), {}
        for answer in waiting:
            answer.settle(refused=why)


def _messages(lines: Iterable[bytes]) -> Iterator[dict[str, Any]]:
    try:
        for raw in lines:
            try:
                message = json.loads(raw.decode("utf-8", "replace"))
            except ValueError:
                continue
            if isinstance(message, dict):
                yield message
    except (OSError, ValueError):
        # Closed while it was read: the end of it all the same.
        return


# -- what ZCode tells, as ACP has it ------------------------------------------


def exit_code_of(tool: str, text: str) -> int | None:
    """Return the exit code of a command that failed, which ZCode says in what it gives back and nowhere else."""
    found = _EXIT_CODE.match(text) if tool == "Bash" else None
    return int(found[1]) if found else None


def _text_block(text: str) -> dict[str, Any]:
    return {"type": "content", "content": {"type": "text", "text": text}}


def _locations(tool: str, given: Mapping[str, Any], cwd: str) -> list[dict[str, Any]]:
    if _KINDS.get(tool) not in ("read", "search", "edit"):
        # What a tool of a service calls a path is its own business: the host goes by what is said here.
        return []
    paths = [_word(given.get("file_path")), _word(given.get("path"))]
    if tool == "ApplyPatch":
        paths = _PATCHED.findall(_word(given.get("patch_text")))
    if tool in ("Glob", "Grep") and not any(paths):
        paths = [cwd]
    return [{"path": path} for path in paths if path]


def _call(call_id: str, tool: str, given: Any, cwd: str) -> dict[str, Any]:
    """What a call is, the same for its announcement and for a question about it."""
    called = _of(given)
    command = _word(called.get("command")) if tool == "Bash" else ""
    about = command or _word(called.get("file_path")) or _word(called.get("description")) or _word(called.get("pattern"))
    title = command or (f"{tool} {about}" if about else tool)
    return {
        "toolCallId": call_id, "name": tool, "title": title[:500], "kind": _KINDS.get(tool, "other"),
        "locations": _locations(tool, called, cwd), **({"rawInput": given} if given is not None else {}),
    }


def _changed(display: Any) -> dict[str, Any] | None:
    """The change of a file as ZCode shows it (``file_diff``: hunks with their lines), as ACP's ``diff`` block."""
    display = _of(display)
    path, hunks = _word(display.get("filePath")), display.get("structuredPatch")
    if display.get("kind") != "file_diff" or not path or not isinstance(hunks, list):
        return None
    before, after = [], []
    for hunk in hunks:
        lines = _of(hunk).get("lines")
        for line in lines if isinstance(lines, list) else []:
            if not isinstance(line, str) or line.startswith("\\"):
                continue
            if not line.startswith("+"):
                before.append(line[1:])
            if not line.startswith("-"):
                after.append(line[1:])
    new = "\n".join(after) + ("\n" if after else "")
    return {"type": "diff", "path": path, "oldText": "\n".join(before) + "\n" if before else None, "newText": new}


def _ended(call_id: str, tool: str, *, text: str, failed: bool, display: Any = None) -> dict[str, Any]:
    change = _changed(display)
    code = exit_code_of(tool, text)
    return {
        "sessionUpdate": "tool_call_update", "toolCallId": call_id, "status": "failed" if failed else "completed",
        "content": [*([change] if change is not None else []), *([_text_block(text)] if text else [])],
        **({"rawOutput": {"exitCode": code}} if code is not None else {}),
    }


def _plan(given: Any) -> dict[str, Any] | None:
    todos = _of(given).get("todos")
    if not isinstance(todos, list):
        return None
    return {"sessionUpdate": "plan", "entries": [
        {
            "content": _word(todo.get("content")), "status": _word(todo.get("status")) or "pending",
            "priority": _word(todo.get("priority")) or "medium",
        }
        for todo in todos if isinstance(todo, dict) and _word(todo.get("content"))
    ]}


def _chunk(kind: str, text: str, message_id: str) -> dict[str, Any]:
    return {
        "sessionUpdate": kind, "content": {"type": "text", "text": text}, **({"messageId": message_id} if message_id else {}),
    }


def _history(message: Mapping[str, Any], cwd: str) -> Iterator[dict[str, Any]]:
    """What was said and done in one message on record, as the updates it would have been."""
    info = _of(message.get("info"))
    said_by_user = info.get("role") == "user"
    parts = message.get("parts")
    for part in parts if isinstance(parts, list) else []:
        part = _of(part)
        kind, text = part.get("type"), _word(part.get("text"))
        if kind == "text" and text and not part.get("synthetic") and not part.get("ignored"):
            yield _chunk(
                "user_message_chunk" if said_by_user else "agent_message_chunk", text,
                _word(info.get("messageId") if said_by_user else part.get("partId")),
            )
        elif kind == "reasoning" and text:
            yield _chunk("agent_thought_chunk", text, "")
        elif kind == "tool" and _word(part.get("callId")):
            tool, state = _word(part.get("tool")) or "tool", _of(part.get("state"))
            plan = _plan(state.get("input")) if tool == "TodoWrite" else None
            if plan is not None:
                yield plan
                continue
            yield {"sessionUpdate": "tool_call", "status": "pending", **_call(part["callId"], tool, state.get("input"), cwd)}
            if state.get("status") in ("completed", "error"):
                metadata = _of(state.get("metadata"))
                yield _ended(
                    part["callId"], tool, text=_word(state.get("output")) or _word(state.get("error")),
                    failed=state["status"] == "error" or metadata.get("providerIsError") is True,
                    display=metadata.get("display"),
                )


def _said(blocks: Any) -> tuple[str, list[dict[str, Any]]]:
    """The text of a prompt, and the pictures with it as ZCode takes them."""
    texts, pictures = [], []
    for block in blocks if isinstance(blocks, list) else []:
        block = _of(block)
        kind = block.get("type")
        if kind == "text":
            texts.append(_word(block.get("text")))
        elif kind == "image" and _word(block.get("data")):
            mime = _word(block.get("mimeType")) or "image/png"
            pictures.append({
                "kind": "image", "filename": f"picture-{len(pictures) + 1}.{mime.rpartition('/')[2]}", "mimeType": mime,
                "dataBase64": block["data"],
            })
        elif kind == "resource_link":
            texts.append(_word(block.get("uri")))
        elif kind == "resource":
            texts.append(_word(_of(block.get("resource")).get("text")))
    return "\n\n".join(text for text in texts if text), pictures


def _pairs(value: Any) -> list[dict[str, str]]:
    return [
        {"name": _word(pair.get("name")), "value": _word(pair.get("value"))}
        for pair in (value if isinstance(value, list) else []) if isinstance(pair, dict) and _word(pair.get("name"))
    ]


def _services(servers: Any) -> dict[str, Any]:
    """The MCP servers of a session as ZCode takes them; given any, it leaves out those of its own settings."""
    taken = []
    for server in servers if isinstance(servers, list) else []:
        server = _of(server)
        if not _word(server.get("name")):
            continue
        common = {"name": server["name"], "timeoutMs": _SERVICE_TIMEOUT_MS}
        if _word(server.get("command")):
            args = server.get("args")
            taken.append({
                **common, "command": server["command"], "env": _pairs(server.get("env")),
                "args": [str(arg) for arg in args] if isinstance(args, list) else [],
            })
        elif server.get("type") in ("http", "sse") and _word(server.get("url")):
            taken.append({**common, "type": server["type"], "url": server["url"], "headers": _pairs(server.get("headers"))})
    return {"mcpServers": taken} if taken else {}


def _failure(error: Any) -> Refused:
    """Why a turn failed (``turn.failed``, or the last error of a session), as the error a prompt is answered with."""
    error = _of(error)
    message = _word(error.get("message")) or _word(error.get("detail")) or "the turn failed"
    status = _of(error.get("attribution")).get("statusCode")
    if status in (401, 403) or _NO_MODEL in message:
        return Refused(AUTH_REQUIRED, message)
    if status in (402, 429):
        return Refused(INTERNAL_ERROR, f"a limit of its account is reached: {message}")
    return Refused(INTERNAL_ERROR, message)


def _choice(option: Mapping[str, Any]) -> str:
    """The kind an answer ZCode offers to a question of permission is of, in ACP; what is not known allows for good."""
    kind, response = _word(option.get("kind")), _of(option.get("response"))
    if kind.startswith(("deny", "reject")) or response.get("decision") == "deny":
        return "reject_always" if kind.endswith("_always") else "reject_once"
    return "allow_once" if kind == "allow_once" else "allow_always"


# -- the sessions ---------------------------------------------------------------


class _Turn:
    def __init__(self) -> None:
        self.input_id = str(uuid.uuid4())
        self.handed = _Answer()
        self.stopped = threading.Event()
        # The session is free again.
        self.over = threading.Event()
        # What ZCode is at is this prompt, and not a turn it began by itself.
        self.begun = False
        self.result: dict[str, Any] | None = None
        self.error: Any = None
        # The prompt was carried out, as ZCode says of the session once it is free.
        self.done = False
        self.spoke = False


class _Session:
    def __init__(self, session_id: str, cwd: str, mode: str) -> None:
        self.id, self.cwd, self.mode = session_id, cwd, mode
        self.lock = threading.Lock()
        self.turn: _Turn | None = None
        # The calls that were told of and are not over, by id: the tool, and what it was given.
        self.calls: dict[str, tuple[str, Any]] = {}
        # Those that are over since the last prompt: ZCode may still speak of one.
        self.ended: set[str] = set()
        self.heard = time.monotonic()


class Bridge:
    def __init__(self, host: _End, zcode: _End) -> None:
        self.host, self.zcode = host, zcode
        self._sessions: dict[str, _Session] = {}
        # The questions that are with the host already: ZCode asks each again until it is answered.
        self._questions: set[str] = set()
        # Whether what it asks about how a session is to run is answered with what its schema may not know yet.
        self._foreground = True
        self._methods: dict[str, Callable[[dict[str, Any]], Any]] = {
            "initialize": self._initialize, "session/new": self._new, "session/resume": self._resume,
            "session/load": self._load, "session/list": self._list, "session/close": self._close,
            "session/set_mode": self._set_mode, "session/prompt": self._prompt,
        }
        self._wanted: dict[str, Callable[[dict[str, Any]], Any]] = {
            "interaction/requestPermission": self._permission,
            "interaction/requestUserInput": self._question,
            "interaction/requestProviderRuntimeHeaders": lambda _params: {"headersApplied": False, "errorMessage": _NO_MODEL},
            "session/requestRuntimePreferences": self._preferences,
            "session/readReplyLanguage": lambda _params: {"language": None},
        }

    # -- the driver speaks ---------------------------------------------------

    def heard_host(self, message: dict[str, Any]) -> None:
        method = message.get("method")
        if not isinstance(method, str):
            self.host.settle(message)
        elif "id" in message:
            self._serve(self.host, message, self._methods.get(method))
        elif method == "session/cancel":
            threading.Thread(target=self._cancel, args=(_of(message.get("params")),), daemon=True).start()

    def _serve(self, side: _End, message: dict[str, Any], does: Callable[[dict[str, Any]], Any] | None) -> None:
        """Answer a request on a thread of its own: another may come, and be needed, before it is answered."""

        def answer() -> None:
            try:
                if does is None:
                    raise Refused(METHOD_NOT_FOUND, f"{message['method']} is not supported")
                result = does(_of(message.get("params")))
            except Refused as refused:
                code, why = refused.code, refused.message
                if side is self.host:
                    why = f"{_NO_MODEL}: {why}" if code == NO_MODEL and _NO_MODEL not in why else why
                    code = _AS_ACP.get(code, code)
                side.send({"id": message["id"], "error": {"code": code, "message": why}})
            except Exception as exc:  # noqa: BLE001 - told to whoever asked
                side.send({"id": message["id"], "error": {"code": INTERNAL_ERROR, "message": f"{type(exc).__name__}: {exc}"}})
            else:
                if result is not _UNANSWERED:
                    side.send({"id": message["id"], "result": result})

        threading.Thread(target=answer, daemon=True).start()

    def _initialize(self, params: dict[str, Any]) -> dict[str, Any]:
        del params
        try:
            # It is up once it answers: it opens its database first.
            self.zcode.ask("runtime/capabilities", {})
        except Refused as refused:
            if refused.code != METHOD_NOT_FOUND:
                raise
        return {
            "protocolVersion": 1,
            "agentInfo": {"name": "zcode", "title": "ZCode", "version": ""},
            "agentCapabilities": {
                "loadSession": True,
                "promptCapabilities": {"image": True},
                "mcpCapabilities": {"http": False, "sse": False},
                "sessionCapabilities": {"list": {}, "resume": {}, "close": {}},
            },
            "authMethods": [],
        }

    def _begin(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        """Create a session or take one up; again, where ZCode does not know a preference it was given meanwhile."""
        try:
            return _of(self.zcode.ask(method, params))
        except Refused as refused:
            if not self._foreground or _FOREGROUND not in refused.message:
                raise
            self._foreground = False
            return _of(self.zcode.ask(method, params))

    def _opened(self, answer: dict[str, Any], session_id: str, cwd: str) -> _Session:
        """Have a session ZCode has up: careful, and heard from."""
        told, settings = _of(answer.get("session")), _of(answer.get("settings"))
        session_id = _word(told.get("sessionId")) or session_id
        if not session_id:
            raise Refused(INTERNAL_ERROR, "ZCode began a session without an id")
        models = _of(settings.get("model"))
        session = _Session(
            session_id, _word(_of(told.get("workspace")).get("workspacePath")) or cwd,
            _word(_of(settings.get("mode")).get("current")),
        )
        try:
            if models.get("available") == [] and not models.get("current"):
                raise Refused(NO_MODEL, _NO_MODEL)
            if session.mode != CAREFUL_MODE:
                # Not for one begun here: it also makes the mode the one the project's next sessions begin in.
                self.zcode.ask("session/setMode", {"sessionId": session_id, "mode": CAREFUL_MODE})
                session.mode = CAREFUL_MODE
            self._sessions[session_id] = session
            self.zcode.ask("session/subscribe", {"sessionId": session_id, "deliveryKind": "desktop-continuous"})
        except Refused:
            self._sessions.pop(session_id, None)
            self.zcode.begin("session/close", {"sessionId": session_id})
            raise
        return session

    @staticmethod
    def _modes(session: _Session) -> dict[str, Any]:
        return {"modes": {
            "currentModeId": session.mode, "availableModes": [{"id": mode, "name": name} for mode, name in _MODES.items()],
        }}

    def _new(self, params: dict[str, Any]) -> dict[str, Any]:
        cwd = _word(params.get("cwd")) or os.getcwd()
        answer = self._begin("session/create", {
            "workspace": {"workspacePath": cwd, "workspaceKey": cwd}, "mode": CAREFUL_MODE,
            # On record with the first thing said to it, so that one nothing was said to leaves nothing behind;
            # and no request to a model of its own for a title.
            "persistence": "deferred", "titleGenerationEnabled": False, **_services(params.get("mcpServers")),
        })
        session = self._opened(answer, "", cwd)
        return {"sessionId": session.id, **self._modes(session)}

    def _take_up(self, params: dict[str, Any]) -> _Session:
        session_id = _word(params.get("sessionId"))
        # Its folder is not said: it goes on in the one it has on record.
        answer = self._begin("session/resume", {"sessionId": session_id, **_services(params.get("mcpServers"))})
        return self._opened(answer, session_id, _word(params.get("cwd")))

    def _resume(self, params: dict[str, Any]) -> dict[str, Any]:
        return self._modes(self._take_up(params))

    def _load(self, params: dict[str, Any]) -> dict[str, Any]:
        session = self._take_up(params)
        after = ""
        while True:
            answer = self.zcode.ask("session/messages", {
                "sessionId": session.id, "direction": "forward", "limit": _PAGE, **({"afterMessageId": after} if after else {}),
            })
            page = [_of(message) for message in _of(answer).get("messages") or []]
            for message in page:
                told = _of(_of(message.get("info")).get("time")).get("created")
                for update in _history(message, session.cwd):
                    self._update(session, {**update, **({"_meta": {"timestamp": told}} if isinstance(told, (int, float)) else {})})
            last = _word(_of(page[-1].get("info")).get("messageId")) if page else ""
            if len(page) < _PAGE or not last or last == after:
                return self._modes(session)
            after = last

    def _list(self, params: dict[str, Any]) -> dict[str, Any]:
        def same(path: str) -> str:
            return os.path.normcase(os.path.normpath(path))

        cwd = _word(params.get("cwd"))
        rows = []
        for item in _of(self.zcode.ask("session/list", {"limit": _LISTED})).get("sessions") or []:
            item = _of(item)
            folder = _word(_of(item.get("workspace")).get("workspacePath"))
            if not _word(item.get("sessionId")) or (cwd and same(folder) != same(cwd)):
                continue
            row = {"sessionId": item["sessionId"], "cwd": folder, "title": _word(item.get("title"))}
            try:
                row["updatedAt"] = datetime.fromtimestamp(item["updatedAt"] / 1000, timezone.utc).isoformat()
            except (KeyError, TypeError, ValueError, OverflowError, OSError):
                # When it was used last is not told, or not as a time.
                pass
            rows.append(row)
        return {"sessions": rows}

    def _known(self, params: Mapping[str, Any]) -> _Session:
        session = self._sessions.get(_word(params.get("sessionId")))
        if session is None:
            raise Refused(SESSION_UNAVAILABLE, "there is no such session")
        return session

    def _close(self, params: dict[str, Any]) -> dict[str, Any]:
        session = self._known(params)
        self._sessions.pop(session.id, None)
        try:
            self.zcode.ask("session/close", {"sessionId": session.id})
        except Refused as refused:
            if refused.code != SESSION_UNAVAILABLE:
                raise
        return {}

    def _set_mode(self, params: dict[str, Any]) -> dict[str, Any]:
        session, mode = self._known(params), _word(params.get("modeId"))
        if mode not in _MODES:
            raise Refused(INTERNAL_ERROR, f"{mode} is not a mode that can be set here")
        if mode != session.mode:
            self.zcode.ask("session/setMode", {"sessionId": session.id, "mode": mode})
            session.mode = mode
        return {}

    # -- a turn ----------------------------------------------------------------

    def _prompt(self, params: dict[str, Any]) -> dict[str, Any]:
        session, turn = self._known(params), _Turn()
        with session.lock:
            if session.turn is not None:
                raise Refused(BUSY, "a prompt is under way in this session")
            session.turn = turn
            session.calls.clear()
            session.ended.clear()
        try:
            if self._sent(session, turn, *_said(params.get("prompt"))):
                while not turn.over.wait(1.0):
                    if self.zcode.gone is not None:
                        # It ended after it took the prompt: no word of the turn's end comes any more.
                        raise self.zcode.gone
                    told = turn.result is not None or turn.error is not None
                    if told and time.monotonic() - session.heard > _SETTLE_SECONDS:
                        break
            return {"stopReason": self._how_it_ended(session, turn)}
        finally:
            session.turn = None

    def _sent(self, session: _Session, turn: _Turn, text: str, pictures: list[dict[str, Any]]) -> bool:
        """Hand a prompt over; returns whether it was, before it was stopped."""
        until = time.monotonic() + _BUSY_SECONDS
        while True:
            with session.lock:
                # Stopped after this is stopped in ZCode: what stops it is sent after it.
                if turn.stopped.is_set():
                    return False
                turn.handed = _Answer()
                self.zcode.begin("session/send", {
                    "sessionId": session.id, "content": text, "inputId": turn.input_id,
                    **({"attachments": pictures} if pictures else {}),
                }, turn.handed)
            try:
                turn.handed.wait()
                return True
            except Refused as refused:
                if refused.code != BUSY or refused.data is not None or time.monotonic() > until:
                    raise
            turn.stopped.wait(_BUSY_RETRY_SECONDS)

    def _how_it_ended(self, session: _Session, turn: _Turn) -> str:
        if turn.stopped.is_set():
            return "cancelled"
        if turn.error is None and turn.result is None:
            if turn.done:
                return "end_turn"
            # It ended before it began: why is said of the session only.
            read = _of(self.zcode.ask("session/read", {"sessionId": session.id, "messageLimit": 1}))
            turn.error = _of(read.get("projection")).get("lastError") or {}
        if turn.error is not None:
            raise _failure(turn.error)
        result = _of(turn.result)
        reply, kind = _word(result.get("response")), result.get("resultType")
        if kind == "error_during_execution":
            raise Refused(INTERNAL_ERROR, reply or "the turn failed")
        if reply and not turn.spoke:
            self._update(session, _chunk("agent_message_chunk", reply, ""))
        if kind == "cancelled":
            return "cancelled"
        return "max_turn_requests" if _word(kind).startswith("error_max") else "end_turn"

    def _cancel(self, params: dict[str, Any]) -> None:
        session = self._sessions.get(_word(params.get("sessionId")))
        if session is None:
            return
        with session.lock:
            if session.turn is not None:
                session.turn.stopped.set()
            self.zcode.begin("session/stop", {"sessionId": session.id})

    # -- ZCode speaks ------------------------------------------------------------

    def heard_zcode(self, message: dict[str, Any]) -> None:
        method = message.get("method")
        if not isinstance(method, str):
            self.zcode.settle(message)
        elif "id" in message:
            self._serve(self.zcode, message, self._wanted.get(method))
        else:
            params = _of(message.get("params"))
            session = self._sessions.get(_word(params.get("sessionId")))
            if session is None:
                return
            session.heard = time.monotonic()
            if method == "session/event":
                self._event(session, _word(params.get("type")), _of(params.get("payload")))
            elif method == "state.updated" and params.get("reason") in ("prompt_completed", "prompt_failed"):
                turn = session.turn
                # Before ZCode took the prompt, this is of a turn it began by itself.
                if turn is not None and turn.handed.taken:
                    turn.done = params["reason"] == "prompt_completed"
                    turn.over.set()

    def _update(self, session: _Session, update: dict[str, Any]) -> None:
        self.host.tell("session/update", {"sessionId": session.id, "update": update})

    def _event(self, session: _Session, kind: str, said: dict[str, Any]) -> None:
        turn = session.turn
        if kind == "model.streaming":
            self._streamed(session, said)
        elif kind == "tool.updated":
            self._tool(session, said)
        elif kind == "permission.resolved" and said.get("decision") == "deny":
            # Nothing more may be said of a call that was not allowed.
            self._over(session, _word(said.get("toolCallId")), text=_word(said.get("reason")), failed=True)
        elif kind == "turn.started" and turn is not None:
            turn.begun = said.get("inputId") == turn.input_id
        elif kind in ("turn.completed", "turn.failed") and turn is not None:
            if said.get("inputId") == turn.input_id or (turn.begun and said.get("inputId") is None):
                turn.result = said if kind == "turn.completed" else None
                turn.error = (said.get("error") or {}) if kind == "turn.failed" else None
        elif kind == "session.updated" and _word(said.get("mode")) and "previousMode" in said:
            session.mode = "plan" if said.get("planEnabled") is True else said["mode"]
            self._update(session, {"sessionUpdate": "current_mode_update", "currentModeId": session.mode})

    def _streamed(self, session: _Session, said: dict[str, Any]) -> None:
        kind, text = said.get("kind"), _word(said.get("delta"))
        if kind == "text_delta" and text:
            if session.turn is not None:
                session.turn.spoke = True
            message_id = _word(said.get("partId")) or _word(said.get("assistantMessageId"))
            self._update(session, _chunk("agent_message_chunk", text, message_id))
        elif kind == "reasoning_delta" and text:
            self._update(session, _chunk("agent_thought_chunk", text, ""))
        elif kind == "tool_call":
            # With what it is given, whole; ``scheduled`` leaves that out then.
            self._told_of(session, _word(said.get("toolCallId")), _word(said.get("toolName")), said.get("input"))

    def _told_of(self, session: _Session, call_id: str, tool: str, given: Any) -> None:
        if not call_id or not tool or call_id in session.calls or call_id in session.ended:
            return
        session.calls[call_id] = (tool, given)
        plan = _plan(given) if tool == "TodoWrite" else None
        self._update(session, plan if plan is not None else {
            "sessionUpdate": "tool_call", "status": "pending", **_call(call_id, tool, given, session.cwd),
        })

    def _tool(self, session: _Session, said: dict[str, Any]) -> None:
        kind, call_id = said.get("kind"), _word(said.get("toolCallId"))
        if kind == "scheduled" or (call_id and call_id not in session.calls and _word(said.get("toolName"))):
            self._told_of(session, call_id, _word(said.get("toolName")), said.get("input"))
        if call_id not in session.calls or session.calls[call_id][0] == "TodoWrite":
            return
        if kind == "started":
            self._update(session, {"sessionUpdate": "tool_call_update", "toolCallId": call_id, "status": "in_progress"})
        elif kind == "progress":
            preview = _of(said.get("outputPreview"))
            text = _word(preview.get("fullText")) or _word(preview.get("text")) or _word(said.get("stdoutTail"))
            if text:
                self._update(session, {
                    "sessionUpdate": "tool_call_update", "toolCallId": call_id, "status": "in_progress",
                    "content": [_text_block(text)],
                })
        elif kind == "result":
            result = _of(said.get("result"))
            text = _word(result.get("content")) or _word(_of(result.get("error")).get("message"))
            self._over(session, call_id, text=text, failed=result.get("success") is False, display=result.get("display"))
        elif kind == "error":
            self._over(session, call_id, text=_word(_of(said.get("error")).get("message")), failed=True)

    def _over(self, session: _Session, call_id: str, *, text: str, failed: bool, display: Any = None) -> None:
        call = session.calls.pop(call_id, None)
        session.ended.add(call_id)
        if call is not None and call[0] != "TodoWrite":
            self._update(session, _ended(call_id, call[0], text=text, failed=failed, display=display))

    # -- ZCode asks ----------------------------------------------------------------

    def _asked_by(self, params: Mapping[str, Any]) -> _Session | None:
        """The session a question is of; one of a helper of its own is of the session that started it."""
        started_by = _of(params.get("origin")).get("parentSessionId")
        return self._sessions.get(_word(params.get("sessionId"))) or self._sessions.get(_word(started_by))

    def _again(self, params: Mapping[str, Any]) -> bool:
        """Whether a question is one that was asked before: the first is answered, which settles them all."""
        question = _word(params.get("requestId"))
        if not question or question not in self._questions:
            self._questions.add(question)
            return False
        return True

    def _chosen(self, session: _Session, call: dict[str, Any], options: list[dict[str, Any]]) -> str | None:
        """Ask the host, and return the id of the option it chose; None for none."""
        try:
            answer = self.host.ask("session/request_permission", {"sessionId": session.id, "toolCall": call, "options": options})
        except Refused:
            return None
        outcome = _of(_of(answer).get("outcome"))
        return _word(outcome.get("optionId")) if outcome.get("outcome") == "selected" else None

    def _permission(self, params: dict[str, Any]) -> Any:
        if self._again(params):
            return _UNANSWERED
        session = self._asked_by(params)
        offered = [_of(option) for option in params.get("options") or [] if _word(_of(option).get("optionId"))]
        chosen = None
        if session is not None:
            call_id, tool = _word(params.get("toolCallId")), _word(params.get("toolName"))
            known = session.calls.get(call_id, (tool, None))
            given = params["input"] if params.get("input") is not None else known[1]
            chosen = self._chosen(session, {**_call(call_id, tool or known[0], given, session.cwd), "status": "pending"}, [
                {"optionId": option["optionId"], "name": _word(option.get("name")) or option["optionId"], "kind": _choice(option)}
                for option in offered
            ])
        for option in offered:
            if option["optionId"] == chosen:
                allows = _choice(option).startswith("allow")
                # What goes with the option is what it is answered with, as it is.
                return _of(option.get("response")) or {"decision": "allow" if allows else "deny"}
        return {"decision": "deny"}

    def _question(self, params: dict[str, Any]) -> Any:
        if self._again(params):
            return _UNANSWERED
        session = self._asked_by(params)
        if session is None or _of(params.get("schema")).get("interaction") != "plan_approval":
            return {"action": "decline", "reason": _NOT_ANSWERED}
        call = _call(_word(params.get("toolCallId")), "ExitPlanMode", params.get("input"), session.cwd)
        chosen = self._chosen(session, call, [
            {"optionId": "approve", "name": "Approve", "kind": "allow_once"},
            {"optionId": "decline", "name": "Keep planning", "kind": "reject_once"},
        ])
        return {"action": "accept", "content": {"answer": "approve"}} if chosen == "approve" else {"action": "decline"}

    def _preferences(self, params: dict[str, Any]) -> dict[str, Any]:
        """How a session is to run, as where no host says it, but that it waits for its helpers.

        By itself it goes on without them, and tells what they found in a turn of its own later on, when whoever
        gave it the work takes it for done.
        """
        del params
        if not self._foreground:
            raise Refused(METHOD_NOT_FOUND, "session/requestRuntimePreferences is not supported")
        return {"nativeSearchEnhancementsEnabled": True, _FOREGROUND: False}


_FOREGROUND = "agentAlwaysBackgroundEnabled"
# A request that is not answered at all.
_UNANSWERED = object()


def translated(process: "subprocess.Popen[bytes]") -> None:
    """Have a ZCode that was just started (with ``APP_SERVER``) speak ACP on its pipes: they are replaced by this one's.

    What is written to ``process.stdin`` from here on and read from
    ``process.stdout`` is ACP. It ends as the process does: its input closed,
    ZCode's is; ZCode gone, whoever waits for an answer is told so, and the
    output ends.
    """
    theirs_in, theirs_out = process.stdin, process.stdout
    assert theirs_in is not None and theirs_out is not None
    asked, asks = os.pipe()
    told, tells = os.pipe()
    process.stdin, process.stdout = os.fdopen(asks, "wb"), os.fdopen(told, "rb")
    output, source = os.fdopen(tells, "wb"), os.fdopen(asked, "rb")
    host = _End(output, says_jsonrpc=True)
    zcode = _End(theirs_in, says_jsonrpc=False)
    bridge = Bridge(host, zcode)

    def listen() -> None:
        with contextlib.suppress(OSError, ValueError):
            for message in _messages(theirs_out):
                bridge.heard_zcode(message)
        zcode.end(Refused(INTERNAL_ERROR, "ZCode ended by itself"))
        # Nor does anybody need what the user is asked for it any more.
        host.end(Refused(INTERNAL_ERROR, "ZCode ended by itself"))
        # What waited for it is told first; the end of the output is what the driver takes for the agent's.
        time.sleep(0.5)
        with contextlib.suppress(OSError, ValueError):
            output.close()
        # And what is said to it ends, which ``serve`` waits for: whoever has the process may keep it for long.
        with contextlib.suppress(OSError, ValueError):
            if process.stdin is not None:
                process.stdin.close()

    def serve() -> None:
        with contextlib.suppress(OSError, ValueError):
            for message in _messages(source):
                bridge.heard_host(message)
        # Whoever waits for what the user says is told that nobody will.
        host.end(Refused(INTERNAL_ERROR, "the host is gone"))
        with contextlib.suppress(OSError, ValueError):
            theirs_in.close()
        source.close()

    threading.Thread(target=listen, name="zcode-says", daemon=True).start()
    threading.Thread(target=serve, name="zcode-is-told", daemon=True).start()
