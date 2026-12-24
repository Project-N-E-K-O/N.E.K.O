"""Wait for a condition on the event loop without charging it for a frozen machine.

A wall-clock deadline (``time.monotonic() < deadline``, ``asyncio.timeout``)
also runs while nothing in the process does. A CI runner can stall every
process for seconds; when the loop wakes up, the deadline has passed before
the tasks that were about to meet the condition had a single turn, and the
wait fails although nothing was wrong. Here each poll is charged for at most
``_POLL_CHARGE_CAP_S``, so a stall uses up one poll, not the whole wait. On a
machine that keeps running, a condition that is never met still fails after
about ``timeout`` seconds.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable

_POLL_S = 0.002
_POLL_CHARGE_CAP_S = 0.1


async def wait_until(predicate: Callable[[], object], timeout: float = 2.0) -> None:
    left = timeout
    while not predicate():
        if left <= 0:
            raise AssertionError("condition not reached")
        began = time.monotonic()
        await asyncio.sleep(_POLL_S)
        left -= min(time.monotonic() - began, _POLL_CHARGE_CAP_S)
