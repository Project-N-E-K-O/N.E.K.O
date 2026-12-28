"""Screen confirmation failures through the ordinary offline tool loops."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from config.prompts.prompts_screen_inspection import text
from main_logic.omni_offline_client import AIMessage, HumanMessage, OmniOfflineClient
from main_logic.screen_inspection import failure
from main_logic.tool_calling import ToolCall, ToolDefinition, ToolResult
from utils.llm_client import LLMStreamChunk
from utils.llm_client.messages import _normalize_messages

pytestmark = [pytest.mark.asyncio, pytest.mark.unit]
_REASON = "action_not_confirmed"
_ARGS = {"component": "screen", "action": "overview"}
_SHORT = {"status": "unavailable", "reason": _REASON, "retry": False}


def _client(lang="zh"):
    client = object.__new__(OmniOfflineClient)
    client.model = "synthetic"
    client._user_language_provider = lambda: lang
    client._conversation_history = [HumanMessage("synthetic")]
    client._active_response_generation = 1
    client._is_responding = True
    client.max_tool_iterations = 3
    client.screen_tool_iterations = 6
    client.set_tools([ToolDefinition(name="toolkit", description="synthetic", metadata={"source": "builtin"})])
    return client


def _result(call, reason=_REASON, *, external=False):
    body = failure(SimpleNamespace(user_language="zh"), reason)["output"]
    return ToolResult(call.call_id, call.name, body, is_error=True,
                      screen_evidence=not external, not_screen_evidence=external)


def _expected(lang):
    return {"status": "unavailable", "reason": _REASON,
            "message": text(_REASON, lang), "guidance": text("unavailable", lang)}


async def _reply(client):
    generation = client._active_response_generation
    turn = client._open_context_tool_turn(generation)
    try:
        async for _ in client._astream_visible_with_tools(
            client._conversation_history, _tool_rounds=[], _response_generation=generation,
        ):
            pass
    finally:
        client._close_context_tool_turn(turn)


@pytest.mark.parametrize("provider", ["openai", "gemini"])
@pytest.mark.parametrize("cap", [1, 3])
async def test_projection_is_on_the_immediate_request_only(provider, cap):
    client = _client()
    client.max_tool_iterations = client.screen_tool_iterations = cap
    client._use_genai_sdk = provider == "gemini"
    sent = []
    # A same-name external result, then two denials of the built-in, in one batch.
    answers = [True, False, False, False]

    async def handler(call):
        return _result(call, external=answers.pop(0))

    def batch(tools, receipts):
        sent.append(receipts)
        if tools and len(sent) <= 2:
            return ["one", "two", "three"] if len(sent) == 1 else ["one"]
        return []

    async def openai(messages, **options):
        assert provider == "openai"
        raw = [m["content"] for m in _normalize_messages(messages) if m["role"] == "tool"]
        ids = batch(options.get("tools"), [json.loads(value) for value in raw])
        if len(sent) == 2:
            assert raw[1] == json.dumps(_expected("zh"), ensure_ascii=False, separators=(",", ":"))
        if ids:
            yield LLMStreamChunk("", finish_reason="tool_calls", tool_call_deltas=[
                {"index": i, "id": key, "type": "function",
                 "function": {"name": "toolkit", "arguments": json.dumps(_ARGS)}} for i, key in enumerate(ids)
            ])
        else:
            yield LLMStreamChunk("synthetic", finish_reason="stop")

    async def gemini(*, contents, config, model):
        ids = batch(config.tools, [part.function_response.response for msg in contents for part in msg.parts
                                   if part.function_response])

        async def stream():
            parts = [types.Part(function_call=types.FunctionCall(name="toolkit", id=key, args=_ARGS)) for key in ids]
            yield types.GenerateContentResponse(candidates=[
                types.Candidate(content=types.Content(role="model", parts=parts or [types.Part(text="synthetic")]),
                                finish_reason="STOP"),
            ])
        return stream()

    if client._use_genai_sdk:
        types = pytest.importorskip("google.genai.types")
        client._genai_client = SimpleNamespace(aio=SimpleNamespace(models=SimpleNamespace(generate_content_stream=gemini)))
    client.llm = SimpleNamespace(astream=openai, extra_body=None)
    client.set_tool_call_handler(handler)
    await _reply(client)
    assert sent[1][1].get("message") == "本次看屏未获确认。"
    assert sent[:2] == [[], [_SHORT, _expected("zh"), _SHORT]]
    assert sent[2:] == ([] if cap == 1 else [[_SHORT] * 4])
    saved = [m for m in client._conversation_history if isinstance(m, dict) and m.get("role") == "tool"]
    assert len(saved) == (3 if cap == 1 else 4)
    assert all(m["content"] == json.dumps(_SHORT) for m in saved)
    client._conversation_history.extend([AIMessage("synthetic"), HumanMessage("next")])
    client._active_response_generation += 1
    await _reply(client)
    assert sent[-1] == [_SHORT] * len(saved)
    assert len(sent) == (3 if cap == 1 else 4)


async def _round(client, reason=_REASON, *, external=False):
    rounds, _, view, _ = client._turn_request_view({})
    call = ToolCall("toolkit", _ARGS, call_id="same")
    client.set_tool_call_handler(AsyncMock(return_value=_result(call, reason, external=external)))
    assistant = {"role": "assistant", "content": "", "tool_calls": [
        {"id": call.call_id, "type": "function", "function": {"name": call.name, "arguments": json.dumps(_ARGS)}}
    ]}
    await client._run_tool_round(
        client._conversation_history, assistant, [call], tool_image_slots=[], tool_bus_frames=[],
        generation_is_active=lambda: True, log_prefix="test", tool_rounds=rounds,
    )
    return view


@pytest.mark.parametrize("lang", ["zh", "zh-TW", "en", "ko", "ja", "ru", "pt", "es"])
async def test_previews_do_not_consume_or_store_the_localized_explanation(lang):
    client = _client(lang)
    turn = client._open_context_tool_turn(1)
    try:
        view = await _round(client)
        history = client._conversation_history
        assert json.loads(view(history, images_only=True)[-1]["content"]) == _SHORT
        assert json.loads(view(history, preview=True)[-1]["content"]) == _SHORT
        assert json.loads(view(history, with_tools=True)[-1]["content"]) == _expected(lang)
        assert json.loads(view(history, with_tools=False)[-1]["content"]) == _SHORT
        assert json.loads(history[-1]["content"]) == _SHORT
    finally:
        client._close_context_tool_turn(turn)


@pytest.mark.parametrize("case", ["external", "superseded", "disabled", "timeout", "unknown", "input", "removed", "closed"])
async def test_other_or_ineligible_results_are_unchanged(case):
    client = _client()
    turn = client._open_context_tool_turn(1)
    try:
        code = case if case in ("disabled", "timeout", "unknown") else _REASON
        view = await _round(client, code, external=case == "external")
        history = client._conversation_history
        if case == "superseded":
            client._active_response_generation += 1
        if case == "input":
            history.append(HumanMessage("next"))
        if case == "closed":
            client._close_context_tool_turn(turn)
        if case == "removed":
            history.pop(1)
        assert view(history, with_tools=True) == (history[:1] if case == "removed" else history)
    finally:
        client._close_context_tool_turn(turn)


@pytest.mark.parametrize("cap", [1, 3], ids=["forced_final", "ordinary"])
@pytest.mark.parametrize("failure_at", ["conversion", "config", "transport"])
async def test_screen_explanation_goes_to_first_submitted_request(monkeypatch, cap, failure_at):
    from main_logic.omni_offline_client import _genai_support

    types = pytest.importorskip("google.genai.types")
    monkeypatch.setattr(_genai_support, "_record_genai_usage", lambda *a, **kw: None)
    client = _client()
    client.max_tool_iterations = client.screen_tool_iterations = cap
    client._use_genai_sdk = True
    sent = []
    reject_local_build = Mock(side_effect=ValueError("synthetic local request rejection"))

    async def gemini(*, contents, config, model):
        receipts = [part.function_response.response for msg in contents for part in msg.parts
                    if part.function_response]
        sent.append(("gemini", bool(config.tools), receipts))
        if len(sent) == 2:
            raise RuntimeError("synthetic transport failure")
        # The first SDK request was built successfully. Fail local work for the next one.
        if failure_at == "conversion":
            monkeypatch.setattr(_genai_support, "_genai_messages_to_contents", reject_local_build)
        elif failure_at == "config":
            monkeypatch.setattr(types, "GenerateContentConfig", reject_local_build)

        async def stream():
            part = types.Part(function_call=types.FunctionCall(name="toolkit", id="one", args=_ARGS))
            yield types.GenerateContentResponse(candidates=[
                types.Candidate(content=types.Content(role="model", parts=[part]), finish_reason="STOP"),
            ])
        return stream()

    async def openai(messages, **options):
        receipts = [json.loads(m["content"]) for m in _normalize_messages(messages) if m["role"] == "tool"]
        sent.append(("openai", bool(options.get("tools")), receipts))
        yield LLMStreamChunk("synthetic", finish_reason="stop")

    client._genai_client = SimpleNamespace(aio=SimpleNamespace(models=SimpleNamespace(generate_content_stream=gemini)))
    client.llm = SimpleNamespace(astream=openai, extra_body=None)
    client.set_tool_call_handler(AsyncMock(side_effect=_result))
    await _reply(client)
    expected = [("gemini", True, [])]
    if failure_at == "transport":
        expected.append(("gemini", cap > 1, [_expected("zh")]))
        expected.append(("openai", cap > 1, [_SHORT]))
    else:
        reject_local_build.assert_called_once()
        expected.append(("openai", cap > 1, [_expected("zh")]))
    assert sent == expected
    saved = [m for m in client._conversation_history if isinstance(m, dict) and m.get("role") == "tool"]
    assert [json.loads(m["content"]) for m in saved] == [_SHORT]

    client._use_genai_sdk = False
    client._conversation_history.extend([AIMessage("synthetic"), HumanMessage("next")])
    client._active_response_generation += 1
    await _reply(client)
    assert sent == [*expected, ("openai", True, [_SHORT])]
    client.on_tool_call.assert_awaited_once()
