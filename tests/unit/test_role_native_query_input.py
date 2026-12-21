"""An independent composer submission can supersede a native lookup without new VAD."""

import asyncio
import json
from unittest.mock import AsyncMock, Mock

import pytest

from config.prompts.prompts_task_tools import QUERY_TOOL_NAME
from main_logic.omni_realtime_client import OmniRealtimeClient
from main_logic.role_runtime.runtime import get_runtime
from main_routers.game_router import runtime as game
from tests.unit.game_route_test_helpers import gr_patch_all
from tests.unit.test_realtime_tool_ownership import _QueueSocket, _raw_tool_event, _wait_for_tool_tasks
from tests.unit.test_role_query_voice_order import _voice_query_manager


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

    # The game consumes typed input without replacing the active voice session.
    respond = AsyncMock(return_value={"skipped": True})
    gr_patch_all(monkeypatch, "get_session_manager", lambda: {manager.lanlan_name: manager})
    monkeypatch.setattr(game, "_run_game_chat", respond)
    monkeypatch.setattr(game, "_append_game_session_debug_log", Mock())
    manager.send_user_activity = AsyncMock()
    receive = asyncio.create_task(client.handle_messages())
    try:
        async with asyncio.timeout(4):
            socket.feed({"type": "input_audio_buffer.speech_started", "item_id": "B"})
            socket.feed({
                **_raw_tool_event("lookup-b"), "name": QUERY_TOOL_NAME,
                "arguments": json.dumps({"question": "task status", "id": "B"}),
            })
            await started.wait()
            state = game._build_route_state("soccer", "match", manager.lanlan_name)
            monkeypatch.setattr(game, "_get_active_game_route_state", lambda *_: state)
            manager.acquire_takeover("game", game.route_external_voice_transcript)
            if message is not None:
                assert await game.route_external_stream_message(
                    manager.lanlan_name, {"input_type": "text", **message},
                )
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
