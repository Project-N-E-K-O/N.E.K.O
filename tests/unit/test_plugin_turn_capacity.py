"""A saturated plugin branch reports a rejected call and can accept a later one."""

import asyncio
import json

import pytest

from main_logic.role_runtime.runtime import get_runtime
from main_logic.tool_calling import ToolCall
from tests.unit.test_plugin_turn_partition import _register_local, chat as chat


@pytest.mark.unit
@pytest.mark.asyncio
async def test_busy_plugin_turn_does_not_execute_or_replay_when_a_slot_opens(chat):
    entered = asyncio.Event()
    release = [asyncio.Event() for _ in range(4)]
    calls = []

    async def local(arguments):
        index = arguments["index"]
        calls.append(index)
        if len(calls) == 4:
            entered.set()
        if index < 4:
            await release[index].wait()
        return {"score": index}

    _register_local(chat, local)
    invoke = chat._make_tool_call_handler(chat.session)
    host = get_runtime(chat)

    def call(index):
        return invoke(ToolCall("score", {"index": index}, f"c{index}"))

    def active():
        return sum(s.kind == "plugin_call" for s in host.kernel.list_sessions())

    chat.current_speech_id = "previous"
    chat._turn_acted_through_tools = False
    pending = [asyncio.create_task(call(i)) for i in range(4)]
    try:
        await asyncio.wait_for(entered.wait(), 1)
        assert active() == 4
        assert chat._turn_acted_through_tools
        # A rejection cannot roll back another call's mark on the same turn.
        rejected = await asyncio.wait_for(call(6), 1)
        assert rejected.is_error and chat._turn_acted_through_tools
        chat.current_speech_id = "next"
        chat._turn_acted_through_tools = False
        chat._turn_provisional_acts = set()
        busy = await asyncio.wait_for(call(4), 1)
        assert busy.call_id == "c4" and busy.name == "score" and busy.is_error
        assert json.loads(busy.output_as_json_string()) == {"error": "plugin_unavailable", "retry": False}
        assert sorted(calls) == [0, 1, 2, 3] and active() == 4

        assert not chat._turn_acted_through_tools and not chat._turn_provisional_acts
        release[0].set()
        await pending[0]
        assert active() == 3
        fresh = await call(5)
        assert fresh.call_id == "c5" and not fresh.is_error and fresh.output == {"score": 5}
        assert chat._turn_acted_through_tools
        assert active() == 3
    finally:
        for event in release:
            event.set()
        results = await asyncio.gather(*pending)

    assert all(not result.is_error and result.output == {"score": i} for i, result in enumerate(results))
    assert sorted(calls) == [0, 1, 2, 3, 5]
    assert active() == 0
