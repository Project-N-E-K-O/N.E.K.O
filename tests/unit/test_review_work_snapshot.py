"""PR05 + PR10 + PR11. Seeded ledger, real callbacks, isolated clock and model."""

import json
from datetime import date
from unittest.mock import AsyncMock
from types import SimpleNamespace

import pytest

from main_logic.hobby_ledger import HobbyLedger
from main_logic.role_runtime import install_life, install_work, resources
from tests.unit.test_role_supervisor import collect, create as create, decide, say


@pytest.fixture
async def working_stage(create, tmp_path, monkeypatch):
    owner, host, reason = create()
    day = date(2026, 12, 16)
    ledger = HobbyLedger(tmp_path / "companion", owner.kernel.role_id)
    draft = ledger.visit(day, choice="journal")
    assert ledger.change_stage_goal(draft.goal, cancel=False)
    budget = ledger.snapshot()[0].budget
    assert ledger.change_stage_budget(budget, minutes=10)
    before = ledger.snapshot()[0].budget

    monkeypatch.setattr(install_work, "selected", AsyncMock(return_value=True))
    now = [500.0]
    original = install_work.WorkDesk
    monkeypatch.setattr(install_work, "WorkDesk", lambda role: original(role, clock=lambda: now[0]))
    owner.manager._config_manager = SimpleNamespace(app_docs_dir=tmp_path)
    install_work.install(owner)
    install_life.install(owner)
    life, desk = owner.component("life"), owner.component("work")
    life.today = lambda: day
    say(owner, "/neko work")
    await life.settle()
    await collect(host)
    assert life.work.budget == before
    reason.assert_not_called()
    return owner, host, reason, ledger, life, desk, now


@pytest.mark.asyncio
async def test_stage_judgment_from_an_existing_work_allocation(working_stage):
    owner, host, reason, ledger, life, desk, now = working_stage
    before = life.work.budget
    now[0] += 1
    say(owner, "/neko rest")
    await desk._pending
    await life.settle()
    assert desk.timer.interval().phase == "rest"
    first = (await decide(owner, "这件作品的阶段目标来得及吗？", "review_stage", {"kind": "facts"}))
    item = host.last
    assert item is not None and item.issue.purpose == "stage_time"
    assert item.sources == {"brainstem", "specialist"}
    first_answer = json.loads(first())
    assert "advice" not in first_answer
    reading = first_answer["role_observation"]
    assert all(n in reading["answer"] for n in ["899", "599", "5"])
    await collect(host)
    numbers = (await decide(owner, "这段时间还够吗？", "review_stage", {"kind": "facts"}))
    next_answer = json.loads(numbers())
    assert next_answer["role_observation"] == reading and "advice" not in next_answer
    assert host.last is item and item.sources == {"brainstem", "specialist"}
    strategy = (await decide(owner, "那具体怎么安排？", "review_stage", {"kind": "strategy"}))
    assert host.last is item and item.sources == {"brainstem", "specialist", "expression"}
    assert json.loads(strategy())["advice"]["conditions"] == "Same deadline"
    after = ledger.snapshot()[0].budget
    assert after.revision == before.revision and after.minutes == 10
    assert after.credited_s == 1
    assert reason.await_count == 1
    assert resources.inference_budget.snapshot()["deliberation"]["attempts"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("ticks", [(90, 180, 270), (90.031, 181, 271.031), tuple(range(90, 811, 90))])
async def test_draft_saves_refresh_facts_without_rebuying_the_same_conflict(working_stage, ticks):
    owner, host, reason, _, life, desk, now = working_stage
    say(owner, "/neko focus")
    await desk._pending
    await life.settle()
    await collect(host)
    first = host._reviews["stage_time"]
    assert host.read(first)["suggestion"] == "Wait"
    calls = [reason.await_count]
    start = now[0]
    for elapsed in ticks:
        now[0] = start + elapsed
        life._timer.cancel()
        life._save()
        await life.settle()
        await collect(host)
        calls.append(reason.await_count)
    assert calls == [1] * (len(ticks) + 1)
    assert resources.inference_budget.snapshot()["deliberation"]["attempts"] == 1
    assert host.read(first) is None
    budget = life.work.budget
    facts = (await decide(owner, "这件作品的阶段目标来得及吗？", "review_stage", {"kind": "facts"}))
    answer = json.loads(facts())["role_observation"]["answer"]
    assert f"还需{budget.needed_s}秒" in answer
    assert (f"剩{budget.remaining_s}秒" if budget.remaining_s else "剩0分钟") in answer
    assert "advice" not in json.loads(facts())
    assert json.loads((await decide(owner, "还差多少时间？", "review_stage", {"kind": "facts"}))())["role_observation"]["answer"] == answer
    reason.assert_awaited_once()
    strategy = (await decide(owner, "那具体怎么安排？", "review_stage", {"kind": "strategy"}))
    await collect(host)
    assert json.loads(strategy())["advice"]["conditions"] == "Same deadline"
    assert reason.await_count == 2
    assert reason.await_args.args[1]["needed_s_since_settlement"] == str(budget.needed_s)
