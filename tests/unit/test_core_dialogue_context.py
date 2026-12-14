"""Bootstrap-source isolation, not proof that platform sessions are safe yet.

Use real Core bootstrap methods with fake external services. Per-turn recall,
tool authorization and memory-write routing are explicitly outside this seam.
"""
import asyncio
import traceback
from queue import Queue
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, call

import httpx
import pytest

from main_logic.core import LLMSessionManager
from main_logic.core import lifecycle, manager as manager_module, notify
from main_logic.dialogue_context import DialogueContextError
from tests.unit.session_handoff_harness import MemoryConfig
from utils import internal_http_client

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


class ContextSource:
    def __init__(self, prompt="SCOPED_PERSONA|", history="SCOPED_HISTORY"):
        self.build_initial_prompt = AsyncMock(return_value=prompt)
        self.load_history = AsyncMock(return_value=history)

    def __bool__(self):
        # Selection must use is not None, not truthiness.
        return False


@pytest.fixture
def make_manager(monkeypatch):
    from main_logic import public_knowledge
    # Constructor tool registration probes an unrelated service in the background.
    # Keep bootstrap tests offline without disabling the actual prompt/history paths.
    monkeypatch.setattr(public_knowledge, "schedule_availability_refresh", lambda *a, **k: None)
    config = MemoryConfig()
    monkeypatch.setattr(manager_module, "get_config_manager", lambda: config)

    def create(source=None):
        manager = LLMSessionManager(
            Queue(), "cat", "desktop persona", dialogue_context=source,
        )
        manager._flush_memory_writes = AsyncMock()
        return manager

    return create


@pytest.fixture
def forbid_desktop(monkeypatch):
    # No imports of private-memory stores are necessary; abort at the first
    # desktop prompt builder / HTTP factory if a selected-source path leaks.
    from config.prompts import character_dialogue
    accesses = []

    def fail_http():
        accesses.append("".join(traceback.format_stack(limit=7)))
        raise AssertionError("desktop memory must not be read")

    http = MagicMock(side_effect=fail_http)
    prompt = MagicMock(side_effect=AssertionError("desktop prompt must not be built"))
    monkeypatch.setattr(internal_http_client, "get_internal_http_client", http)
    monkeypatch.setattr(character_dialogue, "build_character_dialogue_prompt", prompt)
    yield http, prompt
    assert not accesses, "".join(accesses)
    http.assert_not_called()
    prompt.assert_not_called()


async def test_selected_source_owns_prompt_and_history_without_desktop_flush(make_manager, forbid_desktop):
    source = ContextSource()
    manager = make_manager(source)
    assert await manager._build_initial_prompt() == "SCOPED_PERSONA|"
    assert await manager._start_session_fetch_new_dialog("cat", 1) == "SCOPED_HISTORY"
    assert await manager._load_dialogue_history("cat", 1, foreground=False) == "SCOPED_HISTORY"
    source.build_initial_prompt.assert_awaited_once()
    assert source.load_history.await_args_list == [
        call(foreground=True), call(foreground=False),
    ]
    manager._flush_memory_writes.assert_not_awaited()
    assert manager.sync_message_queue.empty()


@pytest.mark.parametrize("operation", ["prompt", "foreground", "background"])
@pytest.mark.parametrize("failure", ["exception", "invalid", "cancel"])
async def test_selected_source_failure_does_not_fall_back(
    make_manager, forbid_desktop, operation, failure,
):
    source = ContextSource()
    loader = source.build_initial_prompt if operation == "prompt" else source.load_history
    if failure == "exception":
        loader.side_effect = RuntimeError("PRIVATE_SOURCE_CREDENTIAL")
    elif failure == "invalid":
        loader.return_value = {"private": "PRIVATE_SOURCE_CREDENTIAL"}
    else:
        loader.side_effect = asyncio.CancelledError()
    manager = make_manager(source)
    expected = asyncio.CancelledError if failure == "cancel" else DialogueContextError
    with pytest.raises(expected) as exc:
        if operation == "prompt":
            await manager._build_initial_prompt()
        else:
            await manager._load_dialogue_history("cat", 1, foreground=operation == "foreground")
    rendered = "".join(traceback.format_exception(exc.type, exc.value, exc.tb))
    assert "PRIVATE_SOURCE_CREDENTIAL" not in rendered
    manager._flush_memory_writes.assert_not_awaited()


@pytest.mark.parametrize("operation", ["prompt", "foreground", "background"])
async def test_selected_source_timeout_cancels_read_without_fallback(
    make_manager, forbid_desktop, monkeypatch, operation,
):
    monkeypatch.setattr(notify, "DIALOGUE_CONTEXT_LOAD_TIMEOUT_S", 0.01)
    monkeypatch.setattr(lifecycle, "DIALOGUE_CONTEXT_LOAD_TIMEOUT_S", 0.01)
    monkeypatch.setattr(lifecycle, "_HOT_SWAP_NEW_DIALOG_TIMEOUT_S", 0.01)
    cancelled = asyncio.Event()

    async def wait_forever(**kwargs):
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    source = ContextSource()
    source.build_initial_prompt.side_effect = wait_forever
    source.load_history.side_effect = wait_forever
    manager = make_manager(source)
    with pytest.raises(DialogueContextError):
        async with asyncio.timeout(1):
            if operation == "prompt":
                await manager._build_initial_prompt()
            else:
                await manager._load_dialogue_history("cat", 1, foreground=operation == "foreground")
    assert cancelled.is_set()


@pytest.mark.parametrize("prompt", ["", "   ", None])
async def test_empty_initial_prompt_is_not_a_valid_source(make_manager, forbid_desktop, prompt):
    with pytest.raises(DialogueContextError):
        await make_manager(ContextSource(prompt=prompt))._build_initial_prompt()


async def test_empty_history_stays_empty_and_sources_are_reread(make_manager, forbid_desktop):
    source = ContextSource(history="")
    manager = make_manager(source)
    assert await manager._start_session_fetch_new_dialog("cat", 1) == ""
    source.load_history.side_effect = PermissionError("revoked")
    with pytest.raises(DialogueContextError):
        await manager._load_dialogue_history("cat", 1, foreground=False)
    assert source.load_history.await_count == 2


async def test_separate_managers_do_not_share_context(make_manager, forbid_desktop):
    left = make_manager(ContextSource(prompt="LEFT|", history="LEFT_HISTORY"))
    right = make_manager(ContextSource(prompt="RIGHT|", history="RIGHT_HISTORY"))
    assert await asyncio.gather(left._build_initial_prompt(), right._build_initial_prompt()) == ["LEFT|", "RIGHT|"]
    assert await asyncio.gather(
        left._start_session_fetch_new_dialog("cat", 1),
        right._start_session_fetch_new_dialog("cat", 1),
    ) == ["LEFT_HISTORY", "RIGHT_HISTORY"]


@pytest.mark.parametrize("foreground", [True, False])
@pytest.mark.parametrize("explicit,render,expected", [
    (True, None, {"language": "zh-TW"}),
    (False, "ja", {"render_language": "ja"}),
    (False, None, {}),
])
async def test_desktop_keeps_locale_timeout_and_flush_order(
    make_manager, monkeypatch, foreground, explicit, render, expected,
):
    manager = make_manager()
    manager._user_language_explicit = explicit
    manager.user_language = "zh-TW"
    manager._conversation_render_language = render
    manager._memory_summary_boundary_id = "boundary"
    events = []

    async def flush(*args):
        events.append("flush")

    async def get(*args, **kwargs):
        events.append("get")
        return SimpleNamespace(is_success=True, text="DESKTOP_HISTORY")

    client = SimpleNamespace(get=AsyncMock(side_effect=get))
    monkeypatch.setattr(internal_http_client, "get_internal_http_client", lambda: client)
    manager._flush_memory_writes.side_effect = flush
    assert await manager._load_dialogue_history("cat", 48912, foreground=foreground) == "DESKTOP_HISTORY"
    params = dict(expected)
    if foreground:
        params["preempt_summary"] = "true"
    else:
        params.update(wait_summary="true", until="boundary")
    kwargs = {"timeout": 5.0 if foreground else lifecycle._HOT_SWAP_NEW_DIALOG_TIMEOUT_S}
    if params:
        kwargs["params"] = params
    client.get.assert_awaited_once_with("http://127.0.0.1:48912/new_dialog/cat", **kwargs)
    assert events == (["flush", "get"] if foreground else ["get"])


@pytest.mark.parametrize("foreground", [True, False])
@pytest.mark.parametrize("failure", ["connect", "timeout", "status"])
async def test_desktop_memory_failures_still_abort_bootstrap(make_manager, monkeypatch, foreground, failure):
    client = SimpleNamespace(get=AsyncMock())
    if failure == "status":
        client.get.return_value = SimpleNamespace(is_success=False, status_code=503, text="unavailable")
    else:
        error = httpx.ConnectError if failure == "connect" else httpx.ReadTimeout
        client.get.side_effect = error("unavailable")
    monkeypatch.setattr(internal_http_client, "get_internal_http_client", lambda: client)
    with pytest.raises(ConnectionError):
        await make_manager()._load_dialogue_history("cat", 48912, foreground=foreground)


@pytest.mark.parametrize("input_mode", ["audio", "text"])
async def test_real_session_creation_uses_selected_context(monkeypatch, forbid_desktop, input_mode):
    from tests.unit.test_session_llm_start_paths import _make_manager
    manager = _make_manager(monkeypatch, input_mode=input_mode)
    del manager._build_initial_prompt_parts  # Exercise the real Core implementation.
    manager._dialogue_context = ContextSource()
    memory = asyncio.create_task(manager._start_session_fetch_new_dialog("cat", 1))
    try:
        await manager._start_session_start_llm(
            input_mode,
            await manager._config_manager.aget_core_config(),
            await manager._config_manager.aget_model_api_config("realtime"),
            memory, 0.0,
        )
        assert manager.session.connected_with[0].startswith("SCOPED_PERSONA|SCOPED_HISTORY")
    finally:
        if not memory.done():
            memory.cancel()
        await asyncio.gather(memory, return_exceptions=True)
        if manager.session is not None:
            await manager.session.close()


@pytest.mark.parametrize("revoked", [False, True])
async def test_real_hot_swap_uses_source_and_closes_candidate_on_revocation(
    monkeypatch, forbid_desktop, revoked, caplog,
):
    from tests.unit.test_chat_context_reinjection import _manager
    manager, pending = _manager(monkeypatch)
    active = manager.session
    del manager._build_initial_prompt_parts
    source = ContextSource()
    manager._dialogue_context = source
    if revoked:
        source.load_history.side_effect = PermissionError("PRIVATE_REVOKED_HISTORY")
    try:
        await manager._background_prepare_pending_session()
        source.load_history.assert_awaited_once_with(foreground=False)
        assert manager.session is active
        assert "PRIVATE_REVOKED_HISTORY" not in caplog.text
        if revoked:
            assert pending.closed
            assert not manager.pending_session_warmed_up_event.is_set()
            assert not pending._conversation_history
        else:
            assert manager.pending_session_warmed_up_event.is_set()
            assert pending._conversation_history[0].content.startswith("SCOPED_PERSONA|SCOPED_HISTORY")
    finally:
        await pending.close()


@pytest.mark.parametrize("revoked", [False, True])
async def test_real_handoff_candidate_uses_selected_context(make_manager, forbid_desktop, revoked):
    source = ContextSource()
    if revoked:
        source.load_history.side_effect = PermissionError("revoked")
    manager = make_manager(source)
    manager._config_manager = SimpleNamespace(
        aensure_region_resolved=AsyncMock(),
        aget_core_config=AsyncMock(return_value={"DISABLE_TTS": True}),
        aget_model_api_config=AsyncMock(return_value={"model": "test"}),
    )
    manager._register_builtin_tools = MagicMock()
    manager.tool_registry = SimpleNamespace(all=lambda: [])
    candidate = SimpleNamespace(connect=AsyncMock(), close=AsyncMock())
    manager._create_offline_vlm_client = MagicMock(return_value=candidate)
    manager._snapshot_next_session_context_messages = lambda: []
    manager._convert_cache_to_str = lambda cache: ""
    manager._bind_session_lifecycle_callbacks = MagicMock()
    if revoked:
        with pytest.raises(DialogueContextError):
            await manager._create_offline_vlm_handoff_candidate(cached_turns=[], previous_core_url=None)
        candidate.close.assert_awaited_once()
        candidate.connect.assert_not_awaited()
    else:
        built, count = await manager._create_offline_vlm_handoff_candidate(cached_turns=[], previous_core_url=None)
        assert built is candidate
        assert count == 0
        candidate.connect.assert_awaited_once_with("SCOPED_PERSONA|SCOPED_HISTORY", native_audio=False)


@pytest.mark.parametrize("operation", ["prompt", "history"])
async def test_incomplete_selected_source_never_falls_back(make_manager, forbid_desktop, operation):
    manager = make_manager(object())
    with pytest.raises(DialogueContextError):
        if operation == "prompt":
            await manager._build_initial_prompt()
        else:
            await manager._start_session_fetch_new_dialog("cat", 1)


async def test_scoped_prompt_parts_preserve_upstream_cache_boundary(make_manager, forbid_desktop):
    manager = make_manager(ContextSource())
    parts = await manager._build_initial_prompt_parts()
    assert parts.head == "SCOPED_PERSONA|" and parts.volatile == ""
    prompt = manager._compose_session_prompt(parts, "SCOPED_HISTORY", "|CURRENT_TURN")
    assert prompt == "SCOPED_PERSONA|SCOPED_HISTORY|CURRENT_TURN"
    assert prompt.static_prefix_len == len(parts.head)
