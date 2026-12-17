# -*- coding: utf-8 -*-
"""Small helpers for messenger dispatch tests: store rows, read their dispatch state, run the runners.

The dispatch state of an inbound message lives on its ``channel_messages`` row
(``nekopower.host.inbound_state``); tests assert on that row and on what the outside
sees (model calls, outbox rows, approval cards), never on in-memory bookkeeping.
"""

from __future__ import annotations

import sqlite3
from typing import Any

STATE_COLUMNS = (
    "id",
    "direction",
    "status",
    "outcome",
    "stage",
    "lease_token",
    "lease_host",
    "next_attempt_at",
    "attempts",
    "interruptions",
    "approval_id",
    "turn_approved_by",
    "prefilter_approved_by",
    "prefilter_passed",
    "prompt_taken_session",
)


async def store_message(
    ledger: Any,
    *,
    channel_slug: str,
    plugin_id: str,
    platform: str,
    chat_type: str,
    external_chat_id: str,
    external_message_id: str,
    sender_id: str,
    text: str,
    lanlan_name: str,
    created_at: float,
    sender_name: str = "",
    trust_tier: str = "T2",
    is_owner: bool = False,
    mentioned: bool = False,
    direction: str = "in",
    status: str = "pending",
    next_attempt_at: float | None = None,
    **extra: Any,
) -> int:
    """Insert one ``channel_messages`` row as the inbound path would store it; returns its id."""
    columns = {
        "channel_slug": channel_slug,
        "plugin_id": plugin_id,
        "platform": platform,
        "external_chat_id": external_chat_id,
        "external_message_id": external_message_id,
        "direction": direction,
        "sender_id": sender_id,
        "sender_name": sender_name,
        "text": text,
        "trust_tier": trust_tier,
        "is_owner": 1 if is_owner else 0,
        "mentioned": 1 if mentioned else 0,
        "chat_type": chat_type,
        "lanlan_name": lanlan_name,
        "status": status,
        "next_attempt_at": created_at if next_attempt_at is None else next_attempt_at,
        "created_at": created_at,
        **extra,
    }
    names = ", ".join(columns)
    marks = ", ".join("?" for _ in columns)

    def work(conn: sqlite3.Connection) -> int:
        cur = conn.execute(f"INSERT INTO channel_messages ({names}) VALUES ({marks})", tuple(columns.values()))
        return int(cur.lastrowid)

    return await ledger.run(work)


async def message_state(ledger: Any, msg_id: int) -> dict[str, Any]:
    """Return the dispatch columns of one ``channel_messages`` row."""

    def work(conn: sqlite3.Connection) -> dict[str, Any]:
        row = conn.execute(
            f"SELECT {', '.join(STATE_COLUMNS)} FROM channel_messages WHERE id = ?",
            (int(msg_id),),
        ).fetchone()
        return dict(row) if row is not None else {}

    return await ledger.run(work)


async def message_ids_by_external(ledger: Any, external_message_id: str) -> list[int]:
    """Ids of the rows stored for ``external_message_id`` (any chat)."""

    def work(conn: sqlite3.Connection) -> list[int]:
        rows = conn.execute(
            "SELECT id FROM channel_messages WHERE external_message_id = ? ORDER BY id ASC",
            (external_message_id,),
        ).fetchall()
        return [int(r["id"]) for r in rows]

    return await ledger.run(work)


async def state_by_external(ledger: Any, external_message_id: str) -> dict[str, Any]:
    """Dispatch columns of the (single) row stored for ``external_message_id``."""
    ids = await message_ids_by_external(ledger, external_message_id)
    assert len(ids) == 1, (external_message_id, ids)
    return await message_state(ledger, ids[0])


async def count_messages(ledger: Any, where: str, params: tuple[Any, ...] = ()) -> int:
    """``COUNT(*)`` of ``channel_messages`` rows matching ``where``."""

    def work(conn: sqlite3.Connection) -> int:
        return int(conn.execute(f"SELECT COUNT(*) FROM channel_messages WHERE {where}", params).fetchone()[0])

    return await ledger.run(work)


async def dispatch_now(adapter: Any) -> None:
    """Wake every channel with pending rows and wait until nothing is due."""
    await adapter.kick_pending_channels()
    await adapter.drain_pending_dispatches()


async def lease_reservation_rows(ledger: Any) -> list[dict[str, Any]]:
    """Budget rows still held as a reservation under some claim (``lease_token`` set)."""

    def work(conn: sqlite3.Connection) -> list[dict[str, Any]]:
        rows = conn.execute(
            "SELECT id, dimension, amount, lease_token, reference_id FROM budget_usage_ledger "
            "WHERE lease_token != '' ORDER BY id ASC"
        ).fetchall()
        return [dict(r) for r in rows]

    return await ledger.run(work)
