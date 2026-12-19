"""Real role installation with synthetic clients. No provider or account is used."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from main_logic.role_runtime import resources, runtime, settings, supervisor
from tests.unit.test_character_role_runtime import manager
from tests.unit.test_role_supervisor import collect, decide, game, reply, say
from utils import llm_client

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]
QUESTION = "我还有5分钟就得走，一局要12分钟，还来得及吗？"
FOLLOW = "/neko advice"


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
        await decide(owner, QUESTION, "review_time", {"leave_in": 5, "minutes": 12})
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
        await decide(owner, QUESTION, "review_time", {"leave_in": 5, "minutes": 12})
        host = owner.component("reviews")
        if decline:
            assert host is None
        else:
            await collect(host)
            callback.assert_awaited_once()
        dedicated[0].assert_not_called()
    finally:
        await owner.aclose()


@pytest.mark.parametrize(("provider", "url", "protocol", "request_path", "tenant"), [
    ("anthropic", "https://api.anthropic.com/v1?tenant=blue", None, "/v1/messages", "blue"),
    ("anthropic", "https://example.invalid/v1", None, "/v1/v1/messages", None),
    ("anthropic", "https://api.anthropic.com/v1", "custom", "/v1/v1/messages", None),
    ("anthropic", "https://example.invalid/v1", "anthropic", "/v1/messages", None),
    (None, "https://api.anthropic.com/v1", None, None, None),
])
async def test_dedicated_protocol_and_anthropic_request_url(
    dedicated, monkeypatch, provider, url, protocol, request_path, tenant,
):
    from anthropic._models import FinalRequestOptions

    if provider is not None:
        monkeypatch.setenv("NEKO_DELIBERATION_PROVIDER", provider)
    monkeypatch.setenv("NEKO_DELIBERATION_BASE_URL", url)
    if protocol is not None:
        monkeypatch.setenv("NEKO_DELIBERATION_PROTOCOL", protocol)
    owner = runtime.get_runtime(manager())
    try:
        await decide(owner, QUESTION, "review_time", {"leave_in": 5, "minutes": 12})
        await collect(owner.component("reviews"))
        options = dedicated[0].await_args.kwargs
        assert options["provider_type"] == provider
        assert options["api_protocol"] == protocol
    finally:
        await owner.aclose()

    client = llm_client.create_chat_llm(**options)
    try:
        if request_path is None:
            assert isinstance(client, llm_client.ChatOpenAI)
        else:
            assert isinstance(client, llm_client.ChatAnthropic)
            request = client._aclient._build_request(
                FinalRequestOptions.construct(method="post", url="/v1/messages", json_data={}),
            )
            assert request.url.path == request_path
            assert request.url.params.get("tenant") == tenant
    finally:
        await client.aclose()


async def test_close_failure_preserves_valid_advice(dedicated):
    _, client = dedicated
    client.aclose.side_effect = OSError("synthetic cleanup failure")
    owner = runtime.get_runtime(manager())
    try:
        read = await decide(owner, QUESTION, "review_time", {"leave_in": 5, "minutes": 12})
        await collect(owner.component("reviews"))
        assert json.loads(read())["advice"]["suggestion"] == "Wait"
        client.aclose.assert_awaited_once()
        row = resources.inference_budget.snapshot()["deliberation"]
        assert (row["attempts"], row["usage_reports"], row["active"]) == (1, 1, 0)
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
        read = say(owner, "/neko time")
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
        assert json.loads(say(owner, "/neko time")())["advice"]["suggestion"] == "Wait"
        assert json.loads(say(owner, FOLLOW)())["advice"]["suggestion"] == "Wait"
        await decide(owner, "不玩了", "review_withdraw")
        assert reviews.read(item) is None
        factory.assert_awaited_once()
        options = factory.await_args.kwargs
        assert options["model"] == "separate" and options["provider_type"] == protocol
        assert options["max_retries"] == 0 and options["max_completion_tokens"] == 512
        old.llm.ainvoke.assert_not_called()
        host.session.llm.ainvoke.assert_not_called()
        client.ainvoke.assert_awaited_once()
        client.aclose.assert_awaited_once()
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
        await decide(owner, QUESTION, "review_time", {"leave_in": 5, "minutes": 12})
        await asyncio.wait_for(started.wait(), 1)
        tasks = tuple(reviews._service._tasks)
        assert pool.diagnostics()["deliberation_setup"]["active"] == 1
        assert pool.diagnostics()["active"] == 0
        if change == "retire":
            runtime.retire(host)
        elif change == "reload":
            host._reload_generation = 1
        elif change == "topic":
            await decide(owner, "不玩了", "review_withdraw")
        elif change == "config":
            monkeypatch.setenv("NEKO_DELIBERATION_MODEL", "another")
        else:
            monkeypatch.setattr(reviews._service, "_max_calls", 0)
        if change in {"retire", "topic"}:
            await asyncio.sleep(0)
            assert pool.diagnostics()["deliberation_setup"]["active"] == 1
            assert not any(task.done() for task in tasks)
        release.set()
        await asyncio.gather(*tasks)
        client.ainvoke.assert_not_called()
        client.aclose.assert_awaited_once()
        assert pool.snapshot()["deliberation"]["attempts"] == 0
        assert pool.diagnostics()["deliberation_setup"]["active"] == 0
        if change == "retire":
            factory.side_effect = None
            replacement = runtime.get_runtime(manager())
            try:
                await decide(replacement, QUESTION, "review_time", {"leave_in": 5, "minutes": 12})
                await collect(replacement.component("reviews"))
                assert json.loads(say(replacement, FOLLOW)())["advice"]["suggestion"] == "Wait"
                client.ainvoke.assert_awaited_once()
                assert factory.await_count == 2
            finally:
                await replacement.aclose()
    finally:
        release.set()
        await owner.aclose()


@pytest.mark.parametrize("provider", ["openai", "gemini"])
async def test_normal_text_turn_does_not_wait_for_judgment(dedicated, monkeypatch, provider):
    from main_logic import core, turn_context
    from main_logic.omni_offline_client import _genai_support
    from tests.unit.test_core_game_route_memory_contract import (
        _make_callback_media_manager, _make_offline_session_for_callback_media,
    )
    from tests.unit.test_role_expression import _owner
    from tests.unit.test_turn_context_request_view import _client, _handler, _saved, _text_step, _view

    monkeypatch.setattr(_genai_support, "_GENAI_AVAILABLE", True)
    monkeypatch.setattr("utils.token_tracker.TokenTracker.get_instance", lambda: None)
    monkeypatch.setattr(core, "aload_global_conversation_settings", AsyncMock(return_value={}))
    monkeypatch.setattr(core, "dispatch_text_user_message", lambda *_: None)
    monkeypatch.setattr(turn_context, "_post_json", AsyncMock(return_value={"result": "miss"}))
    client = _client(provider, handler=_handler())
    client.script = [_text_step(provider, answer) for answer in ("听到了", "等等吧", "好")]
    session = _make_offline_session_for_callback_media()
    session.stream_text = AsyncMock(side_effect=client.stream_text)
    host = _make_callback_media_manager(session)
    host.memory_server_port = 1
    host.session_start_time = None
    owner = _owner(monkeypatch, host)
    _, judgment = dedicated
    answer = judgment.ainvoke.side_effect
    release = asyncio.Event()

    async def delayed(messages):
        await release.wait()
        return await answer(messages)

    judgment.ainvoke.side_effect = delayed

    # Resolve at the model boundary, after ordinary input acceptance and
    # before the request projection. The foreground never waits for a result.
    from main_logic import intent_decision
    monkeypatch.setenv("NEKO_INTENT_DECISIONS", "1")
    decision = AsyncMock()
    monkeypatch.setattr(intent_decision, "decide", decision)
    host.render_chat_blocks = AsyncMock(return_value=True)

    async def ask(text, action, args=None):
        decision.return_value = dict(action=action, args=args or {}, source="request", confidence=0.99)

        async def send(*params, **kwargs):
            task = owner.component("expression").intent_task
            if task is not None:
                await task
            await client.stream_text(*params, **kwargs)

        session.stream_text.side_effect = send
        await core.LLMSessionManager._process_stream_data_internal(host, {"input_type": "text", "data": text})
        return "\n".join(body for _, body, _ in _view(client.requests[-1], provider))

    try:
        initial = await asyncio.wait_for(ask(QUESTION, "review_time", {"leave_in": 5, "minutes": 12}), timeout=3)
        assert "estimated_overrun_s" in initial and "Wait" not in initial
        assert "听到了" in _saved(client)
        release.set()
        await collect(owner.component("reviews"))
        host.render_chat_blocks.reset_mock()
        assert "Wait" in await ask("能把刚才的取舍告诉我吗？", "review_follow")
        host.render_chat_blocks.assert_awaited_once()
        card, = host.render_chat_blocks.await_args.args[0]
        assert card["plain_text"] and card["text"] == "Wait\nSame deadline\nEstimate"
        assert "Wait" not in await ask("不玩了", "review_withdraw")
        assert "Wait" not in _saved(client)
        assert len(client.requests) == 3
        judgment.ainvoke.assert_awaited_once()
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
        read = await decide(owner, QUESTION, "review_time", {"leave_in": 5, "minutes": 12})
        await collect(owner.component("reviews"))
        assert "advice" not in json.loads(read())
        assert pool.snapshot()["deliberation"]["active"] == 0
        assert pool.diagnostics()["deliberation_setup"]["active"] == 0
        assert factory.await_count == int(phase != "limit")
        sent = int(phase not in {"limit", "setup"})
        assert pool.snapshot()["deliberation"]["attempts"] == sent
        assert client.aclose.await_count == sent
    finally:
        await owner.aclose()
