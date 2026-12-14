"""Idle waits that used to poll on a timer now sleep until something happens.

Each test spies on ``asyncio.sleep`` / ``asyncio.wait_for`` so a regression to a
timer-driven loop shows up as recorded polls, and also checks that the real wake
signal (data, connect, close, thread exit, deadline) still ends the wait promptly.
"""
from __future__ import annotations

import asyncio
import json
import queue
import threading
import time
from types import SimpleNamespace

import pytest

from main_logic.omni_offline_client import OmniOfflineClient
from main_logic.tts_client import TTS_SHUTDOWN_SENTINEL
from main_logic.tts_client import _infra as tts_infra
from main_logic.tts_client._infra import TTS_AUDIO_DONE_SENTINEL, _AudioQueueProxy
from main_logic.voice_identity_service import process_startup
from main_logic.voice_identity_service.activation_runtime import VoiceSessionActivationRuntime
from main_logic.voice_identity_service.activation_scoring import (
    ActivationScoreResult,
    ActivationScoreStatus,
)
from main_logic.voice_identity_service.tse import worker as tse_worker
from main_logic.voice_input.activation import (
    ActivationGeneration,
    ActivationState,
    AudioFrame,
    OutputCommit,
    VoiceActivationController,
)
from utils.connection.qq.open_platform import QQOpenPlatformConnection

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]

# Captured before any spy is installed, so the tests themselves can still wait.
REAL_SLEEP = asyncio.sleep


@pytest.fixture
def waits(monkeypatch):
    """Record every ``asyncio.sleep`` delay and every ``asyncio.wait_for`` timeout."""
    record = SimpleNamespace(sleeps=[], timeouts=[])
    real_wait_for = asyncio.wait_for

    async def sleep_spy(delay, *args, **kwargs):
        record.sleeps.append(delay)
        return await REAL_SLEEP(delay, *args, **kwargs)

    async def wait_for_spy(awaitable, timeout=None, **kwargs):
        record.timeouts.append(timeout)
        return await real_wait_for(awaitable, timeout, **kwargs)

    monkeypatch.setattr(asyncio, "sleep", sleep_spy)
    monkeypatch.setattr(asyncio, "wait_for", wait_for_spy)
    return record


async def until(predicate, timeout=2.0):
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, "condition not reached in time"
        await REAL_SLEEP(0.005)


async def stop(task):
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


async def finish_tts(task, request_queue):
    """Shut the TTS loop down, or cancel it if it does not exit, so a failure leaks nothing."""
    if not task.done():
        request_queue.put((TTS_SHUTDOWN_SENTINEL, None))
        try:
            await asyncio.wait_for(asyncio.shield(task), 2)
        except (asyncio.TimeoutError, Exception):
            # Cleanup only: a loop that fails or hangs is cancelled just below.
            pass
    if not task.done():
        await stop(task)


# ── parallel sentence TTS: drain loop and 2 second drain ceiling ────────────────

class StuckSlotQueue(queue.Queue):
    """Kills the drain loop right before it frees a sentence slot."""

    def put(self, item, *args, **kwargs):
        if isinstance(item, tuple) and item and item[0] == "__tts_sentence_done__":
            raise RuntimeError("sentence boundary put exploded")
        return super().put(item, *args, **kwargs)


def start_tts(real_queue, gate=None):
    proxy = _AudioQueueProxy(real_queue)

    async def synthesize(text, _speech_id):
        if gate is not None:
            await gate.wait()
        proxy.put(b"audio-" + text.encode())

    request_queue = queue.Queue()
    _REQUEST_QUEUES.append(request_queue)
    task = asyncio.create_task(
        tts_infra._non_bistream_tts_main_loop(request_queue, proxy, synthesize, label="Test")
    )
    return request_queue, task


_REQUEST_QUEUES: list[queue.Queue] = []


@pytest.fixture(autouse=True)
def release_tts_request_threads():
    """A failed assertion must not leave the TTS loop's executor thread blocked on its queue."""
    yield
    while _REQUEST_QUEUES:
        _REQUEST_QUEUES.pop().put((TTS_SHUTDOWN_SENTINEL, None))


def drain(q):
    items = []
    while True:
        try:
            items.append(q.get_nowait())
        except queue.Empty:
            return items


async def test_tts_drain_waits_for_data_without_polling(waits):
    real_queue = queue.Queue()
    gate = asyncio.Event()
    request_queue, task = start_tts(real_queue, gate)
    try:
        request_queue.put(("speech-1", "First.Second."))
        request_queue.put((None, None))
        # Synthesis is stalled: the drain loop and the turn-end drain must simply wait.
        await REAL_SLEEP(0.3)
        assert 0.01 not in waits.sleeps
        assert 0.1 not in waits.timeouts
        gate.set()
        request_queue.put((TTS_SHUTDOWN_SENTINEL, None))
        await asyncio.wait_for(task, 5)
    finally:
        gate.set()
        await finish_tts(task, request_queue)
    assert drain(real_queue) == [
        b"audio-First.",
        ("__tts_sentence_done__", "speech-1", "First."),
        b"audio-Second.",
        ("__tts_sentence_done__", "speech-1", "Second."),
        (TTS_AUDIO_DONE_SENTINEL, "speech-1"),
    ]
    assert 0.01 not in waits.sleeps


async def test_tts_idle_drain_loop_does_not_wake_between_sentences(waits):
    real_queue = queue.Queue()
    request_queue, task = start_tts(real_queue)
    try:
        request_queue.put(("speech-1", "One."))
        await until(lambda: b"audio-One." in list(real_queue.queue))
        # The first sentence is done; the next slot does not exist yet, so the loop parks.
        await REAL_SLEEP(0.3)
        assert 0.01 not in waits.sleeps
        request_queue.put(("speech-1", "Two."))
        request_queue.put((None, None))
        request_queue.put((TTS_SHUTDOWN_SENTINEL, None))
        await asyncio.wait_for(task, 5)
    finally:
        await finish_tts(task, request_queue)
    items = drain(real_queue)
    assert items.index(b"audio-One.") < items.index(b"audio-Two.")
    assert items[-1] == (TTS_AUDIO_DONE_SENTINEL, "speech-1")


async def test_tts_stuck_slot_gives_up_at_once_and_stays_silent():
    real_queue = StuckSlotQueue()
    request_queue, task = start_tts(real_queue)
    try:
        request_queue.put(("speech-1", "Stuck."))
        request_queue.put((None, None))
        request_queue.put((TTS_SHUTDOWN_SENTINEL, None))
        started = time.monotonic()
        await asyncio.wait_for(task, 10)
        elapsed = time.monotonic() - started
    finally:
        await finish_tts(task, request_queue)
    items = drain(real_queue)
    assert b"audio-Stuck." in items
    assert not [i for i in items if isinstance(i, tuple) and i[0] == TTS_AUDIO_DONE_SENTINEL]
    # The drain died, so the turn end must not sit out its whole 2 second ceiling.
    assert elapsed < 1.5


# ── text-mode client keeps its receiver task alive without waking ───────────────

async def test_offline_handle_messages_parks_until_cancelled(waits):
    task = asyncio.create_task(OmniOfflineClient.handle_messages(object()))
    try:
        await REAL_SLEEP(0.2)
        assert not task.done()
        assert 1 not in waits.sleeps
        task.cancel()
        await asyncio.wait_for(task, 1)  # the cancellation is absorbed, as before
    finally:
        await stop(task)


# ── QQ connection: waits for a connection or a shutdown instead of ticking ──────

def bare_qq_connection():
    """Built without ``__init__``: the loops must not need attributes it would create."""
    conn = QQOpenPlatformConnection.__new__(QQOpenPlatformConnection)
    conn._closing = False
    conn._ws = None
    conn._last_seq = 0
    conn._heartbeat_interval = 30.0
    return conn


class AckSocket:
    """One heartbeat ACK, after which the connection is marked closing."""

    def __init__(self, conn):
        self.conn = conn
        self.sent = []

    async def recv(self):
        self.conn._closing = True
        return json.dumps({"op": 11})

    async def send(self, text):
        self.sent.append(text)


async def test_qq_receive_loop_sleeps_until_connected(waits):
    conn = bare_qq_connection()
    task = asyncio.create_task(conn._receive_loop())
    try:
        await REAL_SLEEP(0.2)
        assert not task.done()
        assert 1 not in waits.sleeps
        conn._ws = AckSocket(conn)
        conn._notify_connected()
        await asyncio.wait_for(task, 1)
    finally:
        conn._closing = True
        await stop(task)
    assert not conn._connect_listeners and not conn._close_listeners


async def test_qq_loops_stop_promptly_when_the_connection_closes():
    conn = bare_qq_connection()
    receive = asyncio.create_task(conn._receive_loop())
    heartbeat = asyncio.create_task(conn._heartbeat_loop())
    try:
        await REAL_SLEEP(0.1)
        conn._closing = True
        conn._notify_closing()
        await asyncio.wait_for(asyncio.gather(receive, heartbeat), 1)
    finally:
        conn._closing = True
        await asyncio.gather(stop(receive), stop(heartbeat))
    assert not conn._connect_listeners and not conn._close_listeners


async def test_qq_heartbeat_interval_ends_early_on_close(waits):
    conn = bare_qq_connection()
    conn._ws = AckSocket(conn)
    conn._ws.recv = None  # never read by the heartbeat loop
    task = asyncio.create_task(conn._heartbeat_loop())
    try:
        await REAL_SLEEP(0.1)
        assert not task.done()
        # A 30 second interval is waited out as one timed wait, not a stream of short sleeps.
        assert 30.0 in waits.timeouts and 1 not in waits.sleeps
        conn._closing = True
        conn._notify_closing()
        await asyncio.wait_for(task, 1)
    finally:
        conn._closing = True
        await stop(task)
    # Closing wakes the interval early; it must not be mistaken for a due heartbeat.
    assert not conn._ws.sent
    assert not conn._close_listeners


async def test_qq_heartbeat_still_sends_after_each_interval():
    conn = bare_qq_connection()
    conn._heartbeat_interval = 0.05
    conn._ws = AckSocket(conn)
    task = asyncio.create_task(conn._heartbeat_loop())
    try:
        await until(lambda: len(conn._ws.sent) >= 2)
    finally:
        conn._closing = True
        conn._notify_closing()
        await asyncio.wait_for(task, 1)
    assert json.loads(conn._ws.sent[0]) == {"op": 1, "d": 0}


# ── voice identity: retirement of a native process is awaited, not polled ───────

async def test_startup_retirement_waits_for_the_reaper_thread_without_polling(waits):
    release = threading.Event()
    stopped = threading.Event()

    def start():
        assert release.wait(5)
        return object(), SimpleNamespace(close=lambda: None)

    startup = process_startup.start_owned_process(start)
    owner = process_startup.PendingStartupRetirement(startup, lambda proc: stopped.set())
    try:
        await REAL_SLEEP(0.3)
        assert not owner.retirement_task.done()
        assert not any(delay in waits.sleeps for delay in (0.005, 0.01, 0.05))
        release.set()
        await asyncio.wait_for(owner.retirement_task, 2)
    finally:
        release.set()
        await stop(owner.retirement_task)
    assert owner.confirmed_stopped and stopped.is_set()


async def test_startup_retirement_waiter_still_cancels_while_blocked():
    release = threading.Event()
    startup = process_startup.start_owned_process(
        lambda: (release.wait(5), (object(), SimpleNamespace(close=lambda: None)))[1]
    )
    owner = process_startup.PendingStartupRetirement(startup, lambda proc: None)
    try:
        await REAL_SLEEP(0.05)
        owner.retirement_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await owner.retirement_task
    finally:
        release.set()
    await until(lambda: owner.confirmed_stopped)


async def test_encoder_retirement_waits_for_the_reaper_thread_without_polling(monkeypatch, waits):
    release = threading.Event()

    def blocked_stop(_process):
        assert release.wait(5)

    monkeypatch.setattr(tse_worker, "_stop_encoder_process", blocked_stop)
    closed = threading.Event()
    owner = tse_worker._EncoderRetirementOwner(object(), SimpleNamespace(close=closed.set))
    try:
        await REAL_SLEEP(0.3)
        assert not owner.retirement_task.done()
        assert not any(delay in waits.sleeps for delay in (0.005, 0.01, 0.05))
        release.set()
        await asyncio.wait_for(owner.retirement_task, 2)
    finally:
        release.set()
        await stop(owner.retirement_task)
    assert owner.confirmed_stopped and closed.is_set()


# ── activation idle timer: one sleep to the deadline, not one tick per second ───

GENERATION = ActivationGeneration("conversation", 1, 1, 1, 1, "core_chat")


class ReadyScorer:
    profile_generation = "profile"
    scorer_generation = 1

    async def prepare(self):
        return ActivationScoreStatus.READY

    async def score(self, identity, pcm, *, sample_rate_hz):
        return ActivationScoreResult(identity, ActivationScoreStatus.READY, 0.9)

    async def close(self):
        return None


def audio_frame(sequence):
    return AudioFrame(
        sequence, sequence * 1600, (sequence + 1) * 1600, sequence * 0.1, 16000,
        b"\0" * 3200, GENERATION,
    )


async def active_runtime():
    clock = [1.5]

    async def output(_frame):
        return OutputCommit.TRANSPORT_WRITTEN

    runtime = VoiceSessionActivationRuntime(
        GENERATION, ReadyScorer(), output,
        controller=VoiceActivationController(clock=lambda: clock[0]),
    )
    await runtime.prepare()
    for sequence in range(15):
        await runtime.feed(audio_frame(sequence), voice_activity=True)
    for _ in range(25):
        await REAL_SLEEP(0)
    assert runtime.state is ActivationState.ACTIVE
    return runtime, clock


async def test_idle_timer_sleeps_once_until_the_deadline(waits):
    runtime, _clock = await active_runtime()
    try:
        timer = runtime._idle_task
        await REAL_SLEEP(0.2)
        assert timer is runtime._idle_task and not timer.done()
        # one timed wait for the whole 30 second idle window, instead of a tick per second
        assert any(29.0 <= timeout <= 30.0 for timeout in waits.timeouts if timeout)
        assert 1.0 not in waits.sleeps
    finally:
        await runtime.close()
    assert timer.done()


async def test_idle_timer_expires_the_activation_once_the_deadline_passes():
    runtime, clock = await active_runtime()
    try:
        clock[0] = 31.5
        runtime._idle_wake.set()  # what a deadline wake-up looks like to the timer
        await until(lambda: runtime.state is ActivationState.WAITING)
        await until(lambda: runtime._idle_task is None)
    finally:
        await runtime.close()


async def test_idle_timer_stops_at_once_when_the_activation_leaves_active():
    runtime, _clock = await active_runtime()
    timer = runtime._idle_task
    try:
        decision = await runtime.tick(now=40.0)
        assert decision.state is ActivationState.WAITING
        await asyncio.wait_for(timer, 1)
        assert runtime._idle_task is None
    finally:
        await runtime.close()


async def test_closing_the_runtime_ends_the_idle_timer_without_waiting_for_it():
    runtime, _clock = await active_runtime()
    timer = runtime._idle_task
    started = time.monotonic()
    await runtime.close()
    assert timer.done()
    assert time.monotonic() - started < 1.0


async def test_extended_deadline_does_not_inherit_a_stale_capture_block_origin():
    runtime, clock = await active_runtime()
    pending = [None]
    runtime.set_capture_progress_provider(lambda: pending[0])
    try:
        first_deadline = runtime.idle_deadline
        # Capture lags: input older than the deadline is still unprocessed when it passes.
        pending[0] = first_deadline - 0.5
        clock[0] = first_deadline + 0.1
        runtime._idle_wake.set()
        await until(lambda: runtime._capture_blocked_since is not None)

        # The lagging input is then processed and extends the deadline. Output is paused so
        # the output drain (which also re-evaluates the block) cannot clear the origin; only
        # the idle timer is left to do it.
        assert await runtime.pause_output(
            object(), deadline=asyncio.get_running_loop().time() + 5.0
        )
        late = AudioFrame(
            15, 15 * 1600, 16 * 1600, first_deadline - 0.2, 16000, b"\0" * 3200, GENERATION,
        )
        await runtime.feed(late, voice_activity=True)
        second_deadline = runtime.idle_deadline
        assert second_deadline > clock[0]
        runtime._idle_wake.set()
        await until(lambda: runtime._capture_blocked_since is None)

        # New input waits at the new deadline; it must get its own full 5 seconds.
        pending[0] = second_deadline - 0.3
        clock[0] = second_deadline + 0.01
        runtime._idle_wake.set()
        await until(lambda: runtime._capture_blocked_since is not None)
        assert runtime.state is ActivationState.ACTIVE
    finally:
        await runtime.close()
