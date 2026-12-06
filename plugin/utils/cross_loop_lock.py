"""Stdlib-only FIFO async lock safe across multiple event loops and threads."""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Callable
import threading
import time
from types import TracebackType


class _Waiter:
    __slots__ = ("loop", "future", "state")

    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        self.loop = loop
        self.future: asyncio.Future[None] = loop.create_future()
        self.state = "waiting"


def _default_timeout_error() -> BaseException:
    return TimeoutError("timed out waiting for cross-loop lock")


class CrossLoopLock:
    """A FIFO async lock whose waiters may sit on different event loops.

    Unlike ``asyncio.Lock``, which binds to a single event loop and is not
    thread-safe, ``CrossLoopLock`` guards its waiter queue with a
    ``threading.Lock`` and hands ownership directly to the next live waiter by
    scheduling completion onto that waiter's own event loop. Waiters never
    occupy an executor thread.
    """

    def __init__(
        self,
        *,
        timeout_error_factory: Callable[[], BaseException] | None = None,
    ) -> None:
        self._state_lock = threading.Lock()
        self._held = False
        self._waiters: deque[_Waiter] = deque()
        self._timeout_error_factory: Callable[[], BaseException] = (
            timeout_error_factory
            if timeout_error_factory is not None
            else _default_timeout_error
        )

    def locked(self) -> bool:
        """Return True if the lock is currently held."""
        with self._state_lock:
            return self._held

    async def acquire(
        self,
        *,
        timeout: float | None = None,
        deadline: float | None = None,
        timeout_error_factory: Callable[[], BaseException] | None = None,
    ) -> None:
        """Acquire the lock in FIFO order.

        At most one of ``timeout`` (relative seconds) or ``deadline`` (absolute
        ``time.monotonic()`` timestamp) may be supplied. When uncontended, the
        lock is acquired immediately even if ``timeout == 0`` or ``deadline``
        has already passed. On timeout, the error built by
        ``timeout_error_factory`` (falling back to the instance default, which
        raises ``TimeoutError``) is raised without holding the lock.
        """
        if timeout is not None and deadline is not None:
            raise ValueError("specify at most one of 'timeout' and 'deadline'")

        loop = asyncio.get_running_loop()
        with self._state_lock:
            if not self._held:
                self._held = True
                return
            waiter = _Waiter(loop)
            self._waiters.append(waiter)

        try:
            if deadline is not None:
                remaining: float | None = deadline - time.monotonic()
            elif timeout is not None:
                remaining = float(timeout)
            else:
                remaining = None

            if remaining is None:
                await waiter.future
            else:
                if remaining <= 0:
                    raise TimeoutError
                await asyncio.wait_for(asyncio.shield(waiter.future), remaining)
        except TimeoutError:
            self._abandon_waiter(waiter)
            factory = (
                timeout_error_factory
                if timeout_error_factory is not None
                else self._timeout_error_factory
            )
            raise factory() from None
        except BaseException:
            self._abandon_waiter(waiter)
            raise

        with self._state_lock:
            if waiter.state != "granted":  # pragma: no cover - invariant
                raise RuntimeError("cross-loop lock waiter lost its grant")
            waiter.state = "acquired"

    def release(self) -> None:
        """Release the lock and hand ownership to the next live FIFO waiter."""
        with self._state_lock:
            if not self._held:
                raise RuntimeError("cross-loop lock is not held")
            wake = self._handoff_locked()
        self._schedule_wake(wake)

    async def __aenter__(self) -> CrossLoopLock:
        await self.acquire()
        return self

    async def __aexit__(
        self,
        _exc_type: type[BaseException] | None,
        _exc: BaseException | None,
        _tb: TracebackType | None,
    ) -> None:
        self.release()

    def _abandon_waiter(self, waiter: _Waiter) -> None:
        wake: _Waiter | None = None
        with self._state_lock:
            if waiter.state == "waiting":
                waiter.state = "cancelled"
                try:
                    self._waiters.remove(waiter)
                except ValueError:
                    pass
            elif waiter.state == "granted":
                # Ownership arrived while we were cancelled or timed out; pass
                # it on to the next waiter so the lock is never stranded.
                waiter.state = "cancelled"
                wake = self._handoff_locked()
        self._schedule_wake(wake)

    def _handoff_locked(self) -> _Waiter | None:
        while self._waiters:
            waiter = self._waiters.popleft()
            if (
                waiter.state != "waiting"
                or waiter.future.cancelled()
                or waiter.loop.is_closed()
            ):
                waiter.state = "cancelled"
                continue
            waiter.state = "granted"
            return waiter
        self._held = False
        return None

    def _schedule_wake(self, waiter: _Waiter | None) -> None:
        while waiter is not None:
            try:
                waiter.loop.call_soon_threadsafe(self._finish_wake, waiter)
                return
            except RuntimeError:
                with self._state_lock:
                    if waiter.state != "granted":
                        return
                    waiter.state = "cancelled"
                    waiter = self._handoff_locked()

    def _finish_wake(self, waiter: _Waiter) -> None:
        wake: _Waiter | None = None
        with self._state_lock:
            if waiter.state != "granted":
                return
            if waiter.future.cancelled() or waiter.loop.is_closed():
                waiter.state = "cancelled"
                wake = self._handoff_locked()
            else:
                waiter.future.set_result(None)
        self._schedule_wake(wake)


__all__ = ["CrossLoopLock"]
