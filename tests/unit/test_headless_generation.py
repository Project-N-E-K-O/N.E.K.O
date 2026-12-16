"""Bounded provider stream, recall allowlist, and resource ownership."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from services.owner_dialogue import generation
from utils.llm_client.generation import GenerationStream, GenerationIdleTimeout

pytestmark = pytest.mark.unit


def chunk(text="", calls=None, finish_reason=None):
    return SimpleNamespace(content=text, reasoning_content="", tool_call_deltas=calls,
                           finish_reason=finish_reason)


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


@pytest.mark.parametrize("parts", [
    ["<thi", "nk>private reasoning</thi", "nk>", "answer"],
    ["private reasoning</thi", "nk>", "answer"],
    ["<think>private reasoning</think>"],
    ["answer"],
])
@pytest.mark.parametrize("with_recall", [False, True])
async def test_buffered_reasoning_is_stripped_from_reply_and_tool_turn(monkeypatch, parts, with_recall):
    expected = "answer" if parts[-1] == "answer" else ""
    response = [chunk(part) for part in parts]
    if with_recall:
        response.append(chunk(calls=[call()], finish_reason="tool_calls"))
        responses = [response, [chunk(part) for part in parts]]
    else:
        responses = [response]
    client = Client(responses)
    monkeypatch.setattr(generation, "create_chat_llm", lambda **kwargs: client)
    recall = AsyncMock(return_value="memory")
    result = await generation.generate_reply({}, [], recall=recall, check=AsyncMock())
    assert result == expected
    if with_recall:
        assistant = client.requests[1][0][-2]
        assert assistant["role"] == "assistant"
        assert assistant["content"] == expected
        recall.assert_awaited_once_with("remember")
    else:
        recall.assert_not_awaited()
    assert client.closed_streams == len(responses)
    client.aclose.assert_awaited_once()


@pytest.mark.parametrize("with_tool", [False, True])
@pytest.mark.parametrize("filtered_turn", [0, 1])
async def test_content_filter_aborts_before_return_or_tool_execution(monkeypatch, with_tool, filtered_turn):
    filtered = [chunk("partial prefix", calls=[call()] if with_tool else None),
                chunk(finish_reason="content_filter"), chunk()]
    responses = [[chunk(calls=[call()], finish_reason="tool_calls")]] if filtered_turn else []
    responses.append(filtered)
    client = Client(responses)
    monkeypatch.setattr(generation, "create_chat_llm", lambda **kwargs: client)
    recall = AsyncMock(return_value="memory")
    messages = []
    with pytest.raises(ValueError, match="^dialogue_content_filtered$"):
        await generation.generate_reply({}, messages, recall=recall, check=AsyncMock())
    assert recall.await_count == filtered_turn
    assert len(client.requests) == filtered_turn + 1
    assert len(messages) == 2 * filtered_turn
    assert client.closed_streams == len(responses)
    client.aclose.assert_awaited_once()


@pytest.mark.parametrize("text,status,error", [
    ("<think>private reasoning</think>answer", "stop", None),
    ("private reasoning</think>answer", "stop", None),
    ("<think>private reasoning</think>", "stop", "empty_dialogue_reply"),
    ("partial prefix", "content_filter", "dialogue_content_filtered"),
])
async def test_dialogue_only_caches_successful_sanitized_reply(monkeypatch, text, status, error):
    from services.owner_dialogue import OwnerDialogue, OwnerRequest
    client = Client([[chunk(text), chunk(finish_reason=status)]])
    monkeypatch.setattr(generation, "create_chat_llm", lambda **kwargs: client)
    memory = SimpleNamespace(
        is_owner=AsyncMock(return_value=True), context=AsyncMock(return_value=""),
        recall=AsyncMock(), cache=AsyncMock(return_value={"status": "cached"}),
    )
    engine = OwnerDialogue(memory, persona=AsyncMock(return_value="persona"),
                           model=AsyncMock(return_value={"model": "test"}))
    request = OwnerRequest("cat", "example:owner", "question")
    async def reply_and_remember():
        reply = await engine.reply(request)
        await engine.remember(request, reply)
        return reply
    if error:
        with pytest.raises(ValueError, match=error):
            await reply_and_remember()
        memory.cache.assert_not_awaited()
    else:
        assert await reply_and_remember() == "answer"
        memory.cache.assert_awaited_once_with("cat", "example:owner", "question", "answer")
    memory.recall.assert_not_awaited()
    client.aclose.assert_awaited_once()
