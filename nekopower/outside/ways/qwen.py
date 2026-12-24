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

"""Qwen Code: the agent it is over ACP (``qwen --acp``), asked for the sessions of one project after the other.

Written on 2026-12-24 from its source (github.com/QwenLM/qwen-code at
224ee53a, version 0.30.9), not tried on a real computer:
``packages/cli/src/acp-integration/acpAgent.ts`` for what it answers,
``packages/core/src/services/sessionService.ts`` and ``config/storage.ts``
for where it keeps what, ``packages/acp-bridge/src/transcript-replay.ts``
for how it tells what was said.

* Listing: ``session/list`` tells of one project at a time. Which there are
  is seen from its directory: ``projects/<name>/chats/<session>.jsonl``. The
  name does not lead back to the project's folder; each line of a session
  says it. Archived sessions are in ``chats/archive``, which its ACP tells
  nothing of: those are listed by the first lines of their files.
* Reading: ``qwen/status/session/transcript``, a request of its own (from
  0.20.0 on) that gives the history a page at a time, as the updates
  ``session/load`` sends, and opens nothing: no sign-in is asked for, and
  no scheduled task of the session begins to run.
* Renaming and deleting: ``renameSession`` and ``deleteSession``, requests of
  its own as well. ``session/delete`` answers the same whether there was
  such a session or not. Archiving is in its web service only.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import time
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from nekopower.outside.replay import _Turns
from nekopower.outside.talk import checked_id
from nekopower.outside.types import Abilities, Listed, Listing, OutsideRefused, Place, Reading, Turn, Way, seconds, shortened
from utils.asyncio_executor import to_thread_through_cancellation

_TRANSCRIPT = "qwen/status/session/transcript"
# The most it tells at once: sessions of a list, records of a session.
_PAGE = {"size": 100}
_RECORDS = 500
_TITLE_MAX_CHARS = 200
# What it answers with where another program has the session open, and where a session was written anew between two pages.
_WRITTEN_ELSEWHERE = -32020
_WRITTEN_ANEW = -32010
# A session not written to for this long is not at work, whatever its record ends with.
_AT_WORK_SECONDS = 600.0
# Of a session's file: how many lines at its beginning are looked at, how long one may be, and how much of its end.
_LINES, _LINE_BYTES, _END_BYTES = 10, 1_000_000, 64 * 1024
# How many sessions of a project are looked at for one that says its folder.
_TRIED = 5

_FILE = re.compile(r"[0-9a-fA-F-]{32,36}\.jsonl")
_WORKTREES = re.compile(r"[\\/]\.qwen[\\/]worktrees[\\/]")
_CHUNKS = ("user_message_chunk", "agent_message_chunk", "agent_thought_chunk")
# What it puts among the user's own words: that a task in the background is over, a goal it goes on with.
_NOT_THE_USER = ("background_notification", "goal_runtime")
# What it says in place of what a call gave back, where nothing of that is on record.
_LOST = "Tool result missing from saved history"
# The kinds of its tools that ACP has none for.
_KINDS = {"agent": "agent", "task": "agent", "ask_user_question": "ask"}


@dataclass(frozen=True, slots=True)
class _Project:
    folder: str
    # When the latest of its sessions was written to.
    changed: float


@dataclass(frozen=True, slots=True)
class _Kept:
    """What its directory holds: the projects, the archived sessions, and the names of all projects' directories."""

    projects: tuple[_Project, ...]
    archived: tuple[Listed, ...]
    names: frozenset[str]
    # Whether all of it could be looked into; and all that is archived.
    whole: bool = True
    archived_whole: bool = True


class QwenWay(Way):
    kind = "qwen-code"
    home_variable, home_folder = "QWEN_HOME", "~/.qwen"
    abilities = Abilities(
        lists="all", reads_quietly=True, timed=True, renames=True, archives=False, deletes="for_good",
        needs_folder=True, shares="links",
    )
    # Not ``session-writer-locks``: it refuses one that is a link.
    shared_folders = ("projects", "file-history", "plans")

    def _agent(self, place: Place):
        return self.talks.acp(place, ("--acp",))

    async def list(
        self, place: Place, *, since: float | None, limit: int, folders: Sequence[str], archived: bool,
    ) -> Listing:
        kept = await to_thread_through_cancellation(_kept_in, _base_of(place), since, archived)
        projects = sorted(kept.projects, key=lambda project: project.changed, reverse=True) if kept is not None else []
        rows = {row.foreign_id: row for row in kept.archived} if kept is not None else {}
        whole = kept is not None and kept.whole and all(project.folder for project in projects)
        # Its settings can put the sessions of a project elsewhere: a folder the host knows of is asked for all the same.
        asked = [(project.folder, project.changed) for project in projects if project.folder]
        asked += [(folder, None) for folder in folders if kept is None or _name_of(folder) not in kept.names]
        failure: OutsideRefused | None = None
        answered = False
        if asked:
            async with self._agent(place) as talk:
                for folder, changed in asked:
                    if limit and changed is not None and len(rows) >= limit and changed < _nth(rows.values(), limit):
                        # As many as were asked for are later than all of this one's.
                        whole = False
                        continue
                    try:
                        async for item in talk.sessions(cwd=folder, limit=limit + 1 if limit else 0, since=since, meta=_PAGE):
                            listed = _listed(item)
                            if listed is not None:
                                rows[listed.foreign_id] = listed
                        answered = True
                    except OutsideRefused as refused:
                        # (A folder it knows nothing of has none: that is no trouble.)
                        failure, whole = failure or (refused if refused.code != "gone" else None), False
                        if refused.code == "timeout" or not talk.alive:
                            break
        if failure is not None and not answered:
            raise failure
        if kept is not None and not kept.archived_whole:
            # One that is not among them may have been put away since, where it could not be looked for.
            whole = False
        told = sorted(rows.values(), key=lambda row: row.updated_at or 0.0, reverse=True)
        return Listing(rows=tuple(told[:limit] if limit else told), whole=whole and (not limit or len(told) <= limit),
                       archived_whole=kept is not None and kept.archived_whole, refused=failure)

    async def stamp(self, place: Place, listed: Listed) -> str | None:
        file = await _file_of(place, listed)
        if file is not None:
            return file.stamp
        async with self._agent(place) as talk:
            item = await _told(talk, listed)
        if item is None:
            raise OutsideRefused("gone")
        return str(item.get("updatedAt") or "")

    async def read(self, place: Place, listed: Listed) -> Reading:
        file = await _file_of(place, listed)
        if file.archived if file is not None else listed.archived:
            raise OutsideRefused("unsupported", "Qwen Code reads no archived session: it has to be taken out of the archive there first")
        folder = _project_of(listed.workdir)
        async with self._agent(place) as talk:
            for last in (False, True):
                try:
                    sent, changed = await _transcript(talk, checked_id(listed.foreign_id), folder)
                    break
                except OutsideRefused as refused:
                    if not last and _answered_with(refused) == _WRITTEN_ANEW:
                        continue
                    if refused.code == "failed" and folder and not await to_thread_through_cancellation(os.path.isdir, folder):
                        raise OutsideRefused("folder_gone", refused.detail) from refused
                    raise
        changed = file.changed if file is not None else changed
        return reading_of(sent, lately=changed is not None and time.time() - changed < _AT_WORK_SECONDS)

    async def rename(self, place: Place, listed: Listed, title: str) -> None:
        if not await self._changed(place, "renameSession", listed, title=shortened(title.strip(), _TITLE_MAX_CHARS)):
            file = await _file_of(place, listed)
            if file is not None and file.archived:
                raise OutsideRefused("unsupported", "Qwen Code renames no archived session")
            raise OutsideRefused("gone" if file is None else "failed", "Qwen Code did not take the title")

    async def delete(self, place: Place, listed: Listed) -> None:
        if await self._changed(place, "deleteSession", listed):
            return
        # It says that there was nothing to delete, or that it could not: whether the session is there tells which.
        there: Any = await _file_of(place, listed)
        if there is None:
            async with self._agent(place) as talk:
                there = await _told(talk, listed)
        if there is not None:
            raise OutsideRefused("failed", "Qwen Code did not delete the session")

    async def _changed(self, place: Place, method: str, listed: Listed, **what: Any) -> bool:
        """Have it do something to a session; returns whether it says it did."""
        async with self._agent(place) as talk:
            try:
                answer = await talk.ask(
                    method, {"sessionId": checked_id(listed.foreign_id), "cwd": _project_of(listed.workdir), **what},
                    missing="failed",
                )
            except OutsideRefused as refused:
                if _answered_with(refused) == _WRITTEN_ELSEWHERE:
                    raise OutsideRefused("in_use", refused.detail) from refused
                raise
        return isinstance(answer, Mapping) and answer.get("success") is True


def _answered_with(refused: OutsideRefused) -> Any:
    """The code its answer had: some are of its own, and mean more than that it failed."""
    return getattr(refused.__cause__, "code", None)


async def _told(talk: Any, listed: Listed) -> Mapping[str, Any] | None:
    """Return a session as its list tells it now, None where it is not in it."""
    async for item in talk.sessions(cwd=_project_of(listed.workdir) or None, meta=_PAGE):
        if item.get("sessionId") == listed.foreign_id:
            return item
    return None


async def _transcript(talk: Any, foreign_id: str, folder: str) -> tuple[list[Mapping[str, Any]], float | None]:
    """Return the history of a session as updates, the earliest first, and when it was last written to."""
    sent: list[Mapping[str, Any]] = []
    cursor = ""
    seen: set[str] = set()
    while True:
        answer = await talk.ask(_TRANSCRIPT, {
            "sessionId": foreign_id, "limit": _RECORDS, **({"cwd": folder} if folder else {}), **({"cursor": cursor} if cursor else {}),
        }, timeout=120.0)
        answer = answer if isinstance(answer, Mapping) else {}
        events = answer.get("events")
        for event in events if isinstance(events, list) else []:
            update = event.get("data") if isinstance(event, Mapping) else None
            if isinstance(update, Mapping):
                sent.append(update)
        cursor = answer.get("nextCursor")
        if not isinstance(cursor, str) or not cursor or cursor in seen:
            return sent, seconds(answer.get("lastUpdated"))
        seen.add(cursor)


def _listed(item: Mapping[str, Any]) -> Listed | None:
    if not isinstance(item.get("sessionId"), str) or not item["sessionId"]:
        return None
    meta = item.get("_meta")
    meta = meta if isinstance(meta, Mapping) else {}
    title, words = str(item.get("title") or ""), " ".join(str(meta.get("preview") or "").split())
    if not meta.get("titleSource") and title in (str(meta.get("preview") or ""), "(session)"):
        # One without a title is told with its first words in place of it, or with this.
        title = ""
    return Listed(
        foreign_id=item["sessionId"], title=title, workdir=str(item.get("cwd") or ""),
        created_at=seconds(meta.get("createdAt")), updated_at=seconds(item.get("updatedAt")), first_words=words[:300],
    )


def _nth(rows: Iterable[Listed], number: int) -> float:
    return sorted((row.updated_at or 0.0 for row in rows), reverse=True)[number - 1]


# -- what its directory holds -------------------------------------------------


@dataclass(frozen=True, slots=True)
class _File:
    changed: float
    archived: bool
    stamp: str


def _base_of(place: Place) -> Path | None:
    """The directory its ``projects`` are in: that of the account, unless a variable says another."""
    other = place.environment.get("QWEN_RUNTIME_DIR", "")
    return Path(os.path.expanduser(other)) if other else place.home


def _project_of(folder: str) -> str:
    """The project a session belongs to, by the folder it was in: a worktree it made for itself is part of the project."""
    found = [match.start() for match in _WORKTREES.finditer(folder)]
    return folder[: found[-1]] if found and found[-1] > 0 else folder


def _name_of(folder: str) -> str:
    """What the directory of a project is called (``sanitizeCwd``)."""
    return re.sub(r"[^a-zA-Z0-9]", "-", folder.lower() if os.name == "nt" else folder)


def _sessions_in(chats: Path) -> tuple[list[tuple[float, str]], bool]:
    """Blocking: the files of the sessions in a directory with when each was written to, the latest first; and whether these are all."""
    found: list[tuple[float, str]] = []
    whole = True
    try:
        with os.scandir(chats) as entries:
            for entry in entries:
                if _FILE.fullmatch(entry.name):
                    try:
                        found.append((entry.stat().st_mtime, entry.path))
                    except FileNotFoundError:
                        # Gone since.
                        continue
                    except OSError:
                        whole = False
    except (FileNotFoundError, NotADirectoryError):
        # None was ever put there: that is all of them.
        pass
    except OSError:
        whole = False
    return sorted(found, reverse=True), whole


def _kept_in(base: Path | None, since: float | None, archived: bool) -> _Kept | None:
    """Blocking: what its directory holds that was changed after ``since``; None where it cannot be told."""
    if base is None:
        return None
    projects: list[_Project] = []
    shelved: list[Listed] = []
    names: set[str] = set()
    whole = archived_whole = True
    try:
        with os.scandir(base / "projects") as entries:
            directories = [entry for entry in entries if entry.is_dir()]
    except OSError:
        return None
    for directory in directories:
        chats = Path(directory.path) / "chats"
        files, all_of_it = _sessions_in(chats)
        if all_of_it:
            # (One that could not be looked into is asked for as any the host knows the folder of.)
            names.add(directory.name)
        whole = whole and all_of_it
        if files and (since is None or files[0][0] >= since):
            projects.append(_Project(_folder_of(files, directory.name), files[0][0]))
        if not archived:
            continue
        put_away, all_of_it = _sessions_in(chats / "archive")
        archived_whole = archived_whole and all_of_it
        for changed, path in put_away:
            if since is not None and changed < since:
                continue
            try:
                row = _shelved(path, changed)
            except FileNotFoundError:
                continue
            except OSError:
                archived_whole = False
                continue
            if row is not None:
                shelved.append(row)
    return _Kept(tuple(projects), tuple(shelved), frozenset(names), whole, archived_whole)


def _folder_of(files: Sequence[tuple[float, str]], name: str) -> str:
    """The folder of the project whose directory is ``name``, as its latest sessions say it; empty where none does."""
    told = ""
    for _changed, path in files[:_TRIED]:
        records: list[dict[str, Any]] = []
        with contextlib.suppress(OSError):
            records = _beginning(path)
        said = next((record["cwd"] for record in records if isinstance(record.get("cwd"), str) and record["cwd"]), "")
        folder = _project_of(said)
        if folder and _name_of(folder) == name:
            return folder
        told = told or folder
    return told


def _beginning(path: str) -> list[dict[str, Any]]:
    """The first records of a session, those that can be read. Raises ``OSError`` where the file cannot be."""
    records: list[dict[str, Any]] = []
    with open(path, "rb") as file:
        for _ in range(_LINES):
            line = file.readline(_LINE_BYTES)
            if not line:
                break
            with contextlib.suppress(ValueError, RecursionError):
                record = json.loads(line)
                if isinstance(record, dict):
                    records.append(record)
    return records


def _shelved(path: str, changed: float) -> Listed | None:
    """Return an archived session, by what its file begins and ends with. Raises ``OSError`` where that cannot be read."""
    records = _beginning(path)
    first = records[0] if records else {}
    if not isinstance(first.get("sessionId"), str) or not first["sessionId"]:
        return None
    words = next((said for record in records if (said := _first_words(record))), "")
    return Listed(
        foreign_id=first["sessionId"], title=_title_in(path), workdir=str(first.get("cwd") or ""),
        created_at=seconds(first.get("timestamp")), updated_at=changed, archived=True, first_words=words[:300],
    )


def _first_words(record: Mapping[str, Any]) -> str:
    if record.get("type") != "user" or record.get("subtype"):
        return ""
    payload, message = record.get("systemPayload"), record.get("message")
    if isinstance(payload, Mapping) and isinstance(payload.get("displayText"), str):
        return " ".join(payload["displayText"].split())
    parts = message.get("parts") if isinstance(message, Mapping) else None
    for part in parts if isinstance(parts, list) else []:
        if isinstance(part, Mapping) and isinstance(part.get("text"), str):
            return " ".join(part["text"].split())
    return ""


def _title_in(path: str) -> str:
    """The title a session was given last: it is written into its file, and again now and then so that it stays near the end."""
    lines: list[bytes] = []
    with contextlib.suppress(OSError), open(path, "rb") as file:
        file.seek(max(0, file.seek(0, os.SEEK_END) - _END_BYTES))
        lines = file.read().splitlines()
    for line in reversed(lines):
        if b'"custom_title"' not in line:
            continue
        with contextlib.suppress(ValueError, RecursionError):
            record = json.loads(line)
            payload = record.get("systemPayload") if isinstance(record, dict) else None
            if isinstance(payload, dict) and isinstance(payload.get("customTitle"), str):
                return payload["customTitle"].strip()
    return ""


async def _file_of(place: Place, listed: Listed) -> _File | None:
    return await to_thread_through_cancellation(_found_file, _base_of(place), listed.workdir, checked_id(listed.foreign_id))


def _found_file(base: Path | None, workdir: str, foreign_id: str) -> _File | None:
    """Blocking: the file of a session, None where it is not found."""
    if base is None or not _FILE.fullmatch(f"{foreign_id}.jsonl"):
        return None
    projects = base / "projects"
    names = [_name_of(_project_of(workdir))] if workdir else []
    with contextlib.suppress(OSError), os.scandir(projects) as entries:
        # Where it should be first: the others only where it is not there.
        names += [entry.name for entry in entries]
    for name in names:
        for archived in (False, True):
            path = projects / name / "chats" / ("archive" if archived else "") / f"{foreign_id}.jsonl"
            with contextlib.suppress(OSError):
                told = os.stat(path)
                late = time.time() - told.st_mtime < _AT_WORK_SECONDS
                # That a turn is no longer taken to be under way is a change as well (``reading_of``).
                return _File(told.st_mtime, archived, f"{told.st_mtime_ns}:{told.st_size}:{int(late)}{int(archived)}")
    return None


# -- what was said ------------------------------------------------------------


def _record_of(meta: Mapping[str, Any]) -> str:
    """The record of its file an update was made from: it stays, and no other has its id."""
    if isinstance(meta.get("qwen.session.recordId"), str):
        return meta["qwen.session.recordId"]
    transcript = meta.get("qwenTranscript")
    ids = transcript.get("sourceRecordIds") if isinstance(transcript, Mapping) else None
    return ids[0] if isinstance(ids, list) and ids and isinstance(ids[0], str) else ""


def _plain(update: Mapping[str, Any], meta: Mapping[str, Any]) -> dict[str, Any] | None:
    """Return an update with what it adds of its own under the names the protocol has for it; None for one to leave out."""
    kind = update.get("sessionUpdate")
    plain = dict(update)
    content = update.get("content")
    if kind in _CHUNKS:
        if kind == "user_message_chunk" and meta.get("source") in _NOT_THE_USER:
            return None
        plain["messageId"] = _record_of(meta) or update.get("messageId")
        if isinstance(content, Mapping) and content.get("type") in ("image", "audio", "resource_link", "resource"):
            plain["content"] = {"type": "text", "text": f"\n[{content.get('name') or content.get('uri') or content['type']}]"}
    elif kind in ("tool_call", "tool_call_update"):
        if isinstance(meta.get("toolName"), str) and meta["toolName"]:
            plain["name"] = meta["toolName"]
        if kind == "tool_call_update" and _shown(content).startswith(_LOST):
            # Said of every call without a result once all is read: it is one that never ended, or has not yet.
            return None
    return plain


def _shown(content: Any) -> str:
    """The first text a call shows of itself."""
    first = content[0] if isinstance(content, list) and content else None
    inner = first.get("content") if isinstance(first, Mapping) else None
    return str(inner.get("text") or "") if isinstance(inner, Mapping) else ""


def reading_of(sent: Iterable[Mapping[str, Any]], *, lately: bool = False) -> Reading:
    """Return the turns of a history. ``lately``: it was written to a moment ago, so that the last one may be under way."""
    made = _Turns()
    cancelled: set[int] = set()
    for update in sent:
        meta = update.get("_meta")
        meta = meta if isinstance(meta, Mapping) else {}
        if meta.get("promptCancelled") and made._items:
            cancelled.add(len(made.turns))
        plain = _plain(update, meta)
        if plain is not None:
            made.take(plain)
    made._close()
    turns = [_kinds_told(turn) for turn in made.turns]
    for number in cancelled:
        if number < len(turns):
            turns[number] = replace(turns[number], end="stopped")
    if turns and turns[-1].end == "done" and turns[-1].items[-1].type != "reply":
        # Nothing says that a turn is over: one that ends without a word has not come to its end.
        turns[-1] = _under_way(turns[-1]) if lately else replace(turns[-1], end="stopped")
    return Reading(turns=tuple(turns))


def _kinds_told(turn: Turn) -> Turn:
    return replace(turn, items=tuple(
        replace(item, tool_kind=_KINDS.get(item.tool, "")) if item.type == "tool" and item.tool_kind == "other" else item
        for item in turn.items
    ))


def _under_way(turn: Turn) -> Turn:
    items = tuple(replace(item, state="running") if item.type == "tool" and item.state == "stopped" else item for item in turn.items)
    return replace(turn, items=items, end=None, ended_at=None)
