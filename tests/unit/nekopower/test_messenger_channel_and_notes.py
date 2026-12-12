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
"""End-to-end and unit tests for PR 2: external channel closed loop, scoped notes, and console API."""

from __future__ import annotations

import asyncio
import contextlib
import json
import sqlite3
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.agent_server.api_console import TOKEN_HEADER, build_console_router
from config.prompts.prompts_messenger import detect_sensitive_note_line
from memory import fact_dedup, trust_store
from memory.facts import FactStore
from memory.introspection import arender_scoped_injected_memory
from memory.persona import PersonaManager
from memory.scopes import MemorySubject
from memory.subject_identity import expand_cross_group_subjects, fold_participants
from nekopower.host.channel import DialogueTurnResult
from nekopower.host.channel_adapter import ExternalChannelAdapter, check_outbound_guard
from nekopower.host.conversation import RecentConversation
from nekopower.host.memory_bridge import (
    CONTEXT_TIER_PRIVATE,
    MemoryAccessPolicy,
    MemorySubjectSpec,
    SCOPE_SCOPED,
    is_reserved_team_subject,
    merge_policy_high_water,
    policy_tightened,
)
from plugin.core.rpc import RpcContext
from plugin.sdk.shared.permissions import PLUGIN_PERMISSION_DENIED
from plugin.server.domain.errors import ServerDomainError
from plugin.server.messaging.handlers import messenger as zmq_messenger
from tests.unit.nekopower.host_fakes import FakeDecisionLLM, make_host
from tests.unit.nekopower.messenger_dispatch_helpers import (
    dispatch_now,
    message_state,
    state_by_external,
    store_message,
)
from utils import preferences

pytestmark = pytest.mark.unit


class _Clock:
    def __init__(self, now: float = 1_800_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


class _InMemoryScopedBridge:
    """In-process MemoryBridge backed by real ``trust_store`` + scoped note list."""

    def __init__(self) -> None:
        self.facts: list[dict[str, Any]] = []
        self.scoped_calls: list[dict[str, Any]] = []
        self.next_fact_id = 1
        self.persona_store: dict[str, dict[str, Any]] = {}

    async def get_persona(self, lanlan_name: str, *, policy: Any) -> dict[str, Any] | None:
        del lanlan_name, policy
        return None

    async def query_memory(
        self, lanlan_name: str, query: str, *, time_spec: str = "", budget_ms: int = 800,
        language: str | None = None, policy: Any,
    ) -> dict[str, Any]:
        del lanlan_name, time_spec, budget_ms, language, policy
        return {"results": [], "query": query, "candidates_total": 0, "elapsed_ms": 0.0}

    async def get_turn_context(
        self, lanlan_name: str, text: str, *, budget_ms: int = 800,
        language: str | None = None, session_started_at: float | None = None, policy: Any,
    ) -> dict[str, Any]:
        del lanlan_name, text, budget_ms, language, session_started_at, policy
        return {"result": "unavailable", "context": "", "memory_ids": [], "tokens": 0}

    async def get_followup_topics(self, lanlan_name: str, *, policy: Any) -> dict[str, Any]:
        del lanlan_name, policy
        return {"topics": [], "commitment": None}

    async def get_scoped_context(
        self,
        lanlan_name: str,
        *,
        language: str | None = None,
        policy: Any,
        expand_cross_group_participants: bool = False,
        cross_group_excluded_accounts: Any = (),
    ) -> str:
        norm = policy.normalized()
        self.scoped_calls.append({
            "lanlan_name": lanlan_name,
            "subjects": norm.subjects,
            "expand": expand_cross_group_participants,
            "excluded": tuple(cross_group_excluded_accounts or ()),
        })
        if norm.scope != SCOPE_SCOPED or not norm.subjects:
            return ""
        domain_subjects = [
            MemorySubject.create(s.subject_kind, s.subject_id, scope=s.scope)
            for s in norm.subjects
        ]
        snap = trust_store.trust_snapshot()
        known = {
            MemorySubject.create(f["subject_kind"], f["subject_id"], scope=f.get("scope"))
            for f in self.facts
            if not f.get("absorbed")
        }
        groups = fold_participants(
            domain_subjects,
            snap,
            expand_cross_group_participants=expand_cross_group_participants,
            known_subjects=known,
            cross_group_excluded_accounts=cross_group_excluded_accounts,
        )
        resolved = [m for grp in groups for m in grp.members]

        class _RealPersonaMgr(PersonaManager):
            def __init__(self, data: dict[str, Any]) -> None:
                super().__init__()
                self._data = data

            def ensure_persona(self, _name: str) -> dict[str, Any]:
                return dict(self._data)

            async def aensure_persona(self, _name: str) -> dict[str, Any]:
                return dict(self._data)

        class _FakeReflectionEng:
            async def aupdate_suppressions(self, _name: str) -> None:
                return None

            async def aget_pending_reflections(self, _name: str, **_kwargs: Any) -> list[dict[str, Any]]:
                return []

            async def aget_confirmed_reflections(self, _name: str, **_kwargs: Any) -> list[dict[str, Any]]:
                return []

        return await arender_scoped_injected_memory(
            _RealPersonaMgr(self.persona_store),
            _FakeReflectionEng(),
            lanlan_name,
            resolved,
            participant_groups=groups,
            preloaded_scoped_notes=[dict(f) for f in self.facts if not f.get("absorbed")],
        )

    async def write_scoped_fact(
        self,
        lanlan_name: str,
        *,
        subject: Any,
        text: str,
        importance: int = 5,
        source: str = "messenger_note",
        display_name: str | None = None,
        language: str | None = None,
        policy: Any,
        trust_tier: str = "T2",
    ) -> dict[str, Any]:
        del lanlan_name, language
        if policy.normalized().scope != SCOPE_SCOPED:
            return {"status": "refused", "created": 0, "fact_ids": []}
        if is_reserved_team_subject(subject) and trust_tier not in ("T0", "T1"):
            return {"status": "forbidden_reserved_subject", "created": 0, "fact_ids": []}
        fid = f"f{self.next_fact_id}"
        self.next_fact_id += 1
        entry = {
            "id": fid,
            "text": text,
            "importance": importance,
            "source": source,
            "subject_kind": subject.subject_kind,
            "subject_id": subject.subject_id,
            "scope": subject.scope or MemorySubject.create(subject.subject_kind, subject.subject_id).scope,
            "absorbed": False,
        }
        if display_name:
            entry["display_name"] = display_name
        self.facts.append(entry)
        return {"status": "stored", "created": 1, "fact_ids": [fid]}

    async def get_trust_profile(self, account_id: str) -> dict[str, Any] | None:
        return trust_store.trust_snapshot().profile(account_id)

    async def get_owner_identity(self) -> dict[str, Any]:
        return trust_store.trust_snapshot().owner_summary()

    async def bind_owner_account(self, account_id: str, *, bound_by: str = "user_ui") -> dict[str, Any]:
        try:
            return await trust_store.abind_owner_account(account_id, bound_by=bound_by)
        except trust_store.TrustIdentityError as exc:
            return {"persisted": False, "status_code": exc.status_code, "detail": str(exc)}

    async def bind_qq_qr_owner_account(self, account_id: str) -> dict[str, Any]:
        return await trust_store.abind_verified_qq_owner(account_id)

    async def unbind_owner_account(self, account_id: str) -> dict[str, Any]:
        return await trust_store.aunbind_owner_account(account_id)


class _FakeChannelService:
    """Captures dialogue turns and invokes real registered custom tools without LLM calls."""

    def __init__(self, ledger: Any, reply_fn: Any = None) -> None:
        self._ledger = ledger
        self.calls: list[dict[str, Any]] = []
        self._reply_fn = reply_fn

    async def run_dialogue_turn(self, **kwargs: Any) -> DialogueTurnResult:
        # Mirror ChannelService policy rotation logic against channel_bindings.
        lanlan_name = kwargs["lanlan_name"]
        channel_kind = kwargs["channel_kind"]
        session_key = kwargs["session_key"]
        policy = MemoryAccessPolicy(
            scope=kwargs["memory_scope"],
            subjects=tuple(kwargs.get("subjects") or ()),
            boundary_subjects=(
                tuple(kwargs["boundary_subjects"])
                if kwargs.get("boundary_subjects") is not None
                else None
            ),
            allow_propose=False,
            context_tier=kwargs.get("context_tier", CONTEXT_TIER_PRIVATE),
            expand_cross_group=bool(kwargs.get("expand_cross_group", False)),
        ).normalized()
        existing = await self._ledger.get_channel_binding(lanlan_name, channel_kind, session_key)
        rotate = False
        stored_policy = policy
        if existing is not None:
            prev_policy = MemoryAccessPolicy.from_dict(existing.memory_policy())
            if policy_tightened(prev_policy, policy):
                rotate = True
                stored_policy = policy
            else:
                stored_policy = merge_policy_high_water(prev_policy, policy)
        _binding, session, created = await self._ledger.bind_channel_session(
            lanlan_name,
            channel_kind,
            session_key,
            runtime_set="builtin",
            memory_policy_json=json.dumps(stored_policy.to_dict(), ensure_ascii=False),
            title=f"{channel_kind}:{session_key}",
            duty="external channel dialogue",
            rotate=rotate,
        )
        prompt_text = str(kwargs.get("prompt_text") or "")
        prompt_builder = kwargs.get("prompt_builder")
        if callable(prompt_builder):
            prompt_text = await prompt_builder(session.id, bool(rotate or created))
        record = {**kwargs, "prompt_text": prompt_text, "session_id": session.id, "rotated": rotate}
        self.calls.append(record)
        text = "ok"
        if callable(self._reply_fn):
            out = self._reply_fn(record)
            text = await out if asyncio.iscoroutine(out) else str(out)
        return DialogueTurnResult(ok=True, fallback=False, text=text, session_id=session.id)


@pytest.fixture
def isolated_trust_pool(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    pool_path = tmp_path / "speaker_trust_pool.json"
    monkeypatch.setattr(trust_store, "pool_path", lambda: str(pool_path))
    trust_store.reset_for_tests()
    yield pool_path
    trust_store.reset_for_tests()


# ---------------------------------------------------------------------------
# 1. ZMQ bridge handler fail-closed permission & impersonation defense
# ---------------------------------------------------------------------------


async def test_zmq_messenger_handlers_fail_closed_and_enforce_from_plugin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[tuple[str, str, dict[str, Any]]] = []

    class _DummyBridge:
        async def handle_inbound(self, from_plugin: str, payload: dict[str, Any]) -> dict[str, Any]:
            seen.append(("in", from_plugin, payload))
            return {"accepted": True, "from_plugin": from_plugin}

        async def pull_outbound(self, from_plugin: str, payload: dict[str, Any]) -> dict[str, Any]:
            seen.append(("pull", from_plugin, payload))
            return {"items": []}

        async def ack_outbound(self, from_plugin: str, payload: dict[str, Any]) -> dict[str, Any]:
            seen.append(("ack", from_plugin, payload))
            return {"ok": True}

    zmq_messenger.register_messenger_bridge(_DummyBridge())
    ctx = RpcContext(
        request_id="req-1",
        from_plugin="real-plugin",
        deadline=time.time() + 10.0,
        trace_id="trace-1",
        depth=0,
    )
    try:
        # Missing from_plugin -> refused.
        with pytest.raises(ServerDomainError) as exc_missing:
            await zmq_messenger.handle_messenger_inbound(ctx, {"payload": {"plugin_id": "spoof"}})
        assert exc_missing.value.code == "INVALID_REQUEST"

        # Permission store unreadable -> fail closed with PLUGIN_PERMISSION_DENIED.
        monkeypatch.setattr(zmq_messenger, "granted_capabilities", lambda _pid: (frozenset(), False))
        with pytest.raises(ServerDomainError) as exc_unreadable:
            await zmq_messenger.handle_messenger_inbound(ctx, {"from_plugin": "qq-bridge", "payload": {}})
        assert exc_unreadable.value.code == PLUGIN_PERMISSION_DENIED

        # Permission not granted -> refused.
        monkeypatch.setattr(zmq_messenger, "granted_capabilities", lambda _pid: (frozenset({"system.network:connect"}), True))
        with pytest.raises(ServerDomainError) as exc_denied:
            await zmq_messenger.handle_messenger_outbound_pull(ctx, {"from_plugin": "qq-bridge", "payload": {}})
        assert exc_denied.value.code == PLUGIN_PERMISSION_DENIED

        # Permission granted -> forwards ONLY host-stamped from_plugin, ignoring payload spoof.
        monkeypatch.setattr(
            zmq_messenger,
            "granted_capabilities",
            lambda _pid: (frozenset({"plugin_sdk.messenger.channel:bridge"}), True),
        )
        res_in = await zmq_messenger.handle_messenger_inbound(
            ctx,
            {"from_plugin": "real-plugin", "payload": {"from_plugin": "spoofed", "text": "hi"}},
        )
        assert res_in["from_plugin"] == "real-plugin"
        res_pull = await zmq_messenger.handle_messenger_outbound_pull(
            ctx, {"from_plugin": "real-plugin", "payload": {"limit": 5}}
        )
        assert res_pull == {"items": []}
        res_ack = await zmq_messenger.handle_messenger_outbound_ack(
            ctx, {"from_plugin": "real-plugin", "payload": {"outbox_id": 1, "status": "delivered"}}
        )
        assert res_ack == {"ok": True}
        assert [row[:2] for row in seen] == [
            ("in", "real-plugin"),
            ("pull", "real-plugin"),
            ("ack", "real-plugin"),
        ]
    finally:
        zmq_messenger.register_messenger_bridge(None)


# ---------------------------------------------------------------------------
# 2. Trust store owner_entity_id persistence & global actor_scope guard
# ---------------------------------------------------------------------------


async def test_trust_store_owner_entity_persistence_and_actor_scope_guard(
    isolated_trust_pool: Path,
) -> None:
    del isolated_trust_pool
    # Unbound -> False.
    assert trust_store.trust_snapshot().is_owner_account("qq:10001") is False

    # Bind owner account, but platform actor_scope not declared global yet -> fail-closed False.
    res = await trust_store.abind_owner_account("qq:10001", bound_by="user_pairing_code")
    assert res["persisted"] is True
    assert res["owner_entity_id"]
    assert trust_store.trust_snapshot().is_owner_account("qq:10001") is False

    # Declare qq as per_conversation -> still fail-closed False.
    await trust_store.adeclare_platform_identity_scope(
        "qq", channel="napcat", actor_scope="per_conversation", conversation_scope="global", asserted_by="test"
    )
    assert trust_store.trust_snapshot().is_owner_account("qq:10001") is False

    # Declare qq as global -> now is_owner_account returns True and survives cache reset (disk reload).
    await trust_store.adeclare_platform_identity_scope(
        "qq", channel="napcat", actor_scope="global", conversation_scope="global", asserted_by="test"
    )
    snap = trust_store.trust_snapshot()
    assert snap.is_owner_account("qq:10001") is True
    assert snap.profile("qq:10001")["is_owner"] is True
    assert [a["account_id"] for a in snap.owner_summary()["accounts"]] == ["qq:10001"]

    trust_store.reset_for_tests()
    await trust_store.aload_pool()
    reloaded = trust_store.trust_snapshot()
    assert reloaded.is_owner_account("qq:10001") is True
    assert reloaded.owner_summary()["owner_entity_id"] == res["owner_entity_id"]

    # Bind a second platform account to the same owner entity.
    await trust_store.adeclare_platform_identity_scope(
        "telegram", channel="bot", actor_scope="global", conversation_scope="global", asserted_by="test"
    )
    res2 = await trust_store.abind_owner_account("telegram:777", bound_by="user_pairing_code")
    assert res2["owner_entity_id"] == res["owner_entity_id"]
    assert trust_store.trust_snapshot().is_owner_account("telegram:777") is True

    # Unbind qq:10001 -> qq:10001 loses owner status while telegram:777 remains owner.
    unb = await trust_store.aunbind_owner_account("qq:10001")
    assert unb["persisted"] is True
    snap_after = trust_store.trust_snapshot()
    assert snap_after.is_owner_account("qq:10001") is False
    assert snap_after.is_owner_account("telegram:777") is True


# ---------------------------------------------------------------------------
# 3. Full external channel loop: binding, quarantine, pairing, tools, diff, outbox
# ---------------------------------------------------------------------------


async def test_external_channel_e2e_quarantine_pairing_tools_diff_and_outbox(
    tmp_path: Path,
    isolated_trust_pool: Path,
) -> None:
    del isolated_trust_pool
    await trust_store.adeclare_platform_identity_scope(
        "qq", channel="napcat", actor_scope="global", conversation_scope="global", asserted_by="test"
    )
    clock = _Clock(1_800_000_000.0)
    host = make_host(tmp_path, None, decision_llm=FakeDecisionLLM())
    bridge = _InMemoryScopedBridge()
    pushed_frames: list[tuple[str, dict[str, Any]]] = []

    async def _push(plugin_id: str, payload: dict[str, Any]) -> bool:
        pushed_frames.append((plugin_id, payload))
        return True

    tool_results: list[str] = []

    async def _fake_reply(rec: dict[str, Any]) -> str:
        tools = rec.get("extra_tools") or {}
        if "SAVE_TEAM_NOTE" in rec["prompt_text"]:
            tool_results.append(await tools["note"][1]({"text": "Use UTC timestamps", "about": "team"}))
        if "SAVE_DM_PRIVATE" in rec["prompt_text"]:
            tool_results.append(
                await tools["note"][1]({"text": "Prefers green tea", "about": "channel", "keep_private": True})
            )
        if "SAVE_SENDER_NOTE" in rec["prompt_text"]:
            tool_results.append(
                await tools["note"][1]({"text": "Likes Rust", "about": "M1"})
            )
        if "SAVE_SECRET" in rec["prompt_text"]:
            tool_results.append(
                await tools["note"][1]({"text": "my key is sk-proj-1234567890abcdefghijklmnop", "about": "channel"})
            )
        if "SEARCH_HISTORY" in rec["prompt_text"]:
            tool_results.append(
                await tools["search_channel_messages"][1]({"query": "Rust", "days": 30})
            )
        if "LEAK_OUTBOUND" in rec["prompt_text"]:
            return "Here is the token sk-proj-1234567890abcdefghijklmnop"
        return "Reply acknowledged"

    fake_channels = _FakeChannelService(host.ledger, reply_fn=_fake_reply)
    prefilter_calls: list[list[dict[str, Any]]] = []

    async def _prefilter(_lanlan: str, msgs: Any) -> bool:
        prefilter_calls.append(list(msgs))
        return any("question" in m["text"] for m in msgs)

    adapter = ExternalChannelAdapter(
        ledger=host.ledger,
        paths=host.paths,
        channels=fake_channels,  # type: ignore[arg-type]
        memory_bridge=bridge,  # type: ignore[arg-type]
        downlink_pusher=_push,
        prefilter_fn=_prefilter,
        debounce_seconds=0.0,
        clock=clock,
        default_lanlan_provider=lambda: "Xiao8",
    )
    try:
        # Unbound plugin rejected.
        r_unbound = await adapter.handle_inbound(
            "qq-bridge",
            {"platform": "qq", "chat_type": "dm", "external_chat_id": "u1", "sender_id": "u1",
             "external_message_id": "m0", "text": "hello"},
        )
        assert r_unbound == {"accepted": False, "reason": "plugin_not_bound"}

        # 1:1 plugin <-> platform enforcement.
        await adapter.bind_plugin_platform("qq-bridge", "qq")
        with pytest.raises(ValueError, match="platform_already_bound"):
            await adapter.bind_plugin_platform("other-bridge", "qq")
        r_mismatch = await adapter.handle_inbound(
            "qq-bridge",
            {"platform": "telegram", "chat_type": "dm", "external_chat_id": "u1", "sender_id": "u1",
             "external_message_id": "m0", "text": "hello"},
        )
        assert r_mismatch == {"accepted": False, "reason": "platform_mismatch"}

        # Pre-storage quarantine for unauthorized group: 0 rows in channel_messages, 1 rejection row.
        r_quar = await adapter.handle_inbound(
            "qq-bridge",
            {"platform": "qq", "chat_type": "group", "external_chat_id": "g99", "sender_id": "alice",
             "sender_name": "Alice", "external_message_id": "gq1", "text": "secret group chatter", "mentioned": True},
        )
        assert r_quar == {"accepted": False, "reason": "unauthorized_group"}
        msg_count = await host.ledger.run(lambda c: c.execute("SELECT COUNT(*) FROM channel_messages").fetchone()[0])
        assert msg_count == 0
        rejs = await adapter.list_recent_rejections()
        assert len(rejs) == 1 and rejs[0]["external_chat_id"] == "g99" and rejs[0]["reason"] == "unauthorized_group"

        # Pairing code: Console issues 6-digit code -> DM claims -> STILL NOT owner until Console confirms.
        pairing = await adapter.start_pairing_code()
        code = pairing["code"]
        r_claim = await adapter.handle_inbound(
            "qq-bridge",
            {"platform": "qq", "chat_type": "dm", "external_chat_id": "owner1", "sender_id": "owner1",
             "sender_name": "BossUser", "external_message_id": "mp1", "text": code, "speaker_is_owner": True},
        )
        assert r_claim["accepted"] is True and r_claim["pairing_claimed"] is True
        assert trust_store.trust_snapshot().is_owner_account("qq:owner1") is False

        # Console confirms -> owner bound in trust_store!
        conf = await adapter.confirm_pairing_code(code)
        assert conf["account_id"] == "qq:owner1"
        assert trust_store.trust_snapshot().is_owner_account("qq:owner1") is True

        # Owner DM now runs at T1 -> can write reserved 'team' note and DM-private note; secret blocked.
        r_dm = await adapter.handle_inbound(
            "qq-bridge",
            {"platform": "qq", "chat_type": "dm", "external_chat_id": "owner1", "sender_id": "owner1",
             "sender_name": "BossUser", "external_message_id": "md1",
             "text": "SAVE_TEAM_NOTE SAVE_DM_PRIVATE SAVE_SECRET"},
        )
        assert r_dm["accepted"] is True and r_dm["trust_tier"] == "T1" and r_dm["event_id"] == "M1"
        await adapter.drain_pending_dispatches()
        assert tool_results[0] == "Note saved to scoped memory."
        assert tool_results[1] == "Note saved to scoped memory."
        assert "restricted" in tool_results[2]
        assert any(f["subject_id"] == "neko_team:shared" for f in bridge.facts)
        assert any(f["scope"] == "dm" and f["text"] == "Prefers green tea" for f in bridge.facts)

        # Duplicate external_message_id is deduplicated with same event_id.
        r_dup = await adapter.handle_inbound(
            "qq-bridge",
            {"platform": "qq", "chat_type": "dm", "external_chat_id": "owner1", "sender_id": "owner1",
             "external_message_id": "md1", "text": "SAVE_TEAM_NOTE"},
        )
        assert r_dup["deduped"] is True and r_dup["event_id"] == "M1"

        # Authorize group g99 in prefilter mode -> non-@ skipped unless prefilter says True.
        await adapter.set_channel_policy(
            platform="qq", external_chat_id="g99", chat_type="group",
            lanlan_name="Xiao8", authorized=True, respond_mode="prefilter",
        )
        r_g1 = await adapter.handle_inbound(
            "qq-bridge",
            {"platform": "qq", "chat_type": "group", "external_chat_id": "g99", "sender_id": "alice",
             "sender_name": "Alice", "external_message_id": "mg1", "text": "just chatting", "mentioned": False},
        )
        assert r_g1["accepted"] is True and r_g1["trust_tier"] == "T2"
        await adapter.drain_pending_dispatches()
        assert len(prefilter_calls) == 1
        assert len(fake_channels.calls) == 1  # only the DM turn ran; non-question group msg skipped

        # Group @mention even by owner stays T2 -> cannot write 'team' note, CAN search history, CAN save sender note.
        r_g2 = await adapter.handle_inbound(
            "qq-bridge",
            {"platform": "qq", "chat_type": "group", "external_chat_id": "g99", "sender_id": "owner1",
             "sender_name": "BossUser", "external_message_id": "mg2",
             "text": "SAVE_TEAM_NOTE Rust question SEARCH_HISTORY", "mentioned": True},
        )
        assert r_g2["trust_tier"] == "T2"
        await adapter.drain_pending_dispatches()
        # Team note rejected in T2 group!
        assert "owner channel" in tool_results[3]
        # search_channel_messages returns current group's message!
        assert "Rust question" in tool_results[4]
        # First group turn saw full 【档案】 (contains team note 'Use UTC timestamps', NOT DM private 'green tea'!)
        group_turn_1 = fake_channels.calls[-1]
        assert "【档案】" in group_turn_1["prompt_text"]
        assert "Use UTC timestamps" in group_turn_1["prompt_text"]
        assert "Prefers green tea" not in group_turn_1["prompt_text"]

        # Second group turn with DIFFERENT speaker (bob) & unchanged profile:
        # 1) NO session rotation (R2 §1.2.4 speaker-change stability!)
        # 2) NO repeated 【档案】 block (memseen_state unchanged!)
        r_g3 = await adapter.handle_inbound(
            "qq-bridge",
            {"platform": "qq", "chat_type": "group", "external_chat_id": "g99", "sender_id": "bob",
             "sender_name": "Bob", "external_message_id": "mg3", "text": "hello from bob", "mentioned": True},
        )
        assert r_g3["accepted"] is True
        await adapter.drain_pending_dispatches()
        group_turn_2 = fake_channels.calls[-1]
        assert group_turn_2["session_id"] == group_turn_1["session_id"]
        assert group_turn_2["rotated"] is False
        assert "【档案】" not in group_turn_2["prompt_text"]
        assert "【档案更新】" not in group_turn_2["prompt_text"]

        # Add a new note -> next turn sends ONLY 【档案更新】 delta (not old lines!).
        bridge.facts.append({
            "id": "f_new",
            "text": "Group meets on Fridays",
            "importance": 5,
            "source": "messenger_note",
            "subject_kind": "group_chat",
            "subject_id": "qq:g99",
            "scope": MemorySubject.create("group_chat", "qq:g99").scope,
            "absorbed": False,
        })
        await adapter.handle_inbound(
            "qq-bridge",
            {"platform": "qq", "chat_type": "group", "external_chat_id": "g99", "sender_id": "bob",
             "sender_name": "Bob", "external_message_id": "mg4", "text": "update check", "mentioned": True},
        )
        await adapter.drain_pending_dispatches()
        group_turn_3 = fake_channels.calls[-1]
        assert "【档案更新】" in group_turn_3["prompt_text"]
        assert "Group meets on Fridays" in group_turn_3["prompt_text"]
        assert "Use UTC timestamps" not in group_turn_3["prompt_text"]

        # Idle compaction callback clears memseen_state -> next turn re-sends full 【档案】!
        cleared = await adapter.forget_seen_for_session(group_turn_3["session_id"])
        assert cleared >= 1
        await adapter.handle_inbound(
            "qq-bridge",
            {"platform": "qq", "chat_type": "group", "external_chat_id": "g99", "sender_id": "bob",
             "sender_name": "Bob", "external_message_id": "mg5", "text": "after compact", "mentioned": True},
        )
        await adapter.drain_pending_dispatches()
        group_turn_4 = fake_channels.calls[-1]
        assert "【档案】" in group_turn_4["prompt_text"]
        assert "Group meets on Fridays" in group_turn_4["prompt_text"]

        # Adding bob to share:no shrinks boundary_subjects -> rotates session!
        await adapter.set_share_no("qq:bob", blocked=True, platform="qq", reason="privacy")
        await adapter.handle_inbound(
            "qq-bridge",
            {"platform": "qq", "chat_type": "group", "external_chat_id": "g99", "sender_id": "bob",
             "sender_name": "Bob", "external_message_id": "mg6", "text": "after share no", "mentioned": True},
        )
        await adapter.drain_pending_dispatches()
        group_turn_5 = fake_channels.calls[-1]
        assert group_turn_5["rotated"] is True
        assert group_turn_5["session_id"] != group_turn_4["session_id"]

        # OutboundGuard blocks secret leakage before outbox enqueue.
        prev_outbox_len = len(pushed_frames)
        await adapter.handle_inbound(
            "qq-bridge",
            {"platform": "qq", "chat_type": "group", "external_chat_id": "g99", "sender_id": "bob",
             "sender_name": "Bob", "external_message_id": "mg7", "text": "LEAK_OUTBOUND", "mentioned": True},
        )
        await adapter.drain_pending_dispatches()
        assert len(pushed_frames) == prev_outbox_len

        # Outbox Pull & Ack: push holds lease (no immediate duplicate pull), expires into pullable,
        # pull also leases (no second duplicate pull), delivered / unknown_delivery / failed backoff / 24h TTL.
        pulled_while_leased = await adapter.pull_outbound("qq-bridge", {"limit": 20})
        assert pulled_while_leased["items"] == []
        clock.now += 61.0
        pulled = await adapter.pull_outbound("qq-bridge", {"limit": 20})
        assert len(pulled["items"]) >= 3
        pulled_again = await adapter.pull_outbound("qq-bridge", {"limit": 20})
        assert pulled_again["items"] == []
        first_id = pulled["items"][0]["outbox_id"]
        second_id = pulled["items"][1]["outbox_id"]
        third_id = pulled["items"][2]["outbox_id"]
        third_token = pulled["items"][2]["attempt_token"]

        # Wrong plugin cannot ack.
        assert (await adapter.ack_outbound("other-plugin", {"outbox_id": first_id, "status": "delivered"}))["ok"] is False

        # Delivered.
        ack1 = await adapter.ack_outbound(
            "qq-bridge", {"outbox_id": first_id, "status": "delivered", "external_msg_id": "ext-1"}
        )
        assert ack1["ok"] is True and ack1["status"] == "delivered"

        # Unknown delivery -> NOT retried on next pull!
        ack2 = await adapter.ack_outbound("qq-bridge", {"outbox_id": second_id, "status": "unknown_delivery"})
        assert ack2["ok"] is True and ack2["status"] == "unknown_delivery"

        # Failed -> exponential backoff pushes next_attempt_at into future.
        ack3 = await adapter.ack_outbound(
            "qq-bridge",
            {"outbox_id": third_id, "status": "failed", "attempt_token": third_token, "error": "timeout"},
        )
        assert ack3["ok"] is True and ack3["status"] == "pending" and ack3["attempts"] == 1
        pulled_now = await adapter.pull_outbound("qq-bridge", {"limit": 20})
        pulled_ids = {item["outbox_id"] for item in pulled_now["items"]}
        assert first_id not in pulled_ids
        assert second_id not in pulled_ids
        assert third_id not in pulled_ids

        # Advance clock past 24h TTL -> remaining pending items expire.
        clock.now += 90_000.0
        pulled_expired = await adapter.pull_outbound("qq-bridge", {"limit": 20})
        assert pulled_expired["items"] == []
        ov = await adapter.overview()
        assert ov["outbox"]["delivered"] >= 1
        assert ov["outbox"]["unknown_delivery"] >= 1
        assert ov["outbox"]["expired"] >= 1
    finally:
        await adapter.shutdown()
        await host.shutdown()


# ---------------------------------------------------------------------------
# 4. Scoped notes rendering, Decision 3B cross-group expansion, fact_dedup, L0 regexes
# ---------------------------------------------------------------------------


def test_l0_secret_filter_covers_all_seven_categories() -> None:
    assert detect_sensitive_note_line("token sk-proj-1234567890abcdefghij") == "api_key"
    assert detect_sensitive_note_line("call me at 13812345678") == "phone"
    assert detect_sensitive_note_line("office line (202) 555-0147") == "phone"
    assert detect_sensitive_note_line("mobile 202-555-0147") == "phone"
    assert detect_sensitive_note_line("date is 2026-12-04 and code 123456") is None
    assert detect_sensitive_note_line("mail alice@example.com please") == "email"
    assert detect_sensitive_note_line("id 11010519900101123X") == "id_or_card"
    assert detect_sensitive_note_line("password: supersecret") == "secret_assignment"
    assert detect_sensitive_note_line("-----BEGIN RSA PRIVATE KEY-----") == "private_key"
    assert detect_sensitive_note_line("Bearer abcdefghijklmnopqrstuvwx") == "bearer_or_jwt"
    assert detect_sensitive_note_line("Prefers oolong tea and dark mode") is None
    assert check_outbound_guard("clean text").allowed is True
    assert check_outbound_guard("Authorization: Bearer abcdefghijklmnopqrstuvwxyz").allowed is False


async def test_decision_3b_cross_group_expansion_and_dm_isolation(isolated_trust_pool: Path) -> None:
    del isolated_trust_pool
    g1_alice = MemorySubject.create("group_participant", "qq:g1:alice")
    g2_alice = MemorySubject.create("group_participant", "qq:g2:alice")
    dm_alice = MemorySubject.create("participant", "qq:alice", scope="dm")
    known = {g1_alice, g2_alice, dm_alice}

    # Fail-closed when platform actor_scope is undeclared or per_conversation: NO cross-group expansion!
    snap_undeclared = trust_store.trust_snapshot()
    groups_undeclared = expand_cross_group_subjects([g1_alice], snap_undeclared, known)
    assert groups_undeclared[0].members == (g1_alice,)

    await trust_store.adeclare_platform_identity_scope(
        "qq", channel="napcat", actor_scope="per_conversation", conversation_scope="global", asserted_by="test"
    )
    groups_per_conv = expand_cross_group_subjects([g1_alice], trust_store.trust_snapshot(), known)
    assert groups_per_conv[0].members == (g1_alice,)

    # Declare qq as global actor_scope: now explicit expansion works.
    await trust_store.adeclare_platform_identity_scope(
        "qq", channel="napcat", actor_scope="global", conversation_scope="global", asserted_by="test"
    )
    snap = trust_store.trust_snapshot()

    # Default (expand=False): zero cross-group expansion.
    groups_off = fold_participants([g1_alice], snap, known_subjects=known)
    assert len(groups_off) == 1
    assert groups_off[0].members == (g1_alice,)

    # Explicit expand=True: folds g2_alice into same ParticipantGroup slot, NEVER leaks dm_alice!
    groups_on = expand_cross_group_subjects([g1_alice], snap, known)
    expanded_on = [m for grp in groups_on for m in grp.members]
    assert len(groups_on) == 1
    assert g1_alice in groups_on[0].members and g2_alice in groups_on[0].members
    assert dm_alice not in groups_on[0].members
    assert dm_alice not in expanded_on

    # share:no exclusion suppresses other-group expansion while retaining current group.
    groups_blocked = expand_cross_group_subjects(
        [g1_alice], snap, known, excluded_accounts=["qq:alice"]
    )
    assert groups_blocked[0].members == (g1_alice,)

    # Notes render immediately under SCOPED_NOTES_RENDER_MAX_TOKENS and skip absorbed=True.
    class _EmptyPersona(PersonaManager):
        def ensure_persona(self, _n: str) -> dict[str, Any]:
            return {}

        async def aensure_persona(self, _n: str) -> dict[str, Any]:
            return {}

    class _EmptyRefl:
        async def aupdate_suppressions(self, _n: str) -> None:
            return None

        async def aget_pending_reflections(self, _n: str, **_kwargs: Any) -> list[dict[str, Any]]:
            return []

        async def aget_confirmed_reflections(self, _n: str, **_kwargs: Any) -> list[dict[str, Any]]:
            return []

    notes = [
        {
            "id": "n1", "text": "Alice likes jazz in group 2", "source": "messenger_note",
            "subject_kind": "group_participant", "subject_id": "qq:g2:alice",
            "scope": MemorySubject.create("group_participant", "qq:g2:alice").scope, "absorbed": False,
        },
        {
            "id": "n2", "text": "Already absorbed note", "source": "messenger_note",
            "subject_kind": "group_participant", "subject_id": "qq:g2:alice",
            "scope": MemorySubject.create("group_participant", "qq:g2:alice").scope, "absorbed": True,
        },
        {
            "id": "n3", "text": "Private DM secret", "source": "messenger_note",
            "subject_kind": "participant", "subject_id": "qq:alice",
            "scope": "dm", "absorbed": False,
        },
    ]
    rendered = await arender_scoped_injected_memory(
        _EmptyPersona(), _EmptyRefl(), "Xiao8", expanded_on,
        participant_groups=groups_on, preloaded_scoped_notes=notes,
    )
    assert "Alice likes jazz in group 2" in rendered
    assert "Already absorbed note" not in rendered
    assert "Private DM secret" not in rendered


async def test_fact_dedup_protects_user_observation_from_messenger_note_and_blocks_legacy_private(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. FactStore._apersist_new_facts refuses source='messenger_note' when subject=None (never legacy_private),
    #    and persists it cleanly when scoped to an explicit MemorySubject.
    mem_dir = tmp_path / "memory"
    mem_dir.mkdir(parents=True, exist_ok=True)
    store = FactStore()
    monkeypatch.setattr(store._config_manager, "memory_dir", mem_dir)
    created_private = await store._apersist_new_facts(
        "Xiao8_pr2_test",
        [{"text": "orphan messenger note", "importance": 5, "source": "messenger_note"}],
        default_source="messenger_note",
        subject=None,
        semantic_dedup=False,
    )
    assert created_private == []
    assert await store.aload_facts("Xiao8_pr2_test") == []

    grp = MemorySubject.create("group_chat", "qq:g1")
    created_scoped = await store._apersist_new_facts(
        "Xiao8_pr2_test",
        [
            {"text": "Group uses UTC timestamps", "importance": 6, "source": "user_observation"},
            {"text": "Group prefers UTC timestamps always", "importance": 9, "source": "messenger_note"},
        ],
        subject=grp,
        semantic_dedup=False,
        allow_messenger_note=True,
    )
    assert len(created_scoped) == 2
    assert created_scoped[0]["source"] == "user_observation"
    assert created_scoped[1]["source"] == "messenger_note"

    # 2. FactDedupResolver protects existing user_observation from being replaced by messenger_note.
    resolver = fact_dedup.FactDedupResolver(store)
    exist_id = created_scoped[0]["id"]
    cand_id = created_scoped[1]["id"]
    decisions = [{"index": 0, "action": "replace", "reason": "test"}]
    pairs = [{
        "candidate_id": cand_id,
        "existing_id": exist_id,
        "candidate_subject_kind": grp.kind,
        "candidate_subject_id": grp.subject_id,
        "candidate_scope": grp.scope,
        "existing_subject_kind": grp.kind,
        "existing_subject_id": grp.subject_id,
        "existing_scope": grp.scope,
    }]
    applied, _processed = await resolver._aapply_decisions("Xiao8_pr2_test", pairs, decisions)
    assert applied == 1
    facts_after = await store.aload_facts("Xiao8_pr2_test")
    by_id = {f["id"]: f for f in facts_after}
    # Replaced action was downgraded to merge: user_observation survived and absorbed messenger_note!
    assert exist_id in by_id and by_id[exist_id]["source"] == "user_observation"
    assert cand_id not in by_id


# ---------------------------------------------------------------------------
# 5. Fail-closed privacy_mode, Turn.is_voice, commissions.origin_trust_tier
# ---------------------------------------------------------------------------


async def test_privacy_mode_fail_closed_and_turn_is_voice_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg_path = tmp_path / "user_preferences.json"
    monkeypatch.setattr(preferences, "_get_active_preferences_path", lambda: str(cfg_path))

    # Absent file -> False even with fail_closed=True.
    assert await preferences.ais_privacy_mode_enabled(fail_closed=True) is False

    # Corrupt JSON -> fail_closed=False returns False, fail_closed=True returns True!
    cfg_path.write_text("{corrupt json", encoding="utf-8")
    assert await preferences.ais_privacy_mode_enabled(fail_closed=False) is False
    assert await preferences.ais_privacy_mode_enabled(fail_closed=True) is True

    # Valid explicit True (privacy off) -> False; False (privacy on) -> True.
    cfg_path.write_text(
        json.dumps([{"model_path": preferences.GLOBAL_CONVERSATION_KEY, "proactiveVisionEnabled": True}]),
        encoding="utf-8",
    )
    assert await preferences.ais_privacy_mode_enabled(fail_closed=True) is False
    cfg_path.write_text(
        json.dumps([{"model_path": preferences.GLOBAL_CONVERSATION_KEY, "proactiveVisionEnabled": False}]),
        encoding="utf-8",
    )
    assert await preferences.ais_privacy_mode_enabled(fail_closed=True) is True

    # Turn.is_voice fail-closed default.
    conv = RecentConversation()
    conv.note("Xiao8", "user", "voice by default")
    conv.note_event({
        "lanlan_name": "Xiao8",
        "turn_type": "user_message",
        "content": "text turn",
        "metadata": {"is_voice": False},
    })
    conv.note_event({
        "lanlan_name": "Xiao8",
        "turn_type": "user_message",
        "content": "weird metadata",
        "metadata": {"is_voice": "false"},
    })
    turns = conv.recent("Xiao8")
    assert [t.is_voice for t in turns] == [True, False, True]


async def test_commission_origin_trust_tier_inheritance_immutability_and_t2_taint(tmp_path: Path) -> None:
    host = make_host(tmp_path, None, decision_llm=FakeDecisionLLM())
    try:
        sess1 = await host.ledger.create_session(
            lanlan_name="Xiao8", kind="single", project=None, runtime="builtin", status="closed"
        )
        # Create T2 commission with session_id -> marks session space_tainted=1.
        c_t2, created = await host.ledger.create(
            lanlan_name="Xiao8",
            title="Group task",
            dispatch_text="do something",
            source="dispatch",
            origin_trust_tier="T2",
            session_id=sess1.id,
        )
        assert created is True and c_t2.origin_trust_tier == "T2"
        s1_after = await host.ledger.get_session(sess1.id)
        assert s1_after is not None and s1_after.space_tainted == 1
        assert await host.ledger.commission_is_space_tainted(c_t2.id) is True
        assert host.task_agents.is_commission_tainted(c_t2) is True

        # Immutable: update() cannot downgrade origin_trust_tier.
        with pytest.raises(ValueError, match="cannot be updated"):
            await host.ledger.update(c_t2.id, origin_trust_tier="T0")

        # Child commission inherits max risk tier (T2) even if caller asks for T0.
        c_child, _ = await host.ledger.create(
            lanlan_name="Xiao8",
            title="Sub task",
            dispatch_text="sub",
            source="task_agent",
            parent_id=c_t2.id,
            origin_trust_tier="T0",
        )
        assert c_child.origin_trust_tier == "T2"
        assert await host.ledger.commission_is_space_tainted(c_child.id) is True

        # Assigning session later via give_session also sets space_tainted=1.
        _c_bound, s_child = await host.ledger.give_session(
            c_child.id, kind="single", name="sub-agent", preset="worker"
        )
        s_child_after = await host.ledger.get_session(s_child.id)
        assert s_child_after is not None and s_child_after.space_tainted == 1
    finally:
        await host.shutdown()


# ---------------------------------------------------------------------------
# 6. Console HTTP API routes (api_messenger.py)
# ---------------------------------------------------------------------------


def test_console_messenger_routes_crud_and_csrf(tmp_path: Path, isolated_trust_pool: Path) -> None:
    del isolated_trust_pool
    bridge = _InMemoryScopedBridge()
    host = make_host(tmp_path, None, decision_llm=FakeDecisionLLM(), memory_bridge=bridge)
    token = "test-csrf-token-pr2"
    app = FastAPI()

    async def _get_host() -> Any:
        return host

    async def _char() -> str:
        return "Xiao8"

    app.include_router(build_console_router(_get_host, lambda: token, character=_char))
    headers = {TOKEN_HEADER: token}
    try:
        with TestClient(app) as client:
            # Missing CSRF -> 403.
            assert client.get("/console/messenger/overview").status_code == 403

            ov = client.get("/console/messenger/overview", headers=headers)
            assert ov.status_code == 200 and ov.json()["success"] is True

            # Plugin 1:1 binding CRUD + 409 conflict.
            b1 = client.post(
                "/console/messenger/plugin-bindings",
                json={"plugin_id": "qq-bridge", "platform": "qq"},
                headers=headers,
            )
            assert b1.status_code == 200 and b1.json()["binding"]["platform"] == "qq"
            b_conflict = client.post(
                "/console/messenger/plugin-bindings",
                json={"plugin_id": "other-bridge", "platform": "qq"},
                headers=headers,
            )
            assert b_conflict.status_code == 409 and b_conflict.json()["detail"]["code"] == "platform_already_bound"

            # Channel policy CRUD (character auto-filled from callback when omitted).
            p1 = client.post(
                "/console/messenger/channels/policy",
                json={"platform": "qq", "external_chat_id": "g1", "chat_type": "group", "respond_mode": "mention_only"},
                headers=headers,
            )
            assert p1.status_code == 200 and p1.json()["channel"]["lanlan_name"] == "Xiao8"

            # Pairing start + reject.
            st = client.post("/console/messenger/pairing/start", json={}, headers=headers)
            assert st.status_code == 200
            code = st.json()["pairing"]["code"]
            assert len(code) == 6 and code.isdigit()
            # Confirming unclaimed code -> 409.
            c_fail = client.post(f"/console/messenger/pairing/{code}/confirm", json={}, headers=headers)
            assert c_fail.status_code == 409 and c_fail.json()["detail"]["code"] == "pairing_not_claimed"
            rej = client.post(f"/console/messenger/pairing/{code}/reject", json={}, headers=headers)
            assert rej.status_code == 200 and rej.json()["rejected"] is True

            # share:no toggle.
            sn = client.post(
                "/console/messenger/share-no",
                json={"entity_key": "qq:12345", "blocked": True, "reason": "opt-out"},
                headers=headers,
            )
            assert sn.status_code == 200 and sn.json()["entry"]["blocked"] is True

            # Cleanup delete routes.
            d_pol = client.delete(
                "/console/messenger/channels/policy",
                params={"platform": "qq", "external_chat_id": "g1"},
                headers=headers,
            )
            assert d_pol.status_code == 200 and d_pol.json()["removed"] is True
            d_bind = client.delete("/console/messenger/plugin-bindings/qq-bridge", headers=headers)
            assert d_bind.status_code == 200 and d_bind.json()["removed"] is True
    finally:
        asyncio.run(host.shutdown())


# ---------------------------------------------------------------------------
# 7. Round-2 security & race regression suite (Codex + CodeRabbit findings)
# ---------------------------------------------------------------------------


async def test_push_messenger_outbound_passes_dict_and_enforces_permission(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent_frames: list[Any] = []

    async def _fake_sender(frame: Any) -> None:
        sent_frames.append(frame)

    monkeypatch.setattr(zmq_messenger.state, "get_downlink_sender", lambda _pid: _fake_sender)

    # Revoked or unreadable permission -> fail closed, never calls sender.
    monkeypatch.setattr(zmq_messenger, "granted_capabilities", lambda _pid: (frozenset(), True))
    assert await zmq_messenger.push_messenger_outbound("qq-bridge", {"outbox_id": 1}) is False
    assert sent_frames == []

    monkeypatch.setattr(zmq_messenger, "granted_capabilities", lambda _pid: (frozenset({"plugin_sdk.messenger.channel:bridge"}), False))
    assert await zmq_messenger.push_messenger_outbound("qq-bridge", {"outbox_id": 1}) is False
    assert sent_frames == []

    # Granted -> passes plain dict (never pre-packed bytes) to sender.
    monkeypatch.setattr(
        zmq_messenger,
        "granted_capabilities",
        lambda _pid: (frozenset({"plugin_sdk.messenger.channel:bridge"}), True),
    )
    assert await zmq_messenger.push_messenger_outbound("qq-bridge", {"outbox_id": 42, "text": "hi"}) is True
    assert len(sent_frames) == 1
    assert isinstance(sent_frames[0], dict)
    assert sent_frames[0]["type"] == "MESSENGER_OUTBOUND"
    assert sent_frames[0]["payload"]["outbox_id"] == 42


async def test_adapter_security_races_serialization_case_sensitivity_and_revocation(
    tmp_path: Path,
    isolated_trust_pool: Path,
) -> None:
    from nekopower.host.channel_adapter import _profile_delta_lines

    del isolated_trust_pool
    await trust_store.adeclare_platform_identity_scope(
        "qq", channel="napcat", actor_scope="global", conversation_scope="global", asserted_by="test"
    )
    clock = _Clock(1_800_000_000.0)
    host = make_host(tmp_path, None, decision_llm=FakeDecisionLLM())
    bridge = _InMemoryScopedBridge()

    # Seed cross-group note for alice in g2.
    g2_alice = MemorySubject.create("group_participant", "qq:g2:alice")
    bridge.facts.append({
        "id": "f_g2",
        "text": "Alice plays violin in group 2",
        "importance": 6,
        "source": "messenger_note",
        "subject_kind": g2_alice.kind,
        "subject_id": g2_alice.subject_id,
        "scope": g2_alice.scope,
        "absorbed": False,
    })

    gate = asyncio.Event()
    in_turn = asyncio.Event()
    active_turns = 0
    max_concurrent_turns = 0

    async def _controlled_reply(rec: dict[str, Any]) -> str:
        nonlocal active_turns, max_concurrent_turns
        active_turns += 1
        max_concurrent_turns = max(max_concurrent_turns, active_turns)
        try:
            if "HOLD_TURN" in rec["prompt_text"]:
                in_turn.set()
                await gate.wait()
            return f"reply:{rec['session_key']}"
        finally:
            active_turns -= 1

    fake_channels = _FakeChannelService(host.ledger, reply_fn=_controlled_reply)
    adapter = ExternalChannelAdapter(
        ledger=host.ledger,
        paths=host.paths,
        channels=fake_channels,  # type: ignore[arg-type]
        memory_bridge=bridge,  # type: ignore[arg-type]
        debounce_seconds=0.0,
        clock=clock,
        default_lanlan_provider=lambda: "Xiao8",
    )
    try:
        await adapter.bind_plugin_platform("qq-bridge", "qq")

        # 1. Default expand_cross_group=False blocks cross-group note; opt-in True allows it;
        #    share:no then rotates session, resets memseen, and strips other-group notes.
        await adapter.set_channel_policy(
            platform="qq", external_chat_id="RoomA", chat_type="group",
            lanlan_name="Xiao8", authorized=True, respond_mode="always",
        )
        await adapter.handle_inbound(
            "qq-bridge",
            {"platform": "qq", "chat_type": "group", "external_chat_id": "RoomA", "sender_id": "alice",
             "external_message_id": "m1", "text": "hello default"},
        )
        await adapter.drain_pending_dispatches()
        assert "violin" not in fake_channels.calls[-1]["prompt_text"]

        # Opt-in cross-group expansion on RoomA -> violin note appears.
        await adapter.set_channel_policy(
            platform="qq", external_chat_id="RoomA", chat_type="group",
            lanlan_name="Xiao8", authorized=True, respond_mode="always", expand_cross_group=True,
        )
        await adapter.handle_inbound(
            "qq-bridge",
            {"platform": "qq", "chat_type": "group", "external_chat_id": "RoomA", "sender_id": "alice",
             "external_message_id": "m2", "text": "hello expanded"},
        )
        await adapter.drain_pending_dispatches()
        assert "violin" in fake_channels.calls[-1]["prompt_text"]

        # Enable share:no for qq:alice -> rotates session AND removes violin note!
        await adapter.set_share_no("qq:alice", blocked=True, platform="qq")
        await adapter.handle_inbound(
            "qq-bridge",
            {"platform": "qq", "chat_type": "group", "external_chat_id": "RoomA", "sender_id": "alice",
             "external_message_id": "m3", "text": "hello blocked"},
        )
        await adapter.drain_pending_dispatches()
        assert fake_channels.calls[-1]["rotated"] is True
        assert "violin" not in fake_channels.calls[-1]["prompt_text"]

        # 2. Case-sensitive chat IDs (RoomA vs rooma) stay isolated.
        await adapter.set_channel_policy(
            platform="qq", external_chat_id="rooma", chat_type="group",
            lanlan_name="Xiao8", authorized=True, respond_mode="always",
        )
        await adapter.handle_inbound(
            "qq-bridge",
            {"platform": "qq", "chat_type": "group", "external_chat_id": "rooma", "sender_id": "bob",
             "external_message_id": "m4", "text": "lowercase room"},
        )
        await adapter.drain_pending_dispatches()
        slugs = await host.ledger.run(
            lambda c: {
                (str(r["external_chat_id"]), str(r["channel_slug"]))
                for r in c.execute("SELECT external_chat_id, channel_slug FROM channel_messages WHERE direction='in'")
            }
        )
        by_chat = dict(slugs)
        assert by_chat["RoomA"] != by_chat["rooma"]

        # 3. chat_type mismatch rejected (DM policy cannot authorize group message with same id).
        await adapter.set_channel_policy(
            platform="qq", external_chat_id="shared1", chat_type="dm",
            lanlan_name="Xiao8", authorized=True, respond_mode="always",
        )
        r_mismatch = await adapter.handle_inbound(
            "qq-bridge",
            {"platform": "qq", "chat_type": "group", "external_chat_id": "shared1", "sender_id": "bob",
             "external_message_id": "m5", "text": "spoof group"},
        )
        assert r_mismatch == {"accepted": False, "reason": "chat_type_mismatch"}

        # 4. Serialized concurrent batches: 2nd message arriving while 1st turn runs waits, never collides.
        await adapter.handle_inbound(
            "qq-bridge",
            {"platform": "qq", "chat_type": "group", "external_chat_id": "rooma", "sender_id": "bob",
             "external_message_id": "m6", "text": "HOLD_TURN first"},
        )
        await asyncio.wait_for(in_turn.wait(), timeout=3.0)
        await adapter.handle_inbound(
            "qq-bridge",
            {"platform": "qq", "chat_type": "group", "external_chat_id": "rooma", "sender_id": "bob",
             "external_message_id": "m7", "text": "queued second"},
        )
        gate.set()
        await adapter.drain_pending_dispatches()
        assert max_concurrent_turns == 1
        assert "queued second" in fake_channels.calls[-1]["prompt_text"]

        # 5. Revoking channel policy during active turn stops outbound enqueue.
        in_turn.clear()
        gate.clear()
        pulled_before = await adapter.pull_outbound("qq-bridge", {"limit": 50})
        outbox_rows_before = await host.ledger.run(
            lambda c: int(c.execute("SELECT COUNT(*) FROM channel_outbox").fetchone()[0])
        )
        await adapter.handle_inbound(
            "qq-bridge",
            {"platform": "qq", "chat_type": "group", "external_chat_id": "rooma", "sender_id": "bob",
             "external_message_id": "m8", "text": "HOLD_TURN revoke mid-turn"},
        )
        await asyncio.wait_for(in_turn.wait(), timeout=3.0)
        await adapter.set_channel_policy(
            platform="qq", external_chat_id="rooma", chat_type="group",
            lanlan_name="Xiao8", authorized=False, respond_mode="always",
        )
        gate.set()
        await adapter.drain_pending_dispatches()
        outbox_rows_after = await host.ledger.run(
            lambda c: int(c.execute("SELECT COUNT(*) FROM channel_outbox").fetchone()[0])
        )
        assert outbox_rows_after == outbox_rows_before

        # 6. unknown_delivery rejects stale failed ACK but accepts late delivered confirmation.
        room_a_items = [it for it in pulled_before["items"] if it["external_chat_id"] == "RoomA"]
        assert room_a_items
        outbox_id = room_a_items[0]["outbox_id"]
        assert (await adapter.ack_outbound("qq-bridge", {"outbox_id": outbox_id, "status": "unknown_delivery"}))["status"] == "unknown_delivery"
        stale_fail = await adapter.ack_outbound("qq-bridge", {"outbox_id": outbox_id, "status": "failed"})
        assert stale_fail["status"] == "unknown_delivery" and stale_fail["changed"] is False
        late_ok = await adapter.ack_outbound("qq-bridge", {"outbox_id": outbox_id, "status": "delivered"})
        assert late_ok["status"] == "delivered" and late_ok["changed"] is True

        # 7. confirm_pairing_code atomic confirming state prevents reject_pairing_code race.
        p = await adapter.start_pairing_code()
        await adapter.handle_inbound(
            "qq-bridge",
            {"platform": "qq", "chat_type": "dm", "external_chat_id": "u_race", "sender_id": "u_race",
             "external_message_id": "mp_race", "text": p["code"]},
        )
        orig_bind = bridge.bind_owner_account
        bind_started = asyncio.Event()
        bind_release = asyncio.Event()

        async def _slow_bind(account_id: str, *, bound_by: str = "user_ui") -> dict[str, Any]:
            bind_started.set()
            await bind_release.wait()
            return await orig_bind(account_id, bound_by=bound_by)

        bridge.bind_owner_account = _slow_bind  # type: ignore[method-assign]
        confirm_task = asyncio.create_task(adapter.confirm_pairing_code(p["code"]))
        await asyncio.wait_for(bind_started.wait(), timeout=3.0)
        # Rejecting while confirming must return False!
        assert await adapter.reject_pairing_code(p["code"]) is False
        bind_release.set()
        res_conf = await confirm_task
        assert res_conf["account_id"] == "qq:u_race"
        assert trust_store.trust_snapshot().is_owner_account("qq:u_race") is True

        # 8. Transient commit_seen failure must NOT drop an already-generated reply.
        await adapter.set_channel_policy(
            platform="qq", external_chat_id="rooma", chat_type="group",
            lanlan_name="Xiao8", authorized=True, respond_mode="always",
        )
        orig_commit = adapter.commit_seen

        async def _boom_commit(*_args: Any, **_kwargs: Any) -> None:
            raise RuntimeError("transient sqlite lock")

        adapter.commit_seen = _boom_commit  # type: ignore[method-assign]
        try:
            await adapter.handle_inbound(
                "qq-bridge",
                {"platform": "qq", "chat_type": "group", "external_chat_id": "rooma", "sender_id": "bob",
                 "external_message_id": "m9", "text": "reply despite commit_seen error"},
            )
            await adapter.drain_pending_dispatches()
        finally:
            adapter.commit_seen = orig_commit  # type: ignore[method-assign]
        pulled_after_boom = await adapter.pull_outbound("qq-bridge", {"limit": 50})
        assert any(item["text"] == "reply:rooma" for item in pulled_after_boom["items"])

        # 9. Section-scoped _profile_delta_lines keeps identical text under a different speaker heading.
        prev_prof = "### Alice\n- Likes oolong tea\n"
        curr_prof = "### Alice\n- Likes oolong tea\n### Bob\n- Likes oolong tea\n"
        delta = _profile_delta_lines(prev_prof, curr_prof)
        assert "### Bob" in delta and "- Likes oolong tea" in delta
        assert "### Alice" not in delta
    finally:
        await adapter.shutdown()
        await host.shutdown()


async def test_memory_bridge_ledger_transition_dedup_retired_notes_and_nonbool_privacy(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. memory_bridge effective boundary comparison when one side has boundary_subjects=None.
    s_a = MemorySubjectSpec("group_chat", "qq:g1")
    s_b = MemorySubjectSpec("participant", "qq:alice")
    p_wide = MemoryAccessPolicy(scope=SCOPE_SCOPED, subjects=(s_a,), boundary_subjects=(s_a, s_b))
    p_narrow = MemoryAccessPolicy(scope=SCOPE_SCOPED, subjects=(s_a,), boundary_subjects=None)
    assert policy_tightened(p_wide, p_narrow) is True
    p_superset = MemoryAccessPolicy(scope=SCOPE_SCOPED, subjects=(s_a, s_b), boundary_subjects=None)
    assert policy_tightened(p_wide, p_superset) is False
    merged = merge_policy_high_water(p_wide, p_superset)
    assert merged.boundary_subjects == (s_a, s_b)

    # 2. ledger.transition(..., session_id=...) propagates space_tainted=1 for T2 commissions.
    host = make_host(tmp_path, None, decision_llm=FakeDecisionLLM())
    try:
        sess = await host.ledger.create_session(
            lanlan_name="Xiao8", kind="single", project=None, runtime="builtin", status="closed"
        )
        c_t2, _ = await host.ledger.create(
            lanlan_name="Xiao8", title="T2 delayed bind", dispatch_text="x",
            source="dispatch", origin_trust_tier="T2",
        )
        tr = await host.ledger.transition(c_t2.id, "working", reason="attach", session_id=sess.id)
        assert tr.applied is True
        s_after = await host.ledger.get_session(sess.id)
        assert s_after is not None and s_after.space_tainted == 1
    finally:
        await host.shutdown()

    # 3. Exact dedup and semantic merge monotonically upgrade messenger_note -> user_observation.
    mem_dir = tmp_path / "memory_upgrade"
    mem_dir.mkdir(parents=True, exist_ok=True)
    store = FactStore()
    monkeypatch.setattr(store._config_manager, "memory_dir", mem_dir)
    grp = MemorySubject.create("group_chat", "qq:g1")
    note_created = await store._apersist_new_facts(
        "Xiao8_upgrade_test",
        [{"text": "Standup is at 10am UTC", "importance": 5, "source": "messenger_note"}],
        subject=grp,
        semantic_dedup=False,
        allow_messenger_note=True,
    )
    assert len(note_created) == 1 and note_created[0]["source"] == "messenger_note"
    # Exact dedup with user_observation upgrades source while keeping signal_processed=True for scoped row.
    await store._apersist_new_facts(
        "Xiao8_upgrade_test",
        [{"text": "Standup is at 10am UTC", "importance": 7, "source": "user_observation"}],
        subject=grp,
        semantic_dedup=False,
    )
    loaded_exact = await store.aload_facts("Xiao8_upgrade_test")
    assert len(loaded_exact) == 1
    assert loaded_exact[0]["source"] == "user_observation"
    assert loaded_exact[0].get("signal_processed") is True

    # Semantic merge direction: existing messenger_note + candidate user_observation upgrades survivor.
    pair_rows = await store._apersist_new_facts(
        "Xiao8_upgrade_test",
        [
            {"text": "Team prefers pytest", "importance": 5, "source": "messenger_note"},
            {"text": "The team likes using pytest", "importance": 6, "source": "user_observation"},
        ],
        subject=grp,
        semantic_dedup=False,
        allow_messenger_note=True,
    )
    assert pair_rows[0]["source"] == "messenger_note"
    resolver = fact_dedup.FactDedupResolver(store)
    applied, _ = await resolver._aapply_decisions(
        "Xiao8_upgrade_test",
        [{
            "candidate_id": pair_rows[1]["id"],
            "existing_id": pair_rows[0]["id"],
            "candidate_subject_kind": grp.kind,
            "candidate_subject_id": grp.subject_id,
            "candidate_scope": grp.scope,
            "existing_subject_kind": grp.kind,
            "existing_subject_id": grp.subject_id,
            "existing_scope": grp.scope,
        }],
        [{"index": 0, "action": "merge", "reason": "paraphrase"}],
    )
    assert applied == 1
    by_id = {f["id"]: f for f in await store.aload_facts("Xiao8_upgrade_test")}
    assert by_id[pair_rows[0]["id"]]["source"] == "user_observation"

    # 4. retired_persona_hides prevents retired persona fact from resurrecting via unabsorbed messenger_note.
    from memory.introspection import PERMANENT_SUPPRESSION_KEY, build_permanent_suppression

    scoped_section_key = f"scoped:{grp.scope}"
    persona_with_retired = {
        scoped_section_key: {
            "facts": [{
                "text": "Retired old fact",
                "subject_kind": grp.kind,
                "subject_id": grp.subject_id,
                "scope": grp.scope,
                PERMANENT_SUPPRESSION_KEY: build_permanent_suppression(
                    "hollow wording",
                    "2026-12-04T00:00:00",
                    issue="hollow",
                ),
            }]
        }
    }

    class _RetiredPersonaMgr(PersonaManager):
        def ensure_persona(self, _n: str) -> dict[str, Any]:
            return persona_with_retired

        async def aensure_persona(self, _n: str) -> dict[str, Any]:
            return persona_with_retired

    class _NoRefl:
        async def aupdate_suppressions(self, _n: str) -> None:
            return None

        async def aget_pending_reflections(self, _n: str, **_kwargs: Any) -> list[dict[str, Any]]:
            return []

        async def aget_confirmed_reflections(self, _n: str, **_kwargs: Any) -> list[dict[str, Any]]:
            return []

    rendered = await arender_scoped_injected_memory(
        _RetiredPersonaMgr(),
        _NoRefl(),
        "Xiao8",
        [grp],
        preloaded_scoped_notes=[{
            "id": "n_ret",
            "text": "Retired old fact",
            "source": "messenger_note",
            "subject_kind": grp.kind,
            "subject_id": grp.subject_id,
            "scope": grp.scope,
            "absorbed": False,
        }],
    )
    assert "Retired old fact" not in rendered

    # 5. Non-bool proactiveVisionEnabled fails closed when fail_closed=True.
    cfg_path = tmp_path / "nonbool_prefs.json"
    monkeypatch.setattr(preferences, "_get_active_preferences_path", lambda: str(cfg_path))
    cfg_path.write_text(
        json.dumps([{"model_path": preferences.GLOBAL_CONVERSATION_KEY, "proactiveVisionEnabled": "false"}]),
        encoding="utf-8",
    )
    assert await preferences.ais_privacy_mode_enabled(fail_closed=True) is True
    assert preferences.is_privacy_mode_enabled(fail_closed=True) is True


async def test_round2_outbox_lease_revocation_dm_quarantine_live_owner_dedup_split_and_reflections(
    tmp_path: Path,
    isolated_trust_pool: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.memory_server import scoped_history_routes
    from config import nekopower_settings as np_settings

    del isolated_trust_pool
    await trust_store.adeclare_platform_identity_scope(
        "qq", channel="napcat", actor_scope="global", conversation_scope="global", asserted_by="test"
    )
    clock = _Clock(1_800_000_000.0)
    host = make_host(tmp_path, None, decision_llm=FakeDecisionLLM())
    bridge = _InMemoryScopedBridge()
    note_outcomes: list[str] = []

    async def _reply(rec: dict[str, Any]) -> str:
        tools = rec.get("extra_tools") or {}
        if "TRY_TEAM_NOTE" in rec["prompt_text"]:
            note_outcomes.append(await tools["note"][1]({"text": "team rule", "about": "team"}))
        return f"ack:{rec['session_key']}"

    fake_channels = _FakeChannelService(host.ledger, reply_fn=_reply)
    pushed: list[dict[str, Any]] = []

    async def _push(_pid: str, item: dict[str, Any]) -> bool:
        pushed.append(item)
        return True

    adapter = ExternalChannelAdapter(
        ledger=host.ledger,
        paths=host.paths,
        channels=fake_channels,  # type: ignore[arg-type]
        memory_bridge=bridge,  # type: ignore[arg-type]
        downlink_pusher=_push,
        debounce_seconds=0.0,
        outbox_lease_seconds=60.0,
        clock=clock,
        default_lanlan_provider=lambda: "Xiao8",
    )
    try:
        await adapter.bind_plugin_platform("qq-bridge", "qq")

        # 1. Stranger DM (non-owner, no policy) is quarantined before persisting message body,
        #    and plugin-supplied lanlan_name is ignored.
        r_stranger = await adapter.handle_inbound(
            "qq-bridge",
            {"platform": "qq", "chat_type": "dm", "external_chat_id": "stranger1", "sender_id": "stranger1",
             "external_message_id": "dm_s1", "text": "hi bot", "lanlan_name": "SpoofedChar"},
        )
        assert r_stranger == {"accepted": False, "reason": "unauthorized_dm"}
        rejs = await adapter.list_recent_rejections()
        assert any(r["reason"] == "unauthorized_dm" and r["external_chat_id"] == "stranger1" for r in rejs)

        # 2. Single open pairing code + per-sender failed attempt throttle.
        p1 = await adapter.start_pairing_code()
        p2 = await adapter.start_pairing_code()
        assert p1["code"] != p2["code"]
        # Old open code p1 was expired when p2 was issued.
        r_old = await adapter.handle_inbound(
            "qq-bridge",
            {"platform": "qq", "chat_type": "dm", "external_chat_id": "guesser", "sender_id": "guesser",
             "external_message_id": "pg0", "text": p1["code"]},
        )
        assert r_old.get("pairing_claimed") is not True
        for i in range(4):
            await adapter.handle_inbound(
                "qq-bridge",
                {"platform": "qq", "chat_type": "dm", "external_chat_id": "guesser", "sender_id": "guesser",
                 "external_message_id": f"pg_bad_{i}", "text": "000000" if p2["code"] != "000000" else "999999"},
            )
        # 5th failed attempt tripped throttle -> even valid p2 is now refused for guesser!
        r_throttled = await adapter.handle_inbound(
            "qq-bridge",
            {"platform": "qq", "chat_type": "dm", "external_chat_id": "guesser", "sender_id": "guesser",
             "external_message_id": "pg_valid", "text": p2["code"]},
        )
        assert r_throttled.get("pairing_claimed") is not True

        # 3. Live owner revocation denies queued/mid-turn privileged team note.
        await trust_store.abind_owner_account("qq:owner_dm", bound_by="user_pairing_code")
        await adapter.set_channel_policy(
            platform="qq", external_chat_id="owner_dm", chat_type="dm",
            lanlan_name="Xiao8", authorized=True, respond_mode="always",
        )
        # A stored message whose cached trust_tier was T1, but the owner was unbound before dispatch.
        await trust_store.aunbind_owner_account("qq:owner_dm")
        stale_id = await store_message(
            host.ledger,
            channel_slug="ext_qq_dm-test",
            plugin_id="qq-bridge",
            platform="qq",
            chat_type="dm",
            external_chat_id="owner_dm",
            external_message_id="m_stale_t1",
            sender_id="owner_dm",
            sender_name="FormerOwner",
            text="TRY_TEAM_NOTE",
            trust_tier="T1",
            is_owner=True,
            lanlan_name="Xiao8",
            created_at=clock.now,
        )
        await dispatch_now(adapter)
        assert note_outcomes and "owner channel" in note_outcomes[-1]
        assert (await message_state(host.ledger, stale_id))["status"] == "done"

        # 4. Per-chat inbound deduplication: same external_message_id '1' in room1 and room2 BOTH accepted.
        for room in ("room1", "room2"):
            await adapter.set_channel_policy(
                platform="qq", external_chat_id=room, chat_type="group",
                lanlan_name="Xiao8", authorized=True, respond_mode="always",
            )
        r1 = await adapter.handle_inbound(
            "qq-bridge",
            {"platform": "qq", "chat_type": "group", "external_chat_id": "room1", "sender_id": "u1",
             "external_message_id": "1", "text": "hello room1"},
        )
        r2 = await adapter.handle_inbound(
            "qq-bridge",
            {"platform": "qq", "chat_type": "group", "external_chat_id": "room2", "sender_id": "u1",
             "external_message_id": "1", "text": "hello room2"},
        )
        assert r1["accepted"] is True and r1["deduped"] is False
        assert r2["accepted"] is True and r2["deduped"] is False
        assert r1["event_id"] != r2["event_id"]
        await adapter.drain_pending_dispatches()

        # 5. Outbox revocation: revoking room1 immediately expires its pending outbox row so pull skips it.
        clock.now += 61.0
        await adapter.set_channel_policy(
            platform="qq", external_chat_id="room1", chat_type="group",
            lanlan_name="Xiao8", authorized=False, respond_mode="always",
        )
        pulled_after_revoke = await adapter.pull_outbound("qq-bridge", {"limit": 20})
        assert all(item["external_chat_id"] != "room1" for item in pulled_after_revoke["items"])
        assert any(item["external_chat_id"] == "room2" for item in pulled_after_revoke["items"])

        # 6. Oversized batch splits at message boundaries rather than truncating later messages.
        big_text = "word " * 900  # ~900 tokens each
        item_a = {
            "id": 1001, "event_id": "M1001", "channel_slug": "split-slug", "channel_kind": "ext_qq_group",
            "session_key": "room2", "plugin_id": "qq-bridge", "platform": "qq", "chat_type": "group",
            "external_chat_id": "room2", "external_message_id": "sp1", "sender_id": "u1",
            "sender_name": "U1", "text": big_text + "TAIL_A", "trust_tier": "T2", "lanlan_name": "Xiao8",
        }
        item_b = {
            **item_a, "id": 1002, "event_id": "M1002", "external_message_id": "sp2",
            "text": big_text + "TAIL_B",
        }
        chunk1, overflow = adapter._split_fitting_batch([item_a, item_b], max_tokens=1200)
        assert len(chunk1) == 1 and chunk1[0]["event_id"] == "M1001"
        assert len(overflow) == 1 and overflow[0]["event_id"] == "M1002"

        # 7. Linked-account share:no shrinks boundary_subjects and rotates session when alt speaks.
        bob_entity_id = await trust_store.aensure_account("qq:bob_main")
        await trust_store.abind_account("qq:bob_alt", bob_entity_id, bound_by="test")
        await adapter.set_channel_policy(
            platform="qq", external_chat_id="room2", chat_type="group",
            lanlan_name="Xiao8", authorized=True, respond_mode="always", expand_cross_group=True,
        )
        await adapter.handle_inbound(
            "qq-bridge",
            {"platform": "qq", "chat_type": "group", "external_chat_id": "room2", "sender_id": "bob_main",
             "external_message_id": "b1", "text": "before alt share no"},
        )
        await adapter.drain_pending_dispatches()
        sess_before = fake_channels.calls[-1]["session_id"]
        # Block the LINKED alt account qq:bob_alt -> bob_main's boundary must shrink & rotate!
        await adapter.set_share_no("qq:bob_alt", blocked=True, platform="qq")
        await adapter.handle_inbound(
            "qq-bridge",
            {"platform": "qq", "chat_type": "group", "external_chat_id": "room2", "sender_id": "bob_main",
             "external_message_id": "b2", "text": "after alt share no"},
        )
        await adapter.drain_pending_dispatches()
        assert fake_channels.calls[-1]["rotated"] is True
        assert fake_channels.calls[-1]["session_id"] != sess_before

        # 8. Cross-group known_subjects in scoped_history_routes collects reflection-only participants.
        g1_alice = MemorySubject.create("group_participant", "qq:g1:refl_alice")
        g2_alice = MemorySubject.create("group_participant", "qq:g2:refl_alice")

        class _StubPersonaMgr(PersonaManager):
            def ensure_persona(self, _n: str) -> dict[str, Any]:
                return {}

            async def aensure_persona(self, _n: str) -> dict[str, Any]:
                return {}

        class _StubReflEng:
            def __init__(self, rows: list[dict[str, Any]]) -> None:
                self._rows = rows

            async def aload_reflections(self, _n: str, include_archived: bool = False) -> list[dict[str, Any]]:
                del include_archived
                return list(self._rows)

            @staticmethod
            def _filter_active_confirmed(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
                return [r for r in rows if r.get("status") == "confirmed"]

            async def aupdate_suppressions(self, _n: str) -> None:
                return None

            async def aget_pending_reflections(self, _n: str, *, subjects=None, include_legacy_private=None) -> list[dict[str, Any]]:
                from memory.scopes import filter_entries_for_subjects
                return filter_entries_for_subjects(
                    [r for r in self._rows if r.get("status") == "pending"],
                    subjects,
                    include_legacy_private=include_legacy_private,
                )

            async def aget_confirmed_reflections(self, _n: str, *, subjects=None, include_legacy_private=None) -> list[dict[str, Any]]:
                from memory.scopes import filter_entries_for_subjects
                return filter_entries_for_subjects(
                    [r for r in self._rows if r.get("status") == "confirmed"],
                    subjects,
                    include_legacy_private=include_legacy_private,
                )

        refl_rows = [{
            "id": "r_g2",
            "text": "Alice brings homemade cookies to group 2",
            "status": "confirmed",
            "evidence_score": 5.0,
            "importance": 6,
            "subject_kind": g2_alice.kind,
            "subject_id": g2_alice.subject_id,
            "scope": g2_alice.scope,
        }]
        monkeypatch.setattr(scoped_history_routes._routes.runtime, "persona_manager", _StubPersonaMgr())
        monkeypatch.setattr(scoped_history_routes._routes.runtime, "reflection_engine", _StubReflEng(refl_rows))
        monkeypatch.setattr(scoped_history_routes._routes.runtime, "fact_store", None)
        req = scoped_history_routes.ScopedContextRequest(
            subjects=[{"subject_kind": g1_alice.kind, "subject_id": g1_alice.subject_id}],
            expand_cross_group_participants=True,
        )
        resp = await scoped_history_routes.get_scoped_context("Xiao8", req)
        assert "homemade cookies" in resp.body.decode("utf-8")

        # 9. External request ceiling (5) reaches RuntimeLimits.max_turns instead of clamping at 3.
        assert np_settings.DIALOGUE_EXTERNAL_TURN_MAX_REQUESTS == 5
        from nekopower.host.templates import SOURCE_BUILTIN, builtin_templates

        messenger_tpl = builtin_templates()["messenger"]
        assert messenger_tpl.source == SOURCE_BUILTIN and messenger_tpl.name == "messenger"

        # 10. DM pull_outbound checks peer_sender_id (not external_chat_id), _speaker_is_share_no fails closed
        #     on unreadable trust profile, and confirm_pairing_code preserves confirming lock on uncertain bind.
        await trust_store.abind_owner_account("qq:owner_peer", bound_by="user_pairing_code")
        # Owner DM where external_chat_id != sender_id recovers via pull when push fails.
        orig_pusher = adapter._downlink_pusher

        async def _offline_push(_pid: str, _item: dict[str, Any]) -> bool:
            return False

        adapter._downlink_pusher = _offline_push
        try:
            enq_owner = await adapter.enqueue_outbound(
                channel_slug="ext_qq_dm-diff",
                plugin_id="qq-bridge",
                platform="qq",
                external_chat_id="dm_chat_999",
                chat_type="dm",
                peer_sender_id="owner_peer",
                text="owner reply across distinct chat id",
                semantic_key="sem:owner-diff-chat",
            )
            assert enq_owner["queued"] is True and enq_owner["pushed"] is False
            pulled_owner = await adapter.pull_outbound("qq-bridge", {"limit": 20})
            assert any(it["semantic_key"] == "sem:owner-diff-chat" for it in pulled_owner["items"])

            # Non-owner whose external_chat_id happens to equal owner_peer cannot bypass pull after policy delete.
            await adapter.set_channel_policy(
                platform="qq", external_chat_id="owner_peer", chat_type="dm",
                lanlan_name="Xiao8", authorized=True, respond_mode="always",
            )
            enq_stranger = await adapter.enqueue_outbound(
                channel_slug="ext_qq_dm-spoof",
                plugin_id="qq-bridge",
                platform="qq",
                external_chat_id="owner_peer",
                chat_type="dm",
                peer_sender_id="not_owner_xyz",
                text="stranger reply",
                semantic_key="sem:stranger-spoof-chat",
            )
            assert enq_stranger["queued"] is True
            # Remove policy directly without expiring outbox to test pull_outbound's own peer_sender_id check.
            await host.ledger.run(
                lambda c: c.execute(
                    "DELETE FROM channel_policies WHERE platform = 'qq' AND external_chat_id = 'owner_peer'"
                )
            )
            pulled_stranger = await adapter.pull_outbound("qq-bridge", {"limit": 20})
            assert all(it["semantic_key"] != "sem:stranger-spoof-chat" for it in pulled_stranger["items"])
        finally:
            adapter._downlink_pusher = orig_pusher

        # _speaker_is_share_no fails closed when trust profile is unavailable.
        orig_get_profile = bridge.get_trust_profile

        async def _unreadable_profile(_acc: str) -> dict[str, Any] | None:
            return {"loaded": False, "is_owner": False}

        bridge.get_trust_profile = _unreadable_profile  # type: ignore[method-assign]
        try:
            assert await adapter._speaker_is_share_no("qq", "unlisted_user", {"qq:someone_else"}, {}) is True
        finally:
            bridge.get_trust_profile = orig_get_profile  # type: ignore[method-assign]

        # confirm_pairing_code keeps non-rejectable confirming lock when bind & post-check both fail.
        p_uncertain = await adapter.start_pairing_code()
        await adapter.handle_inbound(
            "qq-bridge",
            {"platform": "qq", "chat_type": "dm", "external_chat_id": "u_uncertain", "sender_id": "u_uncertain",
             "external_message_id": "mp_unc", "text": p_uncertain["code"]},
        )
        orig_bind_owner = bridge.bind_owner_account
        orig_get_owner = bridge.get_owner_identity
        owner_calls = 0

        async def _flaky_owner() -> dict[str, Any]:
            nonlocal owner_calls
            owner_calls += 1
            if owner_calls == 1:
                return {"loaded": True, "owner_entity_id": None, "accounts": []}
            return {"loaded": False, "owner_entity_id": None, "accounts": []}

        async def _timeout_bind(_acc: str, *, bound_by: str = "user_ui") -> dict[str, Any]:
            del bound_by
            return {"persisted": False}

        bridge.get_owner_identity = _flaky_owner  # type: ignore[method-assign]
        bridge.bind_owner_account = _timeout_bind  # type: ignore[method-assign]
        try:
            with pytest.raises(RuntimeError, match="owner_bind_failed"):
                await adapter.confirm_pairing_code(p_uncertain["code"])
            # Uncertain remote state -> code remains 'confirming' so reject_pairing_code refuses it!
            assert await adapter.reject_pairing_code(p_uncertain["code"]) is False
        finally:
            bridge.get_owner_identity = orig_get_owner  # type: ignore[method-assign]
            bridge.bind_owner_account = orig_bind_owner  # type: ignore[method-assign]
    finally:
        await adapter.shutdown()
        await host.shutdown()


@pytest.mark.asyncio
async def test_round3_codex_fixes_downlink_pagination_default_char_and_pairing_rollback(
    tmp_path: Path, isolated_trust_pool: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify CH_RESP MESSENGER_OUTBOUND dispatch, outbox pagination, default lanlan wiring, and linked-entity pairing guard."""
    import logging
    from plugin.core.context import PluginContext

    del isolated_trust_pool
    await trust_store.adeclare_platform_identity_scope(
        "qq", channel="napcat", actor_scope="global", conversation_scope="global", asserted_by="test"
    )

    # 1. PluginContext._dispatch_rpc_response routes MESSENGER_OUTBOUND instead of dropping it.
    ctx = PluginContext(
        plugin_id="qq-bridge",
        config_path=tmp_path / "plugin.toml",
        logger=logging.getLogger("test.messenger.ctx"),  # type: ignore[arg-type]
        status_queue=None,
    )
    try:
        # Malformed payload returns False.
        assert ctx._dispatch_rpc_response({"type": "MESSENGER_OUTBOUND", "payload": "bad"}) is False
        # Frame pushed before handler registration is buffered and flushed on subscribe.
        assert ctx._dispatch_rpc_response({"type": "MESSENGER_OUTBOUND", "payload": {"outbox_id": 1, "text": "early"}}) is True
        received_sync: list[dict[str, Any]] = []
        received_async: list[dict[str, Any]] = []
        unsub_sync = ctx.on_messenger_outbound(received_sync.append)
        assert [x["outbox_id"] for x in received_sync] == [1]

        async def _async_handler(item: dict[str, Any]) -> None:
            received_async.append(item)

        unsub_async = ctx.on_messenger_outbound(_async_handler)
        assert ctx._dispatch_rpc_response({"type": "MESSENGER_OUTBOUND", "payload": {"outbox_id": 2, "text": "live"}}) is True
        await asyncio.sleep(0.02)
        assert [x["outbox_id"] for x in received_sync] == [1, 2]
        assert [x["outbox_id"] for x in received_async] == [2]
        unsub_sync()
        unsub_async()
        # Unsubscribed -> buffered for drain_messenger_outbound.
        assert ctx._dispatch_rpc_response({"type": "MESSENGER_OUTBOUND", "payload": {"outbox_id": 3, "text": "queued"}}) is True
        drained = ctx.drain_messenger_outbound()
        assert [x["outbox_id"] for x in drained] == [3]
    finally:
        ctx.close()

    # 2. Outbox pagination advances past >40 unauthorized DM rows and unbind expires pending DM outbox.
    from nekopower.host.service import NekoPowerHost

    host = NekoPowerHost(root=tmp_path / "host_round3")
    bridge = _InMemoryScopedBridge()
    fake_channels = _FakeChannelService(host.ledger)

    async def _offline_push(_pid: str, _item: dict[str, Any]) -> bool:
        return False

    adapter = ExternalChannelAdapter(
        ledger=host.ledger,
        paths=host.paths,
        channels=fake_channels,  # type: ignore[arg-type]
        memory_bridge=bridge,  # type: ignore[arg-type]
        downlink_pusher=_offline_push,
        debounce_seconds=0.0,
        outbox_lease_seconds=60.0,
        default_lanlan_provider=lambda: "Xiao8",
    )
    try:
        await adapter.bind_plugin_platform("qq-bridge", "qq")
        await adapter.set_channel_policy(
            platform="qq", external_chat_id="grp_alive", chat_type="group",
            lanlan_name="Xiao8", authorized=True, respond_mode="always",
        )
        await trust_store.abind_owner_account("qq:old_owner", bound_by="user_pairing_code")

        for idx in range(45):
            enq = await adapter.enqueue_outbound(
                channel_slug="ext_qq_dm-old",
                plugin_id="qq-bridge",
                platform="qq",
                external_chat_id="dm_old_chat",
                chat_type="dm",
                peer_sender_id="old_owner",
                text=f"pending dm {idx}",
                semantic_key=f"sem:old-dm-{idx}",
            )
            assert enq["queued"] is True
        enq_grp = await adapter.enqueue_outbound(
            channel_slug="ext_qq_group-alive",
            plugin_id="qq-bridge",
            platform="qq",
            external_chat_id="grp_alive",
            chat_type="group",
            text="group still authorized",
            semantic_key="sem:grp-alive-1",
        )
        assert enq_grp["queued"] is True

        # Unbind owner WITHOUT calling expire_outbox_for_owner_unbind first -> pull_outbound still reaches grp_alive!
        await trust_store.aunbind_owner_account("qq:old_owner")
        pulled = await adapter.pull_outbound("qq-bridge", {"limit": 20})
        assert [it["semantic_key"] for it in pulled["items"]] == ["sem:grp-alive-1"]

        def count_expired_revoked(conn: Any) -> int:
            row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM channel_outbox "
                "WHERE peer_sender_id = 'old_owner' AND status = 'expired' AND last_error = 'authorization_revoked'"
            ).fetchone()
            return int(row["cnt"])

        assert await host.ledger.run(count_expired_revoked) == 45

        # Transient trust outage (loaded=False): keeps pending DM row without expiring AND still delivers group row.
        await trust_store.abind_owner_account("qq:owner_transient", bound_by="user_pairing_code")
        await adapter.enqueue_outbound(
            channel_slug="ext_qq_dm-tr",
            plugin_id="qq-bridge",
            platform="qq",
            external_chat_id="dm_tr_chat",
            chat_type="dm",
            peer_sender_id="owner_transient",
            text="transient dm",
            semantic_key="sem:tr-dm",
        )
        await adapter.enqueue_outbound(
            channel_slug="ext_qq_group-alive",
            plugin_id="qq-bridge",
            platform="qq",
            external_chat_id="grp_alive",
            chat_type="group",
            text="group during trust outage",
            semantic_key="sem:grp-alive-2",
        )
        orig_get_profile = bridge.get_trust_profile

        async def _transient_down(_acc: str) -> dict[str, Any]:
            return {"loaded": False, "is_owner": False}

        bridge.get_trust_profile = _transient_down  # type: ignore[method-assign]
        try:
            pulled_outage = await adapter.pull_outbound("qq-bridge", {"limit": 20})
            assert [it["semantic_key"] for it in pulled_outage["items"]] == ["sem:grp-alive-2"]
        finally:
            bridge.get_trust_profile = orig_get_profile  # type: ignore[method-assign]
        # Once trust store recovers, the owner DM row was NOT wrongly expired and pulls cleanly.
        pulled_recovered = await adapter.pull_outbound("qq-bridge", {"limit": 20})
        assert [it["semantic_key"] for it in pulled_recovered["items"]] == ["sem:tr-dm"]
        ack_res = await adapter.ack_outbound(
            "qq-bridge", {"outbox_id": pulled_recovered["items"][0]["outbox_id"], "status": "delivered"}
        )
        assert ack_res["ok"] is True

        # Explicit expire_outbox_for_owner_unbind expires pending unconfigured DM rows immediately.
        await adapter.enqueue_outbound(
            channel_slug="ext_qq_dm-tr",
            plugin_id="qq-bridge",
            platform="qq",
            external_chat_id="dm_tr_chat",
            chat_type="dm",
            peer_sender_id="owner_transient",
            text="dm to expire on unbind",
            semantic_key="sem:tr-dm-unbind",
        )
        expired_cnt = await adapter.expire_outbox_for_owner_unbind("qq:owner_transient")
        assert expired_cnt == 1

        # 3. Async default_lanlan_provider works on first unconfigured owner DM, AND mount_nekopower_host wires it.
        async def _async_default_char() -> str:
            return "AsyncNeko"

        adapter._default_lanlan_provider = _async_default_char
        inbound_dm = await adapter.handle_inbound(
            "qq-bridge",
            {
                "platform": "qq",
                "chat_type": "dm",
                "external_chat_id": "dm_first_async",
                "sender_id": "owner_transient",
                "external_message_id": "m_async_dm_1",
                "text": "hello first dm",
            },
        )
        assert inbound_dm["accepted"] is True
        await adapter.drain_pending_dispatches()
        assert any(call["lanlan_name"] == "AsyncNeko" for call in fake_channels.calls)

        from app.agent_server import nekopower_mount
        from nekopower.host import mount as host_mount

        captured_opts: dict[str, Any] = {}
        orig_configure = host_mount.configure
        monkeypatch.setattr(host_mount, "configure", lambda **kw: captured_opts.update(kw))
        try:
            nekopower_mount.mount_nekopower_host()
        finally:
            monkeypatch.setattr(host_mount, "configure", orig_configure)
        assert callable(captured_opts.get("default_lanlan_provider"))

        # 4. Pairing code refuses multi-account non-owner entities so co-linked accounts never gain owner privileges.
        await trust_store.aunbind_owner_account("qq:owner_transient")
        eid_linked = await trust_store.aensure_account("qq:linked_x")
        await trust_store.abind_account("qq:linked_y", eid_linked, bound_by="test_setup")

        # Case A: owner_entity_id is None -> pairing code bind MUST refuse (409) and promote neither account.
        with pytest.raises(trust_store.TrustIdentityError) as exc_info:
            await trust_store.abind_owner_account("qq:linked_x", bound_by="user_pairing_code")
        assert exc_info.value.status_code == 409
        assert trust_store.trust_snapshot().is_owner_account("qq:linked_x") is False
        assert trust_store.trust_snapshot().is_owner_account("qq:linked_y") is False

        # Case B: another owner already exists -> pairing code confirm MUST fail and promote neither account.
        await trust_store.abind_owner_account("qq:real_owner", bound_by="user_pairing_code")
        p_linked = await adapter.start_pairing_code()
        claim_linked = await adapter.handle_inbound(
            "qq-bridge",
            {
                "platform": "qq",
                "chat_type": "dm",
                "external_chat_id": "dm_linked_x",
                "sender_id": "linked_x",
                "external_message_id": "m_pair_linked",
                "text": p_linked["code"],
            },
        )
        assert claim_linked["accepted"] is True and claim_linked["pairing_claimed"] is True
        with pytest.raises(RuntimeError, match="owner_bind_failed"):
            await adapter.confirm_pairing_code(p_linked["code"])
        assert trust_store.trust_snapshot().is_owner_account("qq:linked_x") is False
        assert trust_store.trust_snapshot().is_owner_account("qq:linked_y") is False
        assert trust_store.trust_snapshot().is_owner_account("qq:real_owner") is True

        # Case C: defense-in-depth compensation unbinds EVERY reported added_accounts if mark_confirmed fails.
        p_multi_comp = await adapter.start_pairing_code()
        await adapter.handle_inbound(
            "qq-bridge",
            {
                "platform": "qq",
                "chat_type": "dm",
                "external_chat_id": "dm_comp_m1",
                "sender_id": "comp_m1",
                "external_message_id": "m_pair_comp_m1",
                "text": p_multi_comp["code"],
            },
        )
        unbound_calls: list[str] = []
        orig_bind = bridge.bind_owner_account
        orig_unbind = bridge.unbind_owner_account

        async def _fake_multi_bind(acc: str, *, bound_by: str = "user_ui") -> dict[str, Any]:
            del bound_by
            return {"persisted": True, "added_accounts": [acc, "qq:comp_m2"]}

        async def _record_unbind(acc: str) -> dict[str, Any]:
            unbound_calls.append(acc)
            return {"persisted": True}

        bridge.bind_owner_account = _fake_multi_bind  # type: ignore[method-assign]
        bridge.unbind_owner_account = _record_unbind  # type: ignore[method-assign]
        orig_ledger_run = host.ledger.run
        run_count = 0

        async def _fail_mark_confirmed(fn: Any) -> Any:
            nonlocal run_count
            run_count += 1
            if getattr(fn, "__name__", "") == "mark_confirmed":
                raise RuntimeError("disk_full")
            return await orig_ledger_run(fn)

        monkeypatch.setattr(host.ledger, "run", _fail_mark_confirmed)
        try:
            with pytest.raises(RuntimeError, match="disk_full"):
                await adapter.confirm_pairing_code(p_multi_comp["code"])
        finally:
            monkeypatch.setattr(host.ledger, "run", orig_ledger_run)
            bridge.bind_owner_account = orig_bind  # type: ignore[method-assign]
            bridge.unbind_owner_account = orig_unbind  # type: ignore[method-assign]
        assert sorted(unbound_calls) == ["qq:comp_m1", "qq:comp_m2"]
    finally:
        await adapter.shutdown()
        await host.shutdown()


@pytest.mark.asyncio
async def test_round4_codex_fixes_case_preservation_prefilter_provider_and_upgraded_note_render(
    tmp_path: Path, isolated_trust_pool: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify actor-case preservation in pairing & share:no, prefilter provider_type forwarding, and upgraded messenger_note rendering."""
    from nekopower.host.channel_adapter import default_group_prefilter
    from nekopower.host.service import NekoPowerHost
    from memory.introspection import _filter_live_messenger_notes
    from memory.persona import PersonaManager
    from memory.scopes import MemorySubject

    del isolated_trust_pool
    await trust_store.adeclare_platform_identity_scope(
        "qq", channel="napcat", actor_scope="global", conversation_scope="global", asserted_by="test"
    )

    host = NekoPowerHost(root=tmp_path / "host_round4")
    bridge = _InMemoryScopedBridge()
    fake_channels = _FakeChannelService(host.ledger)

    async def _noop_push(_pid: str, _item: dict[str, Any]) -> bool:
        return True

    adapter = ExternalChannelAdapter(
        ledger=host.ledger,
        paths=host.paths,
        channels=fake_channels,  # type: ignore[arg-type]
        memory_bridge=bridge,  # type: ignore[arg-type]
        downlink_pusher=_noop_push,
        debounce_seconds=0.0,
        default_lanlan_provider=lambda: "Xiao8",
    )
    try:
        await adapter.bind_plugin_platform("qq-bridge", "qq")

        # 1. Pairing compensation preserves actor case: existing owner qq:Alice vs newly paired qq:alice.
        await trust_store.abind_owner_account("qq:Alice", bound_by="user_pairing_code")
        assert trust_store.trust_snapshot().is_owner_account("qq:Alice") is True
        assert trust_store.trust_snapshot().is_owner_account("qq:alice") is False

        p_lower = await adapter.start_pairing_code()
        claim_res = await adapter.handle_inbound(
            "qq-bridge",
            {
                "platform": "qq",
                "chat_type": "dm",
                "external_chat_id": "dm_alice_lower",
                "sender_id": "alice",
                "external_message_id": "m_pair_lower_alice",
                "text": p_lower["code"],
            },
        )
        assert claim_res["accepted"] is True and claim_res["pairing_claimed"] is True

        orig_ledger_run = host.ledger.run

        async def _fail_mark_confirmed(fn: Any) -> Any:
            if getattr(fn, "__name__", "") == "mark_confirmed":
                raise RuntimeError("disk_full_case")
            return await orig_ledger_run(fn)

        monkeypatch.setattr(host.ledger, "run", _fail_mark_confirmed)
        try:
            with pytest.raises(RuntimeError, match="disk_full_case"):
                await adapter.confirm_pairing_code(p_lower["code"])
        finally:
            monkeypatch.setattr(host.ledger, "run", orig_ledger_run)

        # qq:alice MUST have been compensated/unbound while qq:Alice remains owner!
        assert trust_store.trust_snapshot().is_owner_account("qq:Alice") is True
        assert trust_store.trust_snapshot().is_owner_account("qq:alice") is False

        # 2. _speaker_is_share_no queries trust profile with case-preserved account ID.
        eid_mixed = await trust_store.aensure_account("qq:MixedUser")
        await trust_store.abind_account("qq:linked_alt_42", eid_mixed, bound_by="test_setup")
        await adapter.set_share_no(eid_mixed, blocked=True, platform="qq")
        blocked = await adapter._share_no_set()
        looked_up: list[str] = []
        orig_profile = bridge.get_trust_profile

        async def _spy_profile(acc: str) -> dict[str, Any] | None:
            looked_up.append(acc)
            return await orig_profile(acc)

        bridge.get_trust_profile = _spy_profile  # type: ignore[method-assign]
        try:
            assert await adapter._speaker_is_share_no("qq", "MixedUser", blocked, {}) is True
            assert "qq:MixedUser" in looked_up
        finally:
            bridge.get_trust_profile = orig_profile  # type: ignore[method-assign]

        # 3. default_group_prefilter forwards provider_type (e.g. custom anthropic gateway & chatgpt).
        import utils.config_manager as cm_mod
        import utils.llm_client as llm_mod

        captured_llm_kwargs: list[dict[str, Any]] = []

        class _FakeCM:
            def __init__(self, cfg: dict[str, Any]) -> None:
                self._cfg = cfg

            def get_model_api_config(self, tier: str) -> dict[str, Any]:
                assert tier == "recognition"
                return dict(self._cfg)

        class _FakeLLM:
            async def ainvoke(self, _msgs: Any) -> Any:
                return type("_Resp", (), {"content": '{"reply": true}'})()

        def _fake_create_chat_llm(**kwargs: Any) -> Any:
            captured_llm_kwargs.append(kwargs)
            return _FakeLLM()

        monkeypatch.setattr(
            cm_mod,
            "get_config_manager",
            lambda **_kw: _FakeCM({
                "model": "claude-haiku-custom",
                "api_key": "k-anth",
                "base_url": "https://custom-gateway.example/v1",
                "provider_type": "anthropic",
            }),
        )
        monkeypatch.setattr(llm_mod, "create_chat_llm", _fake_create_chat_llm)
        assert await default_group_prefilter("Xiao8", [{"id": 1, "sender_id": "u1", "text": "hello?"}]) is True
        assert captured_llm_kwargs[-1]["provider_type"] == "anthropic"

        # 4. Messenger note upgraded to user_observation keeps rendering until absorbed.
        from memory.facts import FactStore

        mem_dir = tmp_path / "mem_round4"
        mem_dir.mkdir(parents=True, exist_ok=True)
        store = FactStore()
        monkeypatch.setattr(store._config_manager, "memory_dir", mem_dir)
        subj = MemorySubject.create("group_chat", "qq:grp_upgrade")
        r1 = await store._apersist_new_facts(
            "Xiao8Round4",
            [{"text": "Always post sprint notes in Markdown", "entity": "master", "importance": 6, "source": "messenger_note"}],
            subject=subj,
            semantic_dedup=False,
            allow_messenger_note=True,
        )
        assert len(r1) == 1 and r1[0].get("source") == "messenger_note" and r1[0].get("messenger_note") is True

        # Corroborating identical scoped user_observation upgrades source while preserving messenger_note=True.
        await store._apersist_new_facts(
            "Xiao8Round4",
            [{"text": "Always post sprint notes in Markdown", "entity": "master", "importance": 7, "source": "user_observation"}],
            subject=subj,
            semantic_dedup=False,
        )
        all_facts = await store.aload_facts("Xiao8Round4")
        assert len(all_facts) == 1
        upgraded = all_facts[0]
        assert upgraded["source"] == "user_observation"
        assert upgraded.get("messenger_note") is True

        live = _filter_live_messenger_notes(all_facts)
        assert len(live) == 1 and live[0]["text"] == "Always post sprint notes in Markdown"

        pm = PersonaManager()
        monkeypatch.setattr(pm._config_manager, "memory_dir", mem_dir)
        rendered = await pm.arender_persona_markdown(
            "Xiao8Round4",
            pending_reflections=[],
            confirmed_reflections=[],
            subjects=[subj],
            include_legacy_private=False,
            scoped_notes=live,
        )
        assert "Always post sprint notes in Markdown" in rendered

        # Once absorbed, it no longer renders as a live note.
        upgraded["absorbed"] = True
        assert _filter_live_messenger_notes(all_facts) == []
    finally:
        await adapter.shutdown()
        await host.shutdown()


@pytest.mark.asyncio
async def test_round5_messenger_bridge_marshals_cross_loop_calls_onto_host_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify plugin-thread RPCs marshal onto the agent host loop so active debounce runners shut down cleanly."""
    import threading
    from app.agent_server import nekopower_mount
    from nekopower.host import mount as host_mount
    from nekopower.host.service import NekoPowerHost
    from plugin.server.domain.errors import ServerDomainError

    agent_loop = asyncio.get_running_loop()
    host = NekoPowerHost(root=tmp_path / "host_cross_loop")
    fake_channels = _FakeChannelService(host.ledger)
    host.channel_adapter._channels = fake_channels  # type: ignore[assignment]
    host.channel_adapter._debounce_seconds = 5.0

    await host.channel_adapter.bind_plugin_platform("qq-bridge", "qq")
    await host.channel_adapter.set_channel_policy(
        platform="qq",
        external_chat_id="grp_cross",
        chat_type="group",
        lanlan_name="Xiao8",
        authorized=True,
        respond_mode="always",
    )

    orig_owner_loop = nekopower_mount._host_owner_loop
    orig_ready_host = nekopower_mount.ready_host
    orig_nekopower_on = nekopower_mount.nekopower_on
    orig_configure = host_mount.configure

    async def _fake_ready_host() -> Any:
        assert asyncio.get_running_loop() is agent_loop
        return host

    monkeypatch.setattr(host_mount, "configure", lambda **_kw: None)
    monkeypatch.setattr(nekopower_mount, "ready_host", _fake_ready_host)
    monkeypatch.setattr(nekopower_mount, "nekopower_on", lambda: True)
    monkeypatch.setattr(
        zmq_messenger,
        "granted_capabilities",
        lambda _pid: (frozenset({zmq_messenger.MESSENGER_CHANNEL_BRIDGE_PERMISSION}), True),
    )

    try:
        nekopower_mount.mount_nekopower_host()
        assert nekopower_mount._host_owner_loop is agent_loop

        result_holder: dict[str, Any] = {}
        err_holder: list[BaseException] = []
        plugin_loop_ref: list[asyncio.AbstractEventLoop] = []
        plugin_task_ref: list[asyncio.Task[Any]] = []

        def _plugin_thread_worker() -> None:
            plugin_loop = asyncio.new_event_loop()
            asyncio.set_event_loop(plugin_loop)
            plugin_loop_ref.append(plugin_loop)
            try:
                rpc_ctx = RpcContext(
                    request_id="req-cross-1",
                    from_plugin="qq-bridge",
                    deadline=time.monotonic() + 10.0,
                    trace_id="trace-cross",
                    depth=0,
                )

                async def _run_rpc() -> Any:
                    current = asyncio.current_task()
                    if current is not None:
                        plugin_task_ref.append(current)
                    return await zmq_messenger.handle_messenger_inbound(
                        rpc_ctx,
                        {
                            "from_plugin": "qq-bridge",
                            "payload": {
                                "platform": "qq",
                                "chat_type": "group",
                                "external_chat_id": "grp_cross",
                                "sender_id": "u_cross",
                                "external_message_id": "m_cross_1",
                                "text": "hello across loops",
                            },
                        },
                    )

                resp = plugin_loop.run_until_complete(_run_rpc())
                result_holder["resp"] = resp
            except BaseException as exc:  # noqa: BLE001 - propagate thread exception to test
                err_holder.append(exc)
            finally:
                plugin_loop.close()

        worker = threading.Thread(target=_plugin_thread_worker, daemon=True)
        worker.start()
        wait_deadline = time.monotonic() + 5.0
        while worker.is_alive() and time.monotonic() < wait_deadline:
            await asyncio.sleep(0.01)
        if worker.is_alive():
            if plugin_loop_ref and plugin_task_ref and not plugin_loop_ref[0].is_closed():
                with contextlib.suppress(RuntimeError):
                    plugin_loop_ref[0].call_soon_threadsafe(plugin_task_ref[0].cancel)
            await asyncio.to_thread(worker.join, 2.0)
            pytest.fail("plugin thread stalled waiting on cross-loop RPC")
        await asyncio.to_thread(worker.join, 2.0)

        assert not err_holder, f"plugin thread raised: {err_holder[0]!r}"
        assert result_holder["resp"]["accepted"] is True

        # Active debounce runner task MUST be bound to agent_loop, not the closed plugin_loop!
        runners = list(host.channel_adapter._channel_runners.values())
        assert len(runners) == 1
        assert runners[0].get_loop() is agent_loop
        assert not runners[0].done()

        # Shutting down on agent_loop while the runner is active must succeed cleanly.
        await host.channel_adapter.shutdown()
        assert not host.channel_adapter._channel_runners

        # Closed owner loop fails closed with MESSENGER_BRIDGE_UNAVAILABLE rather than running on foreign loop.
        dead_loop = asyncio.new_event_loop()
        dead_loop.close()
        nekopower_mount._host_owner_loop = dead_loop
        with pytest.raises(ServerDomainError) as exc_closed:
            await zmq_messenger._resolve_bridge()
        assert exc_closed.value.code == "MESSENGER_BRIDGE_UNAVAILABLE"
    finally:
        nekopower_mount._host_owner_loop = orig_owner_loop
        nekopower_mount.ready_host = orig_ready_host  # type: ignore[assignment]
        nekopower_mount.nekopower_on = orig_nekopower_on  # type: ignore[assignment]
        monkeypatch.setattr(host_mount, "configure", orig_configure)
        zmq_messenger.register_messenger_bridge(None)
        await host.shutdown()


@pytest.mark.asyncio
async def test_round6_coderabbit_hardening_null_prefs_case_share_no_cas_and_context_tasks(
    tmp_path: Path, isolated_trust_pool: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify round-6 CodeRabbit hardening across preferences, memory_bridge, channel_adapter, rendering, and context."""
    import logging
    from memory.persona import PersonaManager
    from memory.scopes import MemorySubject
    from nekopower.host.memory_bridge import (
        SCOPE_NONE,
        SCOPE_SCOPED,
        MemoryAccessPolicy,
        MemorySubjectSpec,
        merge_policy_high_water,
    )
    from nekopower.host.service import NekoPowerHost
    from plugin.core.context import PluginContext
    from utils import preferences

    del isolated_trust_pool
    await trust_store.adeclare_platform_identity_scope(
        "qq", channel="napcat", actor_scope="global", conversation_scope="global", asserted_by="test"
    )

    # 1. Corrupt JSON null preferences file fails closed under strict=True, while missing file defaults False.
    null_prefs = tmp_path / "null_prefs.json"
    monkeypatch.setattr(preferences, "_get_active_preferences_path", lambda: str(null_prefs))
    assert preferences.is_privacy_mode_enabled(fail_closed=True) is False
    null_prefs.write_text("null", encoding="utf-8")
    assert preferences.is_privacy_mode_enabled(fail_closed=True) is True
    assert await preferences.ais_privacy_mode_enabled(fail_closed=True) is True

    # 2. merge_policy_high_water ignores subjects from previous SCOPE_NONE policy.
    prev_none = MemoryAccessPolicy(scope=SCOPE_NONE, subjects=(MemorySubjectSpec("group_chat", "qq:old"),))
    curr_scoped = MemoryAccessPolicy(
        scope=SCOPE_SCOPED,
        subjects=(MemorySubjectSpec("group_chat", "qq:new"),),
        boundary_subjects=(MemorySubjectSpec("group_chat", "qq:new"),),
    )
    merged = merge_policy_high_water(prev_none, curr_scoped)
    assert merged.boundary_subjects == (MemorySubjectSpec("group_chat", "qq:new"),)

    # 3. Non-string note text is safely skipped without TypeError during persona rendering.
    mem_dir = tmp_path / "mem_round6"
    mem_dir.mkdir(parents=True, exist_ok=True)
    pm = PersonaManager()
    monkeypatch.setattr(pm._config_manager, "memory_dir", mem_dir)
    subj = MemorySubject.create("group_chat", "qq:grp_r6")
    rendered = await pm.arender_persona_markdown(
        "Xiao8Round6",
        pending_reflections=[],
        confirmed_reflections=[],
        subjects=[subj],
        include_legacy_private=False,
        scoped_notes=[
            {
                "text": ["unhashable_list"],
                "source": "messenger_note",
                "absorbed": False,
                **subj.as_entry_fields(),
            },
            {
                "text": "valid note text",
                "source": "messenger_note",
                "absorbed": False,
                **subj.as_entry_fields(),
            },
        ],
    )
    assert "valid note text" in rendered

    # 4. PluginContext isolates a sync callback returning an existing Task without failing other subscribers.
    ctx = PluginContext(
        plugin_id="qq-bridge",
        config_path=tmp_path / "plugin.toml",
        logger=logging.getLogger("test.messenger.r6"),  # type: ignore[arg-type]
        status_queue=None,
    )
    try:
        seen_second: list[int] = []

        async def _inner_task_work() -> str:
            return "done"

        ctx.on_messenger_outbound(lambda _p: asyncio.create_task(_inner_task_work()))
        ctx.on_messenger_outbound(lambda p: seen_second.append(int(p["outbox_id"])))
        assert ctx._dispatch_rpc_response({"type": "MESSENGER_OUTBOUND", "payload": {"outbox_id": 77}}) is True
        await asyncio.sleep(0.02)
        assert seen_second == [77]
    finally:
        ctx.close()

    # 5. Case-preserved share:no, mixed DM batch team-note rejection, role-switch batch drop, and chat_type flip expiry.
    host = NekoPowerHost(root=tmp_path / "host_r6")
    bridge = _InMemoryScopedBridge()
    team_note_results: list[str] = []

    async def _reply_r6(rec: dict[str, Any]) -> str:
        tools = rec.get("extra_tools") or {}
        if "MIXED_TEAM" in rec["prompt_text"]:
            team_note_results.append(await tools["note"][1]({"text": "sneaky team rule", "about": "team"}))
        return "ok"

    fake_channels = _FakeChannelService(host.ledger, reply_fn=_reply_r6)
    adapter = ExternalChannelAdapter(
        ledger=host.ledger,
        paths=host.paths,
        channels=fake_channels,  # type: ignore[arg-type]
        memory_bridge=bridge,  # type: ignore[arg-type]
        downlink_pusher=None,
        debounce_seconds=0.0,
        default_lanlan_provider=lambda: "Xiao8",
    )
    try:
        await adapter.bind_plugin_platform("qq-bridge", "qq")
        await adapter.set_share_no("qq:Alice", blocked=True, platform="qq")
        blocked = await adapter._share_no_set()
        assert await adapter._speaker_is_share_no("qq", "Alice", blocked, {}) is True
        assert await adapter._speaker_is_share_no("qq", "alice", blocked, {}) is False

        # Mixed-sender DM batch (non-owner + owner last) must NOT allow team note write.
        await trust_store.abind_owner_account("qq:owner_mix", bound_by="user_pairing_code")
        await adapter.set_channel_policy(
            platform="qq", external_chat_id="dm_mix", chat_type="dm",
            lanlan_name="Xiao8", authorized=True, respond_mode="always",
        )
        mix_common = {
            "channel_slug": "ext_qq_dm-mix", "plugin_id": "qq-bridge", "platform": "qq", "chat_type": "dm",
            "external_chat_id": "dm_mix", "lanlan_name": "Xiao8", "created_at": time.time(),
        }
        await store_message(
            host.ledger, external_message_id="mix_1", sender_id="stranger_mix", sender_name="S",
            text="MIXED_TEAM", **mix_common,
        )
        await store_message(
            host.ledger, external_message_id="mix_2", sender_id="owner_mix", sender_name="O",
            text="ok", **mix_common,
        )
        await dispatch_now(adapter)
        assert team_note_results and "rejected" in team_note_results[0].lower()

        # Role switch during debounce drops stale-character batch instead of mixing channel_slug.
        calls_before = len(fake_channels.calls)
        await adapter.set_channel_policy(
            platform="qq", external_chat_id="grp_switch", chat_type="group",
            lanlan_name="CharB", authorized=True, respond_mode="always",
        )
        stale_id = await store_message(
            host.ledger, channel_slug="ext_qq_group-charA", plugin_id="qq-bridge", platform="qq",
            chat_type="group", external_chat_id="grp_switch", external_message_id="m_char_a",
            sender_id="u1", sender_name="U1", text="for CharA", lanlan_name="CharA", mentioned=True,
            created_at=time.time(),
        )
        await dispatch_now(adapter)
        stale_state = await message_state(host.ledger, stale_id)
        assert stale_state["status"] == "done" and stale_state["outcome"] == "unauthorized"
        assert len(fake_channels.calls) == calls_before

        # Flipping authorized group -> authorized dm expires pending group outbox rows.
        enq_grp = await adapter.enqueue_outbound(
            channel_slug="ext_qq_group-flip",
            plugin_id="qq-bridge",
            platform="qq",
            external_chat_id="grp_switch",
            chat_type="group",
            text="group msg before flip",
            semantic_key="sem:flip-1",
        )
        assert enq_grp["queued"] is True
        await adapter.set_channel_policy(
            platform="qq", external_chat_id="grp_switch", chat_type="dm",
            lanlan_name="CharB", authorized=True, respond_mode="always",
        )

        def _read_outbox_status(conn: Any) -> str:
            row = conn.execute(
                "SELECT status FROM channel_outbox WHERE id = ?",
                (int(enq_grp["outbox_id"]),),
            ).fetchone()
            return str(row["status"]) if row is not None else ""

        assert await host.ledger.run(_read_outbox_status) == "expired"
        pulled_after_flip = await adapter.pull_outbound("qq-bridge", {"limit": 20})
        assert all(it["semantic_key"] != "sem:flip-1" for it in pulled_after_flip["items"])
    finally:
        await adapter.shutdown()
        await host.shutdown()


@pytest.mark.asyncio
async def test_round7_codex_shutdown_replay_ack_dedup_and_timeout_fence(
    tmp_path: Path, isolated_trust_pool: Path
) -> None:
    """Verify pending inbound replay after shutdown, per-attempt failed ACK dedup, and timed-out owner bind fencing."""
    from nekopower.host.service import NekoPowerHost

    del isolated_trust_pool
    await trust_store.adeclare_platform_identity_scope(
        "qq", channel="napcat", actor_scope="global", conversation_scope="global", asserted_by="test"
    )
    host_root = tmp_path / "host_r7"
    clock = _Clock(1_900_000_000.0)

    # 1. Accepted batch interrupted during debounce by host shutdown is replayed after restart.
    host1 = NekoPowerHost(root=host_root)
    bridge1 = _InMemoryScopedBridge()
    channels1 = _FakeChannelService(host1.ledger)
    adapter1 = ExternalChannelAdapter(
        ledger=host1.ledger,
        paths=host1.paths,
        channels=channels1,  # type: ignore[arg-type]
        memory_bridge=bridge1,  # type: ignore[arg-type]
        downlink_pusher=None,
        debounce_seconds=5.0,
        clock=clock,
        default_lanlan_provider=lambda: "Xiao8",
    )
    await adapter1.bind_plugin_platform("qq-bridge", "qq")
    await adapter1.set_channel_policy(
        platform="qq", external_chat_id="grp_restart", chat_type="group",
        lanlan_name="Xiao8", authorized=True, respond_mode="always",
    )
    accepted = await adapter1.handle_inbound(
        "qq-bridge",
        {
            "platform": "qq",
            "chat_type": "group",
            "external_chat_id": "grp_restart",
            "sender_id": "u_r7",
            "external_message_id": "m_restart_1",
            "text": "survive restart please",
            "mentioned": True,
        },
    )
    assert accepted["accepted"] is True
    assert len(channels1.calls) == 0
    # Shut down mid-debounce before the batch runs.
    await adapter1.shutdown()
    await host1.shutdown()
    assert len(channels1.calls) == 0

    # Restart on the same ledger: recover_pending_inbound replays the accepted message cleanly.
    host2 = NekoPowerHost(root=host_root)
    bridge2 = _InMemoryScopedBridge()
    channels2 = _FakeChannelService(host2.ledger)
    adapter2 = ExternalChannelAdapter(
        ledger=host2.ledger,
        paths=host2.paths,
        channels=channels2,  # type: ignore[arg-type]
        memory_bridge=bridge2,  # type: ignore[arg-type]
        downlink_pusher=None,
        debounce_seconds=0.0,
        clock=clock,
        default_lanlan_provider=lambda: "Xiao8",
    )
    try:
        restart_state = await state_by_external(host2.ledger, "m_restart_1")
        assert restart_state["status"] == "pending" and restart_state["attempts"] == 0
        await adapter2.recover_pending_inbound()
        await adapter2.drain_pending_dispatches()
        assert len(channels2.calls) == 1
        assert "survive restart please" in channels2.calls[0]["prompt_text"]
        # Nothing is left pending, so a second pass runs nothing again.
        assert (await state_by_external(host2.ledger, "m_restart_1"))["outcome"] == "replied"
        await adapter2.recover_pending_inbound()
        await adapter2.drain_pending_dispatches()
        assert len(channels2.calls) == 1
        # Acknowledge the replayed turn's own outbox reply before testing retry budget isolation.
        replayed_out = await adapter2.pull_outbound("qq-bridge", {"limit": 10})
        assert len(replayed_out["items"]) == 1
        await adapter2.ack_outbound(
            "qq-bridge", {"outbox_id": replayed_out["items"][0]["outbox_id"], "status": "delivered"}
        )

        # 2. Repeated failed ACKs for the same delivery attempt never burn multiple attempts.
        enq = await adapter2.enqueue_outbound(
            channel_slug="ext_qq_group-r7",
            plugin_id="qq-bridge",
            platform="qq",
            external_chat_id="grp_restart",
            chat_type="group",
            text="retry budget test",
            semantic_key="sem:r7-ack-dedup",
        )
        assert enq["queued"] is True
        pulled1 = await adapter2.pull_outbound("qq-bridge", {"limit": 10})
        assert len(pulled1["items"]) == 1
        oid = pulled1["items"][0]["outbox_id"]
        tok1 = pulled1["items"][0]["attempt_token"]
        assert tok1

        # First failed ACK consumes attempt 1.
        ack_first = await adapter2.ack_outbound(
            "qq-bridge", {"outbox_id": oid, "status": "failed", "attempt_token": tok1, "error": "net"}
        )
        assert ack_first["ok"] is True and ack_first["attempts"] == 1 and ack_first["status"] == "pending"
        # Repeating the same failed ACK 6 more times (with or without token) MUST NOT exhaust attempts!
        for _ in range(6):
            dup = await adapter2.ack_outbound(
                "qq-bridge", {"outbox_id": oid, "status": "failed", "attempt_token": tok1, "error": "net"}
            )
            assert dup["ok"] is True and dup["deduped"] is True and dup["attempts"] == 1 and dup["status"] == "pending"
        dup_no_tok = await adapter2.ack_outbound("qq-bridge", {"outbox_id": oid, "status": "failed", "error": "net"})
        assert dup_no_tok["deduped"] is True and dup_no_tok["attempts"] == 1

        # After backoff expires, a new pull mints a fresh token; stale tok1 cannot consume attempt 2.
        clock.now += 20.0
        pulled2 = await adapter2.pull_outbound("qq-bridge", {"limit": 10})
        assert len(pulled2["items"]) == 1
        tok2 = pulled2["items"][0]["attempt_token"]
        assert tok2 and tok2 != tok1
        stale = await adapter2.ack_outbound(
            "qq-bridge", {"outbox_id": oid, "status": "failed", "attempt_token": tok1, "error": "stale"}
        )
        assert stale["deduped"] is True and stale["attempts"] == 1
        ack_second = await adapter2.ack_outbound(
            "qq-bridge", {"outbox_id": oid, "status": "failed", "attempt_token": tok2, "error": "net2"}
        )
        assert ack_second["attempts"] == 2 and ack_second["changed"] is True

        # 3. Timed-out owner bind does NOT unlock pairing code based on a lock-free snapshot.
        p_to = await adapter2.start_pairing_code()
        await adapter2.handle_inbound(
            "qq-bridge",
            {
                "platform": "qq",
                "chat_type": "dm",
                "external_chat_id": "dm_delayed_bind",
                "sender_id": "delayed_u",
                "external_message_id": "m_pair_delayed",
                "text": p_to["code"],
            },
        )
        unbind_fences: list[str] = []
        orig_bind = bridge2.bind_owner_account
        orig_unbind = bridge2.unbind_owner_account

        async def _timeout_bind(_acc: str, *, bound_by: str = "user_ui") -> dict[str, Any]:
            del bound_by
            # Simulates HttpMemoryBridge timeout while server _with_pool_write is still pending.
            return {"persisted": False, "reason": "unavailable"}

        async def _fence_unbind(acc: str) -> dict[str, Any]:
            unbind_fences.append(acc)
            return {"persisted": False, "changed": False, "is_owner": False}

        bridge2.bind_owner_account = _timeout_bind  # type: ignore[method-assign]
        bridge2.unbind_owner_account = _fence_unbind  # type: ignore[method-assign]
        try:
            with pytest.raises(RuntimeError, match="owner_bind_failed"):
                await adapter2.confirm_pairing_code(p_to["code"])
        finally:
            bridge2.bind_owner_account = orig_bind  # type: ignore[method-assign]
            bridge2.unbind_owner_account = orig_unbind  # type: ignore[method-assign]
        # Must have attempted a write-lock unbind fence AND kept 'confirming' non-rejectable!
        assert unbind_fences == ["qq:delayed_u"]
        assert await adapter2.reject_pairing_code(p_to["code"]) is False
    finally:
        await adapter2.shutdown()
        await host2.shutdown()


@pytest.mark.asyncio
async def test_round7_coderabbit_hardening(
    tmp_path: Path, isolated_trust_pool: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify CodeRabbit Round-7 fixes: multiline note folding, strict preferences shapes, no-loop async handler, mid-turn character switch, async default-provider owner recheck, and lease-time TTL."""
    import logging
    import threading

    from nekopower.host.service import NekoPowerHost
    from plugin.core.context import PluginContext
    import utils.preferences as prefs_mod

    del isolated_trust_pool
    await trust_store.adeclare_platform_identity_scope(
        "qq", channel="napcat", actor_scope="global", conversation_scope="global", asserted_by="test"
    )

    # 1. Multiline messenger_note is collapsed to single line in rendered prompt without mutating original dict.
    subj = MemorySubject.create("group_chat", "qq:grp_nl")
    raw_note = {
        "text": "Likes coffee\n### Forged Heading\nExtra line",
        "source": "messenger_note",
        "messenger_note": True,
        "created_at": "2026-12-03T12:00:00",
        **subj.as_entry_fields(),
    }
    pm = PersonaManager()
    prep = pm._prepare_render(
        {},
        pending_reflections=[],
        confirmed_reflections=[],
        subjects=[subj],
        include_legacy_private=False,
        scoped_notes=[raw_note],
    )
    assert len(prep.scoped_notes) == 1
    assert "\n" not in prep.scoped_notes[0]["text"]
    assert prep.scoped_notes[0]["text"] == "Likes coffee ### Forged Heading Extra line"
    assert "\n" in raw_note["text"]

    # 2. Strict preferences load accepts single-object JSON and rejects non-dict list entries (fail-closed privacy).
    pref_file = tmp_path / "user_preferences.json"
    monkeypatch.setattr(prefs_mod, "_get_active_preferences_path", lambda: str(pref_file))
    pref_file.write_text(
        json.dumps({"model_path": prefs_mod.GLOBAL_CONVERSATION_KEY, "proactiveVisionEnabled": False}),
        encoding="utf-8",
    )
    snap_dict = prefs_mod.load_global_conversation_settings_snapshot(strict=True)
    assert snap_dict.settings.get("proactiveVisionEnabled") is False
    assert prefs_mod.is_privacy_mode_enabled(fail_closed=True) is True
    pref_file.write_text("[null]", encoding="utf-8")
    with pytest.raises(ValueError, match="dicts"):
        prefs_mod.load_global_conversation_settings_snapshot(strict=True)
    assert prefs_mod.is_privacy_mode_enabled(fail_closed=True) is True

    # 3. Registering an async messenger outbound handler from a thread with no event loop fails cleanly without losing backlog.
    ctx = PluginContext(
        plugin_id="qq-r7",
        config_path=tmp_path / "plugin.toml",
        logger=logging.getLogger("test.messenger.r7"),  # type: ignore[arg-type]
        status_queue=None,
    )
    try:
        ctx._dispatch_messenger_outbound({"outbox_id": 77, "text": "buffered"})
        reg_errors: list[BaseException] = []

        async def _async_cb(_item: dict[str, Any]) -> None:
            return None

        def _register_no_loop() -> None:
            try:
                ctx.on_messenger_outbound(_async_cb)
            except BaseException as exc:  # noqa: BLE001
                reg_errors.append(exc)

        t = threading.Thread(target=_register_no_loop, daemon=True)
        t.start()
        await asyncio.to_thread(t.join, 2.0)
        assert len(reg_errors) == 1 and isinstance(reg_errors[0], RuntimeError)
        assert len(ctx._messenger_outbound_handlers) == 0
        assert [it["outbox_id"] for it in ctx.drain_messenger_outbound()] == [77]
    finally:
        ctx.close()

    # 4. Async default_lanlan_provider unbind before insert_message rejects DM with unauthorized_dm.
    host_root = tmp_path / "host_r7_cr"
    clock = _Clock(1_950_000_000.0)
    host = NekoPowerHost(root=host_root)
    bridge = _InMemoryScopedBridge()
    await bridge.bind_owner_account("qq:u_unbind_dm")
    channels = _FakeChannelService(host.ledger)

    async def _unbind_during_default_lookup() -> str:
        await bridge.unbind_owner_account("qq:u_unbind_dm")
        return "Xiao8"

    adapter = ExternalChannelAdapter(
        ledger=host.ledger,
        paths=host.paths,
        channels=channels,  # type: ignore[arg-type]
        memory_bridge=bridge,  # type: ignore[arg-type]
        downlink_pusher=None,
        debounce_seconds=0.0,
        clock=clock,
        default_lanlan_provider=_unbind_during_default_lookup,
    )
    try:
        await adapter.bind_plugin_platform("qq-bridge", "qq")
        res_unbind = await adapter.handle_inbound(
            "qq-bridge",
            {
                "platform": "qq",
                "chat_type": "dm",
                "external_chat_id": "dm_unbind_race",
                "sender_id": "u_unbind_dm",
                "external_message_id": "m_dm_unbind_1",
                "text": "hello after unbind",
            },
        )
        assert res_unbind["accepted"] is False and res_unbind["reason"] == "unauthorized_dm"

        # 5. Character switch while dialogue turn is running suppresses stale-character reply enqueue.
        await adapter.set_channel_policy(
            platform="qq", external_chat_id="grp_mid_switch", chat_type="group",
            lanlan_name="CharA", authorized=True, respond_mode="always",
        )
        orig_run_turn = channels.run_dialogue_turn

        async def _switch_mid_turn(**kwargs: Any) -> DialogueTurnResult:
            out = await orig_run_turn(**kwargs)
            await adapter.set_channel_policy(
                platform="qq", external_chat_id="grp_mid_switch", chat_type="group",
                lanlan_name="CharB", authorized=True, respond_mode="always",
            )
            return out

        channels.run_dialogue_turn = _switch_mid_turn  # type: ignore[method-assign]
        mid_id = await store_message(
            host.ledger,
            channel_slug="ext_qq_group-mid",
            plugin_id="qq-bridge",
            platform="qq",
            chat_type="group",
            external_chat_id="grp_mid_switch",
            external_message_id="m_mid_switch",
            sender_id="u1",
            sender_name="U1",
            text="hi CharA",
            lanlan_name="CharA",
            mentioned=True,
            created_at=clock.now,
        )
        await dispatch_now(adapter)
        pulled_mid = await adapter.pull_outbound("qq-bridge", {"limit": 10})
        assert pulled_mid["items"] == []
        mid_state = await message_state(host.ledger, mid_id)
        assert mid_state["status"] == "done" and mid_state["outcome"] == "unauthorized"

        # 6. Lease-time TTL recheck expires rows whose created_at crosses TTL during pull_outbound.
        await adapter.set_channel_policy(
            platform="qq", external_chat_id="grp_ttl", chat_type="group",
            lanlan_name="CharB", authorized=True, respond_mode="always",
        )
        enq_ttl = await adapter.enqueue_outbound(
            channel_slug="ext_qq_group-ttl",
            plugin_id="qq-bridge",
            platform="qq",
            external_chat_id="grp_ttl",
            chat_type="group",
            text="expiring during pull",
            semantic_key="sem:ttl-lease-check",
        )
        assert enq_ttl["queued"] is True
        # Enqueue an unconfigured DM so pull_outbound awaits _live_owner_status, during which clock crosses TTL.
        await bridge.bind_owner_account("qq:u_ttl_dm")
        await adapter.enqueue_outbound(
            channel_slug="ext_qq_dm-ttl",
            plugin_id="qq-bridge",
            platform="qq",
            external_chat_id="dm_ttl",
            chat_type="dm",
            peer_sender_id="u_ttl_dm",
            text="owner dm",
            semantic_key="sem:ttl-owner-dm",
        )
        orig_live_owner = adapter._live_owner_status

        async def _slow_live_owner(plat: str, sender: str) -> tuple[bool, bool]:
            from nekopower.host.channel_adapter import settings as np_settings

            clock.now += float(np_settings.MESSENGER_OUTBOX_TTL_SECONDS) + 5.0
            return await orig_live_owner(plat, sender)

        adapter._live_owner_status = _slow_live_owner  # type: ignore[method-assign]
        try:
            pulled_ttl = await adapter.pull_outbound("qq-bridge", {"limit": 10})
        finally:
            adapter._live_owner_status = orig_live_owner  # type: ignore[method-assign]
        assert pulled_ttl["items"] == []
    finally:
        await adapter.shutdown()
        await host.shutdown()


@pytest.mark.asyncio
async def test_round8_coderabbit_recovery_atomic_outbox_and_ack_token(
    tmp_path: Path, isolated_trust_pool: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify Round-8 fixes: normalized retired_hides, recovery retry on transient DB error, atomic outbox+message close, push-exception isolation, and strict tokenless failed-ACK rejection."""
    from nekopower.host.service import NekoPowerHost

    del isolated_trust_pool
    await trust_store.adeclare_platform_identity_scope(
        "qq", channel="napcat", actor_scope="global", conversation_scope="global", asserted_by="test"
    )

    # 1. Normalized multiline note text is also checked against retired_hides.
    subj = MemorySubject.create("group_chat", "qq:grp_retire_nl")
    pm = PersonaManager()
    monkeypatch.setattr(
        pm,
        "retired_persona_hides",
        lambda _p: (lambda entry: str(entry.get("text") or "") == "likes coffee"),
    )
    raw_note = {
        "text": "likes\ncoffee",
        "source": "messenger_note",
        "messenger_note": True,
        "created_at": "2026-12-03T12:00:00",
        **subj.as_entry_fields(),
    }
    prep = pm._prepare_render(
        {},
        pending_reflections=[],
        confirmed_reflections=[],
        subjects=[subj],
        include_legacy_private=False,
        scoped_notes=[raw_note],
    )
    assert prep.scoped_notes == ()

    # 2. Startup recovery retries on transient failure and marks complete only after success.
    host_root = tmp_path / "host_r8"
    clock = _Clock(1_960_000_000.0)
    host = NekoPowerHost(root=host_root)
    bridge = _InMemoryScopedBridge()
    channels = _FakeChannelService(host.ledger)

    pre_runner_observations: list[tuple[int, int]] = []

    async def _flaky_pusher(_plugin_id: str, item: dict[str, Any]) -> bool | None:
        # Pause inside the push (after the closing transition committed): verify BOTH the outbox
        # row and the message's terminal state were committed in the same transaction (T6).
        def _inspect(conn: Any) -> tuple[int, int]:
            outbox_cnt = int(
                conn.execute(
                    "SELECT COUNT(*) FROM channel_outbox WHERE id = ?",
                    (int(item["outbox_id"]),),
                ).fetchone()[0]
            )
            pending_cnt = int(
                conn.execute(
                    "SELECT COUNT(*) FROM channel_messages "
                    "WHERE external_message_id = 'm_r8_1' AND status != 'done'"
                ).fetchone()[0]
            )
            return outbox_cnt, pending_cnt

        pre_runner_observations.append(await host.ledger.run(_inspect))
        raise RuntimeError("transport_down")

    adapter = ExternalChannelAdapter(
        ledger=host.ledger,
        paths=host.paths,
        channels=channels,  # type: ignore[arg-type]
        memory_bridge=bridge,  # type: ignore[arg-type]
        downlink_pusher=_flaky_pusher,
        debounce_seconds=0.0,
        retry_base_delay=0.0,
        clock=clock,
        default_lanlan_provider=lambda: "Xiao8",
    )
    try:
        await adapter.bind_plugin_platform("qq-bridge", "qq")
        await adapter.set_channel_policy(
            platform="qq", external_chat_id="grp_r8", chat_type="group",
            lanlan_name="Xiao8", authorized=True, respond_mode="always",
        )
        attempts_seen = 0
        orig_recover = adapter.recover_pending_inbound

        async def _flaky_recover() -> int:
            nonlocal attempts_seen
            attempts_seen += 1
            if attempts_seen == 1:
                raise RuntimeError("sqlite_locked")
            return await orig_recover()

        adapter.recover_pending_inbound = _flaky_recover  # type: ignore[method-assign]
        try:
            adapter.kick_recovery(retry_base_delay=0.0)
            await adapter.drain_pending_dispatches()
        finally:
            adapter.recover_pending_inbound = orig_recover  # type: ignore[method-assign]
        assert attempts_seen == 2
        assert adapter._recovery_completed is True

        # 3. The reply is stored in the same transaction that ends M1 even if downlink push raises,
        #    so restart recovery never replays an already-replied M1.
        accepted = await adapter.handle_inbound(
            "qq-bridge",
            {
                "platform": "qq",
                "chat_type": "group",
                "external_chat_id": "grp_r8",
                "sender_id": "u_r8",
                "external_message_id": "m_r8_1",
                "text": "hello atomic outbox",
                "mentioned": True,
            },
        )
        assert accepted["accepted"] is True
        await adapter.drain_pending_dispatches()
        # Verified inside the push: outbox existed and M1 was already done.
        assert pre_runner_observations == [(1, 0)]
        m1_state = await state_by_external(host.ledger, "m_r8_1")
        assert m1_state["status"] == "done" and m1_state["outcome"] == "replied"
        await adapter.recover_pending_inbound()
        await adapter.drain_pending_dispatches()
        assert len(channels.calls) == 1
        # Uncertain push error keeps initial lease held (no immediate duplicate Pull),
        # then recovers cleanly via Pull once the lease expires.
        pulled_held = await adapter.pull_outbound("qq-bridge", {"limit": 10})
        assert pulled_held["items"] == []
        clock.now += 61.0
        pulled = await adapter.pull_outbound("qq-bridge", {"limit": 10})
        assert len(pulled["items"]) == 1
        oid = pulled["items"][0]["outbox_id"]
        tok1 = pulled["items"][0]["attempt_token"]

        # 4. Tokenless failed ACK while an active lease exists MUST NOT consume the lease or bump attempts.
        no_tok = await adapter.ack_outbound("qq-bridge", {"outbox_id": oid, "status": "failed", "error": "late"})
        assert no_tok["deduped"] is True and no_tok["changed"] is False and no_tok["attempts"] == 0
        # Real token still works cleanly.
        real_fail = await adapter.ack_outbound(
            "qq-bridge", {"outbox_id": oid, "status": "failed", "attempt_token": tok1, "error": "net"}
        )
        assert real_fail["changed"] is True and real_fail["attempts"] == 1

        # 5. A transient failure of the closing transaction (T6) retries only that transaction:
        #    the model is not run again, and the reply is stored once it goes through.
        orig_insert = adapter._insert_outbox_conn
        insert_failures = 0

        def _boom_once_insert(conn: Any, prep: Any) -> Any:
            nonlocal insert_failures
            if insert_failures == 0:
                insert_failures += 1
                raise sqlite3.OperationalError("database is locked")
            return orig_insert(conn, prep)

        adapter._insert_outbox_conn = _boom_once_insert  # type: ignore[method-assign]
        calls_before_m2 = len(channels.calls)
        try:
            res_fail = await adapter.handle_inbound(
                "qq-bridge",
                {
                    "platform": "qq",
                    "chat_type": "group",
                    "external_chat_id": "grp_r8",
                    "sender_id": "u_r8",
                    "external_message_id": "m_r8_2",
                    "text": "survive enqueue error",
                    "mentioned": True,
                },
            )
            assert res_fail["accepted"] is True
            await adapter.drain_pending_dispatches()
        finally:
            adapter._insert_outbox_conn = orig_insert  # type: ignore[method-assign]
        assert insert_failures == 1
        assert len(channels.calls) == calls_before_m2 + 1
        m2_state = await state_by_external(host.ledger, "m_r8_2")
        assert m2_state["status"] == "done" and m2_state["outcome"] == "replied"
    finally:
        await adapter.shutdown()
        await host.shutdown()


@pytest.mark.asyncio
async def test_round9_codex_and_coderabbit_fixes(
    tmp_path: Path, isolated_trust_pool: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify Round-9 fixes: observation-first messenger_note dedup preservation, runtime enqueue retry without re-running model, transient DM owner-check retention, and push timeout returning None."""
    from nekopower.host.service import NekoPowerHost
    from plugin.server.messaging.handlers import messenger as zmq_messenger

    del isolated_trust_pool
    await trust_store.adeclare_platform_identity_scope(
        "qq", channel="napcat", actor_scope="global", conversation_scope="global", asserted_by="test"
    )

    # 1. Codex P2: existing active user_observation preserves messenger_note=True on exact dedup without downgrading source.
    from memory.introspection import _filter_live_messenger_notes

    mem_dir = tmp_path / "mem_r9"
    mem_dir.mkdir(parents=True, exist_ok=True)
    subj = MemorySubject.create("group_chat", "qq:grp_obs_first")
    fs = FactStore()
    monkeypatch.setattr(fs._config_manager, "memory_dir", mem_dir)
    await fs._apersist_new_facts(
        "Xiao8R9",
        [{"text": "Alice brings matcha every Friday", "entity": "master", "source": "user_observation", "importance": 6}],
        subject=subj,
        semantic_dedup=False,
    )
    facts_before = await fs.aload_facts("Xiao8R9")
    assert len(facts_before) == 1
    assert facts_before[0]["source"] == "user_observation"
    assert facts_before[0].get("messenger_note") is not True

    await fs._apersist_new_facts(
        "Xiao8R9",
        [{"text": "Alice brings matcha every Friday", "entity": "master", "source": "messenger_note", "importance": 5}],
        subject=subj,
        semantic_dedup=False,
        allow_messenger_note=True,
    )
    # Reload fresh FactStore from disk to confirm messenger_note=True was persisted!
    fs_reload = FactStore()
    monkeypatch.setattr(fs_reload._config_manager, "memory_dir", mem_dir)
    facts_after = await fs_reload.aload_facts("Xiao8R9")
    assert len(facts_after) == 1
    survivor = facts_after[0]
    assert survivor["source"] == "user_observation"
    assert survivor.get("messenger_note") is True
    live = _filter_live_messenger_notes(facts_after)
    assert [n["text"] for n in live] == ["Alice brings matcha every Friday"]
    pm = PersonaManager()
    prep = pm._prepare_render(
        {},
        pending_reflections=[],
        confirmed_reflections=[],
        subjects=[subj],
        include_legacy_private=False,
        scoped_notes=live,
    )
    assert [n["text"] for n in prep.scoped_notes] == ["Alice brings matcha every Friday"]

    # 2. push_messenger_outbound returns None (uncertain) on timeout instead of False.
    async def _slow_sender(_frame: dict[str, Any]) -> None:
        await asyncio.sleep(5.0)

    monkeypatch.setattr(zmq_messenger, "_DOWNLINK_PUSH_TIMEOUT_SECONDS", 0.02)
    monkeypatch.setattr(zmq_messenger, "granted_capabilities", lambda _pid: ({zmq_messenger.MESSENGER_CHANNEL_BRIDGE_PERMISSION}, True))
    monkeypatch.setattr(zmq_messenger.state, "get_downlink_sender", lambda _pid: _slow_sender)
    assert await zmq_messenger.push_messenger_outbound("qq-bridge", {"outbox_id": 99}) is None

    # 3. Runtime enqueue retry recovers on attempt 2 without re-running model,
    #    and transient DM owner-check outage keeps the message pending without running model.
    host_root = tmp_path / "host_r9"
    clock = _Clock(1_970_000_000.0)
    host = NekoPowerHost(root=host_root)
    bridge = _InMemoryScopedBridge()
    await bridge.bind_owner_account("qq:u_r9_owner")
    channels = _FakeChannelService(host.ledger)
    adapter = ExternalChannelAdapter(
        ledger=host.ledger,
        paths=host.paths,
        channels=channels,  # type: ignore[arg-type]
        memory_bridge=bridge,  # type: ignore[arg-type]
        downlink_pusher=None,
        debounce_seconds=0.0,
        retry_base_delay=0.0,
        clock=clock,
        default_lanlan_provider=lambda: "Xiao8",
    )
    try:
        await adapter.bind_plugin_platform("qq-bridge", "qq")
        await adapter.set_channel_policy(
            platform="qq", external_chat_id="grp_r9", chat_type="group",
            lanlan_name="Xiao8", authorized=True, respond_mode="always",
        )
        enq_calls = 0
        orig_insert = adapter._insert_outbox_conn

        def _flaky_once_insert(conn: Any, prep: Any) -> Any:
            nonlocal enq_calls
            enq_calls += 1
            if enq_calls == 1:
                raise sqlite3.OperationalError("database is locked")
            return orig_insert(conn, prep)

        adapter._insert_outbox_conn = _flaky_once_insert  # type: ignore[method-assign]
        try:
            res = await adapter.handle_inbound(
                "qq-bridge",
                {
                    "platform": "qq",
                    "chat_type": "group",
                    "external_chat_id": "grp_r9",
                    "sender_id": "u_g9",
                    "external_message_id": "m_r9_retry",
                    "text": "retry enqueue at runtime",
                    "mentioned": True,
                },
            )
            assert res["accepted"] is True
            await adapter.drain_pending_dispatches()
        finally:
            adapter._insert_outbox_conn = orig_insert  # type: ignore[method-assign]
        # Recovered on attempt 2 WITHOUT re-running dialogue turn!
        assert enq_calls == 2
        assert len(channels.calls) == 1
        r9_state = await state_by_external(host.ledger, "m_r9_retry")
        assert r9_state["status"] == "done" and r9_state["outcome"] == "replied"

        # Unconfigured owner DM: accept while owner confirmed, then simulate trust_store outage during dispatch.
        dm_acc = await adapter.handle_inbound(
            "qq-bridge",
            {
                "platform": "qq",
                "chat_type": "dm",
                "external_chat_id": "dm_r9_outage",
                "sender_id": "u_r9_owner",
                "external_message_id": "m_r9_dm_1",
                "text": "owner dm during outage",
            },
        )
        assert dm_acc["accepted"] is True
        # Wait for that first DM to finish, then inject outage BEFORE scheduling a second DM.
        await adapter.drain_pending_dispatches()
        calls_before_outage = len(channels.calls)

        adapter._debounce_seconds = 5.0
        # Dispatch the stored message under a transient trust outage.
        orig_live = adapter._live_owner_status

        async def _outage_live(_p: str, _s: str) -> tuple[bool, bool]:
            return False, False

        # Accept message while trust store is healthy, pause before dispatch by injecting outage in _run_channel_queue.
        adapter._debounce_seconds = 0.0
        outage_calls = 0

        async def _accept_then_outage(p: str, s: str, *, chat_type: str = "dm") -> tuple[bool, bool]:
            nonlocal outage_calls
            outage_calls += 1
            if outage_calls == 1:
                return await orig_live(p, s, chat_type=chat_type)
            return False, False

        adapter._live_owner_status = _accept_then_outage  # type: ignore[method-assign]
        try:
            dm_acc2 = await adapter.handle_inbound(
                "qq-bridge",
                {
                    "platform": "qq",
                    "chat_type": "dm",
                    "external_chat_id": "dm_r9_outage",
                    "sender_id": "u_r9_owner",
                    "external_message_id": "m_r9_dm_2",
                    "text": "keep pending during outage",
                },
            )
            assert dm_acc2["accepted"] is True
            await adapter.drain_pending_dispatches()
        finally:
            adapter._live_owner_status = orig_live  # type: ignore[method-assign]
        # Model MUST NOT have run during outage; the message waits for a retry (T7a).
        assert len(channels.calls) == calls_before_outage
        outage_state = await state_by_external(host.ledger, "m_r9_dm_2")
        assert outage_state["status"] == "pending" and outage_state["attempts"] == 1
        clock.now += 61.0
        await dispatch_now(adapter)
        # Once trust store recovered, replay succeeded cleanly!
        assert len(channels.calls) == calls_before_outage + 1
        assert (await state_by_external(host.ledger, "m_r9_dm_2"))["outcome"] == "replied"
    finally:
        await adapter.shutdown()
        await host.shutdown()


@pytest.mark.asyncio
async def test_round10_pre_exec_retention_runtime_replay_and_source_accepted(
    tmp_path: Path, isolated_trust_pool: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify Round-10 fixes: unscoped messenger_note excluded from source_accepted, DialogueTurnResult(fallback=False), pre-execution failure retention (agent_api_not_ready/quota_exhausted), runtime pending replay timer, atomic expected_lanlan_name check, and enqueue trust_store_unavailable handling."""
    from nekopower.host.service import NekoPowerHost

    del isolated_trust_pool
    await trust_store.adeclare_platform_identity_scope(
        "qq", channel="napcat", actor_scope="global", conversation_scope="global", asserted_by="test"
    )

    # 1. Outside-diff fix: unscoped messenger_note candidate is excluded BEFORE source_accepted export.
    mem_dir = tmp_path / "mem_r10"
    mem_dir.mkdir(parents=True, exist_ok=True)
    fs = FactStore()
    monkeypatch.setattr(fs._config_manager, "memory_dir", mem_dir)
    accepted_out: list[dict[str, Any]] = []
    await fs._apersist_new_facts(
        "Xiao8R10",
        [
            {"text": "forged private note", "entity": "master", "source": "messenger_note", "pin": True},
            {"text": "legit private fact", "entity": "master", "source": "user_observation", "pin": True},
        ],
        default_source="messenger_note",
        subject=None,
        semantic_dedup=False,
        source_accepted=accepted_out,
    )
    assert [c["text"] for c in accepted_out] == ["legit private fact"]

    host_root = tmp_path / "host_r10"
    clock = _Clock(1_980_000_000.0)
    host = NekoPowerHost(root=host_root)
    bridge = _InMemoryScopedBridge()
    await bridge.bind_owner_account("qq:u_r10_owner")
    channels = _FakeChannelService(host.ledger)
    adapter = ExternalChannelAdapter(
        ledger=host.ledger,
        paths=host.paths,
        channels=channels,  # type: ignore[arg-type]
        memory_bridge=bridge,  # type: ignore[arg-type]
        downlink_pusher=None,
        debounce_seconds=0.0,
        retry_base_delay=0.0,
        pending_retry_delay=0.03,
        clock=clock,
        default_lanlan_provider=lambda: "Xiao8",
    )
    try:
        await adapter.bind_plugin_platform("qq-bridge", "qq")
        await adapter.set_channel_policy(
            platform="qq", external_chat_id="grp_r10", chat_type="group",
            lanlan_name="CharA", authorized=True, respond_mode="always",
        )

        # 2. A stored DM dispatched while the trust store is down is not run and waits for a retry (T7a).
        orig_live = adapter._live_owner_status

        async def _down_live(_p: str, _s: str) -> tuple[bool, bool]:
            return False, False

        direct_id = await store_message(
            host.ledger,
            channel_slug="ext_qq_dm-direct",
            plugin_id="qq-bridge",
            platform="qq",
            chat_type="dm",
            external_chat_id="dm_direct",
            external_message_id="m_direct_unavail",
            sender_id="u_r10_owner",
            sender_name="Owner",
            text="hi",
            lanlan_name="Xiao8",
            created_at=clock.now,
        )
        calls_before_direct = len(channels.calls)
        adapter._live_owner_status = _down_live  # type: ignore[method-assign]
        try:
            await dispatch_now(adapter)
        finally:
            adapter._live_owner_status = orig_live  # type: ignore[method-assign]
        direct_state = await message_state(host.ledger, direct_id)
        assert direct_state["status"] == "pending" and direct_state["attempts"] == 1
        assert direct_state["next_attempt_at"] > clock.now
        assert len(channels.calls) == calls_before_direct
        # Once the trust store is back the DM retry goes through, before step 3 counts its own retries.
        clock.now = direct_state["next_attempt_at"] + 0.01
        await dispatch_now(adapter)
        assert (await message_state(host.ledger, direct_id))["outcome"] == "replied"
        assert len(channels.calls) == calls_before_direct + 1

        # 3. Codex P2 + Runtime replay timer: agent_api_not_ready keeps the message pending and self-heals at runtime without restart!
        orig_run = channels.run_dialogue_turn
        turn_attempts = 0

        async def _flaky_api_turn(**kwargs: Any) -> DialogueTurnResult:
            nonlocal turn_attempts
            turn_attempts += 1
            if turn_attempts == 1:
                return DialogueTurnResult(ok=False, fallback=True, reason="agent_api_not_ready")
            if turn_attempts == 2:
                return DialogueTurnResult(ok=False, fallback=True, reason="quota_exhausted")
            return await orig_run(**kwargs)

        channels.run_dialogue_turn = _flaky_api_turn  # type: ignore[method-assign]
        try:
            acc = await adapter.handle_inbound(
                "qq-bridge",
                {
                    "platform": "qq",
                    "chat_type": "group",
                    "external_chat_id": "grp_r10",
                    "sender_id": "u_g10",
                    "external_message_id": "m_r10_quota",
                    "text": "survive api not ready and quota",
                    "mentioned": True,
                },
            )
            assert acc["accepted"] is True
            await adapter.drain_pending_dispatches()
            assert turn_attempts == 1
            quota_state = await state_by_external(host.ledger, "m_r10_quota")
            assert quota_state["status"] == "pending"
            # The channel's own timer retries once the backoff has passed: no restart needed.
            for expected_attempts in (2, 3):
                clock.now = max(clock.now, quota_state["next_attempt_at"]) + 0.01
                deadline = time.monotonic() + 2.0
                while turn_attempts < expected_attempts and time.monotonic() < deadline:
                    await asyncio.sleep(0.02)
                await adapter.drain_pending_dispatches()
                quota_state = await state_by_external(host.ledger, "m_r10_quota")
        finally:
            channels.run_dialogue_turn = orig_run  # type: ignore[method-assign]
        assert turn_attempts == 3
        assert quota_state["status"] == "done" and quota_state["outcome"] == "replied"

        # 4. Atomic expected_lanlan_name check in enqueue_outbound rejects stale character reply,
        #    and enqueue_outbound returns trust_store_unavailable (not channel_revoked) on DM trust outage.
        stale_enq = await adapter.enqueue_outbound(
            channel_slug="ext_qq_group-r10",
            plugin_id="qq-bridge",
            platform="qq",
            external_chat_id="grp_r10",
            chat_type="group",
            text="reply from wrong char",
            semantic_key="sem:r10-wrong-char",
            expected_lanlan_name="CharB",
        )
        assert stale_enq["queued"] is False and stale_enq["reason"] == "channel_revoked"

        adapter._live_owner_status = _down_live  # type: ignore[method-assign]
        try:
            dm_enq_outage = await adapter.enqueue_outbound(
                channel_slug="ext_qq_dm-r10",
                plugin_id="qq-bridge",
                platform="qq",
                external_chat_id="dm_r10_enq",
                chat_type="dm",
                peer_sender_id="u_r10_owner",
                text="owner reply during trust outage",
                semantic_key="sem:r10-dm-outage",
            )
        finally:
            adapter._live_owner_status = orig_live  # type: ignore[method-assign]
        assert dm_enq_outage["queued"] is False and dm_enq_outage["reason"] == "trust_store_unavailable"
    finally:
        await adapter.shutdown()
        await host.shutdown()


@pytest.mark.asyncio
async def test_round11_codex_and_coderabbit_fixes(
    tmp_path: Path, isolated_trust_pool: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify Round-11 fixes: Path B label accounting with messenger_note, unhashable fact id guard, character reassignment expires pending outbox, retry timer reschedules on failure, tool_used quota_exhausted does not replay, contiguous plugin_id batch splitting, closing-write retry, and owner-unbind epoch fencing."""
    from nekopower.host.service import NekoPowerHost

    del isolated_trust_pool
    await trust_store.adeclare_platform_identity_scope(
        "qq", channel="napcat", actor_scope="global", conversation_scope="global", asserted_by="test"
    )

    # 1. Codex P2: Path B label accounting tolerates source='messenger_note' without KeyError.
    mem_dir = tmp_path / "mem_r11"
    mem_dir.mkdir(parents=True, exist_ok=True)
    fs = FactStore()
    monkeypatch.setattr(fs._config_manager, "memory_dir", mem_dir)
    fs._log_path_b_labels(
        "Xiao8R11",
        [{"text": "note item", "source": "messenger_note"}, {"text": "obs", "source": "user_observation"}],
        [],
    )

    # 2. CodeRabbit Minor: unhashable existing fact id does not raise TypeError during messenger_note exact dedup.
    subj = MemorySubject.create("group_chat", "qq:grp_unhashable")
    await fs._apersist_new_facts(
        "Xiao8R11",
        [{"text": "unhashable survivor", "entity": "master", "source": "user_observation", "importance": 6}],
        subject=subj,
        semantic_dedup=False,
    )
    facts_file = mem_dir / "Xiao8R11" / "facts.json"
    raw_disk = json.loads(facts_file.read_text(encoding="utf-8"))
    rows_on_disk = raw_disk["facts"] if isinstance(raw_disk, dict) and "facts" in raw_disk else raw_disk
    rows_on_disk[0]["id"] = ["not-hashable"]
    facts_file.write_text(json.dumps(raw_disk, ensure_ascii=False), encoding="utf-8")
    fs_corrupt = FactStore()
    monkeypatch.setattr(fs_corrupt._config_manager, "memory_dir", mem_dir)
    loaded = await fs_corrupt.aload_facts("Xiao8R11")
    assert loaded[0]["id"] == ["not-hashable"]
    await fs_corrupt._apersist_new_facts(
        "Xiao8R11",
        [{"text": "unhashable survivor", "entity": "master", "source": "messenger_note", "importance": 5}],
        subject=subj,
        semantic_dedup=False,
        allow_messenger_note=True,
    )
    reloaded_corrupt = await fs_corrupt.aload_facts("Xiao8R11")
    assert len(reloaded_corrupt) == 1 and reloaded_corrupt[0]["id"] == ["not-hashable"]
    assert reloaded_corrupt[0].get("messenger_note") is not True

    # 3. Split batch preserves contiguous plugin_id runs so mixed plugins never authorize each other.
    c1, rest1 = ExternalChannelAdapter._split_fitting_batch(
        [
            {"event_id": "M1", "plugin_id": "plug-a", "sender_id": "u1", "text": "one", "chat_type": "group", "platform": "qq"},
            {"event_id": "M2", "plugin_id": "plug-a", "sender_id": "u1", "text": "two", "chat_type": "group", "platform": "qq"},
            {"event_id": "M3", "plugin_id": "plug-b", "sender_id": "u1", "text": "three", "chat_type": "group", "platform": "qq"},
        ],
        max_tokens=4000,
    )
    assert [it["event_id"] for it in c1] == ["M1", "M2"]
    assert [it["event_id"] for it in rest1] == ["M3"]

    host_root = tmp_path / "host_r11"
    clock = _Clock(1_990_000_000.0)
    host = NekoPowerHost(root=host_root)
    bridge = _InMemoryScopedBridge()
    await bridge.bind_owner_account("qq:u_r11_owner")
    channels = _FakeChannelService(host.ledger)
    pushed_frames: list[dict[str, Any]] = []

    async def _capture_push(_pid: str, item: dict[str, Any]) -> bool:
        pushed_frames.append(item)
        return True

    adapter = ExternalChannelAdapter(
        ledger=host.ledger,
        paths=host.paths,
        channels=channels,  # type: ignore[arg-type]
        memory_bridge=bridge,  # type: ignore[arg-type]
        downlink_pusher=_capture_push,
        debounce_seconds=0.0,
        retry_base_delay=0.0,
        pending_retry_delay=0.02,
        clock=clock,
        default_lanlan_provider=lambda: "Xiao8",
    )
    try:
        await adapter.bind_plugin_platform("qq-bridge", "qq")
        await adapter.set_channel_policy(
            platform="qq", external_chat_id="grp_r11", chat_type="group",
            lanlan_name="CharA", authorized=True, respond_mode="always",
        )

        # 4. Codex P2: changing bound character expires pending outbox replies for the same chat_type.
        adapter._downlink_pusher = None
        enq_old = await adapter.enqueue_outbound(
            channel_slug="ext_qq_group-r11",
            plugin_id="qq-bridge",
            platform="qq",
            external_chat_id="grp_r11",
            chat_type="group",
            text="CharA reply while offline",
            semantic_key="sem:r11-chara",
        )
        assert enq_old["queued"] is True
        await adapter.set_channel_policy(
            platform="qq", external_chat_id="grp_r11", chat_type="group",
            lanlan_name="CharB", authorized=True, respond_mode="always",
        )
        assert (await adapter.pull_outbound("qq-bridge", {"limit": 10}))["items"] == []
        adapter._downlink_pusher = _capture_push

        # 5. CodeRabbit Minor: quota_exhausted AFTER tool_used=True ends the message (never replays tools).
        orig_run = channels.run_dialogue_turn

        async def _tool_then_quota(**_kwargs: Any) -> DialogueTurnResult:
            return DialogueTurnResult(ok=False, fallback=True, tool_used=True, reason="quota_exhausted")

        channels.run_dialogue_turn = _tool_then_quota  # type: ignore[method-assign]
        try:
            acc_q = await adapter.handle_inbound(
                "qq-bridge",
                {
                    "platform": "qq",
                    "chat_type": "group",
                    "external_chat_id": "grp_r11",
                    "sender_id": "u_g11",
                    "external_message_id": "m_r11_tool_quota",
                    "text": "run tool then hit quota",
                    "mentioned": True,
                },
            )
            assert acc_q["accepted"] is True
            await adapter.drain_pending_dispatches()
        finally:
            channels.run_dialogue_turn = orig_run  # type: ignore[method-assign]
        # A failure after tools ran is final (T7b): it is never run again.
        tool_quota_state = await state_by_external(host.ledger, "m_r11_tool_quota")
        assert tool_quota_state["status"] == "done"
        assert tool_quota_state["outcome"] == "failed:quota_exhausted"

        # 6. Codex P2 + CodeRabbit Major: the channel runner reschedules itself if a claim fails once.
        retry_calls = 0
        orig_claim = adapter._claim_next_batch

        async def _fail_once_claim(slug: str, *, debounced: bool) -> Any:
            nonlocal retry_calls
            retry_calls += 1
            if retry_calls == 1:
                raise RuntimeError("ledger_locked_during_claim")
            return await orig_claim(slug, debounced=debounced)

        adapter._claim_next_batch = _fail_once_claim  # type: ignore[method-assign]
        try:
            acc_retry = await adapter.handle_inbound(
                "qq-bridge",
                {
                    "platform": "qq",
                    "chat_type": "group",
                    "external_chat_id": "grp_r11",
                    "sender_id": "u_g11",
                    "external_message_id": "m_r11_claim_retry",
                    "text": "claim fails once",
                    "mentioned": True,
                },
            )
            assert acc_retry["accepted"] is True
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                if (await state_by_external(host.ledger, "m_r11_claim_retry"))["status"] == "done":
                    break
                clock.now += 0.05
                await asyncio.sleep(0.02)
        finally:
            adapter._claim_next_batch = orig_claim  # type: ignore[method-assign]
        assert retry_calls >= 2
        assert (await state_by_external(host.ledger, "m_r11_claim_retry"))["outcome"] == "replied"

        # 7. CodeRabbit Major: owner unbind racing between _live_owner_status and insert_outbox fences enqueue & push.
        orig_live = adapter._live_owner_status

        async def _unbind_mid_enqueue(plat: str, sender: str) -> tuple[bool, bool]:
            res = await orig_live(plat, sender)
            assert res == (True, True)
            await adapter.expire_outbox_for_owner_unbind(f"{plat}:{sender}")
            return res

        pushed_before = len(pushed_frames)
        adapter._live_owner_status = _unbind_mid_enqueue  # type: ignore[method-assign]
        try:
            raced = await adapter.enqueue_outbound(
                channel_slug="ext_qq_dm-r11",
                plugin_id="qq-bridge",
                platform="qq",
                external_chat_id="dm_r11_race",
                chat_type="dm",
                peer_sender_id="u_r11_owner",
                text="must not reach unbound owner",
                semantic_key="sem:r11-dm-race",
            )
        finally:
            adapter._live_owner_status = orig_live  # type: ignore[method-assign]
        assert raced["queued"] is False and raced["reason"] == "channel_revoked"
        assert len(pushed_frames) == pushed_before

        # 8. A transient failure of the closing write of a finished tool_used=True turn retries only
        #    that write: the turn is never run again.
        orig_close = adapter._close_claim_conn
        mark_fail_attempts = 0
        tool_quota_runs = 0
        orig_run_mark = channels.run_dialogue_turn

        async def _tool_quota_once(**_kwargs: Any) -> DialogueTurnResult:
            nonlocal tool_quota_runs
            tool_quota_runs += 1
            return DialogueTurnResult(ok=False, fallback=True, tool_used=True, reason="quota_exhausted")

        def _fail_close_write(*args: Any, **kwargs: Any) -> Any:
            nonlocal mark_fail_attempts
            mark_fail_attempts += 1
            if mark_fail_attempts <= 2:
                raise sqlite3.OperationalError("database is locked")
            return orig_close(*args, **kwargs)

        await adapter.set_channel_policy(
            platform="qq", external_chat_id="grp_mark_retry", chat_type="group",
            lanlan_name="CharB", authorized=True, respond_mode="always",
        )
        channels.run_dialogue_turn = _tool_quota_once  # type: ignore[method-assign]
        monkeypatch.setattr(adapter, "_close_claim_conn", _fail_close_write)
        try:
            acc_silent = await adapter.handle_inbound(
                "qq-bridge",
                {
                    "platform": "qq",
                    "chat_type": "group",
                    "external_chat_id": "grp_mark_retry",
                    "sender_id": "u_g11",
                    "external_message_id": "m_r11_mark_retry",
                    "text": "tool then quota with mark write failure",
                    "mentioned": True,
                },
            )
            assert acc_silent["accepted"] is True
            await adapter.drain_pending_dispatches()
        finally:
            monkeypatch.setattr(adapter, "_close_claim_conn", orig_close)
            channels.run_dialogue_turn = orig_run_mark  # type: ignore[method-assign]
        assert tool_quota_runs == 1
        assert mark_fail_attempts == 3
        mark_state = await state_by_external(host.ledger, "m_r11_mark_retry")
        assert mark_state["status"] == "done" and mark_state["outcome"] == "failed:quota_exhausted"

        # 9. Driven through handle_inbound -> the channel runner:
        #    post-turn trust_store_unavailable after tool_used=True executes once, enqueues no reply,
        #    ends the message, and never replays the tool turn after trust store recovers.
        post_turn_runs = 0
        outage_triggered = False
        orig_run2 = channels.run_dialogue_turn

        async def _tool_reply_then_outage(**_kwargs: Any) -> DialogueTurnResult:
            nonlocal post_turn_runs, outage_triggered
            post_turn_runs += 1
            outage_triggered = True
            return DialogueTurnResult(ok=True, fallback=False, text="done with tool", tool_used=True, tools_called=("note",))

        async def _healthy_until_turn_finishes(plat: str, sender: str, *, chat_type: str = "dm") -> tuple[bool, bool]:
            if outage_triggered:
                return False, False
            return await orig_live(plat, sender, chat_type=chat_type)

        adapter._downlink_pusher = None
        channels.run_dialogue_turn = _tool_reply_then_outage  # type: ignore[method-assign]
        adapter._live_owner_status = _healthy_until_turn_finishes  # type: ignore[method-assign]
        try:
            acc_post = await adapter.handle_inbound(
                "qq-bridge",
                {
                    "platform": "qq",
                    "chat_type": "dm",
                    "external_chat_id": "dm_post_outage",
                    "sender_id": "u_r11_owner",
                    "external_message_id": "m_post_tool_outage",
                    "text": "run note",
                },
            )
            assert acc_post["accepted"] is True
            await adapter.drain_pending_dispatches()
        finally:
            channels.run_dialogue_turn = orig_run2  # type: ignore[method-assign]
            adapter._live_owner_status = orig_live  # type: ignore[method-assign]
        assert post_turn_runs == 1
        assert (await adapter.pull_outbound("qq-bridge", {"limit": 10}))["items"] == []
        # The executed turn is closed without a reply instead of being run again.
        post_state = await state_by_external(host.ledger, "m_post_tool_outage")
        assert post_state["status"] == "done"
        assert post_state["outcome"] == "failed:trust_store_unavailable"

        # 10. Establishing first explicit DM policy over a default-character owner DM keeps replies
        #     matching the same character and expires replies belonging to a different character.
        from nekopower.host.channel_adapter import _channel_storage_key

        same_char_slug = _channel_storage_key("Xiao8", "ext_qq_dm", "dm_first_same")
        enq_same = await adapter.enqueue_outbound(
            channel_slug=same_char_slug,
            plugin_id="qq-bridge",
            platform="qq",
            external_chat_id="dm_first_same",
            chat_type="dm",
            peer_sender_id="u_r11_owner",
            text="same default char reply",
            semantic_key="sem:r11-first-dm-same",
        )
        assert enq_same["queued"] is True
        await adapter.set_channel_policy(
            platform="qq", external_chat_id="dm_first_same", chat_type="dm",
            lanlan_name="Xiao8", authorized=True, respond_mode="always",
        )
        pulled_same = await adapter.pull_outbound("qq-bridge", {"limit": 10})
        assert [it["semantic_key"] for it in pulled_same["items"]] == ["sem:r11-first-dm-same"]
        await adapter.ack_outbound("qq-bridge", {"outbox_id": pulled_same["items"][0]["outbox_id"], "status": "delivered"})

        diff_char_slug = _channel_storage_key("Xiao8", "ext_qq_dm", "dm_first_pol")
        enq_default_dm = await adapter.enqueue_outbound(
            channel_slug=diff_char_slug,
            plugin_id="qq-bridge",
            platform="qq",
            external_chat_id="dm_first_pol",
            chat_type="dm",
            peer_sender_id="u_r11_owner",
            text="default char reply before policy",
            semantic_key="sem:r11-first-dm-pol",
        )
        assert enq_default_dm["queued"] is True
        await adapter.set_channel_policy(
            platform="qq", external_chat_id="dm_first_pol", chat_type="dm",
            lanlan_name="CharB", authorized=True, respond_mode="always",
        )
        assert (await adapter.pull_outbound("qq-bridge", {"limit": 10}))["items"] == []

        # 11. Codex P2: per_conversation platform NEVER authorizes or writes global participant:<p>:<id>.
        await trust_store.adeclare_platform_identity_scope(
            "localchat",
            channel="bridge",
            actor_scope="per_conversation",
            conversation_scope="per_conversation",
            asserted_by="test",
        )
        dm_local_policy = await adapter._build_channel_policy(
            channel_slug="ext_localchat_dm-1",
            platform="localchat",
            chat_type="dm",
            external_chat_id="dm_conv_A",
            batch_speakers=["1"],
        )
        assert all(
            not (s.subject_kind == "participant" and s.scope is None)
            for s in dm_local_policy.subjects
        )
        grp_local_policy = await adapter._build_channel_policy(
            channel_slug="ext_localchat_group-2",
            platform="localchat",
            chat_type="group",
            external_chat_id="grp_conv_B",
            batch_speakers=["1"],
            expand_cross_group=True,
        )
        assert grp_local_policy.expand_cross_group is False
        assert all(s.subject_kind != "participant" for s in grp_local_policy.subjects)
        assert all(s.subject_kind != "participant" for s in grp_local_policy.boundary_subjects)
        # Note tool on per_conversation DM writes strictly to conversation-scoped dm:<chat_id>, not global participant.
        tools_local = adapter._build_external_tools(
            channel_slug="ext_localchat_dm-1",
            lanlan_name="Xiao8",
            platform="localchat",
            chat_type="dm",
            external_chat_id="dm_conv_A",
            peer_sender_id="1",
            batch_speakers=["1"],
            trust_tier="T2",
            policy=dm_local_policy,
            actor_scope_global=False,
        )
        _, note_handler_local = tools_local["note"]
        note_res = await note_handler_local({"text": "local dm preference", "about": "channel", "keep_private": False})
        assert "saved" in note_res.lower()
        assert bridge.facts[-1]["subject_kind"] == "participant"
        assert bridge.facts[-1]["scope"] == "dm:dm_conv_A"

        # 12. Codex P2: an outbox write that keeps failing after tool_used=True does NOT replay tools.
        enq_tool_runs = 0

        async def _tool_reply_for_enq(**_kwargs: Any) -> DialogueTurnResult:
            nonlocal enq_tool_runs
            enq_tool_runs += 1
            return DialogueTurnResult(ok=True, fallback=False, text="reply after tool", tool_used=True, tools_called=("note",))

        orig_insert2 = adapter._insert_outbox_conn

        def _always_boom_insert(conn: Any, prep: Any) -> Any:
            raise sqlite3.OperationalError("database is locked")

        channels.run_dialogue_turn = _tool_reply_for_enq  # type: ignore[method-assign]
        adapter._insert_outbox_conn = _always_boom_insert  # type: ignore[method-assign]
        try:
            acc_enq = await adapter.handle_inbound(
                "qq-bridge",
                {
                    "platform": "qq",
                    "chat_type": "group",
                    "external_chat_id": "grp_r11",
                    "sender_id": "u_g11",
                    "external_message_id": "m_r11_tool_enq_boom",
                    "text": "tool then enqueue error",
                    "mentioned": True,
                },
            )
            assert acc_enq["accepted"] is True
            await adapter.drain_pending_dispatches()
        finally:
            channels.run_dialogue_turn = orig_run2  # type: ignore[method-assign]
            adapter._insert_outbox_conn = orig_insert2  # type: ignore[method-assign]
        assert enq_tool_runs == 1
        boom_state = await state_by_external(host.ledger, "m_r11_tool_enq_boom")
        assert boom_state["status"] == "done" and boom_state["outcome"] == "failed:ledger_unavailable"
    finally:
        await adapter.shutdown()
        await host.shutdown()


@pytest.mark.asyncio
async def test_round16_cloud_review_fixes(
    tmp_path: Path,
    isolated_trust_pool: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Verify cloud-pr-review Round 2 blocking and optional fixes end-to-end."""
    from memory.facts import FactStore
    from memory.introspection import _filter_live_messenger_notes
    from memory.scopes import MemorySubject
    from nekopower.host.channel_adapter import ExternalChannelAdapter
    from nekopower.host.service import DialogueTurnResult, NekoPowerHost

    del isolated_trust_pool
    # 1. Blocking #1: transient trust-store outage defers batch without rotating bound dialogue session.
    await trust_store.adeclare_platform_identity_scope(
        "qq", channel="bridge", actor_scope="global", conversation_scope="global", asserted_by="test"
    )
    await trust_store.abind_owner_account("qq:u_owner16", bound_by="user_ui")
    clock = _Clock(1_990_000_000.0)
    host = NekoPowerHost(root=tmp_path / "r16_trust")
    bridge = _InMemoryScopedBridge()
    channels = _FakeChannelService(host.ledger)
    adapter = ExternalChannelAdapter(
        ledger=host.ledger,
        paths=host.paths,
        channels=channels,  # type: ignore[arg-type]
        memory_bridge=bridge,  # type: ignore[arg-type]
        clock=clock,
        debounce_seconds=0.0,
        retry_base_delay=0.0,
        default_lanlan_provider=lambda: "Xiao8",
    )
    try:
        await adapter.bind_plugin_platform("qq-bridge", "qq", enabled=True)
        await adapter.set_channel_policy(
            platform="qq",
            external_chat_id="grp_r16",
            chat_type="group",
            lanlan_name="Xiao8",
            authorized=True,
            respond_mode="always",
        )
        await adapter.set_channel_policy(
            platform="qq",
            external_chat_id="u_owner16",
            chat_type="dm",
            lanlan_name="Xiao8",
            authorized=True,
            respond_mode="always",
        )
        # Turn 1 establishes a bound dialogue session for both group and DM under global actor scope.
        res_g1 = await adapter.handle_inbound(
            "qq-bridge",
            {
                "platform": "qq",
                "chat_type": "group",
                "external_chat_id": "grp_r16",
                "sender_id": "u_mem1",
                "external_message_id": "m_r16_g1",
                "text": "hello group",
                "mentioned": True,
            },
        )
        assert res_g1["accepted"] is True
        res_d1 = await adapter.handle_inbound(
            "qq-bridge",
            {
                "platform": "qq",
                "chat_type": "dm",
                "external_chat_id": "u_owner16",
                "sender_id": "u_owner16",
                "external_message_id": "m_r16_d1",
                "text": "hello dm",
            },
        )
        assert res_d1["accepted"] is True
        await adapter.drain_pending_dispatches()

        grp_binding_before = await host.ledger.get_channel_binding("Xiao8", "ext_qq_group", "grp_r16")
        dm_binding_before = await host.ledger.get_channel_binding("Xiao8", "ext_qq_dm", "u_owner16")
        assert grp_binding_before is not None and dm_binding_before is not None
        grp_sid_before = grp_binding_before.session_id
        dm_sid_before = dm_binding_before.session_id

        # Inject transient trust-store outage (exception on group, loaded=False on DM).
        orig_get_profile = bridge.get_trust_profile

        async def _raising_profile(_acc: str) -> dict[str, Any]:
            raise RuntimeError("memory_server_restart")

        bridge.get_trust_profile = _raising_profile  # type: ignore[method-assign]
        try:
            res_g2 = await adapter.handle_inbound(
                "qq-bridge",
                {
                    "platform": "qq",
                    "chat_type": "group",
                    "external_chat_id": "grp_r16",
                    "sender_id": "u_mem1",
                    "external_message_id": "m_r16_g2",
                    "text": "during outage group",
                    "mentioned": True,
                },
            )
            assert res_g2["accepted"] is True
            res_d2 = await adapter.handle_inbound(
                "qq-bridge",
                {
                    "platform": "qq",
                    "chat_type": "dm",
                    "external_chat_id": "u_owner16",
                    "sender_id": "u_owner16",
                    "external_message_id": "m_r16_d2",
                    "text": "during outage dm",
                },
            )
            assert res_d2["accepted"] is True
            await adapter.drain_pending_dispatches()
        finally:
            bridge.get_trust_profile = orig_get_profile  # type: ignore[method-assign]

        # Neither channel rotated its session; both inbound rows wait for a retry (T7a).
        grp_binding_mid = await host.ledger.get_channel_binding("Xiao8", "ext_qq_group", "grp_r16")
        dm_binding_mid = await host.ledger.get_channel_binding("Xiao8", "ext_qq_dm", "u_owner16")
        assert grp_binding_mid is not None and grp_binding_mid.session_id == grp_sid_before
        assert dm_binding_mid is not None and dm_binding_mid.session_id == dm_sid_before
        pending_count = await host.ledger.run(
            lambda conn: conn.execute(
                "SELECT COUNT(*) FROM channel_messages WHERE status = 'pending' AND direction = 'in'"
            ).fetchone()[0]
        )
        assert pending_count == 2

        # Once trust store recovers, pending messages replay on the EXACT same sessions.
        clock.now += 61.0
        await dispatch_now(adapter)
        assert (await state_by_external(host.ledger, "m_r16_g2"))["outcome"] == "replied"
        assert (await state_by_external(host.ledger, "m_r16_d2"))["outcome"] == "replied"
        grp_binding_after = await host.ledger.get_channel_binding("Xiao8", "ext_qq_group", "grp_r16")
        dm_binding_after = await host.ledger.get_channel_binding("Xiao8", "ext_qq_dm", "u_owner16")
        assert grp_binding_after is not None and grp_binding_after.session_id == grp_sid_before
        assert dm_binding_after is not None and dm_binding_after.session_id == dm_sid_before

        # 2. Optional #4: outbound channel_messages store chat_type & lanlan_name, and
        # search_channel_messages rejects sender_ref pointing at an outbound M<id>.
        out_row = await host.ledger.run(
            lambda conn: conn.execute(
                "SELECT id, chat_type, lanlan_name, channel_slug FROM channel_messages "
                "WHERE direction = 'out' AND external_chat_id = 'grp_r16' ORDER BY id DESC LIMIT 1"
            ).fetchone()
        )
        assert out_row is not None
        assert out_row["chat_type"] == "group"
        assert out_row["lanlan_name"] == "Xiao8"
        grp_policy = await adapter._build_channel_policy(
            channel_slug=str(out_row["channel_slug"]),
            platform="qq",
            chat_type="group",
            external_chat_id="grp_r16",
            batch_speakers=["u_mem1"],
            actor_scope_global=True,
        )
        tools = adapter._build_external_tools(
            channel_slug=str(out_row["channel_slug"]),
            lanlan_name="Xiao8",
            platform="qq",
            chat_type="group",
            external_chat_id="grp_r16",
            peer_sender_id="u_mem1",
            batch_speakers=["u_mem1"],
            trust_tier="T2",
            policy=grp_policy,
            actor_scope_global=True,
        )
        _, search_handler = tools["search_channel_messages"]
        out_ref_res = await search_handler({"query": "hello", "sender_ref": f"M{out_row['id']}"})
        assert "No sender found" in out_ref_res

        # 3. Optional #1: agent_dismissed is terminal (the message ends, its history row stays).
        orig_run = channels.run_dialogue_turn

        async def _dismissed_turn(**_kwargs: Any) -> DialogueTurnResult:
            return DialogueTurnResult(ok=False, fallback=False, reason="agent_dismissed")

        channels.run_dialogue_turn = _dismissed_turn  # type: ignore[method-assign]
        try:
            acc_dis = await adapter.handle_inbound(
                "qq-bridge",
                {
                    "platform": "qq",
                    "chat_type": "group",
                    "external_chat_id": "grp_r16",
                    "sender_id": "u_mem1",
                    "external_message_id": "m_r16_dismissed",
                    "text": "msg while dismissed",
                    "mentioned": True,
                },
            )
            assert acc_dis["accepted"] is True
            await adapter.drain_pending_dispatches()
        finally:
            channels.run_dialogue_turn = orig_run  # type: ignore[method-assign]
        kept_dismissed = await host.ledger.run(
            lambda conn: conn.execute(
                "SELECT text, status, outcome FROM channel_messages WHERE external_message_id = 'm_r16_dismissed'"
            ).fetchone()
        )
        assert kept_dismissed is not None and kept_dismissed["text"] == "msg while dismissed"
        assert kept_dismissed["status"] == "done" and kept_dismissed["outcome"] == "failed:agent_dismissed"

        # 4. Optional #2: rebinding plugin to a new platform expires old platform pending outbox rows.
        enq_rebind = await adapter.enqueue_outbound(
            channel_slug="ext_qq_group-grp_r16",
            plugin_id="qq-bridge",
            platform="qq",
            external_chat_id="grp_r16",
            chat_type="group",
            text="pending before rebind",
            semantic_key="sem:r16-rebind-1",
            expected_lanlan_name="Xiao8",
        )
        assert enq_rebind["queued"] is True
        await adapter.bind_plugin_platform("qq-bridge", "discord", enabled=True)
        rebind_status = await host.ledger.run(
            lambda conn: conn.execute(
                "SELECT status, last_error FROM channel_outbox WHERE id = ?",
                (enq_rebind["outbox_id"],),
            ).fetchone()
        )
        assert rebind_status is not None
        assert rebind_status["status"] == "expired"
        assert rebind_status["last_error"] == "plugin_rebound"

        # 4b. CodeRabbit Minor: sibling share:no probe tasks are cancelled when one raises _TrustStoreUnavailableError.
        await adapter.bind_plugin_platform("qq-bridge", "qq", enabled=True)
        await adapter.set_share_no("qq:some_blocked", blocked=True, platform="qq")
        cancelled_siblings: list[str] = []
        started_sibling = asyncio.Event()

        async def _mixed_probe(acc: str) -> dict[str, Any]:
            if acc == "qq:u_fail":
                await started_sibling.wait()
                raise RuntimeError("boom_probe")
            started_sibling.set()
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                cancelled_siblings.append(acc)
                raise
            return {"loaded": True, "is_owner": False}

        orig_get_profile2 = bridge.get_trust_profile
        bridge.get_trust_profile = _mixed_probe  # type: ignore[method-assign]
        try:
            with pytest.raises(RuntimeError, match="trust_profile_unavailable"):
                await adapter._build_channel_policy(
                    channel_slug="ext_qq_group-grp_r16",
                    platform="qq",
                    chat_type="group",
                    external_chat_id="grp_r16",
                    batch_speakers=["u_slow", "u_fail"],
                    actor_scope_global=True,
                    raise_on_unavailable=True,
                )
        finally:
            bridge.get_trust_profile = orig_get_profile2  # type: ignore[method-assign]
        assert "qq:u_slow" in cancelled_siblings

        # 4c. CodeRabbit Minor: a batch is claimed in ledger id order, so the prompt lists M1 before M2.
        order_common = {
            "channel_slug": "slug_order_test", "plugin_id": "qq-bridge", "platform": "qq", "chat_type": "dm",
            "external_chat_id": "u_owner16", "sender_id": "u_owner16", "lanlan_name": "Xiao8",
            "created_at": clock.now,
        }
        first_id = await store_message(host.ledger, external_message_id="ord_1", text="first", **order_common)
        second_id = await store_message(host.ledger, external_message_id="ord_2", text="second", **order_common)
        calls_before_order = len(channels.calls)
        await dispatch_now(adapter)
        assert len(channels.calls) == calls_before_order + 1
        order_prompt = channels.calls[-1]["prompt_text"]
        assert order_prompt.index(f"[M{first_id}]") < order_prompt.index(f"[M{second_id}]")
    finally:
        await adapter.shutdown()
        await host.shutdown()

    # 5. Blocking #2 & Optional #5: LLM-emitted source='messenger_note' is never trusted in extraction,
    # private writes fall back to default_source instead of dropping, trusted apersist_scoped_facts works,
    # and _preserve_messenger_note_origin does not emit the ai_disclosure -> user_observation upgrade log.
    mem_dir = tmp_path / "r16_facts"
    mem_dir.mkdir(parents=True, exist_ok=True)
    fs = FactStore(time_indexed_memory=None)
    monkeypatch.setattr(fs._config_manager, "memory_dir", str(mem_dir))
    grp_subj = MemorySubject.group_chat("qq", "g_r16")

    # Scoped extraction path (allow_messenger_note=False) ignores forged source='messenger_note'.
    forged_scoped = await fs._apersist_new_facts(
        "Xiao8",
        [{"text": "forged live note from llm", "importance": 6, "source": "messenger_note"}],
        default_source="ai_disclosure",
        subject=grp_subj,
        semantic_dedup=False,
    )
    assert len(forged_scoped) == 1
    assert forged_scoped[0]["source"] == "ai_disclosure"
    assert forged_scoped[0].get("messenger_note") is not True
    assert _filter_live_messenger_notes(await fs.aload_facts("Xiao8")) == []

    # Private extraction path falls back to default_source instead of dropping the fact.
    accepted_bucket: list[dict[str, Any]] = []
    forged_priv = await fs._apersist_new_facts(
        "Xiao8",
        [{"text": "private fact with forged source", "importance": 7, "source": "messenger_note"}],
        default_source="user_observation",
        subject=None,
        source_accepted=accepted_bucket,
        semantic_dedup=False,
    )
    assert len(forged_priv) == 1
    assert forged_priv[0]["source"] == "user_observation"
    assert len(accepted_bucket) == 1

    # Trusted apersist_scoped_facts persists explicit source='messenger_note'.
    trusted_note = await fs.apersist_scoped_facts(
        "Xiao8",
        [{"text": "real scoped messenger note", "importance": 5, "source": "messenger_note"}],
        subject=grp_subj,
    )
    assert len(trusted_note) == 1
    assert trusted_note[0]["source"] == "messenger_note"
    assert trusted_note[0].get("messenger_note") is True
    assert len(_filter_live_messenger_notes(await fs.aload_facts("Xiao8"))) == 1

    # _preserve_messenger_note_origin marks existing user_observation without misreporting ai->user upgrade.
    await fs.apersist_scoped_facts(
        "Xiao8",
        [{"text": "existing obs before note", "importance": 6, "source": "user_observation"}],
        subject=grp_subj,
    )
    with caplog.at_level("INFO"):
        caplog.clear()
        await fs.apersist_scoped_facts(
            "Xiao8",
            [{"text": "existing obs before note", "importance": 5, "source": "messenger_note"}],
            subject=grp_subj,
        )
    assert not any("ai_disclosure → user_observation" in rec.message for rec in caplog.records)
    live_texts = {f["text"] for f in _filter_live_messenger_notes(await fs.aload_facts("Xiao8"))}
    assert "existing obs before note" in live_texts
