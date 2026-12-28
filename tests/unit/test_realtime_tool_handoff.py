"""A partial proxy tool batch must leave both server replies on the same connection."""

import asyncio
from contextlib import asynccontextmanager

import pytest

from tests.unit.test_realtime_tool_ownership import _QueueSocket, _SendGate, _no_server_vad_client
from tests.unit.test_role_native_query_input import _guarded_progress


@asynccontextmanager
async def _voice_racing_second_item(cause, *, announced=False, cancel_gate=None):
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
            if cancel_gate is not None:
                client._send_semaphore = cancel_gate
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
async def test_new_voice_defers_the_old_handoff_deadline(monkeypatch):
    from main_logic.omni_realtime_client import _response_arbiter

    loop = asyncio.get_running_loop()
    now = loop.time
    monkeypatch.setattr(_response_arbiter, "_SERVER_VAD_RESPONSE_STARTED_TIMEOUT", 0.5)

    async def pass_deadline(timer):
        crossed = asyncio.Event()
        loop.call_at(timer.when() + 0.01, crossed.set)
        offset = timer.when() - now() + 0.02
        monkeypatch.setattr(loop, "time", lambda: now() + offset)
        await crossed.wait()

    async with _voice_racing_second_item("expired") as (arbiter, socket, first):
        previous = {"response": {"id": "previous"}}
        arbiter.notify_response_created(previous)
        arbiter.notify_response_terminal(previous)
        assert arbiter._handoff_item_pending and not arbiter.server_vad_response_pending
        old = arbiter._server_vad_pending_handle

        # The receiver is still inside the new utterance's host callback.
        arbiter.notify_server_vad_response_pending(arm_timeout=False)
        successor = await arbiter.enqueue(source="proactive")
        await pass_deadline(old)
        assert arbiter.server_vad_response_pending and arbiter._handoff_item_pending
        assert not arbiter._idle.is_set() and not successor.sent.done() and socket.sent == [first]

        resumed = loop.time()
        arbiter.arm_server_vad_response_pending_timeout()
        fresh = arbiter._server_vad_pending_handle
        assert fresh is not None and fresh.when() >= resumed + 0.5
        await pass_deadline(fresh)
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
@pytest.mark.parametrize("release", ["after_terminal", "before_announcement", "while_live"])
async def test_cancel_follows_handoff_announcement_without_waiting_for_new_voice(release):
    gate = _SendGate()
    async with _voice_racing_second_item("expired", cancel_gate=gate) as (arbiter, socket, first):
        voice = {"response": {"id": "voice"}}
        arbiter.notify_response_created(voice)
        arbiter.notify_response_terminal(voice)
        assert arbiter._handoff_item_pending and not arbiter.server_vad_response_pending

        socket.send_observed.clear()
        cancel = asyncio.create_task(arbiter.cancel_current(timeout=1))
        try:
            await gate.entered.wait()
            if release == "before_announcement":
                gate.release.set()
                await socket.send_observed.wait()
            handoff = {"response": {"id": "handoff"}}
            arbiter.notify_response_created(handoff)
            arbiter.notify_server_vad_response_pending()
            if release == "while_live":
                gate.release.set()
                await socket.send_observed.wait()
            assert not cancel.done()
            arbiter.notify_response_terminal(handoff)
            gate.release.set()
            await asyncio.wait({cancel}, timeout=0.5)
            if release == "after_terminal":
                assert socket.sent == [first]
            else:
                assert [e["type"] for e in socket.sent] == ["conversation.item.create", "response.cancel"]
            assert cancel.done(), "the original cancel is waiting for a later utterance"
            await cancel
            assert arbiter._connection_available and arbiter.server_vad_response_pending
            later = {"response": {"id": "later"}}
            arbiter.notify_response_created(later)
            arbiter.notify_response_terminal(later)
            assert not arbiter.is_busy
        finally:
            gate.release.set()
            cancel.cancel()
            await asyncio.gather(cancel, return_exceptions=True)


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("sent", [False, True], ids=["queued", "written"])
@pytest.mark.parametrize("handoff_first", [False, True], ids=["voice_first", "handoff_first"])
async def test_new_voice_before_handoff_announcement_cannot_inherit_cancel(sent, handoff_first):
    gate = _SendGate()
    async with _voice_racing_second_item("expired", cancel_gate=gate) as (arbiter, socket, first):
        previous = {"response": {"id": "previous"}}
        arbiter.notify_response_created(previous)
        arbiter.notify_response_terminal(previous)
        assert arbiter._handoff_item_pending and not arbiter.server_vad_response_pending

        socket.send_observed.clear()
        cancel = asyncio.create_task(arbiter.cancel_current(timeout=1))
        try:
            await gate.entered.wait()
            if sent:
                gate.release.set()
                await socket.send_observed.wait()
            assert not cancel.done()
            # Both replies are pending before either opaque ID is known.
            arbiter.notify_server_vad_response_pending()
            handoff, voice = {"response": {"id": "one"}}, {"response": {"id": "two"}}
            for reply in ((handoff, voice) if handoff_first else (voice, handoff)):
                arbiter.notify_response_created(reply)
            successor = await arbiter.enqueue(source="proactive")
            arbiter.notify_response_terminal(handoff)
            gate.release.set()
            await asyncio.wait({cancel}, timeout=0.5)
            if sent:
                assert [e["type"] for e in socket.sent] == ["conversation.item.create", "response.cancel"]
            else:
                assert socket.sent == [first]
            assert cancel.done(), "cancel followed an unrelated response ID"
            await cancel
            assert arbiter._connection_available and not successor.sent.done()
            assert set(arbiter._server_response_ids) == {"two"}
            arbiter.notify_response_terminal(voice)
            await successor.sent
            assert not successor.started.done()
            own = {"response": {"id": "next"}}
            arbiter.notify_response_created(own)
            arbiter.notify_response_terminal(own)
            await successor.done
            assert not arbiter.is_busy
        finally:
            gate.release.set()
            cancel.cancel()
            await asyncio.gather(cancel, return_exceptions=True)


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("announced", [False, True], ids=["handoff_pending", "named_reply"])
@pytest.mark.parametrize("blocked", ["semaphore", "socket", "semaphore_terminal"])
async def test_unowned_cancel_bounds_the_write_and_never_sends_late(announced, blocked):
    gate = _SendGate()
    lock = None if blocked == "socket" else gate
    async with _voice_racing_second_item("expired", cancel_gate=lock) as (arbiter, socket, first):
        voice = {"response": {"id": "voice"}}
        arbiter.notify_response_created(voice)
        arbiter.notify_response_terminal(voice)
        if announced:
            arbiter.notify_response_created({"response": {"id": "item"}})
        assert arbiter._current is arbiter._response_owner is None
        assert arbiter._handoff_item_pending is not announced
        arbiter._fail_open = True  # Even a named reply cannot make a stuck write safe.
        if blocked == "socket":
            send = socket.send

            async def stalled(payload):
                async with gate:
                    await send(payload)

            socket.send = stalled

        cancel = asyncio.create_task(arbiter.cancel_current(timeout=0.08))
        try:
            await gate.entered.wait()
            if blocked == "semaphore_terminal":
                # A terminal does not prove that a stalled transport can write.
                item = {"response": {"id": "item"}}
                if not announced:
                    arbiter.notify_response_created(item)
                arbiter.notify_response_terminal(item)
            await asyncio.wait({cancel}, timeout=0.5)
            assert cancel.done(), "cancel deadline did not cover the write"
            with pytest.raises(asyncio.TimeoutError):
                await cancel
            assert not arbiter._connection_available and not arbiter.is_busy
            gate.release.set()
            await asyncio.sleep(0)
            assert socket.sent == [first]
        finally:
            cancel.cancel()
            await asyncio.gather(cancel, return_exceptions=True)
            gate.release.set()


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.usefixtures("wall_clock_timeouts")  # The moved clock spends the budget.
async def test_unowned_cancel_spends_only_the_remaining_time_on_the_terminal(monkeypatch):
    async with _voice_racing_second_item("expired") as (arbiter, socket, _):
        voice = {"response": {"id": "voice"}}
        item = {"response": {"id": "item"}}
        arbiter.notify_response_created(voice)
        arbiter.notify_response_terminal(voice)
        arbiter.notify_response_created(item)
        arbiter._fail_open = True
        loop = asyncio.get_running_loop()
        now, send = loop.time, socket.send

        async def slow_write(payload):
            await send(payload)
            # Consume most of the one-second budget without a real slow socket.
            monkeypatch.setattr(loop, "time", lambda: now() + 0.95)

        socket.send = slow_write
        cancel = asyncio.create_task(arbiter.cancel_current(timeout=1))
        try:
            await asyncio.sleep(0)
            assert socket.sent[-1]["type"] == "response.cancel"
            await asyncio.wait({cancel}, timeout=0.5)
            assert cancel.done(), "waiting for the terminal received a second full budget"
            with pytest.raises(asyncio.TimeoutError):
                await cancel
            assert arbiter._connection_available and not arbiter._idle.is_set()
            successor = await arbiter.enqueue(source="proactive")
            arbiter.notify_response_terminal(item)
            await successor.sent
            assert not successor.started.done()
            assert [e["type"] for e in socket.sent] == [
                "conversation.item.create", "response.cancel", "response.create",
            ]
            own = {"response": {"id": "next"}}
            arbiter.notify_response_created(own)
            arbiter.notify_response_terminal(own)
            await successor.done
        finally:
            cancel.cancel()
            await asyncio.gather(cancel, return_exceptions=True)


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["live", "finished", "successor", "reconnect", "live_reconnect", "sent"])
async def test_unowned_cancel_rechecks_the_original_reply_after_send_contention(case):
    client = _no_server_vad_client()
    old = client.ws = _QueueSocket()
    client._on_connection_attached()
    arbiter = client._ensure_response_arbiter()
    gate = _SendGate()
    if case == "sent":
        send = old.send

        async def block_after_write(payload):
            await send(payload)
            async with gate:
                pass

        old.send = block_after_write
    else:
        client._send_semaphore = gate
    a, b = {"response": {"id": "A"}}, {"response": {"id": "B"}}
    arbiter.notify_response_created(a)
    cancel = asyncio.create_task(client.cancel_response(wait=True, timeout=1))
    try:
        async with asyncio.timeout(2):
            await gate.entered.wait()
            if case not in ("live", "live_reconnect"):
                arbiter.notify_response_terminal(a)
            if case in ("reconnect", "live_reconnect"):
                client.ws = _QueueSocket()
                client._on_connection_attached()
                arbiter.reset_connection_state()
            successor = case not in ("live", "finished")
            if successor:
                arbiter.notify_response_created(b)
            gate.release.set()
            if case == "live":
                await old.send_observed.wait()
                assert not cancel.done()
                arbiter.notify_response_terminal(a)
            await cancel  # B has not ended. Cancelling A must never wait for B.
            if case in ("live", "sent"):
                assert [event["type"] for event in old.sent] == ["response.cancel"]
            else:
                assert not old.sent and not client.ws.sent
            if successor:
                assert arbiter._connection_available and "B" in arbiter._server_response_ids
                arbiter.notify_response_terminal(b)
            assert not arbiter.is_busy
    finally:
        gate.release.set()
        cancel.cancel()
        await asyncio.gather(cancel, return_exceptions=True)
        await arbiter.shutdown()


@asynccontextmanager
async def _cancel_with_retained_owner():
    client = _no_server_vad_client()
    socket = client.ws = _QueueSocket()
    client._on_connection_attached()
    arbiter = client._ensure_response_arbiter()
    owner, server = {"response": {"id": "owner"}}, {"response": {"id": "server"}}
    gate = _SendGate()
    cancel = None
    try:
        async with asyncio.timeout(2):
            ticket = await arbiter.enqueue(source="proactive")
            await ticket.sent
            [create] = socket.sent
            assert create["type"] == "response.create"
            arbiter.notify_response_created(owner)
            arbiter.notify_response_created(server)
            arbiter.notify_error(create["event_id"], "create failed")
            with pytest.raises(RuntimeError, match="create failed"):
                await ticket.done
            assert arbiter._current is None and arbiter._response_owner.ticket is ticket

            client._send_semaphore = gate
            socket.send_observed.clear()
            cancel = asyncio.create_task(client.cancel_response(wait=True, timeout=1))
            await gate.entered.wait()
            yield arbiter, socket, gate, cancel, owner, server
            assert arbiter._connection_available and not arbiter.is_busy
    finally:
        gate.release.set()
        if cancel is not None:
            cancel.cancel()
            await asyncio.gather(cancel, return_exceptions=True)
        await arbiter.shutdown()


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("order", ["owner_before_write", "owner_first", "server_first"])
async def test_unowned_cancel_after_create_error_with_retained_owner(order):
    async with _cancel_with_retained_owner() as (arbiter, socket, gate, cancel, owner, server):
        if order == "owner_before_write":
            arbiter.notify_response_terminal(owner)
        gate.release.set()
        await socket.send_observed.wait()
        assert [event["type"] for event in socket.sent] == ["response.create", "response.cancel"]
        if order == "owner_first":
            arbiter.notify_response_terminal(owner)
            await asyncio.sleep(0)
        assert not cancel.done()
        arbiter.notify_response_terminal(server)
        await cancel
        if order == "server_first":
            arbiter.notify_response_terminal(owner)


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("order", ["replaced", "overlap_named", "overlap_idless"])
async def test_unowned_cancel_after_create_error_spares_later_reply(order):
    async with _cancel_with_retained_owner() as (arbiter, socket, gate, cancel, owner, server):
        if order == "replaced":
            arbiter.notify_response_terminal(server)
        later = {"response": {} if order == "overlap_idless" else {"id": "later"}}
        arbiter.notify_response_created(later)
        gate.release.set()
        await cancel
        assert [event["type"] for event in socket.sent] == ["response.create"]
        arbiter.notify_response_terminal(later)
        if order != "replaced":
            arbiter.notify_response_terminal(server)
        arbiter.notify_response_terminal(owner)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_unowned_cancel_terminal_at_deadline_preserves_successor():
    from main_logic.omni_realtime_client._response_arbiter import RealtimeResponseArbiter

    a, b = {"response": {"id": "A"}}, {"response": {"id": "B"}}

    def rotate():
        arbiter.notify_response_terminal(a)
        arbiter.notify_response_created(b)

    async def send(event):
        assert event["type"] == "response.cancel"
        asyncio.get_running_loop().call_soon(rotate)

    arbiter = RealtimeResponseArbiter(send)
    try:
        arbiter.notify_response_created(a)
        # The write succeeds. A ends on the same loop turn as the timeout.
        await arbiter.cancel_current(timeout=0)
        assert arbiter._connection_available and "B" in arbiter._server_response_ids
        arbiter.notify_response_terminal(b)
        assert not arbiter.is_busy
    finally:
        await arbiter.shutdown()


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
