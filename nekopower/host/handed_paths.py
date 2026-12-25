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
sessions/<session id>/outputs/...``), wherever the folder is now. That is for
what stays (``HandedPaths.under``), in doubt more. What goes when the user is
done with those files (``surely_under``), in doubt less, is only what lies at
the very path on record.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sqlite3
import sys
import unicodedata
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePath
from typing import Any

# What of one directory was handed over: the parts of each path in it as they are on record. By how they are compared
# (``parts_of``) where it is told what stays, and by what each file is called (``file_id``) where it is told what goes.
Handed = Mapping[Any, tuple[str, ...]]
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


def _same_directory(at: tuple[str, ...], directory: Path) -> bool:
    """Whether a directory on record is this one: by its path, or by one that differs from it in capitals or signs alone where that is no other. Blocking."""
    if at == directory.parts:
        return True
    try:
        return parts_of(at) == parts_of(directory.parts) and os.path.samefile(Path(*at), directory)
    except OSError:
        return False


def _place_of(parts: tuple[str, ...]) -> tuple[str, ...]:
    """Return where in the data folder a directory is that the host keeps files in; of any other, all of its path."""
    if len(parts) >= 6 and parts[-6] == "task_agents" and parts[-5] in ("projects", "dialogue") and parts[-3] == "sessions":
        return parts[-6:]
    if len(parts) >= 4:
        top, kind, _name, last = parts[-4:]
        if (top == "task_agents" and (kind, last) in (("projects", "work"), ("dialogue", "outputs"))) or (
            parts[-4:-1] == ("workspaces", "_default", "tasks")
        ):
            return parts[-4:]
    return parts


def file_id(path: str) -> str:
    """Return what a page calls a file that was handed over: it goes by the path on record alone, and does not say it."""
    return hashlib.sha256(path.encode("utf-8", "surrogatepass")).hexdigest()[:24]


class HandedPaths:
    """The files that were handed over, by the directories they may lie in. ``upto`` is how far the record was read."""

    def __init__(self, paths: Iterable[str] = (), upto: int = 0) -> None:
        self.upto = upto
        self.paths = sorted(set(paths))
        # By the place of a directory: a path on record that leads through one like it, and how many of its parts lead there.
        self._under: defaultdict[tuple[str, ...], list[tuple[str, int]]] = defaultdict(list)
        for path in self.paths:
            parts = parts_of(PurePath(path).parts)
            for upto_here in range(1, len(parts)):
                self._under[_place_of(parts[:upto_here])].append((path, upto_here))

    def _through(self, directory: Path) -> list[tuple[str, tuple[str, ...], tuple[str, ...]]]:
        """Return the paths that lead through a directory like this one, each with the directory it has there and what comes after."""
        listed = self._under.get(_place_of(parts_of(directory.parts)), ())
        return [(path, PurePath(path).parts[:at], PurePath(path).parts[at:]) for path, at in listed]

    def under(self, directory: Path) -> Handed:
        """Return what was handed over that lies in a directory, or did before the data folder was moved: what stays when it is cleaned.

        In doubt a file is one of them. It may lie by another name of the
        data folder than the one it is on record with (a link to it).
        """
        return {parts_of(written): written for _path, _at, written in self._through(directory)}

    def surely_under(self, directory: Path) -> Handed:
        """Return those that lie in this very directory, by ``file_id``: what goes when the user is done with what was handed over. Blocking.

        By the path on record alone, that is the one without a link on the
        way. A task agent may make a directory in its own that is called like
        one of another session's, the data folder may have been set to a new
        place with the old one left as it was, and two files whose names are
        written differently may be two.
        """
        through = self._through(directory)
        if not through:
            return NOTHING_HANDED
        itself = {directory, directory.resolve()}
        return {file_id(path): written for path, at, written in through if any(_same_directory(at, each) for each in itself)}


@dataclass(frozen=True, slots=True)
class HandedSeen:
    """What the user was told would go: the files a page counted (``file_id``), and how far the record was read for that (``upto``)."""

    upto: int
    ids: frozenset[str]


def is_handed(path: Path, base: Path, handed: Handed) -> bool:
    """Whether a file in the directory ``base`` is one of those in it that were handed over."""
    return bool(handed) and parts_of(path.relative_to(base).parts) in handed


async def read_handed_paths(ledger: Any, *, after: int | None = None) -> HandedPaths:
    """Return what is on record as handed over: all of it, or with the ends that came ``after`` an ``upto``."""

    def work(conn: sqlite3.Connection) -> tuple[list[str], int]:
        paths: list[str] = []
        for table, column, where in _RECORDS if after is None else _RECORDS[:1]:
            query = f"SELECT {column} FROM {table} WHERE {where} AND {column} IS NOT NULL"
            for (listed,) in conn.execute(query) if after is None else conn.execute(f"{query} AND rowid > ?", (after,)):
                entries = json.loads(listed)
                for entry in entries if isinstance(entries, list) else ():
                    path = entry.get("path") if isinstance(entry, dict) else None
                    if isinstance(path, str) and path:
                        paths.append(path)
        return paths, int(conn.execute("SELECT MAX(rowid) FROM events").fetchone()[0] or 0)

    paths, upto = await ledger.run(work)
    return await asyncio.to_thread(HandedPaths, paths, upto)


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

    async def left(self) -> dict[Path, Handed]:
        """Return the files the user was told of by the directories they lie in, but for those handed over again since: to see which are there still."""
        seen = self._seen
        if self._ledger is None or seen is None:
            return {}
        since = await read_handed_paths(self._ledger, after=seen.upto)
        again = {parts_of(PurePath(path).parts) for path in since.paths}
        found: defaultdict[Path, dict[str, tuple[str, ...]]] = defaultdict(dict)
        for path in (await self.all()).paths:
            if file_id(path) in seen.ids and parts_of(PurePath(path).parts) not in again:
                found[Path(path).parent][file_id(path)] = (PurePath(path).name,)
        return dict(found)

    async def chosen(self, directory: Path) -> tuple[Handed, Handed]:
        """Return the files in a directory that go, being those the user was told of (``seen``), and the others that were handed over.

        One that was handed over again since is among the others: what lies
        there now is not what the user was told of.
        """
        everything = await asyncio.to_thread((await self.all()).surely_under, directory)
        if self._ledger is None or self._seen is None:
            return NOTHING_HANDED, everything
        since = await read_handed_paths(self._ledger, after=self._seen.upto)
        again = since.under(directory)
        goes = {
            called: written
            for called, written in everything.items()
            if called in self._seen.ids and parts_of(written) not in again
        }
        # (Together with what came since the round began, which is not in ``everything``.)
        others = {called: written for called, written in everything.items() if called not in goes}
        return goes, {**others, **await asyncio.to_thread(since.surely_under, directory)}
