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
    monkeypatch.delenv("NEKO_GEMINI_LIVE_DUPLEX")
    assert _voice_model("gemini", "gemini-3.8-live") == "gemini-live-1"
    monkeypatch.delenv("NEKO_GEMINI_LIVE_1")
    assert _voice_model("gemini", "gemini-3.8-live") == "gemini-3.8-live"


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
        first.items.put_nowait(None)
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
async def test_duplex_first_result_after_same_interaction_reattach(monkeypatch):
    first, second = Socket(), Socket()
    client, api = setup(monkeypatch, first, second)
    saved, release = asyncio.Event(), asyncio.Event()

    async def save(call):
        saved.set()
        await release.wait()
        return ToolResult(call.call_id, call.name, {"saved": True})

    client.set_tools([ToolDefinition("save", "save a document")])
    client.on_tool_call = AsyncMock(side_effect=save)
    await client.connect("test")
    loop = asyncio.create_task(client.handle_messages())
    try:
        await client.stream_audio(b"\x00\x11" * 1600)
        first.caption("user", "u", "save")
        first.push("function_call", call_id="original", name="save", arguments={})
        await asyncio.wait_for(saved.wait(), 3)
        await client.cancel_for_audio_takeover()
        first.push("interaction.requires_reconnection")
        first.items.put_nowait(None)
        await until(lambda: client.ws.socket is second)
        release.set()
        await until(lambda: any(e["event_type"] == "function_result" for e in second.sent))
        api.create.assert_awaited_once()
        assert [c.args[0] for c in api.connect.call_args_list] == ["one", "one"]
        client.on_tool_call.assert_awaited_once()
        assert not any(e["event_type"] == "function_result" for e in first.sent)
        assert [e for e in second.sent if e["event_type"] == "function_result"] == [{
            "event_type": "function_result", "name": "save", "call_id": "original",
            "result": {"saved": True}, "is_error": False,
        }]
        assert client.ws.dialogue.muted
    finally:
        release.set()
        await client.close()
        await asyncio.wait_for(loop, 1)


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
        first.items.put_nowait(None)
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
            raise AssertionError("unreachable without cancellation")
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


@pytest.mark.asyncio
@pytest.mark.parametrize("retired", [False, True])
async def test_duplex_input_admission_timeout(monkeypatch, retired):
    sock = Socket()
    client, _ = setup(monkeypatch, sock)
    client.on_tool_call = AsyncMock()
    client.set_tools([ToolDefinition("timer", "minutes")])
    await client.connect("test")
    live = client.ws

    async def timeout():
        if retired:
            live.interrupt()
        raise TimeoutError

    try:
        live.dialogue.transcript({"delta": "read", "start_ms": 10, "end_ms": 20}, user=True)
        monkeypatch.setattr(live.dialogue.input_ready, "wait", timeout)
        owner = client._capture_tool_task_owner(live)
        await live._answer_tool(owner, "a", "timer", {})
        client.on_tool_call.assert_not_called()
        if retired:
            assert not sock.sent
        else:
            assert len(sock.sent) == 1
            assert sock.sent[0]["is_error"] and sock.sent[0]["call_id"] == "a"
            assert sock.sent[0]["result"]["retry"] is False
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["language", "new_param", "different_handler", "removed", "plugin", "limit"])
async def test_duplex_tool_contract_and_error_receipt(monkeypatch, case):
    from main_logic.core.tool_calling import ToolCallingMixin

    sock = Socket()
    client, _ = setup(monkeypatch, sock)
    host = ToolCallingMixin()

    def definition(lang):
        return ToolDefinition(
            "recall_memory", lang,
            {"type": "object", "properties": {"query": {"type": "string", "description": lang}}},
            handler=host._handle_recall_memory_call, metadata={"source": "builtin"},
        )

    client.set_tools([definition("English")])
    client.on_tool_call = AsyncMock(return_value=ToolResult("id", "recall_memory", "ok"))
    await client.connect("test")
    live = client.ws
    try:
        live.dialogue.transcript({"delta": "query", "start_ms": 10, "end_ms": 20}, user=True)
        await live.dialogue.commit_input()
        updated = definition("中文")
        if case == "new_param":
            updated.parameters["properties"]["query"]["type"] = "integer"
        elif case == "different_handler":
            updated.handler = ToolCallingMixin()._handle_recall_memory_call
        elif case == "plugin":
            updated.metadata["source"] = "plugin:other"
        if case == "limit":
            import time
            client._recent_tool_call_times = [time.time()] * 4
        else:
            client.set_tools([] if case == "removed" else [updated])
        await live._answer_tool(client._capture_tool_task_owner(live), "id", "recall_memory", {"query": "fact"})
        assert len(sock.sent) == 1
        receipt = sock.sent[0]
        assert receipt["is_error"] == (case != "language")
        if case == "language":
            client.on_tool_call.assert_awaited_once()
            assert receipt["result"] == {"value": "ok"}
        else:
            client.on_tool_call.assert_not_called()
            if case == "limit":
                assert receipt["result"]["stop"] and receipt["result"]["warning"]
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_duplex_silence_advances_media_without_audible_output(monkeypatch):
    client, _ = setup(monkeypatch, Socket())
    await client.connect("test")
    live = client.ws
    now = 0.0
    live.dialogue.clock = lambda: now
    try:
        live._buffer(base64.b64encode(b"\x01\x00" * 2400))
        await live._pump()
        live.dialogue.transcript({"delta": "ready", "start_ms": 0, "end_ms": 100}, user=True)
        live._buffer(base64.b64encode(bytes(8 * 4800)))
        now = live.dialogue.QUIET_S + 0.01
        await live._pump()
        client.on_input_transcript.assert_awaited_once_with("ready")
        assert live.dialogue.timeline.output_samples == 9 * 2400
        assert not live.queue and live.queued_bytes == 0
        client.on_audio_delta.assert_awaited_once()
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_stop_blocks_late_duplex_tools_until_a_new_interaction(monkeypatch):
    first, resumed, fresh = Socket(), Socket(), Socket()
    client, api = setup(monkeypatch, first, resumed, fresh)
    api.create.side_effect = [SimpleNamespace(id="original"), SimpleNamespace(id="new")]
    client.set_tools([ToolDefinition("timer", "update timer")])
    client.on_tool_call = AsyncMock(return_value=ToolResult("new", "timer", {"ok": True}))
    await client.connect("test")
    try:
        await client.cancel_response()
        live = client.ws
        await live._reconnect()
        live.dialogue.transcript({"delta": "new chat", "start_ms": 10, "end_ms": 20}, user=True)
        await live.dialogue.commit_input()
        client.on_input_transcript.assert_awaited_once_with("new chat")
        await live._answer_tool(client._capture_tool_task_owner(live), "late", "timer", {})
        client.on_tool_call.assert_not_called()
        assert resumed.sent[0]["is_error"] and resumed.sent[0]["result"]["retry"] is False
        api.create.assert_awaited_once()
        await client.close()
        await client.connect("test")
        live = client.ws
        live.dialogue.transcript({"delta": "set timer", "start_ms": 10, "end_ms": 20}, user=True)
        await live.dialogue.commit_input()
        await live._answer_tool(client._capture_tool_task_owner(live), "new", "timer", {})
        client.on_tool_call.assert_awaited_once()
        assert fresh.sent[0]["is_error"] is False
        assert [c.args[0] for c in api.connect.call_args_list] == ["original", "original", "new"]
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_duplex_gap_upload_keeps_two_ingress_sources_separate(monkeypatch):
    sock = Socket()
    client, _ = setup(monkeypatch, sock)
    await client.connect("test")
    conn = client.ws
    adapter = client._realtime_transport()
    try:
        async def speech(seq, route):
            assert await adapter.send_audio_pcm16(
                client, b"\x01\x20" * 1600, handoff_input_sequence=seq,
                ingress_route_identity=route, require_output_commit=True,
            )

        await speech(1, "first")
        timeline = conn.dialogue.timeline
        assert timeline.claim_route(timeline.spans[-1], "first", start_ms=0, end_ms=100) == (True, "first")
        for _ in range(10):
            conn.last_frame = 0
            assert await conn.upload(duplex._ZERO, silence=True)
        assert client._voice_handoff_loud_end_sample == 1600
        await speech(2, "second")
        assert client._voice_handoff_audio_samples == 19200
        assert len(timeline.spans) == 2
        assert timeline.claim_route(timeline.spans[-1], "second", start_ms=1100, end_ms=1200) == (True, "second")
    finally:
        await client.close()


@pytest.mark.parametrize("shared_clock", [True, False])
def test_arrival_times_cannot_prove_a_caption_is_from_the_new_source(shared_clock):
    from main_logic.omni_realtime_client._live_timeline import SpeechTimeline

    timeline = SpeechTimeline(0.8)
    timeline.shared_media_clock = shared_clock
    timeline.sent(0, 100, 1, None)
    timeline.sent(2000, 4400, 2, ("game", "1", "a"))
    claimed = timeline.claim_route(timeline.spans[-1], ..., start_ms=2100, end_ms=4300)
    assert claimed == ((True, ("game", "1", "a")) if shared_clock else (False, None))


@pytest.mark.asyncio
@pytest.mark.parametrize("split", [True, False])
async def test_duplex_preserves_intervening_pause_without_playing_silence(monkeypatch, split):
    client, _ = setup(monkeypatch, Socket())
    await client.connect("test")
    conn = client.ws
    now = 10.0
    conn.dialogue.clock = lambda: now
    try:
        speech = b"\x01\x02" * 2400
        parts = [speech, bytes(48000), speech]
        for packet in parts if split else [b"".join(parts)]:
            conn._buffer(base64.b64encode(packet))
        await conn._pump()
        now += 0.75
        await conn._pump()
        client.on_audio_delta.assert_awaited_once_with(speech)
        now += 0.36
        await conn._pump()
        assert [call.args[0] for call in client.on_audio_delta.await_args_list] == [speech, speech]
        assert not conn.queue and not conn.queued_bytes
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_duplex_archive_is_independent_of_prewarming(monkeypatch):
    from main_logic.core import turn
    from main_logic.core.reply_turn import ReplyTurnCoordinator

    monkeypatch.setattr(turn, "SESSION_TURN_THRESHOLD", 3)
    host = SimpleNamespace(
        session=SimpleNamespace(_is_gemini_duplex=True), lanlan_name="Demo",
        is_hot_swap_imminent=False, is_preparing_new_session=False,
        sync_message_queue=Mock(), pending_agent_callbacks=[], pending_extra_replies=["pending"],
        _trigger_immediate_preparation_for_extra=AsyncMock(), pending_session_warmed_up_event=None,
        message_cache_for_new_session=[], _memory_summary_boundary_id=None,
    )
    coordinator = ReplyTurnCoordinator(host)
    for turn_number in (2, 3, 4, 6):
        host._session_turn_count = turn_number
        await coordinator._finalize_turn_after_emit()
        assert not host.is_preparing_new_session
    host._trigger_immediate_preparation_for_extra.assert_not_awaited()
    assert host.sync_message_queue.put.call_count == 2
    for call in host.sync_message_queue.put.call_args_list:
        assert call.args[0] == {"type": "system", "data": "renew session"}
    assert host._memory_summary_boundary_id is None


@pytest.mark.asyncio
@pytest.mark.parametrize("slot,toggle", [(True, False), (False, True), (False, False)])
async def test_duplex_incompatible_asr_rejects_start_without_tripping_circuit(monkeypatch, slot, toggle):
    from tests.unit.session_handoff_harness import make_full_manager, drain_manager

    manager, created, clients = await make_full_manager(monkeypatch)
    from main_logic.core import lifecycle

    monkeypatch.setattr(lifecycle.OmniRealtimeClient, "_is_gemini_duplex", True, raising=False)
    manager._config_manager.core["CORE_API_TYPE"] = "gemini"
    manager._config_manager.model.update(model=MODEL, api_type="gemini")
    manager._read_asr_config = lambda: SimpleNamespace(slot_may_override=slot)
    manager.send_status = AsyncMock()
    ws = manager.websocket
    starting = asyncio.create_task(manager.start_session(
        ws, input_mode="audio", request_id="duplex", handshake_override=toggle,
    ))
    try:
        client = await asyncio.wait_for(created.get(), 3)
        client.allow_connect.set()
        await asyncio.wait_for(starting, 3)
        frames = [msg["type"] for msg in ws.messages if msg.get("type") in ("session_started", "session_failed")]
        if slot or toggle:
            assert frames == ["session_failed"]
            assert not client.connect_entered.is_set()
            assert any("GEMINI_DUPLEX_NATIVE_ASR_REQUIRED" in str(call) for call in manager.send_status.await_args_list)
            assert manager.session_start_failure_count == 0 and not manager._session_start_circuit_open
            await asyncio.wait_for(client.closed.wait(), 3)
        else:
            assert frames == ["session_started"] and manager._asr_route_mode == "native"
            assert manager._start_operation.native_audio_only is True
            assert manager._connection_record(client).operation is manager._start_operation
    finally:
        await drain_manager(manager, clients, starting)


@pytest.mark.asyncio
async def test_duplex_rejected_dedupe_route_never_emits_ready():
    from tests.unit.test_session_start_guard import _make_deduping_manager, _run_dedupe_start

    manager = _make_deduping_manager(route_mode="blocked")
    manager._start_independent_asr_if_enabled = AsyncMock(return_value=False)
    manager.send_session_started = AsyncMock()
    manager.send_session_failed = AsyncMock()
    await _run_dedupe_start(manager, request_id="duplicate")
    manager.send_session_started.assert_not_awaited()
    manager.send_session_failed.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("accepted", [True, False])
async def test_duplex_tool_waits_during_host_admission(monkeypatch, accepted):
    sock = Socket()
    client, _ = setup(monkeypatch, sock)
    client.set_tools([ToolDefinition("timer", "time")])
    client.on_tool_call = AsyncMock(return_value=ToolResult("one", "timer", {"minutes": 4}))
    await client.connect("test")
    conn = client.ws
    dialogue = conn.dialogue
    entered, release = asyncio.Event(), asyncio.Event()

    async def admit(text):
        entered.set()
        await release.wait()
        return accepted

    if not accepted:
        dialogue.transcript({"delta": "previous", "start_ms": 0, "end_ms": 10}, user=True)
        await dialogue.commit_input()
    client.on_input_transcript = admit
    dialogue.transcript({"delta": "current", "start_ms": 30, "end_ms": 40}, user=True)
    admission = asyncio.create_task(dialogue.commit_input())
    try:
        await asyncio.wait_for(entered.wait(), 1)
        conn._function_call(SimpleNamespace(call_id="one", name="timer", arguments={}))
        await asyncio.sleep(0)
        assert not sock.sent and not client.on_tool_call.called
        release.set()
        await admission
        await until(lambda: sock.sent)
        assert sock.sent[0]["is_error"] is not accepted
        assert client.on_tool_call.await_count == int(accepted)
    finally:
        release.set()
        await admission
        await client.close()


@pytest.mark.asyncio
async def test_duplex_server_interruption_keeps_user_and_discards_old_playback(monkeypatch):
    sock = Socket()
    client, _ = setup(monkeypatch, sock)
    await client.connect("test")
    conn = client.ws
    loop = asyncio.create_task(conn._events())
    try:
        sock.push("output.audio.append", data=base64.b64encode(b"\x01\x00" * 24000))
        await until(lambda: client.on_audio_delta.called)
        sock.caption("user", "u", "new question")
        sock.caption("model", "a", "old response")
        sock.push("output.interrupted")
        sock.push("output.audio.append", data=base64.b64encode(b"\x02\x00" * 2400))
        await until(lambda: client.on_audio_delta.await_args.args[0].startswith(b"\x02"))
        assert not conn.dialogue.muted and not conn.tools_paused
        assert not conn.dialogue.assistant.parts and not conn.queue and not conn.queued_bytes
        assert conn.dialogue.user.text() == "new question"
        assert client.on_audio_delta.await_count <= 3
    finally:
        loop.cancel()
        await asyncio.gather(loop, return_exceptions=True)
        await client.close()


@pytest.mark.asyncio
async def test_duplex_different_clock_origins_and_muted_output(monkeypatch):
    client, _ = setup(monkeypatch, Socket())
    await client.connect("test")
    conn = client.ws
    now = 0.0
    conn.dialogue.clock = lambda: now
    try:
        await client.stream_audio(bytes(64000))
        assert client._voice_handoff_audio_samples >= 32000
        conn._buffer(base64.b64encode(bytes(4800)))
        conn._transcript("output.transcript.start", SimpleNamespace(transcript_id="u", source="user"))
        conn._transcript("output.transcript.delta", SimpleNamespace(transcript_id="u", text="ready"))
        conn._buffer(base64.b64encode(bytes(4800 * 8)))
        now = conn.dialogue.QUIET_S + .01
        await conn._pump()
        client.on_input_transcript.assert_awaited_once_with("ready")
        conn.interrupt()
        conn._buffer(base64.b64encode(b"\x02\x00" * 2400))
        assert conn.dialogue.timeline.output_samples == 24000
        assert not conn.queue and not client.on_audio_delta.called
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("sent", [True, False])
async def test_duplex_task_outcome_avoids_speech_rotation_and_retry(monkeypatch, sent):
    from tests.unit.test_proactive_sm_integration import _make_mgr

    client, _ = setup(monkeypatch, Socket())
    await client.connect("test")
    manager = _make_mgr(session=client)
    manager._schedule_proactive_retry = Mock()
    manager.commit_task_outcome = AsyncMock(return_value=sent)
    client.on_sid_rotate = AsyncMock()
    item = {"status": "completed", "summary": "done", "_callback_delivery_id": "task"}
    item["_task_outcome_block"] = {"type": "task_outcome"}
    manager.enqueue_agent_callback(item)
    assert [extra["_callback_delivery_id"] for extra in manager.pending_extra_replies] == ["task"]
    try:
        await manager.trigger_agent_callbacks()
        client.on_sid_rotate.assert_not_awaited()
        manager._schedule_proactive_retry.assert_not_called()
        manager.commit_task_outcome.assert_awaited_once()
        assert manager.commit_task_outcome.await_args.kwargs["mode"] == "standalone"
        assert bool(item.get("_task_outcome_committed")) is sent
        assert ("task" in manager._pending_task_outcome_commits) is not sent
        assert not manager.pending_agent_callbacks
        assert not manager.pending_extra_replies
        with pytest.raises(NotImplementedError):
            await client.inject_text_and_request_response("unsupported")
    finally:
        await client.close()

@pytest.mark.asyncio
async def test_duplex_leftover_prewarm_is_reset_without_creating_a_session(monkeypatch):
    from main_logic.core.lifecycle import LifecycleMixin

    host = SimpleNamespace(
        session=SimpleNamespace(_is_gemini_duplex=True),
        background_preparation_task=asyncio.current_task(),
        _reset_preparation_state=AsyncMock(),
    )
    await LifecycleMixin._background_prepare_pending_session(host)
    host._reset_preparation_state.assert_awaited_once_with(clear_main_cache=True)


@pytest.mark.asyncio
async def test_duplex_bounds_voiced_backlog_and_ignores_trailing_silence(monkeypatch):
    client, _ = setup(monkeypatch, Socket())
    await client.connect("test")
    conn = client.ws
    try:
        conn._buffer(base64.b64encode(b"\x00\x10" * 24000 * 8))
        conn._buffer(base64.b64encode(bytes(duplex._MAX_QUEUED)))
        assert conn.queued_bytes == 8 * 48000
        with pytest.raises(ValueError, match="playback backlog"):
            conn._buffer(base64.b64encode(b"\x00\x10" * 24000 * 23))
        conn.interrupt()
        assert not conn.queue and not conn.gap_bytes and not conn.queued_bytes
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_duplex_pause_keeps_output_open_while_admitting_input(monkeypatch):
    client, _ = setup(monkeypatch, Socket())
    client.on_audio_done = AsyncMock()
    client.on_response_done = AsyncMock()
    await client.connect("test")
    conn = client.ws
    now = 10.0
    conn.dialogue.clock = lambda: now
    try:
        speech = b"\x01\x02" * 2400
        conn._buffer(base64.b64encode(speech))
        await conn._pump()
        conn.dialogue.transcript({"delta": "okay", "start_ms": 0, "end_ms": 0}, user=True)
        conn._buffer(base64.b64encode(bytes(4 * 48000) + speech))
        now += 3.5
        delay = await conn._pump()
        client.on_input_transcript.assert_awaited_once_with("okay")
        client.on_audio_done.assert_not_awaited()
        client.on_response_done.assert_not_awaited()
        assert client.live_reply_pending(stalled=False)
        assert delay == pytest.approx(.6)
        now += .61
        await conn._pump()
        assert client.on_audio_delta.await_count == 2
        now += 1
        await conn._pump()
        client.on_audio_done.assert_awaited_once()
        client.on_response_done.assert_awaited_once()
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["mirror", "takeover", "after_stop"])
async def test_duplex_temporary_audio_handoff_does_not_change_tool_policy(monkeypatch, mode):
    from main_logic.core.turn import TurnMixin
    from tests.unit.test_core_game_route_memory_contract import _make_manager
    from tests.unit.test_interrupt_mirror_speech import _spy

    socket = Socket()
    client, _ = setup(monkeypatch, socket)
    client.set_tools([ToolDefinition("timer", "time")])
    client.on_tool_call = AsyncMock(return_value=ToolResult("call", "timer", {"remaining": 4}))
    await client.connect("test")
    manager = _make_manager()
    _spy(manager, realtime=False)
    manager.session = client
    conn = client.ws
    try:
        if mode == "after_stop":
            await client.cancel_response()
        conn._buffer(base64.b64encode(b"\x01\x02" * 2400))
        if mode == "takeover":
            manager._takeover_active = True
            await TurnMixin.interrupt_ordinary_speech_for_takeover(manager)
        else:
            await TurnMixin.interrupt_mirror_speech(manager)
        assert not conn.queue
        assert conn.dialogue.muted
        conn.dialogue.transcript({"delta": "timer", "start_ms": 0, "end_ms": 10}, user=True)
        await conn.dialogue.commit_input()
        await conn._answer_tool(client._capture_tool_task_owner(conn), "call", "timer", {})
        assert conn.tools_paused is (mode == "after_stop")
        assert socket.sent[-1]["is_error"] is (mode == "after_stop")
        assert client.on_tool_call.await_count == int(mode != "after_stop")
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("failed", [False, True])
async def test_duplex_structured_result_survives_unsupported_image(monkeypatch, failed):
    from main_logic.tool_calling import ToolImage

    socket = Socket()
    client, _ = setup(monkeypatch, socket)
    client.set_tools([ToolDefinition("save", "save a document")])
    output = {"saved": not failed, "document": "draft"}
    client.on_tool_call = AsyncMock(return_value=ToolResult(
        "call", "save", output, is_error=failed, images=[ToolImage("omitted")],
    ))
    await client.connect("test")
    conn = client.ws
    try:
        conn.dialogue.transcript({"delta": "save", "start_ms": 0, "end_ms": 10}, user=True)
        await conn.dialogue.commit_input()
        await conn._answer_tool(client._capture_tool_task_owner(conn), "call", "save", {})
        assert socket.sent == [{
            "event_type": "function_result", "name": "save", "call_id": "call",
            "result": output, "is_error": failed,
        }]
        client.on_tool_call.assert_awaited_once()
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("late,takeover", [(False, False), (True, False), (False, True), (True, True)])
async def test_duplex_asr_conflict_follows_original_voice_owner(monkeypatch, late, takeover):
    from main_logic.core import lifecycle
    from tests.unit.session_handoff_harness import ConnectedSocket, drain_manager, make_full_manager

    manager, created, clients = await make_full_manager(monkeypatch)
    monkeypatch.setattr(lifecycle.OmniRealtimeClient, "_is_gemini_duplex", True, raising=False)
    manager._config_manager.core["CORE_API_TYPE"] = "gemini"
    manager._config_manager.model.update(model=MODEL, api_type="gemini")
    owner, display, replacement = manager.websocket, ConnectedSocket(), ConnectedSocket()
    manager._voice_input_websocket = owner
    manager._voice_lease_connection_id = "owner"
    configs = iter([not late, True])
    manager._read_asr_config = lambda: SimpleNamespace(slot_may_override=next(configs))
    send_status = manager.send_status

    async def switch_display(message, **kwargs):
        if "GEMINI_DUPLEX_NATIVE_ASR_REQUIRED" in message:
            manager.websocket = display
            sent = await send_status(message, **kwargs)
            if takeover:
                manager._voice_input_websocket = replacement
                manager._voice_lease_connection_id = "replacement"
                manager._voice_lease_generation += 1
            return sent
        return await send_status(message, **kwargs)

    manager.send_status = switch_display
    starting = asyncio.create_task(manager.start_session(
        owner, input_mode="audio", request_id="duplex", handshake_override=False,
    ))

    def reasons(socket):
        return [m for m in socket.messages if "GEMINI_DUPLEX_NATIVE_ASR_REQUIRED" in m.get("message", "")]

    try:
        client = await asyncio.wait_for(created.get(), 3)
        client.allow_connect.set()
        await asyncio.wait_for(starting, 3)
        assert client.connect_entered.is_set() is late
        assert len(reasons(display)) == 1
        assert len(reasons(owner)) == int(not takeover)
        assert not reasons(replacement)
        assert any(m.get("type") == "session_failed" for m in owner.messages)
        assert not any(m.get("type") == "session_started" for m in owner.messages)
    finally:
        await drain_manager(manager, clients, starting)


@pytest.mark.asyncio
async def test_duplex_stale_start_does_not_forward_config_status_to_recorder():
    from main_logic.core.asr_pipeline import notify_duplex_asr_conflict
    from main_logic.core.asr_audio_ingress import _send_voice_control_status

    operation = SimpleNamespace(valid=True)
    host = SimpleNamespace(
        _start_operation=operation, _voice_lease_connection_id="owner", _voice_lease_generation=1,
        _voice_owner_socket=Mock(return_value=object()), _send_to_voice_owner=AsyncMock(),
    )

    async def display(message):
        operation.valid = False
        return True

    host.send_status = display
    host._send_voice_control_status = _send_voice_control_status.__get__(host)
    await notify_duplex_asr_conflict(host, still_current=lambda: True)
    host._send_to_voice_owner.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("case", [
    "takeover", "expired", "removed", "replaced", "unknown", "new_turn", "stop", "disconnect",
])
async def test_duplex_receipt_at_handoff(monkeypatch, case):
    """Change playback or registration after execution but before the socket write."""
    socket = Socket()
    client, _ = setup(monkeypatch, socket)
    finished = asyncio.Event()
    saved = {"saved": True, "document": "draft"}

    async def save(call):
        finished.set()
        if case == "unknown":
            from main_logic.role_runtime.plugin_call import unavailable
            return unavailable(call, attempted=True)
        return ToolResult(call.call_id, call.name, saved, expires_with_reply=case == "expired")

    client.set_tools([ToolDefinition("save", "save a document")])
    client.on_tool_call = AsyncMock(side_effect=save)
    await client.connect("test")
    conn = client.ws
    event = SimpleNamespace(call_id="original", name="save", arguments={})
    try:
        conn.dialogue.transcript({"delta": "save", "start_ms": 0, "end_ms": 10}, user=True)
        await conn.dialogue.commit_input()
        async with conn.send_lock:
            conn._function_call(event)
            await asyncio.wait_for(finished.wait(), 1)
            tasks = tuple(client._tool_tasks)
            if case == "replaced":
                client.set_tools([ToolDefinition("save", "new implementation")])
            elif case in ("removed", "unknown"):
                client.set_tools([])
            else:
                await client.cancel_for_audio_takeover()
                if case == "new_turn":
                    conn.dialogue.transcript({"delta": "next", "start_ms": 30, "end_ms": 40}, user=True)
                elif case == "stop":
                    await client.cancel_response()
                elif case == "disconnect":
                    conn.closing = True
        await asyncio.gather(*tasks, return_exceptions=True)
        conn._function_call(event)
        await asyncio.sleep(0)
        client.on_tool_call.assert_awaited_once()
        if case in ("new_turn", "stop", "disconnect"):
            assert not socket.sent
            return
        assert len(socket.sent) == 1
        receipt = socket.sent[0]
        assert receipt["call_id"] == event.call_id
        assert receipt["is_error"] is (case == "unknown")
        if case == "takeover":
            assert conn.dialogue.muted and client._live_result_grace is None
            assert receipt["result"] == saved
        elif case == "unknown":
            assert receipt["result"] == {"error": "plugin_outcome_unknown", "retry": False}
        else:
            assert receipt["result"] == {"status": "tool_returned", "result_withheld": True, "retry": False}
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("plugin", [False, True], ids=["query", "plugin"])
@pytest.mark.parametrize("changed", [False, True], ids=["current", "game_input"])
async def test_duplex_rechecks_role_result_after_waiting_for_socket(monkeypatch, plugin, changed):
    from config.prompts.prompts_task_tools import QUERY_TOOL_NAME
    from main_logic.role_runtime import action_confirm
    from main_logic.role_runtime.runtime import get_runtime
    from tests.unit.test_role_native_query_input import _game_message
    from tests.unit.test_role_query_voice_order import _voice_query_manager

    socket = Socket()
    client, _ = setup(monkeypatch, socket)
    manager = _voice_query_manager(monkeypatch, asyncio.Event(), asyncio.Event(), "1" if plugin else None)
    manager.session = client
    owner = get_runtime(manager)
    if plugin:
        monkeypatch.setattr(action_confirm, "is_remote_backend_deployment", lambda: False)
        manager.websocket = AsyncMock(_neko_action_scope="scope")
        name, args, result = "weather", {}, {"weather": "SUNNY"}
        execute = AsyncMock(return_value=result)
        manager.tool_registry.register(ToolDefinition(
            name, "Weather", handler=execute, metadata={"source": "plugin:fixture"},
        ))
    else:
        name, args, result = QUERY_TOOL_NAME, {"question": "task status", "id": "B"}, {"value": "progress"}
        execute = manager._post_to_task_system = AsyncMock(return_value=({"text": "progress"}, True))
    client.set_tools([manager.tool_registry.get(name)])
    client.on_tool_call = manager._make_tool_call_handler(client)
    await client.connect("test")
    conn = client.ws
    writable = conn._writable

    async def wait_for_socket():
        # The tool is done, but direct game input can still supersede its result
        # without changing the voice connection or starting another voice turn.
        execute.assert_awaited_once()
        await _game_message(monkeypatch, manager, {"data": "Let's play!"} if changed else None)
        return await writable()

    monkeypatch.setattr(conn, "_writable", wait_for_socket)
    try:
        conn.dialogue.transcript({"delta": "check", "start_ms": 0, "end_ms": 10}, user=True)
        await conn.dialogue.commit_input()
        event = SimpleNamespace(name=name, call_id="original", arguments=args)
        conn._function_call(event)
        tasks = tuple(client._tool_tasks)
        if plugin:
            await until(lambda: manager.websocket.send_json.await_count or not client._tool_tasks)
            execute.assert_not_called()
            card = manager.websocket.send_json.await_args.args[0]
            assert await action_confirm.answer(
                card["task_id"], {"question_id": card["question_id"], "choice": "yes"},
                {"Lan": manager}, action_scope="scope",
            ) == "applied"
        await asyncio.wait_for(asyncio.gather(*tasks), 2)
        conn._function_call(event)
        await asyncio.sleep(0)
        execute.assert_awaited_once()
        if changed:
            result = {"error": "plugin_outcome_unknown" if plugin else "task_query_unavailable", "retry": False}
        assert socket.sent == [{
            "event_type": "function_result", "name": name, "call_id": "original",
            "result": result, "is_error": changed,
        }]
    finally:
        await client.close()
        await owner.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["admission", "dispatch"])
async def test_duplex_handoff_before_execution_blocks_action(monkeypatch, stage):
    from main_logic.tool_calling import ToolRegistry

    socket = Socket()
    client, _ = setup(monkeypatch, socket)
    save = Mock(return_value={"saved": True})
    definition = ToolDefinition("save", "save a document", handler=save)
    registry = ToolRegistry()
    registry.register(definition)
    client.set_tools([definition])
    entered, release = asyncio.Event(), asyncio.Event()

    async def dispatch(call):
        entered.set()
        await release.wait()
        return await registry.execute(call)

    client.on_tool_call = dispatch
    await client.connect("test")
    conn = client.ws
    try:
        conn.dialogue.transcript({"delta": "save", "start_ms": 0, "end_ms": 10}, user=True)
        if stage == "dispatch":
            await conn.dialogue.commit_input()
        conn._function_call(SimpleNamespace(call_id="queued", name="save", arguments={}))
        if stage == "dispatch":
            await asyncio.wait_for(entered.wait(), 1)
        else:
            await asyncio.sleep(0)
        await client.cancel_for_audio_takeover()
        release.set()
        await asyncio.wait_for(until(lambda: socket.sent), 1)
        assert not conn.dialogue.input_ready.is_set()
        assert socket.sent[0]["is_error"] and socket.sent[0]["result"]["retry"] is False
        assert entered.is_set() is (stage == "dispatch")
        save.assert_not_called()
    finally:
        release.set()
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["early", "late", "late_event", "duplex", "duplex_event", "regular"])
async def test_duplex_music_on_start(monkeypatch, mode):
    from main_logic.core import lifecycle
    from main_logic.music_playback import handle_music_playback_state
    from tests.unit.session_handoff_harness import make_full_manager, drain_manager
    from tests.unit.test_music_listening_context import _receipt

    manager, created, clients = await make_full_manager(monkeypatch)
    monkeypatch.setattr(lifecycle.OmniRealtimeClient, "_is_gemini_duplex", mode != "regular", raising=False)
    manager._config_manager.core["CORE_API_TYPE"] = "gemini"
    manager._config_manager.model.update(model=MODEL if mode != "regular" else "gemini-3.8-live", api_type="gemini")
    manager._toolkit_is_builtin = lambda: True
    manager.send_status = AsyncMock()
    late = mode in {"late", "late_event"}
    reads = iter((mode == "early", late))
    manager._read_asr_config = lambda: SimpleNamespace(slot_may_override=next(reads, False))
    assert handle_music_playback_state(manager, _receipt(name="Track A"))
    assert not manager.pending_agent_callbacks
    if mode in {"late_event", "duplex_event"}:
        from main_logic import omni_realtime_client

        activate = manager._start_independent_asr_if_enabled

        async def report_during_activation(*args, **kwargs):
            # Music routing imports the client type at event time.
            with monkeypatch.context() as patch:
                patch.setattr(omni_realtime_client, "OmniRealtimeClient", lifecycle.OmniRealtimeClient)
                assert handle_music_playback_state(manager, _receipt(
                    name="Track C", playback_id="pb-live", started_at=1005.0,
                ))
            return await activate(*args, **kwargs)

        manager._start_independent_asr_if_enabled = report_during_activation
    ws = manager.websocket
    starting = asyncio.create_task(manager.start_session(
        ws, input_mode="audio", request_id="music-start", handshake_override=False,
    ))
    try:
        client = await asyncio.wait_for(created.get(), 3)
        if mode != "early":
            await asyncio.wait_for(client.connect_entered.wait(), 3)
            if mode == "regular":
                assert "Track A" in manager.pending_agent_callbacks[0]["detail"]
            elif mode == "duplex":
                assert handle_music_playback_state(manager, _receipt(
                    name="Track B", playback_id="pb-2", started_at=1010.0,
                ))
        client.allow_connect.set()
        await asyncio.wait_for(starting, 3)
        if mode == "early" or late:
            await asyncio.wait_for(client.closed.wait(), 3)
            assert client.connect_entered.is_set() is late
            assert any(msg.get("type") == "session_failed" for msg in ws.messages)
            assert not any(msg.get("type") == "session_started" for msg in ws.messages)
            assert handle_music_playback_state(manager, _receipt(
                name="Track B", playback_id="pb-2", started_at=1010.0,
            ))
            assert manager._music_confirmed_state["name"] == "Track B"
            prompt = manager.drain_agent_callbacks_for_llm()
            assert "Track A" not in prompt and "Track C" not in prompt
        else:
            assert any(msg.get("type") == "session_started" for msg in ws.messages)
            music = [cb for cb in manager.pending_agent_callbacks if cb.get("channel") == "music_playback"]
            assert len(music) == 1
            track = {"regular": "Track A", "duplex": "Track B", "duplex_event": "Track C"}[mode]
            assert track in music[0]["detail"]
            if mode == "duplex":
                assert not await manager.trigger_agent_callbacks()
                assert music[0] in manager.pending_agent_callbacks
                await manager.end_session(by_server=True)
                assert track in manager.drain_agent_callbacks_for_llm()
                assert not manager.drain_agent_callbacks_for_llm()
    finally:
        await drain_manager(manager, clients, starting)


@pytest.mark.asyncio
@pytest.mark.parametrize("card,withdraw", [(False, False), (True, False), (False, True)])
async def test_duplex_defers_notice_until_supported_delivery(monkeypatch, card, withdraw):
    from main_logic.core.proactive import DELIVERY_ACK_FUTURE_KEY, DELIVERY_RETRACTED_KEY
    from tests.unit.test_proactive_sm_integration import _make_mgr

    client, _ = setup(monkeypatch, Socket())
    await client.connect("test")
    manager = _make_mgr(session=client)
    manager._schedule_proactive_retry = Mock()
    manager._acommit_callbacks_task_outcomes = AsyncMock()
    ack = asyncio.get_running_loop().create_future()
    notice = {"summary": "parcel ready", "_callback_delivery_id": "notice", DELIVERY_ACK_FUTURE_KEY: ack}
    task = {"summary": "saved", "_callback_delivery_id": "task", "_task_outcome_block": {"type": "task_outcome"}}
    manager.enqueue_agent_callback(notice)
    if card:
        manager.enqueue_agent_callback(task)
    try:
        assert not await manager.trigger_agent_callbacks()
        assert manager.pending_agent_callbacks == [notice]
        assert [extra["_callback_delivery_id"] for extra in manager.pending_extra_replies] == ["notice"]
        assert not ack.done()
        assert not await manager.trigger_agent_callbacks()
        manager._schedule_proactive_retry.assert_not_called()
        if card:
            manager._acommit_callbacks_task_outcomes.assert_awaited_once()
            assert manager._acommit_callbacks_task_outcomes.await_args.args[0] == [task]
        else:
            manager._acommit_callbacks_task_outcomes.assert_not_called()
        if withdraw:
            notice[DELIVERY_RETRACTED_KEY] = True
        manager.session = None
        prompt = manager.drain_agent_callbacks_for_llm()
        assert ("parcel ready" in prompt) is not withdraw
        assert ack.result() is not withdraw
        assert not manager.pending_extra_replies
        assert not manager.drain_agent_callbacks_for_llm()
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("accepted", [True, False])
async def test_duplex_slow_admission_keeps_playback_and_interrupts_live(monkeypatch, accepted):
    sock = Socket()
    client, _ = setup(monkeypatch, sock)
    entered, release = asyncio.Event(), asyncio.Event()

    async def admit(text):
        entered.set()
        await release.wait()
        return accepted

    client.set_tools([ToolDefinition("timer", "time")])
    client.on_tool_call = AsyncMock(return_value=ToolResult("one", "timer", {"minutes": 4}))
    client.on_input_transcript = admit
    client.on_audio_done = AsyncMock()
    await client.connect("test")
    conn = client.ws
    conn.dialogue.transcript({"delta": "timer", "start_ms": 0, "end_ms": 0}, user=True)
    conn.dialogue.input_deadline = conn.dialogue.clock()
    loop = asyncio.create_task(conn._events())
    try:
        await asyncio.wait_for(entered.wait(), 1)
        sock.push("function_call", name="timer", call_id="one", arguments={})
        sock.caption("model", "old", "interrupted")
        sock.push("output.audio.append", data=base64.b64encode(b"\x01\x00" * 24000))
        # The third slice needs a playback timer, not another SDK event.
        await until(lambda: client.on_audio_delta.await_count >= 3)
        sock.push("output.interrupted")
        await until(lambda: client.on_audio_done.await_count == 1)
        assert not conn.queue and not conn.dialogue.assistant.parts
        sock.caption("model", "new", "current")
        sock.push("output.audio.append", data="AgA=")
        await until(lambda: client.on_audio_delta.await_args.args[0] == b"\x02\x00")
        client.on_tool_call.assert_not_called()
        client.on_output_transcript.assert_not_called()
        assert not sock.sent
        release.set()
        await until(lambda: sock.sent and client.on_output_transcript.called)
        assert sock.sent[0]["is_error"] is not accepted
        assert client.on_tool_call.await_count == int(accepted)
        client.on_output_transcript.assert_awaited_once()
        assert client.on_output_transcript.await_args.args[0] == "current"
    finally:
        release.set()
        loop.cancel()
        await asyncio.gather(loop, return_exceptions=True)
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("next_event", ["new_input", "close"])
async def test_duplex_retires_pending_admission(monkeypatch, next_event):
    sock = Socket()
    client, _ = setup(monkeypatch, sock)
    entered, release, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()
    inputs = []

    async def admit(text):
        inputs.append(text)
        if text == "first":
            entered.set()
            try:
                await release.wait()
            finally:
                finished.set()
        return True

    client.set_tools([ToolDefinition("timer", "time")])
    client.on_input_transcript = admit
    client.on_tool_call = AsyncMock(return_value=ToolResult("new", "timer", {"minutes": 3}))
    await client.connect("test")
    conn = client.ws
    conn.dialogue.QUIET_S = 0
    loop = asyncio.create_task(conn._events())
    try:
        sock.caption("user", "one", "first")
        await asyncio.wait_for(entered.wait(), 1)
        sock.push("function_call", call_id="old", name="timer", arguments={})
        await until(lambda: "old" in conn.calls)
        if next_event == "close":
            sock.push("interaction.completed")
            await asyncio.wait_for(loop, 1)
            assert finished.is_set() and not conn.dialogue.admitting_input
            client.on_tool_call.assert_not_called()
            assert not sock.sent
        else:
            sock.caption("user", "two", "second")
            sock.push("function_call", call_id="new", name="timer", arguments={})
            await until(lambda: "new" in conn.calls)
            assert inputs == ["first"] and not conn.dialogue.input_ready.is_set()
            release.set()
            await until(lambda: sock.sent)
            assert inputs == ["first", "second"]
            assert conn.dialogue.recent.text() == "second"
            assert [event["call_id"] for event in sock.sent] == ["new"]
            client.on_tool_call.assert_awaited_once()
            assert client.on_tool_call.await_args.args[0].call_id == "new"
    finally:
        release.set()
        loop.cancel()
        await asyncio.gather(loop, return_exceptions=True)
        await client.close()


@pytest.mark.asyncio
async def test_duplex_drains_old_events_before_reattach(monkeypatch):
    first, second = Socket(), Socket()
    client, api = setup(monkeypatch, first, second)
    client.set_tools([ToolDefinition("timer", "time")])
    client.on_tool_call = AsyncMock(return_value=ToolResult("tail", "timer", {"minutes": 3}))
    await client.connect("test")
    conn = client.ws
    conn.dialogue.transcript({"delta": "timer", "start_ms": 0, "end_ms": 0}, user=True)
    await conn.dialogue.commit_input()
    loop = asyncio.create_task(conn._events())
    try:
        first.push("interaction.requires_reconnection")
        first.push("output.audio.append", data="AQI=")
        first.push("function_call", name="timer", call_id="tail", arguments={})
        await until(lambda: first.sent or first.released)
        assert not first.released
        assert first.sent[0]["call_id"] == "tail"
        client.on_audio_delta.assert_awaited_once_with(b"\x01\x02")
        assert await conn.upload(b"\x01\x00" * 160)
        assert first.sent[-1]["event_type"] == "input.audio.append"
        first.items.put_nowait(None)
        await until(lambda: conn.socket is second)
        assert first.released
        second.push("function_call", name="timer", call_id="tail", arguments={})
        second.push("output.audio.append", data="AgE=")
        await until(lambda: client.on_audio_delta.await_count == 2)
        api.create.assert_awaited_once()
        client.on_tool_call.assert_awaited_once()
        assert not second.sent
    finally:
        loop.cancel()
        await asyncio.gather(loop, return_exceptions=True)
        await client.close()


@pytest.mark.asyncio
async def test_duplex_plays_buffered_audio_during_slow_reattach(monkeypatch):
    first, second = Socket(), Socket()
    second.items.get_nowait()  # Hold the connection acknowledgment.
    client, api = setup(monkeypatch, first, second)
    await client.connect("test")
    conn = client.ws
    loop = asyncio.create_task(conn._events())
    try:
        first.push("output.audio.append", data=base64.b64encode(b"\x01\x00" * 24000))
        first.push("interaction.requires_reconnection")
        first.items.put_nowait(None)
        await until(lambda: api.connect.call_count == 2)
        assert first.released
        await until(lambda: client.on_audio_delta.await_count >= 4)
        assert not conn.send_lock.locked()
        upload = asyncio.create_task(conn.upload(b"\x02\x00" * 160))
        await asyncio.sleep(0)
        assert not upload.done() and not second.sent
        second.push("interaction.connected")
        assert await asyncio.wait_for(upload, 1)
        assert len(second.sent) == 1 and second.sent[0]["event_type"] == "input.audio.append"
        assert not first.sent
        api.create.assert_awaited_once()
    finally:
        loop.cancel()
        await asyncio.gather(loop, return_exceptions=True)
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("terminal", ["interaction.completed", "interaction.canceled", "error"])
async def test_duplex_terminal_event_after_notice_does_not_reconnect(monkeypatch, terminal):
    first = Socket()
    client, api = setup(monkeypatch, first)
    await client.connect("test")
    try:
        first.push("interaction.requires_reconnection")
        first.push(terminal)
        await asyncio.wait_for(client.ws._events(), 1)
        assert api.connect.call_count == 1
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_duplex_close_during_reattach_releases_waiters(monkeypatch):
    first, second = Socket(), Socket()
    second.items.get_nowait()
    client, api = setup(monkeypatch, first, second)
    await client.connect("test")
    conn = client.ws
    loop = asyncio.create_task(conn._events())
    try:
        first.push("interaction.requires_reconnection")
        first.items.put_nowait(None)
        await until(lambda: api.connect.call_count == 2)
        upload = asyncio.create_task(conn.upload(b"\x01\x02" * 160))
        await asyncio.sleep(0)
        assert not upload.done()
        await asyncio.wait_for(client.close(), 1)
        await asyncio.wait_for(loop, 1)
        assert not await asyncio.wait_for(upload, 1)
        assert first.released and second.released
        assert not second.sent
    finally:
        loop.cancel()
        await asyncio.gather(loop, return_exceptions=True)
        await client.close()


@pytest.mark.asyncio
async def test_duplex_padding_racing_normal_close_does_not_abort_reattach(monkeypatch):
    first, second = Socket(), Socket()
    client, _ = setup(monkeypatch, first, second)
    await client.connect("test")
    conn = client.ws

    async def race_close(event):
        # The SDK ends receive() and raises RuntimeError when a send is
        # the first operation to observe the server's clean close.
        assert event["event_type"] == "input.audio.append"
        first.items.put_nowait(None)
        raise RuntimeError("terminal")

    first.send = AsyncMock(side_effect=race_close)
    first.push("interaction.requires_reconnection")
    reader = asyncio.create_task(conn._events())
    padding = asyncio.create_task(conn._silence())
    try:
        await until(lambda: conn.socket is second or padding.done())
        assert not padding.done()
        first.send.assert_awaited_once()
        assert conn.socket is second
    finally:
        reader.cancel()
        padding.cancel()
        await asyncio.gather(reader, padding, return_exceptions=True)
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("terminal", ["interaction.completed", None])
async def test_duplex_natural_end_plays_buffer_in_order_before_recovery(monkeypatch, terminal):
    sock = Socket()
    client, _ = setup(monkeypatch, sock)
    await client.connect("test")
    conn = client.ws
    client._recover_receive_loop_disconnect = AsyncMock()
    chunks = [bytes([n, 0]) * 2400 for n in range(1, 7)]
    times = []

    async def played(_pcm):
        times.append(conn.dialogue.clock())

    client.on_audio_delta.side_effect = played
    sock.push("output.audio.append", data=base64.b64encode(b"".join(chunks)))
    if terminal:
        sock.push(terminal)
    else:
        sock.items.put_nowait(None)
    try:
        await asyncio.wait_for(client.handle_messages(), 2)
        assert [call.args[0] for call in client.on_audio_delta.await_args_list] == chunks
        assert times[-1] - times[0] >= 0.30
        assert not conn.queue and conn.queued_bytes == 0
        client.on_audio_done.assert_awaited_once()
        client.on_response_done.assert_awaited_once()
        client._recover_receive_loop_disconnect.assert_awaited_once()
        assert not sock.sent
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("terminal", ["interaction.cancelled", "interaction.canceled", "error"])
async def test_duplex_abnormal_end_discards_buffer(monkeypatch, terminal):
    sock = Socket()
    client, _ = setup(monkeypatch, sock)
    await client.connect("test")
    conn = client.ws
    sock.push("output.audio.append", data=base64.b64encode(b"\x01\x00" * 24000))
    sock.push(terminal)
    try:
        await asyncio.wait_for(conn._events(), 1)
        assert client.on_audio_delta.await_count <= 2
        assert not conn.queue and not conn.queued_bytes
        client.on_response_done.assert_not_awaited()
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("stop", ["interrupt", "retire"])
async def test_duplex_natural_end_remains_interruptible_during_pause(monkeypatch, stop):
    sock = Socket()
    client, _ = setup(monkeypatch, sock)
    await client.connect("test")
    conn = client.ws
    part = b"\x01\x00" * 2400
    sock.push("output.audio.append", data=base64.b64encode(part + bytes(48000 * 5) + part))
    sock.push("interaction.completed")
    reader = asyncio.create_task(conn._events())
    try:
        await until(lambda: sock.items.empty() and client.on_audio_delta.called)
        assert not reader.done()
        if stop == "interrupt":
            conn.interrupt()
        else:
            await client.close()
        await asyncio.wait_for(reader, 1)
        client.on_audio_delta.assert_awaited_once_with(part)
        client.on_response_done.assert_not_awaited()
        assert not conn.queue and not conn.queued_bytes
    finally:
        reader.cancel()
        await asyncio.gather(reader, return_exceptions=True)
        await client.close()


@pytest.mark.asyncio
async def test_duplex_padding_detects_terminal_before_receive_finishes(monkeypatch):
    sock = Socket()
    client, _ = setup(monkeypatch, sock)
    await client.connect("test")
    conn = client.ws
    client._recover_receive_loop_disconnect = AsyncMock()
    part = b"\x01\x00" * 2400

    async def terminal_before_yield(event):
        assert event["event_type"] == "input.audio.append"
        sock.push("interaction.completed")
        raise RuntimeError("terminal")

    sock.send = AsyncMock(side_effect=terminal_before_yield)
    sock.push("output.audio.append", data=base64.b64encode(part * 5))
    try:
        await asyncio.wait_for(conn.run(), 2)
        sock.send.assert_awaited_once()
        assert client.on_audio_delta.await_count == 5
        client.on_audio_done.assert_awaited_once()
        client._recover_receive_loop_disconnect.assert_awaited_once()
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("terminal", ["interaction.completed", None, "interaction.cancelled", "error"])
async def test_duplex_end_with_pending_final_transcript(monkeypatch, terminal):
    sock = Socket()
    client, _ = setup(monkeypatch, sock)
    history = []
    client.on_input_transcript.side_effect = lambda text: history.append(("user", text)) or True
    client.on_output_transcript.side_effect = lambda text, *_: history.append(("model", text))
    client.on_response_done.side_effect = lambda: history.append(("end", ""))
    await client.connect("test")
    conn = client.ws
    try:
        sock.caption("user", "u", "pending")
        sock.caption("model", "a", "answer")
        if terminal:
            sock.push(terminal)
        else:
            sock.items.put_nowait(None)
        await asyncio.wait_for(conn._events(), 2)
        if terminal in ("interaction.completed", None):
            assert history == [("user", "pending"), ("model", "answer"), ("end", "")]
            assert not conn.dialogue.user.parts and not conn.dialogue.assistant.parts
        else:
            assert not history
        client.on_audio_done.assert_not_awaited()
        assert not sock.sent
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_duplex_clean_end_finishes_admission_while_playing(monkeypatch):
    sock = Socket()
    client, _ = setup(monkeypatch, sock)
    entered, release = asyncio.Event(), asyncio.Event()
    history = []

    async def admit(text):
        entered.set()
        await release.wait()
        history.append(("user", text))
        return True

    client.on_input_transcript = admit
    client.on_output_transcript.side_effect = lambda text, *_: history.append(("model", text))
    client.set_tools([ToolDefinition("timer", "time")])
    client.on_tool_call = AsyncMock()
    await client.connect("test")
    conn = client.ws
    conn.dialogue.QUIET_S = 0
    reader = asyncio.create_task(conn._events())
    try:
        sock.caption("user", "u1", "first")
        await asyncio.wait_for(entered.wait(), 1)
        sock.caption("user", "u2", "second")
        sock.caption("model", "a", "answer")
        sock.push("function_call", name="timer", call_id="old", arguments={})
        sock.push("output.audio.append", data=base64.b64encode(b"\x01\x00" * 14400))
        sock.push("interaction.completed")
        await until(lambda: conn._receive_ended.is_set() and client.on_audio_delta.await_count >= 3)
        assert not history
        release.set()
        await asyncio.wait_for(reader, 2)
        assert history == [("user", "first"), ("user", "second"), ("model", "answer")]
        assert client.on_audio_delta.await_count == 6
        client.on_audio_done.assert_awaited_once()
        client.on_response_done.assert_awaited_once()
        client.on_tool_call.assert_not_called()
        assert not sock.sent
    finally:
        release.set()
        reader.cancel()
        await asyncio.gather(reader, return_exceptions=True)
        await client.close()


@pytest.mark.asyncio
async def test_duplex_padding_cannot_drop_last_transcript_before_clean_end(monkeypatch):
    sock = Socket()
    client, _ = setup(monkeypatch, sock)
    await client.connect("test")
    conn = client.ws
    client._recover_receive_loop_disconnect = AsyncMock()
    terminal = asyncio.Event()

    async def failed_padding(_event):
        terminal.set()
        raise RuntimeError("socket already terminal")

    sock.send = AsyncMock(side_effect=failed_padding)
    sock.caption("user", "last", "question")
    reader = asyncio.create_task(conn.run())
    try:
        await asyncio.wait_for(terminal.wait(), 1)
        # The socket can become unwritable before receive yields completion.
        await asyncio.sleep(0)
        sock.push("interaction.completed")
        await asyncio.wait_for(reader, 2)
        client.on_input_transcript.assert_awaited_once_with("question")
        client.on_response_done.assert_not_awaited()
        sock.send.assert_awaited_once()
    finally:
        reader.cancel()
        await asyncio.gather(reader, return_exceptions=True)
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["replace", "unregister", "retranslate", "realtime", "changed_handler"])
async def test_duplex_checks_the_definition_selected_by_registry(monkeypatch, change):
    from main_logic.tool_calling import ToolRegistry

    sock = Socket()
    client, _ = setup(monkeypatch, sock)
    registry = ToolRegistry()
    original = Mock(return_value={"ok": True})
    other = Mock(return_value={"ok": True})
    builtin = change in ("retranslate", "realtime", "changed_handler")
    metadata = {"source": "builtin" if builtin else "plugin:test"}
    offered = ToolDefinition("lookup", "query", handler=original, metadata=metadata)
    registry.register(offered)
    client.set_tools(registry.all())

    async def dispatch(call):
        # Registration is synchronous. The session's tool list is refreshed
        # asynchronously and deliberately hasn't caught up yet.
        if change == "unregister":
            registry.unregister("lookup")
        else:
            handler = other if change in ("replace", "changed_handler") else original
            meta = dict(metadata)
            if change in ("realtime", "changed_handler"):
                meta["realtime_definition"] = offered
            replacement = ToolDefinition("lookup", "translated", handler=handler, metadata=meta)
            registry.register(replacement)
        return await registry.execute(call)

    client.on_tool_call = dispatch
    await client.connect("test")
    conn = client.ws
    try:
        conn.dialogue.transcript({"delta": "lookup", "start_ms": 0, "end_ms": 1}, user=True)
        await conn.dialogue.commit_input()
        conn._function_call(SimpleNamespace(name="lookup", call_id="one", arguments={}))
        await until(lambda: sock.sent)
        other.assert_not_called()
        if change in ("retranslate", "realtime"):
            original.assert_called_once_with({})
            assert sock.sent[0]["result"] == {"ok": True}
        else:
            original.assert_not_called()
            assert sock.sent[0]["is_error"] and sock.sent[0]["result"]["retry"] is False
    finally:
        await client.close()


def _native_mic_host(client):
    return SimpleNamespace(
        session=client, _asr_route_mode="native", _voice_lease_owner="core",
        _active_session_interception_required=False, _active_session_interception_bridge=None,
        _voice_input_accepts_pcm=lambda: True, _capture_native_ingress_token=lambda: 1,
        _record_omni_microphone_audio=Mock(),
    )


@pytest.mark.asyncio
async def test_duplex_ordinary_microphone_during_tail_is_not_reported_sent(monkeypatch):
    from main_logic.core.asr_audio_ingress import OutputCommit, _route_microphone_audio_unfiltered

    sock = Socket()
    client, _ = setup(monkeypatch, sock)
    await client.connect("test")
    conn = client.ws
    host = _native_mic_host(client)
    reader = asyncio.create_task(conn._events())
    pcm = b"\x01\x00" * 512
    try:
        assert await _route_microphone_audio_unfiltered(
            host, pcm, sample_rate_hz=16000
        ) is OutputCommit.TRANSPORT_WRITTEN
        sock.push("output.audio.append", data=base64.b64encode(b"\x01\x00" * 12000))
        sock.push("interaction.completed")
        await asyncio.wait_for(conn._receive_ended.wait(), 1)
        assert not reader.done()
        before = getattr(client, "_voice_handoff_input_sequence", 0)
        assert await _route_microphone_audio_unfiltered(
            host, b"\x00\x40" * 512, sample_rate_hz=16000
        ) is OutputCommit.NOT_SENT
        assert not client._voice_handoff_input_open
        assert client._voice_handoff_input_sequence == before
        host._record_omni_microphone_audio.assert_called_once_with(len(pcm))
        assert len(sock.sent) == 1
        await asyncio.wait_for(reader, 2)
        assert client.on_audio_delta.await_count == 5
    finally:
        reader.cancel()
        await asyncio.gather(reader, return_exceptions=True)
        await client.close()


@pytest.mark.asyncio
async def test_duplex_padding_failure_before_queued_notice_keeps_successor_live(monkeypatch):
    # The SDK can see a notice in a batch before the receiver gets past
    # an earlier caption in the same batch.
    first, second = Socket(), Socket()
    client, api = setup(monkeypatch, first, second)
    writing_failed = asyncio.Event()

    async def before_notice(*_args):
        await writing_failed.wait()

    async def terminal(_event):
        first.items.put_nowait(None)
        writing_failed.set()
        raise RuntimeError("terminal")

    first.send = AsyncMock(side_effect=terminal)
    client.on_output_transcript.side_effect = before_notice
    client._recover_receive_loop_disconnect = AsyncMock()
    await client.connect("test")
    conn = client.ws
    first.caption("model", "a", "hello")
    first.push("interaction.requires_reconnection")
    reader = asyncio.create_task(conn.run())
    try:
        await until(lambda: conn.socket is second)
        await until(lambda: reader.done() or second.sent)
        assert not reader.done()
        assert second.sent[0]["event_type"] == "input.audio.append"
        first.send.assert_awaited_once()
        client._recover_receive_loop_disconnect.assert_not_awaited()
        api.create.assert_awaited_once()
        assert api.connect.call_count == 2
    finally:
        reader.cancel()
        await asyncio.gather(reader, return_exceptions=True)
        await client.close()


@pytest.mark.asyncio
async def test_duplex_stale_registration_does_not_announce_or_count_action(monkeypatch):
    from main_logic.core.tool_dispatch import ToolDispatchCoordinator
    from main_logic.role_runtime import settings
    from main_logic.tool_calling import ToolRegistry
    from tests.unit.test_core_reply_and_tool_dispatch import _host

    monkeypatch.setattr(settings, "enabled", lambda: False)
    sock = Socket()
    client, _ = setup(monkeypatch, sock)
    manager = _host()
    manager.session = client
    manager.tool_registry = ToolRegistry()
    manager._push_focus_thinking = AsyncMock()
    manager._turn_acted_through_tools = False
    handler = Mock()
    manager.tool_registry.register(ToolDefinition("save", "new", handler=handler))
    client.set_tools([ToolDefinition("save", "original", handler=Mock())])
    client.on_tool_call = ToolDispatchCoordinator(manager)._on_tool_call
    await client.connect("test")
    conn = client.ws
    try:
        conn.dialogue.transcript({"delta": "save", "start_ms": 0, "end_ms": 1}, user=True)
        await conn.dialogue.commit_input()
        conn._function_call(SimpleNamespace(name="save", call_id="one", arguments={}))
        await until(lambda: sock.sent)
        assert sock.sent[0]["is_error"] and sock.sent[0]["result"]["retry"] is False
        handler.assert_not_called()
        assert not manager._turn_acted_through_tools
        manager._push_focus_thinking.assert_not_awaited()
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("retire", ["close", "replace"])
async def test_duplex_retirement_during_socket_write_is_not_a_rejection(monkeypatch, retire):
    from main_logic.core.asr_audio_ingress import OutputCommit, _route_microphone_audio_unfiltered

    sock = Socket()
    client, _ = setup(monkeypatch, sock)
    await client.connect("test")
    conn = client.ws
    host = _native_mic_host(client)
    entered, release = asyncio.Event(), asyncio.Event()

    async def writing(_event):
        entered.set()
        await release.wait()

    sock.send = AsyncMock(side_effect=writing)
    send = asyncio.create_task(_route_microphone_audio_unfiltered(
        host, b"\x00\x40" * 512, sample_rate_hz=16000, require_output_commit=True,
    ))
    try:
        await asyncio.wait_for(entered.wait(), 1)
        if retire == "close":
            conn.closing = True
        else:
            client._connection_generation += 1
        release.set()
        assert await asyncio.wait_for(send, 1) is OutputCommit.UNKNOWN
        sock.send.assert_awaited_once()
        host._record_omni_microphone_audio.assert_not_called()
        assert client._voice_handoff_audio_samples == 0
        assert client._voice_handoff_input_sequence == 1
    finally:
        release.set()
        await asyncio.gather(send, return_exceptions=True)
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("control", ["hard_mute", "focus_suppress", "mute_unmute", "unchanged"])
async def test_duplex_rechecks_microphone_after_waiting_for_reattach(monkeypatch, control):
    from main_logic.core.asr_audio_ingress import OutputCommit
    from tests.support.asr_fakes import _Runtime

    first, second = Socket(), Socket()
    second.items.get_nowait()  # Delay the replacement socket's acknowledgement.
    client, api = setup(monkeypatch, first, second)
    await client.connect("test")
    conn = client.ws
    host = _Runtime()
    host.session = client
    host._asr_route_mode = "native"
    host._record_omni_microphone_audio = Mock()
    reader = asyncio.create_task(conn._events())
    send = None
    try:
        first.push("interaction.requires_reconnection")
        first.items.put_nowait(None)
        await until(lambda: api.connect.call_count == 2)
        waiting = asyncio.Event()
        writable = conn._writable

        async def reached_writer():
            waiting.set()
            return await writable()

        monkeypatch.setattr(conn, "_writable", reached_writer)
        pcm = b"\x00\x40" * 512
        send = asyncio.create_task(host._route_microphone_audio_unfiltered(
            pcm, sample_rate_hz=16000, require_output_commit=control == "focus_suppress",
        ))
        await asyncio.wait_for(waiting.wait(), 1)
        assert not send.done()
        if control != "unchanged":
            event = "hard_mute" if control == "mute_unmute" else control
            assert await host._handle_voice_input_control(event, host._voice_lease_generation + 1)
            if control == "mute_unmute":
                assert await host._handle_voice_input_control("hard_unmute", host._voice_lease_generation + 1)
        second.push("interaction.connected")
        outcome = await asyncio.wait_for(send, 1)
        if control == "unchanged":
            assert outcome is OutputCommit.TRANSPORT_WRITTEN
            assert len(second.sent) == 1 and base64.b64decode(second.sent[0]["data"]) == pcm
        else:
            assert not second.sent
            assert outcome is OutputCommit.NOT_SENT
            host._record_omni_microphone_audio.assert_not_called()
            assert not client._voice_handoff_input_open
        assert not first.sent
    finally:
        reader.cancel()
        if send is not None:
            send.cancel()
            await asyncio.gather(send, return_exceptions=True)
        await asyncio.gather(reader, return_exceptions=True)
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(("requested", "persisted", "slot", "conflict"), [
    (True, False, False, True),
    (False, True, False, False),
    (None, False, False, False),
    (None, True, False, True),
    (False, False, True, True),
])
async def test_duplex_duplicate_checks_own_asr_choice_without_restarting(
    monkeypatch, requested, persisted, slot, conflict,
):
    import json

    from main_logic import core
    from tests.unit.test_session_start_guard import _make_deduping_manager, _run_dedupe_start

    manager = _make_deduping_manager(route_mode="native")
    manager.core_api_type = "gemini"
    manager._read_asr_config = lambda: SimpleNamespace(slot_may_override=slot)
    monkeypatch.setattr(core, "aload_global_conversation_settings", AsyncMock(
        return_value={"independentAsrEnabled": persisted},
    ))
    session = manager.session = SimpleNamespace(_is_gemini_duplex=True)
    manager._voice_lease_generation = 5
    manager._start_independent_asr_if_enabled = AsyncMock()
    manager._send_voice_control_status = AsyncMock()
    manager.websocket.send_text = AsyncMock()
    manager.send_session_started = AsyncMock()
    manager.send_session_failed = AsyncMock()
    await _run_dedupe_start(manager, request_id="other", handshake_override=requested)
    if conflict:
        manager.send_session_started.assert_not_awaited()
        frames = [json.loads(call.args[0]) for call in manager.websocket.send_text.await_args_list]
        assert frames[0]["type"] == "session_failed" and frames[0]["request_id"] == "other"
        assert "GEMINI_DUPLEX_NATIVE_ASR_REQUIRED" in frames[1]["message"]
        manager._send_voice_control_status.assert_not_awaited()
        manager.send_session_failed.assert_not_awaited()
    else:
        manager.send_session_started.assert_awaited_once()
        manager.send_session_failed.assert_not_awaited()
        manager._send_voice_control_status.assert_not_awaited()
    assert manager.session is session and manager.is_active
    assert manager._asr_route_mode == "native"
    manager._start_independent_asr_if_enabled.assert_not_awaited()


@pytest.mark.asyncio
async def test_blank_caption_still_closes_a_duplex_utterance(monkeypatch):
    """A tool call waits for the utterance, so a blank one may not leave it open."""
    client, _ = setup(monkeypatch, Socket())
    await client.connect(client.instructions)
    dialogue = client.ws.dialogue
    try:
        dialogue.transcript({"delta": " ", "start_ms": 0, "end_ms": 100}, user=True)
        assert not dialogue.input_ready.is_set()
        await dialogue.commit_input()
        assert dialogue.input_ready.is_set() and not dialogue.recent.text()
    finally:
        await client.close()
