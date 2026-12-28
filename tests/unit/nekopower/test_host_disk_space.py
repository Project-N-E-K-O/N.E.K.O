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

"""New work is refused while a disk is too full for it; what is under way is not touched."""

from __future__ import annotations

import asyncio
import json
import string
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx2 as httpx
import pytest
from fastapi import FastAPI

from app.agent_server.api_console import TOKEN_HEADER, build_console_router
from config.nekopower_settings import DISK_BLOCK_FREE_BYTES, DISK_LOW_FREE_BYTES, WORKTREE_MIN_FREE_BYTES
from config.prompts import prompts_nekopower_brain as words
from nekopower.host import disk_space
from nekopower.host.cron import CronScheduler
from nekopower.host.disk_space import DiskGate, DiskShortage, disk_level
from nekopower.host.ledger import CronJob, Ledger
from tests.unit.nekopower.fakes import ScriptedLLM, call, finish
from tests.unit.nekopower.host_fakes import (
    FakeDecisionLLM,
    fake_model,
    make_host,
    outbox,
    scripted_runtime,
    wait_status,
)

GIB = 1024**3
REPO = Path(__file__).resolve().parents[3]


class Disks:
    """The disks of a machine in a test: the data disk, and any directory given one of its own."""

    def __init__(self) -> None:
        self.data: int | None = 500 * GIB
        self.others: dict[str, tuple[str, int]] = {}

    def read(self, path: Path) -> tuple[str, int] | None:
        for directory, room in self.others.items():
            if Path(path) == Path(directory):
                return room
        return None if self.data is None else ("C:", self.data)


@pytest.fixture
def disks(monkeypatch: Any, _roomy_disk: None) -> Disks:
    made = Disks()
    monkeypatch.setattr(disk_space, "read_disk_free", made.read)
    return made


@pytest.fixture
async def hosts() -> Any:
    made: list[Any] = []
    yield made
    for host in made:
        await host.shutdown()


def _host(hosts: list[Any], tmp_path: Path, runtime: Any = None, **kwargs: Any) -> Any:
    if runtime is not None:
        kwargs.update(task_agent_model=fake_model, runtime_factory=scripted_runtime(runtime))
    host = make_host(tmp_path, decision_llm=kwargs.pop("decision_llm", None) or FakeDecisionLLM(), **kwargs)
    hosts.append(host)
    return host


def _report(call_id: str = "call-1") -> list[Any]:
    return [call("report", {"status": "ready", "summary": "done"}, call_id), finish("tool_calls")]


def _held() -> tuple[asyncio.Event, Any]:
    release = asyncio.Event()

    async def wait(*_args: Any, **_kwargs: Any) -> None:
        await release.wait()

    return release, wait


async def _dispatch(host: Any, text: str, **kwargs: Any) -> Any:
    kwargs.setdefault("lanlan_name", "Lan")
    kwargs.setdefault("lang", "zh")
    return await host.dispatch(text, **kwargs)


# -- the numbers ---------------------------------------------------------------


def test_levels_follow_the_two_thresholds():
    assert WORKTREE_MIN_FREE_BYTES < DISK_BLOCK_FREE_BYTES < DISK_LOW_FREE_BYTES
    assert disk_level(DISK_LOW_FREE_BYTES) == "ok"
    assert disk_level(DISK_LOW_FREE_BYTES - 1) == "low"
    assert disk_level(DISK_BLOCK_FREE_BYTES) == "low"
    assert disk_level(DISK_BLOCK_FREE_BYTES - 1) == "blocked"


def test_what_is_left_is_rounded_down():
    # Never "3.0 GB left, 3 GB needed".
    said = DiskShortage("C:", DISK_BLOCK_FREE_BYTES - 1, DISK_BLOCK_FREE_BYTES, True).words()
    assert said == {"disk": "C:", "free": "2.9 GB", "needed": "3 GB"}


def test_the_disk_of_a_directory_that_is_not_there_yet_is_read(tmp_path):
    # The function itself, not what the tests put in its place.
    import importlib.util

    spec = importlib.util.find_spec("nekopower.host.disk_space")
    fresh = importlib.util.module_from_spec(spec)
    import sys

    sys.modules["fresh_disk_space"] = fresh
    try:
        spec.loader.exec_module(fresh)
        here = fresh.read_disk_free(tmp_path)
        there = fresh.read_disk_free(tmp_path / "not" / "there")
    finally:
        del sys.modules["fresh_disk_space"]
    assert here is not None and there is not None
    assert here[0] == there[0] and here[0]
    assert there[1] > 0


# -- what is dispatched ----------------------------------------------------------


async def test_a_new_task_is_refused_below_the_threshold_and_nothing_is_filed(hosts, tmp_path, disks):
    host = _host(hosts, tmp_path, lambda spec: ScriptedLLM([_report()]))
    disks.data = int(2.15 * GIB)
    receipt = await _dispatch(host, "整理一下桌面")
    assert (receipt.kind, receipt.reason) == ("no_capability", "low_disk")
    said = receipt.text("zh")
    assert "C:" in said and "2.1 GB" in said and "3 GB" in said
    assert await host.ledger.select(lanlan_name="Lan") == []

    # With room again, the same sentence is taken.
    disks.data = DISK_BLOCK_FREE_BYTES
    again = await _dispatch(host, "整理一下桌面")
    assert again.kind == "accepted"
    await wait_status(host, again.commission_id, "done")


async def test_a_low_disk_that_is_not_full_yet_holds_nothing_up(hosts, tmp_path, disks):
    host = _host(hosts, tmp_path, lambda spec: ScriptedLLM([_report()]))
    disks.data = 4 * GIB
    receipt = await _dispatch(host, "整理一下桌面")
    assert receipt.kind == "accepted"
    await wait_status(host, receipt.commission_id, "done")
    assert await outbox(host, "receipt") == []


async def test_a_disk_that_cannot_be_read_holds_nothing_up(hosts, tmp_path, disks, monkeypatch):
    host = _host(hosts, tmp_path, lambda spec: ScriptedLLM([_report()]))
    disks.data = None
    receipt = await _dispatch(host, "整理一下桌面")
    assert receipt.kind == "accepted"
    await wait_status(host, receipt.commission_id, "done")

    def broken(path: Path) -> None:
        raise OSError("the drive is gone")

    monkeypatch.setattr(disk_space, "read_disk_free", broken)
    assert await host.disk_gate.shortage() is None
    monkeypatch.setattr("config.nekopower_settings.DISK_READ_SECONDS", 0.05)

    answers = threading.Event()

    def slow(path: Path) -> tuple[str, int]:
        answers.wait(30)  # in a thread: a network drive that does not answer
        return "Z:", 0

    monkeypatch.setattr(disk_space, "read_disk_free", slow)
    try:
        assert await host.disk_gate.shortage() is None
    finally:
        answers.set()


async def test_stops_and_additions_and_questions_go_through(hosts, tmp_path, disks):
    release, wait = _held()
    host = _host(hosts, tmp_path, lambda spec: ScriptedLLM([[wait, *_report()]]))
    first = await _dispatch(host, "整理一下桌面")
    await wait_status(host, first.commission_id, "working")

    disks.data = GIB
    # What is under way can be told more, asked about, and stopped.
    assert await host.tell(first.commission_id, "顺便把截图删了") is True
    asked = await host.query("", lanlan_name="Lan", lang="zh")
    assert "整理一下桌面" in asked.text
    repeated = await _dispatch(host, "整理一下桌面")
    assert repeated.kind == "duplicate"
    stopped = await _dispatch(host, "停下整理桌面的任务")
    assert stopped.kind == "stopped", stopped.text("zh")
    await wait_status(host, first.commission_id, "cancelled")
    release.set()


async def test_an_answer_to_a_waiting_task_goes_through(hosts, tmp_path, disks):
    host = _host(
        hosts, tmp_path,
        lambda spec: ScriptedLLM([
            [call("ask_user_question", {"questions": [
                {"id": "q1", "question": "Which folder?", "options": [{"label": "Desktop"}, {"label": "Downloads"}]}
            ]}, "call-q"), finish("tool_calls")],
            _report("call-2"),
        ]),
    )
    receipt = await _dispatch(host, "整理照片")
    await wait_status(host, receipt.commission_id, "waiting_user")
    disks.data = GIB
    assert await host.answer(receipt.commission_id, "Desktop") is True
    await wait_status(host, receipt.commission_id, "done")


async def test_she_is_not_told_it_can_be_done(hosts, tmp_path, disks):
    host = _host(hosts, tmp_path, lambda spec: ScriptedLLM([_report()]))
    disks.data = GIB
    answer = await host.query("能不能帮我整理一下桌面？", lanlan_name="Lan", lang="zh")
    assert answer.can_do is False and answer.reason == "low_disk"
    assert "1.0 GB" in answer.text


async def test_a_task_no_longer_wanted_is_not_asked_about_room(hosts, tmp_path, disks):
    host = _host(hosts, tmp_path, lambda spec: ScriptedLLM([_report()]))
    asked: list[str] = []

    async def room(commission: Any) -> bool:
        asked.append(commission.id)
        return False

    commission, _created = await host.ledger.create(
        lanlan_name="Lan", title="look", dispatch_text="look", source="dispatch", lang="zh",
    )
    assert await host.task_agents.submit(commission, still_wanted=lambda: False, room_to_work=room) is False
    assert asked == []
    assert await host.task_agents.submit(commission, still_wanted=lambda: True, room_to_work=room) is False
    assert asked == [commission.id]


# -- the project's own disk --------------------------------------------------------


async def test_a_drive_that_does_not_answer_holds_one_thread_however_often_it_is_asked(tmp_path, monkeypatch):
    import threading

    release = threading.Event()
    started: list[str] = []

    def stuck(path: Path) -> tuple[str, int]:
        started.append(str(path))
        release.wait(10)
        return "Z:", GIB

    monkeypatch.setattr(disk_space, "read_disk_free", stuck)
    monkeypatch.setattr("config.nekopower_settings.DISK_READ_SECONDS", 0.05)
    gate = DiskGate(lambda: tmp_path)
    try:
        for _ in range(3):
            assert await gate.shortage() is None
        assert len(started) == 1
    finally:
        release.set()
    # Once it answered, it is read anew.
    monkeypatch.setattr("config.nekopower_settings.DISK_READ_SECONDS", 5.0)
    assert (await gate.shortage()).disk == "Z:"
    for _ in range(3):
        await asyncio.sleep(0)
    await gate.shortage()
    assert len(started) == 2


async def test_a_project_on_a_full_disk_is_refused_though_the_data_disk_has_room(hosts, tmp_path, disks):
    host = _host(hosts, tmp_path, lambda spec: ScriptedLLM([_report()]))
    home = tmp_path / "on_d"
    home.mkdir()
    await host.space.touch_project("shop", workdir=str(home), count=False)
    disks.others[str(home)] = ("D:", GIB)

    assert await host.disk_gate.shortage() is None
    short = await host.disk_gate.shortage(project="shop")
    assert short is not None and short.disk == "D:" and not short.data
    # Filed before it was known which project it is for, it is put down as it is handed over.
    commission, _created = await host.ledger.create(
        lanlan_name="Lan", title="fix the shop", dispatch_text="fix the shop", source="dispatch",
        project="shop", lang="zh",
    )
    taken = await host.task_agents.submit(commission, room_to_work=host.brain._room_to_work)
    assert taken is False
    ended = await host.ledger.get(commission.id)
    assert ended.status == "failed"
    (told,) = await outbox(host, "correction")
    # Not sent to clean up what NekoPower keeps, which is on another disk.
    assert told.payload["detail"] == "low_disk_project" and "D:" in told.payload["text"]
    assert "存储" not in told.payload["text"]
    (note,) = await outbox(host, "receipt")
    (part,) = note.payload["ui_notice"]["parts"]
    assert part["key"] == "agent.hudNotice.lowDiskProject"

    # Both full: the one everything waits for, though there is more left on it.
    disks.data = 2 * GIB
    short = await host.disk_gate.shortage(project="shop")
    assert short is not None and short.disk == "C:" and short.data
    disks.data = 500 * GIB

    disks.others[str(home)] = ("D:", 100 * GIB)
    commission, _created = await host.ledger.create(
        lanlan_name="Lan", title="fix the shop again", dispatch_text="fix the shop again", source="dispatch",
        project="shop", lang="zh",
    )
    assert await host.task_agents.submit(commission, room_to_work=host.brain._room_to_work) is True
    await wait_status(host, commission.id, "done")


async def test_a_dispatched_task_is_asked_about_room_once_its_project_is_known(hosts, tmp_path, disks):
    host = _host(hosts, tmp_path, lambda spec: ScriptedLLM([_report()]))
    seen: list[Any] = []
    submit = host.task_agents.submit

    async def noted(commission: Any, **kwargs: Any) -> bool:
        seen.append(kwargs.get("room_to_work"))
        return await submit(commission, **kwargs)

    host.task_agents.submit = noted
    receipt = await _dispatch(host, "整理一下桌面")
    await wait_status(host, receipt.commission_id, "done")
    assert seen == [host.brain._room_to_work]


# -- telling the user ----------------------------------------------------------------


async def test_the_user_is_told_on_the_hud_once_until_there_is_room_again(hosts, tmp_path, disks):
    host = _host(hosts, tmp_path, lambda spec: ScriptedLLM([_report()]))
    disks.data = int(2.5 * GIB)
    for text in ("整理一下桌面", "查一下天气", "写一首诗"):
        assert (await _dispatch(host, text)).reason == "low_disk"
    (note,) = await outbox(host, "receipt")
    assert note.payload["receipt"] == "low_disk"
    # On the HUD, and to no model.
    assert note.payload["delivery_mode"] == "silent" and note.payload["visibility"] == ["hud"]
    (part,) = note.payload["ui_notice"]["parts"]
    assert part["key"] == "agent.hudNotice.lowDisk"
    assert part["params"] == {"disk": "C:", "free": "2.5 GB", "needed": "3 GB"}

    # A little over the limit and back is not having room again.
    disks.data = int(3.2 * GIB)
    assert await host.disk_gate.shortage() is None
    disks.data = int(2.5 * GIB)
    assert (await _dispatch(host, "唱一首歌")).reason == "low_disk"
    assert len(await outbox(host, "receipt")) == 1

    disks.data = 100 * GIB
    assert await host.disk_gate.shortage() is None
    disks.data = GIB
    assert (await _dispatch(host, "画一幅画")).reason == "low_disk"
    assert len(await outbox(host, "receipt")) == 2


async def test_a_notice_that_fails_is_made_with_the_next_refusal(tmp_path, disks):
    told: list[str] = []
    failing = [True]

    async def tell(lanlan_name: str, short: DiskShortage) -> None:
        if failing:
            failing.clear()
            raise OSError("the ledger is busy")
        told.append(short.disk)

    gate = DiskGate(lambda: tmp_path, tell=tell)
    disks.data = GIB
    assert await gate.refuse("Lan") is not None and told == []
    assert await gate.refuse("Lan") is not None and told == ["C:"]
    assert await gate.refuse("Lan") is not None and told == ["C:"]


def test_the_words_are_there_in_every_language_and_can_be_filled():
    for lang, reasons in words.NO_CAPABILITY_REASONS.items():
        for reason in ("low_disk", "low_disk_project"):
            names = {name for _text, name, _spec, _conv in string.Formatter().parse(reasons[reason]) if name}
            assert names == {"disk", "free", "needed"}, (lang, reason)
    for path in sorted((REPO / "static" / "locales").glob("*.json")):
        notices = json.loads(path.read_text(encoding="utf-8"))["agent"]["hudNotice"]
        for key in ("lowDisk", "lowDiskProject"):
            for name in ("disk", "free", "needed"):
                assert "{{" + name + "}}" in notices[key], (path.name, key)


# -- scheduled jobs --------------------------------------------------------------------


async def test_a_due_job_waits_for_room_is_not_lost_and_is_not_asked_about_over_and_over(tmp_path):
    wall = [datetime(2026, 6, 1, 10, 0, 0).astimezone().timestamp()]
    ran: list[tuple[str, int]] = []
    room = [False]
    asked: list[str] = []
    ledger = Ledger(tmp_path / "ledger.db", clock=lambda: wall[0])

    async def run(job: CronJob, missed: int, manual: bool, still_wanted: Any) -> str:
        ran.append((job.name, missed))
        return f"comm-{len(ran)}"

    async def admit(job: CronJob) -> bool:
        asked.append(job.name)
        return room[0]

    sched = CronScheduler(
        ledger, run, clock=lambda: wall[0], monotonic=lambda: wall[0], poll_fallback_seconds=60.0, admit=admit
    )
    try:
        job = await sched.create_job(
            name="hourly", schedule="0 * * * *", prompt="look", lanlan_name="Lan", jitter_seconds=0.0
        )
        before = (await ledger.cron_get(job.id)).to_json()
        wall[0] += 3601
        # Not zero, which would be a loop that never waits.
        assert await sched.tick() == pytest.approx(60.0)
        wall[0] += 3 * 3600
        assert 0 < await sched.tick() <= 60.0
        # (The scheduler's own loop, started with the job, may have asked as well.)
        assert ran == [] and 2 <= len(asked) <= 4
        assert (await ledger.cron_get(job.id)).to_json() == before

        room[0] = True
        wall[0] += 60
        await sched.tick()
        # Run once for all it missed, as after the machine slept.
        assert len(ran) == 1 and ran[0][1] > 0
        await sched.tick()
        assert len(ran) == 1
    finally:
        await sched.close()
        await ledger.close()


async def test_a_job_that_comes_due_while_another_is_held_back_is_not_put_off(tmp_path):
    wall = [datetime(2026, 6, 1, 10, 30, 0).astimezone().timestamp()]
    ran: list[str] = []
    ledger = Ledger(tmp_path / "ledger.db", clock=lambda: wall[0])

    async def run(job: CronJob, missed: int, manual: bool, still_wanted: Any) -> str:
        ran.append(job.name)
        return "comm"

    async def admit(job: CronJob) -> bool:
        if job.name == "on the full disk":
            wall[0] += 3  # the disk is slow to answer; the other job comes due meanwhile
            return False
        return True

    sched = CronScheduler(
        ledger, run, clock=lambda: wall[0], monotonic=lambda: wall[0], poll_fallback_seconds=60.0, admit=admit
    )
    try:
        for name, schedule in (("on the full disk", "59 * * * *"), ("elsewhere", "0 * * * *")):
            await sched.create_job(
                name=name, schedule=schedule, prompt="look", lanlan_name="Lan", jitter_seconds=0.0
            )
        wall[0] = datetime(2026, 6, 1, 10, 59, 59).astimezone().timestamp()
        assert await sched.tick() == 0.0 and ran == []
        await sched.tick()
        assert ran == ["elsewhere"]
    finally:
        await sched.close()
        await ledger.close()


async def test_due_jobs_are_asked_about_at_once_and_not_one_after_another(tmp_path):
    wall = [datetime(2026, 6, 1, 10, 0, 0).astimezone().timestamp()]
    ledger = Ledger(tmp_path / "ledger.db", clock=lambda: wall[0])
    asking = [0]
    most = [0]

    async def run(job: CronJob, missed: int, manual: bool, still_wanted: Any) -> str:
        raise AssertionError("there is no room")

    async def admit(job: CronJob) -> bool:
        asking[0] += 1
        most[0] = max(most[0], asking[0])
        await asyncio.sleep(0.05)
        asking[0] -= 1
        return False

    sched = CronScheduler(
        ledger, run, clock=lambda: wall[0], monotonic=lambda: wall[0], poll_fallback_seconds=60.0, admit=admit
    )
    try:
        for number in range(6):
            await sched.create_job(
                name=f"job {number}", schedule="0 * * * *", prompt="look", lanlan_name="Lan", jitter_seconds=0.0
            )
        wall[0] += 3601
        assert await sched.tick() == pytest.approx(60.0)
        assert most[0] == 6
    finally:
        await sched.close()
        await ledger.close()


async def test_a_job_held_back_keeps_no_other_job_waiting(tmp_path):
    wall = [datetime(2026, 6, 1, 10, 0, 0).astimezone().timestamp()]
    ran: list[str] = []
    ledger = Ledger(tmp_path / "ledger.db", clock=lambda: wall[0])

    async def run(job: CronJob, missed: int, manual: bool, still_wanted: Any) -> str:
        ran.append(job.name)
        return "comm"

    async def admit(job: CronJob) -> bool:
        return job.name != "on the full disk"

    sched = CronScheduler(
        ledger, run, clock=lambda: wall[0], monotonic=lambda: wall[0], poll_fallback_seconds=600.0, admit=admit
    )
    try:
        for name, schedule in (("on the full disk", "0 * * * *"), ("elsewhere", "0 * * * *"), ("soon", "2 * * * *")):
            await sched.create_job(
                name=name, schedule=schedule, prompt="look", lanlan_name="Lan", jitter_seconds=0.0
            )
        wall[0] = datetime(2026, 6, 1, 11, 0, 1).astimezone().timestamp()
        # (The one at two minutes past was due an hour ago as well, so it runs now, late.)
        delay = await sched.tick()
        assert "elsewhere" in ran and "on the full disk" not in ran
        # Awake again in time for the next one that can run.
        assert 0 < delay <= 120
    finally:
        await sched.close()
        await ledger.close()


async def test_a_check_that_fails_lets_the_job_run(tmp_path):
    wall = [datetime(2026, 6, 1, 10, 0, 0).astimezone().timestamp()]
    ran: list[str] = []
    ledger = Ledger(tmp_path / "ledger.db", clock=lambda: wall[0])

    async def run(job: CronJob, missed: int, manual: bool, still_wanted: Any) -> str:
        ran.append(job.name)
        return "comm"

    async def admit(job: CronJob) -> bool:
        raise OSError("no")

    sched = CronScheduler(ledger, run, clock=lambda: wall[0], monotonic=lambda: wall[0], admit=admit)
    try:
        await sched.create_job(name="hourly", schedule="0 * * * *", prompt="look", lanlan_name="Lan", jitter_seconds=0.0)
        wall[0] += 3601
        await sched.tick()
        assert ran == ["hourly"]
    finally:
        await sched.close()
        await ledger.close()


async def test_a_job_run_by_hand_says_the_disk_is_full(hosts, tmp_path, disks):
    host = _host(hosts, tmp_path, lambda spec: ScriptedLLM([_report()]))
    job = await host.create_cron_job(name="digest", schedule="0 9 * * *", prompt="look", lanlan_name="Lan")
    disks.data = GIB
    result = await host.run_cron_job_now(job.id)
    assert (result["status"], result["commission_id"]) == ("low_disk", None)
    assert await host.ledger.select(lanlan_name="Lan") == []
    disks.data = 100 * GIB
    result = await host.run_cron_job_now(job.id)
    assert result["status"] == "dispatched"
    await wait_status(host, result["commission_id"], "done")


async def test_a_job_is_not_held_back_by_the_disk_of_a_session_it_does_not_run_in(hosts, tmp_path, disks):
    host = _host(hosts, tmp_path, lambda spec: ScriptedLLM([_report()]))
    home = tmp_path / "on_d"
    home.mkdir()
    disks.others[str(home)] = ("D:", GIB)
    session = await host.ledger.create_session(
        name="Shop/worker", lanlan_name="Lan", kind="line", project="Shop", workdir=str(home)
    )
    job = await host.create_cron_job(
        name="digest", schedule="0 9 * * *", prompt="look", lanlan_name="Lan", session_id=session.id
    )
    assert await host._cron_has_room(job) is False
    # It takes no more work, so the job would run elsewhere.
    await host.ledger.dismiss_agent(session.id)
    assert await host._cron_has_room(job) is True


async def test_a_job_is_held_back_by_the_disk_of_the_project_its_words_name(hosts, tmp_path, disks):
    host = _host(hosts, tmp_path, lambda spec: ScriptedLLM([_report()]))
    home = tmp_path / "on_d"
    home.mkdir()
    await host.space.touch_project("shop", workdir=str(home), count=False)
    disks.others[str(home)] = ("D:", GIB)
    naming = await host.create_cron_job(name="a", schedule="0 9 * * *", prompt="look at the shop", lanlan_name="Lan")
    other = await host.create_cron_job(name="b", schedule="0 9 * * *", prompt="look at the news", lanlan_name="Lan")
    assert await host._cron_has_room(other) is True
    result = await host.run_cron_job_now(naming.id)
    assert result["status"] == "low_disk"
    # Told before anything is filed for it.
    assert await host.ledger.select(lanlan_name="Lan") == []
    disks.others[str(home)] = ("D:", 100 * GIB)
    assert await host._cron_has_room(naming) is True


# -- the console -----------------------------------------------------------------------


async def test_the_console_is_told_which_disks_are_low(hosts, tmp_path, disks):
    host = _host(hosts, tmp_path)
    home = tmp_path / "on_d"
    home.mkdir()
    await host.space.touch_project("shop", workdir=str(home), count=False)

    async def get_host() -> Any:
        return host

    app = FastAPI()
    app.include_router(build_console_router(get_host, lambda: "token"))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://agent", headers={TOKEN_HEADER: "token"}
    ) as client:

        async def space() -> dict[str, Any]:
            answer = await client.get("/console/storage/space")
            assert answer.status_code == 200, answer.text
            return answer.json()

        roomy = await space()
        assert (roomy["level"], roomy["disks"]) == ("ok", [])
        assert (roomy["low_bytes"], roomy["block_bytes"]) == (DISK_LOW_FREE_BYTES, DISK_BLOCK_FREE_BYTES)

        disks.data = 4 * GIB
        disks.others[str(home)] = ("D:", GIB)
        low = await space()
        assert low["level"] == "blocked"
        assert low["disks"] == [
            {"disk": "D:", "free": GIB, "level": "blocked", "data": False, "projects": ["shop"]},
            {"disk": "C:", "free": 4 * GIB, "level": "low", "data": True, "projects": []},
        ]


async def test_work_said_in_the_agency_without_room_fails_there_and_she_is_not_told(hosts, tmp_path, disks):
    host = _host(hosts, tmp_path, lambda spec: ScriptedLLM([_report()]))
    sid = (await host.open_session("Lan", "Moving"))["session_id"]
    disks.data = 2 * GIB
    # The user is told, as what they sent is refused: not she, and not by nothing.
    with pytest.raises(ValueError, match="no_room"):
        await host.commission_in_session(sid, "sort the list by weight")
    (ended,) = await host.ledger.select(session_id=sid)
    assert ended.status == "failed" and ended.status_reason == "nothing can do this: too little room on C:"
    assert await outbox(host, "correction") == []
