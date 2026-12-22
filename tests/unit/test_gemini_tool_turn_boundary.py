"""Gemini speech starts and provider interruptions retire only the superseded tools."""

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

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
            event.server_content = SimpleNamespace(**{"model_turn": None, **content})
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


@pytest.mark.parametrize("boundary", ["interrupted", "mixed", "sos", "activity", "close"])
async def test_gemini_notification_abandons_delivery_not_user_work(gemini, monkeypatch, boundary):
    from main_logic.omni_realtime_client import _responses

    monkeypatch.setattr(_responses, "_GEMINI_PROACTIVE_TOOL_SETTLE_SECONDS", 0)
    client, session, receive = gemini
    started, release = asyncio.Event(), asyncio.Event()
    completed, cancelled = [], []

    async def lookup(call):
        started.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            cancelled.append(call.call_id)  # Return anyway to exercise the collector fence.
        else:
            completed.append(call.call_id)
        return ToolResult(call_id=call.call_id, name=call.name, output=call.call_id)

    client.on_tool_call = lookup
    try:
        await receive(call="user")
        await asyncio.wait_for(started.wait(), timeout=2)
        await client.inject_text_and_request_response("Notification")
        [[reply]] = session.tool_responses
        assert reply.id == "user" and reply.response["abandoned"] is True
        assert session.client_contents == [True]

        if boundary == "mixed":
            # The original collector may already be gone. A live call in the
            # same scope must still be cancelled by the provider interruption.
            await asyncio.wait_for(asyncio.gather(*client._tool_batch_by_collector_task()), timeout=2)
            started.clear()
            await receive(call="current")
            await asyncio.wait_for(started.wait(), timeout=2)
            monkeypatch.setattr(_responses, "_GEMINI_PROACTIVE_TOOL_SETTLE_SECONDS", 5)
            waiting = asyncio.create_task(client.inject_text_and_request_response("Next notification"))
            await asyncio.sleep(0)  # Park the inject in the wait for the current tool.
            assert not waiting.done()
            await receive(interrupted=True)
            await receive(interrupted=True)
            with pytest.raises(RuntimeError, match="superseded"):
                await asyncio.wait_for(waiting, timeout=2)
            assert session.client_contents == [True]
        elif boundary == "close":
            await client.close()
        else:
            await receive(
                interrupted=True, sos=boundary == "sos",
                activity="ACTIVITY_START" if boundary == "activity" else None,
            )
    finally:
        release.set()
        await _wait_for_tool_tasks(client)

    if boundary in ("sos", "activity", "close"):
        assert cancelled == ["user"] and not completed
    else:
        assert completed == ["user"]
        assert cancelled == (["current"] if boundary == "mixed" else [])
    assert session.tool_responses == [[reply]]
    assert not client._tool_batch_entries_by_task()


@pytest.mark.parametrize("changed", [False, True], ids=["current", "game_input"])
async def test_gemini_plugin_batch_with_one_ready_and_one_running(gemini, monkeypatch, changed):
    from main_logic.role_runtime.runtime import get_runtime
    from main_logic.tool_calling import ToolDefinition
    from tests.unit.test_role_native_query_input import _game_message
    from tests.unit.test_role_query_voice_order import _voice_query_manager

    client, session, _ = gemini
    started, release, ready = asyncio.Event(), asyncio.Event(), asyncio.Event()
    manager = _voice_query_manager(monkeypatch, started, release, None)
    manager.session = client

    async def forecast(_):
        started.set()
        await release.wait()
        return {"tomorrow": "rain"}

    weather, outlook = AsyncMock(return_value={"now": "sun"}), AsyncMock(side_effect=forecast)
    for name, handler in (("weather", weather), ("forecast", outlook)):
        manager.tool_registry.register(ToolDefinition(
            name=name, description="Fixture", handler=handler, metadata={"source": "plugin:fixture"},
        ))
    owner = get_runtime(manager)
    run = manager._make_tool_call_handler(client)

    async def handle(call):
        result = await run(call)
        if call.name == "weather":
            ready.set()
        return result

    client.on_tool_call = handle
    try:
        await client._process_gemini_response(
            _gemini_response(calls=(("a", "weather"), ("b", "forecast"))),
            provider_session=session, connection_generation=client._connection_generation,
        )
        await asyncio.wait_for(asyncio.gather(ready.wait(), started.wait()), timeout=2)
        assert not session.tool_responses
        await _game_message(monkeypatch, manager, {"data": "Let's play!"} if changed else None)
    finally:
        release.set()
        await _wait_for_tool_tasks(client)
        await owner.aclose()

    weather.assert_awaited_once()
    outlook.assert_awaited_once()
    if changed:
        assert not session.tool_responses
    else:
        [batch] = session.tool_responses
        assert [(r.id, r.response) for r in batch] == [("a", {"now": "sun"}), ("b", {"tomorrow": "rain"})]


@pytest.mark.parametrize("boundary", ["local", "expired", "sos", "activity", "tool_only"])
async def test_gemini_old_terminal_does_not_retire_successor_tool(gemini, boundary):
    from google.genai import types

    client, session, _ = gemini
    started, release = asyncio.Event(), asyncio.Event()

    async def receive(**payload):
        await client._process_gemini_response(
            types.LiveServerMessage(**payload),
            provider_session=session,
            connection_generation=client._connection_generation,
        )

    async def lookup(call):
        if call.call_id == "next":
            started.set()
            await release.wait()
        return ToolResult(call_id=call.call_id, name=call.name, output=call.call_id)

    client.on_tool_call = lookup
    if boundary == "tool_only":
        await receive(tool_call={"function_calls": [{"id": "old", "name": "lookup"}]})
        await _wait_for_tool_tasks(client)
    else:
        await receive(server_content={"output_transcription": {"text": "Previous answer"}})

    if boundary in ("local", "expired"):
        client.note_user_turn_started()
        await client.handle_interruption()
        assert client._gemini_cancelled_terminal_pending
        if boundary == "expired":
            await client._gemini_send_user_turn("Next question")
            assert not client._gemini_cancelled_terminal_awaiting_delivery
            client._gemini_cancelled_terminal_deadline = 0.0
    elif boundary == "activity":
        await receive(voice_activity={"voice_activity_type": "ACTIVITY_START"})
    else:
        await receive(voice_activity_detection_signal={"vad_signal_type": "VAD_SIGNAL_TYPE_SOS"})

    token = client._gemini_external_outcome_token = object()
    try:
        await receive(tool_call={"function_calls": [{"id": "next", "name": "lookup"}]})
        await asyncio.wait_for(started.wait(), timeout=2)
        await receive(server_content={"interrupted": True, "turn_complete": True})
        assert not client._gemini_cancelled_terminal_pending
        assert client._gemini_external_outcome_token is (token if boundary == "local" else None)
    finally:
        release.set()
        await _wait_for_tool_tasks(client)

    assert [r.id for batch in session.tool_responses for r in batch] == (
        ["old", "next"] if boundary == "tool_only" else ["next"]
    )
    assert session.tool_responses[-1][0].response == {"result": "next"}


@pytest.mark.parametrize("signal", ["new_speech", "cancel_id", "old_done", "old_interrupted", "reconnect"])
async def test_gemini_unambiguous_interruption_still_retires_tool(gemini, signal):
    client, session, receive = gemini
    started, release = asyncio.Event(), asyncio.Event()

    async def lookup(call):
        started.set()
        await release.wait()
        return ToolResult(call_id=call.call_id, name=call.name, output="obsolete")

    client.on_tool_call = lookup
    await receive(output_transcription=SimpleNamespace(text="Previous answer"))
    if signal == "old_done":
        await receive(turn_complete=True)
    await receive(sos=True)
    if signal == "old_interrupted":
        await receive(interrupted=True)
    elif signal == "reconnect":
        client.ws = client._gemini_session = session = _GeminiSession()
        client._on_connection_attached()

    async def deliver(event):
        await client._process_gemini_response(
            event, provider_session=session, connection_generation=client._connection_generation,
        )

    try:
        await deliver(_gemini_response(calls=(("next", "lookup"),)))
        await asyncio.wait_for(started.wait(), timeout=2)
        if signal == "new_speech":
            await receive(activity="ACTIVITY_START")
        elif signal == "cancel_id":
            await deliver(_gemini_response(cancelled_ids=("next",)))
        else:
            await deliver(SimpleNamespace(server_content=SimpleNamespace(interrupted=True)))
    finally:
        release.set()
        await _wait_for_tool_tasks(client)

    assert not session.tool_responses


@asynccontextmanager
async def _pending_lookup(client, receive, name):
    started, release = asyncio.Event(), asyncio.Event()

    async def lookup(call):
        started.set()
        await release.wait()
        return ToolResult(call_id=call.call_id, name=call.name, output=call.call_id)

    client.on_tool_call = lookup
    try:
        await receive(call=name)
        await asyncio.wait_for(started.wait(), timeout=2)
        yield
    finally:
        release.set()
        await _wait_for_tool_tasks(client)


async def test_gemini_interruption_during_abandoned_receipt_allows_later_retry(gemini, monkeypatch):
    from main_logic.omni_realtime_client import _responses

    monkeypatch.setattr(_responses, "_GEMINI_PROACTIVE_TOOL_SETTLE_SECONDS", 0)
    client, session, receive = gemini
    send = session.send_tool_response

    async def interrupt_during_receipt(**kwargs):
        await send(**kwargs)
        await receive(interrupted=True)

    monkeypatch.setattr(session, "send_tool_response", interrupt_during_receipt)
    async with _pending_lookup(client, receive, "user"):
        with pytest.raises(RuntimeError, match="superseded"):
            await client.inject_text_and_request_response("Notification")
        assert not session.client_contents
    [[reply]] = session.tool_responses
    assert reply.id == "user" and reply.response["abandoned"] is True
    await client.inject_text_and_request_response("Notification")
    assert session.client_contents == [True]


@pytest.mark.parametrize("cancelled", [False, True])
async def test_gemini_completion_does_not_release_overlapping_tool(gemini, cancelled):
    client, session, receive = gemini
    await receive(output_transcription=SimpleNamespace(text="Previous answer"))
    await receive(sos=True)
    if cancelled:
        await client.handle_interruption()
    async with _pending_lookup(client, receive, "next"):
        await receive(turn_complete=True)
        assert not client._gemini_cancelled_terminal_pending
        await receive(interrupted=True)
        await receive(interrupted=True, turn_complete=True)
    # Once delivery finishes, the old ambiguity cannot shield another call.
    async with _pending_lookup(client, receive, "later"):
        await receive(interrupted=True)
    [[result]] = session.tool_responses
    assert result.id == "next" and result.response == {"result": "next"}


@pytest.mark.parametrize("boundary", ["local", "activity", "sos"])
async def test_gemini_previous_tail_does_not_protect_a_later_call(gemini, boundary):
    client, session, receive = gemini
    client.on_text_delta = AsyncMock()
    await receive(output_transcription=SimpleNamespace(text="Previous answer"))
    if boundary == "local":
        client.note_user_turn_started()
        await client.handle_interruption()
    elif boundary == "activity":
        await receive(activity="ACTIVITY_START")
    else:
        await receive(sos=True)
    await receive(output_transcription=SimpleNamespace(text="previous tail"))
    await receive(interrupted=True, turn_complete=True)

    async with _pending_lookup(client, receive, "next"):
        await receive(interrupted=True)
    assert not session.tool_responses


@pytest.mark.parametrize("complete", [False, True])
async def test_gemini_confirmed_new_content_settles_same_frame_interruption(gemini, complete, monkeypatch):
    from main_logic.omni_realtime_client import _transport

    client, _, receive = gemini
    closed = Mock()
    monkeypatch.setattr(_transport, "schedule_conversation_fact_observed_best_effort", closed)
    await receive(output_transcription=SimpleNamespace(text="Previous answer"))
    client.note_user_turn_started()
    await client.handle_interruption()
    assert client._gemini_cancelled_terminal_pending
    # No recent audio: the existing new-turn rule recognizes the successor.
    client._ai_recent_activity_time = 0
    client._gemini_external_outcome_token = object()

    async def observe(*_):
        client._realtime_conversation_observation["started"] = True

    client.on_text_delta = observe
    await receive(
        output_transcription=SimpleNamespace(text="New answer"),
        interrupted=True, turn_complete=complete,
    )
    assert not client._gemini_cancelled_terminal_pending
    assert client._gemini_external_outcome_token is None
    assert not client.is_active_response()
    closed.assert_called_once()
    assert closed.call_args.kwargs["payload"]["close_reason"] == "interrupted"


@pytest.mark.parametrize("callback", ["on_new_message", "on_text_delta", "on_audio_delta"])
@pytest.mark.parametrize("bare_completion", [False, True])
async def test_gemini_terminal_releases_local_cancel_during_output(gemini, callback, bare_completion):
    client, session, receive = gemini
    entered, release = asyncio.Event(), asyncio.Event()

    async def hold(*_):
        entered.set()
        await release.wait()

    setattr(client, callback, hold)
    content = {"output_transcription": SimpleNamespace(text="Finishing")}
    if callback == "on_audio_delta":
        content = {"model_turn": SimpleNamespace(parts=[SimpleNamespace(inline_data=SimpleNamespace(data=b"pcm"))])}
    ending = asyncio.create_task(receive(**content, turn_complete=True))
    try:
        await asyncio.wait_for(entered.wait(), timeout=2)
        await client.prepare_external_voice_turn(turn_id="next")
        assert client._gemini_cancelled_terminal_pending
    finally:
        release.set()
        await ending

    await client.submit_external_voice_turn("Next question", turn_id="next")
    assert client._gemini_external_outcome_token is not None
    if bare_completion:
        await receive(turn_complete=True)
    else:
        await receive(output_transcription=SimpleNamespace(text="Reply"), turn_complete=True)
    assert session.client_contents == [True]
    assert not client.is_active_response()


@pytest.mark.parametrize("complete", [False, True])
async def test_gemini_confirmed_tool_reply_drops_debt_from_cancelled_tail(gemini, complete):
    client, session, receive = gemini
    client.on_text_delta = AsyncMock()
    await receive(output_transcription=SimpleNamespace(text="Answered"), turn_complete=True)
    await receive(output_transcription=SimpleNamespace(text="tail"))
    assert client._is_responding and client._gemini_reply_scope is None
    client.note_user_turn_started()
    await client.handle_interruption()
    assert client._gemini_cancelled_terminal_pending
    client._ai_recent_activity_time = 0
    async with _pending_lookup(client, receive, "next"):
        await receive(
            output_transcription=SimpleNamespace(text="New answer"),
            interrupted=True, turn_complete=complete,
        )
    assert not client._gemini_cancelled_terminal_pending
    assert not session.tool_responses


async def test_gemini_terminal_callback_cannot_consume_successor_cancellation(gemini):
    client, _, receive = gemini
    entered, release = asyncio.Event(), asyncio.Event()

    async def hold(*_):
        entered.set()
        await release.wait()

    client.on_text_delta = hold
    ending = asyncio.create_task(receive(output_transcription=SimpleNamespace(text="First"), turn_complete=True))
    try:
        await asyncio.wait_for(entered.wait(), timeout=2)
        await client.prepare_external_voice_turn(turn_id="next")
        await client.submit_external_voice_turn("Next question", turn_id="next")
        client.on_text_delta = AsyncMock()
        client._ai_recent_activity_time = 0
        await receive(output_transcription=SimpleNamespace(text="Successor"))
        assert not client._gemini_cancelled_terminal_pending
        await client.handle_interruption()
        successor = client._gemini_cancelled_terminal_id
        assert successor is not None
    finally:
        release.set()
        await ending

    assert client._gemini_cancelled_terminal_id is successor
    assert client._gemini_cancelled_terminal_pending
