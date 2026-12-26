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

"""What a session of another program is here, and what each kind of program can do with its own.

A ``Way`` is one kind's: it asks that kind's own program, as one account of
it (``Place``), and gives back these types. It keeps nothing, decides
nothing for the user, and sends no model request. The host goes by
``Abilities`` and never by a kind's name.
"""

from __future__ import annotations

import math
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

# How much of a session a listing says when nobody asked for more: how old, and how many.
DAYS = 30
MOST = 500
# What is kept of one text, in characters: what a call gave back, and anything else.
RESULT_MAX_CHARS = 16_000
TEXT_MAX_CHARS = 200_000

# Why something could not be done, as a page has words for it.
REFUSALS: tuple[str, ...] = (
    "not_signed_in",   # nobody is signed in to the account
    "not_installed",   # its program is not there
    "too_old",         # its program cannot do that; a newer one can
    "gone",            # there is no such session any more
    "folder_gone",     # the folder it was in is not there, and the program needs it
    "in_use",          # its own program has it open
    "unsupported",     # that kind has no way to do it
    "no_links",        # no link can be made where its sessions are, which sharing them takes
    "timeout",         # no answer in time
    "failed",          # anything else: ``detail`` has what was said
)


class OutsideRefused(RuntimeError):
    """Another program could not do what it was asked; ``code`` is one of ``REFUSALS``, ``detail`` what it said.

    ``more`` is what else a page is to tell of it in words of its own.
    """

    def __init__(self, code: str, detail: str = "", **more: Any) -> None:
        self.code = code if code in REFUSALS else "failed"
        self.detail = detail.strip()[:600]
        self.more = more
        super().__init__(f"{self.code}: {self.detail}" if self.detail else self.code)


@dataclass(frozen=True, slots=True)
class Abilities:
    """What can be done with the sessions of one kind. What is not there is done on this side only, or not at all."""

    # ``all``: one asking tells every session there is. ``by_folder``: of one project at a time, so that those of
    # a project nobody named are not told. ``partly``: some the user has are never told.
    lists: Literal["all", "by_folder", "partly"] = "all"
    # Reading one changes nothing of it on the other side.
    reads_quietly: bool = True
    # What is said of the time of each message.
    timed: bool = False
    renames: bool = False
    archives: bool = False
    # What deleting one there does: ``for_good``, ``with_children`` (for good, and what it started with it),
    # ``hidden`` (its program no longer shows it, and keeps it). Empty: it cannot be deleted from here.
    deletes: Literal["for_good", "with_children", "hidden", ""] = ""
    # It is gone on with only in the folder it was in.
    needs_folder: bool = True
    # How several accounts have one set of sessions: directories that are linked (``shared_folders`` of the way), or
    # ``already`` (its sessions are nobody's in particular). Empty: they cannot.
    shares: Literal["links", "already", ""] = ""


@dataclass(frozen=True, slots=True)
class Place:
    """One kind's program as one account of it: where its sessions are asked for."""

    kind: str
    account: str
    # What starts the program (``Found.command``), without arguments.
    command: tuple[str, ...]
    # The whole environment it is started with, the account's directory in it.
    environment: Mapping[str, str]
    # The directory this account's data is in, where that is known.
    home: Path | None = None
    version: str = ""
    # Which program that is, with whatever says so: one that is up is not asked for another (``Talks``).
    program: tuple[Any, ...] = ()
    # Where ``command`` is empty (``Way.alone``): why, as ``OutsideRefused`` has it.
    unfit: tuple[str, str] = ("not_installed", "")

    @property
    def key(self) -> tuple[str, str]:
        return self.kind, self.account


@dataclass(frozen=True, slots=True)
class Listed:
    """One session as its own program lists it. Times are seconds since 1970."""

    foreign_id: str
    title: str = ""
    workdir: str = ""
    created_at: float | None = None
    updated_at: float | None = None
    archived: bool = False
    # The beginning of the first thing the user said, where it is told.
    first_words: str = ""
    # It can be looked at from here, and neither gone on with nor changed: its program has no way for that.
    only_read: bool = False


@dataclass(frozen=True, slots=True)
class Listing:
    rows: tuple[Listed, ...] = ()
    # Every session that was asked for (in time, not archived, or both) is among them: one that is not is gone.
    whole: bool = True
    # The archived ones as well: False where its program does not tell of every one of those.
    archived_whole: bool = True
    # Why some of them could not be asked for, where others are told all the same.
    refused: OutsideRefused | None = None


ItemType = Literal["user", "reply", "thinking", "tool", "plan", "notice", "compacted"]


@dataclass(frozen=True, slots=True)
class Item:
    """One thing in a turn. ``key`` stays the same each time it is read."""

    key: str
    type: ItemType
    # What was said or thought; of ``notice`` what it says.
    text: str = ""
    at: float | None = None
    # -- of a ``tool`` ------------------------------------------------------
    tool: str = ""
    # One of ``nekopower.host.journal.kinds.TOOL_KINDS``; empty: told by its name.
    tool_kind: str = ""
    title: str = ""
    args: Mapping[str, Any] = field(default_factory=dict)
    # ``stopped``: it never ended.
    state: Literal["running", "ok", "failed", "stopped"] = "ok"
    result: str = ""
    # As ``nekopower.acp.updates.files_of`` tells them.
    files: tuple[Mapping[str, Any], ...] = ()
    exit_code: int | None = None
    # -- of a ``plan``: ``{"text", "status"}`` ------------------------------
    steps: tuple[Mapping[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class Turn:
    """What the user said, and all that was done about it."""

    key: str
    items: tuple[Item, ...] = ()
    at: float | None = None
    ended_at: float | None = None
    # None: it is still under way.
    end: Literal["done", "stopped", "failed"] | None = "done"
    error: str = ""

    @property
    def said(self) -> str:
        """What the user said in it."""
        return "\n\n".join(item.text for item in self.items if item.type == "user")


@dataclass(frozen=True, slots=True)
class Reading:
    turns: tuple[Turn, ...] = ()
    # What came before these turns is there and was not read.
    cut: bool = False


class Way:
    """How the sessions of one kind are had. Every method may raise ``OutsideRefused``.

    ``talks`` (``talk.Talks``) starts the kind's program and keeps it up for
    a while; a way starts nothing by itself. What a way cannot do is said in
    ``abilities``, and its method is then never called.
    """

    kind: str = ""
    abilities: Abilities = Abilities()
    # The variable that says where its data is, and where that is without it (``~`` is expanded).
    home_variable: str = ""
    home_folder: str = ""
    # Whether it was tried with the program itself: a page says so of one that was not.
    tried: bool = False
    # Of ``shares`` ``links``: the directories below ``Place.home`` that hold the sessions.
    shared_folders: tuple[str, ...] = ()

    def __init__(self, talks: Any) -> None:
        self.talks = talks

    def alone(self, home: Path | None) -> bool:
        """Whether there are sessions that are told of without its program being there. Blocking.

        ``Place.command`` is empty then, and whatever needs the program is refused (``Place.unfit``).
        """
        del home
        return False

    async def list(
        self, place: Place, *, since: float | None, limit: int, folders: Sequence[str], archived: bool,
    ) -> Listing:
        """Return its sessions, the latest first: at most ``limit``, changed after ``since``, archived ones only if asked.

        ``folders`` are the project folders the host knows of, for a kind that has to be told where to look.
        """
        raise NotImplementedError

    async def stamp(self, place: Place, listed: Listed) -> str | None:
        """Return something that changes whenever the session does, cheaply; None where that cannot be told.

        That a turn is taken for cut off by now is a change too, where
        ``read`` tells it by how long nothing came (``silent_for``).
        """
        raise NotImplementedError

    async def read(self, place: Place, listed: Listed) -> Reading:
        """Return what was said and done in a session, the earliest first."""
        raise NotImplementedError

    async def in_use(self, place: Place, listed: Listed) -> bool:
        """Whether its own program has a session open somewhere, for a kind that writes over what was said there meanwhile."""
        del place, listed
        return False

    async def rename(self, place: Place, listed: Listed, title: str) -> None:
        raise OutsideRefused("unsupported")

    async def archive(self, place: Place, listed: Listed, on: bool) -> None:
        raise OutsideRefused("unsupported")

    async def delete(self, place: Place, listed: Listed) -> None:
        """Delete a session there. Returns once it is; one that is gone already is no failure."""
        raise OutsideRefused("unsupported")


def shortened(text: str, most: int) -> str:
    """Return a text no longer than ``most`` characters; the end of a longer one is left out, with a mark."""
    return text if len(text) <= most else text[: most - 1] + "…"


def silent_for(since: float | None, limit: float) -> int:
    """How often ``limit`` went by since something was written, twice at the most: for a stamp.

    Where a turn is taken for cut off once nothing came for so long, that
    is a change, and nothing that came says so. Twice, as the last words may
    be of a while after the time a program tells of the session.
    """
    return 0 if since is None else max(0, min(2, int((time.time() - since) // limit)))


def seconds(value: Any) -> float | None:
    """Return a time another program told, in seconds since 1970: a number (of milliseconds too), or ISO 8601; None otherwise."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        if math.isnan(number) or number <= 0:
            return None
        # From the year 5138 on a number of seconds has as many digits as one of milliseconds has now.
        return number / 1000.0 if number >= 1e11 else number
    if isinstance(value, str) and value.strip():
        from datetime import datetime, timezone

        text = value.strip()
        try:
            read = datetime.fromisoformat(text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text)
        except ValueError:
            return None
        return (read if read.tzinfo is not None else read.replace(tzinfo=timezone.utc)).timestamp()
    return None
