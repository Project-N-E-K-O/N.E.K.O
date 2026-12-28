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

"""Commissions, usage accounting, channel bindings, and cron jobs for ``nekopower.host.ledger``.

Domain 2 of the ``nekopower.host.ledger`` package split: ``CommissionsMixin``
contributes commission lifecycle/transitions, usage accounting/budget refusal,
1:1 dialogue channel bindings, and periodic cron job persistence/claims.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Collection, Iterable
from dataclasses import replace
from typing import Any

from nekopower.host import ledger as _ledger_facade
from .schema import (
    ACTIVE_STATUSES,
    ALLOWED_TRANSITIONS,
    ANOTHER_RUN_REFUSAL,
    TOLD_SINCE_REFUSAL,
    COMMISSION_OVER_REASON,
    ENDED_STATUSES,
    FINAL_STATUSES,
    PRESET_OF_KIND,
    QUESTIONS_ANSWERED_IN_WORDS,
    SESSION_KIND_DIALOGUE,
    SOURCES,
    STATUSES,
    TREE_STATES_WAITING,
    TREE_WAITING_FOR_PR,
    WAITS_IN_TREE_REFUSAL,
    ChannelBinding,
    Commission,
    CronJob,
    CronRevisionConflict,
    LevelTold,
    Session,
    Transition,
    UsageStanding,
    _COMMISSION_COLUMNS,
    _CRON_COLUMNS,
    _CRON_SCHEDULE_FIELDS,
    _CRON_UPDATABLE,
    _TRUST_TIER_RANK,
    _UPDATABLE,
    _USAGE_COLUMNS,
    _agent,
    _channel_binding,
    _commission,
    _cron_job,
    _session,
    _tree,
    logger,
)


class CommissionsMixin:
    """Channel bindings, commissions lifecycle, usage accounting, and cron jobs."""

    # -- channel bindings (1:1 dialogue task agents) ----------------------

    def _get_channel_binding_work(
        self, conn: sqlite3.Connection, lanlan_name: str, channel_kind: str, session_key: str
    ) -> ChannelBinding | None:
        row = conn.execute(
            "SELECT * FROM channel_bindings WHERE lanlan_name = ? AND channel_kind = ? AND session_key = ?",
            (lanlan_name, channel_kind, session_key),
        ).fetchone()
        return _channel_binding(row)

    def _list_channel_bindings_work(
        self,
        conn: sqlite3.Connection,
        *,
        lanlan_name: str | None = None,
        channel_kind: str | None = None,
    ) -> list[ChannelBinding]:
        clauses: list[str] = []
        params: list[Any] = []
        if lanlan_name is not None:
            clauses.append("lanlan_name = ?")
            params.append(lanlan_name)
        if channel_kind is not None:
            clauses.append("channel_kind = ?")
            params.append(channel_kind)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = conn.execute(
            f"SELECT * FROM channel_bindings{where} ORDER BY updated_at DESC, id DESC",
            params,
        ).fetchall()
        return [item for item in (_channel_binding(row) for row in rows) if item is not None]

    def _bind_channel_session_work(
        self,
        conn: sqlite3.Connection,
        *,
        lanlan_name: str,
        channel_kind: str,
        session_key: str,
        session_id: str | None = None,
        name: str | None = None,
        workdir: str | None = None,
        session_dir: str | None = None,
        runtime_set: str = "builtin",
        memory_policy_json: str = "{}",
        title: str = "",
        duty: str = "",
        rotate: bool = False,
        expected_session_id: str | None = None,
    ) -> tuple[ChannelBinding, Session, bool]:
        if not lanlan_name or not lanlan_name.strip():
            raise ValueError("lanlan_name is required")
        if not channel_kind or not channel_kind.strip():
            raise ValueError("channel_kind is required")
        if not session_key or not session_key.strip():
            raise ValueError("session_key is required")
        now = self._clock()
        existing = self._get_channel_binding_work(conn, lanlan_name, channel_kind, session_key)
        if expected_session_id is not None:
            if existing is None or existing.session_id != expected_session_id:
                raise ValueError("channel_binding_rotated")
        if existing is not None:
            bound_session = _session(
                conn.execute("SELECT * FROM sessions WHERE id = ?", (existing.session_id,)).fetchone()
            )
            if bound_session is not None and bound_session.kind == SESSION_KIND_DIALOGUE and not rotate:
                if (
                    existing.runtime_set != runtime_set
                    or existing.memory_policy_json != memory_policy_json
                ):
                    conn.execute(
                        "UPDATE channel_bindings SET runtime_set = ?, memory_policy_json = ?, updated_at = ? "
                        "WHERE id = ?",
                        (runtime_set, memory_policy_json, now, existing.id),
                    )
                    updated = self._get_channel_binding_work(conn, lanlan_name, channel_kind, session_key)
                    assert updated is not None
                    existing = updated
                return existing, bound_session, False
            # Orphaned binding or policy-tightened rotation: create a clean dialogue session under the same UNIQUE key.
            reused_agent_id: str | None = None
            preserved_name: str | None = None
            if bound_session is not None and rotate:
                reused_agent_id = bound_session.agent_id
                preserved_name = bound_session.name
                if reused_agent_id:
                    agent_row = _agent(
                        conn.execute("SELECT * FROM agents WHERE id = ?", (reused_agent_id,)).fetchone()
                    )
                    if agent_row is not None and agent_row.name:
                        preserved_name = agent_row.name
                # Release the user-visible display name on the rotated-out session so the new
                # clean session keeps the exact name (matching recall_agent) while old transcript stays isolated.
                conn.execute(
                    "UPDATE sessions SET name = ? WHERE id = ?",
                    (self._free_name(conn, lanlan_name, f"{bound_session.name} (past)"), bound_session.id),
                )
                self._session_changed(conn, bound_session.id, "name")
            keep_title = bound_session is not None and rotate and (
                bool(bound_session.title) or bound_session.title_by == "user"
            )
            keep_duty = bound_session is not None and rotate and (
                bool(bound_session.duty) or bound_session.duty_by == "user"
            )
            session_values: dict[str, Any] = {
                "name": preserved_name or name or f"messenger-{channel_kind}-{session_key}",
                "lanlan_name": lanlan_name,
                "kind": SESSION_KIND_DIALOGUE,
                "preset": PRESET_OF_KIND[SESSION_KIND_DIALOGUE],
                "runtime": runtime_set or "builtin",
                # Rotated sessions always allocate fresh session/work directories for the new session ID.
                "workdir": None if rotate else workdir,
                "session_dir": None if rotate else session_dir,
                "title": bound_session.title if keep_title else title,
                "duty": bound_session.duty if keep_duty else duty,
            }
            if keep_title:
                session_values["title_by"] = bound_session.title_by
            if keep_duty:
                session_values["duty_by"] = bound_session.duty_by
            if reused_agent_id:
                session_values["agent_id"] = reused_agent_id
            if bound_session is not None and rotate and bound_session.model_set:
                session_values["model_set"] = bound_session.model_set
            if session_id and not rotate:
                session_values["id"] = session_id
            recreated = self._insert_session(conn, session_values)
            if reused_agent_id:
                conn.execute(
                    "UPDATE agents SET session_id = ? WHERE id = ?",
                    (recreated.id, reused_agent_id),
                )
            conn.execute(
                "UPDATE channel_bindings SET session_id = ?, runtime_set = ?, memory_policy_json = ?, updated_at = ? "
                "WHERE id = ?",
                (recreated.id, runtime_set, memory_policy_json, now, existing.id),
            )
            updated = self._get_channel_binding_work(conn, lanlan_name, channel_kind, session_key)
            assert updated is not None
            return updated, recreated, True

        target_session: Session | None = None
        if session_id:
            found = _session(conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone())
            if found is not None:
                if found.kind != SESSION_KIND_DIALOGUE:
                    raise ValueError(f"session {session_id!r} has kind {found.kind!r}, expected {SESSION_KIND_DIALOGUE!r}")
                if found.lanlan_name != lanlan_name:
                    raise ValueError(
                        f"session {session_id!r} belongs to {found.lanlan_name!r}, expected {lanlan_name!r}"
                    )
                if found.agent_id:
                    agent_row = _agent(
                        conn.execute("SELECT * FROM agents WHERE id = ?", (found.agent_id,)).fetchone()
                    )
                    if agent_row is not None and agent_row.session_id != found.id:
                        raise ValueError("session_not_current")
                target_session = found
            owner_row = conn.execute(
                "SELECT lanlan_name, channel_kind, session_key FROM channel_bindings WHERE session_id = ?",
                (session_id,),
            ).fetchone()
            if owner_row is not None and (
                owner_row["lanlan_name"],
                owner_row["channel_kind"],
                owner_row["session_key"],
            ) != (lanlan_name, channel_kind, session_key):
                raise ValueError("session_already_bound")
        if target_session is None:
            session_values = {
                "name": name or f"messenger-{channel_kind}-{session_key}",
                "lanlan_name": lanlan_name,
                "kind": SESSION_KIND_DIALOGUE,
                "preset": PRESET_OF_KIND[SESSION_KIND_DIALOGUE],
                "runtime": runtime_set or "builtin",
                "workdir": workdir,
                "session_dir": session_dir,
                "title": title,
                "duty": duty,
            }
            if session_id:
                session_values["id"] = session_id
            target_session = self._insert_session(conn, session_values)
        conn.execute(
            "INSERT INTO channel_bindings "
            "(lanlan_name, channel_kind, session_key, session_id, runtime_set, memory_policy_json, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (lanlan_name, channel_kind, session_key, target_session.id, runtime_set, memory_policy_json, now, now),
        )
        created = self._get_channel_binding_work(conn, lanlan_name, channel_kind, session_key)
        assert created is not None
        return created, target_session, True

    async def get_channel_binding(
        self, lanlan_name: str, channel_kind: str, session_key: str
    ) -> ChannelBinding | None:
        """Return the 1:1 channel binding for ``(lanlan_name, channel_kind, session_key)``, or None."""
        return await self.run(
            lambda conn: self._get_channel_binding_work(conn, lanlan_name, channel_kind, session_key)
        )

    def get_channel_binding_sync(
        self, lanlan_name: str, channel_kind: str, session_key: str
    ) -> ChannelBinding | None:
        """Synchronously return the 1:1 channel binding, or None."""
        return self.run_sync(
            lambda conn: self._get_channel_binding_work(conn, lanlan_name, channel_kind, session_key)
        )

    async def bind_channel_session(
        self,
        lanlan_name: str,
        channel_kind: str,
        session_key: str,
        *,
        session_id: str | None = None,
        name: str | None = None,
        workdir: str | None = None,
        session_dir: str | None = None,
        runtime_set: str = "builtin",
        memory_policy_json: str = "{}",
        title: str = "",
        duty: str = "",
        rotate: bool = False,
        expected_session_id: str | None = None,
    ) -> tuple[ChannelBinding, Session, bool]:
        """Atomically look up or create the 1:1 dialogue session bound to a channel."""
        return await self.run(
            lambda conn: self._bind_channel_session_work(
                conn,
                lanlan_name=lanlan_name,
                channel_kind=channel_kind,
                session_key=session_key,
                session_id=session_id,
                name=name,
                workdir=workdir,
                session_dir=session_dir,
                runtime_set=runtime_set,
                memory_policy_json=memory_policy_json,
                title=title,
                duty=duty,
                rotate=rotate,
                expected_session_id=expected_session_id,
            )
        )

    def bind_channel_session_sync(
        self,
        lanlan_name: str,
        channel_kind: str,
        session_key: str,
        *,
        session_id: str | None = None,
        name: str | None = None,
        workdir: str | None = None,
        session_dir: str | None = None,
        runtime_set: str = "builtin",
        memory_policy_json: str = "{}",
        title: str = "",
        duty: str = "",
        rotate: bool = False,
    ) -> tuple[ChannelBinding, Session, bool]:
        """Synchronously look up or create the 1:1 dialogue session bound to a channel."""
        return self.run_sync(
            lambda conn: self._bind_channel_session_work(
                conn,
                lanlan_name=lanlan_name,
                channel_kind=channel_kind,
                session_key=session_key,
                session_id=session_id,
                name=name,
                workdir=workdir,
                session_dir=session_dir,
                runtime_set=runtime_set,
                memory_policy_json=memory_policy_json,
                title=title,
                duty=duty,
                rotate=rotate,
            )
        )

    async def list_channel_bindings(
        self, *, lanlan_name: str | None = None, channel_kind: str | None = None
    ) -> list[ChannelBinding]:
        """Return persisted channel bindings, optionally filtered by character and channel kind."""
        return await self.run(
            lambda conn: self._list_channel_bindings_work(
                conn, lanlan_name=lanlan_name, channel_kind=channel_kind
            )
        )

    def list_channel_bindings_sync(
        self, *, lanlan_name: str | None = None, channel_kind: str | None = None
    ) -> list[ChannelBinding]:
        """Synchronously return persisted channel bindings."""
        return self.run_sync(
            lambda conn: self._list_channel_bindings_work(
                conn, lanlan_name=lanlan_name, channel_kind=channel_kind
            )
        )

    async def get_channel_binding_by_session(self, session_id: str) -> ChannelBinding | None:
        """Return the ``ChannelBinding`` bound to ``session_id``, or None."""
        clean = str(session_id or "").strip()
        if not clean:
            return None

        def work(conn: sqlite3.Connection) -> ChannelBinding | None:
            row = conn.execute(
                "SELECT * FROM channel_bindings WHERE session_id = ?",
                (clean,),
            ).fetchone()
            return _channel_binding(row) if row is not None else None

        return await self.run(work)

    # -- commissions ------------------------------------------------------

    def _insert(
        self, conn: sqlite3.Connection, values: dict[str, Any], *, source_message_ref: str | None = None, request: str = "",
        again: str = "",
    ) -> Commission:
        reserved = {"usage_allowed", "usage_refused", "wind_up_left"} & set(values)
        if reserved:
            raise ValueError(f"commission usage-limit fields cannot be set on insert: {sorted(reserved)}")
        now = self._clock()
        row: dict[str, Any] = {name: None for name in _COMMISSION_COLUMNS}
        row.update(
            id=_ledger_facade.new_commission_id(),
            user_text="",
            status="queued",
            status_reason="",
            created_at=now,
            updated_at=now,
            host_instance=self.instance,
            origin_trust_tier="T0",
            pr_delivery_requested=0,
            pr_auto_allowed=0,
            reported="",
            usage_refused=0,
            **{name: 0 for name in _USAGE_COLUMNS},
        )
        row.update(values)
        if row["status"] not in STATUSES:
            raise ValueError(f"unknown status {row['status']!r}")
        if row["source"] not in SOURCES:
            raise ValueError(f"unknown source {row['source']!r}")
        raw_ask_cap = row.get("ask_max_requests")
        if raw_ask_cap is not None:
            if isinstance(raw_ask_cap, bool) or not isinstance(raw_ask_cap, int) or raw_ask_cap < 1:
                raise ValueError(f"ask_max_requests must be a positive integer, got {raw_ask_cap!r}")
        tier = str(row.get("origin_trust_tier") or "T0")
        if tier not in _TRUST_TIER_RANK:
            raise ValueError(f"unknown origin_trust_tier {tier!r}")
        parent_id = row.get("parent_id")
        if parent_id:
            prow = conn.execute(
                "SELECT origin_trust_tier FROM commissions WHERE id = ?",
                (str(parent_id),),
            ).fetchone()
            if prow is not None:
                ptier = str(prow["origin_trust_tier"] or "T0")
                if _TRUST_TIER_RANK.get(ptier, 0) > _TRUST_TIER_RANK[tier]:
                    tier = ptier
        row["origin_trust_tier"] = tier
        columns = ", ".join(_COMMISSION_COLUMNS)
        marks = ", ".join("?" for _ in _COMMISSION_COLUMNS)
        conn.execute(
            f"INSERT INTO commissions ({columns}) VALUES ({marks})",
            [row[name] for name in _COMMISSION_COLUMNS],
        )
        if tier == "T2" and row.get("session_id"):
            conn.execute(
                "UPDATE sessions SET space_tainted = 1 WHERE id = ?",
                (str(row["session_id"]),),
            )
        filed = {"source": row["source"], "title": row["title"], **({"_request": request} if request else {}), **({"_again": again} if again else {})}
        try:
            _ledger_facade.call_audit.file_source(conn, row["id"], source_message_ref, now)
        except _ledger_facade.call_audit.AuditFull:
            # Filing ordinary work can continue. Preserve why the known
            # reference was lost in the existing filing event, never its value.
            filed["audit"] = _ledger_facade.call_audit.SOURCE_NOT_RECORDED
        self._event(conn, row["id"], "created", filed)
        commission = _commission(conn.execute("SELECT * FROM commissions WHERE id = ?", (row["id"],)).fetchone())
        assert commission is not None
        return commission

    async def create(
        self,
        *,
        unless: Callable[[list[Commission]], Commission | None] | None = None,
        source_message_ref: str | None = None,
        events: Iterable[tuple[str, dict[str, Any]]] = (),
        request: str = "",
        again: str = "",
        **values: Any,
    ) -> tuple[Commission, bool]:
        """File a commission. Returns ``(commission, created)``.

        ``unless`` is given the owner's active commissions and may return one
        of them; then nothing is filed and that one is returned with
        ``created`` False. Check and insert happen in one transaction, so two
        dispatches of the same request cannot both be filed. ``events`` are
        put on record with the commission in that transaction, after the
        one that says it was filed: what is to be known of it for as long
        as it is there, whatever becomes of whoever filed it. ``request``:
        the number of the page's request it is filed for (``request_on_record``).
        ``again``: the entry of the journal it says once more (``said_along``).
        """
        unknown = set(values) - set(_COMMISSION_COLUMNS)
        if unknown:
            raise ValueError(f"unknown commission fields: {sorted(unknown)}")
        filed_with = [(str(kind), dict(payload)) for kind, payload in events]

        def work(conn: sqlite3.Connection) -> tuple[Commission, bool]:
            if unless is not None:
                active = self._select(conn, lanlan_name=values.get("lanlan_name"), statuses=ACTIVE_STATUSES)
                existing = unless(active)
                if existing is not None:
                    return existing, False
            made = self._insert(conn, values, source_message_ref=source_message_ref, request=request, again=again)
            for kind, payload in filed_with:
                self._event(conn, made.id, kind, payload)
            return made, True

        commission, created = await self.run(work)
        if created:
            self._notify(commission, None)
        return commission, created

    async def create_if_wanted(
        self,
        *,
        wanted: Callable[[], bool],
        cron_claim_check: tuple[str, str | None, int, Callable[[], float]] | None = None,
        source_message_ref: str | None = None,
        events: Iterable[tuple[str, dict[str, Any]]] = (),
        **values: Any,
    ) -> Commission | None:
        """File a commission only if ``wanted()`` and any active cron claim still hold inside the transaction."""
        unknown = set(values) - set(_COMMISSION_COLUMNS)
        if unknown:
            raise ValueError(f"unknown commission fields: {sorted(unknown)}")
        filed_with = [(str(kind), dict(payload)) for kind, payload in events]

        def work(conn: sqlite3.Connection) -> Commission | None:
            if not wanted():
                return None
            if cron_claim_check is not None:
                job_id, expected_token, expected_sched_rev, clock_fn = cron_claim_check
                row = conn.execute(
                    "SELECT claim_token, schedule_revision, expires_at FROM cron_jobs WHERE id = ?",
                    (job_id,),
                ).fetchone()
                if row is None:
                    return None
                if int(row["schedule_revision"] or 0) != int(expected_sched_rev):
                    return None
                if expected_token is not None and row["claim_token"] != expected_token:
                    return None
                if row["expires_at"] is not None and float(clock_fn()) >= float(row["expires_at"]):
                    return None
            made = self._insert(conn, values, source_message_ref=source_message_ref)
            for kind, payload in filed_with:
                self._event(conn, made.id, kind, payload)
            return made

        commission = await self.run(work)
        if commission is not None:
            self._notify(commission, None)
        return commission

    async def get(self, commission_id: str) -> Commission | None:
        return await self.run(
            lambda conn: _commission(
                conn.execute("SELECT * FROM commissions WHERE id = ?", (commission_id,)).fetchone()
            )
        )

    async def get_as_of(self, commission_id: str) -> tuple[Commission | None, int | None, int, bool]:
        """Return a commission, which run of it that is (``run_of``), the row of ``events`` with which its status came to be what it is, and whether changes of its own wait to be seen to.

        That row is 0 while it is as it was filed. The changes are those it
        left in a worktree for the user to decide on (``TREE_STATES_WAITING``)
        or as a pull request: none another one left in the same session, and
        none of one that is stuck by its own word (``stopped``, as
        ``board.member_state`` has it).
        Read as one: read one after the other, how one run came to its end
        might be told of the next, which began in between.
        """

        def work(conn: sqlite3.Connection) -> tuple[Commission | None, int | None, int, bool]:
            row = conn.execute("SELECT * FROM commissions WHERE id = ?", (commission_id,)).fetchone()
            last = conn.execute("SELECT MAX(rowid) FROM events WHERE commission_id = ? AND type = 'status'", (commission_id,)).fetchone()
            states = (*sorted(TREE_STATES_WAITING), TREE_WAITING_FOR_PR)
            left = conn.execute(
                f"SELECT 1 FROM worktrees WHERE commission_id = ? AND COALESCE(reason, '') != 'stopped' "
                f"AND state IN ({', '.join('?' for _ in states)}) LIMIT 1",
                (commission_id, *states),
            ).fetchone()
            return _commission(row), self._run_of(conn, commission_id), int(last[0] or 0), left is not None

        return await self.run(work)

    async def permission_parent(self, commission_id: str) -> tuple[str | None, bool]:
        """Return the active parent link and whether this commission received another session's words."""
        row = await self.run(lambda db: db.execute(
            "SELECT c.parent_id, c.status, EXISTS (SELECT 1 FROM messages WHERE delivered_to = c.id) AS received "
            "FROM commissions c WHERE c.id = ?", (commission_id,),
        ).fetchone())
        if row is None or row["status"] not in ACTIVE_STATUSES:
            raise LookupError("the commission has ended or is unknown")
        return row["parent_id"], bool(row["received"])

    @staticmethod
    def _select(
        conn: sqlite3.Connection,
        *,
        lanlan_name: str | None = None,
        statuses: Iterable[str] | None = None,
        parent_id: str | None = None,
        session_id: str | None = None,
        updated_since: float | None = None,
        limit: int | None = None,
        oldest_first: bool = False,
    ) -> list[Commission]:
        clauses: list[str] = []
        params: list[Any] = []
        if session_id is not None:
            clauses.append("session_id = ?")
            params.append(session_id)
        if lanlan_name is not None:
            clauses.append("lanlan_name = ?")
            params.append(lanlan_name)
        if statuses is not None:
            wanted = sorted(set(statuses))
            clauses.append(f"status IN ({', '.join('?' for _ in wanted)})")
            params.extend(wanted)
        if parent_id is not None:
            clauses.append("parent_id = ?")
            params.append(parent_id)
        if updated_since is not None:
            clauses.append("updated_at >= ?")
            params.append(updated_since)
        sql = "SELECT * FROM commissions"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY created_at " + ("ASC" if oldest_first else "DESC") + ", rowid " + ("ASC" if oldest_first else "DESC")
        if limit is not None:
            sql += " LIMIT ?"
            params.append(int(limit))
        return [item for item in (_commission(row) for row in conn.execute(sql, params).fetchall()) if item]

    async def select(self, **criteria: Any) -> list[Commission]:
        """Return commissions, newest first unless ``oldest_first`` is set.

        Criteria: ``lanlan_name``, ``statuses``, ``parent_id``,
        ``session_id``, ``updated_since``, ``limit``, ``oldest_first``.
        """
        return await self.run(lambda conn: self._select(conn, **criteria))

    @staticmethod
    def _awaits_project_pr(conn: sqlite3.Connection, commission_id: str, workdir: str | None) -> bool:
        if not workdir:
            return False
        trees = conn.execute(
            "SELECT workdir FROM worktrees WHERE commission_id = ? AND pr_repository <> '' AND pr_optional = 0 "
            "AND state IN (?, ?)",
            (commission_id, "landing", TREE_WAITING_FOR_PR),
        )
        return any(_ledger_facade.same_directory(workdir, tree["workdir"]) for tree in trees)

    async def awaits_project_pr(self, commission_id: str) -> bool:
        """Return whether GitHub delivery prevents the commission from resuming."""
        def read(conn: sqlite3.Connection) -> bool:
            current = conn.execute("SELECT workdir, status FROM commissions WHERE id = ?", (commission_id,)).fetchone()
            # A working commission can receive follow-ups during automatic inspection, which also uses "landing".
            return (
                current is not None and current["status"] in ("blocked", "failed", "queued")
                and self._awaits_project_pr(conn, commission_id, current["workdir"])
            )

        return await self.run(read)

    def _moved_to_session(self, conn: sqlite3.Connection, commission_id: str, was: str, now: str) -> None:
        """Put on record that a commission is another session's from here on (for the journals of both)."""
        self._event(conn, commission_id, "moved_to_session", {"from": was, "to": now})
        places = [_session(conn.execute("SELECT * FROM sessions WHERE id = ?", (each,)).fetchone()) for each in (was, now)]
        if places[0] is not None and places[1] is not None:
            self._moved.append((commission_id, places[0], places[1]))
        self._session_changed(conn, was, "moved_out")

    def _transition(
        self,
        conn: sqlite3.Connection,
        commission_id: str,
        status: str,
        reason: str,
        values: dict[str, Any],
        only_from: frozenset[str] | None = None,
        *,
        unless_waiting_in_tree: bool = False,
        reviewed_pr_tree: str | None = None,
        waiting_for_project_pr: bool = False,
        only_run: int | None = None,
        unless_told_since: tuple[int, Collection[str]] | None = None,
        made: list[dict[str, Any]] | None = None,
        taken_up_for: int | None = None,
    ) -> Transition:
        if status not in STATUSES:
            raise ValueError(f"unknown status {status!r}")
        unknown = set(values) - _UPDATABLE
        if unknown:
            raise ValueError(f"fields a transition cannot set: {sorted(unknown)}")
        current = _commission(conn.execute("SELECT * FROM commissions WHERE id = ?", (commission_id,)).fetchone())
        if current is None:
            return Transition(False, None, None, "unknown commission")
        if only_run is not None and self._run_of(conn, commission_id) != only_run:
            # Before all else: what is said of its status below would be said of another run.
            return Transition(False, current, current.status, ANOTHER_RUN_REFUSAL)
        if status == current.status:
            return Transition(False, current, current.status, f"already {status}")
        if unless_told_since is not None and self._told_since(conn, commission_id, *unless_told_since):
            return Transition(False, current, current.status, TOLD_SINCE_REFUSAL)
        if only_from is not None and current.status not in only_from:
            return Transition(False, current, current.status, f"{current.status}, not {sorted(only_from)}")
        if (
            status in ("queued", "working") and current.status in ("blocked", "failed", "queued")
            and self._awaits_project_pr(conn, commission_id, current.workdir)
        ):
            return Transition(False, current, current.status, "its project pull request is still under review")
        if unless_waiting_in_tree and current.status == "blocked":
            marks = ", ".join("?" for _ in TREE_STATES_WAITING)
            waiting = conn.execute(
                f"SELECT 1 FROM worktrees WHERE commission_id = ? AND state IN ({marks}) LIMIT 1",
                (commission_id, *sorted(TREE_STATES_WAITING)),
            ).fetchone()
            if waiting is not None or self._awaits_project_pr(conn, commission_id, current.workdir):
                return Transition(False, current, current.status, WAITS_IN_TREE_REFUSAL)
        closes_pr = False
        if reviewed_pr_tree is not None:
            tree = _tree(conn.execute("SELECT * FROM worktrees WHERE id = ?", (reviewed_pr_tree,)).fetchone())
            closes_pr = (
                current.status in ("blocked", "failed") and status in ("done", "cancelled")
                and tree is not None and tree.state == TREE_WAITING_FOR_PR and bool(tree.pr_url)
                and tree.commission_id == commission_id and _ledger_facade.same_directory(current.workdir, tree.workdir)
            )
            if not closes_pr:
                return Transition(False, current, current.status, "commission no longer waits for this pull request")
        waits_for_pr = waiting_for_project_pr and status == "blocked" and current.status in ("failed", "queued")
        if status not in ALLOWED_TRANSITIONS[current.status] and not (closes_pr or waits_for_pr):
            refusal = f"{current.status} cannot become {status}"
            self._event(conn, commission_id, "transition_refused", {"from": current.status, "to": status, "reason": reason})
            return Transition(False, current, current.status, refusal)

        if status in ENDED_STATUSES and current.status in ("working", "waiting_user"):
            # What it did not hear by now it is told as it goes on, and may have been handed: its runtime, or the host itself,
            # may have gone away before that was put down. None of it is to be had back from here on.
            self._waits_no_more(conn, commission_id, self._unheard(conn, commission_id))
        now = self._clock()
        if (current.status in ENDED_STATUSES and current.ended_at is not None
                and current.ended_at <= now - _ledger_facade.call_audit.RETENTION):
            # Resuming it or setting a later end time must not bring expired calls back.
            _ledger_facade.call_audit.reclaim(conn, now, force=True)
        changes: dict[str, Any] = dict(values)
        changes.update(status=status, status_reason=reason, updated_at=now, host_instance=self.instance)
        if status == "working":
            if current.started_at is None:
                changes.setdefault("started_at", now)
            changes["ended_at"] = None
            # As what it is worked on from here: the preset of its session (of the one a copy was made of).
            worked_as = self._preset_of(conn, changes.get("session_id", current.session_id))
            if worked_as:
                changes["preset"] = worked_as
        if status in ENDED_STATUSES:
            changes.setdefault("ended_at", now)
        if status in ENDED_STATUSES or current.status in ENDED_STATUSES:
            # Entering an ended status closes the current round; leaving an
            # ended status opens a fresh round. Resting commissions move
            # between ``working`` and ``queued`` without touching ENDED_STATUSES,
            # so their refusal and remaining wind-up requests stay on record.
            changes["wind_up_left"] = None
            if current.parent_id is None:
                changes["usage_refused"] = 0
        if status != "waiting_user":
            changes.setdefault("pending_question", None)
        # Whatever it becomes, it no longer rests: it is taken up, or over.
        changes["resting_since"] = None
        assignments = ", ".join(f"{name} = ?" for name in changes)
        conn.execute(
            f"UPDATE commissions SET {assignments} WHERE id = ?",
            [*changes.values(), commission_id],
        )
        if changes.get("session_id") and current.session_id and changes["session_id"] != current.session_id:
            self._moved_to_session(conn, commission_id, current.session_id, str(changes["session_id"]))
        moved: dict[str, Any] = {"from": current.status, "to": status, "reason": reason}
        if made:
            # What it handed over with this end, as its archive has it: that keeps only what it handed over last.
            moved["_made"] = [dict(item) for item in made if isinstance(item, dict)]
        if taken_up_for is not None:
            moved["_for"] = taken_up_for
        # The question it waits on: the one given with the move, or else the
        # one it has (written before, with ``update``).
        asked = changes["pending_question"] if "pending_question" in changes else current.pending_question
        if status == "waiting_user" and asked:
            # What it asks, kept with the move: the commission keeps its
            # question only while it waits, and a replay shows it after.
            # Never what it would do or with what (``question_text``).
            moved["question"], moved["question_kind"] = _ledger_facade.question_text(asked)
        if status in ENDED_STATUSES and status != "cancelled":
            # What the user said, was told would be passed on, and the task agent is not known to have:
            # which rows show it, for a page to mark. With the move, so that no end is without it.
            unsaid = [self._shown_by(conn, row) for row in self._unsaid(conn, commission_id, "waiting")]
            if unsaid:
                moved["_untold"] = unsaid
        self._event(conn, commission_id, "status", moved)
        if status == "waiting_user" and asked:
            # The question as the journal shows it, as it is put: what it is about, and its id. The
            # only way a commission comes to ask (``ask_view`` never keeps what it would be given).
            from nekopower.host.journal.kinds import ask_view

            self._event(conn, commission_id, "asked", ask_view(asked))
        if status in ENDED_STATUSES:
            # What it asked to be woken for goes with it, in the same
            # transaction: nothing wakes a commission that is over, and
            # nothing of it is left to be found by a stop that comes later.
            conn.execute(
                "UPDATE wake_requests SET status = 'void', status_reason = ? "
                "WHERE commission_id = ? AND status = 'pending'",
                (COMMISSION_OVER_REASON, commission_id),
            )
            # What the host had to tell it and had not yet handed over.
            conn.execute(
                "UPDATE messages SET status = 'void', status_reason = ? WHERE status = 'queued' "
                "AND kind != 'note' AND id IN (SELECT message_id FROM wake_requests "
                "WHERE commission_id = ? AND message_id IS NOT NULL)",
                (COMMISSION_OVER_REASON, commission_id),
            )
            # (What was handed over and is not on record as taken stays as
            # it is: the session may have taken it, and say so in a moment.
            # Where it did not, it is dropped as it would be made pending
            # again: ``_unfire``.)
        if status in FINAL_STATUSES:
            # What was said to it and it is not known to have is for nobody now. (Of one that is
            # stuck it stays: it is told once the user takes it up again.)
            self._carried_no_further(conn, commission_id)
            self._settle_to_tell(conn, "commission_id = ?", (commission_id,), state="void", reason=COMMISSION_OVER_REASON, now=now)
        session_id = changes.get("session_id", current.session_id)
        if session_id:
            # A session is as old as the last change of any commission in it,
            # and at work, or waiting for the user, when a commission in it
            # is. (That it is closed, no runtime having it open any more, is
            # written by whoever closed it.)
            stands = {"working": "running", "waiting_user": "waiting"}.get(status)
            tainted = (
                str(changes.get("origin_trust_tier", current.origin_trust_tier) or "T0") == "T2"
            )
            if tainted:
                conn.execute(
                    "UPDATE sessions SET last_active_at = ?, status = COALESCE(?, status), space_tainted = 1 WHERE id = ?",
                    (now, stands, session_id),
                )
            else:
                conn.execute(
                    "UPDATE sessions SET last_active_at = ?, status = COALESCE(?, status) WHERE id = ?",
                    (now, stands, session_id),
                )
        if current.status == "waiting_user":
            # No longer waiting: a question of it not yet delivered is out of
            # date (answered, stopped or failed) and must not reach her now.
            conn.execute(
                "DELETE FROM outbox WHERE commission_id = ? AND kind = 'question' AND sent_at IS NULL",
                (commission_id,),
            )
            # Nor has the answer to it a place any more among what is said to the task agent.
            self._settle_to_tell(
                conn, "commission_id = ? AND text IS NULL", (commission_id,), state="void", reason="its question is gone", now=now,
            )
        updated = _commission(conn.execute("SELECT * FROM commissions WHERE id = ?", (commission_id,)).fetchone())
        asks = (updated.question() or {}) if status == "waiting_user" and updated is not None else {}
        if asks.get("kind") in QUESTIONS_ANSWERED_IN_WORDS and asks.get("id"):
            # The answer has its place from here on: before all that is said while it is waited for.
            # (With what is asked: a session that comes to be told it later may have none of that. The task agent
            # wrote it, with what its session holds in mind: where that was read outside, so may this be.)
            self._to_tell(
                conn, commission_id, "answer", None, question_id=str(asks["id"]),
                more={"asked": {name: asks[name] for name in ("question", "details", "questions") if asks.get(name)}},
                tainted=bool(updated.session_id) and self._session_is_tainted_conn(conn, str(updated.session_id)),
            )
        reached = self._level_reached(conn, updated) if status == "done" and updated is not None else None
        return Transition(True, updated, current.status, level_up=reached)

    @staticmethod
    def _preset_of(conn: sqlite3.Connection, session_id: str | None) -> str:
        """Return the preset a session works as: for a copy, that of the session it was made of; "" for none."""
        for _ in range(64):
            if not session_id:
                break
            row = conn.execute("SELECT kind, preset, forked_from FROM sessions WHERE id = ?", (session_id,)).fetchone()
            if row is None:
                break
            if row["kind"] != "fork":
                return str(row["preset"] or "")
            session_id = row["forked_from"]
        return ""

    def _level_reached(self, conn: sqlite3.Connection, commission: Commission) -> dict[str, Any] | None:
        """Put on record that the commission just done brought its task agent to a level; return what was reached.

        None, with nothing written, for one that counts for no task
        agent (``growth.COUNTED``), and where the level is the one it
        had. Read and written in the transaction of the move: what
        two commissions done at once bring is each counted once.
        """
        if commission.parent_id is not None or commission.source == "session":
            return None
        agent_id = _ledger_facade.growth.read_agent_of(conn, commission.session_id)
        if agent_id is None:
            return None
        done = _ledger_facade.growth.read_done(conn, agent_id)
        level, was = _ledger_facade.growth.level_of(done), _ledger_facade.growth.level_of(done - 1)
        if level <= was:
            return None
        row = conn.execute(
            "SELECT a.session_id, s.name, s.preset, s.title FROM agents a JOIN sessions s ON s.id = a.session_id "
            "WHERE a.id = ?",
            (agent_id,),
        ).fetchone()
        if row is None:
            return None
        noted = {"level": level, "was": was, "done": done, "commission": commission.id}
        self._agent_event(conn, agent_id, commission.session_id, "level_up", noted)
        return {
            "agent_id": agent_id, "session_id": str(row["session_id"]), "name": str(row["name"]),
            "preset": str(row["preset"] or ""), "title": str(row["title"] or ""), "lang": commission.lang or "", **noted,
        }

    async def transition(
        self,
        commission_id: str,
        status: str,
        *,
        reason: str = "",
        outbox: Iterable[tuple[str, dict[str, Any]]] = (),
        only_from: Iterable[str] | None = None,
        unless_waiting_in_tree: bool = False,
        reviewed_pr_tree: str | None = None,
        keep_reviewed_pr: bool = False,
        only_run: int | None = None,
        unless_told_since: tuple[int, Collection[str]] | None = None,
        leveled: LevelTold | None = None,
        archive_full_result: str | None = None,
        archive_artifacts: list[dict[str, Any]] | None = None,
        preserve_archive_full_result: bool = False,
        taken_up_for: int | None = None,
        stuck_on: dict[str, Any] | None = None,
        **values: Any,
    ) -> Transition:
        """Move a commission to ``status`` if ``ALLOWED_TRANSITIONS`` permits it.

        With ``only_from``, the move is also refused unless the commission is
        in one of those statuses, checked in the same transaction. With
        ``unless_waiting_in_tree``, it is also refused while the commission
        is stuck (``blocked``) and a git worktree of its waits for the user
        to have it landed (``TREE_STATES_WAITING``), checked in the same
        transaction: a worktree that comes to wait a moment before cannot be
        missed. Only while it is stuck: one taken up again (queued, or at
        work) keeps its worktree on record as it was left until it is at
        work in it, and does not wait for the user. With ``only_run``, it is
        also refused (``ANOTHER_RUN_REFUSAL``) unless that is the run of the
        commission (``run_of``), checked in the same transaction: one that
        ended and was taken up again a moment before is left alone. With
        ``unless_told_since`` (what the user knew of it as they took it back:
        the last row there was, and the numbers of what they had just said),
        it is also refused (``TOLD_SINCE_REFUSAL``) where they told it more
        than that. None of these refusals is noted as an event.

        With ``reviewed_pr_tree``, the move settles only a blocked or failed commission
        whose own worktree still awaits the pull request's outcome.
        ``keep_reviewed_pr`` transfers that worktree to the user in the same
        transaction as the commission's settlement.

        This is the only way a status changes. A refused move changes nothing
        and is recorded as a ``transition_refused`` event; in particular a
        cancelled commission stays cancelled. ``values`` are further columns
        written together with an accepted move.

        ``outbox`` holds ``(kind, payload)`` reports for the main server. They
        are stored in the same transaction as an accepted move, and not at all
        when the move is refused, so a commission never ends without the
        report that says so, nor is a report left for a move that did not
        happen. Their row ids are in ``Transition.outbox_ids``.

        ``leveled`` is given each of them, with what was reached, where
        the move brought the commission's task agent to a level
        (``Transition.level_up``), and returns the payload to store:
        whether a level is reached is known only in this transaction.
        It runs on the ledger's thread. Should it raise, the reports
        are stored as they were given: the move stands either way.

        ``archive_full_result`` and ``archive_artifacts``, when given, are
        written into ``commission_archives`` in the same transaction as an
        accepted move and skipped if the move is refused. The latter are
        kept with the move as well: the journal shows them with that end,
        and they can be had after another end handed over something else.

        ``taken_up_for`` is kept with a move that takes the commission up
        again: the row (``told``) of the sentence that does. Taken back,
        that takes the move with it (``take_back_going_on``).

        ``stuck_on``, with a move to ``blocked``: the runtime that cannot
        take the commission, or whose account has to be seen to, and why
        (``stuck_on_runtime``). It is on record before the status, in the same
        transaction: whoever reads that the commission is stuck finds on what.
        One that failed, or was stuck on something else before, and was at
        work again all the same, goes back to waiting for its turn on the way,
        which the listeners are told of as well: written on its own, that
        would leave it there with nobody to start it wherever the rest cannot
        be written. What the move is refused for is looked at as the
        commission stood before that; refused, none of it is written.
        """
        if stuck_on is not None and (status != "blocked" or reviewed_pr_tree is not None):
            raise ValueError(f"what a commission is stuck on goes with its being blocked, not {status!r}, and with no pull request's outcome")
        reports = [(kind, dict(payload)) for kind, payload in outbox]
        sources = None if only_from is None else frozenset(only_from)
        on_the_way: list[Transition] = []

        def work(conn: sqlite3.Connection) -> Transition:
            on_the_way.clear()
            only: dict[str, Any] = {
                "only_from": sources, "unless_waiting_in_tree": unless_waiting_in_tree, "only_run": only_run,
                "unless_told_since": unless_told_since,
            }
            row = None
            if stuck_on is not None:
                row = conn.execute(
                    f"SELECT status FROM commissions WHERE id = ? AND status NOT IN ({', '.join('?' for _ in FINAL_STATUSES)})",
                    (commission_id, *FINAL_STATUSES),
                ).fetchone()
            if row is not None:
                conn.execute("SAVEPOINT stuck_on")
                if row["status"] in ENDED_STATUSES:
                    back = self._transition(conn, commission_id, "queued", "taken up again", {}, **only)
                    if not back.applied:
                        return back
                    on_the_way.append(back)
                    # (Looked at by that, as it stood. Waiting for its turn it can be blocked whatever they say.)
                    only = {}
                self._event(conn, commission_id, "runtime_unavailable", stuck_on)
            moved = self._transition(
                conn, commission_id, status, reason, values, **only, reviewed_pr_tree=reviewed_pr_tree,
                made=archive_artifacts, taken_up_for=taken_up_for,
            )
            if not moved.applied:
                if row is not None:
                    conn.execute("ROLLBACK TO stuck_on")
                return moved
            if reviewed_pr_tree is not None and keep_reviewed_pr:
                conn.execute(
                    "UPDATE worktrees SET state = 'kept', reason = '', conflicts = '[]', updated_at = ? WHERE id = ?",
                    (self._clock(), reviewed_pr_tree),
                )
            if archive_full_result is not None or archive_artifacts is not None:
                self._save_archive_full_result_conn(
                    conn,
                    commission_id,
                    full_result=archive_full_result,
                    artifacts=archive_artifacts,
                    preserve_existing_full_result=preserve_archive_full_result,
                    prepend_to_existing_full_result=reviewed_pr_tree is not None,
                )
            if not reports:
                return moved
            stored = reports
            if moved.level_up is not None and leveled is not None:
                try:
                    stored = [(kind, leveled(kind, payload, moved.level_up)) for kind, payload in reports]
                except Exception:  # noqa: BLE001 - a sentence about a level never costs the move and its report
                    # (Raised here it would take the whole transaction back: the commission would
                    # stay at work with nothing reported.)
                    logger.warning("telling of the level commission %s brought failed", commission_id, exc_info=True)
                    stored = reports
            ids = tuple(self._outbox_insert(conn, commission_id, kind, payload) for kind, payload in stored)
            return replace(moved, outbox_ids=ids)

        result = await self.run(work)
        for each in (*on_the_way, result):
            if each.applied:
                self._notify(each.commission, each.previous)
        return result

    async def update(self, commission_id: str, **values: Any) -> Commission | None:
        """Write columns other than the status."""
        unknown = set(values) - _UPDATABLE
        if unknown:
            raise ValueError(f"fields that cannot be updated: {sorted(unknown)}")

        return await self.run(lambda conn: self._write(conn, commission_id, values))

    def _write(self, conn: sqlite3.Connection, commission_id: str, values: dict[str, Any]) -> Commission | None:
        """Write these columns (none of them the status) and return the commission; None for an unknown one."""
        if values:
            propagate_taint_to: str | None = None
            if "session_id" in values and values["session_id"]:
                prev = conn.execute(
                    "SELECT session_id, status, origin_trust_tier FROM commissions WHERE id = ?",
                    (commission_id,),
                ).fetchone()
                new_sid = str(values["session_id"])
                if prev is not None and str(prev["origin_trust_tier"] or "T0") == "T2":
                    propagate_taint_to = new_sid
                if prev is not None and prev["session_id"] and str(prev["session_id"]) != new_sid:
                    old_sid = str(prev["session_id"])
                    old_srow = conn.execute(
                        "SELECT kind, forked_from FROM sessions WHERE id = ?",
                        (old_sid,),
                    ).fetchone()
                    if old_srow is not None and old_srow["kind"] == "fork" and old_srow["forked_from"] == new_sid:
                        had_copy = (
                            prev["status"] != "queued"
                            or conn.execute(
                                "SELECT 1 FROM events WHERE commission_id = ? "
                                "AND type IN ('carried_on_in_copy', 'handed_back', 'back_from_copy') LIMIT 1",
                                (commission_id,),
                            ).fetchone()
                            is not None
                        )
                        if had_copy and self._session_is_tainted_conn(conn, old_sid):
                            propagate_taint_to = new_sid
            moved_from = None
            if "session_id" in values and values["session_id"]:
                was = conn.execute("SELECT session_id FROM commissions WHERE id = ?", (commission_id,)).fetchone()
                if was is not None and was["session_id"] and str(was["session_id"]) != str(values["session_id"]):
                    moved_from = str(was["session_id"])
            changes = {**values, "updated_at": self._clock()}
            assignments = ", ".join(f"{name} = ?" for name in changes)
            conn.execute(
                f"UPDATE commissions SET {assignments} WHERE id = ?",
                [*changes.values(), commission_id],
            )
            if moved_from is not None:
                self._moved_to_session(conn, commission_id, moved_from, str(values["session_id"]))
            if propagate_taint_to is not None:
                conn.execute(
                    "UPDATE sessions SET space_tainted = 1 WHERE id = ?",
                    (propagate_taint_to,),
                )
        return _commission(conn.execute("SELECT * FROM commissions WHERE id = ?", (commission_id,)).fetchone())

    async def file_under_project(self, commission_id: str, project: str, **values: Any) -> Commission | None:
        """Put a commission filed with no project under one, and note it, in one transaction.

        Noted as an event of its own (``filed_under_project``): whoever
        read what happened in the project and passed over its filing, as
        it was no project's then, finds this after where it read up to.
        Both are on record, or neither. ``values`` are other columns
        written with it (its working directory; the session and the
        commission it goes on with). Once only: a commission that is a
        project's already keeps it, and only ``values`` are written. None
        for an unknown commission.
        """
        unknown = set(values) - _UPDATABLE
        if unknown:
            raise ValueError(f"fields that cannot be written with the project: {sorted(unknown)}")

        def work(conn: sqlite3.Connection) -> Commission | None:
            current = _commission(conn.execute("SELECT * FROM commissions WHERE id = ?", (commission_id,)).fetchone())
            if current is None:
                return None
            if current.project is not None:
                return self._write(conn, commission_id, values)
            filed = self._write(conn, commission_id, {**values, "project": project})
            self._event(conn, commission_id, "filed_under_project", {"project": project})
            return filed

        return await self.run(work)

    # -- usage ------------------------------------------------------------

    @staticmethod
    def _root(conn: sqlite3.Connection, commission_id: str) -> sqlite3.Row | None:
        """Return the commission no task agent started that a commission descends from (itself, if it is one)."""
        seen: set[str] = set()
        current: str | None = commission_id
        row = None
        while current and current not in seen:
            seen.add(current)
            found = conn.execute("SELECT * FROM commissions WHERE id = ?", (current,)).fetchone()
            if found is None:
                break
            row = found
            current = found["parent_id"]
        return row

    async def add_usage(
        self,
        *,
        session_id: str | None = None,
        commission_id: str | None = None,
        requests: int = 1,
        tokens_in: int = 0,
        tokens_out: int = 0,
        cache_read: int = 0,
        cache_write: int = 0,
        context_tokens: int | None = None,
    ) -> None:
        """Add what model requests used to a session and to the commission they were made for.

        With the session (``session_id``), and with the commission
        (``commission_id``) and every commission it descends from: what a
        task agent started by another uses is that one's as well, up to
        the commission no task agent started. Either may be left out: a
        request made for no commission (the host summing up a session
        nothing is at work in) is the session's alone. ``context_tokens``,
        when given, is how long the session's conversation was as of the
        request. Nothing else of a commission changes, and nobody is told.
        """
        # The columns that are counted, and no other: in the order of ``_USAGE_COLUMNS``.
        amounts = (requests, tokens_in, tokens_out, cache_read, cache_write)
        added = {name: max(0, int(amount)) for name, amount in zip(_USAGE_COLUMNS, amounts, strict=True)}
        assignments = ", ".join(f"{name} = {name} + ?" for name in added)

        def work(conn: sqlite3.Connection) -> None:
            if session_id:
                conn.execute(f"UPDATE sessions SET {assignments} WHERE id = ?", [*added.values(), session_id])
                if context_tokens is not None and context_tokens > 0:
                    conn.execute(
                        "UPDATE sessions SET context_tokens = ? WHERE id = ?", (int(context_tokens), session_id)
                    )
            seen: set[str] = set()
            current = commission_id
            while current and current not in seen:
                seen.add(current)
                conn.execute(f"UPDATE commissions SET {assignments} WHERE id = ?", [*added.values(), current])
                row = conn.execute("SELECT parent_id FROM commissions WHERE id = ?", (current,)).fetchone()
                current = row["parent_id"] if row is not None else None

        await self.run(work)

    async def usage_standing(self, commission_id: str) -> UsageStanding | None:
        """Return how much the work a commission belongs to has used and how much it may; None for an unknown one."""

        def work(conn: sqlite3.Connection) -> UsageStanding | None:
            row = conn.execute("SELECT wind_up_left FROM commissions WHERE id = ?", (commission_id,)).fetchone()
            root = _commission(self._root(conn, commission_id))
            if row is None or root is None:
                return None
            return UsageStanding(
                root.id,
                root.tokens,
                root.usage_allowed,
                bool(root.usage_refused),
                row["wind_up_left"],
            )

        return await self.run(work)

    async def allow_usage(self, commission_id: str, tokens: int) -> UsageStanding | None:
        """Let the work a commission belongs to use ``tokens`` more than it has used by now.

        Written with the commission no task agent started, from what it
        has used when this is written: what was used while the user was
        being asked is not taken from what they allowed. Also clears any
        current-round refusal on the root and wind-up countdowns on its
        commission tree.
        """

        def work(conn: sqlite3.Connection) -> UsageStanding | None:
            root = _commission(self._root(conn, commission_id))
            if root is None:
                return None
            allowed = root.tokens + max(0, int(tokens))
            conn.execute(
                "UPDATE commissions SET usage_allowed = ?, usage_refused = 0 WHERE id = ?",
                (allowed, root.id),
            )
            conn.execute(
                "WITH RECURSIVE tree(id) AS ("
                "SELECT ? UNION ALL "
                "SELECT c.id FROM commissions c JOIN tree t ON c.parent_id = t.id"
                ") UPDATE commissions SET wind_up_left = NULL WHERE id IN (SELECT id FROM tree)",
                (root.id,),
            )
            self._event(conn, root.id, "usage_allowed", {"used": root.tokens, "allowed": allowed})
            return UsageStanding(root.id, root.tokens, allowed, False, None)

        return await self.run(work)

    async def note_usage_refusal(
        self, commission_id: str, *, wind_up_left: int | None = None
    ) -> UsageStanding | None:
        """Persist current-round usage refusal on the root and optional remaining wind-up steps on ``commission_id``.

        State table for per-round usage refusal and wind-up (columns ``usage_refused``
        and ``wind_up_left`` on ``commissions``):

        - U0 working (refused=0, wind_up=NULL) --user denies--> refused=1 on root,
          wind_up=max(0, R-1) on commission (skipped if already in ENDED_STATUSES)
        - U1 working (wind_up=N > 0) --budget step--> wind_up=N-1 (``set_usage_wind_up``)
        - U2 working (wind_up=0) --budget step--> status='blocked' -> U5 clears both
        - U3 working (resting) -> queued -> working: both columns preserved across rest
          and host restart (``_reconcile`` leaves resting commissions untouched)
        - U4 allow_usage: raises ``usage_allowed``, clears ``usage_refused=0`` on root
          and ``wind_up_left=NULL`` across its commission tree
        - U5/U6 entering or leaving ``ENDED_STATUSES`` in ``_transition``: clears
          ``wind_up_left=NULL`` on commission and ``usage_refused=0`` when root
        """

        def work(conn: sqlite3.Connection) -> UsageStanding | None:
            row = conn.execute(
                "SELECT id, status, wind_up_left FROM commissions WHERE id = ?",
                (commission_id,),
            ).fetchone()
            root = _commission(self._root(conn, commission_id))
            if row is None or root is None:
                return None
            refused = bool(root.usage_refused)
            if root.status not in ENDED_STATUSES:
                conn.execute("UPDATE commissions SET usage_refused = 1 WHERE id = ?", (root.id,))
                refused = True
            stored_left = row["wind_up_left"]
            if wind_up_left is not None and row["status"] not in ENDED_STATUSES:
                stored_left = max(0, int(wind_up_left))
                conn.execute(
                    "UPDATE commissions SET wind_up_left = ? WHERE id = ?",
                    (stored_left, commission_id),
                )
            return UsageStanding(root.id, root.tokens, root.usage_allowed, refused, stored_left)

        return await self.run(work)

    async def set_usage_wind_up(self, commission_id: str, wind_up_left: int) -> bool:
        """Persist the remaining wrap-up request count for a live (non-ended) commission."""
        ended = tuple(sorted(ENDED_STATUSES))
        marks = ", ".join("?" for _ in ended)
        remaining = max(0, int(wind_up_left))

        def work(conn: sqlite3.Connection) -> bool:
            cursor = conn.execute(
                f"UPDATE commissions SET wind_up_left = ? WHERE id = ? AND status NOT IN ({marks})",
                (remaining, commission_id, *ended),
            )
            return cursor.rowcount > 0

        return await self.run(work)

    # -- cron jobs --------------------------------------------------------

    def _note_cron_claim(
        self,
        job: CronJob | None,
        *,
        bump_user_edit: bool = False,
        bump_manual_disable: bool = False,
    ) -> None:
        if job is not None:
            prev = self._cron_claims.get(job.id)
            edit_rev = (prev[4] if prev is not None else 0) + (1 if bump_user_edit else 0)
            disable_rev = (prev[5] if prev is not None else 0) + (1 if bump_manual_disable else 0)
            self._cron_claims[job.id] = (
                job.claim_token,
                job.schedule_revision,
                job.expires_at,
                bool(job.enabled),
                edit_rev,
                disable_rev,
            )

    def _seed_cron_claim(self, job: CronJob | None) -> None:
        if job is not None:
            self._cron_claims.setdefault(
                job.id, (job.claim_token, job.schedule_revision, job.expires_at, bool(job.enabled), 0, 0)
            )

    def cron_user_edit_rev(self, job_id: str) -> int | None:
        """Return the current user schedule/enabled edit revision cached for ``job_id``, or None."""
        state = self._cron_claims.get(job_id)
        return None if state is None else state[4]

    def cron_manual_disable_rev(self, job_id: str) -> int | None:
        """Return the explicit-disable generation cached for ``job_id``, or None."""
        state = self._cron_claims.get(job_id)
        return None if state is None else state[5]

    def cron_claim_live(
        self, job_id: str, claim_token: str | None, schedule_revision: int, now: float
    ) -> bool:
        """Synchronously check whether a committed cron claim still exists, matches revision, and is unexpired."""
        state = self._cron_claims.get(job_id)
        if state is None:
            return False
        cur_token, cur_rev, cur_expires, _cur_enabled, _cur_edit_rev, _cur_disable_rev = state
        if cur_rev != schedule_revision:
            return False
        if claim_token is not None and cur_token != claim_token:
            return False
        if cur_expires is not None and now >= cur_expires:
            return False
        return True

    def cron_queued_live(self, job_id: str, expected_user_edit_rev: int, now: float) -> bool:
        """Synchronously check whether a handed-over queued cron run is still wanted.

        Separates explicit user schedule/enabled edits (``user_edit_rev``) from
        automatic subsequent claims so an earlier queued occurrence is cancelled
        when the job is deleted, explicitly disabled, rescheduled, or expired,
        but is not cancelled merely because a later automatic tick claimed the
        final occurrence before ``expires_at``.
        """
        state = self._cron_claims.get(job_id)
        if state is None:
            return False
        _cur_token, _cur_rev, cur_expires, _cur_enabled, cur_edit_rev, _cur_disable_rev = state
        if cur_edit_rev != expected_user_edit_rev:
            return False
        if cur_expires is not None and now >= cur_expires:
            return False
        return True

    def cron_manual_queued_live(self, job_id: str, expected_disable_rev: int | None) -> bool:
        """Check whether a queued manual ``run_now`` commission is still wanted.

        Allows running a job that was already disabled before ``run_now`` was
        invoked, while permanently cancelling it if the job is deleted or
        explicitly disabled after being queued (even if re-enabled later).
        """
        state = self._cron_claims.get(job_id)
        if state is None:
            return False
        _cur_token, _cur_rev, _cur_expires, _cur_enabled, _cur_edit_rev, cur_disable_rev = state
        if expected_disable_rev is not None and cur_disable_rev != expected_disable_rev:
            return False
        return True

    def cron_exists_cached(self, job_id: str) -> bool:
        """Return whether a cron job id is currently present in the committed in-memory cache."""
        return job_id in self._cron_claims

    async def cron_create(self, *, max_jobs: int | None = None, **values: Any) -> CronJob:
        """Persist a new scheduled cron job, optionally enforcing ``max_jobs`` atomically."""
        unknown = set(values) - set(_CRON_COLUMNS)
        if unknown:
            raise ValueError(f"unknown cron job fields: {sorted(unknown)}")

        def work(conn: sqlite3.Connection) -> CronJob:
            if max_jobs is not None:
                count_row = conn.execute("SELECT COUNT(*) AS n FROM cron_jobs").fetchone()
                if count_row is not None and int(count_row["n"]) >= max_jobs:
                    raise ValueError("too_many_jobs")
            now = self._clock()
            row: dict[str, Any] = {name: None for name in _CRON_COLUMNS}
            row.update(
                id=_ledger_facade.new_cron_job_id(),
                name="",
                schedule="",
                recurring=1,
                prompt="",
                lanlan_name="",
                delivery="passive",
                jitter_seconds=0.0,
                enabled=1,
                created_at=now,
                updated_at=now,
                last_status="",
                missed_count=0,
                catch_up=1,
                revision=0,
                schedule_revision=0,
                claim_token=None,
            )
            row.update(values)
            row["recurring"] = 1 if row["recurring"] else 0
            row["enabled"] = 1 if row["enabled"] else 0
            row["catch_up"] = 1 if row["catch_up"] else 0
            row["revision"] = int(row.get("revision") or 0)
            row["schedule_revision"] = int(row.get("schedule_revision") or 0)
            columns = ", ".join(_CRON_COLUMNS)
            marks = ", ".join("?" for _ in _CRON_COLUMNS)
            conn.execute(
                f"INSERT INTO cron_jobs ({columns}) VALUES ({marks})",
                [row[name] for name in _CRON_COLUMNS],
            )
            created = _cron_job(conn.execute("SELECT * FROM cron_jobs WHERE id = ?", (row["id"],)).fetchone())
            assert created is not None
            return created

        return await self.run(work, written=self._note_cron_claim)

    async def cron_get(self, job_id: str) -> CronJob | None:
        """Return one cron job by id, or None."""

        def work(conn: sqlite3.Connection) -> CronJob | None:
            return _cron_job(conn.execute("SELECT * FROM cron_jobs WHERE id = ?", (job_id,)).fetchone())

        return await self.run(work, written=self._seed_cron_claim)

    async def cron_list(
        self, *, lanlan_name: str | None = None, enabled_only: bool = False, limit: int = 200
    ) -> list[CronJob]:
        """Return persisted cron jobs, newest first."""

        def work(conn: sqlite3.Connection) -> list[CronJob]:
            clauses: list[str] = []
            params: list[Any] = []
            if lanlan_name is not None:
                clauses.append("lanlan_name = ?")
                params.append(lanlan_name)
            if enabled_only:
                clauses.append("enabled = 1")
            where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
            params.append(limit)
            rows = conn.execute(
                f"SELECT * FROM cron_jobs{where} ORDER BY created_at DESC LIMIT ?",
                params,
            ).fetchall()
            return [job for row in rows if (job := _cron_job(row)) is not None]

        return await self.run(work, written=lambda jobs: [self._seed_cron_claim(j) for j in jobs] and None)

    async def cron_count(self) -> int:
        """Return total number of stored cron jobs."""

        def work(conn: sqlite3.Connection) -> int:
            row = conn.execute("SELECT COUNT(*) AS n FROM cron_jobs").fetchone()
            return int(row["n"]) if row is not None else 0

        return await self.run(work)

    async def cron_update(
        self,
        job_id: str,
        *,
        clear_claim_token: str | None = None,
        only_if_dispatching_status: bool = False,
        preserve_claim: bool = False,
        expected_revision: int | None = None,
        explicit_disable: bool | None = None,
        **changes: Any,
    ) -> CronJob | None:
        """Update allowed fields on a cron job; return the updated job or None if missing.

        When ``expected_revision`` is provided, raises ``CronRevisionConflict`` if
        the row still exists but was modified concurrently.
        """
        unknown = set(changes) - _CRON_UPDATABLE
        if unknown:
            raise ValueError(f"cron job fields that cannot be updated: {sorted(unknown)}")

        schedule_edit = bool(set(changes) & _CRON_SCHEDULE_FIELDS) and not preserve_claim
        is_explicit_disable = (
            bool(explicit_disable)
            if explicit_disable is not None
            else (("enabled" in changes) and (not bool(changes["enabled"])) and (not preserve_claim))
        )

        def work(conn: sqlite3.Connection) -> CronJob | None:
            if not conn.execute("SELECT 1 FROM cron_jobs WHERE id = ?", (job_id,)).fetchone():
                return None
            updates = dict(changes)
            for flag in ("recurring", "enabled", "catch_up"):
                if flag in updates:
                    updates[flag] = 1 if updates[flag] else 0
            updates["updated_at"] = self._clock()
            dispatch_cond = "last_status = 'dispatching'"
            dispatch_cond_params: list[Any] = []
            if clear_claim_token is not None:
                dispatch_cond = "last_status = 'dispatching' AND claim_token = ?"
                dispatch_cond_params = [clear_claim_token]
            set_clauses: list[str] = []
            set_params: list[Any] = []
            for col, val in updates.items():
                if only_if_dispatching_status and col in ("last_status", "last_commission_id", "last_run_at"):
                    set_clauses.append(f"{col} = CASE WHEN {dispatch_cond} THEN ? ELSE {col} END")
                    set_params.extend([*dispatch_cond_params, val])
                else:
                    set_clauses.append(f"{col} = ?")
                    set_params.append(val)
            if schedule_edit:
                set_clauses.append("claim_token = NULL")
            elif clear_claim_token is not None:
                set_clauses.append("claim_token = CASE WHEN claim_token = ? THEN NULL ELSE claim_token END")
                set_params.append(clear_claim_token)
            set_clauses.append("revision = revision + 1")
            if schedule_edit:
                set_clauses.append("schedule_revision = schedule_revision + 1")
            assignments = ", ".join(set_clauses)
            if expected_revision is not None:
                cursor = conn.execute(
                    f"UPDATE cron_jobs SET {assignments} WHERE id = ? AND revision = ?",
                    [*set_params, job_id, int(expected_revision)],
                )
                if cursor.rowcount != 1:
                    if conn.execute("SELECT 1 FROM cron_jobs WHERE id = ?", (job_id,)).fetchone() is None:
                        return None
                    raise CronRevisionConflict(job_id)
            else:
                conn.execute(
                    f"UPDATE cron_jobs SET {assignments} WHERE id = ?",
                    [*set_params, job_id],
                )
            return _cron_job(conn.execute("SELECT * FROM cron_jobs WHERE id = ?", (job_id,)).fetchone())

        return await self.run(
            work,
            written=lambda updated: self._note_cron_claim(
                updated, bump_user_edit=schedule_edit, bump_manual_disable=is_explicit_disable
            ),
        )

    async def cron_claim(
        self,
        job_id: str,
        *,
        expected_next_run_at: float | None,
        expected_updated_at: float,
        expected_revision: int | None = None,
        claim_token: str | None = None,
        **changes: Any,
    ) -> CronJob | None:
        """Atomically claim and update an enabled due cron job matching its observed schedule.

        Returns the updated ``CronJob`` when the row still exists, is enabled,
        and still carries ``expected_next_run_at``, ``expected_updated_at``,
        and (when provided) ``expected_revision``; returns ``None`` if the job
        was deleted, disabled, or modified since the due query ran.
        """
        unknown = set(changes) - _CRON_UPDATABLE
        if unknown:
            raise ValueError(f"cron job fields that cannot be updated: {sorted(unknown)}")

        def work(conn: sqlite3.Connection) -> CronJob | None:
            updates = dict(changes)
            for flag in ("recurring", "enabled", "catch_up"):
                if flag in updates:
                    updates[flag] = 1 if updates[flag] else 0
            updates["claim_token"] = claim_token
            updates["updated_at"] = self._clock()
            assignments = ", ".join(
                [*(f"{col} = ?" for col in updates), "revision = revision + 1", "schedule_revision = schedule_revision + 1"]
            )
            if expected_next_run_at is None:
                where = "id = ? AND enabled = 1 AND next_run_at IS NULL AND updated_at = ?"
                params: list[Any] = [*updates.values(), job_id, float(expected_updated_at)]
            else:
                where = "id = ? AND enabled = 1 AND next_run_at = ? AND updated_at = ?"
                params = [*updates.values(), job_id, float(expected_next_run_at), float(expected_updated_at)]
            if expected_revision is not None:
                where += " AND revision = ?"
                params.append(int(expected_revision))
            cursor = conn.execute(f"UPDATE cron_jobs SET {assignments} WHERE {where}", params)
            if cursor.rowcount != 1:
                return None
            return _cron_job(conn.execute("SELECT * FROM cron_jobs WHERE id = ?", (job_id,)).fetchone())

        return await self.run(work, written=self._note_cron_claim)

    async def cron_restore_claim(
        self,
        job_id: str,
        *,
        claim_token: str,
        claimed_schedule_revision: int,
        enabled: bool,
        next_run_at: float | None,
        last_run_at: float | None,
        last_status: str,
        missed_count: int,
        only_if_expired_at: float | None = None,
    ) -> bool:
        """Atomically undo an unstarted claim unless schedule/enabled changed concurrently.

        Preserves any successful manual dispatch record (``last_run_at``,
        ``last_commission_id``, ``last_status``) written while the claim was
        active. When ``only_if_expired_at`` is given, finalizes the job as
        expired only if the authoritative ledger row is still expired at that
        timestamp; if the user extended ``expires_at`` concurrently, returns
        False without stripping ``claim_token`` so the caller can restore the
        schedule instead.
        """

        def work(conn: sqlite3.Connection) -> tuple[bool, CronJob | None]:
            now = self._clock()
            where = "id = ? AND claim_token = ? AND schedule_revision = ?"
            where_params: list[Any] = [job_id, claim_token, int(claimed_schedule_revision)]
            if only_if_expired_at is not None:
                where += " AND expires_at IS NOT NULL AND expires_at <= ?"
                where_params.append(float(only_if_expired_at))
            cursor = conn.execute(
                "UPDATE cron_jobs SET enabled = ?, next_run_at = ?, missed_count = ?, claim_token = NULL, "
                "last_run_at = CASE WHEN last_status = 'dispatching' THEN ? ELSE last_run_at END, "
                "last_status = CASE WHEN last_status = 'dispatching' THEN ? ELSE last_status END, "
                "updated_at = ?, revision = revision + 1, schedule_revision = schedule_revision + 1 "
                f"WHERE {where}",
                [
                    1 if enabled else 0,
                    next_run_at,
                    int(missed_count),
                    last_run_at,
                    last_status,
                    now,
                    *where_params,
                ],
            )
            if cursor.rowcount == 1:
                latest = _cron_job(conn.execute("SELECT * FROM cron_jobs WHERE id = ?", (job_id,)).fetchone())
                return True, latest
            if only_if_expired_at is not None:
                # If our claim still owns the row, expires_at was extended concurrently:
                # leave claim_token intact so the caller restores the original due time.
                still_ours = conn.execute(
                    "SELECT 1 FROM cron_jobs WHERE id = ? AND claim_token = ? AND schedule_revision = ?",
                    (job_id, claim_token, int(claimed_schedule_revision)),
                ).fetchone()
                if still_ours is not None:
                    latest = _cron_job(conn.execute("SELECT * FROM cron_jobs WHERE id = ?", (job_id,)).fetchone())
                    return False, latest
            # Schedule changed concurrently (e.g. user disabled or rescheduled);
            # keep user schedule intact but release our claim token and clear
            # any lingering 'dispatching' marker.
            conn.execute(
                "UPDATE cron_jobs SET claim_token = NULL, "
                "last_run_at = CASE WHEN last_status = 'dispatching' THEN ? ELSE last_run_at END, "
                "last_status = CASE WHEN last_status = 'dispatching' THEN ? ELSE last_status END, "
                "updated_at = ?, revision = revision + 1 "
                "WHERE id = ? AND (claim_token = ? OR (claim_token IS NULL AND last_status = 'dispatching'))",
                [last_run_at, last_status, now, job_id, claim_token],
            )
            latest = _cron_job(conn.execute("SELECT * FROM cron_jobs WHERE id = ?", (job_id,)).fetchone())
            return False, latest

        def _after_restore(outcome: tuple[bool, CronJob | None]) -> None:
            latest = outcome[1]
            if latest is None:
                self._cron_claims.pop(job_id, None)
            else:
                self._note_cron_claim(latest)

        applied, _latest = await self.run(work, written=_after_restore)
        return applied

    async def cron_delete(self, job_id: str) -> bool:
        """Delete a cron job by id; return True if a row was removed."""

        def work(conn: sqlite3.Connection) -> bool:
            cursor = conn.execute("DELETE FROM cron_jobs WHERE id = ?", (job_id,))
            return cursor.rowcount > 0

        return await self.run(work, written=lambda deleted: self._cron_claims.pop(job_id, None) if deleted else None)

    async def cron_due(self, now: float, *, limit: int = 50) -> list[CronJob]:
        """Return enabled cron jobs whose ``next_run_at`` is due by ``now``."""

        def work(conn: sqlite3.Connection) -> list[CronJob]:
            rows = conn.execute(
                "SELECT * FROM cron_jobs WHERE enabled = 1 AND next_run_at IS NOT NULL AND next_run_at <= ? "
                "ORDER BY next_run_at ASC LIMIT ?",
                (float(now), limit),
            ).fetchall()
            return [job for row in rows if (job := _cron_job(row)) is not None]

        return await self.run(work, written=lambda jobs: [self._seed_cron_claim(j) for j in jobs] and None)

    async def cron_next_due(self) -> float | None:
        """Return the earliest ``next_run_at`` among enabled cron jobs, or None."""

        def work(conn: sqlite3.Connection) -> float | None:
            row = conn.execute(
                "SELECT MIN(next_run_at) AS due FROM cron_jobs WHERE enabled = 1 AND next_run_at IS NOT NULL"
            ).fetchone()
            return None if row is None or row["due"] is None else float(row["due"])

        return await self.run(work)
