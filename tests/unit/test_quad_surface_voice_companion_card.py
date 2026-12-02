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

"""Unit tests for Quad-Surface PR 1: task_outcome companion card staging and delivery lifecycle."""

from __future__ import annotations

import asyncio
import hashlib
import io
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from PIL import Image
from starlette.websockets import WebSocketState

from app.main_server import character_runtime
from main_logic.core.lifecycle import LifecycleMixin
from main_logic.core.proactive import ProactiveMixin
from main_logic.omni_offline_client import OmniOfflineClient
from main_logic.omni_realtime_client import OmniRealtimeClient
from main_logic.proactive_delivery import (
    CALLBACK_EXPIRES_AT_KEY,
    DELIVERY_RETRACTED_KEY,
    ProactiveDeliveryManager,
)
from main_logic.session_state import ProactivePhase, SessionStateMachine
from main_routers import agent_media_router
from nekopower.host.media_artifacts import MEDIA_ARTIFACTS_OUTPUT_HINT
from nekopower.host.reports import CHANNEL_TASK_AGENT


class _ConnectedWS:
    client_state = WebSocketState.CONNECTED

    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.sent: list[dict[str, Any]] = []

    async def send_json(self, payload: dict[str, Any]) -> None:
        if self.fail:
            raise RuntimeError("ws closed")
        self.sent.append(payload)


def _make_png(size: tuple[int, int] = (24, 16)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGBA", size, (40, 120, 220, 255)).save(buf, format="PNG")
    return buf.getvalue()


class _OutcomeManager(ProactiveMixin):
    """Lightweight manager inheriting real ProactiveMixin task_outcome & delivery methods."""

    def __init__(self, ws: Any = None) -> None:
        self.lanlan_name = "Neko"
        self.master_name = "Master"
        self.user_language = "zh-CN"
        self.use_tts = True
        self.input_mode = "text"
        self.websocket = ws
        self.websocket_lock = asyncio.Lock()
        self.session: Any = None
        self.current_speech_id = "sid-init"
        self.last_user_engagement_time = None
        self.lock = asyncio.Lock()
        self._proactive_write_lock = asyncio.Lock()
        self._voice_proactive_inject_lock = asyncio.Lock()
        self.pending_agent_callbacks: list[dict[str, Any]] = []
        self.pending_extra_replies: list[dict[str, Any]] = []
        self.state = SessionStateMachine("Neko")
        self.lifecycle_bus = SimpleNamespace(emit=lambda *_a, **_kw: None)
        self.proactive_manager = ProactiveDeliveryManager(
            deliver=self._deliver_proactive_batch,
            name="Neko",
            min_gap_s=0.0,
            ttl_s=60.0,
            can_release=lambda: False,
        )
        self.goodbye_silent = False
        self._takeover_active = False
        self._voice_playback_active = False
        self._voice_playback_started_ts = 0.0
        self._tts_done_queued_for_turn = False
        self._tts_done_pending_until_ready = False
        self._coalesce_seq = 0
        self._coalesce_latest: dict[str, int] = {}
        self._bg_tasks: set[asyncio.Task[Any]] = set()
        self.render_chat_blocks_calls: list[dict[str, Any]] = []

    def is_goodbye_silent(self) -> bool:
        return bool(self.goodbye_silent)

    def _fire_task(self, coro: Any) -> asyncio.Task[Any]:
        task = asyncio.create_task(coro)
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)
        return task

    async def flush_bg(self) -> None:
        while self._bg_tasks:
            tasks = list(self._bg_tasks)
            await asyncio.gather(*tasks, return_exceptions=True)

    def _next_coalesce_seq(self) -> int:
        self._coalesce_seq += 1
        return self._coalesce_seq

    def _note_coalesce_submission(self, key: str, seq: int) -> None:
        prev = self._coalesce_latest.get(key)
        if prev is None or seq > prev:
            self._coalesce_latest[key] = seq

    def _coalesce_entry_is_stale(self, cb: dict[str, Any]) -> bool:
        key = str(cb.get("coalesce_key") or "").strip()
        if not key:
            return False
        latest = self._coalesce_latest.get(key)
        seq = cb.get("_coalesce_submit_seq")
        return isinstance(latest, int) and isinstance(seq, int) and seq < latest

    def _recompute_coalesce_latest(self, _key: str) -> None:
        return None

    def _normalize_context_text_for_source(self, _source: str, text: str) -> str:
        return text

    async def render_chat_blocks(self, blocks: list[dict[str, Any]], **kwargs: Any) -> bool:
        self.render_chat_blocks_calls.append({"blocks": blocks, **kwargs})
        return True

    async def send_topic_hint(self, *, turn_id: str | None = None) -> bool:
        return False

    async def send_cancel_topic_hint(self, *, turn_id: str | None = None) -> bool:
        return False

    def _get_text_guard_max_length(self) -> int:
        return 200


def _sample_outcome_block(cid: str = "comm-1") -> dict[str, Any]:
    return {
        "type": "task_outcome",
        "commissionId": cid,
        "status": "completed",
        "title": "Fix login check",
        "highlights": ["Edited 2 files"],
        "detailRef": {"page": "commission", "commission": cid, "tab": "diff"},
    }


@pytest.mark.asyncio
async def test_character_runtime_stages_task_outcome_subsuming_media_and_honesty_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """character_runtime stages task_outcome (with #4291 images inside), skips standalone render_chat_blocks, and gates output_hint on True."""
    img_path = tmp_path / "chart.png"
    img_bytes = _make_png((32, 20))
    img_path.write_bytes(img_bytes)
    img_sha = hashlib.sha256(img_bytes).hexdigest()

    store = agent_media_router.AgentMediaStore()
    monkeypatch.setattr(agent_media_router, "get_agent_media_store", lambda: store)

    base_event: dict[str, Any] = {
        "event_type": "task_result",
        "lanlan_name": "Neko",
        "task_id": "comm-media-1",
        "channel": CHANNEL_TASK_AGENT,
        "status": "completed",
        "success": True,
        "title": "Render quarterly chart",
        "source_kind": "task_agent",
        "source_name": "Render quarterly chart",
        "text": "Chart finished.",
        "summary": "Chart finished.",
        "detail": "Chart finished.",
        "spoken_brief": "Quarterly chart is ready.",
        "outcome_brief": "Quarterly chart generated",
        "familiar": {"session_id": "s-1", "preset": "coder", "title": "XiaoMa", "level": 4, "leveled": False, "reached": None},
        "highlights": ["1 chart generated"],
        "commission_ref": {"page": "commission", "commission": "comm-media-1", "familiar": "s-1", "tab": "artifacts"},
        "delivery_mode": "proactive",
        "output_hint": MEDIA_ARTIFACTS_OUTPUT_HINT,
        "media_artifacts": [
            {
                "path": str(img_path),
                "mime": "image/png",
                "filename": "chart.png",
                "alt": "Quarterly sales",
                "size_bytes": len(img_bytes),
                "sha256": img_sha,
                "width": 32,
                "height": 20,
            }
        ],
    }

    # Case 1: Connected WS -> task_outcome_stage emitted with subsumed image artifact, NO render_chat_blocks, output_hint attached.
    ws_ok = _ConnectedWS()
    mgr_ok = _OutcomeManager(ws_ok)
    submitted_ok: list[dict[str, Any]] = []
    mgr_ok.submit_proactive_callback = lambda cb, **_kw: submitted_ok.append(cb)  # type: ignore[method-assign]
    monkeypatch.setattr(character_runtime, "_get_session_manager", lambda name: mgr_ok if name == "Neko" else None)

    await character_runtime._handle_agent_event(dict(base_event))

    assert mgr_ok.render_chat_blocks_calls == []
    stage_frames = [f for f in ws_ok.sent if f.get("type") == "task_outcome_stage"]
    assert len(stage_frames) == 1
    frame = stage_frames[0]
    block = frame["block"]
    assert block["type"] == "task_outcome"
    assert block["commissionId"] == "comm-media-1"
    assert block["familiar"]["title"] == "XiaoMa"
    assert block["familiar"]["level"] == 4
    assert len(block["artifacts"]) == 1
    assert block["artifacts"][0]["url"].startswith("/api/agent/media/")
    assert block["artifacts"][0]["caption"] == "Quarterly sales"
    assert len(submitted_ok) == 1
    assert submitted_ok[0]["_callback_delivery_id"] == frame["delivery_id"]
    assert submitted_ok[0]["output_hint"] == MEDIA_ARTIFACTS_OUTPUT_HINT
    assert submitted_ok[0]["spoken_brief"] == "Quarterly chart is ready."

    # Case 2: Disconnected WS -> stage returns False -> output_hint MUST NOT be attached (honesty invariant).
    mgr_offline = _OutcomeManager(ws=None)
    submitted_off: list[dict[str, Any]] = []
    mgr_offline.submit_proactive_callback = lambda cb, **_kw: submitted_off.append(cb)  # type: ignore[method-assign]
    monkeypatch.setattr(character_runtime, "_get_session_manager", lambda name: mgr_offline if name == "Neko" else None)

    await character_runtime._handle_agent_event(dict(base_event))
    assert len(submitted_off) == 1
    assert "output_hint" not in submitted_off[0]
    assert submitted_off[0]["_task_outcome_staged"] is False

    # Case 3: Passive & Silent delivery modes commit standalone immediately with fallback block.
    ws_passive = _ConnectedWS()
    mgr_passive = _OutcomeManager(ws_passive)
    monkeypatch.setattr(character_runtime, "_get_session_manager", lambda name: mgr_passive if name == "Neko" else None)
    await character_runtime._handle_agent_event({**base_event, "delivery_mode": "passive"})
    commit_frames = [f for f in ws_passive.sent if f.get("type") == "task_outcome_commit"]
    assert len(commit_frames) == 1
    assert commit_frames[0]["mode"] == "standalone"
    assert commit_frames[0]["block"]["commissionId"] == "comm-media-1"

    ws_silent = _ConnectedWS()
    mgr_silent = _OutcomeManager(ws_silent)
    monkeypatch.setattr(character_runtime, "_get_session_manager", lambda name: mgr_silent if name == "Neko" else None)
    await character_runtime._handle_agent_event({**base_event, "delivery_mode": "silent"})
    silent_commits = [f for f in ws_silent.sent if f.get("type") == "task_outcome_commit"]
    assert len(silent_commits) == 1
    assert silent_commits[0]["mode"] == "standalone"
    assert silent_commits[0]["block"]["type"] == "task_outcome"


@pytest.mark.asyncio
async def test_proactive_text_delivery_attaches_on_speech_and_falls_back_standalone_on_silence() -> None:
    """Text proactive delivery attaches on spoken text and emits standalone with block when model stays silent."""
    ws = _ConnectedWS()
    mgr = _OutcomeManager(ws)

    class _FakeOffline(OmniOfflineClient):
        def __init__(self, *, speak: bool, delivered: bool) -> None:
            self.speak = speak
            self.delivered = delivered
            self.llm = None

        async def prompt_ephemeral(self, instruction, *, images=None, on_committed=None, on_committed_text=None):
            if self.speak and on_committed_text is not None:
                on_committed_text("Done!")
            if self.delivered and on_committed is not None:
                on_committed()
            return self.delivered

    # 1. Model speaks -> mode="attach" with matching turn_id for merged batch in order.
    mgr.session = _FakeOffline(speak=True, delivered=True)
    cb_a = {
        "_callback_delivery_id": "del-a",
        "_task_outcome_block": _sample_outcome_block("comm-a"),
        "_task_outcome_staged": True,
        "origin": "task_result",
        "channel": "task_agent",
        "status": "completed",
        "summary": "A done",
        "spoken_brief": "A done",
    }
    cb_b = {
        "_callback_delivery_id": "del-b",
        "_task_outcome_block": _sample_outcome_block("comm-b"),
        "_task_outcome_staged": True,
        "origin": "task_result",
        "channel": "task_agent",
        "status": "completed",
        "summary": "B done",
        "spoken_brief": "B done",
    }
    assert await mgr.state.try_start_proactive(session=mgr.session)
    ok = await mgr._deliver_agent_callbacks_text([cb_a, cb_b])
    await mgr.state.fire(ProactivePhase.IDLE if False else __import__("main_logic.session_state", fromlist=["SessionEvent"]).SessionEvent.PROACTIVE_DONE)
    assert ok is True
    commits = [f for f in ws.sent if f.get("type") == "task_outcome_commit"]
    assert [c["delivery_id"] for c in commits] == ["del-a", "del-b"]
    assert all(c["mode"] == "attach" and c["turn_id"] == mgr.current_speech_id for c in commits)

    # 2. Model ran tool without visible text (delivered=True, text_committed=False) -> mode="standalone" + block.
    ws.sent.clear()
    mgr.session = _FakeOffline(speak=False, delivered=True)
    cb_silent_model = {
        "_callback_delivery_id": "del-silent",
        "_task_outcome_block": _sample_outcome_block("comm-silent"),
        "_task_outcome_staged": True,
        "origin": "task_result",
        "channel": "task_agent",
        "status": "completed",
        "summary": "Tool only",
        "spoken_brief": "Tool only",
    }
    assert await mgr.state.try_start_proactive(session=mgr.session)
    ok2 = await mgr._deliver_agent_callbacks_text([cb_silent_model])
    await mgr.state.fire(__import__("main_logic.session_state", fromlist=["SessionEvent"]).SessionEvent.PROACTIVE_DONE)
    assert ok2 is True
    commits2 = [f for f in ws.sent if f.get("type") == "task_outcome_commit"]
    assert len(commits2) == 1
    assert commits2[0]["delivery_id"] == "del-silent"
    assert commits2[0]["mode"] == "standalone"
    assert commits2[0]["block"]["commissionId"] == "comm-silent"

    # 3. prompt_ephemeral returns False (no output at all) -> mode="standalone" + block.
    ws.sent.clear()
    mgr.session = _FakeOffline(speak=False, delivered=False)
    cb_no_out = {
        "_callback_delivery_id": "del-none",
        "_task_outcome_block": _sample_outcome_block("comm-none"),
        "_task_outcome_staged": True,
        "origin": "task_result",
        "channel": "task_agent",
        "status": "completed",
        "summary": "No reply",
        "spoken_brief": "No reply",
    }
    assert await mgr.state.try_start_proactive(session=mgr.session)
    ok3 = await mgr._deliver_agent_callbacks_text([cb_no_out])
    await mgr.state.fire(__import__("main_logic.session_state", fromlist=["SessionEvent"]).SessionEvent.PROACTIVE_DONE)
    assert ok3 is False
    commits3 = [f for f in ws.sent if f.get("type") == "task_outcome_commit"]
    assert len(commits3) == 1
    assert commits3[0]["delivery_id"] == "del-none"
    assert commits3[0]["mode"] == "standalone"
    assert commits3[0]["block"]["commissionId"] == "comm-none"


@pytest.mark.asyncio
async def test_voice_proactive_attaches_and_expiry_goodbye_supersede_switch_clear_lifecycle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify voice attach, goodbye_silent/expiry standalone, and supersede/switch/clear withdraw."""
    ws = _ConnectedWS()
    mgr = _OutcomeManager(ws)

    # 1. Goodbye silent -> immediate standalone with fallback block.
    mgr.goodbye_silent = True
    cb_bye = {
        "_callback_delivery_id": "del-bye",
        "_task_outcome_block": _sample_outcome_block("comm-bye"),
        "_task_outcome_staged": True,
        "origin": "task_result",
        "channel": "task_agent",
        "status": "completed",
        "summary": "Finished while cat",
    }
    mgr.submit_proactive_callback(cb_bye)
    await mgr.flush_bg()
    assert any(
        f.get("type") == "task_outcome_commit"
        and f.get("delivery_id") == "del-bye"
        and f.get("mode") == "standalone"
        and f.get("block", {}).get("commissionId") == "comm-bye"
        for f in ws.sent
    )

    # 2. Expired proactive callback -> standalone with fallback block (NEVER withdraw!).
    ws.sent.clear()
    mgr.goodbye_silent = False
    cb_exp = {
        "_callback_delivery_id": "del-exp",
        "_task_outcome_block": _sample_outcome_block("comm-exp"),
        "_task_outcome_staged": True,
        CALLBACK_EXPIRES_AT_KEY: time.monotonic() - 10.0,
        "origin": "event",
        "status": "completed",
        "summary": "Expired",
    }
    mgr.pending_agent_callbacks.append(cb_exp)
    mgr.filter_deliverable_callbacks([cb_exp])
    await mgr.flush_bg()
    exp_commits = [f for f in ws.sent if f.get("delivery_id") == "del-exp"]
    assert len(exp_commits) == 1
    assert exp_commits[0]["mode"] == "standalone"
    assert exp_commits[0]["block"]["commissionId"] == "comm-exp"

    # 3. Same-commission update supersede -> mode="withdraw" for older staged card.
    ws.sent.clear()
    cb_old = {
        "_callback_delivery_id": "del-old",
        "task_id": "comm-same",
        "coalesce_key": "comm:comm-same",
        "_task_outcome_block": _sample_outcome_block("comm-same"),
        "_task_outcome_staged": True,
        "origin": "task_result",
        "channel": "task_agent",
        "status": "completed",
        "summary": "Old snapshot",
    }
    cb_new = {
        "_callback_delivery_id": "del-new",
        "task_id": "comm-same",
        "coalesce_key": "comm:comm-same",
        "_task_outcome_block": _sample_outcome_block("comm-same"),
        "_task_outcome_staged": True,
        "origin": "task_result",
        "channel": "task_agent",
        "status": "completed",
        "summary": "New snapshot",
    }
    mgr.enqueue_agent_callback(cb_old)
    mgr.enqueue_agent_callback(cb_new)
    await mgr.flush_bg()
    old_commits = [f for f in ws.sent if f.get("delivery_id") == "del-old"]
    assert len(old_commits) == 1
    assert old_commits[0]["mode"] == "withdraw"
    assert "block" not in old_commits[0]

    # 4. Character switch (switch_current_catgirl_fast) -> withdraw staged cards on previous character.
    ws.sent.clear()
    monkeypatch.setattr(character_runtime, "her_name", "Neko")

    async def _fake_refresh() -> None:
        character_runtime.her_name = "OtherNeko"

    monkeypatch.setattr(character_runtime, "_refresh_character_globals", _fake_refresh)
    monkeypatch.setattr(character_runtime, "_get_session_manager", lambda name: mgr if name == "Neko" else None)
    import services.chat_sync.runtime as sync_rt

    monkeypatch.setattr(sync_rt, "wake_desktop_chat_sync_scheduler", lambda _cm: None)

    await character_runtime.switch_current_catgirl_fast()
    switch_commits = [f for f in ws.sent if f.get("delivery_id") == "del-new"]
    assert len(switch_commits) == 1
    assert switch_commits[0]["mode"] == "withdraw"

    # 5. Voice proactive delivery attaches to rotated speech_id after ack grace window.
    ws.sent.clear()
    monkeypatch.setattr("main_logic.core.proactive._VOICE_PROACTIVE_ACK_GRACE_S", 0.01)

    class _FakeRealtime(OmniRealtimeClient):
        def __init__(self) -> None:
            self._user_recent_activity_time = 0.0
            self._user_recent_activity_window = 0.0
            self._proactive_inject_awaiting_outcome = False
            self._inject_rejection_handlers: dict[str, Any] = {}
            self.on_sid_rotate = self._rotate
            self.injected: list[str] = []

        async def _rotate(self) -> None:
            mgr.current_speech_id = "voice-turn-99"

        def is_active_response(self) -> bool:
            return False

        async def inject_text_and_request_response(self, instruction: str, **_kw: Any) -> None:
            self.injected.append(instruction)

    mgr.session = _FakeRealtime()
    mgr.pending_agent_callbacks.clear()
    mgr.pending_extra_replies.clear()
    cb_voice = {
        "_callback_delivery_id": "del-voice",
        "_task_outcome_block": _sample_outcome_block("comm-voice"),
        "_task_outcome_staged": True,
        "origin": "task_result",
        "channel": "task_agent",
        "status": "completed",
        "summary": "Voice task done",
        "spoken_brief": "Voice task done",
    }
    mgr.enqueue_agent_callback(cb_voice)
    assert await mgr.trigger_agent_callbacks() is True
    await asyncio.sleep(0.05)
    await mgr.flush_bg()
    voice_commits = [f for f in ws.sent if f.get("delivery_id") == "del-voice"]
    assert len(voice_commits) == 1
    assert voice_commits[0]["mode"] == "attach"
    assert voice_commits[0]["turn_id"] == "voice-turn-99"
    # Verify lockstep dual-queue invariant: both queues pruned on voice inject success.
    assert mgr.pending_agent_callbacks == []
    assert mgr.pending_extra_replies == []

    # 6. Clear chat (_start_session_reset_state_for_new) withdraws staged card.
    ws.sent.clear()
    cb_clear = {
        "_callback_delivery_id": "del-clear",
        "_task_outcome_block": _sample_outcome_block("comm-clear"),
        "_task_outcome_staged": True,
        "origin": "task_result",
        "channel": "task_agent",
        "status": "completed",
        "summary": "Before clear",
    }
    mgr.pending_agent_callbacks = [cb_clear]
    mgr.input_cache_lock = asyncio.Lock()
    mgr.pending_input_data = []
    mgr._current_start_request = lambda: None
    mgr._check_start_operation = lambda *_a, **_kw: None
    mgr._clear_pending_context_appends = lambda **_kw: None
    await LifecycleMixin._start_session_reset_state_for_new(mgr)
    clear_commits = [f for f in ws.sent if f.get("delivery_id") == "del-clear"]
    assert len(clear_commits) == 1
    assert clear_commits[0]["mode"] == "withdraw"
    assert cb_clear["_task_outcome_committed"] is True


@pytest.mark.asyncio
async def test_proactive_delivery_manager_ttl_drop_emits_standalone_commit() -> None:
    """When ProactiveDeliveryManager drops a staged callback via TTL, ack watcher emits standalone commit."""
    ws = _ConnectedWS()
    mgr = _OutcomeManager(ws)
    # Configure a tiny TTL with release blocked so the manager expires the item cleanly.
    mgr.proactive_manager = ProactiveDeliveryManager(
        deliver=mgr._deliver_proactive_batch,
        name="Neko",
        min_gap_s=0.0,
        ttl_s=0.05,
        can_release=lambda: False,
    )
    cb = {
        "_callback_delivery_id": "del-ttl-drop",
        "_task_outcome_block": _sample_outcome_block("comm-ttl"),
        "_task_outcome_staged": True,
        "origin": "task_result",
        "channel": "task_agent",
        "status": "completed",
        "summary": "Dropped by pacing TTL",
    }
    mgr.submit_proactive_callback(cb)
    await asyncio.sleep(0.12)
    # Trigger a wake/sweep so the manager drops expired items cleanly.
    mgr.proactive_manager.on_playback_end()
    await asyncio.sleep(0.05)
    await mgr.flush_bg()
    commits = [f for f in ws.sent if f.get("delivery_id") == "del-ttl-drop"]
    assert len(commits) == 1
    assert commits[0]["type"] == "task_outcome_commit"
    assert commits[0]["mode"] == "standalone"
    assert commits[0]["block"]["commissionId"] == "comm-ttl"


@pytest.mark.asyncio
async def test_nekopower_question_output_hint_honesty_gate_and_commission_ref(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Question output_hint is attached only when nekopower_question WS frame succeeded, with commission_ref forwarded."""
    base_event: dict[str, Any] = {
        "event_type": "proactive_message",
        "lanlan_name": "Neko",
        "task_id": "comm-plan-1",
        "title": "Refactor login flow",
        "channel": "nekopower",
        "source_kind": "system",
        "text": "The familiar drafted a 4-step plan for Refactor login flow.",
        "delivery_mode": "proactive",
        "visibility": [],
        "commission_ref": {"page": "commission", "commission": "comm-plan-1", "tab": "plan"},
        "question": {
            "id": "q-plan-1",
            "kind": "question",
            "plan_approval": True,
            "plan_steps": 4,
            "output_hint": "The full plan is already in the detail view.",
            "questions": [{"question": "Refactor login flow (4 steps)"}],
        },
    }

    # Connected WS -> nekopower_question frame carries commission_ref AND callback gets output_hint.
    ws_ok = _ConnectedWS()
    mgr_ok = _OutcomeManager(ws_ok)
    submitted_ok: list[dict[str, Any]] = []
    mgr_ok.submit_proactive_callback = lambda cb, **_kw: submitted_ok.append(cb)  # type: ignore[method-assign]
    monkeypatch.setattr(character_runtime, "_get_session_manager", lambda name: mgr_ok if name == "Neko" else None)

    await character_runtime._handle_agent_event(dict(base_event))

    q_frames = [f for f in ws_ok.sent if f.get("type") == "nekopower_question"]
    assert len(q_frames) == 1
    assert q_frames[0]["commission_ref"] == {"page": "commission", "commission": "comm-plan-1", "tab": "plan"}
    assert len(submitted_ok) == 1
    assert submitted_ok[0].get("output_hint") == "The full plan is already in the detail view."

    # Disconnected WS -> nekopower_question send fails -> output_hint MUST be withheld.
    mgr_off = _OutcomeManager(ws=None)
    submitted_off: list[dict[str, Any]] = []
    mgr_off.submit_proactive_callback = lambda cb, **_kw: submitted_off.append(cb)  # type: ignore[method-assign]
    monkeypatch.setattr(character_runtime, "_get_session_manager", lambda name: mgr_off if name == "Neko" else None)

    await character_runtime._handle_agent_event(dict(base_event))

    assert len(submitted_off) == 1
    assert not submitted_off[0].get("output_hint")


@pytest.mark.asyncio
async def test_empty_text_task_result_commits_standalone_immediately(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Proactive task_agent result with empty text/summary flushes staged task_outcome as standalone."""
    ws = _ConnectedWS()
    mgr = _OutcomeManager(ws)
    submitted: list[dict[str, Any]] = []
    mgr.submit_proactive_callback = lambda cb, **_kw: submitted.append(cb)  # type: ignore[method-assign]
    monkeypatch.setattr(character_runtime, "_get_session_manager", lambda name: mgr if name == "Neko" else None)

    event: dict[str, Any] = {
        "event_type": "task_result",
        "lanlan_name": "Neko",
        "task_id": "comm-empty-err",
        "channel": CHANNEL_TASK_AGENT,
        "status": "failed",
        "success": False,
        "title": "Run migration",
        "source_kind": "task_agent",
        "source_name": "Run migration",
        "text": "",
        "summary": "",
        "detail": "",
        "error_message": "Migration failed: locked table",
        "delivery_mode": "proactive",
        "commission_ref": {"page": "commission", "commission": "comm-empty-err", "tab": "overview"},
    }

    await character_runtime._handle_agent_event(event)

    assert submitted == []
    stage_frames = [f for f in ws.sent if f.get("type") == "task_outcome_stage"]
    commit_frames = [f for f in ws.sent if f.get("type") == "task_outcome_commit"]
    assert len(stage_frames) == 1
    assert len(commit_frames) == 1
    assert commit_frames[0]["delivery_id"] == stage_frames[0]["delivery_id"]
    assert commit_frames[0]["mode"] == "standalone"
    assert commit_frames[0]["block"]["commissionId"] == "comm-empty-err"
    assert commit_frames[0]["block"]["status"] == "failed"


@pytest.mark.asyncio
async def test_direct_reply_task_result_commits_attach_with_fallback_block(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """direct_reply=True task_agent result commits its staged task_outcome with mode='attach', turn_id, and block."""
    ws = _ConnectedWS()
    mgr = _OutcomeManager(ws)
    sent_direct: list[dict[str, Any]] = []
    completed_direct: list[dict[str, Any]] = []

    async def _rotate() -> None:
        mgr.current_speech_id = "direct-sid-77"

    async def _send_resp(text: str, is_first: bool, **kwargs: Any) -> bool:
        sent_direct.append({"text": text, "is_first": is_first, **kwargs})
        return True

    async def _complete(**kwargs: Any) -> None:
        completed_direct.append(kwargs)

    mgr.rotate_speech_id_for_response_done = _rotate  # type: ignore[attr-defined]
    mgr.send_lanlan_response = _send_resp  # type: ignore[attr-defined]
    mgr.handle_proactive_complete = _complete  # type: ignore[attr-defined]
    monkeypatch.setattr(character_runtime, "_get_session_manager", lambda name: mgr if name == "Neko" else None)

    event: dict[str, Any] = {
        "event_type": "task_result",
        "lanlan_name": "Neko",
        "task_id": "comm-direct-1",
        "channel": CHANNEL_TASK_AGENT,
        "status": "completed",
        "success": True,
        "title": "Apply lint fixes",
        "source_kind": "task_agent",
        "source_name": "Apply lint fixes",
        "text": "Lint fixes applied.",
        "summary": "Lint fixes applied.",
        "detail": "Lint fixes applied.",
        "direct_reply": True,
        "has_diff": True,
        "landed_files_count": 2,
        "highlights": ["Fixed 2 files"],
        "delivery_mode": "proactive",
        "commission_ref": {"page": "commission", "commission": "comm-direct-1", "tab": "diff"},
    }

    await character_runtime._handle_agent_event(event)

    assert len(sent_direct) == 1
    assert sent_direct[0]["turn_id"] == "direct-sid-77"
    assert len(completed_direct) == 1
    stage_frames = [f for f in ws.sent if f.get("type") == "task_outcome_stage"]
    commit_frames = [f for f in ws.sent if f.get("type") == "task_outcome_commit"]
    assert len(stage_frames) == 1
    assert len(commit_frames) == 1
    assert commit_frames[0]["delivery_id"] == stage_frames[0]["delivery_id"]
    assert commit_frames[0]["mode"] == "attach"
    assert commit_frames[0]["turn_id"] == "direct-sid-77"
    assert commit_frames[0]["block"]["commissionId"] == "comm-direct-1"


@pytest.mark.asyncio
async def test_attach_commit_includes_fallback_block_after_ws_reconnect() -> None:
    """mode='attach' carries fallback block so a fresh WS after reconnect never drops the card."""
    ws_before = _ConnectedWS()
    mgr = _OutcomeManager(ws_before)
    block = _sample_outcome_block("comm-reconn")
    assert await mgr.stage_task_outcome("del-reconn", block) is True
    cb = {
        "_callback_delivery_id": "del-reconn",
        "_task_outcome_block": block,
        "_task_outcome_staged": True,
        "origin": "task_result",
        "channel": "task_agent",
        "status": "completed",
        "summary": "Done before reconnect",
    }

    # Simulate frontend WebSocket disconnect + reconnect with empty staged map.
    ws_after = _ConnectedWS()
    mgr.websocket = ws_after

    assert await mgr._acommit_callback_task_outcome(cb, mode="attach", turn_id="turn-reconn-9") is True
    commit_frames = [f for f in ws_after.sent if f.get("type") == "task_outcome_commit"]
    assert len(commit_frames) == 1
    assert commit_frames[0]["delivery_id"] == "del-reconn"
    assert commit_frames[0]["mode"] == "attach"
    assert commit_frames[0]["turn_id"] == "turn-reconn-9"
    assert commit_frames[0]["block"]["commissionId"] == "comm-reconn"
