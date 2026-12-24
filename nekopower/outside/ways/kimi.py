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

"""Kimi Code: its own command and ACP for the list, its service on this computer for everything else.

Written on 2026-12-24 from its source (github.com/MoonshotAI/kimi-code at
5ee2c92e, version 2.11.0), not tried on a real computer:
``apps/kimi-code/src/cli/sub/session.ts`` and ``cli/sub/web/run.ts`` for the
commands, ``packages/kap-server`` (its ``docs/kap.md``, ``src/routes`` and
``src/protocol``) for the service, which it calls KAP and documents for
other agents to use, and ``packages/acp-server/src/server.ts`` for ACP.

* Listing: since 2.10.0 each way in tells only the sessions made for it.
  ``kimi session list`` tells those of the terminal, the desktop app and the
  web, ACP those of ACP, both the ones from before; those made in VS Code
  are told by neither.
* The rest: ``kimi web --port 0 --json``, which opens no browser, is there
  for this computer only, and says in its first line where it is and with
  which token it is asked (``Authorization: Bearer``). What it answers with
  is ``{"code", "msg", "data"}``, a refusal too.
* Reading a session opens it inside that service, though not for writing: it
  stays out of the archive or in it, and where another Kimi has it open it
  is not held. It is kept as it was when it was opened, so one that went on
  since is read with another service. A goal that was left unfinished is
  noted as paused, as it is whenever a session is opened, and the MCP
  servers the user has for its folder are started. Its scheduled tasks would
  run there and use the user's quota: they are switched off
  (``KIMI_DISABLE_CRON``).
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from nekopower.outside.talk import HttpTalk, checked_id, served
from nekopower.outside.types import Abilities, Item, Listed, Listing, OutsideRefused, Place, Reading, Turn, Way, seconds
from utils.asyncio_executor import to_thread_through_cancellation

_SERVE = ("web", "--port", "0", "--json")
_VARIABLES = {
    "KIMI_DISABLE_CRON": "1",
    # Nothing here needs the MCP servers a session is opened with: it is not to wait for them.
    "KIMI_MCP_STARTUP_WAIT_MS": "0",
}
_LIST_SECONDS = 120.0
# The most turns it tells at once, and how many are read of one session.
_PAGE = 200
_TURNS_MAX = 4000
# A session not written to for this long is not at work, whatever its record ends with.
_AT_WORK_SECONDS = 600.0
# While one is being written to, a new service is needed for each look at it: it counts as changed only so often.
_STILL_SECONDS = 8.0
_STEP_SECONDS = 30.0

# Its refusals (``protocol/error-codes.ts``) that a page has words for.
_CODES = {
    40401: "gone",
    40110: "not_signed_in", 40111: "not_signed_in", 40112: "not_signed_in", 40113: "not_signed_in",
    40901: "in_use", 40931: "in_use", 40932: "in_use",
    40409: "folder_gone", 40410: "folder_gone", 40422: "folder_gone",
    # The session was written by a version after this one.
    40930: "too_old",
}
_ENDS: dict[str, Any] = {"completed": "done", "interrupted": "stopped", "failed": "failed"}
_STATES: dict[str, Any] = {"failed": "failed", "interrupted": "stopped"}
_KINDS = {
    "bash": "shell", "shell": "shell", "taskoutput": "shell", "taskwait": "shell", "taskstop": "shell", "tasklist": "shell",
    "read": "read", "readmediafile": "read", "glob": "search", "grep": "search", "edit": "edit", "write": "write",
    "websearch": "web", "fetchurl": "web", "agent": "agent", "agentswarm": "agent", "askuserquestion": "ask", "todolist": "todo",
}
_STEPS = {"pending": "pending", "in_progress": "in_progress", "done": "completed", "completed": "completed"}


@dataclass(frozen=True, slots=True)
class _File:
    """What a session is written to: when that was last done, and how much there is."""

    changed: float
    mark: tuple[int, int]


class KimiWay(Way):
    kind = "kimi-code"
    home_variable, home_folder = "KIMI_CODE_HOME", "~/.kimi-code"
    abilities = Abilities(
        lists="partly", reads_quietly=False, timed=True, renames=True, archives=True, deletes="for_good",
        needs_folder=True, shares="links",
    )
    # What says that a session is open is in ``locks``. Its index is made anew from ``sessions``.
    shared_folders = ("sessions", "locks")

    def __init__(self, talks: Any) -> None:
        super().__init__(talks)
        # Of each place: the number of the service that is asked now, and what each session it has open was then.
        self._open: dict[tuple[str, str], tuple[int, dict[str, Any]]] = {}

    def _service(self, place: Place):
        async def begin() -> HttpTalk:
            try:
                return await served(place, _SERVE, ready=address_in, environment={**place.environment, **_VARIABLES})
            except OutsideRefused as refused:
                raise _older(refused) from refused

        number, _held = self._open.get(place.key, (0, {}))
        return self.talks.talk(place, f"web:{number}", begin)

    # -- the list -----------------------------------------------------------

    async def list(
        self, place: Place, *, since: float | None, limit: int, folders: Sequence[str], archived: bool,
    ) -> Listing:
        rows: dict[str, Listed] = {}
        refusals: list[OutsideRefused] = []
        # One after the other: each brings its index up to date first.
        for ask in (self._by_command, self._over_acp):
            try:
                for row in await ask(place, since, limit, archived):
                    # What the command tells of a session is more than what ACP does.
                    rows.setdefault(row.foreign_id, row)
            except OutsideRefused as refused:
                refusals.append(refused)
        if len(refusals) == 2:
            raise next((refused for refused in refusals if refused.code != "failed"), refusals[0])
        told = [row for row in rows.values() if since is None or row.updated_at is None or row.updated_at >= since]
        told.sort(key=lambda row: row.updated_at or 0.0, reverse=True)
        return Listing(
            rows=tuple(told[:limit] if limit else told), whole=not refusals and (not limit or len(told) <= limit),
            # An archived one that was made over ACP is told by neither.
            archived_whole=False, refused=refusals[0] if refusals else None,
        )

    async def _by_command(self, place: Place, since: float | None, limit: int, archived: bool) -> list[Listed]:
        del since
        args = ["session", "list", "--all", "--json", *(["--archived"] if archived else [])]
        if limit:
            args += ["--limit", str(limit + 1)]
        try:
            said = await self.talks.run(place, args, timeout=_LIST_SECONDS)
        except OutsideRefused as refused:
            raise _older(refused) from refused
        # Nothing should come before it.
        begins = re.search(r"^\[(?=\s*[{\]])", said, re.MULTILINE)
        try:
            value, _end = json.JSONDecoder().raw_decode(said, begins.start() if begins is not None else 0)
        except ValueError as exc:
            raise OutsideRefused("failed", said[:300] or "it told no list") from exc
        if not isinstance(value, list):
            # Not a list with nothing in it: whatever it has would be taken for gone.
            raise OutsideRefused("failed", said[:300])
        return [row for item in value if (row := _listed(item)) is not None]

    async def _over_acp(self, place: Place, since: float | None, limit: int, archived: bool) -> list[Listed]:
        # It leaves the archived ones out, and cannot be asked for them.
        del archived
        async with self.talks.acp(place, ("acp",)) as talk:
            return [
                Listed(
                    foreign_id=item["sessionId"], title=str(item.get("title") or ""), workdir=str(item.get("cwd") or ""),
                    updated_at=seconds(item.get("updatedAt")),
                )
                async for item in talk.sessions(limit=limit + 1 if limit else 0, since=since)
                if isinstance(item.get("sessionId"), str) and item["sessionId"]
            ]

    # -- one session --------------------------------------------------------

    async def stamp(self, place: Place, listed: Listed) -> str | None:
        file = await _file_of(place, listed)
        if file is None:
            async with self._service(place) as service:
                told = await _asked(service, "GET", f"/sessions/{checked_id(listed.foreign_id)}")
            return f"{told.get('updated_at')}:{told.get('last_turn_outcome')}" if isinstance(told, Mapping) else None
        ago = time.time() - file.changed
        if ago < _STILL_SECONDS:
            return f"at work:{int(file.changed // _STEP_SECONDS)}"
        # That a turn is no longer taken to be under way is a change as well (``reading_of``).
        return f"{file.mark[0]}:{file.mark[1]}:{int(ago < _AT_WORK_SECONDS)}"

    async def read(self, place: Place, listed: Listed) -> Reading:
        foreign_id = checked_id(listed.foreign_id)
        file = await _file_of(place, listed)
        # Where it cannot be seen whether it was written to, it is taken for changed.
        mark: Any = file.mark if file is not None else object()
        number, held = self._open.setdefault(place.key, (0, {}))
        if held.get(foreign_id, mark) != mark:
            # The service that has it open does not look at its file again. Nobody asks that one any more, so it ends by itself.
            held = {}
            self._open[place.key] = (number + 1, held)
        async with self._service(place) as service:
            held[foreign_id] = mark
            turns, cut = await _turns_of(service, foreign_id)
        return reading_of(turns, cut=cut, lately=file is not None and time.time() - file.changed < _AT_WORK_SECONDS)

    async def rename(self, place: Place, listed: Listed, title: str) -> None:
        async with self._service(place) as service:
            await _asked(service, "POST", f"/sessions/{checked_id(listed.foreign_id)}/profile", body={"title": title})

    async def archive(self, place: Place, listed: Listed, on: bool) -> None:
        async with self._service(place) as service:
            await _asked(service, "POST", f"/sessions/{checked_id(listed.foreign_id)}:{'archive' if on else 'restore'}", body={})

    async def delete(self, place: Place, listed: Listed) -> None:
        async with self._service(place) as service:
            try:
                await _asked(service, "POST", f"/sessions/{checked_id(listed.foreign_id)}:delete", body={})
            except OutsideRefused as refused:
                if refused.code != "gone":
                    raise


def _older(refused: OutsideRefused) -> OutsideRefused:
    """Why a command did not do, where that is that its version does not know it."""
    missing = re.search(r"unknown (option|command)|too many arguments", refused.detail, re.IGNORECASE)
    return OutsideRefused("too_old", refused.detail) if missing else refused


def address_in(line: str) -> tuple[str, Mapping[str, str]] | None:
    """Return where the service says it is and what it is asked with, or None for any other line."""
    try:
        told = json.loads(line)
    except (ValueError, RecursionError):
        return None
    origin, token = (told.get("origin"), told.get("token")) if isinstance(told, Mapping) else (None, None)
    if not isinstance(origin, str) or not origin.startswith(("http://", "https://")) or not isinstance(token, str) or not token:
        return None
    return origin, {"Authorization": f"Bearer {token}"}


async def _asked(service: Any, method: str, path: str, **rest: Any) -> Any:
    """Send a request, and return what is in the envelope it is answered in."""
    try:
        answer = await service.ask(method, f"/api/v1{path}", **rest)
    except OutsideRefused as refused:
        if refused.code == "gone":
            # A session it does not know it says in the envelope: this is a request it does not have.
            raise OutsideRefused("too_old", refused.detail) from refused
        if refused.code == "not_signed_in":
            # What was refused is the token it gave out itself, and not the user's account.
            raise OutsideRefused("failed", refused.detail) from refused
        raise
    code = answer.get("code") if isinstance(answer, Mapping) else None
    if code == 0:
        return answer.get("data")
    if not isinstance(answer, Mapping):
        raise OutsideRefused("failed", f"it answered in a way that is not known: {str(answer)[:200]}")
    raise OutsideRefused(_CODES.get(code, "failed") if isinstance(code, int) else "failed", f"{code} {answer.get('msg') or ''}")


async def _turns_of(service: Any, foreign_id: str) -> tuple[list[Mapping[str, Any]], bool]:
    """Return the turns of a session, the earliest first, and whether there are earlier ones."""
    pages: list[list[Mapping[str, Any]]] = []
    count, before = 0, None
    while True:
        page = await _asked(
            service, "GET", f"/sessions/{foreign_id}/agents/main/turns",
            params={"page_size": _PAGE, **({"before_ordinal": before} if before is not None else {})},
        )
        told = page.get("turns") if isinstance(page, Mapping) else None
        if not isinstance(told, list):
            raise OutsideRefused("failed", f"it told the turns in a way that is not known: {str(page)[:200]}")
        # The latest page comes first, and each has its earliest turn first.
        pages.append([turn for turn in told if isinstance(turn, Mapping)])
        count += len(pages[-1])
        first = min((turn["ordinal"] for turn in pages[-1] if type(turn.get("ordinal")) is int), default=None)
        more = page.get("has_more") is True
        if not more or count >= _TURNS_MAX or first is None or (before is not None and first >= before):
            return [turn for each in reversed(pages) for turn in each], more
        before = first


def _listed(item: Any) -> Listed | None:
    """Return a session as the command tells it."""
    if not isinstance(item, Mapping) or not isinstance(item.get("id"), str) or not item["id"]:
        return None
    title = str(item.get("title") or "")
    return Listed(
        foreign_id=item["id"], title=title, workdir=str(item.get("workDir") or ""),
        created_at=seconds(item.get("createdAt")), updated_at=seconds(item.get("updatedAt")), archived=item.get("archived") is True,
        # It tells the last thing the user said, and shows that itself where there is no title.
        first_words="" if title else " ".join(str(item.get("lastPrompt") or "").split())[:300],
    )


async def _file_of(place: Place, listed: Listed) -> _File | None:
    return await to_thread_through_cancellation(_found_file, place.home, checked_id(listed.foreign_id))


def _found_file(home: Path | None, foreign_id: str) -> _File | None:
    """Blocking: what a session is written to (``sessions/<project>/<session>/agents/main/wire.jsonl``), None where it is not found."""
    if home is None or ":" in foreign_id:
        return None
    with contextlib.suppress(OSError), os.scandir(home / "sessions") as entries:
        for entry in entries:
            with contextlib.suppress(OSError):
                told = os.stat(os.path.join(entry.path, foreign_id, "agents", "main", "wire.jsonl"))
                return _File(told.st_mtime, (told.st_mtime_ns, told.st_size))
    return None


# -- what was said ------------------------------------------------------------


def reading_of(turns: Sequence[Mapping[str, Any]], *, cut: bool = False, lately: bool = False) -> Reading:
    """Return the turns of a session as the service tells them. ``lately``: it was written to a moment ago."""
    turns = [turn for turn in turns if isinstance(turn.get("turn_id"), str) and turn["turn_id"]]
    made = [_turn(turn) for turn in turns]
    if lately and made and turns[-1].get("outcome") == "interrupted" and turns[-1].get("end_reason") == "aborted":
        # So it tells of one that has no end on record. Another Kimi is at it.
        items = tuple(
            replace(item, state="running") if item.type == "tool" and item.state == "stopped" else item for item in made[-1].items
        )
        made[-1] = replace(made[-1], items=items, end=None, ended_at=None)
    return Reading(turns=tuple(made), cut=cut)


def _turn(turn: Mapping[str, Any]) -> Turn:
    key, items = turn["turn_id"], turn.get("items")
    over = turn.get("status") != "running"
    error = turn.get("error")
    made = [_item(item, key, over=over) for item in items if isinstance(item, Mapping)] if isinstance(items, list) else []
    return Turn(
        key=key, items=tuple(item for item in made if item is not None), at=seconds(turn.get("started_at")),
        ended_at=seconds(turn.get("ended_at")) if over else None, end=_ENDS.get(str(turn.get("outcome")), "done") if over else None,
        error=str(error.get("message") or "") if isinstance(error, Mapping) else "",
    )


def _item(item: Mapping[str, Any], turn: str, *, over: bool) -> Item | None:
    kind, key = item.get("type"), str(item.get("item_id") or "")
    if not key:
        return None
    at = seconds(item.get("created_at"))
    if kind == "user_message":
        return _said(item, key, at)
    if kind in ("assistant_message", "reasoning"):
        text = str(item.get("text") or "")
        return Item(key=key, type="reply" if kind == "assistant_message" else "thinking", text=text, at=at) if text.strip() else None
    if kind == "tool_call":
        # The id of a call is its model's, and some of those begin anew with each turn.
        return _call(item, f"{turn}/{key}", at, over=over)
    if kind == "notification":
        text = "\n".join(part for part in (str(item.get("title") or ""), str(item.get("body") or "")) if part.strip())
        return Item(key=key, type="notice", text=text, at=at) if text else None
    if kind == "system" and item.get("kind") == "compaction" and item.get("status") != "running":
        error = item.get("error")
        if isinstance(error, Mapping) or item.get("outcome") == "failed":
            # What was said stays as it was.
            text = str(error.get("message") or "") if isinstance(error, Mapping) else ""
            return Item(key=key, type="notice", text=text, at=at) if text else None
        return Item(key=key, type="compacted", text=str(item.get("summary") or ""), at=at)
    # Where a copy of a session began: nothing was said there.
    return None


def _said(item: Mapping[str, Any], key: str, at: float | None) -> Item | None:
    origin = item.get("origin")
    origin = origin if isinstance(origin, Mapping) else {}
    by, text = origin.get("kind", "user"), str(item.get("text") or "").strip()
    if by in ("skill", "plugin_command"):
        # The text is what was made of it; this is what the user gave.
        text = " ".join(str(part) for part in (f"/{origin.get('name') or origin.get('command') or ''}", origin.get("args")) if part)
    elif by == "cron":
        return Item(key=key, type="notice", text=text, at=at) if text else None
    elif by != "user":
        # Its own: that it goes on with a goal, that it tries again.
        return None
    attached = item.get("attachments")
    attached = [each for each in attached if isinstance(each, Mapping)] if isinstance(attached, list) else []
    names = [f"[{each.get('name') or each.get('kind') or ''}]" for each in attached]
    text = "\n".join(part for part in (text, *names) if part)
    return Item(key=key, type="user", text=text, at=at) if text else None


def _call(item: Mapping[str, Any], key: str, at: float | None, *, over: bool) -> Item:
    name, given, shown = str(item.get("name") or ""), item.get("input"), item.get("display")
    shown = shown if isinstance(shown, Mapping) else {}
    state = _STATES.get(str(item.get("outcome")), "ok")
    if item.get("status") == "running":
        state = "stopped" if over else "running"
    steps = _steps(shown) if state != "failed" and isinstance(given, Mapping) and isinstance(given.get("todos"), list) else ()
    if steps:
        return Item(key=key, type="plan", at=at, steps=steps)
    from nekopower.acp.updates import exit_code_of, tool_arguments

    return Item(
        key=key, type="tool", at=at, tool=name or "tool", tool_kind=_KINDS.get(name.lower(), ""),
        args=tool_arguments(given if given is not None else item.get("input_text")), state=state,
        result=str(item.get("output") or item.get("error") or ""), files=_files(shown) if state == "ok" else (),
        exit_code=exit_code_of(item.get("fields")),
    )


def _steps(shown: Mapping[str, Any]) -> tuple[Mapping[str, str], ...]:
    listed = shown.get("items") if shown.get("kind") == "todo_list" else None
    return tuple(
        {"text": step["title"], "status": _STEPS.get(str(step.get("status")), "pending")}
        for step in (listed if isinstance(listed, list) else []) if isinstance(step, Mapping) and isinstance(step.get("title"), str)
    )


def _files(shown: Mapping[str, Any]) -> tuple[Mapping[str, Any], ...]:
    """The file a call changed, by what it showed of itself before it ran."""
    path = shown.get("path")
    if not isinstance(path, str) or not path:
        return ()
    if shown.get("kind") == "file_io" and shown.get("operation") == "write":
        # Whether it was there before is not told.
        return ({"path": path, "status": "modified", "added": None, "deleted": None, "patch": None},)
    if shown.get("kind") != "diff" and (shown.get("kind") != "file_io" or shown.get("operation") != "edit"):
        return ()
    from nekopower.acp.updates import files_of

    change = {"type": "diff", "path": path, "oldText": str(shown.get("before") or ""), "newText": str(shown.get("after") or "")}
    return tuple(files_of({"content": [change]}))
