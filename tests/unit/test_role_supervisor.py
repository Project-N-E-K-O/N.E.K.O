"""Synthetic owner, production kernel and synchronous expression entry."""

import asyncio
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from main_logic.role_runtime import expression, game_issue, resources, runtime, settings, supervisor
from main_logic.role_runtime.conflicts import GameConflict

pytestmark = pytest.mark.asyncio


def reply(_question, facts):
    return json.dumps(dict(depends_on=list(facts), judgment="Compare durations", suggestion="Wait",
                           tradeoff="Time", conditions="Same deadline", uncertainty="Estimate", ask_user=""))


@pytest.fixture
async def create(monkeypatch):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    monkeypatch.setenv("NEKO_DELIBERATION", "1")
    monkeypatch.setenv("NEKO_DELIBERATION_LIMIT", "12")
    monkeypatch.delenv("NEKO_DELIBERATION_PROPOSALS", raising=False)
    monkeypatch.setattr(resources, "inference_budget", resources.InferenceBudget())
    monkeypatch.setattr(runtime, "_identity", lambda manager: manager.name if settings.enabled() else None)
    owners = []

    def make(name="A", reasoner=reply):
        callback = AsyncMock(side_effect=reasoner)
        monkeypatch.setattr(settings, "configured_reasoner", lambda: callback)
        manager = SimpleNamespace(name=name)
        manager._role_runtime = owner = runtime.RoleRuntime(manager, name)
        owners.append(owner)
        expression.install(owner)
        host = supervisor.install(owner)
        return owner, host, callback

    yield make
    for owner in owners:
        await owner.aclose()


def say(owner, text, source="text"):
    runtime.interrupt(owner.manager)
    return expression.begin(owner, text, source)


def game(current=lambda: True):
    start = time.monotonic()
    return game_issue.from_game(GameConflict(scene_id="round", timer_revision=3, deadline=start+30,
                                             phase_started=start, phase_limit_s=90, current=current))


async def collect(host):
    await asyncio.wait_for(asyncio.gather(*tuple(host._tasks)), 1)


@pytest.mark.parametrize("first", ["expression", "specialist", "brainstem"])
async def test_fork_one_shared_judgment_and_read_current_only(create, first):
    owner, host, reason = create()
    issue = game()
    supervisor.register(owner, "round", lambda turn: issue if turn.text == "这一局来得及吗？" else None)
    for source in dict.fromkeys((first, "expression", "specialist", "brainstem")):
        if source == "expression":
            reader = say(owner, "这一局来得及吗？")
            item = host.last
        else:
            item = supervisor.offer(owner, issue, source=source)
        assert item is not None
    assert item.sources == {"expression", "specialist", "brainstem"}
    assert item is host.last
    reason.assert_not_called()
    assert "advice" not in json.loads(reader())
    assert len(owner.kernel.list_sessions()) == 3
    await collect(host)
    reason.assert_awaited_once()
    assert json.loads(reader())["advice"]["conditions"] == "Same deadline"
    follow = say(owner, "刚才的建议呢？")
    assert reader() is None
    assert json.loads(follow())["advice"]["suggestion"] == "Wait"
    assert resources.inference_budget.snapshot()["deliberation"]["attempts"] == 1
    assert say(owner, "不玩了") is None
    assert follow() is None and host.read(item) is None
    assert len(owner.kernel.list_sessions()) == 1
    assert supervisor.offer(owner, issue, source="brainstem") is None
    assert say(owner, "/neko advice") is None


async def test_slow_review_never_blocks_expression_or_survives_correction(create):
    event = asyncio.Event()
    entered = asyncio.Event()

    async def slow(prompt, facts):
        entered.set()
        try:
            await event.wait()
        except asyncio.CancelledError:
            await event.wait()
        return reply(prompt, facts)

    a, host, _ = create(reasoner=slow)
    b, other, _ = create("B")
    text = "我还有5分钟就得走，一局要12分钟，还来得及吗？"
    reader = say(a, text, "voice")
    assert reader and "advice" not in json.loads(reader())
    await asyncio.wait_for(entered.wait(), 1)
    old = host.last
    assert say(a, "我还有15分钟就得走，一局要12分钟，还来得及吗？") is None
    assert host.read(old) is None and reader() is None
    second = say(b, text)
    await collect(other)
    assert json.loads(second())["advice"]["suggestion"] == "Wait"
    assert resources.inference_budget.snapshot("A")["deliberation"]["active"] == 1
    event.set()
    await collect(host)
    assert resources.inference_budget.snapshot()["deliberation"]["active"] == 0
    assert host.read(old) is None


@pytest.mark.parametrize("key", ["NEKO_DELIBERATION", "NEKO_DELIBERATION_LIMIT"])
async def test_disabled_produces_no_review(create, monkeypatch, key):
    monkeypatch.setenv(key, "0")
    owner, host, reason = create()
    assert host is None
    assert not say(owner, "我还有5分钟要走，一局12分钟，还来得及吗？")
    assert not supervisor.offer(owner, game(), source="specialist")
    reason.assert_not_called()
    assert len(owner.kernel.list_sessions()) == 1


async def test_proposal_needs_its_own_switch(create, monkeypatch):
    owner, host, reason = create()
    issue = game()
    assert supervisor.propose(owner, issue) is None
    reason.assert_not_called()
    monkeypatch.setenv("NEKO_DELIBERATION_PROPOSALS", "1")
    item = supervisor.propose(owner, issue)
    assert item is not None
    await collect(host)
    assert host.read(item)["suggestion"] == "Wait"
    monkeypatch.setenv("NEKO_DELIBERATION_PROPOSALS", "0")
    assert host.read(item) is None
    reason.assert_awaited_once()
