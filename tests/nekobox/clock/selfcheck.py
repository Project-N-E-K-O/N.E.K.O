"""Exercise the simulated clock and loop in a process of their own.

``python -m tests.nekobox.clock.selfcheck --work-dir <empty dir>`` installs the
clock exactly as the child entry does, runs a handful of stand-in background
loops through one fast-forwarded hour, and prints what happened as one JSON
object. No product module is imported and nothing touches the network.

It is a separate program because installing the clock replaces
``time.monotonic`` and the C-level wall clock for the whole process; the unit
test suite forbids that in the test process itself
(``tests/clock_guard.py``), so ``tests/unit/test_nekobox_clock.py`` runs this
module in a child and checks the JSON.

The stand-in loops are written to ``<work dir>/fakeproduct/loops.py`` and
imported from there, so that the loop sees them the way it sees product code:
source files under the "repository root" it was given.
"""
from __future__ import annotations

import argparse
import asyncio
import concurrent.futures
import datetime as dt
import importlib.util
import json
import os
import queue
import sys
import time
from pathlib import Path

FAKE_PRODUCT_SOURCE = '''
import asyncio
import time


async def periodic(interval, log):
    while True:
        await asyncio.sleep(interval)
        log.append(time.time())


async def at_threshold(interval, log):
    while True:
        await asyncio.sleep(interval)
        log.append(time.time())


async def poller(interval, counter):
    while True:
        await asyncio.sleep(interval)
        counter[0] += 1


async def interruptible(interval, stop, log):
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval)
        except asyncio.TimeoutError:
            log.append(time.time())


async def call_in_flight(first_delay, real_seconds, busy, log):
    await asyncio.sleep(first_delay)
    busy["reason"] = "http"
    started = time.time()
    await asyncio.sleep(real_seconds)
    busy["reason"] = ""
    log.append((started, time.time()))


async def thread_work(first_delay, real_seconds, log, real_sleep):
    await asyncio.sleep(first_delay)
    started = time.time()
    await asyncio.to_thread(real_sleep, real_seconds)
    log.append((started, time.time()))


async def parked_reader(blocking_queue):
    return await asyncio.to_thread(blocking_queue.get)
'''

START = dt.datetime(2027, 3, 1, 7, 30, 0)
ADVANCE_SECONDS = 3600.0
#: The lid of the laptop closed this long (one jump, see SimEventLoop.advance_to).
LID_SECONDS = 8 * 3600.0


def _load_fake_product(work_dir: Path):
    package = work_dir / "fakeproduct"
    package.mkdir(parents=True, exist_ok=True)
    source = package / "loops.py"
    source.write_bytes(FAKE_PRODUCT_SOURCE.encode("utf-8"))
    spec = importlib.util.spec_from_file_location("fakeproduct_loops", source)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--work-dir", required=True)
    args = parser.parse_args(argv)
    work_dir = Path(args.work_dir).resolve()
    work_dir.mkdir(parents=True, exist_ok=True)

    real_sleep = time.sleep
    real_monotonic_before = time.monotonic()

    from tests.nekobox.clock.sim_clock import SimClock
    from tests.nekobox.clock.sim_loop import SimEventLoop

    clock = SimClock()
    clock.install(START)
    result: dict = {
        "start_error_seconds": abs((dt.datetime.now() - START).total_seconds()),
        "monotonic_is_patched": time.monotonic.__self__ is clock if hasattr(time.monotonic, "__self__") else False,
        "monotonic_continuous": abs(time.monotonic() - real_monotonic_before) < 5.0,
    }

    # File times: a file written before a jump maps to the simulated time before the jump.
    early_file = work_dir / "early.txt"
    early_file.write_bytes(b"x")
    sim_at_early_write = time.time()
    # The mapping tells a write from a jump by their real timestamps; give the
    # two more distance than the coarsest clock tick involved.
    real_sleep(0.1)
    clock.jump(1000.0)
    real_sleep(0.1)
    late_file = work_dir / "late.txt"
    late_file.write_bytes(b"x")
    sim_at_late_write = time.time()
    result["mtime_early_error"] = abs(clock.sim_time_of_real(os.path.getmtime(early_file)) - sim_at_early_write)
    result["mtime_late_error"] = abs(clock.sim_time_of_real(os.path.getmtime(late_file)) - sim_at_late_write)
    result["raw_mtime_is_real"] = abs(os.path.getmtime(late_file) - clock.real_time()) < 5.0
    result["jumped_after_first_jump"] = clock.jumped_seconds
    try:
        clock.jump(-1.0)
        result["negative_jump_refused"] = False
    except ValueError:
        result["negative_jump_refused"] = True

    fake = _load_fake_product(work_dir)
    busy = {"reason": ""}
    loop = SimEventLoop(
        clock, repo_root=str(work_dir), wake_min_delay=10.0, coalesce_seconds=0.0, busy_probe=lambda: busy["reason"]
    )
    asyncio.set_event_loop(loop)

    async def scenario() -> None:
        every_40: list[float] = []
        every_300: list[float] = []
        every_10: list[float] = []
        timeouts_60: list[float] = []
        polled = [0]
        in_flight: list[tuple[float, float]] = []
        in_thread: list[tuple[float, float]] = []
        stop = asyncio.Event()
        blocking_queue: queue.Queue = queue.Queue()
        tasks = [
            asyncio.create_task(fake.periodic(40.0, every_40)),
            asyncio.create_task(fake.periodic(300.0, every_300)),
            # Exactly the wake threshold of this loop: must still be stepped to.
            asyncio.create_task(fake.at_threshold(10.0, every_10)),
            asyncio.create_task(fake.poller(0.5, polled)),
            asyncio.create_task(fake.interruptible(60.0, stop, timeouts_60)),
            asyncio.create_task(fake.call_in_flight(100.0, 0.3, busy, in_flight)),
            asyncio.create_task(fake.thread_work(200.0, 0.2, in_thread, real_sleep)),
            asyncio.create_task(fake.parked_reader(blocking_queue)),
        ]
        await asyncio.sleep(0.05)
        pending = loop.nb_pending_timers()
        result["tags"] = sorted(
            {f"{row['origin']}|{row['kind']}|{'product' if row['product'] else 'other'}" for row in pending}
        )
        started_sim = time.time()
        started_loop = loop.time()
        started_real = clock.real_monotonic()
        stats = await loop.advance_to(started_sim + ADVANCE_SECONDS)
        result["advance"] = stats.to_dict()
        result["sim_elapsed"] = time.time() - started_sim
        result["loop_elapsed"] = loop.time() - started_loop
        result["real_elapsed"] = clock.real_monotonic() - started_real
        result["now_after"] = dt.datetime.now().isoformat(timespec="seconds")
        result["every_40_count"] = len(every_40)
        result["every_40_gaps"] = [round(b - a, 3) for a, b in zip(every_40, every_40[1:])]
        result["every_40_first_offset"] = round(every_40[0] - started_sim, 3) if every_40 else None
        result["every_300_count"] = len(every_300)
        result["every_10_count"] = len(every_10)
        result["every_10_gaps"] = sorted({round(b - a, 1) for a, b in zip(every_10, every_10[1:])})
        result["timeouts_60_count"] = len(timeouts_60)
        result["polled"] = polled[0]
        result["in_flight"] = [round(end - begin, 3) for begin, end in in_flight]
        result["in_thread"] = [round(end - begin, 3) for begin, end in in_thread]
        wakes = loop.nb_wakes_since(0)
        counts: dict[str, int] = {}
        for _stamp, origin in wakes["wakes"]:
            counts[wakes["origins"][origin]] = counts.get(wakes["origins"][origin], 0) + 1
        result["wakes"] = counts
        result["executor_jobs"] = loop.nb_executor_jobs()
        result["quiet_after"] = await loop.wait_quiet(max_real_seconds=5.0)

        # The lid closed for eight hours: one jump, nobody woken on the way; on opening every sleeper
        # that came due fires once, and after that each goes on at its own pace.
        counts_before = [len(every_40), len(every_300), len(timeouts_60)]
        lid_from = time.time()
        lid = await loop.advance_to(lid_from + LID_SECONDS, at_once=True)
        for _ in range(20):
            await asyncio.sleep(0)
        result["lid"] = lid.to_dict()
        result["lid_sim_elapsed"] = time.time() - lid_from
        result["lid_woken_once"] = [
            now - before for now, before in zip([len(every_40), len(every_300), len(timeouts_60)], counts_before)
        ]
        result["lid_woke_after_the_jump"] = bool(every_40) and every_40[-1] >= lid_from + LID_SECONDS - 1.0
        after_lid = len(every_40)
        await loop.advance_to(time.time() + 125.0)
        result["after_lid_every_40"] = len(every_40) - after_lid

        # A job whose future the caller cancels goes on running in its thread.
        abandoned = loop.run_in_executor(None, real_sleep, 0.6)
        await asyncio.sleep(0.1)
        abandoned.cancel()
        await asyncio.sleep(0.1)
        result["busy_while_a_cancelled_job_still_runs"] = loop._nb_executor_busy()
        await asyncio.sleep(0.8)
        result["busy_after_the_cancelled_job_returned"] = loop._nb_executor_busy()
        # A job cancelled before any thread picked it up never runs at all.
        pool = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        first = loop.run_in_executor(pool, real_sleep, 0.3)
        queued = loop.run_in_executor(pool, real_sleep, 30.0)
        queued.cancel()
        await first
        await asyncio.sleep(0.05)
        result["jobs_after_a_queued_job_was_cancelled"] = [
            job["func"] for job in loop.nb_executor_jobs() if not job["parked"]
        ]
        pool.shutdown(wait=True)
        stop.set()
        blocking_queue.put(None)  # release the parked reader so the process can exit
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    try:
        loop.run_until_complete(scenario())
    finally:
        loop.close()
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
