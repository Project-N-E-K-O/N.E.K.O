"""Voice lookup ownership from native events to the actual function_call_output."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from config.prompts.prompts_task_tools import QUERY_TOOL_NAME
from main_logic import core
from main_logic.omni_realtime_client import OmniRealtimeClient
from main_logic.role_runtime.runtime import get_runtime
from main_logic.tool_calling import ToolCall, ToolRegistry
from tests.unit.test_core_game_route_memory_contract import _make_transcript_manager
from tests.unit.test_realtime_tool_ownership import (
    _GeminiSession,
    _QueueSocket,
    _gemini_response,
    _no_server_vad_client,
    _raw_tool_event,
    _wait_for_tool_tasks,
)
from utils.config_manager.reserved_schema import assign_new_character_uid


def _voice_query_manager(monkeypatch, started, release, mode, *, role="Lan"):
    if mode is None:
        monkeypatch.delenv("NEKO_ROLE_RUNTIME", raising=False)
    else:
        monkeypatch.setenv("NEKO_ROLE_RUNTIME", mode)
    monkeypatch.delenv("NEKO_DISABLE_BUILTIN_TOOLS", raising=False)
    monkeypatch.setattr("utils.token_tracker.TokenTracker.get_instance", lambda: None)
    monkeypatch.setattr(core, "dispatch_text_user_message", lambda *_: None)
    manager = _make_transcript_manager()
    manager.lanlan_name = role
    manager._fire_task = lambda coro: coro.close()
    manager._is_agent_enabled = manager._nekopower_master_on = lambda: True
    manager._push_focus_thinking = AsyncMock()
    manager._focus_inline_decision = AsyncMock()
    manager._start_turn_context = Mock()
    manager.user_language = "en"
    manager.input_mode = "voice"
    manager.tool_registry = ToolRegistry()
    manager._register_task_tools()
    profile = {}
    assign_new_character_uid(profile)
    manager.character_basic_config = {manager.lanlan_name: profile}

    async def answer(_route, payload):
        started.set()
        await release.wait()
        return {"text": f"progress on task {payload['id']}"}, True

    manager._post_to_task_system = AsyncMock(side_effect=answer)
    return manager


def _assert_query_partition(owner, mode):
    if mode == "0":
        assert owner is None
    else:
        active = any(row.kind == "task_query" for row in owner.kernel.list_sessions())
        assert active == (mode == "1")


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("order,provider", [(order, provider) for order in (
    "before", "during", "after", "older", "correction", "interrupt", "session", "reload",
    "idless", "missing_transcript_id", "corrected_then_older", "sequential", "duplicate_start",
    "rotated_idless", "rotated_missing_transcript_id",
    "rotated_before", "rotated_during", "rotated_after", "rotated_older", "rotated_sequential",
    "interrupted_reply", "prior_announcement", "rotated_missing_response_id", "late_unannounced",
    "rotated_corrected_then_older", "rotated_session", "rotated_reload", "rotated_duplicate_start",
) for provider in ("proxy", "raw")] + [
    ("rotated_late_first", "raw"), ("rotated_overlap", "raw"),
    ("rotated_timeout", "raw"), ("rotated_timeout_reset", "raw"),
    ("rotated_timeout_late", "raw"), ("rotated_timeout_unresolved", "raw"),
    ("rotated_timeout_pair", "raw"), ("rotated_timeout_duplicate", "raw"),
    ("rotated_send_race", "raw"), ("rotated_send_race_next", "raw"), ("rotated_send_race_pair", "raw"),
    ("rotated_send_race_forward", "raw"), ("rotated_send_race_reverse", "raw"),
    ("rotated_send_race_missing", "raw"), ("rotated_send_race_duplicate", "raw"),
    ("rotated_send_race_idless", "raw"),
    ("rotated_not_sent", "raw"), ("rotated_second_final", "proxy"), ("rotated_after_prior", "proxy"),
    ("unannounced_parent", "raw"), ("unannounced_parent", "proxy"),
    ("rotated_content_first", "proxy"), ("rotated_content_interrupted", "proxy"),
    ("rotated_queue", "raw"), ("rotated_queue", "proxy"),
    ("rotated_open_forward", "raw"), ("rotated_open_reverse", "raw"),
    ("rotated_expired_open_forward", "raw"), ("rotated_expired_open_reverse", "raw"),
])
async def test_raw_task_query_returns_only_the_current_result(monkeypatch, order, provider):
    await _run_raw_query(monkeypatch, order, provider, "1")


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["0", None], ids=["disabled", "default"])
@pytest.mark.parametrize("provider", ["raw", "proxy"])
@pytest.mark.parametrize("order", [
    "during", "rotated_before", "rotated_during", "rotated_after",
    "rotated_idless", "rotated_missing_transcript_id", "interrupt",
])
async def test_default_native_query_matches_legacy_transport(monkeypatch, mode, provider, order):
    await _run_raw_query(monkeypatch, order, provider, mode)


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["raw", "proxy"])
async def test_default_native_query_stops_on_session_change(monkeypatch, provider):
    await _run_raw_query(monkeypatch, "rotated_session", provider, None)


async def _run_raw_query(monkeypatch, order, provider, mode):
    started, release, observed = asyncio.Event(), asyncio.Event(), asyncio.Event()
    manager = _voice_query_manager(monkeypatch, started, release, mode)
    full_turn = order.startswith("rotated_")
    order = order.removeprefix("rotated_")
    content_first = order == "content_first"
    content_interrupted = order == "content_interrupted"
    if content_first or content_interrupted:
        order = "sequential"
    unannounced_parent = order == "unannounced_parent"
    if unannounced_parent:
        order = "sequential"
    pending_a = order in {"late_first", "overlap"}
    expired = order.startswith("timeout")
    third = order in {"timeout_pair", "timeout_duplicate", "timeout_unresolved"}
    current_item = "C" if third else "B"
    expire_during_send = order.startswith("expired_open_")
    order = order.removeprefix("expired_")
    open_send = order in {"open_forward", "open_reverse"}
    queued = order == "queue"
    initial_sid = manager.current_speech_id

    async def accept(text, **kwargs):
        result = await manager.handle_input_transcript(text, **kwargs)
        if result is not False:
            observed.set()
        return result

    callbacks = {
        "get_host_turn_id": lambda: manager.current_speech_id,
        "on_input_transcript_with_route": accept,
        "on_input_transcript": accept,
    }
    finished = asyncio.Event()
    if full_turn:
        manager._clear_tts_pipeline = AsyncMock()
        manager.send_user_activity = AsyncMock()

        async def rotate():
            await manager.rotate_speech_id_for_response_done()
            finished.set()

        callbacks.update(
            get_host_turn_id=manager.read_current_speech_id,
            on_new_message=manager.handle_new_message,
            on_sid_rotate=rotate,
            on_response_done=AsyncMock(side_effect=finished.set) if provider == "raw" else None,
        )
    if provider == "proxy":
        client = _no_server_vad_client(**callbacks)
    else:
        client = OmniRealtimeClient(
            "wss://example.invalid/realtime", "test-key", model="gpt-realtime", api_type="gpt", **callbacks,
        )
    manager.session = client
    owner = get_runtime(manager)
    client.on_tool_call = manager._make_tool_call_handler(client)
    socket = client.ws = _QueueSocket()
    client._on_connection_attached()
    if content_first:
        client._begin_response_lifecycle = Mock(wraps=client._begin_response_lifecycle)

    def speech(key):
        event = {"type": "input_audio_buffer.speech_started"}
        if order != "idless":
            event["item_id"] = key
        socket.feed(event)

    async def transcript(key):
        observed.clear()
        transcripts = {
            "A": "How was the earlier draft?",
            "B": "Where are we with this task?",
            "C": "Please check again." if content_interrupted else "Never mind, I meant the other task.",
        }
        event = {"type": "conversation.item.input_audio_transcription.completed", "transcript": transcripts[key]}
        if order not in {"idless", "missing_transcript_id"}:
            event["item_id"] = key
        socket.feed(event)
        await observed.wait()

    async def query(call_id, response_id):
        started.clear()
        release.clear()
        if content_first and response_id == "second":
            # The continuation has an owner and starts with content. Its same-ID
            # announcement must confirm the existing lifecycle, not begin another.
            socket.feed({"type": "response.text.delta", "response_id": response_id, "delta": "Checking."})
            while client._current_response_id != response_id:
                await asyncio.sleep(0)
        if full_turn:
            socket.feed({"type": "response.created", "response": {"id": response_id}})
        # The tool question is a paraphrase, not a transcript identity.
        event = _raw_tool_event(call_id, response_id)
        if order in {"prior_announcement", "missing_response_id"}:
            event.pop("response_id")
        event["name"] = QUERY_TOOL_NAME
        event["arguments"] = json.dumps({"question": "task status", "id": "B"})
        socket.feed(event)
        await started.wait()
        _assert_query_partition(owner, mode)
        if content_first and response_id == "second":
            assert client._current_response_source == "tool_result"
            assert client._begin_response_lifecycle.call_count == 2
        if full_turn:
            sid = manager.current_speech_id
            assert sid is not None and client._current_turn_host_id == sid
            if provider == "raw":
                assert sid != initial_sid
            if queued and response_id == "waiting":
                # Let the tool batch grace elapse. The worker has selected
                # the continuation, but the parent still owns the lane.
                release.set()
                while client._response_arbiter._current is None:
                    await asyncio.sleep(0.002)
                pending = client._response_arbiter._current
                assert pending.source == "tool_result" and not socket.sent
                assert not pending.item_committed and not pending.response_send_started
            finished.clear()
            socket.feed({"type": "response.done", "response": {"id": response_id}})
            # The tool is still blocked. A no-VAD proxy rotates here; server VAD
            # already rotated on speech_stopped and keeps the same utterance.
            await finished.wait()
            if provider == "proxy":
                assert manager.current_speech_id != sid
            else:
                assert manager.current_speech_id == sid

    async def expire_announcement(arbiter):
        while arbiter._server_vad_pending_handle is None:
            await asyncio.sleep(0)
        arbiter._server_vad_pending_handle.cancel()
        arbiter._server_vad_pending_expired()
        assert not arbiter.server_vad_response_pending

    async def stop_during_explicit_send(item_id):
        arbiter = client._response_arbiter
        writing, resume = asyncio.Event(), asyncio.Event()

        before_create = order == "not_sent"

        async def send(event):
            assert event["type"] == ("conversation.item.create" if before_create else "response.create")
            writing.set()
            if not before_create:
                await resume.wait()

        item = {"type": "conversation.item.create", "item": {"id": "pending", "role": "user"}}
        ticket = await arbiter.enqueue(
            source="proactive", event_sender=send,
            events_before_response=(item,) if before_create else (),
            ack_expected=before_create, expected_item_id="pending" if before_create else None,
        )
        await writing.wait()
        try:
            speech(item_id)
            socket.feed({"type": "input_audio_buffer.speech_stopped", "item_id": item_id})
            while not arbiter.server_vad_response_pending:
                await asyncio.sleep(0)
            if open_send:
                if expire_during_send:
                    await expire_announcement(arbiter)
                    assert not ticket.sent.done()
                for rid in ("one", "two"):
                    socket.feed({"type": "response.created", "response": {"id": rid}})
                ends = ("one", "two") if order == "open_forward" else ("two", "one")
                for rid in ends:
                    socket.feed({"type": "response.done", "response": {"id": rid}})
                await arbiter.wait_until_idle(timeout=1)
                assert not ticket.sent.done()
        finally:
            resume.set()
        with pytest.raises(RuntimeError, match="pending server VAD"):
            await ticket.done

    receive = asyncio.create_task(client.handle_messages())
    # In full mode without an announced response, dispatch the call but let the
    # accepted transcript invalidate its result, even for a genuine late final.
    unproven = pending_a or order in {"prior_announcement", "missing_response_id", "late_unannounced"} or (
        not full_turn and order in {"during", "older"}
    )
    proxy_overlap = provider == "proxy" and full_turn and order in {"older", "second_final"}
    if proxy_overlap:
        unproven = True
    send_race = order.startswith("send_race")
    if send_race:
        unproven = order not in {"send_race_pair", "send_race_forward", "send_race_reverse"}
    if expired:
        unproven = order in {"timeout", "timeout_unresolved", "timeout_duplicate"}
    expected = not unproven and (
        expired or send_race or queued or open_send or order in {"before", "after", "sequential", "interrupted_reply",
                             "after_prior", "not_sent", "during", "older"}
    )
    try:
        async with asyncio.timeout(4):
            if order == "prior_announcement":
                socket.feed({"type": "response.created", "response": {"id": "previous"}})
                socket.feed({"type": "response.done", "response": {"id": "previous"}})
            if order in {"older", "corrected_then_older", "prior_announcement", "late_unannounced",
                         "second_final", "after_prior"}:
                speech("A")
            if order == "after_prior":
                socket.feed({"type": "response.created", "response": {"id": "earlier"}})
                socket.feed({"type": "response.done", "response": {"id": "earlier"}})
            if unannounced_parent:
                speech("A")
            if pending_a or expired:
                # A stopped, but its reply was not announced before B spoke.
                speech("A")
                socket.feed({"type": "input_audio_buffer.speech_stopped", "item_id": "A"})
            if expired:
                arbiter = client._response_arbiter
                await expire_announcement(arbiter)
                assert not arbiter.is_busy
                if order == "timeout_reset":
                    arbiter.reset_connection_state()
                if third:
                    speech("B")
                    socket.feed({"type": "input_audio_buffer.speech_stopped", "item_id": "B"})
                    await query("prior-query", "first")
                    await transcript("B")
                    release.set()
                    await _wait_for_tool_tasks(client)
                    # The explicit tool continuation must not count as the
                    # missing automatic reply, even after it terminates.
                    socket.feed({"type": "response.created", "response": {"id": "explicit"}})
                    socket.feed({"type": "response.done", "response": {"id": "explicit"}})
                    await arbiter.wait_until_idle(timeout=1)
                if order == "timeout_late":
                    socket.feed({"type": "response.created", "response": {"id": "first"}})
                    socket.feed({"type": "response.done", "response": {"id": "first"}})
                if order in {"timeout_pair", "timeout_duplicate"}:
                    extra = "another" if order == "timeout_pair" else "first"
                    socket.feed({"type": "response.created", "response": {"id": extra}})
                    socket.feed({"type": "response.done", "response": {"id": extra}})
            if order == "duplicate_start":
                speech("B")
            if order == "interrupted_reply":
                speech("A")
                if provider == "raw":
                    socket.feed({"type": "input_audio_buffer.speech_stopped", "item_id": "A"})
                prior_id = "response-a" if provider == "raw" else 0
                socket.feed({"type": "response.created", "response": {"id": prior_id}})
                pending = {
                    "type": "response.function_call_arguments.delta", "call_id": "lookup-a",
                    "response_id": prior_id, "name": QUERY_TOOL_NAME, "delta": '{"question":"old task"}',
                }
                socket.feed(pending)
            if queued:
                speech("A")
                if provider == "raw":
                    socket.feed({"type": "input_audio_buffer.speech_stopped", "item_id": "A"})
                await query("lookup-a", "waiting")
                await _wait_for_tool_tasks(client)
                socket.feed({"type": "response.created", "response": {"id": "continued"}})
                socket.feed({"type": "response.done", "response": {"id": "continued"}})
                await client._response_arbiter.wait_until_idle(timeout=1)
            if open_send:
                await stop_during_explicit_send("A")
            if send_race and order != "send_race":
                await stop_during_explicit_send("A")
                first = {"id": "local"}
                second = {"id": "auto"}
                if order == "send_race_duplicate":
                    second = first
                if order == "send_race_idless":
                    second = {}
                socket.feed({"type": "response.created", "response": first})
                if order in {"send_race_next", "send_race_pair"}:
                    socket.feed({"type": "response.done", "response": first})
                if order != "send_race_next":
                    socket.feed({"type": "response.created", "response": second})
                    if order not in {"send_race_pair", "send_race_reverse", "send_race_missing"}:
                        socket.feed({"type": "response.done", "response": first})
                    socket.feed({"type": "response.done", "response": second})
                    if order == "send_race_reverse":
                        socket.feed({"type": "response.done", "response": first})
            if order in {"send_race", "not_sent"}:
                await stop_during_explicit_send(current_item)
            else:
                speech(current_item)
            if order == "interrupted_reply":
                # A's terminal is still outstanding. Neither a late completion
                # nor another argument fragment belongs to B's fresh scope.
                socket.feed({**pending, "type": "response.function_call_arguments.done"})
                socket.feed({**pending, "call_id": "another-a"})
                await transcript("B")
                socket.feed({"type": "response.done", "response": {"id": prior_id, "status": "cancelled"}})
                release.set()
                await _wait_for_tool_tasks(client)
                manager._post_to_task_system.assert_not_awaited()
                assert not client._inflight_tool_args
                socket.feed({"type": "response.created", "response": {"id": "response-1"}})
            if full_turn and provider == "raw" and order not in {"late_first", "send_race", "not_sent"}:
                socket.feed({"type": "input_audio_buffer.speech_stopped", "item_id": current_item})
            if order == "before":
                await transcript("B")
            await query("lookup-b", "from-a" if unannounced_parent or order == "late_unannounced" else "response-1")
            if order == "interrupted_reply":
                socket.feed({"type": "response.done", "response": {"id": "response-1"}})
            elif order == "sequential":
                # A second tool call of the same utterance is not a retry of the first.
                release.set()
                await _wait_for_tool_tasks(client)
                if not full_turn:
                    socket.feed({"type": "response.created", "response": {"id": "second"}})
                if content_interrupted:
                    # C interrupts the continuation before its same-ID announcement.
                    # Neither the old tool nor its confirmation may take C's turn.
                    socket.feed({"type": "response.text.delta", "response_id": "old", "delta": "Checking."})
                    speech("C")
                    socket.feed({"type": "response.created", "response": {"id": "old"}})
                    socket.feed({
                        **_raw_tool_event("obsolete", "old"), "name": QUERY_TOOL_NAME,
                        "arguments": json.dumps({"question": "old task"}),
                    })
                    socket.feed({"type": "response.done", "response": {"id": "old", "status": "cancelled"}})
                await query("lookup-b2", "second")
                await transcript("C" if content_interrupted else "B")
                if not full_turn:
                    socket.feed({"type": "response.done", "response": {"id": "second"}})
            elif expired or send_race or unproven or queued or open_send or order in {
                "during", "older", "idless", "missing_transcript_id", "duplicate_start", "after_prior", "not_sent",
            }:
                await transcript("A" if pending_a or order in {"older", "after_prior"} else current_item)
                if order == "send_race_missing":
                    # The first terminal arrived too late to prove this query.
                    socket.feed({"type": "response.done", "response": first})
            elif order in {"correction", "corrected_then_older"}:
                await transcript("C")
                if order == "corrected_then_older":
                    await transcript("A")
            elif order == "interrupt":
                previous = client._tool_scope_generation
                speech("C")
                while client._tool_scope_generation == previous:
                    await asyncio.sleep(0)
            elif order == "session":
                manager.session = object()
            elif order == "reload":
                manager._reload_generation = owner.reload_generation + 1
            release.set()
            await _wait_for_tool_tasks(client)
            if order == "after":
                await transcript("B")
            if any(event["type"] == "conversation.item.create" for event in socket.sent):
                socket.feed({"type": "response.created", "response": {"id": "followup"}})
                socket.feed({"type": "response.done", "response": {"id": "followup"}})
                await client._response_arbiter.wait_until_idle(timeout=1)
    finally:
        release.set()
        socket.finish()
        await asyncio.wait_for(receive, 2)
        if owner is not None:
            await owner.aclose()

    call_ids = ["lookup-b", "lookup-b2"] if order == "sequential" else ["lookup-b"]
    if queued:
        call_ids.insert(0, "lookup-a")
    assert manager._post_to_task_system.await_count == len(call_ids) + int(third)
    manager._focus_inline_decision.assert_not_called()
    manager._start_turn_context.assert_not_called()
    outputs = [
        event["item"] for event in socket.sent
        if event["type"] == "conversation.item.create" and event["item"]["type"] == "function_call_output"
    ]
    continuations = sum(event["type"] == "response.create" for event in socket.sent)
    # The item itself starts the proxy's continuation. Raw GPT needs one explicit create.
    assert continuations == (len(outputs) if provider == "raw" else 0)
    assert sum(event["type"] == "conversation.item.create" for event in socket.sent) == len(outputs)
    if third:
        earlier = outputs.pop(0)
        assert earlier["call_id"] == "prior-query"
        assert json.loads(earlier["output"]) == {"error": "task_query_unavailable", "retry": False}
    if mode in {"0", None}:
        # A proxy with a named start and an unlabelled final cannot pair them.
        # The transport treats that final as a new turn even with runtime off.
        if order == "interrupt" or (provider == "proxy" and order == "missing_transcript_id"):
            assert not outputs
            return
        # The default host also checks the session around the native lookup.
        expected = mode == "0" or order != "session"
    if order == "sequential" and not full_turn:
        # The first result completed before the transcript. Its continuation
        # was announced, but the original call itself was never confirmed.
        assert [item["call_id"] for item in outputs] == call_ids
        assert outputs[0]["output"] == "progress on task B"
        assert json.loads(outputs[1]["output"]) == {"error": "task_query_unavailable", "retry": False}
    elif expected:
        assert [(item["call_id"], item["output"]) for item in outputs] == [
            (call_id, "progress on task B") for call_id in call_ids
        ]
    else:
        if unproven:
            assert len(outputs) == 1
        else:
            assert len(outputs) <= 1
        for item in outputs:
            assert item["call_id"] == "lookup-b"
            assert json.loads(item["output"]) == {"error": "task_query_unavailable", "retry": False}


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("mode,order", [
    (mode, order) for mode in ("0", None, "1")
    for order in ("before", "during", "after", "buffered", "interrupt", "cancel")
] + [
    ("1", "correction"), ("1", "session"), ("1", "reload"),
    (None, "session"), (None, "reload"), (None, "retire"),
])
async def test_gemini_task_query_without_utterance_id(monkeypatch, mode, order):
    """A Gemini call ID identifies the tool, never the utterance being transcribed."""
    await _run_gemini_query(monkeypatch, mode, order)


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("order", ["server_interrupt", "server_interrupt_with_correction"])
async def test_gemini_server_interruption_stays_with_one_role(monkeypatch, order):
    """The same call ID on another role must still receive its answer exactly once."""
    both = asyncio.Barrier(2)
    async with asyncio.TaskGroup() as group:
        group.create_task(_run_gemini_query(monkeypatch, None, order, both=both))
        group.create_task(_run_gemini_query(monkeypatch, None, "during", both=both, role="Mia", task_id="A"))


async def _run_gemini_query(monkeypatch, mode, order, *, both=None, role="Lan", task_id="B"):
    import main_logic.omni_realtime_client._gemini_support as gemini_support

    monkeypatch.setattr(gemini_support, "types", SimpleNamespace(FunctionResponse=SimpleNamespace))
    started, release = asyncio.Event(), asyncio.Event()
    manager = _voice_query_manager(monkeypatch, started, release, mode, role=role)
    manager._clear_tts_pipeline = AsyncMock()
    manager.send_user_activity = AsyncMock()
    accepted = AsyncMock(wraps=manager.handle_input_transcript)
    client = OmniRealtimeClient(
        "wss://example.invalid/realtime", "test-key", model="gemini-live", api_type="gemini",
        get_host_turn_id=manager.read_current_speech_id,
        on_new_message=manager.handle_new_message,
        on_input_transcript=accepted,
        on_input_transcript_with_route=accepted,
    )
    manager.session = client
    owner = get_runtime(manager)
    client.on_tool_call = manager._make_tool_call_handler(client)
    session = client.ws = client._gemini_session = _GeminiSession()
    client._on_connection_attached()

    async def receive(event):
        await client._process_gemini_response(
            event, provider_session=session, connection_generation=client._connection_generation,
        )

    async def send_content(**content):
        event = _gemini_response()
        event.server_content = SimpleNamespace(model_turn=None, **content)
        await receive(event)

    async def start_reply():
        await send_content(output_transcription=SimpleNamespace(text="Checking."))

    try:
        async with asyncio.timeout(4):
            await receive(_gemini_response(vad_signal_type="VAD_SIGNAL_TYPE_SOS"))
            question = "Where are we with this task?"
            if order == "before":
                await send_content(input_transcription=SimpleNamespace(text=question))
                await start_reply()
                accepted.assert_awaited_once()

            call = _gemini_response(calls=(("lookup-b", QUERY_TOOL_NAME),))
            call.tool_call.function_calls[0].args = {"question": "task status", "id": task_id}
            await receive(call)
            await started.wait()
            _assert_query_partition(owner, mode)
            if both is not None:
                await both.wait()  # Both roles have an outstanding query.
            if order in {"during", "buffered", "correction"}:
                text = "Never mind, I meant the other task." if order == "correction" else question
                await send_content(input_transcription=SimpleNamespace(text=text))
                # The SDK callback buffers fragments until the reply opens.
                accepted.assert_not_awaited()
                if order != "buffered":
                    await start_reply()
                    accepted.assert_awaited_once()
            elif order == "interrupt":
                await receive(_gemini_response(vad_signal_type="VAD_SIGNAL_TYPE_SOS"))
            elif order in {"server_interrupt", "server_interrupt_with_correction"}:
                # No second SOS or tool cancellation ID. The server itself
                # reports the interruption and flushes any pending transcript.
                if order == "server_interrupt_with_correction":
                    await send_content(input_transcription=SimpleNamespace(text="Never mind, I meant the other task."))
                await send_content(interrupted=True)
                if order == "server_interrupt_with_correction":
                    accepted.assert_awaited_once()
            elif order == "cancel":
                await receive(_gemini_response(cancelled_ids=("lookup-b",)))
            elif order == "session":
                manager.session = object()
            elif order == "reload":
                manager._reload_generation = owner.reload_generation + 1
            elif order == "retire":
                owner.revoke()
            if both is not None:
                await both.wait()  # Neither result can arrive before the interruption.
            release.set()
            await _wait_for_tool_tasks(client)
            if order in {"after", "buffered"}:
                if order == "after":
                    await send_content(input_transcription=SimpleNamespace(text=question))
                await start_reply()
                accepted.assert_awaited_once()
    finally:
        release.set()
        if owner is not None:
            await owner.aclose()

    manager._post_to_task_system.assert_awaited_once_with(
        "/nekopower/query", {"text": "task status", "lanlan_name": role, "language": "en", "id": task_id},
    )
    manager._focus_inline_decision.assert_not_called()
    manager._start_turn_context.assert_not_called()
    assert not session.client_contents
    if order in {"interrupt", "cancel", "server_interrupt", "server_interrupt_with_correction"}:
        assert not session.tool_responses
        return
    [[output]] = session.tool_responses
    assert output.id == "lookup-b" and output.name == QUERY_TOOL_NAME
    if order in {"before", "after", "buffered"} or (order == "during" and mode != "1"):
        assert output.response == {"result": f"progress on task {task_id}"}
    else:
        assert output.response == {"error": "task_query_unavailable", "retry": False}


@pytest.mark.unit
@pytest.mark.asyncio
async def test_default_native_query_stops_before_lookup_if_role_reloads_in_wait_bubble(monkeypatch):
    started, release = asyncio.Event(), asyncio.Event()
    release.set()
    manager = _voice_query_manager(monkeypatch, started, release, None)
    session = manager.session = OmniRealtimeClient(
        "wss://example.invalid/realtime", "test-key", model="gpt-realtime", api_type="gpt",
    )
    owner = get_runtime(manager)

    async def reload(_):
        manager._reload_generation = owner.reload_generation + 1

    manager._push_focus_thinking = reload
    try:
        query = ToolCall(QUERY_TOOL_NAME, {"question": "task status"}, "lookup-b")
        result = await manager._make_tool_call_handler(session)(query)
        assert result.is_error and result.output == {"error": "task_query_unavailable", "retry": False}
        manager._post_to_task_system.assert_not_awaited()
    finally:
        await owner.aclose()
