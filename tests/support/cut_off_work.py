"""Work for a test that wants to see a time limit cut something off.

``asyncio.sleep(1)`` under a limit of 0.05 s is a race between two clocks, and a
CI machine that stands still for seconds lets the sleep win: it runs on the wall
clock and is over when the machine wakes up, while the limit still has a round
to go (tests/support/stall_free_timeouts.py). The work then ends by itself and
the limit the test is about is never seen. Work that waits for something only the
limit or the test can bring has no such race.

Both waits here fail the test when that never comes, because the limit no longer
works. They do it with ``pytest.fail``, which ``except Exception`` in the product
does not catch: an ordinary error would often pass for the failure the test
expects of a limit. And they do it soon: a test that hangs takes the whole worker
with it on Windows, five minutes later (see pytest.ini).

In a thread use a ``threading.Event`` the test sets in its ``finally``.
"""

from __future__ import annotations

import asyncio

import pytest

_LIMIT_IS_BROKEN_S = 30.0


async def until_cut_off() -> None:
    """Never end by itself; whoever set the limit has to cancel this."""
    await until_let_go(asyncio.Event())


async def until_let_go(let_go: asyncio.Event) -> None:
    """For work that goes on after its limit: end once the test, which saw the limit, sets ``let_go``."""
    try:
        async with asyncio.timeout(_LIMIT_IS_BROKEN_S):
            await let_go.wait()
    except TimeoutError:
        pytest.fail("this was neither cut off nor let go: the time limit the test is about did not work")
