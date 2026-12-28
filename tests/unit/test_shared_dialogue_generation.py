"""Desktop and headless dialogue share only the single-request executor."""
import asyncio
from types import SimpleNamespace
from unittest.mock import Mock, AsyncMock

import pytest

from main_logic.omni_offline_client import _tools as desktop
from services.owner_dialogue import generation as headless
from utils.llm_client.generation import GenerationStream

pytestmark = pytest.mark.unit


def session(stream):
    client = desktop._ToolingMixin()
    client.llm = SimpleNamespace(astream=stream, aclose=AsyncMock())
    return client


async def test_desktop_stream_uses_shared_executor_and_preserves_request_guards(monkeypatch):
    assert desktop.GenerationStream is headless.GenerationStream is GenerationStream
    shared = Mock(wraps=GenerationStream)
    monkeypatch.setattr(desktop, "GenerationStream", shared)
    messages = [{"role": "user", "content": "bounded request"}]
    overrides = {"tools": [{"type": "function"}], "tool_choice": "auto", "max_completion_tokens": 32}
    before_cache_retry = AsyncMock(return_value=True)
    requests, closed = [], []
    build_messages = Mock(return_value=messages)
    delta = SimpleNamespace(content="hello", tool_call_deltas=[{"index": 0}])

    async def provider(data, **kwargs):
        requests.append((data, kwargs))
        try:
            assert await kwargs["before_cache_retry"]()
            yield delta
            yield SimpleNamespace(content="done")
        finally:
            closed.append(True)

    client = session(provider)
    stream = client._astream_declining_tools(build_messages, overrides,
                                            before_cache_retry=before_cache_retry)
    assert await anext(stream) is delta
    # A desktop turn cut must close the provider without closing the session client.
    await stream.aclose()
    assert closed == [True]
    assert requests[0][0] is messages
    build_messages.assert_called_once_with(True)
    assert {k: v for k, v in requests[0][1].items() if k != "before_cache_retry"} == overrides
    before_cache_retry.assert_awaited_once()
    shared.assert_called_once()
    client.llm.aclose.assert_not_awaited()


async def test_desktop_cancellation_closes_parked_provider_without_polling():
    entered, closed = asyncio.Event(), asyncio.Event()

    async def provider(*args, **kwargs):
        try:
            entered.set()
            await asyncio.Event().wait()
            yield None
        finally:
            closed.set()

    client = session(provider)
    stream = client._astream_declining_tools(lambda with_tools: [], {})
    task = asyncio.create_task(anext(stream))
    async with asyncio.timeout(2):
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await closed.wait()
    client.llm.aclose.assert_not_awaited()


async def test_desktop_tools_refusal_retries_through_shared_executor(monkeypatch):
    shared = Mock(wraps=GenerationStream)
    monkeypatch.setattr(desktop, "GenerationStream", shared)
    attempts, closed = [], []
    build_messages = Mock(return_value=[])

    async def provider(messages, **kwargs):
        attempts.append(kwargs)
        try:
            if "tools" in kwargs:
                raise ValueError("refused")
            yield "reply"
        finally:
            closed.append(True)

    client = session(provider)
    client._classify_openai_tools_refusal = lambda exc: "model"
    before_retry = AsyncMock()
    overrides = {"tools": [], "tool_choice": "auto", "max_completion_tokens": 32}
    result = [item async for item in client._astream_declining_tools(
        build_messages, overrides, before_retry=before_retry)]
    assert result == ["reply"]
    assert [call.args for call in build_messages.call_args_list] == [(True,), (False,)]
    assert shared.call_count == len(attempts) == len(closed) == 2
    assert "tools" not in attempts[1] and "tool_choice" not in attempts[1]
    assert attempts[1]["max_completion_tokens"] == 32
    assert client._openai_tools_unsupported is True
    before_retry.assert_awaited_once()


async def test_partial_provider_failure_is_not_retried_or_reclassified():
    error = RuntimeError("provider failed after first chunk")
    closed = []

    async def provider(*args, **kwargs):
        try:
            yield "partial"
            raise error
        finally:
            closed.append(True)

    client = session(provider)
    classify = Mock()
    client._classify_openai_tools_refusal = classify
    stream = client._astream_declining_tools(lambda with_tools: [], {"tools": []})
    assert await anext(stream) == "partial"
    with pytest.raises(RuntimeError) as caught:
        await anext(stream)
    assert caught.value is error
    assert closed == [True]
    classify.assert_not_called()


async def test_request_overrides_cannot_replace_screen_consent_guard():
    invoked = Mock()
    async def provider(*args, **kwargs):
        invoked()
        yield "must not send"

    client = session(provider)
    stream = client._astream_declining_tools(lambda with_tools: [],
        {"before_cache_retry": AsyncMock(return_value=True)},
        before_cache_retry=AsyncMock(return_value=False))
    with pytest.raises(TypeError, match="duplicate before_cache_retry"):
        await anext(stream)
    invoked.assert_not_called()


@pytest.mark.parametrize("message,expected", [
    ("model does not support tools", "model"),
    ("model does not support function calling", "model"),
    ("tool use is not supported with images", "request"),
    ("this model does not support tools with vision", "request"),
    ("tools are not supported for this model", "model"),
    ("unauthorized", None),
    ("upstream timeout", None),
])
def test_desktop_and_independent_dialogue_share_tools_classifier(message, expected):
    from utils.llm_client.tool_support import classify_tools_refusal
    assert desktop._ToolingMixin._classify_openai_tools_refusal is classify_tools_refusal
    assert headless.classify_tools_refusal is classify_tools_refusal
    assert classify_tools_refusal(RuntimeError(message)) == expected


@pytest.mark.parametrize("fail_before_chunk", [False, True])
async def test_shared_desktop_stream_consumes_card_once_at_delivery(fail_before_chunk):
    consume = Mock()
    card = desktop.CardProjection(preview=Mock(return_value="card"), consume=consume,
                                  cache_guard=Mock(return_value=None))

    async def provider(*args, **kwargs):
        consume.assert_not_called()
        if fail_before_chunk:
            raise RuntimeError("delivery uncertain")
        yield "first"
        consume.assert_called_once_with()
        yield "second"

    stream = session(provider)._astream_declining_tools(lambda _: [], {}, card=card)
    if fail_before_chunk:
        with pytest.raises(RuntimeError, match="delivery uncertain"):
            await anext(stream)
    else:
        assert await anext(stream) == "first"
        consume.assert_called_once_with()
        assert await anext(stream) == "second"
        await stream.aclose()
    consume.assert_called_once_with()
