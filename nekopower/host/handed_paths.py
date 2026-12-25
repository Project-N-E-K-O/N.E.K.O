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

"""Where the files lie that the task agents handed over, for what cleans up around them.

A commission hands over files by where they are, and no copy is kept of them:
one in the ``outputs/`` of its session, or in a working directory the host
gave it, is the only one there is. So whatever removes such a directory asks
here first what in it was handed over, and leaves that where it is.

A file is told by its place alone. One that was changed since is as much the
user's, and so is one whose directory was moved along with the data folder:
it is looked for by its place in that folder (``task_agents/projects/<project>/
sessions/<session id>/outputs/...``), wherever the folder is now. Any other
directory has to be the very one on record. What is told here is what stays
(``HandedPaths.under``, in doubt more), and also what goes when the user is
done with those files (``surely_under``, in doubt less).
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import sqlite3
import sys
import unicodedata
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePath
from typing import Any

# What of one directory was handed over: the parts of each path in it, by how they are compared (``parts_of``).
Handed = Mapping[tuple[str, ...], tuple[str, ...]]
NOTHING_HANDED: Handed = {}

# Where two names that differ in capitals alone are one file.
_FOLDS = sys.platform in ("win32", "darwin")

# The first is written with the end it was handed over with, in one transaction with it.
_RECORDS = (
    ("events", "json_extract(payload, '$._made')", "type = 'status' AND json_valid(payload)"),
    ("commission_archives", "artifacts_json", "json_valid(artifacts_json)"),
    # Where the archive could not be written, what was handed over is read from here (``commission_artifacts``).
    ("outbox", "json_extract(payload, '$.media_artifacts')", "kind = 'task_result' AND json_valid(payload)"),
)


def parts_of(parts: Iterable[str]) -> tuple[str, ...]:
    """Return the parts of a path as they are compared: the same however they were written."""
    same = (unicodedata.normalize("NFC", part) for part in parts)
    return tuple(part.casefold() for part in same) if _FOLDS else tuple(same)


def _one_file(parts: tuple[str, ...]) -> tuple[str, ...]:
    """Return the parts of a path the same only for what the system takes for the same file."""
    return parts_of(parts) if sys.platform == "darwin" else tuple(part.casefold() for part in parts) if _FOLDS else parts


def _place_of(parts: tuple[str, ...]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Return ``(root, place)`` of a directory the host keeps files in: the data folder it is in, and where in it. Of any other, ``((), parts)``."""
    if len(parts) >= 6 and parts[-6] == "task_agents" and parts[-5] in ("projects", "dialogue") and parts[-3] == "sessions":
        return parts[:-6], parts[-6:]
    if len(parts) >= 4:
        top, kind, _name, last = parts[-4:]
        if (top == "task_agents" and (kind, last) in (("projects", "work"), ("dialogue", "outputs"))) or (
            parts[-4:-1] == ("workspaces", "_default", "tasks")
        ):
            return parts[:-4], parts[-4:]
    return (), parts


class HandedPaths:
    """The files that were handed over, by the directories they may lie in.

    ``session_dirs`` are the directories sessions are kept in, as the host has
    them on record: what tells the data folder, where it is and where it was,
    from a directory a task agent made that looks like it. ``upto`` is how far
    the record was read.
    """

    def __init__(self, paths: Iterable[str] = (), session_dirs: Iterable[str] = (), upto: int = 0) -> None:
        self.upto = upto
        self._under: defaultdict[tuple[str, ...], list[tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]]]
        self._under = defaultdict(list)
        for path in set(paths):
            written = PurePath(path).parts
            parts = parts_of(written)
            for upto in range(1, len(parts)):
                root, place = _place_of(parts[:upto])
                self._under[place].append((root, parts[upto:], written[upto:]))
        self._roots = {_place_of(parts_of((*PurePath(each).parts, "outputs")))[0] for each in session_dirs}

    def under(self, directory: Path) -> Handed:
        """Return what was handed over that lies in a directory, or did before the data folder was moved: what stays when it is cleaned.

        In doubt a file is one of them. It may lie by another name of the
        data folder than the one it is on record with (a link to it).
        """
        _root, place = _place_of(parts_of(directory.parts))
        return {parts: written for _was, parts, written in self._under.get(place, ())}

    def surely_under(self, directory: Path) -> Handed:
        """Return the same without what may be another file: what goes when the user is done with what was handed over.

        A task agent names what it hands over, and may make a directory in
        its own that is called like one of another session's. Two files whose
        names are written differently are two here.
        """
        root, place = _place_of(parts_of(directory.parts))
        return {
            _one_file(written): written
            for was, _parts, written in self._under.get(place, ()) if was == root or was in self._roots
        }


def file_id(directory: Path, written: tuple[str, ...]) -> str:
    """Return what a page calls a file that was handed over: the same each time, and no path."""
    _root, place = _place_of(parts_of(directory.parts))
    return hashlib.sha256("\0".join((*place, *_one_file(written))).encode("utf-8", "surrogatepass")).hexdigest()[:24]


@dataclass(frozen=True, slots=True)
class HandedSeen:
    """What the user was told would go: the files a page counted (``file_id``), and how far the record was read for that (``upto``)."""

    upto: int
    ids: frozenset[str]


def is_handed(path: Path, base: Path, handed: Handed) -> bool:
    """Whether a file in the directory ``base`` is one of those in it that were handed over."""
    return bool(handed) and parts_of(path.relative_to(base).parts) in handed


def _as_they_are(session_dirs: Iterable[str]) -> list[str]:
    """Blocking: return those directories without a link on the way, as the files in them are on record; one look for each data folder."""
    each_root = {_place_of(parts_of((*PurePath(each).parts, "outputs")))[0]: each for each in session_dirs}
    found = []
    for each in each_root.values():
        with contextlib.suppress(OSError, ValueError, RuntimeError):
            found.append(str(Path(each).resolve()))
    return found


async def read_handed_paths(ledger: Any, *, after: int | None = None) -> HandedPaths:
    """Return what is on record as handed over: all of it, or with the ends that came ``after`` an ``upto``."""

    def work(conn: sqlite3.Connection) -> tuple[list[str], list[str], int]:
        paths: list[str] = []
        for table, column, where in _RECORDS if after is None else _RECORDS[:1]:
            query = f"SELECT {column} FROM {table} WHERE {where} AND {column} IS NOT NULL"
            for (listed,) in conn.execute(query) if after is None else conn.execute(f"{query} AND rowid > ?", (after,)):
                entries = json.loads(listed)
                for entry in entries if isinstance(entries, list) else ():
                    path = entry.get("path") if isinstance(entry, dict) else None
                    if isinstance(path, str) and path:
                        paths.append(path)
        kept_in: list[str] = []
        if after is None:
            for table in ("sessions", "commissions"):
                kept_in += [str(each) for (each,) in conn.execute(f"SELECT DISTINCT session_dir FROM {table} WHERE session_dir != ''")]
        return paths, kept_in, int(conn.execute("SELECT MAX(rowid) FROM events").fetchone()[0] or 0)

    paths, kept_in, upto = await ledger.run(work)
    return await asyncio.to_thread(lambda: HandedPaths(paths, [*kept_in, *_as_they_are(kept_in)], upto))


class HandedRecord:
    """What is on record as handed over, for one round of cleaning.

    All of it takes going through the whole record, so that is done once a
    round, when it is first asked for. What was handed over since is asked for
    with each directory, once nothing can be started any more that works in it.
    Where the record cannot be read this raises, and nothing may be removed.
    """

    def __init__(self, ledger: Any | None, seen: HandedSeen | None = None) -> None:
        """``ledger`` is None where there is none yet: nothing was handed over then. ``seen`` is for a round that removes the files themselves."""
        self._ledger = ledger
        self._seen = seen
        self._all: HandedPaths | None = None

    async def all(self) -> HandedPaths:
        if self._all is None:
            self._all = HandedPaths() if self._ledger is None else await read_handed_paths(self._ledger)
        return self._all

    async def under(self, directory: Path) -> Handed:
        """Return what was handed over by now that lies in a directory, and stays when it is cleaned.

        Also by where the directory really is: a part of the data folder may
        be elsewhere, with a link in its place, and a file in it is on record
        by the path without the link.
        """
        everything = await self.all()
        if self._ledger is None:
            return NOTHING_HANDED
        since = await read_handed_paths(self._ledger, after=everything.upto)
        found: dict[tuple[str, ...], tuple[str, ...]] = {}
        for each in (directory, await asyncio.to_thread(directory.resolve)):
            found |= {**everything.under(each), **since.under(each)}
        return found

    async def chosen(self, directory: Path) -> tuple[Handed, Handed]:
        """Return the files in a directory that go, being those the user was told of (``seen``), and the others that were handed over.

        One that was handed over again since is among the others: what lies
        there now is not what the user was told of.
        """
        everything = (await self.all()).surely_under(directory)
        if self._ledger is None or self._seen is None:
            return NOTHING_HANDED, everything
        since = (await read_handed_paths(self._ledger, after=self._seen.upto)).under(directory)
        goes = {
            parts: written
            for parts, written in everything.items()
            if file_id(directory, written) in self._seen.ids and parts_of(written) not in since
        }
        return goes, {parts: written for parts, written in everything.items() if parts not in goes}
