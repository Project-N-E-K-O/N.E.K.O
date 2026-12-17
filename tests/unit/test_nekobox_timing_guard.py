"""Guard: no unregistered timing point the nekobox simulated clock cannot reach.

nekobox runs the real memory stack on simulated time. Wall-clock reads,
``time.monotonic`` and every asyncio timer follow the simulated clock without
anyone listing them. What does not follow is listed, file by file, in
``tests/nekobox/clock/timing_registry.json`` with how it is handled. This test
fails when the source gains one that is not listed.

If it fails for your change: look at the lines it names and decide whether a
long simulated run is affected (see the kinds in the registry). Then raise the
count in the registry with a one-line ``handling`` note, or run
``uv run python -m tests.nekobox.clock.timing_inventory --write`` and fill the
note in. A real wait in a thread or a file-change signature is normally fine;
a cooldown measured with ``perf_counter`` or a file's age compared with
``time.time()`` is not, and wants a shim in ``tests/nekobox/stack/isolation.py``.
"""
from __future__ import annotations

import textwrap

from tests.nekobox.clock import timing_inventory


def _scan_source(tmp_path, source: str) -> dict[str, list[int]]:
    path = tmp_path / "sample.py"
    path.write_bytes(textwrap.dedent(source).encode("utf-8"))
    found: dict[str, list[int]] = {}
    for kind, line, _detail in timing_inventory.scan_file(path):
        found.setdefault(kind, []).append(line)
    return found


def test_registry_accounts_for_every_uncovered_timing_point():
    problems = timing_inventory.compare(timing_inventory.scan(), timing_inventory.load_registry())
    assert not problems, (
        "timing points the nekobox simulated clock does not reach, and that "
        "tests/nekobox/clock/timing_registry.json does not list (see this file's docstring):\n  "
        + "\n  ".join(problems)
    )


def test_every_registry_entry_says_how_it_is_handled():
    registry = timing_inventory.load_registry()
    missing = [
        f"{file}:{kind}"
        for file, kinds in registry["files"].items()
        for kind, entry in kinds.items()
        if not str(entry.get("handling", "")).strip() or str(entry["handling"]).startswith("TODO")
    ]
    assert not missing, f"registry entries without a handling note: {missing}"


def test_registry_names_only_known_kinds_and_scanned_files():
    registry = timing_inventory.load_registry()
    for file, kinds in registry["files"].items():
        assert (timing_inventory.REPO_ROOT / file).is_file(), f"registry lists a file that is gone: {file}"
        assert set(kinds) <= set(timing_inventory.KINDS), f"{file}: unknown kind in {sorted(kinds)}"
    assert set(registry["kinds"]) == set(timing_inventory.KINDS)


def test_scanner_finds_real_sleeps_and_cpu_clocks(tmp_path):
    found = _scan_source(
        tmp_path,
        """
        import time
        import time as _t
        from time import perf_counter, sleep as nap

        def work():
            time.sleep(1)
            _t.sleep(2)
            nap(3)
            started = perf_counter()
            return time.process_time() - started
        """,
    )
    assert found["thread_sleep"] == [7, 8, 9]
    assert found["real_cpu_clock"] == [10, 11]


def test_scanner_finds_file_times_and_thread_timers(tmp_path):
    found = _scan_source(
        tmp_path,
        """
        import os
        import threading

        def age(path, entry):
            a = os.path.getmtime(path)
            b = os.stat(path).st_mtime
            c = entry.stat().st_mtime_ns
            os.utime(path, None)
            threading.Timer(5, print).start()
            return a, b, c
        """,
    )
    assert found["file_mtime"] == [6, 7, 8, 9]
    assert found["thread_timer"] == [10]


def test_scanner_tells_thread_waits_from_asyncio_waits(tmp_path):
    found = _scan_source(
        tmp_path,
        """
        import asyncio

        async def loop(event, stop, lock, queue, names):
            event.wait(5)
            lock.acquire(timeout=2)
            queue.get(timeout=1)
            await stop.wait()
            await asyncio.wait_for(stop.wait(), timeout=30)
            await asyncio.to_thread(queue.get, timeout=1)
            return ", ".join(names)
        """,
    )
    assert found == {"blocking_timeout": [5, 6, 7]}


def test_scanner_finds_sql_that_reads_the_database_clock(tmp_path):
    found = _scan_source(
        tmp_path,
        """
        CREATE = "CREATE TABLE t (at DATETIME DEFAULT CURRENT_TIMESTAMP)"
        QUERY = "SELECT * FROM t WHERE at > datetime('now', '-1 day')"
        PLAIN = "SELECT * FROM t WHERE at > ?"
        """,
    )
    assert found == {"sql_clock": [2, 3]}


def test_wall_clock_and_asyncio_timers_need_no_registration(tmp_path):
    found = _scan_source(
        tmp_path,
        """
        import asyncio
        import time
        from datetime import date, datetime

        async def loop():
            now = datetime.now()
            today = date.today()
            stamp = time.time()
            tick = time.monotonic()
            await asyncio.sleep(40)
            asyncio.get_running_loop().call_later(5, print)
            return now, today, stamp, tick
        """,
    )
    assert found == {}


def test_compare_reports_only_what_exceeds_the_registry():
    found = {"a.py": {"thread_sleep": [3, 9]}, "b.py": {"file_mtime": [4]}}
    registry = {"files": {"a.py": {"thread_sleep": {"count": 2, "handling": "ok"}}}}
    assert timing_inventory.compare(found, registry) == ["file_mtime: 1 found, 0 registered -> b.py:4"]
    registry["files"]["a.py"]["thread_sleep"]["count"] = 1
    assert len(timing_inventory.compare(found, registry)) == 2
    # Fewer than registered is not a problem: removing a blind spot needs no paperwork.
    assert timing_inventory.compare({}, registry) == []


def test_scanner_sees_thread_timers_through_import_aliases(tmp_path):
    found = _scan_source(
        tmp_path,
        """
        import sched
        import threading as th
        from signal import alarm, setitimer as arm
        from threading import Timer
        from threading import Timer as Later
        from mylib import Timer as NotATimer, scheduler

        def start(work):
            Timer(60, work).start()
            Later(60, work).start()
            th.Timer(60, work).start()
            sched.scheduler()
            alarm(5)
            arm(0, 5)
            th.Thread(target=work).start()
            scheduler()
        """,
    )
    assert found == {"thread_timer": [10, 11, 12, 13, 14, 15]}


def test_a_name_from_another_module_is_not_taken_for_a_thread_timer(tmp_path):
    found = _scan_source(
        tmp_path,
        """
        from mylib import Timer

        def start(work):
            Timer(60, work).start()
        """,
    )
    assert found == {}


def test_arguments_of_to_thread_run_in_the_calling_thread(tmp_path):
    # to_thread(queue.get, timeout=60) hands the function over: nothing blocks here.
    # to_thread(consume, queue.get(timeout=60)) calls queue.get first, in this thread.
    found = _scan_source(
        tmp_path,
        """
        import asyncio

        async def loop(queue, stop, client, consume):
            await asyncio.to_thread(queue.get, timeout=60)
            await asyncio.to_thread(consume, queue.get(timeout=60))
            await asyncio.wait_for(client.get("u", timeout=5), 10)
            await asyncio.wait_for(stop.wait(), timeout=30)
        """,
    )
    assert found == {"blocking_timeout": [6]}
