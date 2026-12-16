"""Plugin results enter the existing guest call with one short-lived role receipt."""

import asyncio
from unittest.mock import AsyncMock

import pytest

from main_logic.core.tool_calling import ToolCallingMixin
from main_logic.role_runtime.runtime import get_runtime
from main_logic.tool_calling import ToolCall, ToolDefinition, ToolRegistry, ToolResult


pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


@pytest.fixture
def chat(monkeypatch):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    machine = ToolCallingMixin()
    machine.lanlan_name = "Test"
    machine.lanlan_basic_config = {"Test": {"_reserved": {"character_uid": "a" * 32}}}
    machine.session = object()
    machine.tool_registry = ToolRegistry()
    machine.tool_registry.register(ToolDefinition(
        name="score", description="Fixture", metadata={"source": "plugin:fixture"},
    ))
    return machine


def ask(chat):
    return chat._make_tool_call_handler(chat.session)(ToolCall("score", {}, "c1"))


@pytest.mark.parametrize("error", [False, True])
async def test_plugin_turn_publishes_only_the_outcome(chat, monkeypatch, error):
    host = get_runtime(chat)
    result = ToolResult("c1", "score", {"score": 3}, is_error=error)
    reads = []
    original = host.kernel.read

    def read(parent, branch, *, revision):
        answer = original(parent, branch, revision=revision)
        assert parent is host.root
        reads.append(answer)
        return answer

    async def local(call):
        branch, = (s for s in host.kernel.list_sessions() if s.kind == "plugin_call")
        assert branch.parent_id == host.root.session_id
        return result

    monkeypatch.setattr(host.kernel, "read", read)
    chat.tool_registry.execute = AsyncMock(side_effect=local)
    assert await ask(chat) is result
    assert reads == [{"ok": not error}]
    assert not any(s.kind == "plugin_call" for s in host.kernel.list_sessions())
    chat.tool_registry.execute.assert_awaited_once()


async def test_disabled_or_builtin_keeps_normal_dispatch(chat, monkeypatch):
    monkeypatch.delenv("NEKO_ROLE_RUNTIME")
    expected = ToolResult("c1", "score", {"score": 3})
    chat.tool_registry.execute = AsyncMock(return_value=expected)
    assert await ask(chat) is expected
    assert getattr(chat, "_role_runtime", None) is None
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    chat.tool_registry.register(ToolDefinition(
        name="notes", description="Local", handler=lambda _: None, metadata={"source": "builtin"},
    ))
    assert await chat._on_tool_call(ToolCall("notes", {}, "c2")) is expected
    assert getattr(chat, "_role_runtime", None) is None


@pytest.mark.parametrize("before", [True, False])
async def test_superseded_plugin_turn_never_replays_or_projects_old_body(chat, before):
    async def wait(_):
        if before:
            chat.session = object()

    async def local(call):
        chat.session = object()
        return ToolResult("c1", "score", {"score": 3})

    chat._push_focus_thinking = wait
    chat.tool_registry.execute = AsyncMock(side_effect=local)
    result = await ask(chat)
    error = "plugin_unavailable" if before else "plugin_outcome_unknown"
    assert result.is_error and result.output == {"error": error, "retry": False}
    assert chat.tool_registry.execute.await_count == int(not before)
    assert not any(s.kind == "plugin_call" for s in get_runtime(chat).kernel.list_sessions())


async def test_cancelling_plugin_turn_returns_the_slot(chat):
    async def cancelled(call):
        raise asyncio.CancelledError()

    chat.tool_registry.execute = cancelled
    with pytest.raises(asyncio.CancelledError):
        await ask(chat)
    assert not any(s.kind == "plugin_call" for s in get_runtime(chat).kernel.list_sessions())
