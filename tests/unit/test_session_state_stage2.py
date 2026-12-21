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
"""Tests for SessionStateMachine Stage 2 consolidation and compatibility shims."""

from __future__ import annotations

import ast
import asyncio
import gc
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import main_logic.core as core_module
from main_logic.core.greeting import GreetingMixin
from main_logic.core.tts_runtime import TtsRuntimeMixin
from main_logic.session_state import (
    ConnectionLifecycleState,
    ProactivePhase,
    SessionEvent,
    SessionStateMachine,
    TurnOwner,
    TurnPlaybackState,
    _GenerationSignal,
    _LoopSafeLatch,
    begin_manager_session_start,
    bump_manager_user_session_abandon_epoch,
    end_manager_session_start,
    mark_manager_tts_done_pending,
    mark_manager_tts_done_queued,
    reset_manager_tts_done,
    rotate_manager_speech_id,
    set_manager_hot_swap_imminent,
    set_manager_session_active,
    set_manager_session_ready,
    set_manager_tts_done_flags,
    set_manager_voice_turn_wrap_up_hold,
)

pytestmark = pytest.mark.unit

_REPO_ROOT = Path(__file__).resolve().parents[2]
_STAGE2_ATTRS = frozenset({
    "current_speech_id",
    "_assistant_turn_speech_id",
    "_tts_done_queued_for_turn",
    "_tts_done_pending_until_ready",
    "_voice_turn_wrap_up_hold",
    "is_active",
    "session_ready",
    "is_hot_swap_imminent",
    "_starting_session_count",
    "_starting_input_mode",
    "_user_session_abandon_epoch",
})


# ── TurnPlaybackState & SessionStateMachine Stage 2 core ─────────────────────


def test_turn_playback_rotate_speech_clears_tts_done_and_bumps_generation():
    turn = TurnPlaybackState(
        current_speech_id="sid-0",
        assistant_turn_speech_id="asst-0",
        tts_done_queued_for_turn=True,
        tts_done_pending_until_ready=True,
    )

    gen1 = turn.rotate_speech("sid-1")
    assert gen1 == 1
    assert turn.speech_generation == 1
    assert turn.current_speech_id == "sid-1"
    assert turn.assistant_turn_speech_id == "asst-0"
    assert turn.tts_done_queued_for_turn is False
    assert turn.tts_done_pending_until_ready is False

    turn.mark_tts_done_pending()
    assert turn.tts_done_pending_until_ready is True
    assert turn.tts_done_queued_for_turn is False

    turn.mark_tts_done_queued()
    assert turn.tts_done_queued_for_turn is True
    assert turn.tts_done_pending_until_ready is False

    gen2 = turn.rotate_speech("sid-2", assistant_initiated=True, reset_tts_done=True)
    assert gen2 == 2
    assert turn.current_speech_id == "sid-2"
    assert turn.assistant_turn_speech_id == "sid-2"
    assert turn.tts_done_queued_for_turn is False
    assert turn.tts_done_pending_until_ready is False

    turn.mark_tts_done_queued()
    gen3 = turn.rotate_speech("sid-3", reset_tts_done=False)
    assert gen3 == 3
    assert turn.current_speech_id == "sid-3"
    assert turn.tts_done_queued_for_turn is True


@pytest.mark.asyncio
async def test_stage2_events_apply_state_and_notify_subscribers():
    sm = SessionStateMachine(lanlan_name="Lan")
    seen: list[tuple[SessionEvent, dict]] = []
    sm.subscribe(None, lambda ev, payload: seen.append((ev, dict(payload))))

    await sm.fire(SessionEvent.SESSION_ACTIVATED)
    assert sm.lifecycle.is_active is True

    await sm.fire(SessionEvent.HOT_SWAP_BEGIN)
    assert sm.lifecycle.is_hot_swap_imminent is True

    await sm.fire(SessionEvent.HOT_SWAP_END)
    assert sm.lifecycle.is_hot_swap_imminent is False

    await sm.fire(SessionEvent.TURN_ROTATED, sid="sid-a", assistant_initiated=True)
    assert sm.turn.current_speech_id == "sid-a"
    assert sm.turn.assistant_turn_speech_id == "sid-a"
    assert sm.turn.speech_generation == 1

    await sm.fire(SessionEvent.TTS_DONE_QUEUED)
    assert sm.turn.tts_done_queued_for_turn is True
    assert sm.turn.tts_done_pending_until_ready is False

    idle_gen = sm.lifecycle.turn_idle.generation
    await sm.fire(SessionEvent.SESSION_DEACTIVATED)
    assert sm.lifecycle.is_active is False
    assert sm.lifecycle.turn_idle.generation > idle_gen

    snap = sm.snapshot()
    assert snap["current_speech_id"] == "sid-a"
    assert snap["tts_done_queued_for_turn"] is True
    assert snap["is_active"] is False
    assert snap["speech_generation"] == 1
    assert [ev for ev, _ in seen] == [
        SessionEvent.SESSION_ACTIVATED,
        SessionEvent.HOT_SWAP_BEGIN,
        SessionEvent.HOT_SWAP_END,
        SessionEvent.TURN_ROTATED,
        SessionEvent.TTS_DONE_QUEUED,
        SessionEvent.SESSION_DEACTIVATED,
    ]


@pytest.mark.asyncio
async def test_can_start_proactive_keeps_stage1_user_owner_semantics():
    sm = SessionStateMachine(lanlan_name="Lan")
    await sm.fire(SessionEvent.USER_INPUT, sid="u-1")
    assert sm.owner is TurnOwner.USER
    assert sm.phase is ProactivePhase.IDLE
    assert sm.can_start_proactive() is True


# ── Loop-safe latch & generation signal (#371 #1) ────────────────────────────


def test_loop_safe_latch_initial_set_and_cross_loop_safety():
    latch = _LoopSafeLatch(initial_set=True)
    assert latch.is_set() is True

    async def wait_immediate():
        await latch.wait()

    asyncio.run(wait_immediate())

    latch.clear()
    assert latch.is_set() is False

    async def wait_and_release_loop1():
        woken = asyncio.Event()

        async def waiter():
            await latch.wait()
            woken.set()

        task = asyncio.create_task(waiter())
        await asyncio.sleep(0)
        assert not woken.is_set()
        latch.set()
        await asyncio.wait_for(task, timeout=1.0)
        assert woken.is_set()

    # Run on loop 1, close it, force GC, then reuse the same latch on loop 2.
    asyncio.run(wait_and_release_loop1())
    gc.collect()

    latch.clear()

    async def wait_and_release_loop2():
        async def setter():
            await asyncio.sleep(0)
            latch.set()

        t = asyncio.create_task(setter())
        await asyncio.wait_for(latch.wait(), timeout=1.0)
        await t

    asyncio.run(wait_and_release_loop2())
    assert latch.is_set() is True


def test_loop_safe_latch_ignores_closed_loop_without_raising():
    latch = _LoopSafeLatch(initial_set=False)
    loop1 = asyncio.new_event_loop()
    try:
        async def register_then_cancel():
            task = asyncio.create_task(latch.wait())
            await asyncio.sleep(0)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

        loop1.run_until_complete(register_then_cancel())
    finally:
        loop1.close()

    # Loop1 is closed (still referenced locally so WeakKeyDictionary still sees it).
    # set() and clear() must prune/skip it instead of raising Event loop is closed.
    latch.set()
    latch.clear()

    async def wait_on_fresh_loop():
        async def trigger():
            await asyncio.sleep(0)
            latch.set()

        t = asyncio.create_task(trigger())
        await asyncio.wait_for(latch.wait(), timeout=1.0)
        await t

    asyncio.run(wait_on_fresh_loop())


def test_generation_signal_no_lost_wakeup_and_cross_loop_safety():
    sig = _GenerationSignal()
    gen0 = sig.generation
    assert gen0 == 0

    # Notify before wait_change -> must return immediately (zero lost wakeup).
    gen1 = sig.notify()
    assert gen1 == 1

    async def immediate_after_notify():
        got = await asyncio.wait_for(sig.wait_change(gen0), timeout=1.0)
        assert got == gen1

    asyncio.run(immediate_after_notify())

    # Register waiter on loop1, close loop1, notify, then wait on loop2.
    loop1 = asyncio.new_event_loop()
    try:
        async def cancel_waiter():
            task = asyncio.create_task(sig.wait_change(sig.generation))
            await asyncio.sleep(0)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

        loop1.run_until_complete(cancel_waiter())
    finally:
        loop1.close()

    sig.notify()  # Must not fail on closed loop1

    async def concurrent_waiters_loop2():
        seen = sig.generation
        t1 = asyncio.create_task(sig.wait_change(seen))
        t2 = asyncio.create_task(sig.wait_change(seen))
        await asyncio.sleep(0)
        assert not t1.done() and not t2.done()
        expected = sig.notify()
        r1, r2 = await asyncio.wait_for(asyncio.gather(t1, t2), timeout=1.0)
        assert r1 == expected and r2 == expected

    asyncio.run(concurrent_waiters_loop2())


def test_connection_lifecycle_start_settled_latch_tracks_count():
    lc = ConnectionLifecycleState()
    assert lc.start_settled_event.is_set() is True

    g0 = lc.lifecycle_changed.generation
    lc.begin_start("audio", count=1)
    assert lc.starting_session_count == 1
    assert lc.starting_input_mode == "audio"
    assert lc.start_settled_event.is_set() is False
    assert lc.lifecycle_changed.generation > g0

    lc.begin_start("text")
    assert lc.starting_session_count == 2
    assert lc.starting_input_mode == "text"
    assert lc.start_settled_event.is_set() is False

    lc.end_start(reset_count=False)
    assert lc.starting_session_count == 1
    assert lc.starting_input_mode == "text"
    assert lc.start_settled_event.is_set() is False

    lc.end_start(reset_count=False)
    assert lc.starting_session_count == 0
    assert lc.starting_input_mode is None
    assert lc.start_settled_event.is_set() is True


# ── LLMSessionManager shims & _pre_state_written_fields (#357 #1 / #370 #2 / M2) ──


def test_pre_state_writes_migrate_once_and_never_overwrite_second_sm():
    """M2 guard: secondary mgr.state = sm2 must never replay pre-state writes."""
    mgr = core_module.LLMSessionManager.__new__(core_module.LLMSessionManager)
    mgr.lanlan_name = "Lan"

    # Untouched __new__ manager keeps AttributeError / getattr(..., None) semantics.
    assert getattr(mgr, "state", None) is None
    with pytest.raises(AttributeError):
        _ = mgr.state

    # Write Stage 2 fields BEFORE binding state.
    mgr.current_speech_id = "pre-sid"
    mgr._assistant_turn_speech_id = "pre-asst"
    mgr._tts_done_queued_for_turn = True
    mgr._tts_done_pending_until_ready = True
    mgr._voice_turn_wrap_up_hold = "hold-1"
    mgr.is_active = True
    mgr.is_hot_swap_imminent = True
    mgr._starting_session_count = 1
    mgr._starting_input_mode = "audio"
    mgr._user_session_abandon_epoch = 3

    assert "_pre_state_written_fields" in mgr.__dict__
    assert "current_speech_id" in mgr.__dict__["_pre_state_written_fields"]
    # session_ready was NOT written pre-state.
    assert "session_ready" not in mgr.__dict__["_pre_state_written_fields"]

    # First SM bind: pre-state writes migrate; untouched fields on sm1 are preserved.
    sm1 = SessionStateMachine(lanlan_name="Lan")
    sm1.lifecycle.set_session_ready(True)
    mgr.state = sm1

    assert sm1.turn.current_speech_id == "pre-sid"
    assert sm1.turn.assistant_turn_speech_id == "pre-asst"
    assert sm1.turn.tts_done_queued_for_turn is True
    assert sm1.turn.tts_done_pending_until_ready is True
    assert sm1.turn.voice_turn_wrap_up_hold == "hold-1"
    assert sm1.lifecycle.is_active is True
    assert sm1.lifecycle.session_ready is True  # Preserved from sm1!
    assert sm1.lifecycle.is_hot_swap_imminent is True
    assert sm1.lifecycle.starting_session_count == 1
    assert sm1.lifecycle.starting_input_mode == "audio"
    assert sm1.lifecycle.start_settled_event.is_set() is False
    assert sm1.lifecycle.user_session_abandon_epoch == 3

    # Critical guard (#357 #1 & #370 #2): _pre_state_written_fields is cleared immediately.
    assert not mgr.__dict__.get("_pre_state_written_fields")
    assert "_fallback_stage2_sm" not in mgr.__dict__

    # Subsequent writes go straight into sm1 and MUST NOT re-populate _pre_state_written_fields.
    mgr.current_speech_id = "sm1-live-sid"
    mgr.is_active = False
    assert sm1.turn.current_speech_id == "sm1-live-sid"
    assert sm1.lifecycle.is_active is False
    assert not mgr.__dict__.get("_pre_state_written_fields")

    # Secondary replacement mgr.state = sm2 MUST NOT replay pre-state or sm1 values onto sm2.
    sm2 = SessionStateMachine(lanlan_name="Lan")
    sm2.turn.current_speech_id = "sm2-preset"
    mgr.state = sm2

    assert sm2.turn.current_speech_id == "sm2-preset"
    assert sm2.turn.assistant_turn_speech_id is None
    assert sm2.turn.tts_done_queued_for_turn is False
    assert sm2.turn.tts_done_pending_until_ready is False
    assert sm2.lifecycle.is_active is False
    assert sm2.lifecycle.is_hot_swap_imminent is False
    assert sm2.lifecycle.starting_session_count == 0
    assert sm2.lifecycle.user_session_abandon_epoch == 0
    assert mgr.current_speech_id == "sm2-preset"

    # Clearing state to None preserves live Stage-2 values on the manager, AND
    # subsequent writes while state is None MUST NOT re-open pre-state migration
    # or overwrite sm3.
    mgr.current_speech_id = "from-sm2"
    mgr.state = None
    assert mgr.current_speech_id == "from-sm2"
    mgr.current_speech_id = "after-none"
    mgr.is_active = True
    assert not mgr.__dict__.get("_pre_state_written_fields")
    sm3 = SessionStateMachine(lanlan_name="Lan")
    mgr.state = sm3
    assert sm3.turn.current_speech_id is None
    assert sm3.lifecycle.is_active is False

    # Deleting mgr.state and mutating Stage-2 properties MUST likewise preserve
    # values locally without replaying onto a subsequent sm4.
    mgr.current_speech_id = "from-sm3"
    del mgr.state
    assert getattr(mgr, "state", None) is None
    assert mgr.current_speech_id == "from-sm3"
    mgr.is_active = True
    assert not mgr.__dict__.get("_pre_state_written_fields")
    sm4 = SessionStateMachine(lanlan_name="Lan")
    mgr.state = sm4
    assert sm4.turn.current_speech_id is None
    assert sm4.lifecycle.is_active is False


def test_non_sm_state_stub_keeps_stage2_properties_working():
    mgr = core_module.LLMSessionManager.__new__(core_module.LLMSessionManager)
    mgr.lanlan_name = "Lan"
    mgr.current_speech_id = "before-stub"

    stub = MagicMock()
    mgr.state = stub
    assert mgr.state is stub
    assert mgr.current_speech_id == "before-stub"
    # Pre-state migration record cleared once a stub is attached.
    assert not mgr.__dict__.get("_pre_state_written_fields")

    mgr.is_active = True
    mgr._tts_done_queued_for_turn = True
    assert mgr.is_active is True
    assert mgr._tts_done_queued_for_turn is True
    assert not mgr.__dict__.get("_pre_state_written_fields")

    # Switching later from stub to a real SM must not replay stub writes.
    sm = SessionStateMachine(lanlan_name="Lan")
    mgr.state = sm
    assert sm.turn.current_speech_id is None
    assert sm.lifecycle.is_active is False

    # Replacing a real SM with a Stage-1-only stub preserves live Stage-2 values
    # on the manager while still refusing to replay them onto a later SM.
    mgr.current_speech_id = "from-real-sm"
    mgr.is_active = True
    ns = SimpleNamespace(is_proactive_preempted=lambda *_a, **_kw: False)
    mgr.state = ns
    assert mgr.current_speech_id == "from-real-sm"
    assert mgr.is_active is True
    mgr.session_ready = True
    assert mgr.session_ready is True
    sm_next = SessionStateMachine(lanlan_name="Lan")
    mgr.state = sm_next
    assert sm_next.turn.current_speech_id is None
    assert sm_next.lifecycle.is_active is False
    assert sm_next.lifecycle.session_ready is False
    del mgr.state
    assert getattr(mgr, "state", None) is None


# ── End-to-end rotation & TTS done ledger atomicity (M1) ─────────────────────


@pytest.mark.asyncio
async def test_manager_rotation_helpers_and_proactive_claim_clear_tts_done():
    """M1 guard: rotate_speech MUST atomically clear tts_done_queued_for_turn."""
    mgr = core_module.LLMSessionManager.__new__(core_module.LLMSessionManager)
    mgr.lanlan_name = "Lan"
    mgr.lock = asyncio.Lock()
    mgr.state = SessionStateMachine(lanlan_name="Lan")
    mgr._tts_done_queued_for_turn = True
    mgr._tts_done_pending_until_ready = True
    mgr.current_speech_id = "old-sid"

    assert mgr.state.turn.tts_done_queued_for_turn is True
    assert mgr.state.turn.tts_done_pending_until_ready is True

    new_sid = rotate_manager_speech_id(mgr, "new-sid", assistant_initiated=True)
    assert new_sid == "new-sid"
    assert mgr.current_speech_id == "new-sid"
    assert mgr.state.turn.current_speech_id == "new-sid"
    assert mgr._assistant_turn_speech_id == "new-sid"
    assert mgr.state.turn.assistant_turn_speech_id == "new-sid"
    assert mgr._tts_done_queued_for_turn is False
    assert mgr.state.turn.tts_done_queued_for_turn is False
    assert mgr._tts_done_pending_until_ready is False
    assert mgr.state.turn.tts_done_pending_until_ready is False
    assert mgr.state.turn.speech_generation == 1


@pytest.mark.asyncio
async def test_mirror_assistant_speech_rotation_atomically_clears_tts_done():
    """M1 integration guard via LLMSessionManager.mirror_assistant_speech."""
    mgr = core_module.LLMSessionManager.__new__(core_module.LLMSessionManager)
    mgr.lanlan_name = "Lan"
    mgr.lock = asyncio.Lock()
    mgr.state = SessionStateMachine(lanlan_name="Lan")
    mgr.session = None
    mgr.websocket = None
    mgr.use_tts = False
    mgr.tts_thread = None
    mgr._speech_playback_gains = {}
    mgr._game_speech_correlation = None
    mgr.current_speech_id = "prior-sid"
    mgr._tts_done_queued_for_turn = True
    mgr._tts_done_pending_until_ready = True
    mgr.send_character_response = AsyncMock(return_value=True)
    mgr.remember_speech_playback_gain = MagicMock(return_value=None)
    mgr.ensure_tts_pipeline_alive = AsyncMock(return_value=None)

    result = await mgr.mirror_assistant_speech(
        "hello mirror",
        metadata={},
        interrupt_audio=False,
        mirror_text=False,
        emit_turn_end_after=False,
    )

    turn_id = result["speech_id"]
    assert turn_id is not None and turn_id != "prior-sid"
    assert mgr.current_speech_id == turn_id
    assert mgr.state.turn.current_speech_id == turn_id
    assert mgr._tts_done_queued_for_turn is False
    assert mgr.state.turn.tts_done_queued_for_turn is False
    assert mgr._tts_done_pending_until_ready is False
    assert mgr.state.turn.tts_done_pending_until_ready is False
    assert mgr.state.turn.speech_generation >= 1


def test_isolated_single_mixin_harnesses_remain_compatible():
    """Isolated mixin subclasses without SessionOwnershipMixin must not fail."""

    class _IsolatedGreeting(GreetingMixin):
        def __init__(self, with_sm: bool):
            self.current_speech_id = "old"
            self._assistant_turn_speech_id = None
            self._tts_done_queued_for_turn = True
            self._tts_done_pending_until_ready = True
            if with_sm:
                self.state = SessionStateMachine(lanlan_name="Iso")

    for with_sm in (False, True):
        h = _IsolatedGreeting(with_sm=with_sm)
        rotate_manager_speech_id(h, "rot-1", assistant_initiated=True)
        assert h.current_speech_id == "rot-1"
        assert h._assistant_turn_speech_id == "rot-1"
        assert h._tts_done_queued_for_turn is False
        assert h._tts_done_pending_until_ready is False
        if with_sm:
            assert h.state.turn.current_speech_id == "rot-1"
            assert h.state.turn.tts_done_queued_for_turn is False

    class _IsolatedTts(TtsRuntimeMixin):
        def __init__(self):
            self._tts_done_queued_for_turn = False
            self._tts_done_pending_until_ready = False

    t = _IsolatedTts()
    mark_manager_tts_done_pending(t)
    assert t._tts_done_pending_until_ready is True
    mark_manager_tts_done_queued(t)
    assert t._tts_done_queued_for_turn is True
    assert t._tts_done_pending_until_ready is False
    set_manager_tts_done_flags(t, queued=False, pending=True)
    assert t._tts_done_queued_for_turn is False
    assert t._tts_done_pending_until_ready is True
    reset_manager_tts_done(t)
    assert t._tts_done_queued_for_turn is False
    assert t._tts_done_pending_until_ready is False

    # Lifecycle helpers on plain namespace
    ns = SimpleNamespace(
        is_active=False,
        session_ready=False,
        is_hot_swap_imminent=False,
        _starting_session_count=0,
        _starting_input_mode=None,
        _user_session_abandon_epoch=0,
        _voice_turn_wrap_up_hold=None,
    )
    set_manager_session_active(ns, True)
    set_manager_session_ready(ns, True)
    set_manager_hot_swap_imminent(ns, True)
    begin_manager_session_start(ns, "audio", count=1)
    assert ns.is_active is True
    assert ns.session_ready is True
    assert ns.is_hot_swap_imminent is True
    assert ns._starting_session_count == 1
    assert ns._starting_input_mode == "audio"
    assert bump_manager_user_session_abandon_epoch(ns) == 1
    end_manager_session_start(ns, reset_count=True)
    assert ns._starting_session_count == 0
    assert ns._starting_input_mode is None
    set_manager_voice_turn_wrap_up_hold(ns, "t-1")
    assert ns._voice_turn_wrap_up_hold == "t-1"


@pytest.mark.asyncio
async def test_mirror_speech_stream_drain_rotates_speech_generation_and_clears_tts_done():
    """MirrorSpeechStream._drain must rotate via rotate_speech so speech_generation advances."""
    mgr = core_module.LLMSessionManager.__new__(core_module.LLMSessionManager)
    mgr.lanlan_name = "Lan"
    mgr.lock = asyncio.Lock()
    mgr.tts_cache_lock = asyncio.Lock()
    mgr.state = SessionStateMachine(lanlan_name="Lan")
    mgr.current_speech_id = "base-sid"
    mgr._tts_done_queued_for_turn = True
    mgr._tts_done_pending_until_ready = True
    mgr._mirror_stream_callbacks = {}
    mgr._mirror_stream_ends = {}
    mgr._mirror_stream_tail = None
    mgr._mirror_last_claimed_sid = None
    mgr._speech_playback_gains = {}
    mgr._bg_tasks = set()
    mgr.tts_thread = SimpleNamespace(is_alive=lambda: True)
    mgr.tts_ready = True
    mgr.tts_pending_chunks = []
    mgr.tts_request_queue = MagicMock()
    mgr.remember_speech_playback_gain = MagicMock(return_value=1.0)
    mgr.ensure_tts_pipeline_alive = AsyncMock(return_value=None)
    mgr._enqueue_tts_text_chunk = AsyncMock(return_value=None)
    mgr._request_tts_done_locked = MagicMock(return_value="queued")

    gen_before = mgr.state.turn.speech_generation
    stream = mgr.open_mirror_speech_stream(metadata={}, request_id="req-stage2-stream")
    # Wait until _drain claims the turn (rotates speech_id and enters wait loop).
    for _ in range(50):
        if mgr.current_speech_id == stream.speech_id:
            break
        await asyncio.sleep(0)

    assert mgr.current_speech_id == stream.speech_id
    assert mgr.state.turn.current_speech_id == stream.speech_id
    assert mgr.state.turn.speech_generation == gen_before + 1
    assert mgr._tts_done_queued_for_turn is False
    assert mgr.state.turn.tts_done_queued_for_turn is False
    assert mgr._tts_done_pending_until_ready is False
    assert mgr.state.turn.tts_done_pending_until_ready is False

    # Clean up the open stream so no background task leaks.
    stream.abort()
    if mgr._bg_tasks:
        await asyncio.gather(*tuple(mgr._bg_tasks), return_exceptions=True)


# ── Structural guards ────────────────────────────────────────────────────────


def test_no_bare_stage2_writes_in_core_mixins():
    """All Stage 2 mutations in main_logic/core mixins (any receiver) must route through session_state."""
    core_dir = _REPO_ROOT / "main_logic" / "core"
    violations: list[str] = []
    for path in sorted(core_dir.glob("*.py")):
        if path.name == "manager.py":
            continue
        tree = ast.parse(path.read_bytes(), filename=str(path))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Attribute)
                and node.attr in _STAGE2_ATTRS
                and isinstance(node.ctx, (ast.Store, ast.Del))
            ):
                # Exempt SessionOwnershipMixin's own compatibility shim writes to
                # ``*.turn.<field>`` / ``*.lifecycle.<field>``.
                if (
                    path.name == "session_lifecycle.py"
                    and isinstance(node.value, ast.Attribute)
                    and node.value.attr in {"turn", "lifecycle"}
                ):
                    continue
                violations.append(f"{path.name}:{node.lineno} {ast.unparse(node)}")
    assert not violations, f"Bare Stage 2 attribute writes in core mixins: {violations}"


def test_session_state_never_keys_event_loops_by_id():
    """#371 #1 guard: session_state.py must never call id(...) on event loops."""
    ss_path = _REPO_ROOT / "main_logic" / "session_state.py"
    tree = ast.parse(ss_path.read_bytes(), filename=str(ss_path))
    id_calls: list[int] = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "id"
        ):
            id_calls.append(node.lineno)
    assert not id_calls, f"Unexpected id(...) call(s) in session_state.py at lines {id_calls}"
