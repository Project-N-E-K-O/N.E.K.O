"""The input wording is independent of the shared classifier's structured result."""

import asyncio
import json

import pytest

from main_logic.role_runtime import intent_review, time_question
from tests.unit.test_role_supervisor import collect, create as create, reply, say

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


@pytest.fixture(autouse=True)
def _intent(monkeypatch):
    monkeypatch.setenv("NEKO_INTENT_DECISIONS", "1")


def _ask(owner, text):
    reader = say(owner, text)
    offer = intent_review.capture(reader.turn)
    assert offer is not None
    return reader, offer


async def test_unknown_turn_does_not_cancel_or_expose_pending_review(create):
    release = asyncio.Event()

    async def slow(prompt, facts):
        await release.wait()
        return reply(prompt, facts)

    owner, host, model = create(reasoner=slow)
    owner.manager.session = object()
    try:
        first, ask = _ask(owner, "这一盘通常十二分钟，不过再有五分钟我就得去开会。")
        assert not ask.focus and ask.event is None
        result = await ask.apply("review_time", {"minutes": 12, "leave_in": 5}, "request")
        assert "300" in result and "12" in result
        item = host.last
        assert "advice" not in json.loads(first())
        blank, unknown = _ask(owner, "嗯……")
        assert "review_follow" in unknown.options
        assert unknown.focus and unknown.event is not None
        assert first() is None and blank() is None
        assert host.last is item and host.valid(item)
        again, current = _ask(owner, "所以你权衡后的主意是？")
        assert current.event == unknown.event
        assert await unknown.apply("review_withdraw", {}, "request") is None
        await current.apply("review_follow", {}, "request")
        assert host.last is item
        release.set()
        await collect(host)
        assert json.loads(again())["advice"]["suggestion"] == "Wait"
        assert blank() is None
        assert model.await_count == 1
        stop, withdraw = _ask(owner, "不聊这个了，我决定不打了。")
        await withdraw.apply("review_withdraw", {}, "request")
        assert not host.last and not host.read(item)
        assert stop() is None and again() is None
        _, after = _ask(owner, "那你说呢？")
        assert "review_follow" not in after.options and after.event is None
    finally:
        release.set()


@pytest.mark.parametrize("stale", ["input", "session", "ended", "reload", "off", "context", "other", "close"])
async def test_decision_is_single_use_and_cannot_escape_its_origin(create, stale, monkeypatch):
    owner, host, reason = create()
    owner.manager.session = object()
    _reader, offer = _ask(owner, "十分钟开会，一把要二十分钟，值得排吗？")
    if stale == "input":
        say(owner, "等等")
    elif stale == "session":
        owner.manager.session = object()
    elif stale == "ended":
        original = owner.manager.session
        owner.manager.session = None
        host.session_ended(original)
        owner.manager.session = original
    elif stale == "reload":
        owner.manager._reload_generation = 1
    elif stale == "off":
        monkeypatch.setenv("NEKO_INTENT_DECISIONS", "0")
    elif stale == "close":
        await owner.aclose()
    elif stale == "other":
        # A peer cannot consume this role's callback or see its subject.
        peer, other, _ = create("peer")
        say(peer, "继续")
    receipt = await offer.apply("review_time", {"minutes": 20, "leave_in": 10},
                                "context" if stale == "context" else "request")
    await collect(host)
    if stale == "other":
        assert receipt and host.last and other.last is None
        assert "review_follow" not in _ask(peer, "刚才的主意呢？")[1].options
        reason.assert_awaited_once()
    else:
        assert receipt is None and not host.last
        reason.assert_not_called()


@pytest.mark.parametrize("args", [
    {}, {"minutes": 12}, {"minutes": True, "leave_in": 5},
    {"minutes": 12, "clock": "25:61"}, {"minutes": 12, "clock": "20:00", "leave_in": 5},
    {"minutes": 0, "leave_in": 15}, {"minutes": 12, "leave_in": 5, "book": True},
])
async def test_bad_time_data_does_not_guess_or_change_the_clock(create, args):
    owner, host, reason = create()
    reader, offer = _ask(owner, "一会儿再说")
    assert await offer.apply("review_time", args, "request") is None
    assert not host.last and reader() is None
    reason.assert_not_called()


async def test_explicit_command_stays_local_and_age_is_measured_at_input(create, monkeypatch):
    from datetime import datetime, timedelta, timezone
    from main_logic.role_runtime import game_issue

    owner, host, reason = create()
    now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    stamp = (now + timedelta(minutes=5)).isoformat(timespec="minutes")
    reader = say(owner, f"/neko compare {stamp} 12")
    await collect(host)
    assert json.loads(reader())["advice"]["suggestion"] == "Wait"
    prior = host.last
    assert time_question.from_decision({"clock": "20:00", "minutes": 12}).fixed
    clock = [1]
    from types import SimpleNamespace
    monkeypatch.setattr(game_issue, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    _, ask = _ask(owner, "我还有八分钟，这局要一刻钟。")
    clock[0] += 31
    assert await ask.apply("review_time", {"minutes": 15, "leave_in": 8}, "request") is None
    assert host.last is prior
    reason.assert_awaited_once()


@pytest.mark.parametrize("kind", ["strategy", "plan"])
async def test_stage_card_preserves_advice_qualifications_and_question(create, kind):
    from main_logic.role_runtime import install_work
    from tests.unit.test_stage_proposal import _work

    def suggest(question, facts):
        data = json.loads(reply(question, facts))
        data.update(suggestion="先做一个草稿。", conditions="仅限可以随时停下时。",
                    uncertainty="剩余时间是估计值。", ask_user="要预留收尾时间吗？")
        return json.dumps(data)

    owner, host, model = create(reasoner=suggest)
    install_work.install(owner)
    _work(owner)
    item = host.observe("stage_time", source="specialist")
    await collect(host)
    _, first = _ask(owner, "这段时间够用吗？")
    await first.apply("review_stage", {"kind": "facts"}, "request")
    assert host.last is item
    _, follow = _ask(owner, "那怎么安排比较好？")
    card = await follow.apply("review_stage", {"kind": kind}, "request")
    assert card == "先做一个草稿。\n仅限可以随时停下时。\n剩余时间是估计值。\n要预留收尾时间吗？"
    model.assert_awaited_once()


async def test_receipt_never_splits_conditions_from_the_suggestion():
    from main_logic.role_runtime.review_input import advice_text

    qualified = {"suggestion": "Try practice", "conditions": "Only if stoppable"}
    assert advice_text(qualified) == "Try practice\nOnly if stoppable"
    assert advice_text(dict(qualified, conditions=" ")) is None
    full = dict(suggestion="a" * 160, conditions="b" * 160, uncertainty="c" * 158)
    assert len(advice_text(full)) == 480
    assert advice_text(dict(full, ask_user="?")) is None
    assert advice_text(dict.fromkeys(full, "🎨" * 130)) is None
