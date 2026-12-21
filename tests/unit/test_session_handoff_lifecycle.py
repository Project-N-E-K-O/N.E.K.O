"""Behavior regressions for retiring one session without touching its successor.

Real manager end/cleanup logic, locks and queues run against event-controlled
external clients. No sleep duration is used to select the interleaving.
"""

import asyncio
from queue import Queue
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from main_logic.core import LLMSessionManager
from tests.unit.test_session_start_guard import _make_active_manager


class ControlledClient:
    def __init__(self):
        self.close_entered = asyncio.Event()
        self.allow_close = asyncio.Event()
        self.closed = asyncio.Event()
        self.close_count = 0

    async def close(self):
        self.close_count += 1
        self.close_entered.set()
        await self.allow_close.wait()
        self.closed.set()


def make_manager():
    manager = _make_active_manager()
    # Restore the real teardown; only the remote provider is controlled here.
    del manager._teardown_tts_runtime
    manager.tts_cache_lock = asyncio.Lock()
    manager.tts_ready = False
    manager.tts_pending_chunks = []
    manager.sync_message_queue = Queue()
    manager.lanlan_name = "handoff-test"
    manager.websocket = object()
    manager.send_status = AsyncMock()
    manager.session = ControlledClient()
    manager._activity_tracker = SimpleNamespace(on_voice_mode=lambda _enabled: None)
    manager._master_emotion = SimpleNamespace(reset=lambda: None)
    manager._focus_scorer = SimpleNamespace(reset=lambda: None)
    return manager


async def finish_end(task, client):
    client.allow_close.set()
    try:
        await asyncio.wait_for(asyncio.shield(task), 2.0)
    except asyncio.CancelledError:
        pass


@pytest.mark.unit
@pytest.mark.asyncio
async def test_retired_connection_leaves_current_slot_before_slow_close():
    manager = make_manager()
    old = manager.session
    ending = asyncio.create_task(manager.end_session(by_server=True))
    try:
        await asyncio.wait_for(old.close_entered.wait(), 2.0)
        assert manager.session is not old, "a closing client must not win the next install CAS"
    finally:
        await finish_end(ending, old)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_end_target_is_captured_before_waiting_for_manager_lock():
    manager = make_manager()
    old = manager.session
    successor = ControlledClient()
    successor.allow_close.set()
    await manager.lock.acquire()
    ending = asyncio.create_task(manager.end_session(by_server=True))
    # Queue end_session on the held lock before installing the successor.
    await asyncio.sleep(0)
    manager.session = successor
    manager.is_active = True
    manager.lock.release()
    old.allow_close.set()
    await asyncio.wait_for(ending, 2.0)
    assert manager.session is successor
    assert successor.close_count == 0
    assert manager.is_active is True


@pytest.mark.unit
@pytest.mark.asyncio
async def test_cancelling_end_caller_does_not_abandon_owned_connection_close():
    manager = make_manager()
    old = manager.session
    ending = asyncio.create_task(manager.end_session(by_server=True))
    await asyncio.wait_for(old.close_entered.wait(), 2.0)
    ending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await ending
    old.allow_close.set()
    await asyncio.wait_for(old.closed.wait(), 2.0)
    assert old.close_count == 1


@pytest.mark.unit
@pytest.mark.asyncio
async def test_close_error_finishes_retirement_bookkeeping():
    manager = make_manager()
    old = manager.session

    async def failing_close():
        old.close_count += 1
        raise RuntimeError("provider close failed")

    old.close = failing_close
    ending = manager.request_end_session(by_server=True)
    retirement = manager._session_retirements[-1]

    await manager._wait_session_end(ending)
    # The logical handoff succeeds, while the resource owner retains the
    # physical failure for logging and later capacity admission retries.
    with pytest.raises(RuntimeError, match="provider close failed"):
        ending.result()

    assert retirement.handoff_safe.is_set()
    assert retirement.cleanup_complete.is_set()
    # A failed provider close leaves physical ownership uncertain. The
    # retirement bookkeeping can finish, but its connection record must keep
    # occupying capacity until a later close attempt succeeds.
    assert len(manager._connection_records) == 1
    assert not manager._connection_records[0].closed

    # A later successful retirement can still prune the completed retirement;
    # the unresolved connection record remains independently fail-closed.
    successor = ControlledClient()
    successor.allow_close.set()
    manager.session = successor
    manager.is_active = True
    await manager.end_session(by_server=True)
    assert retirement not in manager._session_retirements


@pytest.mark.unit
@pytest.mark.asyncio
async def test_repeated_end_reuses_retirement_and_preserves_single_memory_boundary():
    manager = make_manager()
    old = manager.session
    first = asyncio.create_task(manager.end_session(by_server=True))
    await asyncio.wait_for(old.close_entered.wait(), 2.0)
    second = asyncio.create_task(manager.end_session(by_server=True))
    try:
        old.allow_close.set()
        await asyncio.wait_for(asyncio.gather(first, second), 2.0)
        assert old.close_count == 1
        boundaries = list(manager.sync_message_queue.queue)
        # One boundary; a session end also carries the user turn serial.
        assert [(b.get("type"), b.get("data")) for b in boundaries] == [("system", "session end")]
    finally:
        await finish_end(first, old)
        await finish_end(second, old)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_explicit_stale_provider_end_preserves_live_connection_and_input():
    manager = make_manager()
    live = manager.session
    pending = list(manager.pending_input_data)
    await manager.end_session(by_server=True, expected_session=ControlledClient())
    assert manager.session is live
    assert manager.pending_input_data == pending
    assert live.close_count == 0
    assert manager.sync_message_queue.empty()


# ---------------------------------------------------------------------------
# Merged from test_session_handoff_failure_terminal.py
# ---------------------------------------------------------------------------

import asyncio
from unittest.mock import AsyncMock
import pytest
from tests.unit.test_session_handoff_lifecycle import make_manager
from main_logic.core import LLMSessionManager


@pytest.mark.unit
@pytest.mark.asyncio
async def test_unsafe_retirement_reports_failure_to_all_waiters(monkeypatch):
    manager = make_manager()
    manager._init_session_lifecycle_state()
    client = manager.session
    client.allow_close.set()
    attempts = 0
    async def fail_once(**kwargs):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError('controlled isolation failure')
    monkeypatch.setattr(manager, '_close_independent_asr', fail_once)
    ending = manager.request_end_session(by_server=True)
    record = manager._session_retirements[-1]
    with pytest.raises(RuntimeError, match='handoff failed'):
        await asyncio.wait_for(asyncio.shield(ending), 2)
    assert record.handoff_finished.is_set()
    assert record.handoff_safe.is_set()
    assert isinstance(record.handoff_error, RuntimeError)
    with pytest.raises(RuntimeError, match='handoff failed'):
        await manager._wait_session_end(ending)
    manager.send_session_failed = AsyncMock()
    manager._session_start_circuit_open = True
    await LLMSessionManager.start_session(manager, manager.websocket, request_id='failed-start')
    manager.send_session_failed.assert_not_awaited()
    successor = manager.request_end_session(by_server=True)
    assert successor is not ending
    await asyncio.wait_for(asyncio.shield(successor), 2)
    assert record not in manager._session_retirements


# ---------------------------------------------------------------------------
# Merged from test_session_retirement_dedup.py
# ---------------------------------------------------------------------------

# Repeated end requests share the retirement accepted for their target.

import asyncio

import pytest

from main_logic import cross_server
from tests.unit.test_session_handoff_lifecycle import make_manager


@pytest.mark.unit
@pytest.mark.asyncio
async def test_duplicate_memory_end_during_input_lock_wait_runs_callback_once():
    manager = make_manager()
    client = manager.session
    client.allow_close.set()
    calls = []

    async def callback():
        calls.append("settled")

    await manager.input_cache_lock.acquire()
    first = manager.request_end_session(by_server=True, after_memory_settlement=callback)
    tasks = [first]
    consumer = None

    async def consume():
        while True:
            message = await asyncio.to_thread(manager.sync_message_queue.get)
            if message is None:
                return
            if "_memory_settlement_done" in message:
                await cross_server._complete_session_end_memory_barrier(message, manager.lanlan_name)

    try:
        await asyncio.wait_for(client.close_entered.wait(), 1)
        assert manager.session is None
        assert manager._session_retirements[0].memory_completion is None
        second = manager.request_end_session(by_server=True, after_memory_settlement=callback)
        tasks.append(second)
        manager.input_cache_lock.release()
        consumer = asyncio.create_task(consume())
        await asyncio.wait_for(asyncio.gather(*tasks), 2)
        assert calls == ["settled"]
        assert second is first
    finally:
        if manager.input_cache_lock.locked():
            manager.input_cache_lock.release()
        if consumer is None:
            consumer = asyncio.create_task(consume())
        await asyncio.gather(*tasks, return_exceptions=True)
        manager.sync_message_queue.put(None)
        await consumer


# ---------------------------------------------------------------------------
# Merged from test_session_end_dedup_intent.py
# ---------------------------------------------------------------------------

# Duplicate cleanup must still accept a user's cancellation of a waiting start.

import asyncio
from types import SimpleNamespace

import pytest

from tests.unit.session_handoff_harness import drain_manager, make_full_manager


@pytest.mark.asyncio
async def test_user_end_during_server_cleanup_abandons_waiting_start(monkeypatch):
    manager, created, clients = await make_full_manager(monkeypatch)
    starting = asyncio.create_task(manager.start_session(manager.websocket, request_id="old"))
    entered, release = asyncio.Event(), asyncio.Event()
    ending = waiting = None

    async def close_asr():
        entered.set()
        await release.wait()

    try:
        client = await asyncio.wait_for(created.get(), 1)
        client.allow_connect.set()
        await starting
        manager._asr_runtime._asr_session = SimpleNamespace(close=close_asr)
        manager._asr_runtime._asr_provider = "dummy"
        manager._asr_runtime._asr_runtime_close_task = None
        ending = manager.request_end_session(by_server=True)
        await asyncio.wait_for(entered.wait(), 1)
        waiting = asyncio.create_task(manager.start_session(manager.websocket, request_id="abandoned"))
        await asyncio.sleep(0)
        assert not waiting.done()
        assert created.empty()
        # Resource teardown stays idempotent, but the user's end is accepted.
        assert manager.request_end_session(by_server=False) is ending
        release.set()
        await asyncio.wait_for(asyncio.shield(ending), 1)
        done, _ = await asyncio.wait({waiting}, timeout=0.3)
        assert waiting in done, "user end was swallowed and the queued start connected"
        await waiting
        assert created.empty()
        assert not any(m.get("request_id") == "abandoned" and m.get("type") == "session_started"
                       for m in manager.websocket.messages)
    finally:
        release.set()
        await drain_manager(manager, clients, starting, *(t for t in (ending, waiting) if t))
