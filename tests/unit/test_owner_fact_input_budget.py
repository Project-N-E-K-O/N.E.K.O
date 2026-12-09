"""Lossless owner fact requests reject before a source body can be capped."""
import asyncio
from types import SimpleNamespace
import pytest
from memory.facts.formatting import FormattingMixin
from memory.facts.input_budget import FactInputBudgetExceeded, lossless_fact_input, requires_lossless_fact_input

pytestmark = pytest.mark.unit


def test_lossless_formatter_counts_prefix_and_time_mark():
    messages = [SimpleNamespace(type="human", content="word " * 20) for _ in range(3)]
    options = dict(numbered=True, per_message_max_tokens=400, total_max_tokens=100,
                   speaker_mark=lambda _: " [2020-11-14 12:34]")
    with pytest.raises(FactInputBudgetExceeded) as exc:
        FormattingMixin._format_budgeted_conversation(messages, {"human": "owner " * 10}, require_lossless=True, **options)
    assert 0 < exc.value.retry_message_count < 3
    # The existing desktop behavior still fits by capping; no global switch.
    assert FormattingMixin._format_budgeted_conversation(messages, {"human": "owner " * 10}, **options)


@pytest.mark.asyncio
async def test_lossless_context_resets_after_exception_and_is_task_local():
    async def guarded():
        with pytest.raises(ValueError):
            with lossless_fact_input(True):
                await asyncio.sleep(0)
                assert requires_lossless_fact_input()
                raise ValueError()
        assert not requires_lossless_fact_input()
    async def desktop():
        await asyncio.sleep(0)
        assert not requires_lossless_fact_input()
    await asyncio.gather(guarded(), desktop())


@pytest.mark.asyncio
@pytest.mark.parametrize("lossless", [False, True])
async def test_memory_http_bridge_transmits_lossless_budget_contract(monkeypatch, lossless):
    import httpx
    from unittest.mock import AsyncMock
    from app.agent_server import nekopower_mount
    cls = next(c for c in vars(nekopower_mount).values() if isinstance(c, type)
               and c.__module__ == nekopower_mount.__name__ and "extract_owner_dm_facts" in c.__dict__)
    bridge = object.__new__(cls)
    client = SimpleNamespace(post=AsyncMock(return_value=httpx.Response(413, json={"detail": {
        "ok": False, "reason": "fact_input_budget_exceeded", "retry_message_count": 17}})))
    monkeypatch.setattr(bridge, "_client", lambda: client)
    monkeypatch.setattr(bridge, "_url", lambda path: "http://memory" + path)
    result = await bridge.extract_owner_dm_facts("Neko", platform="qq_official", sender_id="owner",
        messages=["words"], lossless=lossless)
    body = client.post.await_args.kwargs["json"]
    assert body.get("lossless", False) is lossless
    assert result["reason"] == ("fact_input_budget_exceeded" if lossless else "http_413")
    if lossless:
        assert result["retry_message_count"] == 17


@pytest.mark.parametrize("body", ["begin" + " " * 4500 + "middle_fact" + " " * 4500 + "end", "=" * 9000])
def test_lossless_formatter_keeps_low_token_long_bodies_and_legacy_guard(body):
    from utils.tokenize import count_tokens
    assert len(body) > 8000 and count_tokens(body) < 400
    messages = [SimpleNamespace(type="human", content=body)]
    options = dict(numbered=True, per_message_max_tokens=500, total_max_tokens=8000)
    rendered = FormattingMixin._format_budgeted_conversation(messages, {"human": "owner"},
                                                             require_lossless=True, **options)
    assert rendered == "[SOURCE 1] human (owner) | " + body
    legacy = FormattingMixin._format_budgeted_conversation(messages, {"human": "owner"}, **options)
    assert body not in legacy and " ... " in legacy


def test_lossless_formatter_still_rejects_actual_token_overflow():
    messages = [SimpleNamespace(type="human", content="word " * 700)]
    with pytest.raises(FactInputBudgetExceeded) as exc:
        FormattingMixin._format_budgeted_conversation(messages, {"human": "owner"},
            require_lossless=True, per_message_max_tokens=500, total_max_tokens=8000)
    assert exc.value.retry_message_count == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", [b"<html>Request too large</html>", b"null", b"[]", b'"too large"', b'{"detail": []}'])
async def test_memory_http_bridge_noncontract_413_is_not_transport_unavailability(monkeypatch, payload):
    import httpx
    from unittest.mock import AsyncMock
    from app.agent_server.nekopower_mount import HttpMemoryBridge
    bridge = object.__new__(HttpMemoryBridge)
    client = SimpleNamespace(post=AsyncMock(return_value=httpx.Response(413, content=payload)))
    monkeypatch.setattr(bridge, "_client", lambda: client)
    monkeypatch.setattr(bridge, "_url", lambda path: "http://memory" + path)
    result = await bridge.extract_owner_dm_facts("Neko", platform="qq_official", sender_id="owner",
                                                messages=["words"], lossless=True)
    assert result == {"ok": False, "processed": 0, "reason": "http_413"}
