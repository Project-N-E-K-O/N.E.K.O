"""The shared event-loop wait survives a frozen machine and still gives up."""

import asyncio
import time

import pytest

from tests.support.loop_waits import wait_until

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


async def test_a_frozen_loop_does_not_spend_the_whole_wait():
    met = []

    def freeze():
        time.sleep(0.4)  # Longer than the wait below: nothing in the process runs.

    async def freeze_then_finish():
        freeze()
        for _ in range(5):
            await asyncio.sleep(0)
        met.append(True)

    task = asyncio.create_task(freeze_then_finish())
    await wait_until(lambda: met, timeout=0.3)
    await task


async def test_a_condition_never_met_still_fails():
    with pytest.raises(AssertionError, match="condition not reached"):
        await wait_until(lambda: False, timeout=0.05)
