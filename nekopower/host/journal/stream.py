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

"""What is pushed to a page that shows the journals while it is open (``GET /console/stream``).

One ``Hub`` in the process. It is told when rows of ``events`` are on record
(``Ledger.subscribe_rows``) and of a piece of text as it is said
(``delta``), and turns what was written into what a page is told:

* ``item``     - an entry of a session's journal that is new or changed;
* ``ask``      - a question that was put, or that was answered or taken back;
* ``sessions`` - the rows of sessions that changed, whole; and ``gone``, the
  sessions that are no more;
* ``delta``    - a piece of a reply, a thought or a call's output that is not
  on record yet;
* ``outside``  - the sessions of other programs: that the list of them changed, and which of them
  has more to read (how far its rows go, and how often they were written anew). What it has is not
  told: a page that shows one reads it;
* ``removed``  - something that was in a session is not any more (a commission went to another one, or the
  user took back what they said before it began): what a page has of it is of before, and it is read anew;
* ``gap``      - this connection missed something: what it shows is read anew.

Each is worked out once, in the order of the rows, and kept for a while
(``RING``). What was written is told by the ``rowid`` of the row that made
it so; of several told of one row only the last carries that number, and one
that tells of a session that is gone is the last of them. A connection that
comes back with the number it had last is told what came after, from what is
kept; one that was away for longer than that is told ``gap``. A piece of text
is never told again. Nobody that is slow to take what is told holds anything
up: what does not fit is dropped, and that connection is told ``gap``.

A page also says whether its window is on the screen (``visible``), and
connects anew when that changes: so the host knows which sessions the user has
before their eyes (``Hub.seen``), for as long as the connection stands.

While no page is connected nothing is worked out: the rows written then are
neither read nor made into entries. The next connection begins with the
ledger as it is by then, and one that comes back with a number from before
is told ``gap``, as for any it missed.

Reads the ledger and the journal; no model is asked.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
from collections import deque
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)

# How many of what was told are kept, for a connection that comes back.
RING = 4000
# How many a connection may have waiting to be sent before it is told it missed something.
QUEUE = 2000
# How long the rows written are gathered before what they make is worked out, in seconds.
GATHER_SECONDS = 0.1
# How many rows are read at a time.
_READ = 2000
# Told to every connection, of whichever session.
_TO_ALL = frozenset({"sessions", "ask", "outside", "gap"})


@dataclass(slots=True)
class Note:
    """One thing a page is told: its ``event`` and ``data``, and the row it is numbered by (None: not numbered)."""

    event: str
    data: dict[str, Any]
    row: int | None = None
    session: str | None = None

    def text(self) -> str:
        """As a server-sent event."""
        number = f"id: {self.row}\n" if self.row is not None else ""
        return f"{number}event: {self.event}\ndata: {json.dumps(self.data, ensure_ascii=False, default=str)}\n\n"


@dataclass(eq=False)
class Listener:
    """One connection: the sessions whose journals it follows, whether its window is on the screen, and what waits to be sent to it."""

    sessions: frozenset[str]
    queue: asyncio.Queue[Note] = field(default_factory=lambda: asyncio.Queue(QUEUE))
    missed: bool = False
    visible: bool = False

    def wants(self, note: Note) -> bool:
        return note.event in _TO_ALL or note.session in self.sessions

    def put(self, note: Note) -> None:
        if not self.wants(note):
            return
        try:
            self.queue.put_nowait(note)
        except asyncio.QueueFull:
            # Too slow to take it: told it missed something once it catches up.
            self.missed = True

    async def next(self, timeout: float) -> Note | None:
        """Return what is to be sent next; ``gap`` where something was dropped; None where nothing came in ``timeout``."""
        if self.missed:
            self.missed = False
            while not self.queue.empty():
                self.queue.get_nowait()
            return Note("gap", {})
        try:
            return await asyncio.wait_for(self.queue.get(), timeout)
        except asyncio.TimeoutError:
            return None


def _parsed(text: Any) -> dict[str, Any]:
    try:
        value = json.loads(text) if isinstance(text, str) else None
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


class Hub:
    """Tells the connections of the process what changed in the journals. See the module docstring.

    ``journal`` is a ``reader.Journal``; ``session_rows(ids)`` returns the
    rows of the sessions named, by id (one that is not shown anywhere is
    left out); ``question_of(commission_id)`` the question a commission
    waits on as a page shows it, None where it waits on none;
    ``unseen(ids)`` is told of sessions no page on the screen shows any more.
    """

    def __init__(
        self,
        ledger: Any,
        journal: Any,
        session_rows: Callable[[list[str]], Awaitable[dict[str, dict[str, Any]]]],
        question_of: Callable[[str], Awaitable[dict[str, Any] | None]],
        unseen: Callable[[list[str]], Awaitable[None]] | None = None,
    ) -> None:
        from nekopower.host.outside_records import OutsideRecords

        self._ledger = ledger
        self._outside = OutsideRecords(ledger)
        self._journal = journal
        self._session_rows = session_rows
        self._question_of = question_of
        self._unseen = unseen
        self._listeners: set[Listener] = set()
        self._ring: deque[Note] = deque(maxlen=RING)
        # The last row worked out, and the last of those of which nothing is kept any more:
        # a connection that comes back from before that missed something.
        self._last = 0
        self._forgotten = 0
        self._work: deque[tuple[str, Any]] = deque()
        # Rows were written while nobody was connected, and were left alone: where they end
        # is read as somebody connects (``connect``).
        self._behind = False
        # One connection is set up at a time: one that comes after another, where nothing was worked out,
        # does not move where it is worked out from past what that one was told.
        self._connecting = asyncio.Lock()
        self._woken = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        # Work of its own on its way, held until done (a task nobody holds may be collected meanwhile).
        self._pending: set[asyncio.Future[None]] = set()
        self._unsubscribe: Callable[[], None] | None = None

    # -- the life of it ----------------------------------------------------

    async def start(self) -> None:
        """Begin with the ledger as it is now: what was written before is read, never told."""
        if self._task is not None:
            return
        # Heard from before where the ledger ends is read: a row written in between is not missed
        # (with nobody connected yet it leaves it behind, and the first to connect reads where rows end).
        self._unsubscribe = self._ledger.subscribe_rows(self._rows_written)
        try:
            self._last = self._forgotten = await self._ledger.run(
                lambda conn: int(conn.execute("SELECT COALESCE(MAX(rowid), 0) FROM events").fetchone()[0])
            )
        except BaseException:
            self._unsubscribe()
            self._unsubscribe = None
            raise
        self._task = asyncio.ensure_future(self._run())

    async def close(self) -> None:
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass  # As it was told to: closing.
            except Exception:  # noqa: BLE001 - closing: what went wrong is of no use any more
                logger.debug("the journal's hub ended with an error as it was closed", exc_info=True)

    @property
    def last(self) -> int:
        """The last row of ``events`` what is told is worked out up to."""
        return self._last

    def _rows_written(self) -> None:
        if not self._listeners:
            # Nobody to tell: worked out by nobody either.
            self._behind = True
            return
        if not any(kind == "rows" for kind, _ in self._work):
            # One waiting reads all that is written by the time it is worked out: pieces of text said
            # meanwhile are not held up behind another.
            self._work.append(("rows", None))
        self._woken.set()

    def delta(self, data: dict[str, Any]) -> None:
        """Tell the connections that follow a session a piece of text as it is said. Never waits."""
        if not self._listeners:
            return
        self._work.append(("delta", data))
        self._woken.set()

    # -- connections -------------------------------------------------------

    async def connect(self, sessions: Iterable[str], after: int | None, *, visible: bool = False) -> Listener:
        """Return a connection that follows ``sessions``, told first what came after the row ``after``.

        ``visible``: its window is on the screen.

        Told ``gap`` first where what came after that is not all kept: also
        where rows were written while nobody was connected (they were not
        worked out).
        """
        async with self._connecting:
            return await self._connect(sessions, after, visible)

    async def _connect(self, sessions: Iterable[str], after: int | None, visible: bool) -> Listener:
        """``connect``, one at a time."""
        if self._behind:
            top = await self._ledger.run(
                lambda conn: int(conn.execute("SELECT COALESCE(MAX(rowid), 0) FROM events").fetchone()[0])
            )
            self._last = max(self._last, top)
            self._forgotten = max(self._forgotten, top)
        listener = Listener(frozenset(str(item) for item in sessions if item), visible=visible)
        if after is not None:
            if after < self._forgotten:
                listener.put(Note("gap", {}))
            # What was told of one row is kept together, the numbered one last: a row after
            # ``after`` is told again whole.
            told: list[Note] = []
            for note in self._ring:
                told.append(note)
                if note.row is not None:
                    if note.row > after:
                        for each in told:
                            listener.put(each)
                    told = []
        self._listeners.add(listener)
        if self._behind:
            # What was written while that was read is worked out from where it was read.
            self._behind = False
            self._rows_written()
        return listener

    def disconnect(self, listener: Listener) -> None:
        """Let a connection go; told twice, the second time is nothing."""
        if listener not in self._listeners:
            return
        self._listeners.discard(listener)
        gone = [session for session in sorted(listener.sessions) if not self.seen(session)] if listener.visible else []
        if gone and self._unseen is not None:
            self._aside(self._unseen(gone), "telling that a session is on no screen any more")

    def seen(self, session: str) -> bool:
        """Whether a page whose window is on the screen shows this session just now."""
        return any(listener.visible and session in listener.sessions for listener in self._listeners)

    def _aside(self, work: Awaitable[None], what: str) -> None:
        """Have something done beside this, held until it is; what goes wrong is put in the log."""

        async def done() -> None:
            try:
                await work
            except Exception:  # noqa: BLE001 - nobody waits for it
                logger.warning("%s failed", what, exc_info=True)

        doing = asyncio.ensure_future(done())
        self._pending.add(doing)
        doing.add_done_callback(self._pending.discard)

    @property
    def followed(self) -> frozenset[str]:
        """The sessions whose journals some connection follows just now."""
        return frozenset(session for listener in self._listeners for session in listener.sessions)

    # -- working out what was written --------------------------------------

    async def _run(self) -> None:
        while True:
            await self._woken.wait()
            self._woken.clear()
            while self._work:
                kind, data = self._work.popleft()
                if kind == "delta":
                    self._tell(Note("delta", data, None, str(data.get("session") or "")), keep=False)
                    continue
                await asyncio.sleep(GATHER_SECONDS)
                if not self._listeners:
                    # The last one went meanwhile: nothing is worked out for nobody.
                    self._behind = True
                    continue
                try:
                    await self._catch_up()
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001 - the pages are told they missed something, and read anew
                    logger.warning("working out what changed in the journals failed", exc_info=True)
                    self._skip_to_now()

    def _tell(self, note: Note, *, keep: bool = True) -> None:
        if keep:
            if len(self._ring) == self._ring.maxlen:
                # The oldest goes: its row (that of the numbered one after it, for one that is not
                # numbered) can no longer be told whole.
                gone = next((each.row for each in self._ring if each.row is not None), None)
                if gone is not None:
                    self._forgotten = max(self._forgotten, gone)
            self._ring.append(note)
        for listener in list(self._listeners):
            listener.put(note)

    def _skip_to_now(self) -> None:
        async def skip() -> None:
            self._last = self._forgotten = await self._ledger.run(
                lambda conn: int(conn.execute("SELECT COALESCE(MAX(rowid), 0) FROM events").fetchone()[0])
            )
            self._tell(Note("gap", {}), keep=False)

        self._aside(skip(), "going on from where the ledger ends now")

    async def _catch_up(self) -> None:
        while True:
            if not self._listeners:
                # The last one went meanwhile: what is left is worked out by nobody.
                self._behind = True
                return
            since = self._last
            rows = await self._ledger.run(lambda conn: _rows_after(conn, since))
            if not rows:
                return
            await self._work_out(since, rows)
            self._last = rows[-1]["rowid"]
            if len(rows) < _READ:
                return

    async def _work_out(self, since: int, rows: list[dict[str, Any]]) -> None:
        upto = rows[-1]["rowid"]
        # Which sessions these rows are of: of a commission its session, and of a change of status
        # of one a task agent started, the session of that one as well (what it started changed).
        sessions_of: dict[int, set[str]] = {}
        gone: dict[str, int] = {}
        # Of the sessions of other programs: the last row of each, and the last that said the list changed.
        outside: dict[str, int] = {}
        # Which session there is less in than before, by the row that says so.
        left: dict[int, str] = {}
        for row in rows:
            if row["outside"] is not None:
                outside[row["outside"]] = row["rowid"]
                continue
            found = set(row["sessions"])
            if row["type"] == "session_changed" and "gone" in (_parsed(row["payload"]).get("what") or ()):
                gone[next(iter(found))] = row["rowid"]
            sessions_of[row["rowid"]] = found
            if row["left"]:
                left[row["rowid"]] = row["left"]
        touched = sorted({sid for found in sessions_of.values() for sid in found} - set(gone))
        # What each row made of the entries, by the row: those of one row together.
        by_row: dict[int, list[Note]] = {}
        for session_id in touched:
            for entry in await self._journal.changed(session_id, since):
                if entry["rev"] > upto:
                    continue
                by_row.setdefault(entry["rev"], []).append(Note("item", {"session": session_id, "entry": entry}, None, session_id))
                ask = await self._ask_of(session_id, entry, since)
                if ask is not None:
                    by_row.setdefault(entry["rev"], []).append(ask)
        for rowid, session_id in left.items():
            if session_id not in gone:
                by_row.setdefault(rowid, []).append(Note("removed", {"session": session_id}, None, session_id))
        # Each session's row, by the last of these rows of it.
        last_of: dict[str, int] = {}
        for rowid, found in sessions_of.items():
            for session_id in found:
                last_of[session_id] = max(last_of.get(session_id, 0), rowid)
        for outside_id, rowid in outside.items():
            # One that is gone on with here is among the host's own sessions: its row there is another as well.
            if outside_id:
                last_of[outside_id] = max(last_of.get(outside_id, 0), rowid)
        shown = await self._session_rows([sid for sid in last_of if sid not in gone]) if last_of else {}
        sessions_by_row: dict[int, list[dict[str, Any]]] = {}
        for session_id, rowid in last_of.items():
            if session_id in shown:
                sessions_by_row.setdefault(rowid, []).append(shown[session_id])
        epochs = {held.id: held.epoch for held in (await self._outside.those(outside)).values()} if outside else {}
        for rowid in sorted(set(by_row) | set(sessions_by_row) | set(gone.values()) | set(outside.values())):
            notes = list(by_row.get(rowid, ()))
            for outside_id, at in outside.items():
                if at == rowid:
                    notes.append(Note("outside", (
                        {"session": outside_id, "cursor": rowid, "epoch": epochs.get(outside_id, 0)} if outside_id else {"listed": True}
                    )))
            # A question answered is told before the row of its session goes back to work.
            notes.sort(key=lambda note: {"item": 0, "ask": 1}.get(note.event, 2))
            if rowid in sessions_by_row:
                notes.append(Note("sessions", {"sessions": sessions_by_row[rowid]}))
            ended = [sid for sid, at in gone.items() if at == rowid]
            if ended:
                notes.append(Note("sessions", {"sessions": [], "gone": ended}))
            for at, note in enumerate(notes):
                note.row = rowid if at == len(notes) - 1 else None
                self._tell(note)

    async def _ask_of(self, session_id: str, entry: dict[str, Any], since: int) -> Note | None:
        """What is told to every page of a question an entry tells of: as it was put, or as it ended."""
        if entry["type"] != "ask" or not entry.get("question_id"):
            return None
        base = {"session": session_id, "commission": entry["commission"], "question_id": entry["question_id"]}
        if entry["state"] == "open":
            if entry["cursor"] <= since:
                return None
            asked = await self._question_of(str(entry["commission"]))
            if asked is None or asked.get("id") not in (None, entry["question_id"]):
                return None
            return Note("ask", {**base, "state": "open", "ask": asked})
        told = {**base, "state": entry["state"]}
        if entry.get("choice"):
            told["choice"] = entry["choice"]
        return Note("ask", told)


def _rows_after(conn: sqlite3.Connection, since: int) -> list[dict[str, Any]]:
    """The rows of ``events`` after ``since``, each with the sessions it is of. On the ledger's thread."""
    from nekopower.host.ledger import SESSION_ROWS_PREFIX
    from nekopower.host.outside_records import OUTSIDE_PREFIX

    rows = conn.execute(
        "SELECT e.rowid, e.commission_id, e.type, e.payload, c.session_id, c.parent_id, "
        "(SELECT p.session_id FROM commissions p WHERE p.id = c.parent_id) AS parent_session "
        "FROM events e LEFT JOIN commissions c ON c.id = e.commission_id WHERE e.rowid > ? ORDER BY e.rowid LIMIT ?",
        (since, _READ),
    ).fetchall()
    found: list[dict[str, Any]] = []
    for row in rows:
        commission_id = str(row["commission_id"])
        sessions: list[str] = []
        outside = commission_id[len(OUTSIDE_PREFIX) :] if commission_id.startswith(OUTSIDE_PREFIX) else None
        if commission_id.startswith(SESSION_ROWS_PREFIX):
            sessions.append(commission_id[len(SESSION_ROWS_PREFIX) :])
        elif row["session_id"]:
            sessions.append(str(row["session_id"]))
        if row["type"] in ("status", "taken_back") and row["parent_session"]:
            sessions.append(str(row["parent_session"]))
        left = str(_parsed(row["payload"]).get("from") or "") if row["type"] == "moved_to_session" else ""
        if left:
            sessions.append(left)
        elif row["type"] == "taken_back":
            left = str(row["session_id"] or "")
        found.append(
            {
                "rowid": int(row["rowid"]), "type": str(row["type"]), "payload": row["payload"], "sessions": sessions,
                "outside": outside, "left": left,
            }
        )
    return found
