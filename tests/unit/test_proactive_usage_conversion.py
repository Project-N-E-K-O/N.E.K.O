"""Local response conversion must never manufacture a complete usage receipt."""

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from main_logic.proactive_chat.attention import ProactiveDispatch
from tests.unit.test_proactive_attention import pool as pool


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["chatgpt", "chatgpt-stream", "anthropic"])
@pytest.mark.parametrize(
    ("usage", "expected"),
    [
        (None, (0, 0, 0)),
        ({}, (0, 0, 0)),
        ({"total_tokens": 9}, (0, 0, 0)),
        ({"input_tokens": 6}, (0, 0, 0)),
        ({"output_tokens": 3}, (0, 0, 0)),
        ({"input_tokens": None, "output_tokens": 3}, (0, 0, 0)),
        ({"input_tokens": 6, "output_tokens": None}, (0, 0, 0)),
        ({"cache_read_input_tokens": 5, "output_tokens": 3}, (0, 0, 0)),
        ({"input_tokens": True, "output_tokens": 3}, (0, 0, 0)),
        ({"input_tokens": 6, "output_tokens": -1}, (0, 0, 0)),
        ({"input_tokens": 0, "output_tokens": 0}, (1, 0, 0)),
        ({"input_tokens": 6, "output_tokens": 3}, (1, 6, 3)),
    ],
    ids=[
        "missing", "empty", "total-only", "input-only", "output-only", "null-input", "null-output",
        "cache-without-input", "boolean", "negative", "zero", "complete",
    ],
)
async def test_proactive_receipt_requires_both_reported_counts(pool, path, usage, expected):
    from utils.llm_client.anthropic_client import _anthropic_usage_with_openai_aliases
    from utils.llm_client.chatgpt_client import ChatChatGPT, ResponseState

    def terminal(state):
        response = {
            "status": "completed",
            "output": [{"type": "message", "content": [{"type": "output_text", "text": "Hello"}]}],
        }
        if usage is not None:
            response["usage"] = usage
        return state.feed({"type": "response.completed", "response": response})

    async def stream(messages):
        for chunk in terminal(ResponseState()):
            yield chunk

    async def ask(messages):
        if path == "anthropic":
            counts = _anthropic_usage_with_openai_aliases(usage or {})
            return SimpleNamespace(content="Hello", response_metadata={"token_usage": counts})
        state = ResponseState()
        terminal(state)
        raw = state.raw("test")
        reply = ChatChatGPT._response(raw)
        assert reply.response_metadata["token_usage"] == state.usage
        return reply

    @asynccontextmanager
    async def client():
        yield SimpleNamespace(astream=stream, ainvoke=ask)

    make_llm = ProactiveDispatch("A", lambda: True).wrap(AsyncMock(return_value=client()))
    async with await make_llm() as llm:
        if path == "chatgpt-stream":
            assert [chunk.content async for chunk in llm.astream([])] == ["Hello"]
        else:
            assert (await llm.ainvoke([])).content == "Hello"
    row = pool.snapshot()["proactive"]
    assert row["attempts"] == 1 and row["active"] == 0
    assert (row["usage_reports"], row["input_tokens"], row["output_tokens"]) == expected


def test_raw_compatibility_defaults_do_not_replace_missing_fields():
    from utils.llm_client.chatgpt_client import ChatChatGPT, ResponseState

    state = ResponseState()
    usage = {"input_tokens": 6, "input_tokens_details": {"cached_tokens": 2}}
    state.feed({"type": "response.completed", "response": {"status": "completed", "usage": usage}})
    raw = state.raw("test")
    assert raw.usage.total_tokens == raw.usage.completion_tokens == 0
    assert ChatChatGPT._response(raw).response_metadata["token_usage"] == {
        **usage, "prompt_tokens": 6, "prompt_tokens_details": {"cached_tokens": 2},
    }


def test_anthropic_merged_usage_counts_cache_exactly_once():
    from utils.llm_client.anthropic_client import _anthropic_usage_with_openai_aliases
    from utils.token_tracker.receipts import reported_token_counts

    usage = {"input_tokens": 4, "cache_read_input_tokens": 7, "cache_creation_input_tokens": 1, "output_tokens": 2}
    counts = _anthropic_usage_with_openai_aliases(usage)
    assert counts == {**usage, "prompt_tokens": 12, "completion_tokens": 2, "total_tokens": 14}
    assert reported_token_counts(counts) == (12, 2, 7, 1)


@pytest.mark.parametrize(
    ("usage", "expected", "reported"),
    [
        (None, (0, 0, 0, 0), None),
        ({}, (0, 0, 0, 0), None),
        ({"input_tokens": 6, "input_tokens_details": {"cached_tokens": 2}}, (6, 0, 6, 2), None),
        ({"output_tokens": 3}, (0, 3, 3, 0), None),
        ({"input_tokens": 6, "total_tokens": 0}, (6, 0, 0, 0), None),
        ({"total_tokens": 9}, (0, 0, 9, 0), None),
        ({"input_tokens": 0, "output_tokens": 0}, (0, 0, 0, 0), (0, 0, None, None)),
        ({"input_tokens": 6, "output_tokens": 3}, (6, 3, 9, 0), (6, 3, None, None)),
    ],
    ids=["missing", "empty", "input-only", "output-only", "explicit-zero-total", "total-only", "zero", "complete"],
)
def test_chatgpt_daily_total_does_not_change_reported_usage(monkeypatch, usage, expected, reported):
    from utils.llm_client.chatgpt_client import ChatChatGPT, ResponseState
    from utils.token_tracker import hooks
    from utils.token_tracker.receipts import reported_token_counts

    records = []
    tracker = SimpleNamespace(record=lambda **fields: records.append(fields))
    monkeypatch.setattr(hooks.TokenTracker, "get_instance", lambda: tracker)
    state = ResponseState()
    response = {"status": "completed"}
    if usage is not None:
        response["usage"] = usage
    chunk, = state.feed({"type": "response.completed", "response": response})
    before = dict(state.usage)
    if not usage:
        assert before == {}
    ChatChatGPT._record_usage(SimpleNamespace(model="fixture"), state)

    record, = records
    fields = ("prompt_tokens", "completion_tokens", "total_tokens", "cached_tokens")
    assert tuple(record[key] for key in fields) == expected
    assert state.usage == chunk.usage_metadata == before
    assert ChatChatGPT._response(state.raw("fixture")).response_metadata["token_usage"] == before
    assert reported_token_counts(before) == reported


def test_chatgpt_without_completion_or_counts_has_no_daily_record(monkeypatch):
    from utils.llm_client.chatgpt_client import ChatChatGPT, ResponseState
    from utils.token_tracker import hooks

    def unexpected_record(**kwargs):
        pytest.fail("No completed turn or usage was reported")

    monkeypatch.setattr(hooks.TokenTracker, "get_instance", lambda: SimpleNamespace(record=unexpected_record))
    ChatChatGPT._record_usage(SimpleNamespace(model="fixture"), ResponseState())
