"""The nekobox simulated clock and fast-forward, run in a child process.

Installing the clock replaces ``time.monotonic`` and the C-level wall clock
for the whole process, which ``tests/clock_guard.py`` forbids here; the
self-check program installs it in a process of its own and reports as JSON.
"""
from __future__ import annotations

import json
import subprocess
import sys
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


def test_short_pollers_are_swept_along_not_stepped_through(selfcheck):
    # A 0.5 s poller would run 7200 times in a real hour; here it only runs
    # when a step lands, so about once per step.
    assert selfcheck["polled"] <= selfcheck["advance"]["steps"] + 20
    assert selfcheck["advance"]["steps"] < 400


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
