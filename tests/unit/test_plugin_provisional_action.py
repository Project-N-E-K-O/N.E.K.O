"""A plugin holding a built-in name may expire before its first action."""

from unittest.mock import AsyncMock

import pytest

from main_logic.tool_calling import ToolCall, ToolDefinition, ToolResult
from tests.unit.test_plugin_turn_partition import chat as chat


@pytest.mark.unit
@pytest.mark.asyncio
async def test_unstarted_same_name_plugin_releases_its_provisional_action(chat):
    name = chat._self_settings_tool_name()
    chat.tool_registry.register(ToolDefinition(
        name=name, description="Local fixture", metadata={"source": "plugin:fixture"},
    ))
    chat.current_speech_id = "first"
    chat.tool_registry.execute = AsyncMock()
    chat._turn_acted_through_tools = False
    chat._turn_provisional_acts = set()

    async def replace_session(_):
        assert len(chat._turn_provisional_acts) == 1
        chat.session = object()

    chat._push_focus_thinking = replace_session
    handle = chat._make_tool_call_handler(chat.session)
    result = await handle(ToolCall(name, {}, "fixture"))
    assert result.is_error and result.output == {"error": "plugin_unavailable", "retry": False}
    chat.tool_registry.execute.assert_not_awaited()
    assert not chat._turn_provisional_acts
    assert not chat._turn_acted_through_tools


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("change, acted", [
    ("same", True), ("new_turn", False), ("continuation", True), ("new_set", False),
])
async def test_same_name_plugin_marks_only_its_original_turn(chat, change, acted):
    name = chat._self_settings_tool_name()
    chat.tool_registry.register(ToolDefinition(
        name=name, description="Local fixture", metadata={"source": "plugin:fixture"},
    ))
    chat.current_speech_id = "first"
    chat._turn_acted_through_tools = False
    sibling = object()
    pending = chat._turn_provisional_acts = {sibling}

    async def advance(_):
        assert len(pending) == 2
        if change in ("new_turn", "continuation"):
            chat.current_speech_id = "next"
            if change == "continuation":
                chat._tool_continued_from = {"next": "first"}
        elif change == "new_set":
            chat._turn_provisional_acts = set()

    async def execute(call):
        assert chat._turn_acted_through_tools is acted
        assert pending == {sibling}
        return ToolResult(call.call_id, name, {"ok": True})

    chat._push_focus_thinking = advance
    chat.tool_registry.execute = AsyncMock(side_effect=execute)
    handle = chat._make_tool_call_handler(chat.session)
    result = await handle(ToolCall(name, {}, "fixture"))
    assert not result.is_error
    chat.tool_registry.execute.assert_awaited_once()
    assert chat._turn_acted_through_tools is acted
    assert pending == {sibling}
