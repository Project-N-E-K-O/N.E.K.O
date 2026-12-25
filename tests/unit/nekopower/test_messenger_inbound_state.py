# -*- coding: utf-8 -*-
"""Inbound message state on the ``channel_messages`` row: restarts after each stage, migration, budget wait, retention.

A restart here is real: the first host and adapter are shut down mid-stage (nothing is
flushed), and a second host plus adapter open the same ledger directory.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import sqlite3
import threading
from pathlib import Path
from typing import Any

import pytest

from config import nekopower_settings as settings
from config.prompts.prompts_messenger import CHANNEL_INCOMING_INTRO_TEMPLATE, CHANNEL_TURN_INTERRUPTED_NOTICE
from nekopower.host.channel import DialogueTurnResult
from nekopower.host.channel_adapter import _channel_storage_key
from nekopower.host.governance import GovernanceEngine, _period_window_end
from nekopower.host.inbound_state import INBOUND_STATE_COLUMNS
from nekopower.host.ledger import Ledger
from nekopower.host.memory_bridge import MemoryBridge
from nekopower.host.paths import HostPaths
from nekopower.host.service import NekoPowerHost
from tests.unit.nekopower.messenger_dispatch_helpers import (
    lease_reservation_rows,
    message_state,
    state_by_external,
    store_message,
)

_START = 1_800_000_000.0  # Fri 2027-01-15 08:00:00 UTC
_DM_SLUG = _channel_storage_key("Xiao8", "ext_qq_dm", "10001")
# The line the prompt builder puts above a batch's messages in this test's DM.
_DM_INTRO = CHANNEL_INCOMING_INTRO_TEMPLATE.format(chat_type="dm", platform="qq")


class _Bridge(MemoryBridge):
    """Trust store stub: ``qq:10001`` is the live owner."""

    def __init__(self) -> None:
        self.owners = {"qq:10001"}

    async def get_scoped_context(self, *_args: Any, **_kwargs: Any) -> str:
        return ""

    async def get_trust_profile(self, account_id: str) -> dict[str, Any]:
        return {"loaded": True, "is_owner": account_id in self.owners, "actor_scope": "global"}

    async def get_owner_identity(self) -> dict[str, Any]:
        return {
            "loaded": True,
            "owner_entity_id": "owner_ent_1",
            "accounts": [
                {"account_id": acc, "platform": "qq", "is_owner": True, "actor_scope": "global"}
                for acc in sorted(self.owners)
            ],
        }


class _Turns:
    """Fake ``run_dialogue_turn``: records prompts; optionally parks inside the turn until released.

    ``record`` mimics what the runtime keeps of the dialogue session: ``"session"`` binds a
    real session with a session directory (the runtime never took the prompt); ``"full"`` also
    writes the turn's prompt into its ``transcript.jsonl`` and reports it as taken (the
    ``on_prompt_taken`` callback), the way the runtime does once the prompt is on its record.
    """

    def __init__(self, *, block: bool = False, tokens_used: int = 0, record: str = "") -> None:
        self.prompts: list[str] = []
        self.started = asyncio.Event()
        self.block = block
        self.tokens_used = tokens_used
        self.record = record
        self.ledger: Any = None
        self.root: Path | None = None

    async def _session(self, kwargs: dict[str, Any]) -> tuple[str, bool]:
        if not self.record:
            return "sess_main", False
        _binding, session, created = await self.ledger.bind_channel_session(
            kwargs["lanlan_name"], kwargs["channel_kind"], kwargs["session_key"]
        )
        session_dir = self.root / "dialogue_sessions" / session.id
        session_dir.mkdir(parents=True, exist_ok=True)
        await self.ledger.update_session(session.id, session_dir=str(session_dir))
        return session.id, created

    async def __call__(self, **kwargs: Any) -> DialogueTurnResult:
        builder = kwargs.get("prompt_builder")
        session_id, created = await self._session(kwargs)
        prompt = await builder(session_id, created) if callable(builder) else str(kwargs.get("prompt_text") or "")
        if self.record == "full":
            line = json.dumps({"type": "message", "message": {"role": "user", "content": prompt}}, ensure_ascii=False)
            with open(self.root / "dialogue_sessions" / session_id / "transcript.jsonl", "a", encoding="utf-8") as fh:
                fh.write(line)
                fh.write(chr(10))
            on_taken = kwargs.get("on_prompt_taken")
            if callable(on_taken):
                await on_taken(session_id)
        self.prompts.append(prompt)
        self.started.set()
        if self.block:
            await asyncio.Event().wait()
        return DialogueTurnResult(
            ok=True,
            fallback=False,
            text=f"reply to turn {len(self.prompts)}",
            session_id=session_id,
            tokens_used=self.tokens_used,
            duration_seconds=0.5 if self.tokens_used else 0.0,
        )


async def _open_host(root: Path, now: list[float], turns: _Turns) -> NekoPowerHost:
    host = NekoPowerHost(root=root, memory_bridge=_Bridge())
    host.governance._clock = lambda: now[0]
    host.channel_adapter._clock = lambda: now[0]
    host.channel_adapter._debounce_seconds = 0.0
    host.channels.run_dialogue_turn = turns  # type: ignore[method-assign]
    turns.ledger = host.ledger
    turns.root = root
    await host.channel_adapter.bind_plugin_platform("qq-bridge", "qq")
    await host.channel_adapter.set_channel_policy(
        platform="qq", external_chat_id="10001", chat_type="dm", authorized=True, lanlan_name="Xiao8"
    )
    return host


async def _send(host: NekoPowerHost, ext_id: str, text: str) -> None:
    res = await host.channel_adapter.handle_inbound(
        "qq-bridge",
        {
            "platform": "qq",
            "chat_type": "dm",
            "external_chat_id": "10001",
            "sender_id": "10001",
            "external_message_id": ext_id,
            "text": text,
        },
    )
    assert res["accepted"] is True


async def _restart(host: NekoPowerHost, root: Path, now: list[float], turns: _Turns) -> NekoPowerHost:
    await host.shutdown()
    host2 = await _open_host(root, now, turns)
    await host2.channel_adapter.recover_pending_inbound()
    await host2.channel_adapter.drain_pending_dispatches()
    return host2


async def _outbox_rows(host: NekoPowerHost) -> list[dict[str, Any]]:
    return await host.ledger.run(
        lambda conn: [dict(r) for r in conn.execute("SELECT id, semantic_key, payload_json FROM channel_outbox").fetchall()]
    )


async def _wait_for(event: asyncio.Event) -> None:
    await asyncio.wait_for(event.wait(), timeout=5.0)


@pytest.mark.asyncio
async def test_restart_after_claim_in_admission_runs_the_batch_once(tmp_path: Path) -> None:
    """T1 then exit: the claim is taken back (no interruption counted) and the batch runs once."""
    root = tmp_path / "host"
    now = [_START]
    turns1 = _Turns()
    host1 = await _open_host(root, now, turns1)
    reached = asyncio.Event()

    async def _stuck_auth(**_kwargs: Any) -> Any:
        reached.set()
        await asyncio.Event().wait()

    host1.channel_adapter._check_authorization_with_retry = _stuck_auth  # type: ignore[method-assign]
    await _send(host1, "m_t1", "hello after the claim")
    await _wait_for(reached)
    claimed = await state_by_external(host1.ledger, "m_t1")
    assert claimed["status"] == "running" and claimed["stage"] == "admission"
    assert claimed["attempts"] == 1 and claimed["lease_token"]

    turns2 = _Turns()
    host2 = await _restart(host1, root, now, turns2)
    try:
        assert turns1.prompts == []
        assert len(turns2.prompts) == 1
        assert "hello after the claim" in turns2.prompts[0]
        assert CHANNEL_TURN_INTERRUPTED_NOTICE not in turns2.prompts[0]
        after = await state_by_external(host2.ledger, "m_t1")
        assert after["status"] == "done" and after["outcome"] == "replied"
        assert after["interruptions"] == 0 and after["attempts"] == 2
        assert after["lease_token"] == "" and after["lease_host"] == ""
        assert len(await _outbox_rows(host2)) == 1
    finally:
        await host2.shutdown()


@pytest.mark.asyncio
async def test_restart_while_awaiting_approval_keeps_the_message_parked(tmp_path: Path) -> None:
    """T3 then exit: the parked message is neither run nor re-carded; approving it after restart runs it."""
    root = tmp_path / "host"
    now = [_START]
    turns1 = _Turns()
    host1 = await _open_host(root, now, turns1)
    await host1.governance.upsert_policy(
        scope_kind="channel", scope_value=_DM_SLUG, action_pattern="dialogue_turn", mode="require_approval",
        created_by="desktop_ui",
    )
    await _send(host1, "m_t3", "please answer after approval")
    await host1.channel_adapter.drain_pending_dispatches()
    parked = await state_by_external(host1.ledger, "m_t3")
    assert parked["status"] == "awaiting_approval" and parked["approval_id"]
    cards = [a for a in await host1.governance.list_approvals(status="pending") if a["action_kind"] == "dialogue_turn"]
    assert [c["id"] for c in cards] == [parked["approval_id"]]
    assert "waiting_msg_ids" not in cards[0]["payload"]

    turns2 = _Turns()
    host2 = await _restart(host1, root, now, turns2)
    try:
        assert turns2.prompts == []
        still = await state_by_external(host2.ledger, "m_t3")
        assert still["status"] == "awaiting_approval" and still["approval_id"] == parked["approval_id"]
        cards2 = [a for a in await host2.governance.list_approvals(status="pending") if a["action_kind"] == "dialogue_turn"]
        assert [c["id"] for c in cards2] == [parked["approval_id"]]

        await host2.governance.resolve_approval_desktop(parked["approval_id"], "once")
        await host2.channel_adapter.drain_pending_dispatches()
        assert len(turns2.prompts) == 1 and "please answer after approval" in turns2.prompts[0]
        done = await state_by_external(host2.ledger, "m_t3")
        assert done["status"] == "done" and done["outcome"] == "replied"
        assert done["turn_approved_by"] == parked["approval_id"] and done["approval_id"] == ""
    finally:
        await host2.shutdown()


@pytest.mark.asyncio
async def test_restart_mid_turn_continues_with_the_interrupted_note_and_charges_the_estimate(tmp_path: Path) -> None:
    """T5 then exit: the turn is continued once (note, not the batch again); the cut-off call is charged at its estimate."""
    root = tmp_path / "host"
    now = [_START]
    turns1 = _Turns(block=True, record="full")
    host1 = await _open_host(root, now, turns1)
    await _send(host1, "m_t5", "a question the host was answering")
    await _wait_for(turns1.started)
    executing = await state_by_external(host1.ledger, "m_t5")
    assert executing["status"] == "running" and executing["stage"] == "executing"
    # The runtime reported the prompt as taken: the row says in which session.
    assert executing["prompt_taken_session"]
    reserved = await lease_reservation_rows(host1.ledger)
    assert reserved and {r["lease_token"] for r in reserved} == {executing["lease_token"]}
    estimate = {r["dimension"]: r["amount"] for r in reserved}
    assert estimate["tokens"] >= 1

    turns2 = _Turns(tokens_used=42, record="full")
    host2 = await _restart(host1, root, now, turns2)
    try:
        assert len(turns1.prompts) == 1 and "a question the host was answering" in turns1.prompts[0]
        # Continued, not sent again: the batch is in the session's record already.
        assert turns2.prompts == [CHANNEL_TURN_INTERRUPTED_NOTICE]
        after = await state_by_external(host2.ledger, "m_t5")
        assert after["status"] == "done" and after["outcome"] == "replied"
        assert after["interruptions"] == 1 and after["attempts"] == 2
        assert await lease_reservation_rows(host2.ledger) == []
        usage = await host2.ledger.run(
            lambda conn: [
                dict(r)
                for r in conn.execute(
                    "SELECT dimension, amount, reference_id FROM budget_usage_ledger WHERE dimension = 'tokens' "
                    "ORDER BY id ASC"
                ).fetchall()
            ]
        )
        # The interrupted call keeps its reservation as the record; the continued one is measured.
        assert [u["amount"] for u in usage] == [estimate["tokens"], 42.0]
        assert usage[0]["reference_id"] == "dialogue_turn"
        assert len(await _outbox_rows(host2)) == 1
    finally:
        await host2.shutdown()


@pytest.mark.asyncio
async def test_restart_before_the_runtime_recorded_the_prompt_gives_the_batch_again(tmp_path: Path) -> None:
    """T5 then exit before the runtime took the prompt: the record lacks the batch, so it is given normally."""
    root = tmp_path / "host"
    now = [_START]
    turns1 = _Turns(block=True, record="session")
    host1 = await _open_host(root, now, turns1)
    await _send(host1, "m_t5_unrecorded", "a question the runtime never saw")
    await _wait_for(turns1.started)
    unrecorded = await state_by_external(host1.ledger, "m_t5_unrecorded")
    assert unrecorded["stage"] == "executing" and unrecorded["prompt_taken_session"] == ""

    turns2 = _Turns(record="full")
    host2 = await _restart(host1, root, now, turns2)
    try:
        assert len(turns2.prompts) == 1
        assert "a question the runtime never saw" in turns2.prompts[0]
        assert CHANNEL_TURN_INTERRUPTED_NOTICE not in turns2.prompts[0]
        after = await state_by_external(host2.ledger, "m_t5_unrecorded")
        assert after["status"] == "done" and after["outcome"] == "replied" and after["interruptions"] == 1
    finally:
        await host2.shutdown()


@pytest.mark.asyncio
async def test_restart_after_the_reply_was_stored_runs_nothing_again(tmp_path: Path) -> None:
    """T6 then exit (inside the downlink push): the message is done; the restart neither re-runs nor re-queues."""
    root = tmp_path / "host"
    now = [_START]
    turns1 = _Turns()
    host1 = await _open_host(root, now, turns1)
    pushing = asyncio.Event()

    async def _stuck_push(_plugin_id: str, _item: dict[str, Any]) -> bool:
        pushing.set()
        await asyncio.Event().wait()
        return True

    host1.channel_adapter._downlink_pusher = _stuck_push
    await _send(host1, "m_t6", "answer me once")
    await _wait_for(pushing)
    closed = await state_by_external(host1.ledger, "m_t6")
    assert closed["status"] == "done" and closed["outcome"] == "replied"
    assert await lease_reservation_rows(host1.ledger) == []

    turns2 = _Turns()
    host2 = await _restart(host1, root, now, turns2)
    try:
        assert len(turns1.prompts) == 1
        assert turns2.prompts == []
        rows = await _outbox_rows(host2)
        assert len(rows) == 1 and json.loads(rows[0]["payload_json"])["text"] == "reply to turn 1"
        assert (await state_by_external(host2.ledger, "m_t6"))["outcome"] == "replied"
    finally:
        await host2.shutdown()


@pytest.mark.asyncio
async def test_ledger_v20_derives_inbound_state_from_the_legacy_columns(tmp_path: Path) -> None:
    """Opening a v19 ledger gives each inbound row its state from dispatch_pending and the approval records."""
    paths = HostPaths(tmp_path)
    ledger = Ledger(paths.ledger_db, clock=lambda: _START)
    await ledger.open()
    common = {
        "channel_slug": "slug_legacy", "plugin_id": "qq-bridge", "platform": "qq", "chat_type": "group",
        "external_chat_id": "g_legacy", "sender_id": "u1", "lanlan_name": "Xiao8", "created_at": _START - 60,
    }
    plain = await store_message(ledger, external_message_id="l_plain", text="pending plain", **common)
    parked = await store_message(ledger, external_message_id="l_parked", text="under a card", **common)
    granted = await store_message(ledger, external_message_id="l_granted", text="approved", **common)
    finished = await store_message(ledger, external_message_id="l_done", text="finished", **common)
    expired_card = await store_message(ledger, external_message_id="l_old_card", text="old card", **common)
    both_cards = await store_message(ledger, external_message_id="l_both", text="on two cards", **common)
    await ledger.close()

    # Turn it into a real v19 ledger: none of the new indexes or columns, legacy columns and payloads filled.
    conn = sqlite3.connect(str(paths.ledger_db()))
    try:
        conn.execute(
            "UPDATE channel_messages SET dispatch_pending = CASE WHEN id = ? THEN 0 ELSE 1 END",
            (finished,),
        )
        for index_name in ("channel_messages_dispatch", "channel_messages_by_approval", "budget_usage_by_lease"):
            conn.execute(f"DROP INDEX {index_name}")
        for column_name, _kind in INBOUND_STATE_COLUMNS:
            conn.execute(f"ALTER TABLE channel_messages DROP COLUMN {column_name}")
        conn.execute("ALTER TABLE budget_usage_ledger DROP COLUMN lease_token")
        conn.execute(
            "INSERT INTO approval_requests (id, kind, lanlan_name, requester_channel_slug, requester_session_id, "
            "action_kind, target_scope, ultra_high_risk_category, payload_json, reason, evidence_ref, "
            "evidence_excerpt, status, created_at, expires_at) "
            "VALUES (?, 'action', 'Xiao8', 'slug_legacy', '', ?, 'slug_legacy', '', ?, '', '', '', 'pending', ?, ?)",
            ("Qlive0001", "dialogue_turn", json.dumps({"tool": "dialogue_turn", "waiting_msg_ids": [parked, both_cards]}),
             _START - 30, _START + 3600),
        )
        conn.execute(
            "INSERT INTO approval_requests (id, kind, lanlan_name, requester_channel_slug, requester_session_id, "
            "action_kind, target_scope, ultra_high_risk_category, payload_json, reason, evidence_ref, "
            "evidence_excerpt, status, created_at, expires_at) "
            "VALUES (?, 'action', 'Xiao8', 'slug_legacy', '', ?, 'slug_legacy', '', ?, '', '', '', 'pending', ?, ?)",
            ("Qgone0001", "group_prefilter",
             json.dumps({"tool": "group_prefilter", "waiting_msg_ids": [expired_card, both_cards]}),
             _START - 90_000, _START - 3600),
        )
        conn.execute(
            "INSERT INTO owner_effects (approval_id, effect_kind, target_key, payload_json, applied_at) "
            "VALUES ('Qgrant001', 'action', 'slug_legacy', ?, ?)",
            (json.dumps({"tool": "dialogue_turn", "waiting_msg_ids": [granted]}), _START - 10),
        )
        conn.execute("PRAGMA user_version = 19")
        conn.commit()
    finally:
        conn.close()

    reopened = Ledger(paths.ledger_db, clock=lambda: _START)
    await reopened.open()
    try:
        version = await reopened.run(lambda c: c.execute("PRAGMA user_version").fetchone()[0])
        assert version == 25
        s_plain = await message_state(reopened, plain)
        assert s_plain["status"] == "pending" and s_plain["next_attempt_at"] == _START
        s_parked = await message_state(reopened, parked)
        assert s_parked["status"] == "awaiting_approval" and s_parked["approval_id"] == "Qlive0001"
        s_granted = await message_state(reopened, granted)
        assert s_granted["status"] == "pending" and s_granted["turn_approved_by"] == "Qgrant001"
        assert (await message_state(reopened, finished))["status"] == "done"
        # Under a card past its expiry the message waits for the expiry sweep, which ends it (T4b).
        s_old = await message_state(reopened, expired_card)
        assert s_old["status"] == "awaiting_approval" and s_old["approval_id"] == "Qgone0001"
        # Listed on an older expired card and on one still in force: it waits on the one in force.
        assert (await message_state(reopened, both_cards))["approval_id"] == "Qlive0001"
        await GovernanceEngine(reopened, clock=lambda: _START).expire_stale_approvals()
        s_old = await message_state(reopened, expired_card)
        assert s_old["status"] == "done" and s_old["outcome"] == "approval_expired"

        def schema(conn: sqlite3.Connection) -> tuple[set[str], set[str], set[str]]:
            msg_cols = {r["name"] for r in conn.execute("PRAGMA table_info(channel_messages)")}
            usage_cols = {r["name"] for r in conn.execute("PRAGMA table_info(budget_usage_ledger)")}
            indexes = {r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'")}
            return msg_cols, usage_cols, indexes

        msg_cols, usage_cols, indexes = await reopened.run(schema)
        assert {name for name, _kind in INBOUND_STATE_COLUMNS} <= msg_cols
        assert "lease_token" in usage_cols
        assert {"channel_messages_dispatch", "channel_messages_by_approval", "budget_usage_by_lease"} <= indexes
    finally:
        await reopened.close()


@pytest.mark.asyncio
async def test_approved_message_over_budget_waits_for_the_window_reset_or_a_budget_change(tmp_path: Path) -> None:
    """Approved but over budget: retried when the window resets (no polling); a raise retries it at once.

    Not approved and over budget: ends as ``budget_exceeded``.
    """
    now = [_START]
    turns = _Turns()
    host = await _open_host(tmp_path / "host", now, turns)
    try:
        policy = await host.governance.upsert_policy(
            scope_kind="channel", scope_value=_DM_SLUG, action_pattern="dialogue_turn", mode="require_approval",
            created_by="desktop_ui",
        )
        await _send(host, "m_budget", "approved but the budget is gone")
        await host.channel_adapter.drain_pending_dispatches()
        card_id = (await state_by_external(host.ledger, "m_budget"))["approval_id"]
        assert card_id
        rule = await host.governance.upsert_budget_rule(
            scope_kind="channel", scope_value=_DM_SLUG, dimension="tokens", period="daily", limit_value=1.0,
            created_by="desktop_ui",
        )
        await host.governance.resolve_approval_desktop(card_id, "once")
        await host.channel_adapter.drain_pending_dispatches()
        waiting = await state_by_external(host.ledger, "m_budget")
        assert turns.prompts == []
        assert waiting["status"] == "pending" and waiting["turn_approved_by"] == card_id
        # Due at the next UTC midnight (the daily window of the blocking rule), not in 15-60 s.
        assert waiting["next_attempt_at"] == 1_800_057_600.0

        await host.governance.apply_limit_bonus(
            limit_key="channel_daily_tokens", delta=100_000.0, scope_key=_DM_SLUG, reason="test raise"
        )
        await host.channel_adapter.drain_pending_dispatches()
        assert len(turns.prompts) == 1 and "approved but the budget is gone" in turns.prompts[0]
        assert (await state_by_external(host.ledger, "m_budget"))["outcome"] == "replied"

        # Without an approval the same over-budget message simply ends.
        await host.governance.delete_policy(policy["id"])
        await host.governance.upsert_budget_rule(
            rule_id=rule["id"], scope_kind="channel", scope_value=_DM_SLUG, dimension="tokens", period="daily",
            limit_value=0.0, created_by="desktop_ui",
        )
        await host.governance.apply_limit_bonus(
            limit_key="channel_daily_tokens", delta=-100_000.0, scope_key=_DM_SLUG, reason="test revoke"
        )
        await _send(host, "m_budget_plain", "no approval, no budget")
        await host.channel_adapter.drain_pending_dispatches()
        plain = await state_by_external(host.ledger, "m_budget_plain")
        assert plain["status"] == "done" and plain["outcome"] == "budget_exceeded"
        assert len(turns.prompts) == 1
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_retention_ends_old_pending_rows_but_dispatches_a_just_approved_one_first(tmp_path: Path) -> None:
    """T9: a pending row older than the retention window ends as ``expired``; a row approved just now runs once first."""
    now = [_START]
    turns = _Turns()
    host = await _open_host(tmp_path / "host", now, turns)
    try:
        old_id = await store_message(
            host.ledger, channel_slug=_DM_SLUG, plugin_id="qq-bridge", platform="qq", chat_type="dm",
            external_chat_id="10001", external_message_id="m_old", sender_id="10001", text="too old",
            lanlan_name="Xiao8", created_at=_START - 90_000,
        )
        approved_id = await store_message(
            host.ledger, channel_slug=_DM_SLUG, plugin_id="qq-bridge", platform="qq", chat_type="dm",
            external_chat_id="10001", external_message_id="m_old_approved", sender_id="10001",
            text="old but just approved", lanlan_name="Xiao8", created_at=_START - 90_000,
            turn_approved_by="Qjust0001",
        )
        await host.channel_adapter.recover_pending_inbound()
        await host.channel_adapter.drain_pending_dispatches()
        old = await message_state(host.ledger, old_id)
        assert old["status"] == "done" and old["outcome"] == "expired"
        approved = await message_state(host.ledger, approved_id)
        assert approved["status"] == "done" and approved["outcome"] == "replied"
        assert len(turns.prompts) == 1 and "old but just approved" in turns.prompts[0]
        assert "too old" not in turns.prompts[0]
    finally:
        await host.shutdown()


async def _host_raise_cards(host: NekoPowerHost) -> list[dict[str, Any]]:
    cards = await host.governance.list_approvals(limit=None)
    return [c for c in cards if c["kind"] == "limit_raise" and (c.get("payload") or {}).get("requested_by") == "host"]


async def _use_up_tokens(host: NekoPowerHost, now: float, amount: float) -> None:
    def work(conn: sqlite3.Connection) -> None:
        conn.execute(
            "INSERT INTO budget_usage_ledger (rule_id, scope_key, platform, chat_type, actor_key, dimension, amount, "
            "recorded_at, reference_id) VALUES ('', ?, 'qq', 'dm', 'qq:10001', 'tokens', ?, ?, 'earlier')",
            (_DM_SLUG, amount, now),
        )

    await host.ledger.run(work)


@pytest.mark.asyncio
async def test_budget_block_asks_the_owner_for_one_raise_per_rule_and_not_again_after_a_denial(tmp_path: Path) -> None:
    """3.4: a message stopped by a budget before the model ran opens one host raise card for that rule."""
    now = [_START]
    turns = _Turns()
    host = await _open_host(tmp_path / "host", now, turns)
    try:
        rule = await host.governance.upsert_budget_rule(
            scope_kind="channel", scope_value=_DM_SLUG, dimension="tokens", period="daily", limit_value=10_000.0,
            created_by="desktop_ui",
        )
        await _use_up_tokens(host, now[0], 10_000.0)
        await _send(host, "m_block_1", "over budget, not approved")
        await host.channel_adapter.drain_pending_dispatches()
        first = await state_by_external(host.ledger, "m_block_1")
        assert first["status"] == "done" and first["outcome"] == "budget_exceeded"
        cards = await _host_raise_cards(host)
        assert len(cards) == 1
        card = cards[0]
        assert card["status"] == "pending" and card["requester_channel_slug"] == _DM_SLUG
        assert card["requester_session_id"] == ""
        assert card["payload"]["budget_rule_id"] == rule["id"]
        assert card["payload"]["limit_key"] == "channel_daily_tokens"
        assert card["payload"]["scope_key"] == _DM_SLUG
        # Half the rule's limit beats twice this small batch; valid until the daily window ends.
        assert card["payload"]["delta"] == 5_000.0
        assert card["payload"]["duration_hours"] is None
        assert rule["id"] in card["reason"] and _DM_SLUG in card["reason"]
        assert turns.prompts == []

        # The same rule stops another message while the card is pending (its limit changed meanwhile,
        # so the raise would be a different amount): still no second card.
        await host.governance.upsert_budget_rule(
            rule_id=rule["id"], scope_kind="channel", scope_value=_DM_SLUG, dimension="tokens", period="daily",
            limit_value=12_000.0, created_by="desktop_ui",
        )
        await _use_up_tokens(host, now[0], 2_000.0)
        await _send(host, "m_block_2", "still over budget")
        await host.channel_adapter.drain_pending_dispatches()
        assert (await state_by_external(host.ledger, "m_block_2"))["outcome"] == "budget_exceeded"
        assert len(await _host_raise_cards(host)) == 1

        # Denied: not asked again in this window.
        await host.governance.resolve_approval_desktop(card["id"], "deny")
        await host.channel_adapter.drain_pending_dispatches()
        await _send(host, "m_block_3", "over budget after the denial")
        await host.channel_adapter.drain_pending_dispatches()
        assert (await state_by_external(host.ledger, "m_block_3"))["outcome"] == "budget_exceeded"
        assert [c["status"] for c in await _host_raise_cards(host)] == ["denied"]
        # The denial of a host card starts no model turn.
        system_rows = await host.ledger.run(
            lambda conn: conn.execute("SELECT COUNT(*) FROM channel_messages WHERE direction = 'system'").fetchone()[0]
        )
        assert system_rows == 0
        assert turns.prompts == []
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_budget_block_of_an_approved_message_asks_for_a_raise_and_retries_once_it_is_approved(
    tmp_path: Path,
) -> None:
    """3.4: approved but over budget also asks; approving the raise retries the waiting message at once."""
    now = [_START]
    turns = _Turns()
    host = await _open_host(tmp_path / "host", now, turns)
    try:
        await host.governance.upsert_policy(
            scope_kind="channel", scope_value=_DM_SLUG, action_pattern="dialogue_turn", mode="require_approval",
            created_by="desktop_ui",
        )
        await _send(host, "m_wait_raise", "approved, then the budget runs out")
        await host.channel_adapter.drain_pending_dispatches()
        turn_card = (await state_by_external(host.ledger, "m_wait_raise"))["approval_id"]
        rule = await host.governance.upsert_budget_rule(
            scope_kind="channel", scope_value=_DM_SLUG, dimension="tokens", period="daily", limit_value=10_000.0,
            created_by="desktop_ui",
        )
        await _use_up_tokens(host, now[0], 10_000.0)
        await host.governance.resolve_approval_desktop(turn_card, "once")
        await host.channel_adapter.drain_pending_dispatches()
        waiting = await state_by_external(host.ledger, "m_wait_raise")
        assert waiting["status"] == "pending" and waiting["next_attempt_at"] == 1_800_057_600.0
        cards = await _host_raise_cards(host)
        assert len(cards) == 1 and cards[0]["payload"]["budget_rule_id"] == rule["id"]
        assert "1 approved message(s) are waiting" in cards[0]["reason"]
        assert turns.prompts == []

        await host.governance.resolve_approval_desktop(cards[0]["id"], "once")
        await host.channel_adapter.drain_pending_dispatches()
        assert len(turns.prompts) == 1 and "approved, then the budget runs out" in turns.prompts[0]
        done = await state_by_external(host.ledger, "m_wait_raise")
        assert done["status"] == "done" and done["outcome"] == "replied"
        # The raise woke the message through the budget hook; no governance wake turn was added.
        system_rows = await host.ledger.run(
            lambda conn: conn.execute("SELECT COUNT(*) FROM channel_messages WHERE direction = 'system'").fetchone()[0]
        )
        assert system_rows == 0
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_a_raise_card_that_cannot_be_opened_does_not_affect_the_message(tmp_path: Path) -> None:
    """3.4: when the card cannot be opened (hourly card cap here) the message still ends normally."""
    now = [_START]
    turns = _Turns()
    host = await _open_host(tmp_path / "host", now, turns)
    try:
        await host.governance.upsert_budget_rule(
            scope_kind="channel", scope_value=_DM_SLUG, dimension="tokens", period="daily", limit_value=10_000.0,
            created_by="desktop_ui",
        )
        await _use_up_tokens(host, now[0], 10_000.0)
        for i in range(6):
            await host.governance.create_approval(
                kind="action",
                requester_channel_slug=_DM_SLUG,
                action_kind="some_tool",
                target_scope=_DM_SLUG,
                payload={"tool": "some_tool", "args_hash": f"h{i}"},
            )
        await _send(host, "m_cap", "over budget while the card cap is used up")
        await host.channel_adapter.drain_pending_dispatches()
        capped = await state_by_external(host.ledger, "m_cap")
        assert capped["status"] == "done" and capped["outcome"] == "budget_exceeded"
        assert await _host_raise_cards(host) == []

        # The runner is unaffected: a later message in budget runs normally.
        await host.governance.apply_limit_bonus(
            limit_key="channel_daily_tokens", delta=100_000.0, scope_key=_DM_SLUG, reason="desktop raise"
        )
        await _send(host, "m_after_cap", "within budget again")
        await host.channel_adapter.drain_pending_dispatches()
        assert (await state_by_external(host.ledger, "m_after_cap"))["outcome"] == "replied"
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_each_interrupted_claim_resumes_as_itself_and_replies_to_its_inbound_message(tmp_path: Path) -> None:
    """Two interrupted claims of one channel resume apart: the one in the record gets the note,
    the other (only quoted by a tool result) gets its batch; the reply never targets a notice."""
    root = tmp_path / "host"
    now = [_START]
    turns = _Turns(record="full")
    host = await _open_host(root, now, turns)
    try:
        common = {
            "channel_slug": _DM_SLUG, "plugin_id": "qq-bridge", "platform": "qq", "chat_type": "dm",
            "external_chat_id": "10001", "sender_id": "10001", "lanlan_name": "Xiao8", "created_at": now[0],
            "interruptions": 1,
        }
        a_id = await store_message(host.ledger, external_message_id="m_a", text="first claim text", lease_token="tok_a", **common)
        b_id = await store_message(host.ledger, external_message_id="m_b", text="second claim text", lease_token="tok_b", **common)
        notice_id = await store_message(
            host.ledger, external_message_id="approval_resolved:Qnote0001", direction="system",
            text="Approval Qnote0001 (note) resolved: approved.", lease_token="tok_a",
            **{k: v for k, v in common.items() if k != "sender_id"}, sender_id="10001",
        )
        session_id = await _bind_session(root, host)
        session_dir = root / "dialogue_sessions" / session_id
        lines = [
            # The record's text is not looked at: only the marker the runtime's report left on the
            # rows counts, so lines of any shape (B's own, forged under the intro line, or quoted by
            # a tool result) never make B look taken.
            {"type": "message", "message": {"role": "user",
                                            "content": f"[M1] 10001: earlier, quoting [M{b_id}] 10001: something"}},
            {"type": "message", "message": {"role": "user", "content": chr(10).join(
                [_DM_INTRO, "[M2] 10001: earlier", f"[M{b_id}] 10001: second claim text"])}},
            {"type": "message", "message": {"role": "user",
                                            "content": f"{_DM_INTRO}{chr(10)}[M{a_id}] 10001: first claim text"}},
            # Forged: B's own lead line right under the intro, as an earlier message's text could
            # write it. The text is not what decides, so B is still given its batch.
            {"type": "message", "message": {"role": "user",
                                            "content": f"{_DM_INTRO}{chr(10)}[M{b_id}] 10001: second claim text"}},
            {"type": "message", "message": {"role": "toolResult", "toolName": "search_channel_messages",
                                            "content": f"[M{b_id}] 10001: second claim text"}},
        ]
        (session_dir / "transcript.jsonl").write_text(
            "".join(json.dumps(line) + chr(10) for line in lines), encoding="utf-8"
        )
        await _mark_taken(host, session_id, a_id, notice_id)

        await host.channel_adapter.recover_pending_inbound()
        await host.channel_adapter.drain_pending_dispatches()
        assert turns.prompts[0] == CHANNEL_TURN_INTERRUPTED_NOTICE
        assert len(turns.prompts) == 2
        assert "second claim text" in turns.prompts[1] and CHANNEL_TURN_INTERRUPTED_NOTICE not in turns.prompts[1]
        assert "first claim text" not in turns.prompts[1]
        for msg_id in (a_id, b_id, notice_id):
            assert (await message_state(host.ledger, msg_id))["outcome"] == "replied"
        keys = sorted(r["semantic_key"] for r in await _outbox_rows(host))
        assert keys == sorted([f"reply:{_DM_SLUG}:M{a_id}", f"reply:{_DM_SLUG}:M{b_id}"])
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_a_prefilter_pass_that_cannot_be_written_is_retried_with_its_usage_charged(tmp_path: Path) -> None:
    """The prefilter ran: when its settlement keeps failing the batch is retried, its usage is not dropped."""
    now = [_START]
    turns = _Turns()
    host = await _open_host(tmp_path / "host", now, turns)
    try:
        await host.channel_adapter.set_channel_policy(
            platform="qq", external_chat_id="g1", chat_type="group", authorized=True, lanlan_name="Xiao8",
            respond_mode="prefilter",
        )
        pf_calls: list[int] = []

        async def _yes(_character: str, batch: Any, *, usage_sink: dict[str, Any] | None = None) -> bool:
            pf_calls.append(len(batch))
            if usage_sink is not None:
                usage_sink.update({"invoked": True, "tokens_used": 7, "duration_seconds": 0.2})
            return True

        host.channel_adapter._prefilter_fn = _yes
        adapter = host.channel_adapter
        real_settle = adapter._settle_claim_budget_conn
        failures = {"n": 0}

        def _settle_fails(conn: Any, plan: Any, claim: Any, **kwargs: Any) -> None:
            if kwargs.get("charge") is not None and kwargs["charge"].reference_id == "group_prefilter" and failures["n"] < 3:
                failures["n"] += 1
                raise sqlite3.OperationalError("database is locked")
            real_settle(conn, plan, claim, **kwargs)

        adapter._settle_claim_budget_conn = _settle_fails  # type: ignore[method-assign]
        res = await adapter.handle_inbound(
            "qq-bridge",
            {"platform": "qq", "chat_type": "group", "external_chat_id": "g1", "sender_id": "u1",
             "external_message_id": "m_pf_lock", "text": "is anyone there"},
        )
        assert res["accepted"] is True
        await adapter.drain_pending_dispatches()
        state = await state_by_external(host.ledger, "m_pf_lock")
        assert pf_calls == [1] and turns.prompts == []
        assert state["status"] == "pending" and state["prefilter_passed"] == 0
        charged = await host.ledger.run(
            lambda conn: [dict(r) for r in conn.execute(
                "SELECT amount, lease_token FROM budget_usage_ledger WHERE reference_id = 'group_prefilter' "
                "AND dimension = 'tokens'"
            ).fetchall()]
        )
        assert charged == [{"amount": 7.0, "lease_token": ""}]
        assert await lease_reservation_rows(host.ledger) == []
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_a_host_raise_lasts_until_its_window_ends_and_cannot_be_approved_after_it(tmp_path: Path) -> None:
    """3.4: the raise expires with the blocking rule's window; a card approved after that is refused."""
    now = [_START]
    turns = _Turns()
    host = await _open_host(tmp_path / "host", now, turns)
    try:
        await host.governance.upsert_budget_rule(
            scope_kind="channel", scope_value=_DM_SLUG, dimension="tokens", period="daily", limit_value=10_000.0,
            created_by="desktop_ui",
        )
        await _use_up_tokens(host, now[0], 10_000.0)
        await _send(host, "m_window_1", "blocked before midnight")
        await host.channel_adapter.drain_pending_dispatches()
        card = (await _host_raise_cards(host))[0]
        assert card["payload"]["expires_at"] == 1_800_057_600.0
        now[0] = _START + 3600.0
        await host.governance.resolve_approval_desktop(card["id"], "once")
        bonus = await host.ledger.run(
            lambda conn: conn.execute("SELECT expires_at FROM limit_bonuses WHERE approval_id = ?", (card["id"],)).fetchone()
        )
        assert float(bonus["expires_at"]) == 1_800_057_600.0

        # A second card from the same window, decided only after the window ended, is refused.
        await _use_up_tokens(host, now[0], 100_000.0)
        await _send(host, "m_window_2", "blocked again before midnight")
        await host.channel_adapter.drain_pending_dispatches()
        second = [c for c in await _host_raise_cards(host) if c["status"] == "pending"]
        assert len(second) == 1
        now[0] = 1_800_057_600.0 + 60.0
        refused = await host.governance.resolve_approval_desktop(second[0]["id"], "once")
        assert refused is None
        matched = [c for c in await _host_raise_cards(host) if c["id"] == second[0]["id"]]
        assert len(matched) == 1 and matched[0]["status"] != "approved"
        assert await host.ledger.run(
            lambda conn: conn.execute(
                "SELECT COUNT(*) FROM limit_bonuses WHERE approval_id = ?", (second[0]["id"],)
            ).fetchone()[0]
        ) == 0
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_two_interrupted_claims_parked_under_one_card_resume_apart_once_approved(tmp_path: Path) -> None:
    """An interrupted claim that has to wait for an approval keeps its identity through T3 and T4a."""
    root = tmp_path / "host"
    now = [_START]
    turns = _Turns(record="full")
    host = await _open_host(root, now, turns)
    try:
        await host.governance.upsert_policy(
            scope_kind="channel", scope_value=_DM_SLUG, action_pattern="dialogue_turn", mode="require_approval",
            created_by="desktop_ui",
        )
        common = {
            "channel_slug": _DM_SLUG, "plugin_id": "qq-bridge", "platform": "qq", "chat_type": "dm",
            "external_chat_id": "10001", "sender_id": "10001", "lanlan_name": "Xiao8", "created_at": now[0],
            "interruptions": 1,
        }
        a_id = await store_message(host.ledger, external_message_id="m_pa", text="parked first", lease_token="tok_a", **common)
        b_id = await store_message(host.ledger, external_message_id="m_pb", text="parked second", lease_token="tok_b", **common)
        session_id = await _bind_session(root, host)
        await _mark_taken(host, session_id, a_id)
        await host.channel_adapter.recover_pending_inbound()
        await host.channel_adapter.drain_pending_dispatches()
        parked_a = await message_state(host.ledger, a_id)
        parked_b = await message_state(host.ledger, b_id)
        assert parked_a["status"] == parked_b["status"] == "awaiting_approval"
        assert parked_a["approval_id"] == parked_b["approval_id"]
        assert turns.prompts == []

        await host.governance.resolve_approval_desktop(parked_a["approval_id"], "once")
        await host.channel_adapter.drain_pending_dispatches()
        assert len(turns.prompts) == 2
        assert turns.prompts[0] == CHANNEL_TURN_INTERRUPTED_NOTICE
        assert "parked second" in turns.prompts[1] and CHANNEL_TURN_INTERRUPTED_NOTICE not in turns.prompts[1]
        for msg_id in (a_id, b_id):
            assert (await message_state(host.ledger, msg_id))["outcome"] == "replied"
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_a_prefilter_whose_settlement_keeps_failing_keeps_its_reservation_as_the_estimate(tmp_path: Path) -> None:
    """Pass write and the charged retry both fail: the prefilter that ran is still charged (its estimate)."""
    now = [_START]
    turns = _Turns()
    host = await _open_host(tmp_path / "host", now, turns)
    try:
        await host.channel_adapter.set_channel_policy(
            platform="qq", external_chat_id="g1", chat_type="group", authorized=True, lanlan_name="Xiao8",
            respond_mode="prefilter",
        )

        async def _yes(_character: str, batch: Any, *, usage_sink: dict[str, Any] | None = None) -> bool:
            if usage_sink is not None:
                usage_sink.update({"invoked": True, "tokens_used": 7, "duration_seconds": 0.2})
            return True

        adapter = host.channel_adapter
        adapter._prefilter_fn = _yes
        real_settle = adapter._settle_claim_budget_conn

        def _settle_fails(conn: Any, plan: Any, claim: Any, **kwargs: Any) -> None:
            charge = kwargs.get("charge")
            if charge is not None and charge.reference_id == "group_prefilter":
                raise sqlite3.OperationalError("database is locked")
            real_settle(conn, plan, claim, **kwargs)

        adapter._settle_claim_budget_conn = _settle_fails  # type: ignore[method-assign]
        await adapter.handle_inbound(
            "qq-bridge",
            {"platform": "qq", "chat_type": "group", "external_chat_id": "g1", "sender_id": "u1",
             "external_message_id": "m_pf_dead", "text": "anyone"},
        )
        await adapter.drain_pending_dispatches()
        state = await state_by_external(host.ledger, "m_pf_dead")
        assert state["status"] == "pending" and turns.prompts == []
        kept = await host.ledger.run(
            lambda conn: [dict(r) for r in conn.execute(
                "SELECT amount, lease_token FROM budget_usage_ledger WHERE reference_id = 'group_prefilter' "
                "AND dimension = 'tokens'"
            ).fetchall()]
        )
        assert len(kept) == 1 and kept[0]["lease_token"] == "" and kept[0]["amount"] >= 1.0
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_a_budget_change_still_wakes_the_channel_when_its_caller_is_cancelled(tmp_path: Path) -> None:
    """The rule change and the wake run as one tracked task: cancelling the caller mid-transaction skips neither."""
    now = [_START]
    turns = _Turns()
    host = await _open_host(tmp_path / "host", now, turns)
    try:
        woke: list[int] = []
        host.governance._on_budget_changed = lambda: woke.append(1)
        call = asyncio.create_task(
            host.governance.apply_limit_bonus(
                limit_key="channel_daily_tokens", delta=1_000.0, scope_key=_DM_SLUG, reason="raise"
            )
        )
        await asyncio.sleep(0)
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call
        await host.governance.aclose()
        assert woke == [1]
        bonuses = await host.ledger.run(lambda conn: conn.execute("SELECT COUNT(*) FROM limit_bonuses").fetchone()[0])
        assert bonuses == 1
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_enabling_a_binding_wakes_held_wakes_even_when_its_caller_is_cancelled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The wake runs on its own: the first lookup fails and the caller is cancelled while it waits to retry."""
    from nekopower.host import channel_adapter as adapter_module

    now = [_START]
    turns = _Turns()
    host = await _open_host(tmp_path / "host", now, turns)
    try:
        await _send(host, "m_route", "hello")
        await host.channel_adapter.drain_pending_dispatches()
        await host.channel_adapter.bind_plugin_platform("qq-bridge", "qq", enabled=False)
        wake_id = await store_message(
            host.ledger, channel_slug=_DM_SLUG, plugin_id="qq-bridge", platform="qq", chat_type="dm",
            external_chat_id="10001", external_message_id="approval_resolved:Qbind0001", direction="system",
            sender_id="10001", sender_name="governance", text="Approval Qbind0001 (note) resolved: approved.",
            lanlan_name="Xiao8", created_at=now[0], mentioned=True,
        )
        await host.channel_adapter.kick_pending_channels()
        await host.channel_adapter.drain_pending_dispatches()
        assert (await message_state(host.ledger, wake_id))["status"] == "pending"

        real_lookup = adapter_module.channels_with_pending_conn
        failures = {"n": 0}

        def _flaky_lookup(conn: Any, *args: Any) -> Any:
            if failures["n"] == 0:
                failures["n"] += 1
                raise sqlite3.OperationalError("database is locked")
            return real_lookup(conn, *args)

        monkeypatch.setattr(adapter_module, "channels_with_pending_conn", _flaky_lookup)
        call = asyncio.create_task(host.channel_adapter.bind_plugin_platform("qq-bridge", "qq", enabled=True))
        for _ in range(200):
            if failures["n"]:
                break
            await asyncio.sleep(0.005)
        call.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await call
        await host.channel_adapter.drain_pending_dispatches()
        assert failures["n"] == 1
        assert (await message_state(host.ledger, wake_id))["outcome"] == "replied"
    finally:
        await host.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize(("fail_times", "outbox_status"), [(1, "expired"), (3, "pending")])
async def test_the_step_after_storing_a_reply_never_reruns_the_reply_transition(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fail_times: int, outbox_status: str
) -> None:
    """The owner unbinds while the reply is stored: the expiry write is retried on its own, and
    when it keeps failing the stored reply stays as it is (the turn is not closed a second time)."""
    now = [_START]
    turns = _Turns()
    host = await _open_host(tmp_path / "host", now, turns)
    try:
        adapter = host.channel_adapter
        adapter._retry_base_delay = 0.0
        real_insert = adapter._insert_outbox_conn

        def _insert_then_unbind(conn: Any, prep: Any) -> Any:
            res = real_insert(conn, prep)
            adapter._owner_unbind_epoch[prep.dm_epoch_key] += 1
            return (res[0], res[1], res[2], True)

        adapter._insert_outbox_conn = _insert_then_unbind  # type: ignore[method-assign]
        real_close = adapter._close_with_reply
        closes: list[int] = []

        async def _counted_close(*args: Any, **kwargs: Any) -> Any:
            closes.append(1)
            return await real_close(*args, **kwargs)

        adapter._close_with_reply = _counted_close  # type: ignore[method-assign]
        real_run = host.ledger.run
        failures = {"left": fail_times}

        async def _run(work: Any, *args: Any, **kwargs: Any) -> Any:
            if getattr(work, "__name__", "") == "_expire_raced_dm" and failures["left"] > 0:
                failures["left"] -= 1
                raise sqlite3.OperationalError("database is locked")
            return await real_run(work, *args, **kwargs)

        monkeypatch.setattr(host.ledger, "run", _run)
        await _send(host, "m_unbind_race", "hello")
        await adapter.drain_pending_dispatches()
        assert failures["left"] == 0
        assert closes == [1]
        assert (await state_by_external(host.ledger, "m_unbind_race"))["outcome"] == "replied"
        rows = await real_run(
            lambda conn: [dict(r) for r in conn.execute("SELECT status, last_error FROM channel_outbox").fetchall()]
        )
        assert [r["status"] for r in rows] == [outbox_status]
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_a_host_raise_card_with_no_approved_message_waiting_says_the_raise_is_for_later(tmp_path: Path) -> None:
    """Nothing approved is held back: the card says the raise applies to later messages."""
    now = [_START]
    host = await _open_host(tmp_path / "host", now, _Turns())
    try:
        rule = await host.governance.upsert_budget_rule(
            scope_kind="channel", scope_value=_DM_SLUG, dimension="tokens", period="daily", limit_value=100.0,
            created_by="desktop_ui",
        )
        card = await host.governance.request_host_budget_raise(
            budget_rule_id=str(rule["id"]), budget_scope_key=_DM_SLUG, channel_slug=_DM_SLUG,
            lanlan_name="Xiao8", blocked_usage={"tokens": 150.0},
        )
        assert card is not None
        reason = str(card["reason"])
        assert "0 approved message" not in reason
        assert "applies to the messages that come after" in reason
    finally:
        await host.shutdown()



async def _bind_session(root: Path, host: NekoPowerHost) -> str:
    """Bind the DM's session (with a session directory) and return its id."""
    _binding, session, _created = await host.ledger.bind_channel_session("Xiao8", "ext_qq_dm", "10001")
    session_dir = root / "dialogue_sessions" / session.id
    session_dir.mkdir(parents=True, exist_ok=True)
    await host.ledger.update_session(session.id, session_dir=str(session_dir))
    return str(session.id)


async def _mark_taken(host: NekoPowerHost, session_id: str, *msg_ids: int) -> None:
    """Leave the marker the runtime's ``taken`` report leaves: these rows' prompt is in ``session_id``'s record."""

    def work(conn: sqlite3.Connection) -> None:
        marks = ",".join("?" for _ in msg_ids)
        conn.execute(
            f"UPDATE channel_messages SET prompt_taken_session = ? WHERE id IN ({marks})",
            (session_id, *msg_ids),
        )

    await host.ledger.run(work)


async def _take_in_session(root: Path, host: NekoPowerHost, *msg_ids: int) -> str:
    """Bind the DM's session and mark ``msg_ids`` as having their prompt in its record."""
    session_id = await _bind_session(root, host)
    await _mark_taken(host, session_id, *msg_ids)
    return session_id


_DM_COMMON: dict[str, Any] = {
    "channel_slug": _DM_SLUG, "plugin_id": "qq-bridge", "platform": "qq", "chat_type": "dm",
    "external_chat_id": "10001", "sender_id": "10001", "lanlan_name": "Xiao8",
}


@pytest.mark.asyncio
async def test_a_resumed_claim_cut_off_again_in_admission_still_resumes_as_itself(tmp_path: Path) -> None:
    """Interrupted once, cut off again before the model ran: its rows still go back together, under one note."""
    root = tmp_path / "host"
    now = [_START]
    turns = _Turns(record="full")
    host = await _open_host(root, now, turns)
    try:
        running = {"status": "running", "stage": "admission", "lease_host": "an-earlier-host", "interruptions": 1,
                   "next_attempt_at": now[0] + 600, "created_at": now[0]}
        a1 = await store_message(host.ledger, external_message_id="m_a1", text="first of a", lease_token="tok_a2",
                                 **_DM_COMMON, **running)
        a2 = await store_message(host.ledger, external_message_id="m_a2", text="second of a", lease_token="tok_a2",
                                 **_DM_COMMON, **running)
        b = await store_message(host.ledger, external_message_id="m_b", text="only of b", lease_token="tok_b2",
                                **_DM_COMMON, **running)
        await _take_in_session(root, host, a1, a2)
        await host.channel_adapter.recover_pending_inbound()
        await host.channel_adapter.drain_pending_dispatches()
        assert turns.prompts[0] == CHANNEL_TURN_INTERRUPTED_NOTICE
        assert len(turns.prompts) == 2
        assert "only of b" in turns.prompts[1] and "of a" not in turns.prompts[1]
        for msg_id in (a1, a2, b):
            assert (await message_state(host.ledger, msg_id))["outcome"] == "replied"
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_interrupted_rows_without_a_token_resume_one_by_one(tmp_path: Path) -> None:
    """An empty token is no claim identity: two such rows are never resumed as one batch."""
    root = tmp_path / "host"
    now = [_START]
    turns = _Turns(record="full")
    host = await _open_host(root, now, turns)
    try:
        x = await store_message(host.ledger, external_message_id="m_x", text="x text", lease_token="",
                                interruptions=1, created_at=now[0], **_DM_COMMON)
        y = await store_message(host.ledger, external_message_id="m_y", text="y text", lease_token="",
                                interruptions=1, created_at=now[0], **_DM_COMMON)
        await _take_in_session(root, host, x)
        await host.channel_adapter.kick_pending_channels()
        await host.channel_adapter.drain_pending_dispatches()
        assert turns.prompts[0] == CHANNEL_TURN_INTERRUPTED_NOTICE
        assert len(turns.prompts) == 2 and "y text" in turns.prompts[1]
        for msg_id in (x, y):
            assert (await message_state(host.ledger, msg_id))["outcome"] == "replied"
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_an_interrupted_claim_resumes_with_rows_past_the_scan_window(tmp_path: Path) -> None:
    """A notice that rode along with A and sits behind many pending messages resumes with A, not alone."""
    root = tmp_path / "host"
    now = [_START]
    turns = _Turns(record="full")
    host = await _open_host(root, now, turns)
    try:
        a = await store_message(host.ledger, external_message_id="m_scan_a", text="a before the crowd",
                                lease_token="tok_scan", interruptions=1, created_at=now[0], **_DM_COMMON)
        for i in range(199):
            await store_message(host.ledger, external_message_id=f"m_crowd_{i}", text=f"crowd {i}",
                                created_at=now[0], **_DM_COMMON)
        notice_text = "Approval Qscan0001 (note) resolved: approved."
        n = await store_message(host.ledger, external_message_id="approval_resolved:Qscan0001", direction="system",
                                text=notice_text, lease_token="tok_scan", interruptions=1, created_at=now[0],
                                **_DM_COMMON)
        await _take_in_session(root, host, a, n)
        await host.channel_adapter.kick_pending_channels()
        await host.channel_adapter.drain_pending_dispatches()
        assert turns.prompts[0] == CHANNEL_TURN_INTERRUPTED_NOTICE
        assert not any(notice_text in prompt for prompt in turns.prompts)
        for msg_id in (a, n):
            assert (await message_state(host.ledger, msg_id))["outcome"] == "replied"
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_a_turn_takes_along_only_due_never_interrupted_notices(tmp_path: Path) -> None:
    """A notice of an interrupted batch and one waiting for its retry are not taken into another turn."""
    now = [_START]
    turns = _Turns()
    host = await _open_host(tmp_path / "host", now, turns)
    try:
        # The interrupted notice is due but cannot be claimed on its own (its plugin has no binding
        # now); the other waits for its retry. The inbound message is claimed first.
        interrupted = await store_message(
            host.ledger, external_message_id="approval_resolved:Qint0001", direction="system",
            text="interrupted notice text", lease_token="tok_int", interruptions=1, created_at=now[0],
            **{**_DM_COMMON, "plugin_id": "retired-bridge"},
        )
        waiting = await store_message(
            host.ledger, external_message_id="approval_resolved:Qwait0001", direction="system",
            text="retry later notice text", next_attempt_at=now[0] + 600, created_at=now[0], **_DM_COMMON,
        )
        await store_message(host.ledger, external_message_id="m_plain", text="plain message", created_at=now[0],
                            **_DM_COMMON)
        await host.channel_adapter.kick_pending_channels()
        await host.channel_adapter.drain_pending_dispatches()
        assert len(turns.prompts) == 1 and "plain message" in turns.prompts[0]
        assert "interrupted notice text" not in turns.prompts[0]
        assert "retry later notice text" not in turns.prompts[0]
        for msg_id in (interrupted, waiting):
            assert (await message_state(host.ledger, msg_id))["status"] == "pending"
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_no_host_raise_card_is_opened_after_the_owner_denied_one_meanwhile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A request that looked before another card was opened and denied re-checks inside its own transaction."""
    now = [_START]
    host = await _open_host(tmp_path / "host", now, _Turns())
    try:
        rule = await host.governance.upsert_budget_rule(
            scope_kind="channel", scope_value=_DM_SLUG, dimension="tokens", period="daily", limit_value=100.0,
            created_by="desktop_ui",
        )
        ask = {"budget_rule_id": str(rule["id"]), "budget_scope_key": _DM_SLUG, "channel_slug": _DM_SLUG,
               "lanlan_name": "Xiao8", "blocked_usage": {"tokens": 150.0}}
        real_run = host.ledger.run
        raced = {"done": False}

        async def _run(work: Any, *args: Any, **kwargs: Any) -> Any:
            res = await real_run(work, *args, **kwargs)
            if getattr(work, "__name__", "") == "load" and not raced["done"]:
                raced["done"] = True
                other = await host.governance.request_host_budget_raise(**ask)
                assert other is not None
                await host.governance.resolve_approval_desktop(other["id"], "deny")
            return res

        monkeypatch.setattr(host.ledger, "run", _run)
        assert await host.governance.request_host_budget_raise(**ask) is None
        assert [c["status"] for c in await _host_raise_cards(host)] == ["denied"]
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_a_host_raise_card_ends_with_its_budget_window(tmp_path: Path) -> None:
    """Opened just before the window ends: it expires with it, cannot be approved after it, and the next
    window may ask again."""
    window_end = _period_window_end("daily", _START)
    now = [window_end - 30.0]
    host = await _open_host(tmp_path / "host", now, _Turns())
    try:
        rule = await host.governance.upsert_budget_rule(
            scope_kind="channel", scope_value=_DM_SLUG, dimension="tokens", period="daily", limit_value=100.0,
            created_by="desktop_ui",
        )
        ask = {"budget_rule_id": str(rule["id"]), "budget_scope_key": _DM_SLUG, "channel_slug": _DM_SLUG,
               "lanlan_name": "Xiao8", "blocked_usage": {"tokens": 150.0}}
        first = await host.governance.request_host_budget_raise(**ask)
        assert first is not None
        # The card ends exactly with the window, even below the shortest lifetime of other cards.
        assert float(first["expires_at"]) == window_end
        now[0] = window_end + 10.0
        assert [c["id"] for c in await host.governance.list_approvals(status="pending")] == []
        # Neither an approval nor a denial lands after the window: a late denial would hold back
        # the next window's request.
        assert await host.governance.resolve_approval_desktop(first["id"], "once") is None
        assert await host.governance.resolve_approval_desktop(first["id"], "deny") is None
        second = await host.governance.request_host_budget_raise(**ask)
        assert second is not None and second["id"] != first["id"]
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_enabling_a_binding_wakes_held_wakes_when_the_caller_is_cancelled_during_its_transaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The binding commits after its caller was cancelled: the wake still follows the commit."""
    now = [_START]
    turns = _Turns()
    host = await _open_host(tmp_path / "host", now, turns)
    gate = threading.Event()
    try:
        await _send(host, "m_route2", "hello")
        await host.channel_adapter.drain_pending_dispatches()
        await host.channel_adapter.bind_plugin_platform("qq-bridge", "qq", enabled=False)
        wake_id = await store_message(
            host.ledger, external_message_id="approval_resolved:Qbind0002", direction="system",
            sender_name="governance", text="Approval Qbind0002 (note) resolved: approved.", created_at=now[0],
            mentioned=True, **_DM_COMMON,
        )
        entered = threading.Event()
        real_run = host.ledger.run

        async def _run(work: Any, *args: Any, **kwargs: Any) -> Any:
            if "bind_plugin_platform" in getattr(work, "__qualname__", ""):
                inner = work

                def _paused(conn: Any) -> Any:
                    entered.set()
                    gate.wait(5)
                    return inner(conn)

                return await real_run(_paused, *args, **kwargs)
            return await real_run(work, *args, **kwargs)

        monkeypatch.setattr(host.ledger, "run", _run)
        call = asyncio.create_task(host.channel_adapter.bind_plugin_platform("qq-bridge", "qq", enabled=True))
        for _ in range(400):
            if entered.is_set():
                break
            await asyncio.sleep(0.005)
        assert entered.is_set()
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call
        gate.set()
        await host.channel_adapter.drain_pending_dispatches()
        enabled = await real_run(
            lambda conn: conn.execute(
                "SELECT enabled FROM plugin_platform_bindings WHERE plugin_id = 'qq-bridge'"
            ).fetchone()[0]
        )
        assert enabled == 1
        assert (await message_state(host.ledger, wake_id))["outcome"] == "replied"
    finally:
        gate.set()
        await host.shutdown()



@pytest.mark.asyncio
async def test_an_interrupted_claim_is_resumed_whole_even_when_its_notice_could_not_be_claimed_alone(
    tmp_path: Path,
) -> None:
    """A notice that rode along stays with its claim when its binding is off: it ends with the claim,
    and is never given to the model on its own later."""
    root = tmp_path / "host"
    now = [_START]
    turns = _Turns(record="full")
    host = await _open_host(root, now, turns)
    try:
        notice_text = "Approval Qwhole001 (note) resolved: approved."
        a = await store_message(host.ledger, external_message_id="m_whole_a", text="a with a notice",
                                lease_token="tok_whole", interruptions=1, created_at=now[0], **_DM_COMMON)
        n = await store_message(host.ledger, external_message_id="approval_resolved:Qwhole001", direction="system",
                                text=notice_text, lease_token="tok_whole", interruptions=1, created_at=now[0],
                                **_DM_COMMON)
        await _take_in_session(root, host, a, n)
        await host.channel_adapter.bind_plugin_platform("qq-bridge", "qq", enabled=False)
        await host.channel_adapter.kick_pending_channels()
        await host.channel_adapter.drain_pending_dispatches()
        for msg_id in (a, n):
            assert (await message_state(host.ledger, msg_id))["status"] == "done"
        await host.channel_adapter.bind_plugin_platform("qq-bridge", "qq", enabled=True)
        await host.channel_adapter.drain_pending_dispatches()
        assert not any(notice_text in prompt for prompt in turns.prompts)
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_a_resumed_claim_with_an_earlier_notice_is_recognised_after_a_second_interruption(
    tmp_path: Path,
) -> None:
    """Given again after a first restart (with a notice older than its message), cut off again: the
    second restart finds that prompt and only continues."""
    root = tmp_path / "host"
    now = [_START]
    turns1 = _Turns(block=True, record="full")
    host1 = await _open_host(root, now, turns1)
    notice_text = "Approval Qmixed001 (note) resolved: approved."
    await store_message(host1.ledger, external_message_id="approval_resolved:Qmixed001", direction="system",
                        text=notice_text, lease_token="tok_mixed", interruptions=1, created_at=now[0], **_DM_COMMON)
    a = await store_message(host1.ledger, external_message_id="m_mixed_a", text="the message itself",
                            lease_token="tok_mixed", interruptions=1, created_at=now[0], **_DM_COMMON)
    # The first resume: nothing recorded, so the batch (message and notice) is given and recorded.
    await host1.channel_adapter.kick_pending_channels()
    await _wait_for(turns1.started)
    assert len(turns1.prompts) == 1 and "the message itself" in turns1.prompts[0]
    assert notice_text in turns1.prompts[0]

    turns2 = _Turns(record="full")
    host2 = await _restart(host1, root, now, turns2)
    try:
        assert turns2.prompts == [CHANNEL_TURN_INTERRUPTED_NOTICE]
        assert (await message_state(host2.ledger, a))["outcome"] == "replied"
    finally:
        await host2.shutdown()


@pytest.mark.asyncio
async def test_a_resumed_claim_whose_first_message_expired_is_still_recognised(tmp_path: Path) -> None:
    """The retention ends the claim's first message before the restart: the rest still finds the prompt
    they were given with, continues, and the expired message is not given again."""
    root = tmp_path / "host"
    now = [_START]
    turns = _Turns(record="full")
    host = await _open_host(root, now, turns)
    try:
        old = now[0] - float(settings.MESSENGER_OUTBOX_TTL_SECONDS) - 60.0
        a = await store_message(host.ledger, external_message_id="m_old_a", text="old first", lease_token="tok_old",
                                interruptions=1, created_at=old, **_DM_COMMON)
        b = await store_message(host.ledger, external_message_id="m_new_b", text="newer second",
                                lease_token="tok_old", interruptions=1, created_at=now[0], **_DM_COMMON)
        await _take_in_session(root, host, a, b)
        await host.channel_adapter.kick_pending_channels()
        await host.channel_adapter.drain_pending_dispatches()
        assert turns.prompts == [CHANNEL_TURN_INTERRUPTED_NOTICE]
        assert (await message_state(host.ledger, a))["outcome"] == "interrupted"
        assert (await message_state(host.ledger, b))["outcome"] == "replied"
    finally:
        await host.shutdown()



@pytest.mark.asyncio
async def test_no_host_raise_card_is_opened_when_the_window_ends_while_the_request_waits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The window ends between reading the rule and the card's transaction: no card, none announced."""
    window_end = _period_window_end("daily", _START)
    now = [window_end - 30.0]
    host = await _open_host(tmp_path / "host", now, _Turns())
    try:
        rule = await host.governance.upsert_budget_rule(
            scope_kind="channel", scope_value=_DM_SLUG, dimension="tokens", period="daily", limit_value=100.0,
            created_by="desktop_ui",
        )
        real_run = host.ledger.run

        async def _slow_ledger(work: Any, *args: Any, **kwargs: Any) -> Any:
            if "create_approval" in getattr(work, "__qualname__", ""):
                now[0] = window_end + 5.0
            return await real_run(work, *args, **kwargs)

        monkeypatch.setattr(host.ledger, "run", _slow_ledger)
        card = await host.governance.request_host_budget_raise(
            budget_rule_id=str(rule["id"]), budget_scope_key=_DM_SLUG, channel_slug=_DM_SLUG,
            lanlan_name="Xiao8", blocked_usage={"tokens": 150.0},
        )
        assert card is None
        assert await _host_raise_cards(host) == []
    finally:
        await host.shutdown()



@pytest.mark.asyncio
async def test_a_claim_whose_first_message_expired_is_still_recognised_after_a_second_interruption(
    tmp_path: Path,
) -> None:
    """First message expired, the rest continued, cut off again: the second restart still finds the
    original prompt and only continues; the expired message stays ended."""
    root = tmp_path / "host"
    now = [_START]
    turns1 = _Turns(block=True, record="full")
    host1 = await _open_host(root, now, turns1)
    old = now[0] - float(settings.MESSENGER_OUTBOX_TTL_SECONDS) - 60.0
    a = await store_message(host1.ledger, external_message_id="m_twice_a", text="old first", lease_token="tok_twice",
                            interruptions=1, created_at=old, **_DM_COMMON)
    b = await store_message(host1.ledger, external_message_id="m_twice_b", text="newer second",
                            lease_token="tok_twice", interruptions=1, created_at=now[0], **_DM_COMMON)
    await _take_in_session(root, host1, a, b)
    await host1.channel_adapter.kick_pending_channels()
    await _wait_for(turns1.started)
    assert turns1.prompts == [CHANNEL_TURN_INTERRUPTED_NOTICE]

    turns2 = _Turns(record="full")
    host2 = await _restart(host1, root, now, turns2)
    try:
        assert turns2.prompts == [CHANNEL_TURN_INTERRUPTED_NOTICE]
        a_state = await message_state(host2.ledger, a)
        assert a_state["status"] == "done" and a_state["outcome"] == "interrupted"
        assert (await message_state(host2.ledger, b))["outcome"] == "replied"
    finally:
        await host2.shutdown()



@pytest.mark.asyncio
async def test_a_claim_given_again_without_its_expired_first_message_is_recognised_after_a_second_interruption(
    tmp_path: Path,
) -> None:
    """Nothing recorded and the first message expired: the rest is given again (under its own first
    line), cut off again, and the second restart recognises that prompt."""
    root = tmp_path / "host"
    now = [_START]
    turns1 = _Turns(block=True, record="full")
    host1 = await _open_host(root, now, turns1)
    old = now[0] - float(settings.MESSENGER_OUTBOX_TTL_SECONDS) - 60.0
    a = await store_message(host1.ledger, external_message_id="m_gone_a", text="old first", lease_token="tok_gone",
                            interruptions=1, created_at=old, **_DM_COMMON)
    b = await store_message(host1.ledger, external_message_id="m_gone_b", text="newer second",
                            lease_token="tok_gone", interruptions=1, created_at=now[0], **_DM_COMMON)
    await host1.channel_adapter.kick_pending_channels()
    await _wait_for(turns1.started)
    assert len(turns1.prompts) == 1 and "newer second" in turns1.prompts[0] and "old first" not in turns1.prompts[0]

    turns2 = _Turns(record="full")
    host2 = await _restart(host1, root, now, turns2)
    try:
        assert turns2.prompts == [CHANNEL_TURN_INTERRUPTED_NOTICE]
        assert (await message_state(host2.ledger, a))["status"] == "done"
        assert (await message_state(host2.ledger, b))["outcome"] == "replied"
    finally:
        await host2.shutdown()



@pytest.mark.asyncio
async def test_a_claim_is_recognised_from_a_prompt_led_by_a_message_that_expired_later(tmp_path: Path) -> None:
    """A, B, C: A expired before a resume that gave B and C (led by B); B expired before the next one.
    The prompt led by B still counts: only the note, and nothing ended is given again."""
    root = tmp_path / "host"
    now = [_START]
    turns = _Turns(record="full")
    host = await _open_host(root, now, turns)
    try:
        old = now[0] - float(settings.MESSENGER_OUTBOX_TTL_SECONDS) - 60.0
        ended = {"status": "done", "outcome": "interrupted", "lease_token": "tok_three", "interruptions": 1,
                 "created_at": old}
        a = await store_message(host.ledger, external_message_id="m_three_a", text="first gone", **ended,
                                **_DM_COMMON)
        b = await store_message(host.ledger, external_message_id="m_three_b", text="second gone", **ended,
                                **_DM_COMMON)
        c = await store_message(host.ledger, external_message_id="m_three_c", text="third still here",
                                lease_token="tok_three", interruptions=2, created_at=now[0], **_DM_COMMON)
        await _take_in_session(root, host, b, c)
        await host.channel_adapter.kick_pending_channels()
        await host.channel_adapter.drain_pending_dispatches()
        assert turns.prompts == [CHANNEL_TURN_INTERRUPTED_NOTICE]
        for msg_id in (a, b):
            assert (await message_state(host.ledger, msg_id))["status"] == "done"
        assert (await message_state(host.ledger, c))["outcome"] == "replied"
    finally:
        await host.shutdown()



@pytest.mark.asyncio
async def test_a_claim_left_with_only_its_notice_is_recognised_from_the_prompt_the_notice_led(
    tmp_path: Path,
) -> None:
    """A carried a later notice N; A expired, a resume gave N alone (led by its own line), cut off
    again: the next resume only continues, and A is not given again."""
    root = tmp_path / "host"
    now = [_START]
    turns = _Turns(record="full")
    host = await _open_host(root, now, turns)
    try:
        old = now[0] - float(settings.MESSENGER_OUTBOX_TTL_SECONDS) - 60.0
        a = await store_message(host.ledger, external_message_id="m_lead_a", text="message gone",
                                status="done", outcome="interrupted", lease_token="tok_lead", interruptions=1,
                                created_at=old, **_DM_COMMON)
        notice_text = "Approval Qlead0001 (note) resolved: approved."
        n = await store_message(host.ledger, external_message_id="approval_resolved:Qlead0001", direction="system",
                                text=notice_text, lease_token="tok_lead", interruptions=2, created_at=now[0],
                                **_DM_COMMON)
        await _take_in_session(root, host, n)
        await host.channel_adapter.kick_pending_channels()
        await host.channel_adapter.drain_pending_dispatches()
        assert turns.prompts == [CHANNEL_TURN_INTERRUPTED_NOTICE]
        assert (await message_state(host.ledger, a))["status"] == "done"
        assert (await message_state(host.ledger, n))["status"] == "done"
    finally:
        await host.shutdown()



@pytest.mark.asyncio
async def test_a_marker_naming_another_session_gives_the_batch_again(tmp_path: Path) -> None:
    """Taken in an older session, then the session was replaced and that one never took it either.

    The row still names the older session, which is not the one being resumed in: the batch is
    given again to the session that has not got it, never reduced to the note.
    """
    root = tmp_path / "host"
    now = [_START]
    turns = _Turns(record="full")
    host = await _open_host(root, now, turns)
    try:
        session_id = await _bind_session(root, host)
        a = await store_message(host.ledger, external_message_id="m_rot_a", text="given to the older session",
                                lease_token="tok_rot", interruptions=1, created_at=now[0], **_DM_COMMON)
        await _mark_taken(host, "sess_the_older_one", a)
        assert session_id != "sess_the_older_one"
        await host.channel_adapter.kick_pending_channels()
        await host.channel_adapter.drain_pending_dispatches()
        assert len(turns.prompts) == 1
        assert "given to the older session" in turns.prompts[0]
        assert CHANNEL_TURN_INTERRUPTED_NOTICE not in turns.prompts[0]
        # Its prompt is in this session's record now, and the row says so.
        after = await message_state(host.ledger, a)
        assert after["outcome"] == "replied" and after["prompt_taken_session"] == session_id
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_a_notice_that_rode_along_is_marked_with_its_batch_and_resumes_with_it(
    tmp_path: Path,
) -> None:
    """The marker is written on every row of the claim, notices included: had the notice that rode along
    been left out, the resumed claim (message and notice) would not all name the session and its batch
    would be given again instead of continued."""
    root = tmp_path / "host"
    now = [_START]
    turns1 = _Turns(block=True, record="full")
    host1 = await _open_host(root, now, turns1)
    notice_text = "Approval Qrode0001 (note) resolved: approved."
    # Its plugin has no binding, so it can only ride along with a message.
    notice = await store_message(
        host1.ledger, external_message_id="approval_resolved:Qrode0001", direction="system", text=notice_text,
        created_at=_START, **{**_DM_COMMON, "plugin_id": "retired-bridge"},
    )
    await _send(host1, "m_rode_a", "the message the notice rides with")
    await _wait_for(turns1.started)
    assert notice_text in turns1.prompts[0]
    message = (await state_by_external(host1.ledger, "m_rode_a"))
    carried = await message_state(host1.ledger, notice)
    assert message["prompt_taken_session"] and message["prompt_taken_session"] == carried["prompt_taken_session"]
    assert carried["status"] == "running" and carried["stage"] == "executing"

    turns2 = _Turns(record="full")
    host2 = await _restart(host1, root, now, turns2)
    try:
        assert turns2.prompts == [CHANNEL_TURN_INTERRUPTED_NOTICE]
        assert (await message_state(host2.ledger, message["id"]))["outcome"] == "replied"
        assert (await message_state(host2.ledger, notice))["outcome"] == "replied"
    finally:
        await host2.shutdown()


@pytest.mark.asyncio
async def test_a_ledger_of_this_version_without_the_marker_column_is_given_it_on_open(tmp_path: Path) -> None:
    """Version 20 ledgers written before the column existed are completed when opened; no row is changed."""
    paths = HostPaths(tmp_path)
    ledger = Ledger(paths.ledger_db, clock=lambda: _START)
    await ledger.open()
    row_id = await store_message(
        ledger, external_message_id="m_old", text="written before the column", created_at=_START, **_DM_COMMON
    )
    await ledger.close()

    conn = sqlite3.connect(str(paths.ledger_db()))
    try:
        conn.execute("ALTER TABLE channel_messages DROP COLUMN prompt_taken_session")
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 25
        conn.commit()
    finally:
        conn.close()

    reopened = Ledger(paths.ledger_db, clock=lambda: _START)
    await reopened.open()
    try:
        assert await reopened.run(lambda c: c.execute("PRAGMA user_version").fetchone()[0]) == 25
        state = await message_state(reopened, row_id)
        assert state["prompt_taken_session"] == "" and state["status"] == "pending"
    finally:
        await reopened.close()


@pytest.mark.asyncio
async def test_the_marker_is_not_written_for_a_claim_that_was_lost_or_only_partly_held(tmp_path: Path) -> None:
    """The write needs the whole claim still running under its lease: an old token, or a claim of which
    one row ended meanwhile, leaves every row as it was."""
    from nekopower.host.channel_adapter import _Claim

    now = [_START]
    host = await _open_host(tmp_path / "host", now, _Turns())
    try:
        running = {"status": "running", "stage": "executing", "lease_host": host.channel_adapter._host_instance,
                   "next_attempt_at": now[0] + 600, "created_at": now[0]}
        newer = await store_message(host.ledger, external_message_id="m_newer", text="newer claim",
                                    lease_token="tok_newer", **_DM_COMMON, **running)
        # (a) A callback of an older claim of the same row finds the lease taken over.
        stale = _Claim(channel_slug=_DM_SLUG, lease_token="tok_older", items=[{"id": newer}])
        await host.channel_adapter._mark_prompt_taken(stale, "sess_x")
        assert (await message_state(host.ledger, newer))["prompt_taken_session"] == ""

        # (b) Two rows under one lease, one of them closed meanwhile: nothing is written for the other.
        kept = await store_message(host.ledger, external_message_id="m_kept", text="still running",
                                   lease_token="tok_pair", **_DM_COMMON, **running)
        gone = await store_message(host.ledger, external_message_id="m_gone", text="closed meanwhile",
                                   lease_token="", **_DM_COMMON, **{**running, "status": "done"})
        partial = _Claim(channel_slug=_DM_SLUG, lease_token="tok_pair", items=[{"id": kept}, {"id": gone}])
        await host.channel_adapter._mark_prompt_taken(partial, "sess_x")
        assert (await message_state(host.ledger, kept))["prompt_taken_session"] == ""
        assert all("prompt_taken_session" not in it or it["prompt_taken_session"] == "" for it in partial.items)

        # (c) A whole claim is marked.
        whole = _Claim(channel_slug=_DM_SLUG, lease_token="tok_newer", items=[{"id": newer}])
        await host.channel_adapter._mark_prompt_taken(whole, "sess_x")
        assert (await message_state(host.ledger, newer))["prompt_taken_session"] == "sess_x"
    finally:
        await host.shutdown()
