"""A real typed turn may elect a comparison. Only the local model replies are synthetic."""

import asyncio
import json
import re
from collections import namedtuple
from datetime import date
from functools import partial
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest

from main_logic import core, turn_context
from main_logic.hobby_ledger import HobbyLedger
from main_logic.omni_offline_client import _genai_support
from main_logic.role_runtime import resources, runtime, settings
from tests.unit.test_core_game_route_memory_contract import (
    _make_callback_media_manager,
    _make_offline_session_for_callback_media,
)
from tests.unit.test_installed_stage import ADOPT, BUDGET, CANCEL, _settle, work_clock as work_clock
from tests.unit.test_offline_turn_cancellation_e2e import _emitted
from tests.unit.test_role_supervisor import collect, create as create, reply
from tests.unit.test_turn_context_request_view import _client, _handler, _saved, _text_step, _view
from utils.llm_client import HumanMessage, SystemMessage

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]
WORRY = "我有点担心这件作品的阶段工时不够。"
PRIVATE = re.compile(r"[\ue000-\uf8ff]")


def _work(owner):
    # Keep the installed desk and timer. Only the work snapshot is synthetic.
    goal = namedtuple("Goal", "work_id selection version stage target pending")("draft", 3, 2, 1, 2, True)
    budget = SimpleNamespace(goal=goal, revision="r1", needed_s=900, remaining_s=600)
    work = SimpleNamespace(id="draft", kind="journal", selection=3, stage=1, goal=goal,
                           next_stage_seconds=900, budget=budget)
    desk = owner.component("work")
    desk.mode = "work"
    desk.timer.start("rest", duration_s=300)
    owner.attach("life", SimpleNamespace(work=work, writing=False, pending_seconds=lambda: 0))
    return budget


@pytest.fixture
def funded_stage(create):
    from main_logic.role_runtime import install_work

    owner, host, reasoner = create()
    install_work.install(owner)
    _work(owner).remaining_s = 1200
    return owner, host, reasoner


@pytest.mark.parametrize("phase", [None, "focus", "rest"])
async def test_explicit_stage_time_with_enough_budget_is_still_readable(funded_stage, phase):
    from tests.unit.test_role_supervisor import say

    owner, host, reasoner = funded_stage
    interval = SimpleNamespace(phase=phase, revision=1, deadline=1500, remaining_s=1000) if phase else None
    owner.component("work").timer.interval = lambda: interval
    assert host.observe("stage_time", source="brainstem") is None
    read = say(owner, "这件作品的阶段目标来得及吗？")
    assert read is not None
    answer = json.loads(read())["role_observation"]["answer"]
    assert "还需15分钟" in answer and "剩20分钟" in answer and "本阶段预算够" in answer
    assert ("工时上限" in answer) == (phase == "focus")
    assert ("休息不计工时" in answer) == (phase == "rest")
    await collect(host)
    reasoner.assert_not_called()


@pytest.mark.parametrize("change", ["same", "proposal", "budget", "topic"])
async def test_stage_strategy_after_natural_expiry_uses_the_current_question(funded_stage, monkeypatch, change):
    from tests.unit.test_role_supervisor import say

    owner, host, reason = funded_stage
    budget = owner.component("life").work.budget
    budget.remaining_s = 600
    if change == "proposal":
        from main_logic.role_runtime import expression

        monkeypatch.setenv("NEKO_DELIBERATION_PROPOSALS", "1")
        owner.manager.session = object()
        turn = expression.Turn(owner, WORRY, "text", owner.input_revision)
        host.prepare(turn).proposal.submit()
    else:
        assert say(owner, "这件作品的阶段目标来得及吗？")()
        assert say(owner, "那具体怎么安排？")
    await collect(host)
    old = host.last
    assert host.read(old)["suggestion"] == "Wait"
    # Expire the existing evidence, leaving genuinely new snapshots a full TTL.
    remaining = type(old.issue).remaining
    monkeypatch.setattr(type(old.issue), "remaining", lambda item: 0 if item is old.issue else remaining(item))
    host._expire(old)
    assert host.read(old) is None and host.last is None and host.last_question("stage_time") is None
    assert host.observe("stage_time", source="brainstem") is None
    reason.assert_awaited_once()

    if change == "budget":
        budget.remaining_s = 1200
    elif change == "topic":
        assert json.loads(say(owner, "换个话题")())["mode"] == "work"
    result = say(owner, "那具体怎么安排？")
    await collect(host)
    if change in ("same", "proposal"):
        assert result and json.loads(result())["advice"]["suggestion"] == "Wait"
        assert host.last is not old and reason.await_count == 2
    else:
        # The desk still supplies background state, but the previous judgment is gone.
        state = json.loads(result())
        assert state["mode"] == "work" and "advice" not in state and "role_observation" not in state
        assert host.last is None and host.last_question("stage_time") is None
        reason.assert_awaited_once()


async def test_stage_facts_outlive_the_previous_review(funded_stage, monkeypatch):
    from main_logic.role_runtime.issues import Issue
    from tests.unit.test_role_supervisor import say

    owner, host, reason = funded_stage
    owner.component("life").work.budget.remaining_s = 600
    previous = host.observe("stage_time", source="brainstem")
    await collect(host)
    read = say(owner, "这件作品的阶段目标来得及吗？")
    assert read and "还需15分钟" in read()
    assert host.last is previous
    remaining = Issue.remaining
    monkeypatch.setattr(Issue, "remaining", lambda item: 0 if item is previous.issue else remaining(item))
    host._expire(previous)
    assert host.last is None and host.read(previous) is None
    assert "还需15分钟" in (read() or "") and "advice" not in json.loads(read())
    reason.assert_awaited_once()


@pytest.mark.parametrize("voice,same", [
    ("刚才的建议呢？", True), ("这件作品的阶段目标来得及吗？", True),
    (None, False), ("换个话题", False), ("别帮我分析", False),
])
async def test_selected_stage_with_intervening_input(funded_stage, voice, same):
    from main_logic.role_runtime import expression
    from tests.unit.test_role_supervisor import say

    owner, host, reason = funded_stage
    owner.manager.session = object()
    owner.component("life").work.budget.remaining_s = 600

    def assert_only_desk(reader):
        if isinstance(owner.component("work"), SimpleNamespace):
            # The clock-only fixture has no desk projection.
            assert reader is None
        else:
            state = json.loads(reader())
            assert state["mode"] == "work" and "advice" not in state and "role_observation" not in state
        assert host.last is None and host.last_question("stage_time") is None

    item = host.observe("stage_time", source="brainstem")
    await collect(host)
    initial = json.loads(say(owner, "这件作品的阶段目标来得及吗？")())
    assert "差5分钟" in initial["role_observation"]["answer"]
    assert host.last is item
    readers = []
    if voice is None:
        runtime.interrupt(owner.manager)
    else:
        expression.observe_voice(owner.manager, voice, on_role_advice=readers.append)
    # Text arrives before the transcript's call_soon preparation.
    read = say(owner, "还差多少时间？")
    if same:
        assert read and json.loads(read()) == initial
        assert "advice" not in json.loads(read())
    else:
        assert_only_desk(read)
    await asyncio.sleep(0)
    assert all(old() is None for old in readers)
    strategy = say(owner, "那具体怎么安排？")
    await collect(host)
    if same:
        assert host.last is item
        assert json.loads(strategy())["advice"]["suggestion"] == "Wait"
    else:
        assert_only_desk(strategy)
    reason.assert_awaited_once()


async def test_voice_handoff_refreshes_changed_stage_cap(funded_stage):
    from main_logic.role_runtime import expression

    owner, host, reason = funded_stage
    interval = SimpleNamespace(phase="focus", revision=1, deadline=1500, remaining_s=800)
    owner.component("work").timer.interval = lambda: interval
    previous = host.observe("stage_time", source="brainstem")
    readers = []
    expression.observe_voice(owner.manager, "这件作品的阶段目标来得及吗？", on_role_advice=readers.append)
    assert host._valid_request(SimpleNamespace(purpose="stage_time", intent_revision=previous.serial))
    interval.remaining_s = 799
    await asyncio.sleep(0)
    await collect(host)
    line = readers[0]()
    assert line and "799秒" in line and "还差101秒" in line
    assert host.last is None
    reason.assert_not_called()


async def test_focus_cap_refreshes_without_another_automatic_review(funded_stage):
    from tests.unit.test_role_supervisor import say

    owner, host, reasoner = funded_stage
    interval = SimpleNamespace(phase="focus", revision=1, deadline=1500, remaining_s=800)
    owner.component("work").timer.interval = lambda: interval
    unposted = 0
    owner.component("life").pending_seconds = lambda: unposted
    review = host.observe("stage_time", source="brainstem")
    assert review is not None
    await collect(host)
    ask = "这件作品的阶段目标来得及吗？"
    read = say(owner, ask)
    initial = read()
    assert "800秒" in initial and "还差100秒" in initial

    interval.remaining_s = 799.75
    unposted = 0.25
    assert read() == initial
    interval.remaining_s = 780
    unposted = 20
    assert host.observe("stage_time", source="specialist") is review
    assert read() == initial
    unposted = 0
    assert not review.issue.current() and "800秒" not in (read() or "")
    refreshed = say(owner, ask)()
    assert "上限13分钟" in refreshed and "还差2分钟" in refreshed
    for remaining in (779, 778):
        interval.remaining_s = remaining
        assert host.observe("stage_time", source="brainstem") is None
    await collect(host)
    reasoner.assert_awaited_once()


@pytest.mark.parametrize("reload", [False, True])
@pytest.mark.parametrize("source", ["read", "pending", "specialist"])
async def test_review_reuse_requires_same_manager_generation(monkeypatch, reload, source):
    from main_logic.role_runtime import expression, stage_proposal
    from tests.unit.test_role_supervisor import say

    entered, finish = asyncio.Event(), asyncio.Event()

    async def slow(prompt, facts):
        entered.set()
        await finish.wait()
        return reply(prompt, facts)

    reasoner = AsyncMock(side_effect=slow)
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    monkeypatch.setenv("NEKO_DELIBERATION", "1")
    monkeypatch.setenv("NEKO_DELIBERATION_PROPOSALS", "1")
    monkeypatch.setattr(settings, "configured_reasoner", lambda: reasoner)
    monkeypatch.setattr(resources, "deliberation_limit", lambda: 12)
    monkeypatch.setattr(resources, "inference_budget", resources.InferenceBudget())
    manager = SimpleNamespace(lanlan_name="A", session=object(), user_language="zh-CN", _reload_generation=2,
                              character_basic_config={"A": {"_reserved": {"character_uid": "a" * 32}}})
    owner = runtime.get_runtime(manager)
    host = owner.component("reviews")
    try:
        _work(owner)
        if source == "specialist":
            original = host.observe("stage_time", source="specialist")
        else:
            runtime.interrupt(manager)
            turn = expression.Turn(owner, WORRY, "text", owner.input_revision)
            stage_proposal.prepare(host, turn).proposal.submit()
            original = host.last
        assert original is not None
        await asyncio.wait_for(entered.wait(), 1)
        if source == "read":
            finish.set()
            await collect(host)
            assert host.read(original)["suggestion"] == "Wait"
        if reload:
            # No reader observes the transient reload flag.
            manager._reload_pending = True
            manager._reload_generation += 1
            manager._reload_pending = False
        finish.set()
        await collect(host)
        assert runtime.get_runtime(manager) is owner
        if source == "specialist":
            say(owner, "这件作品的阶段目标来得及吗？")
        follow = say(owner, "刚才的建议呢？")
        if not reload:
            assert host.last is original
            assert json.loads(follow())["advice"]["suggestion"] == "Wait"
            reasoner.assert_awaited_once()
            return
        assert host.last is not original and host.read(original) is None
        assert follow is None or "advice" not in json.loads(follow())
        fresh = host.observe("stage_time", source="brainstem")
        assert fresh is not None and fresh is not original
        await collect(host)
        assert host.read(fresh)["suggestion"] == "Wait" and reasoner.await_count == 2
    finally:
        finish.set()
        await owner.aclose()


@pytest.mark.parametrize("replace", [False, True])
async def test_deferred_stage_proposal_expires_with_its_registration(create, monkeypatch, replace):
    from main_logic.role_runtime import expression, install_work, stage_proposal, supervisor

    monkeypatch.setenv("NEKO_DELIBERATION_PROPOSALS", "1")
    owner, host, reasoner = create(domains=())
    owner.manager.session = object()
    install_work.install(owner)
    _work(owner)
    policy = supervisor.Policy(prepare=stage_proposal.prepare)

    def resolve(turn):
        return None

    remove = supervisor.register(owner, "stage_time", resolve, policy=policy)
    turn = expression.Turn(owner, WORRY, "text", owner.input_revision)
    concern = host.prepare(turn)
    proposal = concern.proposal
    assert proposal.read()

    # The stream already saw the marker. Even identical callbacks are a new registration.
    remove()
    if replace:
        supervisor.register(owner, "stage_time", resolve, policy=policy)
    proposal.submit()
    await collect(host)
    reasoner.assert_not_called()
    assert host.last is None and concern() is None and proposal.read() is None

    if not replace:
        supervisor.register(owner, "stage_time", resolve, policy=policy)
    host.prepare(turn).proposal.submit()
    await collect(host)
    reasoner.assert_awaited_once()
    assert host.read(host.last)["suggestion"] == "Wait"


@pytest.mark.parametrize("visible", ["a\n  b", "ab", "a b", "a\n b", "a\n  b\n", "a"])
async def test_proposal_confirmation_requires_exact_visible_spacing(monkeypatch, visible):
    from main_logic.omni_offline_client._expression_proposal import ExpressionProposal
    from main_logic.omni_offline_client._reply_lines import ReplyLineScreen

    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    monkeypatch.setenv("NEKO_DELIBERATION", "1")
    monkeypatch.setenv("NEKO_DELIBERATION_PROPOSALS", "1")
    marker = "\ue001"
    submit = Mock()
    proposal = ExpressionProposal(marker=marker, read=lambda: "Compare " + marker, submit=submit, topic="work")
    assert proposal.claim()
    assert marker in proposal.supplement("work", available=128)
    screen = ReplyLineScreen(on_discard_blank=proposal.discard_blank)
    for chunk in ("\n", "a", "\n", "  ", "b", "\n"):
        assert proposal.feed(chunk) == chunk
        screen.feed(chunk)
    assert proposal.feed(marker) == ""
    assert proposal.end("stop") == ""
    screen.flush()
    proposal.confirm(visible)
    assert submit.call_count == int(visible == "a\n  b")


@pytest.mark.parametrize("provider", ["openai", "gemini"])
@pytest.mark.parametrize("case", [
    "thought", "marked_thought", "marked_reply", "marker_only", "wrong", "duplicate", "repeated", "trailing",
])
async def test_proposal_empty_response_retry(monkeypatch, provider, case):
    from main_logic.omni_offline_client import TurnContext
    from main_logic.omni_offline_client._expression_proposal import ExpressionProposal

    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    monkeypatch.setenv("NEKO_DELIBERATION", "1")
    monkeypatch.setenv("NEKO_DELIBERATION_PROPOSALS", "1")
    monkeypatch.setattr(_genai_support, "_GENAI_AVAILABLE", True)
    monkeypatch.setattr("utils.token_tracker.TokenTracker.get_instance", lambda: None)
    marker = "\ue001"
    submit = Mock()
    proposal = ExpressionProposal(marker=marker, read=lambda: "Compare " + marker, submit=submit, topic="work")
    context = TurnContext(read_advice=lambda: "work", proposal=proposal)
    client = _client(provider, handler=_handler())
    first = []
    if case in {"thought", "marked_thought", "marked_reply"}:
        thought = "Thinking" + (marker if case != "thought" else "")
        chunk = _text_step(provider, thought)[0]
        if provider == "gemini":
            chunk.candidates[0].content.parts[0].thought = True
        else:
            chunk.reasoning_content = thought
            chunk.content = ""
        first.append(chunk)
    replies = {
        "marked_reply": ["First" + marker],
        "marker_only": [marker],
        "wrong": ["\ue002"],
        "duplicate": [marker * 2],
        "repeated": [marker, marker],
        "trailing": [marker, " "],
    }
    for chunk in replies.get(case, []):
        first.append(_text_step(provider, chunk)[0])
    if provider == "gemini":
        first[-1].candidates[0].finish_reason = "STOP"
    else:
        first.extend(_text_step(provider, "")[-1:])
    client.script = [first, _text_step(provider, "Retry")]

    await client.stream_text(WORRY, turn_context=context)

    def prompt(request):
        return "\n".join(body for _, body, _ in _view(request, provider))

    assert marker in prompt(client.requests[0])
    assert not PRIVATE.search(_saved(client)) and "Thinking" not in _saved(client)
    submit.assert_not_called()
    if case in {"thought", "marked_thought", "marker_only"}:
        assert len(client.requests) == 2
        assert marker not in prompt(client.requests[1])
        assert "Retry" in _saved(client)
    else:
        assert len(client.requests) == 1
        assert ("First" in _saved(client)) == (case == "marked_reply")


def _proposal_chat(monkeypatch, provider, case, *, directory=None, remaining=None, reply_chunks=None):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    monkeypatch.setenv("NEKO_DELIBERATION", "0" if case == "disabled" else "1")
    monkeypatch.setenv("NEKO_DELIBERATION_SESSION_MODEL", "local")
    monkeypatch.setenv("NEKO_DELIBERATION_PROPOSALS", "0" if case == "off" else "1")
    monkeypatch.delenv("NEKO_DELIBERATION_MODEL", raising=False)
    monkeypatch.delenv("NEKO_OFFLINE_REVIEW", raising=False)
    monkeypatch.setattr(settings, "_reasoner_factory", None)
    monkeypatch.setattr(resources, "deliberation_limit", lambda: 12)
    monkeypatch.setattr(resources, "inference_budget", resources.InferenceBudget())
    monkeypatch.setattr(_genai_support, "_GENAI_AVAILABLE", True)
    monkeypatch.setattr("utils.token_tracker.TokenTracker.get_instance", lambda: None)
    monkeypatch.setattr(core, "aload_global_conversation_settings", AsyncMock(return_value={}))
    monkeypatch.setattr(core, "dispatch_text_user_message", lambda *_: None)
    monkeypatch.setattr(turn_context, "_post_json", AsyncMock(return_value={"result": "miss"}))
    calls = []

    async def review(messages):
        instruction, query = messages
        assert isinstance(instruction, SystemMessage) and isinstance(query, HumanMessage)
        calls.append((instruction.content, json.loads(query.content)))
        return SimpleNamespace(content=reply("", calls[-1][1]["facts"]))

    session = _make_offline_session_for_callback_media()
    session.model = "local"
    session.llm = SimpleNamespace(ainvoke=review)
    manager = _make_callback_media_manager(session)
    manager.memory_server_port = 1
    manager.session_start_time = None
    manager.character_basic_config = {manager.lanlan_name: {"_reserved": {"character_uid": "a" * 32}}}
    if directory is not None:
        manager._config_manager = SimpleNamespace(app_docs_dir=directory)
    owner = runtime.get_runtime(manager)
    host = owner.component("reviews")
    client = _client(provider, handler=_handler())
    if case == "accepted" and provider == "openai":
        # A past image request disabled tools only for requests carrying images.
        client._openai_tools_unsupported_with_images = True
        assert client._openai_tools_payload()
    prompts = []
    memory = None

    async def send(text, **kwargs):
        nonlocal memory
        step = []

        async def respond():
            prompt = "\n".join(body for _, body, _ in _view(client.requests[-1], provider))
            prompts.append(prompt)
            marker = next(iter(PRIVATE.findall(prompt)), "")
            if marker and case == "during":
                host.observe("stage_time", source="specialist")
                host.observe("stage_time", source="brainstem")
            if marker and case == "changed":
                owner.component("life").work.budget.revision = "r2"
            suffix = "" if case == "omitted" else marker
            if marker and case == "copy":
                suffix += " 请求私下比较。不解释符号、不改计划、不承诺。"
            chunks = reply_chunks
            if chunks is None:
                # Vary the synthetic replies to setup commands so the normal repetition guard stays active.
                body = "我们慢慢来。" if directory is None or text == WORRY else f"已收到第 {len(prompts)} 条。"
                chunks = ["我们", " ", "慢慢来。"] if case == "spaced" and text == WORRY else [body]
            for chunk in chunks:
                step.extend(_text_step(provider, chunk)[:1])
            if suffix:
                if case == "newline":
                    suffix = "\n" + suffix
                step.extend(_text_step(provider, suffix)[:1])
                if case == "after_marker":
                    step.extend(_text_step(provider, " ")[:1])
            if case != "not_stop":
                if provider == "gemini":
                    step[-1].candidates[0].finish_reason = "STOP"
                else:
                    step.extend(_text_step(provider, "")[-1:])

        step.append(respond)
        client.script.append(step)
        context = kwargs.get("turn_context")
        if remaining is not None:
            from dataclasses import replace

            # Fill the recall slice first, then charge the localized envelope before padding.
            seed = "memory".ljust(6144 - 1536, "x")
            probe = replace(context, ephemeral=HumanMessage(content=seed))
            memory = seed + "x" * (probe.advice_room() - remaining)
            context = replace(context, ephemeral=HumanMessage(content=memory))
            assert context.advice_room() == remaining
        if case == "accepted" and not prompts:
            from main_logic.omni_offline_client import TurnContext

            with patch.object(
                TurnContext, "request_ephemeral", autospec=True, side_effect=TurnContext.request_ephemeral,
            ) as read:
                await client.stream_text(text, turn_context=context)
                read.assert_called_once()
        else:
            await client.stream_text(text, turn_context=context)

    session.stream_text = AsyncMock(side_effect=send)

    async def say(text):
        count = len(client.requests)
        await core.LLMSessionManager._process_stream_data_internal(manager, {"input_type": "text", "data": text})
        assert len(client.requests) == len(prompts) == count + 1
        assert not PRIVATE.search(_saved(client))
        if remaining is not None:
            assert memory and memory in prompts[-1]
        return prompts[-1]

    return owner, host, client, say, calls


@pytest.mark.parametrize("provider", ["openai", "gemini"])
@pytest.mark.parametrize("chunks, expected, submitted", [
    pytest.param(("我们慢慢", "来 [", "\n"), "我们慢慢来 [\n", True, id="held-bracket"),
    pytest.param(("我们慢慢来。\n", "小", " "), "我们慢慢来。\n小 ", True, id="possible-name"),
    pytest.param(("我们慢慢来。", "<seed:tool_", "call>lookup"), "我们慢慢来。", False, id="removed-at-end"),
    pytest.param(("L | ", "我们慢慢来。"), "我们慢慢来。", False, id="removed-label"),
    pytest.param(("我们慢慢", "<seed:tool_call>lookup</seed:tool_call>", "来。"), "我们慢慢来。", False, id="removed-tool"),
])
async def test_proposal_matches_display_after_filtering(monkeypatch, provider, chunks, expected, submitted):
    owner, host, client, say, calls = _proposal_chat(monkeypatch, provider, "accepted", reply_chunks=chunks)
    _work(owner)
    # The tool filter and speaker check may each hold a possible delimiter across chunks.
    client.master_name = "小明"
    client._prefix_buffer_size = 7
    try:
        prompt = await say(WORRY)
        assert len(PRIVATE.findall(prompt)) == 1
        assert "".join(_emitted(client)) == json.loads(_saved(client))[-1] == expected
        assert (host.last is not None) == submitted
        await collect(host)
        assert len(calls) == int(submitted)
    finally:
        await owner.aclose()


@pytest.mark.parametrize("chunks, submitted", [
    (("短回答", "\n"), True),
    (("私有思考</think>", "短回答", "\n"), False),
])
async def test_proposal_distinguishes_buffered_reply_from_removed_thinking(monkeypatch, chunks, submitted):
    owner, host, client, say, calls = _proposal_chat(monkeypatch, "openai", "accepted", reply_chunks=chunks)
    _work(owner)
    client.model = "qwen3.6"
    client._prefix_buffer_size = 7
    monkeypatch.setattr(client, "stream_text", partial(client.stream_text, thinking_on=True))
    try:
        await say(WORRY)
        assert "".join(_emitted(client)) == json.loads(_saved(client))[-1] == "短回答\n"
        await collect(host)
        assert len(calls) == int(submitted)
    finally:
        await owner.aclose()


@pytest.mark.parametrize("provider", ["openai", "gemini"])
@pytest.mark.parametrize("prefix_size", [6, 7, 20])
async def test_proposal_matches_the_prefix_buffer_at_end_of_reply(monkeypatch, provider, prefix_size):
    owner, host, client, say, _ = _proposal_chat(monkeypatch, provider, "newline")
    _work(owner)
    client._prefix_buffer_size = prefix_size
    try:
        await say(WORRY)
        # The first six characters arrive together. The final newline is visible
        # only if it joins them before the prefix buffer has been released.
        expected = "我们慢慢来。" + ("\n" if prefix_size > 6 else "")
        assert json.dumps(expected, ensure_ascii=False) in _saved(client)
        assert host.last is not None
        await collect(host)
    finally:
        await owner.aclose()


@pytest.mark.parametrize("provider", ["openai", "gemini"])
@pytest.mark.parametrize("case", [
    "accepted", "during", "existing", "refusal", "omitted", "off", "not_stop", "copy", "changed", "enough", "full",
    "exhausted", "spaced", "newline", "after_marker",
])
async def test_typed_work_proposal(monkeypatch, provider, case):
    remaining = {"full": 437, "exhausted": 0}.get(case)
    owner, host, client, say, calls = _proposal_chat(monkeypatch, provider, case, remaining=remaining)
    budget = _work(owner)
    expected_reply = "我们 慢慢来。" if case == "spaced" else "我们慢慢来。"
    if remaining is not None:
        owner.component("work").control("length", "expanded")
    if case == "existing":
        original = host.observe("stage_time", source="specialist")
        assert original is not None
    if case == "enough":
        budget.remaining_s = 1200
    try:
        if case in {"spaced", "newline", "after_marker"}:
            from main_logic.omni_offline_client._expression_proposal import ExpressionProposal

            # Keep internal spaces, but drop a trailing blank before the marker.
            with patch.object(
                ExpressionProposal, "confirm", autospec=True, side_effect=ExpressionProposal.confirm,
            ) as confirm:
                prompt = await say(WORRY)
                confirm.assert_called_once()
                assert confirm.call_args.args[1] == expected_reply
        else:
            prompt = await say(WORRY + "别帮我分析" if case == "refusal" else WORRY)
        assert expected_reply in _saved(client)
        assert "请求私下比较" not in _saved(client)
        if case == "full":
            assert '"reply_length":"expanded"' in prompt and "sharing_a_worry" in prompt
        if case == "exhausted":
            assert '"reply_length"' not in prompt and "sharing_a_worry" not in prompt
        assert len(PRIVATE.findall(prompt)) == int(case not in {"off", "refusal", "enough", "existing", "full", "exhausted"})
        if case not in {"accepted", "during", "existing", "spaced", "newline"}:
            assert host.last is None and not calls
            if case == "refusal":
                assert "declined_analysis" in prompt and "上次结算" not in prompt
                assert host.observe("stage_time", source="brainstem") is None
                assert host.observe("stage_time", source="specialist") is None
                owner.manager._reload_generation = owner.reload_generation + 1
                assert host.observe("stage_time", source="specialist") is None
            return
        item = host.last
        assert item is not None
        assert host.observe("stage_time", source="brainstem") is item
        assert host.observe("stage_time", source="specialist") is item
        if case == "existing":
            assert item is original and item.sources == {"brainstem", "specialist"}
        else:
            assert item.sources == {"expression", "brainstem", "specialist"}
        await collect(host)
        assert len(calls) == 1 and item.status == "ready"
        instruction, data = calls[0]
        assert "300" in instruction and WORRY not in str(data)
        assert len(data["facts"]) == 5
        assert "Wait" in await say("刚才的建议呢？")
        assert item.sources == {"expression", "brainstem", "specialist"}
        assert "Wait" not in await say("这段时间还够吗？")
        await say("别分析了。")
        assert item.status == "stale"
        assert "Wait" not in await say("刚才的建议呢？")
        assert host.observe("stage_time", source="specialist") is None
        assert resources.inference_budget.snapshot()["deliberation"]["attempts"] == len(calls) == 1
    finally:
        await owner.aclose()


@pytest.mark.parametrize("provider", ["openai", "gemini"])
@pytest.mark.parametrize("case", ["proposal_first", "timer_first", "off", "disabled"])
async def test_installed_work_proposal(tmp_path, monkeypatch, work_clock, provider, case):
    from utils import preferences

    monkeypatch.setenv("NEKO_HOBBIES", "1")
    monkeypatch.setenv("NEKO_FOCUS_TIMER", "1")
    monkeypatch.setattr(preferences, "aload_global_conversation_settings", AsyncMock(return_value={}))
    owner, host, client, say, calls = _proposal_chat(monkeypatch, provider, case, directory=tmp_path)
    # Exercise the real confirmation callback before asking for a work plan.
    owner.manager.websocket = SimpleNamespace(send_json=AsyncMock(), _neko_action_scope="controller")
    monkeypatch.setattr("main_logic.role_runtime.action_confirm.is_remote_backend_deployment", lambda: False)
    desk, life = owner.component("work"), owner.component("life")
    life.today = lambda: date(2026, 12, 16)

    async def ask(text):
        prompt = await say(text)
        if desk._pending is not None:
            await desk._pending
        await _settle(owner)
        if host:
            await collect(host)
        return prompt

    try:
        assert life.identity[0] == tmp_path / "companion"
        for command in ("一起工作吧", "/neko journal", ADOPT, BUDGET):
            await ask(command)
        book = HobbyLedger(*life.identity, create=False)
        before = book.saved_stage_budget()
        assert life.work.kind == "journal" and book.saved_stage_goal().pending
        assert (before.needed_s, before.remaining_s, before.credited_s) == (900, 600, 0)
        assert not calls
        if case == "timer_first":
            work_clock.seconds += 1
            await ask("休息5分钟，到点提醒我")
            assert desk.timer.interval().phase == "rest" and len(calls) == 1
            original = host._reviews["stage_time"]
            assert original.sources == {"brainstem", "specialist"}

        prompt = await ask(WORRY)
        assert len(PRIVATE.findall(prompt)) == int(case == "proposal_first")
        assert "请求私下比较" not in _saved(client) and "我们慢慢来。" in _saved(client)
        if case in {"off", "disabled"}:
            assert (host is None) == (case == "disabled")
            assert "Wait" not in await ask("刚才的建议呢？")
            assert not calls and resources.inference_budget.snapshot()["deliberation"]["attempts"] == 0
            return

        item = host.last
        assert item and item.status == "ready" and len(calls) == 1
        assert "Wait" in await ask("刚才的建议呢？")
        assert "Wait" not in await ask("这段时间还够吗？")
        assert "Same deadline" in await ask("那具体怎么安排？")
        assert host.last is item
        instruction, data = calls[0]
        assert "300" in instruction and WORRY not in str(data)
        settled = book.saved_stage_budget()
        if case == "timer_first":
            assert item is original and item.sources == {"expression", "specialist", "brainstem"}
            assert data["facts"]["max_credit_s_since_settlement"] == "0"
            assert (settled.needed_s, settled.remaining_s, settled.credited_s) == (899, 599, 1)
            assert "declined_analysis" in await ask(WORRY + "别帮我分析")
            assert book.saved_stage_budget() == settled
        else:
            assert item.sources == {"expression"} and settled == before
            await ask("把这件作品的阶段工时预算改为20分钟")
            assert book.saved_stage_budget().remaining_s == 1200
        assert item.status == "stale" and host.last is None
        assert "Wait" not in await ask("刚才的建议呢？")
        await ask(CANCEL)
        assert not book.saved_stage_goal().pending and book.saved_stage_budget() is None
        assert "Wait" not in await ask("那具体怎么安排？")
        assert resources.inference_budget.snapshot()["deliberation"]["attempts"] == len(calls) == 1
    finally:
        await owner.aclose()
