"""The shared polling waits survive a frozen machine and still give up."""

import asyncio
import threading
import time

import pytest

from tests.support.loop_waits import WaitBudget, wait_finished, wait_until

pytestmark = pytest.mark.unit


@pytest.mark.asyncio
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


@pytest.mark.asyncio
async def test_a_frozen_loop_does_not_time_out_a_task_that_only_needs_its_turns():
    def freeze():
        time.sleep(0.4)  # Longer than the wait below: nothing in the process runs.

    async def work():
        freeze()
        for _ in range(5):
            await asyncio.sleep(0)
        return "done"

    assert await wait_finished(asyncio.create_task(work()), timeout=0.3) == "done"


@pytest.mark.asyncio
async def test_waiting_for_a_task_raises_what_the_task_raised():
    async def fail():
        raise ValueError("from the task")

    with pytest.raises(ValueError, match="from the task"):
        await wait_finished(asyncio.create_task(fail()), timeout=1)


@pytest.mark.asyncio
async def test_a_task_that_never_ends_fails_the_wait_and_is_cancelled():
    task = asyncio.create_task(asyncio.Event().wait())
    with pytest.raises(AssertionError, match="condition not reached"):
        await wait_finished(task, timeout=0.05)
    # What is left for a caller's cleanup ends on its own.
    await asyncio.gather(task, return_exceptions=True)
    assert task.cancelled()


@pytest.mark.asyncio
@pytest.mark.parametrize("poll", [0, 0.002])
async def test_a_condition_never_met_still_fails(poll):
    with pytest.raises(AssertionError, match="condition not reached"):
        await wait_until(lambda: False, timeout=0.05, poll=poll)


@pytest.mark.asyncio
async def test_a_wait_does_not_use_a_replaced_sleep(monkeypatch):
    async def never(_seconds):
        await asyncio.Event().wait()

    met = []
    asyncio.get_running_loop().call_later(0.02, met.append, True)
    monkeypatch.setattr(asyncio, "sleep", never)
    await wait_until(lambda: met)


def test_a_frozen_round_of_a_thread_poll_is_charged_as_one_round():
    met = threading.Event()
    budget = WaitBudget(0.3)
    time.sleep(0.4)  # A stall: by the wall clock the wait is over already.
    threading.Timer(0.02, met.set).start()
    while not met.is_set():
        assert not budget.spent()
        time.sleep(0.005)


def test_a_budget_runs_out_in_about_the_time_it_was_given():
    budget = WaitBudget(0.15)
    began = time.monotonic()
    while not budget.spent():
        time.sleep(0.005)
    assert 0.1 <= time.monotonic() - began
