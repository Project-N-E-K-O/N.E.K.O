import concurrent.futures
from unittest.mock import Mock

from utils.asyncio_executor import (
    DEFAULT_EXECUTOR_THREAD_PREFIX,
    configure_default_executor,
    resolve_default_executor_max_workers,
)


def test_default_executor_workers_have_low_end_floor():
    assert resolve_default_executor_max_workers(1) == 16
    assert resolve_default_executor_max_workers(4) == 16
    assert resolve_default_executor_max_workers(11) == 16
    assert resolve_default_executor_max_workers(12) == 16


def test_default_executor_workers_fall_back_when_cpu_count_is_unknown(monkeypatch):
    monkeypatch.setattr("utils.asyncio_executor.os.cpu_count", lambda: None)
    assert resolve_default_executor_max_workers(None) == 16


def test_default_executor_workers_follow_python_default_in_middle():
    assert resolve_default_executor_max_workers(20) == 24


def test_default_executor_workers_are_capped():
    assert resolve_default_executor_max_workers(27) == 31
    assert resolve_default_executor_max_workers(28) == 32
    assert resolve_default_executor_max_workers(128) == 32


def test_configure_default_executor_installs_named_thread_pool(monkeypatch):
    monkeypatch.setattr("utils.asyncio_executor.os.cpu_count", lambda: 4)
    loop = Mock()

    max_workers = configure_default_executor(loop)

    assert max_workers == 16
    loop.set_default_executor.assert_called_once()
    executor = loop.set_default_executor.call_args.args[0]
    try:
        assert isinstance(executor, concurrent.futures.ThreadPoolExecutor)
        assert executor._max_workers == 16
        assert executor._thread_name_prefix == DEFAULT_EXECUTOR_THREAD_PREFIX
    finally:
        executor.shutdown(wait=False)


async def test_thread_wait_interrupted_by_a_foreign_exception_still_raises_the_cancellation(monkeypatch):
    import asyncio
    import threading

    import pytest

    from utils import asyncio_executor

    entered, release = threading.Event(), threading.Event()
    real_shield = asyncio.shield
    calls = []

    class _Interrupt(BaseException):
        pass

    def shield(awaitable):
        calls.append(awaitable)
        if len(calls) == 2:
            # An external exception interrupts the wait (e.g. GeneratorExit during shutdown): the thread has not finished writing yet.
            raise _Interrupt()
        return real_shield(awaitable)

    def work():
        entered.set()
        release.wait(5)

    monkeypatch.setattr(asyncio_executor.asyncio, "shield", shield)
    task = asyncio.ensure_future(asyncio_executor.to_thread_through_cancellation(work))
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        task.cancel()
        # Propagate the original cancellation, without masking it with InvalidStateError from reading an unfinished thread's result.
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        release.set()


async def test_to_thread_through_cancellation_anyio_cancel_scope_does_not_spin(monkeypatch):
    """Waiting for a worker under a cancelled AnyIO scope must block once without spinning."""
    import asyncio
    import contextlib
    import threading

    import anyio

    from utils import asyncio_executor

    started, release, finished = threading.Event(), threading.Event(), threading.Event()
    group_ready = asyncio.Event()
    real_shield = asyncio.shield
    shield_calls = 0
    cancelled_seen = False
    finished_before_cancel = False
    cancel_scope = None
    group_cancelling_after_exit = None

    def counting_shield(awaitable):
        nonlocal shield_calls
        shield_calls += 1
        return real_shield(awaitable)

    def work():
        started.set()
        assert release.wait(5)
        finished.set()

    async def runner():
        nonlocal cancelled_seen, finished_before_cancel
        try:
            await asyncio_executor.to_thread_through_cancellation(work)
        except asyncio.CancelledError:
            cancelled_seen = True
            finished_before_cancel = finished.is_set()
            raise

    async def run_group():
        nonlocal cancel_scope, group_cancelling_after_exit
        async with anyio.create_task_group() as tg:
            cancel_scope = tg.cancel_scope
            tg.start_soon(runner)
            group_ready.set()
        group_cancelling_after_exit = asyncio.current_task().cancelling()

    monkeypatch.setattr(asyncio_executor.asyncio, "shield", counting_shield)
    group_task = asyncio.create_task(run_group())
    try:
        await group_ready.wait()
        assert await asyncio.to_thread(started.wait, 5)
        cancel_scope.cancel()
        # Pump many event-loop turns from outside the cancelled task group while the worker
        # stays blocked: an unshielded loop would re-deliver CancelledError on every turn.
        for _ in range(50):
            await asyncio.sleep(0)
        assert not group_task.done()
        assert not finished.is_set()
        assert not cancelled_seen
        assert shield_calls == 2
        release.set()
        await group_task
    finally:
        release.set()
        if not group_task.done():
            group_task.cancel()
            with contextlib.suppress(BaseException):
                await group_task

    assert cancel_scope.cancelled_caught is True
    assert finished.is_set()
    assert cancelled_seen is True
    assert finished_before_cancel is True
    assert shield_calls == 2
    assert group_cancelling_after_exit == 0


async def test_to_thread_through_cancellation_already_cancelled_anyio_scope_does_not_spin(monkeypatch):
    """Cleanup calls made inside an already-cancelled AnyIO scope must wait once and re-raise."""
    import asyncio
    import contextlib
    import threading

    import anyio

    from utils import asyncio_executor

    started, release, finished = threading.Event(), threading.Event(), threading.Event()
    real_shield = asyncio.shield
    shield_calls = 0
    cancelled_seen = False
    finished_before_cancel = False

    def counting_shield(awaitable):
        nonlocal shield_calls
        shield_calls += 1
        return real_shield(awaitable)

    def work():
        started.set()
        assert release.wait(5)
        finished.set()

    async def drive_worker_release():
        try:
            assert await asyncio.to_thread(started.wait, 5)
            for _ in range(50):
                await asyncio.sleep(0)
            assert not finished.is_set()
            assert not cancelled_seen
            assert shield_calls == 2
        finally:
            release.set()

    monkeypatch.setattr(asyncio_executor.asyncio, "shield", counting_shield)
    driver = asyncio.create_task(drive_worker_release())
    try:
        with anyio.CancelScope() as scope:
            scope.cancel()
            try:
                await asyncio_executor.to_thread_through_cancellation(work)
            except asyncio.CancelledError:
                cancelled_seen = True
                finished_before_cancel = finished.is_set()
                raise
        await driver
    finally:
        release.set()
        if not driver.done():
            driver.cancel()
            with contextlib.suppress(BaseException):
                await driver

    assert scope.cancelled_caught is True
    assert finished.is_set()
    assert cancelled_seen is True
    assert finished_before_cancel is True
    assert shield_calls == 2
    assert asyncio.current_task().cancelling() == 0


async def test_to_thread_through_cancellation_preserves_asyncio_timeout_and_anyio_fallback(monkeypatch):
    """Shielding must preserve native asyncio.timeout semantics and fall back if anyio is unavailable."""
    import asyncio
    import contextlib
    import threading

    import anyio
    import pytest

    from utils import asyncio_executor

    # 1. Native asyncio.timeout must still translate cancellation into TimeoutError after worker finishes.
    started_t, release_t, finished_t = threading.Event(), threading.Event(), threading.Event()

    def timeout_work():
        started_t.set()
        assert release_t.wait(5)
        finished_t.set()

    loop = asyncio.get_running_loop()

    async def run_with_timeout():
        async with asyncio.timeout(None) as cm:
            async def trigger_timeout():
                try:
                    assert await asyncio.to_thread(started_t.wait, 5)
                    cm.reschedule(loop.time())
                    for _ in range(10):
                        await asyncio.sleep(0)
                    assert not finished_t.is_set()
                finally:
                    release_t.set()

            trigger = asyncio.create_task(trigger_timeout())
            try:
                await asyncio_executor.to_thread_through_cancellation(timeout_work)
            finally:
                release_t.set()
                if not trigger.done():
                    trigger.cancel()
                with contextlib.suppress(BaseException):
                    await trigger

    with pytest.raises(TimeoutError):
        await run_with_timeout()
    assert finished_t.is_set()

    # 2. Safe fallback when anyio is absent or CancelScope cannot attach to the loop.
    for patch_target in ("missing_anyio", "no_event_loop"):
        started_f, release_f, finished_f = threading.Event(), threading.Event(), threading.Event()

        def fallback_work(s=started_f, r=release_f, f=finished_f):
            s.set()
            assert r.wait(5)
            f.set()

        with monkeypatch.context() as mp:
            if patch_target == "missing_anyio":
                mp.setattr(asyncio_executor, "anyio", None)
            else:
                def _raise_no_loop(*_args, **_kwargs):
                    raise anyio.NoEventLoopError("no loop")

                mp.setattr(asyncio_executor.anyio, "CancelScope", _raise_no_loop)

            task = asyncio.create_task(asyncio_executor.to_thread_through_cancellation(fallback_work))
            try:
                assert await asyncio.to_thread(started_f.wait, 5)
                task.cancel()
                await asyncio.sleep(0)
                task.cancel()
                await asyncio.sleep(0)
                assert not task.done()
                release_f.set()
                with pytest.raises(asyncio.CancelledError):
                    await task
            finally:
                release_f.set()
                if not task.done():
                    task.cancel()
                    with contextlib.suppress(BaseException):
                        await task

        assert finished_f.is_set()
