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
    ProactiveDeliveryManager,
    resolve_callback_delivery_ack,
)
from main_logic.session_state import SessionEvent, SessionStateMachine
from main_routers import agent_media_router
from nekopower.host.media_artifacts import MEDIA_ARTIFACTS_OUTPUT_HINT
from nekopower.host.reports import CHANNEL_TASK_AGENT


class _VirtualTimerHandle:
    def __init__(self, fire_at: float, seq: int, callback: Any, args: tuple[Any, ...]) -> None:
        self.fire_at = fire_at
        self.seq = seq
        self.callback = callback
        self.args = args
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    def cancelled(self) -> bool:
        return self._cancelled


class _VirtualProactiveTimers:
    """Deterministic virtual call_later clock scoped to main_logic.core.proactive."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from main_logic.core import proactive as proactive_mod
        from tests.fake_clock import patch_module_asyncio

        self.now = 0.0
        self._seq = 0
        self._handles: list[_VirtualTimerHandle] = []
        timers = self

        class _LoopProxy:
            def __init__(self, real_loop: asyncio.AbstractEventLoop) -> None:
                self._real = real_loop

            def call_later(
                self, delay: float, callback: Any, *args: Any, context: Any = None
            ) -> _VirtualTimerHandle:
                timers._seq += 1
                handle = _VirtualTimerHandle(
                    timers.now + max(0.0, float(delay)),
                    timers._seq,
                    callback,
                    args,
                )
                timers._handles.append(handle)
                return handle

            def __getattr__(self, name: str) -> Any:
                return getattr(self._real, name)

        real_get_running_loop = asyncio.get_running_loop
        patch_module_asyncio(
            monkeypatch,
            proactive_mod,
            get_running_loop=lambda: _LoopProxy(real_get_running_loop()),
        )

    async def advance(self, seconds: float) -> None:
        target = self.now + max(0.0, float(seconds))
        while True:
            due = [h for h in self._handles if not h._cancelled and h.fire_at <= target]
            if not due:
                break
            due.sort(key=lambda h: (h.fire_at, h.seq))
            nxt = due[0]
            self._handles.remove(nxt)
            self.now = max(self.now, nxt.fire_at)
            if not nxt._cancelled:
                nxt.callback(*nxt.args)
                await asyncio.sleep(0)
        self.now = target
        await asyncio.sleep(0)


class _ConnectedWS:
    client_state = WebSocketState.CONNECTED

    def __init__(self, *, fail: bool = False, caps: str | None = "task_outcome,spoken_delta") -> None:
        self.fail = fail
        self.query_params = {"caps": caps} if caps else {}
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
        return bool(self.websocket and not getattr(self.websocket, "fail", False))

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
        @classmethod
        def create(cls, *, speak: bool, delivered: bool) -> "_FakeOffline":
            obj = cls.__new__(cls)
            obj.speak = speak
            obj.delivered = delivered
            obj.llm = None
            return obj

        async def prompt_ephemeral(self, instruction, *, images=None, on_committed=None, on_committed_text=None):
            if self.speak and on_committed_text is not None:
                on_committed_text("Done!")
            if self.delivered and on_committed is not None:
                on_committed()
            return self.delivered

    # 1. Model speaks -> mode="attach" with matching turn_id for merged batch in order.
    mgr.session = _FakeOffline.create(speak=True, delivered=True)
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
    await mgr.state.fire(SessionEvent.PROACTIVE_DONE)
    assert ok is True
    commits = [f for f in ws.sent if f.get("type") == "task_outcome_commit"]
    assert [c["delivery_id"] for c in commits] == ["del-a", "del-b"]
    assert all(c["mode"] == "attach" and c["turn_id"] == mgr.current_speech_id for c in commits)

    # 2. Model ran tool without visible text (delivered=True, text_committed=False) -> mode="standalone" + block.
    ws.sent.clear()
    mgr.session = _FakeOffline.create(speak=False, delivered=True)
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
    await mgr.state.fire(SessionEvent.PROACTIVE_DONE)
    assert ok2 is True
    commits2 = [f for f in ws.sent if f.get("type") == "task_outcome_commit"]
    assert len(commits2) == 1
    assert commits2[0]["delivery_id"] == "del-silent"
    assert commits2[0]["mode"] == "standalone"
    assert commits2[0]["block"]["commissionId"] == "comm-silent"

    # 3. prompt_ephemeral returns False (no output at all) -> mode="standalone" + block.
    ws.sent.clear()
    mgr.session = _FakeOffline.create(speak=False, delivered=False)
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
    await mgr.state.fire(SessionEvent.PROACTIVE_DONE)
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
    timers = _VirtualProactiveTimers(monkeypatch)
    monkeypatch.setattr("main_logic.core.proactive._VOICE_PROACTIVE_ACK_GRACE_S", 0.05)

    class _FakeRealtime(OmniRealtimeClient):
        @classmethod
        def create(cls) -> "_FakeRealtime":
            obj = cls.__new__(cls)
            obj._user_recent_activity_time = 0.0
            obj._user_recent_activity_window = 0.0
            obj._proactive_inject_awaiting_outcome = False
            obj._inject_rejection_handlers = {}
            obj.on_sid_rotate = obj._rotate
            obj.injected = []
            return obj

        async def _rotate(self) -> None:
            mgr.current_speech_id = "voice-turn-99"

        def is_active_response(self) -> bool:
            return False

        async def inject_text_and_request_response(self, instruction: str, **_kw: Any) -> None:
            self.injected.append(instruction)
            # Simulate provider emitting the spoken reply text on the rotated turn id.
            mgr._note_voice_reply_turn_emitted(mgr.current_speech_id)

    mgr.session = _FakeRealtime.create()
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
    await timers.advance(0.06)
    await mgr.flush_bg()
    voice_commits = [f for f in ws.sent if f.get("delivery_id") == "del-voice"]
    assert len(voice_commits) == 1
    assert voice_commits[0]["mode"] == "attach"
    assert voice_commits[0]["turn_id"] == "voice-turn-99"
    # Verify lockstep dual-queue invariant: both queues pruned on voice inject success.
    assert mgr.pending_agent_callbacks == []
    assert mgr.pending_extra_replies == []

    # 6. Clear chat (_start_session_reset_state_for_new) withdraws queued staged card
    #    non-blockingly with mark_committed=False so it re-stages and commits in the new session.
    ws.sent.clear()
    cb_clear = {
        "_callback_delivery_id": "del-clear",
        "_task_outcome_block": _sample_outcome_block("comm-clear"),
        "_task_outcome_staged": True,
        "origin": "task_result",
        "channel": "task_agent",
        "status": "completed",
        "summary": "Queued across clear",
    }
    mgr.pending_agent_callbacks = [cb_clear]
    mgr.input_cache_lock = asyncio.Lock()
    mgr.pending_input_data = []
    mgr._current_start_request = lambda: None
    mgr._check_start_operation = lambda *_a, **_kw: None
    mgr._clear_pending_context_appends = lambda **_kw: None
    await LifecycleMixin._start_session_reset_state_for_new(mgr)
    await mgr.flush_bg()
    clear_commits = [f for f in ws.sent if f.get("delivery_id") == "del-clear"]
    assert len(clear_commits) == 1
    assert clear_commits[0]["mode"] == "withdraw"
    assert cb_clear["_task_outcome_staged"] is False
    assert not cb_clear.get("_task_outcome_committed")
    # Delivering the queued callback in the new session re-stages and commits it cleanly.
    ws.sent.clear()
    assert await mgr._acommit_callback_task_outcome(cb_clear, mode="attach", turn_id="new-turn-1") is True
    assert [f.get("type") for f in ws.sent] == ["task_outcome_stage", "task_outcome_commit"]
    assert ws.sent[1]["mode"] == "attach"
    assert ws.sent[1]["turn_id"] == "new-turn-1"
    assert cb_clear["_task_outcome_committed"] is True


@pytest.mark.asyncio
async def test_proactive_delivery_manager_ttl_drop_emits_standalone_commit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When ProactiveDeliveryManager drops a staged callback via TTL, ack watcher emits standalone commit."""
    from main_logic import proactive_delivery as proactive_delivery_mod
    from tests.fake_clock import patch_module_clock

    now = [100.0]
    patch_module_clock(monkeypatch, proactive_delivery_mod, monotonic=lambda: now[0])

    ws = _ConnectedWS()
    mgr = _OutcomeManager(ws)
    # Configure a bounded TTL with release blocked so the manager expires the item cleanly.
    mgr.proactive_manager = ProactiveDeliveryManager(
        deliver=mgr._deliver_proactive_batch,
        name="Neko",
        min_gap_s=0.0,
        ttl_s=1.0,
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
    now[0] += 2.0
    # Trigger a wake/sweep so the manager drops expired items cleanly.
    mgr.proactive_manager.on_playback_end()
    # Yield a few loop turns so _pump -> ack watcher -> commit task settle deterministically.
    for _ in range(5):
        await asyncio.sleep(0)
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


@pytest.mark.asyncio
async def test_legacy_ws_without_task_outcome_cap_falls_back_to_chat_blocks_media(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Old frontends without caps=task_outcome keep #4291 chat_blocks image delivery and never receive task_outcome frames."""
    img_path = tmp_path / "legacy_chart.png"
    img_bytes = _make_png((20, 14))
    img_path.write_bytes(img_bytes)
    img_sha = hashlib.sha256(img_bytes).hexdigest()

    store = agent_media_router.AgentMediaStore()
    monkeypatch.setattr(agent_media_router, "get_agent_media_store", lambda: store)

    # 1. Legacy WS with validated image -> falls back to render_chat_blocks (chat_blocks), zero task_outcome frames, honest hint.
    ws_legacy = _ConnectedWS(caps=None)
    mgr_legacy = _OutcomeManager(ws_legacy)
    submitted: list[dict[str, Any]] = []
    mgr_legacy.submit_proactive_callback = lambda cb, **_kw: submitted.append(cb)  # type: ignore[method-assign]
    monkeypatch.setattr(character_runtime, "_get_session_manager", lambda name: mgr_legacy if name == "Neko" else None)

    media_event: dict[str, Any] = {
        "event_type": "task_result",
        "lanlan_name": "Neko",
        "task_id": "comm-legacy-img",
        "channel": CHANNEL_TASK_AGENT,
        "status": "completed",
        "success": True,
        "title": "Plot metrics",
        "source_kind": "task_agent",
        "source_name": "Plot metrics",
        "text": "Chart generated.",
        "summary": "Chart generated.",
        "detail": "Chart generated.",
        "delivery_mode": "proactive",
        "output_hint": MEDIA_ARTIFACTS_OUTPUT_HINT,
        "commission_ref": {"page": "commission", "commission": "comm-legacy-img", "tab": "artifacts"},
        "media_artifacts": [
            {
                "path": str(img_path),
                "mime": "image/png",
                "filename": "legacy_chart.png",
                "alt": "Legacy chart",
                "size_bytes": len(img_bytes),
                "sha256": img_sha,
                "width": 20,
                "height": 14,
            }
        ],
    }

    await character_runtime._handle_agent_event(media_event)

    assert not any(f.get("type") in ("task_outcome_stage", "task_outcome_commit") for f in ws_legacy.sent)
    assert len(mgr_legacy.render_chat_blocks_calls) == 1
    assert mgr_legacy.render_chat_blocks_calls[0]["blocks"][0]["type"] == "image"
    assert len(submitted) == 1
    assert submitted[0].get("output_hint") == MEDIA_ARTIFACTS_OUTPUT_HINT
    assert "_task_outcome_block" not in submitted[0]

    # 2. Legacy WS with non-media diff-only result -> zero task_outcome frames, zero render_chat_blocks, NO phantom output_hint.
    ws_legacy.sent.clear()
    mgr_legacy.render_chat_blocks_calls.clear()
    submitted.clear()
    diff_event: dict[str, Any] = {
        "event_type": "task_result",
        "lanlan_name": "Neko",
        "task_id": "comm-legacy-diff",
        "channel": CHANNEL_TASK_AGENT,
        "status": "completed",
        "success": True,
        "title": "Fix bug",
        "source_kind": "task_agent",
        "source_name": "Fix bug",
        "text": "Bug fixed.",
        "summary": "Bug fixed.",
        "detail": "Bug fixed.",
        "has_diff": True,
        "landed_files_count": 1,
        "delivery_mode": "proactive",
        "commission_ref": {"page": "commission", "commission": "comm-legacy-diff", "tab": "diff"},
    }

    await character_runtime._handle_agent_event(diff_event)

    assert not any(f.get("type") in ("task_outcome_stage", "task_outcome_commit") for f in ws_legacy.sent)
    assert mgr_legacy.render_chat_blocks_calls == []
    assert len(submitted) == 1
    assert not submitted[0].get("output_hint")
    # Defense-in-depth: direct stage/commit calls against legacy WS return False.
    assert await mgr_legacy.stage_task_outcome("del-x", _sample_outcome_block("comm-x")) is False
    assert await mgr_legacy.commit_task_outcome("del-x", mode="standalone", block=_sample_outcome_block("comm-x")) is False


@pytest.mark.asyncio
async def test_failed_commit_releases_eligibility_and_retries_on_reconnect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Offline commit failures never stamp _task_outcome_committed=True and flush once WS reconnects (passive/silent/proactive)."""
    # 1. Passive delivery while WS disconnected -> _task_outcome_committed=False; reconnect flush delivers once.
    mgr_passive = _OutcomeManager(ws=None)
    monkeypatch.setattr(character_runtime, "_get_session_manager", lambda name: mgr_passive if name == "Neko" else None)

    passive_event: dict[str, Any] = {
        "event_type": "task_result",
        "lanlan_name": "Neko",
        "task_id": "comm-passive-off",
        "channel": CHANNEL_TASK_AGENT,
        "status": "completed",
        "success": True,
        "title": "Index files",
        "source_kind": "task_agent",
        "source_name": "Index files",
        "text": "Indexed.",
        "summary": "Indexed.",
        "detail": "Indexed.",
        "has_diff": True,
        "landed_files_count": 1,
        "delivery_mode": "passive",
        "commission_ref": {"page": "commission", "commission": "comm-passive-off", "tab": "diff"},
    }
    await character_runtime._handle_agent_event(passive_event)
    assert len(mgr_passive.pending_agent_callbacks) == 1
    cb_passive = mgr_passive.pending_agent_callbacks[0]
    assert cb_passive["_task_outcome_committed"] is False

    # 2. Silent delivery while WS disconnected -> buffered in _pending_task_outcome_commits.
    silent_event = {**passive_event, "task_id": "comm-silent-off", "delivery_mode": "silent"}
    await character_runtime._handle_agent_event(silent_event)

    # 3. Proactive commit failure while WS failing -> releases eligibility, retries cleanly after reconnect.
    ws_fail = _ConnectedWS(fail=True)
    mgr_passive.websocket = ws_fail
    cb_pro = {
        "_callback_delivery_id": "del-pro-retry",
        "_task_outcome_block": _sample_outcome_block("comm-pro-retry"),
        "_task_outcome_staged": True,
        "origin": "task_result",
        "channel": "task_agent",
        "status": "completed",
        "summary": "Proactive retry",
    }
    assert await mgr_passive._acommit_callback_task_outcome(cb_pro, mode="standalone") is False
    assert not cb_pro.get("_task_outcome_committed")
    assert not cb_pro.get("_task_outcome_committing")

    # WS reconnects -> flush delivers passive, silent, and proactive cards exactly once each.
    ws_back = _ConnectedWS()
    mgr_passive.websocket = ws_back
    flushed = await mgr_passive.flush_pending_task_outcome_commits()
    await mgr_passive.flush_bg()
    assert flushed == 3
    committed_cids = {
        f["block"]["commissionId"]
        for f in ws_back.sent
        if f.get("type") == "task_outcome_commit" and f.get("mode") == "standalone"
    }
    assert committed_cids == {"comm-passive-off", "comm-silent-off", "comm-pro-retry"}
    assert len([f for f in ws_back.sent if f.get("type") == "task_outcome_commit"]) == 3
    assert cb_passive["_task_outcome_committed"] is True
    assert cb_pro["_task_outcome_committed"] is True
    # Subsequent flush is a no-op (no duplicates).
    assert await mgr_passive.flush_pending_task_outcome_commits() == 0


@pytest.mark.asyncio
async def test_prompt_ephemeral_exception_before_output_commits_standalone_while_preserving_retry() -> None:
    """When prompt_ephemeral raises before visible output, companion cards commit standalone while exception propagates."""
    ws = _ConnectedWS()
    mgr = _OutcomeManager(ws)

    class _ExplodingOffline(OmniOfflineClient):
        @classmethod
        def create(cls) -> "_ExplodingOffline":
            obj = cls.__new__(cls)
            obj.llm = None
            return obj

        async def prompt_ephemeral(self, instruction, *, images=None, on_committed=None, on_committed_text=None):
            raise RuntimeError("upstream LLM 503")

    mgr.session = _ExplodingOffline.create()
    cb = {
        "_callback_delivery_id": "del-exc",
        "_task_outcome_block": _sample_outcome_block("comm-exc"),
        "_task_outcome_staged": True,
        "origin": "task_result",
        "channel": "task_agent",
        "status": "completed",
        "summary": "Finished before LLM outage",
        "spoken_brief": "Finished before LLM outage",
    }
    assert await mgr.state.try_start_proactive(session=mgr.session)
    with pytest.raises(RuntimeError, match="upstream LLM 503"):
        await mgr._deliver_agent_callbacks_text([cb])
    await mgr.state.fire(SessionEvent.PROACTIVE_DONE)

    commits = [f for f in ws.sent if f.get("type") == "task_outcome_commit"]
    assert len(commits) == 1
    assert commits[0]["delivery_id"] == "del-exc"
    assert commits[0]["mode"] == "standalone"
    assert commits[0]["block"]["commissionId"] == "comm-exc"


@pytest.mark.asyncio
async def test_coalesce_preserves_card_for_different_commission_or_text_only_update() -> None:
    """Only a newer callback for the SAME commission WITH a replacement card withdraws the older card."""
    ws = _ConnectedWS()
    mgr = _OutcomeManager(ws)

    # 1. Different commission sharing coalesce_key -> old card commits standalone (NEVER withdraw).
    cb_a = {
        "_callback_delivery_id": "del-comm-a",
        "task_id": "comm-A",
        "coalesce_key": "shared:key",
        "_task_outcome_block": _sample_outcome_block("comm-A"),
        "_task_outcome_staged": True,
        "origin": "task_result",
        "channel": "task_agent",
        "status": "completed",
        "summary": "A finished",
    }
    cb_b = {
        "_callback_delivery_id": "del-comm-b",
        "task_id": "comm-B",
        "coalesce_key": "shared:key",
        "_task_outcome_block": _sample_outcome_block("comm-B"),
        "_task_outcome_staged": True,
        "origin": "task_result",
        "channel": "task_agent",
        "status": "completed",
        "summary": "B finished",
    }
    mgr.enqueue_agent_callback(cb_a)
    mgr.enqueue_agent_callback(cb_b)
    await mgr.flush_bg()
    a_commits = [f for f in ws.sent if f.get("delivery_id") == "del-comm-a"]
    assert len(a_commits) == 1
    assert a_commits[0]["mode"] == "standalone"
    assert a_commits[0]["block"]["commissionId"] == "comm-A"

    # 2. Same commission sending a text-only follow-up (no replacement card) -> old screenshot card commits standalone!
    ws.sent.clear()
    cb_c_card = {
        "_callback_delivery_id": "del-comm-c-card",
        "task_id": "comm-C",
        "coalesce_key": "comm:C",
        "_task_outcome_block": _sample_outcome_block("comm-C"),
        "_task_outcome_staged": True,
        "origin": "task_result",
        "channel": "task_agent",
        "status": "completed",
        "summary": "C with screenshot",
    }
    cb_c_text_only = {
        "task_id": "comm-C",
        "coalesce_key": "comm:C",
        "origin": "task_result",
        "channel": "task_agent",
        "status": "completed",
        "summary": "C text-only follow-up",
    }
    mgr.enqueue_agent_callback(cb_c_card)
    mgr.enqueue_agent_callback(cb_c_text_only)
    await mgr.flush_bg()
    c_commits = [f for f in ws.sent if f.get("delivery_id") == "del-comm-c-card"]
    assert len(c_commits) == 1
    assert c_commits[0]["mode"] == "standalone"
    assert c_commits[0]["block"]["commissionId"] == "comm-C"

    # 3. Pull-model _retract_stale_coalesced with different commission -> standalone, not withdraw.
    ws.sent.clear()
    cb_d_old = {
        "_callback_delivery_id": "del-comm-d",
        "task_id": "comm-D",
        "coalesce_key": "pull:key",
        "_coalesce_submit_seq": 1,
        "_task_outcome_block": _sample_outcome_block("comm-D"),
        "_task_outcome_staged": True,
        "origin": "task_result",
        "channel": "task_agent",
        "status": "completed",
        "summary": "D checked out",
    }
    cb_e_new = {
        "_callback_delivery_id": "del-comm-e",
        "task_id": "comm-E",
        "coalesce_key": "pull:key",
        "_coalesce_submit_seq": 2,
        "_task_outcome_block": _sample_outcome_block("comm-E"),
        "_task_outcome_staged": True,
        "origin": "task_result",
        "channel": "task_agent",
        "status": "completed",
        "summary": "E newer",
    }
    mgr._note_coalesce_submission("pull:key", 2)
    mgr._note_coalesce_card_submission("pull:key", 2, cb_e_new)
    assert mgr._retract_stale_coalesced([cb_d_old]) is True
    await mgr.flush_bg()
    d_commits = [f for f in ws.sent if f.get("delivery_id") == "del-comm-d"]
    assert len(d_commits) == 1
    assert d_commits[0]["mode"] == "standalone"


@pytest.mark.asyncio
async def test_takeover_live_inbox_discard_settle_and_withdraw_close_task_outcome() -> None:
    """Takeover sink (LiveInbox) discard, settle(True), and withdraw all close staged task_outcome cards cleanly."""
    ws = _ConnectedWS()
    mgr = _OutcomeManager(ws)
    inbox_items: list[dict[str, Any]] = []
    mgr._takeover_active = True
    mgr._takeover_callback_sink = lambda cb: (inbox_items.append(cb), True)[1]

    # 1. Discarded by inbox (ack False) -> standalone commit.
    cb_disc = {
        "_callback_delivery_id": "del-inbox-disc",
        "_task_outcome_block": _sample_outcome_block("comm-inbox-disc"),
        "_task_outcome_staged": True,
        "origin": "task_result",
        "channel": "task_agent",
        "status": "completed",
        "summary": "Inbox discard",
    }
    mgr.submit_proactive_callback(cb_disc)
    assert len(inbox_items) == 1
    resolve_callback_delivery_ack(cb_disc, False)
    await asyncio.sleep(0.01)
    await mgr.flush_bg()
    disc_commits = [f for f in ws.sent if f.get("delivery_id") == "del-inbox-disc"]
    assert len(disc_commits) == 1
    assert disc_commits[0]["mode"] == "standalone"

    # 2. Taken & settled by takeover route (ack True) -> standalone commit.
    ws.sent.clear()
    cb_settle = {
        "_callback_delivery_id": "del-inbox-settle",
        "_task_outcome_block": _sample_outcome_block("comm-inbox-settle"),
        "_task_outcome_staged": True,
        "origin": "task_result",
        "channel": "task_agent",
        "status": "completed",
        "summary": "Inbox spoken",
    }
    mgr.submit_proactive_callback(cb_settle)
    resolve_callback_delivery_ack(cb_settle, True)
    await asyncio.sleep(0.01)
    await mgr.flush_bg()
    settle_commits = [f for f in ws.sent if f.get("delivery_id") == "del-inbox-settle"]
    assert len(settle_commits) == 1
    assert settle_commits[0]["mode"] == "standalone"

    # 3. Sitting in inbox during character switch -> withdraw_staged_task_outcomes covers tracked inbox callbacks!
    ws.sent.clear()
    cb_held = {
        "_callback_delivery_id": "del-inbox-held",
        "_task_outcome_block": _sample_outcome_block("comm-inbox-held"),
        "_task_outcome_staged": True,
        "origin": "task_result",
        "channel": "task_agent",
        "status": "completed",
        "summary": "Inbox held",
    }
    mgr.submit_proactive_callback(cb_held)
    withdrawn = await mgr.withdraw_staged_task_outcomes(mark_committed=False)
    assert withdrawn == 1
    held_commits = [f for f in ws.sent if f.get("delivery_id") == "del-inbox-held"]
    assert len(held_commits) == 1
    assert held_commits[0]["mode"] == "withdraw"


@pytest.mark.asyncio
async def test_clear_chat_non_blocking_withdraw_and_drops_inflight_voice_timer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """_start_session_reset_state_for_new never awaits slow WS withdraw and invalidates in-flight voice ack timers."""
    ws_slow_gate = asyncio.Event()

    class _SlowWS(_ConnectedWS):
        async def send_json(self, payload: dict[str, Any]) -> None:
            if payload.get("mode") == "withdraw":
                await ws_slow_gate.wait()
            await super().send_json(payload)

    ws = _SlowWS()
    mgr = _OutcomeManager(ws)
    timers = _VirtualProactiveTimers(monkeypatch)
    monkeypatch.setattr("main_logic.core.proactive._VOICE_PROACTIVE_ACK_GRACE_S", 0.05)

    class _FakeRealtimeGen(OmniRealtimeClient):
        @classmethod
        def create(cls) -> "_FakeRealtimeGen":
            obj = cls.__new__(cls)
            obj._user_recent_activity_time = 0.0
            obj._user_recent_activity_window = 0.0
            obj._proactive_inject_awaiting_outcome = False
            obj._inject_rejection_handlers = {}
            obj.on_sid_rotate = obj._rotate
            return obj

        async def _rotate(self) -> None:
            mgr.current_speech_id = "old-voice-turn"

        def is_active_response(self) -> bool:
            return False

        async def inject_text_and_request_response(self, instruction: str, **_kw: Any) -> None:
            return None

    mgr.session = _FakeRealtimeGen.create()
    cb_inflight = {
        "_callback_delivery_id": "del-voice-old",
        "_task_outcome_block": _sample_outcome_block("comm-voice-old"),
        "_task_outcome_staged": True,
        "origin": "task_result",
        "channel": "task_agent",
        "status": "completed",
        "summary": "Old voice turn",
    }
    mgr.enqueue_agent_callback(cb_inflight)
    assert await mgr.trigger_agent_callbacks() is True
    # Immediately clear chat BEFORE the ack grace window expires AND while WS withdraw is blocked!
    mgr.input_cache_lock = asyncio.Lock()
    mgr.pending_input_data = []
    mgr._current_start_request = lambda: None
    mgr._check_start_operation = lambda *_a, **_kw: None
    mgr._clear_pending_context_appends = lambda **_kw: None

    # Must return immediately even though ws_slow_gate is NOT set!
    await asyncio.wait_for(LifecycleMixin._start_session_reset_state_for_new(mgr), timeout=2.0)

    # Advance past the voice ack window -> old in-flight voice timer must NOT emit attach/standalone!
    await timers.advance(0.1)
    assert not any(
        f.get("delivery_id") == "del-voice-old" and f.get("mode") in ("attach", "standalone")
        for f in ws.sent
    )
    ws_slow_gate.set()
    await mgr.flush_bg()
    assert any(
        f.get("delivery_id") == "del-voice-old" and f.get("mode") == "withdraw"
        for f in ws.sent
    )


@pytest.mark.asyncio
async def test_websocket_reconnect_setter_auto_flushes_pending_cards_without_new_turn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Re-binding mgr.websocket on bare reconnect flushes buffered offline cards with no new turn or start_session."""
    mgr = _OutcomeManager(ws=None)
    monkeypatch.setattr(
        character_runtime,
        "_get_session_manager",
        lambda name: mgr if name == "Neko" else None,
    )

    silent_event: dict[str, Any] = {
        "event_type": "task_result",
        "lanlan_name": "Neko",
        "task_id": "comm-bare-reconn",
        "channel": CHANNEL_TASK_AGENT,
        "status": "completed",
        "success": True,
        "title": "Silent background check",
        "source_kind": "task_agent",
        "source_name": "Silent background check",
        "text": "Finished while offline.",
        "summary": "Finished while offline.",
        "detail": "Finished while offline.",
        "has_diff": True,
        "landed_files_count": 1,
        "delivery_mode": "silent",
        "commission_ref": {"page": "commission", "commission": "comm-bare-reconn", "tab": "diff"},
    }
    await character_runtime._handle_agent_event(silent_event)
    assert mgr.pending_agent_callbacks == []
    assert len(getattr(mgr, "_pending_task_outcome_commits", {})) == 1

    # Binding a legacy socket without task_outcome cap must leave the card buffered.
    ws_legacy = _ConnectedWS(caps=None)
    mgr.websocket = ws_legacy
    await mgr.flush_bg()
    assert ws_legacy.sent == []
    assert len(getattr(mgr, "_pending_task_outcome_commits", {})) == 1

    # Bare WS reconnect (mirroring websocket_router: mgr.websocket = websocket) auto-flushes standalone.
    ws_reconnected = _ConnectedWS()
    mgr.websocket = ws_reconnected
    await mgr.flush_bg()
    commits = [f for f in ws_reconnected.sent if f.get("type") == "task_outcome_commit"]
    assert len(commits) == 1
    assert commits[0]["mode"] == "standalone"
    assert commits[0]["block"]["commissionId"] == "comm-bare-reconn"
    assert getattr(mgr, "_pending_task_outcome_commits", {}) == {}

    # Re-attaching another socket emits zero duplicates.
    ws_third = _ConnectedWS()
    mgr.websocket = ws_third
    await mgr.flush_bg()
    assert ws_third.sent == []

    # Rapid reconnect while an earlier flush fails mid-send triggers follow-up flush on the new socket.
    fail_entered = asyncio.Event()
    fail_release = asyncio.Event()

    class _SlowFailingWS(_ConnectedWS):
        async def send_json(self, payload: dict[str, Any]) -> None:
            fail_entered.set()
            await fail_release.wait()
            raise RuntimeError("stale socket dropped")

    mgr._remember_pending_task_outcome_commit(
        "del-rapid-reconn", _sample_outcome_block("comm-rapid-reconn")
    )
    mgr.websocket = _SlowFailingWS()
    await asyncio.wait_for(fail_entered.wait(), timeout=1.0)
    ws_healthy = _ConnectedWS()
    mgr.websocket = ws_healthy
    fail_release.set()
    await mgr.flush_bg()
    rapid_commits = [f for f in ws_healthy.sent if f.get("delivery_id") == "del-rapid-reconn"]
    assert len(rapid_commits) == 1
    assert rapid_commits[0]["mode"] == "standalone"


@pytest.mark.asyncio
async def test_direct_reply_buffers_standalone_outcome_when_commit_fails_or_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When direct_reply succeeds but task_outcome commit fails/raises, card buffers for reconnect without resending reply."""
    for fail_mode in ("return_false", "raise_exc"):
        ws_initial = _ConnectedWS()
        mgr = _OutcomeManager(ws_initial)
        direct_replies: list[str] = []

        async def _rotate_speech_id() -> None:
            mgr.current_speech_id = f"sid-direct-{fail_mode}"

        async def _send_lanlan_response(text: str, *_a: Any, **_kw: Any) -> bool:
            direct_replies.append(text)
            return True

        async def _handle_proactive_complete(**_kw: Any) -> None:
            return None

        async def _failing_commit(delivery_id: str, **kwargs: Any) -> bool:
            if fail_mode == "raise_exc":
                raise RuntimeError("ws write failed")
            return False

        mgr.rotate_speech_id_for_response_done = _rotate_speech_id  # type: ignore[method-assign]
        mgr.send_lanlan_response = _send_lanlan_response  # type: ignore[method-assign]
        mgr.handle_proactive_complete = _handle_proactive_complete  # type: ignore[method-assign]
        mgr.commit_task_outcome = _failing_commit  # type: ignore[method-assign]
        monkeypatch.setattr(
            character_runtime,
            "_get_session_manager",
            lambda name, _m=mgr: _m if name == "Neko" else None,
        )

        event: dict[str, Any] = {
            "event_type": "task_result",
            "lanlan_name": "Neko",
            "task_id": f"comm-direct-{fail_mode}",
            "channel": CHANNEL_TASK_AGENT,
            "status": "completed",
            "success": True,
            "title": "Direct report",
            "source_kind": "task_agent",
            "source_name": "Direct report",
            "text": "Direct reply body.",
            "summary": "Direct reply body.",
            "detail": "Direct reply body.",
            "has_diff": True,
            "landed_files_count": 2,
            "delivery_mode": "proactive",
            "direct_reply": True,
            "commission_ref": {
                "page": "commission",
                "commission": f"comm-direct-{fail_mode}",
                "tab": "diff",
            },
        }
        await character_runtime._handle_agent_event(event)
        assert direct_replies == ["Direct reply body."]
        assert mgr.pending_agent_callbacks == []
        pending = getattr(mgr, "_pending_task_outcome_commits", {})
        assert len(pending) == 1
        buffered_id = next(iter(pending.keys()))

        # Restore real commit_task_outcome and reconnect WS -> buffered standalone card flushes once.
        del mgr.commit_task_outcome
        ws_reconnected = _ConnectedWS()
        mgr.websocket = ws_reconnected
        await mgr.flush_bg()
        assert direct_replies == ["Direct reply body."]
        commits = [f for f in ws_reconnected.sent if f.get("type") == "task_outcome_commit"]
        assert len(commits) == 1
        assert commits[0]["delivery_id"] == buffered_id
        assert commits[0]["mode"] == "standalone"
        assert commits[0]["block"]["commissionId"] == f"comm-direct-{fail_mode}"


@pytest.mark.asyncio
async def test_flush_pending_task_outcome_commits_stops_mid_flush_on_chat_reset() -> None:
    """If conversation generation bumps during flush_pending_task_outcome_commits, remaining old cards are dropped."""
    mgr = _OutcomeManager(ws=None)
    cb_a = {
        "_callback_delivery_id": "del-flush-a",
        "_task_outcome_block": _sample_outcome_block("comm-flush-a"),
        "_task_outcome_staged": False,
        "_task_outcome_generation": 0,
        "origin": "task_result",
        "channel": "task_agent",
    }
    cb_b = {
        "_callback_delivery_id": "del-flush-b",
        "_task_outcome_block": _sample_outcome_block("comm-flush-b"),
        "_task_outcome_staged": False,
        "_task_outcome_generation": 0,
        "origin": "task_result",
        "channel": "task_agent",
    }
    mgr._remember_pending_task_outcome_commit(
        "del-flush-a", cb_a["_task_outcome_block"], cb=cb_a, generation=0
    )
    mgr._remember_pending_task_outcome_commit(
        "del-flush-b", cb_b["_task_outcome_block"], cb=cb_b, generation=0
    )

    class _ResettingWS(_ConnectedWS):
        async def send_json(self, payload: dict[str, Any]) -> None:
            await super().send_json(payload)
            if payload.get("delivery_id") == "del-flush-a":
                mgr.invalidate_staged_task_outcomes_for_reset()

    ws = _ResettingWS()
    # Attach via backing slot so this test drives flush_pending_task_outcome_commits directly.
    mgr._websocket_slot = ws
    flushed = await mgr.flush_pending_task_outcome_commits()
    assert flushed == 1
    sent_ids = [f.get("delivery_id") for f in ws.sent if f.get("type") == "task_outcome_commit"]
    assert sent_ids == ["del-flush-a"]
    assert getattr(mgr, "_pending_task_outcome_commits", {}) == {}


@pytest.mark.asyncio
async def test_stale_generation_caller_does_not_clobber_restamped_live_callback() -> None:
    """A stale caller (expected_generation=0) aborts without marking a live gen-1 callback committed."""
    ws = _ConnectedWS()
    mgr = _OutcomeManager(ws)
    cb = {
        "_callback_delivery_id": "del-restamped",
        "_task_outcome_block": _sample_outcome_block("comm-restamped"),
        "_task_outcome_staged": True,
        "origin": "task_result",
        "channel": "task_agent",
        "status": "completed",
        "summary": "Still queued across reset",
    }
    mgr.enqueue_agent_callback(cb)
    assert cb["_task_outcome_generation"] == 0

    # Chat reset preserves live queued callback by re-stamping generation -> 1.
    withdrawn_ids = mgr.invalidate_staged_task_outcomes_for_reset()
    assert withdrawn_ids == ["del-restamped"]
    assert cb["_task_outcome_generation"] == 1
    assert not cb.get("_task_outcome_committed")

    # Stale task from gen 0 runs later -> must return False and leave cb eligible for gen 1.
    assert (
        await mgr._acommit_callback_task_outcome(
            cb, mode="standalone", expected_generation=0
        )
        is False
    )
    assert not cb.get("_task_outcome_committed")
    assert "del-restamped" in getattr(mgr, "_tracked_task_outcome_callbacks", {})

    # Current gen-1 delivery commits cleanly.
    assert (
        await mgr._acommit_callback_task_outcome(
            cb, mode="standalone", expected_generation=1
        )
        is True
    )
    assert cb["_task_outcome_committed"] is True
    commits = [f for f in ws.sent if f.get("delivery_id") == "del-restamped"]
    assert len(commits) == 1
    assert commits[0]["mode"] == "standalone"


@pytest.mark.asyncio
async def test_withdraw_without_mark_committed_clears_card_output_hint_only() -> None:
    """Withdrawing staged cards with mark_committed=False strips card-bound output_hint but keeps question hints."""
    ws = _ConnectedWS()
    mgr = _OutcomeManager(ws)

    card_hint = "Full details and artifacts are displayed in the chat card."
    question_hint = "A question card is visible for the user to pick an option."

    cb_card = {
        "_callback_delivery_id": "del-card-hint",
        "_task_outcome_block": _sample_outcome_block("comm-card-hint"),
        "_task_outcome_staged": True,
        "output_hint": card_hint,
        "_task_outcome_output_hint": card_hint,
        "origin": "task_result",
        "channel": "task_agent",
        "status": "completed",
        "summary": "Card task finished",
    }
    cb_question = {
        "_callback_delivery_id": "del-q-hint",
        "origin": "event",
        "channel": "task_agent",
        "question": {"id": "q-1", "prompt": "Proceed?"},
        "output_hint": question_hint,
        "status": "blocked",
        "summary": "Need confirmation",
    }
    mgr.enqueue_agent_callback(cb_card)
    mgr.enqueue_agent_callback(cb_question)

    # Verify both mirrors received their output_hint on enqueue.
    card_mirrors = [
        e for e in mgr.pending_extra_replies if e.get("_callback_delivery_id") == "del-card-hint"
    ]
    q_mirrors = [
        e for e in mgr.pending_extra_replies if e.get("_callback_delivery_id") == "del-q-hint"
    ]
    assert card_mirrors and card_mirrors[0].get("output_hint") == card_hint
    assert q_mirrors and q_mirrors[0].get("output_hint") == question_hint

    # 1. withdraw_staged_task_outcomes(mark_committed=False) clears only the card-bound hint.
    withdrawn = await mgr.withdraw_staged_task_outcomes(mark_committed=False)
    assert withdrawn == 1
    assert "output_hint" not in cb_card
    assert "output_hint" not in card_mirrors[0]
    assert cb_question.get("output_hint") == question_hint
    assert q_mirrors[0].get("output_hint") == question_hint

    # 2. invalidate_staged_task_outcomes_for_reset() also clears card-bound hint on live queued cards.
    cb_reset = {
        "_callback_delivery_id": "del-reset-hint",
        "_task_outcome_block": _sample_outcome_block("comm-reset-hint"),
        "_task_outcome_staged": True,
        "output_hint": card_hint,
        "_task_outcome_output_hint": card_hint,
        "origin": "task_result",
        "channel": "task_agent",
        "status": "completed",
        "summary": "Reset card task",
    }
    mgr.enqueue_agent_callback(cb_reset)
    reset_mirrors = [
        e for e in mgr.pending_extra_replies if e.get("_callback_delivery_id") == "del-reset-hint"
    ]
    assert reset_mirrors and reset_mirrors[0].get("output_hint") == card_hint

    reset_ids = mgr.invalidate_staged_task_outcomes_for_reset()
    assert reset_ids == ["del-reset-hint"]
    assert "output_hint" not in cb_reset
    assert "output_hint" not in reset_mirrors[0]
    assert not cb_reset.get("_task_outcome_committed")
    assert cb_question.get("output_hint") == question_hint


@pytest.mark.asyncio
async def test_attach_commit_withdraws_if_chat_resets_while_staging() -> None:
    """If chat resets while _acommit_callback_task_outcome awaits stage_task_outcome, withdraw and never attach."""
    stage_entered = asyncio.Event()
    stage_release = asyncio.Event()

    class _PausingStageWS(_ConnectedWS):
        async def send_json(self, payload: dict[str, Any]) -> None:
            if payload.get("type") == "task_outcome_stage":
                stage_entered.set()
                await stage_release.wait()
            await super().send_json(payload)

    ws = _PausingStageWS()
    mgr = _OutcomeManager(ws)
    cb = {
        "_callback_delivery_id": "del-stage-race",
        "_task_outcome_block": _sample_outcome_block("comm-stage-race"),
        "_task_outcome_staged": False,
        "_task_outcome_generation": 0,
        "origin": "task_result",
        "channel": "task_agent",
        "status": "completed",
        "summary": "Race during stage",
    }
    mgr._track_task_outcome_callback(cb)

    commit_task = asyncio.create_task(
        mgr._acommit_callback_task_outcome(
            cb, mode="attach", turn_id="turn-before-reset", expected_generation=0
        )
    )
    await asyncio.wait_for(stage_entered.wait(), timeout=1.0)
    # Chat clears while stage_task_outcome is suspended mid-flight.
    mgr.invalidate_staged_task_outcomes_for_reset()
    stage_release.set()

    result = await asyncio.wait_for(commit_task, timeout=1.0)
    assert result is False
    assert not any(
        f.get("type") == "task_outcome_commit" and f.get("mode") == "attach"
        for f in ws.sent
    )
    withdraws = [
        f
        for f in ws.sent
        if f.get("type") == "task_outcome_commit"
        and f.get("delivery_id") == "del-stage-race"
        and f.get("mode") == "withdraw"
    ]
    assert len(withdraws) == 1
    assert getattr(mgr, "_pending_task_outcome_commits", {}) == {}


@pytest.mark.asyncio
async def test_cancelled_commit_buffers_pending_card_for_reconnect_flush() -> None:
    """CancelledError mid-commit buffers an uncommitted valid-generation card so reconnect flushes it."""
    send_entered = asyncio.Event()
    hold_forever = asyncio.Event()

    class _BlockingCommitWS(_ConnectedWS):
        async def send_json(self, payload: dict[str, Any]) -> None:
            if payload.get("type") == "task_outcome_commit":
                send_entered.set()
                await hold_forever.wait()
            await super().send_json(payload)

    ws_old = _BlockingCommitWS()
    mgr = _OutcomeManager(ws_old)
    cb = {
        "_callback_delivery_id": "del-cancel-retry",
        "_task_outcome_block": _sample_outcome_block("comm-cancel-retry"),
        "_task_outcome_staged": True,
        "_task_outcome_generation": 0,
        "origin": "task_result",
        "channel": "task_agent",
        "status": "completed",
        "summary": "Cancelled mid-commit",
    }
    mgr._track_task_outcome_callback(cb)

    commit_task = asyncio.create_task(
        mgr._acommit_callback_task_outcome(
            cb, mode="standalone", expected_generation=0
        )
    )
    await asyncio.wait_for(send_entered.wait(), timeout=1.0)
    commit_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await commit_task

    assert not cb.get("_task_outcome_committing")
    assert not cb.get("_task_outcome_committed")
    assert "del-cancel-retry" in getattr(mgr, "_pending_task_outcome_commits", {})

    # Reconnect triggers automatic standalone flush of the cancelled card.
    ws_reconnected = _ConnectedWS()
    mgr.websocket = ws_reconnected
    await mgr.flush_bg()
    commits = [f for f in ws_reconnected.sent if f.get("delivery_id") == "del-cancel-retry"]
    assert len(commits) == 1
    assert commits[0]["mode"] == "standalone"
    assert commits[0]["block"]["commissionId"] == "comm-cancel-retry"
    assert cb["_task_outcome_committed"] is True

    # Cancelling a withdraw must NOT buffer a standalone card.
    send_entered.clear()
    mgr._websocket_slot = _BlockingCommitWS()
    cb_withdraw = {
        "_callback_delivery_id": "del-cancel-withdraw",
        "_task_outcome_block": _sample_outcome_block("comm-cancel-withdraw"),
        "_task_outcome_staged": True,
        "_task_outcome_generation": 0,
        "origin": "task_result",
        "channel": "task_agent",
    }
    withdraw_task = asyncio.create_task(
        mgr._acommit_callback_task_outcome(
            cb_withdraw, mode="withdraw", expected_generation=0
        )
    )
    await asyncio.wait_for(send_entered.wait(), timeout=1.0)
    withdraw_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await withdraw_task
    assert "del-cancel-withdraw" not in getattr(mgr, "_pending_task_outcome_commits", {})


@pytest.mark.asyncio
async def test_websocket_endpoint_reconnect_flushes_pending_cards_without_new_turn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Real websocket_router.websocket_endpoint reconnect auto-flushes buffered cards without any new turn."""
    from main_routers import websocket_router

    mgr = _OutcomeManager(ws=None)
    mgr.is_active = False
    mgr.active_session_is_idle = True
    mgr.cleanup = lambda **_kw: asyncio.sleep(0)  # type: ignore[method-assign]
    monkeypatch.setattr(
        character_runtime,
        "_get_session_manager",
        lambda name: mgr if name == "Neko" else None,
    )

    silent_event: dict[str, Any] = {
        "event_type": "task_result",
        "lanlan_name": "Neko",
        "task_id": "comm-real-ws-reconn",
        "channel": CHANNEL_TASK_AGENT,
        "status": "completed",
        "success": True,
        "title": "Background audit",
        "source_kind": "task_agent",
        "source_name": "Background audit",
        "text": "Audit done offline.",
        "summary": "Audit done offline.",
        "detail": "Audit done offline.",
        "has_diff": True,
        "landed_files_count": 1,
        "delivery_mode": "silent",
        "commission_ref": {"page": "commission", "commission": "comm-real-ws-reconn", "tab": "diff"},
    }
    await character_runtime._handle_agent_event(silent_event)
    assert mgr.pending_agent_callbacks == []
    assert len(getattr(mgr, "_pending_task_outcome_commits", {})) == 1

    class _EndpointSocket:
        client_state = WebSocketState.CONNECTED

        def __init__(self) -> None:
            self.client = SimpleNamespace(host="127.0.0.1")
            self.headers: dict[str, str] = {}
            self.url = SimpleNamespace(hostname="127.0.0.1")
            self.query_params = {"caps": "task_outcome,spoken_delta"}
            self.sent: list[dict[str, Any]] = []
            self.accepted = False
            self.closed = False
            self._receive_calls = 0

        async def accept(self) -> None:
            self.accepted = True

        async def receive(self) -> dict[str, Any]:
            self._receive_calls += 1
            # Let the reconnect-triggered flush task run before closing.
            await mgr.flush_bg()
            return {"type": "websocket.disconnect", "code": 1000}

        async def send_json(self, payload: dict[str, Any]) -> None:
            self.sent.append(payload)

        async def send_text(self, payload: str) -> None:
            return None

        async def close(self, *_a: Any, **_kw: Any) -> None:
            self.closed = True

    monkeypatch.setattr(websocket_router, "get_config_manager", object)
    monkeypatch.setattr(websocket_router, "get_session_manager", lambda: {"Neko": mgr})
    monkeypatch.setattr(websocket_router, "get_session_id", lambda: {})
    monkeypatch.setattr(websocket_router, "_show_waiting_enable_card", lambda *_a, **_kw: asyncio.sleep(0))

    ws = _EndpointSocket()
    await websocket_router.websocket_endpoint(ws, "Neko")  # type: ignore[arg-type]
    await mgr.flush_bg()

    assert ws.accepted is True
    commits = [f for f in ws.sent if f.get("type") == "task_outcome_commit"]
    assert len(commits) == 1
    assert commits[0]["mode"] == "standalone"
    assert commits[0]["block"]["commissionId"] == "comm-real-ws-reconn"
    assert getattr(mgr, "_pending_task_outcome_commits", {}) == {}


@pytest.mark.asyncio
async def test_direct_reply_discards_stale_card_if_chat_clears_before_or_during_commit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Direct reply discards its card instead of committing or buffering if chat resets before/during commit."""
    # 1. Chat clears during handle_proactive_complete (before commit_task_outcome).
    ws_before = _ConnectedWS()
    mgr_before = _OutcomeManager(ws_before)
    commit_calls: list[dict[str, Any]] = []

    async def _rotate_before() -> None:
        mgr_before.current_speech_id = "sid-stale-before"

    async def _send_before(text: str, *_a: Any, **_kw: Any) -> bool:
        return True

    async def _complete_resets(**_kw: Any) -> None:
        mgr_before.invalidate_staged_task_outcomes_for_reset()

    async def _record_commit(delivery_id: str, **kwargs: Any) -> bool:
        commit_calls.append({"delivery_id": delivery_id, **kwargs})
        return True

    mgr_before.rotate_speech_id_for_response_done = _rotate_before  # type: ignore[method-assign]
    mgr_before.send_lanlan_response = _send_before  # type: ignore[method-assign]
    mgr_before.handle_proactive_complete = _complete_resets  # type: ignore[method-assign]
    mgr_before.commit_task_outcome = _record_commit  # type: ignore[method-assign]
    monkeypatch.setattr(
        character_runtime,
        "_get_session_manager",
        lambda name: mgr_before if name == "Neko" else None,
    )

    event_before: dict[str, Any] = {
        "event_type": "task_result",
        "lanlan_name": "Neko",
        "task_id": "comm-direct-clear-before",
        "channel": CHANNEL_TASK_AGENT,
        "status": "completed",
        "success": True,
        "title": "Direct report",
        "source_kind": "task_agent",
        "source_name": "Direct report",
        "text": "Direct reply.",
        "summary": "Direct reply.",
        "detail": "Direct reply.",
        "has_diff": True,
        "landed_files_count": 1,
        "delivery_mode": "proactive",
        "direct_reply": True,
        "commission_ref": {"page": "commission", "commission": "comm-direct-clear-before", "tab": "diff"},
    }
    await character_runtime._handle_agent_event(event_before)
    staged_frames_before = [f for f in ws_before.sent if f.get("type") == "task_outcome_stage"]
    assert len(staged_frames_before) == 1
    staged_id_before = staged_frames_before[0]["delivery_id"]
    assert len(commit_calls) == 1
    assert commit_calls[0]["delivery_id"] == staged_id_before
    assert commit_calls[0]["mode"] == "withdraw"
    assert not any(c.get("mode") in ("attach", "standalone") for c in commit_calls)
    assert getattr(mgr_before, "_pending_task_outcome_commits", {}) == {}

    # 2. Chat clears while commit_task_outcome is failing -> withdraws staged card and never buffers under new gen.
    ws_during = _ConnectedWS()
    mgr_during = _OutcomeManager(ws_during)
    commit_calls_during: list[dict[str, Any]] = []

    async def _rotate_during() -> None:
        mgr_during.current_speech_id = "sid-stale-during"

    async def _send_during(text: str, *_a: Any, **_kw: Any) -> bool:
        return True

    async def _complete_ok(**_kw: Any) -> None:
        return None

    async def _commit_resets_and_fails(delivery_id: str, **kwargs: Any) -> bool:
        commit_calls_during.append({"delivery_id": delivery_id, **kwargs})
        if kwargs.get("mode") != "withdraw":
            mgr_during.invalidate_staged_task_outcomes_for_reset()
            return False
        return True

    mgr_during.rotate_speech_id_for_response_done = _rotate_during  # type: ignore[method-assign]
    mgr_during.send_lanlan_response = _send_during  # type: ignore[method-assign]
    mgr_during.handle_proactive_complete = _complete_ok  # type: ignore[method-assign]
    mgr_during.commit_task_outcome = _commit_resets_and_fails  # type: ignore[method-assign]
    monkeypatch.setattr(
        character_runtime,
        "_get_session_manager",
        lambda name: mgr_during if name == "Neko" else None,
    )

    event_during = {**event_before, "task_id": "comm-direct-clear-during"}
    await character_runtime._handle_agent_event(event_during)
    staged_frames_during = [f for f in ws_during.sent if f.get("type") == "task_outcome_stage"]
    assert len(staged_frames_during) == 1
    staged_id_during = staged_frames_during[0]["delivery_id"]
    assert [c["mode"] for c in commit_calls_during] == ["attach", "withdraw"]
    assert all(c["delivery_id"] == staged_id_during for c in commit_calls_during)
    assert getattr(mgr_during, "_pending_task_outcome_commits", {}) == {}


@pytest.mark.asyncio
async def test_commit_task_outcome_aborts_send_if_generation_bumps_during_pending_flush() -> None:
    """commit_task_outcome re-checks expected_generation after flushing pending cards and preserves A->B order otherwise."""
    # 1. Generation bumps while pending card A flushes -> card B aborts before send_json.
    mgr_reset = _OutcomeManager(ws=None)
    mgr_reset._remember_pending_task_outcome_commit(
        "del-pending-a", _sample_outcome_block("comm-pending-a"), generation=0
    )

    class _ResetOnFlushWS(_ConnectedWS):
        async def send_json(self, payload: dict[str, Any]) -> None:
            await super().send_json(payload)
            if payload.get("delivery_id") == "del-pending-a":
                mgr_reset.invalidate_staged_task_outcomes_for_reset()

    ws_reset = _ResetOnFlushWS()
    mgr_reset._websocket_slot = ws_reset
    sent_b = await mgr_reset.commit_task_outcome(
        "del-attach-b",
        mode="attach",
        turn_id="turn-gen0",
        block=_sample_outcome_block("comm-attach-b"),
        expected_generation=0,
    )
    assert sent_b is False
    sent_ids = [f.get("delivery_id") for f in ws_reset.sent if f.get("type") == "task_outcome_commit"]
    assert sent_ids == ["del-pending-a"]

    # 2. Without reset, pending card A flushes strictly before card B.
    mgr_ok = _OutcomeManager(ws=None)
    mgr_ok._remember_pending_task_outcome_commit(
        "del-order-a", _sample_outcome_block("comm-order-a"), generation=0
    )
    ws_ok = _ConnectedWS()
    mgr_ok._websocket_slot = ws_ok
    sent_ok = await mgr_ok.commit_task_outcome(
        "del-order-b",
        mode="attach",
        turn_id="turn-ok",
        block=_sample_outcome_block("comm-order-b"),
        expected_generation=0,
    )
    assert sent_ok is True
    ordered_ids = [f.get("delivery_id") for f in ws_ok.sent if f.get("type") == "task_outcome_commit"]
    assert ordered_ids == ["del-order-a", "del-order-b"]


@pytest.mark.asyncio
async def test_non_direct_task_outcomes_drop_stale_card_if_chat_clears_during_media_or_commit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Silent, passive, and empty-text card paths drop stale cards when chat clears mid-validation or mid-commit."""
    # 1. Silent delivery where chat clears during media validation -> no WS send and no pending buffer.
    ws_silent = _ConnectedWS()
    mgr_silent = _OutcomeManager(ws_silent)
    monkeypatch.setattr(
        character_runtime,
        "_get_session_manager",
        lambda name: mgr_silent if name == "Neko" else None,
    )

    async def _media_clears_chat(_event: dict[str, Any]):
        mgr_silent.invalidate_staged_task_outcomes_for_reset()
        return [], [], []

    monkeypatch.setattr(character_runtime, "_collect_validated_task_agent_media", _media_clears_chat)
    base_event: dict[str, Any] = {
        "event_type": "task_result",
        "lanlan_name": "Neko",
        "task_id": "comm-silent-stale",
        "channel": CHANNEL_TASK_AGENT,
        "status": "completed",
        "success": True,
        "title": "Silent report",
        "source_kind": "task_agent",
        "source_name": "Silent report",
        "text": "Silent summary.",
        "summary": "Silent summary.",
        "detail": "Silent summary.",
        "has_diff": True,
        "landed_files_count": 1,
        "delivery_mode": "silent",
        "commission_ref": {"page": "commission", "commission": "comm-silent-stale", "tab": "diff"},
    }
    await character_runtime._handle_agent_event(base_event)
    assert not any(
        f.get("type") in ("task_outcome_stage", "task_outcome_commit")
        for f in ws_silent.sent
    )
    assert getattr(mgr_silent, "_pending_task_outcome_commits", {}) == {}

    # 2. Passive delivery where chat clears during failing standalone commit -> not buffered under new gen.
    async def _media_noop(_event: dict[str, Any]):
        return [], [], []

    monkeypatch.setattr(character_runtime, "_collect_validated_task_agent_media", _media_noop)
    ws_passive = _ConnectedWS()
    mgr_passive = _OutcomeManager(ws_passive)

    async def _passive_commit_resets_and_fails(delivery_id: str, **kwargs: Any) -> bool:
        mgr_passive.invalidate_staged_task_outcomes_for_reset()
        return False

    mgr_passive.commit_task_outcome = _passive_commit_resets_and_fails  # type: ignore[method-assign]
    monkeypatch.setattr(
        character_runtime,
        "_get_session_manager",
        lambda name: mgr_passive if name == "Neko" else None,
    )
    passive_event = {**base_event, "task_id": "comm-passive-stale", "delivery_mode": "passive"}
    await character_runtime._handle_agent_event(passive_event)
    assert getattr(mgr_passive, "_pending_task_outcome_commits", {}) == {}
    assert len(mgr_passive.pending_agent_callbacks) == 1
    assert "_task_outcome_block" not in mgr_passive.pending_agent_callbacks[0]

    # 3. Empty-text proactive event where chat clears during stage -> withdrawn immediately, no standalone commit/buffer.
    ws_empty = _ConnectedWS()
    mgr_empty = _OutcomeManager(ws_empty)
    orig_stage = mgr_empty.stage_task_outcome

    async def _stage_then_reset(delivery_id: str, block: dict[str, Any]) -> bool:
        ok = await orig_stage(delivery_id, block)
        mgr_empty.invalidate_staged_task_outcomes_for_reset()
        return ok

    mgr_empty.stage_task_outcome = _stage_then_reset  # type: ignore[method-assign]
    monkeypatch.setattr(
        character_runtime,
        "_get_session_manager",
        lambda name: mgr_empty if name == "Neko" else None,
    )
    empty_event = {
        **base_event,
        "task_id": "comm-empty-stale",
        "delivery_mode": "proactive",
        "text": "",
        "summary": "",
        "detail": "",
    }
    await character_runtime._handle_agent_event(empty_event)
    assert not any(
        f.get("type") == "task_outcome_commit" and f.get("mode") == "standalone"
        for f in ws_empty.sent
    )
    assert any(
        f.get("type") == "task_outcome_commit" and f.get("mode") == "withdraw"
        for f in ws_empty.sent
    )
    assert getattr(mgr_empty, "_pending_task_outcome_commits", {}) == {}


@pytest.mark.asyncio
async def test_failed_or_cancelled_commit_flushes_immediately_only_if_ws_switched_to_new_capable_socket() -> None:
    """When WS switches to a new capable socket while an old send fails/cancels, flush triggers immediately; same socket never loops."""
    # 1. Failure path: WS switches ws_old -> ws_new mid-send_json while pending was still empty.
    fail_entered = asyncio.Event()
    fail_release = asyncio.Event()

    class _DelayedFailWS(_ConnectedWS):
        async def send_json(self, payload: dict[str, Any]) -> None:
            fail_entered.set()
            await fail_release.wait()
            raise RuntimeError("old socket broken")

    ws_old = _DelayedFailWS()
    mgr = _OutcomeManager(ws_old)
    cb_fail = {
        "_callback_delivery_id": "del-switch-fail",
        "_task_outcome_block": _sample_outcome_block("comm-switch-fail"),
        "_task_outcome_staged": True,
        "_task_outcome_generation": 0,
        "origin": "task_result",
        "channel": "task_agent",
    }
    task_fail = asyncio.create_task(
        mgr._acommit_callback_task_outcome(cb_fail, mode="standalone", expected_generation=0)
    )
    await asyncio.wait_for(fail_entered.wait(), timeout=1.0)
    ws_new = _ConnectedWS()
    mgr.websocket = ws_new
    fail_release.set()
    assert await task_fail is False
    await mgr.flush_bg()
    commits_fail = [f for f in ws_new.sent if f.get("delivery_id") == "del-switch-fail"]
    assert len(commits_fail) == 1
    assert commits_fail[0]["mode"] == "standalone"
    assert cb_fail["_task_outcome_committed"] is True

    # 2. CancelledError path: WS switches ws_old2 -> ws_new2 before cancellation.
    cancel_entered = asyncio.Event()
    hold_forever = asyncio.Event()

    class _BlockingCancelWS(_ConnectedWS):
        async def send_json(self, payload: dict[str, Any]) -> None:
            cancel_entered.set()
            await hold_forever.wait()

    ws_old2 = _BlockingCancelWS()
    mgr2 = _OutcomeManager(ws_old2)
    cb_cancel = {
        "_callback_delivery_id": "del-switch-cancel",
        "_task_outcome_block": _sample_outcome_block("comm-switch-cancel"),
        "_task_outcome_staged": True,
        "_task_outcome_generation": 0,
        "origin": "task_result",
        "channel": "task_agent",
    }
    task_cancel = asyncio.create_task(
        mgr2._acommit_callback_task_outcome(cb_cancel, mode="standalone", expected_generation=0)
    )
    await asyncio.wait_for(cancel_entered.wait(), timeout=1.0)
    ws_new2 = _ConnectedWS()
    mgr2.websocket = ws_new2
    task_cancel.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task_cancel
    await mgr2.flush_bg()
    commits_cancel = [f for f in ws_new2.sent if f.get("delivery_id") == "del-switch-cancel"]
    assert len(commits_cancel) == 1
    assert commits_cancel[0]["mode"] == "standalone"
    assert cb_cancel["_task_outcome_committed"] is True

    # 3. Same failing socket remains attached -> must NOT schedule a retry loop.
    send_attempts = 0

    class _CountingFailWS(_ConnectedWS):
        async def send_json(self, payload: dict[str, Any]) -> None:
            nonlocal send_attempts
            send_attempts += 1
            raise RuntimeError("still failing")

    ws_same = _CountingFailWS()
    mgr3 = _OutcomeManager(ws_same)
    cb_same = {
        "_callback_delivery_id": "del-same-fail",
        "_task_outcome_block": _sample_outcome_block("comm-same-fail"),
        "_task_outcome_staged": True,
        "_task_outcome_generation": 0,
        "origin": "task_result",
        "channel": "task_agent",
    }
    assert await mgr3._acommit_callback_task_outcome(cb_same, mode="standalone", expected_generation=0) is False
    await mgr3.flush_bg()
    assert send_attempts == 1
    assert "del-same-fail" in getattr(mgr3, "_pending_task_outcome_commits", {})


@pytest.mark.asyncio
async def test_voice_inject_skips_stale_attach_and_keeps_callbacks_queued_on_reset_during_inject(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If chat resets while voice inject awaits, skip stale attach and preserve queued callbacks for the new session."""
    ws = _ConnectedWS()
    mgr = _OutcomeManager(ws)
    mgr.current_speech_id = "stale-voice-turn"
    timers = _VirtualProactiveTimers(monkeypatch)
    monkeypatch.setattr("main_logic.core.proactive._VOICE_PROACTIVE_ACK_GRACE_S", 0.05)

    class _ResettingVoiceRealtime(OmniRealtimeClient):
        @classmethod
        def create(cls) -> "_ResettingVoiceRealtime":
            obj = cls.__new__(cls)
            obj._user_recent_activity_time = 0.0
            obj._user_recent_activity_window = 0.0
            obj._proactive_inject_awaiting_outcome = False
            obj._inject_rejection_handlers = {}
            obj.on_sid_rotate = None
            return obj

        def is_active_response(self) -> bool:
            return False

        async def inject_text_and_request_response(self, instruction: str, **_kw: Any) -> None:
            # Chat clears mid-inject: bumps generation 0 -> 1 and re-stamps queued callbacks.
            mgr.invalidate_staged_task_outcomes_for_reset()

    mgr.session = _ResettingVoiceRealtime.create()
    cb = {
        "_callback_delivery_id": "del-voice-reset-inject",
        "_task_outcome_block": _sample_outcome_block("comm-voice-reset-inject"),
        "_task_outcome_staged": True,
        "origin": "task_result",
        "channel": "task_agent",
        "status": "completed",
        "summary": "Delivered across reset",
    }
    mgr.enqueue_agent_callback(cb)

    assert await mgr.trigger_agent_callbacks() is False
    # Callback remains queued in pending_agent_callbacks at gen=1, uncommitted, for the new session.
    assert cb in mgr.pending_agent_callbacks
    assert cb["_task_outcome_generation"] == 1
    assert not cb.get("_task_outcome_committed")

    # Advance past the ack grace window -> zero attach/standalone frames sent for the stale turn.
    await timers.advance(0.1)
    await mgr.flush_bg()
    assert not any(
        f.get("delivery_id") == "del-voice-reset-inject"
        and f.get("mode") in ("attach", "standalone")
        for f in ws.sent
    )


@pytest.mark.asyncio
async def test_passive_failed_commit_flushes_immediately_when_ws_switches_mid_send(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When a passive task_result commit fails on ws_old after ws_new already connected, flush triggers immediately on ws_new."""
    fail_entered = asyncio.Event()
    fail_release = asyncio.Event()

    class _SlowFailPassiveWS(_ConnectedWS):
        async def send_json(self, payload: dict[str, Any]) -> None:
            if payload.get("type") == "task_outcome_commit":
                fail_entered.set()
                await fail_release.wait()
                raise RuntimeError("old passive socket dropped")
            await super().send_json(payload)

    ws_old = _SlowFailPassiveWS()
    mgr = _OutcomeManager(ws_old)
    monkeypatch.setattr(
        character_runtime,
        "_get_session_manager",
        lambda name: mgr if name == "Neko" else None,
    )

    passive_event: dict[str, Any] = {
        "event_type": "task_result",
        "lanlan_name": "Neko",
        "task_id": "comm-passive-switch",
        "channel": CHANNEL_TASK_AGENT,
        "status": "completed",
        "success": True,
        "title": "Passive report",
        "source_kind": "task_agent",
        "source_name": "Passive report",
        "text": "Passive summary.",
        "summary": "Passive summary.",
        "detail": "Passive summary.",
        "has_diff": True,
        "landed_files_count": 1,
        "delivery_mode": "passive",
        "commission_ref": {"page": "commission", "commission": "comm-passive-switch", "tab": "diff"},
    }
    handle_task = asyncio.create_task(character_runtime._handle_agent_event(passive_event))
    await asyncio.wait_for(fail_entered.wait(), timeout=1.0)
    # New capable socket binds while old passive send is still suspended and pending is empty.
    ws_new = _ConnectedWS()
    mgr.websocket = ws_new
    fail_release.set()
    await asyncio.wait_for(handle_task, timeout=1.0)
    await mgr.flush_bg()

    commits = [
        f
        for f in ws_new.sent
        if f.get("type") == "task_outcome_commit"
        and f.get("mode") == "standalone"
        and f.get("block", {}).get("commissionId") == "comm-passive-switch"
    ]
    assert len(commits) == 1
    assert len(mgr.pending_agent_callbacks) == 1
    assert mgr.pending_agent_callbacks[0]["_task_outcome_committed"] is True
    assert getattr(mgr, "_pending_task_outcome_commits", {}) == {}

    # Control: if the same failing socket stays attached (no switch), passive buffers without looping.
    send_attempts = 0

    class _SameFailPassiveWS(_ConnectedWS):
        async def send_json(self, payload: dict[str, Any]) -> None:
            nonlocal send_attempts
            if payload.get("type") == "task_outcome_commit":
                send_attempts += 1
                raise RuntimeError("same socket still dead")
            await super().send_json(payload)

    mgr2 = _OutcomeManager(_SameFailPassiveWS())
    monkeypatch.setattr(
        character_runtime,
        "_get_session_manager",
        lambda name: mgr2 if name == "Neko" else None,
    )
    await character_runtime._handle_agent_event({**passive_event, "task_id": "comm-passive-same"})
    await mgr2.flush_bg()
    assert send_attempts == 1
    assert len(getattr(mgr2, "_pending_task_outcome_commits", {})) == 1


@pytest.mark.asyncio
async def test_start_session_prepare_runtime_new_true_drops_old_pending_cards_while_new_false_flushes() -> None:
    """start_session(new=True) invalidates stale pending cards before binding WS so prepare awaits never leak them; new=False still flushes."""

    class _PrepareHarness(_OutcomeManager):
        def __init__(self, ws: Any = None) -> None:
            super().__init__(ws)
            self._prepare_stop = RuntimeError("stop after send_session_preparing")

        async def _cleanup_pending_session_resources(self) -> None:
            return None

        def _current_start_request(self) -> Any:
            return None

        def _check_start_operation(self) -> None:
            return None

        async def _reset_preparation_state(self, *, clear_main_cache: bool = False) -> None:
            return None

        def _reset_voice_echo_suppression_cache(self) -> None:
            return None

        async def _maybe_kick_activity_loop_for_context_prompt(self) -> None:
            return None

        async def send_session_preparing(self, _input_mode: str) -> None:
            # Yield the event loop so any task scheduled by ``self.websocket = ws`` runs here!
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            raise self._prepare_stop

    # 1. new=True: buffered old-conversation card + old staged card -> NO stale standalone flush during prepare awaits!
    mgr_new = _PrepareHarness(ws=None)
    mgr_new._remember_pending_task_outcome_commit(
        "del-stale-pending", _sample_outcome_block("comm-stale-pending"), generation=0
    )
    cb_staged = {
        "_callback_delivery_id": "del-stale-staged",
        "_task_outcome_block": _sample_outcome_block("comm-stale-staged"),
        "_task_outcome_staged": True,
        "origin": "task_result",
        "channel": "task_agent",
        "status": "completed",
        "summary": "Old staged card",
    }
    mgr_new._track_task_outcome_callback(cb_staged)
    ws_new = _ConnectedWS()
    with pytest.raises(RuntimeError, match="stop after send_session_preparing"):
        await LifecycleMixin._start_session_prepare_runtime(
            mgr_new, ws_new, "text", True, time.time()
        )
    await mgr_new.flush_bg()
    assert not any(
        f.get("delivery_id") == "del-stale-pending"
        for f in ws_new.sent
    )
    assert getattr(mgr_new, "_pending_task_outcome_commits", {}) == {}
    withdraws = [
        f
        for f in ws_new.sent
        if f.get("delivery_id") == "del-stale-staged" and f.get("mode") == "withdraw"
    ]
    assert len(withdraws) == 1
    # Calling _start_session_reset_state_for_new afterwards is idempotent (no duplicate withdraw).
    mgr_new.input_cache_lock = asyncio.Lock()
    mgr_new.pending_input_data = []
    mgr_new._clear_pending_context_appends = lambda **_kw: None
    await LifecycleMixin._start_session_reset_state_for_new(mgr_new)
    await mgr_new.flush_bg()
    withdraws_after = [
        f
        for f in ws_new.sent
        if f.get("delivery_id") == "del-stale-staged" and f.get("mode") == "withdraw"
    ]
    assert len(withdraws_after) == 1

    # 2. new=False (normal reconnect / resume): buffered card STILL flushes cleanly!
    mgr_resume = _PrepareHarness(ws=None)
    mgr_resume._remember_pending_task_outcome_commit(
        "del-resume-pending", _sample_outcome_block("comm-resume-pending"), generation=0
    )
    ws_resume = _ConnectedWS()
    with pytest.raises(RuntimeError, match="stop after send_session_preparing"):
        await LifecycleMixin._start_session_prepare_runtime(
            mgr_resume, ws_resume, "text", False, time.time()
        )
    await mgr_resume.flush_bg()
    resume_commits = [
        f
        for f in ws_resume.sent
        if f.get("delivery_id") == "del-resume-pending" and f.get("mode") == "standalone"
    ]
    assert len(resume_commits) == 1
    assert getattr(mgr_resume, "_pending_task_outcome_commits", {}) == {}


@pytest.mark.asyncio
async def test_empty_text_passive_does_not_double_send_while_proactive_commits_standalone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Empty-text passive whose inline commit failed buffers directly without retrying on the same failing WS; empty-text proactive still commits standalone."""
    # 1. Empty-text passive on a failing socket -> only 1 commit attempt (no duplicate retry), buffered for reconnect.
    passive_attempts = 0

    class _CountingFailEmptyWS(_ConnectedWS):
        async def send_json(self, payload: dict[str, Any]) -> None:
            nonlocal passive_attempts
            if payload.get("type") == "task_outcome_commit":
                passive_attempts += 1
                raise RuntimeError("ws dead")
            await super().send_json(payload)

    mgr_passive = _OutcomeManager(_CountingFailEmptyWS())
    monkeypatch.setattr(
        character_runtime,
        "_get_session_manager",
        lambda name: mgr_passive if name == "Neko" else None,
    )
    empty_passive_event: dict[str, Any] = {
        "event_type": "task_result",
        "lanlan_name": "Neko",
        "task_id": "comm-empty-passive",
        "channel": CHANNEL_TASK_AGENT,
        "status": "completed",
        "success": True,
        "title": "Silent diff",
        "source_kind": "task_agent",
        "source_name": "Silent diff",
        "text": "",
        "summary": "",
        "detail": "",
        "has_diff": True,
        "landed_files_count": 1,
        "delivery_mode": "passive",
        "commission_ref": {"page": "commission", "commission": "comm-empty-passive", "tab": "diff"},
    }
    await character_runtime._handle_agent_event(empty_passive_event)
    await mgr_passive.flush_bg()
    assert passive_attempts == 1
    assert len(getattr(mgr_passive, "_pending_task_outcome_commits", {})) == 1

    # Reconnecting flushes the buffered empty-text passive card once.
    ws_reconnected = _ConnectedWS()
    mgr_passive.websocket = ws_reconnected
    await mgr_passive.flush_bg()
    flushed = [
        f
        for f in ws_reconnected.sent
        if f.get("type") == "task_outcome_commit"
        and f.get("mode") == "standalone"
        and f.get("block", {}).get("commissionId") == "comm-empty-passive"
    ]
    assert len(flushed) == 1

    # 2. Empty-text proactive on a healthy socket still commits standalone after staging.
    ws_pro = _ConnectedWS()
    mgr_pro = _OutcomeManager(ws_pro)
    monkeypatch.setattr(
        character_runtime,
        "_get_session_manager",
        lambda name: mgr_pro if name == "Neko" else None,
    )
    empty_pro_event = {**empty_passive_event, "task_id": "comm-empty-pro", "delivery_mode": "proactive"}
    await character_runtime._handle_agent_event(empty_pro_event)
    pro_commits = [
        f
        for f in ws_pro.sent
        if f.get("type") == "task_outcome_commit"
        and f.get("mode") == "standalone"
        and f.get("block", {}).get("commissionId") == "comm-empty-pro"
    ]
    assert len(pro_commits) == 1


@pytest.mark.asyncio
async def test_stage_task_outcome_aborts_if_generation_bumps_during_pending_flush() -> None:
    """stage_task_outcome re-checks expected_generation after flushing pending cards and skips sending stage on reset."""
    mgr = _OutcomeManager(ws=None)
    mgr._remember_pending_task_outcome_commit(
        "del-stage-flush-a", _sample_outcome_block("comm-stage-flush-a"), generation=0
    )

    class _ResetDuringStageFlushWS(_ConnectedWS):
        async def send_json(self, payload: dict[str, Any]) -> None:
            await super().send_json(payload)
            if payload.get("delivery_id") == "del-stage-flush-a":
                mgr.invalidate_staged_task_outcomes_for_reset()

    ws = _ResetDuringStageFlushWS()
    mgr._websocket_slot = ws
    staged = await mgr.stage_task_outcome(
        "del-stage-b",
        _sample_outcome_block("comm-stage-b"),
        expected_generation=0,
    )
    assert staged is False
    assert not any(f.get("type") == "task_outcome_stage" for f in ws.sent)
    assert [f.get("delivery_id") for f in ws.sent] == ["del-stage-flush-a"]

    # Without reset, pending card A flushes strictly before task_outcome_stage B is sent.
    mgr_ok = _OutcomeManager(ws=None)
    mgr_ok._remember_pending_task_outcome_commit(
        "del-stage-ok-a", _sample_outcome_block("comm-stage-ok-a"), generation=0
    )
    ws_ok = _ConnectedWS()
    mgr_ok._websocket_slot = ws_ok
    staged_ok = await mgr_ok.stage_task_outcome(
        "del-stage-ok-b",
        _sample_outcome_block("comm-stage-ok-b"),
        expected_generation=0,
    )
    assert staged_ok is True
    assert [(f.get("type"), f.get("delivery_id")) for f in ws_ok.sent] == [
        ("task_outcome_commit", "del-stage-ok-a"),
        ("task_outcome_stage", "del-stage-ok-b"),
    ]


@pytest.mark.asyncio
async def test_start_session_new_true_bumps_generation_once_and_preserves_new_dialog_pending_cards() -> None:
    """Same start_session(new=True) skips duplicate invalidation in _start_session_reset_state_for_new while standalone reset still invalidates."""
    start_op = SimpleNamespace(task=asyncio.current_task(), children=set())

    class _TwoPhaseStartHarness(_OutcomeManager):
        def __init__(self, ws: Any = None) -> None:
            super().__init__(ws)
            self.input_cache_lock = asyncio.Lock()
            self.pending_input_data: list[Any] = []
            self._active_op: Any = start_op

        def _current_start_request(self) -> Any:
            return self._active_op

        async def _cleanup_pending_session_resources(self) -> None:
            return None

        def _check_start_operation(self) -> None:
            return None

        async def _reset_preparation_state(self, *, clear_main_cache: bool = False) -> None:
            return None

        def _reset_voice_echo_suppression_cache(self) -> None:
            return None

        async def _maybe_kick_activity_loop_for_context_prompt(self) -> None:
            return None

        def _clear_pending_context_appends(self, **_kw: Any) -> None:
            return None

        async def send_session_preparing(self, _input_mode: str) -> None:
            raise RuntimeError("prepare-done-for-test")

    mgr = _TwoPhaseStartHarness(ws=None)
    mgr._remember_pending_task_outcome_commit(
        "del-old-gen0", _sample_outcome_block("comm-old-gen0"), generation=0
    )
    ws = _ConnectedWS()
    with pytest.raises(RuntimeError, match="prepare-done-for-test"):
        await LifecycleMixin._start_session_prepare_runtime(mgr, ws, "text", True, time.time())
    assert mgr._get_task_outcome_generation() == 1
    assert getattr(mgr, "_pending_task_outcome_commits", {}) == {}

    # A new-dialog card buffered at gen=1 during startup must survive phase 2 of the SAME start_session(new=True).
    mgr._remember_pending_task_outcome_commit(
        "del-new-gen1", _sample_outcome_block("comm-new-gen1"), generation=1
    )
    await LifecycleMixin._start_session_reset_state_for_new(mgr)
    assert mgr._get_task_outcome_generation() == 1
    assert "del-new-gen1" in getattr(mgr, "_pending_task_outcome_commits", {})

    # A subsequent standalone reset (no prior prepare_runtime for it) still bumps generation and clears pending!
    mgr._active_op = None
    await LifecycleMixin._start_session_reset_state_for_new(mgr)
    assert mgr._get_task_outcome_generation() == 2
    assert getattr(mgr, "_pending_task_outcome_commits", {}) == {}


@pytest.mark.asyncio
async def test_reset_clears_card_output_hint_for_already_committed_queued_callbacks_while_keeping_dedup_and_question_hints() -> None:
    """invalidate_staged_task_outcomes_for_reset strips card-bound output_hint even when _task_outcome_committed is True."""
    ws = _ConnectedWS()
    mgr = _OutcomeManager(ws)
    card_hint = "Full details and artifacts are displayed in the chat card."
    question_hint = "A question card is visible for the user."

    cb_committed_card = {
        "_callback_delivery_id": "del-passive-committed",
        "_task_outcome_block": _sample_outcome_block("comm-passive-committed"),
        "_task_outcome_staged": False,
        "_task_outcome_committed": True,
        "output_hint": card_hint,
        "_task_outcome_output_hint": card_hint,
        "origin": "task_result",
        "channel": "task_agent",
        "status": "completed",
        "summary": "Passive committed before reset",
    }
    cb_question = {
        "_callback_delivery_id": "del-q-keep",
        "origin": "event",
        "channel": "task_agent",
        "question": {"id": "q-keep", "prompt": "Continue?"},
        "output_hint": question_hint,
        "status": "blocked",
        "summary": "Waiting for user",
    }
    mgr.enqueue_agent_callback(cb_committed_card)
    mgr.enqueue_agent_callback(cb_question)
    # Also seed a matching pending_extra_replies mirror to cover hot-swap path.
    mgr.pending_extra_replies.append(
        {
            "_callback_delivery_id": "del-passive-committed",
            "origin": "task_result",
            "summary": "Passive committed before reset",
            "output_hint": card_hint,
        }
    )

    withdrawn_ids = mgr.invalidate_staged_task_outcomes_for_reset()
    assert withdrawn_ids == []
    # Card visibility hint cleared on both callback and mirror, while committed dedup state is preserved!
    assert "output_hint" not in cb_committed_card
    assert cb_committed_card["_task_outcome_committed"] is True
    committed_mirrors = [
        e for e in mgr.pending_extra_replies if e.get("_callback_delivery_id") == "del-passive-committed"
    ]
    assert committed_mirrors and all("output_hint" not in m for m in committed_mirrors)
    # Non-card question hint stays intact.
    assert cb_question.get("output_hint") == question_hint


@pytest.mark.asyncio
async def test_flush_pending_retains_entry_and_reflushes_if_ws_switches_mid_send() -> None:
    """If self.websocket switches to ws_new while flush writes to ws_old, keep entry pending and re-deliver to ws_new."""
    send_entered = asyncio.Event()
    send_release = asyncio.Event()

    class _SlowSuccessOldWS(_ConnectedWS):
        async def send_json(self, payload: dict[str, Any]) -> None:
            send_entered.set()
            await send_release.wait()
            await super().send_json(payload)

    ws_old = _SlowSuccessOldWS()
    mgr = _OutcomeManager(ws=None)
    cb = {
        "_callback_delivery_id": "del-mid-flush-swap",
        "_task_outcome_block": _sample_outcome_block("comm-mid-flush-swap"),
        "_task_outcome_staged": False,
        "_task_outcome_generation": 0,
        "origin": "task_result",
        "channel": "task_agent",
    }
    mgr._remember_pending_task_outcome_commit(
        "del-mid-flush-swap", cb["_task_outcome_block"], cb=cb, generation=0
    )
    mgr._websocket_slot = ws_old

    flush_task = asyncio.create_task(mgr.flush_pending_task_outcome_commits())
    await asyncio.wait_for(send_entered.wait(), timeout=1.0)
    # Client reconnects to ws_new while old socket's send_json is still in-flight!
    ws_new = _ConnectedWS()
    mgr.websocket = ws_new
    send_release.set()

    flushed_old = await asyncio.wait_for(flush_task, timeout=1.0)
    assert flushed_old == 0
    await mgr.flush_bg()

    new_commits = [
        f
        for f in ws_new.sent
        if f.get("type") == "task_outcome_commit"
        and f.get("delivery_id") == "del-mid-flush-swap"
        and f.get("mode") == "standalone"
    ]
    assert len(new_commits) == 1
    assert cb["_task_outcome_committed"] is True
    assert getattr(mgr, "_pending_task_outcome_commits", {}) == {}


@pytest.mark.asyncio
async def test_acommit_callback_task_outcome_reflushes_on_mid_send_ws_switch_even_when_old_send_succeeds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When WS switches to ws_new mid-send and ws_old still returns success, keep card pending and flush it to ws_new."""
    for commit_mode, turn_arg in (("attach", "turn-swap-1"), ("standalone", None)):
        send_entered = asyncio.Event()
        send_release = asyncio.Event()

        class _SlowOkOldWS(_ConnectedWS):
            async def send_json(self, payload: dict[str, Any]) -> None:
                if payload.get("type") == "task_outcome_commit":
                    send_entered.set()
                    await send_release.wait()
                await super().send_json(payload)

        ws_old = _SlowOkOldWS()
        mgr = _OutcomeManager(ws_old)
        cb = {
            "_callback_delivery_id": f"del-mid-commit-{commit_mode}",
            "_task_outcome_block": _sample_outcome_block(f"comm-mid-commit-{commit_mode}"),
            "_task_outcome_staged": True,
            "_task_outcome_generation": 0,
            "origin": "task_result",
            "channel": "task_agent",
        }
        task = asyncio.create_task(
            mgr._acommit_callback_task_outcome(
                cb, mode=commit_mode, turn_id=turn_arg, expected_generation=0
            )
        )
        await asyncio.wait_for(send_entered.wait(), timeout=1.0)
        ws_new = _ConnectedWS()
        mgr.websocket = ws_new
        send_release.set()

        assert await asyncio.wait_for(task, timeout=1.0) is False
        await mgr.flush_bg()
        new_commits = [
            f
            for f in ws_new.sent
            if f.get("type") == "task_outcome_commit"
            and f.get("delivery_id") == f"del-mid-commit-{commit_mode}"
            and f.get("mode") == "standalone"
        ]
        assert len(new_commits) == 1
        assert cb["_task_outcome_committed"] is True
        assert getattr(mgr, "_pending_task_outcome_commits", {}) == {}

    # Same mid-send WS-switch protection on direct_reply path in character_runtime.
    direct_entered = asyncio.Event()
    direct_release = asyncio.Event()

    class _SlowDirectOldWS(_ConnectedWS):
        async def send_json(self, payload: dict[str, Any]) -> None:
            if payload.get("type") == "task_outcome_commit":
                direct_entered.set()
                await direct_release.wait()
            await super().send_json(payload)

    mgr_dir = _OutcomeManager(_SlowDirectOldWS())
    direct_texts: list[str] = []

    async def _rot() -> None:
        mgr_dir.current_speech_id = "sid-dir-swap"

    async def _send_txt(text: str, *_a: Any, **_kw: Any) -> bool:
        direct_texts.append(text)
        return True

    async def _complete_dir(**_kw: Any) -> None:
        return None

    mgr_dir.rotate_speech_id_for_response_done = _rot  # type: ignore[method-assign]
    mgr_dir.send_lanlan_response = _send_txt  # type: ignore[method-assign]
    mgr_dir.handle_proactive_complete = _complete_dir  # type: ignore[method-assign]
    monkeypatch.setattr(
        character_runtime,
        "_get_session_manager",
        lambda name: mgr_dir if name == "Neko" else None,
    )
    dir_event: dict[str, Any] = {
        "event_type": "task_result",
        "lanlan_name": "Neko",
        "task_id": "comm-dir-mid-swap",
        "channel": CHANNEL_TASK_AGENT,
        "status": "completed",
        "success": True,
        "title": "Direct swap",
        "source_kind": "task_agent",
        "source_name": "Direct swap",
        "text": "Direct body.",
        "summary": "Direct body.",
        "detail": "Direct body.",
        "has_diff": True,
        "landed_files_count": 1,
        "delivery_mode": "proactive",
        "direct_reply": True,
        "commission_ref": {"page": "commission", "commission": "comm-dir-mid-swap", "tab": "diff"},
    }
    dir_task = asyncio.create_task(character_runtime._handle_agent_event(dir_event))
    await asyncio.wait_for(direct_entered.wait(), timeout=1.0)
    ws_dir_new = _ConnectedWS()
    mgr_dir.websocket = ws_dir_new
    direct_release.set()
    await asyncio.wait_for(dir_task, timeout=1.0)
    await mgr_dir.flush_bg()
    assert direct_texts == ["Direct body."]
    dir_commits = [
        f
        for f in ws_dir_new.sent
        if f.get("type") == "task_outcome_commit"
        and f.get("mode") == "standalone"
        and f.get("block", {}).get("commissionId") == "comm-dir-mid-swap"
    ]
    assert len(dir_commits) == 1


@pytest.mark.asyncio
async def test_voice_outcome_binds_to_actual_rotated_response_turn_and_degrades_on_interrupt_complete_or_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Provider-agnostic voice outcome attach tracks actual emitted turn_id (even after Gemini-like rotation) and degrades cleanly."""
    import re
    from main_logic.core.turn import TurnMixin

    timers = _VirtualProactiveTimers(monkeypatch)
    monkeypatch.setattr("main_logic.core.proactive._VOICE_PROACTIVE_ACK_GRACE_S", 0.05)
    monkeypatch.setattr("main_logic.core.proactive._VOICE_OUTCOME_ATTACH_WAIT_S", 0.5)

    class _VoiceTurnOutcomeManager(_OutcomeManager, TurnMixin):
        def __init__(self, ws: Any) -> None:
            super().__init__(ws)
            self.use_tts = False
            self.emotion_pattern = re.compile(r"<(.*?)>")
            self._active_text_request_id = None
            self._takeover_input_dispatcher = None
            self._activity_tracker = SimpleNamespace(on_voice_rms=lambda: None, on_user_message=lambda **_kw: None)
            self._turn_dispatcher = None
            self._master_emotion = None
            self._session_turn_count = 0
            self.is_preparing_new_session = False

        async def send_lanlan_response(self, *_a: Any, **_kw: Any) -> bool:
            return True

        async def _emit_turn_end(self, *_a: Any, **_kw: Any) -> None:
            return None

        async def _finalize_turn_after_emit(self) -> None:
            return None

        def _should_suppress_dirty_voice_transcript(self, _text: str) -> bool:
            return False

        async def _broadcast_voice_transcript_observed(self, _text: str) -> None:
            return None

        def _note_user_turn(self, **_kw: Any) -> None:
            return None

        def note_user_engagement(self, **_kw: Any) -> None:
            return None

        def _register_recent_user_text(self, *_a: Any, **_kw: Any) -> None:
            return None

        async def send_user_transcript(self, *_a: Any, **_kw: Any) -> None:
            return None

        def _remember_recent_user_voice_transcript(self, *_a: Any, **_kw: Any) -> None:
            return None

    class _VoiceRT(OmniRealtimeClient):
        @classmethod
        def create(cls) -> "_VoiceRT":
            obj = cls.__new__(cls)
            obj._user_recent_activity_time = 0.0
            obj._user_recent_activity_window = 0.0
            obj._proactive_inject_awaiting_outcome = False
            obj._inject_rejection_handlers = {}
            obj.on_sid_rotate = None
            return obj

        def is_active_response(self) -> bool:
            return False

        async def inject_text_and_request_response(self, instruction: str, **_kw: Any) -> None:
            return None

    def _make_voice_cb(did: str) -> dict[str, Any]:
        return {
            "_callback_delivery_id": did,
            "_task_outcome_block": _sample_outcome_block(f"comm-{did}"),
            "_task_outcome_staged": True,
            "origin": "task_result",
            "channel": "task_agent",
            "status": "completed",
            "summary": "Done",
            "spoken_brief": "Done",
        }

    # (a) Rotation + handle_text_data arrives DURING grace window -> attaches to rotated turn_id.
    ws_a = _ConnectedWS()
    mgr_a = _VoiceTurnOutcomeManager(ws_a)
    mgr_a.session = _VoiceRT.create()
    mgr_a.current_speech_id = "pre-inject-stale-sid"
    mgr_a.enqueue_agent_callback(_make_voice_cb("del-grace-in"))
    assert await mgr_a.trigger_agent_callbacks() is True
    # Simulate Gemini-style on_new_message rotating current_speech_id right before first response chunk.
    mgr_a.current_speech_id = "gemini-rotated-in-grace"
    await mgr_a.handle_text_data("Finished checking the files.", True)
    await timers.advance(0.06)
    await mgr_a.flush_bg()
    commits_a = [f for f in ws_a.sent if f.get("delivery_id") == "del-grace-in"]
    assert len(commits_a) == 1
    assert commits_a[0]["mode"] == "attach"
    assert commits_a[0]["turn_id"] == "gemini-rotated-in-grace"

    # (b) Rotation + handle_output_transcript arrives AFTER grace window -> deferred waiter attaches to rotated turn_id.
    ws_b = _ConnectedWS()
    mgr_b = _VoiceTurnOutcomeManager(ws_b)
    mgr_b.session = _VoiceRT.create()
    mgr_b.current_speech_id = "pre-inject-stale-b"
    mgr_b.enqueue_agent_callback(_make_voice_cb("del-grace-after"))
    assert await mgr_b.trigger_agent_callbacks() is True
    await timers.advance(0.06)
    # Not committed yet: waiting for actual response turn_id.
    assert [f for f in ws_b.sent if f.get("delivery_id") == "del-grace-after"] == []
    mgr_b.current_speech_id = "gemini-rotated-after-grace"
    await mgr_b.handle_output_transcript("All done!", True)
    await mgr_b.flush_bg()
    commits_b = [f for f in ws_b.sent if f.get("delivery_id") == "del-grace-after"]
    assert len(commits_b) == 1
    assert commits_b[0]["mode"] == "attach"
    assert commits_b[0]["turn_id"] == "gemini-rotated-after-grace"

    # (c) User speaks DURING grace window -> degrades immediately to standalone (never attaches to user's turn).
    ws_c = _ConnectedWS()
    mgr_c = _VoiceTurnOutcomeManager(ws_c)
    mgr_c.session = _VoiceRT.create()
    mgr_c.current_speech_id = "pre-inject-stale-c"
    mgr_c.enqueue_agent_callback(_make_voice_cb("del-user-in-grace"))
    assert await mgr_c.trigger_agent_callbacks() is True
    mgr_c._note_voice_user_input_interrupted()
    await timers.advance(0.06)
    await mgr_c.flush_bg()
    commits_c = [f for f in ws_c.sent if f.get("delivery_id") == "del-user-in-grace"]
    assert len(commits_c) == 1
    assert commits_c[0]["mode"] == "standalone"

    # (d) User speaks via handle_input_transcript AFTER grace window while waiting -> degrades immediately to standalone.
    ws_d = _ConnectedWS()
    mgr_d = _VoiceTurnOutcomeManager(ws_d)
    mgr_d.session = _VoiceRT.create()
    mgr_d.enqueue_agent_callback(_make_voice_cb("del-user-after-grace"))
    assert await mgr_d.trigger_agent_callbacks() is True
    await timers.advance(0.06)
    assert [f for f in ws_d.sent if f.get("delivery_id") == "del-user-after-grace"] == []
    # Trigger real handle_input_transcript admission path (is_voice_source=False skips voice-only side effects).
    mgr_d.sync_message_queue = SimpleNamespace(put=lambda *_a, **_kw: None)
    await mgr_d.handle_input_transcript("Wait, stop that", is_voice_source=False)
    await mgr_d.flush_bg()
    commits_d = [f for f in ws_d.sent if f.get("delivery_id") == "del-user-after-grace"]
    assert len(commits_d) == 1
    assert commits_d[0]["mode"] == "standalone"

    # (e) Audio-only reply finishes via handle_response_complete without text -> degrades to standalone.
    ws_e = _ConnectedWS()
    mgr_e = _VoiceTurnOutcomeManager(ws_e)
    mgr_e.session = _VoiceRT.create()
    mgr_e.enqueue_agent_callback(_make_voice_cb("del-audio-only"))
    assert await mgr_e.trigger_agent_callbacks() is True
    await timers.advance(0.06)
    await mgr_e.handle_response_complete()
    await mgr_e.flush_bg()
    commits_e = [f for f in ws_e.sent if f.get("delivery_id") == "del-audio-only"]
    assert len(commits_e) == 1
    assert commits_e[0]["mode"] == "standalone"

    # (f) Silent timeout degrades to standalone, whereas chat clear cancels pending waiter with zero commits.
    ws_f = _ConnectedWS()
    mgr_f = _VoiceTurnOutcomeManager(ws_f)
    mgr_f.session = _VoiceRT.create()
    mgr_f.enqueue_agent_callback(_make_voice_cb("del-timeout"))
    assert await mgr_f.trigger_agent_callbacks() is True
    await timers.advance(0.6)
    await mgr_f.flush_bg()
    commits_f = [f for f in ws_f.sent if f.get("delivery_id") == "del-timeout"]
    assert len(commits_f) == 1
    assert commits_f[0]["mode"] == "standalone"

    ws_g = _ConnectedWS()
    mgr_g = _VoiceTurnOutcomeManager(ws_g)
    mgr_g.session = _VoiceRT.create()
    mgr_g.enqueue_agent_callback(_make_voice_cb("del-reset-cancel"))
    assert await mgr_g.trigger_agent_callbacks() is True
    await timers.advance(0.06)
    mgr_g.invalidate_staged_task_outcomes_for_reset()
    await timers.advance(0.6)
    await mgr_g.flush_bg()
    assert not any(
        f.get("delivery_id") == "del-reset-cancel" and f.get("mode") in ("attach", "standalone")
        for f in ws_g.sent
    )


@pytest.mark.asyncio
async def test_acommit_callbacks_task_outcomes_buffers_unstarted_tail_on_cancel_without_rebuffering_prefix() -> None:
    """Batch cancellation preserves unstarted tail cards in _pending_task_outcome_commits without re-buffering committed prefix."""
    second_entered = asyncio.Event()
    hold_forever = asyncio.Event()

    class _BlockSecondWS(_ConnectedWS):
        async def send_json(self, payload: dict[str, Any]) -> None:
            if payload.get("delivery_id") == "del-batch-1":
                second_entered.set()
                await hold_forever.wait()
            await super().send_json(payload)

    mgr = _OutcomeManager(_BlockSecondWS())
    cbs = [
        {
            "_callback_delivery_id": f"del-batch-{i}",
            "_task_outcome_block": _sample_outcome_block(f"comm-batch-{i}"),
            "_task_outcome_staged": True,
            "_task_outcome_generation": 0,
            "origin": "task_result",
            "channel": "task_agent",
        }
        for i in range(3)
    ]
    task = asyncio.create_task(
        mgr._acommit_callbacks_task_outcomes(cbs, mode="standalone", expected_generation=0)
    )
    await asyncio.wait_for(second_entered.wait(), timeout=1.0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert cbs[0]["_task_outcome_committed"] is True
    pending = getattr(mgr, "_pending_task_outcome_commits", {})
    assert "del-batch-0" not in pending
    assert "del-batch-1" in pending
    assert "del-batch-2" in pending

    # Reconnect flushes only the interrupted + unstarted tail cards (never duplicates cb0).
    ws_back = _ConnectedWS()
    mgr.websocket = ws_back
    await mgr.flush_bg()
    sent_ids = [f.get("delivery_id") for f in ws_back.sent if f.get("type") == "task_outcome_commit"]
    assert sent_ids == ["del-batch-1", "del-batch-2"]
    assert cbs[1]["_task_outcome_committed"] is True
    assert cbs[2]["_task_outcome_committed"] is True


@pytest.mark.asyncio
async def test_direct_reply_cancelled_commit_buffers_standalone_card_only_for_valid_generation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cancelling direct_reply card commit preserves the card for reconnect when generation is valid, and skips stale gen."""
    # 1. Valid generation -> buffers card without resending text, then reconnect flushes.
    send_entered = asyncio.Event()
    hold_forever = asyncio.Event()

    class _CancelDirectWS(_ConnectedWS):
        async def send_json(self, payload: dict[str, Any]) -> None:
            if payload.get("type") == "task_outcome_commit":
                send_entered.set()
                await hold_forever.wait()
            await super().send_json(payload)

    mgr = _OutcomeManager(_CancelDirectWS())
    replies: list[str] = []

    async def _rot() -> None:
        mgr.current_speech_id = "sid-dir-cancel"

    async def _send(text: str, *_a: Any, **_kw: Any) -> bool:
        replies.append(text)
        return True

    async def _done(**_kw: Any) -> None:
        return None

    mgr.rotate_speech_id_for_response_done = _rot  # type: ignore[method-assign]
    mgr.send_lanlan_response = _send  # type: ignore[method-assign]
    mgr.handle_proactive_complete = _done  # type: ignore[method-assign]
    monkeypatch.setattr(
        character_runtime,
        "_get_session_manager",
        lambda name: mgr if name == "Neko" else None,
    )
    ev: dict[str, Any] = {
        "event_type": "task_result",
        "lanlan_name": "Neko",
        "task_id": "comm-dir-cancel",
        "channel": CHANNEL_TASK_AGENT,
        "status": "completed",
        "success": True,
        "title": "Direct cancel",
        "source_kind": "task_agent",
        "source_name": "Direct cancel",
        "text": "Direct text.",
        "summary": "Direct text.",
        "detail": "Direct text.",
        "has_diff": True,
        "landed_files_count": 1,
        "delivery_mode": "proactive",
        "direct_reply": True,
        "delivery_id": "del-dir-cancel",
        "commission_ref": {"page": "commission", "commission": "comm-dir-cancel", "tab": "diff"},
    }
    t = asyncio.create_task(character_runtime._handle_agent_event(ev))
    await asyncio.wait_for(send_entered.wait(), timeout=1.0)
    t.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t

    assert replies == ["Direct text."]
    assert "del-dir-cancel" in getattr(mgr, "_pending_task_outcome_commits", {})
    ws_reconn = _ConnectedWS()
    mgr.websocket = ws_reconn
    await mgr.flush_bg()
    assert replies == ["Direct text."]
    assert any(
        f.get("delivery_id") == "del-dir-cancel" and f.get("mode") == "standalone"
        for f in ws_reconn.sent
    )

    # 2. Stale generation (chat cleared before cancel) -> must NOT buffer into new chat.
    send_entered.clear()
    mgr_stale = _OutcomeManager(_CancelDirectWS())

    async def _rot_s() -> None:
        mgr_stale.current_speech_id = "sid-dir-cancel-stale"

    mgr_stale.rotate_speech_id_for_response_done = _rot_s  # type: ignore[method-assign]
    mgr_stale.send_lanlan_response = _send  # type: ignore[method-assign]
    mgr_stale.handle_proactive_complete = _done  # type: ignore[method-assign]
    monkeypatch.setattr(
        character_runtime,
        "_get_session_manager",
        lambda name: mgr_stale if name == "Neko" else None,
    )
    t_stale = asyncio.create_task(
        character_runtime._handle_agent_event({**ev, "delivery_id": "del-dir-cancel-stale"})
    )
    await asyncio.wait_for(send_entered.wait(), timeout=1.0)
    mgr_stale.invalidate_staged_task_outcomes_for_reset()
    t_stale.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t_stale
    assert getattr(mgr_stale, "_pending_task_outcome_commits", {}) == {}


@pytest.mark.asyncio
async def test_empty_text_failed_commit_withdraws_staged_card_when_chat_cleared_mid_commit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Empty-text proactive event withdraws staged card when generation bumps during failed commit, and buffers when unchanged."""
    ws = _ConnectedWS()
    mgr = _OutcomeManager(ws)
    calls: list[dict[str, Any]] = []

    async def _commit_resets_and_fails(delivery_id: str, **kwargs: Any) -> bool:
        calls.append({"delivery_id": delivery_id, **kwargs})
        if kwargs.get("mode") != "withdraw":
            mgr.invalidate_staged_task_outcomes_for_reset()
            return False
        return True

    mgr.commit_task_outcome = _commit_resets_and_fails  # type: ignore[method-assign]
    monkeypatch.setattr(
        character_runtime,
        "_get_session_manager",
        lambda name: mgr if name == "Neko" else None,
    )
    ev: dict[str, Any] = {
        "event_type": "task_result",
        "lanlan_name": "Neko",
        "task_id": "comm-empty-clear-mid",
        "channel": CHANNEL_TASK_AGENT,
        "status": "completed",
        "success": True,
        "title": "Empty diff",
        "source_kind": "task_agent",
        "source_name": "Empty diff",
        "text": "",
        "summary": "",
        "detail": "",
        "has_diff": True,
        "landed_files_count": 1,
        "delivery_mode": "proactive",
        "delivery_id": "del-empty-clear-mid",
        "commission_ref": {"page": "commission", "commission": "comm-empty-clear-mid", "tab": "diff"},
    }
    await character_runtime._handle_agent_event(ev)
    assert [c["mode"] for c in calls] == ["standalone", "withdraw"]
    assert all(c["delivery_id"] == "del-empty-clear-mid" for c in calls)
    assert getattr(mgr, "_pending_task_outcome_commits", {}) == {}

    # When generation stays unchanged on failure, empty-text proactive card still buffers for reconnect.
    ws_same = _ConnectedWS()
    mgr_same = _OutcomeManager(ws_same)
    calls_same: list[dict[str, Any]] = []

    async def _commit_fails_same_gen(delivery_id: str, **kwargs: Any) -> bool:
        calls_same.append({"delivery_id": delivery_id, **kwargs})
        return False

    mgr_same.commit_task_outcome = _commit_fails_same_gen  # type: ignore[method-assign]
    monkeypatch.setattr(
        character_runtime,
        "_get_session_manager",
        lambda name: mgr_same if name == "Neko" else None,
    )
    await character_runtime._handle_agent_event({**ev, "delivery_id": "del-empty-same-gen"})
    assert [c["mode"] for c in calls_same] == ["standalone"]
    assert "del-empty-same-gen" in getattr(mgr_same, "_pending_task_outcome_commits", {})


@pytest.mark.asyncio
async def test_text_proactive_cancellation_after_ack_finalizes_cards_only_for_valid_generation() -> None:
    """Cancelled text prompt_ephemeral after on_committed schedules attach/standalone in same gen, skips stale gen, and leaves unacked snapshots for requeue."""

    class _CancellingOffline(OmniOfflineClient):
        @classmethod
        def create(
            cls,
            *,
            commit_text: bool,
            commit_ack: bool,
            reset_mgr: Any = None,
        ) -> "_CancellingOffline":
            obj = cls.__new__(cls)
            obj.commit_text = commit_text
            obj.commit_ack = commit_ack
            obj.reset_mgr = reset_mgr
            obj.llm = None
            return obj

        async def prompt_ephemeral(
            self,
            instruction,
            *,
            images=None,
            on_committed=None,
            on_committed_text=None,
        ):
            if self.commit_text and on_committed_text is not None:
                on_committed_text("Partial reply already published.")
            if self.commit_ack and on_committed is not None:
                on_committed()
            if self.reset_mgr is not None:
                self.reset_mgr.invalidate_staged_task_outcomes_for_reset()
            raise asyncio.CancelledError("retired mid-proactive")

    def _make_cb(delivery_id: str, commission_id: str) -> dict[str, Any]:
        return {
            "_callback_delivery_id": delivery_id,
            "_task_outcome_block": _sample_outcome_block(commission_id),
            "_task_outcome_staged": True,
            "_task_outcome_generation": 0,
            "origin": "task_result",
            "channel": "task_agent",
            "status": "completed",
            "summary": f"{commission_id} done",
            "spoken_brief": f"{commission_id} done",
        }

    # 1. Text + ack committed before cancellation -> propagates CancelledError and attaches card to proactive_sid.
    ws_attach = _ConnectedWS()
    mgr_attach = _OutcomeManager(ws_attach)
    mgr_attach.session = _CancellingOffline.create(commit_text=True, commit_ack=True)
    cb_attach = _make_cb("del-cancel-attach", "comm-cancel-attach")
    mgr_attach.pending_extra_replies.append({"_callback_delivery_id": "del-cancel-attach"})
    snap_attach = [cb_attach]
    assert await mgr_attach.state.try_start_proactive(session=mgr_attach.session)
    with pytest.raises(asyncio.CancelledError):
        await mgr_attach._deliver_agent_callbacks_text(snap_attach)
    await mgr_attach.state.fire(SessionEvent.PROACTIVE_DONE)
    await mgr_attach.flush_bg()
    assert snap_attach == []
    assert mgr_attach.pending_extra_replies == []
    commits_attach = [f for f in ws_attach.sent if f.get("type") == "task_outcome_commit"]
    assert len(commits_attach) == 1
    assert commits_attach[0]["delivery_id"] == "del-cancel-attach"
    assert commits_attach[0]["mode"] == "attach"
    assert commits_attach[0]["turn_id"] == mgr_attach.current_speech_id

    # 2. Ack committed without visible text before cancellation -> propagates CancelledError and commits standalone.
    ws_standalone = _ConnectedWS()
    mgr_standalone = _OutcomeManager(ws_standalone)
    mgr_standalone.session = _CancellingOffline.create(commit_text=False, commit_ack=True)
    cb_standalone = _make_cb("del-cancel-standalone", "comm-cancel-standalone")
    snap_standalone = [cb_standalone]
    assert await mgr_standalone.state.try_start_proactive(session=mgr_standalone.session)
    with pytest.raises(asyncio.CancelledError):
        await mgr_standalone._deliver_agent_callbacks_text(snap_standalone)
    await mgr_standalone.state.fire(SessionEvent.PROACTIVE_DONE)
    await mgr_standalone.flush_bg()
    assert snap_standalone == []
    commits_standalone = [f for f in ws_standalone.sent if f.get("type") == "task_outcome_commit"]
    assert len(commits_standalone) == 1
    assert commits_standalone[0]["delivery_id"] == "del-cancel-standalone"
    assert commits_standalone[0]["mode"] == "standalone"
    assert commits_standalone[0]["block"]["commissionId"] == "comm-cancel-standalone"

    # 3. Chat cleared (generation bumped) before cancellation -> never schedules, commits, or buffers stale card.
    ws_stale = _ConnectedWS()
    mgr_stale = _OutcomeManager(ws_stale)
    mgr_stale.session = _CancellingOffline.create(
        commit_text=True,
        commit_ack=True,
        reset_mgr=mgr_stale,
    )
    cb_stale = _make_cb("del-cancel-stale", "comm-cancel-stale")
    snap_stale = [cb_stale]
    assert await mgr_stale.state.try_start_proactive(session=mgr_stale.session)
    with pytest.raises(asyncio.CancelledError):
        await mgr_stale._deliver_agent_callbacks_text(snap_stale)
    await mgr_stale.state.fire(SessionEvent.PROACTIVE_DONE)
    await mgr_stale.flush_bg()
    assert not any(
        f.get("type") == "task_outcome_commit" and f.get("mode") in ("attach", "standalone")
        for f in ws_stale.sent
    )
    assert getattr(mgr_stale, "_pending_task_outcome_commits", {}) == {}

    # 4. Cancelled BEFORE on_committed (ack_resolved=False) -> no premature commit; snapshot stays intact for outer requeue.
    ws_unacked = _ConnectedWS()
    mgr_unacked = _OutcomeManager(ws_unacked)
    mgr_unacked.session = _CancellingOffline.create(commit_text=False, commit_ack=False)
    cb_unacked = _make_cb("del-cancel-unacked", "comm-cancel-unacked")
    snap_unacked = [cb_unacked]
    assert await mgr_unacked.state.try_start_proactive(session=mgr_unacked.session)
    with pytest.raises(asyncio.CancelledError):
        await mgr_unacked._deliver_agent_callbacks_text(snap_unacked)
    await mgr_unacked.state.fire(SessionEvent.PROACTIVE_DONE)
    await mgr_unacked.flush_bg()
    assert snap_unacked == [cb_unacked]
    assert [f for f in ws_unacked.sent if f.get("type") == "task_outcome_commit"] == []
    assert getattr(mgr_unacked, "_pending_task_outcome_commits", {}) == {}


@pytest.mark.asyncio
async def test_ui_notice_passthrough_to_hud_toast_task_update_and_task_outcome_block(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Structured ui_notice flows through HudTasks, agent_notification (with task_id), and TaskOutcomeBlock."""
    from types import SimpleNamespace

    from app.agent_server import nekopower_mount

    notice = {
        "parts": [
            {
                "key": "agent.hudNotice.usageLimitStopped",
                "params": {"used": "5M"},
                "fallback": "This task reached the usage limit set for one task (5M tokens used).",
            }
        ]
    }
    en_fallback = "This task reached the usage limit set for one task (5M tokens used)."
    zh_llm_summary = "这件事用到了一件事的用量上限（已用 5M token），用户没有同意继续，已经停下。"

    # 1. HudTasks attaches ui_notice and replaces commission-language outcome_brief with English fallback.
    hud = nekopower_mount.HudTasks()
    ended_commission = SimpleNamespace(
        id="comm-usage-1",
        parent_id=None,
        status="blocked",
        route="task_agent",
        title="Refactor billing",
        dispatch_text="refactor billing",
        lanlan_name="Neko",
        session_id="sess-1",
        project="proj",
        started_at=100.0,
        created_at=99.0,
        ended_at=200.0,
        updated_at=200.0,
        result_summary=zh_llm_summary,
        status_reason="the user allowed no more",
        question=lambda: None,
    )
    first_task = hud.update(ended_commission)
    assert first_task is not None
    updated_task = hud.note_ui_notice("comm-usage-1", notice, outcome_brief=en_fallback[:48])
    assert updated_task is not None
    assert updated_task["ui_notice"] == notice
    assert updated_task["outcome_brief"] == en_fallback[:48]
    # Subsequent update preserves ui_notice & English fallback brief until status leaves ended.
    re_read = hud.update(ended_commission)
    assert re_read is not None
    assert re_read["ui_notice"] == notice
    assert re_read["outcome_brief"] == en_fallback[:48]

    # 2. character_runtime forwards task_id + ui_notice on agent_notification and uiNotice + English errorPreview on TaskOutcomeBlock.
    ws = _ConnectedWS()
    mgr = _OutcomeManager(ws)
    submitted: list[dict[str, Any]] = []
    mgr.submit_proactive_callback = lambda cb, **_kw: submitted.append(cb)  # type: ignore[method-assign]
    monkeypatch.setattr(character_runtime, "_get_session_manager", lambda name: mgr if name == "Neko" else None)

    event = {
        "event_type": "task_result",
        "lanlan_name": "Neko",
        "task_id": "comm-usage-1",
        "channel": "task_agent",
        "status": "blocked",
        "success": False,
        "text": en_fallback,
        "summary": zh_llm_summary,
        "detail": zh_llm_summary,
        "outcome_brief": en_fallback[:48],
        "error_message": "",
        "title": "Refactor billing",
        "delivery_mode": "proactive",
        "commission_ref": {"page": "commission", "commission": "comm-usage-1", "tab": "overview"},
        "ui_notice": notice,
    }
    await character_runtime._handle_agent_event(event)

    notifs = [f for f in ws.sent if f.get("type") == "agent_notification"]
    assert len(notifs) == 1
    assert notifs[0]["task_id"] == "comm-usage-1"
    assert notifs[0]["ui_notice"] == notice
    assert notifs[0]["text"] == en_fallback

    staged = [f for f in ws.sent if f.get("type") == "task_outcome_stage"]
    assert len(staged) == 1
    block = staged[0]["block"]
    assert block["uiNotice"] == notice
    # errorPreview uses English fallback text rather than leaking non-English LLM summary.
    assert block["errorPreview"] == en_fallback
    assert "已用 5M" not in block["errorPreview"]
    # LLM callback still keeps its localized summary independently.
    assert len(submitted) == 1
    assert submitted[0]["summary"] == zh_llm_summary
