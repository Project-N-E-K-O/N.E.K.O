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
"""Live activation, interrupted speech and callback delivery across the host boundary."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
import pytest

from main_logic.omni_realtime_client import _gemini_support
from main_logic.omni_realtime_client._live_dialogue import LiveResult
from tests.unit.test_voice_live_sessions import (
    _live_receipt,
    caption,
    delegation,
    make_client,
    open_client,
)


def _observe_drain(client):
    """Signal only when the actual parking loop sees a pending reply."""
    entered = asyncio.Event()
    pending = client.live_reply_pending

    def probe(**options):
        result = pending(**options)
        if result:
            entered.set()
        return result

    client.live_reply_pending = probe
    return entered


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["openai", "gemini"])
async def test_live_standby_waits_for_the_current_reply_without_blocking_reactivation(
    monkeypatch, provider
):
    from main_logic.core.live_activation import park_live
    from main_logic.voice_input.activation import ActivationState
    from tests.unit.test_plugin_reply_observation import _event, _dispatch

    if provider == "openai":
        client, sock = await open_client(monkeypatch)
        now = [1.0]
        client.ws.dialogue.clock = lambda: now[0]
        await client.ws.handle(caption("first", user=False))
    else:
        assert _gemini_support._ensure_gemini_sdk()
        from main_logic.omni_realtime_client import _responses

        now = [100.0]
        clock = Mock(wraps=_responses.time)
        clock.time = lambda: now[0]
        monkeypatch.setattr(_responses, "time", clock)
        monkeypatch.setattr(_gemini_support, "time", clock)
        client = make_client("gemini-live-1", "gemini")
        client.on_text_delta = client.on_output_transcript
        sock = AsyncMock()
        client._gemini_session = client.ws = sock
        client._gemini_context_manager = AsyncMock()
        client._on_connection_attached()
        await _dispatch(client, sock, _event(text="first"))
    runtime = SimpleNamespace(
        state=ActivationState.WAITING, output_inflight=False, pending_output_bytes=0
    )
    host = SimpleNamespace(
        session=client,
        _voice_session_activation_runtime=runtime,
        _capture_voice_session_activation_generation=lambda: 1,
        _core_voice_session_swap_lock=asyncio.Lock(),
    )
    draining = _observe_drain(client)
    task = asyncio.create_task(
        park_live(host, client, 1, runtime, client._connection_generation)
    )
    try:
        assert client.is_active_response()
        await asyncio.wait_for(draining.wait(), 1)
        assert not client.waiting_for_voice_activation
        assert not host._core_voice_session_swap_lock.locked()
        if provider == "openai":
            await client.ws.handle(caption(" last", 110, user=False))
            now[0] += 1
            await client.ws.dialogue.settle()
        else:
            await _dispatch(client, sock, _event(text=" last"))
            await _dispatch(client, sock, _event(complete=True))
            draining.clear()
            await asyncio.wait_for(draining.wait(), 1)
            now[0] += client._ai_recent_activity_window / 2
            assert client.ws is sock
            late = _event()
            late.server_content.model_turn = SimpleNamespace(
                parts=[SimpleNamespace(inline_data=SimpleNamespace(data=b"ab"))]
            )
            await _dispatch(client, sock, late)
            client.on_audio_delta.assert_awaited_once_with(b"ab")
            now[0] += client._ai_recent_activity_window * 0.75
            draining.clear()
            await asyncio.wait_for(draining.wait(), 1)
            now[0] += client._ai_recent_activity_window
        await asyncio.wait_for(task, 1)
        assert client.waiting_for_voice_activation and client.ws is None
        assert (
            "".join(c.args[0] for c in client.on_output_transcript.await_args_list)
            == "first last"
        )
        client.on_response_done.assert_awaited_once()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["reactivated", "unavailable", "fatal", "done"])
async def test_live_standby_rechecks_reply_after_lock_and_does_not_park_successor(
    monkeypatch, outcome
):
    from main_logic.core.live_activation import park_live
    from main_logic.voice_input.activation import ActivationState

    client, sock = await open_client(monkeypatch)
    lock = asyncio.Lock()
    runtime = SimpleNamespace(
        state=ActivationState.WAITING, output_inflight=False, pending_output_bytes=0
    )
    host = SimpleNamespace(
        session=client,
        _voice_session_activation_runtime=runtime,
        _capture_voice_session_activation_generation=lambda: 1,
        _core_voice_session_swap_lock=lock,
    )
    async with lock:
        task = asyncio.create_task(
            park_live(host, client, 1, runtime, client._connection_generation)
        )
        await asyncio.sleep(0)
        await client.ws.handle(caption("still speaking", user=False))
    try:
        await asyncio.sleep(0)
        assert not client.waiting_for_voice_activation
        if outcome == "reactivated":
            runtime.state = ActivationState.ACTIVE
        elif outcome == "unavailable":
            runtime.state = ActivationState.UNAVAILABLE
        elif outcome == "fatal":
            client._fatal_error_occurred = True
        else:
            await client.handle_interruption()
        await asyncio.wait_for(task, 1)
        assert sock.closed == (outcome != "reactivated")
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await client.close()


@pytest.mark.asyncio
async def test_live_standby_covers_gap_between_delegate_and_output(monkeypatch):
    from main_logic.core.live_activation import park_live
    from main_logic.voice_input.activation import ActivationState

    client, sock = await open_client(monkeypatch)
    runtime = SimpleNamespace(
        state=ActivationState.WAITING, output_inflight=False, pending_output_bytes=0
    )
    host = SimpleNamespace(
        session=client,
        _voice_session_activation_runtime=runtime,
        _capture_voice_session_activation_generation=lambda: 1,
        _core_voice_session_swap_lock=asyncio.Lock(),
    )
    running = asyncio.Event()
    release = asyncio.Event()

    async def lookup(request):
        running.set()
        await release.wait()
        return LiveResult("ready", announce=True)

    client.on_live_delegation = lookup
    live = client.ws
    await live.handle(caption("查询计时"))
    await live.dialogue.commit_input()
    await live.handle(delegation())
    await asyncio.wait_for(running.wait(), 1)
    task = asyncio.create_task(
        park_live(host, client, 1, runtime, client._connection_generation)
    )
    try:
        await asyncio.sleep(0)
        assert not client.waiting_for_voice_activation
        release.set()
        await asyncio.gather(*live.pending)
        assert sock.sent[-1]["type"] == "session.commentary.append"
        assert client.live_reply_pending()
        await live.handle(caption("结果", user=False))
        await client.handle_interruption()
        await asyncio.wait_for(task, 1)
        assert sock.closed
    finally:
        release.set()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await client.close()


@pytest.mark.asyncio
async def test_live_stalled_reply_cannot_keep_paid_socket_open(monkeypatch):
    from main_logic.core import live_activation
    from main_logic.voice_input.activation import ActivationState

    client, sock = await open_client(monkeypatch)
    runtime = SimpleNamespace(
        state=ActivationState.WAITING, output_inflight=False, pending_output_bytes=0
    )
    host = SimpleNamespace(
        session=client,
        _voice_session_activation_runtime=runtime,
        _capture_voice_session_activation_generation=lambda: 1,
        _core_voice_session_swap_lock=asyncio.Lock(),
    )
    try:
        await client.ws.handle(caption("missing terminal", user=False))
        monkeypatch.setattr(live_activation, "_REPLY_STALL_SECONDS", 0)
        await asyncio.wait_for(
            live_activation.park_live(
                host, client, 1, runtime, client._connection_generation
            ),
            1,
        )
        assert sock.closed
        client.on_response_done.assert_not_awaited()
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_live_long_updates_round_trip_and_only_ask_once(monkeypatch):
    client, sock = await open_client(monkeypatch)
    from utils.tokenize import count_tokens

    text = '一段很长的中文问题🙂"\n' * 130
    try:
        await client.prime_context(text, skipped=True)
        parts = sock.sent[1:]
        assert len(parts) > 1 and all(count_tokens(p["content"]) <= 500 for p in parts)
        assert "".join(p["content"] for p in parts) == text
        assert all(p["type"] == "session.thinking.append" for p in parts)
        start = len(sock.sent)
        await client.submit_external_voice_turn(text, turn_id="long")
        prompts = [p["content"] for p in sock.sent[start:]]
        assert len(prompts) > 1 and all(count_tokens(p) <= 500 for p in prompts)
        assert (
            "".join(
                json.JSONDecoder().raw_decode(p[p.index('"') :])[0] for p in prompts
            )
            == text
        )
        assert sum("Reply aloud now." in p for p in prompts) == 1
        assert prompts[-1].endswith("Reply aloud now.")
        start = len(sock.sent)
        sock.confirm_announcements = True
        await client.prime_context(text, skipped=False)
        updates = sock.sent[start:]
        assert all(count_tokens(u["content"]) <= 500 for u in updates)
        assert sum(u["type"] == "session.commentary.append" for u in updates) == 1
        assert updates[-1]["type"] == "session.commentary.append"
        assert "".join(u["content"].split(": ", 1)[1] for u in updates) == text
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["callback", "array", "usage", "delegation"])
async def test_live_receiver_recovers_from_bad_frames_and_callback_failures(
    monkeypatch, failure
):
    client, sock = await open_client(monkeypatch)
    client._schedule_connection_error = Mock()
    client.on_audio_delta = AsyncMock(side_effect=RuntimeError("synthetic"))
    bad = {
        "array": [],
        "usage": {"type": "session.usage.updated", "usage": []},
        "delegation": {"type": "session.delegation.created", "delegation": []},
        "callback": {"type": "session.output_audio.delta", "delta": "AQI="},
    }
    await sock.incoming.put(bad[failure])
    try:
        await asyncio.wait_for(client.handle_messages(), 2)
        assert sock.closed and client.ws is None
        client._schedule_connection_error.assert_called_once()
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_live_declined_reply_does_not_leave_active_or_fire_completion(
    monkeypatch,
):
    client, _ = await open_client(monkeypatch)
    client.on_new_message = AsyncMock(return_value=False)
    try:
        await client.ws.handle({"type": "session.output_audio.delta", "delta": "AQI="})
        assert not client.is_active_response()
        assert not client.ws.dialogue.speaking
        await client.ws.handle(caption("继续"))
        await client.ws.dialogue.commit_input()
        await client.ws.dialogue.settle()
        client.on_response_done.assert_not_awaited()
        client.on_audio_delta.assert_not_awaited()
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_delegation_before_second_native_caption_never_uses_first(monkeypatch):
    client, _ = await open_client(monkeypatch)
    client.on_live_delegation = AsyncMock(return_value=None)
    try:
        live = client.ws
        await live.handle(caption("第一问"))
        await live.dialogue.commit_input()
        client._note_voice_handoff_input_open()
        await live.handle(delegation("next", offset=450))
        await asyncio.sleep(0.01)
        client.on_live_delegation.assert_not_awaited()
        await live.handle(caption("第二问", 300))
        await live.dialogue.commit_input()
        await asyncio.wait_for(asyncio.gather(*live.pending), 1)
        assert client.on_live_delegation.await_args.args[0].transcript == "第二问"
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_live_typed_turn_drops_previous_audio_until_matching_receipt(monkeypatch):
    client, sock = await open_client(monkeypatch)
    try:
        live = client.ws
        await client.submit_external_voice_turn("first", turn_id="a")
        first = sock.sent[-1]
        await client.submit_external_voice_turn("second", turn_id="b")
        second = sock.sent[-1]
        await live.handle(_live_receipt(first, 500))
        await live.handle({"type": "session.output_audio.delta", "delta": "AQI="})
        await live.handle(_live_receipt(second, 1000))
        await live.handle(
            {"type": "session.output_audio.delta", "delta": "AQI=", "start_ms": 960}
        )
        client.on_audio_delta.assert_not_awaited()
        await live.handle(
            {"type": "session.output_audio.delta", "delta": "AwQ=", "start_ms": 1100}
        )
        client.on_audio_delta.assert_awaited_once_with(b"\3\4")
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "result",
    [
        "audio",
        "closed",
        "rejected",
        "interrupted",
        "discarded",
        "tts_closed",
        "tts_sent",
        "untimed_disconnect",
        "retired",
    ],
)
async def test_live_callback_requires_output_before_dequeuing(monkeypatch, result):
    from main_logic.core import LLMSessionManager
    from tests.unit.test_proactive_sm_integration import _make_mgr

    client, sock = await open_client(monkeypatch)
    client.on_sid_rotate = AsyncMock()
    manager = _make_mgr(session=client)
    manager._schedule_proactive_retry = Mock()
    if result == "discarded":
        client.on_audio_delta = AsyncMock(return_value=None)
    if result.startswith("tts_"):
        manager.use_tts = True
        client._native_audio = False
        client.on_audio_delta = manager.handle_audio_data
        client.get_host_turn_id = manager.read_current_speech_id
        manager.current_speech_id = "tts-notice"
    item = {
        "_callback_delivery_id": "proof",
        "status": "completed",
        "summary": "测试完成",
    }
    manager.pending_agent_callbacks = [item]
    manager.pending_extra_replies = [dict(item, origin="task_result")]
    task = asyncio.create_task(LLMSessionManager.trigger_agent_callbacks(manager))
    try:
        async with asyncio.timeout(2):
            while len(sock.sent) == 1 and not task.done():
                await asyncio.sleep(0.005)
        if task.done():
            await task
        notice = sock.sent[-1]
        assert notice["type"] == "session.commentary.append"
        assert manager.pending_agent_callbacks and manager.pending_extra_replies
        if result == "rejected":
            await client.ws.handle(
                {
                    "type": "error",
                    "error": {
                        "type": "invalid_request_error",
                        "client_event_id": notice["event_id"],
                    },
                }
            )
            assert not sock.closed
        else:
            await client.ws.handle(_live_receipt(notice, 100))
            assert not task.done()
            if result == "closed":
                await client.close()
            elif result == "untimed_disconnect":
                await client.ws.handle(
                    {"type": "session.output_audio.delta", "delta": "AQI="}
                )
                client.on_audio_delta.assert_awaited_once()
                await client.ws.handle(caption("old", 50, user=False))
                assert not client.ws.updates.notice.done()
                await client.close()
            elif result == "interrupted":
                await client.handle_interruption()
            else:
                if result == "retired":
                    # Host unbinds the session before the connection closes.
                    manager.session = None
                await client.ws.handle(
                    {
                        "type": "session.output_audio.delta",
                        "delta": "AQI=",
                        "start_ms": 130,
                    }
                )
                if result in ("discarded", "tts_closed", "tts_sent"):
                    assert not client.ws.updates.notice.done()
                    if result != "tts_sent":
                        await client.close()
                    else:
                        await client.ws.handle(caption("完成了", 140, user=False))
                        sid = manager.current_speech_id
                        assert sid
                        manager._tts_output_is_current = lambda: True
                        assert not await manager.send_speech(b"abc", speech_id=sid)
                        from starlette.websockets import WebSocketState

                        manager.websocket = SimpleNamespace(
                            client_state=WebSocketState.CONNECTED
                        )
                        manager._audio_chunk_header = Mock(return_value={})
                        manager._write_audio_frame = AsyncMock()
                        manager._speech_output_total = 0
                        assert await manager.send_speech(b"abc", speech_id="stale")
                        assert not client.ws.updates.notice.done()
                        assert await manager.send_speech(b"abc", speech_id=sid)
        await asyncio.wait_for(task, 1)
        delivered = result in ("audio", "tts_sent")
        assert bool(manager.pending_agent_callbacks) != delivered
        assert bool(manager.pending_extra_replies) != delivered
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await client.close()


@pytest.mark.asyncio
async def test_live_rejected_handshake_is_retried_once_then_reports_unavailable(
    monkeypatch,
):
    from main_logic.core.live_activation import defer_live_start
    from main_logic.voice_input.activation import ActivationState
    from tests.support.asr_fakes import _CoreActivationFactory, _Runtime
    from websockets.exceptions import InvalidHandshake

    host = _Runtime()
    host._asr_route_mode = "native"
    host.is_active = True
    host.session = client = make_client()
    factory = _CoreActivationFactory()
    await host.set_voice_session_activation_factory(
        factory, activation_generation="profile"
    )
    assert defer_live_start(host, client, "test", native_audio=True)
    monkeypatch.setattr(
        client, "connect", AsyncMock(side_effect=InvalidHandshake("denied"))
    )
    try:
        for _ in range(18):
            await asyncio.sleep(0)
            await host._route_microphone_audio(b"\xd0\x07" * 1600, sample_rate_hz=16000)
        async with asyncio.timeout(2):
            while factory.runtimes[0].state != ActivationState.UNAVAILABLE:
                await asyncio.sleep(0.01)
        assert client.connect.await_count == 2
        assert client.ws is None
        assert host._voice_session_activation_status[-1] == "output_not_sent"
        assert client.waiting_for_voice_activation
    finally:
        await host.set_voice_session_activation_factory(
            None, activation_generation="off"
        )
        await client.close()


@pytest.mark.asyncio
async def test_live_dsp_loss_stops_idle_connection(monkeypatch):
    from tests.support.asr_fakes import _CoreActivationFactory, _Runtime

    host = _Runtime()
    host._asr_route_mode = "native"
    host.is_active = True
    host.session, sock = await open_client(monkeypatch)
    factory = _CoreActivationFactory()
    await host.set_voice_session_activation_factory(
        factory, activation_generation="profile"
    )
    factory.noise_reduction_enabled = True
    host._voice_input_noise_reduction_enabled = True
    try:
        await host._route_microphone_audio(
            b"\xd0\x07" * 1600, sample_rate_hz=16000, rnnoise_available=False
        )
        async with asyncio.timeout(2):
            while not sock.closed:
                await asyncio.sleep(0.01)
        assert host.session.waiting_for_voice_activation
        assert host._voice_session_activation_degraded
    finally:
        await host.set_voice_session_activation_factory(
            None, activation_generation="off"
        )
        await host.session.close()


@pytest.mark.asyncio
async def test_live_local_registration_does_not_claim_remote_tools(monkeypatch):
    from main_logic.tool_calling import ToolDefinition
    from main_logic.core.tool_dispatch import ToolDispatchCoordinator

    client, sock = await open_client(monkeypatch)
    tool = ToolDefinition(name="testing", description="synthetic")
    host = SimpleNamespace(
        _tool_sync_lock=asyncio.Lock(),
        tool_registry=SimpleNamespace(all=lambda: [tool]),
        session=client,
        pending_session=None,
        _make_tool_call_handler=lambda _: AsyncMock(),
    )
    try:
        sync = ToolDispatchCoordinator(host)._sync_tools_to_active_session
        await sync()
        # Refreshing the remaining local definitions after a removal is a no-op on Live.
        await sync(raise_on_failure=True)
        assert not client.has_tools()
        assert len(sock.sent) == 1
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_old_append_rejection_cannot_cancel_a_new_live_nudge(monkeypatch):
    client, sock = await open_client(monkeypatch)
    try:
        # A fire-and-forget delegate can be rejected while a notice is pending.
        submitted = await client.ws.append("previous", delegation_id="earlier")
        assert submitted
        old = sock.sent[-1]
        pending = asyncio.create_task(client.prompt_ephemeral("now"))
        await asyncio.sleep(0)
        live = client.ws
        await live.handle(
            {
                "type": "error",
                "error": {
                    "type": "invalid_request_error",
                    "client_event_id": old["event_id"],
                },
            }
        )
        assert not pending.done()
        await live.handle(_live_receipt(sock.sent[-1], 100))
        await live.handle(
            {"type": "session.output_audio.delta", "delta": "AQI=", "start_ms": 120}
        )
        assert await asyncio.wait_for(pending, 1)
        with pytest.raises(ConnectionError):
            await live.handle(
                {
                    "type": "error",
                    "error": {
                        "type": "invalid_request_error",
                        "client_event_id": "unowned",
                    },
                }
            )
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["nudge", "callback"])
async def test_live_microphone_can_interrupt_while_waiting_for_speech_receipt(
    monkeypatch, kind
):
    from main_logic.core import LLMSessionManager
    from main_logic.omni_realtime_client import OmniRealtimeClient, _openai_live
    from tests.unit.test_proactive_sm_integration import _make_mgr
    from tests.unit.test_voice_live_sessions import Socket

    host = _make_mgr()
    socket = Socket()
    monkeypatch.setattr(
        _openai_live.websockets, "connect", AsyncMock(return_value=socket)
    )
    host.session = client = OmniRealtimeClient(
        "wss://example.invalid/v1/realtime",
        "test",
        model="gpt-live-1.2",
        api_type="openai",
        turn_admission_lock=host._voice_proactive_inject_lock,
        on_sid_rotate=AsyncMock(),
        noise_reduction_enabled=False,
    )
    host.is_active = True
    host.is_goodbye_silent = lambda: False
    host._takeover_active = host.is_hot_swap_imminent = False
    host._independent_asr_user_turn_active = lambda: False
    host._schedule_proactive_retry = Mock()
    await client.connect("test")
    if kind == "nudge":
        call = LLMSessionManager.trigger_voice_proactive_nudge(host)
    else:
        item = {
            "_callback_delivery_id": "live",
            "status": "completed",
            "summary": "done",
        }
        host.pending_agent_callbacks = [item]
        host.pending_extra_replies = [dict(item, origin="task_result")]
        call = LLMSessionManager.trigger_agent_callbacks(host)
    task = asyncio.create_task(call)
    try:
        async with asyncio.timeout(1):
            while len(socket.sent) == 1 and not task.done():
                await asyncio.sleep(0)
        if task.done():
            await task
        assert socket.sent[-1]["type"] == "session.commentary.append"
        assert not task.done()
        await asyncio.wait_for(client.stream_audio(b"\x00\x10" * 2048), 0.5)
        assert socket.sent[-1]["type"] == "session.input_audio.append"
        assert not await asyncio.wait_for(task, 1)
        if kind == "callback":
            assert host.pending_agent_callbacks and host.pending_extra_replies
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await client.close()


@pytest.mark.asyncio
async def test_live_loud_tail_before_quiet_commit_does_not_lose_delegation(monkeypatch):
    client, _ = await open_client(monkeypatch)
    client.on_live_delegation = AsyncMock(return_value=LiveResult("ready"))
    live = client.ws
    try:
        await client.stream_audio(b"\x00\x10" * 1600)
        await live.handle(caption("还有多久"))
        await client.stream_audio(b"\x00\x10" * 1600)
        await live.dialogue.commit_input()
        await live.handle(delegation("tail", offset=230))
        await asyncio.wait_for(asyncio.gather(*live.pending), 0.5)
        assert client.on_live_delegation.await_args.args[0].transcript == "还有多久"
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_live_cancelled_notice_cannot_unmute_on_late_receipt(monkeypatch):
    client, sock = await open_client(monkeypatch)
    try:
        request = asyncio.create_task(client.prompt_ephemeral("notice"))
        await asyncio.sleep(0)
        notice = sock.sent[-1]
        await client.handle_interruption()
        await client.ws.handle(_live_receipt(notice, 100))
        assert client.ws.dialogue.muted
        assert not await asyncio.wait_for(request, 1)
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_native_delivery_result_requires_a_successful_frame(monkeypatch):
    from starlette.websockets import WebSocketState
    from tests.unit.test_proactive_sm_integration import _make_mgr

    manager = _make_mgr()
    manager.use_tts = False
    manager.audio_resampler = SimpleNamespace(resample_chunk=lambda chunk: chunk)
    manager.send_speech = AsyncMock(return_value=False)
    assert not await manager.handle_audio_data(b"ab")
    manager.websocket = SimpleNamespace(client_state=WebSocketState.CONNECTED)
    assert not await manager.handle_audio_data(b"ab")
    manager.send_speech.return_value = True
    assert await manager.handle_audio_data(b"ab") is True
    manager._takeover_active = True
    assert not await manager.handle_audio_data(b"ab")
    assert manager.send_speech.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("retry", [False, True])
@pytest.mark.parametrize("lifetime", ["current_session", "session_family"])
@pytest.mark.parametrize("timing", ["when_ready", "now"])
async def test_live_wake_drains_context_before_pcm_and_replays_failed_batch(
    monkeypatch, retry, lifetime, timing
):
    from main_logic.core.context_append import ContextAppendMixin
    from main_logic.core.live_activation import defer_live_start, resume_live
    from main_logic.omni_realtime_client import _openai_live
    from tests.support.asr_fakes import _Runtime
    from tests.unit.test_voice_live_sessions import Socket

    class Host(_Runtime, ContextAppendMixin):
        pass

    host = Host()
    host.is_active = True
    host._asr_route_mode = "native"
    host._voice_session_activation_required = True
    host._restart_message_handler_after_session_reconnect = AsyncMock(return_value=True)
    host.session = client = make_client()
    host.session_ready = False
    deferred = defer_live_start(host, client, "persona", native_audio=True)
    assert deferred
    sock, replacement = Socket(), Socket()
    monkeypatch.setattr(
        _openai_live.websockets, "connect", AsyncMock(side_effect=[sock, replacement])
    )
    host.is_preparing_new_session = True
    kwargs = dict(
        source="game.realtime_context",
        role="system",
        timing=timing,
        lifetime=lifetime,
    )
    original_prime = client.prime_context

    async def prime(text, **options):
        if text == "first" and client.ws.socket is sock:
            await host.append_context(**kwargs, text="during", request_id="3")
        if retry and text == "second" and client.ws.socket is sock:
            raise ConnectionError("synthetic")
        await original_prime(text, **options)

    client.prime_context = AsyncMock(side_effect=prime)
    try:
        assert (
            await host.append_context(**kwargs, text="first", request_id="1")
        ).appended
        await host._drain_pending_context_appends_before_ready()
        client.prime_context.assert_not_awaited()
        host.session_ready = True
        assert (
            await host.append_context(**kwargs, text="second", request_id="2")
        ).targets == ("pending_ready",)
        assert client.ws is None
        duplicate = await host.append_context(**kwargs, text="second", request_id="2")
        assert duplicate.deduped and duplicate.targets == ("pending_ready",)
        if retry:
            assert not await resume_live(host, client, None)
            assert client.waiting_for_voice_activation and sock.closed
            assert not any(
                event["type"] == "session.input_audio.append" for event in sock.sent
            )
        resumed = await resume_live(host, client, None)
        assert resumed
        await client.stream_audio(b"ab" * 1600)
        sent = (replacement if retry else sock).sent
        assert [e["type"] for e in sent] == ["session.start"] + [
            "session.thinking.append"
        ] * 3 + ["session.input_audio.append"]
        assert [e["content"] for e in sent[1:-1]] == ["first", "second", "during"]
        assert not host.pending_context_appends
        if lifetime == "session_family":
            assert [entry["text"] for entry in host.next_session_context_messages] == [
                "first",
                "second",
                "during",
            ]
        assert (
            await host.append_context(**kwargs, text="first", request_id="1")
        ).deduped
        await client.close()
        client.waiting_for_voice_activation = True
        delivered = await host.append_context(**kwargs, text="first", request_id="1")
        assert delivered.deduped and not delivered.targets
        assert not host.pending_context_appends
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_live_standby_waits_for_notice_but_releases_after_rejection(monkeypatch):
    from main_logic.core.live_activation import park_live
    from main_logic.voice_input.activation import ActivationState

    client, sock = await open_client(monkeypatch)
    runtime = SimpleNamespace(
        state=ActivationState.WAITING, output_inflight=False, pending_output_bytes=0
    )
    host = SimpleNamespace(
        session=client,
        _voice_session_activation_runtime=runtime,
        _capture_voice_session_activation_generation=lambda: 1,
        _core_voice_session_swap_lock=asyncio.Lock(),
    )
    draining = _observe_drain(client)
    submitted = asyncio.Event()
    original_send = sock.send

    async def signal_sent(raw):
        await original_send(raw)
        submitted.set()

    sock.send = signal_sent
    notice = asyncio.create_task(client.prompt_ephemeral("notice"))
    await asyncio.wait_for(submitted.wait(), 1)
    task = asyncio.create_task(
        park_live(host, client, 1, runtime, client._connection_generation)
    )
    try:
        await asyncio.wait_for(draining.wait(), 1)
        assert not task.done()
        client.ws.updates.finish(False)
        assert not await asyncio.wait_for(notice, 1)
        await asyncio.wait_for(task, 1)
        assert sock.closed and client.waiting_for_voice_activation
    finally:
        task.cancel()
        notice.cancel()
        await asyncio.gather(task, notice, return_exceptions=True)
        await client.close()


@pytest.mark.asyncio
async def test_live_image_notice_keeps_pair_without_repeated_analysis(monkeypatch):
    from tests.unit.test_proactive_sm_integration import _make_mgr

    client, sock = await open_client(monkeypatch)
    manager = _make_mgr(session=client)
    manager._schedule_proactive_retry = Mock()
    manager._stream_cb_media = AsyncMock(return_value=False)
    client.on_sid_rotate = AsyncMock()
    item = {
        "_callback_delivery_id": "image",
        "status": "completed",
        "summary": "result",
        "media_images": ["test"],
    }
    manager.pending_agent_callbacks = [item]
    manager.pending_extra_replies = [dict(item, origin="task_result")]
    try:
        assert not await manager.trigger_agent_callbacks()
        assert (
            manager.pending_agent_callbacks == [item] and manager.pending_extra_replies
        )
        manager._schedule_proactive_retry.assert_not_called()
        client.on_sid_rotate.assert_not_awaited()
        assert len(sock.sent) == 1
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("marker", ["__tts_sentence_done__", "__audio_done__"])
@pytest.mark.parametrize(
    "case", ["matching", "stale", "no_audio", "prior_audio", "interrupted"]
)
async def test_live_raw_tts_requires_sent_audio_and_matching_boundary(
    monkeypatch, marker, case
):
    from tests.unit.test_tts_audio_done_forward import (
        _RecordingWebsocket,
        _make_mgr,
        _run_until_audio_done,
        _stop,
    )

    client, sock = await open_client(monkeypatch)
    client._native_audio = False
    manager = _make_mgr(_RecordingWebsocket())
    manager.session = client
    client.get_host_turn_id = manager.read_current_speech_id
    notice = asyncio.create_task(client.prompt_ephemeral("notice"))
    handler = None
    try:
        await asyncio.sleep(0)
        await client.ws.handle(_live_receipt(sock.sent[-1], 100))
        sid = manager.current_speech_id
        if case != "prior_audio":
            await client.ws.handle(caption("ready", 110, user=False))
        chunks = [] if case == "no_audio" else [b"raw"]
        if case == "interrupted":
            chunks.append(("__interrupt_ack__", 1))
        if case == "stale":
            chunks.append(("__tts_sentence_done__", "other", "before"))
        if marker == "__tts_sentence_done__":
            chunks.append((marker, sid, "ready"))
        chunks.append(("__audio_done__", sid if marker == "__audio_done__" else "end"))
        handler = await _run_until_audio_done(manager, *chunks)
        if case == "matching":
            assert await asyncio.wait_for(notice, 0.5)
        else:
            assert not notice.done()
            assert not client.ws.updates.notice.done()
    finally:
        if handler is not None:
            await _stop(handler)
        notice.cancel()
        await asyncio.gather(notice, return_exceptions=True)
        await client.close()


@pytest.mark.asyncio
async def test_live_notice_timeout_cannot_consume_a_later_receipt(monkeypatch):
    from main_logic.omni_realtime_client import _live_updates

    client, sock = await open_client(monkeypatch)
    try:
        monkeypatch.setattr(_live_updates, "_SPEECH_TIMEOUT", 0.01)
        assert not await client.prompt_ephemeral("expired")
        expired = sock.sent[-1]
        assert not client.live_reply_pending()
        monkeypatch.setattr(_live_updates, "_SPEECH_TIMEOUT", 2)
        request = asyncio.create_task(client.prompt_ephemeral("current"))
        await asyncio.sleep(0)
        await client.ws.handle(_live_receipt(expired, 100))
        assert client.ws.updates.notice_start is None
        await client.ws.handle(_live_receipt(sock.sent[-1], 200))
        await client.ws.handle(
            {"type": "session.output_audio.delta", "delta": "AQI=", "start_ms": 201}
        )
        assert await asyncio.wait_for(request, 1)
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("order", ["audio_first", "caption_first", "separate_replies"])
async def test_live_untimed_primary_audio_needs_matching_caption(monkeypatch, order):
    client, sock = await open_client(monkeypatch)
    live = client.ws
    clock = [0.0]
    live.dialogue.clock = lambda: clock[0]
    request = asyncio.create_task(client.prompt_ephemeral("notice"))
    frame = {"type": "session.output_audio.delta", "delta": "AQI="}
    try:
        await asyncio.sleep(0)
        await live.handle(_live_receipt(sock.sent[-1], 100))
        if order == "caption_first":
            await live.handle(caption("ready", 125, user=False))
            assert not live.updates.notice.done()
            await live.handle(frame)
        else:
            await live.handle(frame)
            client.on_audio_delta.assert_awaited_once()
            assert not live.updates.notice.done()
            await live.handle(caption("old", 50, user=False))
            await live.handle(caption(" ", 105, user=False))
            assert not live.updates.notice.done()
            if order == "separate_replies":
                clock[0] += 2
                await live.dialogue.settle()
            await live.handle(caption("ready", 2000, user=False))
            if order == "separate_replies":
                assert not live.updates.notice.done()
                await live.handle(frame)
        assert await asyncio.wait_for(request, 1)
    finally:
        request.cancel()
        await asyncio.gather(request, return_exceptions=True)
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "outcome", ["waiting", "reactivated", "unavailable", "park_first"]
)
async def test_live_reply_finishing_in_standby_parks_promoted_session(
    monkeypatch, outcome
):
    from main_logic.core.live_activation import park_live
    from main_logic.voice_input.activation import ActivationState
    from tests.unit.test_hot_swap_cancellation import _make_swap_manager, _drain_task
    from tests.unit.test_voice_activation_lifecycle_swap import (
        _install_activation_handoff,
    )

    manager = _make_swap_manager()
    source, old_socket = await open_client(monkeypatch)
    target, new_socket = await open_client(monkeypatch)
    manager.session, manager.pending_session = source, target
    manager.pending_session_warmed_up_event = asyncio.Event()
    manager.pending_session_warmed_up_event.set()
    manager.is_preparing_new_session = manager.is_active = True
    manager.pending_agent_callbacks = []
    manager._core_voice_session_swap_lock = asyncio.Lock()
    manager._capture_voice_session_activation_generation = lambda: 1
    runtime = SimpleNamespace(
        state=ActivationState.WAITING, output_inflight=False, pending_output_bytes=0
    )
    manager._voice_session_activation_runtime = runtime
    manager._voice_session_activation_degraded = False
    boundary = source.can_handoff_voice_input
    _install_activation_handoff(manager, source, target, [])
    source.can_handoff_voice_input = boundary
    if outcome == "park_first":
        # Let parking see the reserved final swap before preflight runs.
        swap = manager._perform_final_swap_sequence

        async def after_park():
            await asyncio.shield(parking)
            await swap()

        manager._perform_final_swap_sequence = after_park
    if outcome == "unavailable":
        manager._begin_voice_activation_handoff = AsyncMock(return_value=None)

    async def flush():
        if outcome == "reactivated":
            runtime.state = ActivationState.ACTIVE

    manager._flush_hot_swap_audio_cache = flush
    source.on_response_done = manager._finalize_turn_after_emit
    clock = [1.0]
    dialogue = source.ws.dialogue
    dialogue.clock = lambda: clock[0]
    await source.ws.handle(caption("finishing", user=False))
    parking = asyncio.create_task(
        park_live(manager, source, 1, runtime, source._connection_generation)
    )
    try:
        await asyncio.sleep(0)
        assert not parking.done() and source.is_active_response()
        if outcome == "unavailable":
            runtime.state = ActivationState.UNAVAILABLE
        clock[0] += 2
        await dialogue.settle()
        assert manager.final_swap_task is not None
        await asyncio.wait_for(manager.final_swap_task, 2)
        await asyncio.wait_for(parking, 1)
        await asyncio.wait_for(
            asyncio.gather(*tuple(getattr(manager, "_core_asr_cleanup_tasks", ()))), 2
        )
        if outcome == "park_first":
            assert old_socket.closed and new_socket.closed
            assert manager.pending_session is None
            assert manager.session is source and source.waiting_for_voice_activation
            return
        assert manager.session is target and old_socket.closed
        should_park = outcome != "reactivated"
        assert (manager.session.ws is None) == should_park
        assert new_socket.closed == should_park
        assert target.waiting_for_voice_activation == should_park
    finally:
        await _drain_task(parking)
        await _drain_task(manager.final_swap_task)
        await _drain_task(manager.message_handler_task)
        await target.close()
        await source.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("running", [False, True])
@pytest.mark.parametrize("outcome", ["accepted", "rejected", "cancelled"])
@pytest.mark.parametrize("skipped", [True, False])
async def test_live_prime_must_accept_every_segment(
    monkeypatch, running, outcome, skipped
):
    client, sock = await open_client(monkeypatch)
    sent = asyncio.Event()
    written = []

    async def send(raw):
        event = json.loads(raw)
        if event["type"] == "session.close":
            sock.incoming.put_nowait(
                {"type": "session.closed", "usage": {"seconds": 1}}
            )
        else:
            written.append(event)
            if len(written) == 2:
                sent.set()

    sock.send = send
    reader = asyncio.create_task(client.ws.run()) if running else None
    # Force two chunks with the offline fallback, independent of vocabulary.
    from utils import tokenize

    monkeypatch.setitem(tokenize._ENCODERS, tokenize.PERSONA_RENDER_ENCODING, None)
    task = asyncio.create_task(client.prime_context("a" * 501, skipped=skipped))
    try:
        await asyncio.wait_for(sent.wait(), 1)
        assert not task.done()
        sock.incoming.put_nowait(_live_receipt(written[1], 2))
        error = {
            "type": "error",
            "error": {
                "type": "invalid_request_error",
                "client_event_id": written[0]["event_id"],
            },
        }
        if outcome == "accepted":
            sock.incoming.put_nowait(_live_receipt(written[0], 1))
            await asyncio.wait_for(task, 1)
        elif outcome == "cancelled":
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            await client.ws.handle(error)
        else:
            sock.incoming.put_nowait(error)
            with pytest.raises(RuntimeError):
                await asyncio.wait_for(task, 1)
        client.on_audio_delta.assert_not_called()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await client.close()
        if reader:
            await asyncio.wait_for(reader, 2)


@pytest.mark.asyncio
async def test_live_rejected_passive_swap_keeps_callback(monkeypatch):
    from tests.unit.test_hot_swap_cancellation import (
        _FakeSession,
        _drain_task,
        _make_swap_manager,
        _passive_callback,
    )
    from main_logic.proactive_delivery import DELIVERY_ACK_FUTURE_KEY

    manager = _make_swap_manager()
    manager.session = original = _FakeSession("old")
    manager.pending_agent_callbacks = []
    target, sock = await open_client(monkeypatch)
    manager.pending_session = target
    manager.is_hot_swap_imminent = True
    ack = asyncio.get_running_loop().create_future()
    callback = _passive_callback("unique passive fact")
    callback[DELIVERY_ACK_FUTURE_KEY] = ack
    manager.enqueue_agent_callback(callback)
    assert callback in manager.pending_agent_callbacks

    async def send(raw):
        event = json.loads(raw)
        sock.sent.append(event)
        if event["type"] == "session.close":
            sock.incoming.put_nowait(
                {"type": "session.closed", "usage": {"seconds": 1}}
            )
        elif "unique passive fact" in event["content"]:
            sock.incoming.put_nowait(
                {
                    "type": "error",
                    "error": {
                        "type": "invalid_request_error",
                        "client_event_id": event["event_id"],
                    },
                }
            )
        else:
            sock.incoming.put_nowait(_live_receipt(event, 100))

    sock.send = send
    try:
        manager.final_swap_task = asyncio.create_task(
            manager._perform_final_swap_sequence()
        )
        await asyncio.wait_for(manager.final_swap_task, 2)
        assert any("unique passive fact" in e.get("content", "") for e in sock.sent)
        assert manager.session is original and not original.closed
        assert sock.closed and callback in manager.pending_agent_callbacks
        assert not ack.done()
    finally:
        await _drain_task(manager.message_handler_task)
        await target.close()


@pytest.mark.asyncio
async def test_live_timed_out_tts_id_cannot_confirm_following_notice(monkeypatch):
    from main_logic.omni_realtime_client import _live_updates

    client, sock = await open_client(monkeypatch)
    client._native_audio = False
    client.get_host_turn_id = lambda: "same-speech"
    live = client.ws
    sent = asyncio.Queue()
    original_send = sock.send

    async def signal(raw):
        await original_send(raw)
        sent.put_nowait(sock.sent[-1])

    sock.send = signal
    requests = []
    try:
        # Drive the timeout explicitly once A has bound its TTS speech id.
        deadline = asyncio.timeout(None)
        monkeypatch.setattr(
            _live_updates,
            "asyncio",
            Mock(wraps=asyncio, timeout=Mock(return_value=deadline)),
        )
        requests.append(
            asyncio.create_task(live.updates.announce("first", lambda: True))
        )
        await live.handle(_live_receipt(await asyncio.wait_for(sent.get(), 1), 100))
        await live.handle(caption("first", 110, user=False))
        expired = client.pending_tts_receipt
        assert expired[0] == "same-speech"
        deadline.reschedule(asyncio.get_running_loop().time())
        assert not await asyncio.wait_for(requests[0], 1)
        assert live.dialogue.speaking
        monkeypatch.setattr(_live_updates, "asyncio", asyncio)
        requests.append(
            asyncio.create_task(live.updates.announce("second", lambda: True))
        )
        await live.handle(_live_receipt(await asyncio.wait_for(sent.get(), 1), 300))
        await live.handle(caption("second", 310, user=False))
        client.confirm_tts_audio(expired)
        assert not live.updates.notice.done()
        assert client.pending_tts_receipt is None
        await client.handle_interruption()
        assert not await asyncio.wait_for(requests[1], 1)
        client.get_host_turn_id = lambda: "fresh-speech"
        requests.append(
            asyncio.create_task(live.updates.announce("next", lambda: True))
        )
        await live.handle(_live_receipt(await asyncio.wait_for(sent.get(), 1), 500))
        await live.handle(caption("fresh", 510, user=False))
        client.confirm_tts_audio(client.pending_tts_receipt)
        assert await asyncio.wait_for(requests[-1], 1)
    finally:
        for request in requests:
            request.cancel()
        await asyncio.gather(*requests, return_exceptions=True)
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure", ["create", "prepare", "retry_create", "retry_prepare"]
)
async def test_live_activation_setup_failure_releases_open_connection(
    monkeypatch, failure
):
    from main_logic.voice_input.activation import ActivationState
    from tests.support.asr_fakes import _CoreActivationFactory
    from tests.unit.test_voice_readiness_control import manager, retry_message, cleanup

    host = manager()
    host.is_active = True
    host.session, sock = await open_client(monkeypatch)
    factory = _CoreActivationFactory()
    factory.enforce = True
    create = factory.create

    def fail(*args, **kwargs):
        if failure.endswith("create"):
            raise RuntimeError("synthetic")
        runtime = create(*args, **kwargs)
        runtime.prepare = AsyncMock(side_effect=RuntimeError("synthetic"))
        return runtime

    factory.create = fail
    try:
        await host.set_voice_session_activation_factory(
            factory, activation_generation="profile", activation_required=True
        )
        if failure.startswith("retry"):
            result = await host._handle_voice_identity_control(
                retry_message(host), connection_id="producer-a"
            )
            assert not result["ok"]
        else:
            await host._route_microphone_audio(b"\xd0\x07" * 160, sample_rate_hz=16000)
        async with asyncio.timeout(3):
            while host._core_asr_cleanup_tasks:
                await asyncio.gather(*tuple(host._core_asr_cleanup_tasks))
        assert host._voice_session_activation_status[1] is ActivationState.UNAVAILABLE
        assert host._voice_session_activation_runtime is None
        assert host._voice_session_activation_degraded
        assert sock.closed and host.session.ws is None
        assert host.session.waiting_for_voice_activation
        assert [e["type"] for e in sock.sent] == ["session.start", "session.close"]
    finally:
        await cleanup(host)
        await host.session.close()


@pytest.mark.asyncio
async def test_live_late_activation_cleanup_leaves_recovered_gate_alone(monkeypatch):
    from main_logic.voice_input.activation import ActivationState
    from tests.support.asr_fakes import _Runtime

    host = _Runtime()
    host.is_active = True
    host._asr_route_mode = "native"
    host.session, sock = await open_client(monkeypatch)
    generation = host._capture_voice_session_activation_generation()
    failed = SimpleNamespace(
        prepare=AsyncMock(side_effect=RuntimeError("synthetic")),
        mark_unavailable=AsyncMock(),
        close=AsyncMock(),
    )
    host._voice_session_activation_runtime = failed
    try:
        async with host._core_voice_session_swap_lock:
            await host._prepare_voice_session_activation_runtime(failed, generation)
            assert host._voice_session_activation_degraded
            tasks = tuple(host._core_asr_cleanup_tasks)
            assert tasks
            host._voice_session_activation_runtime = SimpleNamespace(
                state=ActivationState.ACTIVE
            )
            host._voice_session_activation_degraded = False
        await asyncio.wait_for(asyncio.gather(*tasks), 1)
        assert not sock.closed and not host.session.waiting_for_voice_activation
    finally:
        await host.session.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("speech", "end"), [("嗯", 300), ("等一下，先说另一件事", 1600)]
)
async def test_live_native_overlap_leaves_playback_to_provider(
    monkeypatch, speech, end
):
    client, socket = await open_client(monkeypatch)
    live = client.ws
    now = [0.0]
    live.dialogue.clock = lambda: now[0]
    frame = {"type": "session.output_audio.delta", "delta": "AQI="}
    try:
        await live.handle(frame)
        first_epoch = client._turn_epoch
        incoming = caption(speech, 200)
        incoming["end_ms"] = end
        await live.handle(incoming)
        await live.handle(frame)
        assert client._turn_epoch == first_epoch
        client.on_new_message.assert_awaited_once()
        assert client.on_audio_delta.await_count == 2
        client.on_audio_done.assert_not_awaited()

        # A natural quiet gap still closes the reply exactly once.
        now[0] += 3
        await live.dialogue.settle()
        client.on_input_transcript.assert_awaited_once_with(speech)
        client.on_audio_done.assert_awaited_once()
        client.on_response_done.assert_awaited_once()
        await live.handle(frame)
        assert client.on_new_message.await_count == 2
        assert client._turn_epoch != first_epoch
        await client.handle_interruption()
        await live.handle(frame)
        assert client.on_audio_delta.await_count == 3
        assert [event["type"] for event in socket.sent] == ["session.start"]
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_live_standby_dedup_survives_request_cache_eviction():
    from main_logic.core.context_append import ContextAppendMixin

    host = ContextAppendMixin()
    host.session = SimpleNamespace(
        supports_deferred_context=True, waiting_for_voice_activation=True
    )
    host.session_ready = True
    summary = dict(
        source="game.postgame", role="system", text="summary", request_id="game-1"
    )
    assert (await host.append_context(**summary)).targets == ("pending_ready",)
    host._context_append_request_ids.clear()
    retried = await host.append_context(**summary)
    assert retried.deduped and retried.targets == ("pending_ready",)
    assert len(host.pending_context_appends) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("raw", [False, True])
async def test_live_frame_cannot_confirm_next_notice_reusing_sid(monkeypatch, raw):
    from tests.unit.test_tts_audio_done_forward import (
        _RecordingWebsocket,
        _make_mgr,
        _run_until_audio_done,
        _stop,
    )

    client, sock = await open_client(monkeypatch)
    client._native_audio = False
    host = _make_mgr(_RecordingWebsocket())
    host.session = client
    sid = host.current_speech_id
    client.get_host_turn_id = lambda: sid
    live = client.ws
    requests = []
    handler = None

    async def start(text, when):
        task = asyncio.create_task(live.updates.announce(text, lambda: True))
        requests.append(task)
        await asyncio.sleep(0)
        await live.handle(_live_receipt(sock.sent[-1], when))
        await live.handle(caption(text, when + 10, user=False))
        assert live.updates.tts_sid == sid

    async def delayed_write(*args, **kwargs):
        # A different frame completes A while this frame of A is still in flight.
        live.updates.finish(True)
        assert await asyncio.wait_for(requests[0], 1)
        await start("second", 300)

    try:
        await start("first", 100)
        host._write_audio_frame = delayed_write
        if raw:
            handler = await _run_until_audio_done(host, b"old", ("__audio_done__", sid))
        else:
            sent = await host.send_speech(b"old", speech_id=sid)
            assert sent
        assert len(requests) == 2
        assert not requests[-1].done() and not live.updates.notice.done()
    finally:
        if handler is not None:
            await _stop(handler)
        for task in requests:
            task.cancel()
        await asyncio.gather(*requests, return_exceptions=True)
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["backlog", "reject", "no_receipt"])
@pytest.mark.parametrize("source", ["game", "icebreaker"])
async def test_live_wake_context_cannot_block_microphone(monkeypatch, mode, source):
    from main_logic.core.context_append import ContextAppendMixin
    from main_logic.core.live_activation import defer_live_start, resume_live
    from main_logic.omni_realtime_client import _openai_live
    from tests.support.asr_fakes import _Runtime
    from tests.unit.test_voice_live_sessions import Socket

    class Host(_Runtime, ContextAppendMixin):
        pass

    host = Host()
    host.is_active = host.session_ready = host._voice_session_activation_required = True
    host._asr_route_mode = "native"
    host._native_activation_reconnect_timeout_s = 1
    host._restart_message_handler_after_session_reconnect = AsyncMock(return_value=True)
    host.session = client = make_client()
    deferred = defer_live_start(host, client, "persona", native_audio=True)
    assert deferred
    sock = Socket()
    connect = AsyncMock(return_value=sock)
    monkeypatch.setattr(_openai_live.websockets, "connect", connect)
    send = sock.send

    async def respond(raw):
        await send(raw)
        event = sock.sent[-1]
        if event["type"] != "session.thinking.append":
            return
        if mode == "backlog":
            await asyncio.sleep(0.05)
        elif event["content"].endswith(failing_message):
            sock.incoming.get_nowait()
            if mode == "reject":
                sock.incoming.put_nowait(
                    {
                        "type": "error",
                        "error": {
                            "type": "invalid_request_error",
                            "client_event_id": event["event_id"],
                        },
                    }
                )

    sock.send = respond
    try:
        if source == "icebreaker":
            failing_message = "intro-0"
            texts = [f"intro-{i}" for i in range(40 if mode == "backlog" else 2)]
            for index, text in enumerate(texts):
                await host.append_context(
                    source="icebreaker",
                    role="user",
                    text=text,
                    lifetime="session_family",
                    timing="when_ready",
                    ordering_key="tutorial",
                    request_id=str(index),
                )
        else:
            failing_message = "state-39"
            for index in range(40):
                await host.append_context(
                    source="game.realtime_context",
                    role="system",
                    text=f"state-{index}",
                    ordering_key="game",
                    request_id=str(index),
                )
            await host.append_context(
                source="game.postgame",
                role="system",
                text="summary",
                ordering_key="summary",
                request_id="final",
            )
        resumed = await resume_live(host, client, None)
        assert resumed
        await client.stream_audio(b"ab" * 1600)
        assert not host.pending_context_appends
        assert sock.sent[-1]["type"] == "session.input_audio.append"
        inputs = [
            e["content"] for e in sock.sent if e["type"] == "session.thinking.append"
        ]
        if source == "icebreaker":
            assert [
                entry["text"] for entry in host.next_session_context_messages
            ] == texts
            if mode == "reject":
                assert any(text.endswith("intro-1") for text in inputs)
        else:
            assert "state-39" in inputs and len(inputs) <= 2
            if mode != "no_receipt":
                assert "summary" in inputs
        connect.assert_awaited_once()
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_live_plugin_removal_keeps_builtin_memory_available(monkeypatch):
    from main_logic.core.tool_calling import ToolCallingMixin
    from main_logic.tool_calling import ToolDefinition, ToolRegistry

    class Host(ToolCallingMixin):
        pass

    host = Host()
    host._tool_sync_lock = asyncio.Lock()
    host.tool_registry = ToolRegistry()
    host.user_language = "zh-CN"
    host.pending_session = None
    host.session, sock = await open_client(monkeypatch)
    monkeypatch.delenv("NEKO_DISABLE_BUILTIN_TOOLS", raising=False)
    for name in ("public_knowledge", "self_settings", "toolkit", "task_tools"):
        monkeypatch.setattr(
            host,
            "_register_" + name + ("" if name == "task_tools" else "_tool"),
            Mock(),
        )
    try:
        host._register_builtin_tools()
        recall = host.tool_registry.get("recall_memory")
        assert callable(recall.handler)
        for name in ("alpha", "beta"):
            host.tool_registry.register(
                ToolDefinition(
                    name=name, description="test", metadata={"source": "plugin:test"}
                )
            )
        removed = await host.unregister_tool_and_sync("alpha")
        cleared = await host.clear_tools_and_sync(source="plugin:test")
        assert removed and cleared == 1
        assert host.tool_registry.get("recall_memory") is recall
        assert not host.session.has_tools() and len(sock.sent) == 1
    finally:
        await host.session.close()


@pytest.mark.asyncio
async def test_live_game_stream_cannot_extend_the_wake_until_another_retry():
    from main_logic.core.context_append import ContextAppendMixin

    host = ContextAppendMixin()
    host.session_ready = True
    updates = 0

    async def generate_newer_update(*args, **kwargs):
        nonlocal updates
        updates += 1
        await host.append_context(
            source="game.realtime_context",
            role="system",
            text=str(updates),
            request_id=str(updates),
            ordering_key="match",
        )

    host.session = SimpleNamespace(
        supports_deferred_context=True,
        waiting_for_voice_activation=True,
        prime_context=generate_newer_update,
    )
    await generate_newer_update()
    flushed = await host._flush_context_at_voice_activation(lambda: True)
    assert flushed
    assert not host.pending_context_appends


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["session_closed", "socket_closed"])
async def test_live_wake_cannot_consume_batch_after_provider_closes(
    monkeypatch, failure
):
    from main_logic.core.context_append import ContextAppendMixin
    from main_logic.core.live_activation import defer_live_start, resume_live
    from main_logic.omni_realtime_client import _openai_live
    from tests.support.asr_fakes import _Runtime
    from tests.unit.test_voice_live_sessions import Socket

    class Host(_Runtime, ContextAppendMixin):
        pass

    host = Host()
    host.is_active = host.session_ready = host._voice_session_activation_required = True
    host._asr_route_mode = "native"
    host._restart_message_handler_after_session_reconnect = AsyncMock(return_value=True)
    host.session = client = make_client()
    deferred = defer_live_start(host, client, "persona", native_audio=True)
    assert deferred
    sock, retry = Socket(), Socket()
    monkeypatch.setattr(
        _openai_live.websockets, "connect", AsyncMock(side_effect=[sock, retry])
    )
    if failure == "session_closed":
        sock.incoming.put_nowait({"type": "session.closed", "usage": {"seconds": 1}})
    else:
        from websockets.exceptions import ConnectionClosedError

        send = sock.send

        async def lose_socket(raw):
            if json.loads(raw)["type"] == "session.thinking.append":
                raise ConnectionClosedError(None, None)
            await send(raw)

        sock.send = lose_socket
    await host.append_context(
        source="game.postgame", role="system", text="summary", request_id="msg"
    )
    try:
        first_wake = await resume_live(host, client, None)
        assert not first_wake
        assert host.pending_context_appends and client.waiting_for_voice_activation
        resumed = await resume_live(host, client, None)
        assert resumed
        assert not host.pending_context_appends
        assert retry.sent[1]["content"] == "summary"
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_gemini_sdk_receives_only_the_game_summary_on_the_first_wake(monkeypatch):
    from main_logic.core.live_activation import defer_live_start, resume_live
    from main_routers.game_router.postgame import _deliver_postgame_to_realtime
    from tests.support.asr_fakes import _Runtime

    assert _gemini_support._ensure_gemini_sdk()
    monkeypatch.setattr(_gemini_support.genai, "Client", Mock())
    host = _Runtime()
    host.is_active = host._voice_session_activation_required = True
    host._asr_route_mode = "native"
    host._restart_message_handler_after_session_reconnect = AsyncMock(return_value=True)
    host.session = client = make_client("gemini-live-1", "gemini")
    client._open_gemini_live_session = AsyncMock(side_effect=[AsyncMock(), AsyncMock()])
    archive = {
        "game_type": "soccer",
        "session_id": "last",
        "ended_at": "42",
        "lanlan_name": "Test",
        "summary": "won 3-1",
        "game_context_summary": "rolling text must stay out",
        "last_full_dialogues": [{"user": "old user", "assistant": "old character"}],
    }
    deferred = defer_live_start(host, client, "persona", native_audio=True)
    assert deferred
    try:
        queued = await _deliver_postgame_to_realtime(
            host, archive, {"trigger_voice": True}
        )
        assert queued["context_queued"]
        client._open_gemini_live_session.assert_not_called()
        resumed = await resume_live(host, client, None)
        assert resumed
        first = client._open_gemini_live_session.await_args.args[0]
        _gemini_support.types.LiveConnectConfig(**first)
        prompt = first["system_instruction"]
        assert prompt.count("won 3-1") == 1
        assert "rolling text must stay out" not in prompt and "old user" not in prompt
        assert client.instructions == "persona"
        client.waiting_for_voice_activation = True
        await client.close()
        duplicate = await _deliver_postgame_to_realtime(
            host, archive, {"trigger_voice": True}
        )
        assert duplicate["reason"] == "context_deduped"
        resumed = await resume_live(host, client, None)
        assert resumed
        assert (
            client._open_gemini_live_session.await_args.args[0]["system_instruction"]
            == "persona"
        )
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_wake_diagnostics_count_only_fixed_categories(monkeypatch):
    from main_logic.core import context_append

    host = context_append.ContextAppendMixin()
    host.session_ready = True
    host.session = SimpleNamespace(
        supports_deferred_context=True,
        waiting_for_voice_activation=True,
        prime_context=AsyncMock(),
    )
    log = Mock()
    monkeypatch.setattr(context_append, "logger", log)
    for source in ("game.postgame", "icebreaker", "icebreaker", "private-source"):
        await host.append_context(source=source, text="private-text", role="system")
    flushed = await host._flush_context_at_voice_activation(lambda: True, deadline=0)
    assert flushed
    log.info.assert_called_once()
    _, counts, total, expired = log.info.call_args.args
    assert counts == {"game.postgame": 1, "icebreaker": 2, "other": 1}
    assert total == 4 and expired and "private" not in str(log.info.call_args)
    await host.append_context(source="icebreaker", text="delivered", role="system")
    flushed = await host._flush_context_at_voice_activation(lambda: True)
    assert flushed and log.info.call_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("accepted", [True, False])
async def test_gemini_tool_result_during_late_audio_has_bounded_reply_time(
    monkeypatch, accepted
):
    from main_logic.omni_realtime_client import _responses
    from main_logic.tool_calling import ToolResult
    from tests.unit.test_plugin_reply_observation import _dispatch, _event

    assert _gemini_support._ensure_gemini_sdk()
    now = [100.0]
    clock = Mock(wraps=_responses.time)
    clock.time = clock.monotonic = lambda: now[0]
    monkeypatch.setattr(_responses, "time", clock)
    monkeypatch.setattr(_gemini_support, "time", clock)
    client = make_client("gemini-live-1", "gemini")
    client.on_text_delta = client.on_output_transcript
    client._gemini_session = client.ws = session = AsyncMock()
    if not accepted:
        session.send_tool_response.side_effect = RuntimeError("synthetic failure")
    client._gemini_context_manager = AsyncMock()
    client._on_connection_attached()
    window = client._ai_recent_activity_window
    started, release = asyncio.Event(), asyncio.Event()

    async def lookup(call):
        started.set()
        await release.wait()
        return ToolResult(name=call.name, call_id=call.call_id, output={"minutes": 17})

    client.on_tool_call = lookup
    try:
        await _dispatch(client, session, _event(text="checking"))
        await _dispatch(client, session, _event(complete=True))
        now[0] += window / 2
        late = _event()
        late.server_content.model_turn = SimpleNamespace(
            parts=[SimpleNamespace(inline_data=SimpleNamespace(data=b"ab"))]
        )
        await _dispatch(client, session, late)
        assert client._gemini_continuation == (
            client._connection_generation,
            client._turn_epoch,
        )
        assert client._is_responding
        request = _event()
        request.tool_call = SimpleNamespace(
            function_calls=[SimpleNamespace(id="lookup", name="timer", args={})]
        )
        await _dispatch(client, session, request)
        await asyncio.wait_for(started.wait(), 1)
        now[0] += window + 1
        assert client.live_reply_pending()
        release.set()
        await asyncio.wait_for(asyncio.gather(*tuple(client._tool_tasks)), 1)
        session.send_tool_response.assert_awaited_once()
        assert not any(not task.done() for task in client._tool_tasks)
        if not accepted:
            assert not client.live_reply_pending()
            return
        assert client.live_reply_pending()
        now[0] += window - 0.01
        assert client.live_reply_pending()
        # A second terminal may never arrive. Do not keep the microphone open.
        now[0] += 0.02
        assert not client.live_reply_pending()
    finally:
        release.set()
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["gemini", "openai"])
@pytest.mark.parametrize("outcome", ["confirmed", "changed_turn", "no_result"])
async def test_live_stall_deadline_honors_only_remaining_result_grace(
    monkeypatch, provider, outcome
):
    from main_logic.core import live_activation
    from main_logic.omni_realtime_client import _responses
    from main_logic.voice_input.activation import ActivationState

    client = (
        make_client("gemini-live-1", "gemini")
        if provider == "gemini"
        else make_client()
    )
    runtime = SimpleNamespace(
        state=ActivationState.WAITING, output_inflight=False, pending_output_bytes=0
    )
    host = SimpleNamespace(
        session=client,
        _voice_session_activation_runtime=runtime,
        _capture_voice_session_activation_generation=lambda: 1,
        _core_voice_session_swap_lock=asyncio.Lock(),
    )
    # An unrelated unfinished request must not gain a new 30-second period.
    client._proactive_inject_awaiting_outcome = True
    client.close = AsyncMock()
    now = [0.0]
    timeout = live_activation._REPLY_STALL_SECONDS
    result_at = timeout - 1
    grace_end = result_at + client._ai_recent_activity_window
    ticks = iter([result_at, timeout, grace_end - 0.01, grace_end])
    clock = Mock(wraps=_responses.time)
    clock.monotonic = lambda: now[0]
    monkeypatch.setattr(_responses, "time", clock)

    async def advance(_delay):
        now[0] = next(ticks)
        if now[0] == result_at and outcome != "no_result":
            client._note_live_result_sent()
        if now[0] == timeout and outcome == "changed_turn":
            client._turn_epoch += 1

    scheduler = Mock(wraps=asyncio)
    scheduler.get_running_loop = lambda: SimpleNamespace(time=clock.monotonic)
    scheduler.sleep = advance
    monkeypatch.setattr(live_activation, "asyncio", scheduler)
    await live_activation.park_live(
        host, client, 1, runtime, client._connection_generation
    )
    client.close.assert_awaited_once()
    assert now[0] == (grace_end if outcome == "confirmed" else timeout)


@pytest.mark.parametrize(
    "typed, announce", [(False, False), (True, False), (False, True)]
)
def test_live_wire_budget_counts_tokens_not_utf8_bytes(monkeypatch, typed, announce):
    from main_logic.omni_realtime_client._live_updates import _updates
    from utils import tokenize

    # A deterministic one-token-per-character vocabulary, including CJK.
    encoder = SimpleNamespace(encode=lambda s, **kw: list(s))
    monkeypatch.setitem(tokenize._ENCODERS, tokenize.PERSONA_RENDER_ENCODING, encoder)
    text = "猫" * (420 if typed else 500)
    chunks = list(_updates(text, typed=typed, announce=announce))
    assert len(chunks) == 1 and text in chunks[0][1]
    assert tokenize.count_tokens(chunks[0][1]) <= 500 < len(chunks[0][1].encode())
    text += ('🧡\x01"\\\n' if typed else "。") * 35
    outputs = list(_updates(text, typed=typed, announce=announce))
    assert len(outputs) > 1
    assert all(tokenize.count_tokens(content) <= 500 for _, content in outputs)
    assert sum(spoken for spoken, _ in outputs) == int(announce)
    if typed:
        assert (
            "".join(
                json.JSONDecoder().raw_decode(p[p.index('"') :])[0] for _, p in outputs
            )
            == text
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("cancelled", [False, True])
async def test_live_wake_preserves_original_outcome_if_cleanup_fails(cancelled):
    from main_logic.core.live_activation import defer_live_start, resume_live
    from tests.support.asr_fakes import _Runtime

    host = _Runtime()
    host.is_active = host._voice_session_activation_required = True
    host._asr_route_mode = "native"
    client = host.session = make_client()
    assert defer_live_start(host, client, "test", native_audio=True)
    client.connect = AsyncMock(
        side_effect=asyncio.CancelledError() if cancelled else ConnectionError()
    )
    client.close = AsyncMock(side_effect=RuntimeError("synthetic cleanup error"))
    if cancelled:
        with pytest.raises(asyncio.CancelledError):
            await resume_live(host, client, None)
    else:
        assert await resume_live(host, client, None) is False
    assert client.waiting_for_voice_activation
    client.close.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("next_event", ["wait", "correct", "interrupt"])
async def test_live_result_during_output_keeps_only_the_original_reply_deadline(
    monkeypatch, next_event
):
    from main_logic.omni_realtime_client import _responses

    client, socket = await open_client(monkeypatch)
    live = client.ws
    now = [10.0]
    clock = Mock(wraps=_responses.time)
    clock.monotonic = live.dialogue.clock = lambda: now[0]
    monkeypatch.setattr(_responses, "time", clock)
    client.on_live_delegation = AsyncMock(return_value=LiveResult("ready"))
    try:
        await live.handle(caption("查询计时"))
        await live.dialogue.commit_input()
        await live.handle(caption("checking", user=False))
        assert client._is_responding
        await live.handle(delegation())
        await asyncio.gather(*tuple(live.pending))
        assert socket.sent[-1]["type"] == "session.thinking.append"
        expiry = now[0] + client._ai_recent_activity_window
        now[0] += live.dialogue.QUIET_S + 0.01
        await live.dialogue.settle()
        assert not client._is_responding
        if next_event == "correct":
            await live.handle(caption("new input", 400))
        elif next_event == "interrupt":
            await client.handle_interruption()
        assert client.live_reply_pending() is (next_event == "wait")
        now[0] = expiry
        assert not client.live_reply_pending()
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("model,recognizer", [("openai", "glm"), ("gemini", "gemini")])
async def test_live_park_during_sealed_independent_turn(monkeypatch, model, recognizer):
    from main_logic.core import live_activation
    from main_logic.voice_input.activation import ActivationState
    from main_logic.voice_turn.contracts import SpeechActivityEvent
    from tests.support.asr_fakes import _Runtime
    from tests.support.core_asr_harness import _install_ready_lifecycle

    host = _Runtime()
    _install_ready_lifecycle(host, recognizer)
    host._asr_session.close = AsyncMock()
    if model == "openai":
        client, socket = await open_client(monkeypatch)
    else:
        assert _gemini_support._ensure_gemini_sdk()
        client = make_client("gemini-live-1", "gemini")
        socket = AsyncMock()
        client._gemini_session = client.ws = socket
        client._gemini_context_manager = AsyncMock()
        client._on_connection_attached()
    host.session = client
    connection = client.ws
    host.is_active = True
    epoch = host._asr_session_epoch
    await host._handle_independent_asr_activity(
        SpeechActivityEvent.SPEECH_STARTED, epoch
    )
    await host._handle_independent_asr_endpoint(epoch)
    assert host._asr_runtime.pending_transcript_turn_tokens()
    runtime = SimpleNamespace(
        state=ActivationState.WAITING, output_inflight=False, pending_output_bytes=0
    )
    host._voice_session_activation_runtime = runtime
    host._capture_voice_session_activation_generation = lambda: 1
    closing = asyncio.Event()
    tick = asyncio.Event()
    advance = asyncio.Event()

    async def step(_duration):
        tick.set()
        await advance.wait()
        advance.clear()

    scheduler = Mock(wraps=asyncio)
    scheduler.sleep = step
    monkeypatch.setattr(live_activation, "asyncio", scheduler)
    close = client.close

    async def closing_now():
        closing.set()
        tick.set()
        await close()

    client.close = closing_now
    task = asyncio.create_task(
        live_activation.park_live(
            host, client, 1, runtime, client._connection_generation
        )
    )
    try:
        await asyncio.wait_for(tick.wait(), 1)
        assert not host._core_voice_session_swap_lock.locked()
        await host._handle_independent_asr_final("synthetic final", epoch, recognizer)
        await host._wait_asr_transcript_dispatch_idle()
        assert not closing.is_set()
        assert not host._asr_runtime.pending_transcript_turn_tokens()
        host.handle_input_transcript.assert_awaited_once()
        if model == "openai":
            assert str(socket.sent).count("synthetic final") == 1
        else:
            socket.send_client_content.assert_awaited_once()
        # Let parking recheck after the dispatch worker has released this turn
        # but before the provider has sent its first audio frame.
        tick.clear()
        advance.set()
        await asyncio.wait_for(tick.wait(), 1)
        assert not closing.is_set() and client.ws is connection
        if model == "openai":
            await connection.handle(socket.incoming.get_nowait())
            assert client.live_reply_pending()
            await connection.handle(caption("answer", 200, user=False))
        else:
            from tests.unit.test_plugin_reply_observation import _event, _dispatch

            await _dispatch(client, socket, _event(text="answer"))
        assert client.is_active_response()
        assert client.live_reply_pending()
        if model == "openai":
            after_output = connection.dialogue.deadline + 1
            connection.dialogue.clock = lambda: after_output
            await connection.dialogue.settle()
        else:
            await _dispatch(client, socket, _event(complete=True))
            client._ai_recent_activity_time = 0.0
        assert not client.live_reply_pending()
        advance.set()
        await asyncio.wait_for(task, 1)
        assert closing.is_set() and client.waiting_for_voice_activation
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case", ["stalled", "submitted", "wrong_route", "game", "idle", "abandoned"]
)
async def test_live_asr_parking_wait_is_owned_and_bounded(monkeypatch, case):
    from dataclasses import replace

    from main_logic.core import live_activation
    from main_logic.voice_input.activation import ActivationState
    from main_logic.voice_turn.contracts import VoiceTurnToken
    from tests.support.asr_fakes import _Runtime
    from tests.support.core_asr_harness import _install_ready_lifecycle

    host = _Runtime()
    _install_ready_lifecycle(host, "glm")
    client, socket = await open_client(monkeypatch)
    host.session = client
    gate = SimpleNamespace(
        state=ActivationState.WAITING, output_inflight=False, pending_output_bytes=0
    )
    host._voice_session_activation_runtime = gate
    host._capture_voice_session_activation_generation = lambda: 1
    token = host._capture_ingress_token()
    if case == "wrong_route":
        token = replace(token, route_generation=token.route_generation + 1)
    if case == "game":
        host._voice_lease_owner = "game"
    owed = {VoiceTurnToken(ingress=token, turn_id=1)} if case != "idle" else set()
    host._asr_runtime.pending_transcript_turn_tokens = lambda: frozenset(owed)
    time = [0.0]
    waits = []
    bound = live_activation._REPLY_STALL_SECONDS

    async def step(_duration):
        waits.append(time[0])
        assert not host._core_voice_session_swap_lock.locked()
        assert len(waits) <= 2
        if case == "abandoned":
            owed.clear()
            time[0] = 1.0
        elif case == "submitted" and len(waits) == 1:
            time[0] = bound - 1
            await client.submit_external_voice_turn(
                "synthetic final", turn_id="asr-0-1"
            )
            owed.clear()
        else:
            time[0] = bound

    scheduler = Mock(wraps=asyncio)
    scheduler.get_running_loop = lambda: SimpleNamespace(time=lambda: time[0])
    scheduler.sleep = step
    monkeypatch.setattr(live_activation, "asyncio", scheduler)
    try:
        await live_activation.park_live(
            host, client, 1, gate, client._connection_generation
        )
        assert socket.closed and client.waiting_for_voice_activation
        if case == "submitted":
            assert waits == [0.0, bound - 1]
        elif case in ("stalled", "abandoned"):
            assert waits == [0.0]
        else:
            assert not waits
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["reject", "interrupt", "new_input", "disconnect"])
async def test_live_external_asr_reservation_expires_without_a_reply(monkeypatch, case):
    client, socket = await open_client(monkeypatch)
    try:
        await client.submit_external_voice_turn("synthetic", turn_id="asr-1")
        assert client.live_reply_pending()
        if case == "reject":
            await client.ws.handle(
                {
                    "type": "error",
                    "error": {
                        "type": "invalid_request_error",
                        "client_event_id": socket.sent[-1]["event_id"],
                    },
                }
            )
        elif case == "interrupt":
            await client.handle_interruption()
        elif case == "new_input":
            await client.ws.handle(caption("replacement"))
        else:
            await client.close()
        assert not client.live_reply_pending()
    finally:
        await client.close()
