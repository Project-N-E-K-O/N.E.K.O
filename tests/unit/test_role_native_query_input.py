"""An independent composer submission can supersede a native lookup without new VAD."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from config.prompts.prompts_task_tools import QUERY_TOOL_NAME
from main_logic.omni_realtime_client import OmniRealtimeClient, _gemini_support
from main_logic.role_runtime.runtime import get_runtime
from main_logic.tool_calling import ToolResult
from main_routers.game_router import runtime as game
from tests.unit.game_route_test_helpers import gr_patch_all
from tests.unit.test_realtime_tool_ownership import (
    _GeminiSession, _QueueSocket, _SendGate, _no_server_vad_client, _raw_tool_event, _wait_for_tool_tasks,
)
from tests.unit.test_role_query_voice_order import _voice_query_manager


async def _game_message(monkeypatch, manager, message):
    # The game consumes typed input without replacing the active voice session.
    respond = AsyncMock(return_value={"skipped": True})
    gr_patch_all(monkeypatch, "get_session_manager", lambda: {manager.lanlan_name: manager})
    monkeypatch.setattr(game, "_run_game_chat", respond)
    monkeypatch.setattr(game, "_append_game_session_debug_log", Mock())
    manager.send_user_activity = AsyncMock()
    state = game._build_route_state("soccer", "match", manager.lanlan_name)
    monkeypatch.setattr(game, "_get_active_game_route_state", lambda *_: state)
    manager.acquire_takeover("game", game.route_external_voice_transcript)
    if message is not None:
        assert await game.route_external_stream_message(
            manager.lanlan_name, {"input_type": "text", **message},
        )
    return respond


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("phase, message, superseded", [
    ("wait_bubble", {"data": "Let's focus on the match instead."}, True),
    ("registry", {"data": "Let's play!", "source": "react-chat-window"}, True),
    ("registry", None, False),
    ("registry", {"data": "  "}, False),
    ("registry", {"data": "Drop prompt", "source": "avatar-drop"}, False),
])
async def test_game_input_during_native_query(monkeypatch, phase, message, superseded):
    started, release = asyncio.Event(), asyncio.Event()
    manager = _voice_query_manager(monkeypatch, started, release, None)
    client = manager.session = OmniRealtimeClient(
        "wss://example.invalid/realtime", "test-key", model="gpt-realtime", api_type="gpt",
        get_host_turn_id=manager.read_current_speech_id,
        on_input_transcript_with_route=manager.handle_input_transcript,
    )
    owner = get_runtime(manager)
    client.on_tool_call = manager._make_tool_call_handler(client)
    socket = client.ws = _QueueSocket()
    client._on_connection_attached()

    async def wait_bubble(_):
        started.set()
        await release.wait()

    if phase == "wait_bubble":
        manager._push_focus_thinking = wait_bubble

    receive = asyncio.create_task(client.handle_messages())
    try:
        async with asyncio.timeout(4):
            socket.feed({"type": "input_audio_buffer.speech_started", "item_id": "B"})
            socket.feed({
                **_raw_tool_event("lookup-b"), "name": QUERY_TOOL_NAME,
                "arguments": json.dumps({"question": "task status", "id": "B"}),
            })
            await started.wait()
            respond = await _game_message(monkeypatch, manager, message)
            if message and message["data"].strip():
                respond.assert_awaited_once()
                assert respond.await_args.args[2]["kind"] == "user-text"
                assert owner.input_revision == 1
            else:
                respond.assert_not_called()
                assert owner.input_revision == 0
            assert manager.session is client
            release.set()
            await _wait_for_tool_tasks(client)
            socket.feed({"type": "response.created", "response": {"id": "followup"}})
            socket.feed({"type": "response.done", "response": {"id": "followup"}})
            await client._response_arbiter.wait_until_idle(timeout=1)
    finally:
        release.set()
        socket.finish()
        await asyncio.wait_for(receive, 2)
        await owner.aclose()

    outputs = [
        event["item"] for event in socket.sent
        if event["type"] == "conversation.item.create" and event["item"]["type"] == "function_call_output"
    ]
    assert [item["call_id"] for item in outputs] == ["lookup-b"]
    if superseded:
        assert outputs[0]["output"] != "progress on task B"
        assert json.loads(outputs[0]["output"]) == {"error": "task_query_unavailable", "retry": False}
    else:
        assert outputs[0]["output"] == "progress on task B"
    assert manager._post_to_task_system.await_count == (1 if phase == "registry" else 0)


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("provider, phase, mode, changed", [
    ("raw", "queued", None, True), ("raw", "item", None, True), ("raw", "continuation", None, True),
    ("proxy", "item", None, True), ("raw", "item", "1", True),
    ("raw", "mixed", None, True), ("proxy", "mixed", None, True),
    ("raw", "second", None, True), ("proxy", "second", None, True),
    ("raw", "second", "1", True), ("raw", "second", "0", True),
    ("raw", "second", None, False), ("raw", "retired", None, True),
    ("raw", "item", None, False), ("raw", "item", "0", True),
])
async def test_game_input_after_native_lookup(monkeypatch, provider, phase, mode, changed):
    started, release = asyncio.Event(), asyncio.Event()
    manager = _voice_query_manager(monkeypatch, started, release, mode)
    client = manager.session = _no_server_vad_client() if provider == "proxy" else OmniRealtimeClient(
        "wss://example.invalid/realtime", "test-key", model="gpt-realtime", api_type="gpt",
    )
    owner = get_runtime(manager)
    client.on_tool_call = manager._make_tool_call_handler(client)
    socket = client.ws = _QueueSocket()
    client._on_connection_attached()
    arbiter = client._ensure_response_arbiter()
    gate = _SendGate()
    two_queries = phase in ("second", "retired")
    if phase == "queued":
        arbiter.pause_dispatch("blocked")
    elif phase in ("item", "mixed"):
        client._send_semaphore = gate
        if phase == "mixed":
            run = client.on_tool_call

            async def handle(call):
                if call.name == QUERY_TOOL_NAME:
                    return await run(call)
                return ToolResult(call_id=call.call_id, name=call.name, output="sibling")

            client.on_tool_call = handle
    else:
        send = socket.send

        async def block_after_first_write(payload):
            await send(payload)
            client._send_semaphore = gate

        socket.send = block_after_first_write

    receive = asyncio.create_task(client.handle_messages())
    try:
        async with asyncio.timeout(4):
            socket.feed({"type": "input_audio_buffer.speech_started", "item_id": "B"})
            socket.feed({
                **_raw_tool_event("lookup-b"), "name": QUERY_TOOL_NAME,
                "arguments": json.dumps({"question": "task status", "id": "B"}),
            })
            if phase == "mixed":
                socket.feed(_raw_tool_event("other"))
            elif two_queries:
                socket.feed({
                    **_raw_tool_event("lookup-c"), "name": QUERY_TOOL_NAME,
                    "arguments": json.dumps({"question": "another task", "id": "C"}),
                })
            await started.wait()
            release.set()
            if phase == "queued":
                while not arbiter._queued_by_ticket:
                    await asyncio.sleep(0)
            else:
                await gate.entered.wait()
            assert len(socket.sent) == int(phase == "continuation" or two_queries)
            await _game_message(monkeypatch, manager, {"data": "Let's play!"} if changed else None)
            if phase == "retired":
                client.note_user_turn_started()
            assert manager.session is client
            gate.release.set()
            arbiter.resume_dispatch()
            await _wait_for_tool_tasks(client)
            if (provider == "proxy" and socket.sent) or any(e["type"] == "response.create" for e in socket.sent):
                socket.feed({"type": "response.created", "response": {"id": "followup"}})
                socket.feed({"type": "response.done", "response": {"id": "followup"}})
            await arbiter.wait_until_idle(timeout=1)
    finally:
        gate.release.set()
        release.set()
        arbiter.resume_dispatch()
        socket.finish()
        await asyncio.wait_for(receive, 2)
        await arbiter.shutdown()
        if owner is not None:
            await owner.aclose()

    stale = changed and mode != "0"
    if phase == "mixed":
        query, sibling = [event["item"] for event in socket.sent if "item" in event]
        assert query["call_id"] == "lookup-b"
        assert json.loads(query["output"]) == {"error": "task_query_unavailable", "retry": False}
        assert sibling["call_id"] == "other" and sibling["output"] == "sibling"
    elif two_queries:
        first, *rest = [event["item"] for event in socket.sent if "item" in event]
        assert first["call_id"] == "lookup-b" and first["output"] == "progress on task B"
        if phase == "retired" or (stale and provider == "proxy"):
            assert not rest
        else:
            [second] = rest
            assert second["call_id"] == "lookup-c"
            if stale:
                assert json.loads(second["output"]) == {"error": "task_query_unavailable", "retry": False}
            else:
                assert second["output"] == "progress on task C"
    elif stale and phase != "continuation":
        assert socket.sent == []
    else:
        [item] = [event["item"] for event in socket.sent if "item" in event]
        assert item["call_id"] == "lookup-b" and item["output"] == "progress on task B"
    expect_create = provider == "raw" and (not stale or phase == "mixed")
    assert sum(e["type"] == "response.create" for e in socket.sent) == int(expect_create)
    assert manager._post_to_task_system.await_count == (2 if two_queries else 1)


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("first_reply", ["unannounced", "started", "finished", "cancel_wait"])
async def test_expired_proxy_sibling_does_not_release_the_first_response(monkeypatch, first_reply):
    started, release = asyncio.Event(), asyncio.Event()
    manager = _voice_query_manager(monkeypatch, started, release, None)
    client = manager.session = _no_server_vad_client()
    owner = get_runtime(manager)
    client.on_tool_call = manager._make_tool_call_handler(client)
    socket = client.ws = _QueueSocket()
    client._on_connection_attached()
    arbiter = client._ensure_response_arbiter()
    gate = _SendGate()
    cancel_gate = _SendGate()
    send = socket.send

    async def block_second(payload):
        await send(payload)
        client._send_semaphore = gate

    socket.send = block_second
    receive = asyncio.create_task(client.handle_messages())
    try:
        async with asyncio.timeout(4):
            socket.feed({"type": "input_audio_buffer.speech_started", "item_id": "B"})
            for key in ("B", "C"):
                socket.feed({
                    **_raw_tool_event("lookup-" + key), "name": QUERY_TOOL_NAME,
                    "arguments": json.dumps({"question": "task status", "id": key}),
                })
            await started.wait()
            release.set()
            await gate.entered.wait()
            [first] = socket.sent
            assert first["item"]["call_id"] == "lookup-B"
            original = arbiter._current
            successor = await arbiter.enqueue(source="proactive")
            created = {"type": "response.created", "response": {"id": "from-first-item"}}
            done = {"type": "response.done", "response": {"id": "from-first-item"}}
            if first_reply != "unannounced":
                socket.feed(created)
                await original.ticket.started
            if first_reply == "finished":
                socket.feed(done)
                await original.terminal

            await _game_message(monkeypatch, manager, {"data": "Let's play!"})
            if first_reply == "cancel_wait":
                client._send_semaphore = cancel_gate
            gate.release.set()
            await _wait_for_tool_tasks(client)
            if first_reply == "cancel_wait":
                await cancel_gate.entered.wait()
                socket.feed(done)
                await original.terminal
                socket.feed({"type": "response.created", "response": {"id": "other"}})
                while "other" not in arbiter._server_response_ids:
                    await asyncio.sleep(0)
                cancel_gate.release.set()
                await original.completed
                assert not successor.sent.done()
                assert socket.sent == [first]
                socket.feed({"type": "response.done", "response": {"id": "other"}})
            elif first_reply != "finished":
                assert arbiter._response_owner is arbiter._current is original
                assert not successor.sent.done()
                if first_reply == "unannounced":
                    socket.feed(created)
                    await original.ticket.started
                socket.feed(done)
            await successor.sent
            assert not successor.started.done()
            assert original.submitted_item_event_ids == [first["event_id"]]
            cancel_needed = first_reply in ("unannounced", "started")
            assert sum(e["type"] == "response.cancel" for e in socket.sent) == int(cancel_needed)
            assert [e for e in socket.sent if "item" in e] == [first]
            socket.feed({"type": "response.created", "response": {"id": "next"}})
            socket.feed({"type": "response.done", "response": {"id": "next"}})
            await successor.done
            await arbiter.wait_until_idle(timeout=1)
    finally:
        cancel_gate.release.set()
        gate.release.set()
        release.set()
        socket.finish()
        await asyncio.wait_for(receive, 2)
        await arbiter.shutdown()
        await owner.aclose()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_game_input_during_gemini_sibling_keeps_batch_paired(monkeypatch):
    from google.genai import types

    monkeypatch.setattr(_gemini_support, "types", types)
    started, release = asyncio.Event(), asyncio.Event()
    manager = _voice_query_manager(monkeypatch, started, release, None)
    client = manager.session = OmniRealtimeClient(
        "wss://example.invalid/realtime", "test-key", model="gemini-live", api_type="gemini",
    )
    owner = get_runtime(manager)
    provider = client.ws = client._gemini_session = _GeminiSession()
    client._on_connection_attached()
    run = manager._make_tool_call_handler(client)
    ready, finish = asyncio.Event(), asyncio.Event()

    async def handle(call):
        if call.name == QUERY_TOOL_NAME:
            result = await run(call)
            assert result.output == "progress on task B"
            ready.set()
            return result
        await finish.wait()
        return ToolResult(call_id=call.call_id, name=call.name, output="sibling")

    client.on_tool_call = handle
    release.set()
    try:
        await client._process_gemini_response(types.LiveServerMessage(tool_call={"function_calls": [
            {"id": "lookup-b", "name": QUERY_TOOL_NAME, "args": {"question": "task status", "id": "B"}},
            {"id": "other", "name": "another"},
        ]}), provider_session=provider, connection_generation=client._connection_generation)
        await asyncio.wait_for(ready.wait(), timeout=2)
        await _game_message(monkeypatch, manager, {"data": "Let's play!"})
    finally:
        finish.set()
        await _wait_for_tool_tasks(client)
        await owner.aclose()

    [[query, sibling]] = provider.tool_responses
    assert query.id == "lookup-b" and query.response == {"error": "task_query_unavailable", "retry": False}
    assert sibling.id == "other" and sibling.response == {"result": "sibling"}
    manager._post_to_task_system.assert_awaited_once()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_game_input_expires_ready_live_progress(monkeypatch):
    from main_logic.live_lookup import bind_live_lookup

    manager = _voice_query_manager(monkeypatch, asyncio.Event(), asyncio.Event(), None)
    manager._post_to_task_system = AsyncMock(return_value=({"text": "task progress"}, True))
    client = manager.session = OmniRealtimeClient(
        "wss://example.invalid/v1/realtime", "test-key", model="gpt-live-1.2", api_type="openai",
    )
    client.ws = SimpleNamespace(current=lambda: True)
    client.on_tool_call = manager._make_tool_call_handler(client)
    owner = get_runtime(manager)
    try:
        ready = await bind_live_lookup(manager, client)("progress", "task status", lambda: True)
        assert ready.valid() and json.loads(ready.content)["result"] == "task progress"
        await _game_message(monkeypatch, manager, {"data": "Let's play!"})
        assert not ready.valid()
        manager._post_to_task_system.assert_awaited_once()
    finally:
        await owner.aclose()
