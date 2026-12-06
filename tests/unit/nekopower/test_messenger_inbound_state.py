# -*- coding: utf-8 -*-
"""Inbound message state on the ``channel_messages`` row: restarts after each stage, migration, budget wait, retention.

A restart here is real: the first host and adapter are shut down mid-stage (nothing is
flushed), and a second host plus adapter open the same ledger directory.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from config.prompts.prompts_messenger import CHANNEL_TURN_INTERRUPTED_NOTICE
from nekopower.host.channel import DialogueTurnResult
from nekopower.host.channel_adapter import _channel_storage_key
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
    real session with a session directory; ``"full"`` also writes the turn's prompt into its
    ``transcript.jsonl`` the way the runtime does before its first model request.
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
    assert (await state_by_external(host1.ledger, "m_t5_unrecorded"))["stage"] == "executing"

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
    await ledger.close()

    # Make it look like a v19 ledger: state columns at their defaults, legacy columns and payloads filled.
    conn = sqlite3.connect(str(paths.ledger_db()))
    try:
        conn.execute(
            "UPDATE channel_messages SET status = 'done', next_attempt_at = 0, attempts = 0, "
            "dispatch_pending = CASE WHEN id = ? THEN 0 ELSE 1 END",
            (finished,),
        )
        conn.execute(
            "INSERT INTO approval_requests (id, kind, lanlan_name, requester_channel_slug, requester_session_id, "
            "action_kind, target_scope, ultra_high_risk_category, payload_json, reason, evidence_ref, "
            "evidence_excerpt, status, created_at, expires_at) "
            "VALUES (?, 'action', 'Xiao8', 'slug_legacy', '', ?, 'slug_legacy', '', ?, '', '', '', 'pending', ?, ?)",
            ("Qlive0001", "dialogue_turn", json.dumps({"tool": "dialogue_turn", "waiting_msg_ids": [parked]}),
             _START - 30, _START + 3600),
        )
        conn.execute(
            "INSERT INTO approval_requests (id, kind, lanlan_name, requester_channel_slug, requester_session_id, "
            "action_kind, target_scope, ultra_high_risk_category, payload_json, reason, evidence_ref, "
            "evidence_excerpt, status, created_at, expires_at) "
            "VALUES (?, 'action', 'Xiao8', 'slug_legacy', '', ?, 'slug_legacy', '', ?, '', '', '', 'pending', ?, ?)",
            ("Qgone0001", "group_prefilter", json.dumps({"tool": "group_prefilter", "waiting_msg_ids": [expired_card]}),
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
        assert version == 20
        s_plain = await message_state(reopened, plain)
        assert s_plain["status"] == "pending" and s_plain["next_attempt_at"] == _START
        s_parked = await message_state(reopened, parked)
        assert s_parked["status"] == "awaiting_approval" and s_parked["approval_id"] == "Qlive0001"
        s_granted = await message_state(reopened, granted)
        assert s_granted["status"] == "pending" and s_granted["turn_approved_by"] == "Qgrant001"
        assert (await message_state(reopened, finished))["status"] == "done"
        # A card that already expired parks nothing: the message is re-evaluated like a new one.
        s_old = await message_state(reopened, expired_card)
        assert s_old["status"] == "pending" and s_old["approval_id"] == ""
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
