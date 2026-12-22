"""An independent composer submission can supersede a native lookup without new VAD."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from config.api_profiles import DEFAULT_CORE_API_PROFILES
from config.prompts.prompts_task_tools import QUERY_TOOL_NAME
from main_logic.omni_realtime_client import OmniRealtimeClient, _gemini_support
from main_logic.role_runtime.runtime import get_runtime
from main_logic.tool_calling import ToolDefinition, ToolResult
from main_routers.game_router import runtime as game
from tests.support.task_sets import wait_task_set_empty
from tests.unit.game_route_test_helpers import gr_patch_all
from tests.unit.test_realtime_tool_ownership import (
    _GeminiSession, _QueueSocket, _SendGate, _no_server_vad_client, _raw_tool_event, _wait_for_tool_tasks,
)
from tests.unit.test_role_query_voice_order import _voice_query_manager


def _native_tool_client(provider, **callbacks):
    if provider == "proxy":
        return _no_server_vad_client(**callbacks)
    if provider == "raw":
        return OmniRealtimeClient(
            "wss://example.invalid/realtime", "test-key", model="gpt-realtime", api_type="gpt", **callbacks,
        )
    profile = DEFAULT_CORE_API_PROFILES[provider]
    return OmniRealtimeClient(
        profile["CORE_URL"], "test-key", model=profile["CORE_MODEL"], api_type=provider, **callbacks,
    )


async def _game_message(monkeypatch, manager, message):
    # The game consumes typed input without replacing the active voice session.
    respond = AsyncMock(return_value={"skipped": True})
    gr_patch_all(monkeypatch, "get_session_manager", lambda: {manager.lanlan_name: manager})
    monkeypatch.setattr(game, "_run_game_chat", respond)
    monkeypatch.setattr(game, "_append_game_session_debug_log", Mock())
    manager.send_user_activity = AsyncMock()
    state = game._build_route_state("soccer", "match", manager.lanlan_name)
    monkeypatch.setattr(game, "_get_active_game_route_state", lambda *_: state)
    manager.acquire_takeover("game", game.route_external_voice_transcript)
    if message is not None:
        assert await game.route_external_stream_message(
            manager.lanlan_name, {"input_type": "text", **message},
        )
    return respond


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("provider, phase, mode, message, superseded", [
    ("raw", "wait_bubble", None, {"data": "Let's focus on the match instead."}, True),
    ("openai", "registry", None, {"data": "Let's play!", "source": "react-chat-window"}, True),
    ("proxy", "registry", None, {"data": "Let's play!"}, True),
    ("qwen", "wait_bubble", "1", {"data": "Let's play!"}, True),
    ("proxy", "registry", "1", {"data": "Let's play!"}, True),
    ("openai", "wait_bubble", "0", {"data": "Let's play!"}, False),
    ("proxy", "registry", "0", {"data": "Let's play!"}, False),
    ("proxy", "registry", "1", None, False),
    ("raw", "registry", None, None, False),
    ("raw", "registry", None, {"data": "  "}, False),
    ("raw", "registry", None, {"data": "Drop prompt", "source": "avatar-drop"}, False),
])
async def test_game_input_during_native_query(monkeypatch, provider, phase, mode, message, superseded):
    started, release = asyncio.Event(), asyncio.Event()
    manager = _voice_query_manager(monkeypatch, started, release, mode)
    client = manager.session = _native_tool_client(
        provider, get_host_turn_id=manager.read_current_speech_id,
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

    receive = asyncio.create_task(client.handle_messages())
    try:
        async with asyncio.timeout(4):
            socket.feed({"type": "input_audio_buffer.speech_started", "item_id": "B"})
            if provider != "proxy":
                socket.feed({"type": "input_audio_buffer.speech_stopped", "item_id": "B"})
            socket.feed({"type": "response.created", "response": {"id": "r1"}})
            socket.feed({
                **_raw_tool_event("lookup-b", "r1"), "name": QUERY_TOOL_NAME,
                "arguments": json.dumps({"question": "task status", "id": "B"}),
            })
            await started.wait()
            socket.feed({"type": "response.done", "response": {"id": "r1", "status": "completed"}})
            respond = await _game_message(monkeypatch, manager, message)
            if message and message["data"].strip():
                respond.assert_awaited_once()
                assert respond.await_args.args[2]["kind"] == "user-text"
                if owner is not None:
                    assert owner.input_revision == 1
            else:
                respond.assert_not_called()
                assert owner.input_revision == 0
            assert manager.session is client
            release.set()
            await wait_task_set_empty(client._tool_tasks)
            assert manager._post_to_task_system.await_count == int(phase == "registry" or not superseded)
            arbiter = client._response_arbiter
            if superseded:
                # Even an error item would start a reply on the automatic proxy.
                assert socket.sent == []
                await arbiter.wait_until_idle(timeout=1)
                successor = await arbiter.enqueue(source="proactive")
                await successor.sent
                assert [e["type"] for e in socket.sent] == ["response.create"]
                assert not successor.started.done()
            else:
                events = ["conversation.item.create"]
                if provider != "proxy":
                    events.append("response.create")
                assert [e["type"] for e in socket.sent] == events
                item = socket.sent[0]["item"]
                assert item["type"] == "function_call_output" and item["call_id"] == "lookup-b"
                assert item["output"] == "progress on task B"
            socket.feed({"type": "response.created", "response": {"id": "followup"}})
            socket.feed({"type": "response.done", "response": {"id": "followup"}})
            if superseded:
                await successor.done
            await arbiter.wait_until_idle(timeout=1)
    finally:
        release.set()
        socket.finish()
        await asyncio.wait_for(receive, 2)
        if owner is not None:
            await owner.aclose()


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("provider, phase, mode, changed", [
    ("raw", "queued", None, True), ("raw", "item", None, True), ("raw", "continuation", None, True),
    ("proxy", "item", None, True), ("raw", "item", "1", True),
    ("openai", "item", None, True), ("qwen", "item", None, True),
    ("raw", "error", None, True), ("proxy", "error", "1", True),
    ("raw", "mixed", None, True), ("proxy", "mixed", None, True),
    ("raw", "second", None, True), ("proxy", "second", None, True),
    ("raw", "second", "1", True), ("raw", "second", "0", True),
    ("raw", "second", None, False), ("raw", "retired", None, True),
    ("raw", "item", None, False), ("raw", "item", "0", True),
])
async def test_game_input_after_native_lookup(monkeypatch, provider, phase, mode, changed):
    started, release = asyncio.Event(), asyncio.Event()
    manager = _voice_query_manager(monkeypatch, started, release, mode)
    client = manager.session = _native_tool_client(provider)
    owner = get_runtime(manager)
    client.on_tool_call = manager._make_tool_call_handler(client)
    socket = client.ws = _QueueSocket()
    client._on_connection_attached()
    arbiter = client._ensure_response_arbiter()
    gate = _SendGate()
    two_queries = phase in ("second", "retired")
    if phase == "queued":
        arbiter.pause_dispatch("blocked")
    elif phase in ("item", "mixed", "error"):
        client._send_semaphore = gate
        if phase == "error":
            async def fail_lookup(*_):
                started.set()
                raise RuntimeError("synthetic lookup failure")

            manager._post_to_task_system.side_effect = fail_lookup
        if phase == "mixed":
            run = client.on_tool_call

            async def handle(call):
                if call.name == QUERY_TOOL_NAME:
                    return await run(call)
                return ToolResult(call_id=call.call_id, name=call.name, output="sibling")

            client.on_tool_call = handle
    else:
        send = socket.send

        async def block_after_first_write(payload):
            await send(payload)
            client._send_semaphore = gate

        socket.send = block_after_first_write

    receive = asyncio.create_task(client.handle_messages())
    try:
        async with asyncio.timeout(4):
            socket.feed({"type": "input_audio_buffer.speech_started", "item_id": "B"})
            socket.feed({
                **_raw_tool_event("lookup-b"), "name": QUERY_TOOL_NAME,
                "arguments": json.dumps({"question": "task status", "id": "B"}),
            })
            if phase == "mixed":
                socket.feed(_raw_tool_event("other"))
            elif two_queries:
                socket.feed({
                    **_raw_tool_event("lookup-c"), "name": QUERY_TOOL_NAME,
                    "arguments": json.dumps({"question": "another task", "id": "C"}),
                })
            await started.wait()
            release.set()
            if phase == "queued":
                while not arbiter._queued_by_ticket:
                    await asyncio.sleep(0)
            else:
                await gate.entered.wait()
            assert len(socket.sent) == int(phase == "continuation" or two_queries)
            await _game_message(monkeypatch, manager, {"data": "Let's play!"} if changed else None)
            if phase == "retired":
                client.note_user_turn_started()
            assert manager.session is client
            gate.release.set()
            arbiter.resume_dispatch()
            await _wait_for_tool_tasks(client)
            if (provider == "proxy" and socket.sent) or any(e["type"] == "response.create" for e in socket.sent):
                socket.feed({"type": "response.created", "response": {"id": "followup"}})
                socket.feed({"type": "response.done", "response": {"id": "followup"}})
            await arbiter.wait_until_idle(timeout=1)
    finally:
        gate.release.set()
        release.set()
        arbiter.resume_dispatch()
        socket.finish()
        await asyncio.wait_for(receive, 2)
        await arbiter.shutdown()
        if owner is not None:
            await owner.aclose()

    stale = changed and mode != "0"
    if phase == "mixed":
        query, sibling = [event["item"] for event in socket.sent if "item" in event]
        assert query["call_id"] == "lookup-b"
        assert json.loads(query["output"]) == {"error": "task_query_unavailable", "retry": False}
        assert sibling["call_id"] == "other" and sibling["output"] == "sibling"
    elif two_queries:
        first, *rest = [event["item"] for event in socket.sent if "item" in event]
        assert first["call_id"] == "lookup-b" and first["output"] == "progress on task B"
        if phase == "retired" or (stale and provider == "proxy"):
            assert not rest
        else:
            [second] = rest
            assert second["call_id"] == "lookup-c"
            if stale:
                assert json.loads(second["output"]) == {"error": "task_query_unavailable", "retry": False}
            else:
                assert second["output"] == "progress on task C"
    elif stale and phase != "continuation":
        assert socket.sent == []
    else:
        [item] = [event["item"] for event in socket.sent if "item" in event]
        assert item["call_id"] == "lookup-b" and item["output"] == "progress on task B"
    expect_create = provider != "proxy" and (not stale or phase == "mixed")
    assert sum(e["type"] == "response.create" for e in socket.sent) == int(expect_create)
    assert manager._post_to_task_system.await_count == (2 if two_queries else 1)


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("first_reply", ["unannounced", "started", "idless", "finished", "cancel_wait"])
@pytest.mark.parametrize("cause", ["expired", "retired"])
async def test_expired_proxy_sibling_does_not_release_the_first_response(monkeypatch, first_reply, cause):
    started, release = asyncio.Event(), asyncio.Event()
    manager = _voice_query_manager(monkeypatch, started, release, None)
    client = manager.session = _no_server_vad_client()
    owner = get_runtime(manager)
    client.on_tool_call = manager._make_tool_call_handler(client)
    socket = client.ws = _QueueSocket()
    client._on_connection_attached()
    arbiter = client._ensure_response_arbiter()
    gate = _SendGate()
    cancel_gate = _SendGate()
    send = socket.send

    async def block_second(payload):
        await send(payload)
        client._send_semaphore = gate

    socket.send = block_second
    receive = asyncio.create_task(client.handle_messages())
    try:
        async with asyncio.timeout(4):
            socket.feed({"type": "input_audio_buffer.speech_started", "item_id": "B"})
            for key in ("B", "C"):
                socket.feed({
                    **_raw_tool_event("lookup-" + key), "name": QUERY_TOOL_NAME,
                    "arguments": json.dumps({"question": "task status", "id": key}),
                })
            await started.wait()
            release.set()
            await gate.entered.wait()
            [first] = socket.sent
            assert first["item"]["call_id"] == "lookup-B"
            original = arbiter._current
            successor = await arbiter.enqueue(source="proactive")
            response = {} if first_reply == "idless" else {"id": "from-first-item"}
            created = {"type": "response.created", "response": response}
            done = {"type": "response.done", "response": response}
            if first_reply != "unannounced":
                socket.feed(created)
                await original.ticket.started
            if first_reply == "finished":
                socket.feed(done)
                await original.terminal

            if cause == "retired":
                client.note_user_turn_started()
            else:
                await _game_message(monkeypatch, manager, {"data": "Let's play!"})
            if first_reply == "cancel_wait":
                client._send_semaphore = cancel_gate
            gate.release.set()
            await _wait_for_tool_tasks(client)
            if first_reply == "cancel_wait":
                await cancel_gate.entered.wait()
                socket.feed(done)
                await original.terminal
                socket.feed({"type": "response.created", "response": {"id": "other"}})
                while "other" not in arbiter._server_response_ids:
                    await asyncio.sleep(0)
                cancel_gate.release.set()
                await original.completed
                assert not successor.sent.done()
                assert socket.sent == [first]
                socket.feed({"type": "response.done", "response": {"id": "other"}})
            elif first_reply != "finished":
                assert arbiter._response_owner is arbiter._current is original
                assert not successor.sent.done()
                if first_reply == "unannounced":
                    socket.feed(created)
                    await original.ticket.started
                socket.feed(done)
            await successor.sent
            assert not successor.started.done()
            assert original.submitted_item_event_ids == [first["event_id"]]
            cancel_needed = first_reply in ("unannounced", "started", "idless")
            assert sum(e["type"] == "response.cancel" for e in socket.sent) == int(cancel_needed)
            assert [e for e in socket.sent if "item" in e] == [first]
            socket.feed({"type": "response.created", "response": {"id": "next"}})
            socket.feed({"type": "response.done", "response": {"id": "next"}})
            await successor.done
            await arbiter.wait_until_idle(timeout=1)
    finally:
        cancel_gate.release.set()
        gate.release.set()
        release.set()
        socket.finish()
        await asyncio.wait_for(receive, 2)
        await arbiter.shutdown()
        await owner.aclose()


def _guarded_progress(key, stale):
    def check():
        if stale.is_set():
            return ToolResult(key, QUERY_TOOL_NAME, {"error": "task_query_unavailable", "retry": False}, is_error=True)
        return None

    return ToolResult(key, QUERY_TOOL_NAME, "progress", delivery_check=check)


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("batch, written", [("A", 1), ("AB", 1), ("AB", 2)])
@pytest.mark.parametrize("cause", ["retired", "ticket", "current"])
@pytest.mark.parametrize("announced", [False, True])
async def test_interrupted_proxy_write_keeps_the_triggered_response(batch, written, cause, announced):
    client = _no_server_vad_client()
    socket = client.ws = _QueueSocket()
    client._on_connection_attached()
    arbiter = client._ensure_response_arbiter()
    gate, sent = _SendGate(), socket.send
    cancelled = asyncio.get_running_loop().create_future()

    async def block_after_write(payload):
        await sent(payload)
        if socket.sent[-1]["type"] == "response.cancel":
            cancelled.set_result(None)
        elif len(socket.sent) == written:
            # The provider has the item, but transport.send has not returned.
            async with gate:
                pass

    socket.send = block_after_write
    stale = asyncio.Event()
    sender = asyncio.create_task(client._send_tool_results_openai_realtime(
        [_guarded_progress(key, stale) for key in batch], owner=client._capture_tool_task_owner(socket),
    ))
    cancel = None
    try:
        async with asyncio.timeout(2):
            await gate.entered.wait()
            original = arbiter._current
            successor = await arbiter.enqueue(source="proactive")
            reply = {"response": {"id": "from-item"}}
            if announced:
                arbiter.notify_response_created(reply)
            if cause == "retired":
                client.note_user_turn_started()
            elif cause == "ticket":
                assert await arbiter.cancel_ticket(original.ticket, wait=False)
            else:
                cancel = asyncio.create_task(arbiter.cancel_current())
                await original.interrupt_event.wait()
            gate.release.set()
            await asyncio.wait({cancelled, original.completed}, return_when=asyncio.FIRST_COMPLETED)
            assert [event["type"] for event in socket.sent] == ["conversation.item.create"] * written + ["response.cancel"]
            assert original.submitted_item_event_ids == [event["event_id"] for event in socket.sent[:written]]
            assert arbiter._response_owner is arbiter._current is original
            assert not successor.sent.done()
            if not announced:
                arbiter.notify_response_created(reply)
            arbiter.notify_response_terminal(reply)
            if cancel is not None:
                await cancel
            await successor.sent
            assert not successor.started.done()
            arbiter.notify_response_created({"response": {"id": "next"}})
            arbiter.notify_response_terminal({"response": {"id": "next"}})
            await successor.done
            await arbiter.wait_until_idle(timeout=1)
    finally:
        gate.release.set()
        await arbiter.shutdown()
        if cancel is not None:
            await asyncio.gather(cancel, return_exceptions=True)
        await asyncio.gather(sender, return_exceptions=True)


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["write", "terminal", "already_done"])
async def test_partial_proxy_cancel_has_one_deadline(phase):
    client = _no_server_vad_client()
    socket = client.ws = _QueueSocket()
    client._on_connection_attached()
    arbiter = client._ensure_response_arbiter()
    arbiter._fail_open = True
    arbiter._abort_transport = AsyncMock()
    stale, cancelling, blocked = asyncio.Event(), asyncio.Event(), asyncio.Event()
    sent = socket.send

    async def send(payload):
        if json.loads(payload)["type"] == "response.cancel":
            cancelling.set()
            if phase == "already_done":
                arbiter.notify_response_terminal({"response": {"id": "first"}})
            if phase != "terminal":
                await blocked.wait()
        else:
            arbiter.notify_response_created({"response": {"id": "first"}})
            stale.set()
        await sent(payload)

    socket.send = send
    gate = client._send_semaphore = _SendGate()
    sender = asyncio.create_task(client._send_tool_results_openai_realtime(
        [_guarded_progress("A", stale), _guarded_progress("B", stale)],
        owner=client._capture_tool_task_owner(socket),
    ))
    try:
        async with asyncio.timeout(1):
            await gate.entered.wait()
            original = arbiter._current
            original.cancel_timeout = 0.05
            gate.release.set()
            await cancelling.wait()
            await sender
            await asyncio.shield(original.completed)
        assert not arbiter._worker_send_in_flight and not arbiter.is_busy
        # A terminal for the original response does not unblock a stuck socket write.
        assert arbiter._abort_transport.await_count == int(phase != "terminal")
        socket.send = sent
        successor = await arbiter.enqueue(source="next")
        if phase == "terminal":
            await asyncio.wait_for(successor.sent, 1)
            arbiter.notify_response_created({"response": {"id": "next"}})
            arbiter.notify_response_terminal({"response": {"id": "next"}})
            await asyncio.wait_for(successor.done, 1)
            assert [event["type"] for event in socket.sent] == [
                "conversation.item.create", "response.cancel", "response.create",
            ]
        else:
            with pytest.raises(ConnectionError):
                await asyncio.wait_for(successor.sent, 1)
            assert [event["type"] for event in socket.sent] == ["conversation.item.create"]
    finally:
        blocked.set()
        gate.release.set()
        await arbiter.shutdown()
        await asyncio.gather(sender, return_exceptions=True)


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("cause", ["expired", "retired"])
@pytest.mark.parametrize("vad", ["pending", "announced", "none"])
async def test_unwritten_proxy_item_does_not_hold_server_voice(cause, vad):
    client = _no_server_vad_client()
    socket = client.ws = _QueueSocket()
    client._on_connection_attached()
    arbiter = client._ensure_response_arbiter()
    gate = client._send_semaphore = _SendGate()
    stale = asyncio.Event()
    sender = asyncio.create_task(client._send_tool_result_openai_realtime(
        _guarded_progress("A", stale), owner=client._capture_tool_task_owner(socket),
    ))
    created = {"response": {"id": "independent"}}
    try:
        async with asyncio.timeout(2):
            await gate.entered.wait()
            original = arbiter._current
            if cause == "retired":
                client.note_user_turn_started()
            else:
                stale.set()
            if vad != "none":
                arbiter.notify_server_vad_response_pending()
                if vad == "announced":
                    arbiter.notify_response_created(created)
            gate.release.set()
            if cause == "retired":
                with pytest.raises(ConnectionError):
                    await sender
            else:
                await sender
            assert not socket.sent and not original.submitted_item_event_ids
            assert arbiter._response_owner is None
            successor = await arbiter.enqueue(source="proactive")
            if vad != "none":
                assert not arbiter._idle.is_set()
                if vad == "pending":
                    arbiter.notify_response_created(created)
                assert not successor.started.done() and "independent" in arbiter._server_response_ids
                arbiter.notify_response_terminal(created)
                assert arbiter._unmatched_voice_origins == 0
            await successor.sent
            arbiter.notify_response_created({"response": {"id": "next"}})
            arbiter.notify_response_terminal({"response": {"id": "next"}})
            await successor.done
    finally:
        gate.release.set()
        await arbiter.shutdown()
        await asyncio.gather(sender, return_exceptions=True)


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("mode", [None, "1"])
async def test_game_input_during_gemini_query_suppresses_only_the_stale_error(monkeypatch, mode):
    from google.genai import types

    monkeypatch.setattr(_gemini_support, "types", types)
    started, release = asyncio.Event(), asyncio.Event()
    manager = _voice_query_manager(monkeypatch, started, release, mode)

    async def unavailable(*_):
        started.set()
        await release.wait()
        raise RuntimeError("synthetic lookup failure")

    manager._post_to_task_system = AsyncMock(side_effect=unavailable)
    client = manager.session = OmniRealtimeClient(
        "wss://example.invalid/realtime", "test-key", model="gemini-live", api_type="gemini",
    )
    owner = get_runtime(manager)
    provider = client.ws = client._gemini_session = _GeminiSession()
    client._on_connection_attached()
    client.on_tool_call = manager._make_tool_call_handler(client)

    async def query(key):
        await client._process_gemini_response(types.LiveServerMessage(tool_call={"function_calls": [
            {"id": key, "name": QUERY_TOOL_NAME, "args": {"question": "task status", "id": key}},
        ]}), provider_session=provider, connection_generation=client._connection_generation)

    try:
        async with asyncio.timeout(4):
            await query("B")
            await started.wait()
            await _game_message(monkeypatch, manager, {"data": "Let's play!"})
            release.set()
            await wait_task_set_empty(client._tool_tasks)
            # A Gemini function response alone resumes generation.
            assert not provider.tool_responses and not provider.client_contents
            await query("C")
            await wait_task_set_empty(client._tool_tasks)
            [[current]] = provider.tool_responses
            assert current.id == "C" and current.response == {"error": "RuntimeError: synthetic lookup failure"}
            assert not provider.client_contents
            assert manager._post_to_task_system.await_count == 2
    finally:
        release.set()
        await owner.aclose()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_game_input_during_gemini_sibling_keeps_batch_paired(monkeypatch):
    from google.genai import types

    monkeypatch.setattr(_gemini_support, "types", types)
    started, release = asyncio.Event(), asyncio.Event()
    manager = _voice_query_manager(monkeypatch, started, release, None)
    client = manager.session = OmniRealtimeClient(
        "wss://example.invalid/realtime", "test-key", model="gemini-live", api_type="gemini",
    )
    owner = get_runtime(manager)
    provider = client.ws = client._gemini_session = _GeminiSession()
    client._on_connection_attached()
    run = manager._make_tool_call_handler(client)
    ready, finish = asyncio.Event(), asyncio.Event()

    async def handle(call):
        if call.name == QUERY_TOOL_NAME:
            result = await run(call)
            assert result.output == "progress on task B"
            ready.set()
            return result
        await finish.wait()
        return ToolResult(call_id=call.call_id, name=call.name, output="sibling")

    client.on_tool_call = handle
    release.set()
    try:
        await client._process_gemini_response(types.LiveServerMessage(tool_call={"function_calls": [
            {"id": "lookup-b", "name": QUERY_TOOL_NAME, "args": {"question": "task status", "id": "B"}},
            {"id": "other", "name": "another"},
        ]}), provider_session=provider, connection_generation=client._connection_generation)
        await asyncio.wait_for(ready.wait(), timeout=2)
        await _game_message(monkeypatch, manager, {"data": "Let's play!"})
    finally:
        finish.set()
        await _wait_for_tool_tasks(client)
        await owner.aclose()

    [[query, sibling]] = provider.tool_responses
    assert query.id == "lookup-b" and query.response == {"error": "task_query_unavailable", "retry": False}
    assert sibling.id == "other" and sibling.response == {"result": "sibling"}
    manager._post_to_task_system.assert_awaited_once()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_game_input_expires_ready_live_progress(monkeypatch):
    from main_logic.live_lookup import bind_live_lookup

    manager = _voice_query_manager(monkeypatch, asyncio.Event(), asyncio.Event(), None)
    manager._post_to_task_system = AsyncMock(return_value=({"text": "task progress"}, True))
    client = manager.session = OmniRealtimeClient(
        "wss://example.invalid/v1/realtime", "test-key", model="gpt-live-1.2", api_type="openai",
    )
    client.ws = SimpleNamespace(current=lambda: True)
    client.on_tool_call = manager._make_tool_call_handler(client)
    owner = get_runtime(manager)
    try:
        ready = await bind_live_lookup(manager, client)("progress", "task status", lambda: True)
        assert ready.valid() and json.loads(ready.content)["result"] == "task progress"
        await _game_message(monkeypatch, manager, {"data": "Let's play!"})
        assert not ready.valid()
        manager._post_to_task_system.assert_awaited_once()
    finally:
        await owner.aclose()


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["raw", "proxy", "openai", "qwen"])
@pytest.mark.parametrize("mode, event, kept", [
    (None, "late_transcript", True), ("0", "late_transcript", True), ("1", "late_transcript", False),
    (None, "typed_in_game", False), ("0", "typed_in_game", True), ("1", "typed_in_game", False),
    (None, "session_replaced", False), (None, "reload", False),
])
@pytest.mark.parametrize("queued", [False, True], ids=["executing", "waiting_to_send"])
async def test_plugin_result_during_native_voice(monkeypatch, provider, mode, event, kept, queued):
    """The words that asked for the plugin may be transcribed only while it runs."""
    await _plugin_voice_turn(monkeypatch, provider, mode, event, kept, queued)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_duplicate_plugin_call_id_superseded_by_game_input(monkeypatch):
    await _plugin_voice_turn(monkeypatch, "openai", None, "typed_in_game", kept=False, queued=True, duplicate=True)


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["raw", "proxy", "openai", "qwen"])
@pytest.mark.parametrize("event", ["typed_in_game", "reload", "session_replaced"])
async def test_strict_plugin_failure_rechecked_after_transcript(monkeypatch, provider, event):
    await _plugin_voice_turn(monkeypatch, provider, "1", event, kept=False, queued=False, transcript_first=True)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_strict_plugin_failure_with_ambiguous_proxy_origin(monkeypatch):
    # A proxy already counts speech_started. An extra server-VAD stop
    # creates a second possible origin, so r1 cannot prove which one won.
    await _plugin_voice_turn(monkeypatch, "proxy", "1", "late_transcript", kept=False, queued=False, extra_stop=True)


async def _plugin_voice_turn(
    monkeypatch, provider, mode, event, kept, queued, *, duplicate=False, transcript_first=False, extra_stop=False,
):
    started, release = asyncio.Event(), asyncio.Event()
    manager = _voice_query_manager(monkeypatch, started, release, mode)
    manager._clear_tts_pipeline = AsyncMock()
    manager.send_user_activity = AsyncMock()
    observed = asyncio.Event()

    async def accept(text, **kwargs):
        result = await manager.handle_input_transcript(text, **kwargs)
        observed.set()
        return result

    callbacks = dict(
        get_host_turn_id=manager.read_current_speech_id, on_input_transcript_with_route=accept,
        on_input_transcript=accept, on_new_message=manager.handle_new_message,
        on_sid_rotate=manager.rotate_speech_id_for_response_done,
    )
    client = manager.session = _native_tool_client(provider, on_response_done=AsyncMock(), **callbacks)
    runs = []

    async def weather(_):
        runs.append(1)
        started.set()
        await release.wait()
        return {"weather": "SUNNY"}

    manager.tool_registry.register(ToolDefinition(
        name="weather", description="Fixture", handler=weather, metadata={"source": "plugin:fixture"},
    ))
    owner = get_runtime(manager)
    client.on_tool_call = manager._make_tool_call_handler(client)
    results = []
    voice_owners = []
    handle = client.on_tool_call

    async def record(call):
        voice_owners.append(client.capture_voice_tool(call) is not None)
        results.append(await handle(call))
        return results[-1]

    client.on_tool_call = record
    socket = client.ws = _QueueSocket()
    client._on_connection_attached()
    gate = client._send_semaphore = _SendGate()
    receive = asyncio.create_task(client.handle_messages())
    try:
        async with asyncio.timeout(4):
            socket.feed({"type": "input_audio_buffer.speech_started", "item_id": "A"})
            if provider != "proxy" or extra_stop:
                socket.feed({"type": "input_audio_buffer.speech_stopped", "item_id": "A"})
            socket.feed({"type": "response.created", "response": {"id": "r1"}})
            call = {**_raw_tool_event("c1", "r1"), "name": "weather", "arguments": "{}"}
            socket.feed(call)
            if duplicate:
                socket.feed(dict(call))
            await started.wait()
            socket.feed({"type": "response.done", "response": {"id": "r1", "status": "completed"}})
            if queued:
                release.set()
                await gate.entered.wait()
                assert not socket.sent
            if event == "late_transcript" or transcript_first:
                socket.feed({
                    "type": "conversation.item.input_audio_transcription.completed",
                    "item_id": "A", "transcript": "what is the weather",
                })
                await observed.wait()
                if transcript_first:
                    # Supersede the already prepared failure before it reaches the wire.
                    release.set()
                    await gate.entered.wait()
                    assert not socket.sent
            if event == "typed_in_game":
                await _game_message(monkeypatch, manager, {"data": "Let's focus on the match instead."})
            elif event == "reload":
                manager._reload_generation = getattr(manager, "_reload_generation", 0) + 1
            elif event == "session_replaced":
                manager.session = object()
            release.set()
            gate.release.set()
            # A failed collector must not pass as an intentional zero-write.
            await wait_task_set_empty(client._tool_tasks)
            assert runs == [1]
            unknown = {"error": "plugin_outcome_unknown", "retry": False}
            arbiter = client._response_arbiter
            # A same-utterance transcript can turn a running strict-mode
            # call into a failure, but must not revive a queued success.
            if event == "late_transcript" or transcript_first:
                assert voice_owners == [not extra_stop]
            if kept or (mode == "1" and event == "late_transcript" and not queued and not extra_stop):
                events = ["conversation.item.create"]
                if provider != "proxy":
                    events.append("response.create")
                assert [e["type"] for e in socket.sent] == events
                item = socket.sent[0]["item"]
                assert item["type"] == "function_call_output" and item["call_id"] == "c1"
                assert json.loads(item["output"]) == ({"weather": "SUNNY"} if kept else unknown)
                socket.feed({"type": "response.created", "response": {"id": "r2"}})
                socket.feed({"type": "response.done", "response": {"id": "r2"}})
            elif event == "typed_in_game" and not duplicate and provider in ("openai", "qwen"):
                assert [e["type"] for e in socket.sent] == ["conversation.item.create"]
                item = socket.sent[0]["item"]
                assert item["type"] == "function_call_output" and item["call_id"] == "c1"
                assert json.loads(item["output"]) == unknown
                assert "SUNNY" not in json.dumps(socket.sent)
                # No response is announced for a silent receipt. A new ticket
                # must be able to start without a synthetic terminal for c1.
                await arbiter.wait_until_idle(timeout=1)
                successor = await arbiter.enqueue(source="proactive")
                await successor.sent
                assert [e["type"] for e in socket.sent] == ["conversation.item.create", "response.create"]
                assert not successor.started.done()
                socket.feed({"type": "response.created", "response": {"id": "next"}})
                socket.feed({"type": "response.done", "response": {"id": "next"}})
                await successor.done
            else:
                assert not socket.sent
            await arbiter.wait_until_idle(timeout=1)
    finally:
        gate.release.set()
        release.set()
        socket.finish()
        await asyncio.wait_for(receive, 2)
        if owner is not None:
            await owner.aclose()
    if duplicate:
        assert sum(result.output == {"weather": "SUNNY"} for result in results) == 1
    else:
        expected = {"weather": "SUNNY"} if kept or queued else unknown
        assert results[0].output == expected
