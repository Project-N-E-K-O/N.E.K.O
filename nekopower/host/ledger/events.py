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

"""Events, cross-session messaging, wakes, outbox, timeline, archives, and owner inbox for ``nekopower.host.ledger``.

Domain 4 of the ``nekopower.host.ledger`` package split: ``EventsMixin``
contributes resting/messages/wake requests/compaction, event logs and space-taint
queries, screen timeline reads, outbox delivery queue, commission detail archives,
owner inbox queue, and side-answer deduplication.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from collections.abc import Callable, Iterable
from typing import Any

from nekopower.host import ledger as _ledger_facade
from .schema import (
    ACTIVE_STATUSES,
    COMMISSION_OVER_REASON,
    ENDED_STATUSES,
    MESSAGE_KINDS,
    WAKE_REASONS,
    Commission,
    CommissionArchive,
    LedgerEvent,
    Message,
    MessageLimits,
    OutboxItem,
    Resting,
    Session,
    WakeRequest,
    _CARRIED_IN,
    _COMMISSION_COLUMNS,
    _ENDED_MARKS,
    _MESSAGE_COLUMNS,
    _OPENED_IN,
    _OPENED_YET,
    _WAKE_COLUMNS,
    _commission,
    _commission_archive,
    _dump,
    _load,
    _message,
    _session,
    _wake,
)


class EventsMixin:
    """Resting, cross-session messages, wake requests, events, timeline, outbox, and archives."""

    # -- resting, messages and wake requests ------------------------------

    async def rest(self, commission_id: str) -> Resting | None:
        """Let a commission rest if something it asked for is still to wake it; return until when, and since when.

        Looked at and written together: only a commission that is
        ``working`` and has a wake request of its own pending rests, and
        one whose last request was carried out, or dropped, just now does
        not (None: the caller ends it as a run without a report is ended).
        From here on it waits for that request with nobody at work on it;
        see ``Commission.resting_since``.
        """

        def work(conn: sqlite3.Connection) -> Resting | None:
            row = conn.execute("SELECT status FROM commissions WHERE id = ?", (commission_id,)).fetchone()
            if row is None or row["status"] != "working":
                return None
            due = conn.execute(
                "SELECT MIN(due_at) AS due FROM wake_requests WHERE commission_id = ? AND status = 'pending'",
                (commission_id,),
            ).fetchone()
            if due is None or due["due"] is None:
                return None
            now = self._clock()
            conn.execute(
                "UPDATE commissions SET resting_since = ?, updated_at = ? WHERE id = ?", (now, now, commission_id)
            )
            self._event(conn, commission_id, "resting", {"until": float(due["due"])})
            return Resting(float(due["due"]), now)

        return await self.run(work)

    async def rest_over(self, commission_id: str, since: float) -> bool:
        """Take back that a commission rests since ``since``: it was given more work as that was written down.

        Only the rest that was written then: one it came to later, after
        the run that work started, stays. Returns whether it was taken
        back.
        """

        def work(conn: sqlite3.Connection) -> bool:
            cursor = conn.execute(
                "UPDATE commissions SET resting_since = NULL, updated_at = ? "
                "WHERE id = ? AND status = 'working' AND resting_since = ?",
                (self._clock(), commission_id, float(since)),
            )
            if not cursor.rowcount:
                return False
            self._event(conn, commission_id, "rest_over", {"since": float(since)})
            return True

        return await self.run(work)

    def _message_insert(self, conn: sqlite3.Connection, values: dict[str, Any]) -> Message:
        row: dict[str, Any] = {name: None for name in _MESSAGE_COLUMNS}
        row.update(kind="note", depth=1, notify_when_done=0, status="queued", status_reason="", created_at=self._clock())
        row.update(values)
        row["body_hash"] = _ledger_facade.body_hash(row["body"])
        row["notify_when_done"] = 1 if row["notify_when_done"] else 0
        if row["kind"] not in MESSAGE_KINDS:
            raise ValueError(f"unknown message kind {row['kind']!r}")
        columns = [name for name in _MESSAGE_COLUMNS if name != "id"]
        cursor = conn.execute(
            f"INSERT INTO messages ({', '.join(columns)}) VALUES ({', '.join('?' for _ in columns)})",
            [row[name] for name in columns],
        )
        message = _message(conn.execute("SELECT * FROM messages WHERE id = ?", (cursor.lastrowid,)).fetchone())
        assert message is not None
        return message

    def _wake_insert(self, conn: sqlite3.Connection, values: dict[str, Any]) -> WakeRequest:
        now = self._clock()
        row: dict[str, Any] = {name: None for name in _WAKE_COLUMNS}
        row.update(note="", due_at=now, status="pending", status_reason="", depth=0, created_at=now)
        row.update(values)
        if row["reason"] not in WAKE_REASONS:
            raise ValueError(f"unknown wake reason {row['reason']!r}")
        columns = [name for name in _WAKE_COLUMNS if name != "id"]
        cursor = conn.execute(
            f"INSERT INTO wake_requests ({', '.join(columns)}) VALUES ({', '.join('?' for _ in columns)})",
            [row[name] for name in columns],
        )
        wake = _wake(conn.execute("SELECT * FROM wake_requests WHERE id = ?", (cursor.lastrowid,)).fetchone())
        assert wake is not None
        return wake

    async def message_add(
        self,
        *,
        from_session: str,
        from_commission: str | None,
        to_session: str,
        body: str,
        depth: int,
        notify_when_done: bool,
        notice_after: float,
        limits: MessageLimits,
        forbid_tainted_sender: bool = False,
        require_target: bool = False,
    ) -> tuple[Message | None, str, float]:
        """Put a note of one session for another on record, to be handed over; ``(message, refusal, wait)``.

        Written first and handed over afterwards (``wake_requests`` gets
        the row that has it handed over, due now), as a report is. What
        one session may write is counted here, from what is on record,
        so it is counted the same after the host was started anew:
        ``refusal`` is ``"over"`` (the commission that writes is not
        under way any more: it was stopped while this was on its way, and
        what it wrote would start work after the stop), ``"same"`` (these
        words went to that session a moment ago, and are sent once), ``"too_soon"`` (``wait`` says how
        many seconds are left), ``"too_many"`` (this session wrote its
        share for the hour; ``wait`` again), ``"queue_full"`` (too much
        waits for that session already), or empty with the message.

        With ``notify_when_done`` the sending commission is woken when the
        turn the note begins is over, or after ``notice_after`` seconds
        without that: the second is written here, as a wake request of
        the commission's own, and dropped when the first comes.
        """

        def work(conn: sqlite3.Connection) -> tuple[Message | None, str, float]:
            now = self._clock()
            if require_target and conn.execute(
                "SELECT 1 FROM sessions WHERE id = ? LIMIT 1",
                (to_session,),
            ).fetchone() is None:
                return None, "unknown", 0.0
            if from_commission is not None:
                # As it stands now, in this transaction, and not as it stood
                # when the call came in.
                writer = conn.execute(
                    "SELECT status, origin_trust_tier FROM commissions WHERE id = ?",
                    (from_commission,),
                ).fetchone()
                if writer is None or writer["status"] not in ("working", "waiting_user"):
                    return None, "over", 0.0
                if forbid_tainted_sender and str(writer["origin_trust_tier"] or "T0") not in ("T0", "T1"):
                    return None, "tainted", 0.0
            if forbid_tainted_sender and self._session_is_tainted_conn(conn, from_session):
                return None, "tainted", 0.0
            digest = _ledger_facade.body_hash(body)
            # What counts against a note is what was written in the time
            # before it. A note with a later time than now was written
            # before the clock of the computer was set back. Set back by a
            # little, the note is of a moment ago and counts as that: each
            # of these looks as far ahead as it looks back. Set back by
            # more, it is left out: counted, it would keep its session
            # from writing for as long as the clock was set back by.
            same = conn.execute(
                "SELECT 1 FROM messages WHERE from_session = ? AND to_session = ? AND kind = 'note' "
                "AND body_hash = ? AND created_at >= ? AND created_at <= ? AND status != 'void' LIMIT 1",
                (from_session, to_session, digest, now - limits.dedup_seconds, now + limits.dedup_seconds),
            ).fetchone()
            if same is not None:
                return None, "same", 0.0
            last = conn.execute(
                "SELECT MAX(created_at) AS at FROM messages WHERE from_session = ? AND to_session = ? "
                "AND kind = 'note' AND created_at <= ?",
                (from_session, to_session, now + limits.target_interval),
            ).fetchone()
            if last is not None and last["at"] is not None and now - last["at"] < limits.target_interval:
                # (Never longer than the whole of it: a note of a time to
                # come is no further back than now.)
                return None, "too_soon", min(limits.target_interval, limits.target_interval - (now - last["at"]))
            # (The questions it asked are counted apart: ``ask_add``.)
            wait = _ledger_facade._hour_used(conn, from_session, "note", now, limits.per_hour)
            if wait is not None:
                return None, "too_many", wait
            # The notes that wait, and not what else waits for the session
            # (word that a turn is over is a message too).
            waiting = conn.execute(
                "SELECT COUNT(*) AS n FROM messages WHERE to_session = ? AND status = 'queued' AND kind = 'note'",
                (to_session,),
            ).fetchone()
            if waiting is not None and waiting["n"] >= limits.queue_max:
                return None, "queue_full", 0.0
            message = self._message_insert(
                conn,
                {
                    "from_session": from_session,
                    "from_commission": from_commission,
                    "to_session": to_session,
                    "kind": "note",
                    "body": body,
                    "depth": int(depth),
                    "notify_when_done": notify_when_done,
                    "created_at": now,
                },
            )
            # With what hands it over, in this transaction: a stop of
            # everything drops the notes by the numbers of these
            # (``notes_mark``), a note and what hands it over together.
            written.append(
                self._wake_insert(
                    conn,
                    {
                        "session_id": to_session,
                        "reason": "message",
                        "message_id": message.id,
                        "depth": int(depth),
                        "due_at": now,
                        "created_at": now,
                    },
                ).id
            )
            if notify_when_done and from_commission:
                self._wake_insert(
                    conn,
                    {
                        "session_id": from_session,
                        "commission_id": from_commission,
                        "reason": "notice_expiry",
                        "message_id": message.id,
                        "due_at": now + notice_after,
                        "created_at": now,
                    },
                )
            if from_commission:
                self._event(
                    conn,
                    from_commission,
                    "message_sent",
                    {"message_id": message.id, "to_session": to_session, "notify_when_done": bool(notify_when_done)},
                )
            return message, "", 0.0

        written: list[int] = []

        def on_record(result: tuple[Message | None, str, float]) -> None:
            # On record now (a transaction that failed wrote nothing, and
            # its number is given out again): a stop from here on drops it.
            # Noted on the ledger's thread, as soon as it is written:
            # whoever asked for the note may have been cancelled meanwhile,
            # and the note is written all the same.
            if written and result[0] is not None:
                self._notes_high = max(self._notes_high or 0, written[-1])
                try:
                    # And whoever hands notes over is told, likewise without
                    # the one that asked for it.
                    loop.call_soon_threadsafe(self._note_written)
                except RuntimeError:
                    pass  # The loop is gone: nobody is left to hand anything over.

        loop = asyncio.get_running_loop()
        return await self.run(work, written=on_record)

    async def ask_add(
        self,
        *,
        from_session: str,
        from_commission: str,
        to_session: str,
        body: str,
        asks_per_hour: int,
    ) -> tuple[Message | None, str, float]:
        """Put on record that a session asks another a question; ``(message, refusal, wait)``.

        Counted from what is on record, as a note is (``message_add``), and
        apart from the notes: ``refusal`` is ``"over"`` (the commission
        that asks is not under way any more), ``"too_many_asks"`` (it
        asked ``asks_per_hour`` questions within the hour), or empty with
        the message; ``wait`` says how many seconds are left. Written as
        delivered: nothing hands it over, a copy of the other session
        answers it (``TaskAgentManager._cb_session_ask``).
        """

        def work(conn: sqlite3.Connection) -> tuple[Message | None, str, float]:
            now = self._clock()
            writer = conn.execute("SELECT status FROM commissions WHERE id = ?", (from_commission,)).fetchone()
            if writer is None or writer["status"] not in ("working", "waiting_user"):
                return None, "over", 0.0
            wait = _ledger_facade._hour_used(conn, from_session, "ask", now, asks_per_hour)
            if wait is not None:
                return None, "too_many_asks", wait
            message = self._message_insert(
                conn,
                {
                    "from_session": from_session,
                    "from_commission": from_commission,
                    "to_session": to_session,
                    "kind": "ask",
                    "body": body,
                    "status": "delivered",
                    "created_at": now,
                    "delivered_at": now,
                },
            )
            self._event(conn, from_commission, "session_asked", {"message_id": message.id, "to_session": to_session})
            return message, "", 0.0

        return await self.run(work)

    async def message_void(self, message_id: int, reason: str) -> None:
        """Put on record that a message comes to nothing (a question that was not asked after all)."""
        await self.run(
            lambda conn: conn.execute(
                "UPDATE messages SET status = 'void', status_reason = ? WHERE id = ?", (str(reason), int(message_id))
            )
        )

    async def message_get(self, message_id: int) -> Message | None:
        return await self.run(
            lambda conn: _message(conn.execute("SELECT * FROM messages WHERE id = ?", (message_id,)).fetchone())
        )

    async def messages_opening(self, commission_id: str) -> list[Message]:
        """Return the notes a commission was filed for, in the order they were written.

        A commission that is filed because a session was written to
        (``source`` ``"session"``) is about what was written: the notes
        that were handed to it as it was filed (``create_for_wakes``),
        which its first ``woken`` event names. What was handed to it
        later is not among them, whenever that was. Nor is a note that is
        its own no longer: one it never took (its opening message was
        refused, say) was put back and handed to another commission, and
        is not said again in this one.
        """

        def work(conn: sqlite3.Connection) -> list[Message]:
            ids = self._opening_wakes(conn, commission_id)
            if not ids:
                return []
            rows = conn.execute(
                "SELECT messages.* FROM messages JOIN wake_requests ON wake_requests.message_id = messages.id "
                f"WHERE wake_requests.id IN ({', '.join('?' for _ in ids)}) AND wake_requests.reason = 'message' "
                "AND messages.kind = 'note' AND messages.delivered_to = ? ORDER BY messages.id",
                [*ids, commission_id],
            ).fetchall()
            return [item for item in (_message(row) for row in rows) if item]

        return await self.run(work)

    async def turn_over(
        self,
        commission_id: str,
        *,
        word: Callable[[Message], str],
        state: str = "",
        taken: Iterable[int] = (),
        only: Iterable[int] | None = None,
    ) -> int:
        """Tell the senders who asked for it that the turn their notes began in a commission is over.

        For every note that was handed to the commission, whose sender
        asked to be told and was not yet: a ``done`` message from this
        commission's session to the sender's, with a wake request of the
        sending commission's own, due now; and the request that would
        have told the sender it waited in vain is dropped. A sender whose
        commission is over is told nothing. ``word`` words the message
        for one note; ``state`` says how the commission stood when the
        turn ended, and is kept with the request (its ``note``), since by
        the time it is handed over the commission may be at something
        else. ``taken`` are wake requests the session is known to have
        taken that could not be put on record as such when it took them:
        they are, here, before the notes are looked at, so that a note
        the turn did answer is told of. ``only`` are the wake requests
        whose notes the turn took, where the caller knows them: none
        but those is told of. A turn whose end could not be written when
        it came is then told of later with its own notes alone, and
        takes none of a turn that came after it; nor does a later turn,
        written first, take its. Returns how many were written. No model
        is called for any of it.
        """

        confirmed = [int(item) for item in taken]
        among = None if only is None else sorted({int(item) for item in only})

        def work(conn: sqlite3.Connection) -> int:
            now = self._clock()
            if confirmed:
                self._taken(conn, confirmed, now)
            # (With none of them given, the list is empty, and no note is among them.)
            of_these = "" if among is None else f" AND wake_requests.id IN ({', '.join('?' for _ in among)})"
            asked = [commission_id, *(among or ())]
            # Those its session took. A note that was handed over and is
            # still on its way (steered in after the run's last request,
            # say) was not answered by this turn: it is told of when the
            # turn that takes it is over, or put back with the session.
            rows = conn.execute(
                "SELECT * FROM messages WHERE delivered_to = ? AND notify_when_done = 1 "
                "AND notified_at IS NULL AND kind = 'note' AND EXISTS ("
                "SELECT 1 FROM wake_requests WHERE wake_requests.message_id = messages.id "
                "AND wake_requests.reason = 'message' AND wake_requests.status = 'fired' "
                f"AND wake_requests.taken_at IS NOT NULL{of_these}) ORDER BY id",
                asked,
            ).fetchall()
            written = 0
            for row in rows:
                note = _message(row)
                assert note is not None
                conn.execute("UPDATE messages SET notified_at = ? WHERE id = ?", (now, note.id))
                # The word that it waited in vain is not said any more: not
                # one that waits, nor one that is on its way to the sender
                # and may yet be put back (said after this, it would be
                # wrong; taken already, the note counts as answered above).
                conn.execute(
                    "UPDATE wake_requests SET status = 'void', status_reason = 'word of it came' "
                    "WHERE message_id = ? AND reason = 'notice_expiry' "
                    "AND (status = 'pending' OR (status = 'fired' AND taken_at IS NULL))",
                    (note.id,),
                )
                sender = (
                    conn.execute("SELECT status FROM commissions WHERE id = ?", (note.from_commission,)).fetchone()
                    if note.from_commission
                    else None
                )
                if sender is None or sender["status"] not in ACTIVE_STATUSES - {"blocked"}:
                    continue
                notice = self._message_insert(
                    conn,
                    {
                        "from_session": note.to_session,
                        "from_commission": commission_id,
                        "to_session": note.from_session,
                        "kind": "done",
                        "body": word(note),
                        "depth": note.depth,
                    },
                )
                self._wake_insert(
                    conn,
                    {
                        "session_id": note.from_session,
                        "commission_id": note.from_commission,
                        "reason": "message",
                        "message_id": notice.id,
                        "note": state,
                    },
                )
                written += 1
            return written

        return await self.run(work)

    async def wake_add(
        self,
        *,
        session_id: str,
        commission_id: str,
        note: str,
        due_at: float,
        depth: int = 0,
        pending_max: int,
        daily_max: int,
    ) -> tuple[WakeRequest | None, str]:
        """Put on record that a commission asked to be woken at a time; ``(request, refusal)``.

        ``refusal`` is ``"too_many_pending"`` when the session has
        ``pending_max`` such times set already, ``"daily_limit"`` when it
        was woken at its own asking, or is to be, ``daily_max`` times
        within a day, ``"over"`` when the commission is not under way; or
        empty with the request. Counted here, from what is on record.
        """

        def work(conn: sqlite3.Connection) -> tuple[WakeRequest | None, str]:
            now = self._clock()
            row = conn.execute("SELECT status FROM commissions WHERE id = ?", (commission_id,)).fetchone()
            if row is None or row["status"] not in ("working", "waiting_user"):
                return None, "over"
            pending = conn.execute(
                "SELECT COUNT(*) AS n FROM wake_requests WHERE session_id = ? AND reason = 'timer' AND status = 'pending'",
                (session_id,),
            ).fetchone()
            if pending["n"] >= pending_max:
                return None, "too_many_pending"
            fired = conn.execute(
                "SELECT COUNT(*) AS n FROM wake_requests WHERE session_id = ? AND reason = 'timer' "
                "AND status = 'fired' AND fired_at >= ?",
                (session_id, now - 86400.0),
            ).fetchone()
            if fired["n"] + pending["n"] >= daily_max:
                return None, "daily_limit"
            wake = self._wake_insert(
                conn,
                {
                    "session_id": session_id,
                    "commission_id": commission_id,
                    "reason": "timer",
                    "note": note,
                    "due_at": float(due_at),
                    "depth": int(depth),
                },
            )
            self._event(conn, commission_id, "wake_set", {"wake_id": wake.id, "due_at": wake.due_at, "note": note})
            return wake, ""

        def on_record(result: tuple[WakeRequest | None, str]) -> None:
            # Whoever hands over what is due is told as soon as the time is
            # on record, as for a note (``message_add``): not by whoever
            # asked for it, who may have been cancelled meanwhile (a tool
            # call of dsh that timed out) while the time was written all
            # the same.
            if result[0] is not None:
                try:
                    loop.call_soon_threadsafe(self._note_written)
                except RuntimeError:
                    pass  # The loop is gone: nobody is left to hand anything over.

        loop = asyncio.get_running_loop()
        return await self.run(work, written=on_record)

    async def wakes_next_due(self, *, after: float | None = None) -> float | None:
        """Return when the first pending wake request is due, or None when none is pending.

        With ``after``, the first that is due later than that: what is due
        already and kept back (its session waits for the user, say) does
        not stand in front of what is still to come.
        """

        def work(conn: sqlite3.Connection) -> float | None:
            if after is None:
                row = conn.execute("SELECT MIN(due_at) AS due FROM wake_requests WHERE status = 'pending'").fetchone()
            else:
                row = conn.execute(
                    "SELECT MIN(due_at) AS due FROM wake_requests WHERE status = 'pending' AND due_at > ?", (after,)
                ).fetchone()
            return None if row is None or row["due"] is None else float(row["due"])

        return await self.run(work)

    async def wakes_due(
        self, *, due_by: float, limit: int = 1000, after: tuple[float, int] | None = None
    ) -> list[WakeRequest]:
        """Return the pending wake requests due by a time, the first due first, ``limit`` at most.

        With ``after`` (when the last one of the rows before was due, and
        its id), those that follow it: for reading on where there are
        more than ``limit``.
        """

        def work(conn: sqlite3.Connection) -> list[WakeRequest]:
            if after is None:
                rows = conn.execute(
                    "SELECT * FROM wake_requests WHERE status = 'pending' AND due_at <= ? ORDER BY due_at, id LIMIT ?",
                    (due_by, int(limit)),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM wake_requests WHERE status = 'pending' AND due_at <= ? "
                    "AND (due_at > ? OR (due_at = ? AND id > ?)) ORDER BY due_at, id LIMIT ?",
                    (due_by, float(after[0]), float(after[0]), int(after[1]), int(limit)),
                ).fetchall()
            return [item for item in (_wake(row) for row in rows) if item]

        return await self.run(work)

    async def wakes_pending(
        self, *, commission_id: str | None = None, session_id: str | None = None
    ) -> list[WakeRequest]:
        """Return the pending wake requests of a commission's own, or of everything for a session; the first due first."""

        def work(conn: sqlite3.Connection) -> list[WakeRequest]:
            if commission_id is not None:
                rows = conn.execute(
                    "SELECT * FROM wake_requests WHERE commission_id = ? AND status = 'pending' ORDER BY due_at, id",
                    (commission_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM wake_requests WHERE session_id = ? AND status = 'pending' ORDER BY due_at, id",
                    (session_id,),
                ).fetchall()
            return [item for item in (_wake(row) for row in rows) if item]

        return await self.run(work)

    async def messages_of(self, wake_ids: Iterable[int]) -> dict[int, Message]:
        """Return the messages that wake requests are to hand over, by the id of the request."""
        ids = [int(item) for item in wake_ids]
        if not ids:
            return {}

        def work(conn: sqlite3.Connection) -> dict[int, Message]:
            rows = conn.execute(
                "SELECT wake_requests.id AS wake_id, messages.* FROM wake_requests "
                "JOIN messages ON messages.id = wake_requests.message_id "
                f"WHERE wake_requests.id IN ({', '.join('?' for _ in ids)})",
                ids,
            ).fetchall()
            found: dict[int, Message] = {}
            for row in rows:
                message = _message(row)
                if message is not None:
                    found[int(row["wake_id"])] = message
            return found

        return await self.run(work)

    def _fire(self, conn: sqlite3.Connection, ids: list[int], into: str) -> list[int]:
        """Put the pending ones of some wake requests on record as handed to a commission; returns which."""
        if not ids:
            return []
        now = self._clock()
        # Counted apart from when it was (``fired_at``, which the counts of
        # a day go by): what was handed over before a given moment is told
        # from what was handed over since by this (``fired_mark``),
        # whatever the clock of the computer does in between.
        order = self._fired_high = self._fired_high + 1
        marks = ", ".join("?" for _ in ids)
        rows = conn.execute(
            f"SELECT * FROM wake_requests WHERE id IN ({marks}) AND status = 'pending' ORDER BY id", ids
        ).fetchall()
        fired: list[int] = []
        for row in rows:
            if row["reason"] == "message" and row["message_id"] is not None:
                note = conn.execute(
                    "SELECT status, status_reason FROM messages WHERE id = ?", (row["message_id"],)
                ).fetchone()
                if note is None or note["status"] == "void":
                    # What it was to hand over was dropped (by a stop of
                    # everything, say): it goes with it, and hands nothing over.
                    conn.execute(
                        "UPDATE wake_requests SET status = 'void', status_reason = ? WHERE id = ?",
                        (note["status_reason"] if note is not None else "its note is gone", row["id"]),
                    )
                    continue
            conn.execute(
                "UPDATE wake_requests SET status = 'fired', fired_at = ?, fired_order = ?, fired_into = ? WHERE id = ?",
                (now, order, into, row["id"]),
            )
            fired.append(int(row["id"]))
            if row["message_id"] is None:
                continue
            if row["reason"] == "message":
                conn.execute(
                    "UPDATE messages SET status = 'delivered', delivered_at = ?, delivered_to = ? "
                    "WHERE id = ? AND status = 'queued'",
                    (now, into, row["message_id"]),
                )
        if fired:
            self._event(conn, into, "woken", {"wake_ids": fired})
        return fired

    async def wakes_fire(self, wake_ids: Iterable[int], *, into: str) -> list[int]:
        """Put on record that wake requests were carried out: what they bring was handed to a commission.

        Only those still pending (returned): one that was dropped
        meanwhile, by a stop, stays dropped. A message one of them was to
        hand over is ``delivered``, to that commission. One that tells a
        sender it waited in vain marks the note as answered for, so the
        turn it began, ending late, tells nothing more.
        """
        ids = [int(item) for item in wake_ids]
        if not ids:
            return []
        return await self.run(lambda conn: self._fire(conn, ids, into))

    async def wakes_complete_dialogue(self, wake_ids: Iterable[int], *, session_id: str) -> list[int]:
        """Atomically mark pending note wakes as fired and taken for a direct dialogue delivery.

        Unlike ``wakes_fire`` + ``wakes_taken``, dialogue note delivery does not create a
        commission (so no commission ``events`` row is emitted), yet it still transitions
        ``wake_requests`` out of ``pending`` (with ``taken_at`` set) and marks queued
        ``messages`` as ``delivered`` so ``wakes_due`` never re-delivers the same note.
        """
        ids = [int(item) for item in wake_ids]
        sid = str(session_id or "").strip()
        if not ids or not sid:
            return []

        def work(conn: sqlite3.Connection) -> list[int]:
            now = self._clock()
            order = self._fired_high = self._fired_high + 1
            marks = ", ".join("?" for _ in ids)
            rows = conn.execute(
                f"SELECT * FROM wake_requests WHERE id IN ({marks}) AND status = 'pending' ORDER BY id",
                ids,
            ).fetchall()
            completed: list[int] = []
            for row in rows:
                if row["reason"] == "message" and row["message_id"] is not None:
                    note = conn.execute(
                        "SELECT status, status_reason FROM messages WHERE id = ?",
                        (row["message_id"],),
                    ).fetchone()
                    if note is None or note["status"] == "void":
                        conn.execute(
                            "UPDATE wake_requests SET status = 'void', status_reason = ? WHERE id = ?",
                            (note["status_reason"] if note is not None else "its note is gone", row["id"]),
                        )
                        continue
                conn.execute(
                    "UPDATE wake_requests "
                    "SET status = 'fired', fired_at = ?, fired_order = ?, fired_into = ?, taken_at = ? "
                    "WHERE id = ?",
                    (now, order, sid, now, row["id"]),
                )
                completed.append(int(row["id"]))
                if row["message_id"] is not None and row["reason"] == "message":
                    conn.execute(
                        "UPDATE messages SET status = 'delivered', delivered_at = ?, delivered_to = ? "
                        "WHERE id = ? AND status = 'queued'",
                        (now, sid, row["message_id"]),
                    )
            return completed

        return await self.run(work)

    async def create_for_wakes(
        self, wake_ids: Iterable[int], *, wanted: Callable[[], bool] | None = None, **values: Any
    ) -> Commission | None:
        """File a commission for wake requests and put them on record as handed to it; None when nothing is filed.

        Together, or not at all: with the commission filed and its notes
        left pending (the second write failing), another would be filed
        for the same notes while the first waited for nobody. And where
        the requests were dropped meanwhile (everything was stopped),
        nothing is filed. Nor where ``wanted``, asked as the commission
        would be written, says it is wanted no longer (everything is being
        stopped, or the host is shutting down): the requests stay as they
        are.
        """
        unknown = set(values) - set(_COMMISSION_COLUMNS)
        if unknown:
            raise ValueError(f"unknown commission fields: {sorted(unknown)}")
        ids = [int(item) for item in wake_ids]

        def work(conn: sqlite3.Connection) -> Commission | None:
            if not ids or (wanted is not None and not wanted()):
                return None
            marks = ", ".join("?" for _ in ids)
            pending = conn.execute(
                f"SELECT 1 FROM wake_requests WHERE id IN ({marks}) AND status = 'pending' LIMIT 1", ids
            ).fetchone()
            if pending is None:
                return None
            commission = self._insert(conn, values)
            self._fire(conn, ids, commission.id)
            return commission

        commission = await self.run(work)
        if commission is not None:
            self._notify(commission, None)
        return commission

    def _unfire(self, conn: sqlite3.Connection, ids: list[int], stopped_upto: int | None, reason: str) -> None:
        """Make the wake requests among ``ids`` pending again that are on record as handed over and not as taken."""
        if not ids:
            return
        marks = ", ".join("?" for _ in ids)
        on_its_way = f"id IN ({marks}) AND status = 'fired' AND taken_at IS NULL"
        if stopped_upto is not None:
            upto = self._upto(stopped_upto)
            stopped = f"{on_its_way} AND commission_id IS NULL AND id <= ?"
            conn.execute(
                "UPDATE messages SET status = 'void', status_reason = ?, delivered_at = NULL, delivered_to = NULL "
                "WHERE status = 'delivered' AND kind = 'note' AND id IN "
                f"(SELECT message_id FROM wake_requests WHERE {stopped} "
                "AND reason = 'message' AND message_id IS NOT NULL)",
                [reason, *ids, upto],
            )
            conn.execute(
                "UPDATE wake_requests SET status = 'void', status_reason = ?, "
                f"fired_at = NULL, fired_order = NULL, fired_into = NULL WHERE {stopped}",
                [reason, *ids, upto],
            )
        # What a commission asked for itself (a time it set, word of a note
        # it sent), where that commission is over meanwhile: dropped, as
        # what was still pending was when it ended. Made pending again, it
        # would be handed to the commission once more should the user take
        # it up again, as a wake of a round that is over.
        over = f"{on_its_way} AND commission_id IN (SELECT id FROM commissions WHERE status IN ({_ENDED_MARKS}))"
        conn.execute(
            "UPDATE messages SET status = 'void', status_reason = ?, delivered_at = NULL, delivered_to = NULL "
            "WHERE status = 'delivered' AND kind != 'note' AND id IN "
            f"(SELECT message_id FROM wake_requests WHERE {over} AND message_id IS NOT NULL)",
            [COMMISSION_OVER_REASON, *ids, *sorted(ENDED_STATUSES)],
        )
        conn.execute(
            "UPDATE wake_requests SET status = 'void', status_reason = ?, "
            f"fired_at = NULL, fired_order = NULL, fired_into = NULL WHERE {over}",
            [COMMISSION_OVER_REASON, *ids, *sorted(ENDED_STATUSES)],
        )
        conn.execute(
            "UPDATE messages SET status = 'queued', delivered_at = NULL, delivered_to = NULL "
            "WHERE status = 'delivered' AND id IN "
            f"(SELECT message_id FROM wake_requests WHERE {on_its_way} "
            "AND reason = 'message' AND message_id IS NOT NULL)",
            ids,
        )
        conn.execute(
            "UPDATE wake_requests SET status = 'pending', fired_at = NULL, fired_order = NULL, fired_into = NULL "
            f"WHERE {on_its_way}",
            ids,
        )

    async def wakes_unfire(self, wake_ids: Iterable[int], *, stopped_upto: int | None = None, reason: str = "") -> None:
        """Make wake requests pending again that were put on record as handed over and were not taken.

        Their text went into a session that closed before taking it, or
        the session could not take it after all. The message one of them
        was to hand over is queued again. They are handed over anew, to
        whatever their session is at by then; one whose commission is
        over meanwhile is dropped there. One that is on record as taken
        stays as it is: what a session has in its conversation is not
        handed over twice.

        A stop of everything drops the notes that wait. With
        ``stopped_upto`` (what ``notes_mark`` said when everything was last
        stopped), a note written by then is not made pending behind the
        stop's back: it is dropped, with ``reason``, as the stop would
        have dropped it had it still been waiting.
        """
        ids = [int(item) for item in wake_ids]
        if not ids:
            return
        await self.run(lambda conn: self._unfire(conn, ids, stopped_upto, reason))

    async def wakes_taken(self, wake_ids: Iterable[int]) -> None:
        """Put on record that what wake requests brought is in the conversation of the session it was handed to."""
        ids = [int(item) for item in wake_ids]
        if not ids:
            return

        await self.run(lambda conn: self._taken(conn, ids, self._clock()))

    @staticmethod
    def _taken(conn: sqlite3.Connection, ids: list[int], now: float) -> None:
        marks = ", ".join("?" for _ in ids)
        # A sender that has the word that it waited in vain is answered: the
        # note is, from here on, one its sender was told of. Not before: until
        # it has that word, the turn the note began may still end and tell it
        # what came of it instead.
        conn.execute(
            "UPDATE messages SET notified_at = ? WHERE notified_at IS NULL AND id IN "
            f"(SELECT message_id FROM wake_requests WHERE id IN ({marks}) AND status = 'fired' "
            "AND taken_at IS NULL AND reason = 'notice_expiry' AND message_id IS NOT NULL)",
            [now, *ids],
        )
        conn.execute(
            f"UPDATE wake_requests SET taken_at = ? WHERE id IN ({marks}) AND status = 'fired' AND taken_at IS NULL",
            [now, *ids],
        )

    async def opening_wakes(self, commission_id: str) -> list[int]:
        """Return the wake requests a commission was filed for that are still its own: those its opening message brings."""

        def work(conn: sqlite3.Connection) -> list[int]:
            ids = self._opening_wakes(conn, commission_id)
            if not ids:
                return []
            rows = conn.execute(
                f"SELECT id FROM wake_requests WHERE id IN ({', '.join('?' for _ in ids)}) "
                "AND status = 'fired' AND fired_into = ? ORDER BY id",
                [*ids, commission_id],
            ).fetchall()
            return [int(row["id"]) for row in rows]

        return await self.run(work)

    async def opening_handed_on(self, commission_id: str) -> bool:
        """Whether a commission was filed for notes of which none is its own any more.

        They were put back and handed to another commission, or dropped:
        the commission, taken up again, is not told them a second time.
        """

        def work(conn: sqlite3.Connection) -> bool:
            ids = self._opening_wakes(conn, commission_id)
            if not ids:
                return False
            own = conn.execute(
                f"SELECT 1 FROM wake_requests WHERE id IN ({', '.join('?' for _ in ids)}) "
                "AND status = 'fired' AND fired_into = ? LIMIT 1",
                [*ids, commission_id],
            ).fetchone()
            return own is None

        return await self.run(work)

    def fired_mark(self) -> int:
        """Return a mark of all that is on record as handed over so far. Not blocking.

        What is handed over from here on is later than the mark, also
        where the clock was set back meanwhile (``_fire`` counts, and does
        not go by the time): asked as a commission ends, it tells what the
        commission was handed until then from what it is handed once it
        is taken up again.
        """
        return self._fired_high

    async def wakes_on_their_way(self, commission_id: str, by: int) -> list[int]:
        """Return the wake requests that are on record as handed to a commission and not as taken.

        Those handed over by ``by`` (a ``fired_mark``): what a commission
        was handed before it ended, and not what it is handed once it is
        taken up again.
        """

        def work(conn: sqlite3.Connection) -> list[int]:
            rows = conn.execute(
                "SELECT id FROM wake_requests WHERE fired_into = ? AND status = 'fired' AND taken_at IS NULL "
                "AND COALESCE(fired_order, 0) <= ? ORDER BY id",
                (commission_id, int(by)),
            ).fetchall()
            return [int(row["id"]) for row in rows]

        return await self.run(work)

    @staticmethod
    def _opening_wakes(conn: sqlite3.Connection, commission_id: str) -> list[int]:
        # What was handed to a commission as it was filed is what its first
        # ``woken`` event names.
        first = conn.execute(
            "SELECT payload FROM events WHERE commission_id = ? AND type = 'woken' ORDER BY seq LIMIT 1",
            (commission_id,),
        ).fetchone()
        named = _load(first["payload"]).get("wake_ids") if first is not None else None
        return [int(item) for item in named or [] if isinstance(item, int) and not isinstance(item, bool)]

    async def wakes_void(self, wake_ids: Iterable[int], reason: str) -> None:
        """Drop pending wake requests, and the messages they were to hand over, with the reason."""
        ids = [int(item) for item in wake_ids]
        if not ids:
            return

        def work(conn: sqlite3.Connection) -> None:
            marks = ", ".join("?" for _ in ids)
            conn.execute(
                "UPDATE messages SET status = 'void', status_reason = ? WHERE status = 'queued' AND id IN "
                f"(SELECT message_id FROM wake_requests WHERE id IN ({marks}) AND status = 'pending' "
                "AND reason = 'message' AND message_id IS NOT NULL)",
                [reason, *ids],
            )
            conn.execute(
                f"UPDATE wake_requests SET status = 'void', status_reason = ? WHERE id IN ({marks}) "
                "AND status = 'pending'",
                [reason, *ids],
            )

        await self.run(work)

    async def wakes_drop(self, wake_ids: Iterable[int], reason: str) -> None:
        """Drop wake requests that wait or are on their way, and the messages they were to hand over, with the reason.

        Like ``wakes_void``, and also for one that is on record as handed
        over and not as taken: what it was to bring cannot be said (it is
        gone from the record), so it is neither left as handed over nor
        handed over again.
        """
        ids = [int(item) for item in wake_ids]
        if not ids:
            return

        def work(conn: sqlite3.Connection) -> None:
            marks = ", ".join("?" for _ in ids)
            open_ones = f"id IN ({marks}) AND (status = 'pending' OR (status = 'fired' AND taken_at IS NULL))"
            conn.execute(
                "UPDATE messages SET status = 'void', status_reason = ?, delivered_at = NULL, delivered_to = NULL "
                "WHERE status IN ('queued', 'delivered') AND id IN "
                f"(SELECT message_id FROM wake_requests WHERE {open_ones} "
                "AND reason = 'message' AND message_id IS NOT NULL)",
                [reason, *ids],
            )
            conn.execute(
                f"UPDATE wake_requests SET status = 'void', status_reason = ? WHERE {open_ones}", [reason, *ids]
            )

        await self.run(work)

    def _void_all(self, conn: sqlite3.Connection, reason: str, upto: int | None) -> int:
        """Drop the notes that wait, and those that are on their way; returns how many requests went with them."""
        # Which notes, where only those up to one are dropped, is told by
        # what hands them over: a note and that are written together, and
        # that is what is numbered in the order of writing (``notes_mark``).
        until = " AND id <= ?" if upto is not None else ""
        extra = [self._upto(upto)] if upto is not None else []
        theirs = "commission_id IS NULL AND reason = 'message' AND message_id IS NOT NULL"
        among = f" AND id IN (SELECT message_id FROM wake_requests WHERE {theirs}{until})" if upto is not None else ""
        conn.execute(
            f"UPDATE messages SET status = 'void', status_reason = ? WHERE status = 'queued' AND kind = 'note'{among}",
            [reason, *extra],
        )
        # On record as handed to a commission and not as taken by its
        # session: put back later, it would be pending behind the stop's
        # back, and a process that ends before that would leave it to be
        # handed over by the next. Dropped here, where the stop is written.
        on_its_way = "status = 'fired' AND taken_at IS NULL AND commission_id IS NULL AND reason = 'message'"
        conn.execute(
            "UPDATE messages SET status = 'void', status_reason = ?, delivered_at = NULL, delivered_to = NULL "
            "WHERE status = 'delivered' AND kind = 'note' AND id IN "
            f"(SELECT message_id FROM wake_requests WHERE {on_its_way} AND message_id IS NOT NULL{until})",
            [reason, *extra],
        )
        cursor = conn.execute(
            "UPDATE wake_requests SET status = 'void', status_reason = ? "
            f"WHERE commission_id IS NULL AND (status = 'pending' OR ({on_its_way})){until}",
            [reason, *extra],
        )
        return int(cursor.rowcount or 0)

    async def wakes_void_all(self, reason: str, *, upto: int | None = None) -> int:
        """Drop every note that waits to be handed over, and what would hand it over; returns how many.

        For a stop of everything. What is dropped here is what no
        commission asked for: the notes sessions wrote to one another,
        which would have a commission filed, or one taken up, after the
        stop. Those that wait, and those that are on record as handed to
        a commission whose session has not taken them: the stop ends that
        commission, and the note would be put back afterwards. What a
        commission asked for itself (a time it set, word of a note it
        sent) is dropped with that commission, in the transaction that
        ends it (``_transition``): the stop ends every commission under
        way, a resting one included, and one it could not end keeps what
        would wake it.

        With ``upto`` (what ``notes_mark`` said when the stop came), only
        the notes written by then: a stop is not to take what is written
        after it, also where its dropping is made up for later (the
        ledger could not be written when it came).
        """
        return await self.run(lambda conn: self._void_all(conn, reason, upto))

    async def waiting_view(self, commission_id: str) -> tuple[Commission | None, list[WakeRequest], int]:
        """Return a commission, what it asked to be woken for, and how many notes wait for its session, read together.

        For telling of it in one line: whether it rests and what would
        wake it are read in one look, so that the line does not say of a
        commission that was just woken that it rests until the next of
        its times.
        """

        def work(conn: sqlite3.Connection) -> tuple[Commission | None, list[WakeRequest], int]:
            commission = _commission(
                conn.execute("SELECT * FROM commissions WHERE id = ?", (commission_id,)).fetchone()
            )
            if commission is None:
                return None, [], 0
            own = conn.execute(
                "SELECT * FROM wake_requests WHERE commission_id = ? AND status = 'pending' ORDER BY due_at, id",
                (commission_id,),
            ).fetchall()
            notes = 0
            if commission.session_id:
                notes = int(
                    conn.execute(
                        "SELECT COUNT(*) AS n FROM wake_requests WHERE session_id = ? AND status = 'pending' "
                        "AND commission_id IS NULL AND reason = 'message'",
                        (commission.session_id,),
                    ).fetchone()["n"]
                )
            return commission, [item for item in (_wake(row) for row in own) if item], notes

        return await self.run(work)

    async def forks_of(self, session_id: str) -> list[Session]:
        """Return the sessions that were made from a session by copying what was said in it, the oldest first."""

        def work(conn: sqlite3.Connection) -> list[Session]:
            rows = conn.execute(
                "SELECT * FROM sessions WHERE forked_from = ? ORDER BY created_at, rowid", (session_id,)
            ).fetchall()
            return [item for item in (_session(row) for row in rows) if item]

        return await self.run(work)

    async def begin_compacting(self, session_id: str) -> bool:
        """Write a closed session as being summed up by the host; False for one that is not closed.

        Looked at and written together: a session a commission has got to
        work in since, or one that holds nothing any more, stays as it is.
        """

        def work(conn: sqlite3.Connection) -> bool:
            cursor = conn.execute(
                "UPDATE sessions SET status = 'compacting' WHERE id = ? AND status = 'closed'", (session_id,)
            )
            if cursor.rowcount > 0:
                self._session_changed(conn, session_id, "status")
            return cursor.rowcount > 0

        return await self.run(work)

    async def end_compacting(self, session_id: str, *, compacted: bool) -> None:
        """Write a session the host had summed up as closed again, and when it was summed up if it was.

        Only one that still stands as being summed up: a commission that
        got to work in it meanwhile has written where it stands, and that
        is not written over.

        A summary made leaves how long the conversation is unknown until
        the next request says (``context_tokens`` goes back to 0): what
        stood there was the length it was summed up from, and a commission
        that ends in the session without a model request (it failed before
        its first) would have it summed up a second time.
        """

        def work(conn: sqlite3.Connection) -> None:
            ended = conn.execute(
                "UPDATE sessions SET status = 'closed' WHERE id = ? AND status = 'compacting'", (session_id,)
            ).rowcount
            if compacted:
                conn.execute(
                    "UPDATE sessions SET compacted_at = ?, context_tokens = 0 WHERE id = ?", (self._clock(), session_id)
                )
                # Between two commissions: an entry of the session's journal of its own.
                self._event(conn, f"{_ledger_facade.SESSION_ROWS_PREFIX}{session_id}", "compacted", {})
            if ended or compacted:
                self._session_changed(conn, session_id, "status")

        await self.run(work)

    # -- events -----------------------------------------------------------

    def _event(self, conn: sqlite3.Connection, commission_id: str, kind: str, payload: dict[str, Any]) -> int:
        row = conn.execute(
            "SELECT COALESCE(MAX(seq), 0) + 1 AS next FROM events WHERE commission_id = ?", (commission_id,)
        ).fetchone()
        seq = int(row["next"])
        conn.execute(
            "INSERT INTO events (commission_id, seq, ts, type, payload) VALUES (?, ?, ?, ?, ?)",
            (commission_id, seq, self._clock(), kind, _dump(payload)),
        )
        self._wrote_events = True
        return seq

    def _session_changed(self, conn: sqlite3.Connection, session_id: str, *what: str) -> None:
        """Put on record that a session changed as a page shows it (``what``), as a row of the session itself.

        Its ``rowid`` is how new the session is from here on: whatever a page
        shows of a session changes with a row of ``events`` (that it was made,
        renamed, given another preset, dismissed, read, removed). Under
        ``SESSION_ROWS_PREFIX``, so that nothing that reads by commission comes
        upon it; the journal makes no entry of it.
        """
        if session_id:
            self._event(conn, f"{_ledger_facade.SESSION_ROWS_PREFIX}{session_id}", "session_changed", {"what": list(what)})

    async def append_event(self, commission_id: str, kind: str, payload: dict[str, Any] | None = None) -> int:
        """Append one event to a commission and return its sequence number."""
        return await self.run(lambda conn: self._event(conn, commission_id, kind, payload or {}))

    async def append_events(self, commission_id: str, items: list[tuple[str, dict[str, Any]]]) -> list[int]:
        """Append several events in one transaction and return their sequence numbers."""
        if not items:
            return []
        return await self.run(lambda conn: [self._event(conn, commission_id, kind, payload) for kind, payload in items])

    async def ended_lately(self, lanlan_name: str, *, since: float, limit: int) -> list[Commission]:
        """Return her commissions a task agent worked on in a session that ended since ``since``, the last to end first.

        Done, failed or stopped; her own (not one a task agent started for
        itself). Chosen and ordered here, before the limit: taken from the
        newest by when they were filed, one that was long at work and has
        just ended would be left out behind those filed after it.
        """
        statuses = sorted(ENDED_STATUSES - {"blocked"})

        def work(conn: sqlite3.Connection) -> list[Commission]:
            rows = conn.execute(
                "SELECT * FROM commissions WHERE lanlan_name = ? AND route = 'task_agent' "
                "AND parent_id IS NULL AND session_id IS NOT NULL "
                f"AND status IN ({', '.join('?' for _ in statuses)}) AND updated_at >= ? "
                "ORDER BY updated_at DESC, rowid DESC LIMIT ?",
                (lanlan_name, *statuses, since, int(limit)),
            ).fetchall()
            return [item for item in (_commission(row) for row in rows) if item]

        return await self.run(work)

    async def opened_last(self, session_id: str, *, yet: bool = False) -> str | None:
        """Return the commission whose opening message a session took last; None when it took none. ``yet``: of those it has yet, not begun anew since.

        A session is at one commission at a time, and which one is told by
        the opening message it took last. A commission that got stuck lets
        its session go on with the next; taken up again after that, it is
        no longer the one its session is at.

        Only what this session took counts: a commission that was begun in
        a copy of it and handed back (``TaskAgentManager``) took its
        opening message there, which this session never saw. An ``opened``
        event names the session it was taken in.
        """

        def work(conn: sqlite3.Connection) -> str | None:
            # Among the commissions of this session and of the session it was
            # copied from, if it is a copy: one that took its opening message
            # in a copy and was handed back is the other one's by now.
            row = conn.execute(
                "SELECT events.commission_id FROM events "
                "JOIN commissions ON commissions.id = events.commission_id "
                "WHERE (commissions.session_id IN (?, (SELECT forked_from FROM sessions WHERE id = ?)) "
                # One a leader took and handed over is its member's by now.
                "OR commissions.handed_by = ?) "
                f"AND events.type = 'opened' AND {_OPENED_IN} = ? {f'AND {_OPENED_YET} ' if yet else ''}"
                "ORDER BY events.rowid DESC LIMIT 1",
                (session_id, session_id, session_id, session_id),
            ).fetchone()
            return str(row["commission_id"]) if row is not None else None

        return await self.run(work)

    async def opened_in(self, commission_id: str, session_id: str, *, yet: bool = False) -> float | None:
        """Return when a session first took the opening message of a commission; None when it never did. ``yet``: and has it yet, not begun anew since.

        Like ``first_event_at(commission_id, "opened")``, for one session:
        a commission begun in a copy of a session and handed back to the
        session itself is opened anew there.
        """

        def work(conn: sqlite3.Connection) -> float | None:
            row = conn.execute(
                "SELECT events.ts FROM events JOIN commissions ON commissions.id = events.commission_id "
                f"WHERE events.commission_id = ? AND events.type = 'opened' AND {_OPENED_IN} = ? {f'AND {_OPENED_YET} ' if yet else ''}"
                "ORDER BY events.seq LIMIT 1",
                (commission_id, session_id),
            ).fetchone()
            return row["ts"] if row is not None else None

        return await self.run(work)

    async def partners_told(self, commission_id: str, session_id: str) -> tuple[str, ...]:
        """Return whom the opening message of a commission told a session it may ask in, by their runtimes."""

        def work(conn: sqlite3.Connection) -> tuple[str, ...]:
            row = conn.execute(
                "SELECT events.payload FROM events JOIN commissions ON commissions.id = events.commission_id "
                f"WHERE events.commission_id = ? AND events.type = 'opened' AND {_OPENED_IN} = ? "
                "ORDER BY events.seq DESC LIMIT 1",
                (commission_id, session_id),
            ).fetchone()
            told = _load(row["payload"]).get("partners") if row is not None else None
            return tuple(item for item in told if isinstance(item, str)) if isinstance(told, list) else ()

        return await self.run(work)

    async def partner_ruling(self, commission: Any, runtime: str) -> tuple[bool, str] | None:
        """Return what the user said last of asking a kind of agent in, where it covers a commission; None where nothing does.

        Whether it may be, and why not. ``partner_allowed`` covers the work
        of its whole project where it says so (``covers``), else the
        commission it was said for; ``partner_declined`` that one alone.
        """

        def work(conn: sqlite3.Connection) -> tuple[bool, str] | None:
            row = conn.execute(
                "SELECT e.type, e.payload FROM events e JOIN commissions c ON c.id = e.commission_id "
                "WHERE e.type IN ('partner_allowed', 'partner_declined') AND COALESCE(c.project, '') = ? "
                "AND json_extract(e.payload, '$.runtime') = ? "
                "AND (e.commission_id = ? OR json_extract(e.payload, '$.covers') = 'project') ORDER BY e.rowid DESC LIMIT 1",
                (commission.project or "", runtime, commission.id),
            ).fetchone()
            if row is None:
                return None
            return row["type"] == "partner_allowed", str(_load(row["payload"]).get("reason") or "")

        return await self.run(work)

    async def filed_order(self, commission_ids: list[str]) -> dict[str, int]:
        """Return, for each of these commissions on record, a number that says in which order they were filed.

        The order the ledger took them in (its row numbers): no two share
        one, also where they were filed within the same tick of the clock.
        """
        ids = list(dict.fromkeys(commission_ids))
        if not ids:
            return {}

        def work(conn: sqlite3.Connection) -> dict[str, int]:
            marks = ", ".join("?" for _ in ids)
            rows = conn.execute(f"SELECT id, rowid AS filed FROM commissions WHERE id IN ({marks})", ids).fetchall()
            return {str(row["id"]): int(row["filed"]) for row in rows}

        return await self.run(work)

    async def carried_on_in(self, session_id: str) -> bool:
        """Return whether a session is a copy the host made to carry a commission on in (``TaskAgentManager``).

        Told by the ``carried_on_in_copy`` event of the commission it was
        made for, which names the copy: that commission may be the session
        itself's by now (handed back), and a later one that follows it up
        in the copy has no such event of its own.
        """

        def work(conn: sqlite3.Connection) -> bool:
            row = conn.execute(
                f"SELECT 1 FROM sessions WHERE id = ? AND {_CARRIED_IN.format(copy='sessions.id', source='sessions.forked_from')}",
                (session_id,),
            ).fetchone()
            return row is not None

        return await self.run(work)

    async def forked_work(self, session_id: str, *, limit: int) -> list[Commission]:
        """Return the commissions copies of a session finished that the session was not told of yet, the most recent first.

        Those a commission of the session's project was carried on in
        (``TaskAgentManager``): no task agent's, which leaves out the
        copies that answered a question (filed under the commission that
        asked) as well. Done, stuck or failed, with what came of them. One the
        session was told of has a ``told_to_session`` event (written once
        the session took the message that told it).
        """

        def work(conn: sqlite3.Connection) -> list[Commission]:
            rows = conn.execute(
                "SELECT commissions.* FROM commissions JOIN sessions ON sessions.id = commissions.session_id "
                "WHERE sessions.forked_from = ? AND sessions.kind = 'fork' AND commissions.parent_id IS NULL "
                "AND commissions.status IN ('done', 'blocked', 'failed') "
                # In a copy made to carry a commission on in, not one made
                # by other means.
                f"AND {_CARRIED_IN.format(copy='sessions.id', source='sessions.forked_from')} "
                "AND NOT EXISTS (SELECT 1 FROM events WHERE events.commission_id = commissions.id "
                "AND events.type = 'told_to_session') "
                "ORDER BY commissions.updated_at DESC LIMIT ?",
                (session_id, limit),
            ).fetchall()
            return [item for item in (_commission(row) for row in rows) if item is not None]

        return await self.run(work)

    async def first_event_at(self, commission_id: str, kind: str) -> float | None:
        """Time when this commission first recorded an event of the requested kind."""
        def work(conn: sqlite3.Connection) -> float | None:
            row = conn.execute(
                "SELECT ts FROM events WHERE commission_id = ? AND type = ? ORDER BY seq LIMIT 1",
                (commission_id, kind),
            ).fetchone()
            return row["ts"] if row is not None else None

        return await self.run(work)

    def _run_of(self, conn: sqlite3.Connection, commission_id: str, *, first: bool = False) -> int | None:
        """``run_of``, within a transaction."""
        marks = ", ".join("?" for _ in ENDED_STATUSES)
        row = conn.execute(
            "SELECT MAX(rowid) FROM events WHERE commission_id = ? AND type = 'status' AND json_valid(payload) "
            f"AND json_extract(payload, '$.from') IN ({marks})",
            (commission_id, *sorted(ENDED_STATUSES)),
        ).fetchone()
        if not first and row is not None and row[0] is not None:
            return int(row[0])
        filed = conn.execute("SELECT MIN(rowid) FROM events WHERE commission_id = ?", (commission_id,)).fetchone()
        return int(filed[0]) if filed is not None and filed[0] is not None else None

    async def run_of(self, commission_id: str, *, first: bool = False) -> int | None:
        """Return the number of the run of a commission under way, or of its last: None for a commission not on record.

        ``first``: of the one it was filed for, whatever came since.

        A run begins where the commission came out of an end (``done``,
        ``failed``, ``cancelled``, ``blocked``) to be gone on with, which
        every change of status writes a row of (``_transition``): the
        ``rowid`` of that row; its first row for the run it was filed for.
        Resting and waking again is the same run. Of the same series as
        every other number the journal hands out.
        """
        return await self.run(lambda conn: self._run_of(conn, commission_id, first=first))

    async def stuck_on_runtime(self, commission_id: str) -> dict[str, Any] | None:
        """Return what a commission is stuck on where the runtime it was asked to run in could not take it, or None.

        ``{"wanted", "reason"}``, the runtime and why, of the last time it
        was to start: None once it was at work, failed of something else or
        was given to another runtime after that, and while it is under way.
        """
        return await self.run(lambda conn: self._stuck_on_runtime(conn, commission_id))

    async def give_to_runtime(self, commission_id: str, runtime: str) -> bool:
        """Have a commission that is ``stuck_on_runtime`` asked for in another runtime, with its session; returns whether it was.

        Looked at and written in one transaction: asked twice at the same
        time, it is given once.
        """

        def work(conn: sqlite3.Connection) -> bool:
            stuck = self._stuck_on_runtime(conn, commission_id)
            if stuck is None:
                return False
            conn.execute(
                # The account it was to work with is one of the runtime it leaves.
                "UPDATE sessions SET wanted_runtime = ?, account = '' "
                "WHERE id = (SELECT session_id FROM commissions WHERE id = ?)",
                (runtime, commission_id),
            )
            self._event(conn, commission_id, "runtime_changed", {"wanted": stuck["wanted"], "runtime": runtime})
            return True

        return await self.run(work)

    async def last_event_of(self, commission_id: str, kind: str) -> dict[str, Any] | None:
        """Return what the latest event of a kind of a commission says; None where it has none."""

        def work(conn: sqlite3.Connection) -> dict[str, Any] | None:
            row = conn.execute(
                "SELECT payload FROM events WHERE commission_id = ? AND type = ? ORDER BY seq DESC LIMIT 1", (commission_id, kind)
            ).fetchone()
            return _load(row["payload"]) if row is not None else None

        return await self.run(work)

    @staticmethod
    def _stuck_on_runtime(conn: sqlite3.Connection, commission_id: str) -> dict[str, Any] | None:
        """``stuck_on_runtime``, within a transaction."""
        row = conn.execute("SELECT status FROM commissions WHERE id = ?", (commission_id,)).fetchone()
        if row is None or row["status"] != "blocked":
            return None
        for event in conn.execute(
            "SELECT type, payload FROM events WHERE commission_id = ? "
            "AND type IN ('runtime_unavailable', 'runtime_changed', 'report', 'status') ORDER BY seq DESC",
            (commission_id,),
        ):
            payload = _load(event["payload"])
            if event["type"] == "runtime_unavailable":
                code = payload.get("code")
                return {
                    "wanted": str(payload.get("wanted") or ""),
                    "reason": str(payload.get("reason") or ""),
                    "code": code if isinstance(code, str) and code else None,
                    # Which account it is about, and when that has something left again.
                    **{name: payload[name] for name in ("account", "resets_at") if name in payload},
                }
            if event["type"] in ("runtime_changed", "report") or payload.get("to") in ("working", "failed"):
                # (It reported something since: it was at work again, and is stuck on what it says.)
                return None
        return None

    async def has_event(self, commission_id: str, kind: str) -> bool:
        """Return whether a commission has an event of a kind."""
        return await self.first_event_at(commission_id, kind) is not None

    async def last_event_in(
        self, session_id: str, kind: str, *, text_field: str | None = None,
        matching: dict[str, str] | None = None,
    ) -> dict[str, Any] | None:
        """Return the latest event of a kind in a session with the requested payload fields."""

        def work(conn: sqlite3.Connection) -> dict[str, Any] | None:
            query = (
                "SELECT events.payload FROM events JOIN commissions ON commissions.id = events.commission_id "
                "WHERE commissions.session_id = ? AND events.type = ?"
            )
            args = (session_id, kind)
            if text_field is not None:
                query += " AND json_type(events.payload, ?) = 'text'"
                args += (f"$.{text_field}",)
            for name, value in (matching or {}).items():
                query += " AND json_extract(events.payload, ?) = ?"
                args += (f"$.{name}", value)
            row = conn.execute(query + " ORDER BY events.rowid DESC LIMIT 1", args).fetchone()
            return _load(row["payload"]) if row is not None else None

        return await self.run(work)

    async def events(self, commission_id: str, *, after: int = 0, limit: int = 500) -> list[LedgerEvent]:
        """Return the events of a commission after the sequence number ``after``, the first first.

        Without the rows only the journal reads (``JOURNAL_ONLY_EVENT_TYPES``),
        and what only it reads of the others (``JOURNAL_ONLY_PAYLOAD_KEYS``):
        whoever reads them here is handed what it was before those were written.
        """
        hidden, own = _ledger_facade.JOURNAL_ONLY_EVENT_TYPES, _ledger_facade.JOURNAL_ONLY_PAYLOAD_KEYS
        marks = ", ".join("?" for _ in hidden)

        def work(conn: sqlite3.Connection) -> list[LedgerEvent]:
            rows = conn.execute(
                f"SELECT * FROM events WHERE commission_id = ? AND seq > ? AND type NOT IN ({marks}) ORDER BY seq LIMIT ?",
                (commission_id, after, *hidden, limit),
            ).fetchall()
            events = []
            for row in rows:
                payload = _load(row["payload"])
                if isinstance(payload, dict):
                    payload = {key: value for key, value in payload.items() if key not in own}
                events.append(LedgerEvent(row["commission_id"], row["seq"], row["ts"], row["type"], payload))
            return events

        return await self.run(work)

    @staticmethod
    def _events_have_external_success(rows: list[sqlite3.Row]) -> bool:
        pending_by_cid: dict[str, dict[str, tuple[str, str]]] = {}
        for row in rows:
            cid = str(row["commission_id"] or "")
            kind = str(row["type"] or "")
            payload = _load(row["payload"])
            if not isinstance(payload, dict):
                continue
            if kind == "tool_start":
                tool_name = str(payload.get("tool_name") or "")
                saved_target = payload.get("capability_target")
                if isinstance(saved_target, str) and saved_target.strip():
                    target_name = saved_target.strip()
                else:
                    target_name = _ledger_facade.extract_capability_target(payload.get("args"))
                if _ledger_facade.is_external_taint_tool(tool_name, target_name):
                    call_id = str(payload.get("tool_call_id") or "")
                    pending_by_cid.setdefault(cid, {})[call_id] = (tool_name, target_name)
            elif kind == "tool_end":
                pending = pending_by_cid.get(cid)
                if not pending:
                    continue
                call_id = str(payload.get("tool_call_id") or "")
                matched = pending.pop(call_id, None)
                if matched is None and not call_id:
                    tool_name = str(payload.get("tool_name") or "")
                    for key_id, pair in list(pending.items()):
                        if pair[0] == tool_name:
                            matched = pending.pop(key_id)
                            break
                if matched is not None and not payload.get("is_error"):
                    return True
        return False

    @classmethod
    def _session_is_tainted_conn(
        cls,
        conn: sqlite3.Connection,
        session_id: str,
        *,
        seen_sids: set[str] | None = None,
        max_event_ts: float | None = None,
        max_event_rowid: int | None = None,
    ) -> bool:
        """Return whether ``session_id`` (or its pre-fork origin) is tainted in its current transcript generation."""
        cached_unbounded = seen_sids if seen_sids is not None else set()
        walk_seen: set[str] = set()
        cur_sid: str | None = session_id
        ts_bound = max_event_ts
        rowid_bound = max_event_rowid
        for _ in range(16):
            if not cur_sid or cur_sid in walk_seen:
                break
            unbounded = rowid_bound is None and ts_bound is None
            if unbounded and cur_sid in cached_unbounded:
                break
            walk_seen.add(cur_sid)
            if unbounded:
                cached_unbounded.add(cur_sid)
            srow = conn.execute(
                "SELECT status, space_tainted, forked_from, forked_event_rowid, created_at FROM sessions WHERE id = ?",
                (cur_sid,),
            ).fetchone()
            if srow is None:
                break
            if unbounded and srow["status"] == "cleared":
                return False
            if unbounded and srow["space_tainted"]:
                return True
            clean_clauses = ["c.session_id = ?", "e.type = 'session_cleaned'"]
            clean_params: list[Any] = [cur_sid]
            if rowid_bound is not None:
                clean_clauses.append("e.rowid <= ?")
                clean_params.append(rowid_bound)
            if ts_bound is not None:
                clean_clauses.append("e.ts <= ?")
                clean_params.append(ts_bound)
            clean_rows = conn.execute(
                "SELECT e.rowid, e.payload FROM events e "
                "JOIN commissions c ON c.id = e.commission_id "
                f"WHERE {' AND '.join(clean_clauses)} "
                "ORDER BY e.rowid DESC",
                clean_params,
            ).fetchall()
            last_clean_rowid: int | None = None
            for clean_row in clean_rows:
                payload = _load(clean_row["payload"])
                target_sid = payload.get("session_id") if isinstance(payload, dict) else None
                if target_sid in (None, cur_sid):
                    last_clean_rowid = int(clean_row["rowid"])
                    break
            clauses = ["c.session_id = ?", "e.type IN ('tool_start', 'tool_end')"]
            params: list[Any] = [cur_sid]
            if last_clean_rowid is not None:
                clauses.append("e.rowid > ?")
                params.append(last_clean_rowid)
            if rowid_bound is not None:
                clauses.append("e.rowid <= ?")
                params.append(rowid_bound)
            if ts_bound is not None:
                clauses.append("e.ts <= ?")
                params.append(ts_bound)
            ev_rows = conn.execute(
                "SELECT e.commission_id, e.type, e.payload FROM events e "
                "JOIN commissions c ON c.id = e.commission_id "
                f"WHERE {' AND '.join(clauses)} "
                "ORDER BY e.commission_id, e.seq",
                params,
            ).fetchall()
            if cls._events_have_external_success(ev_rows):
                return True
            if last_clean_rowid is not None:
                # Session transcript was cleared after creation; pre-fork history is gone.
                break
            parent_sid = srow["forked_from"]
            if not parent_sid:
                break
            if srow["forked_event_rowid"] is not None:
                fork_rowid = int(srow["forked_event_rowid"])
                rowid_bound = fork_rowid if rowid_bound is None else min(rowid_bound, fork_rowid)
            else:
                created_at = srow["created_at"]
                if created_at is not None:
                    ts_bound = float(created_at) if ts_bound is None else min(ts_bound, float(created_at))
            cur_sid = str(parent_sid)
        return False

    async def commission_is_space_tainted(
        self,
        commission_id: str,
        *,
        include_descendants: bool = False,
        extra_commission_ids: Iterable[str] = (),
    ) -> bool:
        """Return whether a commission, its active session, its parent lineage, or (optionally) descendants ingested external untrusted content.

        Checks persisted ``sessions.space_tainted`` flags first and falls back to
        scanning persisted ``tool_start``/``tool_end`` events after the latest
        ``session_cleaned`` boundary for non-cleared sessions so a failed taint
        write before restart still fails closed without re-tainting cleared sessions.
        """

        def _check_commission_row(
            conn: sqlite3.Connection, cid: str, crow: sqlite3.Row, seen_sids: set[str]
        ) -> bool:
            if str(crow["origin_trust_tier"] or "T0") == "T2":
                return True
            # Always check this commission's own recorded tool calls unconditionally so a
            # delayed review of an old pre-clear commission cannot gain clean trust after
            # its session is later cleared and reused.
            own_ev = conn.execute(
                "SELECT commission_id, type, payload FROM events "
                "WHERE commission_id = ? AND type IN ('tool_start', 'tool_end') ORDER BY seq",
                (cid,),
            ).fetchall()
            if self._events_have_external_success(own_ev):
                return True
            # Check any fork copy sessions this commission worked in before handing back
            # to its source session so taint recorded on the fork is never missed after hand-back.
            copy_rows = conn.execute(
                "SELECT type, payload FROM events WHERE commission_id = ? "
                "AND type IN ('carried_on_in_copy', 'handed_back', 'back_from_copy')",
                (cid,),
            ).fetchall()
            cur_sid_str = str(crow["session_id"] or "")
            for copy_row in copy_rows:
                cp = _load(copy_row["payload"])
                if not isinstance(cp, dict):
                    continue
                copy_sid = cp.get("session_id") if copy_row["type"] == "carried_on_in_copy" else cp.get("copy")
                if copy_sid and str(copy_sid) != cur_sid_str:
                    if self._session_is_tainted_conn(conn, str(copy_sid), seen_sids=seen_sids):
                        return True
            sid = crow["session_id"]
            if not sid:
                return False
            sid_str = str(sid)
            cid_clean_rows = conn.execute(
                "SELECT rowid, payload FROM events "
                "WHERE commission_id = ? AND type = 'session_cleaned' ORDER BY rowid ASC",
                (cid,),
            ).fetchall()
            cid_cleans = [
                int(r["rowid"])
                for r in cid_clean_rows
                if not isinstance(p := _load(r["payload"]), dict) or p.get("session_id") in (None, sid_str)
            ]
            if not cid_cleans:
                # Current (post-latest-clear) generation of this session.
                return self._session_is_tainted_conn(conn, sid_str, seen_sids=seen_sids)
            # Pre-clear commission: partition this session's transcript history into
            # clear-bounded generations and inspect every generation this commission
            # was created in or actually executed in (including resumed intermediate
            # generations), checking both persisted generation taint flags and events.
            all_clean_rows = conn.execute(
                "SELECT e.commission_id, e.rowid, e.payload FROM events e "
                "JOIN commissions c ON c.id = e.commission_id "
                "WHERE c.session_id = ? AND e.type = 'session_cleaned' "
                "ORDER BY e.rowid ASC",
                (sid_str,),
            ).fetchall()
            cleans_by_cid: dict[str, list[tuple[int, bool]]] = {}
            for r in all_clean_rows:
                p = _load(r["payload"])
                if isinstance(p, dict) and p.get("session_id") not in (None, sid_str):
                    continue
                was_tainted = bool(isinstance(p, dict) and p.get("space_tainted"))
                cleans_by_cid.setdefault(str(r["commission_id"]), []).append((int(r["rowid"]), was_tainted))
            total_cleans = max((len(lst) for lst in cleans_by_cid.values()), default=0)
            if total_cleans == 0:
                return self._session_is_tainted_conn(conn, sid_str, seen_sids=seen_sids)
            batches: list[tuple[int, int, bool]] = []
            for clear_idx in range(1, total_cleans + 1):
                from_end = total_cleans - clear_idx + 1
                entries = [lst[-from_end] for lst in cleans_by_cid.values() if len(lst) >= from_end]
                if not entries:
                    continue
                batches.append(
                    (
                        min(r for r, _ in entries),
                        max(r for r, _ in entries),
                        any(t for _, t in entries),
                    )
                )
            num_batches = len(batches)
            k = len(cid_cleans)
            active_gens: set[int] = {max(0, num_batches - k)}
            exec_types = (*self._EXECUTION_EVENT_TYPES, "status")
            exec_placeholders = ", ".join("?" for _ in exec_types)
            ev_rows = conn.execute(
                f"SELECT rowid, type, payload FROM events WHERE commission_id = ? "
                f"AND type IN ({exec_placeholders})",
                (cid, *exec_types),
            ).fetchall()
            ev_rowids: list[int] = []
            for erow in ev_rows:
                ev_type = erow["type"]
                if ev_type == "status":
                    sp = _load(erow["payload"])
                    if not isinstance(sp, dict):
                        continue
                    dest = sp.get("to") or sp.get("status")
                    src = sp.get("from")
                    if dest in ("waiting_user", "blocked") and src == "queued":
                        # Nothing ran: it is asked about, or the runtime it was to run in did not take it.
                        continue
                    if dest not in ("working", "waiting_user", "done", "blocked") and not (
                        dest in ("failed", "stopped") and src == "working"
                    ):
                        continue
                elif ev_type == "told":
                    sp = _load(erow["payload"])
                    if isinstance(sp, dict) and sp.get("queued") is True:
                        continue
                ev_rowids.append(int(erow["rowid"]))
            for er in ev_rowids:
                placed = False
                for g_idx, (b_min, _b_max, _b_taint) in enumerate(batches):
                    if er < b_min:
                        active_gens.add(g_idx)
                        placed = True
                        break
                if not placed:
                    active_gens.add(num_batches)
            for g_idx in sorted(active_gens):
                if g_idx >= num_batches:
                    if self._session_is_tainted_conn(conn, sid_str, seen_sids=seen_sids):
                        return True
                    continue
                upper_rowid, _b_max, batch_tainted = batches[g_idx]
                if batch_tainted:
                    return True
                lower_rowid = batches[g_idx - 1][1] if g_idx > 0 else None
                clauses = ["c.session_id = ?", "e.type IN ('tool_start', 'tool_end')", "e.rowid < ?"]
                params: list[Any] = [sid_str, upper_rowid]
                if lower_rowid is not None:
                    clauses.append("e.rowid > ?")
                    params.append(lower_rowid)
                hist_ev = conn.execute(
                    "SELECT e.commission_id, e.type, e.payload FROM events e "
                    "JOIN commissions c ON c.id = e.commission_id "
                    f"WHERE {' AND '.join(clauses)} "
                    "ORDER BY e.commission_id, e.seq",
                    params,
                ).fetchall()
                if self._events_have_external_success(hist_ev):
                    return True
                if g_idx == 0:
                    # Generation 0 (before the session's first clear): check pre-fork lineage too.
                    srow = conn.execute(
                        "SELECT forked_from, forked_event_rowid, created_at FROM sessions WHERE id = ?",
                        (sid_str,),
                    ).fetchone()
                    if srow is not None and srow["forked_from"]:
                        fork_rowid = int(srow["forked_event_rowid"]) if srow["forked_event_rowid"] is not None else None
                        fork_ts = float(srow["created_at"]) if fork_rowid is None and srow["created_at"] is not None else None
                        if self._session_is_tainted_conn(
                            conn,
                            str(srow["forked_from"]),
                            seen_sids=set(),
                            max_event_ts=fork_ts,
                            max_event_rowid=fork_rowid,
                        ):
                            return True
            return False

        extra_ids = tuple(dict.fromkeys(str(item) for item in extra_commission_ids if item))

        def work(conn: sqlite3.Connection) -> bool:
            seen_cids: set[str] = set()
            seen_sids: set[str] = set()
            cur_cid: str | None = commission_id
            for _ in range(16):
                if not cur_cid or cur_cid in seen_cids:
                    break
                seen_cids.add(cur_cid)
                crow = conn.execute(
                    "SELECT session_id, parent_id, origin_trust_tier FROM commissions WHERE id = ?",
                    (cur_cid,),
                ).fetchone()
                if crow is None:
                    break
                if _check_commission_row(conn, cur_cid, crow, seen_sids):
                    return True
                cur_cid = crow["parent_id"]
            if include_descendants or extra_ids:
                queue: list[str] = [commission_id] if include_descendants else []
                desc_seen: set[str] = set(seen_cids)
                desc_seen.add(commission_id)
                for extra_cid in extra_ids:
                    if extra_cid in desc_seen:
                        continue
                    desc_seen.add(extra_cid)
                    erow = conn.execute(
                        "SELECT id, session_id, parent_id, origin_trust_tier FROM commissions WHERE id = ?",
                        (extra_cid,),
                    ).fetchone()
                    if erow is not None and _check_commission_row(conn, extra_cid, erow, seen_sids):
                        return True
                    if include_descendants:
                        queue.append(extra_cid)
                visited_desc = 0
                truncated_desc = False
                while include_descendants and queue and visited_desc < 256:
                    parent = queue.pop(0)
                    remaining = 256 - visited_desc
                    child_rows = conn.execute(
                        "SELECT id, session_id, parent_id, origin_trust_tier FROM commissions "
                        "WHERE parent_id = ? ORDER BY created_at, rowid LIMIT ?",
                        (parent, remaining + 1),
                    ).fetchall()
                    if len(child_rows) > remaining:
                        truncated_desc = True
                        child_rows = child_rows[:remaining]
                    for child in child_rows:
                        if visited_desc >= 256:
                            truncated_desc = True
                            break
                        cid = str(child["id"])
                        if cid in desc_seen:
                            continue
                        desc_seen.add(cid)
                        visited_desc += 1
                        if _check_commission_row(conn, cid, child, seen_sids):
                            return True
                        queue.append(cid)
                if include_descendants and truncated_desc:
                    # Fail closed whenever a descendant fetch was truncated by the
                    # 256-node budget, even if pre-checked extra_commission_ids
                    # kept visited_desc below 256.
                    return True
                if include_descendants and visited_desc >= 256:
                    for pending_parent in queue:
                        for extra in conn.execute(
                            "SELECT id FROM commissions WHERE parent_id = ?",
                            (pending_parent,),
                        ):
                            if str(extra["id"]) not in desc_seen:
                                return True
            return False

        return await self.run(work)

    # -- what happened between sessions, for a screen ------------------------

    async def timeline(
        self,
        *,
        project: str | None = None,
        lanlan_name: str | None = None,
        after: str | None = None,
        limit: int,
    ) -> dict[str, Any]:
        """Return a page of what happened, in order; ``timeline.read_timeline``. Reads only.

        Texts are as recorded: shortening them here would hold the ledger's
        one thread, and every write waiting on it, for each of them. Like
        any first use, the first call opens the ledger, which puts right what
        an earlier host process left (``_reconcile``); a cursor that is not
        one is refused before that.
        """
        _ledger_facade.parse_cursor(after)
        return await self.run(
            lambda conn: _ledger_facade.read_timeline(conn, project=project, lanlan_name=lanlan_name, after=after, limit=limit)
        )

    async def timeline_before(self, after: str, *, limit: int, count_most: int) -> dict[str, Any]:
        """Return how many entries of the timeline come before a cursor and how the sessions stood there; ``timeline.read_before``."""
        _ledger_facade.parse_cursor(after)
        return await self.run(lambda conn: _ledger_facade.read_before(conn, after=after, limit=limit, count_most=count_most))

    async def waits(
        self,
        *,
        project: str | None = None,
        lanlan_name: str | None = None,
        limit: int,
    ) -> dict[str, Any]:
        """Return who waits for whom now; ``timeline.read_waits``. Reads only; texts as recorded."""
        return await self.run(lambda conn: _ledger_facade.read_waits(conn, project=project, lanlan_name=lanlan_name, limit=limit))

    # -- outbox -----------------------------------------------------------

    def _outbox_insert(
        self, conn: sqlite3.Connection, commission_id: str | None, kind: str, payload: dict[str, Any], held: float = 0.0
    ) -> int:
        now = self._clock()
        cursor = conn.execute(
            "INSERT INTO outbox (commission_id, kind, payload, created_at, next_attempt_at) VALUES (?, ?, ?, ?, ?)",
            (commission_id, kind, _dump(payload), now, now + held),
        )
        return int(cursor.lastrowid or 0)

    async def outbox_add(
        self, commission_id: str | None, kind: str, payload: dict[str, Any], *, held: float = 0.0, again: bool = False
    ) -> int:
        """Store a report for the main server; it is sent afterwards, no sooner than in ``held`` seconds.

        ``again``: of a question that may be stored already, sent or not. The
        one with its id stands then, and is returned.
        """

        def work(conn: sqlite3.Connection) -> int:
            stored = conn.execute(
                "SELECT id FROM outbox WHERE commission_id = ? AND kind = ? AND json_extract(payload, '$.question.id') = ?",
                (commission_id, kind, payload["question"]["id"]),
            ).fetchone() if again else None
            return self._outbox_insert(conn, commission_id, kind, payload, held) if stored is None else int(stored["id"])

        return await self.run(work)

    async def outbox_let_go(self, session_ids: Iterable[str]) -> int:
        """Make the questions these sessions ask that are held (``outbox_add``) due now; returns how many.

        One that was tried and could not be delivered waits as it did.
        """
        wanted = list(session_ids)
        now = self._clock()
        return await self.run(
            lambda conn: conn.execute(
                "UPDATE outbox SET next_attempt_at = ? WHERE kind = 'question' AND sent_at IS NULL AND attempts = 0 "
                "AND next_attempt_at > ? AND commission_id IN "
                f"(SELECT id FROM commissions WHERE session_id IN ({', '.join('?' for _ in wanted)}))",
                (now, now, *wanted),
            ).rowcount
        )

    @staticmethod
    def _outbox_item(row: sqlite3.Row) -> OutboxItem:
        return OutboxItem(
            id=row["id"],
            commission_id=row["commission_id"],
            kind=row["kind"],
            payload=_load(row["payload"]),
            created_at=row["created_at"],
            attempts=row["attempts"],
            next_attempt_at=row["next_attempt_at"],
            sent_at=row["sent_at"],
            last_error=row["last_error"],
        )

    async def outbox_pending(self, *, due_by: float | None = None, limit: int = 50) -> list[OutboxItem]:
        """Return unsent reports, oldest first; with ``due_by`` only those due by then."""

        def work(conn: sqlite3.Connection) -> list[OutboxItem]:
            sql = "SELECT * FROM outbox WHERE sent_at IS NULL"
            params: list[Any] = []
            if due_by is not None:
                sql += " AND next_attempt_at <= ?"
                params.append(due_by)
            sql += " ORDER BY id LIMIT ?"
            params.append(limit)
            return [self._outbox_item(row) for row in conn.execute(sql, params).fetchall()]

        return await self.run(work)

    async def outbox_next_due(self) -> float | None:
        """Return the earliest ``next_attempt_at`` of all unsent reports, or None."""

        def work(conn: sqlite3.Connection) -> float | None:
            row = conn.execute("SELECT MIN(next_attempt_at) AS due FROM outbox WHERE sent_at IS NULL").fetchone()
            return None if row is None or row["due"] is None else float(row["due"])

        return await self.run(work)

    async def outbox_question_state(self, item_id: int) -> str:
        """Say whether an unsent question may still go out, read in one transaction.

        ``"current"``: it is stored and unsent and its commission waits.
        ``"gone"``: it was removed or sent already. ``"stale"``: it is still
        stored, but its commission no longer waits.
        """

        def work(conn: sqlite3.Connection) -> str:
            row = conn.execute(
                "SELECT c.status AS status FROM outbox o LEFT JOIN commissions c ON c.id = o.commission_id "
                "WHERE o.id = ? AND o.sent_at IS NULL",
                (item_id,),
            ).fetchone()
            if row is None:
                return "gone"
            return "current" if row["status"] == "waiting_user" else "stale"

        return await self.run(work)

    async def outbox_drop(self, item_id: int) -> None:
        """Remove an unsent report that is out of date."""
        await self.run(lambda conn: conn.execute("DELETE FROM outbox WHERE id = ? AND sent_at IS NULL", (item_id,)))

    async def outbox_mark_sent(self, item_id: int) -> None:
        await self.run(
            lambda conn: conn.execute(
                "UPDATE outbox SET sent_at = ?, attempts = attempts + 1, last_error = NULL WHERE id = ?",
                (self._clock(), item_id),
            )
            and None
        )

    async def outbox_mark_failed(self, item_id: int, error: str, next_attempt_at: float) -> None:
        await self.run(
            lambda conn: conn.execute(
                "UPDATE outbox SET attempts = attempts + 1, last_error = ?, next_attempt_at = ? WHERE id = ?",
                (error, next_attempt_at, item_id),
            )
            and None
        )

    # -- commission archives & tool-call reads --------------------------------

    @staticmethod
    def _read_latest_tool_calls_conn(
        conn: sqlite3.Connection, commission_id: str, events_each: int
    ) -> tuple[dict[str, Any], ...]:
        """Read the latest ``tool_start`` payloads for ``commission_id`` (newest first) with settlement flags."""
        # Counted back among the rows read before the journal had rows of its own: the same calls as then.
        hidden = _ledger_facade.JOURNAL_ONLY_EVENT_TYPES
        marks = ", ".join("?" for _ in hidden)
        raw_events = conn.execute(
            "SELECT type, payload FROM (SELECT seq, type, payload FROM events WHERE commission_id = ? "
            f"AND type NOT IN ({marks}) ORDER BY seq DESC LIMIT ?) WHERE type IN ('tool_start', 'tool_end') ORDER BY seq DESC",
            (commission_id, *hidden, max(1, int(events_each))),
        ).fetchall()
        end_errors: dict[str, bool] = {}
        started_calls: list[dict[str, Any]] = []
        for row in raw_events:
            payload = _load(row["payload"])
            if not isinstance(payload, dict):
                continue
            if row["type"] == "tool_end":
                call_id = str(payload.get("tool_call_id") or "")
                if call_id and call_id not in end_errors:
                    end_errors[call_id] = bool(payload.get("is_error"))
            elif row["type"] == "tool_start":
                call_id = str(payload.get("tool_call_id") or "")
                if call_id:
                    payload = dict(payload)
                    if call_id in end_errors:
                        payload["_settled"] = True
                        payload["_is_error"] = end_errors[call_id]
                    else:
                        payload["_settled"] = False
                started_calls.append(payload)
        return tuple(started_calls)

    async def latest_tool_calls(
        self, commission_id: str, *, limit: int | None = None
    ) -> tuple[dict[str, Any], ...]:
        """Return the latest ``tool_start`` events of one commission (newest first) for HUD ``doing``."""
        from config.nekopower_settings import BOARD_DOING_EVENTS

        events_each = BOARD_DOING_EVENTS if limit is None else max(1, int(limit))
        return await self.run(
            lambda conn: self._read_latest_tool_calls_conn(conn, commission_id, events_each)
        )

    @staticmethod
    def _read_latest_milestone_conn(conn: sqlite3.Connection, commission_id: str) -> str:
        """Read the summary of the latest ``progress`` report of ``commission_id``; empty for none."""
        found_at, summary = None, ""
        # Newest first, and no further back than the first that says something: the
        # reports of a commission are few, however many rounds it went through.
        for row in conn.execute(
            "SELECT seq, payload FROM events WHERE commission_id = ? AND type = 'report' ORDER BY seq DESC",
            (commission_id,),
        ):
            payload = _load(row["payload"])
            if payload.get("status") != "progress":
                continue
            summary = " ".join(str(payload.get("summary") or "").split())
            if summary:
                found_at = row["seq"]
                break
        if found_at is None:
            return ""
        # Taken up again since, after it was over, at once or by way of the queue: what
        # was reported before was of the work before. (Stuck and taken up again is the
        # same work going on.) Only the changes of status since it are looked at.
        for row in conn.execute(
            "SELECT payload FROM events WHERE commission_id = ? AND type = 'status' AND seq > ?",
            (commission_id, found_at),
        ):
            if _load(row["payload"]).get("from") in ("done", "failed", "cancelled"):
                return ""
        return summary

    async def latest_milestone(self, commission_id: str) -> str:
        """Return the latest milestone a commission's task agent reported while it went on working; empty for none.

        That is the summary of its latest ``report`` with status
        ``progress``, as the HUD and a query tell where the work is at;
        none where the commission was over and taken up again since.
        """
        return await self.run(lambda conn: self._read_latest_milestone_conn(conn, commission_id))

    def _save_archive_full_result_conn(
        self,
        conn: sqlite3.Connection,
        commission_id: str,
        *,
        full_result: str | None = None,
        truncated: bool | None = None,
        artifacts: list[dict[str, Any]] | None = None,
        preserve_existing_full_result: bool = False,
        prepend_to_existing_full_result: bool = False,
    ) -> CommissionArchive:
        from config.nekopower_settings import COMMISSION_ARCHIVE_FULL_RESULT_MAX_BYTES
        from nekopower.host.commission_archive import truncate_utf8_bytes

        now = self._clock()
        existing = conn.execute(
            "SELECT * FROM commission_archives WHERE commission_id = ?",
            (commission_id,),
        ).fetchone()
        existing_full = existing["full_result"] if existing is not None else None
        if full_result is not None and not (preserve_existing_full_result and existing_full):
            if prepend_to_existing_full_result and existing_full:
                full_result = f"{full_result}\n\n{existing_full}"
                truncated = truncated or bool(existing["full_result_truncated"])
            bounded_text, cut = truncate_utf8_bytes(full_result, COMMISSION_ARCHIVE_FULL_RESULT_MAX_BYTES)
            is_truncated = 1 if (cut or bool(truncated)) else 0
        elif existing is not None:
            bounded_text = existing["full_result"]
            is_truncated = int(existing["full_result_truncated"] or 0)
        else:
            bounded_text = None
            is_truncated = 0

        if artifacts is not None:
            artifacts_json = _dump([dict(item) for item in artifacts if isinstance(item, dict)])
        elif existing is not None:
            artifacts_json = existing["artifacts_json"]
        else:
            artifacts_json = None

        if existing is None:
            conn.execute(
                "INSERT INTO commission_archives "
                "(commission_id, full_result, full_result_truncated, plan_copy, plan_truncated, "
                "plan_approved_at, diff_relpath, artifacts_json, updated_at) "
                "VALUES (?, ?, ?, NULL, 0, NULL, NULL, ?, ?)",
                (commission_id, bounded_text, is_truncated, artifacts_json, now),
            )
        else:
            conn.execute(
                "UPDATE commission_archives SET full_result = ?, full_result_truncated = ?, "
                "artifacts_json = ?, updated_at = ? WHERE commission_id = ?",
                (bounded_text, is_truncated, artifacts_json, now, commission_id),
            )
        row = conn.execute(
            "SELECT * FROM commission_archives WHERE commission_id = ?", (commission_id,)
        ).fetchone()
        archive = _commission_archive(row)
        assert archive is not None
        return archive

    async def save_commission_full_result(
        self,
        commission_id: str,
        full_result: str,
        *,
        truncated: bool | None = None,
        artifacts: list[dict[str, Any]] | None = None,
    ) -> CommissionArchive:
        """Persist bounded ``full_result`` (up to 256 KB) in ``commission_archives``."""
        return await self.run(
            lambda conn: self._save_archive_full_result_conn(
                conn,
                commission_id,
                full_result=full_result,
                truncated=truncated,
                artifacts=artifacts,
            )
        )

    async def save_commission_plan_copy(
        self,
        commission_id: str,
        plan_copy: str,
        *,
        approved_at: float | None = None,
        approved: bool = False,
    ) -> CommissionArchive:
        """Persist a bounded ``plan_copy`` (up to 256 KB) in ``commission_archives``.

        Called both when ``exit_plan_mode`` submits a plan (``approved_at=None``)
        and when the user approves it (passing ``approved=True`` or an explicit
        ``approved_at`` timestamp) so the archived plan reflects any edits made
        before approval and cannot be overwritten by later plans in the session.
        """
        from config.nekopower_settings import COMMISSION_ARCHIVE_PLAN_COPY_MAX_BYTES
        from nekopower.host.commission_archive import truncate_utf8_bytes

        bounded_plan, cut = truncate_utf8_bytes(plan_copy, COMMISSION_ARCHIVE_PLAN_COPY_MAX_BYTES)
        is_truncated = 1 if cut else 0

        def work(conn: sqlite3.Connection) -> CommissionArchive:
            now = self._clock()
            resolved_approved_at = float(approved_at) if approved_at is not None else (now if approved else None)
            existing = conn.execute(
                "SELECT 1 FROM commission_archives WHERE commission_id = ?",
                (commission_id,),
            ).fetchone()
            if existing is None:
                conn.execute(
                    "INSERT INTO commission_archives "
                    "(commission_id, full_result, full_result_truncated, plan_copy, plan_truncated, "
                    "plan_approved_at, diff_relpath, artifacts_json, updated_at) "
                    "VALUES (?, NULL, 0, ?, ?, ?, NULL, NULL, ?)",
                    (commission_id, bounded_plan, is_truncated, resolved_approved_at, now),
                )
            else:
                conn.execute(
                    "UPDATE commission_archives SET plan_copy = ?, plan_truncated = ?, "
                    "plan_approved_at = ?, updated_at = ? WHERE commission_id = ?",
                    (bounded_plan, is_truncated, resolved_approved_at, now, commission_id),
                )
            row = conn.execute(
                "SELECT * FROM commission_archives WHERE commission_id = ?", (commission_id,)
            ).fetchone()
            archive = _commission_archive(row)
            assert archive is not None
            return archive

        return await self.run(work)

    async def save_commission_diff_relpath(self, commission_id: str, diff_relpath: str) -> CommissionArchive:
        """Record the relative path (under ``<session_dir>``) of a commission's landed diff snapshot."""
        clean_relpath = str(diff_relpath or "").strip()

        def work(conn: sqlite3.Connection) -> CommissionArchive:
            now = self._clock()
            existing = conn.execute(
                "SELECT 1 FROM commission_archives WHERE commission_id = ?",
                (commission_id,),
            ).fetchone()
            if existing is None:
                conn.execute(
                    "INSERT INTO commission_archives "
                    "(commission_id, full_result, full_result_truncated, plan_copy, plan_truncated, "
                    "plan_approved_at, diff_relpath, artifacts_json, updated_at) "
                    "VALUES (?, NULL, 0, NULL, 0, NULL, ?, NULL, ?)",
                    (commission_id, clean_relpath, now),
                )
            else:
                conn.execute(
                    "UPDATE commission_archives SET diff_relpath = ?, updated_at = ? WHERE commission_id = ?",
                    (clean_relpath, now, commission_id),
                )
            row = conn.execute(
                "SELECT * FROM commission_archives WHERE commission_id = ?", (commission_id,)
            ).fetchone()
            archive = _commission_archive(row)
            assert archive is not None
            return archive

        return await self.run(work)

    async def get_commission_archive(self, commission_id: str) -> CommissionArchive | None:
        """Return the ``CommissionArchive`` side-table row for ``commission_id``, or None."""
        return await self.run(
            lambda conn: _commission_archive(
                conn.execute(
                    "SELECT * FROM commission_archives WHERE commission_id = ?",
                    (commission_id,),
                ).fetchone()
            )
        )

    async def get_commission_outbox_artifacts(self, commission_id: str) -> list[dict[str, Any]]:
        """Read ``media_artifacts`` from the latest ``task_result`` outbox row for ``commission_id``."""

        def work(conn: sqlite3.Connection) -> list[dict[str, Any]]:
            rows = conn.execute(
                "SELECT payload FROM outbox WHERE commission_id = ? AND kind = 'task_result' ORDER BY id DESC LIMIT 4",
                (commission_id,),
            ).fetchall()
            for row in rows:
                payload = _load(row["payload"])
                if isinstance(payload, dict) and isinstance(payload.get("media_artifacts"), list):
                    items = [dict(item) for item in payload["media_artifacts"] if isinstance(item, dict)]
                    if items:
                        return items
            return []

        return await self.run(work)

    async def get_commission_archive_flags(self, commission_ids: Iterable[str]) -> dict[str, dict[str, bool]]:
        """Return ``{commission_id: {has_plan, has_diff, has_artifacts}}`` for the given ids."""
        wanted = sorted({str(cid) for cid in commission_ids if cid})
        if not wanted:
            return {}

        def work(conn: sqlite3.Connection) -> dict[str, dict[str, bool]]:
            flags: dict[str, dict[str, bool]] = {}
            for start in range(0, len(wanted), 400):
                part = wanted[start : start + 400]
                marks = ", ".join("?" for _ in part)
                rows = conn.execute(
                    f"SELECT commission_id, plan_copy, diff_relpath, artifacts_json "
                    f"FROM commission_archives WHERE commission_id IN ({marks})",
                    part,
                ).fetchall()
                for row in rows:
                    cid = str(row["commission_id"])
                    has_artifacts = False
                    raw_art = row["artifacts_json"]
                    if isinstance(raw_art, str) and raw_art not in ("", "[]", "null"):
                        try:
                            loaded = json.loads(raw_art)
                            has_artifacts = isinstance(loaded, list) and bool(loaded)
                        except ValueError:
                            has_artifacts = False
                    flags[cid] = {
                        "has_plan": bool(row["plan_copy"]),
                        "has_diff": bool(row["diff_relpath"]),
                        "has_artifacts": has_artifacts,
                    }
            return flags

        return await self.run(work)

    async def enqueue_owner_inbox(
        self,
        lanlan_name: str,
        body: str,
        *,
        source_kind: str = "channel_consolidation",
        source_channel: str = "",
        source_label: str = "",
        ttl_seconds: float | None = None,
        max_views: int | None = None,
        dedup_seconds: float = 3_600.0,
    ) -> dict[str, Any] | None:
        """Enqueue one bounded ``for_owner`` item into ``owner_inbox_messages`` with deduplication."""
        import hashlib
        from config import nekopower_settings as settings

        clean_name = str(lanlan_name or "").strip()
        clean_body = " ".join(str(body or "").split())[:600]
        if not clean_name or not clean_body:
            return None
        ttl = (
            float(ttl_seconds)
            if ttl_seconds is not None and float(ttl_seconds) > 0
            else float(settings.MESSENGER_OWNER_INBOX_TTL_SECONDS)
        )
        views_cap = max(
            1,
            int(max_views if max_views is not None else settings.MESSENGER_OWNER_INBOX_MAX_VIEWS),
        )
        dedup_hash = hashlib.sha256(f"{clean_name}|{clean_body}".encode("utf-8")).hexdigest()[:32]

        def work(conn: sqlite3.Connection) -> dict[str, Any]:
            now = float(self._clock())
            existing = conn.execute(
                "SELECT id, created_at FROM owner_inbox_messages "
                "WHERE lanlan_name = ? AND dedup_hash = ? AND acked_at IS NULL "
                "AND expires_at > ? AND created_at >= ? "
                "ORDER BY id DESC LIMIT 1",
                (clean_name, dedup_hash, now, now - max(0.0, float(dedup_seconds))),
            ).fetchone()
            if existing is not None:
                return {"id": int(existing["id"]), "duplicate": True}
            cur = conn.execute(
                "INSERT INTO owner_inbox_messages "
                "(lanlan_name, source_kind, source_channel, source_label, body, "
                "created_at, expires_at, view_count, max_views, dedup_hash) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?)",
                (
                    clean_name,
                    str(source_kind or "channel_consolidation")[:48],
                    str(source_channel or "")[:128],
                    str(source_label or "")[:64],
                    clean_body,
                    now,
                    now + ttl,
                    views_cap,
                    dedup_hash,
                ),
            )
            row_id = int(cur.lastrowid or 0)
            # Keep pending inbox bounded as a 20-item FIFO ring buffer per character so offline
            # accumulation never deadlocks consolidation; expire evicted items instead of setting
            # ``acked_at`` so ``acked_at`` strictly records confirmed delivery.
            conn.execute(
                "UPDATE owner_inbox_messages SET expires_at = ? "
                "WHERE lanlan_name = ? AND acked_at IS NULL AND expires_at > ? AND id NOT IN ("
                "  SELECT id FROM owner_inbox_messages "
                "  WHERE lanlan_name = ? AND acked_at IS NULL AND expires_at > ? "
                "  ORDER BY id DESC LIMIT 20"
                ")",
                (now, clean_name, now, clean_name, now),
            )
            return {"id": row_id, "duplicate": False}

        return await self.run(work)

    async def peek_owner_inbox(self, lanlan_name: str, *, limit: int = 5) -> list[dict[str, Any]]:
        """Peek pending ``for_owner`` notes without consuming delivery attempts.

        Uncommitted / ``[PASS]`` proactive turns never exhaust queued notes; items stay
        queued until ``ack_owner_inbox`` confirms a delivered turn or ``expires_at`` passes.
        """
        clean_name = str(lanlan_name or "").strip()
        if not clean_name:
            return []
        capped = max(1, min(int(limit), 10))

        def work(conn: sqlite3.Connection) -> list[dict[str, Any]]:
            now = float(self._clock())
            rows = conn.execute(
                "SELECT id, lanlan_name, source_kind, source_channel, source_label, body, "
                "created_at, expires_at, view_count, max_views "
                "FROM owner_inbox_messages "
                "WHERE lanlan_name = ? AND acked_at IS NULL AND expires_at > ? "
                "ORDER BY id ASC LIMIT ?",
                (clean_name, now, capped),
            ).fetchall()
            if not rows:
                return []
            return [
                {
                    "id": int(r["id"]),
                    "lanlan_name": str(r["lanlan_name"]),
                    "source_kind": str(r["source_kind"]),
                    "source_channel": str(r["source_channel"]),
                    "source_label": str(r["source_label"]),
                    "body": str(r["body"]),
                    "created_at": float(r["created_at"]),
                    "expires_at": float(r["expires_at"]),
                    "view_count": int(r["view_count"]),
                    "max_views": int(r["max_views"]),
                }
                for r in rows
            ]

        return await self.run(work)

    async def ack_owner_inbox(self, lanlan_name: str, item_ids: Iterable[int]) -> int:
        """Mark ``for_owner`` items delivered/acked ONLY after a non-[PASS] proactive turn delivered."""
        clean_name = str(lanlan_name or "").strip()
        clean_ids = sorted({int(i) for i in (item_ids or ()) if isinstance(i, int) and not isinstance(i, bool) and i > 0})
        if not clean_name or not clean_ids:
            return 0

        def work(conn: sqlite3.Connection) -> int:
            now = float(self._clock())
            marks = ", ".join("?" for _ in clean_ids)
            cur = conn.execute(
                f"UPDATE owner_inbox_messages SET delivered_at = ?, acked_at = ? "
                f"WHERE lanlan_name = ? AND acked_at IS NULL AND id IN ({marks})",
                (now, now, clean_name, *clean_ids),
            )
            return int(cur.rowcount or 0)

        return await self.run(work)

    async def side_answer_record_and_check(
        self,
        *,
        from_session: str,
        from_commission: str | None,
        question: str,
        max_per_hour: int,
    ) -> tuple[int | None, str, float]:
        """Enforce the GLOBAL hourly rate limit and audit a ``side_answer`` call inside ``messages``.

        The cap is counted across every requester (``from_session`` is audit-only) so it matches the
        ``side_answer_max_per_hour`` limit that is registered with ``scope="global"``.
        """
        import hashlib

        clean_from = str(from_session or "").strip()
        clean_q = str(question or "").strip()
        cap = max(1, int(max_per_hour))
        q_hash = hashlib.sha256(clean_q.encode("utf-8")).hexdigest()[:32]

        def work(conn: sqlite3.Connection) -> tuple[int | None, str, float]:
            now = float(self._clock())
            window_start = now - 3_600.0
            rows = conn.execute(
                "SELECT created_at FROM messages "
                "WHERE kind = 'side_answer' AND status != 'void' AND created_at > ? "
                "ORDER BY created_at ASC",
                (window_start,),
            ).fetchall()
            if len(rows) >= cap:
                # The slot that actually frees up is the (len - cap)-th oldest request: when the cap was
                # lowered below the current count, waiting for the oldest alone would still be refused.
                releasing = float(rows[len(rows) - cap]["created_at"])
                wait = max(1.0, (releasing + 3_600.0) - now)
                return None, "hourly_limit", wait
            cur = conn.execute(
                "INSERT INTO messages "
                "(from_session, from_commission, to_session, kind, body, body_hash, depth, "
                "notify_when_done, status, status_reason, created_at, delivered_at) "
                "VALUES (?, ?, 'main', 'side_answer', ?, ?, 1, 0, 'delivered', '', ?, ?)",
                (clean_from, from_commission, clean_q, q_hash, now, now),
            )
            return int(cur.lastrowid or 0), "", 0.0

        return await self.run(work)
