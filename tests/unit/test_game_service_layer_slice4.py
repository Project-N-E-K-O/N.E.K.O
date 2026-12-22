"""Contracts for the runtime services and their existing router adapters."""

from __future__ import annotations

import asyncio
import inspect
import logging
from collections import OrderedDict
from types import SimpleNamespace
from typing import get_type_hints
from unittest.mock import AsyncMock, Mock

import pytest

from main_routers.game_router import _runtime_chat, _runtime_external, runtime
from main_routers.game_router import archive as archive_host
from main_routers.game_router import pregame as pregame_host
from main_routers.game_router import route_lifecycle as lifecycle_host
from services.game.runtime import (
    archive,
    chat,
    external,
    lifecycle,
    maintenance,
    organizer,
    passive_guard,
    pregame,
    protocol,
    startup,
    termination,
)
from tests.fake_clock import patch_module_clock
from tests.unit.game_route_test_helpers import gr_patch_all

pytestmark = pytest.mark.unit


def test_runtime_exports_remain_shared_and_annotations_resolve():
    assert runtime._game_route_end_tombstones is _runtime_chat._game_route_end_tombstones
    assert runtime._badminton_chat_rate_windows is _runtime_chat._badminton_chat_rate_windows
    assert runtime._game_route_states is lifecycle_host._game_route_states
    assert runtime._public_route_state is protocol._public_route_state
    assert runtime._normalize_quick_lines is protocol._normalize_quick_lines
    assert pregame_host._SOCCER_MOODS is pregame._SOCCER_MOODS
    assert lifecycle_host._clear_route_activity_flags is lifecycle._clear_route_activity_flags
    assert archive_host._archive_time_iso is archive._archive_time_iso

    for module in (
        _runtime_chat,
        _runtime_external,
        archive_host,
        pregame_host,
        lifecycle_host,
        archive,
        chat,
        external,
        lifecycle,
        maintenance,
        organizer,
        passive_guard,
        pregame,
        protocol,
        startup,
        termination,
    ):
        for obj in vars(module).values():
            if (inspect.isclass(obj) or inspect.isfunction(obj)) and obj.__module__ == module.__name__:
                get_type_hints(obj)


def test_patch_helper_follows_shared_imports_but_keeps_distinct_service_implementations(monkeypatch):
    original_impl = chat._run_game_chat
    fake_model = AsyncMock()
    gr_patch_all(monkeypatch, "_run_game_chat", fake_model)
    assert runtime._run_game_chat is _runtime_chat._run_game_chat is fake_model
    assert chat._run_game_chat is original_impl

    public = Mock(return_value={"sentinel": True})
    gr_patch_all(monkeypatch, "_public_route_state", public)
    assert termination._public_route_state is public
    error = runtime._sdk_route_instance_error(None, {"sdk_route_instance_id": "new"})
    assert error["state"] == {"sentinel": True}
    public.assert_called_once_with(None)


def test_runtime_scoped_clock_controls_both_rate_and_tombstone_expiration(monkeypatch):
    now = 100.0
    patch_module_clock(monkeypatch, runtime, monotonic=lambda: now)
    monkeypatch.setattr(runtime, "_game_route_end_tombstones", OrderedDict())
    monkeypatch.setattr(runtime, "_badminton_chat_rate_windows", OrderedDict())
    monkeypatch.setattr(runtime, "_BADMINTON_CHAT_RATE_MAX", 1)
    monkeypatch.setattr(runtime, "_BADMINTON_CHAT_RATE_WINDOW_SECONDS", 3.0)
    monkeypatch.setattr(runtime, "_GAME_ROUTE_END_TOMBSTONE_TTL_SECONDS", 5.0)
    runtime._remember_game_route_end_before_start("Lan", "badminton", "s1", "old")
    assert runtime._check_badminton_chat_rate("Lan", "s1")
    assert not runtime._check_badminton_chat_rate("Lan", "s1")

    now += 4.0
    assert runtime._check_badminton_chat_rate("Lan", "s1")
    assert not runtime._consume_game_route_end_before_start("Lan", "badminton", "s1", "new")
    now += 1.0
    assert not runtime._consume_game_route_end_before_start("Lan", "badminton", "s1", "old")
    assert not runtime._game_route_end_tombstones


def test_archive_tail_source_is_lazy_and_host_supplied(monkeypatch):
    source = Mock(return_value="test-only-replayed-message")
    monkeypatch.setattr(archive_host, "_tail_source", source)
    assert archive_host._game_dialog_item_to_memory_message({"type": "user"}) is None
    source.assert_not_called()
    replay = archive_host._game_dialog_item_to_memory_message({"type": "user", "text": "example"})
    assert replay["metadata"] == {"source": "test-only-replayed-message"}
    source.assert_called_once_with()


def test_scheduling_without_a_running_loop_never_constructs_an_orphan_coroutine():
    task = Mock(side_effect=AssertionError("a coroutine without an event loop would be lost"))
    state = {
        "game_route_active": True,
        "game_dialog_log": [{"id": str(i)} for i in range(organizer._GAME_CONTEXT_ORGANIZE_TRIGGER_COUNT)],
    }
    assert organizer._should_schedule_game_context_organizer(state)
    organizer._maybe_schedule_game_context_organizer(state, run_task_fn=task)
    task.assert_not_called()
    assert not state["game_context_organizer"]["running"]
    assert "_game_context_organizer_task" not in state


@pytest.mark.asyncio
async def test_startup_does_not_open_an_inbox_if_the_admitted_lease_already_ended():
    from tests.unit.game_route_test_helpers import TakeoverManagerDouble
    from utils.takeover_lease import TakeoverKind, TakeoverLeaseRegistry, bind_session_manager_takeover_lease

    lease = TakeoverLeaseRegistry().acquire("Lan", TakeoverKind.GAME, owner_id="s1")
    assert lease.release()
    state = {"game_route_active": True, lifecycle._TAKEOVER_LEASE_KEY: lease}
    manager = TakeoverManagerDouble()
    close = Mock()
    unexpected = Mock(side_effect=AssertionError("already released by the lease hook"))
    assert not await startup.start_takeover(
        state, manager, game_type="watch-together", dispatcher=AsyncMock(),
        bind_lease=bind_session_manager_takeover_lease, deactivate=termination._deactivate_unstarted_route,
        release_lease=unexpected, release_takeover=unexpected, new_inbox=unexpected,
        close_inbox=close, start_watch_speech=unexpected, log=Mock(),
    )
    assert state["exit_reason"] == "lease_terminated" and not state["game_route_active"]
    assert lifecycle._TAKEOVER_TOKEN_KEY not in state and lifecycle._TAKEOVER_LEASE_KEY not in state
    assert manager.takeover_owner() is None
    close.assert_called_once_with(state, manager, handoff=False)


@pytest.mark.asyncio
async def test_sweep_rechecks_heartbeat_under_both_locks_and_preserves_slow_deadline(monkeypatch):
    outer = asyncio.Lock()
    inner = asyncio.Lock()
    sweep_lease = Mock()
    monkeypatch.setattr(
        maintenance,
        "get_takeover_lease_registry",
        lambda: SimpleNamespace(sweep_expired=sweep_lease),
    )
    state = {"game_type": "demo", "lanlan_name": "Lan", "game_route_active": True}
    finalize = AsyncMock()
    close = AsyncMock()
    drop = AsyncMock()
    snapshots = []

    def heartbeat_expired(captured, time):
        assert captured is state
        snapshots.append((time, outer.locked(), inner.locked()))
        return time == 100.0

    routes = termination.RouteTransitions(
        states={("Lan", "demo"): state},
        route_lock=lambda *_: inner,
        supersede_lock=lambda _: outer,
        finalize=finalize,
    )
    deadline = await maintenance.sweep_expired_sessions(
        now=100.0,
        next_session_cleanup_at=101.0,
        routes=routes,
        log=logging.getLogger(__name__),
        close_session_fn=close,
        clock=lambda: 100.5,
        session_timeout_seconds=50,
        sweep_interval_seconds=30,
        sessions={"stale": {"last_activity": 0.0}},
        parse_key_fn=lambda _: ("Lan", "demo", "s1"),
        drop_expired_fn=drop,
        heartbeat_expired_fn=heartbeat_expired,
        liveness_fn=lambda _: 0.0,
        timeout_fn=lambda _: 50.0,
    )
    assert snapshots == [(100.0, False, False), (100.5, True, True)]
    assert deadline == 101.0
    sweep_lease.assert_called_once_with()
    finalize.assert_not_awaited()
    drop.assert_not_awaited()
    close.assert_not_awaited()
    assert not outer.locked() and not inner.locked()


@pytest.mark.asyncio
async def test_model_errors_do_not_copy_provider_payloads_to_game_logs(monkeypatch):
    raw = "sensitive provider response"
    log = Mock()
    debug = Mock()
    stream = AsyncMock(side_effect=RuntimeError(raw))
    entry = {
        "lanlan_name": "Lan",
        "session": SimpleNamespace(stream_text=stream),
        "lock": asyncio.Lock(),
        "reply_chunks": [],
        "user_language_full": "en",
    }
    key = runtime._game_session_key("Lan", "demo", "s1")
    monkeypatch.setattr(runtime, "logger", log)
    monkeypatch.setattr(runtime, "_append_game_session_debug_log", debug)
    monkeypatch.setattr(runtime, "_find_game_route_state_for_session", lambda *_: None)
    monkeypatch.setattr(runtime, "_get_or_create_session", AsyncMock(return_value=entry))
    monkeypatch.setattr(runtime, "_game_sessions", {key: entry})
    monkeypatch.setattr(runtime, "_refresh_game_session_instructions", AsyncMock())
    monkeypatch.setattr(runtime, "_reset_game_session_text_history_for_turn", Mock())
    result = await runtime._run_game_chat("demo", "s1", {"kind": "turn"}, character_name="Lan")

    stream.assert_awaited_once()
    assert result["error"]
    assert debug.call_args.kwargs["details"]["error_type"] == "RuntimeError"
    assert raw not in repr(debug.mock_calls)
    assert raw not in repr(log.mock_calls)
