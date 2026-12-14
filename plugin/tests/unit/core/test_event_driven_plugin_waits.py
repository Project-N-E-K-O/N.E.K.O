"""Tests for event-driven plugin status consumption and downlink readiness.

Each test spies on ``asyncio.sleep`` / ``asyncio.wait_for`` so a regression to a timer
shows up as a recorded poll, and also verifies real wake signals and safety fallbacks.
"""
from __future__ import annotations

import asyncio
import gc
import threading
import time
from types import SimpleNamespace

import pytest

from plugin.core._async_bridge import AsyncBridgeEvent
from plugin.core.communication import PluginCommunicationResourceManager
from plugin.core.context import _wait_for_downlink_ready
from plugin.core.status import (
    _ACTIVE_STATUS_MANAGERS,
    _ACTIVE_STATUS_MANAGERS_LOCK,
    PluginStatusManager,
    _register_active_status_manager,
    _unregister_active_status_manager,
    notify_plugin_status_available,
)
from plugin.core.zmq_transport import CH_STS
from plugin.settings import STATUS_CONSUMER_SLEEP_INTERVAL, STATUS_MESSAGE_DEFAULT_MAX_COUNT

pytestmark = pytest.mark.asyncio

# Captured before any spy is installed, so the tests themselves can still wait.
REAL_SLEEP = asyncio.sleep


@pytest.fixture
def waits(monkeypatch):
    """Record every ``asyncio.sleep`` delay and every ``wait_for`` / ``wait`` timeout."""
    record = SimpleNamespace(sleeps=[], timeouts=[])
    real_wait_for = asyncio.wait_for
    real_wait = asyncio.wait

    async def sleep_spy(delay, *args, **kwargs):
        record.sleeps.append(delay)
        return await REAL_SLEEP(delay, *args, **kwargs)

    async def wait_for_spy(awaitable, timeout=None, **kwargs):
        record.timeouts.append(timeout)
        return await real_wait_for(awaitable, timeout, **kwargs)

    async def wait_spy(fs, **kwargs):
        record.timeouts.append(kwargs.get("timeout"))
        return await real_wait(fs, **kwargs)

    monkeypatch.setattr(asyncio, "sleep", sleep_spy)
    monkeypatch.setattr(asyncio, "wait_for", wait_for_spy)
    monkeypatch.setattr(asyncio, "wait", wait_spy)
    return record


async def until(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, "condition not reached in time"
        await REAL_SLEEP(0.005)


async def stop(task):
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


class Logger:
    def info(self, *args, **kwargs):
        return None

    debug = exception = warning = error = info


# ── status consumer ─────────────────────────────────────────────────────────────


class FakeComm:
    """A status source that announces new frames, like the real communication manager."""

    _notifies_status_manager = True

    def __init__(self):
        self.queue = []

    def get_status_messages(self, max_count=None):
        taken = self.queue[:max_count]
        del self.queue[: len(taken)]
        return taken


def status_frame(plugin_id, value):
    return {"type": "STATUS_UPDATE", "plugin_id": plugin_id, "data": {"n": value}}


async def test_status_consumer_sleeps_until_a_frame_is_announced(waits):
    comm = FakeComm()
    manager = PluginStatusManager()
    await manager.start_status_consumer(lambda: {"p": SimpleNamespace(comm_manager=comm)})
    try:
        await REAL_SLEEP(0.4)
        polls = {STATUS_CONSUMER_SLEEP_INTERVAL, 1, 1.0, 5.0}
        assert not polls & set(waits.sleeps) and not polls & set(waits.timeouts)
        comm.queue.append(status_frame("p", 1))
        notify_plugin_status_available()
        await until(lambda: manager._plugin_status.get("p", {}).get("status") == {"n": 1})
    finally:
        await manager.shutdown_status_consumer(timeout=2)


async def test_status_consumer_wakes_when_the_first_host_is_registered():
    comm = FakeComm()
    hosts = {}
    manager = PluginStatusManager()
    await manager.start_status_consumer(lambda: hosts)
    try:
        await REAL_SLEEP(0.2)
        # The frame was buffered before the host was registered; registering announces it.
        comm.queue.append(status_frame("late", 7))
        hosts["late"] = SimpleNamespace(comm_manager=comm)
        notify_plugin_status_available()
        await until(lambda: manager._plugin_status.get("late", {}).get("status") == {"n": 7})
    finally:
        await manager.shutdown_status_consumer(timeout=2)


async def test_empty_custom_hosts_getter_recovers_within_one_second_without_notification(waits):
    """A custom getter starting empty must still pick up later hosts within the 1s fallback."""
    comm = FakeComm()
    hosts: dict[str, SimpleNamespace] = {}
    manager = PluginStatusManager()
    await manager.start_status_consumer(lambda: hosts)
    try:
        await REAL_SLEEP(0.15)
        # Populate the custom getter WITHOUT calling notify_plugin_status_available().
        comm.queue.append(status_frame("custom_late", 42))
        hosts["custom_late"] = SimpleNamespace(comm_manager=comm)
        await until(
            lambda: manager._plugin_status.get("custom_late", {}).get("status") == {"n": 42},
            timeout=2.5,
        )
        # Once a push-capable host is present, steady-state idle uses zero polling.
        waits.sleeps.clear()
        waits.timeouts.clear()
        await REAL_SLEEP(0.35)
        polls = {STATUS_CONSUMER_SLEEP_INTERVAL, 1, 1.0}
        assert not polls & set(waits.sleeps) and not polls & set(waits.timeouts)
    finally:
        await manager.shutdown_status_consumer(timeout=2)


async def test_active_status_managers_concurrent_register_and_notify_is_thread_safe():
    """Concurrent registration, unregistration, GC, and notification must never raise."""
    errors: list[BaseException] = []
    stop_flag = threading.Event()

    def mutator():
        try:
            while not stop_flag.is_set():
                mgr = PluginStatusManager()
                _register_active_status_manager(mgr)
                _unregister_active_status_manager(mgr)
                # Leave a short-lived manager registered to exercise dead-ref pruning.
                ephemeral = PluginStatusManager()
                _register_active_status_manager(ephemeral)
                del ephemeral
        except BaseException as exc:
            errors.append(exc)

    def notifier():
        try:
            while not stop_flag.is_set():
                notify_plugin_status_available()
        except BaseException as exc:
            errors.append(exc)

    threads = [
        threading.Thread(target=mutator),
        threading.Thread(target=mutator),
        threading.Thread(target=notifier),
        threading.Thread(target=notifier),
    ]
    for t in threads:
        t.start()
    try:
        await REAL_SLEEP(0.45)
        gc.collect()
        await REAL_SLEEP(0.1)
    finally:
        stop_flag.set()
        for t in threads:
            t.join(timeout=5.0)

    assert not errors, f"Concurrent status manager registry raised: {errors!r}"
    gc.collect()
    notify_plugin_status_available()
    with _ACTIVE_STATUS_MANAGERS_LOCK:
        dead_remaining = [ref for ref in _ACTIVE_STATUS_MANAGERS.values() if ref() is None]
    assert not dead_remaining


async def test_status_consumer_drains_a_backlog_larger_than_one_batch():
    comm = FakeComm()
    total = STATUS_MESSAGE_DEFAULT_MAX_COUNT * 3 + 1
    comm.queue.extend(status_frame("p", n) for n in range(total))
    manager = PluginStatusManager()
    await manager.start_status_consumer(lambda: {"p": SimpleNamespace(comm_manager=comm)})
    try:
        notify_plugin_status_available()
        # One announcement, several batches: it must keep going without another one.
        await until(lambda: manager._plugin_status.get("p", {}).get("status") == {"n": total - 1})
    finally:
        await manager.shutdown_status_consumer(timeout=2)


async def test_status_consumer_shuts_down_at_once_while_idle():
    manager = PluginStatusManager()
    await manager.start_status_consumer(lambda: {"p": SimpleNamespace(comm_manager=FakeComm())})
    await REAL_SLEEP(0.1)
    started = time.monotonic()
    await manager.shutdown_status_consumer(timeout=5)
    assert time.monotonic() - started < 0.5


async def test_status_consumer_keeps_a_timed_look_for_hosts_that_cannot_announce(waits):
    comm = FakeComm()
    comm._notifies_status_manager = False
    manager = PluginStatusManager()
    await manager.start_status_consumer(lambda: {"p": SimpleNamespace(comm_manager=comm)})
    try:
        await REAL_SLEEP(0.1)
        comm.queue.append(status_frame("p", 3))  # no announcement
        await until(lambda: manager._plugin_status.get("p", {}).get("status") == {"n": 3}, 2.0)
        assert STATUS_CONSUMER_SLEEP_INTERVAL in waits.timeouts
    finally:
        await manager.shutdown_status_consumer(timeout=2)


class QueueTransport:
    def __init__(self):
        self.control = asyncio.Queue()
        self.messages = asyncio.Queue()

    async def recv(self, timeout_ms=None):
        try:
            return await asyncio.wait_for(self.control.get(), timeout=(timeout_ms or 1000) / 1000)
        except asyncio.TimeoutError:
            return None

    async def recv_message(self, timeout_ms=None):
        try:
            return await asyncio.wait_for(self.messages.get(), timeout=(timeout_ms or 1000) / 1000)
        except asyncio.TimeoutError:
            return None

    async def send_command(self, msg):
        return None


async def test_a_real_status_frame_reaches_the_status_manager_without_polling():
    transport = QueueTransport()
    comm = PluginCommunicationResourceManager(plugin_id="demo", transport=transport, logger=Logger())
    manager = PluginStatusManager()
    await manager.start_status_consumer(lambda: {"demo": SimpleNamespace(comm_manager=comm)})
    await comm.start()
    try:
        await REAL_SLEEP(0.2)
        started = time.monotonic()
        await transport.control.put((CH_STS, status_frame("demo", 5)))
        await until(lambda: manager._plugin_status.get("demo", {}).get("status") == {"n": 5}, 2.0)
        assert time.monotonic() - started < 0.5
    finally:
        await comm.shutdown(timeout=0.2)
        await manager.shutdown_status_consumer(timeout=2)


async def test_restarting_running_status_consumer_preserves_events_and_wakes_on_new_getter():
    first_comm = FakeComm()
    second_comm = FakeComm()
    manager = PluginStatusManager()
    await manager.start_status_consumer(lambda: {"first": SimpleNamespace(comm_manager=first_comm)})
    try:
        await REAL_SLEEP(0.1)
        original_task = manager._status_consumer_task
        original_event = manager._status_event
        second_comm.queue.append(status_frame("second", 9))

        await manager.start_status_consumer(
            lambda: {"second": SimpleNamespace(comm_manager=second_comm)}
        )
        assert manager._status_consumer_task is original_task
        assert manager._status_event is original_event
        await until(lambda: manager._plugin_status.get("second", {}).get("status") == {"n": 9}, 2.0)

        # Further frames and shutdown must still wake the original running task promptly.
        second_comm.queue.append(status_frame("second", 10))
        notify_plugin_status_available()
        await until(lambda: manager._plugin_status.get("second", {}).get("status") == {"n": 10}, 2.0)
        started = time.monotonic()
        await manager.shutdown_status_consumer(timeout=5)
        assert time.monotonic() - started < 0.5
    finally:
        await manager.shutdown_status_consumer(timeout=2)


# ── downlink gate ───────────────────────────────────────────────────────────────


async def test_downlink_gate_set_by_a_thread_releases_the_waiter_without_polling(waits):
    gate = AsyncBridgeEvent()
    loop = asyncio.get_running_loop()
    threading.Timer(0.15, gate.set).start()
    started = time.monotonic()
    await _wait_for_downlink_ready(
        gate, deadline=loop.time() + 5, timeout_message="late", now_fn=loop.time,
    )
    assert 0.1 < time.monotonic() - started < 1.0
    assert 0.02 not in waits.sleeps


async def test_downlink_gate_times_out_with_the_given_message():
    gate = AsyncBridgeEvent()
    loop = asyncio.get_running_loop()
    with pytest.raises(TimeoutError, match="gate stayed closed"):
        await _wait_for_downlink_ready(
            gate, deadline=loop.time() + 0.1, timeout_message="gate stayed closed", now_fn=loop.time,
        )


async def test_a_gate_pulsed_open_and_shut_still_releases_its_waiter():
    gate = AsyncBridgeEvent()
    waiter = asyncio.create_task(gate.wait_async(5))
    try:
        await REAL_SLEEP(0.05)
        gate.set()
        gate.clear()  # closed again before the waiter ran
        assert await asyncio.wait_for(waiter, 2) is True
    finally:
        await stop(waiter)


async def test_a_plain_threading_event_keeps_the_timed_fallback(waits):
    gate = threading.Event()
    loop = asyncio.get_running_loop()
    threading.Timer(0.1, gate.set).start()
    await _wait_for_downlink_ready(
        gate, deadline=loop.time() + 5, timeout_message="late", now_fn=loop.time,
    )
    assert 0.02 in waits.sleeps
