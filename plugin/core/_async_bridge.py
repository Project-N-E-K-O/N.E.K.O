"""Thread-to-asyncio bridge event for plugin downlink readiness.

Provides ``AsyncBridgeEvent``, a ``threading.Event`` subclass that coroutines
can await without timer polling while preserving ``is_set()`` / ``wait()`` /
``set()`` / ``clear()`` semantics for synchronous callers.
"""
from __future__ import annotations

import asyncio
import threading


def _notify(loop: asyncio.AbstractEventLoop, event: asyncio.Event) -> None:
    try:
        loop.call_soon_threadsafe(event.set)
    except RuntimeError:
        # The loop is closed; nobody is left to wake.
        pass


class AsyncBridgeEvent(threading.Event):
    """A ``threading.Event`` that coroutines can also await without polling.

    ``set()`` may be called from any thread; every waiting coroutine is woken on its
    own loop. Plain ``is_set()`` / ``wait()`` / ``clear()`` behave as before.
    """

    def __init__(self) -> None:
        super().__init__()
        self._bridge_lock = threading.Lock()
        self._bridge_waiters: set[tuple[asyncio.AbstractEventLoop, asyncio.Event]] = set()

    def set(self) -> None:
        super().set()
        with self._bridge_lock:
            waiters = list(self._bridge_waiters)
        for loop, event in waiters:
            _notify(loop, event)

    async def wait_async(self, timeout: float) -> bool:
        """Wait up to ``timeout`` seconds for the flag; returns whether it was set."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(0.0, timeout)
        while not self.is_set():
            remaining = deadline - loop.time()
            if remaining <= 0:
                return self.is_set()
            wake = asyncio.Event()
            waiter = (loop, wake)
            with self._bridge_lock:
                self._bridge_waiters.add(waiter)
            try:
                # Re-check after registering so a set() in between is not missed.
                if self.is_set():
                    return True
                try:
                    async with asyncio.timeout(remaining):
                        await wake.wait()
                except TimeoutError:
                    # Out of time for this round; the loop re-checks the flag and budget.
                    pass
            finally:
                with self._bridge_lock:
                    self._bridge_waiters.discard(waiter)
            if wake.is_set():
                # set() fired for us, even if the flag was cleared again since.
                return True
        return True
