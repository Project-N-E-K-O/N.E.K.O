"""Event-driven wait primitives and monotonic TTS interrupt-ack tests (1C1-PR3a)."""

from __future__ import annotations

import asyncio
import gc
import threading
from queue import Queue
from threading import Event as ThreadEvent, Thread
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from main_logic.core import lifecycle as lifecycle_module
from main_logic.core import tts_runtime as tts_runtime_module
from main_logic.core.game_speech_audio_cache import GAME_SPEECH_AUDIO_CACHE
from main_logic.core.session_lifecycle import MAX_LIVE_LLM_CONNECTIONS, SessionOwnershipMixin
from main_logic.core.tts_lifecycle import MAX_LIVE_TTS_RUNTIMES, TtsLifecycleMixin
from main_logic.core.tts_records import (
    TTS_INTERRUPT_ACK_TIMEOUT_SECONDS,
    TtsRuntimeRecord,
    notify_generation_signal_threadsafe,
    register_signal_loop,
)
from main_logic.session_state import (
    SessionStateMachine,
    _GenerationSignal,
    _LoopSafeLatch,
    end_manager_session_start,
    set_manager_session_active,
)

LifecycleMixin = lifecycle_module.LifecycleMixin
TtsRuntimeMixin = tts_runtime_module.TtsRuntimeMixin


class _AliveThread:
    def __init__(self) -> None:
        self._alive = True

    def is_alive(self) -> bool:
        return self._alive

    def join(self, timeout=None) -> None:
        self._alive = False


class _ConnectedState:
    @property
    def CONNECTED(self):
        return self


class _FakeConnectedWS:
    client_state = _ConnectedState()


class _FullCoreHarness(SessionOwnershipMixin, LifecycleMixin, TtsLifecycleMixin, TtsRuntimeMixin):
    """Minimal harness combining the core mixins under test."""

    def __init__(self, character_name: str = "Lan") -> None:
        self.lanlan_name = character_name
        self.state = SessionStateMachine(lanlan_name=character_name)
        self.lock = asyncio.Lock()
        self.input_cache_lock = asyncio.Lock()
        self.tts_cache_lock = asyncio.Lock()
        self.session = None
        self.pending_session = None
        self.pending_use_tts = None
        self._pending_tts_disabled = None
        self.websocket = _FakeConnectedWS()
        self.message_handler_task = None
        self.final_swap_task = None
        self.background_preparation_task = None
        self.pending_session_warmed_up_event = None
        self.pending_session_final_prime_complete_event = None
        self.pending_input_data = []
        self._bg_tasks = set()
        self._init_session_lifecycle_state()
        self._init_tts_lifecycle_state()
        self.tts_thread = None
        self.tts_request_queue = Queue()
        self.tts_response_queue = Queue()
        self.tts_handler_task = None
        self.tts_ready = False
        self.tts_pending_chunks = []
        self._tts_capacity_exhausted = False
        self._tts_notified_error_keys = set()
        self._tts_respawn_task = None
        self._last_tts_error_code = ""
        self._tts_retry_notify_count = 0
        self._tts_rate_limit_backoff_level = 0
        self._tts_rate_limit_retry_at = 0.0
        self._tts_quota_blocked = False
        self._tts_quota_stale_speech_ids = None
        self._tts_quota_from_server_close = False
        self._tts_soft_flush_timer = None
        self._tts_replay_speech_id = None
        self._tts_replay_chunks = []
        self._tts_replay_sent_chunks = []
        self._tts_replay_done = False
        self._tts_replay_audio_emitted = False
        self._tts_replay_sentence_audio_emitted = False
        self._game_speech_completion_waiter = None
        self._game_speech_completion_speech_id = None
        self._game_speech_failed_speech_ids = set()
        self._pending_ai_voice_echo_chunks = []
        self._pending_ai_voice_echo_text = ""
        self._confirmed_ai_voice_echo_audio_speech_ids = set()
        self._recent_ai_voice_echo_text = ""
        self._recent_ai_voice_echo_at = 0.0
        self._audio_stream_epoch = 0
        self._session_start_circuit_open = False
        self.session_closed_by_server = False
        self.last_audio_send_error_time = 0.0
        self.user_language = "zh"
        self._conversation_turn_language = "zh-CN"
        self._set_conversation_turn_language = lambda *_a, **_k: None
        self.reset_session_start_circuit = lambda: None
        self._reset_tts_stream_normalizer = lambda: None
        self._reset_tts_replay_state = lambda: None
        self._discard_pending_ai_voice_echo = lambda: None
        self._cancel_tts_soft_flush = lambda: None
        self._cancel_game_speech_completion_wait = lambda: None
        self._clear_game_speech_correlation = lambda: None
        self._clear_pending_context_appends = lambda: None
        self._clear_audio_stream_queue = lambda _reason: None
        self._cancel_audio_stream_worker = lambda _reason: None
        self._reset_voice_echo_suppression_cache = lambda: None
        self._prune_request_staged_images = lambda: None
        self._reset_proactive_gate = lambda: None
        self.clear_speech_playback_gains = lambda: None
        self._close_independent_asr = AsyncMock()
        self._init_renew_status = AsyncMock()
        self._activity_tracker = MagicMock()
        self._session_end_message = lambda: {"type": "system", "data": "session end"}
        self.sync_message_queue = Queue()
        self.send_status = AsyncMock()
        self.send_speech = AsyncMock(return_value=True)
        self.send_audio_done = AsyncMock(return_value=True)
        self.send_session_started = AsyncMock()
        self.send_session_failed = AsyncMock()
        self._rerun_route_for_deduped_start = AsyncMock()


# ── 1. Monotonic TTS interrupt ack & anti-swallow draining ──────────────────


@pytest.mark.unit
@pytest.mark.asyncio
async def test_interrupt_ack_wakes_waiter_immediately_and_cleans_waiter_table(monkeypatch):
    assert TTS_INTERRUPT_ACK_TIMEOUT_SECONDS == 0.02
    # Widen the fallback window so the fast-path assertion stays deterministic
    # even on coarse Windows event-loop timers.
    monkeypatch.setattr(tts_runtime_module, "TTS_INTERRUPT_ACK_TIMEOUT_SECONDS", 0.5)
    mgr = _FullCoreHarness()
    mgr.tts_thread = _AliveThread()
    runtime = mgr._snapshot_tts_runtime()
    assert runtime is not None

    interrupt = mgr._interrupt_tts_now()
    assert interrupt is not None
    queued = mgr.tts_request_queue.get_nowait()
    assert queued == ("__interrupt__", 1)
    assert runtime.interrupt_generation == 1

    loop = asyncio.get_running_loop()
    started = loop.time()

    async def deliver_ack():
        await asyncio.sleep(0)
        assert runtime.resolve_interrupt_ack(1) is True

    ack_task = asyncio.create_task(deliver_ack())
    await mgr._let_tts_interrupt_land(interrupt)
    elapsed = loop.time() - started
    await ack_task

    assert runtime.acked_interrupt_generation == 1
    assert runtime._interrupt_ack_waiters == {}
    assert elapsed < 0.2


@pytest.mark.unit
@pytest.mark.asyncio
async def test_interrupt_ack_monotonic_watermark_wakes_earlier_generations():
    record = TtsRuntimeRecord(_AliveThread(), Queue(), Queue())
    g1 = record.next_interrupt_generation()
    g2 = record.next_interrupt_generation()
    assert (g1, g2) == (1, 2)

    w1 = record.register_interrupt_ack_waiter(g1)
    w2 = record.register_interrupt_ack_waiter(g2)
    assert not w1.is_set()
    assert not w2.is_set()

    # Coalesced ack for generation 2 must wake both gen 1 and gen 2 waiters.
    assert record.resolve_interrupt_ack(2) is True
    assert record.acked_interrupt_generation == 2
    assert w1.is_set()
    assert w2.is_set()
    assert record._interrupt_ack_waiters == {}


@pytest.mark.unit
@pytest.mark.asyncio
async def test_drain_tts_responses_resolves_ack_during_concurrent_double_interrupt(monkeypatch):
    """Concurrent double interrupt must never swallow an enqueued interrupt ack.

    This test directly exercises the race where a second interrupt drains
    ``response_queue`` while the first interrupt's ``_let_tts_interrupt_land``
    is awaiting its ack. Without calling ``runtime.resolve_interrupt_ack``
    inside ``_drain_tts_responses``, the ack is discarded and the first
    interrupt degrades to the full fallback timeout.
    """
    monkeypatch.setattr(tts_runtime_module, "TTS_INTERRUPT_ACK_TIMEOUT_SECONDS", 0.5)
    mgr = _FullCoreHarness()
    mgr.tts_thread = _AliveThread()
    runtime = mgr._snapshot_tts_runtime()
    assert runtime is not None

    first_interrupt = mgr._interrupt_tts_now()
    assert mgr.tts_request_queue.get_nowait() == ("__interrupt__", 1)

    first_land = asyncio.create_task(mgr._let_tts_interrupt_land(first_interrupt))
    await asyncio.sleep(0)
    assert not first_land.done()
    assert 1 in runtime._interrupt_ack_waiters

    # Worker puts stale audio followed by the interrupt ack on response_queue
    # before the response handler consumes them.
    mgr.tts_response_queue.put(("__audio__", "stale-sid", b"stale-pcm"))
    mgr.tts_response_queue.put(("__interrupt_ack__", 1))

    # A second concurrent interrupt drains response_queue immediately.
    second_interrupt = mgr._interrupt_tts_now()
    assert mgr.tts_request_queue.get_nowait() == ("__interrupt__", 2)

    # Stale audio was dropped AND the ack resolved gen 1 instead of being swallowed.
    assert mgr.tts_response_queue.empty()
    assert runtime.acked_interrupt_generation == 1
    await asyncio.wait_for(first_land, timeout=0.02)

    # Now worker acks gen 2; draining during land resolves gen 2 immediately too.
    mgr.tts_response_queue.put(("__interrupt_ack__", 2))
    mgr._drain_tts_responses(mgr.tts_response_queue, runtime=runtime)
    assert runtime.acked_interrupt_generation == 2
    await asyncio.wait_for(mgr._let_tts_interrupt_land(second_interrupt), timeout=0.02)


@pytest.mark.unit
def test_drain_tts_responses_without_runtime_preserves_ack_and_handler_exit():
    q = Queue()
    q.put(("__audio__", "sid-1", b"drop-me"))
    q.put(("__handler_exit__", None))
    q.put(("__interrupt_ack__", 3))
    q.put(b"raw-drop-me")

    TtsRuntimeMixin._drain_tts_responses(q)

    remaining = []
    while not q.empty():
        remaining.append(q.get_nowait())
    assert remaining == [("__handler_exit__", None), ("__interrupt_ack__", 3)]


@pytest.mark.unit
def test_resolve_interrupt_ack_rejects_bool_and_invalid_values():
    record = TtsRuntimeRecord(_AliveThread(), Queue(), Queue())
    gen = record.next_interrupt_generation()
    waiter = record.register_interrupt_ack_waiter(gen)

    for bad in (True, False, None, 0, -1, "1"):
        assert record.resolve_interrupt_ack(bad) is False
    assert record.acked_interrupt_generation == 0
    assert not waiter.is_set()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_legacy_worker_without_ack_falls_back_and_cleans_waiters():
    mgr = _FullCoreHarness()
    mgr.tts_thread = _AliveThread()
    runtime = mgr._snapshot_tts_runtime()
    assert runtime is not None

    # Timeout fallback path leaves zero residual waiters.
    interrupt = mgr._interrupt_tts_now()
    await mgr._let_tts_interrupt_land(interrupt)
    assert runtime.acked_interrupt_generation == 0
    assert runtime._interrupt_ack_waiters == {}

    # Cancellation during wait also cleans up waiter entries.
    interrupt2 = mgr._interrupt_tts_now()
    task = asyncio.create_task(mgr._let_tts_interrupt_land(interrupt2))
    await asyncio.sleep(0)
    assert 2 in runtime._interrupt_ack_waiters
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert runtime._interrupt_ack_waiters == {}


@pytest.mark.unit
@pytest.mark.asyncio
async def test_retire_tts_runtime_wakes_interrupt_waiter_without_faking_ack(monkeypatch):
    monkeypatch.setattr(tts_runtime_module, "TTS_INTERRUPT_ACK_TIMEOUT_SECONDS", 0.5)
    mgr = _FullCoreHarness()
    mgr.tts_thread = _AliveThread()
    runtime = mgr._snapshot_tts_runtime()
    assert runtime is not None

    interrupt = mgr._interrupt_tts_now()
    land_task = asyncio.create_task(mgr._let_tts_interrupt_land(interrupt))
    await asyncio.sleep(0)
    assert not land_task.done()

    mgr._retire_tts_runtime(runtime)
    await asyncio.wait_for(land_task, timeout=0.2)
    assert runtime.acked_interrupt_generation == 0
    assert runtime._interrupt_ack_waiters == {}
    if runtime.cleanup_task is not None:
        runtime.cleanup_task.cancel()
        await asyncio.gather(runtime.cleanup_task, return_exceptions=True)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_tts_response_handler_dispatches_interrupt_ack_without_forwarding(monkeypatch):
    """tts_response_handler itself must consume ("__interrupt_ack__", gen) without forwarding."""
    mgr = _FullCoreHarness()
    mgr.tts_thread = _AliveThread()
    runtime = mgr._snapshot_tts_runtime()
    assert runtime is not None

    dispatched_gens: list[int] = []
    ack_dispatched = asyncio.Event()
    real_resolve = runtime.resolve_interrupt_ack

    def spy_resolve(ack_gen):
        dispatched_gens.append(ack_gen)
        changed = real_resolve(ack_gen)
        ack_dispatched.set()
        return changed

    monkeypatch.setattr(runtime, "resolve_interrupt_ack", spy_resolve)
    handler_task = mgr._start_tts_response_handler()
    try:
        gen = runtime.next_interrupt_generation()
        assert gen == 1
        # Deliver directly to the handler queue without calling _let_tts_interrupt_land
        # so tts_response_handler is the sole consumer proving ACK dispatch.
        mgr.tts_response_queue.put(("__interrupt_ack__", gen))
        await asyncio.wait_for(ack_dispatched.wait(), timeout=0.5)

        assert dispatched_gens == [gen]
        assert runtime.acked_interrupt_generation == gen
        mgr.send_speech.assert_not_awaited()
        mgr.send_status.assert_not_awaited()
    finally:
        handler_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await handler_task


# ── 2. _LoopSafeLatch & _GenerationSignal invariants & cross-loop safety ────


@pytest.mark.unit
@pytest.mark.asyncio
async def test_start_settled_event_initial_set_and_generation_signal_no_lost_wakeup():
    sm = SessionStateMachine(lanlan_name="Lan")
    # Cold start invariant: count == 0 means start_settled_event MUST start set.
    assert sm.lifecycle.starting_session_count == 0
    assert sm.lifecycle.start_settled_event.is_set() is True
    await asyncio.wait_for(sm.lifecycle.start_settled_event.wait(), timeout=0.05)

    # _GenerationSignal lost-wakeup immunity: notify before wait_change returns immediately.
    sig = sm.lifecycle.lifecycle_changed
    seen = sig.generation
    next_gen = sig.notify()
    assert next_gen == seen + 1
    observed = await asyncio.wait_for(sig.wait_change(seen), timeout=0.05)
    assert observed == next_gen


@pytest.mark.unit
def test_loop_safe_primitives_survive_closed_and_recreated_event_loops():
    latch = _LoopSafeLatch(initial_set=False)
    signal = _GenerationSignal()

    async def run_cycle():
        wait_latch = asyncio.create_task(latch.wait())
        gen = signal.generation
        wait_sig = asyncio.create_task(signal.wait_change(gen))
        await asyncio.sleep(0)
        latch.set()
        signal.notify()
        await asyncio.wait_for(wait_latch, timeout=0.2)
        await asyncio.wait_for(wait_sig, timeout=0.2)
        latch.clear()

    for _ in range(3):
        loop = asyncio.new_event_loop()
        try:
            loop.run_until_complete(run_cycle())
        finally:
            loop.close()
        gc.collect()


# ── 3. Event-driven startup collision waits (lifecycle.py) ──────────────────


@pytest.mark.unit
@pytest.mark.asyncio
async def test_cross_mode_start_wakes_immediately_on_start_settled_event():
    mgr = _FullCoreHarness()
    mgr.session = object()
    mgr.is_active = True
    mgr._starting_session_count = 1
    mgr._starting_input_mode = "text"
    restart_mock = AsyncMock()
    mgr.start_session = restart_mock

    ws = mgr.websocket
    deadline = asyncio.get_running_loop().time() + 15.0
    task = asyncio.create_task(
        LifecycleMixin._start_session_handle_inflight(
            mgr,
            ws,
            False,
            "audio",
            user_initiated=True,
            _allow_cross_mode_restart=True,
            request_id="req-1",
            handshake_override=None,
            resource_optimization_override=None,
            provider_preference_override=None,
            deadline=deadline,
        )
    )
    await asyncio.sleep(0)
    assert not task.done()

    started = asyncio.get_running_loop().time()
    end_manager_session_start(mgr, reset_count=True)
    handled = await asyncio.wait_for(task, timeout=0.1)
    elapsed = asyncio.get_running_loop().time() - started

    assert handled is True
    assert elapsed < 0.04
    restart_mock.assert_awaited_once()
    assert restart_mock.await_args.kwargs["_allow_cross_mode_restart"] is False


@pytest.mark.unit
@pytest.mark.asyncio
async def test_same_mode_dedup_wakes_immediately_on_operation_invalidation():
    mgr = _FullCoreHarness()
    mgr.session = SimpleNamespace(close=AsyncMock())
    mgr.is_active = True
    deadline = asyncio.get_running_loop().time() + 10.0
    operation, token = mgr._claim_start_operation(
        mgr.websocket, "in-flight", "audio", deadline
    )
    try:
        dedup_task = asyncio.create_task(
            LifecycleMixin._start_session_handle_inflight(
                mgr,
                mgr.websocket,
                False,
                "audio",
                user_initiated=True,
                _allow_cross_mode_restart=True,
                request_id="dedup-req",
                handshake_override=None,
                resource_optimization_override=None,
                provider_preference_override=None,
                deadline=deadline,
            )
        )
        await asyncio.sleep(0)
        assert not dedup_task.done()

        started = asyncio.get_running_loop().time()
        end_task = mgr.request_end_session(by_server=False)
        handled = await asyncio.wait_for(dedup_task, timeout=0.2)
        elapsed = asyncio.get_running_loop().time() - started
        await asyncio.wait_for(end_task, timeout=1.0)

        assert handled is True
        assert operation.valid is False
        assert elapsed < 0.05
        mgr.send_session_failed.assert_awaited_once_with(
            "audio", request_id="dedup-req", also_notify=mgr.websocket
        )
        mgr.send_session_started.assert_not_awaited()
    finally:
        mgr._finish_start_operation(operation, token)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_same_mode_dedup_wakes_immediately_on_server_end_before_close_finishes():
    """Server-side end_session invalidates operation.valid without bumping abandon_epoch.

    Even when retirement cannot yet acquire ``self.lock`` to detach the session
    or reset ``_starting_session_count``, the dedup waiter must wake immediately
    when ``request_end_session`` marks ``operation.valid = False``.
    """
    mgr = _FullCoreHarness()
    mgr.session = SimpleNamespace(close=AsyncMock())
    mgr.is_active = False  # set_manager_session_active(False) is a no-op
    deadline = asyncio.get_running_loop().time() + 10.0
    operation, token = mgr._claim_start_operation(
        mgr.websocket, "in-flight", "audio", deadline
    )
    # Clear previous_session so by_server=True revokes the operation.
    operation.previous_session = None
    try:
        dedup_task = asyncio.create_task(
            LifecycleMixin._start_session_handle_inflight(
                mgr,
                mgr.websocket,
                False,
                "audio",
                user_initiated=True,
                _allow_cross_mode_restart=True,
                request_id="dedup-srv",
                handshake_override=None,
                resource_optimization_override=None,
                provider_preference_override=None,
                deadline=deadline,
            )
        )
        await asyncio.sleep(0)
        assert not dedup_task.done()

        # Hold self.lock so background retirement cannot yet reach state detach;
        # only request_end_session's synchronous notify after operation.valid = False
        # can wake dedup_task immediately.
        await mgr.lock.acquire()
        try:
            started = asyncio.get_running_loop().time()
            end_task = mgr.request_end_session(by_server=True)
            handled = await asyncio.wait_for(dedup_task, timeout=0.15)
            elapsed = asyncio.get_running_loop().time() - started
        finally:
            mgr.lock.release()

        assert handled is True
        assert operation.valid is False
        assert elapsed < 0.08
        mgr.send_session_failed.assert_awaited_once_with(
            "audio", request_id="dedup-srv", also_notify=mgr.websocket
        )
        await asyncio.wait_for(end_task, timeout=1.0)
    finally:
        mgr._finish_start_operation(operation, token)


# ── 4. Event-driven TTS ready & capacity waits ──────────────────────────────


@pytest.mark.unit
@pytest.mark.asyncio
async def test_tts_ready_wait_wakes_immediately_on_ready_and_retire():
    mgr = _FullCoreHarness()
    mgr.use_tts = True
    mgr.tts_thread = _AliveThread()
    mgr._tts_runtime_key = ("provider", "voice")
    mgr._build_tts_runtime_key = lambda: ("provider", "voice")
    mgr.ensure_tts_pipeline_alive = AsyncMock()
    runtime = mgr._snapshot_tts_runtime()
    assert runtime is not None

    handler = mgr._start_tts_response_handler()
    try:
        wait_task = asyncio.create_task(mgr._start_session_start_tts_if_needed())
        await asyncio.sleep(0)
        assert not wait_task.done()

        started = asyncio.get_running_loop().time()
        mgr.tts_response_queue.put(("__ready__", True))
        assert await asyncio.wait_for(wait_task, timeout=0.5) is True
        assert asyncio.get_running_loop().time() - started < 0.2
    finally:
        handler.cancel()
        with pytest.raises(asyncio.CancelledError):
            await handler

    # Now verify retirement wakes the wait immediately with RuntimeError.
    mgr.tts_ready = False
    wait_task2 = asyncio.create_task(mgr._start_session_start_tts_if_needed())
    await asyncio.sleep(0)
    assert not wait_task2.done()
    mgr._retire_tts_runtime(runtime)
    with pytest.raises(RuntimeError, match="retired during startup"):
        await asyncio.wait_for(wait_task2, timeout=0.1)
    if runtime.cleanup_task is not None:
        runtime.cleanup_task.cancel()
        await asyncio.gather(runtime.cleanup_task, return_exceptions=True)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_connect_owned_session_wakes_immediately_on_connection_close():
    mgr = _FullCoreHarness()
    close_gate = asyncio.Event()

    class _FakeClient:
        def __init__(self, name: str) -> None:
            self.name = name
            self.connected = False

        async def connect(self, *_args, **_kwargs) -> None:
            self.connected = True

        async def close(self) -> None:
            await close_gate.wait()

    existing = [_FakeClient(f"c{i}") for i in range(MAX_LIVE_LLM_CONNECTIONS)]
    records = [mgr._register_connection(client) for client in existing]
    candidate = _FakeClient("candidate")
    mgr._current_start_deadline = lambda: asyncio.get_running_loop().time() + 5.0

    connect_task = asyncio.create_task(mgr._connect_owned_session(candidate))
    await asyncio.sleep(0)
    assert not connect_task.done()

    close_task = mgr._close_connection_record(records[0])
    started = asyncio.get_running_loop().time()
    close_gate.set()
    await asyncio.wait_for(connect_task, timeout=0.2)
    elapsed = asyncio.get_running_loop().time() - started
    await asyncio.wait_for(close_task, timeout=0.2)

    assert candidate.connected is True
    assert elapsed < 0.05


@pytest.mark.unit
@pytest.mark.asyncio
async def test_wait_tts_capacity_and_worker_thread_retire_wake_immediately():
    mgr = _FullCoreHarness()
    releases = [ThreadEvent() for _ in range(MAX_LIVE_TTS_RUNTIMES)]
    runtimes = []
    for release in releases:
        thread = Thread(target=release.wait, daemon=True)
        thread.start()
        mgr.tts_thread = thread
        mgr.tts_request_queue = Queue()
        mgr.tts_response_queue = Queue()
        mgr._tts_runtime = None
        runtimes.append(mgr._snapshot_tts_runtime())

    # Retire one from a worker thread to verify thread-safe signal notification.
    await asyncio.to_thread(mgr._retire_tts_runtime, runtimes[0])
    for rt in runtimes[1:]:
        mgr._retire_tts_runtime(rt)

    try:
        wait_task = asyncio.create_task(
            mgr._wait_tts_capacity(asyncio.get_running_loop().time() + 5.0)
        )
        await asyncio.sleep(0)
        assert not wait_task.done()

        releases[0].set()
        await asyncio.wait_for(wait_task, timeout=1.0)
        assert mgr._live_tts_runtime_count() == MAX_LIVE_TTS_RUNTIMES - 1
    finally:
        for release in releases:
            release.set()
        await asyncio.gather(
            *(rt.cleanup_task for rt in runtimes if rt.cleanup_task is not None),
            return_exceptions=True,
        )


# ── 5. Event-driven renew_session_now & _follow_tts_switch ──────────────────


@pytest.mark.unit
@pytest.mark.asyncio
async def test_renew_session_now_wakes_immediately_on_stage2_signals():
    mgr = _FullCoreHarness()
    old_session = object()
    mgr.session = old_session
    set_manager_session_active(mgr, True)
    busy = True

    mgr._can_release_proactive = lambda: not busy
    mgr._cleanup_pending_session_resources = AsyncMock()
    mgr._reset_preparation_state = AsyncMock()
    mgr._wait_queued_memory_writes = AsyncMock(return_value=True)

    warm_gate = asyncio.Event()

    async def prepare():
        mgr.pending_session_warmed_up_event = asyncio.Event()

        async def _bg():
            await warm_gate.wait()
            mgr.pending_session_warmed_up_event.set()

        mgr.background_preparation_task = asyncio.create_task(_bg())

    async def do_swap():
        mgr.session = object()
        mgr.is_hot_swap_imminent = False

    mgr._trigger_immediate_preparation_for_extra = prepare
    mgr._perform_final_swap_sequence = do_swap

    started = asyncio.get_running_loop().time()
    renew_task = asyncio.create_task(mgr.renew_session_now(wait_seconds=5.0))
    await asyncio.sleep(0)
    assert not renew_task.done()

    # Release the in-progress turn via Stage 2 turn_idle signal.
    busy = False
    mgr._notify_turn_idle()
    # Wait briefly until preparation starts, then signal warmed.
    for _ in range(20):
        if mgr.background_preparation_task is not None:
            break
        await asyncio.sleep(0.005)
    assert mgr.background_preparation_task is not None
    warm_gate.set()

    result = await asyncio.wait_for(renew_task, timeout=0.5)
    elapsed = asyncio.get_running_loop().time() - started

    assert result is True
    assert mgr.session is not old_session
    # Previously required at least 0.2s + 0.2s + 0.5s = 0.9s of blind sleeps.
    assert elapsed < 0.25


@pytest.mark.unit
@pytest.mark.asyncio
async def test_renew_session_now_wakes_immediately_when_session_ends_mid_prep():
    mgr = _FullCoreHarness()
    mgr.session = object()
    set_manager_session_active(mgr, True)
    mgr._can_release_proactive = lambda: True
    mgr._cleanup_pending_session_resources = AsyncMock()
    mgr._reset_preparation_state = AsyncMock()
    mgr._wait_queued_memory_writes = AsyncMock(return_value=True)

    prep_started = asyncio.Event()

    async def prepare():
        mgr.pending_session_warmed_up_event = asyncio.Event()

        async def _hang():
            prep_started.set()
            await asyncio.Event().wait()

        mgr.background_preparation_task = asyncio.create_task(_hang())

    mgr._trigger_immediate_preparation_for_extra = prepare

    renew_task = asyncio.create_task(mgr.renew_session_now(wait_seconds=5.0))
    await asyncio.wait_for(prep_started.wait(), timeout=0.5)

    started = asyncio.get_running_loop().time()
    set_manager_session_active(mgr, False)
    mgr.session = None
    result = await asyncio.wait_for(renew_task, timeout=0.2)
    elapsed = asyncio.get_running_loop().time() - started

    assert result is False
    assert elapsed < 0.08
    if mgr.background_preparation_task is not None and not mgr.background_preparation_task.done():
        mgr.background_preparation_task.cancel()
        await asyncio.gather(mgr.background_preparation_task, return_exceptions=True)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_follow_tts_switch_wakes_immediately_on_turn_idle_signal():
    mgr = _FullCoreHarness()
    mgr.session = object()
    set_manager_session_active(mgr, True)
    mgr.use_tts = True
    mgr.tts_thread = _AliveThread()
    mgr._tts_runtime_key = ("provider", "voice")
    mgr._config_manager = SimpleNamespace(
        get_core_config=lambda *, strict=False: {"DISABLE_TTS": True}
    )
    busy = True
    mgr._can_release_proactive = lambda: not busy
    rebuilt_calls = []

    async def fake_ensure_alive(**_kwargs):
        rebuilt_calls.append(True)
        mgr.tts_thread = _AliveThread()
        mgr.tts_request_queue = Queue()
        mgr.tts_response_queue = Queue()
        mgr._tts_runtime = None
        mgr._tts_runtime_key = ("disabled",)

    mgr.ensure_tts_pipeline_alive = fake_ensure_alive
    task = mgr.schedule_tts_switch_follow(cooldown=0.0, settle=0.02, poll=0.5)
    try:
        await asyncio.sleep(0.02)
        assert rebuilt_calls == []

        started = asyncio.get_running_loop().time()
        busy = False
        mgr._notify_turn_idle()
        await asyncio.wait_for(task, timeout=0.25)
        elapsed = asyncio.get_running_loop().time() - started

        assert rebuilt_calls == [True]
        # Woke via turn_idle + settle (0.02s), far faster than the 0.5s poll interval.
        assert elapsed < 0.2
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        for rt in list(mgr._tts_runtimes):
            if rt.cleanup_task is not None and not rt.cleanup_task.done():
                rt.cleanup_task.cancel()
                await asyncio.gather(rt.cleanup_task, return_exceptions=True)


# ── 6. Event-driven preload_game_speech_audio ───────────────────────────────


@pytest.mark.unit
@pytest.mark.asyncio
async def test_preload_game_speech_audio_wakes_immediately_on_worker_exit_and_cancel():
    GAME_SPEECH_AUDIO_CACHE.clear()
    mgr = _FullCoreHarness()
    mgr.game_speech_audio_cache_identity = lambda text, **_kwargs: (
        f"event-preload:{text}",
        "event-preload-sig",
    )
    mgr.current_game_speech_audio_runtime_signature = lambda: "event-preload-sig"

    def crashing_worker(_req_q, _resp_q, _api_key, _voice_id):
        return  # Exits immediately without emitting __ready__

    mgr._resolve_tts_worker_spec = lambda: (
        crashing_worker, "", "voice", None, False, {}
    )
    try:
        started = asyncio.get_running_loop().time()
        res = await asyncio.wait_for(
            mgr.preload_game_speech_audio(["crash-test"]), timeout=1.0
        )
        elapsed = asyncio.get_running_loop().time() - started
        assert res["ok"] is False
        assert res["reason"] == "tts_unavailable"
        assert elapsed < 0.3

        # Blocking worker wakes immediately on cancel_game_speech_preloads().
        worker_ready = ThreadEvent()

        def blocking_worker(req_q, resp_q, _api_key, _voice_id):
            resp_q.put(("__ready__", True))
            worker_ready.set()
            while True:
                sid, _text = req_q.get()
                if sid == "__shutdown__":
                    return

        mgr._resolve_tts_worker_spec = lambda: (
            blocking_worker, "", "voice", None, False, {}
        )
        preload_task = asyncio.create_task(mgr.preload_game_speech_audio(["cancel-fast"]))
        await asyncio.to_thread(worker_ready.wait, 2.0)
        await asyncio.sleep(0.01)

        cancel_started = asyncio.get_running_loop().time()
        mgr.cancel_game_speech_preloads()
        cancel_res = await asyncio.wait_for(preload_task, timeout=1.0)
        cancel_elapsed = asyncio.get_running_loop().time() - cancel_started

        assert cancel_res == {"ok": False, "reason": "cancelled", "results": []}
        assert cancel_elapsed < 0.3
        assert mgr._game_speech_preload_active_workers == {}
    finally:
        GAME_SPEECH_AUDIO_CACHE.clear()


# ── 7. Adversarial review regression guards (#542 & #544) ───────────────────


@pytest.mark.unit
@pytest.mark.asyncio
async def test_threadsafe_signal_and_retire_never_call_event_set_off_loop(monkeypatch):
    """Worker-thread notifications must never invoke asyncio.Event.set() off-loop.

    Verified with ``loop.set_debug(True)`` (matching ``NEKO_DEBUG_ASYNC=1``) and
    by recording the thread ID of every ``asyncio.Event.set`` invocation across:
    1) ``notify_generation_signal_threadsafe`` when ``_waiters`` is empty vs live;
    2) ``_retire_tts_runtime`` racing with ``register_interrupt_ack_waiter``.
    """
    loop = asyncio.get_running_loop()
    prev_debug = loop.get_debug()
    loop.set_debug(True)
    main_tid = threading.get_ident()
    off_loop_set_tids: list[int] = []
    real_event_set = asyncio.Event.set

    def tracked_event_set(ev_self):
        tid = threading.get_ident()
        if tid != main_tid:
            off_loop_set_tids.append(tid)
        return real_event_set(ev_self)

    monkeypatch.setattr(asyncio.Event, "set", tracked_event_set)
    try:
        # Case A: signal notified from worker thread with empty _waiters, then with live waiter.
        sig = _GenerationSignal()
        register_signal_loop(sig, loop)
        gen0 = sig.generation
        await asyncio.to_thread(notify_generation_signal_threadsafe, sig)
        assert sig.generation == gen0 + 1
        assert await asyncio.wait_for(sig.wait_change(gen0), timeout=0.1) == gen0 + 1

        gen1 = sig.generation
        wait_task = asyncio.create_task(sig.wait_change(gen1))
        await asyncio.sleep(0)
        assert not wait_task.done()
        await asyncio.to_thread(notify_generation_signal_threadsafe, sig)
        assert await asyncio.wait_for(wait_task, timeout=0.2) == gen1 + 1

        # Case B: _retire_tts_runtime from worker thread wakes live interrupt waiter
        # on the main loop and closes the retire-vs-register TOCTOU window.
        mgr = _FullCoreHarness()
        mgr.tts_thread = _AliveThread()
        runtime = mgr._snapshot_tts_runtime()
        assert runtime is not None

        interrupt = mgr._interrupt_tts_now()
        land_task = asyncio.create_task(mgr._let_tts_interrupt_land(interrupt))
        await asyncio.sleep(0)
        assert not land_task.done()

        await asyncio.to_thread(mgr._retire_tts_runtime, runtime)
        await asyncio.wait_for(land_task, timeout=0.2)
        assert runtime.acked_interrupt_generation == 0

        # A registration arriving after retirement must immediately receive a set latch.
        post_retire_waiter = runtime.register_interrupt_ack_waiter(99)
        assert post_retire_waiter.is_set() is True
        await asyncio.wait_for(post_retire_waiter.wait(), timeout=0.05)

        assert off_loop_set_tids == []
    finally:
        loop.set_debug(prev_debug)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_tts_ready_wait_wakes_immediately_on_mgr_signal_and_operation_invalidation():
    """Owned fallback waiting on an old runtime must still wake on manager-level signals."""
    mgr = _FullCoreHarness()
    mgr.use_tts = True
    mgr.tts_thread = _AliveThread()
    mgr._tts_runtime_key = ("provider", "voice")
    mgr._build_tts_runtime_key = lambda: ("provider", "voice")
    mgr.ensure_tts_pipeline_alive = AsyncMock()

    runtime1 = mgr._snapshot_tts_runtime()
    assert runtime1 is not None
    fallback_gate = asyncio.Event()
    fallback_task = asyncio.create_task(fallback_gate.wait())
    runtime1.retired = True
    runtime1.fallback_task = fallback_task
    mgr.tts_handler_task = fallback_task

    try:
        # Install a different _tts_runtime reference so _notify_tts_state_changed()
        # notifies mgr_signal and runtime2, NOT runtime1.state_signal.
        runtime2 = TtsRuntimeRecord(_AliveThread(), Queue(), Queue())
        mgr._tts_runtime = runtime2
        mgr._snapshot_tts_runtime = lambda: runtime1

        wait_task = asyncio.create_task(mgr._start_session_start_tts_if_needed())
        await asyncio.sleep(0)
        assert not wait_task.done()

        started = asyncio.get_running_loop().time()
        mgr._tts_capacity_exhausted = True
        mgr._notify_tts_state_changed()
        with pytest.raises(RuntimeError, match="capacity exhausted"):
            await asyncio.wait_for(wait_task, timeout=0.2)
        assert asyncio.get_running_loop().time() - started < 0.1
    finally:
        fallback_gate.set()
        await asyncio.gather(fallback_task, return_exceptions=True)

    # Also verify operation.valid = False wakes _start_session_start_tts_if_needed immediately.
    mgr2 = _FullCoreHarness()
    mgr2.use_tts = True
    mgr2.tts_thread = _AliveThread()
    mgr2._tts_runtime_key = ("provider", "voice")
    mgr2._build_tts_runtime_key = lambda: ("provider", "voice")
    mgr2.ensure_tts_pipeline_alive = AsyncMock()
    deadline = asyncio.get_running_loop().time() + 10.0
    operation, token = mgr2._claim_start_operation(
        mgr2.websocket, "tts-start", "audio", deadline
    )
    try:
        wait_task2 = asyncio.create_task(mgr2._start_session_start_tts_if_needed())
        await asyncio.sleep(0)
        assert not wait_task2.done()

        started2 = asyncio.get_running_loop().time()
        end_task = mgr2.request_end_session(by_server=False)
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(wait_task2, timeout=0.2)
        assert asyncio.get_running_loop().time() - started2 < 0.1
        await asyncio.wait_for(end_task, timeout=1.0)
    finally:
        mgr2._finish_start_operation(operation, token)
        for rt in list(mgr2._tts_runtimes):
            if rt.cleanup_task is not None and not rt.cleanup_task.done():
                rt.cleanup_task.cancel()
                await asyncio.gather(rt.cleanup_task, return_exceptions=True)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_wait_tts_capacity_wakes_immediately_on_operation_invalidation():
    """Revoking operation.valid = False must immediately wake _wait_tts_capacity."""
    mgr = _FullCoreHarness()
    releases = [ThreadEvent() for _ in range(MAX_LIVE_TTS_RUNTIMES)]
    runtimes = []
    for release in releases:
        thread = Thread(target=release.wait, daemon=True)
        thread.start()
        mgr.tts_thread = thread
        mgr.tts_request_queue = Queue()
        mgr.tts_response_queue = Queue()
        mgr._tts_runtime = None
        runtimes.append(mgr._snapshot_tts_runtime())

    # All live runtimes are retired (has_unretired_live == False -> pure event wait).
    for rt in runtimes:
        mgr._retire_tts_runtime(rt)

    deadline = asyncio.get_running_loop().time() + 15.0
    operation, token = mgr._claim_start_operation(
        mgr.websocket, "cap-start", "audio", deadline
    )
    try:
        cap_task = asyncio.create_task(mgr._wait_tts_capacity(deadline=deadline))
        await asyncio.sleep(0)
        assert not cap_task.done()

        # Hold self.lock so background retirement cannot finish; revocation must
        # wake _wait_tts_capacity immediately via request_end_session's signals.
        await mgr.lock.acquire()
        try:
            started = asyncio.get_running_loop().time()
            end_task = mgr.request_end_session(by_server=False)
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(cap_task, timeout=0.2)
            assert asyncio.get_running_loop().time() - started < 0.1
            assert operation.valid is False
        finally:
            mgr.lock.release()
        for release in releases:
            release.set()
        mgr._finish_start_operation(operation, token)
        await asyncio.wait_for(end_task, timeout=2.0)
    finally:
        if not operation.finished.is_set():
            mgr._finish_start_operation(operation, token)
        for release in releases:
            release.set()
        await asyncio.gather(
            *(rt.cleanup_task for rt in runtimes if rt.cleanup_task is not None),
            return_exceptions=True,
        )


@pytest.mark.unit
@pytest.mark.asyncio
async def test_cross_mode_desynced_stub_and_non_future_extra_tasks_are_safe(monkeypatch):
    """Verify P2 defensive guards: desynced start_settled_event and non-Future stubs."""
    # P2-1: A test stub whose _starting_session_count > 0 while start_settled_event
    # is still set must enter the cross-mode wait branch, yield via bounded sleep,
    # and exit at deadline, never 0-yield spinning.
    mgr = _FullCoreHarness()
    mgr.session = object()
    mgr.is_active = True
    mgr.state.lifecycle.starting_input_mode = "text"
    mgr.state.lifecycle.starting_session_count = 1  # bypasses setter; latch remains set
    assert mgr.state.lifecycle.start_settled_event.is_set() is True

    real_sleep = asyncio.sleep
    recorded_sleep_delays: list[float] = []

    async def tracked_sleep(delay):
        recorded_sleep_delays.append(delay)
        await real_sleep(delay)

    loop = asyncio.get_running_loop()
    deadline = loop.time() + 0.12
    with monkeypatch.context() as mp:
        mp.setattr(lifecycle_module.asyncio, "sleep", tracked_sleep)
        handled = await asyncio.wait_for(
            LifecycleMixin._start_session_handle_inflight(
                mgr,
                mgr.websocket,
                False,
                "audio",
                user_initiated=True,
                _allow_cross_mode_restart=True,
                request_id="desync-req",
                handshake_override=None,
                resource_optimization_override=None,
                provider_preference_override=None,
                deadline=deadline,
            ),
            timeout=1.0,
        )
    assert handled is True
    assert len(recorded_sleep_delays) >= 1
    assert all(d == 0.05 for d in recorded_sleep_delays)

    # P2-2: Non-Future duck-typed task placeholders must not raise TypeError in asyncio.wait.
    duck_task = SimpleNamespace(done=lambda: False)
    await asyncio.wait_for(
        LifecycleMixin._wait_renewal_signals(
            loop.time() + 0.03,
            lifecycle=None,
            turn_gen=None,
            life_gen=None,
            fallback_seconds=0.03,
            extra_tasks=(duck_task,),
        ),
        timeout=0.3,
    )


@pytest.mark.unit
@pytest.mark.asyncio
async def test_preload_game_speech_audio_cleans_up_when_thread_start_fails(monkeypatch):
    """Failed thread.start() must clean up registered response queue, worker, and batch count."""
    GAME_SPEECH_AUDIO_CACHE.clear()
    mgr = _FullCoreHarness()
    mgr.game_speech_audio_cache_identity = lambda text, **_kwargs: (
        f"fail-start:{text}",
        "fail-start-sig",
    )
    mgr.current_game_speech_audio_runtime_signature = lambda: "fail-start-sig"

    def ok_worker(req_q, resp_q, _api_key, _voice_id):
        resp_q.put(("__ready__", True))
        while True:
            sid, _text = req_q.get()
            if sid == "__shutdown__":
                return
            if sid is not None:
                resp_q.put(("__audio__", sid, b"\x01\x02"))
                resp_q.put(("__audio_done__", sid))

    mgr._resolve_tts_worker_spec = lambda: (ok_worker, "", "voice", None, False, {})
    join_called = False

    class _FailingThread:
        def __init__(self, target=None, daemon=None):
            self._target = target
            self.daemon = daemon

        def start(self):
            raise RuntimeError("cannot start thread")

        def is_alive(self):
            return False

        def join(self, timeout=None):
            nonlocal join_called
            join_called = True
            raise AssertionError("must not join unstarted thread")

    try:
        with monkeypatch.context() as mp:
            mp.setattr(tts_runtime_module, "Thread", _FailingThread)
            with pytest.raises(RuntimeError, match="cannot start thread"):
                await mgr.preload_game_speech_audio(["line-a"])

        assert join_called is False
        assert mgr._game_speech_preload_response_queues == set()
        assert mgr._game_speech_preload_active_workers == {}
        assert mgr._game_speech_preload_pending_batches == 0

        # Subsequent preload after a failed thread start must succeed cleanly.
        res = await asyncio.wait_for(
            mgr.preload_game_speech_audio(["line-a"]), timeout=2.0
        )
        assert res["ok"] is True
        assert res["loaded"] == 1
        assert mgr._game_speech_preload_response_queues == set()
        assert mgr._game_speech_preload_active_workers == {}
    finally:
        GAME_SPEECH_AUDIO_CACHE.clear()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_wait_tts_capacity_rechecks_retired_threads_if_cleanup_orphaned():
    """Bounded 0.25s recheck rescues capacity wait if retired cleanup never notifies."""
    mgr = _FullCoreHarness()
    threads = [_AliveThread() for _ in range(MAX_LIVE_TTS_RUNTIMES)]
    for t in threads:
        rt = TtsRuntimeRecord(t, Queue(), Queue())
        rt.retired = True
        # Pre-populate cleanup_task as an already-orphaned non-None sentinel so
        # _schedule_tts_cleanup reuses it and never emits _notify_tts_capacity_changed.
        rt.cleanup_task = object()
        mgr._tts_runtimes.append(rt)

    loop = asyncio.get_running_loop()
    deadline = loop.time() + 10.0

    async def stop_one_thread_without_signal():
        await asyncio.sleep(0.03)
        threads[0]._alive = False

    stopper = asyncio.create_task(stop_one_thread_without_signal())
    started = loop.time()
    try:
        await asyncio.wait_for(mgr._wait_tts_capacity(deadline=deadline), timeout=1.0)
    finally:
        await stopper
    elapsed = loop.time() - started
    assert elapsed < 0.8


@pytest.mark.unit
@pytest.mark.asyncio
async def test_wait_tts_capacity_rechecks_physical_slot_at_final_deadline():
    """If a thread exits silently during the final wait window, admission must still succeed."""
    mgr = _FullCoreHarness()
    threads = [_AliveThread() for _ in range(MAX_LIVE_TTS_RUNTIMES)]
    for t in threads:
        rt = TtsRuntimeRecord(t, Queue(), Queue())
        rt.retired = True
        rt.cleanup_task = object()  # suppresses _finish_retired_tts_runtime signal
        mgr._tts_runtimes.append(rt)

    loop = asyncio.get_running_loop()
    deadline = loop.time() + 0.08

    async def silent_exit_before_deadline():
        await asyncio.sleep(0.03)
        threads[0]._alive = False

    stopper = asyncio.create_task(silent_exit_before_deadline())
    try:
        # Must admit instead of raising TtsCapacityError at the 80ms deadline.
        await asyncio.wait_for(mgr._wait_tts_capacity(deadline=deadline), timeout=0.5)
    finally:
        await stopper


@pytest.mark.unit
@pytest.mark.asyncio
async def test_renew_session_now_waits_for_uncommitted_swap_before_reporting_success():
    """renew_session_now must not return True while final_swap_task is still pending."""

    def _make_renew_harness(old_session, swap_coro_factory):
        h = _FullCoreHarness()
        h.session = old_session
        set_manager_session_active(h, True)
        h.pending_session_warmed_up_event = asyncio.Event()
        h.pending_session_warmed_up_event.set()
        h.background_preparation_task = None
        h.final_swap_task = None
        h.is_hot_swap_imminent = False
        h._wait_queued_memory_writes = AsyncMock(return_value=True)
        h._trigger_immediate_preparation_for_extra = AsyncMock()
        h._cleanup_pending_session_resources = AsyncMock()
        h._reset_preparation_state = AsyncMock()
        h._can_release_proactive = lambda: True
        h._perform_final_swap_sequence = swap_coro_factory
        return h

    # Case 1: Candidate installed into self.session, then media barrier rejects and clears it.
    candidate_session = object()
    barrier = asyncio.Event()

    async def failing_swap():
        mgr.session = candidate_session
        await barrier.wait()
        mgr.session = None
        set_manager_session_active(mgr, False)
        mgr._notify_lifecycle_changed()

    mgr = _make_renew_harness(object(), failing_swap)
    renew_task = asyncio.create_task(mgr.renew_session_now(wait_seconds=2.0))
    # Let the 200ms fallback fire at least once while candidate is provisionally installed.
    await asyncio.sleep(0.28)
    assert mgr.session is candidate_session
    assert not renew_task.done(), "renew_session_now reported True before swap committed"

    barrier.set()
    assert await asyncio.wait_for(renew_task, timeout=0.5) is False

    # Case 2: Candidate installed and swap commits -> wakes immediately with True.
    cand2 = object()
    commit_gate = asyncio.Event()

    async def committing_swap():
        mgr2.session = cand2
        await commit_gate.wait()
        mgr2._notify_lifecycle_changed()

    mgr2 = _make_renew_harness(object(), committing_swap)
    renew_task2 = asyncio.create_task(mgr2.renew_session_now(wait_seconds=2.0))
    await asyncio.sleep(0.05)
    assert mgr2.session is cand2
    assert not renew_task2.done()

    started = asyncio.get_running_loop().time()
    commit_gate.set()
    assert await asyncio.wait_for(renew_task2, timeout=0.5) is True
    assert asyncio.get_running_loop().time() - started < 0.15

    # Case 3: Deadline expires while swap still pending -> returns False without cancelling swap.
    cand3 = object()
    slow_gate = asyncio.Event()

    async def slow_swap():
        mgr3.session = cand3
        await slow_gate.wait()

    mgr3 = _make_renew_harness(object(), slow_swap)
    try:
        res3 = await asyncio.wait_for(mgr3.renew_session_now(wait_seconds=0.08), timeout=0.5)
        assert res3 is False
        assert mgr3.final_swap_task is not None
        assert not mgr3.final_swap_task.cancelled()
        assert not mgr3.final_swap_task.done()
    finally:
        slow_gate.set()
        if mgr3.final_swap_task is not None:
            await asyncio.gather(mgr3.final_swap_task, return_exceptions=True)

