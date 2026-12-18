"""Synthetic owner, production kernel and synchronous expression entry."""

import asyncio
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest

from main_logic.role_runtime import composition, expression, game_issue, resources, runtime, settings, supervisor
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

    def make(name="A", reasoner=reply, *, domains=None):
        callback = AsyncMock(side_effect=reasoner)
        monkeypatch.setattr(settings, "configured_reasoner", lambda: callback)
        manager = SimpleNamespace(name=name)
        manager._role_runtime = owner = runtime.RoleRuntime(manager, name)
        owners.append(owner)
        expression.install(owner)
        host = composition.install_reviews(owner) if domains is None else supervisor.install(owner, domains=domains)
        return owner, host, callback

    yield make
    for owner in owners:
        await owner.aclose()


def say(owner, text, source="text"):
    runtime.interrupt(owner.manager)
    return expression.begin(owner, text, source)


async def decide(owner, text, action, args=None, *, source="text"):
    """Simulate the semantic result, never an interpretation of the fixture's wording."""
    from main_logic.role_runtime import intent_review

    with patch.object(settings, "intent_enabled", return_value=True):
        reader = say(owner, text, source)
        if reader is not None:
            offer = intent_review.capture(reader.turn)
            if offer and action in offer.options:
                await offer.apply(action, args or {}, "request")
            return reader


def game(current=lambda: True):
    start = time.monotonic()
    return game_issue.from_game(GameConflict(scene_id="round", timer_revision=3, deadline=start+30,
                                             phase_started=start, phase_limit_s=90, current=current))


async def collect(host):
    await asyncio.wait_for(asyncio.gather(*tuple(host._tasks)), 1)


async def test_unconsumed_voice_observation_does_not_request_a_judgment(create):
    owner, host, reason = create()
    question = "我还有5分钟就得走，一局要12分钟，还来得及吗？"
    expression.observe_voice(owner.manager, question)
    await asyncio.sleep(0)  # The transcript is observed on the next loop turn.
    await collect(host)
    assert host.last is None
    assert resources.inference_budget.snapshot()["deliberation"]["attempts"] == 0
    reason.assert_not_called()

    readers = []
    from main_logic.role_runtime.intent_review import capture
    with patch.object(settings, "intent_enabled", return_value=True):
        expression.observe_voice(owner.manager, question, on_role_advice=readers.append)
        await asyncio.sleep(0)
        reader, = readers
        await capture(reader.turn).apply("review_time", {"leave_in": 5, "minutes": 12}, "request")
    await collect(host)
    assert json.loads(reader())["advice"]["suggestion"] == "Wait"
    expression.observe_voice(owner.manager, "不玩了")
    await asyncio.sleep(0)
    assert reader() is None and host.last is None
    assert say(owner, "/neko advice") is None
    reason.assert_awaited_once()


@pytest.mark.parametrize("stage", ["queued", "running", "ready"])
async def test_transcript_follow_up_keeps_the_same_review(create, stage):
    started = asyncio.Event()
    release = asyncio.Event()

    async def respond(question, facts):
        started.set()
        await release.wait()
        return reply(question, facts)

    owner, host, reason = create(reasoner=respond)
    first = await decide(owner, "我还有5分钟就得走，一局要12分钟，还来得及吗？", "review_time", {"leave_in": 5, "minutes": 12})
    item = host.last
    assert item is not None
    if stage == "ready":
        release.set()
        await collect(host)
    elif stage == "running":
        await asyncio.wait_for(started.wait(), 1)

    readers = []
    expression.observe_voice(owner.manager, "/neko advice", on_role_advice=readers.append)
    follow, = readers
    assert first() is None and follow() is None
    await asyncio.sleep(0)
    assert host.last is item
    if stage != "ready":
        assert "advice" not in json.loads(follow())
        release.set()
    await collect(host)
    assert json.loads(follow())["advice"]["suggestion"] == "Wait"
    assert resources.inference_budget.snapshot()["deliberation"]["attempts"] == 1
    reason.assert_awaited_once()


@pytest.mark.parametrize("case", ["bare", "other", "superseded"])
async def test_unclaimed_review_expires_on_the_next_tick(create, case):
    owner, host, reason = create()
    first = await decide(owner, "我还有5分钟就得走，一局要12分钟，还来得及吗？", "review_time", {"leave_in": 5, "minutes": 12})
    await collect(host)
    item = host.last
    assert host.read(item)["suggestion"] == "Wait"

    readers = []
    if case != "bare":
        text = "/neko advice" if case == "superseded" else "不玩了"
        expression.observe_voice(owner.manager, text, on_role_advice=readers.append)
    if case != "other":
        runtime.interrupt(owner.manager)
    else:
        from main_logic.role_runtime.intent_review import capture
        with patch.object(settings, "intent_enabled", return_value=True):
            await capture(readers[0].turn).apply("review_withdraw", {}, "request")
    assert first() is None
    await asyncio.sleep(0)
    assert host.last is None and host.read(item) is None
    assert all(read() is None for read in readers)
    assert say(owner, "/neko advice") is None
    reason.assert_awaited_once()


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
    follow = say(owner, "/neko advice")
    assert reader() is None
    assert json.loads(follow())["advice"]["suggestion"] == "Wait"
    assert resources.inference_budget.snapshot()["deliberation"]["attempts"] == 1
    await decide(owner, "不玩了", "review_withdraw")
    assert follow() is None and host.read(item) is None
    assert len(owner.kernel.list_sessions()) == 1
    assert supervisor.offer(owner, issue, source="brainstem") is None
    assert say(owner, "/neko advice") is None


async def test_follow_up_does_not_inherit_another_sessions_selected_review(create):
    owner, host, reason = create()
    owner.manager.session = object()
    issue = game()
    question = "这一局来得及吗？"
    follow_up = "/neko advice"
    supervisor.register(owner, "round", lambda turn: issue if turn.text == question else None)
    item = supervisor.offer(owner, issue, source="specialist")
    await collect(host)
    assert json.loads(say(owner, question)())["advice"]["suggestion"] == "Wait"
    assert json.loads(say(owner, follow_up)())["advice"]["suggestion"] == "Wait"

    owner.manager.session = object()
    assert say(owner, follow_up) is None
    await asyncio.sleep(0)
    assert host.read(item)["suggestion"] == "Wait"
    assert json.loads(say(owner, question)())["advice"]["suggestion"] == "Wait"
    assert json.loads(say(owner, follow_up)())["advice"]["suggestion"] == "Wait"
    await collect(host)
    reason.assert_awaited_once()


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
    reader = await decide(a, text, "review_time", {"leave_in": 5, "minutes": 12}, source="voice")
    assert reader and "advice" not in json.loads(reader())
    await asyncio.wait_for(entered.wait(), 1)
    old = host.last
    await decide(a, "我还有15分钟就得走，一局要12分钟，还来得及吗？", "review_time", {"leave_in": 15, "minutes": 12})
    assert host.read(old) is None and reader() is None
    second = await decide(b, text, "review_time", {"leave_in": 5, "minutes": 12})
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


@pytest.mark.parametrize("language", ["zh-CN", "zh-TW", "en", "ja", "ko", "ru", "es", "pt"])
async def test_work_timer_uses_one_settlement_through_read_and_correction(create, language):
    from collections import namedtuple
    from main_logic.role_runtime.stage_time import stage_settlement

    owner, host, reason = create()
    owner.manager.user_language = language
    goal = namedtuple("Goal", "work_id selection version stage target pending")("draft", 3, 2, 1, 2, True)
    budget = SimpleNamespace(goal=goal, revision="r1", needed_s=900, remaining_s=600)
    work = SimpleNamespace(id="draft", kind="journal", selection=3, stage=1, goal=goal,
                           next_stage_seconds=900, budget=budget)
    interval = SimpleNamespace(phase="rest", revision=1, deadline=2800, remaining_s=300)
    owner.attach("life", SimpleNamespace(work=work, writing=False, pending_seconds=lambda: 0))
    desk = owner.attach("work", SimpleNamespace(
        mode="work", quiet=True, timer=SimpleNamespace(interval=lambda: interval),
    ))
    assert host.observe("stage_time", source="specialist") is None
    desk.quiet = False
    automatic = host.observe("stage_time", source="brainstem")
    assert automatic is not None and host.observe("stage_time", source="specialist") is automatic
    first = (await decide(owner, "这件作品的阶段目标来得及吗？", "review_stage", {"kind": "facts"}))
    assert host.last is automatic
    numeric = json.loads(first())["role_observation"]
    await collect(host)
    reason.assert_awaited_once()
    facts = reason.await_args.args[1]
    assert len(facts) == 5
    assert stage_settlement(facts)["stage_shortfall_s"] == 300
    assert facts["phase"] == "rest" and facts["max_credit_s_since_settlement"] == "0"
    assert "15" in numeric["answer"] and "10" in numeric["answer"]
    assert "advice" not in json.loads(first())
    assert json.loads((await decide(owner, "这段时间还够吗？", "review_stage", {"kind": "facts"}))())["role_observation"] == numeric
    show = (await decide(owner, "那具体怎么安排？", "review_stage", {"kind": "strategy"}))
    assert show and json.loads(show())["advice"]["conditions"] == "Same deadline"
    budget.revision = "r2"
    budget.remaining_s = 1200
    assert show() is None and say(owner, "/neko advice") is None
    assert reason.await_count == 1


@pytest.mark.parametrize("delay,suggestion,usable", [
    (3, "Wait for your appointment", True),
    (3, "Take a 299-second break", False),
    (20, "Wait for your appointment", False),
])
async def test_delayed_appointment_advice_uses_live_seconds(create, monkeypatch, delay, suggestion, usable):
    elapsed = 0.0
    monkeypatch.setattr(game_issue, "time", SimpleNamespace(monotonic=lambda: elapsed))

    async def delayed(question, facts):
        nonlocal elapsed
        assert facts["appointment_in_s"] == "300"
        elapsed = delay
        result = json.loads(reply(question, facts))
        result["suggestion"] = suggestion
        return json.dumps(result)

    owner, host, reason = create(reasoner=delayed)
    read = await decide(owner, "我还有5分钟就得走，一局要12分钟，还来得及吗？", "review_time", {"leave_in": 5, "minutes": 12})
    await collect(host)
    initial = json.loads(read())
    follow_up = json.loads(say(owner, "/neko advice")())
    for value in (initial, follow_up):
        assert value["role_observation"]["appointment_in_s"] == str(300 - delay)
        assert value["role_observation"]["estimated_overrun_s"] == str(420 + delay)
        assert value.get("advice", {}).get("suggestion") == (suggestion if usable else None)
    reason.assert_awaited_once()


async def test_game_countdown_never_pairs_fresh_seconds_with_an_old_suggestion(create, monkeypatch):
    elapsed = 0.0
    monkeypatch.setattr(game_issue, "time", SimpleNamespace(monotonic=lambda: elapsed))

    def suggest(question, facts):
        assert facts["appointment_in_s"] == "300"
        answer = json.loads(reply(question, facts))
        answer["suggestion"] = "Take a 295-second break"
        return json.dumps(answer)

    owner, host, reason = create(reasoner=suggest)
    read = await decide(owner, "我还有5分钟就得走，一局要12分钟，还来得及吗？", "review_time", {"leave_in": 5, "minutes": 12})
    await collect(host)
    elapsed = 0.2
    assert json.loads(read())["advice"]["suggestion"] == "Take a 295-second break"

    elapsed = 20.0
    delayed = json.loads(read())
    later = say(owner, "/neko advice")
    for result in (delayed, json.loads(later())):
        assert result["role_observation"]["appointment_in_s"] == "280"
        assert result["role_observation"]["estimated_overrun_s"] == "440"
        assert "advice" not in result
    elapsed = 300.0
    assert later() is None
    reason.assert_awaited_once()


async def test_numeric_projection_keeps_advice_when_only_the_representation_changes(create):
    from main_logic.role_runtime.issues import Issue

    owner, host, reason = create(domains=())
    issue = Issue(
        "hobby", "playlist", ("track", 1), "Which track?",
        (("tracks", 1, "2"), ("duration_s", 1, "90")), current=lambda: True,
    )
    policy = supervisor.Policy(project=lambda issue, facts: {"tracks": 2, "duration_s": 90.0})
    supervisor.register(owner, "playlist", lambda turn: issue, policy=policy)
    read = say(owner, "Which track?")
    await collect(host)
    assert json.loads(read())["advice"]["suggestion"] == "Wait"
    reason.assert_awaited_once()


async def test_explicit_appointment_user_has_no_side_effect_from_unrelated_text(create):
    owner, _, reason = create()
    for text in ["我还有5分钟就得走", "还有5分钟要走，一局要12分钟，还来得及吗？别分析",
                 "这段时间还够吗？", "/neko advice"]:
        assert say(owner, text) is None
    reason.assert_not_called()


async def test_model_reuse_opt_in_is_stateless_and_does_not_replace_dedicated_settings(create, monkeypatch):
    from main_logic.role_runtime import review_input
    from utils.llm_client import _normalize_messages, _normalize_messages_to_anthropic

    owner, _, _ = create()
    invoke = AsyncMock(return_value=SimpleNamespace(content="{}"))
    owner.manager.session = SimpleNamespace(
        model="synthetic", llm=SimpleNamespace(ainvoke=invoke), history=["not part of this question"],
    )
    env = {}
    monkeypatch.setattr(review_input, "os", SimpleNamespace(environ=env))
    monkeypatch.setattr(settings, "configured_reasoner", lambda: None)
    assert review_input.configured_reasoner(owner) is None
    env["NEKO_DELIBERATION_SESSION_MODEL"] = "synthetic"
    env["NEKO_DELIBERATION_MODEL"] = "synthetic"
    assert review_input.configured_reasoner(owner) is None
    del env["NEKO_DELIBERATION_MODEL"]
    env["NEKO_OFFLINE_REVIEW"] = "1"
    assert review_input.configured_reasoner(owner) is None
    del env["NEKO_OFFLINE_REVIEW"]
    bridge = review_input.configured_reasoner(owner)
    data = json.dumps({"question": "还来得及吗？", "facts": {"limit": "5 min"}}, ensure_ascii=False)
    instruction = "instruction".ljust(4096 - len(data.encode("utf-8")), ".")
    with pytest.raises(ValueError, match="budget"):
        await bridge.invoke(instruction + "!", data)
    invoke.assert_not_called()
    assert await bridge.invoke(instruction, data) == "{}"
    invoke.assert_awaited_once()
    messages, = invoke.await_args.args
    assert _normalize_messages(messages) == [
        {"role": "system", "content": instruction},
        {"role": "user", "content": data},
    ]
    assert _normalize_messages_to_anthropic(messages) == (
        instruction, [{"role": "user", "content": [{"type": "text", "text": data}]}],
    )
    owner.manager.session.model = "different"
    with pytest.raises(RuntimeError):
        await bridge.invoke("instruction", "question")
    assert invoke.await_count == 1


class _BrokenReceipt(dict):
    def get(self, *args):
        raise ValueError("unavailable usage")


@pytest.mark.parametrize(("mode", "metadata", "expected"), [
    *(pytest.param(mode, {}, None, id=mode)
      for mode in ("off", "offline", "no_model", "legacy", "host", "declined", "session")),
    pytest.param("session", {
        "response_metadata": {"token_usage": {
            "prompt_tokens": 6, "completion_tokens": 3,
            "prompt_tokens_details": {"cached_tokens": 2, "cache_creation_input_tokens": 1},
        }},
        "usage_metadata": {"input_tokens": 8, "output_tokens": 4},
    }, (6, 3, 2, 1), id="complete"),
    pytest.param("session", {
        "response_metadata": {"token_usage": {"total_tokens": 8}},
        "usage_metadata": {"input_tokens": 4, "output_tokens": 3, "cache_read_input_tokens": 1},
    }, (5, 3, 1, 0), id="fallback"),
    pytest.param("session", {"usage_metadata": {"input_tokens": 0, "output_tokens": 0}},
                 (0, 0, 0, 0), id="reported-zero"),
    pytest.param("session", {"usage_metadata": {"input_tokens": 6}}, None, id="partial"),
    pytest.param("session", {"usage_metadata": _BrokenReceipt(input_tokens=6)}, None, id="broken"),
])
async def test_role_creation_selects_one_explicit_reasoner(monkeypatch, mode, metadata, expected):
    from main_logic.role_runtime.deliberation import MessageReasoner
    from main_logic.role_runtime.reasoning_schema import INSTRUCTION
    from utils.llm_client import _normalize_messages
    from utils.token_tracker import hooks

    # Both configuration and the role runtime read these process switches.
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    monkeypatch.delenv("NEKO_DELIBERATION_PROPOSALS", raising=False)
    for key, value in {
        "NEKO_DELIBERATION": None if mode == "off" else "1",
        "NEKO_OFFLINE_REVIEW": "1" if mode == "offline" else None,
        "NEKO_DELIBERATION_MODEL": "synthetic" if mode == "legacy" else None,
        "NEKO_DELIBERATION_SESSION_MODEL": None if mode == "no_model" else "synthetic",
    }.items():
        if value is None:
            monkeypatch.delenv(key, raising=False)
        else:
            monkeypatch.setenv(key, value)
    monkeypatch.setattr(settings, "_reasoner_factory", None)
    monkeypatch.setattr(resources, "inference_budget", resources.InferenceBudget(deliberations=12))
    monkeypatch.setattr(resources, "deliberation_limit", lambda: 12)
    ledger = Mock()
    monkeypatch.setattr(hooks.TokenTracker, "get_instance", lambda: ledger)
    chosen = []

    async def answer(instruction, data):
        chosen.append(json.loads(data))
        return reply("", chosen[-1]["facts"])

    async def invoke(messages):
        system, user = _normalize_messages(messages)
        assert system == {"role": "system", "content": INSTRUCTION}
        assert user["role"] == "user"
        return SimpleNamespace(content=await answer(system["content"], user["content"]), **metadata)

    factory = Mock(side_effect=lambda: None if mode == "declined" else MessageReasoner(answer))
    if mode in {"off", "offline", "declined", "host"}:
        settings.configure_reasoner_factory(factory)
    session = SimpleNamespace(model="synthetic", llm=SimpleNamespace(ainvoke=AsyncMock(side_effect=invoke)))
    manager = SimpleNamespace(
        lanlan_name="A", lanlan_basic_config={"A": {"_reserved": {"character_uid": "a" * 32}}},
        session=session,
    )
    owner = runtime.get_runtime(manager)
    try:
        if mode in {"off", "offline"}:
            factory.assert_not_called()
        elif mode in {"host", "declined"}:
            factory.assert_called_once_with()
        host = owner.component("reviews")
        pool = resources.inference_budget
        if expected is not None:
            # A later global replacement cannot take the original admission's receipt.
            monkeypatch.setattr(resources, "inference_budget", resources.InferenceBudget(deliberations=12))
        read = await decide(owner, "我还有5分钟就得走，一局要12分钟，还来得及吗？", "review_time", {"leave_in": 5, "minutes": 12})
        if mode in {"session", "host"}:
            assert host and read and "advice" not in json.loads(read())
            await collect(host)
            assert len(chosen) == 1 and set(chosen[0]) == {"question", "facts"}
            assert json.loads(say(owner, "/neko advice")())["advice"]["suggestion"] == "Wait"
        else:
            assert host is None and not chosen
        assert session.llm.ainvoke.await_count == int(mode == "session")
        ledger.record.assert_not_called()
        assert pool.snapshot("other")["deliberation"]["usage_reports"] == 0
        for role in (owner.kernel.role_id, None):
            row = pool.snapshot(role)["deliberation"]
            assert row["attempts"] == len(chosen) and row["active"] == 0
            assert row["usage_reports"] == int(expected is not None)
            keys = ("input_tokens", "output_tokens", "cached_tokens", "cache_write_tokens")
            assert tuple(row[key] for key in keys) == (expected or (0, 0, 0, 0))
    finally:
        await owner.aclose()


@pytest.mark.parametrize("first", ["timer", "read", "observe", "decline"])
async def test_same_facts_need_an_explicit_request_after_expiry(create, monkeypatch, first):
    from collections import namedtuple
    from dataclasses import replace

    monkeypatch.setenv("NEKO_DELIBERATION_PROPOSALS", "1")
    owner, host, reason = create()
    owner.manager.user_language = "zh-CN"
    goal = namedtuple("Goal", "work_id selection version stage target pending")("draft", 3, 2, 1, 2, True)
    budget = SimpleNamespace(goal=goal, revision="r1", needed_s=900, remaining_s=600)
    work = SimpleNamespace(id="draft", kind="journal", selection=3, stage=1, goal=goal,
                           next_stage_seconds=900, budget=budget)
    interval = SimpleNamespace(phase="focus", revision=1, deadline=2800, remaining_s=1500)
    owner.attach("life", SimpleNamespace(work=work, writing=False, pending_seconds=lambda: 0))
    owner.attach("work", SimpleNamespace(
        mode="work", quiet=False, timer=SimpleNamespace(interval=lambda: interval),
    ))
    old = host.observe("stage_time", source="brainstem")
    assert old is not None
    await collect(host)
    assert host.read(old)["suggestion"] == "Wait"
    fresh = replace(old.issue)
    if first == "decline":
        await decide(owner, "我有点担心这件作品的阶段工时不够。别帮我分析", "review_stage", {"kind": "decline"})
    else:
        # Expire only this review. New observations still have a full lifetime.
        remaining = supervisor.Issue.remaining
        monkeypatch.setattr(supervisor.Issue, "remaining", lambda issue: 0 if issue is old.issue else remaining(issue))
        if first == "timer":
            host._expire(old)
        elif first == "read":
            assert host.read(old) is None

    assert host.observe("stage_time", source="brainstem") is None
    assert host.observe("stage_time", source="specialist") is None
    assert host.consider(fresh, declined=False) is None
    assert supervisor.propose(owner, fresh) is None
    assert host.read(old) is None
    await collect(host)
    reason.assert_awaited_once()

    retry = host.offer(fresh, source="expression")
    assert retry is not None and retry is not old
    await collect(host)
    assert reason.await_count == 2
    assert host.read(retry)["suggestion"] == "Wait"


async def test_only_explicit_request_can_retry_busy_review(create, monkeypatch):
    from functools import partial

    monkeypatch.setenv("NEKO_DELIBERATION_PROPOSALS", "1")
    release = asyncio.Event()
    entered = [asyncio.Event(), asyncio.Event()]

    async def hold(index, question, facts):
        entered[index].set()
        await release.wait()
        return reply(question, facts)

    blockers = [create(str(i), reasoner=partial(hold, i))[1] for i in range(2)]
    owner, host, reason = create()
    issue = game()
    try:
        for i, blocker in enumerate(blockers):
            blocker.offer(game(), source="expression")
            await asyncio.wait_for(entered[i].wait(), 1)
        old = host.offer(issue, source="brainstem")
        await collect(host)
        assert old.status == "busy"
        reason.assert_not_called()
    finally:
        release.set()
        for blocker in blockers:
            await collect(blocker)

    host.offer(issue, source="specialist")
    supervisor.propose(owner, issue)
    await collect(host)
    reason.assert_not_called()
    retry = host.offer(issue, source="expression")
    assert retry is not None and retry is not old
    assert host.offer(issue, source="expression") is retry
    await collect(host)
    assert host.read(retry)["suggestion"] == "Wait"
    assert host.offer(issue, source="expression") is retry
    reason.assert_awaited_once()
