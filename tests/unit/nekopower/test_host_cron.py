# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Unit tests for built-in periodic & one-shot Cron scheduler (Decision 7 AA)."""

from __future__ import annotations

import asyncio
import contextlib
from datetime import datetime, timedelta, tzinfo
from pathlib import Path
from typing import Any

import httpx2 as httpx
import pytest
from fastapi import FastAPI

from app.agent_server.api_console import TOKEN_HEADER, build_console_router
from config.nekopower_settings import (
    CRON_DEFAULT_EXPIRES_SECONDS,
    CRON_MAX_JITTER_SECONDS,
    CRON_SLEEP_RESUME_BUFFER_SECONDS,
)
from nekopower.host.cron import (
    CronExpressionError,
    CronScheduler,
    count_missed_runs,
    deterministic_jitter,
    parse_cron,
)
from nekopower.host.ledger import CronJob, Ledger
from tests.unit.nekopower.fakes import ScriptedLLM, call, finish
from tests.unit.nekopower.host_fakes import FakeDecisionLLM, fake_model, make_host, scripted_runtime, wait_status

TOKEN = "cron-console-token"
HEADERS = {TOKEN_HEADER: TOKEN}


# ---------------------------------------------------------------------------
# Cron parser & schedule math
# ---------------------------------------------------------------------------


def test_parse_cron_standard_expressions_and_names():
    every_15 = parse_cron("*/15 * * * *")
    assert every_15.minutes == frozenset({0, 15, 30, 45})

    mixed = parse_cron("1,15/20 9-17 * JAN,JUN MON-FRI")
    # 1 stays literal 1 (not 1-59!), 15/20 expands to 15, 35, 55.
    assert mixed.minutes == frozenset({1, 15, 35, 55})
    assert mixed.hours == frozenset(range(9, 18))
    assert mixed.months == frozenset({1, 6})
    assert mixed.dows == frozenset({1, 2, 3, 4, 5})

    # Sunday as 7 and as range end FRI-SUN.
    weekend = parse_cron("0 10 * * FRI-SUN")
    assert weekend.dows == frozenset({5, 6, 0})
    sun7 = parse_cron("0 10 * * 7")
    assert sun7.dows == frozenset({0})


def test_parse_cron_rejects_invalid_and_impossible_dates():
    for bad in ("", "* * *", "* * * * * *", "60 * * * *", "0 25 * * *", "0 0 31 2 *", "*/0 * * * *", "5-2 * * * *"):
        with pytest.raises(CronExpressionError):
            parse_cron(bad)


def test_next_fire_time_vixie_dom_or_dow_semantics():
    # Both DOM (15) and DOW (Monday=1) restricted -> matches EITHER 15th OR any Monday.
    sched = parse_cron("0 8 15 * 1")
    # 2026-06-14 is a Sunday; next day 2026-06-15 is Monday AND 15th.
    base = datetime(2026, 6, 14, 12, 0).astimezone().timestamp()
    nxt = datetime.fromtimestamp(sched.next_after(base)).astimezone()
    assert (nxt.year, nxt.month, nxt.day, nxt.hour, nxt.minute) == (2026, 6, 15, 8, 0)
    # Next match after 2026-06-15 08:00 is Monday 2026-06-22 08:00.
    nxt2 = datetime.fromtimestamp(sched.next_after(nxt.timestamp())).astimezone()
    assert (nxt2.year, nxt2.month, nxt2.day) == (2026, 6, 22)


def test_deterministic_jitter_is_stable_and_bounded():
    j1 = deterministic_jitter("job-alpha", CRON_MAX_JITTER_SECONDS)
    j2 = deterministic_jitter("job-alpha", CRON_MAX_JITTER_SECONDS)
    j3 = deterministic_jitter("job-beta", CRON_MAX_JITTER_SECONDS)
    assert j1 == j2
    assert 0.0 <= j1 <= CRON_MAX_JITTER_SECONDS
    assert j1 != j3


def test_count_missed_runs_caps_and_counts_accurately():
    start = datetime(2026, 6, 1, 10, 0).astimezone().timestamp()
    end = datetime(2026, 6, 1, 10, 4).astimezone().timestamp()
    assert count_missed_runs("* * * * *", start, end) == 5
    far = start + 10_000 * 60
    assert count_missed_runs("* * * * *", start, far, limit=25) == 25


# ---------------------------------------------------------------------------
# CronScheduler resilience: sleep-resume 60s buffer, offline defer, catch up <= 1
# ---------------------------------------------------------------------------


async def test_sleep_resume_applies_60s_settling_buffer_and_catches_up_at_most_once(tmp_path):
    wall = [datetime(2026, 6, 1, 10, 0, 0).astimezone().timestamp()]
    mono = [1000.0]
    dispatched: list[tuple[str, int, bool]] = []

    ledger = Ledger(tmp_path / "ledger.db", clock=lambda: wall[0])

    async def fake_dispatch(job: CronJob, missed: int, manual: bool, still_wanted: Any) -> str:
        assert still_wanted() is True
        dispatched.append((job.id, missed, manual))
        return f"comm-{len(dispatched)}"

    sched = CronScheduler(
        ledger,
        fake_dispatch,
        clock=lambda: wall[0],
        monotonic=lambda: mono[0],
    )
    try:
        job = await sched.create_job(
            name="Hourly digest",
            schedule="0 * * * *",
            prompt="Check updates",
            lanlan_name="Lan",
            jitter_seconds=0.0,
        )
        assert job.delivery == "passive"
        assert job.expires_at == pytest.approx(wall[0] + CRON_DEFAULT_EXPIRES_SECONDS, abs=1.0)
        # Prime baseline clock sample.
        await sched.tick()
        assert dispatched == []

        # Simulate laptop sleeping for 3.5 hours: wall jumps +12600s, mono advances +2s!
        wall[0] += 3 * 3600 + 1800
        mono[0] += 2.0
        wait = await sched.tick()
        # Must NOT fire immediately; must apply 60s resume settling buffer!
        assert dispatched == []
        assert wait is not None and wait == pytest.approx(CRON_SLEEP_RESUME_BUFFER_SECONDS, abs=0.5)

        # Still inside 60s buffer (+30s): stays deferred.
        wall[0] += 30.0
        mono[0] += 30.0
        await sched.tick()
        assert dispatched == []

        # Past 60s buffer (+35s more -> total +65s since wake): catches up AT MOST 1 run!
        wall[0] += 35.0
        mono[0] += 35.0
        await sched.tick()
        assert len(dispatched) == 1
        job_id, missed, manual = dispatched[0]
        assert job_id == job.id and manual is False and missed == 2

        # Next run is strictly in the future -> second tick fires nothing (no storm!).
        await sched.tick()
        assert len(dispatched) == 1
        refreshed = await sched.get_job(job.id)
        assert refreshed is not None and refreshed.next_run_at is not None and refreshed.next_run_at > wall[0]
        assert refreshed.missed_count == 2
    finally:
        await sched.close()
        await ledger.close()


async def test_offline_disabled_defers_and_catchup_false_skips_overdue(tmp_path):
    wall = [datetime(2026, 6, 1, 10, 0, 0).astimezone().timestamp()]
    mono = [500.0]
    is_enabled = [False]
    dispatched: list[str] = []

    ledger = Ledger(tmp_path / "ledger.db", clock=lambda: wall[0])

    async def fake_dispatch(job: CronJob, missed: int, manual: bool, still_wanted: Any) -> str:
        del missed, manual, still_wanted
        dispatched.append(job.id)
        return f"c-{len(dispatched)}"

    sched = CronScheduler(
        ledger,
        fake_dispatch,
        enabled=lambda: is_enabled[0],
        clock=lambda: wall[0],
        monotonic=lambda: mono[0],
    )
    try:
        job_catchup = await sched.create_job(
            name="With catchup",
            schedule="*/10 * * * *",
            prompt="Run with catchup",
            lanlan_name="Lan",
            jitter_seconds=0.0,
            catch_up=True,
        )
        job_skip = await sched.create_job(
            name="Without catchup",
            schedule="*/10 * * * *",
            prompt="Run without catchup",
            lanlan_name="Lan",
            jitter_seconds=0.0,
            catch_up=False,
        )
        # Advance both wall and mono together (not sleep, just NekoPower switched off for 35m).
        wall[0] += 35 * 60
        mono[0] += 35 * 60
        await sched.tick()
        assert dispatched == []

        # Re-enable NekoPower: catch_up=True fires once, catch_up=False skips cleanly.
        is_enabled[0] = True
        await sched.tick()
        assert dispatched == [job_catchup.id]
        skipped = await sched.get_job(job_skip.id)
        assert skipped is not None and skipped.last_status == "missed_skipped" and skipped.missed_count >= 3
    finally:
        await sched.close()
        await ledger.close()


async def test_expired_job_disables_itself_and_one_shot_fires_once(tmp_path):
    wall = [datetime(2026, 6, 1, 10, 0, 0).astimezone().timestamp()]
    mono = [100.0]
    dispatched: list[str] = []

    ledger = Ledger(tmp_path / "ledger.db", clock=lambda: wall[0])

    async def fake_dispatch(job: CronJob, missed: int, manual: bool, still_wanted: Any) -> str:
        del missed, manual, still_wanted
        dispatched.append(job.id)
        return "c1"

    sched = CronScheduler(ledger, fake_dispatch, clock=lambda: wall[0], monotonic=lambda: mono[0])
    try:
        expiring = await sched.create_job(
            name="Short lived",
            schedule="*/5 * * * *",
            prompt="Temp job",
            lanlan_name="Lan",
            jitter_seconds=0.0,
            expires_at=wall[0] + 600.0,
        )
        one_shot_at = wall[0] + 120.0
        one_shot = await sched.create_job(
            name="One time reminder",
            schedule=str(one_shot_at),
            prompt="Remind once",
            lanlan_name="Lan",
            recurring=False,
        )
        # Advance 130s -> one-shot fires and disables itself.
        wall[0] += 130.0
        mono[0] += 130.0
        await sched.tick()
        assert dispatched == [one_shot.id]
        one_after = await sched.get_job(one_shot.id)
        assert one_after is not None and one_after.enabled is False and one_after.next_run_at is None

        # Advance past expiry (+700s -> total +830s > 600s) -> expiring job disables without firing.
        wall[0] += 700.0
        mono[0] += 700.0
        await sched.tick()
        assert expiring.id not in dispatched
        exp_after = await sched.get_job(expiring.id)
        assert exp_after is not None and exp_after.enabled is False and exp_after.last_status == "expired"
    finally:
        await sched.close()
        await ledger.close()


async def test_hold_and_release_pauses_cron_during_stop_all(tmp_path):
    wall = [datetime(2026, 6, 1, 10, 0, 0).astimezone().timestamp()]
    mono = [100.0]
    dispatched: list[str] = []
    ledger = Ledger(tmp_path / "ledger.db", clock=lambda: wall[0])

    async def fake_dispatch(job: CronJob, missed: int, manual: bool, still_wanted: Any) -> str:
        del missed, manual, still_wanted
        dispatched.append(job.id)
        return "c1"

    sched = CronScheduler(ledger, fake_dispatch, clock=lambda: wall[0], monotonic=lambda: mono[0])
    try:
        job = await sched.create_job(
            name="Minute tick", schedule="* * * * *", prompt="Tick", lanlan_name="Lan", jitter_seconds=0.0
        )
        wall[0] += 65.0
        mono[0] += 65.0
        sched.hold()
        await sched.tick()
        assert dispatched == []
        sched.release()
        await sched.tick()
        assert dispatched == [job.id]
    finally:
        await sched.close()
        await ledger.close()


# ---------------------------------------------------------------------------
# End-to-end host & Console API CRUD + manual run
# ---------------------------------------------------------------------------


async def test_console_cron_crud_and_manual_run(tmp_path):
    llm = ScriptedLLM([[call("report", {"status": "ready", "summary": "cron done"}), finish("tool_calls")]])
    host = make_host(
        tmp_path,
        None,
        runtime_factory=scripted_runtime(lambda _spec: llm),
        task_agent_model=fake_model,
        decision_llm=FakeDecisionLLM(),
    )
    app = FastAPI()

    async def get_host() -> Any:
        return host

    app.include_router(build_console_router(get_host, lambda: TOKEN, character=lambda: _async_val("Lan")))
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # Invalid cron expression -> 400 bad_schedule.
            bad = await client.post(
                "/console/cron/jobs",
                json={"name": "Bad", "schedule": "0 0 31 2 *", "prompt": "Nope"},
                headers=HEADERS,
            )
            assert bad.status_code == 400 and bad.json()["detail"]["code"] == "bad_schedule"

            # Create job -> 200 with passive delivery default.
            created = await client.post(
                "/console/cron/jobs",
                json={"name": "Morning check", "schedule": "0 9 * * *", "prompt": "Check inbox"},
                headers=HEADERS,
            )
            assert created.status_code == 200
            job = created.json()["job"]
            job_id = job["id"]
            assert job["delivery"] == "passive" and job["enabled"] is True and job["lanlan_name"] == "Lan"

            # List jobs.
            listed = await client.get("/console/cron/jobs", headers=HEADERS)
            assert listed.status_code == 200 and len(listed.json()["jobs"]) == 1

            # Update job (disable & change schedule).
            patched = await client.patch(
                f"/console/cron/jobs/{job_id}",
                json={"enabled": False, "schedule": "30 9 * * *"},
                headers=HEADERS,
            )
            assert patched.status_code == 200
            assert patched.json()["job"]["enabled"] is False
            assert patched.json()["job"]["schedule"] == "30 9 * * *"

            # Manual run dispatches a real commission with source="cron".
            ran = await client.post(f"/console/cron/jobs/{job_id}/run", headers=HEADERS)
            assert ran.status_code == 200
            cid = ran.json()["commission_id"]
            assert cid
            done = await wait_status(host, cid, "done")
            assert done.source == "cron" and done.delivery == "passive"

            # Reset jitter_seconds to null restores deterministic default without 500.
            patched_null = await client.patch(
                f"/console/cron/jobs/{job_id}",
                json={"jitter_seconds": None},
                headers=HEADERS,
            )
            assert patched_null.status_code == 200
            assert patched_null.json()["job"]["jitter_seconds"] == deterministic_jitter(
                job_id, CRON_MAX_JITTER_SECONDS
            )

            # Delete job.
            deleted = await client.delete(f"/console/cron/jobs/{job_id}", headers=HEADERS)
            assert deleted.status_code == 200
            assert (await client.get("/console/cron/jobs", headers=HEADERS)).json()["jobs"] == []
    finally:
        await host.shutdown()


class _UsEasternDst(tzinfo):
    """Minimal deterministic US Eastern DST tzinfo for 2026 (no external tzdata required).

    2026 DST starts Sunday 2026-03-08 02:00 EST -> 03:00 EDT (UTC-4)
    and ends Sunday 2026-11-01 02:00 EDT -> 01:00 EST (UTC-5).
    """

    _STD = timedelta(hours=-5)
    _DST = timedelta(hours=1)
    _ZERO = timedelta(0)

    def _is_dst(self, dt: datetime | None) -> bool:
        if dt is None:
            return False
        naive = dt.replace(tzinfo=None)
        start = datetime(2026, 3, 8, 2, 0)
        end = datetime(2026, 11, 1, 2, 0)
        if naive < start or naive >= end:
            return False
        if datetime(2026, 11, 1, 1, 0) <= naive < end:
            return dt.fold == 0
        return True

    def utcoffset(self, dt: datetime | None) -> timedelta:
        return self._STD + self.dst(dt)

    def dst(self, dt: datetime | None) -> timedelta:
        return self._DST if self._is_dst(dt) else self._ZERO

    def tzname(self, dt: datetime | None) -> str:
        return "EDT" if self._is_dst(dt) else "EST"

    def fromutc(self, dt: datetime) -> datetime:
        # Standard UTC -> local conversion with fold support on 2026-11-01 05:00..06:59 UTC.
        std_local = dt.replace(tzinfo=None) + self._STD
        # 2026-03-08 07:00 UTC is 02:00 EST -> jumps to 03:00 EDT.
        # 2026-11-01 06:00 UTC is 01:00 EST (fold=1).
        utc_naive = dt.replace(tzinfo=None)
        if datetime(2026, 3, 8, 7, 0) <= utc_naive < datetime(2026, 11, 1, 6, 0):
            return (std_local + self._DST).replace(tzinfo=self, fold=0)
        fold = 1 if datetime(2026, 11, 1, 6, 0) <= utc_naive < datetime(2026, 11, 1, 7, 0) else 0
        return std_local.replace(tzinfo=self, fold=fold)


def test_cron_next_after_keeps_wall_time_across_dst_transitions():
    tz = _UsEasternDst()
    daily_9am = parse_cron("0 9 * * *")

    # Spring-forward: 2026-03-07 09:00 EST -> 2026-03-08 09:00 EDT (23 hours later, STILL 09:00!).
    before_spring = datetime(2026, 3, 7, 9, 0, tzinfo=tz).timestamp()
    after_spring_ts = daily_9am.next_after(before_spring, tz=tz)
    after_spring = datetime.fromtimestamp(after_spring_ts, tz=tz)
    assert (after_spring.year, after_spring.month, after_spring.day, after_spring.hour, after_spring.minute) == (
        2026,
        3,
        8,
        9,
        0,
    )
    assert after_spring_ts - before_spring == 23 * 3600

    # Fall-back: 2026-10-31 09:00 EDT -> 2026-11-01 09:00 EST (25 hours later, STILL 09:00!).
    before_fall = datetime(2026, 10, 31, 9, 0, tzinfo=tz).timestamp()
    after_fall_ts = daily_9am.next_after(before_fall, tz=tz)
    after_fall = datetime.fromtimestamp(after_fall_ts, tz=tz)
    assert (after_fall.year, after_fall.month, after_fall.day, after_fall.hour, after_fall.minute) == (
        2026,
        11,
        1,
        9,
        0,
    )
    assert after_fall_ts - before_fall == 25 * 3600

    # Nonexistent spring-forward wall time (02:30 on 2026-03-08) is skipped to 2026-03-09 02:30 EDT.
    gap_sched = parse_cron("30 2 * * *")
    pre_gap = datetime(2026, 3, 8, 1, 0, tzinfo=tz).timestamp()
    gap_next = datetime.fromtimestamp(gap_sched.next_after(pre_gap, tz=tz), tz=tz)
    assert (gap_next.year, gap_next.month, gap_next.day, gap_next.hour, gap_next.minute) == (2026, 3, 9, 2, 30)

    # Ambiguous fall-back wall time (01:30 on 2026-11-01) fires once at fold=0 and does not double-fire.
    ambig_sched = parse_cron("30 1 * * *")
    first_130 = datetime(2026, 11, 1, 1, 30, tzinfo=tz, fold=0).timestamp()
    next_130 = datetime.fromtimestamp(ambig_sched.next_after(first_130, tz=tz), tz=tz)
    assert (next_130.year, next_130.month, next_130.day, next_130.hour, next_130.minute) == (2026, 11, 2, 1, 30)


async def test_cron_in_flight_dispatch_cancelled_by_stop_all_and_restored(tmp_path):
    wall = [datetime(2026, 6, 1, 10, 0, 0).astimezone().timestamp()]
    mono = [100.0]
    started_dispatch = asyncio.Event()
    allow_finish = asyncio.Event()
    committed: list[str] = []

    ledger = Ledger(tmp_path / "ledger.db", clock=lambda: wall[0])

    async def slow_dispatch(job: CronJob, missed: int, manual: bool, still_wanted: Any) -> str | None:
        del missed, manual
        started_dispatch.set()
        await allow_finish.wait()
        if not still_wanted():
            return None
        committed.append(job.id)
        return "c-real"

    sched = CronScheduler(ledger, slow_dispatch, clock=lambda: wall[0], monotonic=lambda: mono[0])
    tick_task: asyncio.Task[Any] | None = None
    try:
        job = await sched.create_job(
            name="Stop-all race", schedule="* * * * *", prompt="Tick", lanlan_name="Lan", jitter_seconds=0.0
        )
        original_due = job.next_run_at
        assert original_due is not None
        wall[0] += 65.0
        mono[0] += 65.0

        tick_task = asyncio.create_task(sched.tick())
        await asyncio.wait_for(started_dispatch.wait(), timeout=5.0)
        # stop-all arrives while dispatch is mid-flight!
        sched.hold()
        allow_finish.set()
        await asyncio.wait_for(tick_task, timeout=5.0)

        assert committed == []
        # The interrupted occurrence must stay pending (next_run_at restored), not lost!
        restored = await sched.get_job(job.id)
        assert restored is not None and restored.next_run_at == original_due and restored.enabled is True

        # After stop-all releases the hold, the restored occurrence dispatches cleanly.
        sched.release()
        await sched.tick()
        assert committed == [job.id]
    finally:
        allow_finish.set()
        if tick_task is not None and not tick_task.done():
            tick_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await tick_task
        await sched.close()
        await ledger.close()


async def test_host_dispatch_cron_job_cancels_commission_when_stop_all_mid_submit(tmp_path):
    llm = ScriptedLLM([[call("report", {"status": "ready", "summary": "should not run"}), finish("tool_calls")]])
    host = make_host(
        tmp_path,
        None,
        runtime_factory=scripted_runtime(lambda _spec: llm),
        task_agent_model=fake_model,
        decision_llm=FakeDecisionLLM(),
    )
    dispatch_task: asyncio.Task[Any] | None = None
    release_submit = asyncio.Event()
    try:
        host.cron.kick = lambda: None  # type: ignore[method-assign]
        wall = [datetime(2026, 6, 1, 10, 0, 0).astimezone().timestamp()]
        mono = [100.0]
        host.cron._clock = lambda: wall[0]
        host.cron._monotonic = lambda: mono[0]
        host.ledger._clock = lambda: wall[0]
        job = await host.create_cron_job(
            name="Host stop-all race",
            schedule="* * * * *",
            prompt="Run check",
            lanlan_name="Lan",
            jitter_seconds=0.0,
        )
        assert job.next_run_at is not None
        entered_submit = asyncio.Event()
        orig_submit = host.task_agents.submit

        async def paused_submit(commission: Any, **kwargs: Any) -> bool:
            entered_submit.set()
            await release_submit.wait()
            return await orig_submit(commission, **kwargs)

        host.task_agents.submit = paused_submit  # type: ignore[method-assign]

        wall[0] = job.next_run_at + 1.0
        mono[0] += 61.0
        dispatch_task = asyncio.create_task(host.cron.tick())
        await asyncio.wait_for(entered_submit.wait(), timeout=5.0)
        async with host.stopping_everything():
            release_submit.set()
            await asyncio.wait_for(dispatch_task, timeout=5.0)
        assert llm.requests == []
        all_comms = await host.ledger.select(limit=10)
        assert len(all_comms) == 1 and all_comms[0].status == "cancelled"
    finally:
        release_submit.set()
        if dispatch_task is not None and not dispatch_task.done():
            dispatch_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await dispatch_task
        await host.shutdown()


async def test_cron_shutdown_cancellation_does_not_restore_already_advanced_due_time(tmp_path):
    wall = [datetime(2026, 6, 1, 10, 0, 0).astimezone().timestamp()]
    mono = [100.0]
    in_dispatch = asyncio.Event()

    ledger = Ledger(tmp_path / "ledger.db", clock=lambda: wall[0])

    async def blocking_dispatch_after_handoff(
        job: CronJob, missed: int, manual: bool, still_wanted: Any
    ) -> str | None:
        del job, missed, manual
        still_wanted.mark_handed_over()
        in_dispatch.set()
        await asyncio.Future()
        return None

    sched = CronScheduler(
        ledger, blocking_dispatch_after_handoff, clock=lambda: wall[0], monotonic=lambda: mono[0]
    )
    sched.kick = lambda: None  # type: ignore[method-assign]
    tick_task: asyncio.Task[Any] | None = None
    try:
        job = await sched.create_job(
            name="Shutdown cancel after handoff",
            schedule="* * * * *",
            prompt="Tick",
            lanlan_name="Lan",
            jitter_seconds=0.0,
        )
        original_due = job.next_run_at
        assert original_due is not None
        wall[0] += 65.0
        mono[0] += 65.0

        tick_task = asyncio.create_task(sched.tick())
        await asyncio.wait_for(in_dispatch.wait(), timeout=5.0)
        # Once work has crossed the handoff boundary, cancellation must NOT restore the old due time.
        tick_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await tick_task

        after = await sched.get_job(job.id)
        assert after is not None and after.next_run_at is not None and after.next_run_at > wall[0]
        assert after.next_run_at != original_due
    finally:
        if tick_task is not None and not tick_task.done():
            tick_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await tick_task
        await sched.close()
        await ledger.close()


async def test_cron_shutdown_cancellation_before_handoff_restores_one_shot_job(tmp_path):
    wall = [datetime(2026, 6, 1, 10, 0, 0).astimezone().timestamp()]
    mono = [100.0]
    in_get_session = asyncio.Event()

    llm = ScriptedLLM([[call("report", {"status": "ready", "summary": "ran after restart"}), finish("tool_calls")]])
    host = make_host(
        tmp_path,
        None,
        runtime_factory=scripted_runtime(lambda _spec: llm),
        task_agent_model=fake_model,
        decision_llm=FakeDecisionLLM(),
    )
    host.cron._clock = lambda: wall[0]
    host.cron._mono = lambda: mono[0]
    host.cron.kick = lambda: None  # type: ignore[method-assign]
    tick_task: asyncio.Task[Any] | None = None
    try:
        due_at = wall[0] + 60.0
        one_shot = await host.create_cron_job(
            name="One-shot with session",
            schedule=str(due_at),
            prompt="Remind me",
            lanlan_name="Lan",
            recurring=False,
            session_id="sess-missing",
        )
        orig_get_session = host.ledger.get_session

        async def slow_get_session(sid: str) -> Any:
            in_get_session.set()
            await asyncio.Future()
            return await orig_get_session(sid)

        host.ledger.get_session = slow_get_session  # type: ignore[method-assign]
        wall[0] += 65.0
        mono[0] += 65.0

        tick_task = asyncio.create_task(host.cron.tick())
        await asyncio.wait_for(in_get_session.wait(), timeout=5.0)
        # Cancel during get_session (before commission creation / handoff) -> one-shot job MUST be restored!
        tick_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await tick_task

        restored = await host.cron.get_job(one_shot.id)
        assert restored is not None and restored.enabled is True and restored.next_run_at == due_at
        assert await host.ledger.select(limit=10) == []
    finally:
        if tick_task is not None and not tick_task.done():
            tick_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await tick_task
        await host.shutdown()


async def _async_val(val: str) -> str:
    return val


async def test_cron_update_expires_only_preserves_overdue_one_shot(tmp_path):
    wall = [datetime(2026, 6, 1, 10, 0, 0).astimezone().timestamp()]
    mono = [100.0]
    ledger = Ledger(tmp_path / "ledger.db", clock=lambda: wall[0])

    async def fake_dispatch(job: CronJob, missed: int, manual: bool, still_wanted: Any) -> str:
        del job, missed, manual, still_wanted
        return "c1"

    sched = CronScheduler(ledger, fake_dispatch, clock=lambda: wall[0], monotonic=lambda: mono[0])
    sched.kick = lambda: None  # type: ignore[method-assign]
    try:
        due_at = wall[0] + 60.0  # 10:01
        job = await sched.create_job(
            name="Overdue one-shot",
            schedule=str(due_at),
            prompt="Catch up",
            lanlan_name="Lan",
            recurring=False,
            expires_at=wall[0] + 180.0,  # 10:03
        )
        # Advance to 10:02 (job is overdue, still waiting offline). User extends expires_at to 11:00.
        wall[0] += 120.0
        mono[0] += 120.0
        updated = await sched.update_job(job.id, expires_at=wall[0] + 3600.0)
        assert updated is not None
        assert updated.enabled is True
        assert updated.next_run_at == due_at
    finally:
        await sched.close()
        await ledger.close()


async def test_cron_atomic_claim_skips_deleted_job_and_resamples_clock_per_job(tmp_path):
    wall = [datetime(2026, 6, 1, 10, 0, 0).astimezone().timestamp()]
    mono = [100.0]
    dispatched: list[str] = []
    ledger = Ledger(tmp_path / "ledger.db", clock=lambda: wall[0])
    target_delete: list[str] = []

    async def slow_dispatch(job: CronJob, missed: int, manual: bool, still_wanted: Any) -> str:
        del missed, manual, still_wanted
        dispatched.append(job.id)
        # While job A dispatches, advance clock by 120s and delete job C.
        wall[0] += 120.0
        mono[0] += 120.0
        if target_delete:
            await ledger.cron_delete(target_delete.pop())
        return f"c-{len(dispatched)}"

    sched = CronScheduler(ledger, slow_dispatch, clock=lambda: wall[0], monotonic=lambda: mono[0])
    sched.kick = lambda: None  # type: ignore[method-assign]
    try:
        due_at = wall[0] + 60.0  # 10:01
        job_a = await sched.create_job(
            name="Job A", schedule=str(due_at), prompt="A", lanlan_name="Lan", recurring=False
        )
        # Job B expires at 10:02 (valid at 10:01 when batch starts, expired by 10:03 when B's turn arrives).
        job_b = await sched.create_job(
            name="Job B",
            schedule=str(due_at + 1.0),
            prompt="B",
            lanlan_name="Lan",
            recurring=False,
            expires_at=due_at + 60.0,
        )
        # Job C gets deleted while Job A is running.
        job_c = await sched.create_job(
            name="Job C", schedule=str(due_at + 2.0), prompt="C", lanlan_name="Lan", recurring=False
        )
        target_delete.append(job_c.id)

        wall[0] = due_at + 5.0  # 10:01:05: A, B, C are all due.
        mono[0] += 65.0
        await sched.tick()
        assert dispatched == [job_a.id]
        b_after = await sched.get_job(job_b.id)
        assert b_after is not None and b_after.enabled is False and b_after.last_status == "expired"
        assert await sched.get_job(job_c.id) is None
    finally:
        await sched.close()
        await ledger.close()


def test_cron_dst_fallback_015959_does_not_double_fire_and_vixie_step_wildcard():
    tz = _UsEasternDst()
    # 2026-11-01 01:59:59 EDT (fold=0) right before fall-back to 01:00 EST (fold=1).
    after_late_catchup = datetime(2026, 11, 1, 1, 59, 59, tzinfo=tz, fold=0).timestamp()
    sched = parse_cron("30 1 * * *")
    nxt = sched.next_after(after_late_catchup, tz=tz)
    nxt_dt = datetime.fromtimestamp(nxt, tz=tz)
    # Must NOT fire a second time on 2026-11-01 01:30 EST; must advance to 2026-11-02 01:30 EST.
    assert (nxt_dt.year, nxt_dt.month, nxt_dt.day, nxt_dt.hour, nxt_dt.minute) == (2026, 11, 2, 1, 30)

    # Vixie/Cronie rule: "*/2" starts with '*' so DOM is wildcard -> AND with DOW (MON).
    step_and_mon = parse_cron("0 9 */2 * MON")
    assert step_and_mon.dom_wildcard is True
    assert step_and_mon.matches_day(2026, 6, 3) is False  # Wednesday June 3 must NOT match!
    assert step_and_mon.matches_day(2026, 6, 1) is True   # Monday June 1 (1 in */2 and MON) matches!


async def test_cron_start_outside_loop_then_dispatch_kicks_and_live_session_dispatch(tmp_path):
    wall = [datetime(2026, 6, 1, 10, 0, 0).astimezone().timestamp()]
    mono = [100.0]
    llm = ScriptedLLM([[call("report", {"status": "ready", "summary": "ran in live session"}), finish("tool_calls")]])
    host = make_host(
        tmp_path,
        None,
        runtime_factory=scripted_runtime(lambda _spec: llm),
        task_agent_model=fake_model,
        decision_llm=FakeDecisionLLM(),
    )
    host.cron._clock = lambda: wall[0]
    host.cron._mono = lambda: mono[0]
    try:
        # Simulate start() having been called before any event loop existed.
        host._used = True
        host._cron_kicked = False
        host._first_use()
        assert host._cron_kicked is True
        assert host.cron._task is not None

        # Create a real live session and bind a cron job to it -> session_alive(session) must succeed!
        sess = await host.ledger.create_session(lanlan_name="Lan", name="cron-sess", kind="single")
        job = await host.create_cron_job(
            name="Bound job",
            schedule="* * * * *",
            prompt="Check live session",
            lanlan_name="Lan",
            session_id=sess.id,
            jitter_seconds=0.0,
        )
        res = await host.run_cron_job_now(job.id)
        assert res is not None and res["status"] == "dispatched" and res["commission_id"]
        comm = await wait_status(host, res["commission_id"], "done")
        assert comm.session_id == sess.id
    finally:
        await host.shutdown()


async def test_cron_cancellation_after_handoff_restores_when_shielded_launch_aborts(tmp_path):
    wall = [datetime(2026, 6, 1, 10, 0, 0).astimezone().timestamp()]
    mono = [100.0]
    in_start = asyncio.Event()
    release_start = asyncio.Event()

    llm = ScriptedLLM([[call("report", {"status": "ready", "summary": "never"}), finish("tool_calls")]])
    host = make_host(
        tmp_path,
        None,
        runtime_factory=scripted_runtime(lambda _spec: llm),
        task_agent_model=fake_model,
        decision_llm=FakeDecisionLLM(),
    )
    host.cron._clock = lambda: wall[0]
    host.cron._mono = lambda: mono[0]
    host.cron.kick = lambda: None  # type: ignore[method-assign]
    try:
        due_at = wall[0] + 60.0
        one_shot = await host.create_cron_job(
            name="Abortable one-shot",
            schedule=str(due_at),
            prompt="Check abort restore",
            lanlan_name="Lan",
            recurring=False,
        )
        orig_start = host.task_agents._start

        async def slow_start(commission_id: str, **kwargs: Any) -> bool:
            in_start.set()
            await release_start.wait()
            # Simulate still_wanted() returning False inside _start before runtime launch.
            sw = kwargs.get("still_wanted")
            if sw is not None and not sw():
                host.task_agents._discard(commission_id)
                return False
            return await orig_start(commission_id, **kwargs)

        host.task_agents._start = slow_start  # type: ignore[method-assign]
        wall[0] += 65.0
        mono[0] += 65.0
        tick_task = asyncio.create_task(host.cron.tick())
        try:
            await asyncio.wait_for(in_start.wait(), timeout=5.0)
            # Hold/invalidate and cancel tick_task AFTER handoff to shielded _launch, then let _launch abort.
            host.cron.hold()
            tick_task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await tick_task
            release_start.set()
            await asyncio.gather(*list(host.task_agents._starting), return_exceptions=True)

            restored = await host.cron.get_job(one_shot.id)
            assert restored is not None and restored.enabled is True and restored.next_run_at == due_at
        finally:
            release_start.set()
            if not tick_task.done():
                tick_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await tick_task
            elif not tick_task.cancelled():
                tick_task.result()
    finally:
        release_start.set()
        await host.shutdown()


async def test_cron_console_rejects_huge_int_overflow_and_archive_confirm(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.agent_server.api_console import TOKEN_HEADER, build_console_router

    host = make_host(
        tmp_path,
        None,
        runtime_factory=scripted_runtime(lambda _spec: ScriptedLLM([])),
        task_agent_model=fake_model,
        decision_llm=FakeDecisionLLM(),
    )
    app = FastAPI()
    app.include_router(build_console_router(lambda: _async_val(host), token=lambda: "tok"))
    try:
        with TestClient(app) as client:
            headers = {TOKEN_HEADER: "tok"}
            huge = 10**400
            r_create = client.post(
                "/console/cron/jobs",
                headers=headers,
                json={"name": "Bad num", "schedule": "* * * * *", "prompt": "Hi", "expires_at": huge},
            )
            assert r_create.status_code == 400
            assert r_create.json()["detail"]["field"] == "expires_at"

            r_arch = client.post(
                "/console/space/entries/some-id/confirm",
                headers=headers,
                json={"project": "proj", "archive_year": "2025"},
            )
            assert r_arch.status_code == 400
    finally:
        await host.shutdown()


async def test_cron_cancelled_restore_does_not_undo_concurrent_disable(tmp_path):
    wall = [datetime(2026, 6, 1, 10, 0, 0).astimezone().timestamp()]
    mono = [100.0]
    ledger = Ledger(tmp_path / "ledger.db", clock=lambda: wall[0])
    in_dispatch = asyncio.Event()

    async def blocking_dispatch(job: CronJob, missed: int, manual: bool, still_wanted: Any) -> str | None:
        del job, missed, manual, still_wanted
        in_dispatch.set()
        await asyncio.sleep(60.0)
        return "c1"

    sched = CronScheduler(ledger, blocking_dispatch, clock=lambda: wall[0], monotonic=lambda: mono[0])
    sched.kick = lambda: None  # type: ignore[method-assign]
    tick_task: asyncio.Task[Any] | None = None
    tick_task2: asyncio.Task[Any] | None = None
    try:
        due_at = wall[0] + 60.0
        job = await sched.create_job(
            name="One-shot disabled mid-launch",
            schedule=str(due_at),
            prompt="Run once",
            lanlan_name="Lan",
            recurring=False,
        )
        # Advance clock once to make the job due, then keep clock frozen so updated_at matches!
        wall[0] = due_at + 1.0
        mono[0] += 61.0
        tick_task = asyncio.create_task(sched.tick())
        await asyncio.wait_for(in_dispatch.wait(), timeout=5.0)
        # User disables the one-shot job while launch is waiting (next_run_at is already None).
        disabled = await sched.update_job(job.id, enabled=False)
        assert disabled is not None and disabled.enabled is False and disabled.next_run_at is None
        # Now cancel the tick -> restore must see the newer revision and leave enabled=False intact!
        tick_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await tick_task
        after = await sched.get_job(job.id)
        assert after is not None
        assert after.enabled is False
        assert after.next_run_at is None

        # Renaming a one-shot job mid-launch (non-schedule metadata edit) must NOT block restore!
        in_dispatch.clear()
        due_at2 = wall[0] + 60.0
        job2 = await sched.create_job(
            name="Original name",
            schedule=str(due_at2),
            prompt="Run once",
            lanlan_name="Lan",
            recurring=False,
        )
        wall[0] = due_at2 + 1.0
        mono[0] += 61.0
        tick_task2 = asyncio.create_task(sched.tick())
        await asyncio.wait_for(in_dispatch.wait(), timeout=5.0)
        renamed = await sched.update_job(job2.id, name="Renamed mid-launch")
        assert renamed is not None and renamed.name == "Renamed mid-launch"
        tick_task2.cancel()
        with pytest.raises(asyncio.CancelledError):
            await tick_task2
        restored2 = await sched.get_job(job2.id)
        assert restored2 is not None
        assert restored2.name == "Renamed mid-launch"
        assert restored2.enabled is True
        assert restored2.next_run_at == due_at2
    finally:
        for task in (tick_task, tick_task2):
            if task is not None and not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
        await sched.close()
        await ledger.close()


async def test_cron_run_now_paused_does_not_clobber_dispatching_and_reconcile_marks_interrupted(tmp_path):
    wall = [datetime(2026, 6, 1, 10, 0, 0).astimezone().timestamp()]
    mono = [100.0]
    db_path = tmp_path / "ledger.db"
    ledger = Ledger(db_path, clock=lambda: wall[0])
    in_dispatch = asyncio.Event()

    async def slow_dispatch(job: CronJob, missed: int, manual: bool, still_wanted: Any) -> str | None:
        del job, missed, manual
        if callable(still_wanted) and not still_wanted():
            return None
        in_dispatch.set()
        await asyncio.sleep(60.0)
        return "c1"

    sched = CronScheduler(ledger, slow_dispatch, clock=lambda: wall[0], monotonic=lambda: mono[0])
    sched.kick = lambda: None  # type: ignore[method-assign]
    tick_task: asyncio.Task[Any] | None = None
    try:
        due_at = wall[0] + 60.0
        job = await sched.create_job(
            name="One-shot run_now race",
            schedule=str(due_at),
            prompt="Run once",
            lanlan_name="Lan",
            recurring=False,
        )
        wall[0] = due_at + 1.0
        mono[0] += 61.0
        tick_task = asyncio.create_task(sched.tick())
        await asyncio.wait_for(in_dispatch.wait(), timeout=5.0)
        # Hold scheduler, call run_now while paused -> must NOT overwrite last_status='dispatching'.
        sched.hold()
        manual_res = await sched.run_now(job.id)
        assert manual_res is not None and manual_res["status"] == "skipped"
        mid = await sched.get_job(job.id)
        assert mid is not None and mid.last_status == "dispatching"
        # Cancel tick -> restore must still succeed and restore enabled=True, next_run_at=due_at!
        tick_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await tick_task
        restored = await sched.get_job(job.id)
        assert restored is not None and restored.enabled is True and restored.next_run_at == due_at

        # Simulate crash leaving row in last_status='dispatching': fresh Ledger reconciles it to 'interrupted'.
        await ledger.cron_update(job.id, enabled=False, next_run_at=None, last_status="dispatching")
    finally:
        if tick_task is not None and not tick_task.done():
            tick_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await tick_task
        await sched.close()
        await ledger.close()

    reopened = Ledger(db_path, clock=lambda: wall[0])
    try:
        reconciled = await reopened.cron_get(job.id)
        assert reconciled is not None and reconciled.last_status == "interrupted"
    finally:
        await reopened.close()


async def test_cron_mid_batch_sleep_triggers_recovery_buffer_before_next_job(tmp_path):
    wall = [datetime(2026, 6, 1, 10, 0, 0).astimezone().timestamp()]
    mono = [100.0]
    dispatched: list[str] = []
    ledger = Ledger(tmp_path / "ledger.db", clock=lambda: wall[0])

    async def sleep_during_a(job: CronJob, missed: int, manual: bool, still_wanted: Any) -> str:
        del missed, manual, still_wanted
        dispatched.append(job.id)
        # Simulate OS suspend (wall jumps +180s while unbiased monotonic advances +1s).
        wall[0] += 180.0
        mono[0] += 1.0
        return f"c-{len(dispatched)}"

    sched = CronScheduler(ledger, sleep_during_a, clock=lambda: wall[0], monotonic=lambda: mono[0])
    sched.kick = lambda: None  # type: ignore[method-assign]
    try:
        due_at = wall[0] + 60.0
        job_a = await sched.create_job(name="A", schedule=str(due_at), prompt="A", lanlan_name="Lan", recurring=False)
        job_b = await sched.create_job(name="B", schedule=str(due_at + 1.0), prompt="B", lanlan_name="Lan", recurring=False)
        wall[0] = due_at + 5.0
        mono[0] += 65.0
        delay = await sched.tick()
        assert dispatched == [job_a.id]
        assert delay is not None and delay > 0.0
        b_after = await sched.get_job(job_b.id)
        assert b_after is not None and b_after.enabled is True
    finally:
        await sched.close()
        await ledger.close()


async def test_cron_manual_run_during_claim_survives_rollback_and_reschedule_stays_enabled(tmp_path):
    wall = [datetime(2026, 6, 1, 10, 0, 0).astimezone().timestamp()]
    mono = [100.0]
    ledger = Ledger(tmp_path / "ledger.db", clock=lambda: wall[0])
    in_auto_dispatch = asyncio.Event()

    async def dispatch(job: CronJob, missed: int, manual: bool, still_wanted: Any) -> str | None:
        del job, missed, still_wanted
        if manual:
            return "c-manual-ok"
        in_auto_dispatch.set()
        await asyncio.sleep(60.0)
        return "c-auto"

    sched = CronScheduler(ledger, dispatch, clock=lambda: wall[0], monotonic=lambda: mono[0])
    sched.kick = lambda: None  # type: ignore[method-assign]
    tick_task: asyncio.Task[Any] | None = None
    tick_task2: asyncio.Task[Any] | None = None
    try:
        # 1. Manual run_now succeeds while auto claim is waiting; rolling back auto claim
        # restores the schedule while preserving last_commission_id and last_status='dispatched'.
        due_at = wall[0] + 60.0
        job = await sched.create_job(
            name="Manual during claim",
            schedule=str(due_at),
            prompt="Run",
            lanlan_name="Lan",
            recurring=False,
        )
        wall[0] = due_at + 1.0
        mono[0] += 61.0
        tick_task = asyncio.create_task(sched.tick())
        await asyncio.wait_for(in_auto_dispatch.wait(), timeout=5.0)
        manual_res = await sched.run_now(job.id)
        assert manual_res is not None and manual_res["commission_id"] == "c-manual-ok"
        tick_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await tick_task
        after = await sched.get_job(job.id)
        assert after is not None
        assert after.enabled is True and after.next_run_at == due_at
        assert after.last_commission_id == "c-manual-ok"
        assert after.last_status == "dispatched"
        assert after.claim_token is None

        # 2. Rescheduling a claimed one-shot job without explicitly passing enabled=True
        # keeps it enabled on the new schedule even when the old auto dispatch is cancelled.
        in_auto_dispatch.clear()
        due_at2 = wall[0] + 60.0
        job2 = await sched.create_job(
            name="Reschedule mid-claim",
            schedule=str(due_at2),
            prompt="Run",
            lanlan_name="Lan",
            recurring=False,
        )
        wall[0] = due_at2 + 1.0
        mono[0] += 61.0
        tick_task2 = asyncio.create_task(sched.tick())
        await asyncio.wait_for(in_auto_dispatch.wait(), timeout=5.0)
        new_due = wall[0] + 300.0
        rescheduled = await sched.update_job(job2.id, schedule=str(new_due))
        assert rescheduled is not None and rescheduled.enabled is True and rescheduled.next_run_at == new_due
        tick_task2.cancel()
        with pytest.raises(asyncio.CancelledError):
            await tick_task2
        after2 = await sched.get_job(job2.id)
        assert after2 is not None and after2.enabled is True and after2.next_run_at == new_due
        assert after2.claim_token is None
    finally:
        for task in (tick_task, tick_task2):
            if task is not None and not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
        await sched.close()
        await ledger.close()


async def test_cron_post_claim_sleep_buffer_restores_and_expiry_in_tx_skips_insert(tmp_path):
    wall = [datetime(2026, 6, 1, 10, 0, 0).astimezone().timestamp()]
    mono = [100.0]
    ledger = Ledger(tmp_path / "ledger.db", clock=lambda: wall[0])
    dispatched: list[str] = []

    async def fake_dispatch(job: CronJob, missed: int, manual: bool, still_wanted: Any) -> str | None:
        del missed, manual, still_wanted
        dispatched.append(job.id)
        return "c1"

    sched = CronScheduler(ledger, fake_dispatch, clock=lambda: wall[0], monotonic=lambda: mono[0])
    sched.kick = lambda: None  # type: ignore[method-assign]
    try:
        due_at = wall[0] + 60.0
        job = await sched.create_job(
            name="Sleep during claim",
            schedule=str(due_at),
            prompt="Check",
            lanlan_name="Lan",
            recurring=False,
        )
        orig_claim = ledger.cron_claim

        async def sleeping_claim(*args: Any, **kwargs: Any) -> CronJob | None:
            res = await orig_claim(*args, **kwargs)
            # Simulate OS suspend occurring right during cron_claim before dispatch!
            wall[0] += 180.0
            mono[0] += 1.0
            return res

        ledger.cron_claim = sleeping_claim  # type: ignore[method-assign]
        wall[0] = due_at + 1.0
        mono[0] += 61.0
        delay = await sched.tick()
        assert dispatched == []
        assert delay is not None and delay > 0.0
        restored = await sched.get_job(job.id)
        assert restored is not None and restored.enabled is True and restored.next_run_at == due_at
        assert restored.claim_token is None

        ledger.cron_claim = orig_claim  # type: ignore[method-assign]
        # Expiry checked inside the ledger transaction distinguishes valid claim before expiry from rejection at expiry.
        exp_job = await sched.create_job(
            name="Tx expiry check",
            schedule=str(wall[0] + 30.0),
            prompt="Nope",
            lanlan_name="Lan",
            recurring=False,
            expires_at=wall[0] + 60.0,
        )
        claimed_exp = await ledger.cron_claim(
            exp_job.id,
            expected_next_run_at=exp_job.next_run_at,
            expected_updated_at=exp_job.updated_at,
            expected_revision=exp_job.revision,
            claim_token="tok-real-exp",
            enabled=False,
            next_run_at=None,
            last_status="dispatching",
        )
        assert claimed_exp is not None
        # At exact expires_at, the same real claim_token + schedule_revision MUST be rejected.
        expired_comm = await ledger.create_if_wanted(
            wanted=lambda: True,
            cron_claim_check=(
                claimed_exp.id,
                claimed_exp.claim_token,
                claimed_exp.schedule_revision,
                lambda: wall[0] + 60.0,
            ),
            lanlan_name="Lan",
            title="Expired in tx",
            dispatch_text="Nope",
            user_text="",
            source="cron",
            route="task_agent",
        )
        assert expired_comm is None
        assert await ledger.select(limit=10) == []
        # Before expires_at, the exact same real claim_token + schedule_revision IS accepted.
        valid_comm = await ledger.create_if_wanted(
            wanted=lambda: True,
            cron_claim_check=(
                claimed_exp.id,
                claimed_exp.claim_token,
                claimed_exp.schedule_revision,
                lambda: wall[0] + 59.0,
            ),
            lanlan_name="Lan",
            title="Valid before expiry",
            dispatch_text="Ok",
            user_text="",
            source="cron",
            route="task_agent",
        )
        assert valid_comm is not None
        assert len(await ledger.select(limit=10)) == 1
    finally:
        await sched.close()
        await ledger.close()


async def test_cron_round4_disable_then_reschedule_jitter_renewal_and_real_dispatch_tx_expiry(tmp_path):
    wall = [datetime(2026, 6, 1, 10, 0, 0).astimezone().timestamp()]
    mono = [100.0]
    ledger = Ledger(tmp_path / "ledger.db", clock=lambda: wall[0])
    in_dispatch = asyncio.Event()

    async def blocking_dispatch(job: CronJob, missed: int, manual: bool, still_wanted: Any) -> str | None:
        del job, missed, manual, still_wanted
        in_dispatch.set()
        await asyncio.sleep(60.0)
        return "c1"

    sched = CronScheduler(ledger, blocking_dispatch, clock=lambda: wall[0], monotonic=lambda: mono[0])
    sched.kick = lambda: None  # type: ignore[method-assign]
    tasks: list[asyncio.Task[Any]] = []
    try:
        # 1. Disable then reschedule without enabled=True must STAY disabled (Greptile P1 / R4 #2).
        due1 = wall[0] + 60.0
        j1 = await sched.create_job(name="Disable then edit", schedule=str(due1), prompt="P", lanlan_name="Lan", recurring=False)
        wall[0] = due1 + 1.0
        mono[0] += 61.0
        t1 = asyncio.create_task(sched.tick())
        tasks.append(t1)
        await asyncio.wait_for(in_dispatch.wait(), timeout=5.0)
        d1 = await sched.update_job(j1.id, enabled=False)
        assert d1 is not None and d1.enabled is False and d1.claim_token is None
        r1 = await sched.update_job(j1.id, schedule=str(wall[0] + 300.0))
        assert r1 is not None and r1.enabled is False and r1.next_run_at is None
        t1.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t1

        # 2. One-shot jitter_seconds-only edit during claim preserves restore path (R4 #3).
        in_dispatch.clear()
        due2 = wall[0] + 60.0
        j2 = await sched.create_job(name="One-shot jitter", schedule=str(due2), prompt="P", lanlan_name="Lan", recurring=False)
        wall[0] = due2 + 1.0
        mono[0] += 61.0
        t2 = asyncio.create_task(sched.tick())
        tasks.append(t2)
        await asyncio.wait_for(in_dispatch.wait(), timeout=5.0)
        await sched.update_job(j2.id, jitter_seconds=5.0)
        t2.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t2
        after2 = await sched.get_job(j2.id)
        assert after2 is not None and after2.enabled is True and after2.next_run_at == due2
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
        await sched.close()
        await ledger.close()

    # 3. Real _dispatch_cron_job cross-layer test: job expires right before SQLite tx -> 0 commissions;
    #    non-expired control creates commission cleanly (Nitpick + R4 #4/#5).
    wall2 = [datetime(2026, 6, 1, 10, 0, 0).astimezone().timestamp()]
    mono2 = [100.0]
    llm = ScriptedLLM([[call("report", {"status": "ready", "summary": "ok"}), finish("tool_calls")]])
    host = make_host(
        tmp_path / "host_tx_exp",
        None,
        runtime_factory=scripted_runtime(lambda _spec: llm),
        task_agent_model=fake_model,
        decision_llm=FakeDecisionLLM(),
    )
    host.cron._clock = lambda: wall2[0]
    host.cron._mono = lambda: mono2[0]
    host.cron.kick = lambda: None  # type: ignore[method-assign]
    try:
        j_exp = await host.create_cron_job(
            name="Expires before tx",
            schedule=str(wall2[0] + 30.0),
            prompt="Check",
            lanlan_name="Lan",
            recurring=False,
            expires_at=wall2[0] + 60.0,
        )
        orig_create_if_wanted = host.ledger.create_if_wanted

        async def advance_into_expiry(*args: Any, **kwargs: Any) -> Any:
            # Advance clock past expires_at AFTER pre-tx wanted() passed, right before SQLite tx runs!
            wall2[0] += 120.0
            mono2[0] += 120.0
            return await orig_create_if_wanted(*args, **kwargs)

        host.ledger.create_if_wanted = advance_into_expiry  # type: ignore[method-assign]
        res_exp = await host._dispatch_cron_job(j_exp, 0, False)
        assert res_exp is None
        assert await host.ledger.select(limit=10) == []

        # Positive control: extending expires_at in ledger allows dispatch even past original snapshot expiry.
        host.ledger.create_if_wanted = orig_create_if_wanted  # type: ignore[method-assign]
        await host.cron.update_job(j_exp.id, expires_at=wall2[0] + 3600.0)
        res_ok = await host._dispatch_cron_job(j_exp, 0, False)
        assert res_ok is not None
        await wait_status(host, res_ok, "done")
    finally:
        await host.shutdown()


async def test_cron_round5_dow_7_7_non_ascii_digits_run_now_switches_and_claim_lifecycle(tmp_path):
    # 1. 7-7 matches Sunday only ({0}); FRI-SUN still wraps; superscript digits raise CronExpressionError.
    assert parse_cron("0 9 * * 7-7").dows == frozenset({0})
    assert parse_cron("0 9 * * FRI-SUN").dows == frozenset({5, 6, 0})
    with pytest.raises(CronExpressionError):
        parse_cron("² * * * *")
    with pytest.raises(CronExpressionError):
        parse_cron("*/² * * * *")

    # 2. run_now respects enabled switch + disabling a claimed job mid-launch aborts runtime start.
    enabled_flag = [True]
    llm = ScriptedLLM([[call("report", {"status": "ready", "summary": "ran"}), finish("tool_calls")]])
    host = make_host(
        tmp_path / "r5_host",
        None,
        runtime_factory=scripted_runtime(lambda _spec: llm),
        task_agent_model=fake_model,
        decision_llm=FakeDecisionLLM(),
        enabled=lambda: enabled_flag[0],
    )
    wall_r5 = [datetime(2026, 6, 1, 10, 0, 0).astimezone().timestamp()]
    mono_r5 = [100.0]
    host.cron.kick = lambda: None  # type: ignore[method-assign]
    host.cron._clock = lambda: wall_r5[0]
    host.cron._monotonic = lambda: mono_r5[0]
    host.ledger._clock = lambda: wall_r5[0]
    dispatch_task: asyncio.Task[Any] | None = None
    release_submit = asyncio.Event()
    try:
        j = await host.create_cron_job(
            name="Switch check",
            schedule="* * * * *",
            prompt="Ping",
            lanlan_name="Lan",
            jitter_seconds=0.0,
        )
        assert j.next_run_at is not None
        enabled_flag[0] = False
        skipped = await host.run_cron_job_now(j.id)
        assert skipped is not None and skipped["status"] == "skipped" and skipped["commission_id"] is None
        assert await host.ledger.select(limit=10) == []

        # Disabling a real claimed job after create_if_wanted() returns prevents runtime start (Greptile P1).
        enabled_flag[0] = True
        entered_submit = asyncio.Event()
        orig_submit = host.task_agents.submit

        async def pause_submit(commission: Any, **kwargs: Any) -> bool:
            entered_submit.set()
            await release_submit.wait()
            return await orig_submit(commission, **kwargs)

        host.task_agents.submit = pause_submit  # type: ignore[method-assign]
        wall_r5[0] = j.next_run_at + 1.0
        mono_r5[0] += 61.0
        dispatch_task = asyncio.create_task(host.cron.tick())
        await asyncio.wait_for(entered_submit.wait(), timeout=5.0)
        await host.update_cron_job(j.id, enabled=False)
        release_submit.set()
        await asyncio.wait_for(dispatch_task, timeout=5.0)
        assert llm.requests == []
        cancelled = await host.ledger.select(limit=10)
        assert len(cancelled) == 1 and cancelled[0].status == "cancelled"

        # Session/project scope validation rejects mismatched project and derives project when unset.
        sess = await host.ledger.create_session(name="alpha-s", lanlan_name="Lan", kind="project", project="alpha")
        with pytest.raises(ValueError, match="session_project_mismatch"):
            await host.create_cron_job(
                name="Bad scope",
                schedule="0 * * * *",
                prompt="Check",
                lanlan_name="Lan",
                project="beta",
                session_id=sess.id,
            )
        derived = await host.create_cron_job(
            name="Derived scope",
            schedule="0 * * * *",
            prompt="Check",
            lanlan_name="Lan",
            session_id=sess.id,
        )
        assert derived.project == "alpha"
    finally:
        release_submit.set()
        if dispatch_task is not None and not dispatch_task.done():
            dispatch_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await dispatch_task
        await host.shutdown()

    # 3. Shortening/extending expires_at on claimed recurring jobs preserves active claim semantics (#8 & #9),
    #    and cancellation during post-dispatch cron_get restores unhanded-over one-shot job (#10).
    wall = [datetime(2026, 6, 1, 10, 0, 0).astimezone().timestamp()]
    mono = [100.0]
    ledger = Ledger(tmp_path / "r5_exp.db", clock=lambda: wall[0])
    in_dispatch = asyncio.Event()
    allow_finish = asyncio.Event()

    async def hold_dispatch(job: CronJob, missed: int, manual: bool, still_wanted: Any) -> str | None:
        del job, missed, manual, still_wanted
        in_dispatch.set()
        await allow_finish.wait()
        return None

    sched = CronScheduler(ledger, hold_dispatch, clock=lambda: wall[0], monotonic=lambda: mono[0])
    sched.kick = lambda: None  # type: ignore[method-assign]
    t1: asyncio.Task[Any] | None = None
    t2: asyncio.Task[Any] | None = None
    t3: asyncio.Task[Any] | None = None
    try:
        # Case #8: shorten expires_at from 12:00 to 10:30 while 10:00 run is claimed (next_run_at=11:00).
        j8 = await sched.create_job(
            name="Shorten expiry",
            schedule="0 * * * *",
            prompt="Hourly",
            lanlan_name="Lan",
            jitter_seconds=0.0,
            expires_at=wall[0] + 7200.0,
        )
        # Advance to 11:00:05 so first fire (11:00) is claimed and next_run_at becomes 12:00... make expires 13:00 first.
        await sched.update_job(j8.id, expires_at=wall[0] + 10800.0)
        wall[0] += 3605.0  # 11:00:05
        mono[0] += 3605.0
        t1 = asyncio.create_task(sched.tick())
        await asyncio.wait_for(in_dispatch.wait(), timeout=5.0)
        claimed8 = await sched.get_job(j8.id)
        assert claimed8 is not None and claimed8.claim_token is not None
        # Shorten expiry to 11:30 (still future relative to 11:00:05, before 12:00 next_run_at).
        shortened = await sched.update_job(j8.id, expires_at=wall[0] + 1800.0)
        assert shortened is not None
        assert shortened.claim_token == claimed8.claim_token
        assert shortened.schedule_revision == claimed8.schedule_revision
        assert shortened.enabled is False and shortened.next_run_at is None
        # Case #9: now extend expiry to 13:00 -> restores 12:00 next_run_at AND still keeps active claim_token!
        extended = await sched.update_job(j8.id, expires_at=wall[0] + 7200.0)
        assert extended is not None
        assert extended.claim_token == claimed8.claim_token
        assert extended.enabled is True and extended.next_run_at is not None
        t1.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t1

        # Case #10: cancellation during post-dispatch cron_get restores unhanded-over one-shot job.
        in_dispatch.clear()
        allow_finish.set()
        due10 = wall[0] + 60.0
        j10 = await sched.create_job(
            name="Cancel in post-dispatch",
            schedule=str(due10),
            prompt="Once",
            lanlan_name="Lan",
            recurring=False,
        )
        in_post_get = asyncio.Event()
        orig_get = ledger.cron_get

        async def blocking_get(jid: str) -> Any:
            if jid == j10.id:
                in_post_get.set()
                await asyncio.Future()
            return await orig_get(jid)

        ledger.cron_get = blocking_get  # type: ignore[method-assign]
        wall[0] = due10 + 1.0
        mono[0] += 61.0
        t3 = asyncio.create_task(sched.tick())
        await asyncio.wait_for(in_post_get.wait(), timeout=5.0)
        t3.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t3
        ledger.cron_get = orig_get  # type: ignore[method-assign]
        after10 = await sched.get_job(j10.id)
        assert after10 is not None and after10.enabled is True and after10.next_run_at == due10
    finally:
        allow_finish.set()
        for task in (t1, t2, t3):
            if task is not None and not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
        await sched.close()
        await ledger.close()


async def test_cron_round6_queued_launch_cancel_project_preserve_revision_conflict_catchup_and_ledger_err(tmp_path):
    # 1. Queued cron commission is cancelled (never started) if the job is disabled while waiting for a concurrency slot.
    wall_q = [datetime(2026, 6, 1, 10, 0, 0).astimezone().timestamp()]
    mono_q = [100.0]
    release_blocker = asyncio.Event()
    blocker_started = asyncio.Event()
    prompts_seen: list[str] = []

    class BlockingThenCountLLM:
        async def astream(self, messages: list[dict[str, Any]], **_overrides: Any) -> Any:
            text = " ".join(str(m.get("content", "")) for m in messages if isinstance(m, dict))
            prompts_seen.append(text)
            if "occupy slot" in text:
                blocker_started.set()
                await release_blocker.wait()
            for ev in [call("report", {"status": "ready", "summary": "done"}), finish("tool_calls")]:
                yield ev

    host = make_host(
        tmp_path / "r6_queued",
        None,
        runtime_factory=scripted_runtime(lambda _spec: BlockingThenCountLLM()),
        task_agent_model=fake_model,
        decision_llm=FakeDecisionLLM(),
    )
    host.task_agents._max_concurrent = 1
    host.cron.kick = lambda: None  # type: ignore[method-assign]
    host.cron._clock = lambda: wall_q[0]
    host.cron._monotonic = lambda: mono_q[0]
    host.ledger._clock = lambda: wall_q[0]
    try:
        # Occupy the sole concurrency slot.
        r_block = await host.dispatch("occupy slot", lanlan_name="Lan", lang="en")
        await asyncio.wait_for(blocker_started.wait(), timeout=5.0)
        # Create and fire a cron job -> queued behind the busy slot.
        qj = await host.create_cron_job(
            name="Queued cron",
            schedule="* * * * *",
            prompt="SHOULD_NOT_RUN_AFTER_DISABLE",
            lanlan_name="Lan",
            jitter_seconds=0.0,
        )
        assert qj.next_run_at is not None
        wall_q[0] = qj.next_run_at + 1.0
        mono_q[0] += 61.0
        await host.cron.tick()
        assert len(host.task_agents.queued) == 1
        queued_cid = host.task_agents.queued[0]
        # Disable the cron job while its commission sits in the queue!
        await host.update_cron_job(qj.id, enabled=False)
        # Release the blocker -> _start_next() must cancel the queued cron commission instead of launching it.
        release_blocker.set()
        await wait_status(host, r_block.commission_id, "done")
        cancelled_q = await wait_status(host, queued_cid, "cancelled")
        await host.task_agents.settle()
        assert cancelled_q is not None and cancelled_q.status == "cancelled"
        assert not any("SHOULD_NOT_RUN_AFTER_DISABLE" in p for p in prompts_seen)
    finally:
        release_blocker.set()
        await host.shutdown()

    # 2. update_job preserves session-derived project on explicit project=None, retries revision conflict vs concurrent disable,
    #    unifies catchup_ref for missed_runs + grace window, and shields claim restore on ledger error in unhanded-over finalization.
    wall = [datetime(2026, 6, 1, 10, 0, 0).astimezone().timestamp()]
    mono = [100.0]
    ledger = Ledger(tmp_path / "r6_cron.db", clock=lambda: wall[0])
    dispatched: list[str] = []

    async def dispatch_cb(job: CronJob, missed: int, manual: bool, still_wanted: Any) -> str | None:
        del missed, manual, still_wanted
        dispatched.append(job.id)
        if job.name == "SlowA":
            # Peer A takes 65s inside the same tick!
            wall[0] += 65.0
            mono[0] += 65.0
            return "c-slow-a"
        if job.name == "FailLedger":
            return None
        return f"c-{job.id}"

    sched = CronScheduler(ledger, dispatch_cb, clock=lambda: wall[0], monotonic=lambda: mono[0])
    sched.kick = lambda: None  # type: ignore[method-assign]
    try:
        # 2a. Explicit project=None on session-bound job keeps derived session project; unbound job clears project.
        sess = await ledger.create_session(name="alpha-s", lanlan_name="Lan", kind="project", project="alpha")
        bound = await sched.create_job(
            name="Bound", schedule="0 * * * *", prompt="p", lanlan_name="Lan", session_id=sess.id
        )
        assert bound.project == "alpha"
        kept_bound = await sched.update_job(bound.id, project=None)
        assert kept_bound is not None and kept_bound.project == "alpha"
        unbound = await sched.create_job(
            name="Unbound", schedule="0 * * * *", prompt="p", lanlan_name="Lan", project="alpha"
        )
        cleared_unbound = await sched.update_job(unbound.id, project=None)
        assert cleared_unbound is not None and cleared_unbound.project is None

        # 2b. Expiry extension does NOT overwrite a concurrent explicit disable (optimistic revision retry).
        race_job = await sched.create_job(
            name="Race disable",
            schedule="* * * * *",
            prompt="p",
            lanlan_name="Lan",
            jitter_seconds=0.0,
            expires_at=wall[0] + 90.0,
        )
        claimed_race = await ledger.cron_claim(
            race_job.id,
            expected_next_run_at=race_job.next_run_at,
            expected_updated_at=race_job.updated_at,
            expected_revision=race_job.revision,
            claim_token="tok-race",
            enabled=False,
            next_run_at=None,
            last_status="dispatching",
        )
        assert claimed_race is not None
        orig_update = ledger.cron_update
        injected = [False]

        async def racing_update(jid: str, **kwargs: Any) -> CronJob | None:
            if not injected[0] and jid == race_job.id and kwargs.get("preserve_claim") is True:
                injected[0] = True
                # Concurrent explicit disable commits first!
                await orig_update(jid, enabled=False, next_run_at=None)
            return await orig_update(jid, **kwargs)

        expected_expires = wall[0] + 7200.0
        ledger.cron_update = racing_update  # type: ignore[method-assign]
        try:
            res_race = await sched.update_job(race_job.id, expires_at=expected_expires)
        finally:
            ledger.cron_update = orig_update  # type: ignore[method-assign]
        assert injected[0] is True
        assert res_race is not None and res_race.enabled is False and res_race.claim_token is None
        assert res_race.expires_at == expected_expires

        # 2c. Slow peer A taking 65s in the same tick must NOT flip due-on-time peer B (catch_up=False)
        # into missed_skipped, while still counting the 10:01 occurrence skipped when advancing next_run_at.
        ja = await sched.create_job(
            name="SlowA", schedule="* * * * *", prompt="a", lanlan_name="Lan", jitter_seconds=1.0, catch_up=False
        )
        jb = await sched.create_job(
            name="PeerB", schedule="* * * * *", prompt="b", lanlan_name="Lan", jitter_seconds=2.0, catch_up=False
        )
        assert ja.next_run_at is not None and jb.next_run_at is not None and ja.next_run_at < jb.next_run_at
        wall[0] = jb.next_run_at + 5.0
        mono[0] += 65.0
        await sched.tick()
        assert ja.id in dispatched and jb.id in dispatched
        assert dispatched.index(ja.id) < dispatched.index(jb.id)
        jb_after = await sched.get_job(jb.id)
        assert jb_after is not None and jb_after.missed_count == 1 and jb_after.last_status == "dispatched"

        # 2d. Non-cancellation ledger error during unhanded-over finalization shields claim restore for one-shot job.
        due_err = wall[0] + 60.0
        j_err = await sched.create_job(
            name="FailLedger", schedule=str(due_err), prompt="once", lanlan_name="Lan", recurring=False
        )
        orig_get = ledger.cron_get
        boom_once = [False]

        async def flaky_get(jid: str) -> CronJob | None:
            if not boom_once[0] and jid == j_err.id:
                boom_once[0] = True
                raise RuntimeError("transient db blip")
            return await orig_get(jid)

        ledger.cron_get = flaky_get  # type: ignore[method-assign]
        try:
            wall[0] = due_err + 1.0
            mono[0] += 61.0
            await sched.tick()
        finally:
            ledger.cron_get = orig_get  # type: ignore[method-assign]
        j_err_after = await sched.get_job(j_err.id)
        assert j_err_after is not None and j_err_after.enabled is True and j_err_after.next_run_at == due_err
        assert j_err_after.claim_token is None
    finally:
        await sched.close()
        await ledger.close()


async def test_round7_queued_pause_resume_edit_rev_retryable_cancel_and_unstarted_restore(tmp_path):
    """Verify Round 7 cron/queue fixes: temporary pause preserves queued one-shot, user_edit_rev isolation,
    retryable cancel on ledger failure, _abort_own cleanup, and unstarted handed-over restore on cron_get error."""
    from nekopower.host.cron import _DispatchGuard
    from tests.unit.nekopower.fakes import call, finish
    from tests.unit.nekopower.host_fakes import FakeDecisionLLM, fake_model, make_host, scripted_runtime

    # 1. Temporary pause (NekoPower switched off) keeps a queued one-shot reminder alive and runs it on resume.
    switched_on = [True]
    blocker_gate = asyncio.Event()
    started_prompts: list[str] = []

    class GatedLLM:
        async def astream(self, messages: list[Any], **_overrides: Any):
            text = " ".join(str(m.get("content", "")) for m in messages if isinstance(m, dict))
            started_prompts.append(text)
            if "BLOCKER_TASK" in text:
                await blocker_gate.wait()
            for ev in [call("report", {"status": "ready", "summary": "done"}), finish("tool_calls")]:
                yield ev

    host = make_host(
        tmp_path / "host_r7_pause",
        None,
        runtime_factory=scripted_runtime(lambda _spec: GatedLLM()),
        task_agent_model=fake_model,
        decision_llm=FakeDecisionLLM(),
        enabled=lambda: switched_on[0],
    )
    host.task_agents._max_concurrent = 1
    host.cron.kick = lambda: None  # type: ignore[method-assign]
    try:
        blocker, _ = await host.ledger.create(
            lanlan_name="Lan", title="Blocker", dispatch_text="BLOCKER_TASK", user_text="", source="dispatch", route="task_agent"
        )
        assert await host.task_agents.submit(blocker) is True
        deadline = asyncio.get_running_loop().time() + 5.0
        while not any("BLOCKER_TASK" in p for p in started_prompts) and asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(0.02)

        due_at = float(host.cron._clock()) + 1.0
        reminder = await host.create_cron_job(
            name="OneShotReminder", schedule=str(due_at), prompt="ONE_SHOT_PING", lanlan_name="Lan", recurring=False
        )
        # Wait until reminder is claimed and queued behind blocker.
        rem_cid = await host._dispatch_cron_job(
            (await host.ledger.cron_claim(
                reminder.id,
                expected_next_run_at=reminder.next_run_at,
                expected_updated_at=reminder.updated_at,
                expected_revision=reminder.revision,
                claim_token="tok-r7",
                enabled=False,
                next_run_at=None,
                last_status="dispatching",
            )) or reminder,
            0,
            False,
        )
        assert rem_cid is not None and rem_cid in host.task_agents.queued

        # Temporarily switch NekoPower OFF, then free the blocker slot -> reminder MUST stay queued (not cancelled)!
        switched_on[0] = False
        blocker_gate.set()
        deadline = asyncio.get_running_loop().time() + 5.0
        while host.task_agents.running and asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(0.02)
        await asyncio.sleep(0.05)
        rem_row = await host.ledger.get(rem_cid)
        assert rem_row is not None and rem_row.status == "queued"
        assert rem_cid in host.task_agents.queued
        assert host.task_agents.has_deferred_queued() is True
        # CronScheduler keeps polling even though next_due is None while deferred queued work exists.
        assert await host.cron.tick() is not None

        # Re-enable NekoPower and tick -> deferred one-shot reminder resumes and completes!
        switched_on[0] = True
        await host.cron.tick()
        deadline = asyncio.get_running_loop().time() + 5.0
        while asyncio.get_running_loop().time() < deadline:
            row_now = await host.ledger.get(rem_cid)
            if row_now is not None and row_now.status == "done":
                break
            await asyncio.sleep(0.02)
        rem_done = await host.ledger.get(rem_cid)
        assert rem_done is not None and rem_done.status == "done"
        assert any("ONE_SHOT_PING" in p for p in started_prompts)
        deadline = asyncio.get_running_loop().time() + 5.0
        while host.task_agents.running and asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(0.02)
        await host.task_agents.settle()

        # 2. user_edit_rev isolation: automatic subsequent claim disabling future runs does NOT cancel an
        # earlier unexpired queued run, whereas rescheduling & re-enabling a one-shot DOES cancel it.
        now_t = 1_760_100_000.0
        rec_job = await host.ledger.cron_create(
            name="RecExp",
            schedule="* * * * *",
            recurring=True,
            prompt="rec",
            lanlan_name="Lan",
            enabled=True,
            next_run_at=now_t,
            expires_at=now_t + 105.0,
        )
        edit_rev_0 = host.ledger.cron_user_edit_rev(rec_job.id)
        assert edit_rev_0 is not None
        # Subsequent automatic claim sets enabled=False (next run past expires_at) without bumping user_edit_rev.
        claimed_final = await host.ledger.cron_claim(
            rec_job.id,
            expected_next_run_at=rec_job.next_run_at,
            expected_updated_at=rec_job.updated_at,
            expected_revision=rec_job.revision,
            claim_token="tok-final",
            enabled=False,
            next_run_at=None,
            last_status="dispatching",
        )
        assert claimed_final is not None and claimed_final.enabled is False
        assert host.ledger.cron_queued_live(rec_job.id, edit_rev_0, now_t + 70.0) is True
        assert host.ledger.cron_queued_live(rec_job.id, edit_rev_0, now_t + 106.0) is False

        # One-shot rescheduled & re-enabled bumps user_edit_rev -> cancels old queued run.
        one_job = await host.ledger.cron_create(
            name="OneResched",
            schedule=str(now_t + 60.0),
            recurring=False,
            prompt="once",
            lanlan_name="Lan",
            enabled=True,
            next_run_at=now_t + 60.0,
        )
        one_rev = host.ledger.cron_user_edit_rev(one_job.id)
        assert one_rev is not None
        await host.ledger.cron_claim(
            one_job.id,
            expected_next_run_at=one_job.next_run_at,
            expected_updated_at=one_job.updated_at,
            expected_revision=one_job.revision,
            claim_token="tok-one",
            enabled=False,
            next_run_at=None,
            last_status="dispatching",
        )
        await host.ledger.cron_update(one_job.id, schedule=str(now_t + 600.0), enabled=True, next_run_at=now_t + 600.0)
        assert host.ledger.cron_queued_live(one_job.id, one_rev, now_t + 65.0) is False

        # 3. Retryable cancel when ledger.transition fails in _start_next() + _abort_own cleanup.
        q_fail, _ = await host.ledger.create(
            lanlan_name="Lan", title="CancelFail", dispatch_text="never run", user_text="", source="cron", route="task_agent"
        )
        q_abort, _ = await host.ledger.create(
            lanlan_name="Lan", title="AbortMe", dispatch_text="abort", user_text="", source="cron", route="task_agent"
        )
        await host.task_agents._give_session(q_fail)
        await host.task_agents._give_session(q_abort)
        host.task_agents._queue.append(q_fail.id)
        host.task_agents._queued_wanted[q_fail.id] = lambda: False
        host.task_agents._queue.append(q_abort.id)
        host.task_agents._queued_wanted[q_abort.id] = lambda: True
        host.task_agents._queued_ready[q_abort.id] = lambda: False
        await host.task_agents._abort_own(q_abort.id)
        assert q_abort.id not in host.task_agents._queued_wanted
        assert q_abort.id not in host.task_agents._queued_ready

        orig_transition = host.ledger.transition
        fail_once = [True]

        async def flaky_transition(cid: str, status: str, **kwargs: Any) -> Any:
            if cid == q_fail.id and status == "cancelled" and fail_once[0]:
                fail_once[0] = False
                raise RuntimeError("transient sqlite lock")
            return await orig_transition(cid, status, **kwargs)

        host.ledger.transition = flaky_transition  # type: ignore[method-assign]
        try:
            await host.task_agents._start_next()
            # Transient failure kept q_fail queued & retryable without starting it.
            assert fail_once[0] is False
            assert q_fail.id in host.task_agents.queued
            assert q_fail.id not in host.task_agents.running
            # Retry succeeds and cancels q_fail cleanly.
            await host.task_agents._start_next()
        finally:
            host.ledger.transition = orig_transition  # type: ignore[method-assign]
        assert q_fail.id not in host.task_agents.queued
        q_fail_row = await host.ledger.get(q_fail.id)
        assert q_fail_row is not None and q_fail_row.status == "cancelled"
    finally:
        await host.shutdown()

    # 4. Handed-over one-shot job with explicit retryable unstarted result is restored even if cron_get() fails.
    wall2 = [1_760_200_000.0]
    mono2 = [100.0]
    ledger2 = Ledger(tmp_path / "r7_restore.db", clock=lambda: wall2[0])
    guard_seen = [False]

    async def handed_over_but_unstarted(job: CronJob, missed: int, manual: bool, wanted: Any) -> str | None:
        del job, missed, manual
        if isinstance(wanted, _DispatchGuard):
            guard_seen[0] = True
            wanted.mark_handed_over()
            await wanted.report_launch_result(False, None, retryable=True)
        return None

    sched2 = CronScheduler(
        ledger2,
        handed_over_but_unstarted,
        clock=lambda: wall2[0],
        monotonic=lambda: mono2[0],
        poll_fallback_seconds=30.0,
    )
    sched2.kick = lambda: None  # type: ignore[method-assign]
    try:
        due2 = wall2[0] + 30.0
        j2 = await sched2.create_job(
            name="UnstartedOnce", schedule=str(due2), prompt="once", lanlan_name="Lan", recurring=False
        )
        orig_get2 = ledger2.cron_get
        boom2 = [True]

        async def fail_get_once(jid: str) -> CronJob | None:
            if jid == j2.id and boom2[0]:
                boom2[0] = False
                raise RuntimeError("transient cron_get error")
            return await orig_get2(jid)

        ledger2.cron_get = fail_get_once  # type: ignore[method-assign]
        try:
            wall2[0] = due2 + 1.0
            mono2[0] += 31.0
            await sched2.tick()
        finally:
            ledger2.cron_get = orig_get2  # type: ignore[method-assign]
        assert guard_seen[0] is True
        assert boom2[0] is False
        j2_after = await sched2.get_job(j2.id)
        assert j2_after is not None and j2_after.enabled is True and j2_after.next_run_at == due2
        assert j2_after.claim_token is None
    finally:
        await sched2.close()
        await ledger2.close()


@pytest.mark.asyncio
async def test_round8_cron_launch_outcomes_manual_disable_and_deferred_resilience(tmp_path: Path) -> None:
    """Verify Round 8 fixes: hard start failures do not spin-restore, post-prompt steer errors settle
    without re-dispatch, paused ticks poke pending cancel retries, slow peers keep catch-up prompts
    accurate, post-queue manual disables cancel runs, and deferred shutdown/close errors stay safe."""
    from nekopower.host.cron import _DispatchGuard
    from tests.unit.nekopower.fakes import ScriptedLLM, call, finish
    from tests.unit.nekopower.host_fakes import FakeDecisionLLM, fake_model, make_host, scripted_runtime

    # 1. Hard start failure (no model) must NOT restore next_run_at or spin-create commissions (4730450047).
    wall = [1_760_300_000.0]
    mono = [10.0]

    async def no_model() -> dict[str, Any]:
        return {}

    host_nomodel = make_host(
        tmp_path / "r8_nomodel",
        None,
        runtime_factory=scripted_runtime(lambda _spec: ScriptedLLM([])),
        task_agent_model=no_model,
        decision_llm=FakeDecisionLLM(),
    )
    host_nomodel.cron._clock = lambda: wall[0]
    host_nomodel.cron._mono = lambda: mono[0]
    host_nomodel.cron.kick = lambda: None  # type: ignore[method-assign]
    try:
        due = wall[0] + 30.0
        job_nm = await host_nomodel.create_cron_job(
            name="NoModelOnce", schedule=str(due), prompt="fail once", lanlan_name="Lan", recurring=False
        )
        wall[0] = due + 1.0
        mono[0] += 31.0
        await host_nomodel.cron.tick()
        j_after = await host_nomodel.ledger.cron_get(job_nm.id)
        assert j_after is not None
        assert j_after.enabled is False and j_after.next_run_at is None
        assert j_after.last_status == "failed" and j_after.claim_token is None
        first_count = await host_nomodel.ledger.run(
            lambda conn: int(conn.execute("SELECT COUNT(*) FROM commissions").fetchone()[0])
        )
        assert first_count == 1
        # Next tick must NOT create a second commission.
        wall[0] += 60.0
        mono[0] += 60.0
        await host_nomodel.cron.tick()
        second_count = await host_nomodel.ledger.run(
            lambda conn: int(conn.execute("SELECT COUNT(*) FROM commissions").fetchone()[0])
        )
        assert second_count == first_count
    finally:
        await host_nomodel.shutdown()

    # 2. Opening prompt delivered + post-prompt steer throws -> settle as dispatched, never re-dispatch (4730450047).
    wall_st = [1_760_310_000.0]
    mono_st = [10.0]
    host_steer = make_host(
        tmp_path / "r8_steer",
        None,
        runtime_factory=scripted_runtime(
            lambda _spec: ScriptedLLM([[call("report", {"status": "ready", "summary": "done"}), finish("tool_calls")]])
        ),
        task_agent_model=fake_model,
        decision_llm=FakeDecisionLLM(),
    )
    host_steer.cron._clock = lambda: wall_st[0]
    host_steer.cron._mono = lambda: mono_st[0]
    host_steer.cron.kick = lambda: None  # type: ignore[method-assign]
    try:
        due_st = wall_st[0] + 30.0
        job_st = await host_steer.create_cron_job(
            name="SteerBoomOnce", schedule=str(due_st), prompt="run once", lanlan_name="Lan", recurring=False
        )
        orig_send = host_steer.task_agents._send_text
        steer_failed = [False]

        async def boom_on_steer(runtime: Any, session: Any, command: str, text: str, **kw: Any) -> bool:
            if command == "prompt":
                res = await orig_send(runtime, session, command, text, **kw)
                # Enqueue a note that will be steered right after the opening prompt succeeds.
                host_steer.task_agents._notes.setdefault(session.commission_id, []).append("late steer")
                return res
            if command == "steer":
                steer_failed[0] = True
                raise RuntimeError("transient steer write error")
            return await orig_send(runtime, session, command, text, **kw)

        host_steer.task_agents._send_text = boom_on_steer  # type: ignore[method-assign]
        try:
            wall_st[0] = due_st + 1.0
            mono_st[0] += 31.0
            await host_steer.cron.tick()
            await host_steer.task_agents.settle()
        finally:
            host_steer.task_agents._send_text = orig_send  # type: ignore[method-assign]
        assert steer_failed[0] is True
        j_st = await host_steer.ledger.cron_get(job_st.id)
        assert j_st is not None
        assert j_st.enabled is False and j_st.next_run_at is None
        assert j_st.last_status == "dispatched" and j_st.last_commission_id is not None
        assert (
            await host_steer.ledger.run(
                lambda conn: int(conn.execute("SELECT COUNT(*) FROM commissions").fetchone()[0])
            )
            == 1
        )
        # Next tick must NOT re-dispatch the already-prompted job.
        wall_st[0] += 60.0
        mono_st[0] += 60.0
        await host_steer.cron.tick()
        assert (
            await host_steer.ledger.run(
                lambda conn: int(conn.execute("SELECT COUNT(*) FROM commissions").fetchone()[0])
            )
            == 1
        )
    finally:
        await host_steer.shutdown()

    # 3. Cancelled after handoff + retryable unstarted + transient cron_get failure still restores (4730450044),
    #    paused tick calls on_active when queued (4730450037), and slow peer passes eligible_missed=0 (4730450040).
    wall_c = [1_760_320_000.0]
    mono_c = [100.0]
    ledger_c = Ledger(tmp_path / "r8_cron.db", clock=lambda: wall_c[0])
    enabled_flag = [True]
    has_q = [True]
    pokes = [0]
    dispatched_missed: list[tuple[str, int]] = []
    cancel_entered = asyncio.Event()
    proceed_launch = asyncio.Event()
    captured_guard: list[_DispatchGuard] = []

    async def multi_dispatch(job: CronJob, missed: int, manual: bool, wanted: Any) -> str | None:
        del manual
        dispatched_missed.append((job.name, missed))
        if job.name == "CancelAfterHandoff":
            assert isinstance(wanted, _DispatchGuard)
            wanted.mark_handed_over()
            captured_guard.append(wanted)
            cancel_entered.set()
            await proceed_launch.wait()
            return "c-unused"
        if job.name == "SlowPeer":
            wall_c[0] += 65.0
            mono_c[0] += 65.0
            return "c-slow"
        return "c-peer"

    sched_c = CronScheduler(
        ledger_c,
        multi_dispatch,
        clock=lambda: wall_c[0],
        monotonic=lambda: mono_c[0],
        enabled=lambda: enabled_flag[0],
        on_active=lambda: pokes.__setitem__(0, pokes[0] + 1),
        has_queued=lambda: has_q[0],
        poll_fallback_seconds=30.0,
    )
    sched_c.kick = lambda: None  # type: ignore[method-assign]
    try:
        # 3a. Paused tick pokes on_active when queued items exist.
        enabled_flag[0] = False
        assert await sched_c.tick() == 30.0
        assert pokes[0] == 1
        enabled_flag[0] = True
        has_q[0] = False

        # 3b. Slow peer in same tick: FastPeer gets missed=0 in prompt while missed_count records 1 skipped slot.
        base_min = (int(wall_c[0]) // 60) * 60 + 60.0
        j_slow = await sched_c.create_job(
            name="SlowPeer", schedule="* * * * *", prompt="slow", lanlan_name="Lan", recurring=True, jitter_seconds=1.0
        )
        j_fast = await sched_c.create_job(
            name="FastPeer", schedule="* * * * *", prompt="fast", lanlan_name="Lan", recurring=True, jitter_seconds=2.0
        )
        wall_c[0] = base_min + 3.0
        mono_c[0] += (wall_c[0] - 1_760_320_000.0)
        await sched_c.tick()
        assert ("FastPeer", 0) in dispatched_missed
        fast_row = await ledger_c.cron_get(j_fast.id)
        assert fast_row is not None and fast_row.missed_count == 1
        await sched_c.delete_job(j_slow.id)
        await sched_c.delete_job(j_fast.id)

        # 3c. Cancelled after handoff + cron_get error during _finalize_unstarted restores via shielded fallback.
        due_c = wall_c[0] + 20.0
        j_can = await sched_c.create_job(
            name="CancelAfterHandoff", schedule=str(due_c), prompt="once", lanlan_name="Lan", recurring=False
        )
        wall_c[0] = due_c + 1.0
        mono_c[0] += 21.0
        tick_task = asyncio.create_task(sched_c.tick())
        wait_entered = asyncio.create_task(cancel_entered.wait())
        try:
            done, pending = await asyncio.wait(
                {tick_task, wait_entered}, timeout=5.0, return_when=asyncio.FIRST_COMPLETED
            )
            for p in pending:
                if p is wait_entered:
                    p.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await p
            if tick_task in done:
                raise AssertionError(f"tick_task finished before handoff: {tick_task.result()!r}")
            assert wait_entered in done, "timed out waiting for CancelAfterHandoff handoff"
            tick_task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await tick_task
        finally:
            if not wait_entered.done():
                wait_entered.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await wait_entered
            if not tick_task.done():
                tick_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await tick_task
        orig_get_c = ledger_c.cron_get
        boom_c = [True]

        async def fail_get_c(jid: str) -> CronJob | None:
            if jid == j_can.id and boom_c[0]:
                boom_c[0] = False
                raise RuntimeError("transient read failure")
            return await orig_get_c(jid)

        ledger_c.cron_get = fail_get_c  # type: ignore[method-assign]
        try:
            await captured_guard[0].report_launch_result(False, None, retryable=True)
        finally:
            ledger_c.cron_get = orig_get_c  # type: ignore[method-assign]
        assert boom_c[0] is False
        j_can_after = await ledger_c.cron_get(j_can.id)
        assert j_can_after is not None and j_can_after.enabled is True and j_can_after.next_run_at == due_c
    finally:
        await sched_c.close()
        await ledger_c.close()

    # 4. Manual queued job respects post-queue explicit disable even if re-enabled later (4730556194),
    #    while already-disabled run_now works (both ledger predicate and host-level queue test).
    ledger_m = Ledger(tmp_path / "r8_manual.db")
    try:
        jm_dis = await ledger_m.cron_create(
            name="AlreadyDisabled", schedule="* * * * *", prompt="hi", lanlan_name="Lan", enabled=False, next_run_at=None
        )
        rev_dis = ledger_m.cron_manual_disable_rev(jm_dis.id)
        assert rev_dis is not None
        assert ledger_m.cron_manual_queued_live(jm_dis.id, rev_dis) is True
        jm_en = await ledger_m.cron_create(
            name="LaterDisabled", schedule="* * * * *", prompt="hi", lanlan_name="Lan", enabled=True, next_run_at=9e9
        )
        rev_en = ledger_m.cron_manual_disable_rev(jm_en.id)
        assert rev_en is not None
        assert ledger_m.cron_manual_queued_live(jm_en.id, rev_en) is True
        await ledger_m.cron_update(jm_en.id, enabled=False)
        assert ledger_m.cron_manual_queued_live(jm_en.id, rev_en) is False
        # Re-enabling must NOT revive the previously invalidated queued manual request.
        await ledger_m.cron_update(jm_en.id, enabled=True)
        assert ledger_m.cron_manual_queued_live(jm_en.id, rev_en) is False
    finally:
        await ledger_m.close()

    # 4b. Host-level queued manual run_now(): disable+re-enable while busy cancels old run without prompt;
    #     run_now() on an already-disabled job still launches once slot frees.
    gate_m = asyncio.Event()
    prompts_m: list[str] = []

    class ManualGateLLM:
        async def astream(self, messages: list[Any], **_overrides: Any):
            txt = " ".join(str(m.get("content", "")) for m in messages if isinstance(m, dict))
            prompts_m.append(txt)
            if "BLOCKER_M" in txt:
                await gate_m.wait()
            for ev in [call("report", {"status": "ready", "summary": "ok"}), finish("tool_calls")]:
                yield ev

    host_mq = make_host(
        tmp_path / "r9_manual_host",
        None,
        runtime_factory=scripted_runtime(lambda _spec: ManualGateLLM()),
        task_agent_model=fake_model,
        decision_llm=FakeDecisionLLM(),
    )
    host_mq.task_agents._max_concurrent = 1
    host_mq.cron.kick = lambda: None  # type: ignore[method-assign]
    try:
        blk_m, _ = await host_mq.ledger.create(
            lanlan_name="Lan", title="blk", dispatch_text="BLOCKER_M", source="dispatch", route="task_agent"
        )
        assert await host_mq.task_agents.submit(blk_m) is True
        deadline_m = asyncio.get_running_loop().time() + 5.0
        while not any("BLOCKER_M" in p for p in prompts_m) and asyncio.get_running_loop().time() < deadline_m:
            await asyncio.sleep(0.02)

        j_tog = await host_mq.create_cron_job(
            name="ToggleManual", schedule="0 * * * *", prompt="SHOULD_NOT_RUN_MANUAL", lanlan_name="Lan"
        )
        res_tog = await host_mq.run_cron_job_now(j_tog.id)
        assert res_tog is not None and res_tog["commission_id"] is not None
        cid_tog = res_tog["commission_id"]
        assert cid_tog in host_mq.task_agents.queued
        # Disable then re-enable while still queued -> old manual run stays permanently cancelled!
        await host_mq.update_cron_job(j_tog.id, enabled=False)
        await host_mq.update_cron_job(j_tog.id, enabled=True)

        j_pre_dis = await host_mq.create_cron_job(
            name="PreDisabledManual", schedule="0 * * * *", prompt="PRE_DISABLED_SHOULD_RUN", lanlan_name="Lan"
        )
        await host_mq.update_cron_job(j_pre_dis.id, enabled=False)
        res_pre = await host_mq.run_cron_job_now(j_pre_dis.id)
        assert res_pre is not None and res_pre["commission_id"] is not None
        cid_pre = res_pre["commission_id"]

        gate_m.set()
        deadline_m = asyncio.get_running_loop().time() + 8.0
        while asyncio.get_running_loop().time() < deadline_m:
            r_tog = await host_mq.ledger.get(cid_tog)
            r_pre = await host_mq.ledger.get(cid_pre)
            if r_tog is not None and r_tog.status == "cancelled" and r_pre is not None and r_pre.status == "done":
                break
            await asyncio.sleep(0.02)
        await host_mq.task_agents.settle()
        r_tog = await host_mq.ledger.get(cid_tog)
        r_pre = await host_mq.ledger.get(cid_pre)
        assert r_tog is not None and r_tog.status == "cancelled"
        assert not any("SHOULD_NOT_RUN_MANUAL" in p for p in prompts_m)
        assert r_pre is not None and r_pre.status == "done"
        assert any("PRE_DISABLED_SHOULD_RUN" in p for p in prompts_m)
    finally:
        gate_m.set()
        await host_mq.shutdown()

    # 4c. Auto failure must NOT clobber concurrent manual run_now() last_commission_id (4730556180),
    #     and retryable_unstarted takes precedence over unrelated dispatch exception (4730556183).
    wall_r9 = [1_760_350_000.0]
    mono_r9 = [10.0]
    ledger_r9 = Ledger(tmp_path / "r9_cron_edge.db", clock=lambda: wall_r9[0])
    try:
        j_clob = await ledger_r9.cron_create(
            name="NoClobberManual",
            schedule=str(wall_r9[0] + 10.0),
            recurring=False,
            prompt="auto",
            lanlan_name="Lan",
            enabled=True,
            next_run_at=wall_r9[0] + 10.0,
        )
        claimed_a = await ledger_r9.cron_claim(
            j_clob.id,
            expected_next_run_at=j_clob.next_run_at,
            expected_updated_at=j_clob.updated_at,
            expected_revision=j_clob.revision,
            claim_token="tok-auto-A",
            enabled=False,
            next_run_at=None,
            last_run_at=wall_r9[0] + 10.0,
            last_status="dispatching",
        )
        assert claimed_a is not None
        # Manual run B finishes and records its own dispatched status & commission ID.
        await ledger_r9.cron_update(
            j_clob.id, last_run_at=wall_r9[0] + 12.0, last_commission_id="cid-manual-B", last_status="dispatched"
        )
        # Auto run A now fails and finalizes with only_if_dispatching_status=True.
        after_a_fail = await ledger_r9.cron_update(
            j_clob.id,
            clear_claim_token="tok-auto-A",
            only_if_dispatching_status=True,
            last_status="failed",
            last_commission_id="cid-auto-A",
        )
        assert after_a_fail is not None
        assert after_a_fail.claim_token is None
        assert after_a_fail.last_status == "dispatched"
        assert after_a_fail.last_commission_id == "cid-manual-B"
        assert after_a_fail.last_run_at == wall_r9[0] + 12.0

        guard_seen = [False]
        reached_raise = [False]

        async def retryable_then_boom(job: CronJob, missed: int, manual: bool, wanted: Any) -> str | None:
            del job, missed, manual
            if isinstance(wanted, _DispatchGuard):
                guard_seen[0] = True
                wanted.mark_handed_over()
                await wanted.report_launch_result(False, None, retryable=True)
            reached_raise[0] = True
            raise RuntimeError("unrelated _start_next DB error")

        sched_r9 = CronScheduler(
            ledger_r9, retryable_then_boom, clock=lambda: wall_r9[0], monotonic=lambda: mono_r9[0]
        )
        sched_r9.kick = lambda: None  # type: ignore[method-assign]
        try:
            due_r9 = wall_r9[0] + 30.0
            j_ret = await sched_r9.create_job(
                name="RetryableOverDispatchErr", schedule=str(due_r9), prompt="remind", lanlan_name="Lan", recurring=False
            )
            wall_r9[0] = due_r9 + 1.0
            mono_r9[0] += 31.0
            await sched_r9.tick()
            assert guard_seen[0] is True
            assert reached_raise[0] is True
            j_ret_after = await ledger_r9.cron_get(j_ret.id)
            assert j_ret_after is not None and j_ret_after.enabled is True and j_ret_after.next_run_at == due_r9
        finally:
            await sched_r9.close()
    finally:
        await ledger_r9.close()

    # 5. _requeue_deferred returns False when closed (4730450084) & transient runtime.close failure preserves
    #    deferred queue predicates (4730450086).
    host_def = make_host(
        tmp_path / "r8_deferred",
        None,
        runtime_factory=scripted_runtime(
            lambda _spec: ScriptedLLM([[call("report", {"status": "ready", "summary": "ok"}), finish("tool_calls")]])
        ),
        task_agent_model=fake_model,
        decision_llm=FakeDecisionLLM(),
    )
    try:
        c_def, _ = await host_def.ledger.create(
            lanlan_name="Lan", title="def", dispatch_text="go", source="cron", route="task_agent"
        )
        c_def, sess_def = await host_def.ledger.give_session(c_def.id, kind="single", name="def", duty="def")
        host_def.task_agents._session_of[c_def.id] = sess_def.id
        assert host_def.task_agents._take_place(c_def.id) is True
        # Flip paused right after runtime.start() and make the first runtime.close() fail once.
        ready_flag = [True]
        orig_close_session = host_def.task_agents._close_session
        fail_close_once = [True]

        async def flaky_close_session(session_obj: Any) -> None:
            if fail_close_once[0]:
                fail_close_once[0] = False
                raise RuntimeError("transient close error")
            await orig_close_session(session_obj)

        orig_choose = host_def.task_agents._choose_runtime

        async def pause_after_start(*args: Any, **kwargs: Any) -> Any:
            rname, rt, fb = await orig_choose(*args, **kwargs)
            orig_rt_start = rt.start

            async def wrapped_start(spec: Any) -> Any:
                res = await orig_rt_start(spec)
                ready_flag[0] = False
                return res

            rt.start = wrapped_start  # type: ignore[method-assign]
            return rname, rt, fb

        host_def.task_agents._choose_runtime = pause_after_start  # type: ignore[method-assign]
        host_def.task_agents._close_session = flaky_close_session  # type: ignore[method-assign]
        try:
            started_def = await host_def.task_agents._start(
                c_def.id, still_wanted=lambda: True, still_ready=lambda: ready_flag[0]
            )
            assert started_def is False
            await host_def.task_agents.settle()
        finally:
            host_def.task_agents._choose_runtime = orig_choose  # type: ignore[method-assign]
            host_def.task_agents._close_session = orig_close_session  # type: ignore[method-assign]
        assert fail_close_once[0] is False
        # Still queued with predicates preserved (did NOT start while ready_flag is False!).
        assert c_def.id in host_def.task_agents.queued
        assert c_def.id in host_def.task_agents._queued_ready
        assert c_def.id in host_def.task_agents._queued_wanted
        c_def_row = await host_def.ledger.get(c_def.id)
        assert c_def_row is not None and c_def_row.status == "queued"

        # 5b. _requeue_deferred returns False when closed.
        host_def.task_agents._closed = True
        assert (
            host_def.task_agents._requeue_deferred(
                c_def.id, sess_def.id, prompt=None, still_wanted=lambda: True, still_ready=lambda: False
            )
            is False
        )
        host_def.task_agents._closed = False

        # 6. Schedule update that derives enabled=False past expires_at must NOT invalidate a
        #    queued manual run_now(), while an explicit enabled=False still invalidates it (4730641910);
        #    and manual dispatch cancellation after on_handoff must NOT cancel the running commission (service.py:2506).
        now_r11 = float(host_def.cron._clock())
        j_man = await host_def.cron.create_job(
            name="ManualScheduleEdit",
            schedule=str(now_r11 + 60.0),
            prompt="manual check",
            lanlan_name="Lan",
            recurring=False,
            expires_at=now_r11 + 120.0,
        )
        rev_before = host_def.ledger.cron_manual_disable_rev(j_man.id)
        # Moving schedule past expires_at without passing enabled=False derives enabled=False
        # for future automatic runs, without bumping the explicit manual-disable revision.
        updated_sched = await host_def.cron.update_job(j_man.id, schedule=str(now_r11 + 300.0))
        assert updated_sched is not None and updated_sched.enabled is False
        assert host_def.ledger.cron_manual_queued_live(j_man.id, rev_before) is True
        # Explicit enabled=False MUST still invalidate the queued manual run.
        await host_def.cron.update_job(j_man.id, enabled=False)
        assert host_def.ledger.cron_manual_queued_live(j_man.id, rev_before) is False

        # Manual dispatch cancelled AFTER on_handoff must NOT call _cancel_unstarted().
        handoff_ev = asyncio.Event()
        orig_submit = host_def.task_agents.submit
        created_cid: list[str] = []

        async def submit_handoff_then_wait(commission: Any, **kwargs: Any) -> bool:
            created_cid.append(commission.id)
            on_handoff_cb = kwargs.get("on_handoff")
            if on_handoff_cb is not None:
                on_handoff_cb()
            handoff_ev.set()
            await asyncio.sleep(60.0)
            return True

        host_def.task_agents.submit = submit_handoff_then_wait  # type: ignore[method-assign]
        try:
            disp_task = asyncio.create_task(
                host_def._dispatch_cron_job(j_man, 0, True, lambda: True)
            )
            await asyncio.wait_for(handoff_ev.wait(), timeout=5.0)
            disp_task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await disp_task
        finally:
            host_def.task_agents.submit = orig_submit  # type: ignore[method-assign]
        assert created_cid
        comm_after_cancel = await host_def.ledger.get(created_cid[0])
        assert comm_after_cancel is not None and comm_after_cancel.status != "cancelled"
    finally:
        await host_def.shutdown()
