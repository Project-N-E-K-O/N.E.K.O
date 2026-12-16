"""Local-only checks at the ordinary query handler and messenger candidate."""

import asyncio
from unittest.mock import AsyncMock

import pytest

from config.prompts.prompts_task_tools import QUERY_TOOL_NAME
from main_logic.core.tool_calling import ToolCallingMixin
from main_logic.proactive_chat import generation
from main_logic.proactive_chat.messenger import MessengerTurnOutcome
from main_logic.role_runtime.runtime import get_runtime, interrupt
from main_logic.tool_calling import ToolCall, ToolDefinition, ToolRegistry


pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


@pytest.fixture
def manager(monkeypatch):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    mgr = ToolCallingMixin()
    mgr.lanlan_name = "Test"
    mgr.lanlan_basic_config = {"Test": {"_reserved": {"character_uid": "b" * 32}}}
    mgr.session = object()
    mgr.tool_registry = ToolRegistry()
    return mgr


def query(mgr, handler):
    mgr.tool_registry.register(ToolDefinition(
        name=QUERY_TOOL_NAME, description="Local lookup", handler=handler, metadata={"source": "builtin"},
    ))
    return mgr._make_tool_call_handler(mgr.session)(ToolCall(QUERY_TOOL_NAME, {"question": "status"}, "q1"))


def draft(mgr, monkeypatch, request, *, preempted=lambda: False):
    monkeypatch.setattr(generation, "request_messenger_proactive_turn", request)
    return generation._messenger_candidate(
        mgr, {"topic": "fixture"}, lanlan_name=mgr.lanlan_name, log=None, preempted=preempted,
    )


def branches(host):
    return {s.kind for s in host.kernel.list_sessions() if s.parent_id == host.root.session_id}


async def test_same_role_query_and_draft_have_separate_receipts(manager, monkeypatch):
    host = get_runtime(manager)
    running = asyncio.Event()
    projected = []
    publish = host.kernel.publish

    def save(branch, data, **opts):
        projected.append(data)
        return publish(branch, data, **opts)

    monkeypatch.setattr(host.kernel, "publish", save)

    async def lookup(args):
        assert args == {"question": "status"}
        running.set()
        await ready.wait()
        return "10 min"

    ready = asyncio.Event()

    async def prepare(payload, **kwargs):
        edges = branches(host)
        ready.set()
        assert edges == {"task_query", "messenger"}
        return MessengerTurnOutcome(True, text="draft", tools_called=("fixture",))

    lookup_task = asyncio.create_task(query(manager, lookup))
    await asyncio.wait_for(running.wait(), 1)
    outcome = await draft(manager, monkeypatch, prepare)
    assert outcome.text == "draft" and outcome.tools_called == ("fixture",)
    result = await lookup_task
    assert result.output == "10 min" and not result.is_error
    assert {"text": "draft"} in projected and {"text": "10 min"} in projected
    assert len(projected) == 2 and not branches(host)


async def test_long_query_projects_length_only_and_returns_intact(manager, monkeypatch):
    host = get_runtime(manager)
    publish = host.kernel.publish
    contents = []

    def inspect(branch, data, **opts):
        contents.append(data)
        return publish(branch, data, **opts)

    monkeypatch.setattr(host.kernel, "publish", inspect)
    text = "a" * 2048
    result = await query(manager, lambda _: text)
    assert result.output == text and contents == [{"length": len(text)}]
    assert not branches(host)


async def test_interruption_during_lookup_suppresses_old_result(manager):
    async def lookup(_):
        interrupt(manager)
        return "obsolete"

    result = await query(manager, lookup)
    assert result.is_error and result.output == {"error": "task_query_unavailable", "retry": False}
    assert not branches(get_runtime(manager))


async def test_messenger_keeps_fallback_and_drops_preempted_draft(manager, monkeypatch):
    host = get_runtime(manager)
    fallback = MessengerTurnOutcome(False, fallback=True, reason="empty")
    assert await draft(manager, monkeypatch, AsyncMock(return_value=fallback)) is fallback
    superseded = asyncio.Event()

    async def prepare(payload, **kwargs):
        superseded.set()
        return MessengerTurnOutcome(True, text="obsolete")

    assert await draft(manager, monkeypatch, prepare, preempted=superseded.is_set) is None
    assert not branches(host)


async def test_disabled_runtime_runs_each_original_once(manager, monkeypatch):
    monkeypatch.delenv("NEKO_ROLE_RUNTIME")
    lookup = AsyncMock(return_value="10 min")
    candidate = AsyncMock(return_value=MessengerTurnOutcome(True, text="draft"))
    assert (await query(manager, lookup)).output == "10 min"
    assert (await draft(manager, monkeypatch, candidate)).text == "draft"
    lookup.assert_awaited_once()
    candidate.assert_awaited_once()
    assert getattr(manager, "_role_runtime", None) is None
