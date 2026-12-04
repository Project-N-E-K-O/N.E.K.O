# -*- coding: utf-8 -*-
"""Unit tests for PR 4/4 Ledger v19, 8h ChannelConsolidator, cross-session dialogue, and Direction Matrix."""

from __future__ import annotations

import json
import sqlite3
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from nekopower.host.channel_adapter import ExternalChannelAdapter
from nekopower.host.channel_consolidation import ChannelConsolidator, channel_subject_key
from nekopower.host.governance import GovernanceEngine
from nekopower.host.ledger import Ledger, _SCHEMA_VERSION
from nekopower.host.memory_bridge import NullMemoryBridge
from nekopower.host.paths import HostPaths
from nekopower.host.permissions import PermissionGate, PermissionStore
from nekopower.host.task_agents.manager import TaskAgentManager
from nekopower.host.task_agents.types import Handover, _ADDRESSED_KINDS, _NOTE_TARGET_KINDS


class FakeClock:
    def __init__(self, start: float = 1_700_000_000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class RecordingMemoryBridge(NullMemoryBridge):
    def __init__(self, *, owner_accounts: set[str] | None = None) -> None:
        self.owner_accounts = set(owner_accounts or set())
        self.trust_fail = False
        self.trust_loaded = True
        self.actor_scope = "global"
        self.exp_calls: list[dict] = []
        self.memo_calls: list[dict] = []
        self.extract_calls: list[dict] = []
        self.side_answer_calls: list[dict] = []
        self.exp_ok = True
        self.memo_ok = True
        self.extract_ok = True
        self.side_answer_reply = "Main says the meeting is at 4pm."

    async def get_trust_profile(self, account_id: str):
        if self.trust_fail:
            return None
        if not self.trust_loaded:
            return {"account_id": account_id, "loaded": False, "is_owner": False}
        return {
            "account_id": account_id,
            "loaded": True,
            "is_owner": account_id in self.owner_accounts,
            "platform_identity_scope": {"actor_scope": self.actor_scope},
        }

    async def write_channel_experience(self, lanlan_name: str, **kwargs):
        self.exp_calls.append({"lanlan_name": lanlan_name, **kwargs})
        return {"ok": self.exp_ok, "result": "created" if self.exp_ok else "error", "id": "exp_test"}

    async def write_owner_dm_memo(self, lanlan_name: str, **kwargs):
        self.memo_calls.append({"lanlan_name": lanlan_name, **kwargs})
        return {"ok": self.memo_ok, "status": "cached" if self.memo_ok else "error"}

    async def extract_owner_dm_facts(self, lanlan_name: str, **kwargs):
        self.extract_calls.append({"lanlan_name": lanlan_name, **kwargs})
        return {"ok": self.extract_ok, "processed": len(kwargs.get("messages") or []) if self.extract_ok else 0}

    async def ask_main_side_answer(self, lanlan_name: str, **kwargs):
        self.side_answer_calls.append({"lanlan_name": lanlan_name, **kwargs})
        return {"ok": True, "answer": self.side_answer_reply, "reason": ""}


async def _seed_msg(
    ledger: Ledger,
    *,
    slug: str,
    platform: str,
    chat_id: str,
    chat_type: str,
    lanlan_name: str,
    direction: str,
    sender_id: str,
    text: str,
    created_at: float,
) -> int:
    def work(conn: sqlite3.Connection) -> int:
        cur = conn.execute(
            "INSERT INTO channel_messages "
            "(channel_slug, plugin_id, platform, external_chat_id, chat_type, lanlan_name, direction, "
            "sender_id, sender_name, external_message_id, text, trust_tier, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                slug,
                "qq_plugin",
                platform,
                chat_id,
                chat_type,
                lanlan_name,
                direction,
                sender_id,
                sender_id,
                f"ext-{uuid.uuid4().hex[:12]}",
                text,
                "T1" if chat_type == "dm" else "T2",
                created_at,
            ),
        )
        return int(cur.lastrowid or 0)

    return await ledger.run(work)


@pytest.mark.asyncio
async def test_ledger_v19_owner_inbox_peek_decay_and_ack(tmp_path: Path):
    clock = FakeClock()
    ledger = Ledger(tmp_path / "ledger.db", clock=clock)
    await ledger.open()
    try:
        version = await ledger.run(lambda conn: conn.execute("PRAGMA user_version").fetchone()[0])
        assert version == _SCHEMA_VERSION == 19

        first = await ledger.enqueue_owner_inbox("小满", "Group 1 mentioned Friday dinner.", source_label="qq:g1")
        assert first is not None and first["duplicate"] is False
        dup = await ledger.enqueue_owner_inbox("小满", "Group 1 mentioned Friday dinner.", source_label="qq:g1")
        assert dup is not None and dup["duplicate"] is True

        # Repeated peeks (e.g. consecutive [PASS] proactive turns) NEVER exhaust undelivered notes!
        for _ in range(6):
            peeked = await ledger.peek_owner_inbox("小满")
            assert len(peeked) == 1
        # Confirmed delivery acks/dequeues immediately.
        acked = await ledger.ack_owner_inbox("小满", [peeked[0]["id"]])
        assert acked == 1
        assert await ledger.peek_owner_inbox("小满") == []

        # Expiry TTL drops unacknowledged items once expires_at has passed.
        second = await ledger.enqueue_owner_inbox("小满", "Expiring note", ttl_seconds=60.0)
        assert second is not None
        assert len(await ledger.peek_owner_inbox("小满")) == 1
        clock.advance(61.0)
        assert await ledger.peek_owner_inbox("小满") == []
    finally:
        await ledger.close()


@pytest.mark.asyncio
async def test_channel_consolidation_timing_quiet_window_and_group_digest(tmp_path: Path):
    clock = FakeClock()
    ledger = Ledger(tmp_path / "ledger.db", clock=clock)
    await ledger.open()
    bridge = RecordingMemoryBridge()
    gov = GovernanceEngine(ledger, bridge, clock=clock)
    llm_calls: list[str] = []

    async def fake_llm(sys_p: str, usr_p: str) -> str:
        llm_calls.append(usr_p)
        return json.dumps(
            {
                "title": "Friday Game Planning",
                "summary": "Group discussed board games.\nsk-secret1234567890abcdef123456",
                "outcome": "Agreed on 7pm.",
                "owner_dm_memo": "should be ignored for group",
                "for_owner": ["Friends asked if you are joining Friday board games."],
            }
        )

    consolidator = ChannelConsolidator(
        ledger,
        bridge,
        governance=gov,
        enabled=lambda: True,
        llm_fn=fake_llm,
        clock=clock,
    )
    try:
        slug = "xiaoman__ext_qq_group__g1"
        t0 = clock.now
        m1 = await _seed_msg(
            ledger,
            slug=slug,
            platform="qq",
            chat_id="g1",
            chat_type="group",
            lanlan_name="小满",
            direction="in",
            sender_id="bob",
            text="Anyone up for board games Friday?",
            created_at=t0,
        )
        # Before 8h: not due -> 0 LLM calls.
        clock.advance(4 * 3600)
        res_early = await consolidator.run_due_channels()
        assert res_early["processed"] == 0 and len(llm_calls) == 0

        # At 8h, add a fresh message 2 min ago -> deferred by 10m quiet window!
        clock.now = t0 + 8 * 3600
        m2 = await _seed_msg(
            ledger,
            slug=slug,
            platform="qq",
            chat_id="g1",
            chat_type="group",
            lanlan_name="小满",
            direction="in",
            sender_id="carol",
            text="Count me in at 7pm!",
            created_at=clock.now - 120,
        )
        res_active = await consolidator.run_due_channels()
        assert res_active["processed"] == 0 and len(llm_calls) == 0

        # After 10m quiet tail -> consolidates!
        clock.advance(600)
        res_due = await consolidator.run_due_channels()
        assert res_due["processed"] == 1 and len(llm_calls) == 1
        assert len(bridge.exp_calls) == 1
        exp = bridge.exp_calls[0]
        assert exp["key"].startswith("channel:group_chat:qq:g1:")
        assert exp["forget_keys"] == ["group_chat:qq:g1"]
        # L0 secret line stripped before persistence.
        assert "sk-secret" not in exp["summary"]
        assert "Group discussed board games." in exp["summary"]
        # Group NEVER touches owner-DM memo or private fact extraction.
        assert bridge.memo_calls == []
        assert bridge.extract_calls == []
        # for_owner item enqueued in owner_inbox_messages.
        inbox = await ledger.peek_owner_inbox("小满")
        assert len(inbox) == 1 and "Friday board games" in inbox[0]["body"]

        # Running again with no new messages -> 0 LLM calls!
        clock.advance(9 * 3600)
        res_empty = await consolidator.run_due_channels()
        assert res_empty["processed"] == 0 and len(llm_calls) == 1
        assert m2 > m1
    finally:
        await ledger.close()


@pytest.mark.asyncio
async def test_channel_consolidation_owner_dm_decision_1c_three_writes_and_fail_closed(tmp_path: Path):
    clock = FakeClock()
    ledger = Ledger(tmp_path / "ledger.db", clock=clock)
    await ledger.open()
    bridge = RecordingMemoryBridge(owner_accounts={"qq:owner1"})
    gov = GovernanceEngine(ledger, bridge, clock=clock)

    async def fake_llm(sys_p: str, usr_p: str) -> str:
        assert "is_owner_dm=true" in usr_p
        return json.dumps(
            {
                "title": "Owner Coffee Chat",
                "summary": "Talked about trying pour-over coffee.",
                "outcome": "",
                "owner_dm_memo": "Owner said they bought a new pour-over kettle.",
                "for_owner": [],
            }
        )

    consolidator = ChannelConsolidator(
        ledger,
        bridge,
        governance=gov,
        enabled=lambda: True,
        llm_fn=fake_llm,
        clock=clock,
    )
    try:
        slug = "xiaoman__ext_qq_dm__owner1"
        t0 = clock.now
        # Seed 2 owner inbound messages + 1 assistant outbound reply.
        await _seed_msg(
            ledger,
            slug=slug,
            platform="qq",
            chat_id="owner1",
            chat_type="dm",
            lanlan_name="小满",
            direction="in",
            sender_id="owner1",
            text="I just bought a new pour-over kettle.",
            created_at=t0,
        )
        await _seed_msg(
            ledger,
            slug=slug,
            platform="qq",
            chat_id="owner1",
            chat_type="dm",
            lanlan_name="小满",
            direction="out",
            sender_id="小满",
            text="Ooh nice, what beans are you brewing?",
            created_at=t0 + 5,
        )
        await _seed_msg(
            ledger,
            slug=slug,
            platform="qq",
            chat_id="owner1",
            chat_type="dm",
            lanlan_name="小满",
            direction="in",
            sender_id="owner1",
            text="Ethiopian Yirgacheffe!",
            created_at=t0 + 10,
        )

        # Fail-closed check: if write_owner_dm_memo fails (503), pending_memo_text is persisted and
        # replayed verbatim on retry even if the LLM regenerates different memo text!
        memo_versions = iter(
            [
                "Owner said they bought a new pour-over kettle.",
                "Regenerated completely different memo text on retry!",
            ]
        )

        async def varying_llm(sys_p: str, usr_p: str) -> str:
            assert "is_owner_dm=true" in usr_p
            return json.dumps(
                {
                    "title": "Owner Coffee Chat",
                    "summary": "Talked about trying pour-over coffee.",
                    "outcome": "",
                    "owner_dm_memo": next(memo_versions, "Fallback memo"),
                    "for_owner": [],
                }
            )

        consolidator._llm_fn = varying_llm
        bridge.memo_ok = False
        r_memo_fail = await consolidator.consolidate_channel(slug, now=t0 + 9 * 3600 - 60)
        assert r_memo_fail["status"] == "memo_write_failed"
        assert len(bridge.memo_calls) == 1
        first_memo_text = bridge.memo_calls[0]["memo_text"]
        assert "pour-over kettle" in first_memo_text

        # Retry with memo_ok=True and extract_ok=False -> MUST replay first_memo_text verbatim!
        bridge.memo_ok = True
        bridge.extract_ok = False
        bridge.memo_calls.clear()
        r_fail = await consolidator.consolidate_channel(slug, now=t0 + 9 * 3600)
        assert r_fail["status"] == "owner_extract_failed"
        assert len(bridge.memo_calls) == 1
        assert bridge.memo_calls[0]["memo_text"] == first_memo_text
        cur_row = await ledger.run(
            lambda conn: conn.execute(
                "SELECT last_message_id FROM channel_consolidation_cursors WHERE channel_slug = ?",
                (slug,),
            ).fetchone()
        )
        assert int(cur_row["last_message_id"]) == 0

        # Recover and consolidate -> all 3 Decision 1C writes succeed and ONLY owner inbound messages extracted!
        # Memo was already checkpointed on the failed attempt, so retry skips re-writing memo (zero 422 conflict!).
        assert len(bridge.memo_calls) == 1
        bridge.extract_ok = True
        bridge.exp_calls.clear()
        bridge.memo_calls.clear()
        bridge.extract_calls.clear()
        r_ok = await consolidator.consolidate_channel(slug, now=t0 + 9 * 3600 + 60)
        assert r_ok["status"] == "consolidated"
        assert r_ok["is_verified_owner_dm"] is True
        assert r_ok["memo_written"] is True
        assert len(bridge.exp_calls) == 1
        assert bridge.exp_calls[0]["key"].startswith("channel:participant:qq:owner1:")
        assert bridge.exp_calls[0]["forget_keys"] == [
            "participant:qq:owner1",
            "participant:qq:owner1|scope=dm:owner1",
        ]
        # Memo checkpoint prevented duplicate write on retry!
        assert len(bridge.memo_calls) == 0
        assert len(bridge.extract_calls) == 1
        assert bridge.extract_calls[0]["messages"] == [
            "I just bought a new pour-over kettle.",
            "Ethiopian Yirgacheffe!",
        ]
    finally:
        await ledger.close()


@pytest.mark.asyncio
async def test_channel_consolidation_window_split_and_nekopower_off_ui_fallback(tmp_path: Path):
    clock = FakeClock()
    ledger = Ledger(tmp_path / "ledger.db", clock=clock)
    await ledger.open()
    bridge = RecordingMemoryBridge()
    gov = GovernanceEngine(ledger, bridge, clock=clock)
    # Apply a negative limit bonus to lower input budget to 500 tokens so we test cursor splitting cleanly.
    await gov.apply_limit_bonus(
        limit_key="channel_consolidation_input_max_tokens",
        delta=-3500.0,
        scope_key="global",
        duration_hours=2.0,
        reason="test split",
        evidence_ref="desktop_ui",
        granted_by="desktop_ui",
    )
    ui_notices: list[tuple[str, str, str]] = []

    async def ui_fallback(name: str, text: str, label: str) -> None:
        ui_notices.append((name, text, label))

    async def fake_llm(sys_p: str, usr_p: str) -> str:
        return json.dumps(
            {
                "title": "Long Chat Part",
                "summary": "Part digest.",
                "outcome": "",
                "owner_dm_memo": "",
                "for_owner": ["Important alert while NekoPower is OFF"],
            }
        )

    consolidator = ChannelConsolidator(
        ledger,
        bridge,
        governance=gov,
        enabled=lambda: False,
        ui_notice_fallback=ui_fallback,
        llm_fn=fake_llm,
        clock=clock,
    )
    try:
        slug = "xiaoman__ext_qq_group__big"
        ids = []
        for i in range(25):
            mid = await _seed_msg(
                ledger,
                slug=slug,
                platform="qq",
                chat_id="big",
                chat_type="group",
                lanlan_name="小满",
                direction="in",
                sender_id="u1",
                text=f"Message #{i}: " + ("discussion detail words " * 25),
                created_at=clock.now + i,
            )
            ids.append(mid)
        res = await consolidator.consolidate_channel(slug, now=clock.now + 9 * 3600)
        assert res["status"] == "consolidated"
        # Cursor stopped partway through the 25 long messages instead of skipping uningested ones!
        assert ids[0] <= res["last_message_id"] < ids[-1]
        # NekoPower OFF delivered via UI notice fallback instead of owner_inbox_messages.
        assert len(ui_notices) == 1
        assert "Important alert" in ui_notices[0][1]
        assert await ledger.peek_owner_inbox("小满") == []
    finally:
        await ledger.close()


@pytest.mark.asyncio
async def test_cross_session_direction_matrix_and_dialogue_note_delivery(tmp_path: Path):
    # Private dialogue sessions MUST stay out of _ADDRESSED_KINDS (list_sessions/read_session)
    # while remaining valid write-only note targets in _NOTE_TARGET_KINDS.
    assert "dialogue" not in _ADDRESSED_KINDS
    assert "dialogue" in _NOTE_TARGET_KINDS

    clock = FakeClock()
    paths = HostPaths(tmp_path)
    ledger = Ledger(paths.ledger_db, clock=clock)
    await ledger.open()
    bridge = RecordingMemoryBridge(owner_accounts={"qq:owner1"})
    gov = GovernanceEngine(ledger, bridge, clock=clock)
    perm_store = PermissionStore(paths.permissions_json)
    perms = PermissionGate(perm_store)

    delivered_notes: list[tuple[str, str]] = []

    async def fake_deliver_dialogue_note(target_sess, framed_body, notes):
        delivered_notes.append((target_sess.id, framed_body))
        return True

    ta = TaskAgentManager(
        ledger=ledger,
        preferences=SimpleNamespace(),
        permissions=perms,
        runner=SimpleNamespace(),
        registry=SimpleNamespace(plugins_enabled=lambda: False, builtins=lambda: []),
        reporter=SimpleNamespace(),
        paths=paths,
        model_config=AsyncMock(return_value={"model": "m", "api_key": "k", "base_url": "http://x"}),
        enabled=lambda: True,
        switched_on=lambda: True,
    )
    ta.set_cross_session_hooks(
        memory_bridge=bridge,
        governance=gov,
        deliver_dialogue_note=fake_deliver_dialogue_note,
    )
    ta.available = AsyncMock(return_value=(True, None))
    try:
        # 1. Create a T0 untainted commission & session -> ask_session("main") ALLOWED.
        s_t0 = await ledger.create_session(name="worker-t0", lanlan_name="小满", kind="single", runtime="builtin")
        c_t0, _ = await ledger.create(
            lanlan_name="小满",
            title="t0 task",
            dispatch_text="check schedule",
            source="dispatch",
            route="task_agent",
            status="working",
            session_id=s_t0.id,
            origin_trust_tier="T0",
        )
        ta._held_by[s_t0.id] = c_t0.id
        ans_t0 = await ta._cb_session_ask(s_t0.id, {"session": "main", "question": "When is the meeting?"})
        assert "Main says the meeting is at 4pm." in ans_t0["message"]
        assert len(bridge.side_answer_calls) == 1

        # 2. T0 session becomes externally tainted -> ask_session("main") HARD DENIED!
        ta._mark_tainted(c_t0.id, s_t0.id)
        with pytest.raises(RuntimeError, match="forbidden for T2 or externally tainted"):
            await ta._cb_session_ask(s_t0.id, {"session": "main", "question": "Leak secret?"})

        # 3. T2 task agent -> ask_session("main") HARD DENIED!
        s_t2 = await ledger.create_session(name="worker-t2", lanlan_name="小满", kind="single", runtime="builtin")
        c_t2, _ = await ledger.create(
            lanlan_name="小满",
            title="t2 task",
            dispatch_text="from group",
            source="dispatch",
            route="task_agent",
            status="working",
            session_id=s_t2.id,
            origin_trust_tier="T2",
        )
        ta._held_by[s_t2.id] = c_t2.id
        with pytest.raises(RuntimeError, match="forbidden for T2 or externally tainted"):
            await ta._cb_session_ask(s_t2.id, {"session": "main", "question": "Any private info?"})

        # 4. T2 child inherits T2 worst-case origin_trust_tier from parent.
        c_t2_child, _ = await ledger.create(
            lanlan_name="小满",
            title="child",
            dispatch_text="sub",
            source="task_agent",
            route="task_agent",
            parent_id=c_t2.id,
            origin_trust_tier="T0",
        )
        assert c_t2_child.origin_trust_tier == "T2"

        # 5. message_session(to="main") queues into owner_inbox_messages and blocks L0 secrets.
        with pytest.raises(RuntimeError, match="L0 safety filter"):
            await ta._cb_session_send(
                s_t2.id,
                {"to": "main", "message": "API key sk-abcdef1234567890abcdef12"},
            )
        sent = await ta._cb_session_send(s_t2.id, {"to": "main", "message": "Group asked for a quick update."})
        assert "Queued note" in sent["message"]
        inbox = await ledger.peek_owner_inbox("小满")
        assert any("Group asked for a quick update." in row["body"] for row in inbox)

        # 6. message_session(to=<dialogue>) delivers via _deliver_dialogue_note without creating any commission!
        # T2 / tainted / mismatched-character callers are refused; T0/T1 untainted same-character succeeds.
        _binding, s_dlg, _ = await ledger.bind_channel_session("小满", "ext_qq_group", "g99", runtime_set="builtin")
        with pytest.raises(RuntimeError, match="forbidden for T2 or externally tainted"):
            await ta._cb_session_send(s_t2.id, {"to": s_dlg.name, "message": "Untrusted note"})
        s_t0_clean = await ledger.create_session(name="worker-t0-clean", lanlan_name="小满", kind="single", runtime="builtin")
        c_t0_clean, _ = await ledger.create(
            lanlan_name="小满",
            title="t0 clean",
            dispatch_text="send note",
            source="dispatch",
            route="task_agent",
            status="working",
            session_id=s_t0_clean.id,
            origin_trust_tier="T0",
        )
        ta._held_by[s_t0_clean.id] = c_t0_clean.id
        await ta._cb_session_send(s_t0_clean.id, {"to": s_dlg.name, "message": "Hello dialogue channel"})
        wakes = await ledger.wakes_due(due_by=clock.now + 10.0, limit=10)
        dlg_wakes = [w for w in wakes if w.session_id == s_dlg.id]
        assert len(dlg_wakes) == 1
        handover = await ta._file_for_notes(s_dlg, dlg_wakes, None)
        assert handover == Handover("handed")
        assert len(delivered_notes) == 1 and delivered_notes[0][0] == s_dlg.id
        assert "Hello dialogue channel" in delivered_notes[0][1]
        # Zero commissions filed for dialogue session, and wake MUST leave pending so it never re-delivers!
        assert await ledger.select(session_id=s_dlg.id) == []
        assert await ledger.wakes_due(due_by=clock.now + 10.0, limit=10) == []

        # Permanent failure from deliver_dialogue_note (e.g. missing binding after rotation) voids wake -> dropped!
        clock.advance(65.0)
        await ta._cb_session_send(s_t0_clean.id, {"to": s_dlg.name, "message": "Note for rotated session"})
        wakes_perm = [w for w in await ledger.wakes_due(due_by=clock.now + 10.0, limit=10) if w.session_id == s_dlg.id]
        assert len(wakes_perm) == 1
        ta._deliver_dialogue_note = AsyncMock(return_value="permanent:channel_binding_missing")
        perm_handover = await ta._file_for_notes(s_dlg, wakes_perm, None)
        assert perm_handover == Handover("dropped")
        assert await ledger.wakes_due(due_by=clock.now + 10.0, limit=10) == []
        ta._deliver_dialogue_note = fake_deliver_dialogue_note

        # 6b. Generic ask_session MUST refuse T2/tainted callers targeting dialogue AND refuse external DM targets!
        with pytest.raises(RuntimeError, match="forbidden for T2 or externally tainted"):
            await ta._cb_session_ask(s_t2.id, {"session": s_dlg.name, "question": "Snooping group?"})
        _dm_b, s_ext_dm, _ = await ledger.bind_channel_session("小满", "ext_qq_dm", "alice", runtime_set="builtin")
        s_t1_dm_check = await ledger.create_session(name="worker-t1-dm", lanlan_name="小满", kind="single", runtime="builtin")
        c_t1_dm, _ = await ledger.create(
            lanlan_name="小满",
            title="t1 dm check",
            dispatch_text="ask dm",
            source="dispatch",
            route="task_agent",
            status="working",
            session_id=s_t1_dm_check.id,
            origin_trust_tier="T1",
        )
        ta._held_by[s_t1_dm_check.id] = c_t1_dm.id
        with pytest.raises(RuntimeError, match="cannot target external DM sessions directly"):
            await ta._cb_session_ask(s_t1_dm_check.id, {"session": s_ext_dm.name, "question": "Bypass consent?"})
        # read_session MUST ALSO refuse private dialogue sessions by BOTH name AND ID!
        with pytest.raises(RuntimeError, match="cannot read private dialogue sessions"):
            await ta._cb_session_read(s_t1_dm_check.id, {"session": s_ext_dm.name, "what": "results"})
        with pytest.raises(RuntimeError, match="cannot read private dialogue sessions"):
            await ta._cb_session_read(s_t1_dm_check.id, {"session": s_ext_dm.id, "what": "results"})

        # 6c. Becoming tainted during the main side-answer await MUST block delivery!
        async def tainting_side_answer(lanlan_name: str, **kwargs):
            ta._mark_tainted(c_t1_dm.id, s_t1_dm_check.id)
            return {"ok": True, "answer": "Should never leak!", "reason": ""}

        orig_side_answer = bridge.ask_main_side_answer
        bridge.ask_main_side_answer = tainting_side_answer  # type: ignore[method-assign]
        try:
            with pytest.raises(RuntimeError, match="forbidden for T2 or externally tainted"):
                await ta._cb_session_ask(s_t1_dm_check.id, {"session": "main", "question": "Mid-flight taint?"})
        finally:
            bridge.ask_main_side_answer = orig_side_answer  # type: ignore[method-assign]

        # 7. ask_session(session=<dialogue>) lifts _STILL_WORKING on closed dialogue session and uses dialogue_ask_max_requests=3!
        s_t1 = await ledger.create_session(name="worker-t1", lanlan_name="小满", kind="single", runtime="builtin")
        c_t1, _ = await ledger.create(
            lanlan_name="小满",
            title="t1 task",
            dispatch_text="ask closed dialogue",
            source="dispatch",
            route="task_agent",
            status="working",
            session_id=s_t1.id,
            origin_trust_tier="T1",
        )
        ta._held_by[s_t1.id] = c_t1.id
        fork_copy = await ledger.create_session(
            name="fork-copy", lanlan_name="小满", kind="fork", runtime="builtin", forked_from=s_dlg.id
        )
        ta.fork_session = AsyncMock(return_value=fork_copy)
        submitted_children = []

        async def fake_submit(child, **kwargs):
            submitted_children.append(child)
            return True

        ta.submit = fake_submit
        # Closed dialogue session has 0 commissions under way, yet ask_session succeeds!
        ask_res = await ta._cb_session_ask(s_t1.id, {"session": s_dlg.name, "question": "What was decided in g99?"})
        assert ask_res["message"]
        assert len(submitted_children) == 1
        assert ta._ask_dialogue_fork_max_requests[submitted_children[0].id] == 3
    finally:
        await ledger.close()


@pytest.mark.asyncio
async def test_channel_adapter_cross_session_tools_direction_matrix(tmp_path: Path):
    clock = FakeClock()
    paths = HostPaths(tmp_path)
    ledger = Ledger(paths.ledger_db, clock=clock)
    await ledger.open()
    bridge = RecordingMemoryBridge(owner_accounts={"qq:owner1"})
    gov = GovernanceEngine(ledger, bridge, clock=clock)

    fork_calls: list[dict] = []

    class FakeChannels:
        async def ask_dialogue_via_fork(self, target_session_id: str, question: str, **kwargs):
            fork_calls.append({"target_session_id": target_session_id, "question": question, **kwargs})
            return {"ok": True, "answer": "Alice prefers oat milk.", "reason": ""}

    adapter = ExternalChannelAdapter(
        ledger=ledger,
        paths=paths,
        channels=FakeChannels(),
        memory_bridge=bridge,
        governance=gov,
        clock=clock,
    )
    try:
        from nekopower.host.memory_bridge import MemoryAccessPolicy, SCOPE_SCOPED

        # 1. T1 Owner DM exposes ask_main_session + note_for_owner; NOT ask_participant_dm.
        owner_tools = adapter._build_external_tools(
            channel_slug="xiaoman__ext_qq_dm__owner1",
            lanlan_name="小满",
            platform="qq",
            chat_type="dm",
            external_chat_id="owner1",
            peer_sender_id="owner1",
            batch_speakers=("owner1",),
            trust_tier="T1",
            policy=MemoryAccessPolicy(scope=SCOPE_SCOPED),
        )
        assert "ask_main_session" in owner_tools
        assert "note_for_owner" in owner_tools
        assert "ask_participant_dm" not in owner_tools
        ans = await owner_tools["ask_main_session"][1]({"question": "What did we discuss on desktop?"})
        assert "Main says the meeting is at 4pm." in ans

        # 2. T2 Group NEVER exposes ask_main_session; DOES expose ask_participant_dm with strict consent check.
        group_slug = "xiaoman__ext_qq_group__g1"
        group_tools = adapter._build_external_tools(
            channel_slug=group_slug,
            lanlan_name="小满",
            platform="qq",
            chat_type="group",
            external_chat_id="g1",
            peer_sender_id="",
            batch_speakers=("alice",),
            trust_tier="T2",
            policy=MemoryAccessPolicy(scope=SCOPE_SCOPED),
        )
        assert "ask_main_session" not in group_tools
        assert "ask_participant_dm" in group_tools

        # Bind and authorize Alice's DM session.
        _b, alice_dm_sess, _ = await ledger.bind_channel_session("小满", "ext_qq_dm", "alice", runtime_set="builtin")
        await adapter.set_channel_policy(
            platform="qq",
            external_chat_id="alice",
            chat_type="dm",
            authorized=True,
            lanlan_name="小满",
        )

        # Seed a negated message, a wrong-sender message, and a valid consent message from Alice.
        m_neg = await _seed_msg(
            ledger,
            slug=group_slug,
            platform="qq",
            chat_id="g1",
            chat_type="group",
            lanlan_name="小满",
            direction="in",
            sender_id="alice",
            text="不要查我私聊",
            created_at=clock.now - 10,
        )
        m_other = await _seed_msg(
            ledger,
            slug=group_slug,
            platform="qq",
            chat_id="g1",
            chat_type="group",
            lanlan_name="小满",
            direction="in",
            sender_id="bob",
            text="可以查一下alice的私聊",
            created_at=clock.now - 5,
        )
        m_casual = await _seed_msg(
            ledger,
            slug=group_slug,
            platform="qq",
            chat_id="g1",
            chat_type="group",
            lanlan_name="小满",
            direction="in",
            sender_id="alice",
            text="hello everyone!",
            created_at=clock.now - 3,
        )
        m_ok = await _seed_msg(
            ledger,
            slug=group_slug,
            platform="qq",
            chat_id="g1",
            chat_type="group",
            lanlan_name="小满",
            direction="in",
            sender_id="alice",
            text="你可以去看看我们私聊里说的咖啡偏好",
            created_at=clock.now - 2,
        )

        ask_dm = group_tools["ask_participant_dm"][1]
        r_neg = await ask_dm({"participant_id": "alice", "question": "coffee?", "consent_msg_ref": f"M{m_neg}"})
        assert "consent_negated_or_empty" in r_neg and len(fork_calls) == 0

        r_other = await ask_dm({"participant_id": "alice", "question": "coffee?", "consent_msg_ref": f"M{m_other}"})
        assert "consent_sender_mismatch" in r_other and len(fork_calls) == 0

        r_casual = await ask_dm({"participant_id": "alice", "question": "coffee?", "consent_msg_ref": f"M{m_casual}"})
        assert "consent_missing_affirmative" in r_casual and len(fork_calls) == 0

        # Explicit CJK/Latin refusals containing affirmative substrings (e.g. "不允许", "我没有同意") MUST be refused!
        from nekopower.host.governance import contains_dm_consent

        assert contains_dm_consent("我不允许查看私聊") is False
        assert contains_dm_consent("没允许你看私聊") is False
        assert contains_dm_consent("我没有同意你查看我的私聊") is False
        assert contains_dm_consent("我没同意你查看私聊") is False
        assert contains_dm_consent("我并没有允许你看我的私聊") is False
        assert contains_dm_consent("我不同意你查看私聊") is False
        assert contains_dm_consent("don't check my DM") is False
        assert contains_dm_consent("我同意你查看我的私聊") is True
        assert contains_dm_consent("没问题，可以查看私聊") is True
        assert contains_dm_consent("没问题，去看看私聊吧") is True

        r_ok = await ask_dm({"participant_id": "alice", "question": "coffee?", "consent_msg_ref": f"M{m_ok}"})
        assert "Alice prefers oat milk." in r_ok
        assert len(fork_calls) == 1
        assert fork_calls[0]["target_session_id"] == alice_dm_sess.id
        assert fork_calls[0]["max_requests"] == 3

        # U01: When a participant's DM uses external_chat_id != participant_id (e.g. Discord room ID),
        # _ask_participant_dm resolves the real external_chat_id from inbound DM history!
        _b_room, bob_room_sess, _ = await ledger.bind_channel_session("小满", "ext_qq_dm", "dm_room_99", runtime_set="builtin")
        await adapter.set_channel_policy(
            platform="qq",
            external_chat_id="dm_room_99",
            chat_type="dm",
            authorized=True,
            lanlan_name="小满",
        )
        await _seed_msg(
            ledger,
            slug="xiaoman__ext_qq_dm__dm_room_99",
            platform="qq",
            chat_id="dm_room_99",
            chat_type="dm",
            lanlan_name="小满",
            direction="in",
            sender_id="bob",
            text="I prefer green tea",
            created_at=clock.now - 100,
        )
        m_bob_ok = await _seed_msg(
            ledger,
            slug=group_slug,
            platform="qq",
            chat_id="g1",
            chat_type="group",
            lanlan_name="小满",
            direction="in",
            sender_id="bob",
            text="Sure, you can check our DM about my tea order",
            created_at=clock.now - 1,
        )
        r_bob = await ask_dm({"participant_id": "bob", "question": "tea?", "consent_msg_ref": f"M{m_bob_ok}"})
        assert "Alice prefers oat milk." in r_bob
        assert len(fork_calls) == 2
        assert fork_calls[1]["target_session_id"] == bob_room_sess.id

        # Admin-disabled DM channel MUST be refused even with valid group consent!
        await adapter.set_channel_policy(
            platform="qq",
            external_chat_id="dm_room_99",
            chat_type="dm",
            authorized=False,
            lanlan_name="小满",
        )
        r_disabled = await ask_dm({"participant_id": "bob", "question": "tea?", "consent_msg_ref": f"M{m_bob_ok}"})
        assert "dm_channel_unauthorized" in r_disabled
        assert len(fork_calls) == 2
        await adapter.set_channel_policy(
            platform="qq",
            external_chat_id="dm_room_99",
            chat_type="dm",
            authorized=True,
            lanlan_name="小满",
        )

        # U02: Non-global actor_scope platforms MUST refuse cross-session sender_id DM linking!
        bridge.actor_scope = "conversation"
        try:
            r_local = await ask_dm({"participant_id": "bob", "question": "tea?", "consent_msg_ref": f"M{m_bob_ok}"})
            assert "non_global_actor_scope" in r_local
            assert len(fork_calls) == 2
        finally:
            bridge.actor_scope = "global"
    finally:
        await ledger.close()


def test_channel_subject_key_escaping():
    assert channel_subject_key("qq", "1001", "group") == "group_chat:qq:1001"
    assert channel_subject_key("qq", "u:1", "dm") == "participant:qq:u%3A1"


@pytest.mark.asyncio
async def test_channel_consolidation_review_regression_guards(tmp_path: Path):
    clock = FakeClock()
    ledger = Ledger(tmp_path / "ledger.db", clock=clock)
    await ledger.open()
    bridge = RecordingMemoryBridge(owner_accounts={"discord:peer7"})
    gov = GovernanceEngine(ledger, bridge, clock=clock)

    captured_prompts: list[str] = []

    async def empty_title_llm(sys_p: str, usr_p: str) -> str:
        captured_prompts.append(usr_p)
        return json.dumps(
            {
                "title": "",
                "summary": "Window digest summary.",
                "outcome": "",
                "owner_dm_memo": "Owner memo text.",
                "for_owner": ["Check update"],
            }
        )

    try:
        # 1. T06 + U08: >64 channels spanning multiple keyset pages — consolidating an overdue channel
        # on page 1 MUST NOT shift/skip a second overdue channel past position 64!
        t0 = clock.now
        old_slug_1 = "xiaoman__ext_qq_group__overdue_a"
        old_slug_2 = "xiaoman__ext_qq_group__overdue_z"
        await _seed_msg(
            ledger,
            slug=old_slug_1,
            platform="qq",
            chat_id="overdue_a",
            chat_type="group",
            lanlan_name="小满",
            direction="in",
            sender_id="u1",
            text="Old discussion 1",
            created_at=t0 - 10 * 3600,
        )
        for idx in range(66):
            await _seed_msg(
                ledger,
                slug=f"xiaoman__ext_qq_group__fresh{idx:03d}",
                platform="qq",
                chat_id=f"fresh{idx:03d}",
                chat_type="group",
                lanlan_name="小满",
                direction="in",
                sender_id="u2",
                text="Brand new message",
                created_at=t0 - 60,
            )
        # Second overdue channel has a slightly newer anchor than fresh000..065? No, give it an
        # anchor right AFTER 64 fresh channels via a custom short interval (30s) so it sits past
        # page 1 (position 66+) yet IS due at t0!
        await gov.apply_limit_bonus(
            limit_key="channel_consolidation_interval_seconds",
            delta=-25_200.0,
            scope_key=old_slug_2,
            duration_hours=2.0,
            reason="short test interval",
            evidence_ref="desktop_ui",
            granted_by="desktop_ui",
        )
        await _seed_msg(
            ledger,
            slug=old_slug_2,
            platform="qq",
            chat_id="overdue_z",
            chat_type="group",
            lanlan_name="小满",
            direction="in",
            sender_id="u1",
            text="Old discussion 2 on page 2",
            created_at=t0 - 3_700,
        )
        # Re-anchor fresh000..065 to t0 - 4000 so they sit BEFORE old_slug_2 (t0 - 3700) in due_anchor
        # order (not yet due under 8h default) while old_slug_2 sits on page 2 (index 67) and IS due under 1h!
        await ledger.run(
            lambda conn: conn.execute(
                "UPDATE channel_messages SET created_at = ? WHERE channel_slug LIKE 'xiaoman__ext_qq_group__fresh%'",
                (t0 - 4_000,),
            )
        )
        consolidator = ChannelConsolidator(
            ledger, bridge, governance=gov, enabled=lambda: True, llm_fn=empty_title_llm, clock=clock
        )
        run_res = await consolidator.run_due_channels()
        processed_slugs = {d["channel_slug"] for d in run_res["details"] if d.get("status") == "consolidated"}
        assert run_res["processed"] == 2
        assert processed_slugs == {old_slug_1, old_slug_2}

        # 2. T07 + T09 + T10 + T19: DM with external_chat_id != peer_sender_id, trust unavailable preserves cursor,
        # email channel_label sanitized to fallback, and 2 windows on same UTC day get distinct exp_keys!
        dm_slug = "xiaoman__ext_discord_dm__room42"
        await ledger.run(
            lambda conn: conn.execute(
                "INSERT OR REPLACE INTO channel_policies "
                "(platform, external_chat_id, chat_type, lanlan_name, display_name, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                ("discord", "room42", "dm", "小满", "alice@example.com", t0),
            )
        )
        # Seed a 'system' governance row too -> must be excluded from consolidation!
        await _seed_msg(
            ledger,
            slug=dm_slug,
            platform="discord",
            chat_id="room42",
            chat_type="dm",
            lanlan_name="小满",
            direction="system",
            sender_id="governance",
            text="Approval Q1 resolved: allow",
            created_at=t0 - 10 * 3600,
        )
        m_dm1 = await _seed_msg(
            ledger,
            slug=dm_slug,
            platform="discord",
            chat_id="room42",
            chat_type="dm",
            lanlan_name="小满",
            direction="in",
            sender_id="peer7",
            text="First DM message",
            created_at=t0 - 9 * 3600,
        )
        bridge.trust_fail = True
        r_unavail = await consolidator.consolidate_channel(dm_slug, now=t0)
        assert r_unavail["status"] == "trust_unavailable"
        # U01 (Codex P2): HTTP 200 with loaded=False and is_owner=False MUST ALSO preserve cursor!
        bridge.trust_fail = False
        bridge.trust_loaded = False
        r_unloaded = await consolidator.consolidate_channel(dm_slug, now=t0 + 1)
        assert r_unloaded["status"] == "trust_unavailable"
        bridge.trust_loaded = True
        cur_after_fail = await ledger.run(
            lambda conn: conn.execute(
                "SELECT last_message_id, consecutive_failures FROM channel_consolidation_cursors WHERE channel_slug = ?",
                (dm_slug,),
            ).fetchone()
        )
        assert int(cur_after_fail["last_message_id"]) == 0
        assert int(cur_after_fail["consecutive_failures"]) == 2
        # Exponential backoff (10m after 2 failures) prevents immediate retry via run_due_channels!
        clock.now = t0 + 300
        r_backoff = await consolidator.run_due_channels()
        assert all(d.get("channel_slug") != dm_slug for d in r_backoff["details"])
        clock.now = t0 + 700

        bridge.exp_calls.clear()
        bridge.extract_calls.clear()
        captured_prompts.clear()
        r_dm1 = await consolidator.consolidate_channel(dm_slug, now=t0 + 360)
        assert r_dm1["status"] == "consolidated" and r_dm1["is_verified_owner_dm"] is True
        # U07: Verify 'system' governance row was excluded from LLM prompt while real DM text was included!
        assert len(captured_prompts) == 1
        assert "First DM message" in captured_prompts[0]
        assert "Approval Q1 resolved: allow" not in captured_prompts[0]
        exp1 = bridge.exp_calls[0]
        assert exp1["title"] == "Channel summary"
        assert "alice@example.com" not in exp1["title"]
        assert exp1["key"].endswith(f":m{m_dm1}")
        assert exp1["forget_keys"] == ["participant:discord:peer7", "participant:discord:peer7|scope=dm:room42"]
        assert bridge.extract_calls[0]["sender_id"] == "peer7"

        # Second window on same UTC day produces a distinct window-scoped exp_key (never overwrites window 1).
        m_dm2 = await _seed_msg(
            ledger,
            slug=dm_slug,
            platform="discord",
            chat_id="room42",
            chat_type="dm",
            lanlan_name="小满",
            direction="in",
            sender_id="peer7",
            text="Second DM message same day",
            created_at=t0 + 60,
        )
        r_dm2 = await consolidator.consolidate_channel(dm_slug, now=t0 + 900)
        assert r_dm2["status"] == "consolidated"
        assert bridge.exp_calls[1]["key"].endswith(f":m{m_dm2}")
        assert bridge.exp_calls[1]["key"] != bridge.exp_calls[0]["key"]

        # 3. T12: When NekoPower is OFF and ui_notice_fallback is missing, non-empty for_owner preserves cursor!
        off_slug = "xiaoman__ext_qq_group__off_no_cb"
        await _seed_msg(
            ledger,
            slug=off_slug,
            platform="qq",
            chat_id="off_no_cb",
            chat_type="group",
            lanlan_name="小满",
            direction="in",
            sender_id="u3",
            text="Needs owner notice",
            created_at=t0,
        )
        consolidator_off_no_cb = ChannelConsolidator(
            ledger, bridge, governance=gov, enabled=lambda: False, ui_notice_fallback=None, llm_fn=empty_title_llm, clock=clock
        )
        r_no_cb = await consolidator_off_no_cb.consolidate_channel(off_slug, now=t0 + 9 * 3600)
        assert r_no_cb["status"] == "ui_notice_unavailable"
        cur_no_cb = await ledger.run(
            lambda conn: conn.execute(
                "SELECT last_message_id FROM channel_consolidation_cursors WHERE channel_slug = ?",
                (off_slug,),
            ).fetchone()
        )
        assert int(cur_no_cb["last_message_id"]) == 0
    finally:
        await ledger.close()


@pytest.mark.asyncio
async def test_deliver_session_note_preserves_policy_and_ask_main_governed(tmp_path: Path):
    from nekopower.host.channel import ChannelService
    from nekopower.host.memory_bridge import MemoryAccessPolicy, MemorySubjectSpec, SCOPE_SCOPED

    clock = FakeClock()
    paths = HostPaths(tmp_path)
    ledger = Ledger(paths.ledger_db, clock=clock)
    await ledger.open()
    bridge = RecordingMemoryBridge(owner_accounts={"qq:owner1"})
    gov = GovernanceEngine(ledger, bridge, clock=clock)
    try:
        # 1. T11: deliver_session_note forwards boundary_subjects & expand_cross_group verbatim.
        s1 = MemorySubjectSpec(subject_kind="group_chat", subject_id="qq:g1")
        s2 = MemorySubjectSpec(subject_kind="participant", subject_id="qq:u2")
        pol = MemoryAccessPolicy(
            scope=SCOPE_SCOPED,
            subjects=(s1,),
            boundary_subjects=(s1, s2),
            expand_cross_group=True,
        ).normalized()
        _binding, sess, _ = await ledger.bind_channel_session(
            "小满", "ext_qq_group", "g1", runtime_set="builtin"
        )
        await ledger.run(
            lambda conn: conn.execute(
                "UPDATE channel_bindings SET memory_policy_json = ? WHERE session_id = ?",
                (json.dumps(pol.to_dict()), sess.id),
            )
        )
        captured_kwargs: dict = {}

        svc = ChannelService.__new__(ChannelService)
        svc._ledger = ledger
        svc._closing = False
        svc._closed = False

        async def _fake_run_dialogue_turn(**kwargs):
            captured_kwargs.update(kwargs)
            return SimpleNamespace(ok=True, reason="")

        svc.run_dialogue_turn = _fake_run_dialogue_turn  # type: ignore[method-assign]
        assert await svc.deliver_session_note(sess, "Note body") == "delivered"
        assert captured_kwargs["expand_cross_group"] is True
        assert list(captured_kwargs["boundary_subjects"]) == list(pol.boundary_subjects)

        # Missing binding returns permanent error so caller voids instead of tight-looping!
        unbound_sess = await ledger.create_session(name="orphan-dlg", lanlan_name="小满", kind="dialogue", runtime="builtin")
        assert (await svc.deliver_session_note(unbound_sess, "Orphan note")).startswith("permanent:")

        # 2. T04: ask_main_session goes through _wrap_governed_tool and honors governance deny policies.
        await gov.upsert_policy(
            scope_kind="all",
            action_pattern="ask_main_session",
            mode="deny",
            evidence_ref="desktop_ui",
            created_by="desktop_ui",
        )
        adapter = ExternalChannelAdapter(
            ledger=ledger,
            paths=paths,
            channels=SimpleNamespace(),
            memory_bridge=bridge,
            governance=gov,
            clock=clock,
        )
        owner_tools = adapter._build_external_tools(
            channel_slug="xiaoman__ext_qq_dm__owner1",
            lanlan_name="小满",
            platform="qq",
            chat_type="dm",
            external_chat_id="owner1",
            peer_sender_id="owner1",
            batch_speakers=("owner1",),
            trust_tier="T1",
            policy=MemoryAccessPolicy(scope=SCOPE_SCOPED),
        )
        denied_raw = await owner_tools["ask_main_session"][1]({"question": "Blocked?"})
        denied = json.loads(denied_raw)
        assert denied["ok"] is False and denied["decision"] == "deny"
        assert bridge.side_answer_calls == []

        # 3. T21: wake_after_approval for a dialogue session MUST take the channel_slug system wake
        # path (for a visible reply to the user) rather than silent _ADDRESSED_KINDS message_add!
        _dm_b, dm_sess, _ = await ledger.bind_channel_session("小满", "ext_qq_dm", "owner1", runtime_set="builtin")
        dm_slug = "xiaoman__ext_qq_dm__owner1"
        await _seed_msg(
            ledger,
            slug=dm_slug,
            platform="qq",
            chat_id="owner1",
            chat_type="dm",
            lanlan_name="小满",
            direction="in",
            sender_id="owner1",
            text="Run tool please",
            created_at=clock.now - 10,
        )
        await adapter.wake_after_approval(
            {
                "id": "Q12",
                "action_kind": "propose_worker_task",
                "status": "approved",
                "requester_session_id": dm_sess.id,
                "requester_channel_slug": dm_slug,
            }
        )
        sys_rows = await ledger.run(
            lambda conn: conn.execute(
                "SELECT direction, text, dispatch_pending FROM channel_messages WHERE channel_slug = ? AND direction = 'system'",
                (dm_slug,),
            ).fetchall()
        )
        assert any("Q12" in str(r["text"]) and int(r["dispatch_pending"]) == 1 for r in sys_rows)
        silent_msgs = await ledger.run(
            lambda conn: conn.execute(
                "SELECT id FROM messages WHERE to_session = ?",
                (dm_sess.id,),
            ).fetchall()
        )
        assert silent_msgs == []
    finally:
        await ledger.close()
