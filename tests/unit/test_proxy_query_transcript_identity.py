"""Exercise the no-server-VAD proxy at the native query result boundary."""

import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from config.prompts.prompts_task_tools import QUERY_TOOL_NAME
from main_logic.role_runtime.runtime import get_runtime
from tests.unit.test_realtime_tool_ownership import (
    _QueueSocket,
    _no_server_vad_client,
    _raw_tool_event,
    _wait_for_tool_tasks,
)
from tests.unit.test_role_query_voice_order import _voice_query_manager


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("mode", [None, "0"], ids=["default", "disabled"])
@pytest.mark.parametrize("orphan", [False, True], ids=["clean", "lost_previous_transcript"])
@pytest.mark.parametrize("final", ["matching", "anonymous", "unidentified", "new_item", "interrupt", "correction"])
async def test_proxy_query_does_not_reuse_a_prior_anonymous_start(monkeypatch, mode, orphan, final):
    started, release = asyncio.Event(), asyncio.Event()
    accepted, rotated = asyncio.Event(), asyncio.Event()
    manager = _voice_query_manager(monkeypatch, started, release, mode)
    manager._clear_tts_pipeline = AsyncMock()
    manager.send_user_activity = AsyncMock()

    async def accept(text, **kwargs):
        result = await manager.handle_input_transcript(text, **kwargs)
        if result is not False:
            accepted.set()
        return result

    async def rotate():
        await manager.rotate_speech_id_for_response_done()
        rotated.set()

    client = _no_server_vad_client(
        get_host_turn_id=manager.read_current_speech_id,
        on_new_message=manager.handle_new_message,
        on_sid_rotate=rotate,
        on_input_transcript_with_route=accept,
        on_input_transcript=accept,
    )
    manager.session = client
    owner = get_runtime(manager)
    client.on_tool_call = manager._make_tool_call_handler(client)
    socket = client.ws = _QueueSocket()
    client._on_connection_attached()
    receiving = asyncio.create_task(client.handle_messages())
    question = "Where are we with this task?"

    async def transcript(text, **identity):
        accepted.clear()
        socket.feed({
            "type": "conversation.item.input_audio_transcription.completed",
            "transcript": text, "content_index": 0, **identity,
        })
        await accepted.wait()

    try:
        async with asyncio.timeout(4):
            if orphan:
                # A was announced without an ID. Its transcript never arrived.
                socket.feed({"type": "input_audio_buffer.speech_started"})
                socket.feed({"type": "response.created", "response": {"id": "reply-A"}})
                socket.feed({"type": "response.done", "response": {"id": "reply-A"}})
                await rotated.wait()
                rotated.clear()
            identity = {} if final == "anonymous" else {"item_id": "B"}
            socket.feed({"type": "input_audio_buffer.speech_started", **identity})
            socket.feed({"type": "input_audio_buffer.committed", **identity})
            if final == "correction":
                # B was fully accounted for. Only a second, unlabelled input follows.
                await transcript(question, item_id="B")
            socket.feed({"type": "response.created", "response": {"id": "reply-B"}})
            socket.feed({
                **_raw_tool_event("lookup-b", "reply-B"), "name": QUERY_TOOL_NAME,
                "arguments": json.dumps({"question": question, "id": "B"}),
            })
            await started.wait()
            socket.feed({"type": "response.done", "response": {"id": "reply-B"}})
            await rotated.wait()
            if final == "matching":
                await transcript(question, item_id="B")
            elif final in {"anonymous", "unidentified"}:
                # With a named B, this final could be a late A, B missing its
                # ID, or a new utterance missing its start. Even identical
                # wording does not let a stale anonymous A identify it as B.
                await transcript(question)
            elif final == "new_item":
                await transcript(question, item_id="C")
            elif final == "interrupt":
                socket.feed({"type": "input_audio_buffer.speech_started", "item_id": "C"})
                await transcript(question, item_id="C")
            else:
                await transcript("Never mind. I meant the other task.")
            release.set()
            await _wait_for_tool_tasks(client)
    finally:
        release.set()
        socket.finish()
        await asyncio.wait_for(receiving, 2)
        if owner is not None:
            await owner.aclose()

    manager._post_to_task_system.assert_awaited_once()
    if final in {"matching", "anonymous"}:
        [event] = socket.sent
        assert event["type"] == "conversation.item.create"
        assert event["item"]["call_id"] == "lookup-b"
        assert event["item"]["output"] == "progress on task B"
    else:
        assert not socket.sent
