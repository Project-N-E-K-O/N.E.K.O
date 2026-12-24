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

"""Sessions, git worktrees, presets/cards/board, and durable task agents for ``nekopower.host.ledger``.

Domain 3 of the ``nekopower.host.ledger`` package split: ``SessionsMixin``
contributes session creation/staffing/project moves, git worktree records,
preset/model/card/board queries, and durable task agent lifecycle operations.
"""

from __future__ import annotations

import itertools
import json
import math
import sqlite3
from collections.abc import Callable, Iterable
from typing import Any

from nekopower.host import ledger as _ledger_facade
from .schema import (
    AGENT_EVENT_KINDS,
    AGENT_KINDS,
    CARD_FIELDS,
    ENDED_STATUSES,
    LIVE_SESSION_STATUSES,
    PRESET_CHANGED_KINDS,
    PRESET_CHANGERS,
    PRESET_OF_KIND,
    SEATS,
    SESSION_KINDS,
    SESSION_KIND_DIALOGUE,
    SESSION_KIND_OUTSIDE,
    SESSION_STATUSES,
    SHELVED_KINDS,
    TREE_STATES,
    TREE_STATES_PENDING,
    TREE_WAITING_FOR_PR,
    UNDER_WAY_STATUSES,
    Agent,
    BoardRows,
    ChannelBinding,
    Commission,
    SeatChanged,
    Session,
    SessionRow,
    ShelvedRow,
    Transition,
    Tree,
    UsageStanding,
    _CARD_COLUMNS,
    _CARD_STANDING,
    _ENDED_MARKS,
    _IN_POST,
    _LEADER_OF,
    _MODEL_TEXT_COLUMNS,
    _PRESET_NAME_MAX,
    _SESSION_COLUMNS,
    _SESSION_GIVEN,
    _SESSION_UPDATABLE,
    _TREE_COLUMNS,
    _TREE_UPDATABLE,
    _USAGE_COLUMNS,
    _agent,
    _author_of_nothing,
    _card_author,
    _card_line,
    _commission,
    _dump,
    _load,
    _session,
    _tree,
)



class SessionsMixin:
    """Sessions, project staffing, git worktrees, presets/cards/board, and durable task agents."""

    # -- sessions ---------------------------------------------------------

    @staticmethod
    def _free_name(conn: sqlite3.Connection, lanlan_name: str, wanted: Any) -> str:
        """Return ``wanted`` as a session name no other session of the character has: numbered when it is taken."""
        base = " ".join(str(wanted or "").split()) or "session"
        name, number = base, 1
        while conn.execute(
            "SELECT 1 FROM sessions WHERE lanlan_name = ? AND name = ?", (lanlan_name, name)
        ).fetchone():
            number += 1
            name = f"{base}-{number}"
        return name

    def _insert_session(self, conn: sqlite3.Connection, values: dict[str, Any]) -> Session:
        now = self._clock()
        row: dict[str, Any] = {name: None for name in _SESSION_COLUMNS}
        row.update(id=_ledger_facade.new_session_id(), kind="single", status="closed", created_at=now, last_active_at=now)
        row.update({name: 0 for name in (*_USAGE_COLUMNS, "context_tokens")})
        row.update({name: "" for name in ("preset", *_CARD_COLUMNS, *_MODEL_TEXT_COLUMNS)})
        row["model_free"] = 0
        row["seat"] = ""
        row["preset_told"] = ""
        row["model_was"] = ""
        row["space_tainted"] = 0
        row["agent_id"] = None
        row["forked_event_rowid"] = None
        row["model_set"] = ""
        row["adhoc"] = 0
        row["wanted_runtime"] = ""
        row["read_cursor"] = 0
        row["account"] = ""
        row["partners"] = ""
        row.update(values)
        if row.get("forked_from"):
            if row.get("forked_event_rowid") is None:
                max_ev = conn.execute("SELECT COALESCE(MAX(rowid), 0) FROM events").fetchone()
                row["forked_event_rowid"] = int(max_ev[0]) if max_ev is not None else 0
            if not row.get("space_tainted") and self._session_is_tainted_conn(conn, str(row["forked_from"])):
                row["space_tainted"] = 1
        row["space_tainted"] = 1 if row.get("space_tainted") else 0
        row["adhoc"] = 1 if row.get("adhoc") else 0
        if row["seat"] not in SEATS:
            raise ValueError(f"unknown seat of a session {row['seat']!r}")
        if row["status"] not in SESSION_STATUSES:
            raise ValueError(f"unknown session status {row['status']!r}")
        if row["kind"] not in SESSION_KINDS:
            raise ValueError(f"unknown session kind {row['kind']!r}")
        if not row["lanlan_name"]:
            raise ValueError("a session belongs to a character")
        # Every session has a preset: its kind's, unless one is named.
        preset = row["preset"] or PRESET_OF_KIND[row["kind"]]
        if not isinstance(preset, str) or preset != preset.strip() or len(preset) > _PRESET_NAME_MAX:
            raise ValueError(f"a preset is named by a short word, not {preset!r}")
        row["preset"] = preset
        for name in CARD_FIELDS:
            row[name] = _card_line(name, row[name])
            by = _card_author(name, row[f"{name}_by"]) if row[f"{name}_by"] else ""
            # Written by whoever makes the session, unless it says who did.
            row[f"{name}_by"] = (by or "creator") if row[name] else _author_of_nothing(by)
        row["name"] = self._free_name(conn, row["lanlan_name"], row["name"])
        if row["kind"] not in AGENT_KINDS:
            row["agent_id"] = None
        elif not row["agent_id"]:
            # A task agent's own session that is given none is that of a new one, of its id
            # and name: made with it, or not at all.
            row["agent_id"] = row["id"]
            conn.execute(
                "INSERT INTO agents (id, lanlan_name, name, session_id, created_at) VALUES (?, ?, ?, ?, ?)",
                (row["id"], row["lanlan_name"], row["name"], row["id"], row["created_at"]),
            )
        columns = ", ".join(_SESSION_COLUMNS)
        marks = ", ".join("?" for _ in _SESSION_COLUMNS)
        conn.execute(f"INSERT INTO sessions ({columns}) VALUES ({marks})", [row[name] for name in _SESSION_COLUMNS])
        self._session_changed(conn, row["id"], "created")
        session = _session(conn.execute("SELECT * FROM sessions WHERE id = ?", (row["id"],)).fetchone())
        assert session is not None
        return session

    async def create_session(self, **values: Any) -> Session:
        """Make a session. ``name`` is what it is to be called; a name that is taken gets a number.

        ``values`` are columns of ``Session``. Of its card: ``preset``
        (its kind's when left out, ``PRESET_OF_KIND``), ``title``, ``duty``
        and ``summary``, each cut to its cap, and ``title_by``, ``duty_by``
        and ``summary_by`` (``CARD_AUTHORS``), which say who wrote the line
        and are ``"creator"`` for a line given without one. A line the
        user wrote (``"user"``) is not written over by a review or by the
        session later (``write_card``), also one the user left empty.
        """
        # (Which task agent it is a session of is not for a caller to say: one of a kind that
        # has one is made with its own, and only a recall gives one a session more.)
        unknown = set(values) - _SESSION_GIVEN
        if unknown:
            raise ValueError(f"unknown session fields: {sorted(unknown)}")
        return await self.run(lambda conn: self._insert_session(conn, values))

    async def get_session(self, session_id: str | None) -> Session | None:
        if not session_id:
            return None
        return await self.run(
            lambda conn: _session(conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone())
        )

    async def get_sessions(self, session_ids: Iterable[str]) -> dict[str, Session]:
        """Return the sessions of these ids that are on record, by id; read at once, for a page that lists many."""
        wanted = sorted({str(item) for item in session_ids if item})

        def read(conn: sqlite3.Connection) -> dict[str, Session]:
            found: dict[str, Session] = {}
            # As many at a time as one statement takes, with room to spare.
            for start in range(0, len(wanted), 500):
                part = wanted[start : start + 500]
                marks = ", ".join("?" for _ in part)
                for row in conn.execute(f"SELECT * FROM sessions WHERE id IN ({marks})", part).fetchall():
                    session = _session(row)
                    if session is not None:
                        found[session.id] = session
            return found

        if not wanted:
            return {}
        return await self.run(read)

    async def usage_in_hand(
        self, session_id: str
    ) -> tuple[Session, Commission | None, Commission | None, UsageStanding | None] | None:
        """Return a session, the commission it has in hand, its latest, and what the work in hand used; one read.

        ``(session, held, latest, standing)``; None for an unknown session.
        ``held`` is the one a board shows it at (``board_rows``): of those
        under way in it (``UNDER_WAY_STATUSES``), one at work or waiting for
        the user before one that rests, and that before one that waits for
        its turn; the oldest of several. None when nothing is under way.
        ``latest`` is ``held``, or else the commission worked on in it last.
        ``standing`` is ``usage_standing`` of ``held``. All in one
        transaction: what it has in hand and what that used are of one moment.
        """

        def turn(item: Commission) -> int:
            if item.status == "queued":
                return 2
            return 1 if item.resting else 0

        def work(
            conn: sqlite3.Connection,
        ) -> tuple[Session, Commission | None, Commission | None, UsageStanding | None] | None:
            session = _session(conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone())
            if session is None:
                return None
            under_way = self._select(conn, session_id=session_id, statuses=tuple(UNDER_WAY_STATUSES), oldest_first=True)
            held = min(under_way, key=turn) if under_way else None
            latest = held
            if latest is None:
                last = self._select(conn, session_id=session_id, limit=1)
                latest = last[0] if last else None
            standing = None
            if held is not None:
                root = _commission(self._root(conn, held.id))
                if root is not None:
                    standing = UsageStanding(
                        root.id,
                        root.tokens,
                        root.usage_allowed,
                        bool(root.usage_refused),
                        held.wind_up_left,
                    )
            return session, held, latest, standing

        return await self.run(work)

    async def project_session(self, lanlan_name: str, project: str, **values: Any) -> tuple[Session, bool]:
        """Return the leader of a project for one character, made now when there is none; and whether it was.

        One the user dismissed is none (``_LEADER_OF``): another is made
        beside it, under a name of its own, and the dismissed one is not
        recalled while that one leads (``recall_agent``).

        A project has one leader for each character at most, to which the
        commissions filed under it come one after the other. Looking and
        making are one transaction, so two commissions of a project that
        are handed over at the same time get the same one. ``values`` are
        for the session that is made.
        """
        # (Not which task agent it is a session of: a leader that is made is its own, as in ``create_session``.)
        unknown = set(values) - _SESSION_GIVEN
        if unknown:
            raise ValueError(f"unknown session fields: {sorted(unknown)}")

        def work(conn: sqlite3.Connection) -> tuple[Session, bool]:
            found = _session(
                conn.execute(
                    _LEADER_OF + "ORDER BY s.created_at DESC, s.rowid DESC LIMIT 1",
                    (lanlan_name, project),
                ).fetchone()
            )
            if found is not None:
                return found, False
            made = {"name": project, **values, "lanlan_name": lanlan_name, "project": project, "kind": "project"}
            return self._insert_session(conn, made), True

        return await self.run(work)

    async def lead_session(self, lanlan_name: str, project: str | None) -> Session | None:
        """Return the leader of a project for one character (``project_session``); None when it has none. Makes none."""
        return await self.run(
            lambda conn: _session(
                conn.execute(
                    _LEADER_OF + "ORDER BY s.created_at DESC, s.rowid DESC LIMIT 1",
                    (lanlan_name, project),
                ).fetchone()
            )
        )

    async def leader_dismissed(self, lanlan_name: str, project: str) -> bool:
        """Whether a project has a leader, for one character, that the user dismissed and did not recall.

        Its session of that kind whose task agent works in it and was
        dismissed. (One that leads again, or another that leads by now,
        is found by ``lead_session``; whoever asks this found none.)
        """
        return await self.run(
            lambda conn: conn.execute(
                "SELECT 1 FROM sessions s JOIN agents a ON a.id = s.agent_id WHERE s.lanlan_name = ? AND s.project = ? "
                "AND s.kind = 'project' AND a.session_id = s.id AND a.dismissed_at IS NOT NULL LIMIT 1",
                (lanlan_name, project),
            ).fetchone()
            is not None
        )

    async def staffing_declined(self, lanlan_name: str, project: str, action: str, *, since: float, member: str = "") -> bool:
        """Whether the user declined a change to who works on a project since ``since`` (``staffing`` events).

        ``action`` is what was asked (``leader``, ``merge``, ...) and
        ``member`` whom it was about, where it was about one. On record
        with the commission the question was asked under, of the same
        character; which project it was about is in the event itself
        (the commission may be filed under it only later, or not at all).
        """

        def work(conn: sqlite3.Connection) -> bool:
            rows = conn.execute(
                "SELECT e.payload FROM events e JOIN commissions c ON c.id = e.commission_id "
                "WHERE e.type = 'staffing' AND e.ts >= ? AND c.lanlan_name = ? ORDER BY e.ts DESC",
                (since, lanlan_name),
            ).fetchall()
            for row in rows:
                said = _load(row["payload"])
                if (
                    said.get("outcome") == "declined"
                    and said.get("action") == action
                    and said.get("project") == project
                    and str(said.get("member") or "") == member
                ):
                    return True
            return False

        return await self.run(work)

    async def staffing_asked(
        self, lanlan_name: str, project: str | None, *, since: float, commission_id: str = "", action: str = ""
    ) -> int:
        """Return how many changes to who works on a project its task agents put to the user since ``since``.

        Those a task agent proposed (``by`` ``session``), allowed or
        declined (``staffing`` events). Of ``commission_id`` alone when
        one is given, and of one ``action`` when one is.
        """

        def work(conn: sqlite3.Connection) -> int:
            where, params = "e.type = 'staffing' AND e.ts >= ? AND c.lanlan_name = ?", [since, lanlan_name]
            if commission_id:
                where += " AND e.commission_id = ?"
                params.append(commission_id)
            rows = conn.execute(
                f"SELECT e.payload FROM events e JOIN commissions c ON c.id = e.commission_id WHERE {where}", params
            ).fetchall()
            found = 0
            for row in rows:
                said = _load(row["payload"])
                if said.get("by") != "session" or said.get("project") != project:
                    continue
                if action and said.get("action") != action:
                    continue
                found += 1
            return found

        return await self.run(work)

    async def leaders(self, lanlan_name: str) -> dict[str, str]:
        """Return the leader of every project that has one for one character: its session's id, by project.

        All of them, however long ago one was in use: a leader is not
        shelved for being out of use (``session_alive``). Not one the
        user dismissed. The one ``lead_session`` returns, for each project.
        """

        def read(conn: sqlite3.Connection) -> dict[str, str]:
            found: dict[str, str] = {}
            for row in conn.execute(
                "SELECT s.id, s.project FROM sessions s LEFT JOIN agents a ON a.id = s.agent_id "
                f"WHERE s.lanlan_name = ? AND s.kind = 'project' AND s.project IS NOT NULL AND {_IN_POST} "
                "ORDER BY s.created_at DESC, s.rowid DESC",
                (lanlan_name,),
            ).fetchall():
                found.setdefault(str(row["project"]), str(row["id"]))
            return found

        return await self.run(read)

    async def settled_slots(self) -> list[tuple[str, str, str]]:
        """Return what sessions were settled on (``role_models.py``): slot, ident and tier, the latest first, each once.

        All of them: they are the few slots of the model panel, whatever
        the number of sessions.
        """
        return await self.run(
            lambda conn: [
                (str(row["model_slot"]), str(row["model_ident"]), str(row["model_tier"]))
                for row in conn.execute(
                    "SELECT model_slot, model_ident, model_tier, MAX(last_active_at) AS last FROM sessions "
                    "WHERE model_slot != '' AND model_ident != '' "
                    "GROUP BY model_slot, model_ident, model_tier ORDER BY last DESC"
                ).fetchall()
            ]
        )

    @staticmethod
    def _set_session(conn: sqlite3.Connection, commission_id: str, session_id: str) -> None:
        """Write which session a commission is worked on in; nothing else of the commission changes."""
        conn.execute("UPDATE commissions SET session_id = ? WHERE id = ?", (session_id, commission_id))
        crow = conn.execute(
            "SELECT origin_trust_tier FROM commissions WHERE id = ?",
            (commission_id,),
        ).fetchone()
        if crow is not None and str(crow["origin_trust_tier"] or "T0") == "T2":
            conn.execute("UPDATE sessions SET space_tainted = 1 WHERE id = ?", (session_id,))

    async def give_session(
        self,
        commission_id: str,
        *,
        kind: str,
        name: Any,
        parent_id: str | None = None,
        preset: str | None = None,
        duty: Any = None,
        seat: str | None = None,
        wanted_runtime: str | None = None,
    ) -> tuple[Commission, Session]:
        """Give a commission the session it is worked on in, and return both.

        ``preset``, ``duty`` (what it takes, the first line of its card,
        put down as written by whoever made it), ``seat`` and
        ``wanted_runtime`` are for a session that is made here; one that is
        there already keeps its own.

        One that has a session keeps it. Otherwise, for ``kind``
        ``"project"``, it gets the session of its project for its
        character (``project_session``), and for the other kinds a session
        of its own. A session that is made here takes the commission's id
        as its own, as every session did when a commission and its session
        were one, so its directory is named as it always was. All in one
        transaction: asked twice at the same time, a commission gets one
        session, and two commissions of a project the same one.
        """
        if kind not in SESSION_KINDS:
            raise ValueError(f"unknown session kind {kind!r}")

        def work(conn: sqlite3.Connection) -> tuple[Commission, Session]:
            commission = _commission(
                conn.execute("SELECT * FROM commissions WHERE id = ?", (commission_id,)).fetchone()
            )
            if commission is None:
                raise ValueError(f"unknown commission {commission_id!r}")
            session = None
            if commission.session_id:
                session = _session(
                    conn.execute("SELECT * FROM sessions WHERE id = ?", (commission.session_id,)).fetchone()
                )
            if session is None and kind == "project" and commission.project:
                session = _session(
                    conn.execute(
                        _LEADER_OF + "ORDER BY s.created_at DESC, s.rowid DESC LIMIT 1",
                        (commission.lanlan_name, commission.project),
                    ).fetchone()
                )
            if session is None:
                # One of that id is there already when the commission lost
                # its session id without losing its session.
                session = _session(conn.execute("SELECT * FROM sessions WHERE id = ?", (commission_id,)).fetchone())
            if session is None:
                session = self._insert_session(
                    conn,
                    {
                        "id": commission_id,
                        "name": name,
                        "lanlan_name": commission.lanlan_name,
                        "kind": kind,
                        "project": commission.project,
                        "parent_id": parent_id,
                        "preset": preset or "",
                        "duty": duty or "",
                        "seat": seat or "",
                        "wanted_runtime": wanted_runtime or "",
                    },
                )
            if commission.session_id != session.id:
                self._set_session(conn, commission_id, session.id)
                commission = _commission(
                    conn.execute("SELECT * FROM commissions WHERE id = ?", (commission_id,)).fetchone()
                )
                assert commission is not None
            return commission, session

        return await self.run(work)

    async def members(self, lanlan_name: str, project: str) -> list[Session]:
        """Return the members of a project for one character (kind ``line``), the one last in use first."""
        return await self.run(
            lambda conn: [
                item
                for item in (
                    _session(row)
                    for row in conn.execute(
                        "SELECT * FROM sessions WHERE lanlan_name = ? AND project = ? AND kind = 'line' "
                        "ORDER BY last_active_at DESC, rowid DESC",
                        (lanlan_name, project),
                    ).fetchall()
                )
                if item is not None
            ]
        )

    async def member_name(self, lanlan_name: str, project: str, wanted: str) -> str:
        """Return a name for a new member of a project that none of its members has: ``wanted``, or that with a number.

        A leader names the member it hands a commission to, and reads the
        names in what it is told of the project: two of one name could
        not be told apart there. (Members that were sessions of their
        own before keep the names they had.)
        """
        taken = {member.name for member in await self.members(lanlan_name, project)}
        name, number = wanted, 1
        while name in taken:
            number += 1
            name = f"{wanted} {number}"
        return name

    async def came_up(self, session_ids: Iterable[str], *, skip: str = "") -> dict[str, int]:
        """Return how often the matter of each of these sessions came up: by session, those with none left out.

        The commissions of hers that are over in it and were filed as new
        or as the same job once more (``relation``; one filed before
        there was such a thing counts as new unless it followed another
        up, ``continues``), whatever came between:
        counted over all of them, not over the few latest that are read
        for what a session is about. ``skip`` is a commission left out
        (the one being placed).
        """
        wanted = [str(item) for item in session_ids]
        if not wanted:
            return {}

        def work(conn: sqlite3.Connection) -> dict[str, int]:
            marks = ",".join("?" for _ in wanted)
            rows = conn.execute(
                "SELECT session_id, COUNT(*) AS times FROM commissions "
                f"WHERE session_id IN ({marks}) AND parent_id IS NULL AND id != ? "
                "AND status IN ('done', 'blocked', 'failed') "
                "AND (relation IN ('new', 'recurrence') OR ((relation IS NULL OR relation = '') "
                "AND (continues IS NULL OR continues = ''))) GROUP BY session_id",
                (*wanted, skip),
            ).fetchall()
            return {str(row["session_id"]): int(row["times"]) for row in rows}

        return await self.run(work)

    async def under_way_in(self, session_ids: Iterable[str], *, skip: str = "") -> set[str]:
        """Return those of these sessions in which a commission of hers is under way, however long ago it was filed.

        Asked of all their commissions, as ``session_alive`` asks: the
        few latest that are read for what a session is about may all be
        over while an earlier one still waits. ``skip`` is a commission
        left out (the one being placed).
        """
        wanted = [str(item) for item in session_ids]
        if not wanted:
            return set()

        def work(conn: sqlite3.Connection) -> set[str]:
            marks = ",".join("?" for _ in wanted)
            states = ",".join("?" for _ in UNDER_WAY_STATUSES)
            rows = conn.execute(
                "SELECT DISTINCT session_id FROM commissions "
                f"WHERE session_id IN ({marks}) AND parent_id IS NULL AND id != ? AND status IN ({states})",
                (*wanted, skip, *UNDER_WAY_STATUSES),
            ).fetchall()
            return {str(row["session_id"]) for row in rows}

        return await self.run(work)

    async def adopt(self, session_ids: Iterable[str], project: str) -> list[Session]:
        """Make sessions of one commission (kind ``single``) members of a project; returns those that were.

        Where each works, what was said in it and its card stay as they
        are: only whose it is changes, and one that has a directory is
        put down as working in its own (``seat``), which stays when the
        project is given another. Its commissions that belong to no
        project are the project's with it, so that one of them taken up
        again, or followed up, is told the project's rules. One that is a
        project's already, or is no session of one commission, is left
        alone. One transaction: all of them, or none.
        """
        from nekopower.host.paths import DEFAULT_PROJECT

        wanted = [str(item) for item in session_ids]

        def work(conn: sqlite3.Connection) -> list[Session]:
            made: list[Session] = []
            for session_id in wanted:
                done = conn.execute(
                    "UPDATE sessions SET kind = 'line', project = ?, "
                    "seat = CASE WHEN workdir IS NULL OR workdir = '' THEN seat ELSE 'own' END "
                    "WHERE id = ? AND kind = 'single' AND (project IS NULL OR project = '' OR project = ?)",
                    (project, session_id, DEFAULT_PROJECT),
                )
                if done.rowcount:
                    self._session_changed(conn, session_id, "project")
                    theirs = [
                        str(row["id"])
                        for row in conn.execute(
                            "SELECT id FROM commissions WHERE session_id = ? "
                            "AND (project IS NULL OR project = '' OR project = ?)",
                            (session_id, DEFAULT_PROJECT),
                        ).fetchall()
                    ]
                    conn.execute(
                        "UPDATE commissions SET project = ? WHERE session_id = ? "
                        "AND (project IS NULL OR project = '' OR project = ?)",
                        (project, session_id, DEFAULT_PROJECT),
                    )
                    for commission_id in theirs:
                        # Noted with each, as where one is filed under a project: whoever read
                        # what happened and passed over it finds this after where it read up to.
                        self._event(conn, commission_id, "filed_under_project", {"project": project})
                    found = _session(conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone())
                    if found is not None:
                        made.append(found)
            return made

        return await self.run(work)

    async def handed_work(self, session_id: str, *, limit: int) -> list[tuple[Commission, int]]:
        """Return the commissions a leader handed over, or that went to a member beside it, that are over and that it was not told of yet, the most recent first.

        Each with which ending this is: the number of the event that
        wrote its status last, which is what ``told_to_leader`` says it
        told of (``ending``).

        Done, stuck, failed or stopped by the user, with what came of
        them. One the leader was told of has a ``told_to_leader`` event: a
        name of its own, so that one a copy of the member's session then
        worked on, of which that session was told (``told_to_session``,
        ``forked_work``), is still one the leader is to hear of. Told of
        how it ended: the event says which ending it told of, by that
        event's number and not by a time (two endings may bear the same
        time, and a clock may be set back), and one that got stuck, was
        taken up again and ended anew is told once more, also where it
        ended anew between the leader being told and that being put on
        record. All it handed
        over are looked through, the latest first, until ``limit`` are
        found: however many it was told of since, an earlier one it was
        not told of is still found.
        """

        def work(conn: sqlite3.Connection) -> list[tuple[Commission, int]]:
            rows = conn.execute(
                "SELECT commissions.*, (SELECT payload FROM events WHERE events.commission_id = commissions.id "
                "AND events.type = 'told_to_leader' ORDER BY seq DESC LIMIT 1) AS told_of, "
                "(SELECT COALESCE(MAX(seq), 0) FROM events WHERE events.commission_id = commissions.id "
                "AND events.type = 'status') AS ending FROM commissions "
                "WHERE (handed_by = ? OR beside_leader = ?) AND status IN ('done', 'blocked', 'failed', 'cancelled') "
                "ORDER BY updated_at DESC",
                (session_id, session_id),
            )
            found: list[tuple[Commission, int]] = []
            for row in rows:
                item = _commission(row)
                if item is None:
                    continue
                ending = int(row["ending"])
                if row["told_of"] is not None:
                    of = _load(row["told_of"]).get("ending")
                    # (One that says no ending told of it as it stood when it was written.)
                    if not isinstance(of, int) or of >= ending:
                        continue
                found.append((item, ending))
                if len(found) >= limit:
                    break
            return found

        return await self.run(work)

    async def move_project(
        self, project: str, workdir: str, *, moves: Callable[[str, str | None], bool] | None = None
    ) -> dict[str, str | None] | None:
        """Write where a project's own sessions work, unless something is under way in it.

        Returns where each of them worked before (by session), for
        putting it back with ``restore_project``; None when nothing was
        written because something is under way.

        Looked at and written in one transaction, for the sessions of
        every character: a commission that begins a moment later finds
        the new directory, and one that began a moment earlier keeps
        the directory from being changed under it. Under way: a
        session of the project open with a run, waiting or being
        summed up, or a commission of it queued, at work or waiting.
        The sessions task agents started, and copies, work where they
        were sent and are left as they are. The project's leader moves
        with it. A member does when ``moves`` says so, given its id and
        where it works: one that works where the project did does, one
        that was a session of its own before it became the project's
        keeps its directory (``NekoPowerHost`` tells which is which; one
        on record as such, ``seat`` ``own``, is never asked about).
        Without ``moves`` no member is moved. Under way as well: a git
        worktree of the project that holds work not landed in its
        directory yet (``TREE_STATES_PENDING``): it is landed where it
        was made from.
        """

        def work(conn: sqlite3.Connection) -> dict[str, str | None] | None:
            rows = conn.execute(
                "SELECT id, kind, status, workdir, seat FROM sessions WHERE project = ?", (project,)
            ).fetchall()
            if any(row["status"] in ("running", "waiting", "compacting") for row in rows):
                return None
            if self._trees_pending(conn, project):
                return None
            ids = [row["id"] for row in rows]
            theirs = f" OR session_id IN ({', '.join('?' for _ in ids)})" if ids else ""
            under_way = conn.execute(
                "SELECT 1 FROM commissions WHERE status IN ('queued', 'working', 'waiting_user') "
                f"AND (project = ?{theirs}) LIMIT 1",
                (project, *ids),
            ).fetchone()
            if under_way is not None:
                return None
            moved = [
                row
                for row in rows
                if row["kind"] == "project"
                or (
                    row["kind"] == "line"
                    and row["seat"] != "own"
                    and moves is not None
                    and moves(row["id"], row["workdir"])
                )
            ]
            for row in moved:
                conn.execute("UPDATE sessions SET workdir = ? WHERE id = ?", (workdir, row["id"]))
                self._session_changed(conn, row["id"], "workdir")
            return {row["id"]: row["workdir"] for row in moved}

        return await self.run(work)

    async def restore_project(self, before: dict[str, str | None], workdir: str) -> tuple[str, ...]:
        """Put back where sessions worked, as ``move_project`` returned it; returns the sessions left as they are.

        Only those that still say ``workdir``, and not one in which
        something began since: it began in ``workdir`` and goes on
        there. Looked at and written in one transaction, as in
        ``move_project``.
        """

        def work(conn: sqlite3.Connection) -> tuple[str, ...]:
            left: list[str] = []
            for session_id, was in before.items():
                row = conn.execute(
                    "SELECT status FROM sessions WHERE id = ? AND workdir = ?", (session_id, workdir)
                ).fetchone()
                if row is None:
                    continue
                under_way = row["status"] in ("running", "waiting", "compacting") or conn.execute(
                    "SELECT 1 FROM commissions WHERE session_id = ? "
                    "AND status IN ('queued', 'working', 'waiting_user') LIMIT 1",
                    (session_id,),
                ).fetchone() is not None
                if under_way:
                    left.append(session_id)
                    continue
                conn.execute("UPDATE sessions SET workdir = ? WHERE id = ?", (was, session_id))
                self._session_changed(conn, session_id, "workdir")
            return tuple(left)

        return await self.run(work)

    async def update_session(self, session_id: str, **values: Any) -> Session | None:
        """Write columns of a session; ``active=True`` also notes that it was in use just now."""
        touched = bool(values.pop("active", False))
        unknown = set(values) - _SESSION_UPDATABLE
        if unknown:
            raise ValueError(f"session fields that cannot be updated: {sorted(unknown)}")
        if "status" in values and values["status"] not in SESSION_STATUSES:
            raise ValueError(f"unknown session status {values['status']!r}")
        if "seat" in values and values["seat"] not in SEATS:
            raise ValueError(f"unknown seat of a session {values['seat']!r}")

        def work(conn: sqlite3.Connection) -> Session | None:
            changes = dict(values)
            if touched:
                changes["last_active_at"] = self._clock()
            if "name" in changes:
                current = conn.execute("SELECT lanlan_name, name FROM sessions WHERE id = ?", (session_id,)).fetchone()
                if current is not None and current["name"] != changes["name"]:
                    changes["name"] = self._free_name(conn, current["lanlan_name"], changes["name"])
            if changes:
                assignments = ", ".join(f"{name} = ?" for name in changes)
                conn.execute(f"UPDATE sessions SET {assignments} WHERE id = ?", [*changes.values(), session_id])
                shown = sorted(set(changes) & _ledger_facade.SHOWN_SESSION_COLUMNS)
                if shown:
                    self._session_changed(conn, session_id, *shown)
            return _session(conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone())

        return await self.run(work)

    async def note_shown_changed(self, session_ids: Iterable[str], what: str) -> None:
        """Put on record that sessions are shown otherwise by something that is not in their rows (the name of an account)."""
        ids = list(session_ids)

        def work(conn: sqlite3.Connection) -> None:
            for session_id in ids:
                self._session_changed(conn, session_id, what)

        if ids:
            await self.run(work)

    async def set_read_cursor(self, session_id: str, cursor: int) -> bool:
        """Put on record that the user read a session's journal as far as ``cursor``; False for a session not on record.

        Only further than before, and no further than ``events`` goes: a
        page that read less (another window, an answer that came late) does
        not take it back. A change is a change of the session's row
        (``_session_changed``).
        """

        def work(conn: sqlite3.Connection) -> bool:
            row = conn.execute("SELECT read_cursor FROM sessions WHERE id = ?", (session_id,)).fetchone()
            if row is None:
                return False
            top = int(conn.execute("SELECT COALESCE(MAX(rowid), 0) FROM events").fetchone()[0])
            wanted = max(0, min(int(cursor), top))
            if wanted > int(row["read_cursor"] or 0):
                conn.execute("UPDATE sessions SET read_cursor = ? WHERE id = ?", (wanted, session_id))
                self._session_changed(conn, session_id, "read")
            return True

        return await self.run(work)

    async def note_project(self, session_id: str, project: str | None) -> None:
        """Write the project a session works for, where it has none of its own on record.

        For whoever read the session a while before it writes (a start):
        a session of one commission may have been made a project's
        member in between (``adopt``), and what was read before that is
        not written over it. Looked at and written in one statement.
        """
        from nekopower.host.paths import DEFAULT_PROJECT

        if not project:
            return
        def work(conn: sqlite3.Connection) -> None:
            done = conn.execute(
                "UPDATE sessions SET project = ? WHERE id = ? AND (project IS NULL OR project = '' OR project = ?)",
                (project, session_id, DEFAULT_PROJECT),
            )
            if done.rowcount:
                self._session_changed(conn, session_id, "project")

        await self.run(work)

    # -- git worktrees ----------------------------------------------------

    @staticmethod
    def _trees_pending(conn: sqlite3.Connection, project: str) -> bool:
        """Whether a project has a git worktree that holds work not landed in its directory yet."""
        marks = ", ".join("?" for _ in TREE_STATES_PENDING)
        return (
            conn.execute(
                f"SELECT 1 FROM worktrees WHERE project = ? AND state IN ({marks}) LIMIT 1",
                (project, *sorted(TREE_STATES_PENDING)),
            ).fetchone()
            is not None
        )

    async def trees_pending(self, project: str) -> bool:
        """Whether a project has a git worktree that holds work not landed in its directory yet (``TREE_STATES_PENDING``)."""
        return await self.run(lambda conn: self._trees_pending(conn, project))

    async def add_tree(self, *, seat: str | None = None, **values: Any) -> Tree:
        """Put a git worktree on record and return its row; raises for one whose id is on record already.

        ``values`` are columns of ``Tree``; ``id``, ``project_dir``,
        ``path`` and ``workdir`` are needed, the state is ``making``
        unless one is given. With ``seat``, only for a session that
        still has that seat (``SeatChanged`` otherwise), looked at in the
        transaction that writes the row: whoever makes a worktree for a
        session read its seat a while before, and a session given a
        preset that cannot change files meanwhile (``change_preset``,
        which looks for its worktrees in a transaction of its own) is
        to have none made after that.
        """
        unknown = set(values) - set(_TREE_COLUMNS)
        if unknown:
            raise ValueError(f"unknown worktree fields: {sorted(unknown)}")
        for needed in ("id", "project_dir", "path", "workdir"):
            if not values.get(needed):
                raise ValueError(f"a worktree on record has its {needed}")

        def work(conn: sqlite3.Connection) -> Tree:
            now = self._clock()
            row: dict[str, Any] = {
                "session_id": None, "commission_id": None, "lanlan_name": "", "project": None, "repo_root": "",
                "token": "",
                "state": "making", "rounds": 0, "checks": 0, "conflicts": (), "reason": "",
                "created_at": now, "updated_at": now,
                "pr_remote": "", "pr_base_branch": "", "pr_repository": "", "pr_url": "", "pr_optional": 0,
                "pr_auto_repair": 0, "pr_last_auto_repair_head": "",
            }
            row.update(values)
            if row["state"] not in TREE_STATES:
                raise ValueError(f"unknown state of a worktree {row['state']!r}")
            if seat is not None:
                # (One that is not on record has no seat to have lost.)
                whose = conn.execute("SELECT seat FROM sessions WHERE id = ?", (row["session_id"],)).fetchone()
                if whose is not None and whose["seat"] != seat:
                    raise SeatChanged(f"the session a worktree is made for has no longer the seat {seat!r}")
            row["conflicts"] = json.dumps([str(item) for item in row["conflicts"]], ensure_ascii=False)
            columns = ", ".join(_TREE_COLUMNS)
            marks = ", ".join("?" for _ in _TREE_COLUMNS)
            try:
                conn.execute(f"INSERT INTO worktrees ({columns}) VALUES ({marks})", [row[name] for name in _TREE_COLUMNS])
            except _ledger_facade.sqlite3.IntegrityError:
                raise ValueError(f"a worktree named {row['id']!r} is on record already") from None
            made = _tree(conn.execute("SELECT * FROM worktrees WHERE id = ?", (row["id"],)).fetchone())
            assert made is not None
            return made

        return await self.run(work)

    async def get_tree(self, tree_id: str | None) -> Tree | None:
        if not tree_id:
            return None
        return await self.run(lambda conn: _tree(conn.execute("SELECT * FROM worktrees WHERE id = ?", (tree_id,)).fetchone()))

    async def trees(
        self,
        *,
        project: str | None = None,
        lanlan_name: str | None = None,
        session_id: str | None = None,
        commission_id: str | None = None,
        states: Iterable[str] | None = None,
    ) -> list[Tree]:
        """Return the git worktrees on record that fit what is named, the oldest first."""
        wanted = None if states is None else [str(item) for item in states]

        def read(conn: sqlite3.Connection) -> list[Tree]:
            where: list[str] = []
            params: list[Any] = []
            for column, value in (
                ("project", project), ("lanlan_name", lanlan_name), ("session_id", session_id),
                ("commission_id", commission_id),
            ):
                if value is not None:
                    where.append(f"{column} = ?")
                    params.append(value)
            if wanted is not None:
                if not wanted:
                    return []
                where.append(f"state IN ({', '.join('?' for _ in wanted)})")
                params.extend(wanted)
            sql = "SELECT * FROM worktrees" + (f" WHERE {' AND '.join(where)}" if where else "")
            rows = conn.execute(f"{sql} ORDER BY created_at, rowid", params).fetchall()
            return [item for item in (_tree(row) for row in rows) if item is not None]

        return await self.run(read)

    async def update_tree(
        self, tree_id: str, *, was: Iterable[str] | None = None, still: dict[str, Any] | None = None, **values: Any,
    ) -> Tree | None:
        """Write columns of a git worktree's row and return it; None when it is not on record.

        With ``was``, only one that stands in one of those states is
        written, and with ``still``, only one whose columns hold those
        values (looked at and written in one transaction): None when it
        stands otherwise by now.
        """
        unknown = (set(values) | set(still or ())) - _TREE_UPDATABLE
        if unknown:
            raise ValueError(f"worktree fields that cannot be updated: {sorted(unknown)}")
        if "state" in values and values["state"] not in TREE_STATES:
            raise ValueError(f"unknown state of a worktree {values['state']!r}")
        expected = None if was is None else {str(item) for item in was}

        def work(conn: sqlite3.Connection) -> Tree | None:
            current = _tree(conn.execute("SELECT * FROM worktrees WHERE id = ?", (tree_id,)).fetchone())
            if current is None or (expected is not None and current.state not in expected):
                return None
            if still and any(getattr(current, name) != value for name, value in still.items()):
                return None
            changes = dict(values)
            if "conflicts" in changes:
                changes["conflicts"] = json.dumps([str(item) for item in changes["conflicts"]], ensure_ascii=False)
            changes["updated_at"] = self._clock()
            assignments = ", ".join(f"{name} = ?" for name in changes)
            conn.execute(f"UPDATE worktrees SET {assignments} WHERE id = ?", [*changes.values(), tree_id])
            return _tree(conn.execute("SELECT * FROM worktrees WHERE id = ?", (tree_id,)).fetchone())

        return await self.run(work)

    async def record_pr_auto_repair_head(self, tree: Tree, head: str) -> None:
        """Record a consumed head if this task is still tracking the same PR from the same prior head."""
        await self.run(lambda conn: conn.execute(
            "UPDATE worktrees SET pr_last_auto_repair_head = ? "
            "WHERE id = ? AND commission_id = ? AND pr_url = ? AND pr_last_auto_repair_head = ?",
            (head, tree.id, tree.commission_id, tree.pr_url, tree.pr_last_auto_repair_head),
        ))

    async def record_pr_reason(self, tree: Tree, reason: str) -> bool:
        """Note why a tracked pull request needs work, or that it no longer does; False when its row was written since ``tree`` was read."""
        return await self.run(lambda conn: conn.execute(
            "UPDATE worktrees SET reason = ?, updated_at = ? "
            "WHERE id = ? AND state = ? AND pr_url = ? AND reason = ? AND updated_at = ?",
            (reason, self._clock(), tree.id, TREE_WAITING_FOR_PR, tree.pr_url, tree.reason, tree.updated_at),
        ).rowcount > 0)

    async def record_project_pr(self, tree: Tree, pr_url: str, *, interrupted_start: bool = False) -> None:
        """Track a delivered project PR and park its interrupted task in the same transaction."""
        only_from = frozenset({"failed", "queued", "working"} if interrupted_start else {"failed", "queued"})

        def work(conn: sqlite3.Connection) -> Transition | None:
            saved = conn.execute(
                "UPDATE worktrees SET state = ?, reason = '', pr_url = ?, updated_at = ?, "
                "pr_auto_repair = CASE WHEN pr_url = ? THEN pr_auto_repair ELSE 0 END, "
                "pr_last_auto_repair_head = CASE WHEN pr_url = ? THEN pr_last_auto_repair_head ELSE '' END "
                "WHERE id = ? AND state = ? AND updated_at = ? AND pr_repository <> ''",
                (
                    TREE_WAITING_FOR_PR, pr_url, self._clock(), pr_url, pr_url,
                    tree.id, tree.state, tree.updated_at,
                ),
            )
            if not saved.rowcount or tree.commission_id is None:
                return None
            current = conn.execute("SELECT workdir FROM commissions WHERE id = ?", (tree.commission_id,)).fetchone()
            if current is None or not _ledger_facade.same_directory(current["workdir"], tree.workdir):
                return None
            return self._transition(
                conn, tree.commission_id, "blocked", "its project pull request is under review",
                {}, only_from=only_from, waiting_for_project_pr=True,
            )

        result = await self.run(work)
        if result is not None and result.applied:
            self._notify(result.commission, result.previous)

    async def drop_tree(self, tree_id: str) -> bool:
        """Take a git worktree off the record; returns whether it was there."""
        return await self.run(
            lambda conn: conn.execute("DELETE FROM worktrees WHERE id = ?", (tree_id,)).rowcount > 0
        )

    async def change_preset(
        self, session_id: str, preset: str, *, by: str, was: str | None = None, seat: str | None = None,
        without_trees: bool = False, model: dict[str, Any] | None = None, model_set: str | None = None,
    ) -> tuple[Session | None, str, str | None]:
        """Change the preset of a session and put the change on record.

        Returns the session, the preset it had, and the commission the
        change is on record with.

        For a member of a project and a session of one commission
        (``PRESET_CHANGED_KINDS``): raises ``ValueError("not_changeable")``
        for any other, ``ValueError("ended")`` for a session its task
        agent works in no longer or was dismissed from (with nothing
        under way in it), and ``ValueError("changed_meanwhile")`` when
        ``was`` is given and is not the preset it has by now (whoever
        asks looked at the session a while before, and what it found
        allowed is of that preset), or ``model_set`` is given and is
        not what the user set its model to by now (``model`` was chosen
        by that). ``seat`` is written with it when
        given. ``by`` says who changes it (``PRESET_CHANGERS``). With
        ``without_trees``, raises ``ValueError("tree_not_landed")`` while
        a git worktree of the session holds work that is not landed
        (``TREE_STATES_PENDING``, one that is being made included):
        looked for in this transaction, so that none is put on record
        between a look and the write (``add_tree`` with ``seat``).

        What its task agent last knew itself as
        (``Session.preset_told``) is a start's to write, and is left as
        it is here: a start that is under way, which read the preset
        before this, writes what it opened the session as, and the start
        after it sees that this is another. Only where a session was
        started before and nothing is on record (a build before this
        one kept none) is the preset it had put down, so that its task
        agent is told of the change like any other.

        The change is an event of a commission of the session, as every
        event is one of a commission: the one its task agent is at, else
        one that waits for its turn there, else the last one filed in
        it. A session no commission was ever worked on in has none, and
        nothing is recorded but the preset: the third value is None then. Looked at and written in one transaction;
        (None, "", None) for a session that is not on record, and the
        session as it stands with nothing written when it has the
        preset already.
        """
        if by not in PRESET_CHANGERS:
            raise ValueError(f"unknown changer of a preset {by!r}")
        if not isinstance(preset, str) or not preset or preset != preset.strip() or len(preset) > _PRESET_NAME_MAX:
            raise ValueError(f"a preset is named by a short word, not {preset!r}")
        if seat is not None and seat not in SEATS:
            raise ValueError(f"unknown seat of a session {seat!r}")
        # Which model it is sent to as that preset (the columns ``keep_model`` writes), written
        # with the preset: whoever reads the row reads the preset and the model of one and the
        # same, and never the one it was given with the model of the one it had.
        sent_to = dict(model or {})
        unknown = set(sent_to) - {*_MODEL_TEXT_COLUMNS, "model_free"}
        if unknown:
            raise ValueError(f"not the columns of a session's model: {sorted(unknown)}")

        def work(conn: sqlite3.Connection) -> tuple[Session | None, str, str | None]:
            current = _session(conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone())
            if current is None:
                return None, "", None
            if current.kind not in PRESET_CHANGED_KINDS:
                raise ValueError("not_changeable")
            agent = _agent(conn.execute("SELECT * FROM agents WHERE id = ?", (current.agent_id,)).fetchone())
            if agent is not None and (
                agent.session_id != current.id
                or (agent.dismissed_at is not None and not self._under_way_in(conn, current.id))
            ):
                # Its task agent works in another session by now, or was dismissed: looked at
                # here, with the write, whatever whoever asks read a while before.
                raise ValueError("ended")
            if was is not None and current.preset != was:
                raise ValueError("changed_meanwhile")
            if current.preset == preset:
                return current, current.preset, None
            if model_set is not None and current.model_set != model_set:
                # The model it is sent to was chosen by whether the user set one for it, as
                # whoever asks read that a while before: set or taken away since, what was
                # chosen is the model of neither.
                raise ValueError("changed_meanwhile")
            if without_trees:
                marks = ", ".join("?" for _ in TREE_STATES_PENDING)
                if conn.execute(
                    f"SELECT 1 FROM worktrees WHERE session_id = ? AND state IN ({marks}) LIMIT 1",
                    (session_id, *sorted(TREE_STATES_PENDING)),
                ).fetchone():
                    raise ValueError("tree_not_landed")
            changes: dict[str, Any] = {"preset": preset, **sent_to}
            if seat is not None:
                changes["seat"] = seat
            if not current.preset_told and current.session_dir:
                # Started before, with nothing on record of what as (by a build that kept none,
                # or by a start that is under way and has not said yet): as the preset it had.
                # A start that is under way says what it opened it as, over this.
                changes["preset_told"] = current.preset
            if (
                current.session_dir
                and current.model_ident
                and not current.model_was
                and sent_to.get("model_ident") not in (None, current.model_ident)
            ):
                # Its task agent ran where its row says, and the row says another from here on:
                # where it ran is kept until a start sends it there (``model_ran``). (What is
                # kept already is where it ran: nothing has started it since.)
                changes["model_was"] = current.model_ident
            assignments = ", ".join(f"{name} = ?" for name in changes)
            conn.execute(f"UPDATE sessions SET {assignments} WHERE id = ?", [*changes.values(), session_id])
            self._session_changed(conn, session_id, "preset")
            # The one its task agent is at (at work, or waiting for the user) before one that
            # waits for its turn, and either before one that is over; the last filed of those.
            # (One that rests is not what its task agent is at: it holds no session meanwhile.)
            on = conn.execute(
                "SELECT id FROM commissions WHERE session_id = ? ORDER BY "
                "CASE WHEN status = 'waiting_user' OR (status = 'working' AND resting_since IS NULL) THEN 0 "
                f"WHEN status IN ({_ENDED_MARKS}) THEN 2 ELSE 1 END, created_at DESC, rowid DESC LIMIT 1",
                (session_id, *sorted(ENDED_STATUSES)),
            ).fetchone()
            if on is not None:
                self._event(
                    conn, on["id"], "duty_changed", {"session": session_id, "from": current.preset, "to": preset, "by": by}
                )
            # With its task agent as well, which has it on record whether or not a commission
            # was ever worked on in the session.
            self._agent_event(
                conn, current.agent_id, session_id, "duty_changed", {"from": current.preset, "to": preset, "by": by}
            )
            kept = _session(conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone())
            return kept, current.preset, on["id"] if on is not None else None

        return await self.run(work)

    async def keep_model(self, session_id: str, preset: str, *, model_set: str = "", **columns: Any) -> bool:
        """Write which model a session is sent to, as it was chosen for ``preset``; returns whether it was written.

        ``columns`` are those that say so (``role_models.Choice.columns``).
        Only while the session has that preset: whoever chose a model
        read the preset a while before, and one chosen for a preset the
        session has no longer is not written over what was settled for
        the one it has (``change_preset``, and the model settled anew
        with it). And only while the user has set it to what it was
        chosen by (``model_set``: the slot the user set it to as it was
        read, "" for none): one chosen before the user set another, or
        took the setting away, is not written over that
        (``set_model``). Looked at and written in one statement.
        """
        allowed = {*_MODEL_TEXT_COLUMNS, "model_free"}
        unknown = set(columns) - allowed
        if unknown or not columns:
            raise ValueError(f"not the columns of a session's model: {sorted(unknown) or 'none given'}")
        assignments = ", ".join(f"{name} = ?" for name in columns)

        def work(conn: sqlite3.Connection) -> bool:
            done = conn.execute(
                f"UPDATE sessions SET {assignments} WHERE id = ? AND preset = ? AND model_set = ?",
                [*columns.values(), session_id, preset, model_set],
            )
            if done.rowcount > 0:
                self._session_changed(conn, session_id, "model")
            return done.rowcount > 0

        return await self.run(work)

    async def set_model(
        self, session_id: str, slot: str, *, was: str | None = None, by: str = "user", preset: str | None = None, **columns: Any
    ) -> tuple[Session | None, str]:
        """Set which model one task agent is sent to, or take that away; returns its session and what was set before.

        ``slot`` is the slot of the model panel the user set it to, ""
        for none: it goes by its preset again. ``columns`` are what its
        row says it is sent to from here on (``role_models.Choice.columns``):
        the slot's model, or its preset's where the setting is taken
        away; none given leaves the row's as they are (no model could
        be told just now). A run under way goes on with the model it
        was opened with; where its task agent last ran is kept until a
        start sends it to the new one (``model_was``, as in
        ``change_preset``).

        For a task agent that lasts (``AGENT_KINDS``), by the session
        it works in: raises ``ValueError("not_settable")`` for any
        other kind, ``ValueError("ended")`` for a session its task
        agent works in no longer or was dismissed from (with nothing
        under way in it), and ``ValueError("changed_meanwhile")`` when
        ``was`` is given and is not what is set by now, or ``preset``
        is given and is not the preset it has by now (the columns of
        one whose setting is taken away were chosen by that). Looked at
        and written in one transaction; on record with the task agent
        (``agent_events``). ``(None, "")`` for a session that is not
        on record; one set to ``slot`` already is returned as it stands.
        """
        if by not in PRESET_CHANGERS:
            raise ValueError(f"unknown setter of a task agent's model {by!r}")
        if not isinstance(slot, str) or slot != slot.strip():
            raise ValueError(f"a model slot is named by its id, not {slot!r}")
        unknown = set(columns) - {*_MODEL_TEXT_COLUMNS, "model_free"}
        if unknown:
            raise ValueError(f"not the columns of a session's model: {sorted(unknown)}")

        def work(conn: sqlite3.Connection) -> tuple[Session | None, str]:
            current = _session(conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone())
            if current is None:
                return None, ""
            if current.kind not in AGENT_KINDS:
                raise ValueError("not_settable")
            agent = _agent(conn.execute("SELECT * FROM agents WHERE id = ?", (current.agent_id,)).fetchone())
            if agent is None:
                raise ValueError("not_settable")
            if agent.session_id != current.id or (
                agent.dismissed_at is not None and not self._under_way_in(conn, current.id)
            ):
                raise ValueError("ended")
            if was is not None and current.model_set != was:
                raise ValueError("changed_meanwhile")
            if current.model_set == slot:
                sent_to = columns.get("model_ident")
                again: dict[str, Any] = {
                    name: value for name, value in columns.items() if getattr(current, name) != value
                }
                if slot and sent_to and again:
                    # Set to the same slot again, and on record otherwise than it resolves to by
                    # now: the slot could not be used for good at some start (it was gone, say)
                    # and can be again. All of what it resolves to is written (the model may be
                    # the same and the slot, its key or why it fell back another); nothing new
                    # is on record of what the user set.
                    if (
                        sent_to != current.model_ident
                        and current.session_dir and current.model_ident and not current.model_was
                    ):
                        again["model_was"] = current.model_ident
                    assignments = ", ".join(f"{name} = ?" for name in again)
                    conn.execute(f"UPDATE sessions SET {assignments} WHERE id = ?", [*again.values(), session_id])
                    self._session_changed(conn, session_id, "model")
                    current = _session(conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone())
                return current, slot
            if preset is not None and current.preset != preset:
                # What it is sent to without a setting of its own was chosen by the preset
                # whoever asks read: it has another by now, whose model that is not.
                raise ValueError("changed_meanwhile")
            changes: dict[str, Any] = {"model_set": slot, **columns}
            if (
                current.session_dir
                and current.model_ident
                and not current.model_was
                and columns.get("model_ident") not in (None, current.model_ident)
            ):
                changes["model_was"] = current.model_ident
            assignments = ", ".join(f"{name} = ?" for name in changes)
            conn.execute(f"UPDATE sessions SET {assignments} WHERE id = ?", [*changes.values(), session_id])
            self._session_changed(conn, session_id, "model")
            self._agent_event(
                conn, agent.id, session_id, "model_set", {"from": current.model_set, "to": slot, "by": by}
            )
            kept = _session(conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone())
            return kept, current.model_set

        return await self.run(work)

    async def model_ran(self, session_id: str, ident: str) -> None:
        """Note that a session's task agent was started on a model just now (``Session.model_was``).

        Where that is the model its row says, nothing is left to keep.
        Where the row says another by now (its preset was changed while
        the start was under way), this is where it last ran.
        """

        def work(conn: sqlite3.Connection) -> None:
            conn.execute(
                "UPDATE sessions SET model_was = CASE WHEN model_ident = ? THEN '' ELSE ? END WHERE id = ?",
                (ident, ident, session_id),
            )

        await self.run(work)

    async def preset_was_told(self, session_id: str, preset: str) -> None:
        """Note the preset a session's task agent was started under just now (``Session.preset_told``).

        What the start opened it as, which need not be the preset it has
        by now: one changed while that start was under way is another,
        and the next start is told of the change by the two differing.
        """

        def work(conn: sqlite3.Connection) -> None:
            conn.execute(
                "UPDATE sessions SET preset_told = ? WHERE id = ? AND preset_told != ?", (preset, session_id, preset)
            )

        await self.run(work)

    async def write_card(self, session_id: str, *, by: str, **lines: Any) -> tuple[Session | None, tuple[str, ...]]:
        """Write lines of a session's card; returns the session and which lines were written.

        ``lines`` are ``title``, ``duty`` and ``summary`` (``CARD_FIELDS``);
        ``by`` says who writes (``CARD_AUTHORS``). A line is written over
        only by one who stands no lower than whoever wrote it: what the
        user wrote only by the user, what the session wrote of itself
        (``"self"``, its ``duty`` and no other line) by itself and the
        user, and what a review or whoever made the session wrote by
        anyone. What is given for a line that is not to be written over
        is dropped, with the other lines still written. A line given as
        None is left alone; an empty one empties the line, and it has no
        author then, unless it is the user who emptied it: that line stays
        the user's, empty. Read and written in one go.

        Raises ``ValueError("ended")`` for a session its task agent
        works in no longer (``recall_agent`` gave it another): its card
        went with it, and what is written here it would not have. Looked
        at with the write, whatever whoever writes read a while before.
        """
        unknown = set(lines) - set(CARD_FIELDS)
        if unknown:
            raise ValueError(f"unknown card lines: {sorted(unknown)}")
        wanted = {name: _card_line(name, value) for name, value in lines.items() if value is not None}
        for name in wanted:
            # Whoever writes is one who may write that line.
            _card_author(name, by)

        def work(conn: sqlite3.Connection) -> tuple[Session | None, tuple[str, ...]]:
            current = _session(conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone())
            if current is None:
                return None, ()
            agent = _agent(conn.execute("SELECT * FROM agents WHERE id = ?", (current.agent_id,)).fetchone())
            if agent is not None and agent.session_id != current.id:
                raise ValueError("ended")
            changes: dict[str, Any] = {}
            written: list[str] = []
            for name, value in wanted.items():
                if _CARD_STANDING[by] < _CARD_STANDING.get(getattr(current, f"{name}_by"), 0):
                    continue
                changes[name] = value
                changes[f"{name}_by"] = by if value else _author_of_nothing(by)
                written.append(name)
            if changes:
                assignments = ", ".join(f"{name} = ?" for name in changes)
                conn.execute(f"UPDATE sessions SET {assignments} WHERE id = ?", [*changes.values(), session_id])
                self._session_changed(conn, session_id, "card")
            kept = _session(conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone())
            return kept, tuple(written)

        return await self.run(work)

    async def changes(self) -> int:
        """Return how many rows this ledger has written since it was opened.

        Goes up with every write and with nothing else: two reads that
        give the same number saw the same ledger. Counted by the
        connection itself; asking costs no query. Together with
        ``instance`` it says so across a restart as well.
        """
        return await self.run(lambda conn: conn.total_changes)

    async def board_rows(
        self,
        *,
        lanlan_name: str | None = None,
        project: str | None = None,
        recent_since: float,
        child_since: float,
        day_start: float,
        loose_max: int,
        children_max: int,
        events_each: int,
        outside: bool = True,
    ) -> BoardRows:
        """Return the sessions that are on the board, each with the commission in hand and its latest tool calls.

        Not every session there ever was: the leader of every project (of
        ``project`` alone, when one is named; not one the user
        dismissed, unless something is under way in it), and those of its members in
        which a commission is under way, which were in use since
        ``recent_since``, or which was the last in use there for its
        character (a project is shown with who works in it, however long
        ago that was; the members it had before are not); the sessions of one
        commission in which one is under way or which were in use since
        ``recent_since``, ``loose_max`` of them at most and none when a
        project is named; under each of these the task agents it started
        whose starting commission is under way or changed since
        ``child_since`` (``children_max`` at most, the ones last in use),
        and its copies that are open or have a commission under way.
        ``lanlan_name`` leaves one character's; without ``outside``, none
        that the user goes on with from another program is among them.

        The commission in hand is the one under way in the session: the
        one at work or waiting for the user before one that rests, and
        that before one that waits for its turn. Of its events the latest
        ``events_each`` are read, and the tool calls among them handed
        back; no more of the events table is looked at. ``done_today``
        counts her own commissions that were done since ``day_start``,
        by project. One transaction: what is handed back fits together.
        """
        under_way = sorted(UNDER_WAY_STATUSES)
        marks = ", ".join("?" for _ in under_way)
        live = sorted(LIVE_SESSION_STATUSES)
        who = " AND lanlan_name = ?" if lanlan_name is not None else ""
        who_s = " AND s.lanlan_name = ?" if lanlan_name is not None else ""
        # Whether a session is one its task agent works in and was not dismissed from (``a``
        # is its row of ``agents``): one that is not is on the board only while something is
        # under way in it.
        in_post = "({0}.id IS NULL OR ({0}.session_id = {1}.id AND {0}.dismissed_at IS NULL))"
        # When a session was last in use: when a commission of it last changed, or when its task
        # agent was last recalled if that was later.
        used = "MAX({1}.last_active_at, COALESCE({0}.recalled_at, 0))"
        whose = [lanlan_name] if lanlan_name is not None else []
        loose_kinds = "'single', 'outside'" if outside else "'single'"

        def chunks(items: list[str], size: int = 400) -> Iterable[list[str]]:
            for start in range(0, len(items), size):
                yield items[start : start + size]

        def rank(item: Commission) -> int:
            if item.status == "queued":
                return 2
            return 1 if item.resting else 0

        def work(conn: sqlite3.Connection) -> BoardRows:
            def sessions_of(sql: str, params: list[Any]) -> list[Session]:
                return [item for item in (_session(row) for row in conn.execute(sql, params).fetchall()) if item]

            of_project = " AND project = ?" if project is not None else ""
            named = [project] if project is not None else []
            # A leader before the members of its project.
            of_project_s = " AND s.project = ?" if project is not None else ""
            # (One the user dismissed, like a member: only while something is under way in it.)
            leads = sessions_of(
                "SELECT s.* FROM sessions s LEFT JOIN agents a ON a.id = s.agent_id "
                f"WHERE s.kind = 'project'{who_s}{of_project_s} AND ({in_post.format('a', 's')} OR EXISTS ("
                f"SELECT 1 FROM commissions WHERE commissions.session_id = s.id AND commissions.status IN ({marks}))) "
                "ORDER BY s.last_active_at DESC, s.rowid DESC",
                [*whose, *named, *under_way],
            )
            leads += sessions_of(
                "SELECT * FROM (SELECT s.*, s.rowid AS number, EXISTS (SELECT 1 FROM commissions "
                f"WHERE commissions.session_id = s.id AND commissions.status IN ({marks})) AS under_way, "
                f"{in_post.format('a', 's')} AS in_post, {used.format('a', 's')} AS used_at, "
                "NOT EXISTS (SELECT 1 FROM sessions o LEFT JOIN agents b ON b.id = o.agent_id "
                "WHERE o.kind = 'line' AND o.lanlan_name = s.lanlan_name "
                f"AND o.project = s.project AND {in_post.format('b', 'o')} AND ({used.format('b', 'o')} > {used.format('a', 's')} "
                f"OR ({used.format('b', 'o')} = {used.format('a', 's')} AND o.rowid > s.rowid))) AS latest "
                f"FROM sessions s LEFT JOIN agents a ON a.id = s.agent_id WHERE s.kind = 'line'{who_s}{of_project_s}) "
                "WHERE under_way OR (in_post AND (latest OR used_at >= ?)) "
                "ORDER BY under_way DESC, used_at DESC, number DESC",
                [*under_way, *whose, *named, recent_since],
            )
            if project is None:
                leads += sessions_of(
                    "SELECT * FROM (SELECT s.*, s.rowid AS number, EXISTS (SELECT 1 FROM commissions "
                    f"WHERE commissions.session_id = s.id AND commissions.status IN ({marks})) AS under_way, "
                    f"{in_post.format('a', 's')} AS in_post, {used.format('a', 's')} AS used_at "
                    f"FROM sessions s LEFT JOIN agents a ON a.id = s.agent_id WHERE s.kind IN ({loose_kinds}){who_s}) "
                    "WHERE under_way OR (in_post AND used_at >= ?) "
                    "ORDER BY under_way DESC, used_at DESC, number DESC LIMIT ?",
                    [*under_way, *whose, recent_since, int(loose_max)],
                )
            helpers: list[Session] = []
            shown: dict[str, int] = {}
            for some in chunks([item.id for item in leads]):
                holes = ", ".join("?" for _ in some)
                started = sessions_of(
                    "SELECT s.* FROM sessions s JOIN commissions c ON c.id = s.id JOIN commissions p ON p.id = c.parent_id "
                    f"WHERE s.kind = 'child' AND s.parent_id IN ({holes}) AND (p.status IN ({marks}) OR p.updated_at >= ?) "
                    "ORDER BY s.last_active_at DESC, s.rowid DESC",
                    [*some, *under_way, child_since],
                )
                for item in started:
                    count = shown.get(item.parent_id or "", 0)
                    if count < children_max:
                        shown[item.parent_id or ""] = count + 1
                        helpers.append(item)
                helpers += sessions_of(
                    f"SELECT s.* FROM sessions s WHERE s.kind = 'fork' AND s.forked_from IN ({holes}) AND ("
                    f"s.status IN ({', '.join('?' for _ in live)}) OR EXISTS (SELECT 1 FROM commissions c "
                    f"WHERE c.session_id = s.id AND c.status IN ({marks}))) ORDER BY s.last_active_at DESC, s.rowid DESC",
                    [*some, *live, *under_way],
                )
            found = [*leads, *helpers]
            in_hand: dict[str, Commission] = {}
            tool_calls: dict[str, tuple[dict[str, Any], ...]] = {}
            for session in found:
                rows = conn.execute(
                    f"SELECT * FROM commissions WHERE session_id = ? AND status IN ({marks}) ORDER BY created_at, rowid",
                    [session.id, *under_way],
                ).fetchall()
                under = [item for item in (_commission(row) for row in rows) if item]
                if not under:
                    continue
                commission = min(under, key=rank)
                in_hand[session.id] = commission
                tool_calls[commission.id] = self._read_latest_tool_calls_conn(conn, commission.id, int(events_each))
            done = conn.execute(
                "SELECT project, COUNT(*) AS done FROM commissions WHERE status = 'done' AND parent_id IS NULL "
                f"AND project IS NOT NULL AND ended_at >= ?{who} GROUP BY project",
                [day_start, *whose],
            ).fetchall()
            channel_bindings: list[ChannelBinding] = []
            channel_sessions: list[Session] = []
            if project is None:
                channel_bindings = self._list_channel_bindings_work(conn, lanlan_name=lanlan_name)
                if channel_bindings:
                    bound_ids = sorted({item.session_id for item in channel_bindings if item.session_id})
                    for some in chunks(bound_ids):
                        holes = ", ".join("?" for _ in some)
                        channel_sessions.extend(
                            sessions_of(
                                f"SELECT * FROM sessions WHERE id IN ({holes}) AND kind = ?",
                                [*some, SESSION_KIND_DIALOGUE],
                            )
                        )
            agents: dict[str, Agent] = {}
            all_agent_ids = sorted(
                {item.agent_id for item in (*found, *channel_sessions) if item.agent_id}
            )
            for some in chunks(all_agent_ids):
                holes = ", ".join("?" for _ in some)
                for row in conn.execute(f"SELECT * FROM agents WHERE id IN ({holes})", some).fetchall():
                    agent = _agent(row)
                    if agent is not None:
                        agents[agent.id] = agent
            return BoardRows(
                sessions=tuple(found),
                in_hand=in_hand,
                tool_calls=tool_calls,
                done_today={row["project"]: int(row["done"]) for row in done},
                changes=conn.total_changes,
                agents=agents,
                done={agent_id: _ledger_facade.growth.read_done(conn, agent_id) for agent_id in agents},
                channel_bindings=tuple(channel_bindings),
                channel_sessions=tuple(channel_sessions),
            )

        return await self.run(work)

    async def settle_session(self, session_id: str, commission_id: str) -> Commission | None:
        """Write where a session stands once the commission that holds it has left its runtime.

        ``waiting`` when that commission waits for the user, ``closed``
        when it is over. Read and written together: a commission that was
        taken up again meanwhile (the user answered, say) is queued or at
        work, which was written of the session with its own status, and
        that stands; a look that began before it is not to write over it.

        A session whose conversation was removed, being old, and that no
        runtime had open since stays ``cleared``: a commission that gets
        to work in it writes that it is at work, so one that is still
        ``cleared`` was held by a commission that failed, or was stopped,
        before that. Nothing is in it.

        A commission that rests has left the runtime for as long as it
        rests: its session is ``closed`` like that of one that is over,
        and is opened again when it is woken.

        Returns the commission as it was read here, in the same
        transaction as the write: whoever lets the hold go decides by what
        the status was written from, not by a later read. A commission
        that ended just after this read had its session left as it was;
        the look its end brings writes it then.
        """

        def work(conn: sqlite3.Connection) -> Commission | None:
            row = conn.execute("SELECT * FROM commissions WHERE id = ?", (commission_id,)).fetchone()
            commission = _commission(row)
            if commission is not None and commission.session_id != session_id:
                if conn.execute(
                    "UPDATE sessions SET status = 'closed' WHERE id = ? AND status NOT IN ('cleared', 'closed')", (session_id,)
                ).rowcount:
                    self._session_changed(conn, session_id, "status")
                return commission
            status = commission.status if commission is not None else None
            resting = status == "working" and commission.resting_since is not None
            if status in ("queued", "working") and not resting:
                return commission
            if status == "waiting_user":
                moved = conn.execute("UPDATE sessions SET status = 'waiting' WHERE id = ? AND status != 'waiting'", (session_id,))
            else:
                moved = conn.execute(
                    "UPDATE sessions SET status = 'closed' WHERE id = ? AND status NOT IN ('cleared', 'closed')", (session_id,)
                )
            if moved.rowcount:
                self._session_changed(conn, session_id, "status")
            return commission

        return await self.run(work)

    async def mark_session_cleared(self, session_id: str) -> None:
        """Put on record that what was said in a session is gone, being old.

        With the session, which is ``cleared``, and with each commission
        of it, which gets a ``session_cleaned`` event that names the
        session: written together, or not at all.
        """

        def work(conn: sqlite3.Connection) -> None:
            srow = conn.execute("SELECT space_tainted FROM sessions WHERE id = ?", (session_id,)).fetchone()
            was_tainted = bool(srow is not None and srow["space_tainted"])
            conn.execute("UPDATE sessions SET status = 'cleared', space_tainted = 0 WHERE id = ?", (session_id,))
            self._session_changed(conn, session_id, "status")
            rows = conn.execute(
                "SELECT id FROM commissions WHERE session_id = ? ORDER BY created_at, rowid", (session_id,)
            ).fetchall()
            payload: dict[str, Any] = {"session_id": session_id}
            if was_tainted:
                payload["space_tainted"] = 1
            for row in rows:
                self._event(conn, row["id"], "session_cleaned", payload)

        await self.run(work)

    async def find_sessions(
        self,
        *,
        lanlan_name: str | None = None,
        project: str | None = None,
        kind: str | None = None,
        kinds: Iterable[str] | None = None,
        status: str | None = None,
        ids: Iterable[str] | None = None,
        keep: Callable[[Session], bool] | None = None,
        alive: bool = False,
        limit: int = 200,
        commissions_each: int = 3,
    ) -> list[SessionRow]:
        """Return sessions, the one last in use first, each with the commissions last worked on in it.

        Of every character unless ``lanlan_name`` names one; ``project``,
        ``kind`` (or ``kinds``, any of several) and ``status`` narrow it
        down the same way. ``limit`` is how many sessions are looked at,
        the ones last in use among those that are asked for: what a
        caller looks through for words (``TaskAgentManager``) is that many
        rows and no more, however many sessions there are, and the kinds
        it does not want take up none of them. Nor do those that are not
        among ``ids``, those ``keep`` says no to (asked on the ledger's
        thread: it must neither block nor ask the ledger) and, with
        ``alive``, those that take no more work (``session_alive``).
        """
        from config.nekopower_settings import SESSION_SINGLE_LIFETIME_DAYS

        clauses: list[str] = []
        params: list[Any] = []
        for column, value in (("lanlan_name", lanlan_name), ("project", project), ("kind", kind), ("status", status)):
            if value is not None:
                clauses.append(f"{column} = ?")
                params.append(value)
        if kinds is not None:
            wanted = [str(item) for item in kinds]
            clauses.append(f"kind IN ({', '.join('?' for _ in wanted)})" if wanted else "0")
            params.extend(wanted)
        if ids is not None:
            clauses.append("id IN (SELECT value FROM json_each(?))")
            params.append(json.dumps([str(item) for item in ids]))
        sql = "SELECT * FROM sessions"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY last_active_at DESC, rowid DESC"
        picky = alive or keep is not None
        if not picky:
            sql += " LIMIT ?"
            params.append(int(limit))
        lifetime = SESSION_SINGLE_LIFETIME_DAYS * 86400.0

        def wanted_one(conn: sqlite3.Connection, session: Session, now: float) -> bool:
            if keep is not None and not keep(session):
                return False
            return not alive or self._under_way_in(conn, session.id) or not self._shelved(conn, session, now, lifetime)

        def work(conn: sqlite3.Connection) -> list[SessionRow]:
            read = (item for item in (_session(row) for row in conn.execute(sql, params)) if item)
            if picky:
                now = self._clock()
                read = itertools.islice((item for item in read if wanted_one(conn, item, now)), int(limit))
            found = list(read)
            rows: list[SessionRow] = []
            for session in found:
                last = conn.execute(
                    "SELECT * FROM commissions WHERE session_id = ? ORDER BY created_at DESC, rowid DESC LIMIT ?",
                    (session.id, int(commissions_each)),
                ).fetchall()
                rows.append(SessionRow(session, tuple(item for item in (_commission(row) for row in last) if item)))
            return rows

        return await self.run(work)

    async def sessions_named(self, name: str) -> list[Session]:
        """Return the sessions addressed by ``name``: the one whose id it is, or those called so or whose id begins with it.

        An id addresses one session and nothing else, whatever any session
        is called. Short of that, a name belongs to one session of a
        character, two characters may each have a session of the same
        name, and what a session is called may be how another's id
        begins (eight characters of an id or more are taken for its
        beginning): every one of these comes back, and with more than one
        the caller says so and has the whole id named.
        """
        wanted = " ".join(str(name or "").split())
        if not wanted:
            return []

        def work(conn: sqlite3.Connection) -> list[Session]:
            exact = conn.execute("SELECT * FROM sessions WHERE id = ?", (wanted,)).fetchall()
            if exact:
                return [item for item in (_session(row) for row in exact) if item]
            rows = conn.execute(
                "SELECT * FROM sessions WHERE name = ? ORDER BY last_active_at DESC, rowid DESC", (wanted,)
            ).fetchall()
            if len(wanted) >= 8 and all(char in "0123456789abcdefABCDEF" for char in wanted):
                seen = {row["id"] for row in rows}
                begun = conn.execute(
                    "SELECT * FROM sessions WHERE id LIKE ? ORDER BY last_active_at DESC, rowid DESC",
                    (wanted.lower() + "%",),
                ).fetchall()
                rows = [*rows, *(row for row in begun if row["id"] not in seen)]
            return [item for item in (_session(row) for row in rows) if item]

        return await self.run(work)

    async def session_places(self) -> list[tuple[str, str | None, str | None]]:
        """Return ``(id, workdir, session_dir)`` of every session that has either on record."""

        def work(conn: sqlite3.Connection) -> list[tuple[str, str | None, str | None]]:
            rows = conn.execute(
                "SELECT id, workdir, session_dir FROM sessions WHERE workdir IS NOT NULL OR session_dir IS NOT NULL"
            ).fetchall()
            return [(row["id"], row["workdir"], row["session_dir"]) for row in rows]

        return await self.run(work)

    async def last_commission(self, session_id: str) -> Commission | None:
        """Return the commission that was last given to a session, or None."""
        found = await self.select(session_id=session_id, limit=1)
        return found[0] if found else None

    async def session_alive(self, session: Session | None, now: float | None = None) -> bool:
        """Whether a session can still be gone on with: given notes, asked, woken, taken up again, summed up.

        The one place that says so; everything that would give a session
        new work asks here. Only a session of one commission (kind
        ``single``) and a member of a project (kind ``line``) stop taking
        work. One in which a commission is under way
        (``UNDER_WAY_STATUSES``: at work, queued, waiting for the user, or
        resting until what it asked to be woken for comes) always takes
        work: what is under way is seen through. With none under way it
        takes none once its task agent is shelved (``Agent.shelved``):
        the user dismissed it, it works in another session by now, or
        its last commission ended ``SESSION_SINGLE_LIFETIME_DAYS`` days
        ago (that day counts as over) and the user did not recall it
        since. The age is that of ``Session.last_active_at``: written
        whenever a commission in the session changes its status, so, with
        none under way, it is when the last one ended. What other
        sessions write to it, what a request of it used, and the host
        summing it up do not move it. A shelved task agent takes work
        again once the user recalls it (``recall_agent``). The leader of
        a project is not shelved for being out of use (an old one is
        cleaned up, and the next commission starts over in it), and
        takes none once the user dismissed it; the sessions of task agents
        another one started, and copies, have their own rules and are
        reported alive here. No session is not alive.

        ``now`` is the moment asked about (the ledger's clock by default).
        Asked of the ledger every time, with what is under way in the
        session, in one go: whoever read the session may have read it a
        moment ago, and it may have been dismissed since.
        """
        from config.nekopower_settings import SESSION_SINGLE_LIFETIME_DAYS

        if session is None:
            return False
        if session.kind not in AGENT_KINDS:
            return True
        at = self._clock() if now is None else now
        lifetime = SESSION_SINGLE_LIFETIME_DAYS * 86400.0

        def work(conn: sqlite3.Connection) -> bool:
            kept = _session(conn.execute("SELECT * FROM sessions WHERE id = ?", (session.id,)).fetchone())
            if kept is None:
                return False
            if self._under_way_in(conn, kept.id):
                return True
            return not self._shelved(conn, kept, at, lifetime)

        return await self.run(work)

    async def goes_on_in(self, session_id: str | None, *, out_of_copy: bool = True) -> bool:
        """Whether what was worked on in a session is gone on with there: taken up again, or followed up.

        More than that the session is alive (``session_alive``), in two
        ways. What follows a commission that was carried on in a copy
        the host made for it is the session's the copy was made of
        (``TaskAgentManager._out_of_copy``, ``_back_from_copy``), so it
        is that session that is asked: a copy is no task agent's own,
        and is alive whatever became of the task agent it is a copy of.
        ``out_of_copy`` says that the commission is of the kind that is
        moved so (hers, and not one a task agent started or was asked).
        And a session whose task agent was dismissed, or works in
        another by now, is gone on with in nothing, also while a
        commission filed in it a moment before that is seen through
        there and keeps it alive. False for no session.
        """
        place = await self.get_session(session_id) if session_id else None
        if (
            out_of_copy
            and place is not None
            and place.kind == "fork"
            and place.forked_from
            and await self.carried_on_in(place.id)
        ):
            place = await self.get_session(place.forked_from)
        if place is None or not await self.session_alive(place):
            return False
        agent = await self.agent_of(place.id)
        return agent is None or (agent.session_id == place.id and agent.dismissed_at is None)

    # -- task agents that last ---------------------------------------------

    @staticmethod
    def _under_way_in(conn: sqlite3.Connection, session_id: str, *, copies: bool = False) -> bool:
        """Whether a commission is under way in a session (``UNDER_WAY_STATUSES``).

        With ``copies``, in it or in a copy made of it (or of one of
        those): one of its commissions may be carried on there, and a
        copy is on the board under the session it was made of only.
        """
        marks = ", ".join("?" for _ in UNDER_WAY_STATUSES)
        where = "session_id = ?"
        if copies:
            where = (
                "session_id IN (WITH RECURSIVE mine(id) AS (SELECT ? UNION SELECT f.id FROM sessions f "
                "JOIN mine ON f.forked_from = mine.id WHERE f.kind = 'fork') SELECT id FROM mine)"
            )
        return (
            conn.execute(
                f"SELECT 1 FROM commissions WHERE {where} AND status IN ({marks}) LIMIT 1",
                (session_id, *sorted(UNDER_WAY_STATUSES)),
            ).fetchone()
            is not None
        )

    @staticmethod
    def _shelved(conn: sqlite3.Connection, session: Session, now: float, lifetime: float) -> str:
        """Return how a session with nothing under way in it stands (``SHELVED``), by its task agent.

        One with no task agent on record (none of a kind that has one
        is without, in a ledger of this build) goes by its own age.
        """
        if session.kind not in AGENT_KINDS:
            return ""
        agent = _agent(conn.execute("SELECT * FROM agents WHERE id = ?", (session.agent_id,)).fetchone())
        if agent is None:
            effective = lifetime if math.isinf(lifetime) else _ledger_facade.session_idle_lifetime(session, lifetime)
            return "idle" if session.kind in SHELVED_KINDS and now - session.last_active_at >= effective else ""
        return agent.shelved(session, now, lifetime)

    async def discard_unbriefed_session(self, session_id: str) -> bool:
        """Atomically remove an ad-hoc member shell that never received any work or references.

        Only removes a ``kind='line'`` session with ``adhoc != 0`` when it has
        zero commissions, child/fork sessions, messages, wake requests,
        worktrees, cron jobs, or channel bindings attached, and deletes its
        dedicated ``agents`` / ``agent_events`` rows alongside it so a failed
        briefing frees the project slot immediately. Returns whether removed.
        """

        def work(conn: sqlite3.Connection) -> bool:
            session = _session(conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone())
            if session is None or session.kind != "line" or not session.adhoc:
                return False
            checks: tuple[tuple[str, tuple[Any, ...]], ...] = (
                ("SELECT 1 FROM commissions WHERE session_id = ? LIMIT 1", (session.id,)),
                ("SELECT 1 FROM sessions WHERE parent_id = ? OR forked_from = ? LIMIT 1", (session.id, session.id)),
                (
                    # Not the count of a question the main dialogue asked it (``main_ask``): nothing was sent to it.
                    "SELECT 1 FROM messages WHERE (from_session = ? OR to_session = ?) AND kind != 'main_ask' LIMIT 1",
                    (session.id, session.id),
                ),
                ("SELECT 1 FROM wake_requests WHERE session_id = ? LIMIT 1", (session.id,)),
                ("SELECT 1 FROM worktrees WHERE session_id = ? LIMIT 1", (session.id,)),
                ("SELECT 1 FROM cron_jobs WHERE session_id = ? LIMIT 1", (session.id,)),
                ("SELECT 1 FROM channel_bindings WHERE session_id = ? LIMIT 1", (session.id,)),
            )
            for sql, params in checks:
                if conn.execute(sql, params).fetchone() is not None:
                    return False
            if session.agent_id:
                other = conn.execute(
                    "SELECT 1 FROM sessions WHERE agent_id = ? AND id != ? LIMIT 1",
                    (session.agent_id, session.id),
                ).fetchone()
                if other is not None:
                    return False
                conn.execute(
                    "DELETE FROM agent_events WHERE agent_id = ? OR session_id = ?",
                    (session.agent_id, session.id),
                )
                conn.execute("DELETE FROM agents WHERE id = ?", (session.agent_id,))
            else:
                conn.execute("DELETE FROM agent_events WHERE session_id = ?", (session.id,))
            cursor = conn.execute("DELETE FROM sessions WHERE id = ?", (session.id,))
            if cursor.rowcount > 0:
                # Its row of ``events`` stays: what a page was told of it, it is told is gone.
                self._session_changed(conn, session.id, "gone")
            return cursor.rowcount > 0

        return await self.run(work)

    def _agent_event(
        self, conn: sqlite3.Connection, agent_id: str | None, session_id: str | None, kind: str, payload: dict[str, Any]
    ) -> None:
        """Put something on record of a task agent itself (``AGENT_EVENT_KINDS``); nothing for a session that has none."""
        if not agent_id:
            return
        if kind not in AGENT_EVENT_KINDS:
            raise ValueError(f"unknown event of a task agent {kind!r}")
        conn.execute(
            "INSERT INTO agent_events (agent_id, session_id, ts, type, payload) VALUES (?, ?, ?, ?, ?)",
            (agent_id, session_id, self._clock(), kind, _dump(payload)),
        )

    def _event_of_session(self, conn: sqlite3.Connection, session_id: str, kind: str, payload: dict[str, Any]) -> str | None:
        """Note something with the commission last filed in a session, for whoever reads what happened by commissions.

        Returns that commission's id; None, with nothing noted, for a
        session no commission was ever filed in.
        """
        on = conn.execute(
            "SELECT id FROM commissions WHERE session_id = ? ORDER BY created_at DESC, rowid DESC LIMIT 1", (session_id,)
        ).fetchone()
        if on is None:
            return None
        self._event(conn, on["id"], kind, payload)
        return str(on["id"])

    async def known_session_dir_refs(self) -> tuple[set[str], set[str]]:
        """Return ``(known_ids, known_dirs)`` referenced by any session or commission row.

        ``known_ids`` contains every ``sessions.id`` and ``commissions.id`` on
        record (legacy commissions may own ``projects/<p>/sessions/<cid>``).
        ``known_dirs`` contains every normalized non-empty ``session_dir``
        recorded on either table. Read inside one transaction for orphan
        directory reconciliation.
        """
        import os

        def work(conn: sqlite3.Connection) -> tuple[set[str], set[str]]:
            known_ids: set[str] = set()
            known_dirs: set[str] = set()
            for table in ("sessions", "commissions"):
                for row in conn.execute(f"SELECT id, session_dir FROM {table}"):
                    rid = row["id"]
                    if rid:
                        known_ids.add(str(rid))
                    sdir = row["session_dir"]
                    if sdir:
                        known_dirs.add(os.path.normcase(os.path.normpath(str(sdir))))
            return known_ids, known_dirs

        return await self.run(work)

    async def agent_of(self, session_id: str | None) -> Agent | None:
        """Return the task agent a session is one of; None for a session that has none, or is not on record."""
        if not session_id:
            return None
        return await self.run(
            lambda conn: _agent(
                conn.execute(
                    "SELECT a.* FROM agents a JOIN sessions s ON s.agent_id = a.id WHERE s.id = ?", (session_id,)
                ).fetchone()
            )
        )

    async def familiar_of(self, commission_id: str) -> dict[str, Any] | None:
        """Return who works on a commission, as a page that shows it says so; None where no task agent does.

        ``{"session_id", "preset", "title", "level", "leveled",
        "reached"}``: the session its task agent works in, with the
        preset and the title on its card; the level that one has now
        (``growth.level_of``); whether this commission, being done,
        brought it to a level, and to which (``reached``; None where
        it brought none), which is not the one it has now once another
        commission brought the next.
        Of the task agent the commission's session counts for (that of
        the session a copy was made of). One transaction.
        """

        def work(conn: sqlite3.Connection) -> dict[str, Any] | None:
            row = conn.execute("SELECT session_id FROM commissions WHERE id = ?", (commission_id,)).fetchone()
            agent_id = _ledger_facade.growth.read_agent_of(conn, row["session_id"]) if row is not None else None
            if agent_id is None:
                return None
            who = conn.execute(
                "SELECT s.id, s.preset, s.title FROM agents a JOIN sessions s ON s.id = a.session_id WHERE a.id = ?",
                (agent_id,),
            ).fetchone()
            if who is None:
                return None
            leveled = conn.execute(
                "SELECT json_extract(payload, '$.level') AS level FROM agent_events WHERE agent_id = ? "
                "AND type = 'level_up' AND json_valid(payload) AND json_extract(payload, '$.commission') = ? "
                "ORDER BY id DESC LIMIT 1",
                (agent_id, commission_id),
            ).fetchone()
            reached = leveled["level"] if leveled is not None else None
            return {
                "session_id": str(who["id"]),
                "preset": str(who["preset"] or ""),
                "title": str(who["title"] or ""),
                "level": _ledger_facade.growth.level_of(_ledger_facade.growth.read_done(conn, agent_id)),
                "leveled": leveled is not None,
                "reached": int(reached) if isinstance(reached, int) else None,
            }

        return await self.run(work)

    async def agents_of(self, session_ids: Iterable[str]) -> dict[str, Agent]:
        """Return the task agents these sessions are sessions of, by session; those with none left out."""
        wanted = sorted({str(item) for item in session_ids if item})

        def read(conn: sqlite3.Connection) -> dict[str, Agent]:
            found: dict[str, Agent] = {}
            for start in range(0, len(wanted), 400):
                part = wanted[start : start + 400]
                marks = ", ".join("?" for _ in part)
                for row in conn.execute(
                    f"SELECT s.id AS of_session, a.* FROM agents a JOIN sessions s ON s.agent_id = a.id WHERE s.id IN ({marks})",
                    part,
                ).fetchall():
                    agent = _agent(row)
                    if agent is not None:
                        found[str(row["of_session"])] = agent
            return found

        if not wanted:
            return {}
        return await self.run(read)

    async def shelved(self, session: Session | None, now: float | None = None) -> str:
        """Return how a session stands as one that takes work (``SHELVED``); "" for one that does, and for none.

        "" as well while a commission is under way in it, whatever
        became of its task agent: ``session_alive`` says the same.
        """
        from config.nekopower_settings import SESSION_SINGLE_LIFETIME_DAYS

        if session is None or session.kind not in AGENT_KINDS:
            return ""
        at = self._clock() if now is None else now
        lifetime = SESSION_SINGLE_LIFETIME_DAYS * 86400.0

        def work(conn: sqlite3.Connection) -> str:
            kept = _session(conn.execute("SELECT * FROM sessions WHERE id = ?", (session.id,)).fetchone())
            if kept is None or self._under_way_in(conn, kept.id):
                return ""
            return self._shelved(conn, kept, at, lifetime)

        return await self.run(work)

    async def dismiss_agent(self, session_id: str, *, by: str = "user") -> tuple[Session | None, Agent | None, bool]:
        """Dismiss the task agent of a session: it takes no work until it is recalled. Returns it, and whether it was.

        For a project's leader, a member of a project and a task agent
        of one commission (``AGENT_KINDS``), by the session it works in.
        Nothing of it is removed. A project whose leader is dismissed
        has none from here on (``lead_session``): its commissions go to
        its members. Raises ``ValueError`` with a code:
        ``not_dismissable`` (its kind, or a session its task agent works
        in no longer), ``at_work`` while a commission is under way in it
        or in a copy made of its session (``UNDER_WAY_STATUSES``:
        whoever dismisses it stops that first, or waits; one in a copy
        is its work as well, and would be off the board with it),
        ``tree_not_landed`` while a git worktree of it holds
        work that is not landed (``TREE_STATES_PENDING``: what clashes
        when that is landed goes back to it to be merged). One that is
        dismissed already is returned as it stands, with False.
        ``(None, None, False)`` for a session that is not on record.

        Looked at and written in one transaction: no commission is
        filed in it, and no worktree put on record for it, between the
        look and the write. One filed in it after this by whoever read
        that it takes work a moment before is seen through
        (``session_alive``), and it is shelved once that is over.

        On record with the task agent (``agent_events``), and with the
        commission last filed in the session where there is one.
        """
        if by not in PRESET_CHANGERS:
            raise ValueError(f"unknown dismisser of a task agent {by!r}")

        def work(conn: sqlite3.Connection) -> tuple[Session | None, Agent | None, bool]:
            session = _session(conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone())
            if session is None:
                return None, None, False
            agent = _agent(conn.execute("SELECT * FROM agents WHERE id = ?", (session.agent_id,)).fetchone())
            if session.kind not in AGENT_KINDS or agent is None or agent.session_id != session.id:
                raise ValueError("not_dismissable")
            if agent.dismissed_at is not None:
                return session, agent, False
            if self._under_way_in(conn, session.id, copies=True):
                raise ValueError("at_work")
            marks = ", ".join("?" for _ in TREE_STATES_PENDING)
            if conn.execute(
                f"SELECT 1 FROM worktrees WHERE session_id = ? AND state IN ({marks}) LIMIT 1",
                (session.id, *sorted(TREE_STATES_PENDING)),
            ).fetchone():
                raise ValueError("tree_not_landed")
            conn.execute("UPDATE agents SET dismissed_at = ? WHERE id = ?", (self._clock(), agent.id))
            self._agent_event(conn, agent.id, session.id, "dismissed", {"by": by, "project": session.project})
            self._event_of_session(conn, session.id, "dismissed", {"session": session.id, "by": by})
            self._session_changed(conn, session.id, "archived")
            kept = _agent(conn.execute("SELECT * FROM agents WHERE id = ?", (agent.id,)).fetchone())
            return session, kept, True

        return await self.run(work)

    async def rename_agent(
        self, session_id: str, name: str, *, by: str = "user"
    ) -> tuple[Session | None, Agent | None, bool]:
        """Rename a familiar (its ``agents`` row and current ``sessions`` row).

        Raises ``ValueError("bad_name")`` for blank or over-long names,
        ``ValueError("not_renameable")`` for non-familiar sessions or superseded
        sessions, and ``ValueError("name_taken")`` when another session of the
        same character already holds that name.
        """
        if by not in PRESET_CHANGERS:
            raise ValueError(f"unknown renamer of a task agent {by!r}")
        clean = " ".join(str(name or "").split())
        if not clean or len(clean) > 64:
            raise ValueError("bad_name")

        def work(conn: sqlite3.Connection) -> tuple[Session | None, Agent | None, bool]:
            session = _session(conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone())
            if session is None:
                return None, None, False
            agent = _agent(conn.execute("SELECT * FROM agents WHERE id = ?", (session.agent_id,)).fetchone())
            if session.kind not in AGENT_KINDS or agent is None or agent.session_id != session.id:
                raise ValueError("not_renameable")
            if session.name == clean and agent.name == clean:
                return session, agent, False
            clash = conn.execute(
                "SELECT id FROM sessions WHERE lanlan_name = ? AND name = ? AND id != ? LIMIT 1",
                (session.lanlan_name, clean, session.id),
            ).fetchone()
            if clash is not None:
                raise ValueError("name_taken")
            old_name = session.name
            try:
                conn.execute("UPDATE sessions SET name = ? WHERE id = ?", (clean, session.id))
            except _ledger_facade.sqlite3.IntegrityError:
                raise ValueError("name_taken") from None
            conn.execute("UPDATE agents SET name = ? WHERE id = ?", (clean, agent.id))
            self._agent_event(conn, agent.id, session.id, "renamed", {"by": by, "was": old_name, "name": clean})
            self._event_of_session(conn, session.id, "renamed", {"session": session.id, "by": by, "was": old_name, "name": clean})
            self._session_changed(conn, session.id, "name")
            updated_session = _session(conn.execute("SELECT * FROM sessions WHERE id = ?", (session.id,)).fetchone())
            updated_agent = _agent(conn.execute("SELECT * FROM agents WHERE id = ?", (agent.id,)).fetchone())
            return updated_session, updated_agent, True

        return await self.run(work)

    async def merge_agents(
        self, session_id: str, into_session_id: str, *, by: str = "user", told: bool = False
    ) -> tuple[Session | None, Session | None, tuple[str, ...]]:
        """Merge one member of a project into another: the one that stays takes over all the other was and had.

        Returns the session of the one that stays, the session the
        other worked in, and the commissions that passed from the one
        to the other (their ids, in the order they wait in).
        ``(None, None, ())`` when either session is not on record.

        The other is no task agent of its own from here on (the owner,
        2026-11-29): it is not shelved, and nobody recalls it. Every
        session it worked in, with the commissions that were worked on
        there, and what is on record of it (``agent_events``), are the
        one's that stays; so what that one has done (``resume``) is
        what both did. The commissions queued for the other that were
        never started pass to the one that stays, behind what waits for
        it already. What was said in the other's sessions stays where
        it is, read only (``read_session``): no conversation is joined
        to another. The card of the one that stays says in its summary
        what the other took and did, where no one but a review wrote
        that line, within the line's cap.

        Both are members of the same project of one character, each by
        the session it works in. Raises ``ValueError`` with a code:
        ``not_mergeable`` (a kind that is not a member's, a session its
        task agent works in no longer, another project, or the same
        task agent twice), ``ended`` (the one that is to stay takes no
        work), ``at_work`` (a commission of the other was started and
        is under way, in its session or in a copy of it: that is seen
        through or stopped first), ``tree_not_landed`` (a git worktree
        of the other holds work that is not landed: the user sees to
        that first).

        Looked at and written in one transaction. On record with the
        task agent that stays (``merged``; ``told`` says that it knows,
        being the one that asked for it) and with the commission last
        filed in its session where there is one.
        """
        if by not in PRESET_CHANGERS:
            raise ValueError(f"unknown merger of task agents {by!r}")
        from config.nekopower_settings import CARD_SUMMARY_MAX_TOKENS, SESSION_SINGLE_LIFETIME_DAYS
        from utils.tokenize import count_tokens, truncate_to_tokens

        lifetime = SESSION_SINGLE_LIFETIME_DAYS * 86400.0

        def work(conn: sqlite3.Connection) -> tuple[Session | None, Session | None, tuple[str, ...]]:
            gone = _session(conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone())
            stays = _session(conn.execute("SELECT * FROM sessions WHERE id = ?", (into_session_id,)).fetchone())
            if gone is None or stays is None:
                return None, None, ()
            theirs = _agent(conn.execute("SELECT * FROM agents WHERE id = ?", (gone.agent_id,)).fetchone())
            mine = _agent(conn.execute("SELECT * FROM agents WHERE id = ?", (stays.agent_id,)).fetchone())
            if (
                gone.kind != "line"
                or stays.kind != "line"
                or theirs is None
                or mine is None
                or theirs.id == mine.id
                or theirs.session_id != gone.id
                or mine.session_id != stays.id
                or gone.lanlan_name != stays.lanlan_name
                or not gone.project
                or gone.project != stays.project
            ):
                raise ValueError("not_mergeable")
            if not self._under_way_in(conn, stays.id) and self._shelved(conn, stays, self._clock(), lifetime):
                raise ValueError("ended")
            # Under way and begun, in its session or a copy of it: its own to see through.
            marks = ", ".join("?" for _ in UNDER_WAY_STATUSES)
            begun = conn.execute(
                "SELECT 1 FROM commissions WHERE session_id IN (WITH RECURSIVE its(id) AS (SELECT ? UNION "
                "SELECT f.id FROM sessions f JOIN its ON f.forked_from = its.id WHERE f.kind = 'fork') SELECT id FROM its) "
                f"AND status IN ({marks}) AND NOT (status = 'queued' AND started_at IS NULL AND session_id = ?) LIMIT 1",
                (gone.id, *sorted(UNDER_WAY_STATUSES), gone.id),
            ).fetchone()
            if begun is not None:
                raise ValueError("at_work")
            pending = ", ".join("?" for _ in TREE_STATES_PENDING)
            if conn.execute(
                f"SELECT 1 FROM worktrees WHERE session_id = ? AND state IN ({pending}) LIMIT 1",
                (gone.id, *sorted(TREE_STATES_PENDING)),
            ).fetchone():
                raise ValueError("tree_not_landed")
            passed = tuple(
                str(row["id"])
                for row in conn.execute(
                    "SELECT id FROM commissions WHERE session_id = ? AND status = 'queued' AND started_at IS NULL "
                    "ORDER BY created_at, rowid",
                    (gone.id,),
                ).fetchall()
            )
            for commission_id in passed:
                self._set_session(conn, commission_id, stays.id)
                self._event(conn, commission_id, "merged", {"from": gone.id, "to": stays.id, "name": gone.name, "by": by})
                # For the journals: what is on record of it is news to a page of the one it is in now.
                self._moved_to_session(conn, commission_id, gone.id, stays.id)
            had = _ledger_facade.growth.level_of(_ledger_facade.growth.read_done(conn, mine.id))
            # (The levels it reached were its own: the one that stays is counted anew, below.)
            conn.execute("DELETE FROM agent_events WHERE agent_id = ? AND type = 'level_up'", (theirs.id,))
            # All it worked in, and all that is on record of it, are the other's from here on.
            conn.execute("UPDATE sessions SET agent_id = ? WHERE agent_id = ?", (mine.id, theirs.id))
            conn.execute("UPDATE agent_events SET agent_id = ? WHERE agent_id = ?", (mine.id, theirs.id))
            conn.execute("DELETE FROM agents WHERE id = ?", (theirs.id,))
            if _CARD_STANDING.get(stays.summary_by, 0) <= _CARD_STANDING["review"]:
                took = " ".join(part for part in (gone.duty, gone.summary) if part)
                if took:
                    more = truncate_to_tokens(f"{gone.name}: {took}", CARD_SUMMARY_MAX_TOKENS // 2)
                    kept = truncate_to_tokens(stays.summary, max(CARD_SUMMARY_MAX_TOKENS - count_tokens(more) - 2, 0))
                    summary = _card_line("summary", f"{kept} / {more}" if kept else more)
                    conn.execute(
                        "UPDATE sessions SET summary = ?, summary_by = ? WHERE id = ?",
                        (summary, stays.summary_by or "review", stays.id),
                    )
            noted = {
                "from_agent": theirs.id, "from_session": gone.id, "name": gone.name, "title": gone.title,
                "duty": gone.duty, "summary": gone.summary, "commissions": len(passed), "by": by, "told": bool(told),
            }
            self._agent_event(conn, mine.id, stays.id, "merged", noted)
            # What both did is the one's that stays: it may have reached a level by that.
            together = _ledger_facade.growth.read_done(conn, mine.id)
            if _ledger_facade.growth.level_of(together) > had:
                self._agent_event(
                    conn, mine.id, stays.id, "level_up",
                    {"level": _ledger_facade.growth.level_of(together), "was": had, "done": together, "commission": None},
                )
            if not passed:
                # (With those that passed it is on record already, each with its own.)
                self._event_of_session(
                    conn, stays.id, "merged", {"from": gone.id, "to": stays.id, "name": gone.name, "by": by}
                )
            self._session_changed(conn, stays.id, "merged")
            # The one merged is in no list any more: a page drops it (as one dismissed).
            self._session_changed(conn, gone.id, "merged", "gone")
            now = _session(conn.execute("SELECT * FROM sessions WHERE id = ?", (stays.id,)).fetchone())
            was = _session(conn.execute("SELECT * FROM sessions WHERE id = ?", (gone.id,)).fetchone())
            return now, was, passed

        return await self.run(work)

    async def merged_since(self, session_id: str) -> list[dict[str, Any]]:
        """Return the task agents that were merged into a session's and that it was not told of yet, the earliest first.

        Each is on record with it (``merged``); one it asked for
        itself, or was told of since (``merged_told``), is left out
        (``told``). Each with the row it is on record as
        (``event_id``), by which it is noted as told. Empty for a
        session that is no task agent's own.
        """

        def work(conn: sqlite3.Connection) -> list[dict[str, Any]]:
            row = conn.execute("SELECT agent_id FROM sessions WHERE id = ?", (session_id,)).fetchone()
            if row is None or not row["agent_id"]:
                return []
            found = []
            for event in conn.execute(
                "SELECT id, payload FROM agent_events WHERE agent_id = ? AND session_id = ? AND type = 'merged' ORDER BY id",
                (row["agent_id"], session_id),
            ).fetchall():
                said = _load(event["payload"])
                if not said.get("told"):
                    found.append({**said, "event_id": int(event["id"])})
            return found

        return await self.run(work)

    async def merged_told(self, event_ids: Iterable[int]) -> None:
        """Note that a task agent was told of those merged into it (rows ``merged_since`` returned): none is told again.

        Written once the message that told of them was taken: a start
        that failed before it leaves them to be told with the next.
        """
        wanted = [int(item) for item in event_ids]
        if not wanted:
            return

        def work(conn: sqlite3.Connection) -> None:
            for event_id in wanted:
                row = conn.execute(
                    "SELECT payload FROM agent_events WHERE id = ? AND type = 'merged'", (event_id,)
                ).fetchone()
                if row is None:
                    continue
                said = _load(row["payload"])
                if said.get("told"):
                    continue
                said["told"] = True
                conn.execute("UPDATE agent_events SET payload = ? WHERE id = ?", (_dump(said), event_id))

        await self.run(work)

    async def recall_agent(
        self, session_id: str, *, by: str = "user", into: dict[str, Any] | None = None, now: float | None = None,
        seat: str | None = None,
    ) -> tuple[Session | None, Agent | None, bool]:
        """Recall a shelved task agent: it takes work again. Returns the session it works in, itself, and whether it was recalled.

        By the session it works in (``Agent.session_id``); raises
        ``ValueError("not_recallable")`` for any other session, and for
        a kind that is never shelved. A leader the user dismissed is
        recalled to lead its project again and nothing else (a session
        of that project and kind, where ``into`` is given), and not
        while another leads it: ``ValueError("leader_there")``. One that takes work as it stands
        (not shelved, or with a commission under way) is returned as it
        is, with False. ``(None, None, False)`` for a session that is
        not on record.

        Without ``into`` it goes on in the session it has: what was
        said there is gone on with while it is kept. With ``into`` it is
        given a new session, which it works in from here on, and the
        one it had stays on record as it is and takes no more work
        (under another name: the task agent's goes with it). ``into``
        are columns of the new session: ``kind``, ``project``,
        ``workdir``, ``seat`` and ``parent_id`` (the leader that made
        it, where it stays that leader's member). ``seat`` is the seat
        the session it goes on in has from here on, where that is
        another than it had (``SEATS``): the project's directory may be
        another member's by now. Its card, with who wrote each line,
        and its preset go with it; which model it is sent to is for
        whoever calls this to settle anew. Raises
        ``ValueError("tree_not_landed")`` then while a git worktree of
        the session it had holds work that is not landed: that goes
        back to that session to be merged, and it would take none.
        And ``ValueError("at_work")`` while a commission is under way
        in a copy made of that session: the copy is on the board under
        it, and would be off it with the session its task agent left.

        Looked at and written in one transaction. On record with the
        task agent, and with the commission last filed in the session
        it had where there is one.
        """
        from config.nekopower_settings import SESSION_SINGLE_LIFETIME_DAYS

        if by not in PRESET_CHANGERS:
            raise ValueError(f"unknown recaller of a task agent {by!r}")
        given = dict(into) if into is not None else None
        if given is not None:
            unknown = set(given) - {"kind", "project", "workdir", "seat", "parent_id"}
            if unknown:
                raise ValueError(f"not what a recalled task agent's session is given: {sorted(unknown)}")
            if given.get("kind") not in AGENT_KINDS:
                raise ValueError(f"unknown kind of a recalled task agent's session {given.get('kind')!r}")
        if seat is not None and seat not in SEATS:
            raise ValueError(f"unknown seat of a recalled task agent's session {seat!r}")
        if seat is not None and given is not None:
            # (The seat of a new session is among what it is given.)
            raise ValueError("a seat is for the session a recalled task agent goes on in, not for a new one")
        lifetime = SESSION_SINGLE_LIFETIME_DAYS * 86400.0

        def work(conn: sqlite3.Connection) -> tuple[Session | None, Agent | None, bool]:
            at = self._clock() if now is None else now
            session = _session(conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone())
            if session is None:
                return None, None, False
            agent = _agent(conn.execute("SELECT * FROM agents WHERE id = ?", (session.agent_id,)).fetchone())
            if session.kind not in AGENT_KINDS or agent is None or agent.session_id != session.id:
                raise ValueError("not_recallable")
            if given is not None and (
                (given.get("kind") == "project") != (session.kind == "project")
                or (session.kind == "project" and given.get("project") != session.project)
                or (given.get("kind") == SESSION_KIND_DIALOGUE) != (session.kind == SESSION_KIND_DIALOGUE)
                or (session.kind == SESSION_KIND_DIALOGUE and given.get("project") is not None)
                or SESSION_KIND_OUTSIDE in (given.get("kind"), session.kind)
            ):
                # One of another program is that one session, and no new one takes its place. A leader goes back to its project's lead and a dialogue session goes back to its
                # channel; neither can be moved across kinds or projects when recalled.
                raise ValueError("not_recallable")
            if self._under_way_in(conn, session.id) or not agent.shelved(session, at, lifetime):
                return session, agent, False
            if session.kind == "project" and conn.execute(
                _LEADER_OF + "AND s.id != ? LIMIT 1", (session.lanlan_name, session.project, session.id)
            ).fetchone():
                # Another leads its project by now: it is not recalled beside that one.
                raise ValueError("leader_there")
            noted = {"by": by, "from_session": session.id, "from_project": session.project}
            if given is None:
                conn.execute("UPDATE agents SET dismissed_at = NULL, recalled_at = ? WHERE id = ?", (at, agent.id))
                self._agent_event(
                    conn, agent.id, session.id, "recalled", {**noted, "session": session.id, "project": session.project}
                )
                self._event_of_session(
                    conn, session.id, "recalled", {"session": session.id, "to": session.id, "project": session.project, "by": by}
                )
                self._session_changed(conn, session.id, "archived")
                if seat is not None:
                    conn.execute("UPDATE sessions SET seat = ?, adhoc = 0 WHERE id = ?", (seat, session.id))
                    session = _session(conn.execute("SELECT * FROM sessions WHERE id = ?", (session.id,)).fetchone())
                elif session.adhoc:
                    conn.execute("UPDATE sessions SET adhoc = 0 WHERE id = ?", (session.id,))
                    session = _session(conn.execute("SELECT * FROM sessions WHERE id = ?", (session.id,)).fetchone())
                return session, _agent(conn.execute("SELECT * FROM agents WHERE id = ?", (agent.id,)).fetchone()), True
            # (Nothing is under way in the session itself: looked at above.)
            if self._under_way_in(conn, session.id, copies=True):
                raise ValueError("at_work")
            marks = ", ".join("?" for _ in TREE_STATES_PENDING)
            if conn.execute(
                f"SELECT 1 FROM worktrees WHERE session_id = ? AND state IN ({marks}) LIMIT 1",
                (session.id, *sorted(TREE_STATES_PENDING)),
            ).fetchone():
                raise ValueError("tree_not_landed")
            # The name is the task agent's: the session it leaves gives it up (and any ad-hoc mark).
            conn.execute(
                "UPDATE sessions SET name = ?, adhoc = 0 WHERE id = ?",
                (self._free_name(conn, session.lanlan_name, f"{session.name} (past)"), session.id),
            )
            # No list holds it from here on (``Agent.session_id`` is the new one): gone, for a page that shows it.
            self._session_changed(conn, session.id, "name", "gone")
            made = self._insert_session(
                conn,
                {
                    "name": agent.name,
                    "lanlan_name": session.lanlan_name,
                    "kind": given["kind"],
                    "project": given.get("project"),
                    "workdir": given.get("workdir"),
                    "seat": given.get("seat") or "",
                    "parent_id": given.get("parent_id"),
                    "preset": session.preset,
                    "agent_id": agent.id,
                    # Which model the user set it to goes with it, as its card does,
                    # which runtime it was asked to run in and as whom, and whom it may ask.
                    # (Where no runtime was asked for, nor was an account: both are settled anew.)
                    "model_set": session.model_set,
                    "wanted_runtime": session.wanted_runtime,
                    "account": session.account if session.wanted_runtime else "",
                    "partners": session.partners,
                    "created_at": at,
                    "last_active_at": at,
                    **{name: getattr(session, name) for name in sorted(_CARD_COLUMNS)},
                },
            )
            conn.execute(
                "UPDATE agents SET session_id = ?, dismissed_at = NULL, recalled_at = ? WHERE id = ?", (made.id, at, agent.id)
            )
            if session.kind == SESSION_KIND_DIALOGUE:
                conn.execute(
                    "UPDATE channel_bindings SET session_id = ?, updated_at = ? WHERE session_id = ?",
                    (made.id, at, session.id),
                )
            self._agent_event(conn, agent.id, made.id, "recalled", {**noted, "session": made.id, "project": made.project})
            self._event_of_session(
                conn, session.id, "recalled", {"session": session.id, "to": made.id, "project": made.project, "by": by}
            )
            return made, _agent(conn.execute("SELECT * FROM agents WHERE id = ?", (agent.id,)).fetchone()), True

        return await self.run(work)

    async def past_of(self, session_id: str, *, limit: int, skip: str = "") -> list[Commission]:
        """Return the commissions the task agent of a session finished last, the latest first; none for one that has none.

        Hers, over (``ENDED_STATUSES``), in any of its sessions and the
        copies made of them: what it is told of itself where it starts
        in a conversation that holds nothing of them. ``skip`` is a
        commission left out (the one that starts). One that was over
        before it was begun (stopped as it waited, or never started) is
        none it did, and is left out.
        """
        if limit <= 0:
            return []

        def work(conn: sqlite3.Connection) -> list[Commission]:
            owner = conn.execute("SELECT agent_id FROM sessions WHERE id = ?", (session_id,)).fetchone()
            if owner is None or not owner["agent_id"]:
                return []
            rows = conn.execute(
                self._SESSIONS_OF_AGENT + "SELECT c.* FROM commissions c WHERE c.session_id IN (SELECT id FROM mine) "
                f"AND c.parent_id IS NULL AND c.id != ? AND c.status IN ({_ENDED_MARKS}) AND c.started_at IS NOT NULL "
                "ORDER BY COALESCE(c.ended_at, c.updated_at) DESC, c.rowid DESC LIMIT ?",
                (owner["agent_id"], skip, *sorted(ENDED_STATUSES), int(limit)),
            ).fetchall()
            return [item for item in (_commission(row) for row in rows) if item is not None]

        return await self.run(work)

    async def library(
        self,
        *,
        lanlan_name: str | None = None,
        project: str | None = None,
        loose: bool = False,
        limit: int = 50,
        offset: int = 0,
        now: float | None = None,
        outside: bool = True,
    ) -> tuple[list[ShelvedRow], int]:
        """Return the task agents that take no work, the one shelved last first, and how many there are in all.

        Those the user dismissed, and those whose last commission was
        over long ago (``Agent.shelved``), with nothing under way: the
        ones ``recall_agent`` recalls. Of every character unless
        ``lanlan_name`` names one. The members of ``project`` when one
        is named, and a leader of it the user dismissed; those of one
        commission that belong to no project
        with ``loose``; all of both otherwise. Without ``outside``, none
        that the user went on with from another program. ``limit`` of them
        from ``offset`` on. One transaction.
        """
        from config.nekopower_settings import SESSION_ADHOC_MEMBER_LIFETIME_HOURS, SESSION_SINGLE_LIFETIME_DAYS

        lifetime = SESSION_SINGLE_LIFETIME_DAYS * 86400.0
        adhoc_lifetime = min(lifetime, max(0.0, float(SESSION_ADHOC_MEMBER_LIFETIME_HOURS) * 3600.0))
        clauses: list[str] = []
        params: list[Any] = []
        if lanlan_name is not None:
            clauses.append("s.lanlan_name = ?")
            params.append(lanlan_name)
        if project is not None:
            clauses.append("s.kind IN ('line', 'project') AND s.project = ?")
            params.append(project)
        elif loose:
            clauses.append("s.kind IN ('single', 'dialogue', 'outside')")
        else:
            clauses.append("s.kind IN ('line', 'single', 'project', 'dialogue', 'outside')")
        if not outside:
            clauses.append("s.kind != 'outside'")
        marks = ", ".join("?" for _ in UNDER_WAY_STATUSES)

        def work(conn: sqlite3.Connection) -> tuple[list[ShelvedRow], int]:
            at = self._clock() if now is None else now
            lifetime_expr = "CASE WHEN s.kind = 'line' AND s.adhoc != 0 THEN ? ELSE ? END"
            source = (
                "FROM agents a JOIN sessions s ON s.id = a.session_id WHERE " + " AND ".join(clauses) + " "
                f"AND NOT EXISTS (SELECT 1 FROM commissions c WHERE c.session_id = s.id AND c.status IN ({marks})) "
                # (Leaders and dialogue channel sessions are listed only once explicitly dismissed, never for idleness.)
                "AND (a.dismissed_at IS NOT NULL OR "
                f"(s.kind NOT IN ('project', 'dialogue', 'outside') AND ? - MAX(s.last_active_at, COALESCE(a.recalled_at, 0)) >= {lifetime_expr}))"
            )
            given = [*params, *sorted(UNDER_WAY_STATUSES), at, adhoc_lifetime, lifetime]
            total = int(conn.execute(f"SELECT COUNT(*) AS found {source}", given).fetchone()["found"])
            rows = conn.execute(
                f"SELECT s.*, a.id AS of_agent {source} "
                # By when each was shelved: dismissed, or out of use for the lifetime (counted from
                # when it was last recalled, where that was later than its last commission).
                f"ORDER BY COALESCE(a.dismissed_at, MAX(s.last_active_at, COALESCE(a.recalled_at, 0)) + {lifetime_expr}) DESC, "
                "s.rowid DESC LIMIT ? OFFSET ?",
                [*given, adhoc_lifetime, lifetime, max(int(limit), 0), max(int(offset), 0)],
            ).fetchall()
            found: list[ShelvedRow] = []
            for row in rows:
                session = _session(row)
                agent = _agent(conn.execute("SELECT * FROM agents WHERE id = ?", (row["of_agent"],)).fetchone())
                if session is None or agent is None:
                    continue
                done = conn.execute(
                    self._SESSIONS_OF_AGENT + "SELECT COUNT(*) AS done FROM commissions "
                    "WHERE session_id IN (SELECT id FROM mine) AND parent_id IS NULL AND status = 'done'",
                    (agent.id,),
                ).fetchone()
                effective_lifetime = _ledger_facade.session_idle_lifetime(session, lifetime)
                found.append(
                    ShelvedRow(
                        agent=agent,
                        session=session,
                        shelved="dismissed" if agent.dismissed_at is not None else "idle",
                        since=float(
                            agent.dismissed_at
                            if agent.dismissed_at is not None
                            else max(session.last_active_at, agent.recalled_at or 0.0) + effective_lifetime
                        ),
                        done=int(done["done"]),
                        counted=_ledger_facade.growth.read_done(conn, agent.id),
                    )
                )
            return found, total

        return await self.run(work)

    async def resume(
        self, session_id: str, *, limit: int = 30, before: int | None = None, events: int = 50
    ) -> dict[str, Any] | None:
        """Return what a task agent has done, put together from what is on record of it; None for a session with none.

        By any session of it. ``{"agent", "session", "shelved", "sessions",
        "counts", "usage", "projects", "jobs", "next", "more",
        "events", "growth"}``: the task agent and the session it works in; all
        its sessions, the newest first; how many of her commissions it
        was given by how they stand (``counts``, by status); what its
        sessions used; the projects those commissions were of, the one
        last worked for first, each with when it was first and last
        worked for and how many were done of how many; the commissions
        themselves, the newest first, ``limit`` of them that were filed
        before ``before`` (the ``next`` of the page before; None for the
        first), with ``more`` saying whether older ones are left; and
        what is on record of the task agent itself (``agent_events``),
        the newest first, ``events`` at most; and how far it has come
        and how it works (``growth.read_growth``).

        Its commissions are hers that were worked on in its sessions
        and in the copies made of them: not those of the task agents it
        started, which are part of the commission they were started
        for. Nothing is asked of a model, and nothing is written. One
        transaction: what is handed back fits together.
        """
        from config.nekopower_settings import SESSION_SINGLE_LIFETIME_DAYS

        lifetime = SESSION_SINGLE_LIFETIME_DAYS * 86400.0
        mine = self._SESSIONS_OF_AGENT
        theirs = "FROM commissions c WHERE c.session_id IN (SELECT id FROM mine) AND c.parent_id IS NULL"

        def work(conn: sqlite3.Connection) -> dict[str, Any] | None:
            agent = _agent(
                conn.execute(
                    "SELECT a.* FROM agents a JOIN sessions s ON s.agent_id = a.id WHERE s.id = ?", (session_id,)
                ).fetchone()
            )
            if agent is None:
                return None
            sessions = [
                item
                for item in (
                    _session(row)
                    for row in conn.execute(
                        "SELECT * FROM sessions WHERE agent_id = ? ORDER BY created_at DESC, rowid DESC", (agent.id,)
                    ).fetchall()
                )
                if item is not None
            ]
            counts = {
                str(row["status"]): int(row["found"])
                for row in conn.execute(f"{mine}SELECT c.status, COUNT(*) AS found {theirs} GROUP BY c.status", (agent.id,))
            }
            used = conn.execute(
                mine + "SELECT " + ", ".join(f"COALESCE(SUM({name}), 0) AS {name}" for name in _USAGE_COLUMNS)
                + " FROM sessions WHERE id IN (SELECT id FROM mine)",
                (agent.id,),
            ).fetchone()
            projects = [
                {
                    "project": row["project"] or None,
                    "first_at": row["first_at"],
                    "last_at": row["last_at"],
                    "done": int(row["done"] or 0),
                    "commissions": int(row["found"]),
                }
                for row in conn.execute(
                    f"{mine}SELECT COALESCE(c.project, '') AS project, MIN(c.created_at) AS first_at, "
                    "MAX(COALESCE(c.ended_at, c.updated_at)) AS last_at, SUM(c.status = 'done') AS done, COUNT(*) AS found "
                    f"{theirs} GROUP BY COALESCE(c.project, '') ORDER BY last_at DESC",
                    (agent.id,),
                )
            ]
            page = max(int(limit), 0)
            rows = conn.execute(
                f"{mine}SELECT c.*, c.rowid AS number {theirs} AND (? IS NULL OR c.rowid < ?) "
                "ORDER BY c.rowid DESC LIMIT ?",
                (agent.id, before, before, page + 1),
            ).fetchall()
            jobs = [item for item in (_commission(row) for row in rows[:page]) if item is not None]
            noted = [
                {
                    "at": row["ts"],
                    "kind": row["type"],
                    "session_id": row["session_id"],
                    "detail": _load(row["payload"]),
                }
                for row in conn.execute(
                    "SELECT session_id, ts, type, payload FROM agent_events WHERE agent_id = ? ORDER BY id DESC LIMIT ?",
                    (agent.id, max(int(events), 0)),
                )
            ]
            current = next((item for item in sessions if item.id == agent.session_id), None)
            return {
                "agent": agent,
                "session": current,
                # How it stands as one that takes work (``SHELVED``), read with the rest.
                "shelved": (
                    ""
                    if current is None or self._under_way_in(conn, current.id)
                    else self._shelved(conn, current, self._clock(), lifetime)
                ),
                "sessions": sessions,
                "counts": counts,
                "usage": {name: int(used[name]) for name in _USAGE_COLUMNS},
                "projects": projects,
                "jobs": jobs,
                "next": int(rows[page - 1]["number"]) if page and len(rows) >= page else None,
                "more": len(rows) > page,
                "events": noted,
                "growth": _ledger_facade.growth.read_growth(
                    conn, agent.id, created_at=agent.created_at, now=self._clock(),
                    preset=current.preset if current is not None else "",
                ),
            }

        return await self.run(work)

    async def resting_in(self, session_id: str) -> Commission | None:
        """Return the commission that rests in a session, the one that came to rest last; None when none does."""

        def work(conn: sqlite3.Connection) -> Commission | None:
            return _commission(
                conn.execute(
                    "SELECT * FROM commissions WHERE session_id = ? AND status = 'working' "
                    "AND resting_since IS NOT NULL ORDER BY resting_since DESC, rowid DESC LIMIT 1",
                    (session_id,),
                ).fetchone()
            )

        return await self.run(work)
