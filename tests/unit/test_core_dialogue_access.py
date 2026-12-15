"""Behavioral checks for the host policy seam, not a complete platform sandbox."""
import asyncio
import time
from queue import Queue
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from main_logic.core import LLMSessionManager
from main_logic.core import manager as manager_module, notify
from main_logic import turn_context as providers
from main_logic.dialogue_access import RestrictedDialogueAccess, allows_dialogue_access
from main_logic.dialogue_context import DialogueContextError
from main_logic.tool_calling import ToolCall, ToolDefinition, ToolRegistry, ToolResult
from tests.unit.session_handoff_harness import MemoryConfig
from tests.unit.test_core_dialogue_context import ContextSource
from utils import internal_http_client

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


class LivePolicy:
    def __init__(self, *, desktop=False, tools=()):
        self.desktop = desktop
        self.tools = set(tools)

    def __bool__(self):
        return False  # An explicit falsey policy is still selected.

    def allows(self, capability, *, tool_name=""):
        return self.desktop if capability == "desktop_context" else tool_name in self.tools


@pytest.fixture
def make_manager(monkeypatch):
    from main_logic import public_knowledge
    monkeypatch.setattr(public_knowledge, "schedule_availability_refresh", lambda *a, **k: None)
    monkeypatch.setattr(manager_module, "get_config_manager", lambda: MemoryConfig())

    def create(policy=None, source=None):
        manager = LLMSessionManager(
            Queue(), "cat", "desktop persona", dialogue_access=policy, dialogue_context=source,
        )
        manager._push_focus_thinking = AsyncMock()
        manager._route_tool_images = AsyncMock()
        manager._wait_queued_memory_writes = AsyncMock()
        manager.tool_registry = ToolRegistry()
        return manager

    return create


def add_tools(manager):
    safe = ToolDefinition(name="safe", description="safe", handler=AsyncMock(return_value="ok"))
    private = ToolDefinition(name="private", description="private", handler=AsyncMock())
    recall = ToolDefinition(name="recall_memory", description="recall", handler=AsyncMock())
    for tool in (safe, private, recall):
        manager.tool_registry.register(tool)
    return safe, private, recall


@pytest.mark.parametrize("value", [False, None, 1, "true", {}, []])
async def test_invalid_decisions_fail_closed(value):
    policy = SimpleNamespace(allows=MagicMock(return_value=value))
    assert not allows_dialogue_access(policy, "desktop_context")
    assert not allows_dialogue_access(policy, "tool", tool_name="safe")


async def test_missing_and_throwing_policies_fail_closed_without_logs(caplog):
    for policy in (object(), SimpleNamespace(allows=MagicMock(side_effect=ValueError("PRIVATE_SECRET")))):
        assert not allows_dialogue_access(policy, "desktop_context")
    assert "PRIVATE_SECRET" not in caplog.text
    policy = SimpleNamespace(allows=MagicMock(side_effect=asyncio.CancelledError()))
    with pytest.raises(asyncio.CancelledError):
        allows_dialogue_access(policy, "tool", tool_name="safe")


async def test_default_desktop_and_explicit_restricted_policy(make_manager):
    desktop = make_manager()
    restricted = make_manager(RestrictedDialogueAccess())
    assert desktop._allows_dialogue_access("desktop_context")
    assert desktop._is_dialogue_tool_allowed("recall_memory")
    assert not restricted._allows_dialogue_access("desktop_context")
    assert not restricted._is_dialogue_tool_allowed("safe")
    assert not make_manager(LivePolicy())._allows_dialogue_access("desktop_context")


@pytest.mark.parametrize("operation", ["prompt", "foreground", "background", "recall", "turn", "directives", "locked_directives"])
async def test_denied_context_never_touches_desktop(make_manager, monkeypatch, operation):
    from config.prompts import character_dialogue
    from memory import user_directives
    manager = make_manager(RestrictedDialogueAccess(frozenset({"recall_memory"})))
    http = MagicMock(side_effect=AssertionError("desktop HTTP"))
    prompt = MagicMock(side_effect=AssertionError("desktop prompt"))
    directives = MagicMock(side_effect=AssertionError("desktop directives"))
    start = MagicMock(side_effect=AssertionError("desktop turn lookup"))
    monkeypatch.setattr(internal_http_client, "get_internal_http_client", http)
    monkeypatch.setattr(character_dialogue, "build_character_dialogue_prompt", prompt)
    monkeypatch.setattr(user_directives, "get_user_directives_manager", directives)
    monkeypatch.setattr(providers, "start_turn_context", start)
    if operation == "prompt":
        with pytest.raises(DialogueContextError):
            await manager._build_initial_prompt()
    elif operation in ("foreground", "background"):
        with pytest.raises(DialogueContextError):
            await manager._load_dialogue_history("cat", 1, foreground=operation == "foreground")
    elif operation == "recall":
        result = await manager._handle_recall_memory_call({"query": "private"})
        assert result["is_error"] is True
    elif operation == "turn":
        assert manager._start_turn_context("private") is None
    elif operation == "directives":
        await manager._inject_pending_user_directives()
    else:
        await manager._inject_pending_user_directives_locked()
    for stub in (http, prompt, directives, start):
        stub.assert_not_called()
    manager._wait_queued_memory_writes.assert_not_awaited()


async def test_restricted_bootstrap_uses_explicit_source(make_manager):
    manager = make_manager(RestrictedDialogueAccess(), ContextSource())
    assert await manager._build_initial_prompt() == "SCOPED_PERSONA|"
    assert await manager._load_dialogue_history("cat", 1, foreground=False) == "SCOPED_HISTORY"


async def test_context_source_alone_is_not_an_access_policy(make_manager):
    manager = make_manager(source=ContextSource())
    assert manager._allows_dialogue_access("desktop_context")
    assert manager._is_dialogue_tool_allowed("recall_memory")


@pytest.mark.parametrize("phase", ["before", "during"])
async def test_turn_lookup_revocation_discards_results(make_manager, monkeypatch, phase):
    policy = LivePolicy(desktop=phase == "during")
    manager = make_manager(policy)
    job = SimpleNamespace(cancel=MagicMock(), started=time.monotonic(), session=object(), language="zh")
    manager.session = job.session

    async def collect(job):
        policy.desktop = False
        return ["PRIVATE_MEMORY"]

    collect_stub = AsyncMock(side_effect=collect)
    build = MagicMock()
    monkeypatch.setattr(providers, "collect_turn_context", collect_stub)
    monkeypatch.setattr(providers, "build_turn_context", build)
    assert await manager._collect_turn_context(job, still_current=lambda: True) is None
    job.cancel.assert_called_once()
    build.assert_not_called()
    assert collect_stub.await_count == (phase == "during")


async def test_turn_lookup_cancellation_propagates(make_manager, monkeypatch):
    manager = make_manager(LivePolicy(desktop=True))
    job = SimpleNamespace(cancel=MagicMock())
    monkeypatch.setattr(providers, "collect_turn_context", AsyncMock(side_effect=asyncio.CancelledError()))
    with pytest.raises(asyncio.CancelledError):
        await manager._collect_turn_context(job, still_current=lambda: True)
    job.cancel.assert_called_once()


@pytest.mark.parametrize("phase", ["lock", "pending", "render"])
async def test_directive_revocation_before_injection(make_manager, monkeypatch, phase):
    from memory import user_directives
    policy = LivePolicy(desktop=True)
    manager = make_manager(policy)
    manager.append_context = AsyncMock()
    store = MagicMock()
    get_store = MagicMock(return_value=store)
    monkeypatch.setattr(user_directives, "get_user_directives_manager", get_store)

    async def pending(*args):
        if phase == "pending":
            policy.desktop = False
        return True

    async def render(*args):
        policy.desktop = False
        return (["PRIVATE_TERM"], "PRIVATE_DIRECTIVE")

    pending_stub = AsyncMock(side_effect=pending)
    render_stub = AsyncMock(side_effect=render)
    monkeypatch.setattr(notify.NotifyMixin, "_atake_pending_directives", pending_stub)
    monkeypatch.setattr(notify.NotifyMixin, "_arender_directives_snapshot", render_stub)
    if phase == "lock":
        manager._user_directives_inject_lock = asyncio.Lock()
        await manager._user_directives_inject_lock.acquire()
        task = asyncio.create_task(manager._inject_pending_user_directives())
        await asyncio.sleep(0)
        policy.desktop = False
        manager._user_directives_inject_lock.release()
        await task
        get_store.assert_not_called()
    else:
        await manager._inject_pending_user_directives()
        assert render_stub.await_count == (phase == "render")
    manager.append_context.assert_not_awaited()


async def test_allowed_tools_and_denied_calls_are_session_scoped(make_manager):
    manager = make_manager(RestrictedDialogueAccess(frozenset({"safe", "recall_memory"})))
    desktop = make_manager()
    safe, private, recall = add_tools(manager)
    add_tools(desktop)
    assert [t.name for t in manager._dialogue_tool_definitions()] == ["safe"]
    assert {t.name for t in desktop._dialogue_tool_definitions()} == {"safe", "private", "recall_memory"}
    denied = await manager._on_tool_call(ToolCall(name="private", arguments={}, call_id="id"))
    assert denied.is_error and denied.call_id == "id"
    assert denied.output == {"error": "dialogue_tool_not_allowed"}
    private.handler.assert_not_awaited()
    manager._push_focus_thinking.assert_not_awaited()
    manager._route_tool_images.assert_not_awaited()
    assert not manager._turn_acted_through_tools
    result = await manager._on_tool_call(ToolCall(name="safe", arguments={}))
    assert not result.is_error and result.output == "ok"
    safe.handler.assert_awaited_once_with({})
    recall.handler.assert_not_awaited()


@pytest.mark.parametrize("phase", ["stale_definition", "bubble", "execution"])
async def test_tool_revocation_blocks_execution_or_result(make_manager, phase):
    policy = LivePolicy(tools={"safe"})
    manager = make_manager(policy)
    safe, _, _ = add_tools(manager)
    handler = manager._make_tool_call_handler(object())
    assert [t.name for t in manager._dialogue_tool_definitions()] == ["safe"]

    async def revoke(*args):
        policy.tools.clear()

    if phase == "stale_definition":
        policy.tools.clear()
    elif phase == "bubble":
        manager._push_focus_thinking.side_effect = revoke
    else:
        async def execute(*args):
            policy.tools.clear()
            return ToolResult(call_id="id", name="safe", output="PRIVATE", images=[object()], recalled_memory_ids=("private",))
        manager.tool_registry.execute = AsyncMock(side_effect=execute)
    result = await handler(ToolCall(name="safe", arguments={}, call_id="id"))
    assert result.is_error
    assert "PRIVATE" not in str(result.output)
    assert not result.images and not result.recalled_memory_ids
    manager._route_tool_images.assert_not_awaited()
    if phase != "execution":
        safe.handler.assert_not_awaited()


async def test_dynamic_registration_filters_active_and_pending(make_manager):
    manager = make_manager(RestrictedDialogueAccess(frozenset({"safe"})))
    active = SimpleNamespace(set_tools=MagicMock(), set_tool_call_handler=MagicMock())
    pending = SimpleNamespace(set_tools=MagicMock(), set_tool_call_handler=MagicMock())
    manager.session, manager.pending_session = active, pending
    safe, _, _ = add_tools(manager)
    await manager.register_tool_and_sync(ToolDefinition(name="late_private", description="private", handler=AsyncMock()))
    for session in (active, pending):
        session.set_tools.assert_called_once_with([safe])
        callback = session.set_tool_call_handler.call_args.args[0]
        result = await callback(ToolCall(name="late_private", arguments={}))
        assert result.is_error
    # Denial doesn't destroy the shared registry or its management API.
    assert "late_private" in manager.list_tools()


@pytest.mark.parametrize("phase", ["http", "render"])
async def test_direct_recall_drops_revoked_results_and_ids(make_manager, monkeypatch, phase):
    policy = LivePolicy(desktop=True, tools={"recall_memory"})
    manager = make_manager(policy)
    manager.session = SimpleNamespace(record_recalled_memory_ids=MagicMock())

    async def post(*args, **kwargs):
        if phase == "http":
            policy.desktop = False
        return SimpleNamespace(is_success=True, json=lambda: {"results": [{"id": "secret", "text": "PRIVATE"}]})

    def render(*args, **kwargs):
        policy.tools.clear()
        return "PRIVATE", ["secret"]

    client = SimpleNamespace(post=AsyncMock(side_effect=post))
    monkeypatch.setattr(internal_http_client, "get_internal_http_client", lambda: client)
    manager._render_recall_block_with_ids = MagicMock(side_effect=render)
    result = await manager._handle_recall_memory_call({"query": "query"})
    assert result["is_error"]
    assert "PRIVATE" not in str(result)
    assert manager._render_recall_block_with_ids.call_count == (phase == "render")
    manager.session.record_recalled_memory_ids.assert_not_called()


@pytest.mark.parametrize("phase", ["flush", "http"])
async def test_bootstrap_rechecks_access_after_await(make_manager, monkeypatch, phase):
    policy = LivePolicy(desktop=True)
    manager = make_manager(policy)

    async def flush(*args):
        if phase == "flush":
            policy.desktop = False

    async def get(*args, **kwargs):
        policy.desktop = False
        return SimpleNamespace(is_success=True, text="PRIVATE")

    client = SimpleNamespace(get=AsyncMock(side_effect=get))
    monkeypatch.setattr(internal_http_client, "get_internal_http_client", lambda: client)
    manager._wait_queued_memory_writes.side_effect = flush
    with pytest.raises(DialogueContextError):
        await manager._load_dialogue_history("cat", 1, foreground=True)
    assert client.get.await_count == (phase == "http")


async def test_tool_revocation_during_image_preparation(make_manager):
    policy = LivePolicy(tools={"safe"})
    manager = make_manager(policy)
    manager.tool_registry.execute = AsyncMock(return_value=ToolResult(
        name="safe", call_id="id", output="PRIVATE", images=[object()],
    ))

    async def revoke(*args, **kwargs):
        policy.tools.clear()

    manager._route_tool_images.side_effect = revoke
    result = await manager._on_tool_call(ToolCall(name="safe", arguments={}))
    assert result.is_error and not result.images
    assert "PRIVATE" not in str(result.output)


async def test_pending_sync_rechecks_after_realtime_await(make_manager, monkeypatch):
    from main_logic.core import tool_calling
    policy = LivePolicy(tools={"safe"})
    manager = make_manager(policy)
    safe, _, _ = add_tools(manager)

    class Realtime:
        ws = object()
        set_tools = MagicMock()
        set_tool_call_handler = MagicMock()

        async def apply_tools_to_session(self):
            policy.tools.clear()

    monkeypatch.setattr(tool_calling, "OmniRealtimeClient", Realtime)
    active = Realtime()
    pending = SimpleNamespace(set_tools=MagicMock(), set_tool_call_handler=MagicMock())
    manager.session, manager.pending_session = active, pending
    await manager._sync_tools_to_active_session()
    active.set_tools.assert_called_once_with([safe])
    pending.set_tools.assert_called_once_with([])


@pytest.mark.parametrize("input_mode", ["audio", "text"])
async def test_real_start_filters_tool_definitions(monkeypatch, input_mode):
    from tests.unit.test_session_llm_start_paths import _make_manager
    manager = _make_manager(monkeypatch, input_mode=input_mode)
    manager._dialogue_access = RestrictedDialogueAccess(frozenset({"safe"}))
    manager.tool_registry = ToolRegistry()
    safe, _, _ = add_tools(manager)
    del manager._build_initial_prompt_parts
    manager._dialogue_context = ContextSource()
    memory = asyncio.create_task(manager._start_session_fetch_new_dialog("cat", 1))
    try:
        await manager._start_session_start_llm(
            input_mode,
            await manager._config_manager.aget_core_config(),
            await manager._config_manager.aget_model_api_config("realtime"),
            memory, 0.0,
        )
        assert manager.session.kwargs["tool_definitions"] == [safe]
    finally:
        if not memory.done():
            memory.cancel()
        await asyncio.gather(memory, return_exceptions=True)
        if manager.session is not None:
            await manager.session.close()


async def test_real_hot_swap_filters_tool_definitions(monkeypatch):
    from tests.unit.test_chat_context_reinjection import _manager
    manager, pending = _manager(monkeypatch)
    manager._dialogue_access = RestrictedDialogueAccess(frozenset({"safe"}))
    manager.tool_registry = ToolRegistry()
    safe, _, _ = add_tools(manager)
    del manager._build_initial_prompt_parts
    manager._dialogue_context = ContextSource()
    try:
        await manager._background_prepare_pending_session()
        assert manager.pending_session_warmed_up_event.is_set()
        assert manager._create_offline_vlm_client.call_args.kwargs["tool_definitions"] == [safe]
    finally:
        await pending.close()


async def test_real_handoff_filters_tool_definitions(make_manager):
    manager = make_manager(RestrictedDialogueAccess(frozenset({"safe"})), ContextSource())
    safe, _, _ = add_tools(manager)
    manager._config_manager = SimpleNamespace(
        aensure_region_resolved=AsyncMock(),
        aget_core_config=AsyncMock(return_value={"DISABLE_TTS": True}),
        aget_model_api_config=AsyncMock(return_value={"model": "test"}),
    )
    manager._register_builtin_tools = MagicMock()
    candidate = SimpleNamespace(connect=AsyncMock(), close=AsyncMock())
    manager._create_offline_vlm_client = MagicMock(return_value=candidate)
    manager._snapshot_next_session_context_messages = lambda: []
    manager._convert_cache_to_str = lambda cache: ""
    manager._bind_session_lifecycle_callbacks = MagicMock()
    built, _ = await manager._create_offline_vlm_handoff_candidate(cached_turns=[], previous_core_url=None)
    assert built is candidate
    assert manager._create_offline_vlm_client.call_args.kwargs["tool_definitions"] == [safe]
    await candidate.close()
