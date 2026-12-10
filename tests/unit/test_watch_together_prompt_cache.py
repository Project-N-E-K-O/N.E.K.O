"""Prompt-cache flags of the watch-together offline analysis (system prompt only, BP1)."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from main_logic.watch_together import engine
from utils.llm_client import create_chat_llm

pytestmark = pytest.mark.unit

DASHSCOPE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"
OPENAI_URL = "https://api.openai.com/v1"
FREE_URL = "https://www.lanlan.tech/text/v1"
ANTHROPIC_URL = "https://api.anthropic.com"
EPH = {"type": "ephemeral"}
SYSTEM = "Director prompt with the persona."
BLOCKS = [{"type": "text", "text": "window 30-60 s"},
          {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,AAAA"}}]


def _openai_response():
    message = SimpleNamespace(content='{"events": []}', tool_calls=None)
    return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason="stop")], usage=None)


def _capturing_factory(monkeypatch):
    """Build the real client, but record its factory kwargs and the request it would send."""
    built, sent = [], []

    async def factory(**kwargs):
        client = create_chat_llm(**kwargs)

        async def fake_create(**request):
            sent.append(request)
            return _openai_response()

        client._aclient.chat.completions.create = fake_create
        built.append((kwargs, client))
        return client

    monkeypatch.setattr("utils.llm_client.create_chat_llm_async", factory)
    return built, sent


async def _complete(cfg, **kwargs):
    return await engine.structured_json_completion(
        cfg, SYSTEM, BLOCKS, {}, lambda value: (value, []), stage="analyzing", label="timeline", **kwargs)


@pytest.mark.asyncio
@pytest.mark.parametrize("flag,expected", [
    (None, {}),
    (True, {"explicit_cache": True, "cache_conversation": False}),
    (False, {"explicit_cache": False, "cache_conversation": False}),
])
async def test_completion_passes_cache_flags_only_when_asked(monkeypatch, flag, expected):
    seen = []

    async def factory(**kwargs):
        seen.append(kwargs)
        return SimpleNamespace(
            ainvoke=AsyncMock(return_value=SimpleNamespace(content='{"events": []}', response_metadata={})),
            aclose=AsyncMock())

    monkeypatch.setattr("utils.llm_client.create_chat_llm_async", factory)
    kwargs = {} if flag is None else {"cache_system_prompt": flag}
    await _complete({"model": "m"}, **kwargs)
    assert {k: v for k, v in seen[0].items() if k in ("explicit_cache", "cache_conversation")} == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("flag", [None, True])
async def test_engine_llm_forwards_the_flag_to_the_completion(tmp_path, monkeypatch, flag):
    from utils.legacy_vision import ImageModelChoice

    seen = []

    async def completion(cfg, system, content, job, validate, **kwargs):
        seen.append(kwargs)
        return {"events": []}

    monkeypatch.setattr(engine, "structured_json_completion", completion)
    instance = engine.Engine(tmp_path, None, "cat")
    monkeypatch.setattr(instance, "vision_choice",
                        AsyncMock(return_value=ImageModelChoice(conversation={"model": "m"}, legacy=None)))
    kwargs = {} if flag is None else {"cache_system_prompt": flag}
    await instance.llm(BLOCKS, {}, **kwargs)
    assert seen[0]["cache_system_prompt"] is flag


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint,model", [(OPENAI_URL, "gpt-4.1-mini"), (FREE_URL, "free-model")])
@pytest.mark.parametrize("flag", [True, False])
async def test_providers_without_body_breakpoints_send_the_same_bytes(monkeypatch, endpoint, model, flag):
    built, sent = _capturing_factory(monkeypatch)
    cfg = {"model": model, "api_key": "k", "base_url": endpoint}
    await _complete(cfg)
    await _complete(cfg, cache_system_prompt=flag)
    for _kwargs, client in built:
        client.close()
    before, after = (json.dumps(request, sort_keys=True, ensure_ascii=False) for request in sent)
    assert after == before
    assert "cache_control" not in after


@pytest.mark.asyncio
async def test_dashscope_qwen_text_model_marks_only_the_system_prompt(monkeypatch):
    built, sent = _capturing_factory(monkeypatch)
    cfg = {"model": "qwen3.8-flash", "api_key": "k", "base_url": DASHSCOPE_URL, "api_protocol": "qwen"}
    await _complete(cfg)
    await _complete(cfg, cache_system_prompt=True)
    await _complete(cfg, cache_system_prompt=False)
    for _kwargs, client in built:
        client.close()
    plain, marked, off = sent
    assert plain["messages"][0]["content"] == SYSTEM and "cache_control" not in json.dumps(plain)
    assert marked["messages"][0]["content"] == [{"type": "text", "text": SYSTEM, "cache_control": EPH}]
    # The per-window user message is never marked: no later window could read that write.
    assert "cache_control" not in json.dumps(marked["messages"][1:])
    assert json.dumps(off, sort_keys=True) == json.dumps(plain, sort_keys=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("flag,enabled,conversation", [
    (None, True, True),       # Untouched callers keep the Anthropic default: both breakpoints.
    (True, True, False),      # Analysis windows: system prompt only.
    (False, False, False),    # A single window: none.
])
async def test_anthropic_endpoint_stops_writing_the_window_message(monkeypatch, flag, enabled, conversation):
    built, captured = [], []

    async def factory(**kwargs):
        client = create_chat_llm(**kwargs)

        async def ainvoke(messages, **_options):
            captured.append(messages)
            return SimpleNamespace(content='{"events": []}', response_metadata={})

        client.ainvoke = ainvoke
        built.append(client)
        return client

    monkeypatch.setattr("utils.llm_client.create_chat_llm_async", factory)
    cfg = {"model": "claude-sonnet-4-6", "api_key": "k", "base_url": ANTHROPIC_URL, "provider_type": "anthropic"}
    kwargs = {} if flag is None else {"cache_system_prompt": flag}
    await _complete(cfg, **kwargs)
    client = built[0]
    try:
        assert (client.enable_cache_control, client.cache_conversation) == (enabled, conversation)
        payload = client._build_payload_for_call(captured[0], {})
        system_marked = isinstance(payload["system"], list) and payload["system"][-1].get("cache_control") == EPH
        user_marked = "cache_control" in json.dumps(payload["messages"])
        assert (system_marked, user_marked) == (enabled, conversation)
    finally:
        client.close()
