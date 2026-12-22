# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Unit and facade contract tests for composed lifecycle coordinators (Slice 2)."""

from __future__ import annotations

import asyncio
import functools
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx2 as httpx
import pytest
from starlette.websockets import WebSocketState

import main_logic.core as core_facade
import main_logic.core.lifecycle as lifecycle_mod
from main_logic.core.manager import LLMSessionManager
from main_logic.core.session_renewal import (
    ManagerSessionRenewalHost,
    SessionRenewalCoordinator,
    SessionRenewalHost,
)
from main_logic.core.session_start_guard import (
    ManagerSessionStartGuardHost,
    SessionStartGuardCoordinator,
    SessionStartGuardHost,
)

LifecycleMixin = lifecycle_mod.LifecycleMixin


class _FakeSignal:
    """Minimal Stage 2 signal primitive supporting generation-based waits."""

    def __init__(self) -> None:
        self.generation: int = 0
        self._event = asyncio.Event()

    def bump(self) -> None:
        self.generation += 1
        self._event.set()
        self._event = asyncio.Event()

    async def wait_change(self, seen_generation: int) -> None:
        if self.generation != seen_generation:
            return
        await self._event.wait()


class _FakeStage2Lifecycle:
    """Minimal Stage 2 lifecycle signal bundle."""

    def __init__(self) -> None:
        self.lifecycle_changed = _FakeSignal()
        self.turn_idle = _FakeSignal()
        self.start_settled_event = asyncio.Event()


class _FakeWS:
    """Minimal WebSocket test double exposing ``client_state``."""

    def __init__(self, *, connected: bool = True) -> None:
        self.client_state = (
            WebSocketState.CONNECTED if connected else WebSocketState.DISCONNECTED
        )


class _PureStartGuardHost:
    """Standalone SessionStartGuardHost with zero LLMSessionManager coupling."""

    def __init__(
        self,
        *,
        ws: Any = None,
        starting_count: int = 0,
        starting_mode: str | None = None,
        max_failures: int = 3,
        memory_port: int = 48912,
        frontend_timeout_s: float = 15.0,
    ) -> None:
        self.lanlan_name = "Mikan"
        self.ws = ws
        self.session: Any = object()
        self.active = True
        self.starting_count = starting_count
        self.starting_mode = starting_mode
        self.start_operation: Any = None
        self.current_start_request: Any = None
        self.circuit_open = False
        self.failure_count = 0
        self.max_failures = max_failures
        self.last_failure_time: Any = None
        self.memory_error_retry_after: float = 0.0
        self.memory_error_cooldown_seconds: float = 10.0
        self.memory_server_port = memory_port
        self.abandon_epoch = 0
        self.reload_generation = 0
        self.reload_pending = False
        self.voice_lease_connection_id = "lease-1"
        self.duplex_conflict = False
        self.input_cache_lock = asyncio.Lock()
        self.stage2_lifecycle: _FakeStage2Lifecycle | None = None
        self.asyncio_module: Any = asyncio
        self.frontend_timeout_s = frontend_timeout_s

        self.statuses: list[dict[str, Any]] = []
        self.failed_calls: list[dict[str, Any]] = []
        self.started_calls: list[dict[str, Any]] = []
        self.reroute_calls: list[dict[str, Any]] = []
        self.start_session_calls: list[dict[str, Any]] = []
        self.request_end_calls: list[bool] = []
        self.end_session_calls: list[tuple[bool, bool]] = []
        self.cleared_inputs = 0
        self.checked_ops = 0
        self.on_reroute: Any = None

    def get_character_name(self) -> str:
        return self.lanlan_name

    def get_websocket(self) -> Any:
        return self.ws

    def get_session(self) -> Any:
        return self.session

    def is_session_active(self) -> bool:
        return self.active

    def get_starting_session_count(self) -> int:
        return self.starting_count

    def get_starting_input_mode(self) -> Any:
        return self.starting_mode

    def get_start_operation(self) -> Any:
        return self.start_operation

    def get_current_start_request(self) -> Any:
        return self.current_start_request

    def check_start_operation(self) -> None:
        self.checked_ops += 1

    def is_circuit_open(self) -> bool:
        return self.circuit_open

    def set_circuit_open(self, value: bool) -> None:
        self.circuit_open = value

    def get_failure_count(self) -> int:
        return self.failure_count

    def set_failure_count(self, value: int) -> None:
        self.failure_count = value

    def get_max_failures(self) -> int:
        return self.max_failures

    def set_last_failure_time(self, value: Any) -> None:
        self.last_failure_time = value

    def get_memory_error_retry_after(self) -> float:
        return self.memory_error_retry_after

    def set_memory_error_retry_after(self, value: float) -> None:
        self.memory_error_retry_after = value

    def get_memory_error_cooldown_seconds(self) -> float:
        return self.memory_error_cooldown_seconds

    def get_memory_server_port(self) -> Any:
        return self.memory_server_port

    def get_user_session_abandon_epoch(self) -> int:
        return self.abandon_epoch

    def get_reload_generation(self) -> int:
        return self.reload_generation

    def is_reload_pending(self) -> bool:
        return self.reload_pending

    async def duplex_asr_conflict(self, handshake: bool | None) -> bool:
        return self.duplex_conflict

    def get_voice_lease_connection_id(self) -> str:
        return self.voice_lease_connection_id

    def get_input_cache_lock(self) -> asyncio.Lock:
        return self.input_cache_lock

    def clear_failed_start_input_state(self) -> None:
        self.cleared_inputs += 1

    def get_stage2_lifecycle(self) -> Any:
        return self.stage2_lifecycle

    def get_asyncio_module(self) -> Any:
        return self.asyncio_module

    def get_frontend_start_timeout_s(self) -> float:
        return self.frontend_timeout_s

    async def send_status(self, payload_json: str) -> None:
        self.statuses.append(json.loads(payload_json))

    async def send_session_failed(
        self,
        input_mode: str,
        *,
        request_id: Any = None,
        also_notify: Any = None,
    ) -> None:
        self.failed_calls.append(
            {
                "input_mode": input_mode,
                "request_id": request_id,
                "also_notify": also_notify,
            }
        )

    async def send_session_started(
        self,
        input_mode: str,
        *,
        request_id: Any = None,
        also_notify: Any = None,
        microphone_route_override: Any = None,
    ) -> None:
        self.started_calls.append(
            {
                "input_mode": input_mode,
                "request_id": request_id,
                "also_notify": also_notify,
                "microphone_route_override": microphone_route_override,
            }
        )

    async def rerun_route_for_deduped_start(
        self,
        input_mode: str,
        *,
        lease_connection_id: str,
        remaining_deadline_seconds: float,
        handshake_override: Any,
        resource_optimization_override: Any,
        provider_preference_override: Any,
    ) -> None:
        self.reroute_calls.append(
            {
                "input_mode": input_mode,
                "lease_connection_id": lease_connection_id,
                "remaining_deadline_seconds": remaining_deadline_seconds,
                "handshake_override": handshake_override,
                "resource_optimization_override": resource_optimization_override,
                "provider_preference_override": provider_preference_override,
            }
        )
        if callable(self.on_reroute):
            self.on_reroute()

    def request_end_session(self, *, by_server: bool = False) -> Any:
        self.request_end_calls.append(by_server)

    async def end_session(
        self,
        *,
        by_server: bool = False,
        reset_starting_count: bool = True,
    ) -> Any:
        self.end_session_calls.append((by_server, reset_starting_count))

    async def start_session(
        self,
        websocket: Any,
        new: bool,
        input_mode: str,
        *,
        user_initiated: bool,
        _allow_cross_mode_restart: bool,
        request_id: Any,
        handshake_override: Any,
        resource_optimization_override: Any,
        provider_preference_override: Any,
        _deadline: Any,
    ) -> Any:
        self.start_session_calls.append(
            {
                "websocket": websocket,
                "new": new,
                "input_mode": input_mode,
                "user_initiated": user_initiated,
                "_allow_cross_mode_restart": _allow_cross_mode_restart,
                "request_id": request_id,
                "_deadline": _deadline,
            }
        )


class _PureRenewalHost:
    """Standalone SessionRenewalHost with zero LLMSessionManager coupling."""

    def __init__(self) -> None:
        self.lanlan_name = "Mikan"
        self.session: Any = object()
        self.active = True
        self.hot_swap_imminent = False
        self.preparing = False
        self.bg_task: Any = None
        self.final_swap_task: Any = None
        self.warmed_event: asyncio.Event | None = None
        self.final_prime_event: asyncio.Event | None = None
        self.pending_session: Any = None
        self.close_tasks: set[asyncio.Task[Any]] = set()
        self.proactive_screenshot_id: str | None = "shot-1"
        self.open_ai_turn = False
        self.session_start_time: Any = 123.0
        self.can_release = True
        self.stage2_lifecycle: _FakeStage2Lifecycle | None = None
        self.queue_items: list[dict[str, Any]] = []
        self.sync_queue: Any = SimpleNamespace(
            turn_end_version=0,
            put=self._queue_put,
        )
        self.user_language_explicit = False
        self.user_language: str | None = None
        self.render_language: str | None = None
        self.boundary_id: str | None = None
        self.memory_flush_wait_s = 0.05
        self.hot_swap_timeout_s = 12.0

        self.events: list[str] = []
        self.closed_sessions: list[Any] = []
        self.auto_ack_flush: bool | None = True
        self.close_gate: asyncio.Event | None = None
        self.on_swap: Any = None
        self.on_prepare: Any = None

    def _queue_put(self, item: dict[str, Any]) -> None:
        self.queue_items.append(item)
        if item.get("data") == "memory flush" and self.auto_ack_flush is not None:
            item["_memory_flush_done"].set_result(self.auto_ack_flush)

    def get_character_name(self) -> str:
        return self.lanlan_name

    def get_session(self) -> Any:
        return self.session

    def is_session_active(self) -> bool:
        return self.active

    def is_hot_swap_imminent(self) -> bool:
        return self.hot_swap_imminent

    def set_hot_swap_imminent(self, value: bool) -> None:
        self.hot_swap_imminent = value

    def is_preparing_new_session(self) -> bool:
        return self.preparing

    def set_preparing_new_session(self, value: bool) -> None:
        self.preparing = value

    def reset_preparation_metadata(self) -> None:
        self.preparing = False
        self.boundary_id = None
        self.events.append("reset_meta")

    def clear_preparation_main_cache(self) -> None:
        self.events.append("clear_cache")

    def begin_extra_preparation_metadata(self) -> asyncio.Event:
        self.preparing = True
        self.boundary_id = None
        self.warmed_event = asyncio.Event()
        self.events.append("begin_extra_prep")
        return self.warmed_event

    def get_background_preparation_task(self) -> Any:
        return self.bg_task

    def set_background_preparation_task(self, task: Any) -> None:
        self.bg_task = task

    def get_final_swap_task(self) -> Any:
        return self.final_swap_task

    def set_final_swap_task(self, task: Any) -> None:
        self.final_swap_task = task

    def clear_preparation_events_and_tts(self) -> None:
        self.warmed_event = None
        self.final_prime_event = None
        self.events.append("clear_events_tts")

    def get_pending_session_warmed_up_event(self) -> Any:
        return self.warmed_event

    def set_pending_session_final_prime_complete_event(self, event: Any) -> None:
        self.final_prime_event = event

    def pop_pending_session(self) -> Any:
        sess, self.pending_session = self.pending_session, None
        return sess

    def get_pending_session_close_tasks(self) -> set[asyncio.Task[Any]]:
        return self.close_tasks

    def clear_proactive_screenshot_request_id(self) -> None:
        self.proactive_screenshot_id = None
        self.events.append("clear_shot")

    def has_open_ai_turn_for_flush(self) -> bool:
        return self.open_ai_turn

    def flush_ai_turn_text_to_tracker(self) -> None:
        self.open_ai_turn = False
        self.events.append("flush_ai_turn")

    def clear_session_start_time(self) -> None:
        self.session_start_time = None
        self.events.append("clear_start_time")

    def clear_turn_wrap_up_state(self) -> None:
        self.events.append("clear_wrap_up")

    async def reset_session_state_force(self) -> None:
        self.events.append("reset_sm_force")

    def reset_focus_and_emotion(self) -> None:
        self.events.append("reset_focus_emotion")

    def can_release_proactive(self) -> bool:
        return self.can_release

    def get_stage2_lifecycle(self) -> Any:
        return self.stage2_lifecycle

    def get_sync_message_queue(self) -> Any:
        return self.sync_queue

    def session_end_message(self) -> dict[str, Any]:
        return {"type": "system", "data": "session end"}

    def is_user_language_explicit(self) -> bool:
        return self.user_language_explicit

    def get_user_language(self) -> Any:
        return self.user_language

    def get_conversation_render_language(self) -> Any:
        return self.render_language

    def get_memory_summary_boundary_id(self) -> Any:
        return self.boundary_id

    def get_memory_flush_wait_s(self) -> float:
        return self.memory_flush_wait_s

    def get_hot_swap_new_dialog_timeout_s(self) -> float:
        return self.hot_swap_timeout_s

    async def close_owned_session(self, session: Any) -> None:
        if self.close_gate is not None:
            await self.close_gate.wait()
        self.closed_sessions.append(session)

    async def background_prepare_pending_session(self) -> None:
        self.events.append("bg_prepare")
        if callable(self.on_prepare):
            await self.on_prepare()
        elif self.warmed_event is not None:
            self.warmed_event.set()

    async def perform_final_swap_sequence(self) -> None:
        self.events.append("final_swap")
        if callable(self.on_swap):
            await self.on_swap()
        else:
            self.session = object()
            self.hot_swap_imminent = False


# ---------------------------------------------------------------------------
# Facade exports & collaborator wiring
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_core_facade_exports_lifecycle_collaborator_symbols() -> None:
    assert core_facade.SessionStartGuardCoordinator is SessionStartGuardCoordinator
    assert core_facade.SessionStartGuardHost is SessionStartGuardHost
    assert core_facade.ManagerSessionStartGuardHost is ManagerSessionStartGuardHost
    assert core_facade.SessionRenewalCoordinator is SessionRenewalCoordinator
    assert core_facade.SessionRenewalHost is SessionRenewalHost
    assert core_facade.ManagerSessionRenewalHost is ManagerSessionRenewalHost


@pytest.mark.unit
def test_lifecycle_mixin_lazy_inits_collaborators_for_bare_and_namespace_hosts() -> None:
    bare = object.__new__(LifecycleMixin)
    bare._starting_session_count = 1
    bare._starting_input_mode = "audio"

    guard = bare.session_start_guard_coordinator
    assert isinstance(guard, SessionStartGuardCoordinator)
    assert bare.session_start_guard_coordinator is guard
    assert bare.is_starting is True
    assert bare.starting_input_mode == "audio"

    renewal = bare.session_renewal_coordinator
    assert isinstance(renewal, SessionRenewalCoordinator)
    assert bare.session_renewal_coordinator is renewal

    ns = SimpleNamespace(
        _starting_session_count=0,
        _starting_input_mode="text",
        _session_start_circuit_open=True,
        session_start_failure_count=2,
        session_start_last_failure_time="t",
        _memory_error_retry_after=99.0,
    )
    LifecycleMixin.reset_session_start_circuit(ns)
    assert isinstance(ns._session_start_guard, SessionStartGuardCoordinator)
    assert ns._session_start_circuit_open is False
    assert ns.session_start_failure_count == 0
    assert ns.session_start_last_failure_time is None
    assert ns._memory_error_retry_after == 0


# ---------------------------------------------------------------------------
# SessionStartGuardCoordinator standalone tests
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_start_guard_properties_and_reset_circuit() -> None:
    host = _PureStartGuardHost(starting_count=0, starting_mode="audio")
    coord = SessionStartGuardCoordinator(host)

    assert coord.is_starting is False
    assert coord.starting_input_mode is None

    host.starting_count = 2
    assert coord.is_starting is True
    assert coord.starting_input_mode == "audio"

    host.circuit_open = True
    host.failure_count = 3
    host.last_failure_time = "now"
    host.memory_error_retry_after = 1234.0
    coord.reset_circuit()

    assert host.circuit_open is False
    assert host.failure_count == 0
    assert host.last_failure_time is None
    assert host.memory_error_retry_after == 0


@pytest.mark.unit
@pytest.mark.asyncio
async def test_start_guard_handle_exception_classifies_errors_and_trips_circuit() -> None:
    # 1. Memory server error does not increment consecutive failure counter.
    mem_host = _PureStartGuardHost()
    mem_coord = SessionStartGuardCoordinator(mem_host)
    await mem_coord.handle_start_exception(
        ConnectionError("Memory Server unreachable"),
        "text",
        0.0,
        request_id="req-mem",
    )
    assert mem_host.failure_count == 0
    assert mem_host.memory_error_retry_after > 0
    assert [s["code"] for s in mem_host.statuses] == ["MEMORY_SERVER_NOT_RUNNING"]
    assert mem_host.end_session_calls == [(True, False)]
    assert mem_host.cleared_inputs == 1

    # 2. Active start request defers cleanup to request_end_session.
    req_host = _PureStartGuardHost(max_failures=2)
    req_host.failure_count = 1
    req_host.current_start_request = object()
    req_coord = SessionStartGuardCoordinator(req_host)
    await req_coord.handle_start_exception(
        RuntimeError("401 unauthorized"),
        "text",
        0.0,
        request_id="req-401",
    )
    assert req_host.circuit_open is True
    assert req_host.failure_count == 2
    assert [s["code"] for s in req_host.statuses] == [
        "SESSION_START_CRITICAL",
        "API_KEY_REJECTED",
    ]
    assert req_host.request_end_calls == [True]
    assert req_host.end_session_calls == []
    assert req_host.cleared_inputs == 0

    # 3. Remaining classifications.
    cases = [
        (TimeoutError(), "CONNECTION_TIMEOUT"),
        (RuntimeError("WinError 10061 on 48912"), "MEMORY_SERVER_CRASHED"),
        (RuntimeError("WinError 10061 on 9999"), "CONNECTION_REFUSED"),
        (RuntimeError("HTTP 429 rate limit"), "API_RATE_LIMIT_SESSION"),
        (RuntimeError("HTTP 503 unavailable"), "UPSTREAM_SERVER_BUSY"),
        (RuntimeError("All connection attempts failed"), "LLM_CONNECTION_FAILED"),
        (RuntimeError("unexpected disconnect"), "CONNECTION_CLOSED_ABNORMAL"),
    ]
    for exc, expected_code in cases:
        host = _PureStartGuardHost(max_failures=5)
        coord = SessionStartGuardCoordinator(host)
        await coord.handle_start_exception(exc, "text", 0.0)
        assert [s["code"] for s in host.statuses] == [
            "SESSION_START_FAILED",
            expected_code,
        ]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_start_guard_inflight_same_mode_dedup_and_lease_move() -> None:
    ws = _FakeWS(connected=True)
    host = _PureStartGuardHost(ws=ws, starting_count=1, starting_mode="audio")
    host.stage2_lifecycle = _FakeStage2Lifecycle()
    coord = SessionStartGuardCoordinator(host)

    # Fast path when no start is in flight returns False immediately.
    idle_host = _PureStartGuardHost(ws=ws, starting_count=0)
    assert (
        await SessionStartGuardCoordinator(idle_host).handle_inflight(
            ws,
            False,
            "audio",
            user_initiated=True,
            _allow_cross_mode_restart=True,
            request_id="req-0",
            handshake_override=None,
            resource_optimization_override=None,
            provider_preference_override=None,
        )
        is False
    )

    # Simulate lease moving to another window during route re-decision.
    def _move_lease() -> None:
        host.voice_lease_connection_id = "lease-2"

    host.on_reroute = _move_lease

    async def _settle() -> None:
        await asyncio.sleep(0.02)
        host.starting_count = 0
        host.stage2_lifecycle.lifecycle_changed.bump()

    settler = asyncio.create_task(_settle())
    handled = await coord.handle_inflight(
        ws,
        False,
        "audio",
        user_initiated=True,
        _allow_cross_mode_restart=True,
        request_id="req-dup",
        handshake_override="hs",
        resource_optimization_override="ro",
        provider_preference_override="pp",
    )
    await settler

    assert handled is True
    assert len(host.reroute_calls) == 1
    assert host.reroute_calls[0]["lease_connection_id"] == "lease-1"
    assert host.started_calls == [
        {
            "input_mode": "audio",
            "request_id": "req-dup",
            "also_notify": ws,
            "microphone_route_override": "blocked",
        }
    ]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_start_guard_cross_mode_respects_facade_late_bound_wait_constant(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Patching main_logic.core.CROSS_MODE_RESTART_WAIT_SECONDS reaches SessionStartGuardCoordinator."""
    monkeypatch.setattr("main_logic.core.CROSS_MODE_RESTART_WAIT_SECONDS", 0.05)

    ws = _FakeWS(connected=True)
    host = _PureStartGuardHost(ws=ws, starting_count=1, starting_mode="text")
    host.stage2_lifecycle = _FakeStage2Lifecycle()
    coord = SessionStartGuardCoordinator(host)

    loop = asyncio.get_running_loop()
    t0 = loop.time()
    handled = await coord.handle_inflight(
        ws,
        False,
        "audio",
        user_initiated=True,
        _allow_cross_mode_restart=True,
        request_id="req-cross",
        handshake_override=None,
        resource_optimization_override=None,
        provider_preference_override=None,
    )
    elapsed = loop.time() - t0

    assert handled is True
    assert elapsed < 1.0
    assert host.start_session_calls == []


@pytest.mark.unit
@pytest.mark.asyncio
async def test_start_guard_cross_mode_restarts_after_settlement_and_honors_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ws = _FakeWS(connected=True)
    stage2 = _FakeStage2Lifecycle()
    seen_reset: list[str] = []
    started_modes: list[str] = []

    class _BareLifecycle(LifecycleMixin):
        def __init__(self) -> None:
            self.lanlan_name = "Neko"
            self.websocket = ws
            self.session = object()
            self.is_active = True
            self._starting_session_count = 1
            self._starting_input_mode = "text"
            self._session_start_circuit_open = True
            self.session_start_failure_count = 3
            self.session_start_last_failure_time = "old"
            self._memory_error_retry_after = 50.0
            self._user_session_abandon_epoch = 0
            self._reload_pending = False
            self._reload_generation = 0

        def _ensure_stage2_state(self) -> Any:
            return SimpleNamespace(lifecycle=stage2)

        async def start_session(self, _ws, _new, mode, **kwargs) -> None:
            started_modes.append(mode)
            assert kwargs["_allow_cross_mode_restart"] is False

    mgr = _BareLifecycle()
    orig_reset = LifecycleMixin.reset_session_start_circuit

    @functools.wraps(orig_reset)
    def _wrapped_reset(self: Any) -> None:
        seen_reset.append("wrapped")
        orig_reset(self)

    monkeypatch.setattr(LifecycleMixin, "reset_session_start_circuit", _wrapped_reset)

    async def _settle() -> None:
        await asyncio.sleep(0.02)
        mgr._starting_session_count = 0
        stage2.start_settled_event.set()

    settler = asyncio.create_task(_settle())
    handled = await mgr._start_session_handle_inflight(
        ws,
        False,
        "audio",
        user_initiated=True,
        _allow_cross_mode_restart=True,
        request_id="req-wrap",
        handshake_override=None,
        resource_optimization_override=None,
        provider_preference_override=None,
    )
    await settler

    assert handled is True
    assert seen_reset == ["wrapped"]
    assert mgr._session_start_circuit_open is False
    assert started_modes == ["audio"]


# ---------------------------------------------------------------------------
# SessionRenewalCoordinator standalone tests
# ---------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.asyncio
async def test_renewal_reset_preparation_state_self_reference_and_cache_guard() -> None:
    host = _PureRenewalHost()
    coord = SessionRenewalCoordinator(host)

    bg_cancelled = asyncio.Event()

    async def _bg() -> None:
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            bg_cancelled.set()
            # Simulate a concurrent trigger setting preparing=True during await.
            host.preparing = True
            raise

    host.bg_task = asyncio.create_task(_bg())
    await asyncio.sleep(0)

    # Run reset_preparation_state from INSIDE final_swap_task without from_final_swap=True.
    async def _inside_swap() -> None:
        await coord.reset_preparation_state(clear_main_cache=True, from_final_swap=False)

    swap_task = asyncio.create_task(_inside_swap())
    host.final_swap_task = swap_task
    await swap_task

    assert not swap_task.cancelled()
    assert bg_cancelled.is_set()
    assert host.bg_task is None
    # Self-reference guard kept final_swap_task untouched while running inside it.
    assert host.final_swap_task is swap_task
    # clear_main_cache did not clobber host.preparing back to False after await.
    assert host.preparing is True
    assert "clear_cache" in host.events


@pytest.mark.unit
@pytest.mark.asyncio
async def test_renewal_cleanup_pending_session_shields_close_from_caller_cancel() -> None:
    host = _PureRenewalHost()
    host.close_gate = asyncio.Event()
    pending = object()
    host.pending_session = pending
    coord = SessionRenewalCoordinator(host)

    caller = asyncio.create_task(coord.cleanup_pending_session_resources())
    await asyncio.sleep(0.01)
    assert host.pending_session is None
    assert len(host.close_tasks) == 1

    caller.cancel()
    with pytest.raises(asyncio.CancelledError):
        await caller

    # Detached close task stays alive after caller cancellation and finishes cleanly.
    assert len(host.close_tasks) == 1
    host.close_gate.set()
    await asyncio.gather(*list(host.close_tasks))
    assert host.closed_sessions == [pending]
    assert host.close_tasks == set()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_renewal_init_status_drop_and_full_renew_flow() -> None:
    host = _PureRenewalHost()
    host.open_ai_turn = True
    host.pending_session = object()
    coord = SessionRenewalCoordinator(host)

    await coord.init_renew_status()
    assert host.proactive_screenshot_id is None
    assert host.open_ai_turn is False
    assert host.session_start_time is None
    assert host.hot_swap_imminent is False
    assert "flush_ai_turn" in host.events
    assert "reset_sm_force" in host.events
    assert "reset_focus_emotion" in host.events

    # drop_renewal_preparation refuses while a swap is imminent.
    host.hot_swap_imminent = True
    assert await coord.drop_renewal_preparation() is False
    host.hot_swap_imminent = False

    # Full renew_session_now path succeeds on pure host.
    old_session = host.session
    assert await coord.renew_session_now(wait_seconds=2.0) is True
    assert host.session is not old_session
    assert "bg_prepare" in host.events
    assert "final_swap" in host.events


@pytest.mark.unit
@pytest.mark.asyncio
async def test_renewal_new_dialog_kwargs_boundary_and_memory_barrier() -> None:
    host = _PureRenewalHost()
    host.user_language_explicit = True
    host.user_language = "zh-TW"
    host.boundary_id = "b-42"
    coord = SessionRenewalCoordinator(host)

    fg = coord.new_dialog_request_kwargs(foreground=True)
    assert fg == {"timeout": 5.0, "params": {"language": "zh-TW"}}

    bg = coord.new_dialog_request_kwargs(foreground=False)
    assert bg == {
        "timeout": 12.0,
        "params": {"language": "zh-TW", "wait_summary": "true", "until": "b-42"},
    }

    req = httpx.Request("GET", "http://127.0.0.1:48912/new_dialog/Mikan")
    resp_match = httpx.Response(
        410,
        json={"error_code": "summary_boundary_lost", "boundary_id": "b-42"},
        request=req,
    )
    resp_other = httpx.Response(
        410,
        json={"error_code": "summary_boundary_lost", "boundary_id": "b-99"},
        request=req,
    )
    assert SessionRenewalCoordinator.summary_boundary_lost(resp_match, "b-42") is True
    assert SessionRenewalCoordinator.summary_boundary_lost(resp_other, "b-42") is False
    assert SessionRenewalCoordinator.summary_boundary_lost(resp_match, None) is False

    # Memory settlement barrier runs async fallback on timeout.
    fallback_ran = []

    async def _cb() -> None:
        fallback_ran.append("ran")

    completion = coord.queue_session_end_memory_barrier(_cb)
    await coord.wait_for_session_end_memory_barrier(completion, _cb, timeout_seconds=0.1)
    assert fallback_ran == ["ran"]
    # Late exception on timed-out future is consumed without unhandled warning.
    completion.set_exception(RuntimeError("late failure"))


@pytest.mark.unit
@pytest.mark.asyncio
async def test_lifecycle_mixin_respects_scoped_module_memory_flush_wait_patch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Patching main_logic.core.lifecycle._MEMORY_FLUSH_WAIT_S reaches SessionRenewalCoordinator."""
    monkeypatch.setattr("main_logic.core.lifecycle._MEMORY_FLUSH_WAIT_S", 0.03)
    ns = SimpleNamespace(
        lanlan_name="Neko",
        sync_message_queue=SimpleNamespace(put=lambda _item: None),
    )
    loop = asyncio.get_running_loop()
    t0 = loop.time()
    drained = await LifecycleMixin._wait_queued_memory_writes(ns, "Neko")
    elapsed = loop.time() - t0
    assert drained is False
    assert elapsed < 0.5


# ---------------------------------------------------------------------------
# Structural & late-binding contract tests
# ---------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.parametrize(
    "collaborator_stem",
    ["session_start_guard", "session_renewal"],
)
def test_lifecycle_collaborators_registered_and_guarded_in_core_contracts(
    tmp_path: Path,
    collaborator_stem: str,
) -> None:
    """scripts/check_core_contracts.py guards both collaborators for CORE_PATCH_ROUTING."""
    repo_root = Path(__file__).resolve().parents[2]
    spec = importlib.util.spec_from_file_location(
        f"check_core_contracts_{collaborator_stem}_test",
        repo_root / "scripts" / "check_core_contracts.py",
    )
    assert spec and spec.loader
    checker = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(checker)

    assert collaborator_stem in checker.OWNER_SUBMODULES
    assert collaborator_stem in checker.SESSION_COLLABORATOR_OWNER_SUBMODULES

    # Synthetic negative check: a snapshot from-import of a facade-patched symbol
    # in the collaborator must be caught by CORE_PATCH_ROUTING.
    core_dir = tmp_path / "main_logic" / "core"
    tests_dir = tmp_path / "tests"
    core_dir.mkdir(parents=True)
    tests_dir.mkdir(parents=True)
    (core_dir / "__init__.py").write_text(
        '"""facade."""\n'
        "from main_logic.other import patched_helper\n"
        "from .manager import LLMSessionManager\n",
        encoding="utf-8",
    )
    (core_dir / "manager.py").write_text(
        '"""manager."""\n'
        "import asyncio\n"
        "from .probe import ProbeMixin\n"
        "class LLMSessionManager(ProbeMixin):\n"
        '    """m."""\n'
        "    def __init__(self):\n"
        "        self.lock = asyncio.Lock()\n",
        encoding="utf-8",
    )
    (core_dir / "probe.py").write_text(
        '"""probe."""\n'
        "class ProbeMixin:\n"
        '    """p."""\n'
        "    async def touch(self):\n"
        "        async with self.lock:\n"
        "            return 1\n",
        encoding="utf-8",
    )
    (core_dir / f"{collaborator_stem}.py").write_text(
        '"""bad collaborator."""\n'
        "from main_logic.other import patched_helper\n",
        encoding="utf-8",
    )
    (tests_dir / "test_patch.py").write_text(
        "def test_p(monkeypatch):\n"
        "    monkeypatch.setattr('main_logic.core.patched_helper', lambda: 1)\n",
        encoding="utf-8",
    )

    violations = [
        v
        for v in checker.run(tmp_path)
        if v.path == core_dir / f"{collaborator_stem}.py"
        and v.code == "CORE_PATCH_ROUTING"
    ]
    assert violations, f"Expected CORE_PATCH_ROUTING violation for {collaborator_stem}.py"


@pytest.mark.unit
def test_manager_init_wires_lifecycle_coordinators() -> None:
    """LLMSessionManager.__init__ eagerly initializes both lifecycle coordinators."""
    import ast

    manager_path = Path(__file__).resolve().parents[2] / "main_logic" / "core" / "manager.py"
    tree = ast.parse(manager_path.read_bytes())
    init_fn = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name == "__init__"
    )
    assigned = set()
    for node in ast.walk(init_fn):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if (
                    isinstance(target, ast.Attribute)
                    and isinstance(target.value, ast.Name)
                    and target.value.id == "self"
                ):
                    assigned.add(target.attr)
    assert "_session_start_guard" in assigned
    assert "_session_renewal" in assigned
    assert issubclass(LLMSessionManager, LifecycleMixin)
