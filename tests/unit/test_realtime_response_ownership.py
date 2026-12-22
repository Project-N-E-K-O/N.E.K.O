import asyncio
import json
from unittest.mock import AsyncMock, Mock

import pytest

from main_logic.omni_realtime_client import OmniRealtimeClient
from main_logic.omni_realtime_client._response_arbiter import (
    RealtimeResponseArbiter,
)


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["create", "duplicate", "item", "unrelated", "no_id", "generic"])
async def test_only_confirmed_create_conflict_settles_the_competing_origin(case):
    from tests.unit.test_realtime_tool_ownership import _QueueSocket

    client = OmniRealtimeClient(
        "wss://example.invalid/realtime", "test-key", model="gpt-realtime", api_type="gpt",
    )
    socket = client.ws = _QueueSocket()
    client._on_connection_attached()
    arbiter = client._response_arbiter

    async def send(event):
        if event["type"] != "response.create":
            return
        # The automatic reply and this in-flight write are both possible.
        arbiter.notify_server_vad_response_pending(arm_timeout=False)
        assert arbiter._unmatched_voice_origins == 2
        error = {"code": "server_error" if case == "generic" else "response_already_active"}
        if case != "no_id":
            error["event_id"] = case if case in {"item", "unrelated"} else event["event_id"]
        for _ in range(2 if case == "duplicate" else 1):
            socket.feed({"type": "error", "error": error})
        socket.feed({"type": "response.created", "response": {"id": "automatic"}})
        socket.feed({"type": "response.done", "response": {"id": "automatic"}})
        while not client._response_created_total or "automatic" in arbiter._server_response_ids:
            await asyncio.sleep(0)

    receive = asyncio.create_task(client.handle_messages())
    try:
        ticket = await arbiter.enqueue(
            source="proactive", event_sender=send,
            events_before_response=({"type": "conversation.item.create", "event_id": "item"},),
        )
        with pytest.raises(RuntimeError):
            await asyncio.wait_for(ticket.done, timeout=2)
        confirmed = case in {"create", "duplicate"}
        assert arbiter._unmatched_voice_origins == (0 if confirmed else 1)
        arbiter.notify_server_vad_response_pending(arm_timeout=False)
        next_reply = {"type": "response.created", "response": {"id": "next"}}
        assert arbiter.identifies_voice_response(next_reply, server_vad=True) is confirmed
    finally:
        socket.finish()
        await asyncio.wait_for(receive, timeout=2)
        await arbiter.shutdown()


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("cause", ["expired", "retired", "written", "socket_error"])
@pytest.mark.parametrize("announced", [False, True], ids=["pending", "announced"])
async def test_only_unwritten_tool_create_retires_its_origin_during_server_vad(cause, announced):
    from main_logic.tool_calling import ToolResult
    from tests.unit.test_realtime_tool_ownership import _QueueSocket, _SendGate

    client = OmniRealtimeClient(
        "wss://example.invalid/realtime", "test-key", model="gpt-realtime", api_type="gpt",
    )
    socket = client.ws = _QueueSocket()
    client._on_connection_attached()
    arbiter = client._response_arbiter
    gate = _SendGate()
    send = socket.send
    expired = False

    async def send_item_then_block_create(payload):
        await send(payload)
        if socket.sent[-1]["type"] == "conversation.item.create":
            client._send_semaphore = gate
        elif cause == "socket_error":
            # A failed socket write may already have reached the provider.
            raise ConnectionError("ambiguous write")

    socket.send = send_item_then_block_create
    result = ToolResult("lookup", "query_tasks", "progress", delivery_check=lambda: (
        ToolResult("lookup", "query_tasks", {}, is_error=True) if expired else None
    ))
    sender = asyncio.create_task(client._send_tool_result_openai_realtime(
        result, owner=client._capture_tool_task_owner(socket),
    ))
    automatic = {"response": {"id": "automatic"}}
    try:
        async with asyncio.timeout(2):
            await gate.entered.wait()
            arbiter.notify_server_vad_response_pending(arm_timeout=False)
            assert arbiter._unmatched_voice_origins == 2
            if announced:
                assert not arbiter.identifies_voice_response(automatic, server_vad=True)
                arbiter.notify_response_created(automatic)
            expired = cause == "expired"
            if cause == "retired":
                client.note_user_turn_started()
            gate.release.set()
            if expired:
                await sender
            elif cause == "written":
                with pytest.raises(RuntimeError, match="pending server VAD"):
                    await sender
            else:
                with pytest.raises(ConnectionError):
                    await sender

        unwritten = cause in {"expired", "retired"}
        assert [event["type"] for event in socket.sent] == (
            ["conversation.item.create"] if unwritten else ["conversation.item.create", "response.create"]
        )
        if not announced:
            assert arbiter.identifies_voice_response(automatic, server_vad=True) is unwritten
            arbiter.notify_response_created(automatic)
        arbiter.notify_response_terminal(automatic)
        assert arbiter._unmatched_voice_origins == (0 if unwritten else 1)
        arbiter.notify_server_vad_response_pending(arm_timeout=False)
        assert arbiter.identifies_voice_response({"response": {"id": "next"}}, server_vad=True) is unwritten
    finally:
        gate.release.set()
        await arbiter.shutdown()
        await asyncio.gather(sender, return_exceptions=True)


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("case", [
    "vad_pending", "vad_announced", "vad_missing_item",
    "second_pending", "second_announced", "second_finished",
])
async def test_ambiguous_proxy_write_keeps_reply_ownership(case):
    from main_logic.tool_calling import ToolResult
    from tests.unit.test_realtime_tool_ownership import _QueueSocket, _SendGate, _no_server_vad_client

    client = _no_server_vad_client()
    socket = client.ws = _QueueSocket()
    client._on_connection_attached()
    arbiter = client._ensure_response_arbiter()
    gate, send = _SendGate(), socket.send
    vad = case.startswith("vad_")

    async def fail_write(payload):
        await send(payload)
        if socket.sent[-1].get("item", {}).get("call_id") == "uncertain":
            async with gate:
                pass
            raise ConnectionError("ambiguous write")

    socket.send = fail_write
    calls = ["uncertain"] if vad else ["first", "uncertain"]
    sender = asyncio.create_task(client._send_tool_results_openai_realtime(
        [ToolResult(key, "query_tasks", "progress") for key in calls],
        owner=client._capture_tool_task_owner(socket),
    ))
    voice = {"response": {"id": "voice"}}
    item = {"response": {"id": "item"}}
    try:
        async with asyncio.timeout(2):
            await gate.entered.wait()
            original = arbiter._current
            successor = await arbiter.enqueue(source="proactive")
            if vad:
                arbiter.notify_server_vad_response_pending()
                if case == "vad_announced":
                    arbiter.notify_response_created(voice)
            elif case != "second_pending":
                arbiter.notify_response_created(item)
                if case == "second_finished":
                    arbiter.notify_response_terminal(item)
            gate.release.set()
            with pytest.raises(ConnectionError, match="ambiguous write"):
                await sender

            if vad:
                if case != "vad_announced":
                    arbiter.notify_response_created(voice)
                arbiter.notify_response_terminal(voice)
                assert arbiter._response_owner is None
                # Even if voice finished, the failed write might also produce a reply.
                assert not arbiter._idle.is_set() and not successor.sent.done()
                if case == "vad_missing_item":
                    timer = arbiter._server_vad_pending_handle
                    assert timer is not None and not timer.cancelled()
                    timer.cancel()
                    arbiter._server_vad_pending_expired()
                else:
                    arbiter.notify_response_created(item)
                    arbiter.notify_response_terminal(item)
            elif case != "second_finished":
                assert arbiter._current is arbiter._response_owner is original
                assert not successor.sent.done()
                if case == "second_pending":
                    arbiter.notify_response_created(item)
                arbiter.notify_response_terminal(item)

            await successor.sent
            assert not successor.started.done()
            events = ["conversation.item.create"] * len(calls)
            if not vad and case != "second_finished":
                events.append("response.cancel")
            assert [event["type"] for event in socket.sent] == [*events, "response.create"]
            arbiter.notify_response_created({"response": {"id": "next"}})
            arbiter.notify_response_terminal({"response": {"id": "next"}})
            await successor.done
            assert not arbiter.is_busy
    finally:
        gate.release.set()
        await arbiter.shutdown()
        await asyncio.gather(sender, return_exceptions=True)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_idless_orphan_releases_at_its_own_stale_deadline():
    async def send(_event):
        return None

    arbiter = RealtimeResponseArbiter(send)
    arbiter._server_response_max_age = 0.01
    try:
        assert arbiter.notify_response_created({"type": "response.created"})
        assert not arbiter._idle.is_set()

        await arbiter.wait_until_idle(timeout=0.2)

        assert arbiter._idless_server_response_at is None
    finally:
        await arbiter.shutdown()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_idless_orphan_survives_an_id_bearing_owner_terminal():
    async def send(_event):
        return None

    arbiter = RealtimeResponseArbiter(send)
    try:
        owner = await arbiter.enqueue(source="owner")
        await asyncio.wait_for(owner.sent, 2.0)
        arbiter.notify_response_created(
            {"type": "response.created", "response": {"id": "resp-owner"}}
        )
        arbiter.notify_response_created({"type": "response.created"})

        successor = await arbiter.enqueue(source="successor")
        arbiter.notify_response_terminal(
            {"type": "response.done", "response": {"id": "resp-owner"}}
        )
        for _ in range(5):
            await asyncio.sleep(0)

        assert successor.sent.done() is False
        assert arbiter._idless_server_response_at is not None

        arbiter.notify_response_terminal(
            {"type": "response.done", "response": {"status": "completed"}}
        )
        await asyncio.wait_for(successor.sent, 2.0)
    finally:
        await arbiter.shutdown()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_idless_orphan_terminal_does_not_complete_id_bearing_owner():
    async def send(_event):
        return None

    arbiter = RealtimeResponseArbiter(send)
    try:
        owner = await arbiter.enqueue(source="owner")
        await asyncio.wait_for(owner.sent, 2.0)
        arbiter.notify_response_created(
            {"type": "response.created", "response": {"id": "resp-owner"}}
        )
        arbiter.notify_response_created({"type": "response.created"})

        successor = await arbiter.enqueue(source="successor")
        assert not arbiter.notify_response_terminal(
            {"type": "response.done", "response": {"status": "completed"}}
        )
        for _ in range(5):
            await asyncio.sleep(0)

        assert arbiter._response_owner is not None
        assert arbiter._response_owner.ticket is owner
        assert owner.done.done() is False
        assert successor.sent.done() is False

        arbiter.notify_response_terminal(
            {"type": "response.done", "response": {"id": "resp-owner"}}
        )
        await asyncio.wait_for(owner.done, 2.0)
        await asyncio.wait_for(successor.sent, 2.0)
    finally:
        await arbiter.shutdown()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_retired_created_overlap_with_server_vad_fails_closed():
    async def send(_event):
        return None

    arbiter = RealtimeResponseArbiter(send)
    try:
        previous = await arbiter.enqueue(source="previous")
        await asyncio.wait_for(previous.sent, 2.0)
        arbiter.notify_response_terminal(
            {"type": "response.done", "response": {"status": "completed"}}
        )
        with pytest.raises(RuntimeError, match="before response.created"):
            await asyncio.wait_for(previous.done, 2.0)

        arbiter.notify_server_vad_response_pending(arm_timeout=False)

        with pytest.raises(RuntimeError, match="ambiguous response.created"):
            arbiter.notify_response_created(
                {"type": "response.created", "response": {"id": "resp-unknown"}}
            )
        assert arbiter._retired_created_deadline is not None
        assert arbiter._server_vad_response_pending
    finally:
        await arbiter.shutdown()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_expired_retired_created_gate_is_not_rearmed_at_zero_delay():
    async def send(_event):
        return None

    arbiter = RealtimeResponseArbiter(send)
    loop = asyncio.get_running_loop()
    try:
        arbiter._server_response_ids["resp-server"] = loop.time()
        arbiter._retired_created_deadline = loop.time() - 1

        arbiter._release_lane_if_clear()

        assert arbiter._retired_created_deadline is None
        assert arbiter._stale_release_handle is not None
        assert arbiter._stale_release_handle.when() > loop.time()
    finally:
        await arbiter.shutdown()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_retired_created_gate_is_not_treated_as_cancellable_response():
    sent: list[str] = []

    async def send(event):
        sent.append(event["type"])

    arbiter = RealtimeResponseArbiter(send)
    try:
        previous = await arbiter.enqueue(source="previous")
        await asyncio.wait_for(previous.sent, 2.0)
        arbiter.notify_response_terminal(
            {"type": "response.done", "response": {"status": "completed"}}
        )
        with pytest.raises(RuntimeError, match="before response.created"):
            await asyncio.wait_for(previous.done, 2.0)
        for _ in range(5):
            await asyncio.sleep(0)

        assert arbiter._retired_created_window_live()
        await arbiter.cancel_current(timeout=0.01)
        assert "response.cancel" not in sent
    finally:
        await arbiter.shutdown()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_late_created_is_one_shot_and_idless_successor_completes():
    async def send(_event):
        return None

    arbiter = RealtimeResponseArbiter(send)
    try:
        previous = await arbiter.enqueue(source="previous")
        await asyncio.wait_for(previous.sent, 2.0)
        arbiter.notify_response_terminal(
            {"type": "response.done", "response": {"status": "completed"}}
        )
        with pytest.raises(RuntimeError, match="before response.created"):
            await asyncio.wait_for(previous.done, 2.0)

        successor = await arbiter.enqueue(source="successor")
        for _ in range(5):
            await asyncio.sleep(0)
        assert successor.sent.done() is False

        assert not arbiter.notify_response_created({"type": "response.created"})
        await asyncio.wait_for(successor.sent, 2.0)

        assert arbiter.notify_response_created({"type": "response.created"})
        await asyncio.wait_for(successor.started, 2.0)
        arbiter.notify_response_terminal(
            {"type": "response.done", "response": {"status": "completed"}}
        )
        await asyncio.wait_for(successor.done, 2.0)
    finally:
        await arbiter.shutdown()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_retired_created_gate_expires_when_announcement_never_arrives(
    monkeypatch,
):
    from main_logic.omni_realtime_client import _response_arbiter as arbiter_module

    monkeypatch.setattr(
        arbiter_module,
        "_SERVER_VAD_RESPONSE_STARTED_TIMEOUT",
        0.01,
    )

    async def send(_event):
        return None

    arbiter = RealtimeResponseArbiter(send)
    try:
        previous = await arbiter.enqueue(source="previous")
        await asyncio.wait_for(previous.sent, 2.0)
        arbiter.notify_response_terminal(
            {"type": "response.done", "response": {"status": "completed"}}
        )
        with pytest.raises(RuntimeError, match="before response.created"):
            await asyncio.wait_for(previous.done, 2.0)

        successor = await arbiter.enqueue(source="successor")
        await asyncio.wait_for(successor.sent, 2.0)
        assert arbiter.notify_response_created({"type": "response.created"})
    finally:
        await arbiter.shutdown()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_owner_release_retires_its_inflight_cancel_send():
    sent: list[str] = []
    cancel_entered = asyncio.Event()
    cancel_gate = asyncio.Event()

    async def send(event):
        if event["type"] == "response.cancel":
            cancel_entered.set()
            await cancel_gate.wait()
        sent.append(event["type"])

    arbiter = RealtimeResponseArbiter(send)
    try:
        ticket = await arbiter.enqueue(
            source="owner",
            events_before_response=(
                {
                    "type": "conversation.item.create",
                    "event_id": "item-event",
                    "item": {"id": "item-target", "role": "user"},
                },
            ),
            response_event={
                "type": "response.create",
                "event_id": "response-event",
            },
            ack_expected=True,
            expected_item_id="item-target",
            expected_item_role="user",
            item_ack_timeout=0.01,
        )
        await asyncio.wait_for(ticket.sent, 2.0)

        arbiter.notify_error("item-event", "item rejected late")
        await asyncio.wait_for(cancel_entered.wait(), 2.0)
        arbiter.notify_response_terminal(
            {
                "type": "response.done",
                "response": {"id": "resp-owner", "status": "completed"},
            }
        )
        for _ in range(20):
            if not arbiter._cancel_send_tasks:
                break
            await asyncio.sleep(0)
        assert not arbiter._cancel_send_tasks

        cancel_gate.set()
        for _ in range(5):
            await asyncio.sleep(0)
        assert "response.cancel" not in sent
    finally:
        cancel_gate.set()
        await arbiter.shutdown()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_transport_ignores_retired_created_before_exposing_successor():
    client = OmniRealtimeClient(
        "wss://example.invalid/realtime",
        "test-key",
        model="gpt-test",
        api_type="gpt",
    )
    client.ws = AsyncMock()
    client.ws.__aiter__.return_value = [
        json.dumps({"type": "response.created"}),
        json.dumps(
            {"type": "response.created", "response": {"id": "resp-successor"}}
        ),
    ]
    announces_before_created: list[bool] = []

    def expose_created(_event):
        announces_before_created.append(client._announces_responses)
        return len(announces_before_created) == 2

    client._response_arbiter.notify_response_created = Mock(side_effect=expose_created)
    client._close_failed_transport = AsyncMock()

    try:
        await client.handle_messages()

        assert client._response_created_total == 2
        assert announces_before_created == [False, False]
        assert client._announces_responses is True
        assert client._current_response_id == "resp-successor"
        assert client._is_responding is True
    finally:
        await client.close()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_transport_records_but_does_not_finalize_idless_orphan_terminal(monkeypatch):
    client = OmniRealtimeClient(
        "wss://example.invalid/realtime",
        "test-key",
        model="gpt-test",
        api_type="gpt",
    )
    client.ws = AsyncMock()
    client.ws.__aiter__.return_value = [
        json.dumps(
            {"type": "response.done", "response": {"status": "completed"}}
        )
    ]
    client._response_arbiter.notify_response_terminal = Mock(return_value=False)
    client._notify_turn_finished = AsyncMock()
    client._current_response_id = "resp-owner"
    client._is_responding = True
    client._realtime_conversation_observation = {
        "reply_id": "owner-reply", "started": True, "closed": False,
        "lifecycle": "realtime", "origin": None,
    }
    from main_logic.omni_realtime_client import _transport
    observations = []
    monkeypatch.setattr(
        _transport, "schedule_conversation_fact_observed_best_effort",
        lambda *args, **kwargs: observations.append(kwargs),
    )

    try:
        await client.handle_messages()

        assert observations == []
        assert client._realtime_conversation_observation["closed"] is False
        assert client._response_done_total == 1
        assert client._current_response_id == "resp-owner"
        assert client._is_responding is True
        client._notify_turn_finished.assert_not_awaited()
    finally:
        await client.close()
