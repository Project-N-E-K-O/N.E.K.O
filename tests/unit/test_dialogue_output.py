"""Desktop wire compatibility and transport ownership for Core output ports."""
import asyncio
from copy import deepcopy
from enum import Enum
from types import SimpleNamespace

import pytest

from main_logic.dialogue_output import WebSocketDialogueOutput

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


class State(Enum):
    CONNECTED = 1
    DISCONNECTED = 2


class Socket:
    def __init__(self, *, connected=True, capabilities=()):
        self.client_state = State.CONNECTED if connected else State.DISCONNECTED
        self.capabilities = set(capabilities)
        self.sent = []

    async def send_json(self, message):
        self.sent.append(deepcopy(message))


def output(owner):
    return WebSocketDialogueOutput(
        lambda: owner.socket,
        lambda: owner.lock,
        lambda socket, capability: capability in socket.capabilities,
    )


@pytest.mark.parametrize("socket", [None, object(), Socket(connected=False)])
async def test_disconnected_output_returns_false(socket):
    port = output(SimpleNamespace(socket=socket, lock=None))
    assert await port.send_text({"text": "hello"}) is False
    assert await port.send_turn_end({"type": "system", "data": "turn end"}) is False


@pytest.mark.parametrize("capabilities", [(), ("spoken_delta",)])
@pytest.mark.parametrize("ui,tts,cutover", [
    (True, True, False), (False, True, False), (True, False, False),
    (True, True, True), (False, False, True),
])
async def test_presentation_flags_are_wire_only(capabilities, ui, tts, cutover):
    socket = Socket(capabilities=capabilities)
    port = output(SimpleNamespace(socket=socket, lock=asyncio.Lock()))
    message = {"type": "assistant_response", "text": "reply", "request_id": "req", "turn_id": "turn"}
    original = deepcopy(message)
    assert await port.send_text(message, ui_enabled=ui, tts_enabled=tts, tts_cutover=cutover)
    expected = dict(original)
    if capabilities:
        if not ui:
            expected["ui_enabled"] = False
        if not tts:
            expected["tts_enabled"] = False
        if cutover:
            expected["tts_cutover"] = True
    assert socket.sent == [expected]
    assert message == original


async def test_connection_is_resolved_after_acquiring_text_lock():
    old, replacement = Socket(), Socket()
    entered = asyncio.Event()

    class Lock:
        def __init__(self):
            self.lock = asyncio.Lock()

        async def __aenter__(self):
            entered.set()
            await self.lock.acquire()

        async def __aexit__(self, *args):
            self.lock.release()

    lock = Lock()
    owner = SimpleNamespace(socket=old, lock=lock)
    await lock.lock.acquire()
    task = asyncio.create_task(output(owner).send_text({"text": "reply"}))
    try:
        await asyncio.wait_for(entered.wait(), 1)
        owner.socket = replacement
    finally:
        lock.lock.release()
    assert await asyncio.wait_for(task, 1)
    assert old.sent == []
    assert replacement.sent == [{"text": "reply"}]


@pytest.mark.parametrize("request_id", [None, "request-A"])
async def test_normal_terminal_wire_shape_and_memory_metadata_are_preserved(request_id):
    socket = Socket()
    lock = asyncio.Lock()
    port = output(SimpleNamespace(socket=socket, lock=lock))
    message = {
        "type": "system", "data": "turn end", "meta": {"scope": "test"},
        "acted_through_tools": True, "chat_original_id": "record",
    }
    if request_id is not None:
        message["request_id"] = request_id
    original = deepcopy(message)
    # Session retirement may own the desktop lock. Terminal delivery must not
    # acquire it again, or completion can deadlock its own retirement.
    async with lock:
        assert await asyncio.wait_for(port.send_turn_end(message), 1)
    assert socket.sent == [{
        "type": "system", "data": "turn end", "request_id": request_id,
        "meta": {"scope": "test"},
    }]
    assert message == original


async def test_callback_terminal_passes_through_existing_fields():
    socket = Socket()
    message = {"type": "system", "data": "turn end agent_callback", "request_id": "a", "proactive_kind": "test"}
    assert await output(SimpleNamespace(socket=socket, lock=None)).send_turn_end(message)
    assert socket.sent == [message]


@pytest.mark.parametrize("method,payload", [
    ("send_text", {"text": "hello"}),
    ("send_turn_end", {"type": "system", "data": "turn end"}),
])
@pytest.mark.parametrize("error", [RuntimeError, asyncio.CancelledError])
async def test_transport_errors_and_cancellation_propagate(method, payload, error):
    class FailingSocket(Socket):
        async def send_json(self, message):
            raise error()

    lock = asyncio.Lock()
    port = output(SimpleNamespace(socket=FailingSocket(), lock=lock))
    with pytest.raises(error):
        await getattr(port, method)(payload)
    assert not lock.locked()
