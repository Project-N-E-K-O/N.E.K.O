"""Exercise the real Core publication path with desktop and non-WebSocket ports.

These tests verify delivery only, not an authorized external-input ingress. They
never connect to a provider or memory service, and retain Core's sync lane.
"""
import asyncio
from copy import deepcopy
from queue import Queue
from unittest.mock import AsyncMock

import pytest

from main_logic.core import LLMSessionManager
from main_logic.core import manager as manager_module
from tests.unit.session_handoff_harness import MemoryConfig, ConnectedSocket

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


class RecordingOutput:
    def __init__(self, result=True, error=None):
        self.frames = []
        self.result = result
        self.error = error

    async def send_text(self, message, **presentation):
        self.frames.append(("text", deepcopy(message), presentation))
        if self.error is not None:
            raise self.error
        return self.result

    async def send_turn_end(self, message):
        self.frames.append(("end", deepcopy(message)))
        if self.error is not None:
            raise self.error
        return self.result


@pytest.fixture
def make_manager(monkeypatch):
    config = MemoryConfig()
    monkeypatch.setattr(manager_module, "get_config_manager", lambda: config)

    def create(port=None):
        manager = LLMSessionManager(Queue(), "cat", "test prompt", dialogue_output=port)
        manager.websocket = ConnectedSocket()
        manager.current_speech_id = "turn-A"
        manager._push_focus_thinking = AsyncMock()
        # Observe delivery and the real memory queue, not external activity sinks.
        manager._flush_ai_turn_text_to_tracker = lambda **kwargs: None
        return manager

    return create


async def publish(manager, request_id="request-A"):
    return await manager.send_lanlan_response(
        "hello", is_first_chunk=True, request_id=request_id,
        track_ai_turn=False, cache_for_new_session=False,
    )


async def test_default_desktop_keeps_existing_text_and_terminal_protocol(make_manager):
    manager = make_manager()
    assert await publish(manager)
    await manager._emit_turn_end("request-A")
    frames = manager.websocket.messages
    assert frames[0]["type"] == "gemini_response"
    assert frames[0]["request_id"] == "request-A"
    assert frames[0]["turn_id"] == "turn-A"
    assert frames[-1] == {"type": "system", "data": "turn end", "request_id": "request-A"}
    queued = list(manager.sync_message_queue.queue)
    assert queued[0]["data"]["text"] == "hello"
    assert queued[-1]["data"] == "turn end"


async def test_explicit_output_receives_reply_and_end_without_using_desktop(make_manager):
    port = RecordingOutput()
    manager = make_manager(port)
    assert await publish(manager)
    await manager._emit_turn_end("request-A")
    assert [frame[0] for frame in port.frames] == ["text", "end"]
    assert all(frame[1]["request_id"] == "request-A" for frame in port.frames)
    assert manager.websocket.messages == []
    queued = list(manager.sync_message_queue.queue)
    assert queued[0]["data"]["text"] == "hello"
    assert queued[-1]["data"] == "turn end"


async def test_output_failure_never_falls_back_to_desktop_or_loses_sync_record(make_manager):
    for port in (RecordingOutput(result=False), RecordingOutput(error=RuntimeError("private payload"))):
        manager = make_manager(port)
        assert await publish(manager) is False
        await manager._emit_turn_end("request-A")
        assert manager.websocket.messages == []
        assert [f[0] for f in port.frames] == ["text", "end"]
        assert list(manager.sync_message_queue.queue)[0]["data"]["text"] == "hello"


async def test_disconnected_desktop_still_records_reply(make_manager):
    manager = make_manager()
    manager.websocket = None
    assert await publish(manager) is False
    await manager._emit_turn_end("request-A")
    assert list(manager.sync_message_queue.queue)[0]["data"]["text"] == "hello"


async def test_explicit_output_does_not_require_a_desktop_socket(make_manager):
    port = RecordingOutput()
    manager = make_manager(port)
    manager.websocket = None
    assert await publish(manager)
    await manager._emit_turn_end("request-A")
    assert [frame[0] for frame in port.frames] == ["text", "end"]


async def test_independent_managers_keep_outputs_and_request_ids_separate(make_manager):
    first, second = RecordingOutput(), RecordingOutput()
    left, right = make_manager(first), make_manager(second)
    assert all(await asyncio.gather(publish(left, "left"), publish(right, "right")))
    await asyncio.gather(left._emit_turn_end("left"), right._emit_turn_end("right"))
    assert all(frame[1]["request_id"] == "left" for frame in first.frames)
    assert all(frame[1]["request_id"] == "right" for frame in second.frames)
    assert left.websocket.messages == right.websocket.messages == []


@pytest.mark.parametrize("terminal", [False, True])
async def test_core_does_not_swallow_delivery_cancellation(make_manager, terminal):
    port = RecordingOutput(error=asyncio.CancelledError())
    manager = make_manager(port)
    with pytest.raises(asyncio.CancelledError):
        if terminal:
            await manager._emit_turn_end("request-A")
        else:
            await publish(manager)
    assert manager.websocket.messages == []
