"""The nekobox simulated clock and fast-forward, run in a child process.

Installing the clock replaces ``time.monotonic`` and the C-level wall clock
for the whole process, which ``tests/clock_guard.py`` forbids here; the
self-check program installs it in a process of its own and reports as JSON.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import json
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import pytest

from tests.process_isolation import child_process_env

REPO_ROOT = Path(__file__).resolve().parents[2]

pytest.importorskip("time_machine")


@pytest.fixture(scope="module")
def selfcheck(tmp_path_factory) -> dict:
    work_dir = tmp_path_factory.mktemp("nekobox_clock")
    completed = subprocess.run(
        [sys.executable, "-m", "tests.nekobox.clock.selfcheck", "--work-dir", str(work_dir / "work")],
        cwd=REPO_ROOT,
        env=child_process_env(work_dir / "runtime"),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )
    assert completed.returncode == 0, completed.stderr[-4000:]
    return json.loads(completed.stdout.strip().splitlines()[-1])


def test_wall_clock_starts_at_the_configured_time(selfcheck):
    assert selfcheck["start_error_seconds"] < 5.0


def test_monotonic_clock_is_replaced_without_a_jump_at_install(selfcheck):
    assert selfcheck["monotonic_is_patched"] is True
    assert selfcheck["monotonic_continuous"] is True


def test_a_jump_moves_time_forward_only(selfcheck):
    assert selfcheck["jumped_after_first_jump"] == pytest.approx(1000.0)
    assert selfcheck["negative_jump_refused"] is True


def test_fast_forward_reaches_the_target_on_both_clocks(selfcheck):
    assert selfcheck["advance"]["reached"] is True
    assert selfcheck["sim_elapsed"] == pytest.approx(3600.0, abs=5.0)
    assert selfcheck["loop_elapsed"] == pytest.approx(3600.0, abs=5.0)
    # An hour of simulated time must not take anything like an hour.
    assert selfcheck["real_elapsed"] < 60.0


def test_every_long_sleeper_wakes_as_often_as_in_real_time(selfcheck):
    assert selfcheck["every_40_count"] in (89, 90)
    assert selfcheck["every_300_count"] in (11, 12)
    # asyncio.wait_for(event.wait(), timeout=60) used as an interruptible sleep.
    assert selfcheck["timeouts_60_count"] in (59, 60)


def test_wake_ups_keep_their_simulated_spacing(selfcheck):
    gaps = selfcheck["every_40_gaps"]
    assert gaps, "the 40-second loop never woke twice"
    # Never early. Late only by the real time other work took: simulated time
    # keeps running at real speed, so a stalled machine stretches a gap. A
    # skipped wake-up would show up in the count above, not here.
    assert min(gaps) >= 39.9
    assert max(gaps) < 80.0
    assert selfcheck["every_40_first_offset"] >= 39.9


def test_with_the_lid_closed_time_goes_by_in_one_jump_and_every_sleeper_wakes_once(selfcheck):
    # Eight hours in one step: none of the loops runs in between, as on a laptop asleep ...
    assert selfcheck["lid"]["reached"] is True and selfcheck["lid"]["steps"] == 1
    assert selfcheck["lid_sim_elapsed"] == pytest.approx(8 * 3600.0, abs=5.0)
    # ... and when it opens, each sleeper that came due fires once (not 720 times), after the jump.
    assert selfcheck["lid_woken_once"] == [1, 1, 1]
    assert selfcheck["lid_woke_after_the_jump"] is True
    # Then they go on at their own pace: a 40-second loop wakes three times in the next 125 seconds.
    assert selfcheck["after_lid_every_40"] == 3


def test_short_pollers_are_swept_along_not_stepped_through(selfcheck):
    # A 0.5 s poller would run 7200 times in a real hour; here it only runs
    # when a step lands, so about once per step.
    assert selfcheck["polled"] <= selfcheck["advance"]["steps"] + 20
    # At most one step per wake-up of the stand-in loops: 360 (every 10 s) + 90
    # + 60 + 12 and the two one-off waits. Many coincide; none is a poller's.
    assert selfcheck["advance"]["steps"] <= 360 + 90 + 60 + 12 + 2


def test_no_jump_while_a_call_is_in_flight(selfcheck):
    # The stand-in "model call" waits 0.3 real seconds with the busy probe set.
    # Had the clock jumped meanwhile, its simulated duration would be minutes.
    assert len(selfcheck["in_flight"]) == 1
    assert 0.25 <= selfcheck["in_flight"][0] < 20.0


def test_no_jump_while_executor_work_is_in_flight(selfcheck):
    assert len(selfcheck["in_thread"]) == 1
    assert 0.15 <= selfcheck["in_thread"][0] < 20.0


def test_a_parked_blocking_reader_does_not_hold_fast_forward(selfcheck):
    parked = [job for job in selfcheck["executor_jobs"] if job["func"] == "Queue.get"]
    assert parked and all(job["parked"] for job in parked)
    assert selfcheck["quiet_after"] is True


def test_timers_are_tagged_with_who_scheduled_them(selfcheck):
    tags = set(selfcheck["tags"])
    assert "fakeproduct/loops.py:periodic|sleep|product" in tags
    assert "fakeproduct/loops.py:interruptible|timeout|product" in tags
    assert "fakeproduct/loops.py:poller|sleep|product" in tags


def test_only_long_product_timers_are_logged_as_wake_ups(selfcheck):
    wakes = selfcheck["wakes"]
    assert wakes["fakeproduct/loops.py:periodic"] in range(100, 104)  # 90 + 12
    assert wakes["fakeproduct/loops.py:interruptible"] in (59, 60)
    assert "fakeproduct/loops.py:poller" not in wakes


def test_file_times_map_to_the_simulated_time_of_the_write(selfcheck):
    assert selfcheck["raw_mtime_is_real"] is True
    assert selfcheck["mtime_early_error"] < 5.0
    assert selfcheck["mtime_late_error"] < 5.0


def test_a_sleep_of_exactly_the_threshold_is_stepped_to(selfcheck):
    # The loop under test steps to timers of 10 seconds and more; this one
    # sleeps exactly 10. An hour is 360 of them, ten simulated seconds apart.
    assert selfcheck["every_10_count"] in (359, 360)
    assert selfcheck["every_10_gaps"] == [10.0]
    assert selfcheck["wakes"]["fakeproduct/loops.py:at_threshold"] in (359, 360, 361)


def test_a_cancelled_executor_future_does_not_hide_the_running_thread(selfcheck):
    # Cancelling the future run_in_executor() returned does not stop the
    # thread. Fast-forward must go on waiting for it ...
    assert selfcheck["busy_while_a_cancelled_job_still_runs"] is True
    assert selfcheck["busy_after_the_cancelled_job_returned"] is False
    # ... but not for a job that was cancelled before any thread picked it up.
    assert selfcheck["jobs_after_a_queued_job_was_cancelled"] == []


class _WallClock:
    """The real monotonic clock, in the shape the loop asks its clock for."""

    monotonic = staticmethod(time.monotonic)
    real_monotonic = staticmethod(time.monotonic)


class _SlowStartExecutor:
    """Marks a job as running, then holds it at the door until released.

    That is the moment between a pool thread taking a job and the job's
    function being entered, stretched so that a test can stand in it.
    """

    def __init__(self) -> None:
        self.taken = threading.Event()
        self.release = threading.Event()

    def submit(self, fn, /, *args):
        future: concurrent.futures.Future = concurrent.futures.Future()

        def work() -> None:
            future.set_running_or_notify_cancel()
            self.taken.set()
            self.release.wait(10)
            try:
                future.set_result(fn(*args))
            except BaseException as exc:  # noqa: BLE001 - handed to whoever waits on the future
                future.set_exception(exc)

        threading.Thread(target=work, daemon=True).start()
        return future


def test_a_job_cancelled_while_its_thread_is_only_starting_stays_in_flight(tmp_path):
    # The pool has taken the job but the function has not been entered yet. A
    # cancel in that moment used to look like "never ran": the record was
    # dropped and the thread went on to run the function unseen.
    from tests.nekobox.clock.sim_loop import SimEventLoop

    loop = SimEventLoop(_WallClock(), repo_root=str(tmp_path))
    executor = _SlowStartExecutor()
    ran = threading.Event()

    async def scenario() -> tuple[bool, bool, bool, bool]:
        future = loop.run_in_executor(executor, ran.set)
        while not executor.taken.is_set():
            await asyncio.sleep(0.005)
        future.cancel()
        await asyncio.sleep(0.05)
        in_flight_at_the_door = loop._nb_executor_busy()
        ran_at_the_door = ran.is_set()
        executor.release.set()
        for _ in range(400):
            if not loop._nb_executor_busy():
                break
            await asyncio.sleep(0.005)
        return in_flight_at_the_door, ran_at_the_door, ran.is_set(), loop._nb_executor_busy()

    try:
        assert loop.run_until_complete(scenario()) == (True, False, True, False)
    finally:
        loop.close()


def test_the_default_executor_is_still_the_loops_own(tmp_path):
    # run_in_executor(None, ...) goes through the loop's default executor, also
    # one the product set itself, and closing the loop shuts it down.
    from tests.nekobox.clock.sim_loop import SimEventLoop

    loop = SimEventLoop(_WallClock(), repo_root=str(tmp_path))
    own = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="product-pool")

    async def scenario() -> tuple[str, str, bool]:
        first = await loop.run_in_executor(None, lambda: threading.current_thread().name)
        loop.set_default_executor(own)
        second = await asyncio.to_thread(lambda: threading.current_thread().name)
        await asyncio.sleep(0.05)
        return first, second, loop._nb_executor_busy()

    try:
        first, second, busy = loop.run_until_complete(scenario())
    finally:
        loop.close()
    assert first.startswith("asyncio") and second.startswith("product-pool") and busy is False
    with pytest.raises(RuntimeError):
        own.submit(print)  # shut down together with the loop


class _TickingClock:
    """A clock that never gives the same reading twice: each is a millisecond later."""

    def __init__(self) -> None:
        self._now = 1000.0

    def monotonic(self) -> float:
        self._now += 0.001
        return self._now

    real_monotonic = monotonic


def test_the_wake_threshold_is_judged_on_the_delay_asked_for(tmp_path):
    # call_later(30) becomes "at now + 30", and by the time the loop looks at
    # the clock again a little time has passed. Judged on what is left, a
    # 30 second timer would fall just under a 30 second threshold and
    # fast-forward would sail past it.
    from tests.nekobox.clock.sim_loop import SimEventLoop

    source = """
        def later(loop, delay):
            return loop.call_later(delay, print)

        def at(loop, delay):
            return loop.call_at(loop.time() + delay, print)
    """
    product: dict = {}
    # Compiled under a file name below the "repository root", the way the loop sees product code.
    exec(compile(textwrap.dedent(source), str(tmp_path / "memory" / "loops.py"), "exec"), product)  # noqa: S102
    loop = SimEventLoop(_TickingClock(), repo_root=str(tmp_path), wake_min_delay=30.0)
    try:
        product["later"](loop, 29.0)
        product["at"](loop, 29.0)
        assert loop.nb_next_wake() is None
        exact = product["later"](loop, 30.0)
        assert loop.nb_next_wake() == exact.when()
        exact.cancel()
        assert loop.nb_next_wake() is None
        deadline = product["at"](loop, 30.0)
        assert loop.nb_next_wake() == deadline.when()
        delays = sorted(row["delay"] for row in loop.nb_pending_timers() if row["product"])
        # call_later keeps the number it was given; call_at can only work it out.
        assert delays == [pytest.approx(28.999), 29.0, pytest.approx(29.999)]
        assert {row["origin"] for row in loop.nb_pending_timers()} == {"memory/loops.py:later", "memory/loops.py:at"}
    finally:
        loop.close()
