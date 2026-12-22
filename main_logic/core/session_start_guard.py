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
"""Composed session-start admission, collision, and circuit-breaker coordinator.

Owns startup failure classification and circuit-breaker state transitions,
in-flight startup collision handling (same-mode deduplication and cross-mode
restart waiting), and startup state queries outside ``LLMSessionManager``'s
monolithic lifecycle mixin. Host dependencies are injected explicitly through
:class:`SessionStartGuardHost`.
"""

from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime
from typing import Any, Awaitable, Callable, Protocol

from main_logic import core as _core_facade
from main_logic.provider_failure_signals import classify_provider_failure_text, extract_safety_violation_error_code
from main_logic.session_state import set_manager_session_ready

from ._shared import FRONTEND_START_SESSION_TIMEOUT_SECONDS, logger
from .session_records import discard_buffered_inputs


def duplicate_response_deadline(deadline: float, request_id: Any) -> float:
    """Leave time to deliver a request-scoped reply before frontend cleanup."""
    return deadline - (0.25 if request_id is not None else 0)


class SessionStartGuardHost(Protocol):
    """Explicit host dependencies required by :class:`SessionStartGuardCoordinator`."""

    def get_character_name(self) -> str:
        """Return the character name for diagnostics."""

    def get_websocket(self) -> Any:
        """Return the manager's currently attached display-plane WebSocket."""

    def get_session(self) -> Any:
        """Return the currently active LLM session object, if any."""

    def is_session_active(self) -> bool:
        """Return True when the session is marked active."""

    def get_starting_session_count(self) -> int:
        """Return the current number of in-flight ``start_session`` executions."""

    def get_starting_input_mode(self) -> Any:
        """Return the input mode currently being started."""

    def get_start_operation(self) -> Any:
        """Return the active start-operation tracking record, if any."""

    def get_current_start_request(self) -> Any:
        """Return the current context-bound start request, if any."""

    def check_start_operation(self) -> None:
        """Verify the current start operation has not been retired."""

    def is_circuit_open(self) -> bool:
        """Return whether the startup failure circuit breaker is open."""

    def set_circuit_open(self, value: bool) -> None:
        """Update the startup failure circuit-breaker flag."""

    def get_failure_count(self) -> int:
        """Return the consecutive session-start failure count."""

    def set_failure_count(self, value: int) -> None:
        """Update the consecutive session-start failure count."""

    def get_max_failures(self) -> int:
        """Return the consecutive failure threshold that trips the breaker."""

    def set_last_failure_time(self, value: Any) -> None:
        """Record the timestamp of the most recent start failure (or None)."""

    def get_memory_error_retry_after(self) -> float:
        """Return the Memory Server cooldown deadline timestamp."""

    def set_memory_error_retry_after(self, value: float) -> None:
        """Set the Memory Server cooldown deadline timestamp."""

    def get_memory_error_cooldown_seconds(self) -> float:
        """Return the Memory Server cooldown duration in seconds."""

    def get_memory_server_port(self) -> Any:
        """Return the configured Memory Server port."""

    def get_user_session_abandon_epoch(self) -> int:
        """Return the monotonic user-abandonment epoch counter."""

    def get_reload_generation(self) -> int:
        """Return the page-reload generation counter."""

    def is_reload_pending(self) -> bool:
        """Return True when a page reload is currently pending."""

    async def duplex_asr_conflict(self, handshake: bool | None) -> bool:
        """Check a duplicate that did not pass through socket admission."""

    def get_voice_lease_connection_id(self) -> str:
        """Return the active microphone lease connection identifier."""

    def get_input_cache_lock(self) -> asyncio.Lock:
        """Return the lock protecting ``pending_input_data``."""

    def clear_failed_start_input_state(self) -> None:
        """Mark session unready and drop pending inputs/context appends."""

    def get_stage2_lifecycle(self) -> Any:
        """Return the Stage 2 lifecycle signal container, or None."""

    def get_asyncio_module(self) -> Any:
        """Return the asyncio module view (supports scoped clock monkeypatches)."""

    def get_frontend_start_timeout_s(self) -> float:
        """Return the frontend start-session timeout in seconds."""

    async def send_status(self, payload_json: str) -> None:
        """Push a structured status JSON payload to the frontend."""

    async def send_session_failed(
        self,
        input_mode: str,
        *,
        request_id: Any = None,
        also_notify: Any = None,
    ) -> None:
        """Deliver a terminal ``session_failed`` notification."""

    async def send_session_started(
        self,
        input_mode: str,
        *,
        request_id: Any = None,
        also_notify: Any = None,
        microphone_route_override: Any = None,
    ) -> None:
        """Deliver a ``session_started`` acknowledgment."""

    async def rerun_route_for_deduped_start(
        self,
        input_mode: str,
        *,
        lease_connection_id: str,
        remaining_deadline_seconds: float,
        handshake_override: Any,
        resource_optimization_override: Any,
        provider_preference_override: Any,
    ) -> bool | None:
        """Re-evaluate microphone routing before acking a deduplicated start."""

    def request_end_session(self, *, by_server: bool = False) -> Any:
        """Schedule asynchronous session retirement."""

    async def end_session(
        self,
        *,
        by_server: bool = False,
        reset_starting_count: bool = True,
    ) -> Any:
        """Await session teardown."""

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
        """Invoke ``start_session`` for a cross-mode restart reentry."""


class ManagerSessionStartGuardHost:
    """Adapter bridging an ``LLMSessionManager`` or ``LifecycleMixin`` host."""

    def __init__(
        self,
        manager: Any,
        *,
        default_owner_cls: type[Any] | None = None,
        get_asyncio_module: Callable[[], Any] | None = None,
        get_frontend_start_timeout_s: Callable[[], float] | None = None,
        get_stage2_lifecycle: Callable[[], Any] | None = None,
    ) -> None:
        self._manager = manager
        self._default_owner_cls = default_owner_cls
        self._get_asyncio_module = get_asyncio_module or (lambda: asyncio)
        self._get_frontend_start_timeout_s = get_frontend_start_timeout_s or (
            lambda: float(FRONTEND_START_SESSION_TIMEOUT_SECONDS)
        )
        self._get_stage2_lifecycle = get_stage2_lifecycle

    def _is_default_delegate_fn(self, method_name: str, fn: Any) -> bool:
        if self._default_owner_cls is None:
            return False
        owner_attr = getattr(self._default_owner_cls, method_name, None)
        unwrapped = getattr(fn, "__func__", fn)
        expected_qualname = f"{self._default_owner_cls.__qualname__}.{method_name}"
        return (
            unwrapped is owner_attr
            and getattr(unwrapped, "__module__", None) == self._default_owner_cls.__module__
            and getattr(unwrapped, "__qualname__", None) == expected_qualname
            and not hasattr(unwrapped, "__wrapped__")
        )

    def resolve_override(self, method_name: str) -> Callable[..., Any] | None:
        """Return an instance- or subclass-overridden method on the manager, if present."""
        mgr = self._manager
        mgr_dict = getattr(mgr, "__dict__", None)
        if isinstance(mgr_dict, dict) and method_name in mgr_dict:
            candidate = mgr_dict[method_name]
            if callable(candidate) and not self._is_default_delegate_fn(method_name, candidate):
                return candidate
        if self._default_owner_cls is not None:
            cls_attr = getattr(type(mgr), method_name, None)
            if cls_attr is not None and not self._is_default_delegate_fn(method_name, cls_attr):
                bound = getattr(mgr, method_name, None)
                if callable(bound):
                    return bound
        return None

    def get_character_name(self) -> str:
        """Return the manager's character name."""
        return str(getattr(self._manager, "lanlan_name", "") or "")

    def get_websocket(self) -> Any:
        """Return the manager's current display-plane WebSocket."""
        return getattr(self._manager, "websocket", None)

    def get_session(self) -> Any:
        """Return the manager's current session object."""
        return getattr(self._manager, "session", None)

    def is_session_active(self) -> bool:
        """Return True when the manager reports an active session."""
        return bool(getattr(self._manager, "is_active", False))

    def get_starting_session_count(self) -> int:
        """Return the manager's in-flight startup counter."""
        return int(getattr(self._manager, "_starting_session_count", 0))

    def get_starting_input_mode(self) -> Any:
        """Return the manager's in-flight startup input mode."""
        return getattr(self._manager, "_starting_input_mode", None)

    def get_start_operation(self) -> Any:
        """Return the manager's active start operation record."""
        return getattr(self._manager, "_start_operation", None)

    def get_current_start_request(self) -> Any:
        """Return the active context-bound start request via the manager."""
        return self._manager._current_start_request()

    def check_start_operation(self) -> None:
        """Invoke the manager's start-operation validity fence."""
        self._manager._check_start_operation()

    def is_circuit_open(self) -> bool:
        """Return whether the manager's start circuit breaker is open."""
        return bool(getattr(self._manager, "_session_start_circuit_open", False))

    def set_circuit_open(self, value: bool) -> None:
        """Set the manager's start circuit-breaker flag."""
        self._manager._session_start_circuit_open = bool(value)

    def get_failure_count(self) -> int:
        """Return the manager's consecutive start failure counter."""
        return int(getattr(self._manager, "session_start_failure_count", 0))

    def set_failure_count(self, value: int) -> None:
        """Set the manager's consecutive start failure counter."""
        self._manager.session_start_failure_count = int(value)

    def get_max_failures(self) -> int:
        """Return the manager's consecutive start failure threshold."""
        return int(getattr(self._manager, "session_start_max_failures", 3))

    def set_last_failure_time(self, value: Any) -> None:
        """Record the manager's last start failure timestamp."""
        self._manager.session_start_last_failure_time = value

    def get_memory_error_retry_after(self) -> float:
        """Return the manager's Memory Server retry deadline."""
        return getattr(self._manager, "_memory_error_retry_after", 0)

    def set_memory_error_retry_after(self, value: float) -> None:
        """Set the manager's Memory Server retry deadline."""
        self._manager._memory_error_retry_after = value

    def get_memory_error_cooldown_seconds(self) -> float:
        """Return the manager's Memory Server cooldown interval."""
        return getattr(self._manager, "_memory_error_cooldown_seconds", 10)

    def get_memory_server_port(self) -> Any:
        """Return the manager's Memory Server port."""
        return getattr(self._manager, "memory_server_port", None)

    def get_user_session_abandon_epoch(self) -> int:
        """Return the manager's user-abandonment epoch."""
        return int(getattr(self._manager, "_user_session_abandon_epoch", 0))

    def get_reload_generation(self) -> int:
        """Return the manager's page-reload generation counter."""
        return int(getattr(self._manager, "_reload_generation", 0))

    def is_reload_pending(self) -> bool:
        """Return whether a page reload is pending on the manager."""
        return bool(getattr(self._manager, "_reload_pending", False))

    async def duplex_asr_conflict(self, handshake: bool | None) -> bool:
        from .asr_pipeline import duplex_asr_conflict

        return await duplex_asr_conflict(self._manager, handshake)

    def get_voice_lease_connection_id(self) -> str:
        """Return the manager's current voice lease connection id."""
        return getattr(self._manager, "_voice_lease_connection_id", "")

    def get_input_cache_lock(self) -> asyncio.Lock:
        """Return the manager's input cache lock."""
        return self._manager.input_cache_lock

    def clear_failed_start_input_state(self) -> None:
        """Reset readiness and clear buffered inputs/context appends after start failure."""
        set_manager_session_ready(self._manager, False)
        discard_buffered_inputs(self._manager.pending_input_data)
        self._manager._clear_pending_context_appends()

    def get_stage2_lifecycle(self) -> Any:
        """Return the Stage 2 lifecycle signal container for the manager."""
        if self._get_stage2_lifecycle is not None:
            return self._get_stage2_lifecycle()
        ensure = getattr(self._manager, "_ensure_stage2_state", None)
        if callable(ensure):
            return ensure().lifecycle
        return None

    def get_asyncio_module(self) -> Any:
        """Return the injected asyncio module view."""
        return self._get_asyncio_module()

    def get_frontend_start_timeout_s(self) -> float:
        """Return the injected frontend start-session timeout in seconds."""
        return float(self._get_frontend_start_timeout_s())

    async def send_status(self, payload_json: str) -> None:
        """Forward a status JSON payload through ``manager.send_status``."""
        await self._manager.send_status(payload_json)

    async def send_session_failed(
        self,
        input_mode: str,
        *,
        request_id: Any = None,
        also_notify: Any = None,
    ) -> None:
        """Forward ``session_failed`` through ``manager.send_session_failed``."""
        await self._manager.send_session_failed(
            input_mode,
            request_id=request_id,
            also_notify=also_notify,
        )

    async def send_session_started(
        self,
        input_mode: str,
        *,
        request_id: Any = None,
        also_notify: Any = None,
        microphone_route_override: Any = None,
    ) -> None:
        """Forward ``session_started`` through ``manager.send_session_started``."""
        await self._manager.send_session_started(
            input_mode,
            request_id=request_id,
            also_notify=also_notify,
            microphone_route_override=microphone_route_override,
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
    ) -> bool | None:
        """Forward route re-decision through ``manager._rerun_route_for_deduped_start``."""
        return await self._manager._rerun_route_for_deduped_start(
            input_mode,
            lease_connection_id=lease_connection_id,
            remaining_deadline_seconds=remaining_deadline_seconds,
            handshake_override=handshake_override,
            resource_optimization_override=resource_optimization_override,
            provider_preference_override=provider_preference_override,
        )

    def request_end_session(self, *, by_server: bool = False) -> Any:
        """Schedule session retirement through ``manager.request_end_session``."""
        return self._manager.request_end_session(by_server=by_server)

    async def end_session(
        self,
        *,
        by_server: bool = False,
        reset_starting_count: bool = True,
    ) -> Any:
        """Await session teardown through ``manager.end_session``."""
        return await self._manager.end_session(
            by_server=by_server,
            reset_starting_count=reset_starting_count,
        )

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
        """Invoke ``manager.start_session`` for a cross-mode restart reentry."""
        return await self._manager.start_session(
            websocket,
            new,
            input_mode,
            user_initiated=user_initiated,
            _allow_cross_mode_restart=_allow_cross_mode_restart,
            request_id=request_id,
            handshake_override=handshake_override,
            resource_optimization_override=resource_optimization_override,
            provider_preference_override=provider_preference_override,
            _deadline=_deadline,
        )


class SessionStartGuardCoordinator:
    """Explicit collaborator owning session-start collision, failure, and circuit-breaker guards."""

    def __init__(self, host: SessionStartGuardHost) -> None:
        self._host = host

    def _resolve_host_override(self, method_name: str) -> Callable[..., Any] | None:
        resolver = getattr(self._host, "resolve_override", None)
        if callable(resolver):
            return resolver(method_name)
        return None

    def _call_reset_circuit(self) -> None:
        override = self._resolve_host_override("reset_session_start_circuit")
        if override is not None:
            override()
            return
        self.reset_circuit()

    @property
    def is_starting(self) -> bool:
        """Return True while a ``start_session`` call is in flight."""
        return self._host.get_starting_session_count() > 0

    @property
    def starting_input_mode(self) -> Any:
        """Return the mode of the in-flight startup, or None when idle."""
        if self._host.get_starting_session_count() <= 0:
            return None
        return self._host.get_starting_input_mode()

    def reset_circuit(self) -> None:
        """Clear the startup circuit breaker, failure counter, and memory cooldown."""
        failure_count = self._host.get_failure_count()
        if (
            self._host.is_circuit_open()
            or failure_count
            or self._host.get_memory_error_retry_after()
        ):
            logger.info(f"🔄 重置 session 启动熔断 (之前失败 {failure_count} 次)")
        self._host.set_circuit_open(False)
        self._host.set_failure_count(0)
        self._host.set_last_failure_time(None)
        self._host.set_memory_error_retry_after(0)

    async def handle_start_exception(
        self,
        e: BaseException,
        input_mode: str,
        diag_start: float,
        *,
        request_id: Any = None,
        also_notify: Any = None,
    ) -> None:
        """Unified handling of session start failure: log, emit status/session_failed, and clean up."""
        failure_count = self._host.get_failure_count() + 1
        self._host.set_failure_count(failure_count)
        self._host.set_last_failure_time(datetime.now())
        logger.error(
            f"[语音会话诊断] start_session 失败 (总耗时: {time.time() - diag_start:.2f}秒): {e}"
        )
        # Telemetry: count audio-mode startup failures only; best-effort instrumentation
        # must never block failure cleanup.
        if input_mode == "audio":
            try:
                from utils.instrument import counter as _instr_counter

                _instr_counter("voice_setup_failed", reason=type(e).__name__[:32])
            except Exception:
                pass  # Telemetry is best-effort; ignore errors.
        error_str = str(e) or (
            "Session startup timed out" if isinstance(e, TimeoutError) else ""
        )

        is_memory_server_error = isinstance(e, ConnectionError) and any(
            kw in error_str.lower() for kw in ["memory server", "记忆服务"]
        )

        if is_memory_server_error:
            logger.error(f"🧠 {error_str}")
            await self._host.send_status(json.dumps({"code": "MEMORY_SERVER_NOT_RUNNING"}))
            self._host.check_start_operation()
            # Exclude Memory Server errors from consecutive failure counts.
            self._host.set_failure_count(self._host.get_failure_count() - 1)
            self._host.set_memory_error_retry_after(
                time.time() + self._host.get_memory_error_cooldown_seconds()
            )
        else:
            failure_count = self._host.get_failure_count()
            error_message = f"Error starting session: {e}"
            logger.exception(f"💥 {error_message} (失败次数: {failure_count})")

            if failure_count >= self._host.get_max_failures():
                # Emit CRITICAL + status only when the circuit just trips.
                if not self._host.is_circuit_open():
                    self._host.set_circuit_open(True)
                    critical_message = (
                        f"⛔ Session启动连续失败{failure_count}次，已停止自动重试。"
                        "请检查网络连接和API配置，然后刷新页面重试。"
                    )
                    logger.critical(critical_message)
                    await self._host.send_status(
                        json.dumps(
                            {
                                "code": "SESSION_START_CRITICAL",
                                "details": {"count": failure_count},
                            }
                        )
                    )
                    self._host.check_start_operation()
            else:
                await self._host.send_status(
                    json.dumps(
                        {
                            "code": "SESSION_START_FAILED",
                            "details": {"error": error_str, "count": failure_count},
                        }
                    )
                )
                self._host.check_start_operation()

            memory_server_port = self._host.get_memory_server_port()
            if isinstance(e, TimeoutError):
                await self._host.send_status(
                    json.dumps(
                        {"code": "CONNECTION_TIMEOUT", "details": {"error": error_str}}
                    )
                )
                self._host.check_start_operation()
            elif "WinError 10061" in error_str or "WinError 10054" in error_str:
                if str(memory_server_port) in error_str or "48912" in error_str:
                    await self._host.send_status(
                        json.dumps(
                            {
                                "code": "MEMORY_SERVER_CRASHED",
                                "details": {"port": memory_server_port},
                            }
                        )
                    )
                    self._host.check_start_operation()
                else:
                    await self._host.send_status(json.dumps({"code": "CONNECTION_REFUSED"}))
                    self._host.check_start_operation()
            elif (
                "401" in error_str
                or "unauthorized" in error_str.lower()
                or "authentication" in error_str.lower()
                or "incorrect api key" in error_str.lower()
                or "invalid_api_key" in error_str.lower()
                or ("invalid" in error_str.lower() and "key" in error_str.lower())
            ):
                await self._host.send_status(json.dumps({"code": "API_KEY_REJECTED"}))
                self._host.check_start_operation()
            elif "429" in error_str:
                await self._host.send_status(json.dumps({"code": "API_RATE_LIMIT_SESSION"}))
                self._host.check_start_operation()
            elif "HTTP 503" in error_str:
                await self._host.send_status(json.dumps({"code": "UPSTREAM_SERVER_BUSY"}))
                self._host.check_start_operation()
            elif classify_provider_failure_text(error_str) == "API_POLICY_VIOLATION":
                safety_code = extract_safety_violation_error_code(error_str)
                policy_payload: dict[str, Any] = {"code": "API_POLICY_VIOLATION"}
                if safety_code:
                    policy_payload["details"] = {"finish_reason": safety_code}
                await self._host.send_status(json.dumps(policy_payload))
                self._host.check_start_operation()
            elif classify_provider_failure_text(error_str) == "API_QUOTA_TIME":
                # Kept after 429 so "429 ... quota exceeded" stays a rate limit.
                await self._host.send_status(json.dumps({"code": "API_QUOTA_TIME"}))
                self._host.check_start_operation()
            elif "All connection attempts failed" in error_str:
                await self._host.send_status(json.dumps({"code": "LLM_CONNECTION_FAILED"}))
                self._host.check_start_operation()
            else:
                await self._host.send_status(
                    json.dumps(
                        {
                            "code": "CONNECTION_CLOSED_ABNORMAL",
                            "details": {"error": error_str},
                        }
                    )
                )
                self._host.check_start_operation()

        await self.reject_start(input_mode, request_id=request_id, also_notify=also_notify)

    async def reject_start(self, input_mode: str, *, request_id: Any, also_notify: Any) -> None:
        """Notify and retire this start without changing the failure counters."""
        # Send before cleanup, which clears the websocket reference.
        await self._host.send_session_failed(
            input_mode,
            request_id=request_id,
            also_notify=also_notify,
        )
        self._host.check_start_operation()
        if self._host.get_current_start_request() is not None:
            # Retirement owns the input clear, producers, and physical close.
            self._host.request_end_session(by_server=True)
            return
        # reset_starting_count=False preserves the caller's finally guard ownership.
        self._host.check_start_operation()
        await self._host.end_session(by_server=True, reset_starting_count=False)
        self._host.check_start_operation()
        # Explicitly clear this failed start's buffered input while count > 0.
        async with self._host.get_input_cache_lock():
            self._host.check_start_operation()
            self._host.clear_failed_start_input_state()

    async def acknowledge_duplicate(
        self,
        websocket: Any,
        input_mode: str,
        *,
        inflight_operation: Any,
        request_id: Any,
        handshake_override: Any,
        resource_optimization_override: Any,
        provider_preference_override: Any,
        deadline: float,
        check_request: Callable[[], Awaitable[bool]] | None = None,
        duplex_prechecked: bool = False,
        on_handoff_ready: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        """Reply for the pinned start, even if it settled during admission.

        A duplicate can only join the original session. It must never launch a
        replacement. A deferred socket request owns its cancellation and any
        rejection of a retired connection, including after the routing await.
        """
        aio = self._host.get_asyncio_module()

        def inflight_is_current() -> bool:
            return inflight_operation is None or (
                inflight_operation.valid
                and self._host.get_start_operation() is inflight_operation
            )

        async def fail_deduped_request() -> None:
            if request_id is not None:
                await self._host.send_session_failed(
                    input_mode,
                    request_id=request_id,
                    also_notify=websocket,
                )

        _lease_at_request = self._host.get_voice_lease_connection_id()
        response_deadline = duplicate_response_deadline(deadline, request_id)
        loop = aio.get_running_loop()
        lifecycle = self._host.get_stage2_lifecycle()
        lifecycle_signal = lifecycle.lifecycle_changed if lifecycle is not None else None
        if (
            self._host.get_starting_session_count() > 0
            and inflight_is_current()
            and loop.time() < response_deadline
        ):
            try:
                async with aio.timeout_at(response_deadline):
                    while (
                        self._host.get_starting_session_count() > 0
                        and inflight_is_current()
                    ):
                        if lifecycle_signal is not None:
                            gen = lifecycle_signal.generation
                            if (
                                self._host.get_starting_session_count() <= 0
                                or not inflight_is_current()
                            ):
                                break
                            await lifecycle_signal.wait_change(gen)
                        else:
                            await aio.sleep(0.05)
            except TimeoutError:
                pass  # Dedup polling wait timed out; proceed to verify state.
        if check_request is not None and not await check_request():
            return
        if not inflight_is_current():
            await fail_deduped_request()
            return
        if (
            self._host.get_starting_session_count() == 0
            and self._host.get_session()
            and self._host.is_session_active()
        ):
            # Socket admission resolves this before handing over the mic.
            # Direct callers also need the slot and persisted setting, not
            # just the explicit handshake. Never apply the read to a successor.
            session = self._host.get_session()
            if (
                input_mode == "audio" and not duplex_prechecked
                and getattr(session, "_is_gemini_duplex", False) is True
            ):
                from .asr_pipeline import reject_duplicate_voice_start

                conflict = await self._host.duplex_asr_conflict(handshake_override)
                if (
                    not inflight_is_current()
                    or self._host.get_session() is not session
                    or not self._host.is_session_active()
                ):
                    await fail_deduped_request()
                    return
                if conflict:
                    await reject_duplicate_voice_start(websocket, request_id, incompatible=True)
                    return
            # The socket verified the installed native route before changing
            # recorders. Do not make a second settings decision after transfer.
            routed = None
            if not duplex_prechecked:
                routed = await self._host.rerun_route_for_deduped_start(
                    input_mode,
                    lease_connection_id=_lease_at_request,
                    remaining_deadline_seconds=(
                        deadline - aio.get_running_loop().time()
                    ),
                    handshake_override=handshake_override,
                    resource_optimization_override=resource_optimization_override,
                    provider_preference_override=provider_preference_override,
                )
            if check_request is not None and not await check_request():
                return
            if routed is False or not inflight_is_current():
                await fail_deduped_request()
                return
            _lease_now = self._host.get_voice_lease_connection_id()
            _lease_moved = bool(_lease_now) and _lease_now != _lease_at_request
            if on_handoff_ready is not None and not _lease_moved:
                # Only the joining window needs this response. A broadcast
                # could settle the original recorder's own UI a second time.
                await on_handoff_ready()
                return
            await self._host.send_session_started(
                input_mode,
                request_id=request_id,
                also_notify=websocket,
                microphone_route_override="blocked" if _lease_moved else None,
            )
        else:
            await fail_deduped_request()

    async def handle_inflight(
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
        deadline: Any = None,
        start_reload_generation: Any = None,
    ) -> bool:
        """Handle a start request that collides with an in-flight ``start_session``.

        Returns True when the collision was fully handled here (same-mode dedup
        ack, cross-mode restart, or drop) and the caller must return without
        starting anything; False when no start is in flight.

        NOTE: the no-collision fast path stays await-free so the caller's
        guard check -> increment sequence remains atomic on the event loop.
        """
        if self._host.get_starting_session_count() <= 0:
            return False
        aio = self._host.get_asyncio_module()
        deadline = deadline or (
            aio.get_running_loop().time() + self._host.get_frontend_start_timeout_s()
        )
        if (self._host.get_starting_input_mode() or input_mode) == input_mode:
            logger.warning(
                "⚠️ Session正在启动中，等 in-flight 启动落定后给本请求补发 session_started"
            )
            await self.acknowledge_duplicate(
                websocket, input_mode,
                inflight_operation=self._host.get_start_operation(),
                request_id=request_id,
                handshake_override=handshake_override,
                resource_optimization_override=resource_optimization_override,
                provider_preference_override=provider_preference_override,
                deadline=deadline,
            )
        elif user_initiated and _allow_cross_mode_restart:
            logger.warning(
                "⚠️ Session正在启动中（跨模式），等 in-flight 落定后改起 %s 会话",
                input_mode,
            )
            _abandon_epoch = self._host.get_user_session_abandon_epoch()
            _expected_reload_gen = (
                self._host.get_reload_generation()
                if start_reload_generation is None
                else start_reload_generation
            )
            loop = aio.get_running_loop()
            _wait_start = loop.time()
            # Late-binding facade read: tests patch main_logic.core.CROSS_MODE_RESTART_WAIT_SECONDS.
            effective_deadline = min(
                deadline,
                _wait_start + _core_facade.CROSS_MODE_RESTART_WAIT_SECONDS,
            )
            if self._host.get_starting_session_count() > 0 and _wait_start < effective_deadline:
                try:
                    async with aio.timeout_at(effective_deadline):
                        while self._host.get_starting_session_count() > 0:
                            lifecycle = self._host.get_stage2_lifecycle()
                            if (
                                lifecycle is not None
                                and not lifecycle.start_settled_event.is_set()
                            ):
                                settled_event = lifecycle.start_settled_event
                                if self._host.get_starting_session_count() <= 0:
                                    break
                                await settled_event.wait()
                            else:
                                await aio.sleep(0.05)
                except TimeoutError:
                    pass  # Cross-mode restart wait timeout reached; break polling.
            _waited = max(0.0, loop.time() - _wait_start)
            try:
                _param_ws_connected = (
                    websocket is not None
                    and hasattr(websocket, "client_state")
                    and websocket.client_state == websocket.client_state.CONNECTED
                )
            except Exception:  # noqa: BLE001
                _param_ws_connected = False
            current_ws = self._host.get_websocket()
            _self_ws_ok = (
                not self._host.is_reload_pending()
                and self._host.get_reload_generation() == _expected_reload_gen
                and (current_ws is websocket or current_ws is None)
            )
            if self._host.get_starting_session_count() != 0:
                logger.warning(
                    "⚠️ 跨模式等待 in-flight 启动超时（%.1fs，留余量给重启），放弃改起 %s",
                    _waited,
                    input_mode,
                )
            elif self._host.get_user_session_abandon_epoch() != _abandon_epoch:
                logger.warning(
                    "⚠️ 跨模式等待期间用户主动结束了启动（已放弃），不再改起 %s",
                    input_mode,
                )
            elif not (_param_ws_connected and _self_ws_ok):
                logger.warning(
                    "⚠️ 跨模式等待期间 websocket 已断连/被新连接替换，不再改起 %s",
                    input_mode,
                )
            else:
                self._call_reset_circuit()
                await self._host.start_session(
                    websocket,
                    new,
                    input_mode,
                    user_initiated=True,
                    _allow_cross_mode_restart=False,
                    request_id=request_id,
                    handshake_override=handshake_override,
                    resource_optimization_override=resource_optimization_override,
                    provider_preference_override=provider_preference_override,
                    _deadline=deadline,
                )
        else:
            logger.warning("⚠️ Session正在启动中（跨模式重复请求），忽略")
        return True
