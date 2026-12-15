"""Bounded provider stream, recall allowlist, and resource ownership."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from services.owner_dialogue import generation
from utils.llm_client.generation import GenerationStream, GenerationIdleTimeout

pytestmark = pytest.mark.unit


def chunk(text="", calls=None):
    return SimpleNamespace(content=text, reasoning_content="", tool_call_deltas=calls)


class Client:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.requests = []
        self.closed_streams = 0
        self.aclose = AsyncMock()

    async def astream(self, messages, **kwargs):
        self.requests.append((list(messages), kwargs))
        try:
            for item in next(self.responses):
                yield item
        finally:
            self.closed_streams += 1


def call(name="recall_memory", arguments='{"query":"remember"}'):
    return {"index": 0, "id": "call-1", "type": "function", "function": {"name": name, "arguments": arguments}}


async def test_recall_only_then_final_text_and_client_cleanup(monkeypatch):
    client = Client([[chunk(calls=[call()])], [chunk("answer")]])
    factory = lambda **kwargs: client
    monkeypatch.setattr(generation, "create_chat_llm", factory)
    recall = AsyncMock(return_value="memory result")
    assert await generation.generate_reply({}, [{"role": "user", "content": "question"}], recall=recall, check=AsyncMock()) == "answer"
    recall.assert_awaited_once_with("remember")
    assert client.requests[0][1]["tools"][0]["function"]["name"] == "recall_memory"
    assert client.requests[1][1]["tool_choice"] == "none"
    assert client.requests[1][0][-1] == {"role": "tool", "tool_call_id": "call-1", "content": "memory result"}
    assert client.closed_streams == 2
    client.aclose.assert_awaited_once()


@pytest.mark.parametrize("tool", [call("execute_task"), call(arguments='{"query":"q", "command":"no"}'), call(arguments='not-json')])
async def test_unexpected_tool_or_arguments_never_execute(monkeypatch, tool):
    client = Client([[chunk(calls=[tool])]])
    monkeypatch.setattr(generation, "create_chat_llm", lambda **kwargs: client)
    recall = AsyncMock()
    with pytest.raises(ValueError):
        await generation.generate_reply({}, [], recall=recall, check=AsyncMock())
    recall.assert_not_awaited()
    client.aclose.assert_awaited_once()


async def test_output_limit_closes_stream_and_client(monkeypatch):
    client = Client([[chunk("a" * (generation.limits.DIALOGUE_MAX_CONTEXT_CHARS + 1))]])
    monkeypatch.setattr(generation, "create_chat_llm", lambda **kwargs: client)
    with pytest.raises(ValueError, match="too_large"):
        await generation.generate_reply({}, [], recall=AsyncMock(), check=AsyncMock())
    assert client.closed_streams == 1
    client.aclose.assert_awaited_once()


async def test_stream_cancel_and_idle_deadline_do_not_poll():
    started, closed = asyncio.Event(), asyncio.Event()
    async def stream(*args, **kwargs):
        try:
            started.set()
            await asyncio.Event().wait()
            yield chunk("never")
        finally:
            closed.set()
    client = SimpleNamespace(astream=stream)
    async def consume(timeout=0):
        async with GenerationStream(client, [], first_chunk_timeout=timeout) as response:
            return await anext(response)
    task = asyncio.create_task(consume())
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert closed.is_set()
    with pytest.raises(GenerationIdleTimeout):
        await consume(0.01)
