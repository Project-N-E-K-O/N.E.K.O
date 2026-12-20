"""Production bootstrap and registry with a synthetic voice connection."""

import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from main_logic.tool_calling import ToolDefinition, ToolRegistry
from tests.unit.test_live_utterance import _bootstrap
from tests.unit.test_voice_live_sessions import Socket, caption, delegation


async def _ready(monkeypatch, route, name, handler, *, source="builtin"):
    sock = Socket()
    monkeypatch.setattr("websockets.connect", AsyncMock(return_value=sock))
    host, client = _bootstrap("openai", "gpt-live-1.2", "wss://api.openai.com/v1/realtime")
    registry = host.tool_registry = ToolRegistry()
    registry.register(ToolDefinition(name, "test", handler=handler, metadata={"source": source}))
    host._only_looks_up.return_value = True
    client.on_tool_call = registry.execute
    client.on_live_intent = AsyncMock(return_value=route)
    await client.connect("test persona")
    return host, client, sock


@pytest.mark.asyncio
@pytest.mark.parametrize(("route", "name", "field"), [
    ("memory", "recall_memory", "query"),
    ("progress", "query_tasks", "question"),
    ("knowledge", "query_public_knowledge", "query"),
])
@pytest.mark.parametrize("order", ["decision", "delegation", "no_signal"])
async def test_one_lookup_per_accepted_input(monkeypatch, route, name, field, order):
    handler = AsyncMock(return_value="blue")
    host, client, sock = await _ready(monkeypatch, route, name, handler)
    live = client.ws
    resume = asyncio.Event()

    async def judge(_):
        await resume.wait()
        return route

    client.on_live_intent.side_effect = judge
    try:
        await live.handle(caption("question"))
        await live.dialogue.commit_input()
        if order == "delegation":
            await live.handle(delegation("id"))
            async with asyncio.timeout(1):
                while live.judgment.request is None:
                    await asyncio.sleep(0)
        resume.set()
        await asyncio.wait_for(asyncio.gather(*live.pending), 1)
        if order != "no_signal":
            await live.handle(delegation("id"))
            await live.handle(delegation("alias"))
            await asyncio.gather(*live.pending)
        handler.assert_awaited_once_with({field: "question"})
        client.on_live_intent.assert_awaited_once()
        sent = [e for e in sock.sent if e["type"] != "session.start"]
        assert len(sent) == 1 and sent[0]["type"] == "session.commentary.append"
        assert json.loads(sent[0]["content"]) == {
            "tool": name, "result": "blue", "action_confirmed": False,
        }
        assert sent[0].get("delegation_id") == ("id" if order == "delegation" else None)
        assert not client.has_tools()
    finally:
        resume.set()
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["interrupt", "replace", "reload", "late", "oversize", "plugin"])
async def test_lookup_requires_the_same_builtin_and_current_input(monkeypatch, case):
    entered, finish = asyncio.Event(), asyncio.Event()

    async def recall(_):
        entered.set()
        await finish.wait()
        return "x" * 6000 if case == "oversize" else "saved"

    host, client, sock = await _ready(
        monkeypatch, "memory", "recall_memory", recall,
        source="plugin:test" if case == "plugin" else "builtin",
    )
    live = client.ws
    try:
        await live.handle(caption("question"))
        await live.dialogue.commit_input()
        if case != "plugin":
            await asyncio.wait_for(entered.wait(), 1)
        if case == "interrupt":
            live.dialogue.interrupt()
        elif case == "replace":
            host.session = None
        elif case == "reload":
            host._reload_pending = True
        elif case == "late":
            host._user_turn_serial += 1
        finish.set()
        await asyncio.gather(*live.pending)
        assert entered.is_set() == (case != "plugin")
        assert len(sock.sent) == 1
    finally:
        finish.set()
        await client.close()


@pytest.mark.asyncio
async def test_live_memory_uses_current_role_original_recall_pipeline(monkeypatch):
    from types import SimpleNamespace
    from main_logic.core.tool_calling import ToolCallingMixin
    from utils import internal_http_client

    async def lookup(args):
        return await ToolCallingMixin._handle_recall_memory_call(host, args)

    host, client, sock = await _ready(monkeypatch, "memory", "recall_memory", lookup)
    host.user_language = "zh-CN"
    host.input_mode = "audio"
    host.memory_server_port = 25001
    host._render_recall_block_with_ids = ToolCallingMixin._render_recall_block_with_ids
    data = {"results": [{"id": "test", "text": "风筝是蓝色的", "tier": "fact"}]}
    response = SimpleNamespace(is_success=True, json=lambda: data)
    local = SimpleNamespace(post=AsyncMock(return_value=response))
    monkeypatch.setattr(internal_http_client, "get_internal_http_client", lambda: local)
    try:
        await client.ws.handle(caption("我上次选的风筝是什么颜色？"))
        await client.ws.dialogue.commit_input()
        await asyncio.gather(*client.ws.pending)
        local.post.assert_awaited_once()
        assert local.post.await_args.args[0].endswith("/query_memory/synthetic")
        assert local.post.await_args.kwargs["json"]["with_prior"] is True
        assert "蓝色" in json.loads(sock.sent[-1]["content"])["result"]
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_later_delegation_receives_cached_tool_fact_after_first_id_expired(monkeypatch):
    from main_logic.omni_realtime_client._live_dialogue import LiveDelegation

    entered, finish = asyncio.Event(), asyncio.Event()

    async def recall(_):
        entered.set()
        await finish.wait()
        return "blue"

    host, client, sock = await _ready(monkeypatch, "memory", "recall_memory", AsyncMock(side_effect=recall))
    client.on_live_delegation = AsyncMock(return_value=None)
    live = client.ws
    try:
        await live.handle(caption("question"))
        await live.dialogue.commit_input()
        await asyncio.wait_for(entered.wait(), 1)
        loop = asyncio.get_running_loop()
        now = loop.time
        # Simulate an older request near expiry without extending the
        # independent timeout for the in-flight memory read.
        await live.judgment.read(LiveDelegation("early", 100, "question"), deadline=now() + 0.5)
        monkeypatch.setattr(loop, "time", lambda: now() + 1)
        finish.set()
        await asyncio.gather(*live.pending)
        assert len(sock.sent) == 1
        await live.handle(delegation("late"))
        await asyncio.gather(*live.pending)
        writes = [item for item in sock.sent if item.get("delegation_id")]
        assert [item["delegation_id"] for item in writes] == ["late"]
        assert json.loads(writes[0]["content"])["result"] == "blue"
        client.on_live_intent.assert_awaited_once()
        client.on_live_delegation.assert_awaited_once()
        host.tool_registry.get("recall_memory").handler.assert_awaited_once()
    finally:
        finish.set()
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["noise", "speech", "interrupt"])
async def test_read_without_delegation_keeps_result_through_inflight_pcm(monkeypatch, case):
    entered, finish = asyncio.Event(), asyncio.Event()

    async def recall(_):
        entered.set()
        await finish.wait()
        return "blue"

    handler = AsyncMock(side_effect=recall)
    host, client, sock = await _ready(monkeypatch, "memory", "recall_memory", handler)
    live = client.ws
    try:
        await live.handle(caption("question"))
        await live.dialogue.commit_input()
        await asyncio.wait_for(entered.wait(), 1)
        async with live.updates.lock:
            size = 12000 if case == "speech" else 1600
            sending = asyncio.create_task(client.stream_audio(b"\x00\x10" * size))
            await asyncio.sleep(0)
            assert not sending.done()
            finish.set()
            # The read completes before the outstanding frame clears.
            async with asyncio.timeout(1):
                while live.judgment._tool_result is None:
                    await asyncio.sleep(0)
            if case == "interrupt":
                live.dialogue.interrupt()
        await sending
        await asyncio.wait_for(asyncio.gather(*live.pending), 1)
        handler.assert_awaited_once()
        sent = [item for item in sock.sent if item["type"] == "session.commentary.append"]
        assert len(sent) == int(case == "noise")
    finally:
        finish.set()
        await client.close()
