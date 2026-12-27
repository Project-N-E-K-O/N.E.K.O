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

"""A session's journal as a page reads it: its outline, a page of it, what changed in it, the whole of a text.

The journal of a session is the entries of the commissions worked on in it
(``commissions.session_id``), together in the order of their rows, and of
the session itself (a summary made between two of them). A task agent it
started and a copy of it are sessions of their own: only the call that
started one is here.

What one commission's rows come to is kept (``Journal._made``) as long as
nothing newer is on record for it: no row of its own, and no change of
status of a task agent it started (that changes the call that started it).
A commission is read again, whole, once something is.

Read from the ledger and the files of ``journal/``; no model is asked.
"""

from __future__ import annotations

import asyncio
import sqlite3
from collections import OrderedDict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from nekopower.host.journal.entries import Child, Facts, Normalized, Row, normalize, reports_as_replies
from nekopower.host.journal.fulltext import FIELDS, FullTexts
from nekopower.host.outside_records import key_of
from nekopower.outside.follow import AT, UNTIMED

# How many commissions' entries are kept made.
_KEPT = 400
# The most a page of entries may hold.
PAGE_MAX = 500
# Of what rows a whole is kept, by the field.
_FIELD_ROWS: dict[str, str] = {"args": "tool_start", "result": "tool_start", "output": "tool_start", "text": "thinking"}


def _parsed(text: Any) -> dict[str, Any]:
    import json

    try:
        value = json.loads(text) if isinstance(text, str) else None
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


@dataclass(frozen=True, slots=True)
class _Mark:
    """A commission of a session, and how new what is on record for it is."""

    facts: Facts
    created: float
    # The latest row of its own, and the latest change of status of one it started.
    own: int
    children: int

    @property
    def key(self) -> tuple[int, int]:
        return self.own, self.children


def _session_prefix() -> str:
    from nekopower.host.ledger import SESSION_ROWS_PREFIX

    return SESSION_ROWS_PREFIX


_FACTS = (
    "SELECT c.id, c.source, c.dispatch_text, c.user_text, c.status, c.created_at, c.host_instance, "
    "(SELECT s.name FROM commissions p JOIN sessions s ON s.id = p.session_id WHERE p.id = c.parent_id) AS filed_by"
)


def _facts(row: sqlite3.Row, instance: str = "") -> Facts:
    return Facts(
        id=str(row["id"]),
        source=str(row["source"] or ""),
        dispatch_text=str(row["dispatch_text"] or ""),
        status=str(row["status"] or ""),
        filed_by=str(row["filed_by"] or ""),
        user_text=str(row["user_text"] or ""),
        here=bool(instance) and row["host_instance"] == instance,
    )


def facts_of(conn: sqlite3.Connection, commission_ids: list[str]) -> dict[str, Facts]:
    """What the entries of these commissions are made with besides their rows, by id.

    As if nobody were at work on them (``Facts.here``): what is kept of
    them is read again once a row is written, and not where a host went away.
    """
    found = {}
    for start in range(0, len(commission_ids), 400):
        some = commission_ids[start : start + 400]
        for row in conn.execute(f"{_FACTS} FROM commissions c WHERE c.id IN ({', '.join('?' for _ in some)})", some):
            found[str(row["id"])] = _facts(row)
    return found


def _marks(conn: sqlite3.Connection, session_id: str, instance: str) -> list[_Mark]:
    rows = conn.execute(
        f"{_FACTS}, "
        "(SELECT COALESCE(MAX(e.rowid), 0) FROM events e WHERE e.commission_id = c.id) AS own, "
        "(SELECT COALESCE(MAX(e.rowid), 0) FROM commissions k JOIN events e ON e.commission_id = k.id "
        " WHERE k.parent_id = c.id AND e.type IN ('status', 'taken_back')) AS children "
        "FROM commissions c WHERE c.session_id = ? ORDER BY c.created_at, c.rowid",
        (session_id,),
    ).fetchall()
    theirs = conn.execute(
        "SELECT COALESCE(MAX(rowid), 0) FROM events WHERE commission_id = ?", (key_of(session_id),)
    ).fetchone()[0]
    # What was said in it before it was gone on with here, and in its own program since: as of one more commission.
    outside = [_Mark(Facts(id=key_of(session_id), source="outside", dispatch_text="", status="done"), 0.0, int(theirs), 0)]
    return (outside if theirs else []) + [
        _Mark(_facts(row, instance), float(row["created_at"] or 0.0), int(row["own"] or 0), int(row["children"] or 0)) for row in rows
    ]


def _later(turn: dict[str, Any], other: dict[str, Any]) -> bool:
    """Whether a turn ended after another; by the order of their rows where it is not known of both when they did."""
    if turn["ended_at"] and other["ended_at"]:
        return (turn["ended_at"], turn["rev"]) > (other["ended_at"], other["rev"])
    return turn["rev"] > other["rev"]


def _last_row(conn: sqlite3.Connection) -> int:
    return int(conn.execute("SELECT COALESCE(MAX(rowid), 0) FROM events").fetchone()[0])


def rows_of(
    conn: sqlite3.Connection, commission_ids: list[str], upto: int | None = None, *, without: tuple[str, ...] = ()
) -> dict[str, list[Row]]:
    """The rows of these commissions, by id; as far as ``upto``. Of the types ``without``, only that they are there: with nothing in them."""
    found: dict[str, list[Row]] = {cid: [] for cid in commission_ids}
    payload_of = f"CASE WHEN type IN ({', '.join('?' for _ in without)}) THEN NULL ELSE payload END" if without else "payload"
    for start in range(0, len(commission_ids), 400):
        some = commission_ids[start : start + 400]
        marks = ", ".join("?" for _ in some)
        for row in conn.execute(
            f"SELECT rowid, commission_id, seq, ts, type, {payload_of} AS payload FROM events WHERE commission_id IN ({marks}) "
            + ("" if upto is None else "AND rowid <= ? ") + "ORDER BY rowid",
            (*without, *some, *(() if upto is None else (upto,))),
        ):
            payload = _parsed(row["payload"])
            # Of a session of another program: when it was said there, not when it was read here; 0 where that is not told.
            at = payload.get(AT, 0.0 if payload.get(UNTIMED) else row["ts"])
            found[str(row["commission_id"])].append(
                Row(int(row["rowid"]), int(row["seq"]), float(at), str(row["type"]), payload)
            )
    return found


def _children(conn: sqlite3.Connection, parent_ids: list[str], upto: int) -> dict[str, Child]:
    found: dict[str, Child] = {}
    for start in range(0, len(parent_ids), 400):
        some = parent_ids[start : start + 400]
        marks = ", ".join("?" for _ in some)
        # How each stood as of ``upto``: where its last change of status by then went, or where the
        # first after it came from, or (none either side) as it stands. (That it was taken up again and
        # that taken back leaves no change of status: what is told of it is as new as that all the same.)
        for row in conn.execute(
            "SELECT k.id, k.session_id, k.runtime, s.name, s.preset, s.runtime AS opened_in, "
            "(SELECT COALESCE(MAX(e.rowid), 0) FROM events e WHERE e.commission_id = k.id "
            "AND e.type IN ('status', 'taken_back') AND e.rowid <= ?) AS rev, "
            "COALESCE("
            "(SELECT json_extract(e.payload, '$.to') FROM events e WHERE e.commission_id = k.id AND e.type = 'status' "
            "AND e.rowid <= ? ORDER BY e.rowid DESC LIMIT 1), "
            "(SELECT json_extract(e.payload, '$.from') FROM events e WHERE e.commission_id = k.id AND e.type = 'status' "
            "AND e.rowid > ? ORDER BY e.rowid LIMIT 1), "
            "k.status) AS status "
            f"FROM commissions k LEFT JOIN sessions s ON s.id = k.session_id WHERE k.parent_id IN ({marks})",
            (upto, upto, upto, *some),
        ):
            found[str(row["id"])] = Child(
                commission_id=str(row["id"]),
                session_id=str(row["session_id"] or ""),
                name=str(row["name"] or ""),
                preset=str(row["preset"] or ""),
                avatar=str(row["preset"] or ""),
                runtime=str(row["opened_in"] or row["runtime"] or "builtin"),
                status=str(row["status"] or ""),
                rev=int(row["rev"] or 0),
            )
    return found


def _between(conn: sqlite3.Connection, session_id: str) -> list[dict[str, Any]]:
    """The entries of a session itself: what was summed up while no commission was under way."""
    entries = []
    for row in conn.execute(
        "SELECT rowid, seq, ts FROM events WHERE commission_id = ? AND type = 'compacted' ORDER BY rowid",
        (f"{_session_prefix()}{session_id}",),
    ):
        entries.append(
            {
                "type": "compacted", "id": f"{session_id}~{row['seq']}", "cursor": int(row["rowid"]),
                "rev": int(row["rowid"]), "at": float(row["ts"]), "turn": None, "commission": None,
                "tokens_before": None, "summary": "",
            }
        )
    return entries


def _order(entry: dict[str, Any]) -> tuple[int, bool]:
    return entry["cursor"], entry["type"] != "turn"


class Journal:
    """Reads the journals of sessions out of the ledger, keeping what it made of each commission."""

    def __init__(
        self,
        ledger: Any,
        texts: FullTexts,
        session_dir_of: Callable[[Any], Any] | None = None,
    ) -> None:
        self._ledger = ledger
        self._texts = texts
        self._session_dir_of = session_dir_of
        self._made: OrderedDict[str, tuple[tuple[int, int], Normalized]] = OrderedDict()

    # -- what one session holds -------------------------------------------

    async def _commissions(self, session_id: str) -> tuple[list[_Mark], dict[str, Normalized], list[dict[str, Any]]]:
        """The commissions of a session with what each comes to, and the entries of the session itself."""
        return (await self._as_of(session_id))[:3]

    async def _as_of(self, session_id: str) -> tuple[list[_Mark], dict[str, Normalized], list[dict[str, Any]], int]:
        """``_commissions``, and the last row there was when they were read."""
        marks, between, upto = await self._ledger.run(
            lambda conn: (_marks(conn, session_id, self._ledger.instance), _between(conn, session_id), _last_row(conn))
        )
        return marks, await self._ensure(marks, upto), between, upto

    async def _ensure(self, marks: list[_Mark], upto: int) -> dict[str, Normalized]:
        """What each of these commissions comes to: as kept, or read and made anew where something newer is on record.

        What is kept bounds what is kept, never what is answered: what was kept is
        taken before anything made now takes its place. ``upto`` is the last row there
        was when ``marks`` were read: what is read anew goes no further, so that all of
        the answer is as of one moment (one kept is as of then; a row written since to
        one kept, and one to one read anew, would leave the first older than the second
        and never told).
        """
        made: dict[str, Normalized] = {}
        for mark in marks:
            held = self._kept(mark)
            if held is not None:
                made[mark.facts.id] = held
        stale = [mark for mark in marks if mark.facts.id not in made]
        if stale:
            ids = [mark.facts.id for mark in stale]
            # How each stands is as it was read with ``marks``: as of ``upto``, as the rows read now are.
            rows, children = await self._ledger.run(lambda conn: (rows_of(conn, ids, upto), _children(conn, ids, upto)))

            def made_anew() -> list[Normalized]:
                # Of what is handed to it alone (``normalize`` touches nothing else): off the event
                # loop, as a long commission takes a while, and off the ledger's thread, which writes.
                return [normalize(mark.facts, rows.get(mark.facts.id, []), children) for mark in stale]

            for mark, made_one in zip(stale, await asyncio.to_thread(made_anew)):
                made[mark.facts.id] = made_one
                self._keep(mark, made_one)
        return made

    def _kept(self, mark: _Mark) -> Normalized | None:
        held = self._made.get(mark.facts.id)
        if held is None or held[0] != mark.key:
            return None
        self._made.move_to_end(mark.facts.id)
        return held[1]

    def _keep(self, mark: _Mark, made: Normalized) -> None:
        self._made[mark.facts.id] = (mark.key, made)
        self._made.move_to_end(mark.facts.id)
        while len(self._made) > _KEPT:
            self._made.popitem(last=False)

    async def entries(self, session_id: str) -> list[dict[str, Any]]:
        """Return every entry of a session, in the order of where each begins (a turn before what is in it)."""
        marks, made, between = await self._commissions(session_id)
        entries = [entry for mark in marks for entry in made[mark.facts.id].entries]
        entries.extend(between)
        entries.sort(key=_order)
        return entries

    async def changed(self, session_id: str, since: int) -> list[dict[str, Any]]:
        """Return the entries of a session newer than ``since`` (``rev``), the oldest change first."""
        marks, made, between = await self._commissions(session_id)
        found = [
            entry
            for mark in marks
            if max(mark.key) > since
            for entry in made[mark.facts.id].entries
            if entry["rev"] > since
        ]
        found.extend(entry for entry in between if entry["rev"] > since)
        found.sort(key=lambda entry: (entry["rev"], *_order(entry)))
        return found

    async def commission(self, session_id: str, commission_id: str) -> Normalized | None:
        """Return what one commission of a session comes to; None for one that is not of it."""
        marks, made, _between_entries = await self._commissions(session_id)
        return made.get(commission_id) if any(mark.facts.id == commission_id for mark in marks) else None

    # -- what a page reads -------------------------------------------------

    async def outline(self, session_id: str) -> dict[str, Any]:
        """Return ``{"turns", "between", "cursor"}``: an outline of every turn, and whatever belongs to no turn, whole.

        ``cursor`` is the last row there was then: what a page has that is no
        newer and is not in it is not of this session any more.
        """
        marks, made, between, upto = await self._as_of(session_id)
        turns = sorted((outline for mark in marks for outline in made[mark.facts.id].outlines), key=lambda each: each["first"])
        loose = [entry for mark in marks for entry in made[mark.facts.id].entries if entry["turn"] is None]
        loose.extend(between)
        loose.sort(key=_order)
        return {"turns": turns, "between": loose, "cursor": upto}

    async def page(self, session_id: str, *, before: int | None, limit: int) -> dict[str, Any]:
        """Return ``{"entries", "before"}``: the latest ``limit`` entries that begin before ``before``, the first first.

        Entries that begin at the same row are never parted: the page takes
        all of them. ``before`` is where to go on from for what is older;
        None where nothing is.
        """
        limit = max(1, min(int(limit), PAGE_MAX))
        # (What the user took back is told to a page that had it, by ``changes``.)
        everything = [entry for entry in await self.entries(session_id) if entry.get("gone") is not True]
        older = [entry for entry in everything if before is None or entry["cursor"] < before]
        if len(older) <= limit:
            return {"entries": older, "before": None}
        start = len(older) - limit
        first = older[start]["cursor"]
        while start > 0 and older[start - 1]["cursor"] == first:
            start -= 1
        return {"entries": older[start:], "before": first if start > 0 else None}

    async def changes(self, session_id: str, *, since: int, limit: int) -> dict[str, Any]:
        """Return ``{"entries", "next"}``: the entries newer than ``since`` (``rev``), the oldest change first.

        Those of one ``rev`` are never parted; ``next`` is the ``since`` of
        what follows, None where that is all.
        """
        limit = max(1, min(int(limit), PAGE_MAX))
        changed = sorted(
            (entry for entry in await self.entries(session_id) if entry["rev"] > since),
            key=lambda entry: (entry["rev"], *_order(entry)),
        )
        if len(changed) <= limit:
            return {"entries": changed, "next": None}
        last = changed[limit - 1]["rev"]
        page = [entry for entry in changed if entry["rev"] <= last]
        return {"entries": page, "next": last if len(page) < len(changed) else None}

    async def content(self, session_id: str, commission_id: str, seq: int, field: str, offset: int) -> dict[str, Any] | None:
        """Return a piece of a whole (``FullTexts.read``) after looking that its row is of this session; None otherwise.

        Of the output of a call only while its entry says that there is a whole of it, and only as
        long as it says: it is written as it comes, and what is there of one that misses a piece
        (stopped before it was handed over, say) is not to be read as all of it.
        """
        if field not in FIELDS or self._session_dir_of is None:
            return None
        size = None
        if field == "output":
            _marks_read, made, _between_read = await self._commissions(session_id)
            entries = made[commission_id].entries if commission_id in made else ()
            call = next((entry for entry in entries if entry["id"] == f"{commission_id}:{int(seq)}"), None)
            said = call.get("result_full") if call is not None else None
            if said is None or said["field"] != field:
                return None
            size = said["size"]
        wanted = _FIELD_ROWS[field]

        def work(conn: sqlite3.Connection) -> Any:
            row = conn.execute(
                "SELECT e.type FROM events e JOIN commissions c ON c.id = e.commission_id "
                "WHERE e.commission_id = ? AND e.seq = ? AND c.session_id = ?",
                (commission_id, int(seq), session_id),
            ).fetchone()
            if row is None or row["type"] != wanted:
                return None
            return conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()

        from nekopower.host.ledger.schema import _session

        # With the session the commission is in, wherever it was written: it goes with it (``FullTexts.move``).
        held = _session(await self._ledger.run(work))
        directory = await asyncio.to_thread(self._session_dir_of, held) if held is not None else None
        if not directory:
            return None
        read = await self._texts.read(Path(directory), commission_id, int(seq), field, max(0, int(offset)))
        return read if read is not None and size in (None, read["size"]) else None

    # -- what a session's row says of its journal --------------------------

    async def standing(self, session_ids: Iterable[str]) -> dict[str, dict[str, Any]]:
        """Return, of each session, what its row says of its journal.

        ``cursor`` (the latest of what its entries are at), ``unread`` (a
        turn ended that is newer than what the user read: done, failed or
        stuck), ``last_failed`` (the latest turn to end did not get done or
        got stuck, and is newer than what was read) and ``said`` (the
        beginning of the last thing it said, or reported in place of that:
        ``entries.reports_as_replies``).
        """
        found: dict[str, dict[str, Any]] = {}
        for session_id in dict.fromkeys(session_ids):
            found[session_id] = await self._standing(session_id)
        return found

    async def _standing(self, session_id: str) -> dict[str, Any]:
        def read(conn: sqlite3.Connection) -> tuple[int, list[_Mark], list[dict[str, Any]], int]:
            row = conn.execute("SELECT read_cursor FROM sessions WHERE id = ?", (session_id,)).fetchone()
            read_cursor = int(row["read_cursor"] or 0) if row is not None else 0
            return read_cursor, _marks(conn, session_id, self._ledger.instance), _between(conn, session_id), _last_row(conn)

        read_cursor, marks, between, upto = await self._ledger.run(read)
        # The newest first; one is made only as far as it can change the answer.
        marks.sort(key=lambda mark: max(mark.key), reverse=True)
        cursor = max([entry["rev"] for entry in between] + [0])
        unread = last_failed = False
        latest: dict[str, Any] | None = None
        said, said_at = "", 0
        for mark in marks:
            newest = max(mark.key)
            # Nothing of one no newer than all of this can change the answer (a reply is as new as its rows).
            if newest <= cursor and newest <= read_cursor and latest is not None and newest <= said_at:
                break
            made = (await self._ensure([mark], upto))[mark.facts.id]
            cursor = max(cursor, made.rev)
            for turn in (entry for entry in made.entries if entry["type"] == "turn" and entry["end"] is not None):
                if turn["end"] in ("done", "failed", "blocked") and turn["rev"] > read_cursor:
                    unread = True
                if latest is None or _later(turn, latest):
                    latest = turn
            reported = set(reports_as_replies(made.entries).values())
            reply = next((
                entry for entry in reversed(made.entries)
                if (entry["type"] == "reply" and entry["text"].strip()) or entry["id"] in reported
            ), None)
            if reply is not None and reply["rev"] > said_at:
                # The last thing it said, by its row: not by which commission changed last.
                said, said_at = " ".join(reply["text"].split())[:120], reply["rev"]
        last_failed = latest is not None and latest["end"] in ("failed", "blocked") and latest["rev"] > read_cursor
        return {"cursor": cursor, "read_cursor": read_cursor, "unread": unread, "last_failed": last_failed, "said": said}
