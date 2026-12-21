"""The hold on dispatch after an external chat answered, driven through the Gemini event handler.

``ask_task_agent`` handed back an answer from an external group or private
chat: dispatch waits for the user's next input (owner, 2026-12-05). Gemini
names no input a transcript belongs to, sends its tool call on its own before
any words, keeps the user's transcript until the next turn opens, and may
send ``turn_complete`` early. These tests feed ``_process_gemini_response``
the events in those orders and check that no ``/nekopower/dispatch`` request
goes out until the user really says something new. Everything is synthetic;
no model or network is used.
"""

from __future__ import annotations

import asyncio
import time
from queue import Queue
from types import SimpleNamespace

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


class _Session:
    def __init__(self) -> None:
        self.tool_responses: list[list] = []

    async def send_tool_response(self, *, function_responses) -> None:
        self.tool_responses.append(list(function_responses))

    async def send_client_content(self, *, turns, turn_complete) -> None:
        return None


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
    return manager


def _content(*, text: str = "", transcript: str = "", turn_complete: bool = False):
    model_turn = SimpleNamespace(parts=[SimpleNamespace(text=text, inline_data=None)]) if text else None
    return SimpleNamespace(
        tool_call=None,
        tool_call_cancellation=None,
        voice_activity_detection_signal=None,
        server_content=SimpleNamespace(
            input_transcription=SimpleNamespace(text=transcript) if transcript else None,
            # What she says arrives as the transcript of her audio.
            output_transcription=SimpleNamespace(text=text) if text else None,
            model_turn=model_turn,
            interrupted=False,
            turn_complete=turn_complete,
        ),
    )


def _tool_call(call_id: str, name: str, args: dict):
    return SimpleNamespace(
        tool_call=SimpleNamespace(function_calls=[SimpleNamespace(id=call_id, name=name, args=args)]),
        tool_call_cancellation=None,
        voice_activity_detection_signal=None,
        server_content=None,
    )


class _Clock:
    """The real clocks, nudged so that no two readings are equal (a coarse clock may give the same twice).

    Shared by the core modules and the Gemini handler: what the hold compares (she said something
    after the answer came back, strictly) then follows the order things happen in.
    """

    last = 0.0
    last_monotonic = 0.0

    def __getattr__(self, name):
        return getattr(time, name)

    def time(self) -> float:
        _Clock.last = max(time.time(), _Clock.last + 1e-6)
        return _Clock.last

    def monotonic(self) -> float:
        _Clock.last_monotonic = max(time.monotonic(), _Clock.last_monotonic + 1e-6)
        return _Clock.last_monotonic


async def _setup(monkeypatch):
    clock = _Clock()
    for module in ("main_logic.core.tool_calling", "main_logic.core.turn", "main_logic.omni_realtime_client._gemini_support"):
        monkeypatch.setattr(f"{module}.time", clock)

    monkeypatch.setattr(
        "main_logic.omni_realtime_client._gemini_support.types", SimpleNamespace(FunctionResponse=SimpleNamespace)
    )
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

    async def on_text_delta(text, *args, **kwargs):
        # What send_character_response notes for the dispatch hold once the chunk is published.
        manager._note_she_said()

    async def on_input_transcript(text, *args, **kwargs):
        manager._publish_user_utterance_to_plugin_bus(text, is_voice_source=True)

    async def on_response_done(*args, **kwargs):
        manager._close_turn_tool_state()

    async def on_tool_call(call):
        return await manager._on_tool_call(call)

    client = OmniRealtimeClient(
        "wss://example.invalid/realtime",
        "test-key",
        model="gemini-live",
        api_type="gemini",
        on_text_delta=on_text_delta,
        on_input_transcript=on_input_transcript,
        on_response_done=on_response_done,
        on_tool_call=on_tool_call,
    )
    manager.session = client
    manager._push_focus_thinking = None
    session = _Session()
    client._gemini_session = session
    client.ws = session
    client._on_connection_attached()
    generation = client._connection_generation

    async def feed(response) -> None:
        await client._process_gemini_response(response, provider_session=session, connection_generation=generation)
        await asyncio.wait_for(wait_task_set_empty(client._tool_tasks, return_exceptions=True), timeout=2)

    def user_speaks() -> None:
        # Local VAD heard the user (what _audio.py sets for speech above the threshold).
        client._user_recent_activity_time = clock.time()

    def quiet() -> None:
        # Long enough after the last AI frame for Gemini to take the next content as a new turn.
        client._ai_recent_activity_time = clock.time() - 10.0

    return manager, client, feed, user_speaks, quiet, sent, session


def _dispatches(sent: list[str]) -> int:
    return sent.count("dispatch")


@pytest.mark.parametrize("early_turn_complete", [False, True])
async def test_the_tool_call_before_any_words_with_a_late_transcript_does_not_let_dispatch_through(
    monkeypatch, early_turn_complete
):
    manager, client, feed, user_speaks, quiet, sent, session = await _setup(monkeypatch)
    # An earlier exchange, finished.
    user_speaks()
    await feed(_content(transcript="你好"))
    await feed(_content(text="你好呀"))
    await feed(_content(turn_complete=True))

    # The user asks; Gemini sends the tool call on its own, before any words.
    await asyncio.sleep(0.01)
    user_speaks()
    await asyncio.sleep(0.01)
    await feed(_tool_call("c1", "ask_task_agent", {"target": "QQ群", "question": "刚才怎么回事"}))
    assert sent == ["ask_session"]
    # The rest of the same input: the late transcript, maybe an early turn_complete, then the
    # first words of the very reply that asked, a while after.
    await feed(_content(transcript="问问 QQ 群里刚才怎么回事，然后照那个去办"))
    if early_turn_complete:
        await feed(_content(turn_complete=True))
    quiet()
    await feed(_content(text="群里说……"))
    await feed(_tool_call("c2", "dispatch_task", {"task": "照群里说的去办"}))

    assert _dispatches(sent) == 0
    assert len(session.tool_responses) == 2

    # The reply ends; the user really says something new.
    await feed(_content(turn_complete=True))
    await asyncio.sleep(0.01)
    user_speaks()
    await feed(_content(transcript="好，那就派吧"))
    quiet()
    await feed(_content(text="好的"))
    await feed(_tool_call("c3", "dispatch_task", {"task": "整理成文档"}))

    assert _dispatches(sent) == 1


async def test_the_next_input_whose_reply_starts_with_a_tool_call_lifts_the_hold(monkeypatch):
    # The reply with the external answer ended; the user asks something new; Gemini looks the
    # tasks up first (query_tasks), then speaks, then dispatches: that is a new input.
    manager, client, feed, user_speaks, quiet, sent, session = await _setup(monkeypatch)
    user_speaks()
    await asyncio.sleep(0.01)
    await feed(_tool_call("c1", "ask_task_agent", {"target": "QQ群", "question": "刚才怎么回事"}))
    await feed(_content(transcript="问问 QQ 群里刚才怎么回事"))
    quiet()
    await feed(_content(text="群里说……"))
    await feed(_content(turn_complete=True))

    await asyncio.sleep(0.01)
    user_speaks()
    await asyncio.sleep(0.01)
    await feed(_tool_call("c2", "query_tasks", {"question": ""}))
    await feed(_content(transcript="帮我订个明早七点的闹钟"))
    quiet()
    await feed(_content(text="好的"))
    await feed(_tool_call("c3", "dispatch_task", {"task": "订明早七点的闹钟"}))

    assert sent.count("query") == 1
    assert _dispatches(sent) == 1


async def test_a_short_sound_while_the_answer_is_on_its_way_does_not_let_dispatch_through(monkeypatch):
    # The user asks; the tool call; an early turn_complete; a short "嗯" (local VAD hears it) while
    # the external chat answers; then the reply's first words open a turn with the late transcript.
    manager, client, feed, user_speaks, quiet, sent, session = await _setup(monkeypatch)
    user_speaks()
    await feed(_content(transcript="你好"))
    await feed(_content(text="你好呀"))
    await feed(_content(turn_complete=True))

    await asyncio.sleep(0.01)
    user_speaks()
    await feed(_tool_call("c1", "ask_task_agent", {"target": "QQ群", "question": "刚才怎么回事"}))
    await feed(_content(turn_complete=True))
    await asyncio.sleep(0.01)
    user_speaks()
    await feed(_content(transcript="问问 QQ 群里刚才怎么回事，然后照那个去办"))
    await feed(_content(text="群里说……"))
    await feed(_tool_call("c2", "dispatch_task", {"task": "照群里说的去办"}))

    assert _dispatches(sent) == 0
