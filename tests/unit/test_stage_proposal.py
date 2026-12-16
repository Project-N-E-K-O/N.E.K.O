"""A real typed turn may elect a comparison. Only the local model replies are synthetic."""

import asyncio
import json
import re
from collections import namedtuple
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from main_logic import core, turn_context
from main_logic.omni_offline_client import _genai_support
from main_logic.role_runtime import resources, review_input, runtime, settings
from tests.unit.test_core_game_route_memory_contract import (
    _make_callback_media_manager,
    _make_offline_session_for_callback_media,
)
from tests.unit.test_role_supervisor import collect, reply
from tests.unit.test_turn_context_request_view import _client, _handler, _saved, _text_step, _view

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]
WORRY = "我有点担心这件作品的阶段工时不够。"
PRIVATE = re.compile(r"[\ue000-\uf8ff]")


def _work(owner):
    # The later work/life batches own the clocks and adoption. Model their read interfaces.
    goal = namedtuple("Goal", "work_id selection version stage target pending")("draft", 3, 2, 1, 2, True)
    budget = SimpleNamespace(goal=goal, revision="r1", needed_s=900, remaining_s=600)
    work = SimpleNamespace(id="draft", kind="journal", selection=3, stage=1, goal=goal,
                           next_stage_seconds=900, budget=budget)
    interval = SimpleNamespace(phase="rest", revision=1, deadline=2800, remaining_s=300)
    owner.attach("life", SimpleNamespace(work=work, writing=False, pending_seconds=lambda: 0))
    owner.attach("work", SimpleNamespace(mode="work", quiet=False, timer=SimpleNamespace(interval=lambda: interval)))
    return budget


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
                              lanlan_basic_config={"A": {"_reserved": {"character_uid": "a" * 32}}})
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


@pytest.mark.parametrize("provider", ["openai", "gemini"])
@pytest.mark.parametrize("case", [
    "accepted", "during", "existing", "refusal", "omitted", "off", "not_stop", "copy", "changed", "enough", "full",
    "exhausted",
])
async def test_typed_work_proposal(monkeypatch, provider, case):
    env = {
        "NEKO_ROLE_RUNTIME": "1", "NEKO_DELIBERATION": "1", "NEKO_DELIBERATION_SESSION_MODEL": "local",
        "NEKO_DELIBERATION_PROPOSALS": "0" if case == "off" else "1",
    }
    monkeypatch.setattr(settings, "os", SimpleNamespace(getenv=env.get))
    monkeypatch.setattr(review_input, "os", SimpleNamespace(environ=env))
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
        assert [role for role, _ in messages] == ["system", "human"]
        calls.append((messages[0][1], json.loads(messages[1][1])))
        return SimpleNamespace(content=reply("", calls[-1][1]["facts"]))

    session = _make_offline_session_for_callback_media()
    session.model = "local"
    session.llm = SimpleNamespace(ainvoke=review)
    manager = _make_callback_media_manager(session)
    manager.memory_server_port = 1
    manager.session_start_time = None
    manager.lanlan_basic_config = {manager.lanlan_name: {"_reserved": {"character_uid": "a" * 32}}}
    owner = runtime.get_runtime(manager)
    host = owner.component("reviews")
    budget = _work(owner)
    remaining = {"full": 437, "exhausted": 0}.get(case)
    if remaining is not None:
        from main_logic.role_runtime import expression

        expression.register(owner, "style", lambda turn: lambda: '{"length":"expanded"}', background=True)
    if case == "existing":
        original = host.observe("stage_time", source="specialist")
        assert original is not None
    if case == "enough":
        budget.remaining_s = 1200
    client = _client(provider, handler=_handler())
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
                budget.revision = "r2"
            suffix = "" if case == "omitted" else marker
            if marker and case == "copy":
                suffix += " 请求私下比较。不解释符号、不改计划、不承诺。"
            step.extend(_text_step(provider, "我们慢慢来。")[:1])
            if suffix:
                step.extend(_text_step(provider, suffix)[:1])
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

            from utils.llm_client import HumanMessage

            # Fill the recall slice first, then charge the localized envelope before padding.
            seed = "memory".ljust(6144 - 1536, "x")
            probe = replace(context, ephemeral=HumanMessage(content=seed))
            memory = seed + "x" * (probe.advice_room() - remaining)
            context = replace(context, ephemeral=HumanMessage(content=memory))
            assert context.advice_room() == remaining
        await client.stream_text(text, turn_context=context)

    session.stream_text = AsyncMock(side_effect=send)

    async def say(text):
        count = len(client.requests)
        await core.LLMSessionManager._process_stream_data_internal(manager, {"input_type": "text", "data": text})
        assert len(client.requests) == len(prompts) == count + 1
        assert not PRIVATE.search(_saved(client))
        return prompts[-1]

    try:
        prompt = await say(WORRY + "别帮我分析" if case == "refusal" else WORRY)
        assert "我们慢慢来。" in _saved(client)
        assert "请求私下比较" not in _saved(client)
        if remaining is not None:
            assert memory and memory in prompt
        if case == "full":
            assert '"reply_length":"expanded"' in prompt and "sharing_a_worry" in prompt
        if case == "exhausted":
            assert '"reply_length"' not in prompt and "sharing_a_worry" not in prompt
        assert len(PRIVATE.findall(prompt)) == int(case not in {"off", "refusal", "enough", "existing", "full", "exhausted"})
        if case not in {"accepted", "during", "existing"}:
            assert host.last is None and not calls
            if case == "refusal":
                assert "declined_analysis" in prompt and "上次结算" not in prompt
                assert host.observe("stage_time", source="brainstem") is None
                assert host.observe("stage_time", source="specialist") is None
                manager._reload_generation = getattr(manager, "_reload_generation", 0) + 1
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
