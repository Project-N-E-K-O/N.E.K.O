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

"""ZCode: its own ``app-server``, which its desktop app drives it over (``zcode app-server --stdio``).

Written from ZCode 4.2.0 as published (Apache-2.0, ``zai-org/ZCode`` at
``82a618d43999f50b22115cfba5d602ec2c6b9e8b``) on 2026-12-24, not tried on a
real computer: ``packages/shared/src/zcode-protocol/index.ts`` and
``zcode-protocol-legacy-types.ts`` say what is asked and told,
``bootstrap/src/zcode-protocol/transport.ts`` and ``server-operations.ts`` how.

Its messages are those of JSON-RPC, one a line, without ``jsonrpc``: one that
has it is refused, and not by its id. Nothing has to be said first. Listing
and reading ask for no sign-in, take no session up and change nothing. All
its sessions are in one database; what it archives is in another, which only
its desktop app speaks of: an archived one is listed like any other.

Renaming and deleting are commands of a newer form (``v4/command``) that work
on a session that is up only. Taking one up asks no model for anything, but
runs the commands the user has set for the start of a session
(``SessionStart`` hooks), and starts the services in the user's settings.
"""

from __future__ import annotations

import contextlib
import time
import uuid
from collections.abc import AsyncIterator, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

from nekopower.acp.connection import AcpConnection
from nekopower.acp.zcode_bridge import APP_SERVER, BUSY, NO_MODEL, SESSION_UNAVAILABLE, exit_code_of
from nekopower.outside.talk import READY_SECONDS, REQUEST_SECONDS, RpcTalk, _begun, _refuse
from nekopower.outside.types import Abilities, Item, Listed, Listing, OutsideRefused, Place, Reading, Turn, Way, seconds, silent_for

_CODES = {SESSION_UNAVAILABLE: "gone", BUSY: "in_use", NO_MODEL: "not_signed_in"}
_PAGE = 200
# How many are asked for where the host sets no limit: it tells 50 by itself, and has no next page.
_ALL = 100_000
# A turn nothing was written of for so long, in seconds, was cut off: its program went, or it was stopped at a call.
_SILENT_SECONDS = 1800.0
_KINDS = {
    "Read": "read", "Glob": "search", "Grep": "search", "Edit": "edit", "ApplyPatch": "edit", "Write": "write",
    "Bash": "shell", "TaskOutput": "shell", "TaskStop": "shell", "WebFetch": "web", "WebSearch": "web",
    "Agent": "agent", "SendMessage": "agent", "AskUserQuestion": "ask", "TodoWrite": "todo", "TodoRead": "todo",
}


class _Connection(AcpConnection):
    """A conversation in messages that do not say they are JSON-RPC."""

    def _send(self, message: dict[str, Any]) -> None:
        super()._send({name: value for name, value in message.items() if name != "jsonrpc"})


class ZcodeTalk(RpcTalk):
    """ZCode spoken to over ``app-server``. What it asks for itself is unknown here, and it does without."""

    def __init__(self) -> None:
        super().__init__(on_request=_refuse)
        self._connection = _Connection(on_notification=self._heard, on_request=_refuse)

    async def ask(self, method: str, params: dict[str, Any], *, timeout: float = REQUEST_SECONDS, missing: str = "too_old") -> Any:
        # Parameters it does not take are those of a newer one: what a session it does not have is refused with is a code of its own.
        try:
            return await super().ask(method, params, timeout=timeout, missing=missing)
        except OutsideRefused as refused:
            code = _CODES.get(getattr(refused.__cause__, "code", 0))
            if code is None:
                raise
            raise OutsideRefused(code, refused.detail) from refused.__cause__


class ZcodeWay(Way):
    kind = "zcode"
    # Of its settings and its sign-in. Its sessions are not there: their database is below the user's own folder
    # wherever this points (``contracts/src/config/index.ts``), so that every account has the same ones.
    home_variable, home_folder = "ZCODE_DATA_BASE_DIR", "~"
    abilities = Abilities(
        lists="all", reads_quietly=True, timed=True, renames=True, archives=False, deletes="hidden",
        needs_folder=True, shares="already",
    )

    def _server(self, place: Place):
        async def greet(talk: ZcodeTalk) -> None:
            try:
                # The first answer comes once its database is open; what it says it can do is told with it.
                greeting = await talk.ask("runtime/capabilities", {}, timeout=READY_SECONDS)
            except OutsideRefused as refused:
                if refused.code != "too_old":
                    raise
                greeting = None
            talk.greeting = greeting if isinstance(greeting, dict) else {}

        async def begin() -> ZcodeTalk:
            return await _begun(ZcodeTalk(), [*place.command, *APP_SERVER], str(Path.home()), place.environment, greet)

        return self.talks.talk(place, "app-server", begin)

    async def list(
        self, place: Place, *, since: float | None, limit: int, folders: Sequence[str], archived: bool,
    ) -> Listing:
        # One more than is wanted: that it is there says that there are more.
        most = limit + 1 if limit else _ALL
        async with self._server(place) as server:
            told = _sessions(await server.ask("session/list", {"limit": most}, timeout=120.0))
        rows = [row for item in told if (row := _listed(item)) is not None]
        recent = [row for row in rows if since is None or row.updated_at is None or row.updated_at >= since]
        # The latest come first: one that is too old says that every later one is there.
        whole = (len(told) < most or len(recent) < len(rows)) and (not limit or len(recent) <= limit)
        return Listing(rows=tuple(recent[:limit] if limit else recent), whole=whole)

    async def stamp(self, place: Place, listed: Listed) -> str | None:
        async with self._server(place) as server:
            told = _sessions(await server.ask("session/list", {"sessionIds": [listed.foreign_id]}))
        for item in told:
            if item.get("sessionId") == listed.foreign_id:
                # It moves with every part that is written.
                changed = item.get("updatedAt")
                return f"{changed}:{silent_for(seconds(changed), _SILENT_SECONDS)}" if changed else ""
        raise OutsideRefused("gone")

    async def read(self, place: Place, listed: Listed) -> Reading:
        async with self._server(place) as server:
            try:
                messages = await _messages(server, listed.foreign_id)
            except _Moved:
                # The user went back in it between two pages: what it is now is read from its beginning.
                messages = await _messages(server, listed.foreign_id)
        return Reading(turns=_turns(messages, time.time()))

    async def rename(self, place: Place, listed: Listed, title: str) -> None:
        async with self._server(place) as server, _up(server, listed.foreign_id):
            await _command(server, listed.foreign_id, "renameSession", {"title": title})

    async def delete(self, place: Place, listed: Listed) -> None:
        async with self._server(place) as server:
            try:
                # Marked as deleted, and shown no more: ZCode keeps what was said in it. That lets go of it too.
                async with _up(server, listed.foreign_id):
                    await _command(server, listed.foreign_id, "deleteSession", {})
            except OutsideRefused as refused:
                if refused.code != "gone":
                    raise


def _of(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _word(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _each(value: Any) -> list[Mapping[str, Any]]:
    return [item for item in value if isinstance(item, Mapping)] if isinstance(value, list) else []


def _sessions(answer: Any) -> list[Mapping[str, Any]]:
    told = _of(answer).get("sessions")
    if not isinstance(told, list):
        # Not a list with nothing in it: whatever it has would be taken for gone.
        raise OutsideRefused("failed", "session/list: no list")
    return _each(told)


@contextlib.asynccontextmanager
async def _up(server: Any, session_id: str) -> AsyncIterator[None]:
    """Have a session taken up for a while: a command works on one that is up only, and it is let go of after."""
    answer = await server.ask("session/resume", {"sessionId": session_id}, timeout=120.0)
    folder = _word(_of(_of(_of(answer).get("session")).get("workspace")).get("workspacePath"))
    try:
        yield
    finally:
        # Not ``session/close`` where there is another way: that also pauses the goal the user has set for it.
        gently = bool(folder) and server.greeting.get("worktreeCwd") is True
        with contextlib.suppress(OutsideRefused):
            if gently:
                await server.ask("session/releaseUnderDirectory", {"directory": folder})
            else:
                await server.ask("session/close", {"sessionId": session_id})


async def _command(server: Any, session_id: str, name: str, payload: Mapping[str, Any]) -> None:
    answer = await server.ask("v4/command", {
        "commandId": str(uuid.uuid4()), "clientId": "nekopower", "sessionId": session_id, "type": name,
        "payload": dict(payload), "issuedAt": int(time.time() * 1000),
    })
    done = _of(answer)
    if done.get("status") not in ("accepted", "noop", "duplicate"):
        raise OutsideRefused("failed", _word(done.get("message")) or _word(done.get("reasonCode")) or "the command was not carried out")


class _Moved(Exception):
    """The message the next page was to begin after is no longer there."""


async def _messages(server: Any, session_id: str) -> list[Mapping[str, Any]]:
    """Return what is said in a session, page by page, the earliest first; what ZCode hides from its user is not told."""
    found: list[Mapping[str, Any]] = []
    after = ""
    while True:
        # Forward: read from the database, for a session that is up nowhere too. Backward would ask for one that is.
        asked = {"sessionId": session_id, "direction": "forward", "limit": _PAGE, **({"afterMessageId": after} if after else {})}
        try:
            page = _each(_of(await server.ask("session/messages", asked, timeout=120.0)).get("messages"))
        except OutsideRefused as refused:
            if after and refused.code == "failed":
                raise _Moved from refused
            raise
        found.extend(page)
        last = _word(_of(page[-1].get("info")).get("messageId")) if page else ""
        if len(page) < _PAGE or not last or last == after:
            return found
        after = last


def _listed(item: Mapping[str, Any]) -> Listed | None:
    if not _word(item.get("sessionId")):
        return None
    title, source = _word(item.get("title")), item.get("titleSource")
    return Listed(
        # What it names a session before anything is said in it is no title.
        foreign_id=item["sessionId"], title="" if source == "default" else title,
        workdir=_word(_of(item.get("workspace")).get("workspacePath")),
        created_at=seconds(item.get("createdAt")), updated_at=seconds(item.get("updatedAt")),
        first_words=" ".join(title.split())[:300] if source == "first_input" else "",
    )


# -- what was said, as turns ----------------------------------------------------


def _shown(part: Mapping[str, Any]) -> bool:
    return not part.get("synthetic") and not part.get("ignored")


def _said(message: Mapping[str, Any]) -> str:
    """What the user said in a message; empty for one that only marks something (another model, a summary)."""
    if _of(message.get("info")).get("role") != "user":
        return ""
    said = []
    for part in _each(message.get("parts")):
        if part.get("type") == "text" and _shown(part):
            said.append(_word(part.get("text")))
        elif part.get("type") == "file":
            said.append(f"[{_word(part.get('filename')) or _word(part.get('mime'))}]")
    return "\n".join(text for text in said if text)


def _turns(messages: Sequence[Mapping[str, Any]], now: float) -> tuple[Turn, ...]:
    """Return the turns messages come to: one for each thing the user said, those said meanwhile too."""
    groups: list[list[Mapping[str, Any]]] = []
    for message in messages:
        if not _word(_of(message.get("info")).get("messageId")):
            continue
        if _said(message) or not groups:
            groups.append([message])
        else:
            groups[-1].append(message)
    turns = (_turn(group, last=group is groups[-1], now=now) for group in groups)
    return tuple(turn for turn in turns if turn.items)


def _times(group: Sequence[Mapping[str, Any]]) -> Iterator[float]:
    for message in group:
        told = _of(_of(message.get("info")).get("time"))
        states = [_of(part.get("state")) for part in _each(message.get("parts"))]
        for value in (told.get("created"), told.get("completed"), *(state.get(key) for state in states for key in ("startedAt", "completedAt"))):
            at = seconds(value)
            if at is not None:
                yield at


def _turn(group: Sequence[Mapping[str, Any]], *, last: bool, now: float) -> Turn:
    answers = [
        message for message in group
        if _of(message.get("info")).get("role") == "assistant"
        and any(part.get("type") not in ("timeline", "compaction") for part in _each(message.get("parts")) or [{}])
    ]
    final = answers[-1] if answers else {}
    info = _of(final.get("info"))
    failure = _of(info.get("error"))
    why = _of(failure.get("data"))
    # After a message that calls something comes another, with what is made of it.
    unfinished = seconds(_of(info.get("time")).get("completed")) is None or any(
        part.get("type") == "tool" for part in _each(final.get("parts"))
    )
    times = list(_times(group))
    latest = max(times, default=None)
    end: Any = "done"
    if failure:
        end = "stopped" if why.get("turnResult") == "cancelled" else "failed"
    elif last and unfinished:
        end = None if latest is None or now - latest < _SILENT_SECONDS else "stopped"
    first = _of(group[0].get("info"))
    return Turn(
        key=first["messageId"], items=tuple(item for message in group for item in _items(message, over=end is not None)),
        at=seconds(_of(first.get("time")).get("created")), ended_at=latest if end is not None else None, end=end,
        error=(_word(why.get("message")) or _word(failure.get("name"))) if end == "failed" else "",
    )


def _items(message: Mapping[str, Any], *, over: bool) -> Iterator[Item]:
    info = _of(message.get("info"))
    at = seconds(_of(info.get("time")).get("created"))
    said = _said(message)
    if said:
        yield Item(key=info["messageId"], type="user", text=said, at=at)
        return
    for index, part in enumerate(_each(message.get("parts"))):
        kind, text = part.get("type"), _word(part.get("text"))
        key = _word(part.get("partId")) or f"{info['messageId']}:{index}"
        if kind == "tool":
            yield _tool(key, part, at, over)
        elif kind == "text" and text.strip() and _shown(part) and info.get("role") == "assistant":
            yield Item(key=key, type="reply", text=text, at=at)
        elif kind == "reasoning" and text.strip():
            yield Item(key=key, type="thinking", text=text, at=at)
        elif kind == "compaction" or (kind == "timeline" and part.get("timelineType") == "context_compaction"):
            yield Item(key=key, type="compacted", at=at)


def _tool(key: str, part: Mapping[str, Any], at: float | None, over: bool) -> Item:
    tool, state = _word(part.get("tool")) or "tool", _of(part.get("state"))
    given, metadata = state.get("input"), _of(state.get("metadata"))
    at = seconds(state.get("startedAt")) or at
    status: Any = {"completed": "ok", "error": "failed"}.get(_word(state.get("status")), "stopped" if over else "running")
    if status == "ok" and metadata.get("providerIsError") is True:
        # It gave something back, and what it gave is told to the model as an error.
        status = "failed"
    if tool == "TodoWrite" and status != "failed" and isinstance(_of(given).get("todos"), list):
        return Item(key=key, type="plan", at=at, steps=tuple(
            {"text": _word(todo.get("content")), "status": _word(todo.get("status")) or "pending"} for todo in _each(given["todos"])
        ))
    result, title = _word(state.get("output")) or _word(state.get("error")), _word(state.get("title"))
    changed = _file(metadata.get("display"))
    return Item(
        key=key, type="tool", at=at, tool=tool, tool_kind=_KINDS.get(tool, "plugin" if tool.startswith("mcp__") else "other"),
        title="" if title == tool else title[:300], args=dict(given) if isinstance(given, Mapping) else {}, state=status,
        result=result, files=(changed,) if changed is not None else (), exit_code=exit_code_of(tool, result),
    )


def _file(display: Any) -> dict[str, Any] | None:
    """The change of a file as ZCode shows it (``file_diff``), as the journal has it."""
    display = _of(display)
    path = _word(display.get("filePath"))
    if display.get("kind") != "file_diff" or not path:
        return None
    lines, before = [f"--- a/{path}", f"+++ b/{path}"], 0
    for hunk in _each(display.get("structuredPatch")):
        numbers = [hunk.get(name) if type(hunk.get(name)) is int else 0 for name in ("oldStart", "oldLines", "newStart", "newLines")]
        before += numbers[1]
        lines.append("@@ -{},{} +{},{} @@".format(*numbers))
        lines.extend(line for line in hunk.get("lines") or [] if isinstance(line, str))
    added, deleted = (display.get(name) if type(display.get(name)) is int else None for name in ("additions", "deletions"))
    return {
        "path": path, "status": "modified" if before or len(lines) == 2 else "added", "added": added, "deleted": deleted,
        "patch": "\n".join(lines) + "\n" if len(lines) > 2 else None,
    }
