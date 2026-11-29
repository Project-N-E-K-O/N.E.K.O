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

from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from app.agent_server.api_console import TOKEN_HEADER, build_console_router
from config.nekopower_settings import (
    CRON_DEFAULT_EXPIRES_SECONDS,
    CRON_MAX_JITTER_SECONDS,
    CRON_MAX_JOBS,
    CRON_SLEEP_RESUME_BUFFER_SECONDS,
)
from nekopower.host.cron import (
    CronExpressionError,
    CronScheduler,
    count_missed_runs,
    deterministic_jitter,
    next_fire_time,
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

    async def fake_dispatch(job: CronJob, missed: int, manual: bool) -> str:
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

    async def fake_dispatch(job: CronJob, missed: int, manual: bool) -> str:
        del missed, manual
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

    async def fake_dispatch(job: CronJob, missed: int, manual: bool) -> str:
        del missed, manual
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

    async def fake_dispatch(job: CronJob, missed: int, manual: bool) -> str:
        del missed, manual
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

            # Delete job.
            deleted = await client.delete(f"/console/cron/jobs/{job_id}", headers=HEADERS)
            assert deleted.status_code == 200
            assert (await client.get("/console/cron/jobs", headers=HEADERS)).json()["jobs"] == []
    finally:
        await host.shutdown()


async def _async_val(val: str) -> str:
    return val
