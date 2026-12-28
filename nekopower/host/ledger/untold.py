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

"""What is to be said to a commission's task agent, for ``nekopower.host.ledger``: on record until it has it.

Whatever the host says it will pass on (the words of the user, the result
of a task agent it started, a notice) is a row of ``to_tell`` first, in the
transaction of the event that shows it on a page, and stays ``waiting``
until the task agent has it or nobody is to be told it any more. A row
goes from there to one of ``taken``, ``acted`` and ``void``, once, and no
other way: every write says ``state = 'waiting'``. The number of a row is
the order it was said in. ``ToTell`` says what is in one.

What the host keeps in its memory of these (``nekopower.host.task_agents.untold``)
is read from here, and can be read again at any time.
"""

from __future__ import annotations

import sqlite3
import sys
from collections.abc import Collection, Iterable, Mapping, Sequence
from typing import Any

from nekopower.host import ledger as _ledger_facade  # noqa: F401 - what a test patches is read through it, as in the other modules
from .schema import (
    COMMISSION_OVER_REASON,
    ENDED_STATUSES,
    FINAL_STATUSES,
    GIVEN_BY_OTHERS,
    OVER_WITH_ANOTHER_REASON,
    SAID_WITH_THE_NEXT_REASON,
    TO_TELL_BY_THE_USER,
    TO_TELL_KINDS,
    TO_TELL_STATES,
    Commission,
    SaidTo,
    ToTell,
    _OPENED_IN,
    _TO_TELL_KEPT_UNTIL_TAKEN,
    _WAITS_NO_MORE,
    _commission,
    _dump,
    _load,
    _to_tell_row,
)

class UntoldMixin:
    """The rows of ``to_tell``: written, read, and settled once."""

    def _to_tell(self, conn: sqlite3.Connection, commission_id: str, kind: str, text: str | None, **values: Any) -> ToTell:
        """Write one row, and return it; ``values`` are further columns of it."""
        if kind not in TO_TELL_KINDS:
            raise ValueError(f"unknown kind {kind!r}")
        row = {
            "commission_id": commission_id, "kind": kind, "text": text, "created_at": self._clock(), **values,
            "tainted": int(bool(values.get("tainted"))), "more": _dump(values.get("more") or {}),
        }
        written = conn.execute(
            f"INSERT INTO to_tell ({', '.join(row)}) VALUES ({', '.join('?' for _ in row)})", tuple(row.values())
        )
        return _to_tell_row(conn.execute("SELECT * FROM to_tell WHERE id = ?", (written.lastrowid,)).fetchone())

    async def to_tell_add(
        self,
        commission_id: str,
        kind: str,
        text: str,
        *,
        noted: tuple[str, dict[str, Any]] | None = None,
        tainted: bool = False,
        more: dict[str, Any] | None = None,
        has_it: str | None = None,
        again_of: int | None = None,
    ) -> ToTell | None:
        """Put on record what is to be said to a commission, with the event that shows it (``noted``: its type and payload).

        ``has_it`` is the session that was told it some other way already
        (the tool that asked was given the answer): only another one the
        commission goes on in is to be told it (``to_tell_move``), and not
        what it says again (``again_of``) as well.

        None, with nothing written, for a commission that is done or
        stopped: nobody is there to be told, and it is not to come up
        should anything of it be looked at later.
        """

        def work(conn: sqlite3.Connection) -> ToTell | None:
            stands = conn.execute("SELECT status FROM commissions WHERE id = ?", (commission_id,)).fetchone()
            if stands is None or stands["status"] in FINAL_STATUSES:
                return None
            waits = has_it is None and kind == "said"
            seq = None if noted is None else self._event(conn, commission_id, noted[0], {**noted[1], "_waits": True} if waits else noted[1])
            if kind == "redirect":
                # What was said before that goes with what the task agent is at, as it hears of this; or is
                # said after all, where it does not. Which of the two nobody can promise the user.
                self._waits_no_more(conn, commission_id, self._unheard(conn, commission_id))
            settled = {"state": "taken", "session_id": has_it, "settled_at": self._clock()} if has_it is not None else {}
            return self._to_tell(conn, commission_id, kind, text, event_seq=seq, tainted=tainted, more=more, again_of=again_of, **settled)

        return await self.run(work)

    async def request_on_record(self, number: str, *, commission_id: str | None = None) -> dict[str, Any] | None:
        """Return what is on record of a page's request by its number (``PageRequests``); None for nothing.

        Said to ``commission_id``; without, the work the user handed over
        with it in the agency, whichever session has it by now.
        ``commission_id``, how that stands
        (``status``, ``started_at``), the ``run`` it was filed for (as
        ``run_of``; None of what was said), and whether what was said was to
        be told nobody after all (``void``: each time it was to be, where it
        went on in another session since).
        """
        if commission_id is not None:
            of, kinds, args = "commissions.id = ?", "('told', 'taken_back', 'redirected')", (commission_id,)
        else:
            # (That it was filed is the first row of each.)
            of, kinds, args = "commissions.source = 'console' AND events.seq = 1", "('created')", ()

        def work(conn: sqlite3.Connection) -> dict[str, Any] | None:
            row = conn.execute(
                "SELECT commissions.id AS commission_id, commissions.status, commissions.started_at, "
                "CASE WHEN events.type = 'created' THEN events.rowid END AS run, COALESCE((SELECT MIN(to_tell.state = 'void') FROM to_tell "
                "WHERE to_tell.commission_id = events.commission_id AND to_tell.event_seq = events.seq), 0) AS void "
                "FROM commissions JOIN events ON events.commission_id = commissions.id "
                f"WHERE {of} AND events.type IN {kinds} "
                "AND CASE WHEN json_valid(events.payload) THEN json_extract(events.payload, '$._request') END = ? "
                "LIMIT 1",
                (*args, number),
            ).fetchone()
            return None if row is None else dict(row)

        return await self.run(work)

    def _told_since(self, conn: sqlite3.Connection, commission_id: str, seen: int, own: Collection[str]) -> bool:
        """Return whether a commission was told more by the user, or given an answer, than they knew of as they took it back.

        ``seen``: the last row of ``events`` that was on their page then;
        ``own``: the numbers of what they had said from that page by then
        and was not on it yet. Not what nobody is to be told after all; nor
        what is carried along from an earlier commission (``to_tell_carry``):
        they said that before, and with this one stopped it waits where it was.
        Within a transaction: asked as what was taken back is stopped
        (``Ledger.transition``'s ``unless_told_since``).
        """
        rows = conn.execute(
            "SELECT CASE WHEN json_valid(payload) THEN json_extract(payload, '$._request') END AS number FROM events "
            "WHERE commission_id = ? AND type IN ('told', 'redirected', 'answered', 'tool_answered') AND rowid > ? "
            "AND CASE WHEN json_valid(payload) THEN json_extract(payload, '$.human') END IS NOT 0 "
            "AND CASE WHEN json_valid(payload) THEN json_extract(payload, '$._earlier') END IS NULL "
            "AND COALESCE((SELECT MIN(to_tell.state = 'void') FROM to_tell "
            "WHERE to_tell.commission_id = events.commission_id AND to_tell.event_seq = events.seq), 0) = 0",
            (commission_id, seen),
        ).fetchall()
        known = set(own)
        if any(row["number"] is None or row["number"] not in known for row in rows):
            return True
        # Answered this moment, and not shown as that yet: the tool that asked may be the one to take it (``to_tell_answer``).
        return conn.execute(
            "SELECT 1 FROM to_tell WHERE commission_id = ? AND kind = 'answer' AND text IS NOT NULL AND event_seq IS NULL AND state = 'waiting' LIMIT 1",
            (commission_id,),
        ).fetchone() is not None

    async def unheard(self, commission_id: str) -> list[int]:
        """Return the rows (``told``) of what the user said to a commission under way that its task agent is still to hear.

        The one place that says so: what a page shows as not heard yet, what
        can be taken back, and why not, all go by this (the journal by the
        same rows). It goes one way: what a task agent has, was handed, or may
        have been, is among them no more, whatever comes after.
        """
        return await self.run(lambda conn: self._unheard(conn, commission_id))

    def _unheard(self, conn: sqlite3.Connection, commission_id: str) -> list[int]:
        """``unheard``, within a transaction."""
        stands = conn.execute("SELECT status FROM commissions WHERE id = ?", (commission_id,)).fetchone()
        if stands is None or stands["status"] in ENDED_STATUSES:
            # (Of one that is stuck it waits as well, and nobody is about to hear it.)
            return []
        return [
            int(row["seq"]) for row in conn.execute(
                "SELECT events.seq FROM to_tell JOIN events ON events.commission_id = to_tell.commission_id AND events.seq = to_tell.event_seq "
                "WHERE to_tell.commission_id = ? AND to_tell.state = 'waiting' AND to_tell.kind = 'said' AND COALESCE(to_tell.text, '') != '' "
                "AND events.type = 'told' AND CASE WHEN json_valid(events.payload) THEN json_extract(events.payload, '$._waits') END "
                f"AND NOT {_WAITS_NO_MORE.format(seq='events.seq')} ORDER BY to_tell.id",
                (commission_id, commission_id),
            )
        ]

    async def waits_no_more(self, commission_id: str, seqs: Sequence[int]) -> None:
        """Put on record that what the user said in these rows (``told``) is not to be had back any more: the agent was handed it, or may have been."""
        if seqs:
            await self.run(lambda conn: self._waits_no_more(conn, commission_id, seqs))

    def _waits_no_more(self, conn: sqlite3.Connection, commission_id: str, seqs: Sequence[int]) -> None:
        """``waits_no_more``, within a transaction; once for each. (Its row in ``to_tell`` says what became of it, and may say so later.)"""
        if not seqs:
            return
        rows = conn.execute(
            f"SELECT seq FROM events WHERE commission_id = ? AND seq IN ({', '.join('?' for _ in seqs)}) AND type = 'told' "
            "AND CASE WHEN json_valid(payload) THEN json_extract(payload, '$._waits') END "
            f"AND NOT {_WAITS_NO_MORE.format(seq='events.seq')} ORDER BY seq",
            (commission_id, *seqs, commission_id),
        ).fetchall()
        if rows:
            self._event(conn, commission_id, "waits_no_more", {"of": [int(row["seq"]) for row in rows]})

    async def to_tell_waiting(self, commission_id: str) -> list[ToTell]:
        """Return what a commission is to be told and is not known to have, in the order it was said."""

        def work(conn: sqlite3.Connection) -> list[ToTell]:
            rows = conn.execute(
                "SELECT * FROM to_tell WHERE commission_id = ? AND state = 'waiting' ORDER BY id", (commission_id,)
            ).fetchall()
            return [item for item in map(_to_tell_row, rows) if item is not None]

        return await self.run(work)

    async def to_tell_answer(
        self,
        commission_id: str,
        question_id: str,
        text: str,
        *,
        noted: tuple[str, dict[str, Any]] | None = None,
        more: dict[str, Any] | None = None,
    ) -> ToTell | None:
        """Put the user's answer to a question in the place kept for it since that was asked (``_transition``).

        None, with nothing written, where the question was answered already
        or is gone: it takes one answer.
        """

        def work(conn: sqlite3.Connection) -> ToTell | None:
            place = conn.execute(
                "SELECT id, more FROM to_tell WHERE commission_id = ? AND question_id = ? AND text IS NULL AND state = 'waiting'",
                (commission_id, question_id),
            ).fetchone()
            if place is None:
                return None
            seq = self._event(conn, commission_id, *noted) if noted is not None else None
            conn.execute(
                # (Its place is that of the question; when it was said is now.)
                "UPDATE to_tell SET text = ?, more = ?, event_seq = ?, created_at = ? WHERE id = ?",
                (text, _dump({**_load(place["more"]), **(more or {})}), seq, self._clock(), place["id"]),
            )
            return _to_tell_row(conn.execute("SELECT * FROM to_tell WHERE id = ?", (place["id"],)).fetchone())

        return await self.run(work)

    async def to_tell_noted(self, commission_id: str, row_id: int, event_type: str, payload: dict[str, Any]) -> int:
        """Put the event on record that shows what a row says, where it was not written with that; returns its number.

        An answer is shown as answered once it is given: until then it may
        be the tool that asked which takes it (``to_tell_answer``). Asked
        again by one that does not know whether it was written, it is
        there once.
        """

        def work(conn: sqlite3.Connection) -> int:
            row = conn.execute("SELECT event_seq FROM to_tell WHERE id = ?", (row_id,)).fetchone()
            if row is not None and row["event_seq"] is not None:
                return int(row["event_seq"])
            seq = self._event(conn, commission_id, event_type, payload)
            conn.execute("UPDATE to_tell SET event_seq = ? WHERE id = ?", (seq, row_id))
            return seq

        return await self.run(work)

    async def to_tell_move(
        self,
        commission_id: str,
        session_id: str,
        first: str | None,
        *,
        out_of: str,
        noted: tuple[str, dict[str, Any]] | None = None,
        tainted: bool = False,
        taken_too: bool = False,
        **values: Any,
    ) -> list[ToTell] | None:
        """Give a commission to another session, with what that one is to be told; returns that. ``values`` are further columns of the commission.

        Told ``first`` what it needs to know of it (what came of it in the copy it was
        carried on in, or the brief of the leader that hands it over), then what the
        session it was in had not taken, in the order it was said. With
        ``taken_too``, also what the user and others said there and that one
        took: it goes back from a copy to the session that was made of, which
        heard none of it. (Not what that session itself took. Nor what a task
        agent handed back, which a copy never has: it starts none, and only a
        commission nobody was at yet is carried on in one.) Each is a row of its
        own: what is said is known by its row, and so by whom it was
        taken (``again_of`` names the one it says again).

        ``first`` None is for the very session it is in, whose runtime could
        not take it up and began it anew: with ``taken_too`` all it was told
        waits once more, in its place among what waits. That it was told is
        on record with it (``more``: ``heard``): nobody says it just now.
        Where it had taken nothing, nothing is written, and none returned.

        None, with nothing written, for a commission that was done or
        stopped meanwhile, or is not in the session it is to go from
        (``out_of``) any more: whoever moved it did all this.
        """

        def work(conn: sqlite3.Connection) -> list[ToTell] | None:
            stands = conn.execute("SELECT status, session_id FROM commissions WHERE id = ?", (commission_id,)).fetchone()
            if stands is None or stands["status"] in FINAL_STATUSES or stands["session_id"] != out_of:
                return None
            also = "OR (state IN ('taken', 'acted') AND session_id = ? AND kind IN ('said', 'answer', 'redirect', 'note'))" if taken_too else ""
            said = conn.execute(
                f"SELECT * FROM to_tell WHERE commission_id = ? AND COALESCE(text, '') != '' AND (state = 'waiting' {also}) "
                "AND id NOT IN (SELECT again_of FROM to_tell WHERE commission_id = ? AND again_of IS NOT NULL) ORDER BY id",
                (commission_id, *((out_of,) if taken_too else ()), commission_id),
            ).fetchall()
            if first is None and all(row["state"] == "waiting" for row in said):
                return []
            if noted is not None:
                self._event(conn, commission_id, *noted)
            self._write(conn, commission_id, {"session_id": session_id, **values})
            self._settle_to_tell(
                conn, "commission_id = ?", (commission_id,), state="void", reason="said to another session", now=self._clock(),
            )
            moved = [self._to_tell(conn, commission_id, "host", first, tainted=tainted)] if first is not None else []
            for row in map(_to_tell_row, said):
                moved.append(self._to_tell(
                    conn, commission_id, row.kind, row.text, tainted=row.tainted,
                    more={**row.more, "heard": True} if first is None and row.state != "waiting" else row.more, question_id=row.question_id,
                    again_of=row.id, event_seq=row.event_seq, refused=row.refused, created_at=row.created_at,
                ))
            return moved

        return await self.run(work)

    async def said_along(self, commission_id: str) -> list[SaidTo]:
        """Return what the user said to the commissions one goes on with, back to one that got done, the first filed first, and then to itself; empty where it goes on with none.

        By ``continues``. With those that were filed to go on with the same
        one, also where that got done, and came to nothing before a session
        took them (their start failed): what comes after goes on with the one the session is at
        (``opened_last``), and what was said to them is as little heard. And
        with those that did not get done and were passed by, that one having been taken up again itself.
        One filed for somebody else's words does not speak for the user: got
        done, it is no end of what they said before. Which was filed first is
        told by their rows, not by a clock.
        """

        def work(conn: sqlite3.Connection) -> list[SaidTo]:
            one = "SELECT rowid AS number, * FROM commissions WHERE id = ?"
            itself = conn.execute(one, (commission_id,)).fetchone()
            went: dict[str, sqlite3.Row] = {}

            def was_opened(commission: str) -> bool:
                return conn.execute("SELECT 1 FROM events WHERE commission_id = ? AND type = 'opened' LIMIT 1", (commission,)).fetchone() is not None

            def after(commission: str, *, opened_too: bool) -> None:
                """Those filed to go on with one, and with these: undone, or stopped once they had begun."""
                for row in conn.execute(
                    "SELECT rowid AS number, * FROM commissions WHERE session_id = ? AND continues = ? AND status IN ('failed', 'blocked', 'cancelled') "
                    "AND rowid < ?", (itself["session_id"], commission, itself["number"]),
                ).fetchall():
                    has_begun = was_opened(row["id"])
                    if row["id"] in went or (has_begun and not opened_too) or (row["status"] == "cancelled" and not has_begun):
                        continue
                    went[row["id"]] = row
                    after(row["id"], opened_too=opened_too)

            before, seen = itself["continues"] if itself is not None else None, {commission_id}
            while before and before not in seen:
                seen.add(before)
                row = conn.execute(one, (before,)).fetchone()
                if row is None:
                    break
                is_done = row["status"] == "done"
                # (Stopped, or taken back, before its session had it, it said nothing: what was said before that is as it was.)
                if not is_done and (row["status"] != "cancelled" or was_opened(before)):
                    went[before] = row
                after(before, opened_too=not is_done)
                if is_done and row["source"] not in GIVEN_BY_OTHERS:
                    break
                before = row["continues"]
            if not went:
                return []
            users, held = sorted(TO_TELL_BY_THE_USER), self._conversation_of(conn, str(itself["session_id"] or ""))
            along: list[SaidTo] = []

            def openings_there(commission: str) -> list[tuple[int, int | None]]:
                """The opening messages of one that are in the conversation: when each was taken, and up to when what was said there is in it."""
                return [
                    (at, held[place][0]) for at, place, time in self._opened(conn, "events.commission_id = ?", (commission,))
                    if place in held and (held[place][0] is None or at <= held[place][0]) and time == held[place][1]
                ]

            def was_said_elsewhere(item: sqlite3.Row) -> bool | None:
                """Whether what was said to one first was said by others that went on with it (``to_tell_carry``), and none of these is in the conversation; None where that they are not is not known."""
                if item["state"] != "void" or item["reason"] != SAID_WITH_THE_NEXT_REASON or _load(item["more"]).get("of"):
                    return False
                # (Or by a page's "try again", which gives it to a commission as its own words. And one that had begun was given it with
                # what opened it, also where it was stopped before its session said so: as ``said_earlier`` has it.)
                by = conn.execute(
                    "SELECT commission_id, CASE WHEN state != 'void' THEN session_id END AS had_by FROM to_tell "
                    "WHERE (state IN ('taken', 'acted') OR state = 'void' AND reason = ?) "
                    "AND CASE WHEN json_valid(more) THEN json_extract(more, '$.of') END = ? "
                    "UNION SELECT events.commission_id, NULL FROM commissions JOIN events ON events.commission_id = commissions.id "
                    "WHERE commissions.continues IS NOT NULL AND events.type = 'created' "
                    "AND CASE WHEN json_valid(events.payload) THEN json_extract(events.payload, '$._again') END = ?",
                    (COMMISSION_OVER_REASON, *(f"{item['commission_id']}:{item['event_seq']}",) * 2),
                ).fetchall()
                opened = [each["commission_id"] for each in by if was_opened(each["commission_id"])]
                # (That one was opened may not have got on record: what a session had of it says so too. Whether that is in the conversation
                # is known of the session itself, never begun anew; not of a copy, which may have been made before that or since.)
                had = [each["had_by"] for each in by if each["had_by"] and each["commission_id"] not in opened]
                if any(map(openings_there, opened)) or any(held.get(place) == (None, 0) for place in had):
                    return False
                return True if opened else None if had else False

            for row in [*sorted(went.values(), key=lambda each: each["number"]), itself]:
                filed = conn.execute(
                    "SELECT rowid AS at, seq, payload FROM events WHERE commission_id = ? AND type = 'created' ORDER BY seq LIMIT 1", (row["id"],)
                ).fetchone()
                there = openings_there(row["id"])
                said = conn.execute(
                    "SELECT to_tell.*, (SELECT events.rowid FROM events WHERE events.commission_id = to_tell.commission_id "
                    "AND events.seq = to_tell.event_seq) AS at FROM to_tell "
                    f"WHERE commission_id = ? AND kind IN ({', '.join('?' for _ in users)}) AND COALESCE(text, '') != '' ORDER BY id",
                    (row["id"], *users),
                ).fetchall()
                found, elsewhere = _commission(row), {each["id"]: was_said_elsewhere(each) for each in said}
                assert found is not None
                along.append(SaidTo(
                    commission=found,
                    entry=f"{found.id}:{filed['seq'] if filed is not None else 1}",
                    again=str(_load(filed["payload"]).get("_again") or "") if filed is not None else "",
                    opened=was_opened(row["id"]),
                    is_there=bool(there),
                    rows=tuple(item for item in map(_to_tell_row, said) if item is not None),
                    filed_at=int(filed["at"]) if filed is not None else 0,
                    said_at=tuple(self._first_said_at(conn, _load(each["more"]).get("of")) or each["at"] for each in said),
                    opened_at=max((at for at, _upto in there), default=None),
                    there_upto=None if any(upto is None for _at, upto in there) else max((upto for _at, upto in there), default=None),
                    elsewhere=frozenset(number for number, is_so in elsewhere.items() if is_so),
                    maybe_elsewhere=frozenset(number for number, is_so in elsewhere.items() if is_so is None),
                ))
            return along

        return await self.run(work)

    @staticmethod
    def _first_said_at(conn: sqlite3.Connection, entry: Any) -> int | None:
        """Return when what is carried along was said first, by that entry of the journal (``more``: ``of``); None for none."""
        commission, _, seq = str(entry or "").rpartition(":")
        row = conn.execute("SELECT rowid AS at FROM events WHERE commission_id = ? AND seq = ?", (commission, seq)).fetchone() if commission else None
        return None if row is None else int(row["at"])

    @staticmethod
    def _opened(conn: sqlite3.Connection, which: str, values: tuple[Any, ...]) -> list[tuple[int, str, int]]:
        """Return the opening messages that were taken (``which``: SQL, with its ``values``): when, by which session, and of which time that was begun anew."""
        return [
            (int(row["at"]), str(row["place"]), int(row["time"] or 0)) for row in conn.execute(
                f"SELECT events.rowid AS at, {_OPENED_IN} AS place, "
                "CASE WHEN json_valid(events.payload) THEN json_extract(events.payload, '$.begun_anew') END AS time "
                f"FROM events JOIN commissions ON commissions.id = events.commission_id WHERE events.type = 'opened' AND {which}", values,
            )
        ]

    def _conversation_of(self, conn: sqlite3.Connection, session_id: str) -> dict[str, tuple[int | None, int]]:
        """Return in which sessions what is in a session's conversation was said: each with up to when (None: to this day), and of which time that was begun anew.

        Its own; and of a copy those it was made of, as they stood then, for as long as it is not begun anew itself.
        """
        one = "SELECT begun_anew, forked_from, forked_event_rowid FROM sessions WHERE id = ?"
        held: dict[str, tuple[int | None, int]] = {}
        upto, place, row = None, session_id, conn.execute(one, (session_id,)).fetchone()
        time = int(row["begun_anew"] or 0) if row is not None else 0
        while row is not None and place not in held:
            held[place] = (upto, time)
            if time or not row["forked_from"]:
                break
            place, made = str(row["forked_from"]), row["forked_event_rowid"]
            upto = min((at for at in (upto, made) if at is not None), default=None)
            row = conn.execute(one, (place,)).fetchone()
            of = self._opened(
                # (As ``opened_last`` finds them: one it took and handed over is another's by now.)
                conn, "(commissions.session_id IN (?, (SELECT forked_from FROM sessions WHERE id = ?)) OR commissions.handed_by = ?) "
                f"AND {_OPENED_IN} = ?", (place,) * 4,
            )
            time = max((time for at, _place, time in of if upto is None or at <= upto), default=0)
        return held

    async def carried_from(self, commission_id: str) -> list[int]:
        """Return the rows by which what a commission was given waits to be said with others, which went on with it as its start had failed (``to_tell_carry``)."""

        def work(conn: sqlite3.Connection) -> list[int]:
            filed = conn.execute("SELECT seq FROM events WHERE commission_id = ? AND type = 'created' ORDER BY seq LIMIT 1", (commission_id,)).fetchone()
            return [] if filed is None else [
                int(row["id"]) for row in conn.execute(
                    "SELECT id FROM to_tell WHERE state = 'waiting' AND CASE WHEN json_valid(more) THEN json_extract(more, '$.of') END = ?",
                    (f"{commission_id}:{filed['seq']}",),
                )
            ]

        return await self.run(work)

    async def to_tell_carry(self, commission_id: str, said: Iterable[tuple[Sequence[int], str, dict[str, Any]]]) -> list[ToTell]:
        """Have a commission be told what the user said to those it goes on with and none of their sessions had; returns the rows written.

        Each of ``said`` is the rows that wait with it there (none for what
        such a commission was given and nobody took), the words a page shows,
        and the columns of the row it gets here, whose ``more`` says where it
        was said first (``of``: that entry of the journal). Those rows wait on until a task agent has it, from this one or there (``_said_nowhere_else``):
        come to nothing before that, this one leaves everything as it was.

        Left out is what waits there no longer: it was said, or taken back, or
        that commission is under way again and says it itself. Nothing is
        written for a commission that is over by now.
        """
        from nekopower.host.journal.kinds import asked_of

        said = list(said)

        def work(conn: sqlite3.Connection) -> list[ToTell]:
            stands = conn.execute("SELECT status FROM commissions WHERE id = ?", (commission_id,)).fetchone()
            if stands is None or stands["status"] in FINAL_STATUSES:
                return []
            rows = [row for waiting, _shown, _values in said for row in waiting]
            wait = {
                int(row["id"]) for row in conn.execute(
                    "SELECT to_tell.id FROM to_tell JOIN commissions ON commissions.id = to_tell.commission_id "
                    f"WHERE to_tell.id IN ({', '.join('?' for _ in rows)}) AND to_tell.state = 'waiting' "
                    "AND commissions.status IN ('failed', 'blocked')",
                    rows,
                )
            }
            written: list[ToTell] = []
            for waiting, shown, values in said:
                if waiting and not wait.intersection(waiting):
                    continue
                asked = asked_of(values["more"].get("asked"))
                seq = self._event(conn, commission_id, "told", {
                    # (It is no sign that a session is at work: none has it yet.)
                    "text": shown, "queued": True, **({"_waits": True} if values["kind"] == "said" else {}),
                    "_earlier": values["more"]["earlier"], "_said_at": values["created_at"], **({"_asked": asked} if asked else {}),
                })
                written.append(self._to_tell(conn, commission_id, event_seq=seq, **values))
            return written

        return await self.run(work)

    def _said_nowhere_else(self, conn: sqlite3.Connection, row_id: int, reason: str = SAID_WITH_THE_NEXT_REASON) -> None:
        """What a row says is with a task agent, or was taken back: where it waits with other commissions as well (``to_tell_carry``), before or since, it is said no more, should those be taken up again.

        Known by where it was said first, which every row that says it keeps, however often it is written anew (``to_tell_move``).
        """
        row = conn.execute("SELECT commission_id, event_seq, more FROM to_tell WHERE id = ?", (row_id,)).fetchone()
        if row is None:
            return
        first = str(_load(row["more"]).get("of") or "") or f"{row['commission_id']}:{row['event_seq']}"
        for was in conn.execute(
            "SELECT id, commission_id, event_seq FROM to_tell WHERE state = 'waiting' AND id != ? AND event_seq IS NOT NULL "
            "AND (commission_id || ':' || event_seq = ? OR CASE WHEN json_valid(more) THEN json_extract(more, '$.of') END = ?)",
            (row_id, first, first),
        ).fetchall():
            self._settle_to_tell(conn, "id = ?", (was["id"],), state="void", reason=reason, now=self._clock())
            # (Shown there as what that one did not hear, whatever becomes of it.)
            self._event(conn, was["commission_id"], "waits_no_more", {"of": [int(was["event_seq"])], "void": True})

    def _carried_no_further(self, conn: sqlite3.Connection, commission_id: str) -> None:
        """A commission is over: what it was still to be told is over with it, also where it waits with others (``to_tell_carry``), before or since. Where it never began, that is as it was there."""
        if conn.execute("SELECT 1 FROM events WHERE commission_id = ? AND type = 'opened' LIMIT 1", (commission_id,)).fetchone() is None:
            return
        for row in conn.execute("SELECT id FROM to_tell WHERE commission_id = ? AND state = 'waiting'", (commission_id,)).fetchall():
            self._said_nowhere_else(conn, int(row["id"]), OVER_WITH_ANOTHER_REASON)

    async def take_back_said(self, commission_id: str, seq: int) -> bool:
        """Put on record that the user took back what they said to a commission in one row (``told``); False where it is none, or is not to be said any more.

        It is to be said no more from then on (``to_tell``), in the same
        transaction. That row is of another type from then on: whoever reads what was
        said to a commission does not come upon it any more. A row of its
        own says so, for the journal, which is as new as its latest row.
        """

        return await self.run(lambda conn: self._take_back(conn, commission_id, seq))

    def _take_back(self, conn: sqlite3.Connection, commission_id: str, seq: int) -> bool:
        """``take_back_said``, within a transaction."""
        row = conn.execute(
            "SELECT id FROM to_tell WHERE commission_id = ? AND event_seq = ? AND state = 'waiting'", (commission_id, seq)
        ).fetchone()
        if row is None:
            return False
        taken = conn.execute(
            "UPDATE events SET type = 'taken_back' WHERE commission_id = ? AND seq = ? AND type = 'told'", (commission_id, seq)
        ).rowcount
        if not taken:
            # (No such sentence of theirs: nothing is written.)
            return False
        self._settle_to_tell(conn, "id = ?", (row["id"],), state="void", reason="the user took it back", now=self._clock())
        self._said_nowhere_else(conn, int(row["id"]), "the user took it back")
        self._event(conn, commission_id, "taken_back", {"of": seq})
        return True

    async def take_back_going_on(self, commission_id: str, seq: int, *, more: bool = False) -> tuple[bool | None, Commission | None]:
        """``take_back_said`` for a commission that is taken up again and waits for a place: returns whether it was, and the commission where that stands as it did before.

        So it does where a sentence of somebody's had it taken up
        (``taken_up_for``), and this was the last of what was said since:
        there is nothing to go on with. (What waited before that did not set
        it going.) That it was taken up is on record as taken back too: whoever
        goes by how it went, the journal and the runtime it is stuck on among
        them, finds it as it was.

        Taken up some other way it goes on with what else there is (``more``:
        there is something that is on no record here). Where there is
        nothing, None, and nothing is written: the sentence is still to be said.
        """

        def work(conn: sqlite3.Connection) -> tuple[bool | None, Commission | None]:
            def last_move(before: int) -> tuple[int, dict[str, Any]]:
                row = conn.execute(
                    "SELECT seq, payload FROM events WHERE commission_id = ? AND type = 'status' AND seq < ? ORDER BY seq DESC LIMIT 1",
                    (commission_id, before),
                ).fetchone()
                return (int(row["seq"]), _load(row["payload"])) if row is not None else (0, {})

            waits = {
                row["event_seq"] if row["event_seq"] is not None else -row["id"]: int(row["id"])
                for row in conn.execute(
                    "SELECT id, event_seq FROM to_tell WHERE commission_id = ? AND state = 'waiting' AND COALESCE(text, '') != ''",
                    (commission_id,),
                )
            }
            if waits.pop(seq, None) is None:
                return False, None
            stands = conn.execute("SELECT status, ended_at FROM commissions WHERE id = ?", (commission_id,)).fetchone()
            up, taken_up = last_move(sys.maxsize)
            was, (end, ended) = taken_up.get("from"), last_move(up)
            # (The first of those said as it was being taken up: one that came along with another is as much what it is for.)
            first = conn.execute(
                "SELECT MIN(id) AS id FROM to_tell WHERE commission_id = ? AND event_seq > ? AND "
                "(event_seq = ? OR event_seq < ? AND state = 'waiting')",
                (commission_id, end, taken_up["_for"], taken_up["_for"]),
            ).fetchone()["id"] if (
                stands["status"] == taken_up.get("to") == "queued" and was in ("failed", "blocked") and ended.get("to") == was
                and isinstance(taken_up.get("_for"), int)
            ) else None
            if first is None or more or any(row_id >= first for row_id in waits.values()):
                return (self._take_back(conn, commission_id, seq), None) if waits or more else (None, None)
            if not self._take_back(conn, commission_id, seq):
                return False, None
            moved = self._transition(conn, commission_id, was, str(ended.get("reason") or ""), {"ended_at": stands["ended_at"]})
            if not moved.applied:
                raise RuntimeError(f"a commission taken up again could not stand as it did: {moved.refusal}")
            # Up and back again: neither is told.
            conn.execute(
                "UPDATE events SET type = 'taken_back' WHERE commission_id = ? AND seq >= ? AND type = 'status'", (commission_id, up)
            )
            return True, moved.commission

        taken, commission = await self.run(work)
        if commission is not None:
            self._notify(commission, "queued")
        return taken, commission

    async def to_tell_unsaid(self, commission_id: str) -> list[ToTell]:
        """Return what the user said to a commission that is over or stuck and its task agent is not known to have, in the order it was said.

        Of one that is stuck it waits, and is told as that is taken up
        again. Of one that is done nobody is told it any more. (Of one that
        was stopped nothing is returned: the user did that.)
        """

        def work(conn: sqlite3.Connection) -> list[ToTell]:
            stands = conn.execute("SELECT status FROM commissions WHERE id = ?", (commission_id,)).fetchone()
            if stands is None or stands["status"] not in ENDED_STATUSES or stands["status"] == "cancelled":
                return []
            return self._unsaid(conn, commission_id, "void" if stands["status"] in FINAL_STATUSES else "waiting")

        return await self.run(work)

    @staticmethod
    def _unsaid(conn: sqlite3.Connection, commission_id: str, state: str) -> list[ToTell]:
        """Return what the user said to a commission that ends, or did: what waits, or what was given up (``void``) with its end."""
        users = sorted(TO_TELL_BY_THE_USER)
        rows = conn.execute(
            f"SELECT * FROM to_tell WHERE commission_id = ? AND state = ? AND reason = ? AND kind IN ({', '.join('?' for _ in users)}) "
            "AND COALESCE(text, '') != '' ORDER BY id",
            (commission_id, state, COMMISSION_OVER_REASON if state == "void" else "", *users),
        ).fetchall()
        return [item for item in map(_to_tell_row, rows) if item is not None]

    def _shown_by(self, conn: sqlite3.Connection, row: ToTell) -> int:
        """Return the event that shows what the user said, writing it where there is none yet: an answer not given to the one that asked (``to_tell_noted``)."""
        if row.event_seq is not None:
            return row.event_seq
        shown = (row.more.get("raw") or {}).get("shown") or {"resumed": True}
        seq = self._event(conn, row.commission_id, "answered", {"text": row.text, **shown, "_question": row.question_id})
        conn.execute("UPDATE to_tell SET event_seq = ? WHERE id = ?", (seq, row.id))
        return seq

    async def to_tell_settle(
        self, settled: Mapping[int, tuple[str, str, str | None]], refused: Mapping[int, int] | None = None
    ) -> None:
        """Settle rows, each with what became of it: its state, why, and the session that has it. One that is settled stays as it is.

        ``refused``: how often each of these was turned away by now, in all: written twice, it is the same.
        """
        unknown = {state for state, _reason, _session in settled.values()} - (TO_TELL_STATES - {"waiting"})
        if unknown:
            raise ValueError(f"not a state a row is settled in: {sorted(unknown)}")
        if not settled and not refused:
            return

        def work(conn: sqlite3.Connection) -> None:
            now = self._clock()
            for row_id, times in (refused or {}).items():
                conn.execute("UPDATE to_tell SET refused = MAX(refused, ?) WHERE id = ?", (times, row_id))
            for row_id, (state, reason, session_id) in settled.items():
                row = conn.execute("SELECT commission_id, event_seq, state, kind FROM to_tell WHERE id = ? AND event_seq IS NOT NULL", (row_id,)).fetchone()
                self._settle_to_tell(conn, "id = ?", (row_id,), state=state, reason=reason, session_id=session_id, now=now)
                if state != "void":
                    self._said_nowhere_else(conn, row_id)
                if row is None:
                    continue
                of = (row["commission_id"], int(row["event_seq"]))
                if state == "void" and row["state"] == "waiting" and row["kind"] in TO_TELL_BY_THE_USER and conn.execute(
                    "SELECT 1 FROM to_tell WHERE commission_id = ? AND event_seq = ? AND state != 'void' LIMIT 1", of
                ).fetchone() is None:
                    # Else it would stand in the journal as if it had been heard. (Each time it was to be told: it may have been once before.
                    # Of what another task agent said to it there is nothing for the user to have back.)
                    self._event(conn, of[0], "waits_no_more", {"of": [of[1]], "void": True})
                else:
                    self._waits_no_more(conn, of[0], [of[1]])

        await self.run(work)

    def _settle_to_tell(
        self,
        conn: sqlite3.Connection,
        which: str,
        values: tuple[Any, ...],
        *,
        state: str,
        reason: str = "",
        session_id: str | None = None,
        now: float,
    ) -> None:
        """Settle the waiting rows ``which`` (SQL, with its ``values``) says. The only way a row leaves ``waiting``."""
        kept = ", ".join("?" for _ in _TO_TELL_KEPT_UNTIL_TAKEN)
        conn.execute(
            "UPDATE to_tell SET state = ?, reason = ?, session_id = ?, settled_at = ?, "
            f"text = CASE WHEN kind IN ({kept}) THEN '' ELSE text END WHERE state = 'waiting' AND ({which})",
            (state, reason, session_id, now, *_TO_TELL_KEPT_UNTIL_TAKEN, *values),
        )

    def _fill_to_tell(self, conn: sqlite3.Connection) -> None:
        """Give what was said to the commissions of an earlier ledger its rows, those that are not over.

        That ledger did not keep whether the task agent had what the user
        said. Where the commission was opened in the session it is in, it is
        taken to have it: said again, it would be there twice. Not what was
        said after the last sign of a run there: nothing took that. Where it
        never was opened, that session has nothing of it, and it waits to be
        said. Only for what has no row: a ledger that went back to an earlier
        build has some, and this is done again for what was said there.
        """
        now = self._clock()
        over, signs = sorted(FINAL_STATUSES), ("opened", "usage", "text", "thinking", "tool_start", "tool_end", "report", "ended")
        # Over, by a build that knew nothing of these rows.
        self._settle_to_tell(
            conn, f"commission_id IN (SELECT id FROM commissions WHERE status IN ({', '.join('?' for _ in over)}))", tuple(over),
            state="void", reason=COMMISSION_OVER_REASON, now=now,
        )
        for commission in conn.execute(
            f"SELECT id, session_id FROM commissions WHERE route = 'task_agent' AND status NOT IN ({', '.join('?' for _ in over)})", over
        ).fetchall():
            said = conn.execute(
                "SELECT seq, ts, type, payload FROM events WHERE commission_id = ? AND type IN ('told', 'answered') "
                "AND seq NOT IN (SELECT event_seq FROM to_tell WHERE commission_id = ? AND event_seq IS NOT NULL) ORDER BY seq",
                (commission["id"], commission["id"]),
            ).fetchall()
            if not said:
                continue
            opened = conn.execute(
                "SELECT 1 FROM events JOIN commissions ON commissions.id = events.commission_id "
                f"WHERE events.commission_id = ? AND events.type = 'opened' AND {_OPENED_IN} = ? LIMIT 1",
                (commission["id"], commission["session_id"]),
            ).fetchone()
            last = conn.execute(
                f"SELECT MAX(seq) AS seq FROM events WHERE commission_id = ? AND type IN ({', '.join('?' for _ in signs)})",
                (commission["id"], *signs),
            ).fetchone()["seq"] or 0
            for event in said:
                payload = _load(event["payload"])
                text = str(payload.get("text") or "")
                if not text.strip():
                    continue
                kind = "answer" if event["type"] == "answered" else "note" if payload.get("human") is False else "said"
                has_it = {"state": "taken", "session_id": commission["session_id"], "settled_at": now} if opened and event["seq"] < last else {}
                self._to_tell(conn, commission["id"], kind, text, event_seq=event["seq"], created_at=event["ts"], **has_it)
