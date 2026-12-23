# -- coding: utf-8 --
# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Offline replay of Live wire events through the production voice client."""

import asyncio
import base64
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from main_logic.core.client_bootstrap import _live_delegate, _voice_model
from main_logic.omni_realtime_client import OmniRealtimeClient
from main_logic.omni_realtime_client import _gemini_support, _openai_live
from main_logic.omni_realtime_client._live_dialogue import LiveResult
from main_logic.omni_realtime_client._transport_contract import RealtimeTransportKind


class Socket:
    def __init__(self, *, ready=True):
        self.sent = []
        self.confirm_announcements = False
        self.incoming = asyncio.Queue()
        self.closed = False
        self.incoming.put_nowait({"type": "session.started" if ready else "error"})

    async def send(self, raw):
        event = json.loads(raw)
        self.sent.append(event)
        if event["type"] == "session.thinking.append" or (
            self.confirm_announcements and event["type"] == "session.commentary.append"
        ):
            self.incoming.put_nowait(_live_receipt(event, 100))
        if event["type"] == "session.close":
            self.incoming.put_nowait(
                {"type": "session.closed", "usage": {"seconds": 15}}
            )

    async def recv(self):
        return json.dumps(await self.incoming.get())

    async def close(self):
        self.closed = True


def make_client(model="gpt-live-1.2", provider="openai"):
    return OmniRealtimeClient(
        "wss://example.invalid/v1/realtime",
        "synthetic",
        model=model,
        api_type=provider,
        noise_reduction_enabled=False,
        on_audio_delta=AsyncMock(return_value=True),
        on_audio_done=AsyncMock(),
        on_response_done=AsyncMock(),
        on_new_message=AsyncMock(),
        on_input_transcript=AsyncMock(),
        on_output_transcript=AsyncMock(),
        on_connection_error=AsyncMock(),
    )


async def open_client(monkeypatch):
    sock = Socket()
    connect = AsyncMock(return_value=sock)
    monkeypatch.setattr(_openai_live.websockets, "connect", connect)
    client = make_client()
    await client.connect("test persona")
    assert connect.await_args.args == ("wss://example.invalid/v1/live/sessions",)
    return client, sock


def _live_receipt(sent, end):
    return {
        "type": sent["type"] + "ed",
        "client_event_id": sent["event_id"],
        "start_ms": end,
        "end_ms": end,
    }


def caption(text, start=0, *, user=True):
    speaker = "input" if user else "output"
    return {
        "type": f"session.{speaker}_transcript.delta",
        "delta": text,
        "start_ms": start,
        "end_ms": start + 100,
    }


def delegation(name="a", offset=100):
    return {
        "type": "session.delegation.created",
        "offset_ms": offset,
        "delegation": {"target": "client", "id": name},
    }


def test_model_opt_in_and_other_providers(monkeypatch):
    monkeypatch.delenv("NEKO_OPENAI_LIVE", raising=False)
    monkeypatch.delenv("NEKO_GEMINI_LIVE_1", raising=False)
    assert _voice_model("openai", "gpt-realtime-2.1") == "gpt-realtime-2.1"
    assert _voice_model("gemini", "gemini-3.8-live") == "gemini-3.8-live"
    monkeypatch.setenv("NEKO_OPENAI_LIVE", "1")
    monkeypatch.setenv("NEKO_GEMINI_LIVE_1", "1")
    assert _voice_model("openai", "gpt-realtime-2.1") == "gpt-live-1.2"
    assert _voice_model("gemini", "gemini-3.8-live") == "gemini-live-1"
    assert _voice_model("free", "free-model") == "free-model"
    assert _voice_model("openai", "my-proxy") == "my-proxy"
    assert (
        _voice_model("openai", "gpt-realtime-2.1", "wss://example.invalid/v1/realtime")
        == "gpt-realtime-2.1"
    )
    assert (
        _voice_model("gemini", "gemini-3.8-live", "https://example.invalid")
        == "gemini-3.8-live"
    )
    assert (
        make_client(provider="local")._realtime_transport().kind
        == RealtimeTransportKind.WEBSOCKET
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("model", ["gemini-live-1", "gemini-3.8-live"])
async def test_gemini_bidi_only_new_model_explicit_minimal(monkeypatch, model):
    assert _gemini_support._ensure_gemini_sdk()
    monkeypatch.setattr(_gemini_support.genai, "Client", Mock())
    client = make_client(model, "gemini")
    session = AsyncMock()
    client._open_gemini_live_session = AsyncMock(return_value=session)
    try:
        await client.connect("same persona")
        cfg = client._open_gemini_live_session.await_args.args[0]
        assert cfg["system_instruction"] == "same persona"
        if model == "gemini-live-1":
            assert cfg["thinking_config"].thinking_level.value == "MINIMAL"
        else:
            assert "thinking_config" not in cfg
        _gemini_support.types.LiveConnectConfig(**cfg)
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_live_connect_media_and_close(monkeypatch):
    client, sock = await open_client(monkeypatch)
    try:
        assert not client.uses_response_arbiter()
        assert sock.sent[0]["type"] == "session.start"
        session = sock.sent[0]["session"]
        assert session["delegation"] == {"type": "client"} and session["store"] is False
        assert session["instructions"] == "test persona" and "tools" not in session
        assert session["audio"]["format"]["rate"] == 24000
        await client.stream_audio(b"\0" * 8192)
        assert sock.sent[-1]["type"] == "session.input_audio.append"
        await client.prime_context("local facts", skipped=True)
        assert sock.sent[-1]["type"] == "session.thinking.append"
        assert not await client.send_event({"type": "response.create"})
        assert [item["type"] for item in sock.sent] == [
            "session.start",
            "session.input_audio.append",
            "session.thinking.append",
        ]
    finally:
        await client.close()
    assert sock.sent[-1]["type"] == "session.close" and sock.closed
    assert client.live_usage_final and client.live_usage_seconds == 15


@pytest.mark.asyncio
async def test_handshake_failure_never_sends_audio_or_opens_fallback(monkeypatch):
    sock = Socket(ready=False)
    connect = AsyncMock(return_value=sock)
    monkeypatch.setattr(_openai_live.websockets, "connect", connect)
    client = make_client()
    with pytest.raises(ConnectionError, match="not acknowledged"):
        await client.connect("test")
    assert sock.closed and client.ws is None and connect.await_count == 1
    assert [e["type"] for e in sock.sent] == ["session.start"]
    await client.close()


@pytest.mark.asyncio
async def test_conversation_groups_overlapping_captions_and_does_not_stall_audio(
    monkeypatch,
):
    client, sock = await open_client(monkeypatch)
    clock = [1.0]
    live = client.ws
    live.dialogue.clock = lambda: clock[0]
    pcm = b"\x13\x00" * 480
    try:
        await live.handle(caption("我今天"))
        await live.handle(caption("嗯。", 120, user=False))
        await live.handle(
            {
                "type": "session.output_audio.delta",
                "delta": base64.b64encode(pcm).decode(),
            }
        )
        client.on_audio_delta.assert_awaited_once_with(pcm)
        clock[0] += 0.4
        await live.dialogue.settle()
        client.on_response_done.assert_not_called()
        await live.handle(caption("去医院了。", 360))
        await live.handle(caption("怎么样？", 590, user=False))
        clock[0] += 1
        await live.dialogue.settle()
        await live.dialogue.settle()
        client.on_input_transcript.assert_awaited_once_with("我今天去医院了。")
        client.on_output_transcript.assert_awaited_once_with("嗯。怎么样？", True)
        client.on_audio_done.assert_awaited_once()
        client.on_response_done.assert_awaited_once()
        assert len(sock.sent) == 1
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_receive_loop_and_usage_are_session_bound(monkeypatch):
    client, sock = await open_client(monkeypatch)
    client.ws.dialogue.QUIET_S = 0.01
    done = asyncio.Event()
    client.on_response_done = AsyncMock(side_effect=done.set)
    task = asyncio.create_task(client.handle_messages())
    try:
        for seconds in (5, 8, 8):
            sock.incoming.put_nowait(
                {"type": "session.usage.updated", "usage": {"seconds": seconds}}
            )
        sock.incoming.put_nowait(caption("你好"))
        sock.incoming.put_nowait(caption("你好呀", 300, user=False))
        await asyncio.wait_for(done.wait(), 1)
        assert client.live_usage_seconds == 8 and not client.live_usage_final
        assert not client.is_active_response()
    finally:
        await client.close()
        await asyncio.wait_for(task, 1)
    assert client.live_usage_seconds == 15 and client.live_usage_final
    client.on_connection_error.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("boundary", ["complete", "cancel", "replace", "rephrase"])
async def test_one_delegation_does_not_block_media_or_outlive_its_turn(
    monkeypatch, boundary
):
    client, sock = await open_client(monkeypatch)
    live = client.ws
    started, release = asyncio.Event(), asyncio.Event()

    async def lookup(request):
        assert request.transcript == "还有多久"
        started.set()
        await release.wait()
        return LiveResult("15 min remaining", announce=True)

    client.on_live_delegation = AsyncMock(side_effect=lookup)
    try:
        await live.handle(caption("还有多久"))
        await live.handle(delegation())
        await live.handle(delegation())
        await live.dialogue.commit_input()
        await asyncio.wait_for(started.wait(), 1)
        await live.handle({"type": "session.output_audio.delta", "delta": "AQI="})
        client.on_audio_delta.assert_awaited_once()
        pending = tuple(live.pending)
        if boundary == "cancel":
            await client.cancel_response()
        elif boundary == "replace":
            client._connection_generation += 1
        elif boundary == "rephrase":
            await live.handle(caption("算了", 500))
        release.set()
        await asyncio.gather(*pending)
        client.on_live_delegation.assert_awaited_once()
        replies = [
            event for event in sock.sent if event["type"] == "session.commentary.append"
        ]
        if boundary == "complete":
            assert len(replies) == 1 and replies[0]["delegation_id"] == "a"
        else:
            assert not replies
    finally:
        release.set()
        await client.close()


@pytest.mark.asyncio
async def test_bound_delegate_uses_current_work_facts_only(monkeypatch):
    client, sock = await open_client(monkeypatch)
    state = {"mode": "work", "work": {"remaining_s": 45}, "other": "not for the model"}
    owner = SimpleNamespace(
        current=lambda: True, component=lambda _: SimpleNamespace(read=lambda: state)
    )
    host = SimpleNamespace(session=client, _role_runtime=owner)
    client.on_live_delegation = _live_delegate(host, client)
    try:
        await client.ws.handle(caption("还有多久"))
        await client.ws.dialogue.commit_input()
        await client.ws.handle(delegation())
        await asyncio.gather(*client.ws.pending)
        reply = sock.sent[-1]
        assert (
            reply["type"] == "session.thinking.append" and reply["delegation_id"] == "a"
        )
        assert json.loads(reply["content"]) == {
            "mode": "work",
            "timer": {"remaining_s": 45},
            "action_confirmed": False,
        }
        client.ws.dialogue.advice = SimpleNamespace(project=lambda _: None)
        await client.ws.handle(delegation("expired"))
        await asyncio.gather(*client.ws.pending)
        assert sock.sent[-1] == reply
        client.ws.dialogue.advice = None
        host.session = object()
        await client.ws.handle(delegation("other"))
        await asyncio.gather(*client.ws.pending)
        assert sock.sent[-1] == reply
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("accept", [True, False])
async def test_early_delegation_uses_only_accepted_input_and_ready_advice(
    monkeypatch, accept
):
    client, sock = await open_client(monkeypatch)
    host = SimpleNamespace(
        session=client, _role_runtime=SimpleNamespace(current=lambda: True)
    )
    client.on_live_delegation = AsyncMock(side_effect=_live_delegate(host, client))

    async def transcript(text, *, source_game_route_identity, on_role_advice):
        assert text == "时钟"
        on_role_advice(SimpleNamespace(project=lambda _: "remaining_s=120"))
        return accept

    client.on_input_transcript_with_route = transcript
    try:
        await client.ws.handle(delegation(offset=320))
        await asyncio.sleep(0)
        client.on_live_delegation.assert_not_called()
        await client.ws.handle(caption("钟", 100))
        await client.ws.handle(caption("时", 0))
        await client.ws.dialogue.commit_input()
        await asyncio.wait_for(asyncio.gather(*client.ws.pending), 1)
        if accept:
            client.on_live_delegation.assert_awaited_once()
            assert sock.sent[-1]["content"] == "remaining_s=120"
        else:
            client.on_live_delegation.assert_not_called()
            assert len(sock.sent) == 1
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_live_interruption_and_explicit_input_never_create_realtime_events(
    monkeypatch,
):
    client, sock = await open_client(monkeypatch)
    try:
        live = client.ws
        await live.handle(caption("old output", user=False))
        await live.handle({"type": "session.output_audio.delta", "delta": "AQI="})
        await client.handle_interruption()
        await live.handle({"type": "session.output_audio.delta", "delta": "AwQ="})
        client.on_audio_delta.assert_awaited_once_with(b"\1\2")
        await client.submit_external_voice_turn("改成十五分钟", turn_id="second")
        assert sock.sent[-1]["type"] == "session.thinking.append"
        assert "改成十五分钟" in sock.sent[-1]["content"]
        await client.create_response("新问题")
        assert "新问题" in sock.sent[-1]["content"]
        sock.confirm_announcements = True
        await client.prime_context("已确认", skipped=False)
        assert sock.sent[-1]["type"] == "session.commentary.append"
        assert all(event["type"].startswith("session.") for event in sock.sent)
        client.on_input_transcript.assert_not_called()
        client.on_response_done.assert_not_called()
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("model", ["gemini-live-1", "models/gemini-live-1"])
async def test_gemini_live_one_never_submits_passive_facts_as_user(monkeypatch, model):
    client = make_client(model, "gemini")
    session = SimpleNamespace(send_client_content=AsyncMock())
    client._gemini_session = session
    client.instructions = "persona"
    with pytest.raises(RuntimeError, match="passive updates unavailable"):
        await client.prime_context("background", skipped=True)
    session.send_client_content.assert_not_awaited()
    with pytest.raises(RuntimeError, match="passive updates unavailable"):
        await client.create_response("another fact", skipped=True)
    session.send_client_content.assert_not_awaited()
    session.send_context_update = AsyncMock()
    await client.prime_context("background", skipped=True)
    session.send_context_update.assert_awaited_once_with(
        system_instruction="persona\nbackground"
    )
    session.send_client_content.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "provider,default,flag,expected",
    [
        ("gemini", "gemini-3.8-live", "NEKO_GEMINI_LIVE_1", "gemini-live-1"),
        ("openai", "gpt-realtime-2.1", "NEKO_OPENAI_LIVE", "gpt-live-1.2"),
    ],
)
async def test_actual_bootstrap_selects_provider_without_changing_saved_config(
    monkeypatch,
    provider,
    default,
    flag,
    expected,
    clean_user_data_dir,
    no_sibling_services,
):
    from main_logic.core.client_bootstrap import ClientBootstrapCoordinator
    from utils.config_manager import get_config_manager

    monkeypatch.setenv(flag, "1")
    host = Mock(core_api_type=provider, lanlan_name="Test")
    host._resolve_realtime_voice.return_value = None
    host._is_livestream_active.return_value = False
    host._voice_proactive_inject_lock = asyncio.Lock()
    manager = get_config_manager("N.E.K.O")
    manager.config_dir.mkdir(parents=True, exist_ok=True)
    manager.get_config_path("core_config.json").write_text(
        json.dumps(
            {"coreApi": provider, "assistApi": provider, "coreApiKey": "synthetic"}
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(manager, "_core_config_cache", None, raising=False)
    cfg = manager.get_model_api_config("realtime")
    assert cfg["is_custom"] is False
    client = ClientBootstrapCoordinator(host).create_realtime_client(
        OmniRealtimeClient,
        realtime_config=cfg,
        tool_definitions=[],
        noise_reduction_enabled=False,
    )
    try:
        assert cfg["model"] == default and client.model == expected
        assert (client.on_live_delegation is not None) == (provider == "openai")
    finally:
        await client.close()

    custom = ClientBootstrapCoordinator(host).create_realtime_client(
        OmniRealtimeClient,
        realtime_config={**cfg, "is_custom": True},
        tool_definitions=[],
        noise_reduction_enabled=False,
    )
    try:
        assert custom.model == default
    finally:
        await custom.close()

    host._is_livestream_active.return_value = True
    streaming = ClientBootstrapCoordinator(host).create_realtime_client(
        OmniRealtimeClient,
        realtime_config=cfg,
        tool_definitions=[],
        noise_reduction_enabled=False,
    )
    try:
        assert streaming.model == default
        assert streaming.on_live_delegation is None
    finally:
        await streaming.close()


@pytest.mark.asyncio
async def test_local_live_websocket_round_trip():
    """Real loopback socket and client, with a deterministic provider peer."""
    from websockets.asyncio.server import serve

    received = []
    completed = asyncio.Event()
    audio = asyncio.Event()

    async def peer(ws):
        assert ws.request.path == "/v1/live/sessions"
        start = json.loads(await ws.recv())
        received.append(start["type"])
        await ws.send(
            json.dumps({"type": "session.started", "session": {"id": "local"}})
        )
        async for raw in ws:
            packet = json.loads(raw)
            received.append(packet["type"])
            if packet["type"] == "session.input_audio.append":
                assert base64.b64decode(packet["audio"])
                for item in (
                    caption("还剩多久"),
                    delegation(offset=120),
                    {"type": "session.output_audio.delta", "delta": "AQI="},
                    caption("嗯", 100, user=False),
                ):
                    await ws.send(json.dumps(item))
            elif packet["type"] == "session.thinking.append":
                assert packet["delegation_id"] == "a"
                await ws.send(json.dumps(caption("还有五分钟", 450, user=False)))
                completed.set()
            elif packet["type"] == "session.close":
                await ws.send(
                    json.dumps({"type": "session.closed", "usage": {"seconds": 4}})
                )
                return

    async with serve(peer, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        client = make_client()
        client.base_url = f"ws://127.0.0.1:{port}/v1/realtime"
        client.on_live_delegation = AsyncMock(return_value=LiveResult("300 seconds"))
        client.on_audio_delta = AsyncMock(side_effect=lambda _: audio.set())
        await client.connect("test")
        task = asyncio.create_task(client.handle_messages())
        try:
            await client.stream_audio(b"\x09\x00" * 3200)
            await asyncio.wait_for(audio.wait(), 1)
            await asyncio.wait_for(completed.wait(), 3)
            client.on_input_transcript.assert_awaited_once_with("还剩多久")
        finally:
            await client.close()
            await asyncio.wait_for(task, 2)
        assert client.live_usage_final and client.live_usage_seconds == 4
        assert received == [
            "session.start",
            "session.input_audio.append",
            "session.thinking.append",
            "session.close",
        ]


@pytest.mark.asyncio
async def test_no_final_usage_without_close_receipt(monkeypatch):
    client, sock = await open_client(monkeypatch)
    await client.ws.handle({"type": "session.usage.updated", "usage": {"seconds": 8}})
    sock.recv = AsyncMock(side_effect=OSError("offline"))
    await client.close()
    assert (
        sock.closed and client.live_usage_seconds == 8 and not client.live_usage_final
    )


@pytest.mark.asyncio
async def test_replaced_connection_cannot_overwrite_active_cost_or_deliver(monkeypatch):
    client, first = await open_client(monkeypatch)
    old = client.ws
    second = Socket()
    monkeypatch.setattr(
        _openai_live.websockets, "connect", AsyncMock(return_value=second)
    )
    try:
        await client.connect("second")
        await old.handle({"type": "session.output_audio.delta", "delta": "AQI="})
        await client.ws.handle(
            {"type": "session.usage.updated", "usage": {"seconds": 1}}
        )
        await old.close()
        assert first.closed and not second.closed
        assert client.live_usage_seconds == 1 and not client.live_usage_final
        client.on_audio_delta.assert_not_called()
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_installed_voice_path_records_user_once_and_reads_a_scoped_fact(
    monkeypatch,
):
    from main_logic import core
    from main_logic.role_runtime import expression
    from tests.unit.test_core_game_route_memory_contract import _make_transcript_manager
    from tests.unit.test_role_expression import _owner

    monkeypatch.setattr("utils.token_tracker.TokenTracker.get_instance", lambda: None)
    monkeypatch.setattr(core, "dispatch_text_user_message", lambda *_: None)
    host = _make_transcript_manager()
    client, sock = await open_client(monkeypatch)
    host.session = client
    host._fire_task = lambda coroutine: coroutine.close()
    owner = _owner(monkeypatch, host)
    prepared = []

    def fact(turn):
        prepared.append((turn.source, turn.text, turn.can_read_advice))
        return lambda: "current fact"

    expression.register(owner, "test_fact", fact, priority=100)
    client.on_input_transcript_with_route = host.handle_input_transcript
    client.on_live_delegation = _live_delegate(host, client)
    try:
        live = client.ws
        await live.handle(caption("我想问"))
        await live.handle(caption("今天的进度", 130))
        await live.handle(delegation("request", 260))
        await live.handle(delegation("request", 260))
        await live.dialogue.commit_input()
        await asyncio.wait_for(asyncio.gather(*live.pending), 1)
        assert prepared == [("voice", "我想问今天的进度", True)]
        assert host._session_turn_count == 1
        assert host.sync_message_queue.messages == [
            {
                "type": "user",
                "data": {"input_type": "transcript", "data": "我想问今天的进度"},
            }
        ]
        assert [e["type"] for e in sock.sent] == [
            "session.start",
            "session.thinking.append",
        ]
        assert sock.sent[-1]["content"] == "current fact"
    finally:
        owner.revoke()
        await client.close()


@pytest.mark.asyncio
async def test_caption_stream_preserves_spaces_and_zero_pcm_does_not_delay_end(
    monkeypatch,
):
    client, _ = await open_client(monkeypatch)
    try:
        live = client.ws
        clock = [0.0]
        live.dialogue.clock = lambda: clock[0]
        await live.handle(caption("I am", user=False))
        await live.handle(caption(" here.", 300, user=False))
        assert [c.args for c in client.on_output_transcript.await_args_list] == [
            ("I am", True),
            (" here.", False),
        ]
        await live.handle({"type": "session.output_audio.delta", "delta": "AQI="})
        clock[0] += 0.5
        await live.handle({"type": "session.output_audio.delta", "delta": "AAA="})
        clock[0] += 0.4
        await live.dialogue.settle()
        client.on_audio_done.assert_awaited_once()
        client.on_response_done.assert_awaited_once()
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_live_reliable_callbacks_and_images_handoff_before_sending(monkeypatch):
    client, sock = await open_client(monkeypatch)
    try:
        sent = list(sock.sent)
        with pytest.raises(NotImplementedError, match="per-response completion"):
            await client.inject_text_and_request_response(
                "task done", on_completed=pytest.fail
            )
        with pytest.raises(RuntimeError, match="VLM handoff"):
            await client.submit_multimodal_turn("image", "AQI=", turn_id="t")
        assert sock.sent == sent
        await client.submit_external_text_turn("ask", turn_id="t")
        assert len(sock.sent) == len(sent) + 1
        assert sock.sent[-1]["type"] == "session.thinking.append"
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_live_caption_pause_while_pcm_continues_keeps_one_user_input(monkeypatch):
    client, _ = await open_client(monkeypatch)
    try:
        live = client.ws
        now = [0.0]
        live.dialogue.clock = lambda: now[0]
        await live.handle(caption("请查一下"))
        now[0] = 0.81
        await client.stream_audio(b"\x00\x10" * 512)
        await live.dialogue.settle()
        client.on_input_transcript.assert_not_called()
        now[0] = 1.2
        await live.handle(caption("还剩多久？", 980))
        now[0] = 2.1
        client._last_local_loud_time = 0
        await live.dialogue.settle()
        client.on_input_transcript.assert_awaited_once_with("请查一下还剩多久？")
        # Background sound alone cannot indefinitely suppress a completed input.
        await live.handle(caption("下一句", 3100))
        for _ in range(5):
            now[0] += 0.81
            await client.stream_audio(b"\x00\x10" * 512)
            await live.dialogue.settle()
        assert client.on_input_transcript.await_count == 2
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "provider,model", [("openai", "gpt-live-1.2"), ("gemini", "gemini-live-1")]
)
async def test_live_activation_wakes_once_and_releases_paid_connection(
    monkeypatch, provider, model
):
    from main_logic.core.live_activation import defer_live_start
    from tests.support.asr_fakes import _CoreActivationFactory, _Runtime
    from tests.unit.asr_runtime._scenarios import _wait_for_activation_output

    host = _Runtime()
    host.is_active = True
    host._asr_route_mode = "native"
    host.session = client = make_client(model, provider)
    host._restart_message_handler_after_session_reconnect = AsyncMock(return_value=True)
    assert not defer_live_start(host, client, "manual", native_audio=True)
    factory = _CoreActivationFactory()
    await host.set_voice_session_activation_factory(
        factory, activation_generation="profile"
    )
    assert defer_live_start(host, client, "test", native_audio=True)
    delivered = []
    sockets = []

    if provider == "openai":

        async def dial(*args, **kwargs):
            sock = Socket()
            sockets.append(sock)
            return sock

        monkeypatch.setattr(_openai_live.websockets, "connect", dial)
    else:
        assert _gemini_support._ensure_gemini_sdk()
        monkeypatch.setattr(_gemini_support.genai, "Client", Mock())

        async def dial_sdk(config):
            context = AsyncMock()
            sockets.append(context)
            client._gemini_context_manager = context
            return await context.__aenter__()

        monkeypatch.setattr(client, "_open_gemini_live_session", dial_sdk)
    original_stream = client.stream_audio

    async def stream(frame, **kwargs):
        result = await original_stream(frame, **kwargs)
        delivered.append(frame)
        return result

    monkeypatch.setattr(client, "connect", AsyncMock(wraps=client.connect))
    monkeypatch.setattr(client, "stream_audio", stream)
    frames = [
        int(2000 + k).to_bytes(2, "little", signed=True) * 1600 for k in range(15)
    ]
    try:
        await host._route_microphone_audio(frames[0], sample_rate_hz=16000)
        await asyncio.sleep(0)
        client.connect.assert_not_awaited()
        assert client.ws is None and not delivered
        for frame in frames[1:]:
            await host._route_microphone_audio(frame, sample_rate_hz=16000)
        await _wait_for_activation_output(
            lambda: len(delivered), expected_count=len(frames)
        )
        assert delivered == frames
        client.connect.assert_awaited_once()
        host._restart_message_handler_after_session_reconnect.assert_awaited_once_with(
            client
        )
        activation = factory.runtimes[0]
        await activation.tick(now=activation.idle_deadline + 1)
        async with asyncio.timeout(2):
            while client.ws is not None or not client.waiting_for_voice_activation:
                await asyncio.sleep(0.01)
        assert len(sockets) == 1
        await asyncio.shield(client._close_task)
        if provider == "openai":
            assert sockets[0].closed
            assert sockets[0].sent[-1]["type"] == "session.close"
            assert client.live_usage_final
        else:
            sockets[0].__aexit__.assert_awaited_once()
            assert sockets[
                0
            ].__aenter__.return_value.send_realtime_input.await_count == len(frames)
        for frame in frames:
            await host._route_microphone_audio(frame, sample_rate_hz=16000)
        await _wait_for_activation_output(
            lambda: len(delivered), expected_count=2 * len(frames)
        )
        assert delivered == frames * 2
        assert len(sockets) == 2
    finally:
        await host.set_voice_session_activation_factory(
            None, activation_generation="off"
        )
        await client.close()


@pytest.mark.asyncio
async def test_live_standby_does_not_affect_other_providers_or_shadow(monkeypatch):
    from main_logic.core.live_activation import defer_live_start

    host = SimpleNamespace(
        _voice_session_activation_factory=SimpleNamespace(enforce=True)
    )
    for model, provider in [
        ("gpt-realtime-2.1", "openai"),
        ("gemini-3.8-live", "gemini"),
        ("gpt-live-1.2", "local"),
    ]:
        client = make_client(model, provider)
        assert not defer_live_start(host, client, "test", native_audio=True)
        await client.close()
    host._voice_session_activation_factory.enforce = False
    client = make_client()
    assert not defer_live_start(host, client, "test", native_audio=True)
    await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "provider,flag,model",
    [
        ("openai", "NEKO_OPENAI_LIVE", "gpt-realtime-2.1"),
        ("gemini", "NEKO_GEMINI_LIVE_1", "gemini-3.8-live"),
    ],
)
async def test_live_start_does_not_dial_before_voice_activation(
    monkeypatch, provider, flag, model
):
    from main_logic.core import lifecycle
    from tests.unit.test_session_llm_start_paths import _make_manager, _new_dialog_task

    host = _make_manager(monkeypatch, input_mode="audio")
    monkeypatch.setattr(lifecycle, "OmniRealtimeClient", OmniRealtimeClient)
    monkeypatch.setenv(flag, "1")
    host.core_api_type = provider
    host._config_manager._model_configs["realtime"].update(
        model=model,
        api_type=provider,
        base_url="wss://api.openai.com/v1/realtime" if provider == "openai" else "",
    )
    host._voice_session_activation_factory = SimpleNamespace(enforce=True)
    connect = AsyncMock()
    monkeypatch.setattr(OmniRealtimeClient, "connect", connect)
    await host._start_session_start_llm(
        "audio",
        await host._config_manager.aget_core_config(),
        await host._config_manager.aget_model_api_config("realtime"),
        asyncio.create_task(_new_dialog_task()),
        0.0,
    )
    try:
        assert host.session.waiting_for_voice_activation
        assert "MEMORY" in host.session.instructions
        assert host.session.ws is None
        connect.assert_not_awaited()
    finally:
        await host._close_owned_session(host.session)


@pytest.mark.asyncio
async def test_live_late_handshake_cannot_survive_session_change(monkeypatch):
    from main_logic.core.live_activation import defer_live_start, resume_live
    from tests.support.asr_fakes import _Runtime

    host = _Runtime()
    host.is_active = True
    host._asr_route_mode = "native"
    host.session = client = make_client()
    host._voice_session_activation_required = True
    assert defer_live_start(host, client, "test", native_audio=True)
    sock = Socket()

    async def replace_session(*args, **kwargs):
        host.session = object()
        return sock

    monkeypatch.setattr(_openai_live.websockets, "connect", replace_session)
    assert await resume_live(host, client, None) is False
    assert sock.closed and client.ws is None
    assert [e["type"] for e in sock.sent] == ["session.start", "session.close"]


@pytest.mark.asyncio
async def test_external_voice_supplies_only_current_delegation_without_replaying_user(
    monkeypatch,
):
    client, sock = await open_client(monkeypatch)
    owner = SimpleNamespace(
        current=lambda: True,
        component=lambda _: SimpleNamespace(
            read=lambda: {"mode": "work", "work": {"remaining_s": 45}}
        ),
    )
    host = SimpleNamespace(session=client, _role_runtime=owner)
    client.on_live_delegation = AsyncMock(side_effect=_live_delegate(host, client))
    now = [300.0]
    try:
        live = client.ws
        live.dialogue.clock = lambda: now[0]
        await client.submit_external_voice_turn("还要几分钟？", turn_id="a")
        await live.handle(_live_receipt(sock.sent[-1], 299900))
        await live.handle(delegation("lookup", offset=300000))
        await asyncio.wait_for(asyncio.gather(*live.pending), 0.5)
        assert client.on_live_delegation.await_args.args[0].transcript == "还要几分钟？"
        assert sock.sent[-1]["delegation_id"] == "lookup"
        assert json.loads(sock.sent[-1]["content"])["timer"] == {"remaining_s": 45}
        client.on_input_transcript.assert_not_awaited()
        now[0] += 16
        await live.handle(delegation("expired", offset=316000))
        await asyncio.wait_for(asyncio.gather(*live.pending), 0.5)
        client.on_live_delegation.assert_awaited_once()
        await client.submit_external_voice_turn("第一问", turn_id="b")
        await live.handle(delegation("old", offset=317000))
        await client.submit_external_voice_turn("第二问", turn_id="c")
        await live.handle(_live_receipt(sock.sent[-1], 318000))
        await live.handle(delegation("late-first", offset=317000))
        await asyncio.wait_for(asyncio.gather(*live.pending), 0.5)
        client.on_live_delegation.assert_awaited_once()
        client.on_input_transcript.assert_not_awaited()
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("language", ["en", "zh"])
async def test_live_default_proactive_uses_localized_prompt_and_obeys_guards(
    monkeypatch, language
):
    from main_logic.omni_realtime_client._responses import _proactive_text_instruction

    client, sock = await open_client(monkeypatch)
    try:
        assert not await client.prompt_ephemeral(
            language=language, session_owned=lambda: False
        )
        assert not await client.prompt_ephemeral(
            language=language, user_turn_active=lambda: True
        )
        assert len(sock.sent) == 1
        request = asyncio.create_task(client.prompt_ephemeral(language=language))
        await asyncio.sleep(0)
        assert not request.done()
        assert sock.sent[-1]["type"] == "session.commentary.append"
        assert sock.sent[-1]["content"] == _proactive_text_instruction(
            language, has_vision=False
        )
        await client.ws.handle(_live_receipt(sock.sent[-1], 100))
        assert not request.done()
        await client.ws.handle(
            {"type": "session.output_audio.delta", "delta": "AQI=", "start_ms": 120}
        )
        assert await asyncio.wait_for(request, 1)
        await client.handle_interruption()
        assert client.ws.dialogue.muted
        client._ai_recent_activity_time = 0
        explicit = asyncio.create_task(
            client.prompt_ephemeral(" 指定文字 ", language=language)
        )
        await asyncio.sleep(0)
        assert sock.sent[-1]["content"] == "指定文字"
        tail = {"type": "session.output_audio.delta", "delta": "AQI=", "start_ms": 180}
        await client.ws.handle(tail)
        await client.ws.handle(_live_receipt(sock.sent[-1], 200))
        await client.ws.handle(tail)
        await client.ws.handle(caption("old", 170, user=False))
        assert client.on_audio_delta.await_count == 1
        client.on_output_transcript.assert_not_awaited()
        await client.ws.handle(caption("new", 205, user=False))
        await client.ws.handle(
            {"type": "session.output_audio.delta", "delta": "AQI=", "start_ms": 210}
        )
        assert await asyncio.wait_for(explicit, 1)
        await client.ws.handle(tail)
        assert client.on_audio_delta.await_count == 2
        client.on_output_transcript.assert_awaited_once_with("new", True)
        client.on_response_done.assert_not_awaited()
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("overlap", [False, True])
async def test_live_handoff_only_consumes_the_exchange_input(monkeypatch, overlap):
    client, _ = await open_client(monkeypatch)
    try:
        live = client.ws
        now = [0.0]
        live.dialogue.clock = lambda: now[0]
        client._note_voice_handoff_input_open()
        await live.handle(caption("hello"))
        if overlap:
            await live.dialogue.audio(b"\x01\x00" * 480)
            client._note_voice_handoff_input_open()
            await live.handle(caption("there", 120))
        await live.dialogue.commit_input()
        await live.handle(caption("hi", user=False))
        now[0] += 1
        await live.dialogue.settle()
        assert client.can_handoff_voice_input()
        client._note_voice_handoff_input_open()
        await live.handle(caption("next", 1100))
        await live.handle(caption("ok", 1200, user=False))
        client._note_voice_handoff_input_open()
        now[0] += 1
        await live.dialogue.settle()
        assert not client.can_handoff_voice_input()
        assert client._voice_handoff_input_open
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", ["completed", "interrupted", "unknown"])
async def test_live_plugin_observation_closes_only_visible_reply(monkeypatch, ending):
    from main_logic.core import turn
    from main_logic.omni_realtime_client import _transport
    from tests.unit.test_offline_late_completion_turn_ownership import _core_manager

    facts = []

    def observe(name, *, fact, payload):
        facts.append((fact, payload))

    for module in (turn, _transport):
        monkeypatch.setattr(
            module, "schedule_conversation_fact_observed_best_effort", observe
        )
    client, _ = await open_client(monkeypatch)
    manager = _core_manager()
    del manager.send_character_response
    manager.session = client
    client.lanlan_name = manager.lanlan_name
    manager._fire_task = lambda coro: coro.close()
    client.on_output_transcript = manager.handle_output_transcript
    try:
        live = client.ws
        now = [0.0]
        live.dialogue.clock = lambda: now[0]
        await live.handle(caption("he", user=False))
        await live.handle(caption("llo", 110, user=False))
        assert [kind for kind, _ in facts] == ["reply.started"]
        if ending == "interrupted":
            await client.handle_interruption()
        elif ending == "completed":
            now[0] += 1
            await live.dialogue.settle()
        await client.close()
        assert [kind for kind, _ in facts] == ["reply.started", "reply.closed"]
        assert facts[0][1]["reply_id"] == facts[1][1]["reply_id"]
        assert facts[1][1]["close_reason"] == ending
        assert facts[0][1]["origin"] is None
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("base", "warn"),
    [
        ("wss://example.invalid/v1/realtime", False),
        ("ws://127.0.0.1:8000/v1/realtime", False),
        ("ws://localhost/v1/realtime", False),
        ("ws://[::1]/v1/realtime", False),
        ("ws://192.168.1.30/v1/realtime", True),
        ("ws://example.invalid/v1/realtime", True),
    ],
)
async def test_live_plaintext_notice_at_voice_start(monkeypatch, base, warn):
    from main_logic.core import lifecycle
    from tests.unit.test_session_llm_start_paths import _make_manager, _new_dialog_task

    host = _make_manager(monkeypatch, input_mode="audio")
    monkeypatch.setattr(lifecycle, "OmniRealtimeClient", OmniRealtimeClient)
    host.core_api_type = "openai"
    host._config_manager._model_configs["realtime"].update(
        model="gpt-live-1.2",
        api_type="openai",
        base_url=base,
    )
    host.send_status = AsyncMock()
    sock = Socket()
    dial = AsyncMock(return_value=sock)
    monkeypatch.setattr(_openai_live.websockets, "connect", dial)
    await host._start_session_start_llm(
        "audio",
        await host._config_manager.aget_core_config(),
        await host._config_manager.aget_model_api_config("realtime"),
        asyncio.create_task(_new_dialog_task()),
        0.0,
    )
    try:
        dial.assert_awaited_once()
        assert (
            dial.await_args.args[0] == base.removesuffix("/realtime") + "/live/sessions"
        )
        notices = [
            json.loads(call.args[0]) for call in host.send_status.await_args_list
        ]
        assert notices == ([{"code": "LIVE_PLAINTEXT_CONNECTION"}] if warn else [])
    finally:
        await host._close_owned_session(host.session)


@pytest.mark.asyncio
async def test_live_malformed_prime_frame_is_a_connection_failure(monkeypatch):
    client, sock = await open_client(monkeypatch)
    try:
        with monkeypatch.context() as patch:
            patch.setattr(sock, "recv", AsyncMock(return_value="{"))
            with pytest.raises(ConnectionError, match="control frame"):
                await client.prime_context("passive update", skipped=True)
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_live_request_waits_past_a_blank_caption_for_the_words(monkeypatch):
    """Only the real words end an utterance. A blank one settles without an answer."""
    client, _ = await open_client(monkeypatch)
    live = client.ws
    clock = [0.0]
    live.dialogue.clock = lambda: clock[0]
    client.on_live_delegation = AsyncMock(return_value=LiveResult("current fact"))

    async def settle():
        for _ in range(6):
            clock[0] += 1.1
            await live.dialogue.settle()

    try:
        await live.handle(caption(" "))
        await settle()
        assert not live.dialogue.user.parts and not live.dialogue.input_ready.is_set()
        await live.handle(delegation())
        await asyncio.sleep(0)
        assert live.pending
        client.on_live_delegation.assert_not_awaited()
        await live.handle(caption("what time is it", 50))
        await settle()
        async with asyncio.timeout(3):
            await asyncio.gather(*live.pending)
        assert client.on_live_delegation.await_args.args[0].transcript == "what time is it"
    finally:
        await client.close()


# ---------------------------------------------------------------------------
# Merged from test_openai_live_close.py
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_close_reclaims_reader_without_waiting_for_host_task(monkeypatch):
    client, sock = await open_client(monkeypatch)
    live = client.ws
    released = asyncio.Event()
    callback = asyncio.Event()

    async def host_loop():
        await client.handle_messages()
        # Host work may itself wait for the transport to finish closing.
        callback.set()
        await released.wait()

    recv = sock.recv
    closing = asyncio.Event()
    send = sock.send

    async def hold_recv():
        await closing.wait()
        return await recv()

    async def signal_close(raw):
        await send(raw)
        closing.set()

    monkeypatch.setattr(sock, "recv", hold_recv)
    monkeypatch.setattr(sock, "send", signal_close)
    owner = asyncio.create_task(host_loop())
    try:
        await asyncio.sleep(0)
        assert live.receiver is owner
        sock.incoming.put_nowait({"type": "session.output_audio.delta", "delta": "AAE="})
        # Detach immediately, before the reader can consume the tail frame.
        await asyncio.wait_for(client.close(), 1)
        assert callback.is_set()
        assert client.live_usage_final
        assert live.closed.is_set() and sock.closed
        assert not owner.done()
    finally:
        closing.set()
        released.set()
        await owner
        await client.close()
