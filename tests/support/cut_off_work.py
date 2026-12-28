"""Work for a test that wants to see a time limit cut something off.

``asyncio.sleep(1)`` under a limit of 0.05 s is a race between two clocks, and a
CI machine that stands still for seconds lets the sleep win: it runs on the wall
clock and is over when the machine wakes up, while the limit still has a round
to go (tests/support/stall_free_timeouts.py). The work then ends by itself and
the limit the test is about is never seen. Work that waits for something only the
limit or the test can bring has no such race.

In a thread use a ``threading.Event`` the test sets in its ``finally``.
"""

from __future__ import annotations

import asyncio

# Only for a limit that no longer works: fail the test then. A test that hangs takes
# the whole worker with it on Windows, five minutes later (see pytest.ini).
_LIMIT_IS_BROKEN_S = 60.0


async def until_cut_off() -> None:
    """Never end by itself; whoever set the limit has to cancel this."""
    try:
        async with asyncio.timeout(_LIMIT_IS_BROKEN_S):
            await asyncio.Event().wait()
    except TimeoutError:
        raise AssertionError("nothing cut this off: the time limit the test is about did not work") from None
