"""Bounded provider stream, recall allowlist, and resource ownership."""
import asyncio
import threading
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
        self.retry_callbacks = []
        self.aclose = AsyncMock()

    async def astream(self, messages, *, before_cache_retry=None, **kwargs):
        self.retry_callbacks.append(before_cache_retry)
        self.requests.append((list(messages), kwargs))
        try:
            for item in next(self.responses):
                if isinstance(item, BaseException):
                    raise item
                if callable(item):
                    await item(before_cache_retry)
                    continue
                yield item
        finally:
            self.closed_streams += 1


def call(name="recall_memory", arguments='{"query":"remember"}'):
    return {"index": 0, "id": "call-1", "type": "function", "function": {"name": name, "arguments": arguments}}


async def test_recall_only_then_final_text_and_client_cleanup(monkeypatch):
    client = Client([[chunk(calls=[call()])], [chunk("answer")]])
    factory = AsyncMock(return_value=client)
    monkeypatch.setattr(generation, "create_chat_llm_async", factory)
    recall = AsyncMock(return_value="memory result")
    assert await generation.generate_reply({}, [{"role": "user", "content": "question"}], recall=recall, check=AsyncMock()) == "answer"
    recall.assert_awaited_once_with("remember")
    assert client.requests[0][1]["tools"][0]["function"]["name"] == "recall_memory"
    assert client.requests[1][1]["tool_choice"] == "none"
    assert client.requests[1][0][-1] == {"role": "tool", "tool_call_id": "call-1", "content": "memory result"}
    assert client.closed_streams == 2
    client.aclose.assert_awaited_once()


@pytest.mark.parametrize("id_kind", ["missing", "empty", "null", "provided", "late"])
async def test_recall_replay_uses_one_nonempty_call_id(monkeypatch, id_kind):
    first = call(arguments='{"query":')
    first["extra_content"] = {"google": {"thought_signature": "keep-signature"}}
    if id_kind in {"missing", "late"}:
        first.pop("id")
    elif id_kind == "empty":
        first["id"] = ""
    elif id_kind == "null":
        first["id"] = None
    last = {"index": 0, "function": {"arguments": '"remember"}'}}
    if id_kind == "late":
        last["id"] = "late-provider-id"
    first_chunk = chunk(calls=[first])
    first_chunk.reasoning_content = "reasoning replay"
    client = Client([[first_chunk, chunk(calls=[last])], [chunk("answer")]])
    monkeypatch.setattr(generation, "create_chat_llm_async", AsyncMock(return_value=client))
    recall = AsyncMock(return_value="memory result")

    assert await generation.generate_reply(
        {}, [{"role": "user", "content": "question"}], recall=recall, check=AsyncMock()) == "answer"

    expected_id = {"provided": "call-1", "late": "late-provider-id"}.get(id_kind, "call_0")
    replay, result = client.requests[1][0][-2:]
    assert replay == {"role": "assistant", "content": "", "reasoning_content": "reasoning replay",
                      "tool_calls": [{"id": expected_id, "type": "function",
                                      "function": {"name": "recall_memory", "arguments": '{"query":"remember"}'},
                                      "extra_content": first["extra_content"]}]}
    assert result == {"role": "tool", "tool_call_id": expected_id, "content": "memory result"}
    assert client.requests[1][1]["tool_choice"] == "none"
    recall.assert_awaited_once_with("remember")
    assert len(client.requests) == client.closed_streams == 2
    client.aclose.assert_awaited_once()


@pytest.mark.parametrize("tool", [call("execute_task"), call(arguments='{"query":"q", "command":"no"}'), call(arguments='not-json')])
async def test_unexpected_tool_or_arguments_never_execute(monkeypatch, tool):
    client = Client([[chunk(calls=[tool])]])
    monkeypatch.setattr(generation, "create_chat_llm_async", AsyncMock(return_value=client))
    recall = AsyncMock()
    with pytest.raises(ValueError):
        await generation.generate_reply({}, [], recall=recall, check=AsyncMock())
    recall.assert_not_awaited()
    client.aclose.assert_awaited_once()


async def test_output_limit_closes_stream_and_client(monkeypatch):
    client = Client([[chunk("a" * (generation.limits.DIALOGUE_MAX_CONTEXT_CHARS + 1))]])
    monkeypatch.setattr(generation, "create_chat_llm_async", AsyncMock(return_value=client))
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
    monkeypatch.setattr(generation, "create_chat_llm_async", AsyncMock(return_value=client))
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
    monkeypatch.setattr(generation, "create_chat_llm_async", AsyncMock(return_value=client))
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
    ("<think>private reasoning", "length", "empty_dialogue_reply"),
    ("<thinking>private reasoning", "length", "empty_dialogue_reply"),
    ("answer<think>private reasoning", "length", None),
    ("answer<thinking>private reasoning", "length", None),
    ("<think >private reasoning", "length", "empty_dialogue_reply"),
    ("<thinking\n>private reasoning", "length", "empty_dialogue_reply"),
    ("answer<think >private reasoning", "length", None),
    ("answer<thinking\n>private reasoning", "length", None),
])
async def test_dialogue_only_caches_successful_sanitized_reply(monkeypatch, text, status, error):
    from services.owner_dialogue import OwnerDialogue, OwnerRequest
    client = Client([[chunk(text), chunk(finish_reason=status)]])
    monkeypatch.setattr(generation, "create_chat_llm_async", AsyncMock(return_value=client))
    memory = SimpleNamespace(
        profile=AsyncMock(return_value={"loaded": True, "is_owner_dm": True,
            "entity_id": "owner", "generation": 0, "incarnation": "account-record-1"}), context=AsyncMock(return_value=""),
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


@pytest.mark.parametrize("tag", ["think", "thinking", "THINK", "think ", "thinking\n"])
@pytest.mark.parametrize("prefix", ["", "你好"])
async def test_unclosed_reasoning_removed_from_reply_and_recall_turn(monkeypatch, tag, prefix):
    parts = [chunk(prefix + "<" + tag[:3]), chunk(tag[3:] + ">private reasoning")]
    client = Client([parts + [chunk(calls=[call()], finish_reason="tool_calls")],
                     parts + [chunk(finish_reason="length")]])
    monkeypatch.setattr(generation, "create_chat_llm_async", AsyncMock(return_value=client))
    assert await generation.generate_reply({}, [], recall=AsyncMock(return_value="memory"),
                                           check=AsyncMock()) == prefix
    assert client.requests[1][0][-2]["content"] == prefix


@pytest.mark.parametrize("refused_turn", [0, 1])
async def test_tools_refusal_retries_once_without_tools(monkeypatch, refused_turn):
    responses = [[chunk(calls=[call()])]] if refused_turn else []
    responses += [[RuntimeError("model does not support tools")], [chunk("answer")]]
    client = Client(responses)
    monkeypatch.setattr(generation, "create_chat_llm_async", AsyncMock(return_value=client))
    recall, check = AsyncMock(return_value="memory"), AsyncMock()
    assert await generation.generate_reply({}, [], recall=recall, check=check) == "answer"
    assert client.requests[-1][0] == client.requests[-2][0]
    assert "tools" not in client.requests[-1][1]
    assert "tool_choice" not in client.requests[-1][1]
    assert recall.await_count == refused_turn
    assert client.closed_streams == refused_turn + 2
    client.aclose.assert_awaited_once()


@pytest.mark.parametrize("prefix,error", [
    ([], RuntimeError("unauthorized")),
    ([], TimeoutError("upstream timeout")),
    ([], asyncio.CancelledError()),
    ([chunk()], RuntimeError("model does not support tools")),
    ([chunk("partial")], RuntimeError("model does not support tools")),
    ([chunk(calls=[call()])], RuntimeError("model does not support tools")),
])
async def test_tools_refusal_retry_boundary(monkeypatch, prefix, error):
    client = Client([prefix + [error]])
    monkeypatch.setattr(generation, "create_chat_llm_async", AsyncMock(return_value=client))
    recall = AsyncMock()
    with pytest.raises(type(error)) as raised:
        await generation.generate_reply({}, [], recall=recall, check=AsyncMock())
    assert raised.value is error
    assert len(client.requests) == client.closed_streams == 1
    recall.assert_not_awaited()
    client.aclose.assert_awaited_once()


@pytest.mark.parametrize("response", [
    [RuntimeError("model does not support tools")],
    [chunk(calls=[call()])],
])
async def test_plain_text_fallback_never_retries_or_executes_recall(monkeypatch, response):
    client = Client([[RuntimeError("model does not support tools")], response])
    monkeypatch.setattr(generation, "create_chat_llm_async", AsyncMock(return_value=client))
    recall = AsyncMock()
    with pytest.raises((RuntimeError, ValueError)):
        await generation.generate_reply({}, [], recall=recall, check=AsyncMock())
    assert len(client.requests) == client.closed_streams == 2
    recall.assert_not_awaited()
    client.aclose.assert_awaited_once()


async def test_revalidate_authorization_before_plain_text_retry(monkeypatch):
    client = Client([[RuntimeError("model does not support tools")], [chunk("never")]])
    monkeypatch.setattr(generation, "create_chat_llm_async", AsyncMock(return_value=client))
    async def check():
        if client.requests:
            raise PermissionError("revoked")
    with pytest.raises(PermissionError, match="revoked"):
        await generation.generate_reply({}, [], recall=AsyncMock(), check=check)
    assert len(client.requests) == 1
    client.aclose.assert_awaited_once()


@pytest.mark.parametrize("window", [2048, 4096, 8192, 32768])
async def test_every_model_round_is_budgeted_including_large_recall(monkeypatch, window):
    from config.prompts.character_dialogue import PLATFORM_DIALOGUE_BOUNDARY
    from services.owner_dialogue.budget import (
        MEMORY_CONTEXT_PREFIX, dialogue_input_margin, dialogue_output_tokens, request_tokens,
    )
    client = Client([[chunk(calls=[call()])], [chunk("answer")]])
    async def factory(**config):
        assert "context_window" not in config
        assert config["max_completion_tokens"] == dialogue_output_tokens(window)
        return client
    monkeypatch.setattr(generation, "create_chat_llm_async", factory)
    messages = [
        {"role": "system", "content": "persona" + PLATFORM_DIALOGUE_BOUNDARY},
        {"role": "system", "content": MEMORY_CONTEXT_PREFIX + "记忆 " * 10000},
        {"role": "user", "content": "current input"},
    ]
    recall = AsyncMock(return_value="recall " * 10000)
    assert await generation.generate_reply({"context_window": window}, messages,
                                           recall=recall, check=AsyncMock()) == "answer"
    for sent, overrides in client.requests:
        assert (request_tokens(sent, overrides) + dialogue_output_tokens(window)
                + dialogue_input_margin(window) <= window)
        assert sent[0]["content"].endswith(PLATFORM_DIALOGUE_BOUNDARY)
        assert {"role": "user", "content": "current input"} in sent
    assistant, tool = client.requests[1][0][-2:]
    assert assistant["tool_calls"][0]["id"] == tool["tool_call_id"] == "call-1"
    assert 0 < len(tool["content"]) <= len(recall.return_value)
    if window <= 8192:
        assert len(tool["content"]) < len(recall.return_value)
    recall.assert_awaited_once()
    client.aclose.assert_awaited_once()


async def test_oversized_current_input_never_reaches_provider(monkeypatch):
    client = Client([])
    monkeypatch.setattr(generation, "create_chat_llm_async", AsyncMock(return_value=client))
    recall = AsyncMock()
    with pytest.raises(ValueError, match="dialogue_input_budget_exceeded"):
        await generation.generate_reply({"context_window": 4096},
            [{"role": "user", "content": "输入 " * 8000}], recall=recall, check=AsyncMock())
    assert not client.requests
    recall.assert_not_awaited()
    client.aclose.assert_awaited_once()


async def test_recall_round_cannot_bypass_budget_with_reasoning_metadata(monkeypatch):
    first = chunk(calls=[call()])
    first.reasoning_content = "reason " * 4000
    client = Client([[first], [chunk("must not request")]])
    monkeypatch.setattr(generation, "create_chat_llm_async", AsyncMock(return_value=client))
    recall = AsyncMock(return_value="memory")
    with pytest.raises(ValueError, match="dialogue_input_budget_exceeded"):
        await generation.generate_reply({"context_window": 4096},
            [{"role": "user", "content": "question"}], recall=recall, check=AsyncMock())
    assert len(client.requests) == client.closed_streams == 1
    recall.assert_awaited_once()
    client.aclose.assert_awaited_once()


async def test_small_window_scales_output_and_can_stream(monkeypatch):
    from config.prompts.character_dialogue import PLATFORM_DIALOGUE_BOUNDARY
    from services.owner_dialogue.budget import request_tokens
    client = Client([[chunk("answer")]])
    factory_args = {}
    async def factory(**kwargs):
        factory_args.update(kwargs)
        return client
    monkeypatch.setattr(generation, "create_chat_llm_async", factory)
    assert await generation.generate_reply({"context_window": 2048}, [
        {"role": "system", "content": "persona" + PLATFORM_DIALOGUE_BOUNDARY},
        {"role": "user", "content": "hello"},
    ], recall=AsyncMock(), check=AsyncMock()) == "answer"
    assert 0 < factory_args["max_completion_tokens"] < 2048
    sent, overrides = client.requests[0]
    assert request_tokens(sent, overrides) + factory_args["max_completion_tokens"] < 2048


async def test_dialogue_client_construction_uses_worker_and_shared_pool(monkeypatch):
    from utils import llm_client
    from utils.llm_client.http_pool import get_active_shared_http_pool_loop
    loop = asyncio.get_running_loop()
    loop_thread = threading.get_ident()
    client = Client([[chunk("answer")]])

    def factory(**config):
        assert threading.get_ident() != loop_thread
        assert get_active_shared_http_pool_loop() is loop
        assert config == {"model": "local", "streaming": True, "max_retries": 0,
                          "max_completion_tokens": 2048, "timeout": generation.limits.DIALOGUE_TIMEOUT_SECONDS}
        return client

    # Exercise the real async bridge, replacing only expensive SDK construction.
    monkeypatch.setattr(llm_client, "create_chat_llm", factory)
    monkeypatch.setattr(generation, "create_chat_llm", factory, raising=False)
    assert await generation.generate_reply(
        {"model": "local", "context_window": 8192}, [{"role": "user", "content": "hello"}],
        recall=AsyncMock(), check=AsyncMock()) == "answer"
    assert get_active_shared_http_pool_loop() is None
    client.aclose.assert_awaited_once()


async def test_dialogue_cancel_during_construction_closes_late_client(monkeypatch):
    from utils import llm_client
    loop = asyncio.get_running_loop()
    loop_thread = threading.get_ident()
    started, closed = asyncio.Event(), asyncio.Event()
    release = threading.Event()
    client = Client([])
    client.aclose.side_effect = closed.set

    def factory(**config):
        assert threading.get_ident() != loop_thread
        loop.call_soon_threadsafe(started.set)
        assert release.wait(5), "test did not release client constructor"
        return client

    monkeypatch.setattr(llm_client, "create_chat_llm", factory)
    monkeypatch.setattr(generation, "create_chat_llm", factory, raising=False)
    recall, check = AsyncMock(), AsyncMock()
    task = asyncio.create_task(generation.generate_reply(
        {}, [{"role": "user", "content": "hello"}], recall=recall, check=check))
    try:
        await asyncio.wait_for(started.wait(), timeout=2)
        # Cancellation completes while the worker is still blocked constructing.
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=1)
        assert not release.is_set()
        client.aclose.assert_not_awaited()
    finally:
        release.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    await asyncio.wait_for(closed.wait(), timeout=2)
    client.aclose.assert_awaited_once()
    assert not client.requests
    recall.assert_not_awaited()
    check.assert_not_awaited()


@pytest.mark.parametrize("turn", [0, 1])
@pytest.mark.parametrize("replacement", [{"generation": 1}, {"incarnation": "account-record-2"}])
async def test_dialogue_generation_checks_snapshot_after_budgeting(monkeypatch, turn, replacement):
    from services.owner_dialogue import OwnerAccessDenied, OwnerDialogue, OwnerRequest

    client = Client([[chunk(calls=[call()])], [chunk("answer")]])
    monkeypatch.setattr(generation, "create_chat_llm_async", AsyncMock(return_value=client))
    memory = SimpleNamespace(
        profile=AsyncMock(return_value={"loaded": True, "is_owner_dm": True,
            "entity_id": "owner", "generation": 0, "incarnation": "account-record-1"}),
        context=AsyncMock(return_value="saved memory"),
        recall=AsyncMock(return_value="remembered"), cache=AsyncMock(),
    )
    budget = generation.budget_dialogue_messages
    rounds = 0
    def budget_with_new_snapshot(*args):
        nonlocal rounds
        result = budget(*args)
        if rounds == turn:
            memory.profile.return_value = {**memory.profile.return_value, **replacement}
        rounds += 1
        return result
    monkeypatch.setattr(generation, "budget_dialogue_messages", budget_with_new_snapshot)
    engine = OwnerDialogue(memory, persona=AsyncMock(return_value="persona"),
                           model=AsyncMock(return_value={"model": "test"}))
    with pytest.raises(OwnerAccessDenied, match="owner_authorization_changed"):
        await engine.reply(OwnerRequest("cat", "example:owner", "question"))
    assert len(client.requests) == turn
    assert client.closed_streams == turn
    assert memory.recall.await_count == turn
    memory.cache.assert_not_awaited()
    client.aclose.assert_awaited_once()


@pytest.mark.parametrize("path", ["initial", "after_recall", "plain_text"])
@pytest.mark.parametrize("outcome", ["allowed", "denied", "error", "cancelled"])
async def test_cache_retry_rechecks_access_and_closes_resources(monkeypatch, path, outcome):
    check = AsyncMock()
    errors = {"denied": PermissionError("revoked"),
              "error": RuntimeError("authorization unavailable"),
              "cancelled": asyncio.CancelledError()}
    error = errors.get(outcome)
    retry_checks = []

    async def retry(callback):
        assert callback is not None
        before = check.await_count
        check.side_effect = error
        try:
            assert await callback() is True
        finally:
            retry_checks.append(check.await_count - before)

    responses = [[retry, chunk("answer")]]
    if path == "after_recall":
        responses.insert(0, [chunk(calls=[call()])])
    elif path == "plain_text":
        responses.insert(0, [RuntimeError("model does not support tools")])
    client = Client(responses)
    monkeypatch.setattr(generation, "create_chat_llm_async", AsyncMock(return_value=client))
    recall = AsyncMock(return_value="memory")
    if error is None:
        assert await generation.generate_reply({}, [], recall=recall, check=check) == "answer"
    else:
        with pytest.raises(type(error)) as caught:
            await generation.generate_reply({}, [], recall=recall, check=check)
        assert caught.value is error
    assert retry_checks == [1]
    assert len(client.requests) == client.closed_streams == (1 if path == "initial" else 2)
    assert all(callback is not None for callback in client.retry_callbacks)
    assert all("before_cache_retry" not in wire for _, wire in client.requests)
    assert recall.await_count == (1 if path == "after_recall" else 0)
    client.aclose.assert_awaited_once()


@pytest.mark.parametrize("unsupported_at", [None, 0, 1])
async def test_parallel_recall_executes_and_replays_only_first(monkeypatch, unsupported_at):
    calls = [call(arguments='{"query":"first"}'),
             {**call(arguments='{"query":"second"}'), "index": 1, "id": "call-2"}]
    if unsupported_at is not None:
        calls[unsupported_at]["function"]["name"] = "execute_task"
    client = Client([[chunk(calls=calls)], [chunk("answer")]])
    monkeypatch.setattr(generation, "create_chat_llm_async", AsyncMock(return_value=client))
    recall = AsyncMock(return_value="first memory")
    if unsupported_at is not None:
        with pytest.raises(ValueError, match="unsupported_dialogue_tool"):
            await generation.generate_reply({}, [], recall=recall, check=AsyncMock())
        recall.assert_not_awaited()
        assert len(client.requests) == client.closed_streams == 1
    else:
        assert await generation.generate_reply({}, [], recall=recall, check=AsyncMock()) == "answer"
        recall.assert_awaited_once_with("first")
        replay, result = client.requests[1][0][-2:]
        assert replay["tool_calls"] == [{k: v for k, v in calls[0].items() if k != "index"}]
        assert result == {"role": "tool", "tool_call_id": "call-1", "content": "first memory"}
        assert client.requests[1][1]["tool_choice"] == "none"
        assert len(client.requests) == client.closed_streams == 2
    client.aclose.assert_awaited_once()


@pytest.mark.parametrize("path", ["after_recall", "plain_text"])
async def test_parallel_recall_rejected_in_final_text_request(monkeypatch, path):
    calls = [call(), {**call(), "index": 1, "id": "call-2"}]
    first = chunk(calls=[call()]) if path == "after_recall" else RuntimeError("model does not support tools")
    client = Client([[first], [chunk(calls=calls)]])
    monkeypatch.setattr(generation, "create_chat_llm_async", AsyncMock(return_value=client))
    recall = AsyncMock(return_value="memory")
    with pytest.raises(ValueError, match="unsupported_dialogue_tool"):
        await generation.generate_reply({}, [], recall=recall, check=AsyncMock())
    assert recall.await_count == (1 if path == "after_recall" else 0)
    assert len(client.requests) == client.closed_streams == 2
    client.aclose.assert_awaited_once()


@pytest.mark.parametrize("path", ["initial", "after_recall", "plain_text"])
async def test_reply_filters_tool_markup_but_keeps_visible_text(monkeypatch, path):
    responses = [[chunk('before default_api:recall_memory{query: "birthday"} after')]]
    if path == "after_recall":
        responses.insert(0, [chunk(calls=[call()])])
    elif path == "plain_text":
        responses.insert(0, [RuntimeError("model does not support tools")])
    client = Client(responses)
    monkeypatch.setattr(generation, "create_chat_llm_async", AsyncMock(return_value=client))
    recall = AsyncMock(return_value="memory")
    result = await generation.generate_reply({}, [], recall=recall, check=AsyncMock())
    assert result.split() == ["before", "after"]
    assert recall.await_count == (1 if path == "after_recall" else 0)
    client.aclose.assert_awaited_once()
