"""Poll for a condition without charging the wait for a frozen machine.

A wall-clock deadline (``time.monotonic() < deadline``, ``asyncio.timeout``)
also runs while nothing in the process does. A CI runner can stall every
process for seconds; when this one wakes up, the deadline has passed before
the tasks or threads that were about to meet the condition had a single turn,
and the wait fails although nothing was wrong. Here each round of polling is
charged for at most ``_ROUND_CHARGE_CAP_S``, so a stall uses up one round, not
the whole wait. On a machine that keeps running, a condition that is never met
still fails after about the given time.

This is for waits that end as soon as something has happened. A window that is
itself being measured ("nothing may happen for 0.3 s") needs the real clock.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable

_POLL_S = 0.002
_ROUND_CHARGE_CAP_S = 0.1

# Bound here: some tests replace ``asyncio.sleep`` for the code they test.
_sleep = asyncio.sleep


class WaitBudget:
    """Time left for a polling loop. Ask ``spent()`` once a round.

    Keep a round within ``_ROUND_CHARGE_CAP_S``: a longer one is charged for no
    more than that, so the loop would go on past the time it was given.
    """

    def __init__(self, seconds: float) -> None:
        self._left = seconds
        self._last = time.monotonic()

    def spent(self) -> bool:
        now = time.monotonic()
        self._left -= min(now - self._last, _ROUND_CHARGE_CAP_S)
        self._last = now
        return self._left <= 0


async def wait_until(predicate: Callable[[], object], timeout: float = 5.0, *, poll: float = _POLL_S) -> None:
    """Return once ``predicate()`` is true.

    ``poll=0`` looks again on every turn of the event loop, for a state that
    may be gone a moment later.
    """
    budget = WaitBudget(timeout)
    while not predicate():
        if budget.spent():
            raise AssertionError("condition not reached")
        await _sleep(poll)


async def wait_finished(task: asyncio.Future, timeout: float = 5.0, *, poll: float = _POLL_S) -> object:
    """Wait for a task to end, then return its result or raise its exception.

    ``asyncio.wait_for(task, 2)`` with the stall protection above: its timer and
    the turns the task still needs come due together after a stall, and the
    timer wins. Like ``wait_for`` it cancels the task when time is up, but does
    not wait for it to end.
    """
    try:
        await wait_until(task.done, timeout, poll=poll)
    finally:
        task.cancel()  # Does nothing to a task that has ended.
    return task.result()
