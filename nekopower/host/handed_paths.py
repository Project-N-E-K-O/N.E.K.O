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
it is looked for by the part of its path from the directory that is cleaned,
and that directory's parent, on (``<session id>/outputs/...``). A session's
id is no other's, so nothing is taken for handed over by that which was not.
"""

from __future__ import annotations

import json
import sqlite3
import unicodedata
from collections import defaultdict
from collections.abc import Iterable, Sequence
from pathlib import Path, PurePath
from typing import Any

# What of one directory was handed over: each the parts of a path in it (``parts_of``).
Handed = frozenset[tuple[str, ...]]
NOTHING_HANDED: Handed = frozenset()

_BY_COMMISSION = (
    ("events", "json_extract(payload, '$._made')", "type = 'status' AND json_valid(payload)"),
    ("commission_archives", "artifacts_json", "json_valid(artifacts_json)"),
    # Where the archive could not be written, what was handed over is read from here (``commission_artifacts``).
    ("outbox", "json_extract(payload, '$.media_artifacts')", "kind = 'task_result' AND json_valid(payload)"),
)


def parts_of(parts: Iterable[str]) -> tuple[str, ...]:
    """Return the parts of a path as they are compared: the same however they were written."""
    return tuple(unicodedata.normalize("NFC", part).casefold() for part in parts)


class HandedPaths:
    """The files that were handed over, by the directories they may lie in."""

    def __init__(self, paths: Iterable[str] = ()) -> None:
        self._under: defaultdict[tuple[str, ...], set[tuple[str, ...]]] = defaultdict(set)
        for path in set(paths):
            parts = parts_of(PurePath(path).parts)
            for at in range(len(parts) - 2):
                self._under[parts[at : at + 2]].add(parts[at + 2 :])

    def under(self, directory: Path) -> Handed:
        """Return what was handed over that lies in a directory, whether or not it is still there."""
        return frozenset(self._under.get(parts_of((directory.parent.name, directory.name)), ()))


def is_handed(path: Path, base: Path, handed: Handed) -> bool:
    """Whether a file in the directory ``base`` is one of those in it that were handed over."""
    return bool(handed) and parts_of(path.relative_to(base).parts) in handed


async def read_handed_paths(ledger: Any, session_ids: Sequence[str] | None = None) -> HandedPaths:
    """Return what is on record as handed over: by every commission, or by those of some sessions."""

    def work(conn: sqlite3.Connection) -> list[str]:
        paths: list[str] = []
        for table, column, where in _BY_COMMISSION:
            query = f"SELECT {column} FROM {table} WHERE {where} AND {column} IS NOT NULL"
            asked: list[tuple[str, ...]] = [()]
            if session_ids is not None:
                query += " AND commission_id IN (SELECT id FROM commissions WHERE session_id = ?)"
                asked = [(session_id,) for session_id in session_ids]
            for given in asked:
                for (listed,) in conn.execute(query, given):
                    entries = json.loads(listed)
                    for entry in entries if isinstance(entries, list) else ():
                        path = entry.get("path") if isinstance(entry, dict) else None
                        if isinstance(path, str) and path:
                            paths.append(path)
        return paths

    return HandedPaths(await ledger.run(work))


class HandedRecord:
    """What is on record as handed over, for one round of cleaning.

    All of it takes going through the whole record, so that is done once a
    round, when it is first asked for. What a session has handed over since
    is asked for by the session, once nothing can be started in it any more.
    Where the record cannot be read this raises, and nothing may be removed.
    """

    def __init__(self, ledger: Any | None) -> None:
        """``ledger`` is None where there is none yet: nothing was handed over then."""
        self._ledger = ledger
        self._all: HandedPaths | None = None

    async def all(self) -> HandedPaths:
        if self._all is None:
            self._all = HandedPaths() if self._ledger is None else await read_handed_paths(self._ledger)
        return self._all

    async def under(self, directory: Path, session_ids: Sequence[str]) -> Handed:
        """Return what was handed over that lies in a directory, with what these sessions have handed over by now."""
        found = (await self.all()).under(directory)
        if self._ledger is None or not session_ids:
            return found
        return found | (await read_handed_paths(self._ledger, session_ids)).under(directory)
