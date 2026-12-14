# -*- coding: utf-8 -*-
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
"""Lifecycle state of one inbound external-channel message, kept on its ``channel_messages`` row.

Every inbound (``direction='in'``) and system wake (``direction='system'``) row carries
its own dispatch state. Where a message is answers "how far did it get" on its own: no
in-memory set or approval payload has to be consulted. Each transition below is one
SQLite transaction (``Ledger.run``), conditioned on the claim's ``lease_token`` once the
message has been claimed::

    T0  (none)            -> pending            stored (inbound, approval wake)
    T1  pending           -> running            claimed by the channel runner (lease_token, lease_host)
    T2  running           -> done               not handled (unauthorized, silent, denied, budget, rate limit)
    T3  running           -> awaiting_approval  parked under a pending approval card (approval_id)
    T4a awaiting_approval -> pending            card approved (turn_approved_by / prefilter_approved_by)
    T4b awaiting_approval -> done               card denied or expired
    T5  running/admission -> running/executing  admitted; budget reserved under the lease
    T6  running/executing -> done               turn finished: settle, close piggybacked notices, enqueue reply
    T7a running           -> pending            retriable failure, or approved but over budget (retry later)
    T7b running           -> done               non-retriable failure, or a failure after tools ran
    T8  running           -> pending            reclaim: lease of another host instance, or lease expired
    T9  pending           -> done               retention elapsed (``outcome='expired'``)

The columns mirror ``channel_outbox`` (``lease_token`` + ``next_attempt_at``): while
``pending`` the latter is the earliest time the row may be claimed again (retry
backoff, budget window reset); while ``running`` it is the lease expiry.

This module only holds the column set and the SQL shared by the ledger migration,
the governance engine (approval decisions and budget changes run inside its own
transactions) and the channel adapter. It imports nothing from either of them.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence

STATUS_PENDING = "pending"
STATUS_RUNNING = "running"
STATUS_AWAITING_APPROVAL = "awaiting_approval"
STATUS_DONE = "done"

STAGE_ADMISSION = "admission"
STAGE_EXECUTING = "executing"

OUTCOME_REPLIED = "replied"
OUTCOME_SILENT = "silent"
OUTCOME_UNAUTHORIZED = "unauthorized"
OUTCOME_DENIED = "denied"
OUTCOME_APPROVAL_EXPIRED = "approval_expired"
OUTCOME_BUDGET_EXCEEDED = "budget_exceeded"
OUTCOME_RATE_LIMITED = "rate_limited"
OUTCOME_EXPIRED = "expired"
OUTCOME_INTERRUPTED = "interrupted"
OUTCOME_FAILED_PREFIX = "failed:"

# Approval card kinds whose decision is recorded on the waiting messages themselves.
MESSAGE_APPROVAL_ACTIONS: frozenset[str] = frozenset({"dialogue_turn", "group_prefilter"})

# ``owner_effects.effect_kind`` written when a message-level card is approved. It is a
# record only: nothing consumes or restores it (the approval lives on the message rows).
MESSAGE_APPROVAL_EFFECT_KIND = "message_approval"

# Columns added to ``channel_messages`` (``Ledger._add_columns``). Rows of other
# directions keep the defaults and never take part in dispatch.
INBOUND_STATE_COLUMNS: tuple[tuple[str, str], ...] = (
    ("status", "TEXT NOT NULL DEFAULT 'done'"),
    ("outcome", "TEXT NOT NULL DEFAULT ''"),
    ("lease_token", "TEXT NOT NULL DEFAULT ''"),
    ("next_attempt_at", "REAL NOT NULL DEFAULT 0"),
    ("lease_host", "TEXT NOT NULL DEFAULT ''"),
    ("stage", "TEXT NOT NULL DEFAULT ''"),
    ("interruptions", "INTEGER NOT NULL DEFAULT 0"),
    ("attempts", "INTEGER NOT NULL DEFAULT 0"),
    ("approval_id", "TEXT NOT NULL DEFAULT ''"),
    ("turn_approved_by", "TEXT NOT NULL DEFAULT ''"),
    ("prefilter_approved_by", "TEXT NOT NULL DEFAULT ''"),
    # The dialogue session whose record the runtime wrote the claim's prompt into (set when the
    # runtime reports the prompt as taken). A resumed claim only continues, instead of being
    # given again, when this names the session it resumes in.
    ("prompt_taken_session", "TEXT NOT NULL DEFAULT ''"),
    ("execution_backend", "TEXT NOT NULL DEFAULT ''"),
    # Host-only continuation of an admitted media batch; never ingress provenance.
    ("media_batch_json", "TEXT NOT NULL DEFAULT '{}'"),
    ("core_request_json", "TEXT NOT NULL DEFAULT '{}'"),
    ("core_admission_id", "TEXT NOT NULL DEFAULT ''"),
    ("core_admission_token", "TEXT NOT NULL DEFAULT ''"),
)

# Created after the columns exist (an older ledger gets them from ``_add_columns``).
INBOUND_STATE_INDEXES: tuple[str, ...] = (
    "CREATE INDEX IF NOT EXISTS channel_messages_dispatch "
    "ON channel_messages (status, channel_slug, next_attempt_at)",
    "CREATE INDEX IF NOT EXISTS channel_messages_by_approval "
    "ON channel_messages (approval_id) WHERE approval_id != ''",
    "CREATE INDEX IF NOT EXISTS budget_usage_by_lease "
    "ON budget_usage_ledger (lease_token) WHERE lease_token != ''",
)


def _int_ids(raw: object) -> list[int]:
    if not isinstance(raw, list):
        return []
    return [int(m) for m in raw if isinstance(m, int) and not isinstance(m, bool) and m > 0]


def backfill_inbound_state_conn(conn: sqlite3.Connection, *, now: float) -> None:
    """Derive the dispatch state of a ledger written before the state columns existed.

    Rows still marked ``dispatch_pending=1`` become ``pending``; the rest keep ``done``.
    Messages listed in a still-pending ``dialogue_turn`` / ``group_prefilter`` card's
    ``waiting_msg_ids`` are parked under that card, a card still in force first (one already
    past its expiry ends them when the expiry sweep closes it, ``approval_expired``, so it only
    takes the messages no card in force lists), and messages covered by an
    approved grant that was not consumed yet carry the approval on their row.
    """
    conn.execute(
        "UPDATE channel_messages SET status = 'pending', next_attempt_at = ? "
        "WHERE direction IN ('in', 'system') AND dispatch_pending = 1",
        (now,),
    )
    card_rows = conn.execute(
        "SELECT id, action_kind, payload_json FROM approval_requests "
        "WHERE status = 'pending' AND action_kind IN ('dialogue_turn', 'group_prefilter') "
        "ORDER BY (expires_at > ?) DESC, created_at ASC",
        (now,),
    ).fetchall()
    for card in card_rows:
        try:
            payload = json.loads(card["payload_json"] or "{}")
        except Exception:  # noqa: BLE001 - a malformed card payload parks nothing
            continue
        waiting = _int_ids(payload.get("waiting_msg_ids")) if isinstance(payload, dict) else []
        if not waiting:
            continue
        placeholders = ",".join("?" for _ in waiting)
        conn.execute(
            f"UPDATE channel_messages SET status = 'awaiting_approval', approval_id = ? "
            f"WHERE id IN ({placeholders}) AND direction = 'in' AND status = 'pending'",
            (str(card["id"]), *waiting),
        )
    effect_rows = conn.execute(
        "SELECT approval_id, payload_json FROM owner_effects WHERE effect_kind = 'action' "
        "ORDER BY applied_at ASC, id ASC"
    ).fetchall()
    for effect in effect_rows:
        try:
            payload = json.loads(effect["payload_json"] or "{}")
        except Exception:  # noqa: BLE001
            continue
        if not isinstance(payload, dict):
            continue
        tool = str(payload.get("tool") or "").strip().lower()
        if tool not in MESSAGE_APPROVAL_ACTIONS:
            continue
        waiting = _int_ids(payload.get("waiting_msg_ids"))
        if not waiting:
            continue
        column = "prefilter_approved_by" if tool == "group_prefilter" else "turn_approved_by"
        placeholders = ",".join("?" for _ in waiting)
        conn.execute(
            f"UPDATE channel_messages SET {column} = ? "
            f"WHERE id IN ({placeholders}) AND direction = 'in' AND status = 'pending' AND {column} = ''",
            (str(effect["approval_id"] or ""), *waiting),
        )


def messages_under_approval_conn(conn: sqlite3.Connection, approval_id: str) -> list[int]:
    """Return the ids of messages currently parked under ``approval_id`` (T3)."""
    rows = conn.execute(
        "SELECT id FROM channel_messages WHERE approval_id = ? AND status = 'awaiting_approval' ORDER BY id ASC",
        (str(approval_id or ""),),
    ).fetchall()
    return [int(r["id"]) for r in rows]


def resolve_approval_waiters_conn(
    conn: sqlite3.Connection,
    *,
    approval_id: str,
    action_kind: str,
    decision: str,
    now: float,
) -> list[int]:
    """Apply an approval decision to the messages parked under the card (T4a / T4b).

    Approved: back to ``pending`` with the approval recorded on the row, due now, and
    ``attempts`` reset so the retention sweep lets it be dispatched once first.
    Denied or expired: ``done``. Returns the affected message ids.
    """
    clean_action = str(action_kind or "").strip().lower()
    if clean_action not in MESSAGE_APPROVAL_ACTIONS:
        return []
    waiting = messages_under_approval_conn(conn, approval_id)
    if not waiting:
        return []
    if decision == "approved":
        column = "prefilter_approved_by" if clean_action == "group_prefilter" else "turn_approved_by"
        conn.execute(
            f"UPDATE channel_messages SET status = 'pending', approval_id = '', {column} = ?, "
            f"attempts = 0, next_attempt_at = ? "
            f"WHERE approval_id = ? AND status = 'awaiting_approval'",
            (str(approval_id), now, str(approval_id)),
        )
    else:
        outcome = OUTCOME_APPROVAL_EXPIRED if decision == "expired" else OUTCOME_DENIED
        conn.execute(
            "UPDATE channel_messages SET status = 'done', outcome = ?, approval_id = '' "
            "WHERE approval_id = ? AND status = 'awaiting_approval'",
            (outcome, str(approval_id)),
        )
    return waiting


def wake_budget_waiters_conn(conn: sqlite3.Connection, *, now: float) -> int:
    """Make every message that waits for a later retry due now.

    Called inside the transaction that changes a budget rule or a limit bonus, so a
    message held back until the budget window resets is tried again right away.
    """
    cur = conn.execute(
        "UPDATE channel_messages SET next_attempt_at = ? "
        "WHERE status = 'pending' AND next_attempt_at > ? AND direction IN ('in', 'system')",
        (now, now),
    )
    return int(cur.rowcount or 0)


def keep_lease_reservations_conn(conn: sqlite3.Connection, *, lease_token: str) -> int:
    """Keep the budget reservation rows made under ``lease_token`` as the final record.

    Used when a claim is taken back after a model call under it had begun: the call is
    charged at the amount estimated when it was admitted.
    """
    clean = str(lease_token or "")
    if not clean:
        return 0
    cur = conn.execute("UPDATE budget_usage_ledger SET lease_token = '' WHERE lease_token = ?", (clean,))
    return int(cur.rowcount or 0)


def channels_with_pending_conn(conn: sqlite3.Connection, channel_slugs: Sequence[str] = ()) -> list[str]:
    """Return the channels that have at least one ``pending`` inbound or system row."""
    if channel_slugs:
        placeholders = ",".join("?" for _ in channel_slugs)
        rows = conn.execute(
            f"SELECT DISTINCT channel_slug FROM channel_messages "
            f"WHERE status = 'pending' AND direction IN ('in', 'system') AND channel_slug IN ({placeholders})",
            tuple(channel_slugs),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT DISTINCT channel_slug FROM channel_messages "
            "WHERE status = 'pending' AND direction IN ('in', 'system')"
        ).fetchall()
    return [str(r["channel_slug"]) for r in rows]
