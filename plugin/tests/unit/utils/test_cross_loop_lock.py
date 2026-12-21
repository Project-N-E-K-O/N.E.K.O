from __future__ import annotations

import asyncio
import threading
import time

import pytest

from plugin.sdk.plugin.base import _CrossLoopLock as SdkCrossLoopLock
from plugin.server.application.plugins.operation_lock import (
    PluginOperationBusy,
    _CrossLoopLock as OpCrossLoopLock,
    bounded_operation_wait,
)
from plugin.utils.cross_loop_lock import CrossLoopLock

pytestmark = pytest.mark.plugin_unit


@pytest.mark.asyncio
async def test_cross_loop_lock_fifo_ordering_same_loop() -> None:
    lock = CrossLoopLock()
    order: list[str] = []

    await lock.acquire()
    assert lock.locked() is True

    async def waiter(name: str) -> None:
        await lock.acquire(timeout=2.0)
        order.append(name)
        lock.release()

    t1 = asyncio.create_task(waiter("first"))
    t2 = asyncio.create_task(waiter("second"))
    t3 = asyncio.create_task(waiter("third"))
    await asyncio.sleep(0)

    lock.release()
    await asyncio.gather(t1, t2, t3)
    assert order == ["first", "second", "third"]
    assert lock.locked() is False


@pytest.mark.asyncio
async def test_cross_loop_lock_handoff_across_threads_and_loops() -> None:
    lock = CrossLoopLock()
    await lock.acquire()

    order: list[str] = []
    w1_queued = threading.Event()
    w2_queued = threading.Event()
    errors: list[BaseException] = []

    def run_on_thread(name: str, queued: threading.Event, wait_for: threading.Event | None) -> None:
        if wait_for is not None:
            wait_for.wait(timeout=5.0)

        async def _worker() -> None:
            task = asyncio.create_task(lock.acquire(timeout=5.0))
            await asyncio.sleep(0)
            queued.set()
            await task
            order.append(name)
            lock.release()

        try:
            asyncio.run(_worker())
        except BaseException as exc:
            errors.append(exc)

    th1 = threading.Thread(target=run_on_thread, args=("loop-1", w1_queued, None))
    th2 = threading.Thread(target=run_on_thread, args=("loop-2", w2_queued, w1_queued))
    th1.start()
    th2.start()

    assert await asyncio.to_thread(w1_queued.wait, 5.0)
    assert await asyncio.to_thread(w2_queued.wait, 5.0)

    lock.release()
    await asyncio.to_thread(th1.join, 5.0)
    await asyncio.to_thread(th2.join, 5.0)

    assert not errors
    assert order == ["loop-1", "loop-2"]
    assert lock.locked() is False


@pytest.mark.asyncio
async def test_cross_loop_lock_cancel_while_queued_skips_waiter() -> None:
    lock = CrossLoopLock()
    await lock.acquire()

    a = asyncio.create_task(lock.acquire(timeout=2.0))
    b = asyncio.create_task(lock.acquire(timeout=2.0))
    await asyncio.sleep(0)

    a.cancel()
    with pytest.raises(asyncio.CancelledError):
        await a

    lock.release()
    await asyncio.wait_for(b, timeout=1.0)
    lock.release()
    assert lock.locked() is False


@pytest.mark.asyncio
async def test_cross_loop_lock_cancel_during_handoff_passes_ownership() -> None:
    lock = CrossLoopLock()
    await lock.acquire()

    a = asyncio.create_task(lock.acquire(timeout=2.0))
    b = asyncio.create_task(lock.acquire(timeout=2.0))
    await asyncio.sleep(0)

    lock.release()  # grants to a
    a.cancel()  # cancels a before it resumes
    with pytest.raises(asyncio.CancelledError):
        await a

    await asyncio.wait_for(b, timeout=1.0)
    lock.release()
    assert lock.locked() is False


@pytest.mark.asyncio
async def test_cross_loop_lock_timeout_and_deadline_and_custom_error() -> None:
    class _CustomBusy(RuntimeError):
        pass

    lock = CrossLoopLock(timeout_error_factory=lambda: _CustomBusy("busy"))

    # Uncontended fast-path succeeds even with timeout=0 or expired deadline.
    await lock.acquire(timeout=0.0)
    lock.release()
    await lock.acquire(deadline=time.monotonic() - 10.0)

    # Contended timeout raises custom error without stranding lock.
    with pytest.raises(_CustomBusy, match="busy"):
        await lock.acquire(timeout=0.03)

    # Per-call timeout_error_factory overrides instance factory.
    with pytest.raises(KeyError):
        await lock.acquire(
            deadline=time.monotonic() + 0.03,
            timeout_error_factory=lambda: KeyError("override"),
        )

    # Cannot specify both timeout and deadline.
    with pytest.raises(ValueError, match="at most one"):
        await lock.acquire(timeout=1.0, deadline=time.monotonic() + 1.0)

    lock.release()
    async with lock:
        assert lock.locked() is True
    assert lock.locked() is False


@pytest.mark.asyncio
async def test_cross_loop_lock_skips_closed_loop_waiter() -> None:
    lock = CrossLoopLock()
    await lock.acquire()

    dead_waiter_registered = threading.Event()
    thread_errors: list[BaseException] = []

    def _enqueue_and_close_loop() -> None:
        closed_loop = asyncio.new_event_loop()
        asyncio.set_event_loop(closed_loop)
        try:
            async def _enqueue() -> None:
                # Start acquire so a live waiter is queued on this loop, then
                # return without cancelling it so the loop closes with it pending.
                closed_loop.create_task(lock.acquire(timeout=5.0))
                await asyncio.sleep(0)

            closed_loop.run_until_complete(_enqueue())
            closed_loop.close()
            dead_waiter_registered.set()
        except BaseException as exc:
            thread_errors.append(exc)
            dead_waiter_registered.set()
        finally:
            asyncio.set_event_loop(None)

    worker = threading.Thread(target=_enqueue_and_close_loop)
    worker.start()
    assert await asyncio.to_thread(dead_waiter_registered.wait, 5.0)
    await asyncio.to_thread(worker.join, 5.0)
    assert not thread_errors

    live = asyncio.create_task(lock.acquire(timeout=1.0))
    await asyncio.sleep(0)

    lock.release()
    await asyncio.wait_for(live, timeout=1.0)
    lock.release()
    assert lock.locked() is False


def test_cross_loop_lock_release_when_unheld_raises() -> None:
    lock = CrossLoopLock()
    with pytest.raises(RuntimeError, match="not held"):
        lock.release()


@pytest.mark.asyncio
async def test_operation_lock_and_sdk_wrappers_preserve_contracts() -> None:
    assert issubclass(OpCrossLoopLock, CrossLoopLock)
    assert issubclass(SdkCrossLoopLock, CrossLoopLock)

    op_lock = OpCrossLoopLock()
    await op_lock.acquire()
    with bounded_operation_wait(0.03):
        with pytest.raises(PluginOperationBusy):
            await op_lock.acquire()
    op_lock.release()

    sdk_lock = SdkCrossLoopLock()
    await sdk_lock.acquire(0.5)
    with pytest.raises(TimeoutError):
        await sdk_lock.acquire(0.03)
    sdk_lock.release()
