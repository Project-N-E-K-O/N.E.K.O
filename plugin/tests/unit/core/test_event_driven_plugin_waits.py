"""The plugin host's idle waits sleep until something happens instead of polling.

Each test spies on ``asyncio.sleep`` / ``asyncio.wait_for`` so a regression to a timer
shows up as a recorded poll, and also checks that the real wake signal (a status frame,
a process exit, a thread setting the downlink gate) still ends the wait promptly.
"""
from __future__ import annotations

import asyncio
import multiprocessing
import threading
import time
from types import SimpleNamespace

import pytest

from plugin.core import _process_wait as process_wait
from plugin.core._process_wait import AsyncBridgeEvent, wait_for_process_exit
from plugin.core.communication import PluginCommunicationResourceManager
from plugin.core.context import _wait_for_downlink_ready
from plugin.core.shared_host import SharedHostManager
from plugin.core.status import PluginStatusManager, notify_plugin_status_available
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


def spawn_sleeper(seconds=60):
    """A real child process; ``time.sleep`` is importable in a spawned interpreter."""
    process = multiprocessing.get_context("spawn").Process(target=time.sleep, args=(seconds,))
    process.start()
    return process


def reap(process):
    if process.is_alive():
        process.terminate()
    process.join(10)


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


# ── process exit: the watcher, the sentinel wait, the per-plugin process watch ──

async def test_waiting_on_a_real_process_uses_no_timer_and_sees_it_exit(waits):
    process = spawn_sleeper()
    task = asyncio.create_task(wait_for_process_exit(process, fallback_poll_interval=0.037))
    try:
        await REAL_SLEEP(0.3)
        assert not task.done()
        assert 0.037 not in waits.sleeps and 0.037 not in waits.timeouts
        process.terminate()
        assert await asyncio.wait_for(task, 10) is True
    finally:
        await stop(task)
        reap(process)


async def test_many_processes_can_be_watched_and_released_concurrently():
    processes = [spawn_sleeper() for _ in range(4)]
    tasks = [asyncio.create_task(wait_for_process_exit(p)) for p in processes]
    try:
        await REAL_SLEEP(0.3)
        assert not any(task.done() for task in tasks)
        for process in processes:
            process.terminate()
            await REAL_SLEEP(0.05)
        assert await asyncio.wait_for(asyncio.gather(*tasks), 15) == [True] * 4
    finally:
        for task in tasks:
            await stop(task)
        for process in processes:
            reap(process)


async def test_a_full_watcher_falls_back_to_timed_checks(monkeypatch, waits):
    monkeypatch.setattr(process_wait, "_MAX_WATCHED_SENTINELS", 0)
    process = spawn_sleeper()
    task = asyncio.create_task(wait_for_process_exit(process, fallback_poll_interval=0.037))
    try:
        await REAL_SLEEP(0.2)
        assert 0.037 in waits.sleeps
        process.terminate()
        assert await asyncio.wait_for(task, 10) is True
    finally:
        await stop(task)
        reap(process)


async def test_waiting_on_a_double_without_a_sentinel_still_works():
    alive = [True]
    double = SimpleNamespace(pid=None, is_alive=lambda: alive[0])
    task = asyncio.create_task(wait_for_process_exit(double, fallback_poll_interval=0.02))
    try:
        await REAL_SLEEP(0.1)
        assert not task.done()
        alive[0] = False
        assert await asyncio.wait_for(task, 2) is True
        alive[0] = True
        assert await wait_for_process_exit(double, timeout=0.05, fallback_poll_interval=0.02) is False
        stop_event = asyncio.Event()
        stop_event.set()
        assert await wait_for_process_exit(double, stop_event=stop_event) is False
    finally:
        await stop(task)


def make_watching_manager(**overrides):
    exited = []
    manager = PluginCommunicationResourceManager(
        plugin_id="demo",
        transport=SimpleNamespace(),
        logger=Logger(),
        on_process_exit=lambda: exited.append(True),
        **overrides,
    )
    return manager, exited


async def test_process_watch_follows_a_real_process_without_polling(waits):
    process = spawn_sleeper()
    manager, exited = make_watching_manager(
        process_status=lambda: process.is_alive() if process.pid is not None else None,
        process_getter=lambda: process,
    )
    task = asyncio.create_task(manager._watch_process())
    try:
        await REAL_SLEEP(0.3)
        assert not exited and 0.05 not in waits.sleeps and 0.05 not in waits.timeouts
        started = time.monotonic()
        process.terminate()
        await until(lambda: exited, 10)
        await asyncio.wait_for(task, 2)
        assert time.monotonic() - started < 5
    finally:
        await stop(task)
        reap(process)


async def test_process_watch_driven_by_its_owner_sleeps_until_told(waits):
    state = {"alive": True}
    manager, exited = make_watching_manager(
        process_status=lambda: state["alive"], process_status_push_driven=True,
    )
    task = asyncio.create_task(manager._watch_process())
    try:
        await REAL_SLEEP(0.3)
        assert not exited and 0.05 not in waits.sleeps and 0.05 not in waits.timeouts
        assert 1.0 not in waits.timeouts
        started = time.monotonic()
        state["alive"] = False
        manager.notify_process_status_changed()
        await until(lambda: exited, 2)
        assert time.monotonic() - started < 0.5
    finally:
        await stop(task)


async def test_process_watch_with_a_bare_callback_keeps_working_and_stops_on_shutdown():
    state = {"alive": True}
    manager, exited = make_watching_manager(process_status=lambda: state["alive"])
    task = asyncio.create_task(manager._watch_process())
    try:
        await REAL_SLEEP(0.1)
        state["alive"] = False  # nobody announces this; the timed look finds it
        await until(lambda: exited, 1.0)
    finally:
        await stop(task)

    quiet, _ = make_watching_manager(process_status=lambda: True)
    task = asyncio.create_task(quiet._watch_process())
    try:
        await REAL_SLEEP(0.1)
        quiet._shutdown_event.set()
        await asyncio.wait_for(task, 0.5)
    finally:
        await stop(task)


async def test_shutdown_ends_a_parked_process_watch_at_once():
    manager, exited = make_watching_manager(
        process_status=lambda: True, process_status_push_driven=True,
    )
    task = asyncio.create_task(manager._watch_process())
    manager._process_watch_task = task
    try:
        await REAL_SLEEP(0.1)
        started = time.monotonic()
        await manager._shutdown_local(timeout=2.0)
        assert task.done() and not exited
        assert time.monotonic() - started < 0.4
    finally:
        await stop(task)


# ── shared worker pool monitor ──────────────────────────────────────────────────

def make_pool(name):
    return SharedHostManager().get_or_create_pool(name)


async def test_pool_monitor_waits_for_a_real_worker_without_polling_and_sees_it_die(waits):
    pool = make_pool("evt_pool_exit")
    process = spawn_sleeper()
    pool._process = process
    pending = asyncio.get_running_loop().create_future()
    pool._pending_control["request"] = pending
    task = asyncio.create_task(pool._monitor_worker_process(process, worker_gen=1))
    try:
        await REAL_SLEEP(0.4)
        assert not task.done()
        assert 0.25 not in waits.sleeps and 0.25 not in waits.timeouts
        process.terminate()
        await asyncio.wait_for(task, 10)
        assert pending.done() and isinstance(pending.exception(), RuntimeError)
    finally:
        await stop(task)
        reap(process)


async def test_pool_monitor_with_tenants_waits_out_the_heartbeat_window_in_one_wait(waits):
    pool = make_pool("evt_pool_window")
    recovered = []
    pool._manager = SimpleNamespace(
        spawn_recovery_task=lambda coro, name: (coro.close(), recovered.append(name)),
    )
    process = spawn_sleeper()
    pool._process = process
    pool._effective_thresholds = {"catastrophic_block_ms": 1000.0}
    pool._tenants = {"tenant": SimpleNamespace(comm_manager=None)}
    pool._last_worker_heartbeat = time.monotonic()
    task = asyncio.create_task(pool._monitor_worker_process(process, worker_gen=1))
    try:
        await REAL_SLEEP(0.4)
        assert any(9.0 < timeout <= 10.0 for timeout in waits.timeouts if timeout)
        assert 0.25 not in waits.sleeps and 0.25 not in waits.timeouts
        process.terminate()
        await asyncio.wait_for(task, 10)
        assert recovered and recovered[0].startswith("shared-crash-monitor")
    finally:
        await stop(task)
        reap(process)


async def test_pool_monitor_recycles_a_worker_whose_heartbeat_stopped():
    pool = make_pool("evt_pool_stall")
    recovered = []
    pool._manager = SimpleNamespace(
        spawn_recovery_task=lambda coro, name: (coro.close(), recovered.append(name)),
    )
    double = SimpleNamespace(pid=None, is_alive=lambda: True, exitcode=None)
    pool._process = double
    pool._effective_thresholds = {"catastrophic_block_ms": 1000.0}
    pool._tenants = {"tenant": SimpleNamespace(comm_manager=None)}
    pool._last_worker_heartbeat = time.monotonic() - 9.95  # the 10 second limit is 50ms away
    task = asyncio.create_task(pool._monitor_worker_process(double, worker_gen=1))
    try:
        await asyncio.wait_for(task, 3)
        assert recovered == ["shared-heartbeat-stall:evt_pool_stall"]
    finally:
        await stop(task)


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


# ── review hardening regressions ────────────────────────────────────────────────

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


async def test_watcher_thread_start_failure_falls_back_and_allows_retry(monkeypatch, waits):
    monkeypatch.setattr(process_wait, "_watcher", None)
    real_start = threading.Thread.start
    fail_once = [True]

    def flaky_start(self):
        if self.name == "neko-plugin-process-watcher" and fail_once[0]:
            fail_once[0] = False
            raise RuntimeError("cannot start new thread")
        return real_start(self)

    monkeypatch.setattr(threading.Thread, "start", flaky_start)
    process = spawn_sleeper()
    task = asyncio.create_task(wait_for_process_exit(process, fallback_poll_interval=0.031))
    try:
        await REAL_SLEEP(0.15)
        assert 0.031 in waits.sleeps
        assert process_wait._watcher is not None
        assert process_wait._watcher._thread is None
        assert not process_wait._watcher._entries
        process.terminate()
        assert await asyncio.wait_for(task, 10) is True
    finally:
        await stop(task)
        reap(process)

    # Once thread resources recover, the next wait starts the watcher and uses no poll.
    waits.sleeps.clear()
    second = spawn_sleeper()
    task2 = asyncio.create_task(wait_for_process_exit(second, fallback_poll_interval=0.031))
    try:
        await REAL_SLEEP(0.2)
        assert process_wait._watcher._thread is not None
        assert 0.031 not in waits.sleeps
        second.terminate()
        assert await asyncio.wait_for(task2, 10) is True
    finally:
        await stop(task2)
        reap(second)


async def test_watcher_pipe_init_failure_falls_back_and_recovers(monkeypatch, waits):
    monkeypatch.setattr(process_wait, "_watcher", None)
    real_pipe = multiprocessing.Pipe
    fail_once = [True]

    def flaky_pipe(*args, **kwargs):
        if fail_once[0]:
            fail_once[0] = False
            raise OSError("too many open files")
        return real_pipe(*args, **kwargs)

    monkeypatch.setattr(multiprocessing, "Pipe", flaky_pipe)
    process = spawn_sleeper()
    task = asyncio.create_task(wait_for_process_exit(process, fallback_poll_interval=0.029))
    try:
        await REAL_SLEEP(0.15)
        assert 0.029 in waits.sleeps
        assert process_wait._watcher is None
        process.terminate()
        assert await asyncio.wait_for(task, 10) is True
    finally:
        await stop(task)
        reap(process)

    # Once descriptors recover, a subsequent wait initializes the watcher and stops polling.
    waits.sleeps.clear()
    second = spawn_sleeper()
    task2 = asyncio.create_task(wait_for_process_exit(second, fallback_poll_interval=0.029))
    try:
        await REAL_SLEEP(0.2)
        assert process_wait._watcher is not None
        assert 0.029 not in waits.sleeps
        second.terminate()
        assert await asyncio.wait_for(task2, 10) is True
    finally:
        await stop(task2)
        reap(second)


async def test_non_exact_sentinel_rechecks_liveness_when_sentinel_stays_unready(monkeypatch):
    # Simulate a POSIX fork descendant holding Process.sentinel open after direct exit.
    monkeypatch.setattr(process_wait, "_POSIX_SENTINEL_LIVENESS_RECHECK_SECONDS", 0.05)
    process = spawn_sleeper()
    alive = [True]
    proxy = SimpleNamespace(
        pid=process.pid,
        sentinel=process.sentinel,
        is_alive=lambda: alive[0],
    )
    monkeypatch.setattr(
        process_wait,
        "_open_watch_handle",
        lambda _proc: (process.sentinel, False, False),
    )
    task = asyncio.create_task(wait_for_process_exit(proxy, fallback_poll_interval=0.5))
    try:
        await REAL_SLEEP(0.12)
        assert not task.done()
        alive[0] = False
        assert await asyncio.wait_for(task, 2) is True
    finally:
        await stop(task)
        reap(process)


async def test_host_shutdown_sync_wakes_process_watch(monkeypatch):
    from plugin.core import host as host_mod
    from plugin.core.host import PluginProcessHost

    woken = []
    shutdown_evt = asyncio.Event()
    fake_host = PluginProcessHost.__new__(PluginProcessHost)
    fake_host.plugin_id = "demo"
    fake_host._process_stop_event = threading.Event()
    fake_host._revoke_model_gateway_access = lambda: None
    fake_host._revoke_service_access = lambda: None
    fake_host._shutdown_process = lambda timeout=None: None
    fake_host.transport = SimpleNamespace(close=lambda: None)
    fake_host.comm_manager = SimpleNamespace(
        _shutdown_event=shutdown_evt,
        notify_process_status_changed=lambda: woken.append(True),
    )
    monkeypatch.setattr(host_mod.state, "remove_downlink_sender", lambda _pid: None)

    fake_host.shutdown_sync(timeout=1.0)
    assert shutdown_evt.is_set()
    assert woken == [True]

    # A legacy comm_manager double without notify_process_status_changed must not raise.
    fake_host.comm_manager = SimpleNamespace(_shutdown_event=asyncio.Event())
    fake_host.shutdown_sync(timeout=1.0)
