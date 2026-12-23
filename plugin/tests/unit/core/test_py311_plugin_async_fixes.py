"""Regression tests for Python 3.11 async and weakref-lock fixes in plugin host/routes."""

from __future__ import annotations

import asyncio
import gc
import threading
import time

import pytest

pytestmark = pytest.mark.plugin_unit


@pytest.mark.parametrize("cancel_timing", ["same_tick", "after_wake_step"])
async def test_plugin_ui_sse_stream_simultaneous_item_and_cancel(monkeypatch, cancel_timing):
    from plugin.server.routes import plugin_ui

    monkeypatch.setattr(plugin_ui, "_ensure_runs_sse_bridge", lambda: None)
    plugin_id = f"py311_sse_cancel_{cancel_timing}"
    plugin_ui._sse_clients.pop(plugin_id, None)

    resp = await plugin_ui.plugin_ui_sse_events(plugin_id)
    stream = resp.body_iterator
    hello = await stream.__anext__()
    assert '"hello"' in hello

    queues = plugin_ui._sse_clients.get(plugin_id)
    assert queues and len(queues) == 1
    queue_obj = queues[0]

    async def consume_stream():
        async for _chunk in stream:
            # Keep streaming until cancelled, matching StreamingResponse behavior.
            pass

    consumer = asyncio.create_task(consume_stream())
    try:
        # Let event_stream() enter `async with asyncio.timeout(15.0): await queue_obj.get()`.
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        loop = asyncio.get_running_loop()
        queue_obj.put_nowait("data: ping\n\n")
        if cancel_timing == "same_tick":
            consumer.cancel()
        else:
            loop.call_soon(consumer.cancel)
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(consumer, 1.0)
    finally:
        if not consumer.done():
            consumer.cancel()
            await asyncio.gather(consumer, return_exceptions=True)
        await stream.aclose()

    assert plugin_id not in plugin_ui._sse_clients


def test_plugin_hosts_and_transports_concurrent_registration_and_snapshot():
    from plugin.core import host as host_module
    from plugin.core import zmq_transport

    class DummyItem:
        pass

    errors: list[Exception] = []
    stop = threading.Event()
    local_hosts = zmq_transport._ThreadSafeWeakSet(threading.RLock())

    def mutator() -> None:
        try:
            keep: list[DummyItem] = []
            for idx in range(250):
                item = DummyItem()
                local_hosts.add(item)
                keep.append(item)
                if len(keep) > 25:
                    dropped = keep.pop(0)
                    local_hosts.discard(dropped)
                    # No gc.collect() in the loop on purpose: DummyItem has no
                    # cycles so `del dropped` frees it immediately without
                    # scanning the full pytest gen-2 heap under a tight timeout.
                    del dropped
        except Exception as exc:  # noqa: BLE001 - capture worker thread errors
            errors.append(exc)

    def reader() -> None:
        try:
            while not stop.is_set():
                _ = tuple(local_hosts)
                _ = len(local_hosts)
                time.sleep(0)
        except Exception as exc:  # noqa: BLE001 - capture worker thread errors
            errors.append(exc)

    assert isinstance(host_module._PLUGIN_HOSTS, zmq_transport._ThreadSafeWeakSet)
    assert isinstance(zmq_transport._HOST_TRANSPORTS, zmq_transport._ThreadSafeWeakSet)

    t1 = threading.Thread(target=mutator, daemon=True)
    t2 = threading.Thread(target=mutator, daemon=True)
    t3 = threading.Thread(target=reader, daemon=True)
    workers = (t1, t2, t3)
    try:
        for worker in workers:
            worker.start()
        t1.join(timeout=10.0)
        t2.join(timeout=10.0)
    finally:
        stop.set()
        for worker in workers:
            if worker.is_alive():
                worker.join(timeout=10.0)
    for worker in workers:
        assert not worker.is_alive(), f"Worker thread {worker.name} did not exit within timeout"
    assert errors == []
    assert len(local_hosts) == 0


def test_fork_hooks_reinitialize_locks_without_acquiring_parent_lock(monkeypatch):
    from plugin.core import host as host_module
    from plugin.core import zmq_transport

    host_lock = threading.RLock()
    transport_lock = threading.RLock()
    hosts_ws = zmq_transport._ThreadSafeWeakSet(host_lock)
    transports_ws = zmq_transport._ThreadSafeWeakSet(transport_lock)

    class FakeHost:
        def __init__(self) -> None:
            self.cleared = False

        def clear_inherited_credentials(self, *, keep_launch_options: bool = False) -> None:
            self.cleared = True

    class FakeTransport:
        def __init__(self) -> None:
            self.cleared = False

        def clear_inherited_credentials(self) -> None:
            self.cleared = True

    fake_host = FakeHost()
    fake_transport = FakeTransport()
    hosts_ws.add(fake_host)
    transports_ws.add(fake_transport)
    # Simulate an orphaned _IterationGuard left behind by a parent thread that died at fork,
    # plus a dead weakref queued into _pending_removals while the guard was active.
    hosts_ws._iterating.add(object())
    ephemeral_host = FakeHost()
    hosts_ws.add(ephemeral_host)
    del ephemeral_host
    gc.collect()
    assert hosts_ws._iterating
    assert hosts_ws._pending_removals

    monkeypatch.setattr(host_module, "_PLUGIN_HOSTS_LOCK", host_lock)
    monkeypatch.setattr(host_module, "_PLUGIN_HOSTS", hosts_ws)
    monkeypatch.setattr(zmq_transport, "_HOST_TRANSPORTS_LOCK", transport_lock)
    monkeypatch.setattr(zmq_transport, "_HOST_TRANSPORTS", transports_ws)

    class FakeState:
        def clear_inherited_plugin_references(self) -> None:
            pass

    monkeypatch.setattr(host_module, "state", FakeState())

    held = threading.Event()
    release_old = threading.Event()

    def hold_parent_locks() -> None:
        host_lock.acquire()
        transport_lock.acquire()
        try:
            held.set()
            release_old.wait()
        finally:
            transport_lock.release()
            host_lock.release()

    hook_errors: list[Exception] = []

    def run_fork_hooks() -> None:
        try:
            host_module._scrub_inherited_host_credentials()
            zmq_transport._scrub_inherited_transport_credentials()
        except Exception as exc:  # noqa: BLE001 - capture hook errors for assertion
            hook_errors.append(exc)

    holder = threading.Thread(target=hold_parent_locks, daemon=True)
    hook_thread = threading.Thread(target=run_fork_hooks, daemon=True)
    holder.start()
    try:
        assert held.wait(2.0)
        # Must NOT deadlock while holder still holds the parent locks.
        hook_thread.start()
        hook_thread.join(timeout=2.0)
        assert not hook_thread.is_alive(), "Fork hooks deadlocked on parent locks"
        assert holder.is_alive(), "Holder unexpectedly released locks before fork hooks finished"
        assert hook_errors == []

        assert fake_host.cleared is True
        assert fake_transport.cleared is True
        assert not host_module._PLUGIN_HOSTS
        assert not zmq_transport._HOST_TRANSPORTS
        assert not hosts_ws._iterating
        assert not hosts_ws._pending_removals
        assert host_module._PLUGIN_HOSTS_LOCK is not host_lock
        assert zmq_transport._HOST_TRANSPORTS_LOCK is not transport_lock
        assert hosts_ws._lock is host_module._PLUGIN_HOSTS_LOCK
        assert transports_ws._lock is zmq_transport._HOST_TRANSPORTS_LOCK

        # Verify dead weakref auto-eviction commits directly instead of piling up in _pending_removals.
        post_fork_host = FakeHost()
        hosts_ws.add(post_fork_host)
        assert len(hosts_ws) == 1
        del post_fork_host
        gc.collect()
        assert len(hosts_ws) == 0
        assert not hosts_ws._pending_removals
    finally:
        release_old.set()
        holder.join(timeout=2.0)
        if hook_thread.is_alive():
            hook_thread.join(timeout=2.0)
