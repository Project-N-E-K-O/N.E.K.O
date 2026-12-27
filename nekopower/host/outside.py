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

"""The sessions the user has in other programs, as the host lists, reads and keeps them (design document ``08``).

Each kind of program is asked by its own ``Way`` (``nekopower.outside``), as
each of its accounts; what they tell is in the ledger (``outside_records``).
Here is when they are asked, and what becomes of an answer:

* **The list** is what the ledger has, at once. Asking anew is done beside
  it: when a page looks at it and it was not asked for a while
  (``OUTSIDE_LIST_SECONDS``), or when the user says so; never as the host
  starts. A place that does not answer leaves what was known of it.
* **What was said** in a session is read as somebody looks at it, and again
  whenever it changed there, for as long as a page shows it.
* **Going on** with one makes it a session of the host's own, of the same id
  (``go_on``). Before each commission what was said elsewhere is read first,
  so that it comes before; what a task agent of the host's own does there is
  on record already, and is passed over by where it is.

No model is asked.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import json
import logging
import os
import threading
from collections.abc import AsyncIterator, Awaitable, Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from nekopower.host.outside_records import OurTurns, Outside, OutsideRecords
from nekopower.host.runtimes import RuntimeUnavailable
from nekopower.outside import sharing
from nekopower.outside.follow import UNTIMED, follow, latest
from nekopower.outside.talk import Talks
from nekopower.outside.types import Listed, Listing, OutsideRefused, Place, Turn, Way
from nekopower.outside.ways import WAYS, way_of
from nekopower.runtime_drivers import AccountRefused, accounts_of
from utils.asyncio_executor import finish_through_cancellation, to_thread_through_cancellation

logger = logging.getLogger(__name__)

OWN = "own"
_SHARED_FILE = "outside-shared.json"
# What a session that is refused for cannot be gone on with, whatever could be read of it.
_NOT_GONE_ON_WITH = ("gone", "not_signed_in", "not_installed", "in_use")
# How many places are asked at a time, and how long each may take, in seconds.
_AT_A_TIME = 2
_PLACE_SECONDS = 150.0
_WHOLE_PLACE_SECONDS = 600.0
# How long a session that is shown is left alone after its program could not be asked, in seconds.
_AFTER_FAILURE_SECONDS = 60.0
# How long one whose program does not only look at it as it reads it is left alone, in seconds.
_LOUD_SECONDS = 30.0
# A turn of ours may be put on record there a while after it is over here: how long is waited before it is looked for,
# each time, and how long one that is not there yet keeps the rest from being written.
_SETTLE_SECONDS = (1.0, 2.0, 4.0)
_PATIENCE_SECONDS = 30.0
_CLOCK_SLACK_SECONDS = 3.0
# How long what the user says is held up by reading what was said there before.
_FIRST_SECONDS = 60.0
# A start this soon after it was read on needs no reading of its own.
_JUST_READ_SECONDS = 15.0
# How often one is read before ours begins, at most, where something new was in it each time.
_STEADY_READS = 4


@dataclass(slots=True)
class Asked:
    """How asking one place went, for a page."""

    kind: str
    account: str
    # ``waiting``, ``asking``, ``done`` or ``failed``.
    state: str = "waiting"
    code: str = ""
    detail: str = ""
    count: int = 0
    at: float | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "runtime": self.kind, "account": self.account, "state": self.state, "code": self.code or None,
            "detail": self.detail, "count": self.count, "at": self.at,
        }


class OutsideSessions:
    """``followed`` says which sessions a page shows just now; ``projects`` which project each folder is."""

    def __init__(
        self,
        ledger: Any,
        drivers: Mapping[str, Any],
        *,
        state_dir: Callable[[], Path],
        projects: Callable[[], Awaitable[Mapping[str, str]]],
        followed: Callable[[], frozenset[str]] = frozenset,
        working: Callable[[str], Awaitable[bool]] | None = None,
        removed: Callable[[str], Awaitable[None]] | None = None,
        talks: Talks | None = None,
        ways: Callable[[str, Any], Way | None] = way_of,
    ) -> None:
        self.records = OutsideRecords(ledger)
        # Told of each whose text was removed from the ledger: what is kept of it elsewhere goes as well.
        self._removed = removed
        self._ledger = ledger
        self._drivers = drivers
        self._state_dir = state_dir
        self._projects = projects
        self._followed = followed
        self._working = working
        self._talks = talks if talks is not None else Talks()
        self._ways_of = ways
        self._ways: dict[str, Way | None] = {}
        self._asked: dict[tuple[str, str], Asked] = {}
        self._refreshing: asyncio.Task[None] | None = None
        self._asked_at: float | None = None
        # How far back was asked for last: None is all there is.
        self._reach: float | None = 0.0
        self._locks: dict[str, asyncio.Lock] = {}
        # Held while something is done with a session as a whole: it is gone on with, renamed, put away, deleted.
        self._hands: dict[str, asyncio.Lock] = {}
        self._read_at: dict[str, float] = {}
        # By kind: held while its accounts are given one set of sessions, or each its own.
        self._sharing: dict[str, asyncio.Lock] = {}
        self._writing = threading.Lock()
        # By kind: how often its folders changed hands.
        self._moves: dict[str, int] = {}
        self._watching: asyncio.Task[None] | None = None
        self._left_alone: dict[str, float] = {}
        self._settling: set[asyncio.Task[Any]] = set()
        self._closed = False
        self._unsubscribe = ledger.subscribe(self._on_commission)

    async def close(self) -> None:
        self._closed = True
        self._unsubscribe()
        tasks = [task for task in (self._refreshing, self._watching, *self._settling) if task is not None and not task.done()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await self._talks.close()

    # -- who is asked -------------------------------------------------------

    def way(self, kind: str) -> Way | None:
        if kind not in self._ways:
            self._ways[kind] = self._ways_of(kind, self._talks) if kind in self._drivers else None
        return self._ways[kind]

    def _way_of(self, held: Outside) -> Way:
        way = self.way(held.runtime)
        if way is None:
            raise OutsideRefused("not_installed")
        return way

    def _shared(self) -> frozenset[str]:
        """The kinds whose accounts have one set of sessions. Blocking."""
        try:
            value = json.loads((self._state_dir() / _SHARED_FILE).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return frozenset()
        return frozenset(str(item) for item in value) if isinstance(value, list) else frozenset()

    def _own_environment(self) -> dict[str, str]:
        from nekopower.runtime.tools.procs import env_for_task_agent_subprocess

        return env_for_task_agent_subprocess(os.environ)

    @staticmethod
    def _home(way: Way, environment: Mapping[str, str]) -> Path | None:
        where = environment.get(way.home_variable, "") if way.home_variable else ""
        where = where or way.home_folder
        return Path(os.path.expanduser(where)) if where else None

    async def _place(self, kind: str, account: str) -> Place:
        """Return where a kind is asked as one of its accounts. Raises ``OutsideRefused``."""
        way, driver = self.way(kind), self._drivers.get(kind)
        if way is None or driver is None:
            raise OutsideRefused("not_installed")
        # Which program there is, is not told while the host removes one (``none_up``).
        await self._talks.may_begin(kind)
        found, unfit = await asyncio.to_thread(driver.finder.look)
        if found is None:
            code = getattr(unfit, "code", "") or ""
            why = ("too_old" if "old" in code or "version" in code else "not_installed", str(unfit or ""))
            own_home = self._home(way, self._own_environment())
            try:
                alone = account == OWN and await asyncio.to_thread(way.alone, own_home)
            except OSError as exc:
                raise OutsideRefused("failed", str(exc)) from exc
            if not alone:
                raise OutsideRefused(*why)
            # What can be told without its program is.
            return Place(
                kind=kind, account=account, command=(), environment=self._own_environment(), home=own_home, unfit=why,
            )
        own = self._own_environment()
        environment = own
        if account != OWN:
            book = accounts_of(driver)
            if book is None:
                raise OutsideRefused("not_signed_in")
            try:
                environment = await book.environment(kind, account)
            except AccountRefused as exc:
                raise OutsideRefused("not_signed_in", exc.code) from exc
        environment = {**environment, **found.env}
        return Place(
            kind=kind, account=account, command=tuple(found.command), environment=environment,
            home=self._home(way, environment), version=found.version,
            program=(*found.command, *sorted(found.env.items())),
        )

    async def _accounts(self, kind: str, way: Way) -> list[str]:
        """Return the accounts whose sessions are asked for (``_settled``), once no folders change hands."""
        async with self._sharing.setdefault(kind, asyncio.Lock()):
            return await self._settled(kind, way)

    async def _settled(self, kind: str, way: Way, *, parted: Collection[str] = ()) -> list[str]:
        """Return the accounts whose sessions are asked for, once it is put right on record where those are that are known.

        Where they were given one set of sessions, that is the user's own
        sign-in, and any that could not be linked yet: told by its folders,
        and not by the switch, nor by whether it can be used just now. ``parted``: those that
        were just given their own again. To be called with ``_sharing`` held:
        what is seen of the folders is so until it is on record.
        """
        book = accounts_of(self._drivers[kind])
        if book is None or way.abilities.shares == "already":
            return [OWN]
        try:
            accounts = await book.accounts(kind)
            homes = await self._homes(kind, way) if way.abilities.shares == "links" else []
            linked = frozenset([
                account for account, own, home in homes if await asyncio.to_thread(sharing.shares, own, home, way.shared_folders)
            ])
        except (AccountRefused, OSError) as exc:
            logger.warning("where the accounts of %s have their sessions could not be told: %s", kind, type(exc).__name__)
            return [OWN]
        await self.records.settle_accounts(
            kind, there=frozenset({OWN, *(account.id for account in accounts)}), linked=linked, parted=frozenset(parted), own=OWN,
        )
        return [
            account.id for account in accounts if account.id not in linked and account.state not in ("refused", "signing_in")
        ] or [OWN]

    async def _changed_hands(self, kind: str, way: Way, *, parted: Collection[str] = ()) -> None:
        """Put on record whose sessions are whose, before anybody else gets at the folders that changed hands (``_holding``)."""
        self._moves[kind] = self._moves.get(kind, 0) + 1
        self._asked_at = None
        await finish_through_cancellation(self._settled(kind, way, parted=parted))

    def _is_as_it_was(self, kind: str, moves: int) -> bool:
        """Whether no folders of a kind changed hands since there were so many ``_moves``, nor do so now: what was seen in them meanwhile may be half of it."""
        held = self._sharing.get(kind)
        return self._moves.get(kind, 0) == moves and not (held is not None and held.locked())

    # -- the list -----------------------------------------------------------

    async def listing(self, *, days: int | None, **chosen: Any) -> dict[str, Any]:
        """Return the sessions asked for with how each kind stands; asks the programs anew beside it, where it is time to."""
        from config.nekopower_settings import OUTSIDE_LIST_SECONDS

        now = self._ledger._clock()
        since = now - days * 86400.0 if days else None
        wider = self._reach is not None and (since is None or since < self._reach - 86400.0)
        if self._asked_at is None or now - self._asked_at >= OUTSIDE_LIST_SECONDS or wider:
            self.refresh(days=days)
        found = await self.records.listing(since=since, **chosen)
        return {
            **found, "sessions": [held.to_json() for held in found["sessions"]],
            "asking": self._refreshing is not None and not self._refreshing.done(),
            "asked_at": self._asked_at, "places": [asked.to_json() for asked in self._asked.values()],
            "abilities": await self._abilities(), "accounts": await self._account_names(),
        }

    async def _account_names(self) -> dict[str, str]:
        """What the user calls the accounts that were asked, by their ids."""
        names: dict[str, str] = {}
        for kind in {asked.kind for asked in self._asked.values() if asked.account != OWN}:
            book = accounts_of(self._drivers[kind])
            if book is None:
                continue
            try:
                names.update({account.id: account.shown_name for account in await book.accounts(kind) if account.shown_name})
            except AccountRefused:
                continue
        return names

    async def _abilities(self) -> list[dict[str, Any]]:
        """What can be done with the sessions of each kind that is there, in the order they are shown."""
        shared = await asyncio.to_thread(self._shared)
        told = []
        for kind in WAYS:
            way = self.way(kind)
            if way is None:
                continue
            does = way.abilities
            told.append({
                "runtime": kind, "display": getattr(self._drivers[kind], "display", kind), "lists": does.lists,
                "renames": does.renames, "archives": does.archives, "deletes": does.deletes, "timed": does.timed,
                "shares": does.shares, "shared": kind in shared, "tried": way.tried and self._drivers[kind].capabilities.tried,
            })
        return told

    def refresh(self, *, days: int | None) -> None:
        """Begin asking every place anew, unless that is being done. ``days``: how far back; None for all there is."""
        if self._closed or (self._refreshing is not None and not self._refreshing.done()):
            return
        now = self._ledger._clock()
        self._reach = now - days * 86400.0 if days else None
        self._refreshing = asyncio.ensure_future(self._ask_all(self._reach))

    async def _ask_all(self, since: float | None) -> None:
        # Those that were tried first, then the others, each in the order they are shown.
        kinds = sorted((kind for kind in WAYS if self.way(kind) is not None), key=lambda kind: not self._ways[kind].tried)
        places: list[tuple[str, str]] = []
        moves: dict[str, int] = {}
        for kind in kinds:
            way = self.way(kind)
            try:
                if (await asyncio.to_thread(self._drivers[kind].finder.look))[0] is None and not await asyncio.to_thread(
                    way.alone, self._home(way, self._own_environment())
                ):
                    # Not there: nothing went wrong, and nothing is said of it.
                    continue
                await self._join_late(kind)
                asked_as = await self._accounts(kind, way)
            except Exception:  # noqa: BLE001 - what is the matter with one kind does not keep the others from being asked
                logger.warning("which accounts of %s to ask could not be told", kind, exc_info=True)
                asked_as = [OWN]
            moves[kind] = self._moves.get(kind, 0)
            places.extend((kind, account) for account in asked_as)
        self._asked = {key: self._asked.get(key) or Asked(*key) for key in places}
        for asked in self._asked.values():
            asked.state = "waiting"
        projects = dict(await self._projects())
        ours = await self._ours()
        handed_on = self.records.handed_on
        gate = asyncio.Semaphore(_AT_A_TIME)

        void: set[tuple[str, str]] = set()

        async def ask(key: tuple[str, str]) -> None:
            async with gate:
                if not await self._ask(self._asked[key], since, projects, ours.get(key[0], frozenset()), moves[key[0]]):
                    void.add(key)

        try:
            await asyncio.gather(*(ask(key) for key in places))
        finally:
            # Where sessions came to be with another account meanwhile, the next look asks anew.
            # So it does where one is another account's now: what it is called there was told before that was known.
            still = not void and handed_on == self.records.handed_on and all(
                self._is_as_it_was(kind, count) for kind, count in moves.items()
            )
            self._asked_at = self._ledger._clock() if still else None
            if not self._closed:
                await self.records.told_anew()
                await self.forget_unread()

    @staticmethod
    async def _told_by(way: Way, place: Place, since: float | None, folders: Sequence[str]) -> Listing:
        """What a place tells: the latest ones since then, or all there are where the user asked for all (``since`` None)."""
        from config.nekopower_settings import OUTSIDE_LIST_MAX

        async def told(most: int, seconds: float) -> Listing:
            return await asyncio.wait_for(way.list(place, since=since, limit=most, folders=folders, archived=True), seconds)

        if since is not None:
            return await told(OUTSIDE_LIST_MAX, _PLACE_SECONDS)
        try:
            return await told(0, _WHOLE_PLACE_SECONDS)
        except (TimeoutError, OutsideRefused) as failed:
            if isinstance(failed, OutsideRefused) and failed.code != "timeout":
                raise
        # There are too many to have them all: the latest at least, and that there are more is said.
        latest = await told(OUTSIDE_LIST_MAX, _PLACE_SECONDS)
        return replace(latest, whole=False, refused=latest.refused or OutsideRefused("timeout"))

    async def _ask(
        self, asked: Asked, since: float | None, projects: Mapping[str, str], ours: frozenset[str], moves: int,
    ) -> bool:
        """Ask one place for its sessions, and take them in; returns False where what it told is void.

        ``moves``: as many ``_moves`` as there were when it was settled whom
        to ask. An account that waited its turn may have been given the
        sessions of the user's own since: they are not to be taken for its.
        """
        way = self.way(asked.kind)
        assert way is not None
        if not self._is_as_it_was(asked.kind, moves):
            return False
        asked.state, asked.code, asked.detail = "asking", "", ""
        try:
            place = await self._place(asked.kind, asked.account)
            begun = self._ledger._clock()
            told = await self._told_by(way, place, since, sorted(projects))
            if not self._is_as_it_was(asked.kind, moves):
                # Told of folders that were another's by then: one that is not among these may be there all the same.
                asked.state = "waiting"
                return False
            await self.records.put(
                asked.kind, asked.account, told.rows, whole=told.whole, since=since, archived=told.archived_whole,
                projects=_by_folder(projects, [row.workdir for row in told.rows]), ours=ours, asked_at=begun,
            )
            asked.state, asked.count, asked.at = "done", len(told.rows), self._ledger._clock()
            if told.refused is not None:
                asked.state, asked.code, asked.detail = "failed", told.refused.code, told.refused.detail
        except asyncio.CancelledError:
            raise
        except asyncio.TimeoutError:
            asked.state, asked.code = "failed", "timeout"
        except OutsideRefused as refused:
            asked.state, asked.code, asked.detail = "failed", refused.code, refused.detail
        except Exception as exc:  # noqa: BLE001 - one program that answers strangely does not keep the others from being asked
            logger.warning("listing the sessions of %s failed", asked.kind, exc_info=True)
            asked.state, asked.code, asked.detail = "failed", "failed", f"{type(exc).__name__}: {exc}"[:600]
        return True

    async def _ours(self, *, account: str | None = None) -> dict[str, frozenset[str]]:
        """The sessions of each program that a task agent of the host's own began, by their ids there; of one account where it is named."""
        from nekopower.acp.provider import NOTE_FILE

        rows = await self._ledger.run(lambda conn: [
            (str(row["runtime"]), str(row["session_dir"])) for row in conn.execute(
                "SELECT s.runtime, s.session_dir FROM sessions s WHERE s.session_dir IS NOT NULL AND s.runtime IN "
                f"({', '.join('?' for _ in WAYS)}) AND s.kind != 'outside' AND (? IS NULL OR s.account = ?)",
                (*WAYS, account, account),
            )
        ])

        def read() -> dict[str, frozenset[str]]:
            found: dict[str, set[str]] = {}
            for runtime, directory in rows:
                try:
                    note = json.loads((Path(directory) / NOTE_FILE).read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                if isinstance(note, dict):
                    previous = note.get("previous")
                    ids = [note.get("session"), *(previous if isinstance(previous, list) else [])]
                    found.setdefault(runtime, set()).update(item for item in ids if isinstance(item, str) and item)
            return {runtime: frozenset(ids) for runtime, ids in found.items()}

        return await asyncio.to_thread(read)

    # -- what was said in one ------------------------------------------------

    async def open(self, outside_id: str) -> Outside:
        """Read what is new of a session that is about to be shown, and keep on doing so while it is. Raises ``OutsideRefused``."""
        held = await self.records.get(outside_id)
        if held is None:
            raise LookupError(outside_id)
        await self.records.note(outside_id, opened_at=self._ledger._clock())
        self._left_alone.pop(outside_id, None)
        await self.follow(outside_id, opened=True)
        self._watch()
        after = await self.records.get(outside_id)
        return after if after is not None else held

    async def follow(self, outside_id: str, *, starting: bool = False, opened: bool = False) -> bool:
        """Write what is new of a session since it was read; returns whether anything was. Raises ``OutsideRefused``.

        What a task agent of the host's own did there is on record already,
        and is passed over (``_Ours``). While one is at work in it nothing is
        read, but for ``starting``: before it is given anything. ``opened``:
        the user opens it. Then, and as it is started, it is read also where
        only what was said as it was read last may be new (``_stamp_after``).
        """
        from config.nekopower_settings import OUTSIDE_ROWS_MAX

        async with self._locks.setdefault(outside_id, asyncio.Lock()):
            held = await self.records.get(outside_id)
            if held is None or held.deleting_at is not None:
                return False
            done = await self.records.our_turns(outside_id) if held.continued_at is not None else OurTurns()
            if done.busy and not starting:
                # It is being told of as it happens.
                return False
            way = self._way_of(held)
            place, moves = await self._place(held.runtime, held.found_as), self._moves.get(held.runtime, 0)
            try:
                stamp = await way.stamp(place, held.listed)
                unsure = (starting or opened) and bool(held.mark.get("unsure"))
                if stamp is not None and stamp == held.stamp and not done.runs and not unsure:
                    if held.mark.get("behind"):
                        await self.records.behind(outside_id, False)
                    return False
                whole = await way.read(place, held.listed)
            except OutsideRefused as refused:
                if refused.code == "gone" and held.missing_since is None and self._is_as_it_was(held.runtime, moves):
                    await self.records.update(outside_id, missing_since=self._ledger._clock())
                raise
            reading = latest(whole, OUTSIDE_ROWS_MAX)
            late = bool(done.runs) and self._ledger._clock() - done.runs[-1][1] >= _PATIENCE_SECONDS
            ours = _Ours(done, behind=bool(held.mark.get("behind")), late=late)
            begun = held.mark.get("last") is not None
            found = follow(held.mark, reading, passed=ours.among)
            anew = False
            if found.broken and held.continued_at is None:
                found, anew, begun = follow({}, reading), True, False
            elif found.broken:
                # What is on record since goes on after it: it is not written anew, and read on from its end.
                found = follow({}, replace(reading, turns=reading.turns[-1:]), passed=lambda turns: [turn.key for turn in turns])
                found.rows = [("notice", {"code": "outside_rewritten", "level": "info", UNTIMED: True})]
            elif ours.missing() and not late:
                # Not on record there yet. Whatever else is new waits with it: which is which is told by them all.
                return False
            if not begun and (reading.cut or whole.cut) and found.rows:
                found.rows.insert(0, ("notice", {"code": "outside_cut", "level": "info", UNTIMED: True}))
            # How far what the host's own task agent did was passed over.
            found.mark["ours"] = max(done.upto, held.mark.get("ours") or 0)
            found.mark.pop("behind", None)
            # Something was new: more may have come as it was read, or after it within the same second, and be told apart
            # by nothing. Read once more the next time, until there is nothing new; only then is that how far it was read.
            found.mark.pop("unsure", None)
            if not found.rows and not way.abilities.reads_quietly:
                stamp, sure = await self._stamp_after(way, place, held.listed, stamp, found.mark)
                if not sure:
                    found.mark["unsure"] = True
            await self.records.follow(outside_id, found.rows, found.mark, stamp="" if found.rows else stamp or "", anew=anew)
            if starting and not found.rows and stamp == "":
                # Something was said there that is not read yet: what ours does now is not the first of what is new.
                await self.records.behind(outside_id, True)
            return bool(found.rows)

    @staticmethod
    async def _stamp_after(
        way: Way, place: Place, listed: Listed, before: str | None, mark: dict[str, Any],
    ) -> tuple[str | None, bool]:
        """Return the stamp of a session as it was read, for a kind that reading may make look changed; empty where there is more to read.

        And whether that is sure: nothing was said since it was read last.

        That it looks changed is no reason to read it again by itself. But
        the user may have said something there just then: so it is read
        once more, and that is sure where it looks as it did before that. One
        that looks changed each time it is read cannot be told from one in
        which something was said just then. Read for that every few seconds
        it would be the latest in its own program for good: it is read again
        when the user opens it, or says something to it.
        """
        from config.nekopower_settings import OUTSIDE_ROWS_MAX

        try:
            now = await way.stamp(place, listed)
            if now == before:
                return before, True
            again = follow(mark, latest(await way.read(place, listed), OUTSIDE_ROWS_MAX))
            if again.rows or again.broken:
                return "", True
            after = await way.stamp(place, listed)
            return after, after == now
        except OutsideRefused as refused:
            if refused.code in _NOT_GONE_ON_WITH:
                raise
            # What was read is read all the same; the rest is for the next time.
            logger.info("whether something was said in a session as it was read could not be told: %s", refused.code)
            return "", True

    async def looked_at(self, session_ids: Sequence[str]) -> None:
        """Read on what is new of the sessions of other programs among these, now that a page follows them (one connects, or does again)."""
        if session_ids and await self.records.those(session_ids):
            self._watch()

    def _watch(self) -> None:
        if not self._closed and (self._watching is None or self._watching.done()):
            self._watching = asyncio.ensure_future(self._keep_up())

    async def _keep_up(self) -> None:
        """Read on what the pages show, every few seconds; over once none shows any."""
        from config.nekopower_settings import OUTSIDE_FOLLOW_SECONDS

        idle = 0
        while idle < 12:
            await asyncio.sleep(OUTSIDE_FOLLOW_SECONDS)
            shown = await self.records.those(self._followed())
            idle = 0 if shown else idle + 1
            now = asyncio.get_running_loop().time()
            for outside_id, held in shown.items():
                if self._left_alone.get(outside_id, 0.0) > now:
                    continue
                way = self.way(held.runtime)
                if way is not None and not way.abilities.reads_quietly:
                    # Its program opens it for that: not every few seconds.
                    self._left_alone[outside_id] = now + _LOUD_SECONDS
                try:
                    await self.follow(outside_id)
                except OutsideRefused as refused:
                    logger.info("a session of another program could not be read on: %s", refused.code)
                    self._left_alone[outside_id] = now + _AFTER_FAILURE_SECONDS
                except Exception:  # noqa: BLE001 - tried again in a while
                    logger.warning("reading on a session of another program failed", exc_info=True)
                    self._left_alone[outside_id] = now + _AFTER_FAILURE_SECONDS

    # -- going on with one --------------------------------------------------------

    def _hand(self, outside_id: str) -> asyncio.Lock:
        return self._hands.setdefault(outside_id, asyncio.Lock())

    async def before_work(self, session_id: str, lanlan_name: Callable[[], Awaitable[str | None]]) -> None:
        """Make ready what the user is about to say something to, where it is a session of another program.

        Raises ``ValueError`` with a code a page has words for, where it
        cannot be gone on with as it is.
        """
        held = await self.records.get(session_id)
        if held is None:
            return
        if held.deleting_at is not None:
            raise ValueError("outside_gone")
        async with self._hand(session_id):
            held = await self.records.get(session_id)
            if held is None or held.deleting_at is not None:
                raise ValueError("outside_gone")
            try:
                await self._read_first(held)
            except OutsideRefused as refused:
                raise ValueError(f"outside_{refused.code}") from refused
            name = "" if held.continued_at is not None else await lanlan_name()
            if name is None or (not name and held.continued_at is None):
                raise ValueError("no_character")
            await self.records.go_on(session_id, lanlan_name=name)

    async def ready(self, session_id: str) -> None:
        """Read a session of another program on, as a task agent is about to go on in it, however it came to that.

        What the user says to it goes through ``before_work``, and is started
        at once or a good while later; taken up again after it got stuck, it
        does not. Raises ``RuntimeUnavailable`` where it is not to go on.
        """
        held = await self.records.get(session_id)
        if held is None or held.deleting_at is not None:
            raise RuntimeUnavailable(held.runtime if held is not None else "", "the session is gone", "outside_gone")
        if asyncio.get_running_loop().time() - self._read_at.get(session_id, float("-inf")) < _JUST_READ_SECONDS:
            return
        try:
            await self._read_first(held)
        except OutsideRefused as refused:
            if refused.code in ("not_signed_in", "not_installed", "too_old"):
                # What is the matter with its program is found out as it is started, and said better there.
                return
            raise RuntimeUnavailable(held.runtime, str(refused), f"outside_{refused.code}") from refused

    async def _read_first(self, held: Outside) -> None:
        """See that a session can be gone on with, and write what was said there meanwhile. Raises ``OutsideRefused`` where it cannot."""
        if held.only_read:
            raise OutsideRefused("only_read")
        if held.missing_since is not None:
            raise OutsideRefused("gone")
        if not held.workdir or not await asyncio.to_thread(os.path.isdir, held.workdir):
            raise OutsideRefused("folder_gone")
        place = None
        try:
            async with asyncio.timeout(_FIRST_SECONDS):
                place = await self._place(held.runtime, held.found_as)
                if not place.command:
                    raise OutsideRefused(*place.unfit)
                if await self._way_of(held).in_use(place, held.listed):
                    raise OutsideRefused("in_use")
                timed = self._way_of(held).abilities.timed
                for _ in range(_STEADY_READS):
                    # Where it does not say when each turn began, what is new after this is told by its order alone:
                    # so it is read until nothing is.
                    if not await self.follow(held.id, starting=True) or timed:
                        break
                else:
                    await self.records.behind(held.id, True)
        except (OutsideRefused, TimeoutError) as failed:
            if isinstance(failed, OutsideRefused) and (
                # Without its program nothing is gone on with, whatever is the matter with that.
                place is None or not place.command or failed.code in _NOT_GONE_ON_WITH
            ):
                raise
            # What was said there meanwhile is read later; what the user says now is not held up by it.
            code = failed.code if isinstance(failed, OutsideRefused) else "timeout"
            logger.warning("what is new of a session of another program could not be read first: %s", code)
            await self.records.behind(held.id, True)
            return
        self._read_at[held.id] = asyncio.get_running_loop().time()

    def _on_commission(self, commission: Any, previous: str | None) -> None:
        from nekopower.host.ledger import ENDED_STATUSES, UNDER_WAY_STATUSES

        if self._closed or not commission.session_id or commission.status not in ENDED_STATUSES:
            return
        if previous is not None and previous not in UNDER_WAY_STATUSES:
            # It was over before: put away, say.
            return
        task = asyncio.ensure_future(self._settle(commission.session_id))
        self._settling.add(task)
        task.add_done_callback(self._settling.discard)

    async def _settle(self, session_id: str) -> None:
        """Move past what a task agent of the host's own did in a session of another program, now that it is over."""
        try:
            if await self.records.get(session_id) is None:
                return
            for wait in _SETTLE_SECONDS:
                await asyncio.sleep(wait)
                await self.follow(session_id)
                left = await self.records.our_turns(session_id)
                if left.busy or not left.runs:
                    return
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - done the next time it is read (``_Ours``)
            code = exc.code if isinstance(exc, OutsideRefused) else type(exc).__name__
            logger.info("what was done in a session of another program is not passed over yet: %s", code)

    # -- keeping them ----------------------------------------------------------------

    async def _held(self, outside_id: str) -> Outside:
        held = await self.records.get(outside_id)
        if held is None:
            raise LookupError(outside_id)
        return held

    async def _not_at_work_as_another(self, held: Outside) -> None:
        """Raise ``OutsideRefused`` (``in_use``) where a task agent is at work in one that is to be changed as another account.

        What says that a session is open may be that account's alone, where
        they share the rest (Qwen Code's locks): both would write to it.
        """
        if held.found_as != held.account and await self.records.under_way(held.id):
            raise OutsideRefused("in_use")

    async def rename(self, outside_id: str, title: str) -> tuple[Outside, bool]:
        """Give a session another name, there where that can be done, else here; returns it, and whether it was there."""
        async with self._hand(outside_id):
            held = await self._held(outside_id)
            way = self._way_of(held)
            there = way.abilities.renames and not held.only_read and held.missing_since is None
            if there:
                await self._not_at_work_as_another(held)
                await way.rename(await self._place(held.runtime, held.found_as), held.listed, title)
            changed = await self.records.update(outside_id, **({"title": title, "own_title": ""} if there else {"own_title": title}))
            return changed or held, there

    async def archive(self, outside_id: str, on: bool) -> tuple[Outside, bool]:
        async with self._hand(outside_id):
            held = await self._held(outside_id)
            way = self._way_of(held)
            there = way.abilities.archives and not held.only_read and held.missing_since is None
            if there:
                await self._not_at_work_as_another(held)
                await way.archive(await self._place(held.runtime, held.found_as), held.listed, on)
            # Where its program knows nothing of it, what it lists would bring it back: out of sight here instead.
            changed = await self.records.update(outside_id, **({"archived": int(on)} if there else {"hidden": int(on)}))
            return changed or held, there

    async def hide(self, outside_id: str, on: bool) -> Outside:
        await self._held(outside_id)
        changed = await self.records.update(outside_id, hidden=int(on))
        assert changed is not None
        return changed

    async def delete(self, outside_id: str) -> None:
        """Delete a session there, and once it is, here. Raises ``OutsideRefused``: it is left as it is then."""
        async with self._hand(outside_id):
            held = await self._held(outside_id)
            if held.deleting_at is not None:
                raise LookupError(outside_id)
            if await self.records.under_way(outside_id):
                raise OutsideRefused("in_use")
            if held.missing_since is None:
                way = self._way_of(held)
                if not way.abilities.deletes or held.only_read:
                    raise OutsideRefused("unsupported")
                place = await self._place(held.runtime, held.found_as)
                # On record first: where the host goes away in between, the next list settles it.
                await self.records.note(outside_id, deleting_at=self._ledger._clock())
                try:
                    await way.delete(place, held.listed)
                except BaseException:
                    await asyncio.shield(self.records.note(outside_id, deleting_at=None))
                    raise
            await self.records.drop(outside_id)
        await self._tell_removed(outside_id)

    async def _tell_removed(self, outside_id: str) -> None:
        if self._removed is None:
            return
        try:
            await self._removed(outside_id)
        except Exception as failure:  # noqa: BLE001 - it is gone all the same, and what is left of it is found out when it is next looked at
            logger.warning("what was kept of a removed session could not be removed (exc_type=%s)", type(failure).__name__)

    async def let_go(self, runtime: str, account_id: str) -> None:
        """End what is up for an account whose directory is about to change."""
        await self._talks.let_go(runtime, account_id)

    @contextlib.asynccontextmanager
    async def none_up(self, kind: str) -> AsyncIterator[None]:
        """Have no program of a kind up that was started to look at its sessions, for as long as it is being removed.

        What is up is ended; whoever asks for something meanwhile waits.
        """
        async with self._sharing.setdefault(kind, asyncio.Lock()), self._talks.held_back(kind):
            await self._talks.let_go_of_all(kind)
            yield

    async def forget_unread(self) -> int:
        """Remove what was read of sessions nobody looked at for a while; returns of how many."""
        from config.nekopower_settings import OUTSIDE_KEPT_DAYS

        old = await self.records.unread_since(self._ledger._clock() - OUTSIDE_KEPT_DAYS * 86400.0)
        for outside_id in old:
            await self.records.clear(outside_id)
            await self._tell_removed(outside_id)
        return len(old)

    # -- several accounts with one set of sessions ---------------------------------------

    async def share(self, kind: str, on: bool) -> dict[str, Any]:
        """Have every account of a kind use the sessions of the user's own sign-in, or each its own again.

        Raises ``OutsideRefused``: ``unsupported`` for a kind that cannot,
        ``no_links`` where the disk cannot, ``in_use`` while a task agent
        works in it or a program has one of its folders open. Where some
        were parted already as that was found, what they had for that while
        is told with it, as the answer tells it: ``kept`` and ``differing``;
        and in ``partly`` those of which something could not be read or copied.
        """
        way = self.way(kind)
        if way is None or way.abilities.shares != "links":
            raise OutsideRefused("unsupported")
        def write(shared_now: bool) -> None:
            from utils.file_utils import atomic_write_json, unlink_tolerating_replace

            # (One file for all kinds: two of them may be changed at once.)
            with self._writing:
                kinds = set(self._shared())
                (kinds.add if shared_now else kinds.discard)(kind)
                path = self._state_dir() / _SHARED_FILE
                if not kinds:
                    # Also where the disk is full, which may be why this is taken back.
                    unlink_tolerating_replace(path, missing_ok=True)
                    return
                path.parent.mkdir(parents=True, exist_ok=True)
                atomic_write_json(path, sorted(kinds))

        told: dict[str, Any] = {"kept": [], "differing": [], "skipped": [], "elsewhere": []}
        shared: list[sharing.Shared] = []
        parted: dict[str, list[tuple[Path, Path]]] = {}
        # The folders that are beside those of an account since (they are not removed), and what differs in them.
        left = sharing.Shared()
        over: list[bool] = []
        try:
            # (Parted are all that are linked, also one that cannot be used; not while somebody signs in as it.)
            async with self._holding(kind, way, told["skipped"] if on else None) as homes:
                if not on:
                    # These are not parted below. Shared once more, they lead to where the user's own are now, and can be.
                    told["elsewhere"] = await self._linked_elsewhere(kind, way)
                before = kind in await asyncio.to_thread(self._shared)
                try:
                    # That they share is on record for as long as any folder is linked: where the host goes away half
                    # way, the next list links the rest (``_join_late``), and takes none for an account of its own.
                    if on:
                        await to_thread_through_cancellation(write, True)
                    for account, own_home, home in homes:
                        # (To its end, whoever asked for it is there still or not: what was done is known then.)
                        if on:
                            await to_thread_through_cancellation(
                                lambda own=own_home, its=home: shared.append(sharing.share(own, its, way.shared_folders))
                            )
                            told["kept"].extend(shared[-1].kept)
                            told["differing"].extend(shared[-1].differing)
                        else:
                            its_own = await self._sessions_of(kind, account)
                            await to_thread_through_cancellation(lambda own=own_home, its=home, name=account, keeps=its_own: parted.update(
                                {name: sharing.part(own, its, way.shared_folders, keeps, left)}
                            ))
                    if not on:
                        await to_thread_through_cancellation(lambda: (write(False), over.append(True)))
                except BaseException:
                    if over:
                        # Done, and it is on record: only that nobody waits for the answer any more.
                        raise
                    # All of them, or none: a page says of the kind whether they are.
                    for done in reversed(shared):
                        await to_thread_through_cancellation(sharing.undo, done)
                    while parted:
                        names = parted.popitem()[1]
                        await to_thread_through_cancellation(sharing.join_again, names, left)
                    if on and not before:
                        try:
                            await to_thread_through_cancellation(write, False)
                        except OSError:
                            logger.warning("that the accounts of %s do not share could not be written down", kind, exc_info=True)
                    raise
                finally:
                    # However it went: an account may be removed as soon as it is let go of.
                    await self._changed_hands(kind, way, parted=parted)
        except OSError as exc:
            # (Mostly a program has something open. Where the disk is full, or has no links, that is what to say.)
            code = "failed" if exc.errno == errno.ENOSPC else "no_links" if isinstance(exc, sharing.NoLinks) else "in_use"
            raise OutsideRefused(code, str(exc), kept=left.kept, partly=left.partly, differing=left.differing) from exc
        except AccountRefused as exc:
            raise OutsideRefused("in_use" if exc.code in ("account_in_use", "account_busy") else "failed", exc.code) from exc
        return told

    @contextlib.asynccontextmanager
    async def _holding(self, kind: str, way: Way, skipped: list[str] | None) -> AsyncIterator[list[tuple[str, Path, Path]]]:
        """Hold every account of a kind while their folders change hands; gives what ``_homes`` does.

        One at a time for a kind, whoever does it. From the look at whether a
        task agent is at work on, none begins as one of them: it waits, and
        finds the folders as they are by then. Raises ``OutsideRefused``
        (``in_use``) and ``AccountRefused``.
        """
        async with self._sharing.setdefault(kind, asyncio.Lock()), self._talks.held_back(kind):
            # Asked for first: where an account is, is not told while it is held.
            homes = await self._homes(kind, way, skipped=skipped)
            if skipped is None:
                # To be parted: one that was never linked has no part in it, whoever signs in as it just now.
                homes = [each for each in homes if await asyncio.to_thread(sharing.is_linked, *each[1:], way.shared_folders)]
            book = accounts_of(self._drivers[kind])
            async with contextlib.AsyncExitStack() as held:
                for account, _own_home, _home in homes:
                    await held.enter_async_context(book.held(kind, account))
                if self._working is not None and await self._working(kind):
                    raise OutsideRefused("in_use")
                yield homes

    async def _homes(self, kind: str, way: Way, *, skipped: list[str] | None = None) -> list[tuple[str, Path, Path]]:
        """Return each account of a kind with the user's own directory and its own.

        Where ``skipped`` is given, only those that can be used just now: the others are named in it.
        """
        book, own = accounts_of(self._drivers[kind]), self._own_environment()
        own_home = self._home(way, own)
        if book is None or own_home is None:
            return []
        found = []
        for account in await book.accounts(kind):
            if account.id == OWN:
                continue
            if skipped is not None:
                try:
                    await book.environment(kind, account.id)
                except AccountRefused:
                    skipped.append(account.shown_name or account.id)
                    continue
            home = self._home(way, {**own, **book.points_at(kind, account.id)})
            if home is not None and home != own_home:
                found.append((account.id, own_home, home))
        return found

    async def _linked_elsewhere(self, kind: str, way: Way) -> list[str]:
        """What the user calls the accounts of a kind that have a session folder linked to another place than the user's own is at now."""
        homes = {account: (own, home) for account, own, home in await self._homes(kind, way)}
        if not homes:
            return []
        return [
            account.shown_name or account.id for account in await accounts_of(self._drivers[kind]).accounts(kind)
            if account.id in homes and await asyncio.to_thread(sharing.is_elsewhere, *homes[account.id], way.shared_folders)
        ]

    async def _join_late(self, kind: str) -> None:
        """Link an account that was added, or could be used again, since those of its kind were given one set of sessions."""
        way = self.way(kind)
        if way is None or way.abilities.shares != "links" or kind not in await asyncio.to_thread(self._shared):
            return
        try:
            apart = [
                account for account, own, home in await self._homes(kind, way, skipped=[])
                if not await asyncio.to_thread(sharing.shares, own, home, way.shared_folders)
                # (Not one that the user linked to some other place, unless they say so: ``share``.)
                and not await asyncio.to_thread(sharing.is_elsewhere, own, home, way.shared_folders)
            ]
            if not apart:
                return
            async with self._holding(kind, way, []) as homes:
                if kind not in await asyncio.to_thread(self._shared):
                    # Parted by the user since.
                    return
                try:
                    for account, own_home, home in homes:
                        if account in apart:
                            joined = await to_thread_through_cancellation(sharing.share, own_home, home, way.shared_folders)
                            if joined.kept:
                                logger.info(
                                    "an account of %s was given the sessions of the others; what it had is kept in %s, %d of them are not the same",
                                    kind, joined.kept, len(joined.differing),
                                )
                finally:
                    await self._changed_hands(kind, way)
        except (OSError, AccountRefused, OutsideRefused) as exc:
            # In use, say: tried again with the next list.
            logger.warning("an account of %s could not be given the sessions of the others yet: %s", kind, type(exc).__name__)

    async def _sessions_of(self, kind: str, account: str) -> frozenset[str]:
        """The sessions that are gone on with as an account, by their ids in its program: those listed as its, and the host's own."""
        theirs = await self._ledger.run(lambda conn: [
            str(row["foreign_id"]) for row in conn.execute(
                "SELECT foreign_id FROM outside_sessions WHERE runtime = ? AND account = ?", (kind, account)
            )
        ])
        ours = await self._ours(account=account)
        return frozenset(theirs) | ours.get(kind, frozenset())


class _Ours:
    """Tells the turns a task agent of the host's own did in a session from the others, of those that are new there.

    Its program does not say which they are. Where it says when each began,
    they are those that began while ours was at work. Where it does not, they
    are the first of what is new: everything before was read as ours began
    (``behind``: that did not work out, and they are looked for among all).
    What was said in one settles it where several might be; and where one of
    ours should be there for long (``late``) and may never come to be, only
    that does: the first of what is new may be the user's by then.
    """

    def __init__(self, done: OurTurns, *, behind: bool, late: bool = False) -> None:
        self._done = done
        self._behind = behind
        self._late = late
        self._said = sorted({plain(text) for text in done.said if plain(text)}, key=len, reverse=True)
        self._found = 0

    def missing(self) -> bool:
        """Whether fewer were found than there were runs: they may come to be on record there yet."""
        return self._found < len(self._done.runs)

    def _is_ours(self, turn: Turn) -> bool:
        """Whether what was said in a turn is what the user said here, and nothing else."""
        rest = plain(turn.said)
        if not rest:
            return False
        for text in self._said:
            rest = rest.replace(text, " ")
        return not rest.strip()

    def among(self, turns: Sequence[Turn]) -> set[str]:
        runs, more = self._done.runs, self._done.told
        if not runs:
            return set()
        found: list[Turn] = []
        if all(turn.at is not None for turn in turns):
            for began, ended in runs:
                there = [
                    turn for turn in turns
                    if turn not in found and began - _CLOCK_SLACK_SECONDS <= (turn.at or 0.0) <= ended + _CLOCK_SLACK_SECONDS
                ]
                ours = [turn for turn in there if self._is_ours(turn)] or there[:1]
                found.extend(ours[: 1 + more])
                self._found += bool(ours)
                more -= max(0, len(ours) - 1)
        elif self._late:
            found = [turn for turn in turns if self._is_ours(turn)][: len(runs) + more]
            self._found = min(len(found), len(runs))
        else:
            first = 0
            if self._behind:
                first = next(
                    (index for index, turn in enumerate(turns) if self._is_ours(turn)), max(0, len(turns) - len(runs)),
                )
            found = list(turns[first : first + len(runs)])
            self._found = len(found)
            for turn in turns[first + len(runs) :]:
                if more <= 0 or not self._is_ours(turn):
                    break
                found.append(turn)
                more -= 1
        return {turn.key for turn in found}


def plain(text: str) -> str:
    return " ".join(text.split())


def _by_folder(projects: Mapping[str, str], folders: Sequence[str]) -> dict[str, str]:
    """Return which project each folder is of: the one whose folder it is, or is in; the innermost of several."""
    known = sorted(
        ((os.path.normcase(os.path.normpath(folder)), name) for folder, name in projects.items() if folder),
        key=lambda each: len(each[0]), reverse=True,
    )
    found = {}
    for folder in dict.fromkeys(folders):
        plain = os.path.normcase(os.path.normpath(folder)) if folder else ""
        name = next((name for at, name in known if plain == at or plain.startswith(at + os.sep)), None)
        if name:
            found[folder] = name
    return found
