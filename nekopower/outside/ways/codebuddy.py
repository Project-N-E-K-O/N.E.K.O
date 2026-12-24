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

"""CodeBuddy Code (WorkBuddy Code): the service it is started as on this computer, and ACP where that does not do.

It is closed source. This was written on 2026-12-24 for version 2.191.6 from
its documents (https://www.workbuddy.ai/docs/cli/ : ``http-api``,
``env-vars``, ``cli-reference``, ``acp``), its changelog, and the
description of its service that the service itself gives out
(``/api/openapi.json``, read in the copy of 2.191.1 a public repository
keeps); it was not tried on a real computer. So nothing is taken for
granted of what it answers: a field may be missing, or go by another name.

* Listing, renaming and deleting: ``codebuddy --serve``, asked over HTTP. Its
  ACP knows no ``session/list``.
* Reading: ``/sessions/<id>/replay`` of the same service, which gives a
  session's history as ACP updates and opens nothing. The description of the
  service has it and the documents do not, so where it is not there the
  session is opened over ACP (``session/load``) with nothing written to its
  record, in the folder it was in: ``codebuddy --acp`` serves that one only.

Its sessions are in the directory it is given (``projects``, below
``CODEBUDDY_CONFIG_DIR``), so each account with a key has its own. The
sign-in is one for the whole computer, whatever that directory.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import secrets
import time
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from nekopower.outside.replay import _Turns
from nekopower.outside.talk import checked_id, served
from nekopower.outside.types import Abilities, Listed, Listing, OutsideRefused, Place, Reading, Turn, Way, seconds, silent_for

# Of the user's own settings only, not of the folder's, which can name commands run as a session is opened; and
# without the MCP servers it would start.
_PLAINLY = ("--strict-mcp-config", "--setting-sources", "user")
# It opens a browser only when told to (``--open``). Port 0 is one the system picks.
_SERVE = ("--serve", "--host", "127.0.0.1", "--port", "0", *_PLAINLY)
_LOOK = ("--acp", "--no-session-persistence", *_PLAINLY)
# How many entries of a session ``session/load`` replays: its own number, said so that it is known here.
_ENTRIES = 1000
_VARIABLES = {
    "CODEBUDDY_SESSION_MAX_ITEMS": str(_ENTRIES),
    # Started as a service, versions before 2.189.0 delete sessions of more than 30 days ago by themselves; the second
    # name is the one before 2.166.0.
    "CODEBUDDY_SESSION_HISTORY_CLEANUP": "0",
    "CODEBUDDY_DISABLE_SESSION_HISTORY_CLEANUP": "1",
    # What a service does of its own accord, some of it with model requests: tasks that are due, agents that wake
    # each other, chat bots it connects to, a newer version it fetches.
    "CODEBUDDY_DISABLE_CRON": "1",
    "CODEBUDDY_AGENT_HOME_ENABLED": "0",
    "CODEBUDDY_CHANNEL_AUTO_CONNECT": "0",
    "CODEBUDDY_WECOM_AUTO_CONNECT": "0",
    "CODEBUDDY_WECHAT_AUTO_CONNECT": "0",
    "DISABLE_AUTOUPDATER": "1",
}
# Over what the user may have set for a service of their own. The password is given in a variable: a command line can be
# read by every program, and without one it makes its own and writes it into the user's settings.
_SERVICE = {
    "CODEBUDDY_ENABLE_HTTP_GATEWAY": "1",
    "CODEBUDDY_GATEWAY_AUTH": "password",
    "CODEBUDDY_GATEWAY_BASE_PATH": "",
    "SERVER__HOST": "127.0.0.1",
    "SERVER__PORT": "0",
}
# ``  Endpoint    http://127.0.0.1:8321``, and the same address in the line after it. No other line: one may name a proxy.
_ENDPOINT = re.compile(r"^\W*(?:Endpoint|Web UI)\b.*?(http://(?:127\.0\.0\.1|localhost|\[::1\]):[1-9]\d*)")
_COLOURS = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b\[[0-9;?]*[A-Za-z]")
_SESSIONS = "/api/v1/sessions"
# How long after the last thing a history that says of itself neither where it begins nor where it ends is taken for whole.
_QUIET_SECONDS = 1.5
_REPLAY_SECONDS = 60.0
# A session not written to for this long is not at work, whatever its record ends with.
_AT_WORK_SECONDS = 600.0
# When it was written to last, by the names that has had.
_CHANGED = ("updatedAt", "lastModified", "mtime", "modifiedAt")

_ENDS: dict[str, Any] = {"end_turn": "done", "cancelled": "stopped", "refusal": "failed"}
_CHUNKS = ("user_message_chunk", "agent_message_chunk", "agent_thought_chunk")
# What it calls some fields of an update, by what the protocol calls them.
_OTHER_NAMES = {"name": "toolName", "rawInput": "input", "rawOutput": "toolResult"}


class CodeBuddyWay(Way):
    kind = "codebuddy"
    home_variable, home_folder = "CODEBUDDY_CONFIG_DIR", "~/.codebuddy"
    abilities = Abilities(
        lists="all", reads_quietly=True, timed=True, renames=True, archives=False, deletes="for_good",
        needs_folder=True, shares="links",
    )
    shared_folders = ("projects",)

    def _service(self, place: Place):
        async def begin() -> Any:
            password = secrets.token_urlsafe(32)
            headers = {"Authorization": f"Bearer {password}", "X-CodeBuddy-Request": "1"}
            return await served(
                place, _SERVE,
                environment={**place.environment, **_VARIABLES, **_SERVICE, "CODEBUDDY_GATEWAY_PASSWORD": password},
                ready=lambda line: (address, headers) if (address := address_in(line)) else None,
            )

        return self.talks.talk(place, "service", begin)

    async def list(
        self, place: Place, *, since: float | None, limit: int, folders: Sequence[str], archived: bool,
    ) -> Listing:
        async with self._service(place) as service:
            told = await _told(service, "*")
        rows = [listed for item in told if (listed := _listed(item)) is not None]
        rows = [row for row in rows if since is None or row.updated_at is None or row.updated_at >= since]
        rows.sort(key=lambda row: row.updated_at or 0.0, reverse=True)
        return Listing(rows=tuple(rows[:limit] if limit else rows), whole=not limit or len(rows) <= limit)

    async def stamp(self, place: Place, listed: Listed) -> str | None:
        async with self._service(place) as service:
            item = await _found(service, listed)
        if item is None:
            raise OutsideRefused("gone")
        told = [str(item[name]) for name in ("updatedAt", "lastModified", "mtime", "messageCount", "status") if item.get(name) is not None]
        if not told:
            return None
        return ":".join([*told, str(silent_for(_when(item, *_CHANGED), _AT_WORK_SECONDS))])

    async def read(self, place: Place, listed: Listed) -> Reading:
        try:
            async with self._service(place) as service:
                # Whether it is being written to is told by when it was last: as it is now, and not as it was listed.
                with contextlib.suppress(OutsideRefused):
                    now = _listed(await _found(service, listed))
                    listed = replace(listed, updated_at=now.updated_at or listed.updated_at) if now is not None else listed
                answer = await _asked(service, "GET", f"{_SESSIONS}/{checked_id(listed.foreign_id)}/replay", listed)
            sent = _list_in(answer, ("events", "updates"))
        except OutsideRefused as refused:
            if refused.code == "timeout" or "SESSION_NOT_FOUND" in refused.detail:
                raise
            sent = None
        if sent is None:
            return reading_of(await self._loaded(place, listed), listed, most=_ENTRIES)
        return reading_of([update for event in sent if (update := _update_in(event)) is not None], listed)

    async def _loaded(self, place: Place, listed: Listed) -> list[Mapping[str, Any]]:
        if not listed.workdir or not await asyncio.to_thread(Path(listed.workdir).is_dir):
            raise OutsideRefused("folder_gone", listed.workdir)
        sent: list[Mapping[str, Any]] = []
        news, over = asyncio.Event(), asyncio.Event()

        def hear(method: str, params: dict[str, Any]) -> None:
            update = params.get("update")
            if method == "session/update" and params.get("sessionId") == listed.foreign_id and isinstance(update, dict):
                sent.append(update)
                news.set()
                if _notes(update).get("historyReplay") == "end":
                    over.set()

        place = replace(place, environment={**place.environment, **_VARIABLES})
        async with self.talks.acp(place, _LOOK, cwd=listed.workdir) as talk:
            with talk.listening(hear):
                await talk.ask(
                    "session/load", {"sessionId": listed.foreign_id, "cwd": listed.workdir, "mcpServers": []}, timeout=300.0,
                )
                # Some versions answer first and replay after that.
                until = time.monotonic() + _REPLAY_SECONDS
                while not over.is_set() and time.monotonic() < until:
                    news.clear()
                    try:
                        async with asyncio.timeout(_QUIET_SECONDS):
                            await news.wait()
                    except TimeoutError:
                        break
        return sent

    async def rename(self, place: Place, listed: Listed, title: str) -> None:
        async with self._service(place) as service:
            await _asked(service, "POST", f"{_SESSIONS}/{checked_id(listed.foreign_id)}/rename", listed, body={"name": title})

    async def delete(self, place: Place, listed: Listed) -> None:
        async with self._service(place) as service:
            try:
                await _asked(service, "DELETE", f"{_SESSIONS}/{checked_id(listed.foreign_id)}", listed)
            except OutsideRefused as refused:
                # That it is not known there is no word of it being gone: it may be looked for in another folder.
                if refused.code != "gone" or await _found(service, listed) is not None:
                    raise


def address_in(line: str) -> str | None:
    """Return the address a line says the service is at, or None for any other line."""
    found = _ENDPOINT.match(_COLOURS.sub("", line))
    return found.group(1) if found is not None else None


async def _asked(service: Any, method: str, path: str, listed: Listed | None = None, **rest: Any) -> Any:
    """Send a request about a session, and return what is in the envelope it is answered in."""
    params = rest.pop("params", None) or ({"cwd": listed.workdir} if listed is not None and listed.workdir else {})
    try:
        answer = await service.ask(method, path, params=params, **rest)
    except OutsideRefused as refused:
        code = refused.code
        if "SESSION_DELETE_CURRENT" in refused.detail:
            code = "in_use"
        elif code == "not_signed_in":
            # What was refused is the password this host made up, and not the user's account.
            code = "failed"
        raise OutsideRefused(code, refused.detail) from refused
    return answer.get("data", answer) if isinstance(answer, Mapping) else answer


async def _told(service: Any, folder: str) -> list[Any]:
    """Return the sessions of a folder as the service tells them; of every folder for ``*``."""
    try:
        answer = await _asked(service, "GET", _SESSIONS, params={"cwd": folder})
    except OutsideRefused as refused:
        raise OutsideRefused("too_old" if refused.code == "gone" else refused.code, refused.detail) from refused
    rows = _list_in(answer, ("sessions", "items", "data"))
    if rows is None:
        raise OutsideRefused("failed", f"it told its sessions in a way that is not known: {str(answer)[:200]}")
    return rows


async def _found(service: Any, listed: Listed) -> Mapping[str, Any] | None:
    """Return a session as the service tells it now, None where it does not."""
    for folder in (listed.workdir, "*"):
        for item in await _told(service, folder) if folder else ():
            if isinstance(item, Mapping) and _first(item, "id", "sessionId") == listed.foreign_id:
                return item
    return None


def _list_in(answer: Any, names: Sequence[str]) -> list[Any] | None:
    for _ in range(3):
        if isinstance(answer, list):
            return answer
        if not isinstance(answer, Mapping):
            return None
        answer = next((answer[name] for name in names if isinstance(answer.get(name), (list, Mapping))), None)
    return answer if isinstance(answer, list) else None


def _first(item: Mapping[str, Any], *names: str) -> str:
    return next((item[name].strip() for name in names if isinstance(item.get(name), str) and item[name].strip()), "")


def _when(item: Mapping[str, Any], *names: str) -> float | None:
    return next((at for name in names if (at := seconds(item.get(name))) is not None), None)


def _listed(item: Any) -> Listed | None:
    foreign_id = _first(item, "id", "sessionId") if isinstance(item, Mapping) else ""
    # One nothing was said in: the service has one of its own.
    if not foreign_id or item.get("messageCount") == 0:
        return None
    return Listed(
        foreign_id=foreign_id, title=_first(item, "name", "title", "summary"),
        workdir=_first(item, "cwd", "workspace", "projectPath", "workingDirectory"),
        created_at=_when(item, "createdAt", "created"),
        updated_at=_when(item, *_CHANGED),
        first_words=" ".join(_first(item, "firstPrompt", "preview").split())[:300],
    )


def _update_in(event: Any) -> Mapping[str, Any] | None:
    """Return the update an event of a replay is: itself, or inside the notification it would be."""
    for _ in range(4):
        if not isinstance(event, Mapping):
            return None
        if isinstance(event.get("sessionUpdate"), str):
            return event
        event = next((event[name] for name in ("params", "update", "data", "event") if isinstance(event.get(name), Mapping)), None)
    return None


def _notes(update: Mapping[str, Any]) -> dict[str, Any]:
    """What it adds of its own to an update, by the name after ``codebuddy.ai/``."""
    meta = update.get("_meta")
    return {str(name).rpartition("/")[2]: value for name, value in meta.items()} if isinstance(meta, Mapping) else {}


def _plain(update: Mapping[str, Any], notes: Mapping[str, Any]) -> dict[str, Any]:
    """Return an update with what it says under the names the protocol has for it."""
    plain = dict(update)
    for name, other in _OTHER_NAMES.items():
        if plain.get(name) is None:
            plain[name] = plain.get(other) if plain.get(other) is not None else notes.get(other)
    if not plain.get("messageId"):
        plain["messageId"] = notes.get("messageId")
    plain["_meta"] = {"timestamp": notes.get("timestamp")}
    return plain


def _compaction(update: Mapping[str, Any], notes: Mapping[str, Any]) -> bool:
    """Whether a message is where what came before was made a summary of; the name of the mark is not documented."""
    return update.get("sessionUpdate") in _CHUNKS and any(
        value and "compact" in name.lower() and "cancel" not in name.lower() for name, value in notes.items()
    )


def reading_of(sent: Iterable[Mapping[str, Any]], listed: Listed, *, most: int = 0) -> Reading:
    """Return the turns of a history. ``most``: how many entries of it are sent at the most, 0 for all."""
    made = _Turns()
    ended: set[str] = set()
    entries: set[tuple[str, Any]] = set()
    cut = False
    for number, update in enumerate(sent):
        notes = _notes(update)
        if notes.get("parentToolCallId") or notes.get("memberEvent"):
            # Of an agent it set to work, which has a talk of its own.
            continue
        if _compaction(update, notes):
            # A replay begins with the latest one: what came before is not sent.
            cut = True
            continue
        kind = str(update.get("sessionUpdate") or "")
        if kind == "session_end":
            before = len(made.turns)
            made._close()
            if len(made.turns) > before:
                made.turns[-1] = replace(
                    made.turns[-1], end=_ENDS.get(str(update.get("stopReason")), "done"),
                    error=str(update.get("errorMessage") or ""),
                )
                ended.add(made.turns[-1].key)
            continue
        plain = _plain(update, notes)
        if kind in _CHUNKS or kind.startswith("tool_call"):
            entries.add((kind, plain.get("toolCallId") or plain.get("messageId") or number))
        made.take(plain)
    made._close()
    turns = made.turns
    lately = listed.updated_at is not None and time.time() - listed.updated_at < _AT_WORK_SECONDS
    if lately and len(turns) > 1 and len(ended) == len(turns) - 1 and turns[-1].key not in ended:
        # It tells of every turn but this one that it is over.
        turns[-1] = _under_way(turns[-1])
    return Reading(turns=tuple(turns), cut=cut or bool(most and len(entries) >= most))


def _under_way(turn: Turn) -> Turn:
    items = tuple(replace(item, state="running") if item.type == "tool" and item.state == "stopped" else item for item in turn.items)
    return replace(turn, items=items, end=None, ended_at=None)
