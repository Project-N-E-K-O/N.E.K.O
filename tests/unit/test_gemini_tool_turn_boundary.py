"""Gemini speech starts and provider interruptions retire only the superseded tools."""

import asyncio
from types import SimpleNamespace

import pytest

from main_logic.omni_realtime_client import OmniRealtimeClient, _gemini_support
from main_logic.tool_calling import ToolResult
from tests.unit.test_realtime_tool_ownership import _GeminiSession, _gemini_response, _wait_for_tool_tasks


pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


@pytest.fixture
async def gemini(monkeypatch):
    monkeypatch.setattr(_gemini_support, "types", SimpleNamespace(FunctionResponse=SimpleNamespace))
    monkeypatch.setattr("utils.token_tracker.TokenTracker.get_instance", lambda: None)
    client = OmniRealtimeClient(
        "wss://example.invalid/realtime", "test-key", model="gemini-live", api_type="gemini",
    )
    session = client.ws = client._gemini_session = _GeminiSession()
    client._on_connection_attached()
    generation = client._connection_generation

    async def receive(*, call=None, activity=None, sos=False, **content):
        event = _gemini_response(
            calls=((call, "lookup"),) if call else (),
            vad_signal_type="VAD_SIGNAL_TYPE_SOS" if sos else None,
        )
        if activity:
            event.voice_activity = SimpleNamespace(voice_activity_type=activity)
        if content:
            event.server_content = SimpleNamespace(model_turn=None, **content)
        await client._process_gemini_response(event, provider_session=session, connection_generation=generation)

    return client, session, receive


@pytest.mark.parametrize("signals", [
    ("activity",), ("activity", "sos"), ("sos", "activity"), ("combined",), ("interrupted",),
], ids="-".join)
async def test_gemini_retires_pending_batch_before_callbacks_and_accepts_next(gemini, signals):
    client, session, receive = gemini
    started, release = asyncio.Event(), asyncio.Event()

    async def lookup(call):
        if call.call_id == "old":
            started.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                pass  # A handler that completes anyway must not leak its stale result.
        return ToolResult(call_id=call.call_id, name=call.name, output=call.call_id)

    async def release_in_callback(*_):
        release.set()
        await _wait_for_tool_tasks(client)

    client.on_tool_call = lookup
    client.on_text_delta = release_in_callback
    try:
        async with asyncio.timeout(3):
            await receive(call="old")
            await started.wait()
            scope = client._tool_scope_generation
            for signal in signals:
                if signal == "combined":
                    await receive(activity="ACTIVITY_START", sos=True, interrupted=True)
                    assert client._tool_scope_generation == scope + 1
                elif signal == "interrupted":
                    await receive(
                        interrupted=True, turn_complete=True, output_transcription=SimpleNamespace(text="Checking."),
                    )
                    assert release.is_set()
                elif signal == "sos":
                    await receive(sos=True)
                else:
                    await receive(activity=SimpleNamespace(value="ACTIVITY_START"))
            await receive(call="next")
            await receive(activity="ACTIVITY_END")
            await receive(generation_complete=True, turn_complete=True)
    finally:
        release.set()
        await _wait_for_tool_tasks(client)

    [[result]] = session.tool_responses
    assert result.id == "next" and result.response == {"result": "next"}
    assert not session.client_contents


async def test_gemini_already_cancelled_reply_cannot_retire_successor_tool(gemini):
    client, session, receive = gemini
    started, release = asyncio.Event(), asyncio.Event()

    async def lookup(call):
        started.set()
        await release.wait()
        return ToolResult(call_id=call.call_id, name=call.name, output="current")

    client.on_tool_call = lookup
    await receive(output_transcription=SimpleNamespace(text="Previous answer"))
    client.note_user_turn_started()
    await client.handle_interruption()
    assert client._gemini_cancelled_terminal_pending
    try:
        await receive(call="next")
        await asyncio.wait_for(started.wait(), timeout=2)
        await receive(turn_complete=True, interrupted=True)
        assert not client._gemini_cancelled_terminal_pending
    finally:
        release.set()
        await _wait_for_tool_tasks(client)

    [[result]] = session.tool_responses
    assert result.id == "next" and result.response == {"result": "current"}
