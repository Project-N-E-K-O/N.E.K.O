"""Real role installation with synthetic clients. No provider or account is used."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from main_logic.role_runtime import resources, runtime, settings, supervisor
from tests.unit.test_character_role_runtime import manager
from tests.unit.test_role_supervisor import collect, game, reply, say
from utils import llm_client

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]
QUESTION = "我还有5分钟就得走，一局要12分钟，还来得及吗？"
FOLLOW = "刚才的建议呢？"


@pytest.fixture
def dedicated(monkeypatch):
    for option in ("SESSION_MODEL", "PROVIDER", "PROTOCOL", "HARD_LIMIT"):
        monkeypatch.delenv("NEKO_DELIBERATION_" + option, raising=False)
    monkeypatch.delenv("NEKO_OFFLINE_REVIEW", raising=False)
    for key, value in {
        "NEKO_ROLE_RUNTIME": "1",
        "NEKO_DELIBERATION": "1",
        "NEKO_DELIBERATION_LIMIT": "12",
        "NEKO_DELIBERATION_MODEL": "separate",
        "NEKO_DELIBERATION_BASE_URL": "https://example.invalid",
        "NEKO_DELIBERATION_API_KEY": "synthetic",
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(settings, "_reasoner_factory", None)
    monkeypatch.setattr(resources, "inference_budget", resources.InferenceBudget())

    async def answer(messages):
        instruction, data = messages
        assert isinstance(instruction, llm_client.SystemMessage)
        assert isinstance(data, llm_client.HumanMessage)
        payload = json.loads(data.content)
        assert set(payload) == {"question", "facts"}
        return llm_client.LLMResponse(
            reply("", payload["facts"]), {"token_usage": {"prompt_tokens": 9, "completion_tokens": 4}},
        )

    client = AsyncMock()
    client.__aenter__.return_value = client
    client.ainvoke.side_effect = answer
    factory = AsyncMock(return_value=client)
    monkeypatch.setattr(llm_client, "create_chat_llm_async", factory)
    return factory, client


@pytest.mark.parametrize(("key", "value"), [
    ("NEKO_DELIBERATION", "0"), ("NEKO_OFFLINE_REVIEW", "1"), ("NEKO_DELIBERATION_LIMIT", "0"),
    ("NEKO_DELIBERATION_MODEL", " "), ("NEKO_DELIBERATION_API_KEY", ""),
    ("NEKO_DELIBERATION_BASE_URL", ""), ("NEKO_DELIBERATION_SESSION_MODEL", "local"),
])
async def test_disabled_or_incomplete_model_never_borrows_chat(monkeypatch, dedicated, key, value):
    monkeypatch.setenv(key, value)
    host = manager()
    host.session = SimpleNamespace(model="local", llm=AsyncMock())
    owner = runtime.get_runtime(host)
    try:
        assert owner.component("reviews") is None
        say(owner, QUESTION)
        dedicated[0].assert_not_called()
        host.session.llm.ainvoke.assert_not_called()
    finally:
        await owner.aclose()


@pytest.mark.parametrize("decline", [False, True])
async def test_explicit_host_factory_remains_authoritative(dedicated, decline):
    callback = AsyncMock(side_effect=reply)
    settings.configure_reasoner_factory(lambda: None if decline else callback)
    owner = runtime.get_runtime(manager())
    try:
        say(owner, QUESTION)
        host = owner.component("reviews")
        if decline:
            assert host is None
        else:
            await collect(host)
            callback.assert_awaited_once()
        dedicated[0].assert_not_called()
    finally:
        await owner.aclose()


@pytest.mark.parametrize("protocol", ["openai", "anthropic", "chatgpt"])
async def test_judgment_survives_chat_replacement_and_accounts_once(dedicated, monkeypatch, protocol):
    factory, client = dedicated
    monkeypatch.setenv("NEKO_DELIBERATION_PROVIDER", protocol)
    if protocol == "chatgpt":
        monkeypatch.delenv("NEKO_DELIBERATION_API_KEY")
        monkeypatch.delenv("NEKO_DELIBERATION_BASE_URL")
        monkeypatch.setenv("NEKO_DELIBERATION_HARD_LIMIT", "1")
        disabled = runtime.get_runtime(manager())
        assert disabled.component("reviews") is None
        await disabled.aclose()
        monkeypatch.delenv("NEKO_DELIBERATION_HARD_LIMIT")
    original = client.ainvoke.side_effect
    started, release = asyncio.Event(), asyncio.Event()

    async def delayed(messages):
        started.set()
        await release.wait()
        return await original(messages)

    client.ainvoke.side_effect = delayed
    host = manager()
    host.session = SimpleNamespace(model="local", llm=AsyncMock())
    owner = runtime.get_runtime(host)
    reviews = owner.component("reviews")
    pool = resources.inference_budget
    try:
        factory.assert_not_called()
        # Repeating a relative "five minutes" question would start a new clock.
        # An observed round, by contrast, has a stable evidence revision.
        issue = game()
        item = supervisor.offer(owner, issue, source="specialist")
        assert supervisor.offer(owner, issue, source="brainstem") is item
        read = say(owner, "这一局来得及吗？")
        assert reviews.last is item and item.sources == {"expression", "specialist", "brainstem"}
        assert "advice" not in json.loads(read())
        await asyncio.wait_for(started.wait(), 1)
        assert pool.snapshot()["deliberation"]["active"] == 1
        old = host.session
        runtime.session_ended(host, old)
        host.session = SimpleNamespace(model="other", llm=AsyncMock())
        release.set()
        await collect(reviews)
        assert read() is None and say(owner, FOLLOW) is None
        assert reviews.read(item)["suggestion"] == "Wait"
        assert json.loads(say(owner, "这一局来得及吗？")())["advice"]["suggestion"] == "Wait"
        assert json.loads(say(owner, FOLLOW)())["advice"]["suggestion"] == "Wait"
        assert say(owner, "不玩了") is None and reviews.read(item) is None
        factory.assert_awaited_once()
        options = factory.await_args.kwargs
        assert options["model"] == "separate" and options["provider_type"] == protocol
        assert options["max_retries"] == 0 and options["max_completion_tokens"] == 512
        old.llm.ainvoke.assert_not_called()
        host.session.llm.ainvoke.assert_not_called()
        client.ainvoke.assert_awaited_once()
        client.__aexit__.assert_awaited_once()
        row = pool.snapshot(owner.kernel.role_id)["deliberation"]
        assert (row["attempts"], row["usage_reports"], row["active"]) == (1, 1, 0)
        assert (row["input_tokens"], row["output_tokens"]) == (9, 4)
    finally:
        release.set()
        await owner.aclose()


@pytest.mark.parametrize("change", ["retire", "reload", "topic", "config", "budget"])
async def test_setup_rechecks_role_evidence_and_budget_before_sending(dedicated, monkeypatch, change):
    factory, client = dedicated
    started, release = asyncio.Event(), asyncio.Event()

    async def prepare(**options):
        started.set()
        await release.wait()
        return client

    factory.side_effect = prepare
    host = manager()
    owner = runtime.get_runtime(host)
    reviews = owner.component("reviews")
    pool = resources.inference_budget
    try:
        say(owner, QUESTION)
        await asyncio.wait_for(started.wait(), 1)
        tasks = tuple(reviews._service._tasks)
        assert pool.diagnostics()["deliberation_setup"]["active"] == 1
        assert pool.diagnostics()["active"] == 0
        if change == "retire":
            runtime.retire(host)
        elif change == "reload":
            host._reload_generation = 1
        elif change == "topic":
            say(owner, "不玩了")
        elif change == "config":
            monkeypatch.setenv("NEKO_DELIBERATION_MODEL", "another")
        else:
            monkeypatch.setattr(reviews._service, "_max_calls", 0)
        release.set()
        await asyncio.gather(*tasks)
        client.ainvoke.assert_not_called()
        client.__aexit__.assert_awaited_once()
        assert pool.snapshot()["deliberation"]["attempts"] == 0
        assert pool.diagnostics()["deliberation_setup"]["active"] == 0
        if change == "retire":
            factory.side_effect = None
            replacement = runtime.get_runtime(manager())
            try:
                say(replacement, QUESTION)
                await collect(replacement.component("reviews"))
                assert json.loads(say(replacement, FOLLOW)())["advice"]["suggestion"] == "Wait"
                client.ainvoke.assert_awaited_once()
                assert factory.await_count == 2
            finally:
                await replacement.aclose()
    finally:
        release.set()
        await owner.aclose()


@pytest.mark.parametrize("phase", ["limit", "setup", "invoke", "truncated", "tools"])
async def test_model_failures_keep_local_facts_and_release_slots(dedicated, phase):
    factory, client = dedicated
    if phase == "setup":
        factory.side_effect = RuntimeError()
    elif phase == "invoke":
        client.ainvoke.side_effect = RuntimeError()
    elif phase in {"truncated", "tools"}:
        original = client.ainvoke.side_effect

        async def incomplete(messages):
            answer = await original(messages)
            return SimpleNamespace(content=answer.content, tool_calls=[{}] if phase == "tools" else [],
                                   response_metadata={"finish_reason": "length" if phase == "truncated" else "stop"})

        client.ainvoke.side_effect = incomplete
    pool = resources.inference_budget
    owner = runtime.get_runtime(manager())
    try:
        if phase == "limit":
            pool._limits["deliberation"] = 0
        read = say(owner, QUESTION)
        await collect(owner.component("reviews"))
        assert "advice" not in json.loads(read())
        assert pool.snapshot()["deliberation"]["active"] == 0
        assert pool.diagnostics()["deliberation_setup"]["active"] == 0
        assert factory.await_count == int(phase != "limit")
        sent = int(phase not in {"limit", "setup"})
        assert pool.snapshot()["deliberation"]["attempts"] == sent
        assert client.__aexit__.await_count == sent
    finally:
        await owner.aclose()
