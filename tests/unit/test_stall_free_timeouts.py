"""The suite's asyncio time limits survive a frozen machine and are otherwise the standard library's.

Time in these tests is virtual: an idle loop moves its clock to the next timer
instead of waiting for it, and a freeze moves it further. So nothing sleeps, the
figures are exact, and a CI machine that stalls cannot turn them red.
"""

import asyncio
import contextlib
import contextvars

import pytest

from tests.support import stall_free_timeouts
from tests.support.stall_free_timeouts import ROUND_CHARGE_CAP_S, ROUND_S

tasks, timeouts = asyncio.tasks, asyncio.timeouts

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


@pytest.fixture
async def clock(monkeypatch):
    """The running loop's clock. ``late`` is how much too late the machine wakes up for a timer."""
    loop = asyncio.get_running_loop()
    selector = loop._selector
    select = selector.select

    class Clock:
        now = 1000.0  # Not the loop's own: what floats round to would depend on how long the machine is up.
        late = 0.0

        def freeze(self, seconds: float) -> None:
            self.now += seconds

    clock = Clock()

    def skip_the_wait(timeout=None):
        if not timeout:
            return select(timeout)
        clock.now += timeout + clock.late
        return select(0)

    monkeypatch.setattr(loop, "time", lambda: clock.now)
    monkeypatch.setattr(selector, "select", skip_the_wait)
    return clock


@pytest.fixture
def timers(monkeypatch):
    """Every timer the running loop is asked for."""
    asked = []

    def watch():
        loop = asyncio.get_running_loop()
        call_at = loop.call_at

        def spy(when, callback, *args, **kwargs):
            asked.append(call_at(when, callback, *args, **kwargs))
            return asked[-1]

        monkeypatch.setattr(loop, "call_at", spy)
        return asked

    return watch


async def turns(count: int = 5) -> str:
    for _ in range(count):
        await asyncio.sleep(0)
    return "done"


async def in_wait_for(work, seconds):
    return await asyncio.wait_for(work, seconds)


async def in_timeout(work, seconds):
    async with asyncio.timeout(seconds):
        return await work


async def in_timeout_at(work, seconds):
    async with asyncio.timeout_at(asyncio.get_running_loop().time() + seconds):
        return await work


async def in_wait(work, seconds):
    task = asyncio.ensure_future(work)
    done, _ = await asyncio.wait({task}, timeout=seconds)
    if not done:
        task.cancel()
        raise TimeoutError
    return task.result()


every_limit = pytest.mark.parametrize("limited", [in_wait_for, in_timeout, in_timeout_at, in_wait])


# ── a frozen machine ─────────────────────────────────────────────────────────


@every_limit
# 0.05: the freeze alone is charged more than the whole limit. 2: the usual one.
@pytest.mark.parametrize("seconds", [0.05, 2])
async def test_a_freeze_does_not_time_out_what_only_needs_its_turns(clock, limited, seconds):
    async def work():
        await asyncio.sleep(0)
        clock.freeze(10)
        return await turns()

    assert await limited(work(), seconds) == "done"


@every_limit
async def test_a_freeze_in_the_last_round_leaves_one_more(clock, limited):
    async def work():
        await asyncio.sleep(ROUND_S * 2.5)
        clock.freeze(10)
        return await turns()

    assert await limited(work(), ROUND_S * 3) == "done"


@every_limit
# How much of the limit the freeze leaves after its charge: just nothing, 1 ms, a part of a round, just nothing again.
@pytest.mark.parametrize("seconds, before", [(0.25, 0), (0.251, 0), (2, 1.7), (2, 1.8)])
async def test_a_freeze_leaves_a_whole_round_however_little_of_the_limit_is_left(clock, limited, seconds, before):
    async def work():
        await asyncio.sleep(before)
        clock.freeze(10)
        await asyncio.sleep(ROUND_S * 0.7)
        return await turns()

    assert await limited(work(), seconds) == "done"


@every_limit
@pytest.mark.parametrize("freezes", [1, 3])
async def test_a_freeze_is_charged_for_one_capped_round_and_no_less(clock, limited, freezes):
    async def work():
        for _ in range(freezes):
            clock.freeze(10)
            await asyncio.sleep(ROUND_S / 2)
        await asyncio.Event().wait()

    began = clock.now
    with pytest.raises(TimeoutError):
        await limited(work(), 2)
    left = 2 - ROUND_CHARGE_CAP_S * freezes
    # The cap covers what else happened in the frozen round, which is shorter than ROUND_S.
    assert left - 1e-6 <= clock.now - began - 10 * freezes <= left + ROUND_S * freezes


async def test_a_loop_that_is_blocked_in_every_round_still_runs_into_its_limit(clock):
    async def work():
        # Eight rounds at the cap and one more, each of them a turn or two of the loop.
        for _ in range(30):
            clock.freeze(1)
            await asyncio.sleep(0)

    with pytest.raises(TimeoutError):
        await asyncio.wait_for(work(), 2)


# ── a machine that keeps running ─────────────────────────────────────────────


@every_limit
@pytest.mark.parametrize("late", [0, 0.016])
@pytest.mark.parametrize("seconds", [0.05, 0.1, 0.35, 2, 30])
async def test_a_limit_is_up_at_the_same_moment_as_in_the_standard_library(
    clock, limited, seconds, late, monkeypatch,
):
    clock.late = late

    async def took():
        began = clock.now
        with pytest.raises(TimeoutError):
            await limited(asyncio.Event().wait(), seconds)
        return clock.now - began

    here = await took()
    with stall_free_timeouts.wall_clock_timeouts():
        by_the_wall_clock = await took()
    with monkeypatch.context() as stock:
        for owner, name, function in stall_free_timeouts._STDLIB:
            stock.setattr(owner, name, function)
        there = await took()
    assert by_the_wall_clock == pytest.approx(there, abs=1e-6) and there == pytest.approx(seconds + late, abs=1e-6)
    # Late rounds do not add up: the last one ends as late as the single timer does, or on time.
    assert seconds - 1e-6 <= here <= there + 1e-6


@every_limit
async def test_work_that_comes_after_the_limit_does_not_slip_in_when_a_round_wakes_up_late(clock, limited):
    clock.late = 0.07  # The second round is due at 0.27 and wakes up at 0.34: past the limit, under the cap.
    with pytest.raises(TimeoutError):
        await limited(asyncio.sleep(0.33, "too late"), 0.3)


@every_limit
async def test_a_wait_over_in_its_first_round_leaves_no_timer(timers, limited):
    asked = timers()
    assert await limited(turns(), 60) == "done"
    # asyncio.timeout sets the standard library's own timer and swaps it for the round's in the same step.
    assert 1 <= len(asked) <= 2 and all(timer.cancelled() for timer in asked)


async def test_no_timer_is_left_behind_by_a_wait_that_took_several_rounds(clock, timers):
    asked = timers()
    assert await asyncio.wait_for(asyncio.sleep(ROUND_S * 2.5, "done"), 60) == "done"
    assert len(asked) == 4  # Three rounds and the sleep.
    assert [timer.cancelled() for timer in asked if timer.when() > clock.now] == [True]


# ── what else wait_for does ──────────────────────────────────────────────────


async def test_wait_for_cancels_what_it_gave_up_on_and_waits_for_it_to_clean_up(clock):
    cleaned = []

    async def work():
        try:
            await asyncio.Event().wait()
        finally:
            await turns()
            cleaned.append(True)

    with pytest.raises(TimeoutError) as caught:
        await asyncio.wait_for(work(), 0.02)
    assert cleaned and isinstance(caught.value.__cause__, asyncio.CancelledError)


async def test_wait_for_hands_on_what_the_cancelled_work_ended_with(clock):
    async def answer():
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.Event().wait()
        return "late"

    async def fail():
        try:
            await asyncio.Event().wait()
        finally:
            raise ValueError("while cleaning up")

    assert await asyncio.wait_for(answer(), 0.02) == "late"
    with pytest.raises(ValueError, match="while cleaning up"):
        await asyncio.wait_for(fail(), 0.02)


async def test_wait_for_wraps_a_coroutine_in_a_task_of_its_own():
    inside = contextvars.ContextVar("inside", default="outside")

    async def work():
        inside.set("inside")
        return asyncio.current_task()

    assert await asyncio.wait_for(work(), 5) is not asyncio.current_task()
    assert inside.get() == "outside"


@pytest.mark.parametrize("limited", [in_wait_for, in_timeout, in_timeout_at])
async def test_cancelling_the_waiting_task_cancels_the_work_and_is_not_a_timeout(limited):
    started, ended = asyncio.Event(), []

    async def work():
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            ended.append(True)

    waiting = asyncio.create_task(limited(work(), 60))
    await started.wait()
    waiting.cancel("by the test")
    with pytest.raises(asyncio.CancelledError):
        await waiting
    assert ended


async def test_a_cancel_that_meets_a_finished_work_returns_its_result():
    # The standard library's own rule: the result is not lost to a cancel in the same turn.
    work = asyncio.get_running_loop().create_future()
    waiting = asyncio.create_task(asyncio.wait_for(work, 60))
    await asyncio.sleep(0)
    work.set_result("done")
    waiting.cancel()
    assert await waiting == "done"


@pytest.mark.parametrize("seconds", [0, -1])
async def test_no_time_at_all_takes_what_is_ready_and_starts_nothing(seconds):
    ready = asyncio.get_running_loop().create_future()
    ready.set_result("ready")
    assert await asyncio.wait_for(ready, seconds) == "ready"

    ran = []

    async def work():
        ran.append(True)

    with pytest.raises(TimeoutError):
        await asyncio.wait_for(work(), seconds)
    assert not ran
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(seconds):
            await asyncio.Event().wait()


async def test_no_limit_waits_in_the_same_task_and_sets_no_timer(timers):
    async def work():
        await turns()
        return asyncio.current_task()

    asked = timers()
    assert await asyncio.wait_for(work(), None) is asyncio.current_task()
    async with asyncio.timeout(None) as limit:
        await turns()
    assert limit.when() is None and not asked


# ── what else timeout does ───────────────────────────────────────────────────


async def test_when_is_the_deadline_asked_for_even_after_a_freeze(clock):
    asked = clock.now + 1
    async with asyncio.timeout(1) as limit:
        assert isinstance(limit, asyncio.Timeout) and limit.when() == asked
        clock.freeze(10)
        await asyncio.sleep(ROUND_S * 1.5)
        assert limit.when() == asked and not limit.expired()
    assert not limit.expired()


async def test_a_limit_can_be_moved(clock):
    began = clock.now
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(60) as limit:
            await asyncio.sleep(1)
            limit.reschedule(clock.now + 2)
            await asyncio.Event().wait()
    assert limit.expired() and clock.now - began == pytest.approx(3, abs=1e-6)

    async with asyncio.timeout(1) as limit:
        limit.reschedule(None)
        await asyncio.sleep(5)
        limit.reschedule(clock.now + 60)
        await asyncio.sleep(5)
    assert not limit.expired()

    began = clock.now
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(60) as limit:
            limit.reschedule(clock.now)
            await asyncio.Event().wait()
    assert clock.now == began
    with pytest.raises(RuntimeError, match="Cannot change state of expired Timeout"):
        limit.reschedule(clock.now + 1)


async def test_of_two_nested_limits_the_shorter_one_is_up(clock):
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(60) as outer:
            async with asyncio.timeout(0.05) as inner:
                await asyncio.wait_for(asyncio.Event().wait(), 60)
    assert inner.expired() and not outer.expired()

    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.05) as outer:
            async with asyncio.timeout(60) as inner:
                await asyncio.wait_for(asyncio.Event().wait(), 60)
    assert outer.expired() and not inner.expired()

    async with asyncio.timeout(2):
        async with asyncio.timeout(1):
            clock.freeze(10)
            assert await asyncio.wait_for(turns(), 0.5) == "done"


async def test_wait_stops_waiting_without_cancelling(clock):
    never, quick = asyncio.ensure_future(asyncio.Event().wait()), asyncio.ensure_future(turns())
    try:
        assert await asyncio.wait({never, quick}, timeout=0.05) == ({quick}, {never})
        assert not never.cancelled() and not never.cancelling()
        assert await asyncio.wait({never}, timeout=0) == (set(), {never})
    finally:
        never.cancel()


# ── where it applies ─────────────────────────────────────────────────────────


@every_limit
@pytest.mark.usefixtures("wall_clock_timeouts")
async def test_a_test_can_ask_for_the_wall_clock(clock, limited):
    async def work():
        await asyncio.sleep(0)
        clock.freeze(10)
        await asyncio.Event().wait()

    began = clock.now
    with pytest.raises(TimeoutError):
        await limited(work(), 5)
    assert clock.now - began == pytest.approx(10, abs=1e-6)


async def test_the_wall_clock_can_be_asked_for_in_part_of_a_test(clock):
    # Bound early, as by ``from asyncio import timeout``: websockets does it whenever it is first used.
    timeout, wait_for = asyncio.timeout, asyncio.wait_for

    async def freeze():
        await asyncio.sleep(0)
        clock.freeze(10)
        await turns()

    async def survives():
        await wait_for(freeze(), 5)
        async with timeout(5):
            await freeze()

    async def is_up():
        with pytest.raises(TimeoutError):
            await wait_for(freeze(), 5)
        with pytest.raises(TimeoutError):
            async with timeout(5):
                await freeze()

    await survives()
    # Scopes of two tasks need not end in the order they began in.
    with contextlib.ExitStack() as first, contextlib.ExitStack() as second:
        first.enter_context(stall_free_timeouts.wall_clock_timeouts())
        second.enter_context(stall_free_timeouts.wall_clock_timeouts())
        await is_up()
        first.close()
        await is_up()
        second.close()
        await survives()


async def test_every_name_the_limits_go_by_is_replaced_in_this_process():
    here = asyncio.wait_for, tasks.wait_for, tasks._wait, asyncio.timeout, timeouts.timeout, asyncio.timeout_at
    assert {function.__module__ for function in (*here, timeouts.timeout_at)} == {stall_free_timeouts.__name__}
