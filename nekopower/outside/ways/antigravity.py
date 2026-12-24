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

"""Antigravity: ``agy acp`` for the list of its command line's sessions, and the plain records it keeps for what was said.

It has several stores of sessions that know nothing of each other, each a
directory below ``~/.gemini`` and laid out the same:

* ``antigravity-cli``, of its command line: listed over ACP, gone on with,
  deleted with its own command (``agy conversations clean``).
* ``antigravity`` and ``antigravity-ide``, of its desktop app and its IDE.
  ACP refuses these, and its support says that nobody else is to call the
  service the app runs on this computer. So they are only looked at
  (``Listed.only_read``): listed from a copy of the index the app keeps. The
  address and the secret of that service (``daemon/``) are never read.

What was said is read from ``transcript_full.jsonl``, a line for each step.
That changes nothing, asks for no sign-in, and tells the times, which ACP
does not. Its makers do not promise to keep its form.

It is closed source. This was written on 2026-12-24 for agy 1.6.1 to 1.6.3
and the app 2.43.0 from its documents (https://antigravity.google/docs/ :
``ide/extensions/acp``, ``cli/conversations``, ``cli/troubleshooting``,
``hooks``) and, for the files, from what public projects recorded of them
(soodoh/stead, hearsay-tools/squawk, LiuTianjie/LinkShell,
juan7732/claude-code-session-visualizer). It was not tried on a real computer.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import shutil
import sqlite3
import tempfile
import time
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from nekopower.outside.replay import turns_of
from nekopower.outside.talk import checked_id
from nekopower.outside.types import Abilities, Item, Listed, Listing, OutsideRefused, Place, Reading, Turn, Way, seconds

logger = logging.getLogger(__name__)

_ACP = ("acp",)
_CLI = "antigravity-cli"
_APPS = ("antigravity", "antigravity-ide")
_INDEX = "conversation_summaries.db"
# Of the ACP server it had before ``agy acp``, which lists these too and moves one over as it opens it.
_FORMER = "antigravity-acp"
# The second has long texts cut short.
_RECORDS = ("transcript_full.jsonl", "transcript.jsonl")
# Its ids are UUIDs. They become parts of paths here, where a colon or a dot would mean something.
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")
# Its index is copied while the app may be writing to it: how often that is tried, and how long is waited in between.
_TRIES = 3
_PAUSE_SECONDS = 0.1
_COLUMNS = (
    "conversation_id", "title", "preview", "workspace_uris", "last_modified_time", "step_count", "nesting_depth",
    "parent_conversation_id", "agent_name", "app_data_dir",
)
# A session not written to for this long is not at work, whatever its record ends with.
_AT_WORK_SECONDS = 600.0

# Of a step: ``RUNNING`` was seen in records, the others are in the definitions its program carries.
_RUNNING = ("RUNNING", "GENERATING", "QUEUED", "PENDING", "WAITING")
_STOPPED = ("CANCELED", "CANCELLED", "INTERRUPTED")
_FAILED = ("ERROR", "INVALID")
# By the names its documents have (``hooks``), those it had before, and what records of old call the result of one.
_KINDS = {
    "read_file": "read", "view_file": "read",
    "list_dir": "search", "list_directory": "search", "grep_search": "search", "find_by_name": "search",
    "edit_file": "edit", "replace_file_content": "edit", "multi_replace_file_content": "edit", "code_action": "edit",
    "write_file": "write", "write_to_file": "write",
    "run_command": "shell", "manage_task": "shell",
    "search_web": "web", "read_url_content": "web",
    "invoke_subagent": "agent", "define_subagent": "agent", "manage_subagents": "agent", "send_message": "agent",
    "call_mcp_tool": "plugin", "list_resources": "plugin", "read_resource": "plugin",
    "ask_question": "ask", "update_steps": "todo",
}
# What a call is about, by the first of its arguments that is there. ``toolSummary`` is its own word for it.
_ABOUT = ("toolSummary", "CommandLine", "Path", "TargetFile", "AbsolutePath", "Query", "query", "Url", "ToolName")
_REQUEST = re.compile(r"<USER_REQUEST>(.*?)(?:</USER_REQUEST>|\Z)", re.DOTALL)
# The sentence before a message of the system names the tag as well: what is in the last one is meant.
_MESSAGE = re.compile(r".*<SYSTEM_MESSAGE[^>]*>(.*?)(?:</SYSTEM_MESSAGE>.*|\Z)", re.DOTALL)
_ENVELOPE = re.compile(r"\[Message\] (?:\w+=\S* )*?content=")
_TIMES = re.compile(r"\s*(Created|Completed) At: *([^\r\n]*)(?:\r?\n|\Z)")
_EXIT = re.compile(r"(?:exited with code|failed with exit code:?) *(-?\d+)")
_QUOTED = re.compile(r'"(?:[^"\\]|\\.)*"', re.DOTALL)
_TITLE = re.compile(r'(?:[^"]|"(?:[^"\\]|\\.)*")*?\btitle\s*:\s*"((?:[^"\\]|\\.)*)"', re.DOTALL)
_ESCAPED = re.compile(rb"\\([0-7]{1,3}|[xX][0-9a-fA-F]{1,2}|.)", re.DOTALL)
_NAMED_ESCAPES = {b"n": b"\n", b"r": b"\r", b"t": b"\t"}


class AntigravityWay(Way):
    kind = "antigravity"
    home_folder = "~/.gemini"
    # ``already``: there is one sign-in for the whole computer, and no session says whose it is.
    # ``reads_quietly`` is said of its records. Only a session that has none is opened to be read (``read``).
    abilities = Abilities(
        lists="all", reads_quietly=True, timed=True, renames=False, archives=False, deletes="with_children",
        needs_folder=False, shares="already",
    )

    def alone(self, home: Path | None) -> bool:
        # The app and the IDE keep an index of their own: many have one of them, and not the command line.
        home = home if home is not None else Path(self.home_folder).expanduser()
        return any((home / name / _INDEX).is_file() for name in _APPS)

    async def list(
        self, place: Place, *, since: float | None, limit: int, folders: Sequence[str], archived: bool,
    ) -> Listing:
        told: list[Listed] = []
        refused: OutsideRefused | None = None
        # Never ``session/new``: that leaves an empty session among the user's.
        try:
            async with self.talks.acp(_plainly(place), _ACP) as talk:
                async for item in talk.sessions(limit=limit + 1 if limit else 0, since=since):
                    listed = _listed(item)
                    if listed is not None:
                        told.append(listed)
        except OutsideRefused as exc:
            # Those of the desktop app are told all the same: nothing of its is asked for them.
            refused = exc
        listing = await asyncio.to_thread(_with_the_apps, _home(place), told, since, limit, archived)
        if refused is None:
            return listing
        if not place.command:
            # No trouble where there is nothing but the app. What a command line that was there once left is not told of.
            return replace(listing, whole=listing.whole and not await asyncio.to_thread(_had_a_command_line, _home(place)))
        if not listing.rows:
            raise refused
        return replace(listing, whole=False, refused=refused)

    async def in_use(self, place: Place, listed: Listed) -> bool:
        # Going on with one that is open, what is said last in one of the two is written over what was said in the other.
        return is_active(await self.talks.run(_plainly(place), ("conversations", "list", "--limit", "0")), listed.foreign_id)

    async def stamp(self, place: Place, listed: Listed) -> str | None:
        found = await asyncio.to_thread(_stamp, _home(place), listed)
        if found is not None:
            return found
        if not listed.only_read:
            async with self.talks.acp(_plainly(place), _ACP) as talk:
                async for item in talk.sessions():
                    if item.get("sessionId") == listed.foreign_id:
                        return str(item.get("updatedAt") or "") or None
        raise OutsideRefused("gone")

    async def read(self, place: Place, listed: Listed) -> Reading:
        there, turns = await asyncio.to_thread(_recorded, _home(place), listed)
        if turns:
            return Reading(turns=tuple(turns))
        if listed.only_read:
            raise OutsideRefused("failed", "there is nothing in its record that can be read") if there else OutsideRefused("gone")
        folder = listed.workdir
        if folder and not await asyncio.to_thread(Path(folder).is_dir):
            raise OutsideRefused("folder_gone", folder)
        # One that opened a session before does not see what was said in it elsewhere since: a new one each time.
        async with self.talks.acp(_plainly(place), _ACP, name=f"load:{uuid.uuid4().hex}") as talk:
            return turns_of(await talk.loaded(checked_id(listed.foreign_id), folder or str(Path.home())))

    async def delete(self, place: Place, listed: Listed) -> None:
        if listed.only_read:
            raise OutsideRefused("unsupported")
        foreign_id, home = checked_id(_fit(listed.foreign_id)), _home(place)
        # It leaves alone what another program of its own has open: that is not to be the one started here.
        await self.talks.let_go(place.kind, place.account)
        try:
            said = await self.talks.run(_plainly(place), ("conversations", "clean", foreign_id, "--yes"))
        except OutsideRefused as refused:
            if refused.code != "failed" or await asyncio.to_thread(_kept_in, home, foreign_id):
                raise
            # It knows of no such session: gone already.
            return
        store = await asyncio.to_thread(_kept_in, home, foreign_id)
        if store:
            # It passes over one that is open elsewhere, and does not fail for it.
            raise OutsideRefused("in_use" if store == _CLI else "failed", said)


def is_active(table: str, foreign_id: str) -> bool:
    """Whether a session is open somewhere, as the table of them has it (docs/cli/conversations: ``ID SIZE MODIFIED STATUS TITLE``).

    By its column, which the line of the headings says the place of, else
    after a size and a time of two words each: a title may have the word too.
    """
    at: tuple[int, int] | None = None
    for line in table.splitlines():
        words = line.split()
        if words[:1] == ["ID"] and "STATUS" in words and "TITLE" in words:
            at = line.index("STATUS"), line.index("TITLE")
        elif words[:1] == [foreign_id]:
            status = line[at[0] : at[1]].strip() if at is not None else words[5] if len(words) > 5 else ""
            return status.lower() == "active"
    return False


# -- the program, and where its things are ------------------------------------


def _home(place: Place) -> Path:
    return place.home if place.home is not None else Path(AntigravityWay.home_folder).expanduser()


def _had_a_command_line(home: Path) -> bool:
    try:
        return any((home / name).exists() for name in (_CLI, _FORMER))
    except OSError:
        # That it cannot be looked into says nothing of what is in it.
        return True


def _plainly(place: Place) -> Place:
    """Return the place without what says "you run inside of Antigravity": it would use the directory of the app then."""
    if not place.command:
        raise OutsideRefused(*place.unfit)
    off = "AGY_CLI_DISABLE_AUTO_UPDATE"
    kept = {
        name: value for name, value in place.environment.items()
        if not name.upper().startswith("ANTIGRAVITY_") and name.upper() != off
    }
    return replace(place, environment={**kept, off: "true"})


def _fit(foreign_id: str) -> str:
    if not _ID.fullmatch(foreign_id):
        raise OutsideRefused("failed", "the session has an id that cannot be used")
    return foreign_id


def _records(home: Path, listed: Listed) -> list[Path]:
    """The records there may be of a session, the best first."""
    foreign_id = _fit(listed.foreign_id)
    stores = (*_APPS, _CLI, _FORMER) if listed.only_read else (_CLI, _FORMER, *_APPS)
    return [_logs(home / store, foreign_id) / name for store in stores for name in _RECORDS]


def _logs(store: Path, foreign_id: str) -> Path:
    return store / "brain" / foreign_id / ".system_generated" / "logs"


def _is_recorded(store: Path, foreign_id: str) -> bool:
    return any((_logs(store, foreign_id) / name).is_file() for name in _RECORDS)


def _kept(store: Path) -> frozenset[str]:
    """The sessions a store has itself (``conversations/<id>.db``, ``.pb`` before): a record may be left of one deleted."""
    try:
        return frozenset(path.stem for path in (store / "conversations").iterdir() if not path.name.endswith(("-wal", "-shm")))
    except OSError:
        return frozenset()


def _kept_in(home: Path, foreign_id: str) -> str:
    """Which store has a session of the command line; empty for none."""
    return next((store for store in (_CLI, _FORMER) if foreign_id in _kept(home / store)), "")


# -- the list -------------------------------------------------------------------


def _listed(item: Mapping[str, Any]) -> Listed | None:
    foreign_id = item.get("sessionId")
    if not isinstance(foreign_id, str) or not _ID.fullmatch(foreign_id):
        return None
    return Listed(
        foreign_id=foreign_id, title=item["title"].strip() if isinstance(item.get("title"), str) else "",
        workdir=folder_of(item.get("cwd")), updated_at=seconds(item.get("updatedAt")),
    )


def folder_of(told: Any) -> str:
    """Return a folder as this system writes it.

    It may be told as a ``file:`` address, and on Windows it was
    ``/D:/a%20b`` in what ``agy`` listed before 1.5.32.
    """
    if not isinstance(told, str):
        return ""
    folder = told.strip()
    if folder.startswith("file://"):
        host, slash, path = folder[len("file://"):].partition("/")
        folder = unquote(slash + path)
        if host and host.lower() != "localhost":
            return "\\\\" + host + folder.replace("/", "\\")
    elif "://" in folder:
        # On another computer.
        return ""
    elif re.match(r"/[A-Za-z](?::|%3[Aa])/", folder):
        folder = unquote(folder)
    return folder[1:].replace("/", "\\") if re.match(r"/[A-Za-z]:/", folder) else folder


def _latest(row: Listed) -> float:
    return row.updated_at or 0.0


def _with_the_apps(home: Path, told: Sequence[Listed], since: float | None, limit: int, archived: bool) -> Listing:
    """Blocking: return the sessions of the command line, as ``agy`` told them, with those of the app and the IDE."""
    whole, refused = not limit or len(told) <= limit, None
    cli, rows = home / _CLI, {}
    kept = _kept(cli)
    for listed in told:
        if kept and listed.foreign_id not in kept and _is_recorded(cli, listed.foreign_id):
            # Deleted: its record is left, and its index has it again the next time it starts.
            continue
        title, put_away = _noted(cli, listed.foreign_id)
        rows[listed.foreign_id] = replace(listed, title=listed.title or title, archived=put_away)
    for name in _APPS:
        try:
            more = _of_an_app(home / name, since, limit, archived)
        except (OSError, sqlite3.Error) as exc:
            logger.warning("the sessions in %s could not be listed: %s", home / name, exc)
            # The others are told, and that these are missing.
            whole, refused = False, OutsideRefused("failed", f"{name}: {exc}")
            continue
        for listed in more:
            rows.setdefault(listed.foreign_id, listed)
    ordered = sorted((row for row in rows.values() if archived or not row.archived), key=_latest, reverse=True)
    if limit and len(ordered) > limit:
        return Listing(rows=tuple(ordered[:limit]), whole=False, refused=refused)
    return Listing(rows=tuple(ordered), whole=whole, refused=refused)


def _of_an_app(store: Path, since: float | None, limit: int, archived: bool) -> list[Listed]:
    """Return the sessions of the app or the IDE, the latest first: one more than ``limit`` where there are more."""
    rows = [listed for listed in (_row(row, store.name) for row in _index(store)) if listed is not None]
    found: list[Listed] = []
    for listed in sorted(rows, key=_latest, reverse=True):
        if since is not None and listed.updated_at is not None and listed.updated_at < since:
            continue
        # The index has many of which nothing else is left.
        if not _is_recorded(store, listed.foreign_id):
            continue
        title, put_away = _noted(store, listed.foreign_id)
        if put_away and not archived:
            continue
        found.append(replace(listed, title=title or listed.title, archived=put_away))
        if limit and len(found) > limit:
            break
    return found


def _index(store: Path) -> list[dict[str, Any]]:
    """Return the rows of the index of a store, read from a copy.

    Even to read a database SQLite writes beside it, and the app watches
    that directory. What was not written into it yet (``-wal``) is copied
    along; both have to be as they were once that is done.
    """
    index = store / _INDEX
    parts = (index, index.with_name(index.name + "-wal"))
    with tempfile.TemporaryDirectory(prefix="neko-antigravity-", ignore_cleanup_errors=True) as folder:
        for attempt in range(_TRIES):
            if attempt:
                time.sleep(_PAUSE_SECONDS)
            before = [_written(part) for part in parts]
            if before[0] is None:
                return []
            copies = [Path(folder) / part.name for part in parts]
            with contextlib.suppress(FileNotFoundError):
                for part, copy, had in zip(parts, copies, before):
                    copy.unlink(missing_ok=True)
                    if had is not None:
                        shutil.copyfile(part, copy)
                if [_written(part) for part in parts] == before:
                    return _rows(copies[0], logged=bool(before[1] and before[1][0]))
        raise OSError("its index was written to each time it was copied")


def _written(path: Path) -> tuple[int, int] | None:
    """How large a file is and when it was written to; None where it is not there."""
    try:
        told = path.stat()
    except FileNotFoundError:
        return None
    return told.st_size, told.st_mtime_ns


def _rows(copy: Path, *, logged: bool) -> list[dict[str, Any]]:
    # Without a log beside it a database that keeps one opens for reading only as something that never changes.
    how = "mode=ro" if logged else "mode=ro&immutable=1"
    with contextlib.closing(sqlite3.connect(f"{copy.as_uri()}?{how}", uri=True)) as connection:
        connection.text_factory = lambda text: text.decode("utf-8", "replace")
        has = {row[1] for row in connection.execute("PRAGMA table_info(conversation_summaries)")}
        if _COLUMNS[0] not in has:
            raise sqlite3.DatabaseError("its index has another form")
        names = [name for name in _COLUMNS if name in has]
        return [dict(zip(names, row)) for row in connection.execute(f"SELECT {', '.join(names)} FROM conversation_summaries")]


def _row(row: Mapping[str, Any], store: str) -> Listed | None:
    foreign_id = row.get("conversation_id")
    if not isinstance(foreign_id, str) or not _ID.fullmatch(foreign_id):
        return None
    owner = re.split(r"[/\\]", str(row.get("app_data_dir") or "").rstrip("/\\"))[-1]
    if owner and owner != store:
        # The app and the command line each have rows of the other.
        return None
    if any(row.get(name) not in (None, "", 0, "0") for name in ("nesting_depth", "parent_conversation_id", "agent_name")):
        # One another session started is part of that one.
        return None
    if row.get("step_count") == 0:
        return None
    changed = seconds(row.get("last_modified_time"))
    try:
        folders = json.loads(str(row.get("workspace_uris") or "[]"))
    except (ValueError, RecursionError):
        folders = []
    return Listed(
        foreign_id=foreign_id, title=str(row.get("title") or "").strip(),
        workdir=folder_of(folders[0]) if isinstance(folders, list) and folders else "",
        # The year 1 stands for never.
        updated_at=changed if changed is not None and changed > 0 else None,
        first_words=" ".join(_asked(str(row.get("preview") or "")).split())[:300], only_read=True,
    )


def _noted(store: Path, foreign_id: str) -> tuple[str, bool]:
    """Return the name the user gave a session, and whether it is archived (``annotations``, protobuf written as text)."""
    try:
        text = (store / "annotations" / f"{foreign_id}.pbtxt").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return "", False
    named = _TITLE.match(text)
    return (
        _unescaped(named.group(1)).strip() if named else "",
        re.search(r"\barchived\s*:\s*true\b", _QUOTED.sub('""', text)) is not None,
    )


def _unescaped(text: str) -> str:
    def one(found: re.Match[bytes]) -> bytes:
        code = found.group(1)
        if code[0] in b"01234567":
            return bytes([int(code, 8) & 0xFF])
        if len(code) > 1:
            return bytes([int(code[1:], 16)])
        return _NAMED_ESCAPES.get(code, code)

    # What is not ASCII may be there as the bytes it is written with.
    return _ESCAPED.sub(one, text.encode("utf-8", "replace")).decode("utf-8", "replace")


# -- one session ------------------------------------------------------------------


def _lately(changed_ns: int) -> bool:
    return time.time() - changed_ns / 1e9 < _AT_WORK_SECONDS


def _stamp(home: Path, listed: Listed) -> str | None:
    """Blocking: return what tells whether the record of a session was written to; None where it has none."""
    for path in _records(home, listed):
        try:
            written = _written(path)
        except OSError as exc:
            raise OutsideRefused("failed", str(exc)) from exc
        if written is not None and written[0]:
            # That a turn is no longer taken to be under way is a change as well (``turns_in``).
            return f"{written[0]}:{written[1]}:{int(_lately(written[1]))}"
    return None


def _recorded(home: Path, listed: Listed) -> tuple[bool, list[Turn]]:
    """Blocking: return whether there is a record of a session, and the turns of the first that has any."""
    there = False
    for path in _records(home, listed):
        try:
            written = _written(path)
            if written is None:
                continue
            there = True
            with path.open(encoding="utf-8-sig", errors="replace") as lines:
                turns = turns_in(lines, lately=_lately(written[1]))
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise OutsideRefused("failed", str(exc)) from exc
        if turns:
            return True, turns
    return there, []


def turns_in(lines: Iterable[str], *, lately: bool | None = None) -> list[Turn]:
    """Return the turns a record comes to; each begins with what the user said.

    The last one is under way where its last step runs, or where a call of
    the model's last answer has no result yet. ``lately`` says whether the
    record was written to a moment ago, where that is known: if it was, one
    that ends with a result waits for the model and is under way as well,
    and if it was not, nothing is.
    """
    made = _Turns()
    for name, step in _steps(lines):
        made.take(name, step)
    return [
        turn for number, held in enumerate(made.turns, 1)
        if (turn := held.made(last=number == len(made.turns), lately=lately)).items
    ]


def _steps(lines: Iterable[str]) -> list[tuple[str, Mapping[str, Any]]]:
    """Return the steps of a record that still hold, in their order, each with a name that stays the same.

    A number that comes again is either a step written anew as it ends, which
    takes the place of the one that ran, or the user went back to there: what
    came after it is no longer so.
    """
    kept: list[tuple[int | None, str, Mapping[str, Any]]] = []
    for line_number, line in enumerate(lines):
        try:
            step = json.loads(line)
        except (ValueError, RecursionError):
            # The last one may be half written.
            continue
        if not isinstance(step, dict):
            continue
        number = _number(step)
        if number is None:
            kept.append((None, f"line-{line_number}", step))
            continue
        new = (number, str(number), step)
        said = step.get("type") == "USER_INPUT"
        # After the last one with a lower number, and what has none and follows that.
        at = len(kept)
        for index in range(len(kept) - 1, -1, -1):
            there = kept[index][0]
            if there is not None:
                if there <= number:
                    break
                at = index
        else:
            index = -1
        if index >= 0 and kept[index][0] == number:
            if kept[index][2].get("status") in _RUNNING and not said:
                kept[index] = new
            else:
                kept[index:] = [new]
            continue
        if said:
            del kept[at:]
        kept.insert(at, new)
    return [(name, step) for _there, name, step in kept]


def _number(step: Mapping[str, Any]) -> int | None:
    number = step.get("step_index")
    return number if type(number) is int and number >= 0 else None


def _plain(value: Any) -> str:
    """The text of a field that is one, or an object or a list with some in it."""
    if isinstance(value, Mapping):
        value = value.get("text")
    if isinstance(value, list):
        value = "\n".join(part for part in map(_plain, value) if part)
    # Half of a pair, where a text was cut, cannot be stored.
    return value.encode("utf-8", "replace").decode("utf-8") if isinstance(value, str) else ""


def _asked(content: str) -> str:
    """What the user said, without what Antigravity put around it."""
    found = _REQUEST.findall(content)
    return "\n\n".join(part.strip() for part in found).strip() if found else content.strip()


def _with_media(step: Mapping[str, Any]) -> str:
    media = step.get("media")
    names = [
        next((str(item[name]) for name in ("name", "filename", "path", "uri", "mime_type", "mimeType") if item.get(name)), "file")
        for item in (media if isinstance(media, list) else []) if isinstance(item, Mapping)
    ]
    return "\n".join(part for part in (_asked(_plain(step.get("content"))), *(f"[{name}]" for name in names)) if part)


def _message(step: Mapping[str, Any]) -> str:
    content = _plain(step.get("content"))
    found = _MESSAGE.fullmatch(content)
    text = (found.group(1) if found else content).strip()
    envelope = _ENVELOPE.match(text)
    return text[envelope.end():].strip() if envelope else text


@dataclass(slots=True)
class _Call:
    """A call of a tool, and what came of it."""

    key: str
    tool: str
    kind: str
    args: dict[str, Any]
    at: float | None
    # ``""``: it has no result yet.
    state: str = ""
    result: str = ""
    exit_code: int | None = None

    def ends(self, step: Mapping[str, Any], text: str, began: float | None) -> None:
        status = step.get("status")
        wrong = _plain(step.get("error")).strip()
        self.at = began or self.at
        self.result = text or wrong
        if self.kind == "shell":
            code = step.get("exit_code")
            # Said before what the command wrote, which may say anything.
            head = re.split(r"(?im)^(?:command )?output:", text, maxsplit=1)[0]
            found = _EXIT.search(head)
            self.exit_code = code if type(code) is int else int(found.group(1)) if found else None
        if status in _RUNNING:
            self.state = "running"
        elif status in _STOPPED:
            self.state = "stopped"
        else:
            self.state = "failed" if status in _FAILED or wrong or step.get("type") == "ERROR_MESSAGE" or self.exit_code else "ok"

    def item(self, *, over: bool) -> Item:
        state: Any = self.state
        if state in ("", "running"):
            # What still ran when the model went on is a task in the background: the call gave back which.
            state = "running" if not over else "ok" if self.result else "stopped"
        about = [self.args[name].strip() for name in _ABOUT if isinstance(self.args.get(name), str)]
        return Item(
            key=self.key, type="tool", at=self.at, tool=self.tool, tool_kind=self.kind, args=self.args,
            title=next(filter(None, about), "")[:300], state=state, result=self.result, exit_code=self.exit_code,
            files=_files(self.kind, self.args) if state == "ok" else (),
        )


@dataclass(slots=True)
class _Open:
    """A turn as it is put together."""

    key: str
    at: float | None = None
    until: float | None = None
    parts: list[Item | _Call] = field(default_factory=list)
    # The calls of the model's last answer in it.
    calls: list[_Call] = field(default_factory=list)
    status: str = ""
    # What went wrong in its last step, where that is all the step says.
    wrong: str = ""
    # It is the model's turn to say something.
    awaits: bool = False

    def made(self, *, last: bool, lately: bool | None) -> Turn:
        waits = self.status in _RUNNING or any(not call.state for call in self.calls)
        end: Any = "done"
        if self.status in _STOPPED:
            end = "stopped"
        elif self.wrong:
            end = "failed"
        elif waits:
            end = None if last and lately is not False else "stopped"
        elif self.awaits and not (last and lately is None):
            end = None if last and lately else "stopped"
        # Told as how the turn ended, and not once more in it.
        parts = self.parts[:-1] if end == "failed" else self.parts
        return Turn(
            key=self.key, items=tuple(part.item(over=end is not None) if isinstance(part, _Call) else part for part in parts),
            at=self.at, ended_at=self.until if end is not None else None, end=end, error=self.wrong if end == "failed" else "",
        )


class _Turns:
    def __init__(self) -> None:
        self.turns: list[_Open] = []
        # The number of the model's last answer, its calls, and how many steps came since that are no results.
        self._answer: int | None = None
        self._calls: list[_Call] = []
        self._between = 0

    def take(self, name: str, step: Mapping[str, Any]) -> None:
        kind, source, at = str(step.get("type") or ""), str(step.get("source") or ""), seconds(step.get("created_at"))
        said = kind == "USER_INPUT" and not source.startswith("SYSTEM")
        if said or not self.turns:
            # With its time: where the user went back, another turn may have the number of an earlier one.
            self.turns.append(_Open(key=f"turn:{name}:{step.get('created_at') or ''}", at=at))
        turn = self.turns[-1]
        turn.status, turn.wrong = str(step.get("status") or ""), ""
        turn.until = max((each for each in (turn.until, at) if each is not None), default=None)
        if said:
            turn.awaits = True
            self._add(name, "user", _with_media(step), at)
        elif kind == "PLANNER_RESPONSE":
            self._answered(name, step, at)
            return
        elif kind == "CHECKPOINT":
            self._add(name, "compacted", _plain(step.get("content")).strip(), at, always=True)
        elif kind not in ("USER_INPUT", "SYSTEM_MESSAGE") and (
            call := self._meant(name, kind, source, _number(step), at)
        ) is not None:
            text, began, ended = _result(step)
            call.ends(step, text, began)
            turn.until = max((each for each in (turn.until, ended) if each is not None), default=None)
            turn.awaits = True
            return
        elif kind == "ERROR_MESSAGE":
            self._add(name, "notice", _plain(step.get("error")).strip() or _plain(step.get("content")).strip() or "Error", at)
            turn.wrong = turn.parts[-1].text
        else:
            self._add(name, "notice", _message(step), at)
        self._between += 1

    def _add(self, name: str, kind: Any, text: str, at: float | None, *, always: bool = False) -> None:
        if text or always:
            self.turns[-1].parts.append(Item(key=f"{name}:{kind}", type=kind, text=text, at=at))

    def _answered(self, name: str, step: Mapping[str, Any], at: float | None) -> None:
        turn = self.turns[-1]
        self._add(name, "thinking", _plain(step.get("thinking")).strip(), at)
        self._add(name, "reply", _plain(step.get("content")).strip(), at)
        calls = step.get("tool_calls")
        self._answer, self._between = _number(step), 0
        self._calls = turn.calls = [
            _call(f"{name}:call:{number}", call, at)
            for number, call in enumerate(calls if isinstance(calls, list) else []) if isinstance(call, Mapping)
        ]
        turn.parts.extend(self._calls)
        turn.awaits = bool(self._calls)
        wrong = _plain(step.get("error")).strip()
        if wrong:
            self._add(f"{name}:error", "notice", wrong, at)
            turn.wrong = wrong

    def _meant(self, name: str, kind: str, source: str, number: int | None, at: float | None) -> _Call | None:
        """Return the call a step is the result of; one of its own for a result of none that is known, None for no result.

        A result says nothing of its call. It is as many steps after the
        model's answer as the call is in it, also where the result of another
        is not on record; failing that, the first call that has none has it.
        """
        if kind != "ERROR_MESSAGE" and kind != "GENERIC" and source != "MODEL":
            return None
        left = [call for call in self._calls if not call.state]
        if left:
            at_number = number - self._answer - 1 - self._between if number is not None and self._answer is not None else -1
            by_number = self._calls[at_number] if 0 <= at_number < len(self._calls) else left[0]
            return left[0] if by_number.state else by_number
        if kind == "ERROR_MESSAGE":
            return None
        alone = _call(f"{name}:call", {"name": kind.lower()}, at)
        self.turns[-1].parts.append(alone)
        return alone


def _call(key: str, call: Mapping[str, Any], at: float | None) -> _Call:
    name = str(call.get("name") or "tool")
    args = call.get("args")
    if isinstance(args, str):
        with contextlib.suppress(ValueError, RecursionError):
            args = json.loads(args)
    kind = _KINDS.get(name, "plugin" if name.startswith("mcp_") else "")
    return _Call(key=key, tool=name, kind=kind, args=dict(args) if isinstance(args, Mapping) else {}, at=at)


def _result(step: Mapping[str, Any]) -> tuple[str, float | None, float | None]:
    """Return what a tool gave back, when it began and when it ended: the text begins with those, once or more."""
    text, began, ended = _plain(step.get("content")), None, None
    while (found := _TIMES.match(text)) is not None:
        if found.group(1) == "Created":
            began = began or seconds(found.group(2))
        else:
            ended = seconds(found.group(2)) or ended
        text = text[found.end():]
    return text.strip(), began, ended


def _files(kind: str, args: Mapping[str, Any]) -> tuple[Mapping[str, Any], ...]:
    """Return the file a call changed, by what it was given to put there."""
    from nekopower.acp.updates import files_of

    def text(of: Any, *names: str) -> str | None:
        return next((of[name] for name in names if isinstance(of.get(name), str)), None) if isinstance(of, Mapping) else None

    path = text(args, "Path", "TargetFile", "AbsolutePath")
    old: str | None
    if kind == "write":
        # Whether there was a file before is told only by what it was to do with one.
        old, new = ("" if args.get("Overwrite") is True or args.get("Append") is True else None), text(args, "Content", "CodeContent")
    elif kind == "edit":
        chunks = args.get("ReplacementChunks")
        pieces = [
            (text(piece, "Target", "TargetContent"), text(piece, "Replacement", "ReplacementContent"))
            for piece in (chunks if isinstance(chunks, list) and chunks else [args])
        ]
        if any(None in piece for piece in pieces):
            return ()
        old, new = ("\n".join(str(piece[side]) for piece in pieces) for side in (0, 1))
    else:
        return ()
    if not path or new is None:
        return ()
    return tuple(files_of({"content": [{"type": "diff", "path": path, "oldText": old, "newText": new}]}))
