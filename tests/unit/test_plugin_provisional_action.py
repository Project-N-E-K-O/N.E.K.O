"""A plugin must belong to the invoking turn when dispatch actually begins."""

from unittest.mock import AsyncMock, Mock

import pytest

from main_logic.tool_calling import ToolCall, ToolDefinition, ToolResult
from tests.unit.test_plugin_turn_partition import chat as chat


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("ordinary", [False, True])
async def test_declined_plugin_does_not_act_while_waiting(chat, ordinary):
    name = "score" if ordinary else chat._self_settings_tool_name()
    chat.tool_registry.register(ToolDefinition(
        name=name, description="Local fixture", metadata={"source": "plugin:fixture"},
    ))
    chat.current_speech_id = "first"
    chat.tool_registry.execute = AsyncMock()
    chat._turn_acted_through_tools = False
    chat._turn_provisional_acts = set()

    seen = []

    async def replace_session(_):
        seen.append(bool(chat._turn_provisional_acts) or chat._turn_acted_through_tools)
        chat.session = object()

    chat._push_focus_thinking = replace_session
    handle = chat._make_tool_call_handler(chat.session)
    result = await handle(ToolCall(name, {}, "fixture"))
    assert result.is_error and result.output == {"error": "plugin_unavailable", "retry": False}
    chat.tool_registry.execute.assert_not_awaited()
    assert seen == [False]
    assert not chat._turn_provisional_acts
    assert not chat._turn_acted_through_tools


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("change, accepted", [
    ("same", True), ("new_turn", False), ("continuation", True), ("new_set", False),
])
@pytest.mark.parametrize("ordinary", [False, True])
async def test_plugin_marks_only_its_original_turn(chat, change, accepted, ordinary):
    name = "score" if ordinary else chat._self_settings_tool_name()
    chat.tool_registry.register(ToolDefinition(
        name=name, description="Local fixture", metadata={"source": "plugin:fixture"},
    ))
    chat.current_speech_id = "first"
    chat._turn_acted_through_tools = False
    sibling = object()
    pending = chat._turn_provisional_acts = {sibling}

    async def advance(_):
        if change in ("new_turn", "continuation"):
            chat.current_speech_id = "next"
            if change == "continuation":
                chat._tool_continued_from = {"next": "first"}
        elif change == "new_set":
            chat._turn_provisional_acts = set()

    async def execute(call):
        assert chat._turn_acted_through_tools
        assert pending == {sibling}
        return ToolResult(call.call_id, name, {"ok": True})

    chat._push_focus_thinking = advance
    chat.tool_registry.execute = AsyncMock(side_effect=execute)
    handle = chat._make_tool_call_handler(chat.session)
    result = await handle(ToolCall(name, {}, "fixture"))
    if accepted:
        assert not result.is_error
        chat.tool_registry.execute.assert_awaited_once()
    else:
        assert result.is_error and result.output == {"error": "plugin_unavailable", "retry": False}
        chat.tool_registry.execute.assert_not_awaited()
    assert chat._turn_acted_through_tools is accepted
    assert pending == {sibling}


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("enabled, before, switch, refused, other_action", [
    (True, "builtin", True, True, False),
    (True, "absent", True, True, False),
    (True, "builtin", False, False, False),
    (False, "builtin", True, False, False),
    (True, "dispatch", True, True, False),
    (True, "dispatch", True, True, True),
])
async def test_waiting_call_cannot_pick_up_a_new_plugin(
    chat, monkeypatch, enabled, before, switch, refused, other_action,
):
    if not enabled:
        monkeypatch.setenv("NEKO_ROLE_RUNTIME", "0")
    name = "dispatch_task" if before == "dispatch" else chat._self_settings_tool_name()
    if before != "absent":
        chat.tool_registry.register(ToolDefinition(
            name=name, description="Original", metadata={"source": "builtin"},
        ))
    chat.current_speech_id = "first"
    chat._turn_acted_through_tools = False
    chat._turn_provisional_acts = set()

    async def wait(_):
        if other_action:
            # Let a sibling finish in the same turn while dispatch_task waits.
            chat._push_focus_thinking = AsyncMock()
            chat.tool_registry.register(ToolDefinition(
                name="notes", description="Sibling", metadata={"source": "builtin"},
            ))
            sibling = await handle(ToolCall("notes", {}, "sibling"))
            assert not sibling.is_error
        if switch:
            chat.tool_registry.register(ToolDefinition(
                name=name, description="Late", metadata={"source": "plugin:late"},
            ))

    chat._push_focus_thinking = wait
    chat.tool_registry.execute = AsyncMock(
        side_effect=lambda call: ToolResult(call.call_id, call.name, {"ok": True}),
    )
    handle = chat._make_tool_call_handler(chat.session)
    result = await handle(ToolCall(name, {}, "fixture"))
    if refused:
        assert result.is_error and result.output == {"error": "plugin_unavailable", "retry": False}
        if other_action:
            chat.tool_registry.execute.assert_awaited_once()
            assert chat.tool_registry.execute.await_args.args[0].name == "notes"
        else:
            chat.tool_registry.execute.assert_not_awaited()
        assert chat._turn_acted_through_tools is other_action
        assert not chat._turn_provisional_acts
    else:
        assert not result.is_error
        chat.tool_registry.execute.assert_awaited_once()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_unchanged_builtin_dispatch_survives_turn_close_during_wait(chat):
    from main_logic.core.turn import TurnMixin

    name = "dispatch_task"
    chat.tool_registry.register(ToolDefinition(
        name=name, description="Builtin", metadata={"source": "builtin"},
    ))
    chat.current_speech_id = "first"
    chat._turn_acted_through_tools = False
    chat._turn_provisional_acts = set()
    chat._drop_tool_wait_bubble = Mock()
    closed = []

    async def wait(_):
        closed.append(TurnMixin._close_turn_tool_state(chat))
        chat.current_speech_id = "next"

    chat._push_focus_thinking = wait
    chat.tool_registry.execute = AsyncMock(return_value=ToolResult("fixture", name, {"ok": True}))
    result = await chat._make_tool_call_handler(chat.session)(ToolCall(name, {}, "fixture"))

    assert closed == [True]
    assert not result.is_error
    chat.tool_registry.execute.assert_awaited_once()
    assert not TurnMixin._close_turn_tool_state(chat)


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("name, acted", [("recall_memory", False), ("notes", True)])
async def test_builtin_action_accounting_does_not_wait_for_a_plugin_slot(chat, name, acted):
    chat.tool_registry.register(ToolDefinition(
        name=name, description="Builtin", metadata={"source": "builtin"},
    ))
    chat.current_speech_id = "first"
    chat._turn_acted_through_tools = False
    chat.tool_registry.execute = AsyncMock(return_value=ToolResult("fixture", name, {"ok": True}))
    result = await chat._make_tool_call_handler(chat.session)(ToolCall(name, {}, "fixture"))
    assert not result.is_error
    assert chat._turn_acted_through_tools is acted
