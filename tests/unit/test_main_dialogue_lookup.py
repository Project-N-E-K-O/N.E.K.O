"""Regression coverage for a main dialogue reply that skipped its lookup."""
import asyncio
from types import SimpleNamespace

import pytest

from config.prompts.prompts_task_tools import TASK_TOOL_UNREACHABLE
from main_logic.omni_offline_client import _lookup
from main_logic.tool_calling import ToolDefinition, ToolResult
from tests.unit.test_offline_turn_cancellation_e2e import _client, _emitted, _text
from tests.unit.test_tool_calling import _GenaiChunk, _GenaiPart

pytestmark = pytest.mark.unit


def dialogue(provider, tool_handler):
    client = _client(provider, handler=tool_handler)
    client._tool_definitions = [
        ToolDefinition(name="dispatch_task", description="Dispatch a task", metadata={"source": "builtin"}),
    ]
    return client


def response(provider, text):
    if provider == "openai":
        return [_text(text), _text("", "stop")]
    chunk = _GenaiChunk([_GenaiPart(text=text)])
    chunk.candidates[0].finish_reason = "STOP"
    return [chunk]


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["openai", "gemini"])
@pytest.mark.parametrize(("receipt", "reply"), [
    ("已受理：查绍兴今天天气", "绍兴的天气查询已经受理，等结果到了我再告诉你。"),
    (TASK_TOOL_UNREACHABLE["zh"], "任务系统连不上，我现在没法查绍兴的天气。"),
])
async def test_explicit_lookup_sends_the_receipt_back_to_the_model(monkeypatch, provider, receipt, reply):
    calls = []

    async def handler(call):
        calls.append(call)
        return ToolResult(call_id=call.call_id, name=call.name, output=receipt)

    async def review(_llm, _messages):
        return '{"intent":"lookup","request":"' + user_text + '","lookup":"查绍兴今天天气"}'

    monkeypatch.setattr(_lookup, "_complete_review", review)
    client = dialogue(provider, handler)
    client.script = [response(provider, "我这就查。"), response(provider, reply)]
    user_text = "麻烦你现在查一下绍兴今天的天气。"
    await client.stream_text(user_text, reply_owner=SimpleNamespace(user_input_text=user_text, reply_tail=None))
    assert len(calls) == 1
    assert calls[0].public_lookup and calls[0].arguments == {"task": "查绍兴今天天气"}
    assert len(client.requests) == 2
    assert receipt in str(client.requests[1])
    assert "".join(_emitted(client)) == reply


@pytest.mark.asyncio
async def test_chat_does_not_dispatch_even_if_the_draft_makes_a_promise(monkeypatch):
    async def unexpected_handler(_call):
        pytest.fail("ordinary chat must never be dispatched by lookup recovery")

    async def review(_llm, _messages):
        return '{"intent":"transform"}'

    monkeypatch.setattr(_lookup, "_complete_review", review)
    client = dialogue("openai", unexpected_handler)
    client.script = [response("openai", "我这就查。")]
    user_text = "请翻译「我这就查。」"
    await client.stream_text(user_text, reply_owner=SimpleNamespace(user_input_text=user_text, reply_tail=None))
    assert "".join(_emitted(client)) == "我这就查。"


@pytest.mark.asyncio
async def test_interruption_during_the_lookup_review_drops_the_plan(monkeypatch):
    async def unexpected_handler(_call):
        pytest.fail("a displaced turn must not start its lookup")

    client = dialogue("openai", unexpected_handler)

    async def review(_llm, _messages):
        await client.handle_interruption()
        return '{"intent":"lookup","request":"' + user_text + '","lookup":"查绍兴今天天气"}'

    monkeypatch.setattr(_lookup, "_complete_review", review)
    client.script = [response("openai", "我这就查。")]
    user_text = "查绍兴今天天气"
    await client.stream_text(user_text, reply_owner=SimpleNamespace(user_input_text=user_text, reply_tail=None))
    assert _emitted(client) == []


@pytest.mark.asyncio
async def test_recovery_does_not_repeat_an_existing_tool_call(monkeypatch):
    from utils.llm_client import LLMStreamChunk

    calls = []

    async def handler(call):
        calls.append(call)
        return ToolResult(call_id=call.call_id, name=call.name, output="accepted")

    user_text = "查绍兴今天天气"

    async def review(_llm, _messages):
        return '{"intent":"lookup","request":"查绍兴今天天气","lookup":"查绍兴今天天气"}'

    monkeypatch.setattr(_lookup, "_complete_review", review)
    client = dialogue("openai", handler)
    client.script = [
        [LLMStreamChunk(
            content="我查一下。",
            finish_reason="tool_calls",
            tool_call_deltas=[{
                "index": 0, "id": "normal_dispatch", "type": "function",
                "function": {"name": "dispatch_task", "arguments": '{"task":"查绍兴今天天气"}'},
            }],
        )],
        response("openai", "查询已经受理。"),
    ]
    await client.stream_text(user_text, reply_owner=SimpleNamespace(user_input_text=user_text, reply_tail=None))
    assert len(calls) == 1 and not calls[0].public_lookup
    assert "查询已经受理。" in "".join(_emitted(client))


@pytest.mark.asyncio
async def test_host_rejects_a_write_entry_selected_for_lookup_recovery(tmp_path, monkeypatch):
    from tests.unit.nekopower.host_fakes import FakeDecisionLLM, make_host, pick_plugin
    from tests.unit.nekopower.plugin_server_fake import FakePluginServer, entry, finish, plugin

    server = FakePluginServer.install(monkeypatch)

    async def weather(_args):
        return finish({"reply": "sunny"})

    async def write(_args):
        pytest.fail("read-only lookup recovery must not invoke a write entry")

    server.add_plugin(
        plugin("lifekit", "Weather", [entry("get_weather", "Read weather"), entry("save_location", "Save location")]),
        get_weather=weather,
        save_location=write,
    )
    host = make_host(
        tmp_path, server, decision_llm=FakeDecisionLLM(fine=[pick_plugin("lifekit", "save_location")]),
    )
    try:
        result = await host.dispatch(
            "look up today's weather in Bristol", lanlan_name="Lan",
            user_text="Could you check today's weather in Bristol?", lookup_only=True,
        )
        await host.brain.settle()
        assert result.kind == "no_capability"
        assert server.calls == []
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_tool_call_for_translation_is_returned_as_not_dispatched(monkeypatch):
    from utils.llm_client import LLMStreamChunk

    async def handler(_call):
        pytest.fail("translation requested in chat must not reach dispatch")

    async def review(_llm, _messages):
        return '{"intent":"transform"}'

    monkeypatch.setattr(_lookup, "_complete_review", review)
    client = dialogue("openai", handler)
    client.script = [
        [LLMStreamChunk(
            content="",
            finish_reason="tool_calls",
            tool_call_deltas=[{
                "index": 0, "id": "unexpected_dispatch", "type": "function",
                "function": {"name": "dispatch_task", "arguments": '{"task":"查绍兴天气"}'},
            }],
        )],
        response("openai", "„Wie wird das Wetter heute in Shaoxing?“"),
    ]
    user_text = "把「绍兴今天天气怎么样」翻成德语。"
    await client.stream_text(user_text, reply_owner=SimpleNamespace(user_input_text=user_text, reply_tail=None))
    assert len(client.requests) == 2
    assert any(isinstance(message, dict) and '"not_dispatched"' in str(message.get("content"))
               for message in client.requests[1])
    assert "Shaoxing" in "".join(_emitted(client))


@pytest.mark.asyncio
async def test_dispatch_with_an_explicit_task_id_uses_the_ledger(monkeypatch):
    from utils.llm_client import LLMStreamChunk

    calls = []

    async def handler(call):
        calls.append(call)
        return ToolResult(call_id=call.call_id, name=call.name, output="仍在等字体确认")

    async def review(_llm, _messages):
        return '{"intent":"ledger","id":"Q7F2","request":"只查台账，Q7F2 还在等什么？"}'

    monkeypatch.setattr(_lookup, "_complete_review", review)
    client = dialogue("openai", handler)
    client._tool_definitions.append(
        ToolDefinition(name="query_tasks", description="Read ledger", metadata={"source": "builtin"}),
    )
    client.script = [
        [LLMStreamChunk(
            content="",
            finish_reason="tool_calls",
            tool_call_deltas=[{
                "index": 0, "id": "mislabeled_lookup", "type": "function",
                "function": {"name": "dispatch_task", "arguments": '{"task":"查 Q7F2"}'},
            }],
        )],
        response("openai", "这个任务仍在等字体确认。"),
    ]
    user_text = "只查台账，Q7F2 还在等什么？"
    await client.stream_text(user_text, reply_owner=SimpleNamespace(user_input_text=user_text, reply_tail=None))
    assert [(call.name, call.arguments["id"]) for call in calls] == [("query_tasks", "Q7F2")]
    assert any(
        isinstance(message, dict) and message.get("tool_call_id") == "mislabeled_lookup"
        and message.get("name") == "dispatch_task"
        for message in client.requests[1]
    )


@pytest.mark.asyncio
async def test_a_mixed_turn_keeps_both_the_ledger_and_public_lookup(monkeypatch):
    from utils.llm_client import LLMStreamChunk

    calls = []

    async def handler(call):
        calls.append(call.name)
        return ToolResult(call_id=call.call_id, name=call.name, output="已受理")

    user_text = "只查台账 Q7F2，再帮我查绍兴今天天气。"

    async def review(_llm, _messages):
        # Even a mistaken ledger label can't eat a distinct dispatch on a
        # turn that already asked the ledger for status.
        return '{"intent":"ledger","id":"Q7F2","request":"' + user_text + '"}'

    monkeypatch.setattr(_lookup, "_complete_review", review)
    client = dialogue("openai", handler)
    client._tool_definitions.append(
        ToolDefinition(name="query_tasks", description="Read ledger", metadata={"source": "builtin"}),
    )
    client.script = [
        [LLMStreamChunk(
            content="",
            finish_reason="tool_calls",
            tool_call_deltas=[
                {"index": 0, "id": "status", "type": "function",
                 "function": {"name": "query_tasks", "arguments": '{"id":"Q7F2"}'}},
                {"index": 1, "id": "weather", "type": "function",
                 "function": {"name": "dispatch_task", "arguments": '{"task":"查绍兴今天天气"}'}},
            ],
        )],
        response("openai", "任务进度查到了，绍兴天气已经受理。"),
    ]
    await client.stream_text(user_text, reply_owner=SimpleNamespace(user_input_text=user_text, reply_tail=None))
    assert calls == ["query_tasks", "dispatch_task"]


@pytest.mark.asyncio
async def test_a_phrase_misread_as_a_task_id_does_not_replace_an_explicit_action(monkeypatch):
    user_text = "任务系统能对比 Iris 和 Lake 吗？能的话现在就交办，两份原件保持不变。"

    async def review(_llm, _messages):
        return '{"intent":"ledger","id":"Iris 和 Lake","request":"' + user_text + '"}'

    monkeypatch.setattr(_lookup, "_complete_review", review)
    recovery = _lookup.LookupRecovery(user_text)
    intent = await recovery._review(None, [])
    assert intent.task_id is None
    assert intent.allows_dispatch


@pytest.mark.asyncio
async def test_an_over_budget_request_is_not_sent_to_the_lookup_reviewer(monkeypatch):
    async def unexpected_review(_llm, _messages):
        pytest.fail("an incomplete user request must not authorize task recovery")

    monkeypatch.setattr(_lookup, "_complete_review", unexpected_review)
    recovery = _lookup.LookupRecovery(" weather" * (_lookup._REVIEW_USER_MAX_TOKENS + 1))
    assert await recovery._review(None, []) is None


@pytest.mark.asyncio
async def test_lookup_wire_prompt_has_a_total_input_cap():
    # No model method exists on this object. An over-budget prompt must exit first.
    messages = [{"role": "user", "content": " weather" * (_lookup._REVIEW_INPUT_MAX_TOKENS + 1)}]
    assert await _lookup._complete_review(object(), messages) == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("stop_commission", [True, False])
async def test_lookup_dispatch_distinguishes_worker_stop_from_caller_cancellation(tmp_path, monkeypatch, stop_commission):
    from config import nekopower_settings
    from tests.unit.nekopower.host_fakes import FakeDecisionLLM, make_host, pick_plugin
    from tests.unit.nekopower.plugin_server_fake import FakePluginServer, entry, finish, plugin

    monkeypatch.setattr(nekopower_settings, "DISPATCH_FIRST_ROUND_SECONDS", 10.0)
    server = FakePluginServer.install(monkeypatch)

    async def weather(_args):
        return finish({"reply": "sunny"})

    server.add_plugin(
        plugin("lifekit", "Weather", [entry("get_weather", "Read weather")]), get_weather=weather,
    )
    host = make_host(tmp_path, server, decision_llm=FakeDecisionLLM(fine=[pick_plugin("lifekit", "get_weather")]))
    started, release = asyncio.Event(), asyncio.Event()
    select = host.brain._decision.select

    async def pause_selection(request, triage):
        started.set()
        await release.wait()
        return await select(request, triage)

    monkeypatch.setattr(host.brain._decision, "select", pause_selection)
    dispatch = asyncio.create_task(host.dispatch(
        "look up today's weather in Bristol", lanlan_name="Lan",
        user_text="Could you check today's weather in Bristol?", lookup_only=True,
    ))
    try:
        await asyncio.wait_for(started.wait(), timeout=3)
        (commission,) = await host.ledger.select(lanlan_name="Lan")
        if stop_commission:
            await host.abort(commission.id)
            receipt = await asyncio.wait_for(dispatch, timeout=3)
            assert (receipt.kind, receipt.commission_id) == ("stopped", commission.id)
            assert server.calls == []
        else:
            dispatch.cancel()
            with pytest.raises(asyncio.CancelledError):
                await dispatch
            release.set()
            await asyncio.wait_for(host.brain.settle(), timeout=3)
            assert len(server.calls) == 1
    finally:
        release.set()
        if not dispatch.done():
            dispatch.cancel()
            await asyncio.gather(dispatch, return_exceptions=True)
        await host.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("late", [False, True])
async def test_lookup_failure_is_delivered_through_one_receipt(tmp_path, monkeypatch, late):
    from config import nekopower_settings
    from nekopower.host.reports import KIND_RECEIPT
    from tests.unit.nekopower.host_fakes import FakeDecisionLLM, make_host, outbox, pick_plugin
    from tests.unit.nekopower.plugin_server_fake import FakePluginServer, entry, failure, plugin

    monkeypatch.setattr(nekopower_settings, "DISPATCH_FIRST_ROUND_SECONDS", 0 if late else 10.0)
    server = FakePluginServer.install(monkeypatch)

    async def weather(_args):
        return failure("Forecast provider unavailable")

    server.add_plugin(
        plugin("lifekit", "Weather", [entry("get_weather", "Read weather")]), get_weather=weather,
    )
    host = make_host(tmp_path, server, decision_llm=FakeDecisionLLM(fine=[pick_plugin("lifekit", "get_weather")]))
    try:
        receipt = await host.dispatch(
            "look up today's weather in Bristol", lanlan_name="Lan",
            user_text="Could you check today's weather in Bristol?", lookup_only=True,
        )
        await host.brain.settle()
        reports = await outbox(host)
        if late:
            assert receipt.kind == "received"
            (notice,) = reports
            assert notice.kind == KIND_RECEIPT
            assert "Forecast provider unavailable" in notice.payload["text"]
        else:
            assert receipt.kind == "no_capability"
            assert "Forecast provider unavailable" in receipt.result_line
            assert reports == []
    finally:
        await host.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("late", [False, True])
async def test_completed_lookup_is_delivered_to_the_dialogue_once(tmp_path, monkeypatch, late):
    from config import nekopower_settings
    from nekopower.host.reports import KIND_RECEIPT, KIND_TASK_RESULT
    from tests.unit.nekopower.host_fakes import FakeDecisionLLM, make_host, outbox, pick_plugin
    from tests.unit.nekopower.plugin_server_fake import FakePluginServer, entry, finish, plugin

    monkeypatch.setattr(nekopower_settings, "DISPATCH_FIRST_ROUND_SECONDS", 0 if late else 10.0)
    server = FakePluginServer.install(monkeypatch)

    async def weather(_args):
        return finish({"reply": "Bristol 21°C"})

    server.add_plugin(
        plugin("lifekit", "Weather", [entry("get_weather", "Read weather")]), get_weather=weather,
    )
    host = make_host(tmp_path, server, decision_llm=FakeDecisionLLM(fine=[pick_plugin("lifekit", "get_weather")]))
    try:
        receipt = await host.dispatch(
            "look up today's weather in Bristol", lanlan_name="Lan",
            user_text="Could you check today's weather in Bristol?", lookup_only=True,
        )
        await host.brain.settle()
        (card,) = await outbox(host, KIND_TASK_RESULT)
        assert card.payload["delivery_mode"] == "silent"
        assert "21°C" in card.payload["summary"]
        notices = await outbox(host, KIND_RECEIPT)
        if late:
            assert receipt.kind == "received" and not receipt.lookup_result
            (notice,) = notices
            assert notice.payload["delivery_mode"] == "proactive"
            assert "21°C" in notice.payload["text"]
        else:
            assert receipt.kind == "accepted" and "21°C" in receipt.lookup_result
            assert notices == []
    finally:
        await host.shutdown()
