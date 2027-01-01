"""Exercise the real Core publication path with desktop and non-WebSocket ports.

These tests verify delivery only, not an authorized external-input ingress. They
never connect to a provider or memory service, and retain Core's sync lane.
"""
import asyncio
import time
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

    async def send_turn_end(self, message, *, desktop_payload=None):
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
    return await manager.send_character_response(
        "hello", is_first_chunk=True, request_id=request_id,
        track_ai_turn=False, cache_for_new_session=False,
    )


async def test_default_desktop_keeps_existing_text_and_terminal_protocol(make_manager):
    manager = make_manager()
    assert await publish(manager)
    await manager._emit_turn_end("request-A")
    frames = manager.websocket.messages
    assert frames[0]["type"] == "assistant_response"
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


async def test_background_reply_presentation_hint_is_desktop_only(make_manager):
    port = RecordingOutput()
    manager = make_manager(port)
    assert await manager.send_character_response(
        "hello", is_first_chunk=True, expected_speech_id=manager.current_speech_id,
    )
    original = manager.sync_message_queue.get_nowait()["data"]
    assert "assistant_initiated" not in original
    assert port.frames[0][1] == original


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


async def test_cooldown_turn_end_uses_the_configured_output(make_manager):
    port = RecordingOutput()
    manager = make_manager(port)
    manager.send_status = AsyncMock()
    manager._memory_error_retry_after = time.time() + 60
    manager._last_cooldown_turn_end_time = 0
    assert manager._emit_cooldown_turn_end_if_needed() is True
    await asyncio.gather(*list(manager._bg_tasks))
    assert [frame[0] for frame in port.frames] == ["end"]
    assert manager.websocket.messages == []
    assert list(manager.sync_message_queue.queue)[-1]["data"] == "turn end"


async def test_cooldown_turn_end_failure_never_falls_back_to_desktop(make_manager):
    port = RecordingOutput(error=RuntimeError("private payload"))
    manager = make_manager(port)
    manager.send_status = AsyncMock()
    manager._memory_error_retry_after = time.time() + 60
    manager._last_cooldown_turn_end_time = 0
    assert manager._emit_cooldown_turn_end_if_needed() is True
    await asyncio.gather(*list(manager._bg_tasks))
    assert [frame[0] for frame in port.frames] == ["end"]
    assert manager.websocket.messages == []
    assert list(manager.sync_message_queue.queue)[-1]["data"] == "turn end"


async def test_cooldown_turn_end_keeps_the_legacy_desktop_frame(make_manager):
    manager = make_manager()
    manager.send_status = AsyncMock()
    manager._memory_error_retry_after = time.time() + 60
    manager._last_cooldown_turn_end_time = 0
    assert manager._emit_cooldown_turn_end_if_needed() is True
    await asyncio.gather(*list(manager._bg_tasks))
    assert manager.websocket.messages == [{"type": "system", "data": "turn end"}]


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


async def publish_special(manager, entry):
    manager.use_tts = False
    if entry == "mirror":
        await manager.mirror_assistant_output(
            "hello", metadata={"source": "test"}, request_id="request-A", finalize_turn=True,
        )
    elif entry == "callback":
        await publish(manager)
        await manager.handle_proactive_complete()
    else:
        assert await manager.finish_proactive_delivery("hello")


@pytest.mark.parametrize("entry", ["mirror", "callback", "proactive"])
@pytest.mark.parametrize("desktop_connected", [False, True])
async def test_special_entry_text_and_end_use_same_output(make_manager, entry, desktop_connected):
    port = RecordingOutput()
    manager = make_manager(port)
    socket = manager.websocket
    if not desktop_connected:
        manager.websocket = None
    await publish_special(manager, entry)
    assert [frame[0] for frame in port.frames] == ["text", "end"]
    queued = list(manager.sync_message_queue.queue)
    assert port.frames[-1][1] == queued[-1]
    assert queued[-1]["data"].startswith("turn end")
    assert socket.messages == []


@pytest.mark.parametrize("entry", ["mirror", "callback", "proactive"])
async def test_special_entry_keeps_legacy_desktop_terminal_shape(make_manager, entry):
    manager = make_manager()
    await publish_special(manager, entry)
    terminal = list(manager.sync_message_queue.queue)[-1]
    expected = {"type": "system", "data": "turn end"} if entry == "proactive" else terminal
    assert manager.websocket.messages[-1] == expected


@pytest.mark.parametrize("entry", ["mirror", "callback", "proactive"])
@pytest.mark.parametrize("error", [RuntimeError, asyncio.CancelledError])
async def test_special_terminal_failure_never_falls_back_or_loses_memory(make_manager, entry, error):
    port = RecordingOutput()
    original_end = port.send_turn_end

    async def fail_end(message, **kwargs):
        await original_end(message, **kwargs)
        raise error()

    port.send_turn_end = fail_end
    manager = make_manager(port)
    if error is asyncio.CancelledError:
        with pytest.raises(asyncio.CancelledError):
            await publish_special(manager, entry)
    else:
        await publish_special(manager, entry)
    assert [frame[0] for frame in port.frames] == ["text", "end"]
    assert list(manager.sync_message_queue.queue)[-1] == port.frames[-1][1]
    assert manager.websocket.messages == []
