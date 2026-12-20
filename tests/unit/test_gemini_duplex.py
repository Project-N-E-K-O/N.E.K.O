"""Synthetic Live Interactions server at the production transport boundary."""

import asyncio
import base64
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from main_logic.core.client_bootstrap import _voice_model
from main_logic.core.live_activation import defer_live_start
from main_logic.omni_realtime_client import _gemini_duplex as duplex
from main_logic.omni_realtime_client._transport_contract import RealtimeTransportKind
from main_logic.tool_calling import ToolDefinition, ToolResult
from tests.unit.test_voice_live_sessions import make_client

MODEL = "gemini-live-duplex-1"


class Socket:
    def __init__(self, *, fail=False):
        self.items = asyncio.Queue()
        self.sent = []
        self.cancelled = self.released = False
        self.push("error" if fail else "interaction.connected")

    def push(self, event_type, **kwargs):
        self.items.put_nowait(SimpleNamespace(event_type=event_type, **kwargs))

    def caption(self, source, key, text, *, interim=False):
        self.push("output.transcript.start", transcript_id=key, source=source)
        self.push("output.transcript.delta", transcript_id=key, text=text,
                  transcription_type="interim" if interim else "final")
        self.push("output.transcript.stop", transcript_id=key)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        self.released = True
        self.items.put_nowait(None)

    async def receive(self):
        while (item := await self.items.get()) is not None:
            yield item

    async def send(self, event):
        assert not self.released
        self.sent.append(event)

    async def cancel(self):
        self.cancelled = True
        self.items.put_nowait(None)


def setup(monkeypatch, *sockets):
    client = make_client(MODEL, "gemini")
    api = SimpleNamespace(
        create=AsyncMock(return_value=SimpleNamespace(id="one")),
        connect=Mock(side_effect=sockets),
    )
    sdk = SimpleNamespace(aio=SimpleNamespace(interactions=api, aclose=AsyncMock()), close=Mock())
    monkeypatch.setattr(duplex, "_client", Mock(return_value=sdk))
    return client, api


async def until(predicate):
    async with asyncio.timeout(3):
        while not predicate():
            await asyncio.sleep(0.01)


def test_duplex_is_separate_from_minimal_free_and_custom(monkeypatch):
    monkeypatch.delenv("NEKO_GEMINI_LIVE_DUPLEX", raising=False)
    monkeypatch.setenv("NEKO_GEMINI_LIVE_1", "1")
    assert _voice_model("gemini", "gemini-3.8-live") == "gemini-live-1"
    monkeypatch.setenv("NEKO_GEMINI_LIVE_DUPLEX", "1")
    assert _voice_model("gemini", "gemini-3.8-live") == MODEL
    assert _voice_model("gemini", "gemini-3.8-live", is_custom=True) == "gemini-3.8-live"
    assert _voice_model("free", "gemini-3.8-live") == "gemini-3.8-live"
    assert _voice_model("gemini", "gemini-live-1") == "gemini-live-1"
    assert make_client("gemini-live-1", "gemini")._realtime_transport().kind == RealtimeTransportKind.GEMINI_LIVE
    assert make_client(MODEL, "free")._realtime_transport().kind == RealtimeTransportKind.WEBSOCKET


@pytest.mark.asyncio
async def test_activation_and_silence_only_while_live(monkeypatch):
    sock = Socket()
    client, api = setup(monkeypatch, sock)
    host = SimpleNamespace(_voice_session_activation_required=True)
    assert defer_live_start(host, client, "persona", native_audio=True)
    assert client._realtime_transport().kind == RealtimeTransportKind.GEMINI_DUPLEX
    assert not client._supports_native_image and not client.supports_callback_media
    api.create.assert_not_called()
    await client.connect(client.instructions)
    client.waiting_for_voice_activation = False
    reader = asyncio.create_task(client.handle_messages())
    try:
        cfg = api.create.await_args.kwargs
        assert cfg["model"] == MODEL and cfg["store"] is False and cfg["system_instruction"] == "persona"
        assert cfg["generation_config"]["thinking_level"] == "low" and "tools" not in cfg
        pcm = b"\x00\x10" * 1600
        assert await client.stream_audio(pcm, require_output_commit=True)
        await until(lambda: len(sock.sent) >= 2)
        assert base64.b64decode(sock.sent[0]["data"]) == pcm
        assert base64.b64decode(sock.sent[1]["data"]) == bytes(3200)
        with pytest.raises(RuntimeError):
            await client.submit_external_voice_turn("caption", turn_id="1")
        with pytest.raises(RuntimeError):
            await client.prime_context("context", skipped=True)
        assert all(x["event_type"] == "input.audio.append" for x in sock.sent)
    finally:
        await client.close()
        await asyncio.wait_for(reader, 1)
    assert sock.cancelled and sock.released and client.ws is None
    client.on_connection_error.assert_not_called()


@pytest.mark.asyncio
async def test_duplex_transcripts_and_async_function_do_not_block_audio(monkeypatch):
    sock = Socket()
    client, api = setup(monkeypatch, sock)
    entered, release = asyncio.Event(), asyncio.Event()

    async def tool(call):
        entered.set()
        await release.wait()
        return ToolResult(call.call_id, call.name, {"remaining": 17})

    client.set_tools([ToolDefinition("timer", "time remaining")])
    client.on_tool_call = AsyncMock(side_effect=tool)
    await client.connect("persona")
    reader = asyncio.create_task(client.handle_messages())
    try:
        assert api.create.await_args.kwargs["tools"][0]["name"] == "timer"
        await client.stream_audio(b"\x00\x10" * 1600)
        sock.caption("user", "draft", "partial", interim=True)
        sock.caption("user", "question", "how long")
        sock.caption("model", "answer", "checking")
        for _ in range(2):
            sock.push("function_call", name="timer", call_id="abc", arguments={})
        await asyncio.wait_for(entered.wait(), 3)
        client.on_input_transcript.assert_awaited_once_with("how long")
        sock.push("output.audio.append", data="AAE=")
        await until(lambda: client.on_audio_delta.await_count)
        assert not [e for e in sock.sent if e["event_type"] == "function_result"]
        release.set()
        await until(lambda: any(e["event_type"] == "function_result" for e in sock.sent))
        assert [e for e in sock.sent if e["event_type"] == "function_result"] == [
            dict(event_type="function_result", call_id="abc", name="timer",
                 is_error=False, result={"remaining": 17})
        ]
        client.on_tool_call.assert_awaited_once()
        client.on_output_transcript.assert_awaited_once()
    finally:
        release.set()
        await client.close()
        await asyncio.wait_for(reader, 1)


@pytest.mark.asyncio
async def test_same_interaction_reconnect_and_local_interrupt(monkeypatch):
    first, second = Socket(), Socket()
    client, api = setup(monkeypatch, first, second)
    await client.connect("a")
    reader = asyncio.create_task(client.handle_messages())
    try:
        first.push("interaction.requires_reconnection")
        await until(lambda: client.ws.socket is second)
        assert first.released and not first.cancelled
        api.create.assert_awaited_once()
        assert [c.args[0] for c in api.connect.call_args_list] == ["one", "one"]
        second.push("output.audio.append", data=base64.b64encode(b"\x00\x01" * 24000).decode())
        await until(lambda: client.on_audio_delta.await_count > 0)
        assert client.on_audio_delta.await_count <= 2
        await client.cancel_response()
        assert not client.ws.queue
        count = client.on_audio_delta.await_count
        second.push("output.audio.append", data="AQI=")
        await asyncio.sleep(.13)
        assert client.on_audio_delta.await_count == count
    finally:
        await client.close()
        await asyncio.wait_for(reader, 1)
    assert second.cancelled and second.released


@pytest.mark.asyncio
async def test_no_promotion_without_ack(monkeypatch):
    socket = Socket(fail=True)
    client, api = setup(monkeypatch, socket)
    with pytest.raises(ConnectionError):
        await client.connect("persona")
    assert client.ws is None and socket.released
    api.create.assert_awaited_once()


@pytest.mark.asyncio
async def test_same_call_after_reconnect_is_not_executed_again(monkeypatch):
    first, second = Socket(), Socket()
    client, api = setup(monkeypatch, first, second)
    client.set_tools([ToolDefinition("timer", "time remaining")])
    client.on_tool_call = AsyncMock(return_value=ToolResult("one", "timer", {"minutes": 10}))
    await client.connect("test")
    loop = asyncio.create_task(client.handle_messages())
    try:
        await client.stream_audio(b"\x00\x11" * 1600)
        first.caption("user", "u", "read timer")
        first.push("function_call", call_id="one", name="timer", arguments={})
        await until(lambda: any(e["event_type"] == "function_result" for e in first.sent))
        first.push("interaction.requires_reconnection")
        await until(lambda: client.ws.socket is second)
        second.push("function_call", call_id="one", name="timer", arguments={})
        second.push("function_call", call_id="missing", name="other", arguments={})
        await until(lambda: any(e["event_type"] == "function_result" for e in second.sent))
        assert [e["call_id"] for e in second.sent if e.get("is_error")] == ["missing"]
        client.on_tool_call.assert_awaited_once()
    finally:
        await client.close()
        await asyncio.wait_for(loop, 1)


@pytest.mark.asyncio
async def test_duplex_cancel_drops_stale_result_without_repeating_tool(monkeypatch):
    sock = Socket()
    client, _ = setup(monkeypatch, sock)
    entered = asyncio.Event()
    retired = asyncio.Event()

    async def tool(call):
        entered.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            retired.set()
            return ToolResult(call.call_id, call.name, {"stale": True})

    client.set_tools([ToolDefinition("timer", "time remaining")])
    client.on_tool_call = tool
    await client.connect("test")
    loop = asyncio.create_task(client.handle_messages())
    try:
        await client.stream_audio(b"\x00\x11" * 1600)
        sock.caption("user", "u", "look up")
        sock.push("function_call", name="timer", call_id="late", arguments={})
        await asyncio.wait_for(entered.wait(), 3)
        await client.cancel_response()
        await asyncio.wait_for(retired.wait(), 1)
        await asyncio.sleep(0)
        assert all(e["event_type"] != "function_result" for e in sock.sent)
    finally:
        await client.close()
        await asyncio.wait_for(loop, 1)


@pytest.mark.asyncio
async def test_interactions_sdk_sends_tool_schema_and_no_history_storage(monkeypatch):
    import httpx2
    import json
    from google import genai

    sent = []

    def handler(request):
        sent.append(json.loads(request.content))
        return httpx2.Response(200, json={"id": "wire", "status": "in_progress"})

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as http:
        sdk = genai.Client(
            api_key="synthetic",
            http_options={"api_version": "v1beta", "httpx_async_client": http},
        )
        sock = Socket()
        monkeypatch.setattr(duplex, "_client", lambda _: sdk)
        monkeypatch.setattr(type(sdk.aio.interactions), "connect", Mock(return_value=sock))
        client = make_client(MODEL, "gemini")
        client.set_tools([ToolDefinition("timer", "read timer")])
        client.on_tool_call = AsyncMock()
        try:
            await client.connect("persona")
            assert len(sent) == 1 and sent[0]["store"] is False
            assert sent[0]["model"] == MODEL
            assert sent[0]["tools"] == [{
                "type": "function", "name": "timer", "description": "read timer",
                "parameters": {"type": "object", "properties": {}},
            }]
        finally:
            await client.close()
