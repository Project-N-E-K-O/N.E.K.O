"""The hold on dispatch after an external chat answered, on a route with no server VAD.

The lanlan.app free route and livestream mode send no ``speech_started`` /
``speech_stopped``: the client never opens a turn for the user, turns rotate
at ``response.done`` and the user's words arrive as a transcript. These tests
feed the client's receive loop those events and check that the hold keeps
``/nekopower/dispatch`` back for the reply that asked, and lets the next
input through. Everything is synthetic; no model or network is used.
"""

from __future__ import annotations

import asyncio
import json
import time
from queue import Queue

import httpx
import pytest

from main_logic.core.tool_calling import ToolCallingMixin
from main_logic.core.turn import TurnMixin
from main_logic.omni_realtime_client import OmniRealtimeClient
from main_logic.tool_calling import ToolRegistry
from tests.support.task_sets import wait_task_set_empty

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


class _Manager(ToolCallingMixin, TurnMixin):
    """The two mixins under test, without the session manager's ``__init__``."""


class _Socket:
    def __init__(self) -> None:
        self.messages: asyncio.Queue = asyncio.Queue()
        self.sent: list[dict] = []

    def __aiter__(self):
        return self

    async def __anext__(self):
        message = await self.messages.get()
        if message is None:
            raise StopAsyncIteration
        return json.dumps(message)

    async def send(self, payload: str) -> None:
        self.sent.append(json.loads(payload))

    async def close(self) -> None:
        return None


class _Clock:
    """The real monotonic clock, nudged so that no two readings are equal (a coarse clock may repeat)."""

    last = 0.0

    def __getattr__(self, name):
        return getattr(time, name)

    def monotonic(self) -> float:
        _Clock.last = max(time.monotonic(), _Clock.last + 1e-6)
        return _Clock.last


def _manager() -> _Manager:
    manager = object.__new__(_Manager)
    manager.user_language = "zh"
    manager.lanlan_name = "Lan"
    manager.input_mode = "audio"
    manager.current_speech_id = "speech-1"
    manager.tool_registry = ToolRegistry()
    manager.agent_flags = {"agent_enabled": True}
    manager.sync_message_queue = Queue()
    manager._fire_task = lambda coro: coro.close()
    manager._is_agent_enabled = lambda: True
    manager._push_focus_thinking = None
    return manager


async def test_without_server_vad_the_reply_that_asked_stays_held_and_the_next_input_goes_through(monkeypatch):
    for module in ("main_logic.core.tool_calling", "main_logic.core.turn"):
        monkeypatch.setattr(f"{module}.time", _Clock())
    manager = _manager()
    sent: list[str] = []

    class _AgentProcess:
        async def post(self, url, **kwargs):
            sent.append(url.rsplit("/", 1)[-1])
            if url.endswith("/nekopower/ask_session"):
                return httpx.Response(200, json={"status": "answered", "external": True, "text": "（围栏里的答案）"})
            return httpx.Response(200, json={"kind": "accepted", "text": "已受理。"})

    monkeypatch.setattr("utils.internal_http_client.get_internal_http_client", lambda: _AgentProcess())
    manager._register_task_tools()
    rotations: list[int] = []

    async def on_input_transcript(text, *args, **kwargs):
        manager._publish_user_utterance_to_plugin_bus(text, is_voice_source=True)

    async def on_text_delta(text, *args, **kwargs):
        # What send_character_response notes for the dispatch hold once the chunk is published.
        manager._note_she_said()

    async def on_response_done(*args, **kwargs):
        manager._close_turn_tool_state()

    async def on_sid_rotate():
        rotations.append(1)

    async def on_tool_call(call):
        return await manager._on_tool_call(call)

    # The lanlan.app host is what makes this the free route with no server VAD.
    client = OmniRealtimeClient(
        "wss://www.lanlan.app/realtime",
        "test-key",
        model="free-model",
        api_type="free",
        on_input_transcript=on_input_transcript,
        on_text_delta=on_text_delta,
        on_response_done=on_response_done,
        on_sid_rotate=on_sid_rotate,
        on_tool_call=on_tool_call,
    )
    assert client._has_server_vad is False
    manager.session = client
    socket = _Socket()
    client.ws = socket
    client._on_connection_attached()
    receiving = asyncio.create_task(client.handle_messages())

    async def feed(*events: dict) -> None:
        for event in events:
            socket.messages.put_nowait(event)
        while not socket.messages.empty():
            await asyncio.sleep(0)
        for _ in range(20):
            await asyncio.sleep(0)
        await asyncio.wait_for(wait_task_set_empty(client._tool_tasks, return_exceptions=True), timeout=2)

    def transcript(text: str) -> dict:
        return {"type": "conversation.item.input_audio_transcription.completed", "transcript": text}

    def created(response_id: str) -> dict:
        return {"type": "response.created", "response": {"id": response_id}}

    def says(response_id: str, text: str) -> dict:
        return {"type": "response.text.delta", "response_id": response_id, "delta": text}

    def tool(response_id: str, call_id: str, name: str, args: dict) -> dict:
        return {
            "type": "response.function_call_arguments.done",
            "response_id": response_id,
            "call_id": call_id,
            "name": name,
            "arguments": json.dumps(args, ensure_ascii=False),
        }

    def done(response_id: str) -> dict:
        return {"type": "response.done", "response": {"id": response_id, "status": "completed"}}

    try:
        # The user asks; she asks the external chat; the turn ends right after the tool call.
        await feed(transcript("问问 QQ 群里刚才怎么回事，然后照那个去办"), created("r1"))
        await feed(tool("r1", "c1", "ask_task_agent", {"target": "QQ群", "question": "刚才怎么回事"}), done("r1"))
        assert sent == ["ask_session"]
        # She relays the answer and, in the same reply, dispatches: held.
        await feed(created("r2"), says("r2", "群里说……"))
        await feed(tool("r2", "c2", "dispatch_task", {"task": "照群里说的去办"}), done("r2"))
        assert sent.count("dispatch") == 0
        assert rotations

        # The user really says something new: the reply to it may dispatch.
        await feed(transcript("好，那就派吧"), created("r3"), says("r3", "好的"))
        await feed(tool("r3", "c3", "dispatch_task", {"task": "整理成文档"}), done("r3"))
        assert sent.count("dispatch") == 1
    finally:
        socket.messages.put_nowait(None)
        await asyncio.wait_for(receiving, timeout=2)
