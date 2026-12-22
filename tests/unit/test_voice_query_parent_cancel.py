"""Response cancellation must not restart a cancelled voice lookup."""

import asyncio

import pytest

from config.prompts.prompts_task_tools import QUERY_TOOL_NAME
from main_logic.omni_realtime_client import OmniRealtimeClient
from main_logic.tool_calling import ToolDefinition, ToolResult
from tests.unit.test_realtime_tool_ownership import (
    _QueueSocket,
    _SendGate,
    _no_server_vad_client,
    _raw_tool_event,
    _wait_for_tool_tasks,
)


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("proxy", [False, True], ids=["raw", "proxy"])
@pytest.mark.parametrize("case", [
    "running", "queued", "enqueuing", "waiting_to_send", "completed", "cancel_other", "missing_id",
    "mixed", "reused_id", "zero", "waiting_completed",
    "no_definitions", "plugin", "plugin_removed", "builtin_replaced",
])
async def test_cancel_only_the_named_voice_query_reply(proxy, case):
    started, release = asyncio.Event(), asyncio.Event()
    gate = None
    ran = []
    finished = []

    async def answer(call):
        ran.append(call.call_id)
        started.set()
        await release.wait()
        finished.append(call.call_id)
        return ToolResult(call.call_id, call.name, {"ok": True})

    if proxy:
        client = _no_server_vad_client(on_tool_call=answer)
    else:
        client = OmniRealtimeClient(
            "wss://example.invalid/realtime", "test-key",
            model="gpt-realtime", api_type="gpt", on_tool_call=answer,
        )
    socket = client.ws = _QueueSocket()
    client._on_connection_attached()
    receive = asyncio.create_task(client.handle_messages())

    def set_query(source):
        client.set_tools([ToolDefinition(
            name=QUERY_TOOL_NAME, description="Query tasks", metadata={"source": source},
        )])

    def begin(item, response_id, call_id):
        socket.feed({"type": "input_audio_buffer.speech_started", "item_id": item})
        if not proxy:
            socket.feed({"type": "input_audio_buffer.speech_stopped", "item_id": item})
        socket.feed({"type": "response.created", "response": {"id": response_id}})
        socket.feed({**_raw_tool_event(call_id, response_id), "name": QUERY_TOOL_NAME})

    async def terminal(**response):
        count = client._response_done_total
        socket.feed({"type": "response.done", "response": response})
        while client._response_done_total == count:
            await asyncio.sleep(0)

    async def finish_continuation():
        socket.feed({"type": "response.created", "response": {"id": "followup"}})
        await terminal(id="followup", status="completed")
        await client._response_arbiter.wait_until_idle(timeout=1)

    try:
        async with asyncio.timeout(5):
            if case == "reused_id":
                # A late duplicate terminal is indistinguishable from this
                # parent when the provider reuses its response ID.
                socket.feed({"type": "response.created", "response": {"id": "parent"}})
                await terminal(id="parent", status="completed")
            if case != "no_definitions":
                set_query("plugin:test" if case in {"plugin", "plugin_removed"} else "builtin")
            response_id = 0 if case == "zero" else "parent"
            begin("A", response_id, "lookup")
            await started.wait()
            if case == "plugin_removed":
                client.set_tools([])
            elif case == "builtin_replaced":
                set_query("plugin:test")
            if case in {"waiting_to_send", "waiting_completed"}:
                gate = client._send_semaphore = _SendGate()
            if case == "queued" or gate is not None:
                release.set()
                while client._response_arbiter._current is None:
                    await asyncio.sleep(0.002)
                assert client._response_arbiter._current.source == "tool_result"
                assert not socket.sent
            if gate is not None:
                # The parent is still known to the client after the arbiter's
                # bounded wait for its missing terminal expires.
                arbiter = client._response_arbiter
                arbiter._server_response_ids["parent"] -= arbiter._server_response_max_age + 1
                arbiter._release_lane_if_clear()
                await gate.entered.wait()
            if case == "mixed":
                socket.feed(_raw_tool_event("sibling", "parent"))
            if case == "enqueuing":
                arbiter = client._response_arbiter
                enqueue = arbiter.enqueue

                async def enqueue_with_terminal(**kwargs):
                    # Queue the receive loop just ahead of the sender. The
                    # sender can then run before collector.cancel() resumes.
                    arbiter.enqueue = enqueue
                    socket.feed({"type": "response.done", "response": {"id": "parent", "status": "cancelled"}})
                    return await enqueue(**kwargs)

                arbiter.enqueue = enqueue_with_terminal
            elif case == "cancel_other":
                # B is an independent reply in the same tool scope.
                socket.feed({"type": "response.created", "response": {"id": "other"}})
                socket.feed({"type": "response.done", "response": {"id": "parent", "status": "completed"}})
                await terminal(id="other", status="cancelled")
            elif case == "missing_id":
                await terminal(status="cancelled")
                # No response ID retired the named lane. Its matching normal
                # terminal still owes the arbiter a release.
                socket.feed({"type": "response.done", "response": {"id": "parent", "status": "completed"}})
            else:
                status = "canceled" if case == "queued" else "cancelled"
                if case in {"completed", "waiting_completed"}:
                    status = "completed"
                await terminal(id=response_id, status=status)
            release.set()
            if gate is not None:
                gate.release.set()
            await _wait_for_tool_tasks(client)
            expected = ["lookup", "sibling"] if case == "mixed" else ["lookup"]
            assert ran == expected
            # Siblings execute concurrently. Only their wire outputs are ordered.
            assert sorted(finished) == sorted(expected)
            if case in {
                "running", "queued", "enqueuing", "waiting_to_send", "zero", "no_definitions", "builtin_replaced",
            }:
                assert socket.sent == []
                assert client._pending_voice_origin is None
                if case == "waiting_to_send":
                    assert client._current_response_id is None and not client._is_responding
                # A later utterance can use the same call ID on this connection.
                started.clear()
                begin("C", "next", "lookup")
                await started.wait()
                await terminal(id="next", status="completed")
                await _wait_for_tool_tasks(client)
                assert ran == ["lookup", "lookup"]
            assert [event["type"] for event in socket.sent] == (
                ["conversation.item.create"] * len(expected) + ([] if proxy else ["response.create"])
            )
            assert [event["item"]["call_id"] for event in socket.sent if "item" in event] == expected
            await finish_continuation()
    finally:
        release.set()
        if gate is not None:
            gate.release.set()
        socket.finish()
        await asyncio.wait_for(receive, 2)
