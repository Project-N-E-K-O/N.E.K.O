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

"""Qoder CLI: ACP (``qoder --acp``), which lists, opens and deletes sessions.

It is closed source. This was written on 2026-12-24 for version 1.2.4 from
its documents (https://docs.qoder.com/cli/ : ``acp``, ``cli-reference``,
``sessions``, ``settings-reference``) and its changelog; it was not tried on
a real computer. The documents do not name the requests of ACP it takes:
that there are ``session/list``, ``session/load`` and ``session/delete`` is
what three public projects wrote down of its greeting (1.1.41 to 1.1.91),
and that a folder is compared letter by letter is what another found with
1.1.28. Whether it lists every folder when given none nobody says: it is
asked, and asked for one folder after another where that tells too little.

There is one for China besides, a program of its own with its own sessions:
``qodercn``, whose directory is ``~/.qoder-cn`` (``QODERCN_CONFIG_DIR``)
and not ``~/.qoder`` (``QODER_CONFIG_DIR``). It is taken to be the same but
for that (``QoderChinaWay``).

A new title can be given only through its SDK, which the user would have to
install for that.
"""

from __future__ import annotations

import asyncio
import os
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from nekopower.outside.replay import turns_of
from nekopower.outside.types import Abilities, Listed, Listing, OutsideRefused, Place, Reading, Way, seconds

# Of the user's own settings only, not of the folder's, which can name commands run as a session is opened; and
# without the MCP servers it would start.
_ARGS = ("--acp", "--strict-mcp-config", "--setting-sources", "user")
# What it calls a session it has no title for.
_UNTITLED = "empty conversation"
# Asking about another folder comes to no more after one of these.
_FOR_ALL = ("not_signed_in", "too_old", "timeout")
_WINDOWS_FOLDER = re.compile(r"[A-Za-z]:[\\/]")


class QoderWay(Way):
    kind = "qoder"
    home_variable, home_folder = "QODER_CONFIG_DIR", "~/.qoder"
    # Whether opening a session leaves a trace in it is not documented.
    abilities = Abilities(
        lists="by_folder", reads_quietly=False, timed=False, renames=False, archives=False, deletes="with_children",
        needs_folder=True, shares="links",
    )
    shared_folders = ("projects",)

    async def list(
        self, place: Place, *, since: float | None, limit: int, folders: Sequence[str], archived: bool,
    ) -> Listing:
        rows: dict[str, Listed] = {}
        refused: OutsideRefused | None = None
        answered = False
        async with self.talks.acp(place, _ARGS) as talk:
            for folder in (None, *(way for folder in folders for way in spellings(folder))):
                try:
                    more = await _told(talk, folder, rows, since, limit)
                except OutsideRefused as exc:
                    if exc.code in _FOR_ALL:
                        raise
                    if exc.code != "gone":
                        # (A folder it knows nothing of has none: that is no trouble.)
                        refused = exc
                    continue
                answered = True
                if folder is None and any(row.workdir and not _at_home(row.workdir) for row in rows.values()):
                    # It told of more than the folder it was started in: of all there are.
                    return Listing(rows=_latest(rows, limit), whole=not more)
        if refused is not None and not answered:
            raise refused
        # One that is not among these may be in a folder nobody named.
        return Listing(rows=_latest(rows, limit), whole=False, refused=refused)

    async def stamp(self, place: Place, listed: Listed) -> str | None:
        async with self.talks.acp(place, _ARGS) as talk:
            item = await _found(talk, listed)
        if item is None:
            raise OutsideRefused("gone")
        return str(item.get("updatedAt") or "") or None

    async def read(self, place: Place, listed: Listed) -> Reading:
        # Its own tools work where it was started, whatever folder the request says: one process for each folder.
        if not await _is_there(listed.workdir):
            raise OutsideRefused("folder_gone", listed.workdir)
        async with self.talks.acp(place, _ARGS, cwd=listed.workdir) as talk:
            return turns_of(await talk.loaded(listed.foreign_id, listed.workdir))

    async def delete(self, place: Place, listed: Listed) -> None:
        there = await _is_there(listed.workdir)
        async with self.talks.acp(place, _ARGS, cwd=listed.workdir if there else "") as talk:
            try:
                await talk.ask("session/delete", {"sessionId": listed.foreign_id, "cwd": listed.workdir})
            except OutsideRefused as refused:
                # It looks for a session in the folder it is in: that it knows of none is no word of it being gone.
                if refused.code != "gone":
                    raise
                if await _found(talk, listed) is not None:
                    raise refused if there else OutsideRefused("folder_gone", listed.workdir) from refused


async def _told(talk: Any, folder: str | None, rows: dict[str, Listed], since: float | None, limit: int) -> bool:
    """Add the sessions of a folder (None: whatever it tells) to ``rows``; returns whether there may be more of them."""
    told = 0
    async for item in talk.sessions(cwd=folder, limit=limit + 1 if limit else 0, since=since):
        listed = _listed(item)
        if listed is not None:
            told += 1
            rows.setdefault(listed.foreign_id, listed)
    return bool(limit) and told > limit


async def _found(talk: Any, listed: Listed) -> Mapping[str, Any] | None:
    """Return a session as it is listed now, None where it is not."""
    async for item in talk.sessions(cwd=listed.workdir or None):
        if item.get("sessionId") == listed.foreign_id:
            return item
    return None


async def _is_there(folder: str) -> bool:
    return bool(folder) and await asyncio.to_thread(Path(folder).is_dir)


class QoderChinaWay(QoderWay):
    kind = "qoder-cn"
    home_variable, home_folder = "QODERCN_CONFIG_DIR", "~/.qoder-cn"


def _at_home(folder: str) -> bool:
    return os.path.normcase(os.path.normpath(folder)) == os.path.normcase(os.path.normpath(Path.home()))


def _latest(rows: Mapping[str, Listed], limit: int) -> tuple[Listed, ...]:
    ordered = sorted(rows.values(), key=lambda row: row.updated_at or 0.0, reverse=True)
    return tuple(ordered[:limit] if limit else ordered)


def spellings(folder: str) -> tuple[str, ...]:
    """Return the ways a folder may have been written where a session was begun in it, the one given first.

    On Windows a terminal begins with ``D:\\``, an editor's with ``d:\\``, and
    what is given here may have slashes: each is another folder to it.
    """
    if not _WINDOWS_FOLDER.match(folder):
        return (folder,)
    plain = folder[0] + ":\\" + folder[3:].replace("/", "\\").strip("\\")
    return tuple(dict.fromkeys((folder, plain[0].upper() + plain[1:], plain[0].lower() + plain[1:])))


def _listed(item: Mapping[str, Any]) -> Listed | None:
    foreign_id = item.get("sessionId")
    if not isinstance(foreign_id, str) or not foreign_id:
        return None
    title = item.get("title") if isinstance(item.get("title"), str) else ""
    return Listed(
        foreign_id=foreign_id, title="" if title.strip().casefold() == _UNTITLED else title.strip(),
        workdir=item["cwd"] if isinstance(item.get("cwd"), str) else "", updated_at=seconds(item.get("updatedAt")),
    )
