"""Tests for event-driven plugin status consumption and downlink readiness.

Each test spies on ``asyncio.sleep`` / ``asyncio.timeout`` / ``asyncio.wait_for`` so a
regression to a timer shows up as a recorded poll, and also verifies real wake signals,
same-tick cancellation propagation, thread-safe wake publication, lock ordering, and
safety fallbacks.
"""
from __future__ import annotations

import ast
import asyncio
import copy
import gc
from pathlib import Path
import threading
import time
from types import SimpleNamespace

import pytest

from plugin.core import registry as registry_module
from plugin.core import status as status_module
from plugin.core._async_bridge import AsyncBridgeEvent
from plugin.core.communication import PluginCommunicationResourceManager
from plugin.core.context import _wait_for_downlink_ready
from plugin.core.state import state as plugin_state
from plugin.core.status import (
    _ACTIVE_STATUS_MANAGERS,
    _ACTIVE_STATUS_MANAGERS_LOCK,
    PluginStatusManager,
    _register_active_status_manager,
    _unregister_active_status_manager,
    notify_plugin_status_available,
)
from plugin.core.zmq_transport import CH_STS
from plugin.server.application.plugins import lifecycle_service as lifecycle_service_module
from plugin.server.domain.errors import ServerDomainError
from plugin.server.messaging import lifecycle_events as lifecycle_events_module
from plugin.settings import STATUS_CONSUMER_SLEEP_INTERVAL, STATUS_MESSAGE_DEFAULT_MAX_COUNT

from tests.support.loop_waits import WaitBudget

pytestmark = pytest.mark.asyncio

# Captured before any spy is installed, so the tests themselves can still wait.
REAL_SLEEP = asyncio.sleep


@pytest.fixture
def waits(monkeypatch):
    """Record every ``asyncio.sleep`` delay and every ``timeout`` / ``wait_for`` / ``wait`` timeout."""
    record = SimpleNamespace(sleeps=[], timeouts=[])
    real_timeout = asyncio.timeout
    real_wait_for = asyncio.wait_for
    real_wait = asyncio.wait

    async def sleep_spy(delay, *args, **kwargs):
        record.sleeps.append(delay)
        return await REAL_SLEEP(delay, *args, **kwargs)

    def timeout_spy(delay):
        record.timeouts.append(delay)
        return real_timeout(delay)

    async def wait_for_spy(awaitable, timeout=None, **kwargs):
        record.timeouts.append(timeout)
        return await real_wait_for(awaitable, timeout, **kwargs)

    async def wait_spy(fs, **kwargs):
        record.timeouts.append(kwargs.get("timeout"))
        return await real_wait(fs, **kwargs)

    monkeypatch.setattr(asyncio, "sleep", sleep_spy)
    monkeypatch.setattr(asyncio, "timeout", timeout_spy)
    monkeypatch.setattr(asyncio, "wait_for", wait_for_spy)
    monkeypatch.setattr(asyncio, "wait", wait_spy)
    return record


async def until(predicate, timeout=5.0):
    budget = WaitBudget(timeout)
    while not predicate():
        assert not budget.spent(), "condition not reached in time"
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
    errors: list[Exception] = []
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
        except Exception as exc:
            errors.append(exc)

    def notifier():
        try:
            while not stop_flag.is_set():
                notify_plugin_status_available()
        except Exception as exc:
            errors.append(exc)

    threads = [
        threading.Thread(target=mutator, daemon=True),
        threading.Thread(target=mutator, daemon=True),
        threading.Thread(target=notifier, daemon=True),
        threading.Thread(target=notifier, daemon=True),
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
            await asyncio.to_thread(t.join, 5.0)

    assert all(not t.is_alive() for t in threads)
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
    assert asyncio.current_task().cancelling() == 0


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


# ── Python 3.11 same-tick cancellation regressions ───────────────────────────────


async def test_downlink_gate_bridge_event_same_tick_cancel_propagates():
    """Outer cancel racing with ``AsyncBridgeEvent.set()`` on the same tick must propagate."""
    gate = AsyncBridgeEvent()
    loop = asyncio.get_running_loop()
    waiter = asyncio.create_task(
        _wait_for_downlink_ready(
            gate,
            deadline=loop.time() + 5.0,
            timeout_message="late",
            now_fn=loop.time,
        )
    )
    try:
        await REAL_SLEEP(0)
        await REAL_SLEEP(0)
        assert len(gate._bridge_waiters) == 1
        # Schedule gate wake and task cancellation onto the exact same event-loop turn.
        gate.set()
        loop.call_soon(waiter.cancel)
        with pytest.raises(asyncio.CancelledError):
            await waiter
        assert waiter.cancelled()
        assert not gate._bridge_waiters
    finally:
        await stop(waiter)


async def test_downlink_gate_asyncio_event_same_tick_cancel_propagates():
    """Outer cancel racing with ``asyncio.Event.set()`` on the same tick must propagate."""
    gate = asyncio.Event()
    loop = asyncio.get_running_loop()
    waiter = asyncio.create_task(
        _wait_for_downlink_ready(
            gate,
            deadline=loop.time() + 5.0,
            timeout_message="late",
            now_fn=loop.time,
        )
    )
    try:
        await REAL_SLEEP(0)
        await REAL_SLEEP(0)
        gate.set()
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        assert waiter.cancelled()
    finally:
        await stop(waiter)

    # Normal timeout expiry on the asyncio.Event branch must not leak cancelling count.
    closed_gate = asyncio.Event()
    with pytest.raises(TimeoutError, match="asyncio gate stayed closed"):
        await _wait_for_downlink_ready(
            closed_gate,
            deadline=loop.time() + 0.02,
            timeout_message="asyncio gate stayed closed",
            now_fn=loop.time,
        )
    assert asyncio.current_task().cancelling() == 0


async def test_status_wait_same_tick_cancel_propagates():
    """Direct task cancellation racing with status wake on the same tick must propagate."""
    manager = PluginStatusManager()
    status_event = asyncio.Event()
    waiter = asyncio.create_task(manager._wait_status_event(status_event, 5.0))
    try:
        await REAL_SLEEP(0)
        await REAL_SLEEP(0)
        status_event.set()
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        assert waiter.cancelled()
    finally:
        await stop(waiter)

    # Normal timeout expiry must return cleanly without leaking task.cancelling().
    await manager._wait_status_event(asyncio.Event(), 0.01)
    assert asyncio.current_task().cancelling() == 0

    # Also verify a live status consumer task in timed wait cancels cleanly on same-tick race.
    comm = FakeComm()
    comm._notifies_status_manager = False
    await manager.start_status_consumer(lambda: {"p": SimpleNamespace(comm_manager=comm)})
    try:
        await REAL_SLEEP(0.05)
        consumer_task = manager._status_consumer_task
        assert consumer_task is not None
        manager.notify_status_available()
        consumer_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(consumer_task, timeout=1.0)
        assert consumer_task.cancelled()
        assert manager._status_event is None
        assert manager._wake_target is None
    finally:
        await manager.shutdown_status_consumer(timeout=2)


# ── atomic wake target / cross-thread notification safety ──────────────────────


async def test_status_notify_from_worker_thread_never_bare_sets_event(monkeypatch):
    """Worker-thread notifications must never bare-call ``event.set()`` during bind/clear."""
    owner_thread = threading.get_ident()
    real_event_cls = asyncio.Event
    real_get_running_loop = asyncio.get_running_loop
    foreign_thread_sets: list[int] = []
    owner_thread_sets: list[int] = []

    class ThreadCheckedEvent(real_event_cls):
        def set(self) -> None:
            caller = threading.get_ident()
            if caller != owner_thread:
                foreign_thread_sets.append(caller)
            else:
                owner_thread_sets.append(caller)
            super().set()

    probe_armed = False
    probe_errors: list[Exception] = []

    def _run_probe() -> None:
        try:
            manager.notify_status_available()
        except Exception as exc:
            probe_errors.append(exc)

    def get_running_loop_spy():
        nonlocal probe_armed
        if probe_armed and threading.get_ident() == owner_thread:
            probe_armed = False
            # Simulate a worker thread calling notify_status_available() mid-bind.
            probe = threading.Thread(target=_run_probe, daemon=True)
            probe.start()
            probe.join(timeout=2.0)
            assert not probe.is_alive()
        return real_get_running_loop()

    monkeypatch.setattr(asyncio, "Event", ThreadCheckedEvent)
    monkeypatch.setattr(asyncio, "get_running_loop", get_running_loop_spy)

    manager = PluginStatusManager()
    assert manager._status_event is None

    # Unset manager: worker thread notify is a safe no-op.
    await asyncio.to_thread(manager.notify_status_available)
    assert not foreign_thread_sets

    # Bind window: worker thread must not observe a torn (event, None) state.
    probe_armed = True
    await manager.start_status_consumer(lambda: {"p": SimpleNamespace(comm_manager=FakeComm())})
    try:
        assert not probe_armed
        assert not probe_errors
        assert not foreign_thread_sets
        assert manager._wake_target is not None
        assert manager._wake_target[0] is real_get_running_loop()
        assert manager._status_event is manager._wake_target[1]

        # Steady-state cross-thread notify routes via call_soon_threadsafe to the owner thread.
        before_owner_sets = len(owner_thread_sets)
        await asyncio.to_thread(manager.notify_status_available)
        await until(lambda: len(owner_thread_sets) > before_owner_sets, timeout=2.0)
        assert not foreign_thread_sets
    finally:
        await manager.shutdown_status_consumer(timeout=2)

    assert manager._status_event is None
    assert manager._wake_target is None

    # Closed owner loop must never trigger a bare event.set() from any thread.
    closed_loop = asyncio.new_event_loop()
    closed_loop.close()
    closed_event = ThreadCheckedEvent()
    manager._wake_target = (closed_loop, closed_event)
    try:
        await asyncio.to_thread(manager.notify_status_available)
        manager.notify_status_available()
        assert not closed_event.is_set()
        assert not foreign_thread_sets
    finally:
        manager._wake_target = None

    # Concurrent start/shutdown churn while a worker thread notifies continuously.
    stop_flag = threading.Event()
    notified_round = threading.Event()
    worker_errors: list[Exception] = []
    worker_notifications = 0

    def worker_notifier() -> None:
        nonlocal worker_notifications
        try:
            while not stop_flag.is_set():
                manager.notify_status_available()
                worker_notifications += 1
                notified_round.set()
        except Exception as exc:
            worker_errors.append(exc)
            notified_round.set()

    notifier_thread = threading.Thread(target=worker_notifier, daemon=True)
    notifier_thread.start()
    try:
        for _ in range(5):
            await manager.start_status_consumer(
                lambda: {"p": SimpleNamespace(comm_manager=FakeComm())}
            )
            notified_round.clear()
            assert await asyncio.to_thread(notified_round.wait, 2.0)
            await manager.shutdown_status_consumer(timeout=2)
            notified_round.clear()
            assert await asyncio.to_thread(notified_round.wait, 2.0)
    finally:
        stop_flag.set()
        await asyncio.to_thread(notifier_thread.join, 5.0)

    assert not notifier_thread.is_alive()
    assert not worker_errors
    assert worker_notifications >= 10
    assert not foreign_thread_sets


# ── lock ordering: notify strictly outside plugin_hosts write lock ─────────────


async def test_register_or_replace_host_sync_notifies_outside_write_lock(monkeypatch):
    """``_register_or_replace_host_sync`` must notify only after releasing the write lock."""
    hosts_backup = dict(plugin_state.plugin_hosts)
    cache_backup = copy.deepcopy(plugin_state._snapshot_cache)
    shutting_down_backup = lifecycle_service_module._operations_shutting_down
    notify_checks: list[bool] = []

    def notify_probe() -> None:
        with plugin_state.acquire_plugin_hosts_read_lock(timeout=0.05):
            present = "lock_order_plugin" in plugin_state.plugin_hosts
        with plugin_state.acquire_plugin_hosts_write_lock(timeout=0.05):
            pass
        notify_checks.append(present)

    monkeypatch.setattr(lifecycle_service_module, "notify_plugin_status_available", notify_probe)

    try:
        lifecycle_service_module._operations_shutting_down = False
        host = SimpleNamespace(plugin_id="lock_order_plugin")
        count = lifecycle_service_module._register_or_replace_host_sync("lock_order_plugin", host)
        assert count >= 1
        assert notify_checks == [True]

        # Shutdown latch rejection must not notify.
        notify_checks.clear()
        lifecycle_service_module._operations_shutting_down = True
        with pytest.raises(ServerDomainError):
            lifecycle_service_module._register_or_replace_host_sync("lock_order_rejected", host)
        assert notify_checks == []
    finally:
        lifecycle_service_module._operations_shutting_down = shutting_down_backup
        with plugin_state.acquire_plugin_hosts_write_lock():
            plugin_state.plugin_hosts.clear()
            plugin_state.plugin_hosts.update(hosts_backup)
        with plugin_state._snapshot_cache_lock:
            plugin_state._snapshot_cache = cache_backup


async def test_registry_migrate_plugin_id_notifies_outside_write_lock(monkeypatch):
    """``_migrate_plugin_id`` must call ``notify_plugin_status_available`` after releasing the lock."""
    hosts_backup = dict(plugin_state.plugin_hosts)
    handlers_backup = dict(plugin_state.event_handlers)
    senders_backup = dict(plugin_state._plugin_downlink_senders)
    method_map_backup = dict(registry_module.plugin_entry_method_map)
    observed_keys: list[set[str]] = []

    def notify_probe() -> None:
        with plugin_state.acquire_plugin_hosts_read_lock(timeout=0.05):
            keys = set(plugin_state.plugin_hosts.keys())
        with plugin_state.acquire_plugin_hosts_write_lock(timeout=0.05):
            pass
        observed_keys.append(keys)

    monkeypatch.setattr(registry_module, "notify_plugin_status_available", notify_probe)

    try:
        # Branch 1: existing host migrated from old_pid to new_pid.
        existing_host = SimpleNamespace(plugin_id="mig_old_1")
        with plugin_state.acquire_plugin_hosts_write_lock():
            plugin_state.plugin_hosts["mig_old_1"] = existing_host
        registry_module._migrate_plugin_id("mig_old_1", "mig_new_1", None, Logger())
        assert len(observed_keys) == 1
        assert "mig_new_1" in observed_keys[0] and "mig_old_1" not in observed_keys[0]
        assert existing_host.plugin_id == "mig_new_1"

        # Branch 2: old_pid absent, fallback host provided.
        observed_keys.clear()
        fallback_host = SimpleNamespace(plugin_id="mig_old_2")
        registry_module._migrate_plugin_id("mig_old_2", "mig_new_2", fallback_host, Logger())
        assert len(observed_keys) == 1
        assert "mig_new_2" in observed_keys[0]
        assert fallback_host.plugin_id == "mig_new_2"

        # Branch 3: old_pid absent and host is None -> no notification.
        observed_keys.clear()
        registry_module._migrate_plugin_id("mig_missing", "mig_unused", None, Logger())
        assert observed_keys == []
    finally:
        with plugin_state.acquire_plugin_hosts_write_lock():
            plugin_state.plugin_hosts.clear()
            plugin_state.plugin_hosts.update(hosts_backup)
        with plugin_state._plugin_downlink_senders_lock:
            plugin_state._plugin_downlink_senders.clear()
            plugin_state._plugin_downlink_senders.update(senders_backup)
        with plugin_state.acquire_event_handlers_write_lock():
            plugin_state.event_handlers.clear()
            plugin_state.event_handlers.update(handlers_backup)
        registry_module.plugin_entry_method_map.clear()
        registry_module.plugin_entry_method_map.update(method_map_backup)


async def test_registry_load_plugins_from_roots_notifies_outside_write_lock(monkeypatch):
    """``load_plugins_from_roots`` must notify only after releasing ``plugin_hosts`` write lock."""
    plugins_backup = copy.deepcopy(plugin_state.plugins)
    hosts_backup = dict(plugin_state.plugin_hosts)
    handlers_backup = dict(plugin_state.event_handlers)
    method_map_backup = dict(registry_module.plugin_entry_method_map)
    cache_backup = copy.deepcopy(plugin_state._snapshot_cache)
    notify_seen_host: list[bool] = []

    class _DummyPlugin:
        pass

    class _DummyHost:
        def __init__(self) -> None:
            self.process = SimpleNamespace(pid=9876, is_alive=lambda: True)

        def is_alive(self) -> bool:
            return True

    def notify_probe() -> None:
        with plugin_state.acquire_plugin_hosts_read_lock(timeout=0.05):
            present = "lock_order_loaded" in plugin_state.plugin_hosts
        with plugin_state.acquire_plugin_hosts_write_lock(timeout=0.05):
            pass
        notify_seen_host.append(present)

    ctx = registry_module.PluginContext(
        pid="lock_order_loaded",
        conf={},
        pdata={
            "id": "lock_order_loaded",
            "name": "Lock Order Loaded",
            "type": "plugin",
            "description": "desc",
            "version": "0.1.0",
        },
        toml_path=Path("/tmp/lock_order_loaded/plugin.toml"),
        entry="tests.fake_plugin:DummyPlugin",
        sdk_supported_str=">=0.1.0,<0.3.0",
        sdk_recommended_str=">=0.1.0,<0.2.0",
        sdk_untested_str=None,
        sdk_conflicts_list=[],
        dependencies=[],
        enabled=True,
        auto_start=True,
    )

    monkeypatch.setattr(lifecycle_events_module, "emit_lifecycle_event", lambda _event: None)
    monkeypatch.setattr(registry_module, "notify_plugin_status_available", notify_probe)
    monkeypatch.setattr(
        registry_module,
        "_import_plugin_entry_module",
        lambda *args, **kwargs: SimpleNamespace(DummyPlugin=_DummyPlugin),
    )
    monkeypatch.setattr(
        registry_module,
        "_collect_plugin_contexts_from_roots",
        lambda roots, logger: ([ctx], {ctx.pid: ctx}),
    )
    monkeypatch.setattr(
        registry_module,
        "_topological_sort_plugins",
        lambda contexts, pid_to_context, logger: [ctx.pid],
    )
    monkeypatch.setattr(registry_module, "_prepare_plugin_import_roots", lambda roots, logger: None)
    monkeypatch.setattr(registry_module, "_check_plugin_already_loaded", lambda pid, toml_path, logger: False)
    monkeypatch.setattr(registry_module, "_check_plugin_already_registered", lambda pid, toml_path, logger: False)
    monkeypatch.setattr(
        registry_module,
        "_resolve_plugin_id_conflict",
        lambda pid, logger, config_path=None, entry_point=None, plugin_data=None, purpose="load", enable_rename=None: pid,
    )
    monkeypatch.setattr(
        registry_module,
        "register_plugin",
        lambda plugin_meta, logger=None, config_path=None, entry_point=None: plugin_meta.id,
    )

    try:
        with plugin_state.acquire_plugin_hosts_write_lock():
            plugin_state.plugin_hosts.pop("lock_order_loaded", None)
        registry_module.load_plugins_from_roots(
            [Path("/tmp/plugins")],
            logger=Logger(),
            process_host_factory=lambda *args, **kwargs: _DummyHost(),
        )
        assert notify_seen_host == [True]
    finally:
        with plugin_state.acquire_plugins_write_lock():
            plugin_state.plugins.clear()
            plugin_state.plugins.update(plugins_backup)
        with plugin_state.acquire_plugin_hosts_write_lock():
            plugin_state.plugin_hosts.clear()
            plugin_state.plugin_hosts.update(hosts_backup)
        with plugin_state.acquire_event_handlers_write_lock():
            plugin_state.event_handlers.clear()
            plugin_state.event_handlers.update(handlers_backup)
        registry_module.plugin_entry_method_map.clear()
        registry_module.plugin_entry_method_map.update(method_map_backup)
        with plugin_state._snapshot_cache_lock:
            plugin_state._snapshot_cache = cache_backup


async def test_registry_load_adapter_plugin_invalidates_hosts_cache_before_notify(monkeypatch):
    """``_load_adapter_plugin`` must invalidate the hosts snapshot cache before notifying."""
    adapter_pid = "adapter_cache_order"
    plugins_backup = copy.deepcopy(plugin_state.plugins)
    hosts_backup = dict(plugin_state.plugin_hosts)
    handlers_backup = dict(plugin_state.event_handlers)
    method_map_backup = dict(registry_module.plugin_entry_method_map)
    with plugin_state._snapshot_cache_lock:
        cache_backup = copy.deepcopy(plugin_state._snapshot_cache)
        cache_gen_backup = dict(plugin_state._snapshot_cache_gen)

    events: list[tuple[str, object]] = []
    orig_invalidate = plugin_state.invalidate_snapshot_cache

    class _DummyAdapter:
        pass

    class _DummyHost:
        def __init__(self) -> None:
            self.process = SimpleNamespace(pid=4321, is_alive=lambda: True)

        def is_alive(self) -> bool:
            return True

    def spy_invalidate(cache_type: str | None = None) -> None:
        events.append(("invalidate", cache_type))
        orig_invalidate(cache_type)

    def notify_probe() -> None:
        with plugin_state.acquire_plugin_hosts_read_lock(timeout=0.05):
            in_hosts = adapter_pid in plugin_state.plugin_hosts
        with plugin_state.acquire_plugin_hosts_write_lock(timeout=0.05):
            pass
        snapshot = plugin_state.get_plugin_hosts_snapshot_cached(timeout=0.05)
        events.append(("notify", in_hosts and adapter_pid in snapshot))

    ctx = registry_module.PluginContext(
        pid=adapter_pid,
        conf={"adapter": {"mode": "hybrid"}},
        pdata={
            "id": adapter_pid,
            "name": "Adapter Cache Order",
            "type": "adapter",
            "description": "desc",
            "version": "0.1.0",
        },
        toml_path=Path("/tmp/adapter_cache_order/plugin.toml"),
        entry="tests.fake_adapter:DummyAdapter",
        sdk_supported_str=">=0.1.0,<0.3.0",
        sdk_recommended_str=">=0.1.0,<0.2.0",
        sdk_untested_str=None,
        sdk_conflicts_list=[],
        dependencies=[],
        enabled=True,
        auto_start=True,
    )

    monkeypatch.setattr(lifecycle_events_module, "emit_lifecycle_event", lambda _event: None)
    monkeypatch.setattr(plugin_state, "invalidate_snapshot_cache", spy_invalidate)
    monkeypatch.setattr(registry_module, "notify_plugin_status_available", notify_probe)
    monkeypatch.setattr(
        registry_module,
        "_import_plugin_entry_module",
        lambda *args, **kwargs: SimpleNamespace(DummyAdapter=_DummyAdapter),
    )
    monkeypatch.setattr(
        registry_module,
        "register_plugin",
        lambda plugin_meta, logger=None, config_path=None, entry_point=None: plugin_meta.id,
    )

    try:
        with plugin_state.acquire_plugin_hosts_write_lock():
            plugin_state.plugin_hosts.pop(adapter_pid, None)
        # Prime the hosts snapshot cache so it is stale prior to adapter registration.
        orig_invalidate("hosts")
        stale_snapshot = plugin_state.get_plugin_hosts_snapshot_cached(timeout=0.05)
        assert adapter_pid not in stale_snapshot

        host = registry_module._load_adapter_plugin(
            ctx,
            Logger(),
            lambda *args, **kwargs: _DummyHost(),
        )
        assert host is not None
        assert ("invalidate", "hosts") in events
        assert ("notify", True) in events
        assert events.index(("invalidate", "hosts")) < events.index(("notify", True))
    finally:
        with plugin_state.acquire_plugins_write_lock():
            plugin_state.plugins.clear()
            plugin_state.plugins.update(plugins_backup)
        with plugin_state.acquire_plugin_hosts_write_lock():
            plugin_state.plugin_hosts.clear()
            plugin_state.plugin_hosts.update(hosts_backup)
        with plugin_state.acquire_event_handlers_write_lock():
            plugin_state.event_handlers.clear()
            plugin_state.event_handlers.update(handlers_backup)
        registry_module.plugin_entry_method_map.clear()
        registry_module.plugin_entry_method_map.update(method_map_backup)
        with plugin_state._snapshot_cache_lock:
            plugin_state._snapshot_cache = cache_backup
            plugin_state._snapshot_cache_gen = cache_gen_backup


# ── comm_manager=None fallback and fork-safety hook ──────────────────────────


async def test_status_consumer_comm_manager_none_fallback_and_transitions(waits, monkeypatch):
    """Hosts with ``comm_manager=None`` must use a 1s fallback, then adapt on attachment."""
    host = SimpleNamespace(comm_manager=None)
    hosts = {"adapter": host}
    manager = PluginStatusManager()
    orig_wait = manager._wait_status_event
    wait_calls: list[float | None] = []
    wait_entered = asyncio.Event()

    async def spy_wait(status_event: asyncio.Event, timeout: float | None) -> None:
        wait_calls.append(timeout)
        wait_entered.set()
        await orig_wait(status_event, timeout)

    monkeypatch.setattr(manager, "_wait_status_event", spy_wait)

    await manager.start_status_consumer(lambda: hosts)
    try:
        # (a) Non-empty plugin_hosts with comm_manager=None must NOT enter infinite wait.
        await asyncio.wait_for(wait_entered.wait(), timeout=2.0)
        assert wait_calls == [1.0]
        assert None not in wait_calls
        assert 1.0 in waits.timeouts

        # (b) Attaching a non-push comm_manager without notifying must still be consumed
        # once the 1.0s fallback expires, then switch to STATUS_CONSUMER_SLEEP_INTERVAL.
        non_push_comm = FakeComm()
        non_push_comm._notifies_status_manager = False
        non_push_comm.queue.append(status_frame("adapter", 11))
        host.comm_manager = non_push_comm
        await until(
            lambda: manager._plugin_status.get("adapter", {}).get("status") == {"n": 11},
            timeout=3.0,
        )
        await until(lambda: STATUS_CONSUMER_SLEEP_INTERVAL in wait_calls, timeout=2.0)
        assert STATUS_CONSUMER_SLEEP_INTERVAL in waits.timeouts

        # Subsequent non-push frame without wake signal is consumed via timed look.
        non_push_comm.queue.append(status_frame("adapter", 12))
        await until(
            lambda: manager._plugin_status.get("adapter", {}).get("status") == {"n": 12},
            timeout=2.0,
        )

        # (c) Attaching a push-capable comm_manager switches back to 0-polling (timeout=None).
        push_comm = FakeComm()
        push_comm.queue.append(status_frame("adapter", 20))
        wait_calls.clear()
        host.comm_manager = push_comm
        notify_plugin_status_available()
        await until(
            lambda: manager._plugin_status.get("adapter", {}).get("status") == {"n": 20},
            timeout=2.0,
        )
        await until(lambda: None in wait_calls, timeout=2.0)

        waits.sleeps.clear()
        waits.timeouts.clear()
        await REAL_SLEEP(0.25)
        polls = {STATUS_CONSUMER_SLEEP_INTERVAL, 1, 1.0}
        assert not polls & set(waits.sleeps) and not polls & set(waits.timeouts)

        push_comm.queue.append(status_frame("adapter", 21))
        notify_plugin_status_available()
        await until(
            lambda: manager._plugin_status.get("adapter", {}).get("status") == {"n": 21},
            timeout=2.0,
        )
    finally:
        await manager.shutdown_status_consumer(timeout=2)


async def test_status_manager_registry_after_fork_hook_resets_without_acquiring_old_lock():
    """Fork child hook must reset registry lock/map without blocking on a held parent lock."""
    # Verify POSIX fork-hook wiring via reflection and AST (portable on Windows).
    hook = getattr(status_module, "_reset_active_status_managers_after_fork", None)
    assert callable(hook)

    source = await asyncio.to_thread(Path(status_module.__file__).read_text, encoding="utf-8")
    tree = ast.parse(source)
    hook_wired = False
    for node in tree.body:
        if not isinstance(node, ast.If):
            continue
        test = node.test
        is_hasattr_fork = (
            isinstance(test, ast.Call)
            and isinstance(test.func, ast.Name)
            and test.func.id == "hasattr"
            and len(test.args) == 2
            and isinstance(test.args[0], ast.Name)
            and test.args[0].id == "os"
            and isinstance(test.args[1], ast.Constant)
            and test.args[1].value == "register_at_fork"
        )
        if not is_hasattr_fork:
            continue
        for stmt in node.body:
            if not isinstance(stmt, ast.Expr) or not isinstance(stmt.value, ast.Call):
                continue
            call = stmt.value
            if (
                isinstance(call.func, ast.Attribute)
                and isinstance(call.func.value, ast.Name)
                and call.func.value.id == "os"
                and call.func.attr == "register_at_fork"
                and any(
                    kw.arg == "after_in_child"
                    and isinstance(kw.value, ast.Name)
                    and kw.value.id == "_reset_active_status_managers_after_fork"
                    for kw in call.keywords
                )
            ):
                hook_wired = True
                break
    assert hook_wired, (
        "os.register_at_fork(after_in_child=_reset_active_status_managers_after_fork) "
        "must be registered under if hasattr(os, 'register_at_fork')"
    )

    orig_lock = status_module._ACTIVE_STATUS_MANAGERS_LOCK
    orig_managers = status_module._ACTIVE_STATUS_MANAGERS
    inherited_manager = PluginStatusManager()
    _register_active_status_manager(inherited_manager)
    assert id(inherited_manager) in orig_managers

    lock_acquired = threading.Event()
    release_lock = threading.Event()
    holder_errors: list[Exception] = []
    hook_errors: list[Exception] = []

    def hold_parent_lock() -> None:
        try:
            orig_lock.acquire()
            try:
                lock_acquired.set()
                # Keep the old parent lock continuously held until finally cleanup.
                release_lock.wait()
            finally:
                orig_lock.release()
        except Exception as exc:
            holder_errors.append(exc)
            lock_acquired.set()

    def run_fork_hook() -> None:
        try:
            hook()
        except Exception as exc:
            hook_errors.append(exc)

    holder_thread = threading.Thread(target=hold_parent_lock, daemon=True)
    hook_thread = threading.Thread(target=run_fork_hook, daemon=True)
    holder_thread.start()
    try:
        assert await asyncio.to_thread(lock_acquired.wait, 2.0)
        assert not holder_errors
        assert orig_lock.locked()

        hook_thread.start()
        await asyncio.to_thread(hook_thread.join, 2.0)
        assert not hook_thread.is_alive(), "Fork hook deadlocked on held parent lock"
        assert not hook_errors
        assert orig_lock.locked()

        assert status_module._ACTIVE_STATUS_MANAGERS_LOCK is not orig_lock
        assert status_module._ACTIVE_STATUS_MANAGERS is not orig_managers
        assert status_module._ACTIVE_STATUS_MANAGERS == {}

        # Fresh lock and registry must handle subsequent register/notify/unregister
        # calls even while the inherited parent lock remains held.
        child_manager = PluginStatusManager()
        wake_event = asyncio.Event()
        child_manager._wake_target = (asyncio.get_running_loop(), wake_event)
        _register_active_status_manager(child_manager)
        assert id(child_manager) in status_module._ACTIVE_STATUS_MANAGERS
        notify_plugin_status_available()
        assert wake_event.is_set()
        _unregister_active_status_manager(child_manager)
        assert id(child_manager) not in status_module._ACTIVE_STATUS_MANAGERS
        assert orig_lock.locked()
    finally:
        release_lock.set()
        await asyncio.to_thread(holder_thread.join, 5.0)
        if hook_thread.ident is not None:
            await asyncio.to_thread(hook_thread.join, 5.0)
        status_module._ACTIVE_STATUS_MANAGERS_LOCK = orig_lock
        status_module._ACTIVE_STATUS_MANAGERS = orig_managers
        with orig_lock:
            orig_managers.pop(id(inherited_manager), None)

    assert not holder_thread.is_alive()
    assert not hook_thread.is_alive()
    assert not holder_errors
