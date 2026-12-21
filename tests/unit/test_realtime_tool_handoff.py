"""A partial proxy tool batch must leave both server replies on the same connection."""

import asyncio
from contextlib import asynccontextmanager

import pytest

from tests.unit.test_realtime_tool_ownership import _QueueSocket, _SendGate, _no_server_vad_client
from tests.unit.test_role_native_query_input import _guarded_progress


@asynccontextmanager
async def _voice_racing_second_item(cause, *, announced=False):
    client = _no_server_vad_client()
    socket = client.ws = _QueueSocket()
    client._on_connection_attached()
    arbiter = client._ensure_response_arbiter()
    gate, stale = _SendGate(), asyncio.Event()
    send = socket.send

    async def hold_second(payload):
        await send(payload)
        client._send_semaphore = gate

    socket.send = hold_second
    sender = asyncio.create_task(client._send_tool_results_openai_realtime(
        [_guarded_progress("A", stale), _guarded_progress("B", stale)],
        owner=client._capture_tool_task_owner(socket),
    ))

    try:
        async with asyncio.timeout(2):
            await gate.entered.wait()
            [first] = socket.sent
            assert first["item"]["call_id"] == "A"
            original = arbiter._current
            if announced:
                arbiter.notify_response_created({"response": {"id": "item"}})
            if cause == "retired":
                client.note_user_turn_started()
            else:
                stale.set()
            # The automatic voice reply is pending but has no ID yet.
            arbiter.notify_server_vad_response_pending()
            gate.release.set()
            if cause == "retired":
                with pytest.raises(ConnectionError):
                    await sender
            else:
                await sender
            await original.completed
            assert original.submitted_item_event_ids == [first["event_id"]]
            assert original.ticket.done.exception() is not None
            assert arbiter._response_owner is None
            assert arbiter.server_vad_response_pending and not arbiter._idle.is_set()
            yield arbiter, socket, first
    finally:
        gate.release.set()
        await arbiter.shutdown()
        await asyncio.gather(sender, return_exceptions=True)


async def _finish_successor(arbiter, socket, successor):
    await successor.sent
    assert not successor.started.done()
    assert [e["type"] for e in socket.sent] == ["conversation.item.create", "response.create"]
    own = {"response": {"id": "next"}}
    arbiter.notify_response_created(own)
    assert arbiter.response_source_for("next") == "proactive"
    arbiter.notify_response_terminal(own)
    await successor.done
    assert not arbiter.is_busy


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("cause", ["expired", "retired"])
@pytest.mark.parametrize("arrival", ["overlap", "item_announced", "sequential"])
@pytest.mark.parametrize("first_done", ["voice", "item"])
async def test_partial_proxy_batch_loses_ownership_to_voice(cause, arrival, first_done):
    item = {"response": {"id": "item"}}
    voice = {"response": {"id": "voice"}}
    async with _voice_racing_second_item(cause, announced=arrival == "item_announced") as (arbiter, socket, first):
        successor = await arbiter.enqueue(source="proactive")
        earlier, later = (voice, item) if first_done == "voice" else (item, voice)
        if arrival == "item_announced":
            # Replaying the first item's ID cannot announce the voice reply.
            arbiter.notify_response_created(item)
            assert arbiter.server_vad_response_pending
        if arrival == "sequential":
            # The later announcement can lag even the earlier terminal.
            arbiter.notify_response_created(earlier)
            arbiter.notify_response_terminal(earlier)
            # Give an already-queued sender a turn in the gap.
            await asyncio.sleep(0)
            arbiter.notify_response_created(later)
            assert not successor.started.done()
        else:
            arbiter.notify_response_created(voice)
            if arrival == "overlap":
                arbiter.notify_response_created(item)
            assert set(arbiter._server_response_ids) == {"voice", "item"}
            arbiter.notify_response_terminal(earlier)
        assert not arbiter._idle.is_set() and not successor.sent.done()
        assert socket.sent == [first]
        arbiter.notify_response_terminal(later)
        await _finish_successor(arbiter, socket, successor)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_missing_second_announcement_releases_the_next_request():
    async with _voice_racing_second_item("expired") as (arbiter, socket, first):
        successor = await arbiter.enqueue(source="proactive")
        only = {"response": {"id": "only"}}
        # A duplicate is not a second reply. Neither terminal opens the lane.
        for _ in range(2):
            arbiter.notify_response_created(only)
            arbiter.notify_response_terminal(only)
            assert not arbiter._idle.is_set()
        assert socket.sent == [first]
        timer = arbiter._server_vad_pending_handle
        assert timer is not None and not timer.cancelled()
        timer.cancel()
        arbiter._server_vad_pending_expired()
        await _finish_successor(arbiter, socket, successor)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_cancel_waits_for_the_unannounced_handoff_item():
    async with _voice_racing_second_item("retired") as (arbiter, socket, _):
        voice = {"response": {"id": "voice"}}
        arbiter.notify_response_created(voice)
        arbiter.notify_response_terminal(voice)
        assert not arbiter.server_vad_response_pending
        assert arbiter.has_live_response and arbiter.is_busy

        cancel = asyncio.create_task(arbiter.cancel_current())
        try:
            await asyncio.sleep(0)
            assert [event["type"] for event in socket.sent] == ["conversation.item.create", "response.cancel"]
            assert not cancel.done()
            item = {"response": {"id": "item", "status": "cancelled"}}
            arbiter.notify_response_created(item)
            arbiter.notify_response_terminal(item)
            await cancel
            assert not arbiter.has_live_response and not arbiter.is_busy
            await arbiter.cancel_current()
            assert len(socket.sent) == 2
        finally:
            cancel.cancel()
            await asyncio.gather(cancel, return_exceptions=True)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_named_voice_does_not_make_an_unannounced_item_safe_to_release():
    async with _voice_racing_second_item("expired") as (arbiter, _, _):
        arbiter.notify_response_created({"response": {"id": "voice"}})
        assert arbiter._cannot_keep_the_connection(transport_write_failed=False) is not None
        arbiter.notify_response_created({"response": {"id": "item"}})
        assert arbiter._cannot_keep_the_connection(transport_write_failed=False) is None


@pytest.mark.unit
@pytest.mark.asyncio
async def test_retired_announcement_cannot_consume_a_pending_handoff():
    async with _voice_racing_second_item("expired") as (arbiter, _, _):
        arbiter.notify_response_created({"response": {"id": "voice"}})
        arbiter._retired_created_deadline = asyncio.get_running_loop().time() + 1
        with pytest.raises(RuntimeError, match="ambiguous response.created"):
            arbiter.notify_response_created({"response": {"id": "unknown"}})
        assert arbiter._handoff_item_pending and arbiter._retired_created_deadline is not None
