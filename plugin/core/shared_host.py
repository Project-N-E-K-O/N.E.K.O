"""Host-side Shared Extension Host pool manager, proxy hosts, and tiered watchdog (Decision 2A).

Each ``SharedWorkerPool`` owns one OS subprocess running
:func:`plugin.core.shared_worker._shared_worker_process_runner` for a single
``pool_id``.  Each plugin hosted inside that pool gets its own
:class:`SharedPluginHost` implementing the full :class:`PluginHost` /
``PluginHostContract`` / ``TriggerHostContract`` / ``HostConfigState`` surface
with isolated per-plugin ZMQ endpoints, uplink tokens, model-gateway/service
credentials, and #4510 Host-SSoT configuration revisions.
"""
from __future__ import annotations

import asyncio
import collections
import concurrent.futures
import contextvars
import copy
import math
import multiprocessing
import os
import sys
import threading
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

from plugin._types.exceptions import PluginLifecycleError
from plugin.core.communication import PluginCommunicationResourceManager
from plugin.core.model_gateway_access import model_gateway_access
from utils import process_creation
from plugin.core.host import (
    _PLUGIN_HOSTS,
    _apply_live_config_state_on_target,
    _commit_applied_config_on_target_sync,
    _commit_persisted_config_revision_on_target_locked,
    _read_live_config_on_target_locked,
    _refresh_child_storage_layout_env,
    _restore_live_config_on_target_sync,
    merge_live_config_overlay,
)
from plugin.core.service_proxy_registry import plugin_service_registry
from plugin.core.shared_worker import (
    WATCHDOG_EVENT_TYPE,
    WORKER_HEARTBEAT_TYPE,
    WORKER_READY_REQ_ID,
    _shared_worker_process_runner,
)
from plugin.core.state import state
from plugin.core.zmq_transport import CH_RES, CH_STS, HostTransport
from plugin.logging_config import get_logger
from plugin.server.infrastructure.tenant_policy import (
    WATCHDOG_THRESHOLDS,
    DemotionReasonCode,
    PoolPolicy,
    TenantPolicyStore,
    get_tenant_policy_store,
)
from plugin.settings import (
    PLUGIN_SHUTDOWN_TIMEOUT,
    PLUGIN_TRIGGER_TIMEOUT,
    PROCESS_SHUTDOWN_TIMEOUT,
    PROCESS_TERMINATE_TIMEOUT,
)

logger = get_logger("core.shared_host")
_perf_counter = time.perf_counter

_WORKER_START_TIMEOUT_SECONDS = 25.0
_WORKER_CONTROL_TIMEOUT_SECONDS = 15.0
_CRASH_RECENT_LOAD_WINDOW_SECONDS = 15.0

MigrationHandler = Callable[[str, str], Awaitable[None]]


class PoolCapacityFullError(PluginLifecycleError):
    """Raised when a shared worker pool has no free slot at load time."""

    def __init__(self, plugin_id: str, pool_id: str, max_plugins: int) -> None:
        self.pool_id = pool_id
        self.max_plugins = int(max_plugins)
        super().__init__(
            plugin_id,
            "startup",
            f"Shared worker pool '{pool_id}' reached capacity ({max_plugins})",
        )


class PoolUnavailableError(PluginLifecycleError):
    """Raised when a target shared worker pool policy was deleted or its pool instance retired."""

    def __init__(self, plugin_id: str, pool_id: str, reason: str = "pool_unavailable") -> None:
        self.pool_id = pool_id
        self.unavailable_reason = str(reason or "pool_unavailable")
        super().__init__(
            plugin_id,
            "startup",
            f"Shared worker pool '{pool_id}' is unavailable ({self.unavailable_reason})",
        )


@dataclass
class TenantWatchdogProfile:
    """Host-side aggregated runtime telemetry and watchdog state for one shared plugin."""

    plugin_id: str
    pool_id: str
    blocking_events_count: int = 0
    severe_blocking_count: int = 0
    soft_warnings_count: int = 0
    max_blocking_ms: float = 0.0
    last_handler: str | None = None
    last_event_at: float | None = None
    event_loop_lag_ms_p95: float = 0.0
    active_watchers: int = 0
    active_tasks: int = 0
    spawned_threads: int = 0
    crash_strikes: int = 0
    lingering_threads_last_unload: int = 0
    plugin_version: str = ""
    install_channel: str = ""
    severe_timestamps: collections.deque[float] = field(default_factory=lambda: collections.deque(maxlen=32))

    def sync_version(self, plugin_version: str, *, install_channel: str | None = None) -> None:
        """Reset version-scoped blocking history whenever the loaded plugin version changes."""
        norm = str(plugin_version or "").strip()
        if self.plugin_version and norm != self.plugin_version:
            self.severe_timestamps.clear()
            self.blocking_events_count = 0
            self.severe_blocking_count = 0
            self.soft_warnings_count = 0
            self.max_blocking_ms = 0.0
            self.lingering_threads_last_unload = 0
            self.last_handler = None
            self.last_event_at = None
        if norm != self.plugin_version:
            self.plugin_version = norm
        if install_channel is not None:
            norm_ch = str(install_channel or "").strip().lower()
            if norm_ch:
                self.install_channel = norm_ch

    def to_dict(self) -> dict[str, Any]:
        return {
            "plugin_id": self.plugin_id,
            "pool_id": self.pool_id,
            "blocking_events_count": self.blocking_events_count,
            "severe_blocking_count": self.severe_blocking_count,
            "soft_warnings_count": self.soft_warnings_count,
            "max_blocking_ms": round(self.max_blocking_ms, 2),
            "last_handler": self.last_handler,
            "last_event_at": self.last_event_at,
            "event_loop_lag_ms_p95": round(self.event_loop_lag_ms_p95, 2),
            "active_watchers": self.active_watchers,
            "active_tasks": self.active_tasks,
            "spawned_threads": self.spawned_threads,
            "crash_strikes": self.crash_strikes,
            "lingering_threads_last_unload": self.lingering_threads_last_unload,
        }


class _SharedProcessProxy:
    """Per-tenant process handle view exposing the shared worker PID and tenant liveness.

    Allows :class:`MetricsCollector` to sample the shared OS process once per
    tick (deduplicating RSS/USS/CPU by PID) while accurately reporting a
    stopped/unloaded tenant as not alive without killing roommate plugins.
    """

    def __init__(self, host: "SharedPluginHost") -> None:
        self._host = host

    @property
    def pid(self) -> int | None:
        return self._host._worker_pid()

    @property
    def exitcode(self) -> int | None:
        return self._host._effective_exitcode()

    def is_alive(self) -> bool:
        return self._host._tenant_is_alive()

    def terminate(self) -> None:
        # Never terminate the shared worker process from a single-tenant handle
        # unless this host is explicitly shutting down the pool; mark stopped.
        self._host._mark_locally_stopped()

    def kill(self) -> None:
        self._host._mark_locally_stopped()

    def join(self, timeout: float | None = None) -> None:
        del timeout
        return None


def _startup_snapshot_requires_dedicated(effective_cfg: Mapping[str, Any]) -> bool:
    """Return True if the startup effective config snapshot explicitly requires dedicated isolation."""
    from plugin.config.schema import extract_isolation_preference

    return extract_isolation_preference(effective_cfg) == "dedicated"


class SharedPluginHost:
    """Host proxy for one plugin running inside a ``SharedWorkerPool`` subprocess."""

    def __init__(
        self,
        plugin_id: str,
        entry_point: str,
        config_path: Path,
        *,
        pool_id: str,
        pool_instance_id: str | None = None,
        pool_manager: "SharedHostManager | None" = None,
        plugin_version: str = "",
        install_channel: str = "",
    ) -> None:
        self.plugin_id = plugin_id
        self.entry_point = entry_point
        self.config_path = Path(config_path)
        self.isolation_mode: str = "shared"
        self.pool_id: str | None = pool_id
        self._expected_pool_instance_id: str | None = pool_instance_id
        self.plugin_version: str = str(plugin_version or "").strip()
        self.install_channel: str = str(install_channel or "").strip().lower()
        self.last_startup_ms: float | None = None
        self.applied_config_fingerprint: str | None = None
        self.applied_config_loaded_at: str | None = None
        self._config_rev: int = 0
        self._live_config: dict[str, Any] | None = None
        self.logger = logger.bind(plugin_id=plugin_id, pool_id=pool_id, host=True)

        self._pool_manager = pool_manager or get_shared_host_manager()
        self._pool: SharedWorkerPool | None = None
        self._host_instance_id: str = str(uuid.uuid4())
        self._worker_gen: int | None = None
        self._remote_load_dispatched: bool = False
        self._admission_rolled_back: bool = False
        self._startup_aborted: bool = False
        self._loaded = False
        self._stopped = False
        self._crashed_exitcode: int | None = None
        self._loaded_at: float | None = None
        self._in_flight_count = 0
        self._state_lock = threading.Lock()

        self.transport = HostTransport()
        self._startup_options: dict[str, Any] = {"startup_failure": "warn"}
        self._model_gateway_token = ""
        self._model_gateway_starting = False
        self._model_gateway_options: dict[str, str] = {}
        self._service_enabled = False
        self._service_websocket = False
        self._service_token = ""
        self._service_starting = False
        self._service_options: dict[str, Any] = {}

        self.process = _SharedProcessProxy(self)
        self.comm_manager = PluginCommunicationResourceManager(
            plugin_id=plugin_id,
            transport=self.transport,
            process_status=lambda: (
                self._tenant_is_alive()
                if (self._loaded or self._stopped or self._crashed_exitcode is not None)
                else None
            ),
            on_process_exit=self._on_tenant_exit,
        )
        self.comm_manager._host_instance_id = self._host_instance_id  # type: ignore[attr-defined]
        _PLUGIN_HOSTS.add(self)  # type: ignore[arg-type]

    def clear_inherited_credentials(self, *, keep_launch_options: bool = False) -> None:
        """Erase copied host secrets after fork in a child process."""
        self._model_gateway_token = ""
        self._service_token = ""
        if not keep_launch_options:
            self._model_gateway_options.clear()
            self._service_options.clear()

    def _worker_pid(self) -> int | None:
        pool = self._pool
        if (
            pool is None
            or not self._loaded
            or self._stopped
            or self._worker_gen is None
            or pool._worker_gen != self._worker_gen
            or pool._tenants.get(self.plugin_id) is not self
        ):
            return None
        return pool.pid

    def _tenant_is_alive(self) -> bool:
        pool = self._pool
        if (
            pool is None
            or not self._loaded
            or self._stopped
            or self._worker_gen is None
            or pool._worker_gen != self._worker_gen
            or pool._tenants.get(self.plugin_id) is not self
        ):
            return False
        return pool.is_alive()

    def _effective_exitcode(self) -> int | None:
        if self._crashed_exitcode is not None:
            return self._crashed_exitcode
        if self._stopped:
            return 0
        pool = self._pool
        if pool is not None and self._loaded and not self._tenant_is_alive():
            return pool.exitcode if pool._worker_gen == self._worker_gen else -1
        return None

    def _clear_host_bus_subscriptions(self) -> None:
        """Clear host-side bus subscriptions tagged with this exact host instance."""
        try:
            state.remove_bus_subscriptions_for_plugin(
                self.plugin_id,
                host_instance_id=self._host_instance_id,
            )
        except Exception:
            # Best-effort bus subscription cleanup during host teardown.
            pass

    def _mark_locally_stopped(self) -> None:
        self._stopped = True
        self._loaded = False
        self._worker_gen = None
        self._revoke_model_gateway_access()
        self._revoke_service_access()
        self._clear_host_bus_subscriptions()

    def _on_tenant_exit(self) -> None:
        self._revoke_model_gateway_access()
        self._revoke_service_access()
        self._clear_host_bus_subscriptions()

    def set_service_config(self, *, enabled: bool, websocket: bool = False) -> None:
        self._service_enabled = bool(enabled)
        self._service_websocket = bool(enabled and websocket)

    def set_initial_permissions(self, snapshot: dict[str, Any]) -> None:
        self._startup_options["permissions"] = snapshot

    def set_manifest_entry_ids(self, entry_ids: list[str]) -> None:
        self._startup_options["manifest_entry_ids"] = [str(eid) for eid in entry_ids]

    def _prepare_startup_config_snapshot(self) -> tuple[dict[str, Any], int, str | None]:
        """Resolve mandatory Host-SSoT startup config snapshot under per-plugin lock."""
        from plugin.core.config_locking import get_plugin_update_lock
        from plugin.server.infrastructure.config_resolver import resolve_plugin_config_from_path

        with get_plugin_update_lock(self.plugin_id):
            resolved = resolve_plugin_config_from_path(
                self.plugin_id,
                config_path=Path(self.config_path),
                include_effective_config=True,
                validate_schema=False,
            )
            effective = resolved.get("effective_config")
            if not isinstance(effective, dict):
                raise TypeError("Startup effective config must be a mapping")
            fp_obj = resolved.get("config_fingerprint")
            fingerprint = fp_obj if isinstance(fp_obj, str) and fp_obj else None
            self._config_rev = 1
            self._live_config = None
            return copy.deepcopy(effective), 1, fingerprint

    async def start(
        self,
        startup_timeout: float | None = None,
        startup_failure: str = "warn",
    ) -> Any:
        """Load this plugin as a tenant inside its assigned ``SharedWorkerPool``."""
        if self._loaded and not self._stopped and self._tenant_is_alive():
            return None

        pool_id = self.pool_id
        if not pool_id:
            raise PluginLifecycleError(self.plugin_id, "startup", "shared host missing pool_id")

        state.register_downlink_sender(self.plugin_id, self.comm_manager.send_plugin_response)
        await self.comm_manager.start()

        should_wait_for_startup = startup_timeout is not None and startup_timeout > 0
        startup_failure_policy = str(startup_failure or "warn").strip().lower()
        self._startup_options["startup_failure"] = startup_failure_policy
        if should_wait_for_startup:
            await self.comm_manager.prepare_startup_wait()

        self.last_startup_ms = None
        self._stopped = False
        self._crashed_exitcode = None
        startup_started_at = _perf_counter()
        deadline = (
            time.monotonic() + float(startup_timeout)
            if should_wait_for_startup
            else time.monotonic() + _WORKER_START_TIMEOUT_SECONDS
        )

        pool: SharedWorkerPool | None = None
        self._pool = None
        self._remote_load_dispatched = False
        self._admission_rolled_back = True
        self._startup_aborted = False

        try:
            pre_budget = deadline - time.monotonic()
            if pre_budget <= 0:
                raise TimeoutError("startup deadline expired before checking shared pool policy")
            active_policy = await asyncio.wait_for(
                asyncio.to_thread(
                    self._pool_manager.policy_store.get_pool,
                    pool_id,
                ),
                timeout=pre_budget,
            )
            if active_policy is None:
                raise PoolUnavailableError(self.plugin_id, pool_id, "pool_policy_deleted")
            if (
                self._expected_pool_instance_id is not None
                and active_policy.pool_instance_id != self._expected_pool_instance_id
            ):
                raise PoolUnavailableError(self.plugin_id, pool_id, "pool_generation_changed")
            pool = self._pool_manager.get_or_create_pool(pool_id)
            self._pool = pool

            from config.network import resolve_user_plugin_base

            self._model_gateway_starting = True
            self._model_gateway_token = model_gateway_access.issue(
                self.plugin_id,
                self._model_gateway_is_alive,
            )
            self._model_gateway_options.update(
                {
                    "base_url": f"{resolve_user_plugin_base()}/api/models/v1",
                    "token": self._model_gateway_token,
                }
            )
            if self._service_enabled:
                from plugin.core.capability_policy import (
                    checks_disabled as _permission_checks_disabled,
                )

                self._service_starting = True
                self._service_token = plugin_service_registry.issue(
                    self.plugin_id,
                    self._service_is_alive,
                    websocket_enabled=self._service_websocket,
                )
                self._service_options.clear()
                self._service_options.update(
                    {
                        "enabled": True,
                        "websocket": self._service_websocket,
                        "token": self._service_token,
                        "host_base_url": resolve_user_plugin_base(),
                        "public_path": f"/plugin/{quote(self.plugin_id, safe='')}/service/",
                        "permission_checks_disabled": bool(_permission_checks_disabled()),
                    }
                )

            _refresh_child_storage_layout_env(self.logger)
            initial_cfg, initial_rev, initial_fp = await asyncio.to_thread(
                self._prepare_startup_config_snapshot
            )
            if _startup_snapshot_requires_dedicated(initial_cfg):
                raise PoolUnavailableError(self.plugin_id, pool_id, "runtime_config_requires_dedicated")
            self._startup_options["initial_config"] = initial_cfg
            self._startup_options["initial_config_rev"] = initial_rev
            if initial_fp:
                self._startup_options["initial_config_fingerprint"] = initial_fp

            load_payload: dict[str, Any] = {
                "plugin_id": self.plugin_id,
                "entry_point": self.entry_point,
                "config_path": str(self.config_path),
                "downlink_endpoint": self.transport.downlink_endpoint,
                "uplink_endpoint": self.transport.uplink_endpoint,
                "uplink_token": getattr(self.transport, "uplink_token", ""),
                "message_uplink_endpoint": self.transport.message_uplink_endpoint,
                "image_uplink_endpoint": getattr(self.transport, "image_uplink_endpoint", None),
                "startup_options": dict(self._startup_options),
                "model_gateway_options": dict(self._model_gateway_options),
                "service_options": dict(self._service_options),
            }
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("startup deadline expired before loading shared tenant")
            load_result = await pool.load_tenant(
                self,
                load_payload,
                timeout=remaining,
                cold_start_deadline=deadline if should_wait_for_startup else None,
                startup_deadline=deadline,
            )
            if not isinstance(load_result, Mapping) or not load_result.get("success", False):
                err_code = (
                    str(load_result.get("error_code") or "").strip()
                    if isinstance(load_result, Mapping)
                    else ""
                )
                if err_code in {"package_namespace_collision", "log_namespace_collision"}:
                    raise PoolUnavailableError(self.plugin_id, pool_id, err_code)
                err = (
                    str(load_result.get("error") or "LOAD_PLUGIN failed")
                    if isinstance(load_result, Mapping)
                    else "LOAD_PLUGIN failed"
                )
                raise PluginLifecycleError(self.plugin_id, "startup", err)

            self._loaded = True
            self._loaded_at = time.monotonic()
        except (PoolCapacityFullError, PoolUnavailableError):
            self._startup_aborted = True
            await self._abort_startup_after_failure(
                timeout=PLUGIN_SHUTDOWN_TIMEOUT,
                unload_remote=False,
                release_slot=False,
            )
            raise
        except asyncio.CancelledError:
            self._startup_aborted = True
            await self._abort_startup_after_failure(
                timeout=PLUGIN_SHUTDOWN_TIMEOUT,
                unload_remote=self._remote_load_dispatched,
                release_slot=not self._admission_rolled_back,
            )
            raise
        except Exception as exc:
            self._startup_aborted = True
            await self._abort_startup_after_failure(
                timeout=PLUGIN_SHUTDOWN_TIMEOUT,
                unload_remote=self._remote_load_dispatched,
                release_slot=not self._admission_rolled_back,
            )
            if isinstance(exc, PluginLifecycleError):
                raise
            raise PluginLifecycleError(self.plugin_id, "startup", str(exc)) from exc
        finally:
            self._model_gateway_starting = False
            self._service_starting = False
            self._model_gateway_options.clear()
            self._service_options.clear()
            self._startup_options.pop("initial_config", None)
            self._startup_options.pop("initial_config_rev", None)
            self._startup_options.pop("initial_config_fingerprint", None)

        if not should_wait_for_startup:
            self.last_startup_ms = round((_perf_counter() - startup_started_at) * 1000.0, 2)
            return None

        try:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("startup deadline expired during shared tenant load")
            startup_result = await self.comm_manager.wait_for_startup(
                timeout=remaining,
                allow_startup_error=startup_failure_policy != "fail",
            )
            if (
                isinstance(startup_result, dict)
                and (
                    startup_result.get("status") == "ready"
                    or (
                        startup_failure_policy != "fail"
                        and startup_result.get("status") == "failed"
                        and startup_result.get("startup_error")
                    )
                )
                and self._tenant_is_alive()
            ):
                fingerprint = startup_result.get("config_fingerprint")
                if isinstance(fingerprint, str) and fingerprint:
                    def _record_startup_fp(fp: str) -> None:
                        from plugin.core.config_locking import get_plugin_update_lock

                        with get_plugin_update_lock(self.plugin_id):
                            if int(getattr(self, "_config_rev", 0) or 0) <= 1:
                                self.applied_config_fingerprint = fp
                                self.applied_config_loaded_at = datetime.now(timezone.utc).isoformat()

                    await asyncio.to_thread(_record_startup_fp, fingerprint)
                self.last_startup_ms = round((_perf_counter() - startup_started_at) * 1000.0, 2)
            return startup_result
        except asyncio.CancelledError:
            await self._abort_startup_after_failure(timeout=PLUGIN_SHUTDOWN_TIMEOUT)
            raise
        except TimeoutError as exc:
            await self._abort_startup_after_failure(
                timeout=min(float(startup_timeout or PLUGIN_SHUTDOWN_TIMEOUT), PLUGIN_SHUTDOWN_TIMEOUT)
            )
            raise PluginLifecycleError(
                self.plugin_id,
                "startup",
                f"startup timed out after {startup_timeout}s",
            ) from exc
        except Exception as exc:
            await self._abort_startup_after_failure(timeout=PLUGIN_SHUTDOWN_TIMEOUT)
            raise PluginLifecycleError(self.plugin_id, "startup", str(exc)) from exc
        finally:
            if pool is not None:
                pool.clear_cold_start_deadline(self.plugin_id, self._worker_gen)

    async def _abort_startup_after_failure(
        self,
        *,
        timeout: float,
        unload_remote: bool = True,
        release_slot: bool = True,
    ) -> None:
        self._startup_aborted = True
        self.comm_manager.reject_startup_results()
        self._revoke_model_gateway_access()
        self._revoke_service_access()
        self._loaded = False
        self._stopped = True
        pool = self._pool
        if pool is not None:
            pool.clear_cold_start_deadline(self.plugin_id, self._worker_gen)
            if unload_remote:
                try:
                    await pool.unload_tenant(self, timeout=timeout)
                except Exception:
                    # Best-effort remote unload during failed-startup rollback.
                    pass
            elif release_slot:
                try:
                    await pool.release_reserved_slot(self, timeout=min(timeout, 2.0))
                except Exception:
                    # Best-effort reserved-slot rollback during pre-dispatch failure/cancel.
                    pass
        state.remove_downlink_sender(self.plugin_id)
        self._clear_host_bus_subscriptions()
        try:
            await self.comm_manager.shutdown(timeout=timeout)
        except Exception:
            # Best-effort comm manager teardown during failed-startup rollback.
            pass
        try:
            self.transport.close()
        except Exception:
            # Best-effort transport close during failed-startup rollback.
            pass

    async def _shutdown_with_result(
        self,
        timeout: float = PLUGIN_SHUTDOWN_TIMEOUT,
    ) -> dict[str, Any] | None:
        """Unload only this tenant from the shared worker and return the unload report."""
        self.logger.info("Shutting down shared plugin {}", self.plugin_id)
        self._startup_aborted = True
        self.comm_manager.reject_startup_results()
        self._revoke_model_gateway_access()
        self._revoke_service_access()
        self._stopped = True
        was_loaded = self._loaded
        self._loaded = False

        pool = self._pool
        unload_result: dict[str, Any] | None = None
        try:
            if pool is not None and was_loaded:
                unload_result = await pool.unload_tenant(self, timeout=timeout)
            elif pool is not None:
                pool.clear_cold_start_deadline(self.plugin_id)
                pool.detach_tenant(self.plugin_id)
        finally:
            try:
                await self.comm_manager.shutdown(timeout=timeout)
            finally:
                state.remove_downlink_sender(self.plugin_id)
                self._clear_host_bus_subscriptions()
                self.transport.close()
        return unload_result

    async def shutdown(self, timeout: float = PLUGIN_SHUTDOWN_TIMEOUT) -> None:
        """Unload only this tenant from the shared worker without disturbing roommates."""
        await self._shutdown_with_result(timeout=timeout)

    def shutdown_sync(self, timeout: float = PLUGIN_SHUTDOWN_TIMEOUT) -> None:
        self._startup_aborted = True
        if getattr(self, "comm_manager", None) is not None:
            self.comm_manager.reject_startup_results()
        self._mark_locally_stopped()
        if self._pool is not None:
            self._pool.clear_cold_start_deadline(self.plugin_id)
            self._pool.detach_tenant(self.plugin_id)
        if getattr(self, "comm_manager", None) is not None:
            ev = getattr(self.comm_manager, "_shutdown_event", None)
            if ev is not None:
                try:
                    ev.set()
                except Exception:
                    # Best-effort sync shutdown signal; comm manager may already be closed.
                    pass
        state.remove_downlink_sender(self.plugin_id)
        self._clear_host_bus_subscriptions()
        self.transport.close()

    async def trigger(
        self,
        entry_id: str,
        args: dict[str, Any],
        timeout: float | None = PLUGIN_TRIGGER_TIMEOUT,
    ) -> Any:
        with self._state_lock:
            self._in_flight_count += 1
        try:
            return await self.comm_manager.trigger(entry_id, args, timeout)
        finally:
            with self._state_lock:
                self._in_flight_count = max(0, self._in_flight_count - 1)

    async def cancel_run(self, run_id: str) -> None:
        await self.comm_manager.send_cancel_run(run_id)

    async def trigger_custom_event(
        self,
        event_type: str,
        event_id: str,
        args: dict[str, Any],
        timeout: float = PLUGIN_TRIGGER_TIMEOUT,
    ) -> Any:
        with self._state_lock:
            self._in_flight_count += 1
        try:
            return await self.comm_manager.trigger_custom_event(event_type, event_id, args, timeout)
        finally:
            with self._state_lock:
                self._in_flight_count = max(0, self._in_flight_count - 1)

    async def push_bus_change(
        self,
        *,
        sub_id: str,
        bus: str,
        op: str,
        delta: dict[str, Any] | None = None,
    ) -> None:
        await self.comm_manager.push_bus_change(sub_id=sub_id, bus=bus, op=op, delta=delta)

    async def push_permissions(self, snapshot: dict[str, Any]) -> None:
        await self.comm_manager.push_permissions(snapshot)

    def apply_live_config_state(
        self,
        *,
        mode: str,
        full_snapshot: Mapping[str, Any],
        config_rev: int | None = None,
    ) -> tuple[int, dict[str, Any] | None]:
        return _apply_live_config_state_on_target(
            self,
            mode=mode,
            full_snapshot=full_snapshot,
            config_rev=config_rev,
        )

    def restore_live_config_sync(
        self,
        *,
        expected_rev: int,
        prev_live_config: dict[str, Any] | None,
    ) -> None:
        _restore_live_config_on_target_sync(
            plugin_id=self.plugin_id,
            target=self,
            expected_rev=expected_rev,
            prev_live_config=prev_live_config,
        )

    def commit_applied_config_sync(
        self,
        *,
        effective_config: Mapping[str, Any] | None = None,
        snapshot_fingerprint: str | None = None,
        effective_rev: int | None = None,
        expected_start_rev: int | None = None,
    ) -> None:
        _commit_applied_config_on_target_sync(
            plugin_id=self.plugin_id,
            target=self,
            effective_config=effective_config,
            snapshot_fingerprint=snapshot_fingerprint,
            effective_rev=effective_rev,
            expected_start_rev=expected_start_rev,
        )

    def commit_persisted_config_revision_locked(self, fingerprint: str) -> int:
        return _commit_persisted_config_revision_on_target_locked(self, fingerprint)

    def read_live_config_locked(self) -> tuple[int, dict[str, Any] | None]:
        return _read_live_config_on_target_locked(self)

    def _prepare_direct_config_update_sync(
        self,
        updates: Mapping[str, Any],
        *,
        mode: str,
        config_rev: int | None,
    ) -> tuple[dict[str, Any], int, dict[str, Any] | None]:
        from plugin.core.config_locking import get_plugin_update_lock
        from plugin.server.infrastructure.config_resolver import resolve_plugin_config_from_path

        with get_plugin_update_lock(self.plugin_id):
            if isinstance(self._live_config, dict):
                base_snapshot: Mapping[str, Any] = self._live_config
            else:
                base_snapshot = {}
                resolved = resolve_plugin_config_from_path(
                    self.plugin_id,
                    config_path=Path(self.config_path),
                    include_effective_config=True,
                    validate_schema=False,
                )
                eff = resolved.get("effective_config")
                if isinstance(eff, Mapping):
                    base_snapshot = eff
            full_snapshot = merge_live_config_overlay(base_snapshot, updates)
            next_rev, prev_live = self.apply_live_config_state(
                mode=mode,
                full_snapshot=full_snapshot,
                config_rev=config_rev,
            )
            return full_snapshot, next_rev, prev_live

    def _read_config_rev_sync(self) -> int:
        from plugin.core.config_locking import get_plugin_update_lock

        with get_plugin_update_lock(self.plugin_id):
            return int(getattr(self, "_config_rev", 0) or 0)

    async def send_config_update(
        self,
        config: dict[str, Any],
        mode: str = "temporary",
        profile: str | None = None,
        timeout: float = 10.0,
        replace: bool = False,
        config_rev: int | None = None,
    ) -> dict[str, Any]:
        """Deliver a Host-SSoT ``CONFIG_UPDATE`` (always ``replace=True``) to the shared tenant."""
        effective_config: dict[str, Any] = config
        effective_rev = (
            config_rev
            if isinstance(config_rev, int) and not isinstance(config_rev, bool)
            else None
        )
        merged_temporarily = False
        prev_live: dict[str, Any] | None = None
        start_rev: int | None = None
        if not replace:
            effective_config, effective_rev, prev_live = await asyncio.to_thread(
                self._prepare_direct_config_update_sync,
                config,
                mode=mode,
                config_rev=effective_rev,
            )
            merged_temporarily = mode == "temporary"
        elif effective_rev is None:
            start_rev = await asyncio.to_thread(self._read_config_rev_sync)

        req_id = str(uuid.uuid4())
        cmd: dict[str, Any] = {
            "type": "CONFIG_UPDATE",
            "req_id": req_id,
            "config": effective_config,
            "mode": mode,
            "profile": profile,
            "replace": True,
        }
        if effective_rev is not None:
            cmd["config_rev"] = effective_rev
        if (
            isinstance(timeout, (int, float))
            and not isinstance(timeout, bool)
            and math.isfinite(timeout)
        ):
            cmd["timeout"] = float(timeout)
        try:
            result = await self.comm_manager._send_command_and_wait(
                req_id, cmd, timeout, "CONFIG_UPDATE"
            )
        except TimeoutError:
            raise
        except Exception:
            if merged_temporarily and effective_rev is not None:
                await asyncio.to_thread(
                    self.restore_live_config_sync,
                    expected_rev=effective_rev,
                    prev_live_config=prev_live,
                )
            raise
        if (
            merged_temporarily
            and effective_rev is not None
            and isinstance(result, Mapping)
            and result.get("success") is False
        ):
            await asyncio.to_thread(
                self.restore_live_config_sync,
                expected_rev=effective_rev,
                prev_live_config=prev_live,
            )
        is_failed = isinstance(result, Mapping) and result.get("success") is False
        is_stale = isinstance(result, Mapping) and (
            result.get("stale") is True
            or (isinstance(result.get("data"), Mapping) and result["data"].get("stale") is True)
        )
        config_not_applied = isinstance(result, Mapping) and (
            result.get("config_applied") is False
            or (
                isinstance(result.get("data"), Mapping)
                and result["data"].get("config_applied") is False
            )
        )
        handler_called = isinstance(result, Mapping) and (
            result.get("handler_called") is True
            or (
                isinstance(result.get("data"), Mapping)
                and result["data"].get("handler_called") is True
            )
        )
        sync_without_handler = mode == "sync" and not handler_called
        if not is_failed and not is_stale and not config_not_applied and not sync_without_handler:
            await asyncio.to_thread(
                self.commit_applied_config_sync,
                effective_config=effective_config,
                effective_rev=effective_rev,
                expected_start_rev=start_rev,
            )
        return result

    async def get_ui_context(self, context_id: str = "main", timeout: float = 5.0) -> Any:
        return await self.comm_manager.get_ui_context(context_id=context_id, timeout=timeout)

    def is_alive(self) -> bool:
        alive = self._tenant_is_alive()
        if not alive and not self._model_gateway_starting:
            self._revoke_model_gateway_access()
        if not alive and not self._service_starting:
            self._revoke_service_access()
        return alive

    def _model_gateway_is_alive(self) -> bool:
        return self._model_gateway_starting or self._tenant_is_alive()

    def _revoke_model_gateway_access(self) -> None:
        token = getattr(self, "_model_gateway_token", "")
        self._model_gateway_token = ""
        if token:
            model_gateway_access.revoke(token)

    def _service_is_alive(self) -> bool:
        return self._service_starting or self._tenant_is_alive()

    def _revoke_service_access(self) -> None:
        token = getattr(self, "_service_token", "")
        self._service_token = ""
        if token:
            plugin_service_registry.revoke(token)

    def health_check(self) -> Any:
        from plugin._types.models import HealthCheckResponse

        alive = self.is_alive()
        exitcode = self._effective_exitcode()
        pid = self._worker_pid() if alive else None
        if alive:
            status = "running"
        elif exitcode is None:
            status = "not_started"
        elif exitcode == 0:
            status = "stopped"
        else:
            status = "crashed"
        return HealthCheckResponse(
            alive=alive,
            exitcode=exitcode,
            pid=pid,
            status=status,
            communication={
                "pending_requests": self.comm_manager.get_pending_requests_count(),
                "consumer_running": (
                    self.comm_manager._uplink_consumer_task is not None
                    and not self.comm_manager._uplink_consumer_task.done()
                ),
            },
        )

    async def freeze(self, timeout: float = PLUGIN_TRIGGER_TIMEOUT) -> dict[str, Any]:
        result = await self.comm_manager.send_freeze_command(timeout=timeout)
        if not isinstance(result, Mapping):
            return {"success": False, "error": "invalid freeze result"}
        payload = dict(result)
        if payload.get("success"):
            was_loaded_before = self._loaded and self._pool is not None
            unload_res = await self._shutdown_with_result(timeout=timeout)
            confirmed = False
            if not was_loaded_before:
                confirmed = True
            elif isinstance(unload_res, Mapping):
                unload_data = unload_res.get("data")
                worker_exited = bool(
                    isinstance(unload_data, Mapping) and unload_data.get("worker_exited") is True
                )
                unloaded_ok = (
                    unload_res.get("success") is True
                    and (not isinstance(unload_data, Mapping) or unload_data.get("unloaded") is not False)
                )
                confirmed = unloaded_ok or worker_exited
            if not confirmed:
                payload["success"] = False
                payload["unloaded"] = False
                payload["clean"] = False
                payload["error"] = (
                    payload.get("error")
                    or "Freeze cleanup was not confirmed complete within shutdown timeout"
                )
        return payload


class SharedWorkerPool:
    """Manages one shared extension host OS subprocess for a single ``pool_id``."""

    def __init__(
        self,
        pool_id: str,
        *,
        manager: "SharedHostManager",
        policy_store: TenantPolicyStore | None = None,
    ) -> None:
        self.pool_id = pool_id
        self._manager = manager
        self._policy_store = policy_store or get_tenant_policy_store()
        self.logger = logger.bind(pool_id=pool_id)

        self._lifecycle_lock: asyncio.Lock | None = None
        self._lifecycle_lock_loop: asyncio.AbstractEventLoop | None = None
        self._owner_loop: asyncio.AbstractEventLoop | None = None
        self._worker_gen: int = 0
        self._tenants: dict[str, SharedPluginHost] = {}
        self._pending_admissions: dict[str, SharedPluginHost] = {}
        self._unloading_tenants: dict[str, SharedPluginHost] = {}
        self._tenants_lock = threading.RLock()
        self._profiles: dict[str, TenantWatchdogProfile] = {}
        self._crash_strikes: dict[tuple[str, str], int] = {}
        self._demotion_in_progress: set[str] = set()
        self._recycle_in_progress: bool = False
        self._active_unloads: int = 0
        self._active_unloads_drained_event: asyncio.Event | None = None
        self._active_unloads_drained_loop: asyncio.AbstractEventLoop | None = None
        self._active_unload_ops: int = 0
        self._unloads_drained_event: asyncio.Event | None = None
        self._unloads_drained_loop: asyncio.AbstractEventLoop | None = None
        self._tainted_worker_gen: int | None = None
        self._idle_cleanup_scheduled: bool = False
        self._last_known_policy: PoolPolicy | None = None

        self._process: Any = None
        self._stop_event: Any = None
        self._control_transport: HostTransport | None = None
        self._pending_control: dict[str, asyncio.Future[Any]] = {}
        self._uplink_task: asyncio.Task[Any] | None = None
        self._monitor_task: asyncio.Task[Any] | None = None
        self._stopping_worker = False
        self._starting_worker = False
        self._retired = False
        self._last_lag_p95_ms: float = 0.0
        self._last_worker_heartbeat: float = 0.0
        self._effective_thresholds: dict[str, float | int] = dict(WATCHDOG_THRESHOLDS["standard"])
        self._effective_sensitivity: str = "standard"
        self._pending_policy_sync: bool = False
        self._pending_policy: tuple[int, PoolPolicy] | None = None
        self._policy_sync_version: int = 0
        self._inflight_policy_version: int = 0
        self._applied_policy_version: int = 0
        self._cold_start_lock = threading.Lock()
        self._cold_start_deadlines: dict[tuple[int, str], float] = {}
        self._background_tasks: set[asyncio.Task[Any]] = set()

    def register_cold_start_deadline(
        self,
        plugin_id: str,
        worker_gen: int | None,
        deadline: float,
    ) -> None:
        """Record an active cold-start deadline for ``plugin_id`` on ``worker_gen``."""
        if worker_gen is None:
            return
        with self._cold_start_lock:
            if worker_gen == self._worker_gen:
                self._cold_start_deadlines[(worker_gen, str(plugin_id))] = float(deadline)

    def clear_cold_start_deadline(
        self,
        plugin_id: str,
        worker_gen: int | None = None,
    ) -> None:
        """Clear any tracked cold-start deadline for ``plugin_id``."""
        pid = str(plugin_id)
        with self._cold_start_lock:
            if worker_gen is not None:
                self._cold_start_deadlines.pop((worker_gen, pid), None)
            else:
                for key in [k for k in self._cold_start_deadlines if k[1] == pid]:
                    self._cold_start_deadlines.pop(key, None)

    def _cold_start_deadline_for(self, worker_gen: int, plugin_id: str, now: float) -> float:
        """Return unexpired cold-start deadline for ``(worker_gen, plugin_id)``, or ``0.0``."""
        key = (worker_gen, str(plugin_id))
        with self._cold_start_lock:
            dl = self._cold_start_deadlines.get(key, 0.0)
            if dl > now:
                return dl
            self._cold_start_deadlines.pop(key, None)
        return 0.0

    def _active_cold_start_deadline(self, worker_gen: int, now: float) -> float:
        """Return the furthest unexpired cold-start deadline for ``worker_gen``."""
        furthest = 0.0
        with self._cold_start_lock:
            for key in [k for k in self._cold_start_deadlines if k[0] == worker_gen]:
                dl = self._cold_start_deadlines.get(key, 0.0)
                if dl > now:
                    if dl > furthest:
                        furthest = dl
                else:
                    self._cold_start_deadlines.pop(key, None)
        return furthest

    def _get_lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        if self._lifecycle_lock is None or self._lifecycle_lock_loop is not loop:
            self._lifecycle_lock = asyncio.Lock()
            self._lifecycle_lock_loop = loop
        return self._lifecycle_lock

    async def _run_on_owner_loop(self, coro_factory: Callable[[], Awaitable[Any]]) -> Any:
        """Marshal shared control operations onto the loop owning ``_control_transport``."""
        cur_loop = asyncio.get_running_loop()
        owner = self._owner_loop
        if owner is None or owner is cur_loop or owner.is_closed() or not owner.is_running():
            return await coro_factory()

        cfut: concurrent.futures.Future[Any] = concurrent.futures.Future()
        settled = threading.Event()
        owner_task_holder: list[asyncio.Task[Any]] = []

        def _start_on_owner() -> None:
            if cfut.cancelled():
                settled.set()
                return

            async def _runner() -> Any:
                try:
                    return await coro_factory()
                finally:
                    settled.set()

            task = owner.create_task(_runner())
            owner_task_holder.append(task)

            def _on_done(done_task: asyncio.Task[Any]) -> None:
                settled.set()
                if cfut.done():
                    return
                if done_task.cancelled():
                    cfut.cancel()
                    return
                exc = done_task.exception()
                if exc is not None:
                    cfut.set_exception(exc)
                else:
                    cfut.set_result(done_task.result())

            task.add_done_callback(_on_done)
            if cfut.cancelled():
                task.cancel()

        owner.call_soon_threadsafe(_start_on_owner)
        try:
            return await asyncio.wrap_future(cfut)
        except asyncio.CancelledError:
            cfut.cancel()

            def _cancel_owner_task() -> None:
                if owner_task_holder:
                    owner_task_holder[0].cancel()
                else:
                    settled.set()

            if owner.is_running() and not owner.is_closed():
                try:
                    owner.call_soon_threadsafe(_cancel_owner_task)
                except RuntimeError:
                    settled.set()
                if not settled.is_set():
                    try:
                        await asyncio.to_thread(settled.wait, 2.0)
                    except Exception:
                        # Best-effort wait for owner-loop coroutine cancellation to settle.
                        pass
            raise

    @property
    def pid(self) -> int | None:
        proc = self._process
        if proc is not None and proc.is_alive():
            return proc.pid
        return None

    @property
    def exitcode(self) -> int | None:
        proc = self._process
        return proc.exitcode if proc is not None else None

    def is_alive(self) -> bool:
        proc = self._process
        return proc is not None and proc.is_alive() and proc.exitcode is None

    def member_plugin_ids(self) -> list[str]:
        with self._tenants_lock:
            return sorted(set(self._tenants.keys()) | set(self._pending_admissions.keys()))

    def member_count(self) -> int:
        with self._tenants_lock:
            return len(set(self._tenants.keys()) | set(self._pending_admissions.keys()))

    def active_unload_count(self) -> int:
        return self._active_unload_ops

    def _get_unloads_drained_event(self) -> asyncio.Event:
        loop = asyncio.get_running_loop()
        if self._unloads_drained_event is None or self._unloads_drained_loop is not loop:
            ev = asyncio.Event()
            if self._active_unload_ops == 0:
                ev.set()
            self._unloads_drained_event = ev
            self._unloads_drained_loop = loop
        return self._unloads_drained_event

    def _mark_unload_op_started(self) -> None:
        self._active_unload_ops += 1
        ev = self._unloads_drained_event
        if ev is not None:
            ev.clear()

    def _mark_unload_op_finished(self) -> None:
        self._active_unload_ops = max(0, self._active_unload_ops - 1)
        if self._active_unload_ops == 0:
            ev = self._unloads_drained_event
            if ev is not None:
                ev.set()

    def _get_active_unloads_drained_event(self) -> asyncio.Event:
        loop = asyncio.get_running_loop()
        if (
            self._active_unloads_drained_event is None
            or self._active_unloads_drained_loop is not loop
        ):
            ev = asyncio.Event()
            if self._active_unloads == 0:
                ev.set()
            self._active_unloads_drained_event = ev
            self._active_unloads_drained_loop = loop
        return self._active_unloads_drained_event

    def _mark_unload_started(self) -> None:
        self._active_unloads += 1
        ev = self._active_unloads_drained_event
        if ev is not None:
            ev.clear()

    def _mark_unload_finished(self, *, signal: bool = True) -> None:
        self._active_unloads = max(0, self._active_unloads - 1)
        if signal:
            self._signal_active_unloads_if_drained()

    def _signal_active_unloads_if_drained(self) -> None:
        if self._active_unloads == 0:
            ev = self._active_unloads_drained_event
            if ev is not None:
                ev.set()

    async def wait_for_active_unloads(
        self,
        *,
        timeout: float = PLUGIN_SHUTDOWN_TIMEOUT,
    ) -> bool:
        """Wait up to ``timeout`` seconds for all in-flight tenant unload operations to finish."""
        if self._active_unload_ops == 0:
            return True
        return bool(
            await self._run_on_owner_loop(
                lambda: self._wait_for_active_unloads_on_owner_loop(timeout=timeout)
            )
        )

    async def _wait_for_active_unloads_on_owner_loop(
        self,
        *,
        timeout: float = PLUGIN_SHUTDOWN_TIMEOUT,
    ) -> bool:
        if self._active_unload_ops == 0:
            return True
        ev = self._get_unloads_drained_event()
        if self._active_unload_ops == 0:
            ev.set()
            return True
        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(0.05, float(timeout))
        while self._active_unload_ops > 0:
            remaining_budget = deadline - loop.time()
            if remaining_budget <= 0:
                return False
            if ev.is_set():
                ev.clear()
            try:
                await asyncio.wait_for(ev.wait(), timeout=remaining_budget)
            except (asyncio.TimeoutError, TimeoutError):
                return self._active_unload_ops == 0
        return True

    def _pool_policy(self) -> PoolPolicy:
        policy = self._policy_store.get_pool(self.pool_id)
        if policy is not None:
            self._last_known_policy = policy
            return policy
        if self._last_known_policy is not None:
            return self._last_known_policy
        return PoolPolicy(pool_id=self.pool_id)

    def _thresholds(self) -> dict[str, float | int]:
        policy = self._pool_policy()
        return WATCHDOG_THRESHOLDS.get(policy.watchdog_sensitivity, WATCHDOG_THRESHOLDS["standard"])

    def _profile_for(self, plugin_id: str) -> TenantWatchdogProfile:
        profile = self._profiles.get(plugin_id)
        if profile is None:
            profile = TenantWatchdogProfile(plugin_id=plugin_id, pool_id=self.pool_id)
            self._profiles[plugin_id] = profile
        return profile

    def telemetry_snapshot(self) -> dict[str, Any]:
        with self._tenants_lock:
            plugin_ids = sorted(self._tenants.keys())
        return {
            "pool_id": self.pool_id,
            "pid": self.pid,
            "alive": self.is_alive(),
            "plugin_ids": plugin_ids,
            "plugin_count": len(plugin_ids),
            "event_loop_lag_ms_p95": round(self._last_lag_p95_ms, 2),
            "effective_watchdog_sensitivity": self._effective_sensitivity,
            "pending_policy_sync": self._pending_policy_sync,
            "tenants": {pid: prof.to_dict() for pid, prof in sorted(self._profiles.items())},
        }

    async def _record_fault_event_safe(
        self,
        *,
        plugin_id: str,
        plugin_version: str,
        event_code: DemotionReasonCode,
        metrics_summary: dict[str, Any],
    ) -> None:
        """Persist a desensitized fault event without ever blocking crash/watchdog recovery."""
        try:
            await self._policy_store.arecord_fault_event(
                plugin_id=plugin_id,
                plugin_version=plugin_version,
                event_code=event_code,
                metrics_summary=metrics_summary,
            )
        except Exception as exc:
            self.logger.warning(
                "Failed to record desensitized fault event for '{}' ({}): {}",
                plugin_id,
                event_code,
                type(exc).__name__,
            )

    def _detach_dead_tenants_locked(
        self,
        exitcode: int | None,
        *,
        exclude_plugin_id: str | None = None,
        only_worker_gen: int | None = None,
    ) -> list[SharedPluginHost]:
        """Mark and detach bound tenants from a crashed or dead worker before spawning a replacement."""
        affected: list[SharedPluginHost] = []
        with self._tenants_lock:
            entries = list(self._tenants.items())
            for pid, host in entries:
                if exclude_plugin_id is not None and pid == exclude_plugin_id:
                    continue
                if (
                    only_worker_gen is not None
                    and host._worker_gen is not None
                    and host._worker_gen != only_worker_gen
                ):
                    continue
                self._tenants.pop(pid, None)
                affected.append(host)
        for host in affected:
            self.clear_cold_start_deadline(host.plugin_id)
            host._loaded = False
            host._worker_gen = None
            host._crashed_exitcode = exitcode if exitcode is not None else -1
            host._revoke_model_gateway_access()
            host._revoke_service_access()
            host._clear_host_bus_subscriptions()
        return affected

    async def _ensure_worker_started_locked(
        self,
        *,
        timeout: float,
        incoming_plugin_id: str | None = None,
    ) -> None:
        if (
            self.is_alive()
            and self._control_transport is not None
            and self._tainted_worker_gen != self._worker_gen
        ):
            return

        # Shared crash handoff: if a previous worker died between monitor ticks,
        # detach and schedule recovery for its old tenants BEFORE spawning a replacement.
        stale_proc = self._process
        dead_tenants: list[SharedPluginHost] = []
        dead_exitcode: int | None = None
        if stale_proc is not None and not stale_proc.is_alive() and not self._stopping_worker:
            dead_exitcode = stale_proc.exitcode
            dead_tenants = self._detach_dead_tenants_locked(
                dead_exitcode,
                exclude_plugin_id=incoming_plugin_id,
                only_worker_gen=self._worker_gen,
            )

        prev_exited = await self._cleanup_worker_resources_locked(join_timeout=1.0)
        if not prev_exited:
            raise RuntimeError(
                f"Previous shared worker process for pool '{self.pool_id}' failed to exit"
            )
        self._tainted_worker_gen = None
        if dead_tenants:
            self._manager.spawn_recovery_task(
                self._finalize_worker_crash_handoff(dead_tenants, dead_exitcode),
                name=f"shared-crash-handoff:{self.pool_id}",
            )
        self._stopping_worker = False
        self._starting_worker = True

        loop = asyncio.get_running_loop()
        self._owner_loop = loop
        transport: HostTransport | None = None
        creation_cancelled = threading.Event()
        start_task: asyncio.Task[None] | None = None
        try:
            transport = HostTransport()
            context = multiprocessing
            if sys.platform == "darwin" and multiprocessing.get_start_method() == "fork":
                context = multiprocessing.get_context("spawn")
            stop_event = context.Event()
            policy = await asyncio.to_thread(self._pool_policy)
            thresholds = WATCHDOG_THRESHOLDS.get(
                policy.watchdog_sensitivity,
                WATCHDOG_THRESHOLDS["standard"],
            )
            worker_options = {
                "soft_lag_ms": float(thresholds["soft_lag_ms"]),
                "severe_block_ms": float(thresholds["severe_block_ms"]),
                "catastrophic_block_ms": float(thresholds["catastrophic_block_ms"]),
            }
            proc = context.Process(
                target=_shared_worker_process_runner,
                args=(
                    self.pool_id,
                    transport.downlink_endpoint,
                    transport.uplink_endpoint,
                    getattr(transport, "uplink_token", ""),
                    stop_event,
                    worker_options,
                ),
                kwargs={
                    "control_message_uplink_endpoint": transport.message_uplink_endpoint,
                },
                daemon=False,
            )

            self._worker_gen += 1
            cur_gen = self._worker_gen
            ready_future: asyncio.Future[Any] = loop.create_future()
            self._pending_control[WORKER_READY_REQ_ID] = ready_future
            self._control_transport = transport
            self._stop_event = stop_event
            self._process = proc
            self._last_worker_heartbeat = time.monotonic()
            self._uplink_task = asyncio.create_task(
                self._consume_control_uplink(transport),
                name=f"shared-pool-uplink:{self.pool_id}",
                context=contextvars.Context(),
            )

            _refresh_child_storage_layout_env(self.logger)
            raw_worker_timeout = float(timeout)
            if raw_worker_timeout <= 0:
                raise TimeoutError(
                    f"Shared worker pool '{self.pool_id}' startup deadline expired before launch"
                )
            deadline = time.monotonic() + raw_worker_timeout
            start_task = asyncio.create_task(
                asyncio.to_thread(
                    process_creation.start,
                    proc,
                    deadline=deadline,
                    cancel_event=creation_cancelled,
                ),
                name=f"shared-pool-start:{self.pool_id}",
            )
            await asyncio.shield(start_task)
            # Start process liveness monitoring only AFTER process_creation.start()
            # returns so lock wait time before proc.start() cannot falsely report a crash.
            self._last_worker_heartbeat = time.monotonic()
            self._monitor_task = asyncio.create_task(
                self._monitor_worker_process(proc, worker_gen=cur_gen),
                name=f"shared-pool-monitor:{self.pool_id}",
                context=contextvars.Context(),
            )
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(
                    f"Shared worker pool '{self.pool_id}' startup deadline expired before WORKER_READY"
                )
            ready = await asyncio.wait_for(ready_future, timeout=remaining)
            if not isinstance(ready, Mapping) or not ready.get("success", False):
                err = (
                    str(ready.get("error") or "shared worker failed to become ready")
                    if isinstance(ready, Mapping)
                    else "shared worker failed to become ready"
                )
                raise RuntimeError(err)
            self._effective_thresholds = dict(thresholds)
            self._effective_sensitivity = policy.watchdog_sensitivity
            self._last_worker_heartbeat = time.monotonic()

            # Reconcile any policy update that arrived while the worker was booting.
            # Schedule live push off the tenant startup critical path so policy sync
            # cannot consume the tenant's startup deadline.
            latest_policy = await asyncio.to_thread(self._pool_policy)
            deferred_policy: PoolPolicy | None = None
            deferred_version: int | None = None
            pending = self._pending_policy
            if self._pending_policy_sync and pending is not None:
                pending_ver, pending_pol = pending
                if pending_ver == self._policy_sync_version:
                    deferred_version = pending_ver
                    deferred_policy = pending_pol
            elif latest_policy.watchdog_sensitivity != self._effective_sensitivity:
                self._policy_sync_version += 1
                deferred_policy = latest_policy
                deferred_version = self._policy_sync_version
            if deferred_policy is not None and deferred_version is not None:
                self._pending_policy_sync = True
                self._pending_policy = (deferred_version, deferred_policy)
                self._starting_worker = False
                self._spawn_background_task(
                    self._apply_policy_update_on_owner_loop(
                        deferred_policy,
                        sync_version=deferred_version,
                    ),
                    name=f"shared-policy-sync:{self.pool_id}",
                )
            else:
                self._applied_policy_version = max(
                    self._applied_policy_version,
                    self._policy_sync_version,
                )
                self._pending_policy_sync = False
                self._pending_policy = None
                self._starting_worker = False

            self.logger.info(
                "Shared worker pool '{}' started (pid: {}, gen: {})",
                self.pool_id,
                proc.pid,
                self._worker_gen,
            )
        except BaseException:
            creation_cancelled.set()
            if start_task is not None and not start_task.done():
                # Wait shielded until process_creation.start() either aborts via
                # cancel_event before launching or finishes proc.start() so cleanup
                # never drops an in-flight process handle and leaks an unmanaged worker.
                while not start_task.done():
                    try:
                        await asyncio.shield(start_task)
                    except asyncio.CancelledError:
                        continue
                    except Exception:
                        break
            elif start_task is not None:
                try:
                    start_task.exception()
                except asyncio.CancelledError:
                    pass
            self._starting_worker = False
            self._pending_control.pop(WORKER_READY_REQ_ID, None)
            if self._control_transport is None and transport is not None:
                try:
                    transport.close()
                except Exception:
                    pass
            await self._cleanup_worker_resources_locked(join_timeout=2.0)
            raise
        finally:
            self._starting_worker = False

    async def _send_control_request(
        self,
        cmd_type: str,
        payload: dict[str, Any],
        *,
        timeout: float = _WORKER_CONTROL_TIMEOUT_SECONDS,
    ) -> dict[str, Any]:
        transport = self._control_transport
        if transport is None or not self.is_alive():
            raise RuntimeError(f"Shared worker pool '{self.pool_id}' is not running")
        raw_timeout = float(timeout)
        if raw_timeout <= 0:
            raise asyncio.TimeoutError(f"Control request '{cmd_type}' timed out before send")
        req_id = str(uuid.uuid4())
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[Any] = loop.create_future()
        self._pending_control[req_id] = fut
        wire = {"type": cmd_type, "req_id": req_id, **payload}
        budget = raw_timeout
        try:
            async with asyncio.timeout(budget):
                await transport.send_command(wire)
                result = await fut
            self._last_worker_heartbeat = time.monotonic()
            return dict(result) if isinstance(result, Mapping) else {"success": False, "error": "invalid reply"}
        finally:
            self._pending_control.pop(req_id, None)

    async def _consume_control_uplink(self, transport: HostTransport) -> None:
        while self._control_transport is transport:
            try:
                item = await transport.recv(timeout_ms=250)
            except asyncio.CancelledError:
                break
            except Exception:
                if self._stopping_worker or self._control_transport is not transport:
                    break
                await asyncio.sleep(0.05)
                continue
            if item is None:
                continue
            ch, payload = item
            if ch == CH_RES and isinstance(payload, dict):
                self._last_worker_heartbeat = time.monotonic()
                req_id = payload.get("req_id")
                fut = self._pending_control.get(str(req_id or ""))
                if fut is not None and not fut.done():
                    fut.set_result(payload)
            elif ch == CH_STS and isinstance(payload, dict):
                msg_type = payload.get("type")
                if msg_type == WORKER_HEARTBEAT_TYPE:
                    if payload.get("cold_start_active") is True:
                        cs_pid = str(payload.get("plugin_id") or "").strip()
                        now = time.monotonic()
                        if cs_pid and now < self._cold_start_deadline_for(self._worker_gen, cs_pid, now):
                            self._last_worker_heartbeat = now
                    else:
                        self._last_worker_heartbeat = time.monotonic()
                        if isinstance(payload.get("p95_lag_ms"), (int, float)):
                            self._last_lag_p95_ms = float(payload["p95_lag_ms"])
                elif msg_type == WATCHDOG_EVENT_TYPE:
                    self._handle_watchdog_event(payload)

    async def _monitor_worker_process(self, proc: Any, *, worker_gen: int | None = None) -> None:
        while self._process is proc and not self._stopping_worker:
            try:
                await asyncio.sleep(0.25)
            except asyncio.CancelledError:
                break
            if self._process is not proc or self._stopping_worker:
                break
            if not proc.is_alive():
                exitcode = proc.exitcode
                # Fail any waiting control requests immediately.
                for fut in list(self._pending_control.values()):
                    if not fut.done():
                        fut.set_exception(
                            RuntimeError(
                                f"Shared worker pool '{self.pool_id}' exited unexpectedly (exitcode={exitcode})"
                            )
                        )
                self._pending_control.clear()
                if self._tenants:
                    self._manager.spawn_recovery_task(
                        self._handle_unexpected_worker_crash(proc, exitcode),
                        name=f"shared-crash-monitor:{self.pool_id}",
                    )
                break
            # Out-of-loop heartbeat timeout failsafe: catches hung worker processes
            # whose asyncio loop cannot make progress. Legitimate sync cold-start
            # blocks keep heartbeats alive via explicit out-of-loop cold_start_active
            # pings bounded by that plugin's startup deadline, so async roommates
            # never mask runtime pool stalls.
            if self._tenants and self._last_worker_heartbeat > 0.0 and not self._recycle_in_progress:
                now = time.monotonic()
                cat_ms = float(self._effective_thresholds.get("catastrophic_block_ms", 1000.0))
                stall_limit_s = max((cat_ms / 1000.0) * 3.0, 10.0)
                if (now - self._last_worker_heartbeat) >= stall_limit_s:
                    self.logger.warning(
                        "Shared worker pool '{}' missed heartbeats for {:.1f}s; recycling hung worker",
                        self.pool_id,
                        now - self._last_worker_heartbeat,
                    )
                    self._manager.spawn_recovery_task(
                        self._recycle_worker_and_recover(
                            reason="worker_stall_recovery",
                            blamed_plugin_id=None,
                            blamed_reason=None,
                            blamed_evidence=None,
                        ),
                        name=f"shared-heartbeat-stall:{self.pool_id}",
                    )
                    break

    def _spawn_background_task(self, coro: Awaitable[Any], *, name: str) -> None:
        # Use a clean Context so background pool tasks never inherit an HTTP
        # request's bounded_operation_wait budget.
        task = asyncio.create_task(coro, name=name, context=contextvars.Context())
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)

    def _schedule_idle_worker_cleanup(self) -> None:
        """Schedule a non-blocking owner-loop check to stop an idle worker if the pool is empty."""
        if self._idle_cleanup_scheduled:
            return
        with self._tenants_lock:
            has_members = bool(self._tenants or self._pending_admissions)
        if has_members:
            return
        if (
            self._process is None
            and self._control_transport is None
            and not self._starting_worker
        ):
            return
        self._idle_cleanup_scheduled = True

        async def _cleanup_if_still_idle() -> None:
            cleared = False
            try:
                async with self._get_lock():
                    self._idle_cleanup_scheduled = False
                    cleared = True
                    with self._tenants_lock:
                        no_tenants = not self._tenants and not self._pending_admissions
                    if (
                        no_tenants
                        and self._active_unloads == 0
                        and not self._starting_worker
                        and (self._process is not None or self._control_transport is not None)
                    ):
                        await self._stop_worker_locked(timeout=2.0)
            finally:
                if not cleared:
                    self._idle_cleanup_scheduled = False

        self._spawn_background_task(
            _cleanup_if_still_idle(),
            name=f"shared-idle-cleanup:{self.pool_id}",
        )

    def _handle_watchdog_event(self, payload: dict[str, Any]) -> None:
        kind = str(payload.get("kind") or "soft_lag")
        plugin_id = str(payload.get("plugin_id") or "").strip()
        duration_ms = float(payload.get("duration_ms") or 0.0)
        p95_lag_ms = float(payload.get("p95_lag_ms") or 0.0)
        handler = str(payload.get("handler") or "")
        catastrophic = bool(payload.get("catastrophic", False))
        attributed = bool(payload.get("attributed", bool(plugin_id)))
        self._last_lag_p95_ms = p95_lag_ms

        # Out-of-loop stall detected while the shared asyncio loop cannot run:
        # recycle the hung worker immediately; only record version-bound demotion
        # when attribution to an active tenant step is reliable.
        if kind == "loop_stall" or (kind == "sustained_blocking" and not (attributed and plugin_id)):
            self._manager.spawn_recovery_task(
                self._recycle_worker_and_recover(
                    reason="worker_stall_recovery",
                    blamed_plugin_id=None,
                    blamed_reason=None,
                    blamed_evidence=None,
                ),
                name=f"shared-stall-recycle:{self.pool_id}",
            )
            return

        if not plugin_id:
            return

        if kind == "sustained_blocking":
            profile = self._profile_for(plugin_id)
            active_host = self._tenants.get(plugin_id) or self._unloading_tenants.get(plugin_id)
            if active_host is not None:
                profile.sync_version(
                    active_host.plugin_version,
                    install_channel=active_host.install_channel,
                )
            profile.blocking_events_count += 1
            profile.severe_blocking_count += 1
            profile.max_blocking_ms = max(profile.max_blocking_ms, duration_ms)
            profile.last_handler = handler or profile.last_handler
            profile.last_event_at = time.time()
            profile.event_loop_lag_ms_p95 = p95_lag_ms
            evidence = {
                "duration_ms": round(duration_ms, 2),
                "p95_lag_ms": round(p95_lag_ms, 2),
                "catastrophic": True,
                "sustained_stall": True,
            }
            self._manager.spawn_recovery_task(
                self._recycle_worker_and_recover(
                    reason="worker_stall_recovery",
                    blamed_plugin_id=plugin_id,
                    blamed_reason="event_loop_blocking_demotion",
                    blamed_evidence=evidence,
                ),
                name=f"shared-sustained-recycle:{self.pool_id}:{plugin_id}",
            )
            return

        self._last_worker_heartbeat = time.monotonic()
        profile = self._profile_for(plugin_id)
        active_host = self._tenants.get(plugin_id) or self._unloading_tenants.get(plugin_id)
        if active_host is not None:
            profile.sync_version(
                active_host.plugin_version,
                install_channel=active_host.install_channel,
            )
        profile.blocking_events_count += 1
        profile.max_blocking_ms = max(profile.max_blocking_ms, duration_ms)
        profile.last_handler = handler or profile.last_handler
        profile.last_event_at = time.time()
        profile.event_loop_lag_ms_p95 = p95_lag_ms

        if kind != "severe_blocking":
            # Decision 2A: mild/occasional lag records telemetry only; never auto-demotes.
            profile.soft_warnings_count += 1
            return

        profile.severe_blocking_count += 1
        now = time.monotonic()
        thresholds = self._effective_thresholds or WATCHDOG_THRESHOLDS["standard"]
        window_s = float(thresholds["severe_window_seconds"])
        required_count = int(thresholds["severe_count_window"])
        profile.severe_timestamps.append(now)
        while profile.severe_timestamps and (now - profile.severe_timestamps[0]) > window_s:
            profile.severe_timestamps.popleft()

        if catastrophic or len(profile.severe_timestamps) >= required_count:
            evidence = {
                "duration_ms": round(duration_ms, 2),
                "severe_count_in_window": len(profile.severe_timestamps),
                "p95_lag_ms": round(p95_lag_ms, 2),
                "catastrophic": catastrophic,
            }
            self._trigger_auto_demotion(
                plugin_id,
                reason_code="event_loop_blocking_demotion",
                evidence=evidence,
                migrate_now=True,
            )

    def _can_auto_demote(self, plugin_id: str) -> bool:
        policy = self._pool_policy()
        if not policy.auto_demote:
            return False
        snap = self._policy_store.snapshot()
        override = snap.user_overrides.get(plugin_id)
        if override is not None and override.lock_assignment:
            return False
        return True

    def _resolve_tenant_identity(self, plugin_id: str) -> tuple[str, str]:
        """Return ``(plugin_version, install_channel)`` even while/after a tenant detaches for unload."""
        with self._tenants_lock:
            host = self._tenants.get(plugin_id) or self._unloading_tenants.get(plugin_id)
        profile = self._profiles.get(plugin_id)
        if host is not None:
            version = host.plugin_version or (profile.plugin_version if profile is not None else "")
            channel = host.install_channel or (profile.install_channel if profile is not None else "")
            return version, channel
        if profile is not None:
            return profile.plugin_version, profile.install_channel
        return "", ""

    def _trigger_auto_demotion(
        self,
        plugin_id: str,
        *,
        reason_code: DemotionReasonCode,
        evidence: dict[str, Any],
        migrate_now: bool,
    ) -> None:
        plugin_version, install_channel = self._resolve_tenant_identity(plugin_id)

        async def _persist_and_migrate() -> None:
            try:
                allowed = await asyncio.to_thread(self._can_auto_demote, plugin_id)
                if not allowed:
                    self.logger.info(
                        "Watchdog observed {} for locked/non-demoting plugin '{}' in pool '{}'; recording telemetry only",
                        reason_code,
                        plugin_id,
                        self.pool_id,
                    )
                    return
                await self._policy_store.arecord_demotion(
                    plugin_id,
                    plugin_version=plugin_version,
                    reason_code=reason_code,
                    pool_id=self.pool_id,
                    evidence=evidence,
                )
                if install_channel == "market":
                    await self._record_fault_event_safe(
                        plugin_id=plugin_id,
                        plugin_version=plugin_version,
                        event_code=reason_code,
                        metrics_summary=evidence,
                    )
                if migrate_now:
                    handler = self._manager.get_migration_handler()
                    if handler is not None:
                        await handler(plugin_id, reason_code)
            except Exception:
                self.logger.exception(
                    "Failed to record/migrate watchdog demotion for '{}' ({})",
                    plugin_id,
                    reason_code,
                )
            finally:
                self._demotion_in_progress.discard(plugin_id)

        if plugin_id in self._demotion_in_progress:
            return
        self._demotion_in_progress.add(plugin_id)
        self._manager.spawn_recovery_task(
            _persist_and_migrate(),
            name=f"shared-demote:{self.pool_id}:{plugin_id}",
        )

    async def _recycle_worker_and_recover(
        self,
        *,
        reason: str,
        blamed_plugin_id: str | None,
        blamed_reason: DemotionReasonCode | None,
        blamed_evidence: dict[str, Any] | None,
    ) -> None:
        """Tear down a tainted or stalled worker and recover every active tenant."""
        if self._recycle_in_progress:
            return
        self._recycle_in_progress = True
        try:
            blamed_version = ""
            blamed_channel = ""
            async with self._get_lock():
                if self._stopping_worker:
                    return
                if blamed_plugin_id:
                    blamed_version, blamed_channel = self._resolve_tenant_identity(blamed_plugin_id)
                affected = self._detach_dead_tenants_locked(
                    exitcode=-1,
                    only_worker_gen=self._worker_gen,
                )
                await self._stop_worker_locked(timeout=2.0)

            to_recover: list[tuple[str, str]] = []
            if blamed_plugin_id and blamed_reason is not None:
                plugin_version = blamed_version
                install_channel = blamed_channel
                if await asyncio.to_thread(self._can_auto_demote, blamed_plugin_id):
                    try:
                        await self._policy_store.arecord_demotion(
                            blamed_plugin_id,
                            plugin_version=plugin_version,
                            reason_code=blamed_reason,
                            pool_id=self.pool_id,
                            evidence=blamed_evidence or {},
                        )
                    except Exception as exc:
                        self.logger.warning(
                            "Failed to persist demotion during recycle for '{}': {}",
                            blamed_plugin_id,
                            type(exc).__name__,
                        )
                    if install_channel == "market":
                        await self._record_fault_event_safe(
                            plugin_id=blamed_plugin_id,
                            plugin_version=plugin_version,
                            event_code=blamed_reason,
                            metrics_summary=blamed_evidence or {},
                        )

            for host in affected:
                host_reason = (
                    blamed_reason
                    if blamed_plugin_id and host.plugin_id == blamed_plugin_id and blamed_reason is not None
                    else reason
                )
                to_recover.append((host.plugin_id, host_reason))

            handler = self._manager.get_migration_handler()
            if handler is not None:
                for pid, rec_reason in to_recover:
                    self._manager.spawn_recovery_task(
                        handler(pid, rec_reason),
                        name=f"shared-recycle-recover:{self.pool_id}:{pid}",
                    )
        finally:
            self._recycle_in_progress = False

    async def _handle_unexpected_worker_crash(self, dead_proc: Any, exitcode: int | None) -> None:
        async with self._get_lock():
            if self._process is not dead_proc or self._stopping_worker:
                return
            affected = self._detach_dead_tenants_locked(
                exitcode,
                only_worker_gen=self._worker_gen,
            )
            await self._cleanup_worker_resources_locked(join_timeout=0.5)

        if not affected:
            return
        await self._finalize_worker_crash_handoff(affected, exitcode)

    async def _finalize_worker_crash_handoff(
        self,
        affected: list[SharedPluginHost],
        exitcode: int | None,
    ) -> None:
        """Record crash suspect demotions (fault-isolated) and schedule recovery for all tenants."""
        if not affected:
            return
        now = time.monotonic()
        sole_tenant = len(affected) == 1
        thresholds = await asyncio.to_thread(self._thresholds)
        crash_threshold = 1 if sole_tenant else int(thresholds["crash_suspect_threshold"])
        to_recover: list[tuple[str, str]] = []

        for host in affected:
            is_suspect = (
                sole_tenant
                or host._in_flight_count > 0
                or (
                    host._loaded_at is not None
                    and (now - host._loaded_at) <= _CRASH_RECENT_LOAD_WINDOW_SECONDS
                )
            )
            reason = "worker_crash_recovery"
            if is_suspect:
                strike_key = (host.plugin_id, host.plugin_version)
                strikes = self._crash_strikes.get(strike_key, 0) + 1
                self._crash_strikes[strike_key] = strikes
                profile = self._profile_for(host.plugin_id)
                profile.crash_strikes = strikes
                if strikes >= crash_threshold and await asyncio.to_thread(
                    self._can_auto_demote, host.plugin_id
                ):
                    evidence = {
                        "exitcode": int(exitcode if exitcode is not None else -1),
                        "strikes": strikes,
                        "sole_tenant": sole_tenant,
                    }
                    try:
                        await self._policy_store.arecord_demotion(
                            host.plugin_id,
                            plugin_version=host.plugin_version,
                            reason_code="crash_suspect",
                            pool_id=self.pool_id,
                            evidence=evidence,
                        )
                        reason = "crash_suspect"
                    except Exception as exc:
                        self.logger.warning(
                            "Failed to persist crash demotion for '{}': {}",
                            host.plugin_id,
                            type(exc).__name__,
                        )
                    if host.install_channel == "market":
                        await self._record_fault_event_safe(
                            plugin_id=host.plugin_id,
                            plugin_version=host.plugin_version,
                            event_code="crash_suspect",
                            metrics_summary=evidence,
                        )
            to_recover.append((host.plugin_id, reason))

        handler = self._manager.get_migration_handler()
        if handler is not None:
            for plugin_id, reason in to_recover:
                self._manager.spawn_recovery_task(
                    handler(plugin_id, reason),
                    name=f"shared-crash-recover:{self.pool_id}:{plugin_id}",
                )

    async def load_tenant(
        self,
        host: SharedPluginHost,
        load_payload: dict[str, Any],
        *,
        timeout: float = _WORKER_START_TIMEOUT_SECONDS,
        cold_start_deadline: float | None = None,
        startup_deadline: float | None = None,
    ) -> dict[str, Any]:
        return await self._run_on_owner_loop(
            lambda: self._load_tenant_on_owner_loop(
                host,
                load_payload,
                timeout=timeout,
                cold_start_deadline=cold_start_deadline,
                startup_deadline=startup_deadline,
            )
        )

    async def _load_tenant_on_owner_loop(
        self,
        host: SharedPluginHost,
        load_payload: dict[str, Any],
        *,
        timeout: float = _WORKER_START_TIMEOUT_SECONDS,
        cold_start_deadline: float | None = None,
        startup_deadline: float | None = None,
    ) -> dict[str, Any]:
        now = time.monotonic()
        if startup_deadline is not None:
            deadline = float(startup_deadline)
        elif cold_start_deadline is not None:
            deadline = min(now + max(0.0, float(timeout)), float(cold_start_deadline))
        else:
            deadline = now + max(0.0, float(timeout))
        if deadline - now <= 0:
            raise TimeoutError(f"startup deadline expired before loading '{host.plugin_id}'")

        if host._startup_aborted:
            raise asyncio.CancelledError(f"startup aborted before loading '{host.plugin_id}'")

        # Synchronize policy-existence, pool-generation, and tenant slot admission
        # under TenantPolicyStore._lock WITHOUT holding self._get_lock(), so a slow
        # policy-store write or cancelled startup never blocks concurrent pool
        # unloads/shutdowns. An inner admit_state_lock coordinates atomic cancel /
        # deadline fencing between the caller loop and the admission worker thread.
        admit_state_lock = threading.Lock()
        admit_cancelled_flag = False
        admit_committed = False

        def _admit_tenant_locked(policy: PoolPolicy | None) -> str | None:
            nonlocal admit_committed
            with admit_state_lock:
                if admit_cancelled_flag or host._startup_aborted:
                    return "startup_aborted"
                if time.monotonic() >= deadline:
                    return "startup_timeout"
                if self._retired or self._manager.get_pool(self.pool_id) is not self:
                    return "pool_retired"
                if policy is None:
                    with self._tenants_lock:
                        no_tenants = not self._tenants and not self._pending_admissions
                    if (
                        no_tenants
                        and self._active_unloads == 0
                        and self._active_unload_ops == 0
                        and not self.is_alive()
                        and not self._starting_worker
                    ):
                        self._retired = True
                        self._manager._evict_if_same(self.pool_id, self)
                    return "pool_policy_deleted"
                if (
                    host._expected_pool_instance_id is not None
                    and policy.pool_instance_id != host._expected_pool_instance_id
                ):
                    return "pool_generation_changed"
                with self._tenants_lock:
                    occupied = set(self._tenants.keys()) | set(self._pending_admissions.keys())
                    if host.plugin_id not in occupied and len(occupied) >= policy.max_plugins:
                        raise PoolCapacityFullError(host.plugin_id, self.pool_id, policy.max_plugins)
                    # Scope crash-suspect strikes and severe-blocking history to the loaded version
                    # so upgrading a plugin resets prior-version observations.
                    for stale_key in [
                        k for k in self._crash_strikes
                        if k[0] == host.plugin_id and k[1] != host.plugin_version
                    ]:
                        self._crash_strikes.pop(stale_key, None)
                    profile = self._profile_for(host.plugin_id)
                    profile.sync_version(
                        host.plugin_version,
                        install_channel=host.install_channel,
                    )
                    profile.crash_strikes = self._crash_strikes.get((host.plugin_id, host.plugin_version), 0)
                    # Reserve in _pending_admissions until promoted under self._get_lock()
                    # with a live worker_gen, so crash handoff for an older worker never
                    # detaches an unbound incoming startup reservation.
                    self._pending_admissions[host.plugin_id] = host
                    admit_committed = True
                    host._admission_rolled_back = False
                return None

        admit_task = asyncio.create_task(
            asyncio.to_thread(
                self._policy_store.run_with_pool_lock,
                self.pool_id,
                _admit_tenant_locked,
            ),
            name=f"shared-admit-tenant:{self.pool_id}:{host.plugin_id}",
            context=contextvars.Context(),
        )
        self._background_tasks.add(admit_task)

        def _finish_admit_task(task: asyncio.Task[Any]) -> None:
            self._background_tasks.discard(task)
            if not task.cancelled():
                task.exception()

        admit_task.add_done_callback(_finish_admit_task)

        def _rollback_pending_reservation() -> None:
            self.clear_cold_start_deadline(host.plugin_id)
            host._worker_gen = None
            with self._tenants_lock:
                if self._pending_admissions.get(host.plugin_id) is host:
                    self._pending_admissions.pop(host.plugin_id, None)
                if self._tenants.get(host.plugin_id) is host:
                    self._tenants.pop(host.plugin_id, None)
                no_tenants = not self._tenants and not self._pending_admissions
            host._admission_rolled_back = True
            if no_tenants:
                self._schedule_idle_worker_cleanup()

        def _abort_admission() -> None:
            nonlocal admit_cancelled_flag
            host._startup_aborted = True
            host._admission_rolled_back = True
            with admit_state_lock:
                admit_cancelled_flag = True
                was_committed = admit_committed
            if was_committed:
                _rollback_pending_reservation()

        admit_budget = deadline - time.monotonic()
        if admit_budget <= 0:
            _abort_admission()
            raise TimeoutError(f"startup deadline expired before loading '{host.plugin_id}'")
        try:
            reject_reason = await asyncio.wait_for(asyncio.shield(admit_task), timeout=admit_budget)
        except asyncio.CancelledError:
            _abort_admission()
            raise asyncio.CancelledError(f"startup aborted during admission for '{host.plugin_id}'") from None
        except (asyncio.TimeoutError, TimeoutError):
            _abort_admission()
            raise TimeoutError(f"startup deadline expired during admission for '{host.plugin_id}'") from None

        if reject_reason == "startup_aborted":
            host._admission_rolled_back = True
            raise asyncio.CancelledError(f"startup aborted before loading '{host.plugin_id}'")
        if reject_reason == "startup_timeout":
            host._admission_rolled_back = True
            raise TimeoutError(f"startup deadline expired during admission for '{host.plugin_id}'")
        if reject_reason is not None:
            host._admission_rolled_back = True
            raise PoolUnavailableError(host.plugin_id, self.pool_id, reject_reason)

        # Wait for any in-flight UNLOAD_PLUGIN RPC on this pool to settle (so an
        # unclean unload recycles the tainted worker before we bind to it) and
        # acquire self._get_lock() within the remaining startup deadline.
        while True:
            if self._active_unloads > 0:
                unload_budget = deadline - time.monotonic()
                if unload_budget <= 0:
                    _rollback_pending_reservation()
                    raise TimeoutError(
                        f"startup deadline expired waiting for active unloads for '{host.plugin_id}'"
                    )
                unloads_ev = self._get_active_unloads_drained_event()
                if self._active_unloads > 0:
                    if unloads_ev.is_set():
                        unloads_ev.clear()
                    try:
                        await asyncio.wait_for(unloads_ev.wait(), timeout=unload_budget)
                    except (asyncio.TimeoutError, TimeoutError):
                        _rollback_pending_reservation()
                        raise TimeoutError(
                            f"startup deadline expired waiting for active unloads for '{host.plugin_id}'"
                        ) from None
                    except BaseException:
                        _rollback_pending_reservation()
                        raise
                continue

            lock = self._get_lock()
            lock_budget = deadline - time.monotonic()
            if lock_budget <= 0:
                _rollback_pending_reservation()
                raise TimeoutError(
                    f"startup deadline expired waiting for shared pool lock for '{host.plugin_id}'"
                )
            acquire_task = asyncio.create_task(lock.acquire())
            released_on_abort = False

            def _release_if_late_acquired(
                task: asyncio.Task[bool],
                *,
                _lock: asyncio.Lock = lock,
            ) -> None:
                nonlocal released_on_abort
                if not released_on_abort and not task.cancelled() and task.exception() is None:
                    released_on_abort = True
                    _lock.release()

            try:
                await asyncio.wait_for(asyncio.shield(acquire_task), timeout=lock_budget)
            except BaseException as exc:
                if acquire_task.done():
                    _release_if_late_acquired(acquire_task)
                else:
                    acquire_task.add_done_callback(_release_if_late_acquired)
                    acquire_task.cancel()
                _rollback_pending_reservation()
                if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
                    raise TimeoutError(
                        f"startup deadline expired waiting for shared pool lock for '{host.plugin_id}'"
                    ) from None
                raise

            try:
                if self._active_unloads > 0 and self.is_alive():
                    # A new unload began while waiting for lock; yield so it can finish
                    # and recycle a tainted worker before this tenant binds.
                    continue
                try:
                    if host._startup_aborted:
                        raise asyncio.CancelledError(f"startup aborted before loading '{host.plugin_id}'")
                    if self._retired or self._manager.get_pool(self.pool_id) is not self:
                        raise PoolUnavailableError(host.plugin_id, self.pool_id, "pool_retired")
                    with self._tenants_lock:
                        still_reserved = self._pending_admissions.get(host.plugin_id) is host
                    if not still_reserved:
                        raise PoolUnavailableError(host.plugin_id, self.pool_id, "reservation_lost")
                    worker_budget = deadline - time.monotonic()
                    if worker_budget <= 0:
                        raise TimeoutError(
                            f"startup deadline expired before starting shared worker for '{host.plugin_id}'"
                        )
                    await self._ensure_worker_started_locked(
                        timeout=worker_budget,
                        incoming_plugin_id=host.plugin_id,
                    )
                    with self._tenants_lock:
                        if self._pending_admissions.get(host.plugin_id) is not host:
                            raise PoolUnavailableError(host.plugin_id, self.pool_id, "reservation_lost")
                        self._pending_admissions.pop(host.plugin_id, None)
                        host._worker_gen = self._worker_gen
                        self._tenants[host.plugin_id] = host
                    if cold_start_deadline is not None:
                        self.register_cold_start_deadline(
                            host.plugin_id,
                            self._worker_gen,
                            cold_start_deadline,
                        )
                except BaseException:
                    self.clear_cold_start_deadline(host.plugin_id)
                    host._worker_gen = None
                    with self._tenants_lock:
                        if self._pending_admissions.get(host.plugin_id) is host:
                            self._pending_admissions.pop(host.plugin_id, None)
                        if self._tenants.get(host.plugin_id) is host:
                            self._tenants.pop(host.plugin_id, None)
                        no_tenants = not self._tenants and not self._pending_admissions
                    host._admission_rolled_back = True
                    if no_tenants and self._active_unloads == 0:
                        await self._stop_worker_locked(timeout=2.0)
                    raise
                break
            finally:
                lock.release()

        remaining = deadline - time.monotonic()
        if host._startup_aborted or remaining <= 0:
            _rollback_pending_reservation()
            if host._startup_aborted:
                raise asyncio.CancelledError(
                    f"startup aborted before sending LOAD_PLUGIN for '{host.plugin_id}'"
                )
            raise TimeoutError(f"startup deadline expired before sending LOAD_PLUGIN for '{host.plugin_id}'")
        with self._tenants_lock:
            reservation_active = (
                self._tenants.get(host.plugin_id) is host
                and host._worker_gen is not None
                and host._worker_gen == self._worker_gen
            )
        if not reservation_active or self._retired or not self.is_alive():
            self.clear_cold_start_deadline(host.plugin_id)
            with self._tenants_lock:
                if self._pending_admissions.get(host.plugin_id) is host:
                    self._pending_admissions.pop(host.plugin_id, None)
                if self._tenants.get(host.plugin_id) is host:
                    self._tenants.pop(host.plugin_id, None)
                no_tenants = not self._tenants and not self._pending_admissions
            host._worker_gen = None
            host._admission_rolled_back = True
            if no_tenants:
                self._schedule_idle_worker_cleanup()
            raise PoolUnavailableError(
                host.plugin_id,
                self.pool_id,
                "pool_retired" if self._retired else "reservation_lost",
            )
        try:
            host._remote_load_dispatched = True
            result = await self._send_control_request("LOAD_PLUGIN", load_payload, timeout=remaining)
        except Exception:
            self.clear_cold_start_deadline(host.plugin_id)
            async with self._get_lock():
                host._worker_gen = None
                with self._tenants_lock:
                    if self._tenants.get(host.plugin_id) is host:
                        self._tenants.pop(host.plugin_id, None)
                    no_tenants = not self._tenants and not self._pending_admissions
                if no_tenants and self._active_unloads == 0:
                    await self._stop_worker_locked(timeout=2.0)
            raise
        if not result.get("success", False):
            self.clear_cold_start_deadline(host.plugin_id)
            async with self._get_lock():
                host._worker_gen = None
                with self._tenants_lock:
                    if self._tenants.get(host.plugin_id) is host:
                        self._tenants.pop(host.plugin_id, None)
                    no_tenants = not self._tenants and not self._pending_admissions
                if no_tenants and self._active_unloads == 0:
                    await self._stop_worker_locked(timeout=2.0)
        return result

    async def release_reserved_slot(
        self,
        host: SharedPluginHost,
        *,
        timeout: float = 2.0,
    ) -> None:
        """Roll back a reserved pool slot on owner loop without sending ``UNLOAD_PLUGIN`` unless dispatched."""
        await self._run_on_owner_loop(
            lambda: self._release_reserved_slot_on_owner_loop(host, timeout=timeout)
        )

    async def _release_reserved_slot_on_owner_loop(
        self,
        host: SharedPluginHost,
        *,
        timeout: float = 2.0,
    ) -> None:
        if host._remote_load_dispatched:
            await self._unload_tenant_on_owner_loop(host, timeout=timeout)
            return
        self.clear_cold_start_deadline(host.plugin_id, host._worker_gen)
        async with self._get_lock():
            with self._tenants_lock:
                if self._pending_admissions.get(host.plugin_id) is host:
                    self._pending_admissions.pop(host.plugin_id, None)
                if self._tenants.get(host.plugin_id) is host:
                    self._tenants.pop(host.plugin_id, None)
                no_tenants = not self._tenants and not self._pending_admissions
            host._worker_gen = None
            if (
                no_tenants
                and self._active_unloads == 0
                and (self._process is not None or self._control_transport is not None)
            ):
                await self._stop_worker_locked(timeout=min(float(timeout), 2.0))

    async def unload_tenant(
        self,
        host: SharedPluginHost,
        *,
        timeout: float = PLUGIN_SHUTDOWN_TIMEOUT,
    ) -> dict[str, Any] | None:
        return await self._run_on_owner_loop(
            lambda: self._unload_tenant_on_owner_loop(host, timeout=timeout)
        )

    async def _unload_tenant_on_owner_loop(
        self,
        host: SharedPluginHost,
        *,
        timeout: float = PLUGIN_SHUTDOWN_TIMEOUT,
    ) -> dict[str, Any] | None:
        # Shield UNLOAD_PLUGIN plus unclean-unload demotion & worker-recycle recovery
        # through completion so caller cancellation cannot discard lingering-task
        # reports or leave a tainted shared worker running for roommates.
        op_task = asyncio.create_task(
            self._unload_tenant_impl(host, timeout=timeout),
            name=f"shared-unload-tenant:{self.pool_id}:{host.plugin_id}",
            context=contextvars.Context(),
        )
        self._background_tasks.add(op_task)
        op_task.add_done_callback(self._background_tasks.discard)
        cancelled = False
        while not op_task.done():
            try:
                await asyncio.shield(op_task)
            except asyncio.CancelledError:
                cancelled = True
                continue
            except Exception:
                break
        if cancelled:
            if not op_task.cancelled():
                op_task.exception()
            raise asyncio.CancelledError()
        return op_task.result()

    async def _unload_tenant_impl(
        self,
        host: SharedPluginHost,
        *,
        timeout: float = PLUGIN_SHUTDOWN_TIMEOUT,
    ) -> dict[str, Any] | None:
        self._mark_unload_op_started()
        try:
            return await self._unload_tenant_body(host, timeout=timeout)
        finally:
            self._mark_unload_op_finished()

    async def _unload_tenant_body(
        self,
        host: SharedPluginHost,
        *,
        timeout: float = PLUGIN_SHUTDOWN_TIMEOUT,
    ) -> dict[str, Any] | None:
        lingering_count = 0
        unclean_tasks_count = 0
        unload_timed_out = False
        unload_failed = False
        unload_error = ""
        result: dict[str, Any] | None = None
        remaining_roommates: list[SharedPluginHost] = []

        # Detach slot under lock and track active unload so concurrent shutdowns run in parallel
        # without stopping the shared worker while a roommate is still running UNLOAD_PLUGIN.
        # Keep the departing host visible in _unloading_tenants and profile so shutdown-hook
        # watchdog events still attribute plugin_version and install_channel accurately.
        self.clear_cold_start_deadline(host.plugin_id)
        async with self._get_lock():
            with self._tenants_lock:
                if self._tenants.get(host.plugin_id) is host:
                    self._tenants.pop(host.plugin_id, None)
                self._unloading_tenants[host.plugin_id] = host
            profile = self._profile_for(host.plugin_id)
            profile.sync_version(host.plugin_version, install_channel=host.install_channel)
            host._worker_gen = None
            unload_worker_gen = self._worker_gen
            unload_proc = self._process
            should_send_unload = self.is_alive() and self._control_transport is not None
            if should_send_unload:
                self._mark_unload_started()

        unclean_reported = False
        unclean_unload = False
        try:
            if should_send_unload:
                try:
                    result = await self._send_control_request(
                        "UNLOAD_PLUGIN",
                        {"plugin_id": host.plugin_id, "timeout": float(timeout)},
                        timeout=max(1.5, float(timeout) + 1.0),
                    )
                except asyncio.TimeoutError:
                    unload_timed_out = True
                    unload_error = "UNLOAD_PLUGIN timed out"
                    self.logger.warning(
                        "UNLOAD_PLUGIN timed out for '{}' in pool '{}'",
                        host.plugin_id,
                        self.pool_id,
                    )
                except Exception as exc:
                    unload_failed = True
                    unload_error = str(exc) or type(exc).__name__
                    self.logger.warning(
                        "UNLOAD_PLUGIN failed for '{}' in pool '{}': {}",
                        host.plugin_id,
                        self.pool_id,
                        exc,
                    )
                except BaseException:
                    unload_failed = True
                    unload_error = "UNLOAD_PLUGIN interrupted"
                    raise

            # Evaluate unload cleanliness BEFORE releasing the pool lock in finally
            # so an unclean unload recycles the tainted worker atomically before any
            # pending admission in _pending_admissions can reuse it.
            if should_send_unload and not unload_timed_out and not unload_failed:
                if not isinstance(result, Mapping) or result.get("success") is not True:
                    unload_failed = True
                    unload_error = (
                        str(result.get("error") or "UNLOAD_PLUGIN rejected by shared worker")
                        if isinstance(result, Mapping)
                        else "invalid UNLOAD_PLUGIN reply"
                    )
                    self.logger.warning(
                        "UNLOAD_PLUGIN rejected for '{}' in pool '{}': {}",
                        host.plugin_id,
                        self.pool_id,
                        unload_error,
                    )
                else:
                    data = result.get("data")
                    if not isinstance(data, Mapping):
                        unload_failed = True
                        unload_error = "UNLOAD_PLUGIN reply missing data payload"
                    else:
                        if data.get("unloaded") is False:
                            unload_failed = True
                            unload_error = str(data.get("error") or "UNLOAD_PLUGIN reported unloaded=False")
                        if data.get("clean") is False:
                            unclean_reported = True
                        lingering = data.get("lingering_threads")
                        if isinstance(lingering, list) and lingering:
                            lingering_count = len(lingering)
                            profile = self._profile_for(host.plugin_id)
                            profile.lingering_threads_last_unload = lingering_count
                        raw_unclean = data.get("unclean_tasks_count")
                        if isinstance(raw_unclean, int) and raw_unclean > 0:
                            unclean_tasks_count = raw_unclean
            elif isinstance(result, Mapping):
                data = result.get("data")
                if isinstance(data, Mapping):
                    if data.get("clean") is False:
                        unclean_reported = True
                    lingering = data.get("lingering_threads")
                    if isinstance(lingering, list) and lingering:
                        lingering_count = len(lingering)
                        profile = self._profile_for(host.plugin_id)
                        profile.lingering_threads_last_unload = lingering_count
                    raw_unclean = data.get("unclean_tasks_count")
                    if isinstance(raw_unclean, int) and raw_unclean > 0:
                        unclean_tasks_count = raw_unclean
        finally:
            unclean_unload = (
                lingering_count > 0
                or unclean_tasks_count > 0
                or unload_timed_out
                or unload_failed
                or unclean_reported
            )
            async with self._get_lock():
                with self._tenants_lock:
                    if self._unloading_tenants.get(host.plugin_id) is host:
                        self._unloading_tenants.pop(host.plugin_id, None)
                    no_tenants = not self._tenants and not self._pending_admissions
                if should_send_unload:
                    self._mark_unload_finished(signal=False)
                try:
                    if (
                        unclean_unload
                        and self._worker_gen == unload_worker_gen
                        and (
                            self.is_alive()
                            or self._process is not None
                            or self._control_transport is not None
                        )
                    ):
                        # Always recycle the tainted worker process — even when _tenants
                        # is empty and only _pending_admissions is populated — so a pending
                        # tenant can never reuse a worker tainted by lingering threads/tasks.
                        self._tainted_worker_gen = unload_worker_gen
                        remaining_roommates = self._detach_dead_tenants_locked(
                            exitcode=-1,
                            only_worker_gen=unload_worker_gen,
                        )
                        await self._stop_worker_locked(timeout=min(float(timeout), 3.0))
                    elif no_tenants and self._active_unloads == 0:
                        await self._stop_worker_locked(
                            timeout=min(float(timeout), PROCESS_SHUTDOWN_TIMEOUT)
                        )
                finally:
                    self._signal_active_unloads_if_drained()

        if unclean_unload:
            if await asyncio.to_thread(self._can_auto_demote, host.plugin_id):
                reason_code: DemotionReasonCode = (
                    "unclean_stop_threads" if lingering_count > 0 else "event_loop_blocking_demotion"
                )
                evidence: dict[str, Any] = {
                    "lingering_thread_count": lingering_count,
                    "unclean_tasks_count": unclean_tasks_count,
                    "unload_timed_out": unload_timed_out,
                    "unload_failed": unload_failed,
                }
                try:
                    await self._policy_store.arecord_demotion(
                        host.plugin_id,
                        plugin_version=host.plugin_version,
                        reason_code=reason_code,
                        pool_id=self.pool_id,
                        evidence=evidence,
                    )
                except Exception as exc:
                    self.logger.warning(
                        "Failed to persist unclean-unload demotion for '{}': {}",
                        host.plugin_id,
                        type(exc).__name__,
                    )
                if host.install_channel == "market":
                    await self._record_fault_event_safe(
                        plugin_id=host.plugin_id,
                        plugin_version=host.plugin_version,
                        event_code=reason_code,
                        metrics_summary=evidence,
                    )
            if remaining_roommates:
                handler = self._manager.get_migration_handler()
                if handler is not None:
                    for roommate in remaining_roommates:
                        self._manager.spawn_recovery_task(
                            handler(roommate.plugin_id, "worker_recycle_recovery"),
                            name=f"shared-recycle-roommate:{self.pool_id}:{roommate.plugin_id}",
                        )
        unload_confirmed_by_reply = (
            isinstance(result, Mapping)
            and result.get("success") is True
            and isinstance(result.get("data"), Mapping)
            and result["data"].get("unloaded") is not False
        )
        if result is None or not unload_confirmed_by_reply:
            old_worker_exited = self._is_process_exited(unload_proc)
            existing_data = (
                result.get("data")
                if isinstance(result, Mapping) and isinstance(result.get("data"), Mapping)
                else None
            )
            if old_worker_exited:
                merged_data: dict[str, Any] = {
                    "unloaded": True,
                    "plugin_id": host.plugin_id,
                    "pool_id": self.pool_id,
                    "lingering_threads": [],
                    "unclean_tasks_count": unclean_tasks_count,
                    "clean": not unclean_unload,
                    "worker_exited": True,
                }
                if existing_data is not None:
                    for key, value in existing_data.items():
                        if key not in {"unloaded", "clean", "worker_exited"}:
                            merged_data.setdefault(key, value)
                if unload_error:
                    merged_data["unload_error"] = unload_error
                result = {
                    "success": True,
                    "data": merged_data,
                }
            else:
                merged_data = {
                    "unloaded": False,
                    "plugin_id": host.plugin_id,
                    "pool_id": self.pool_id,
                    "lingering_threads": [],
                    "unclean_tasks_count": unclean_tasks_count,
                    "clean": False,
                    "worker_exited": False,
                    "unload_timed_out": unload_timed_out,
                    "unload_failed": unload_failed,
                    "error": unload_error or "shared worker process failed to exit",
                }
                if existing_data is not None:
                    for key, value in existing_data.items():
                        if key not in {"unloaded", "clean", "worker_exited"}:
                            merged_data.setdefault(key, value)
                result = {
                    "success": False,
                    "error": unload_error or "shared worker process failed to exit",
                    "data": merged_data,
                }
        return result

    def detach_tenant(self, plugin_id: str) -> None:
        with self._tenants_lock:
            self._pending_admissions.pop(plugin_id, None)
            self._tenants.pop(plugin_id, None)

    async def refresh_telemetry(self, *, timeout: float = 2.0) -> dict[str, Any]:
        return await self._run_on_owner_loop(
            lambda: self._refresh_telemetry_on_owner_loop(timeout=timeout)
        )

    async def _refresh_telemetry_on_owner_loop(self, *, timeout: float = 2.0) -> dict[str, Any]:
        if not self.is_alive() or self._control_transport is None:
            return self.telemetry_snapshot()
        pending = self._pending_policy
        if self._pending_policy_sync and pending is not None:
            pending_ver, pending_pol = pending
            if (
                pending_ver == self._policy_sync_version
                and pending_ver > self._applied_policy_version
                and pending_ver > self._inflight_policy_version
            ):
                await self._apply_policy_update_on_owner_loop(
                    pending_pol,
                    sync_version=pending_ver,
                )
        try:
            reply = await self._send_control_request("GET_TELEMETRY", {}, timeout=timeout)
            data = reply.get("data") if isinstance(reply, Mapping) else None
            if isinstance(data, Mapping):
                self._last_lag_p95_ms = float(data.get("event_loop_lag_ms_p95") or 0.0)
                tenants_raw = data.get("tenants")
                if isinstance(tenants_raw, Mapping):
                    for pid, tinfo in tenants_raw.items():
                        if not isinstance(tinfo, Mapping):
                            continue
                        prof = self._profile_for(str(pid))
                        prof.event_loop_lag_ms_p95 = self._last_lag_p95_ms
                        prof.blocking_events_count = max(
                            prof.blocking_events_count,
                            int(tinfo.get("blocking_events_count") or 0),
                        )
                        prof.severe_blocking_count = max(
                            prof.severe_blocking_count,
                            int(tinfo.get("severe_blocking_count") or 0),
                        )
                        prof.soft_warnings_count = max(
                            prof.soft_warnings_count,
                            int(tinfo.get("soft_warnings_count") or 0),
                        )
                        prof.max_blocking_ms = max(
                            prof.max_blocking_ms,
                            float(tinfo.get("max_blocking_ms") or 0.0),
                        )
                        prof.active_watchers = int(tinfo.get("active_watchers") or 0)
                        prof.active_tasks = int(tinfo.get("active_tasks") or 0)
                        prof.spawned_threads = int(tinfo.get("spawned_threads") or 0)
        except Exception as exc:
            self.logger.debug("Telemetry refresh failed for pool '{}': {}", self.pool_id, exc)
        return self.telemetry_snapshot()

    async def apply_policy_update(self, policy: PoolPolicy) -> dict[str, Any]:
        return await self._run_on_owner_loop(
            lambda: self._apply_policy_update_on_owner_loop(policy)
        )

    async def _apply_policy_update_on_owner_loop(
        self,
        policy: PoolPolicy,
        *,
        sync_version: int | None = None,
    ) -> dict[str, Any]:
        if sync_version is None:
            self._policy_sync_version += 1
            target_version = self._policy_sync_version
            # Supersede any older failed/deferred policy record immediately without
            # marking this in-flight push as retryable yet (so concurrent /overview
            # refreshes do not send a duplicate command for the same version).
            self._pending_policy_sync = False
            self._pending_policy = None
        else:
            target_version = sync_version
            if target_version < self._policy_sync_version or target_version <= self._applied_policy_version:
                return {
                    "applied": target_version <= self._applied_policy_version,
                    "live_worker": self.is_alive(),
                    "pending_sync": self._pending_policy_sync,
                    "stale": True,
                }
        if self._starting_worker:
            # Worker is booting with an earlier policy snapshot; defer live push
            # until ready so the API does not falsely claim it was applied.
            if target_version == self._policy_sync_version and self._applied_policy_version < target_version:
                self._pending_policy_sync = True
                self._pending_policy = (target_version, policy)
            return {
                "applied": False,
                "live_worker": False,
                "pending_sync": self._pending_policy_sync,
                "error": "shared worker is starting; policy sync deferred until ready",
            }
        if not self.is_alive() or self._control_transport is None:
            if target_version >= self._applied_policy_version:
                self._applied_policy_version = target_version
            if target_version == self._policy_sync_version:
                self._pending_policy_sync = False
                self._pending_policy = None
            return {
                "applied": True,
                "live_worker": False,
                "pending_sync": self._pending_policy_sync,
            }
        thresholds = WATCHDOG_THRESHOLDS.get(
            policy.watchdog_sensitivity,
            WATCHDOG_THRESHOLDS["standard"],
        )
        self._inflight_policy_version = max(self._inflight_policy_version, target_version)
        try:
            reply = await self._send_control_request(
                "SET_WATCHDOG_CONFIG",
                {
                    "soft_lag_ms": float(thresholds["soft_lag_ms"]),
                    "severe_block_ms": float(thresholds["severe_block_ms"]),
                    "catastrophic_block_ms": float(thresholds["catastrophic_block_ms"]),
                },
                timeout=3.0,
            )
            if isinstance(reply, Mapping) and reply.get("success") is True:
                if target_version >= self._applied_policy_version:
                    self._applied_policy_version = target_version
                    self._effective_thresholds = dict(thresholds)
                    self._effective_sensitivity = policy.watchdog_sensitivity
                if target_version == self._policy_sync_version:
                    self._pending_policy_sync = False
                    self._pending_policy = None
                return {
                    "applied": True,
                    "live_worker": True,
                    "pending_sync": self._pending_policy_sync,
                }
            err = str(reply.get("error") or "worker rejected SET_WATCHDOG_CONFIG") if isinstance(reply, Mapping) else "invalid reply"
        except Exception as exc:
            err = str(exc) or type(exc).__name__
            self.logger.debug("Failed to push watchdog config to pool '{}': {}", self.pool_id, err)
        finally:
            if self._inflight_policy_version == target_version:
                self._inflight_policy_version = 0
        if self._applied_policy_version >= target_version:
            # A concurrent attempt for this (or a newer) version already succeeded;
            # never let a late failure re-arm pending_policy_sync.
            return {
                "applied": target_version == self._policy_sync_version,
                "live_worker": self.is_alive(),
                "pending_sync": self._pending_policy_sync,
            }
        if target_version == self._policy_sync_version:
            self._pending_policy_sync = True
            self._pending_policy = (target_version, policy)
        return {
            "applied": False,
            "live_worker": True,
            "pending_sync": self._pending_policy_sync,
            "error": err,
        }

    async def shutdown(
        self,
        *,
        timeout: float = PLUGIN_SHUTDOWN_TIMEOUT,
        retire: bool = False,
    ) -> bool:
        return bool(
            await self._run_on_owner_loop(
                lambda: self._shutdown_on_owner_loop(timeout=timeout, retire=retire)
            )
        )

    async def _shutdown_on_owner_loop(
        self,
        *,
        timeout: float = PLUGIN_SHUTDOWN_TIMEOUT,
        retire: bool = False,
    ) -> bool:
        async with self._get_lock():
            with self._tenants_lock:
                hosts_to_stop = list(self._tenants.values()) + list(self._pending_admissions.values())
                self._tenants.clear()
                self._pending_admissions.clear()
            for host in hosts_to_stop:
                host._mark_locally_stopped()
            exited = await self._stop_worker_locked(timeout=timeout)
            if exited and retire:
                self._retired = True
        if self._background_tasks:
            for task in list(self._background_tasks):
                if not task.done():
                    task.cancel()
            await asyncio.gather(*list(self._background_tasks), return_exceptions=True)
            self._background_tasks.clear()
        return exited

    async def _stop_worker_locked(self, *, timeout: float) -> bool:
        self._stopping_worker = True
        if self._stop_event is not None:
            try:
                self._stop_event.set()
            except Exception:
                pass
        if self.is_alive() and self._control_transport is not None:
            try:
                await self._send_control_request(
                    "STOP_WORKER",
                    {"timeout": float(timeout)},
                    timeout=min(float(timeout), 3.0),
                )
            except Exception:
                pass
        return await self._cleanup_worker_resources_locked(join_timeout=timeout)

    @staticmethod
    def _is_process_exited(proc: Any) -> bool:
        if proc is None:
            return True
        try:
            return (not proc.is_alive()) or (proc.exitcode is not None)
        except Exception:
            return False

    async def _cleanup_worker_resources_locked(self, *, join_timeout: float) -> bool:
        self._stopping_worker = True
        with self._cold_start_lock:
            self._cold_start_deadlines.clear()
        for fut in list(self._pending_control.values()):
            if not fut.done():
                fut.cancel()
        self._pending_control.clear()

        current_task = asyncio.current_task()
        for task_attr in ("_monitor_task", "_uplink_task"):
            task = getattr(self, task_attr, None)
            setattr(self, task_attr, None)
            if task is not None and task is not current_task and not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
                except Exception:
                    pass

        proc = self._process
        proc_exited = True
        if proc is not None:
            proc_exited = await asyncio.to_thread(self._terminate_process_sync, proc, join_timeout)
            if proc_exited and self._process is proc:
                self._process = None

        transport = self._control_transport
        self._control_transport = None
        self._owner_loop = None
        if transport is not None:
            try:
                transport.close()
            except Exception:
                pass
        self._stop_event = None
        return proc_exited

    def _terminate_process_sync(self, proc: Any, timeout: float) -> bool:
        try:
            if not proc.is_alive():
                return True
            proc.join(timeout=max(0.2, float(timeout)))
            if proc.is_alive():
                proc.terminate()
                proc.join(timeout=PROCESS_TERMINATE_TIMEOUT)
            if proc.is_alive():
                proc.kill()
                proc.join(timeout=PROCESS_TERMINATE_TIMEOUT)
            return self._is_process_exited(proc)
        except Exception as exc:
            self.logger.warning(
                "Failed to terminate shared worker process for pool '{}': {}",
                self.pool_id,
                exc,
            )
            return self._is_process_exited(proc)


class SharedHostManager:
    """Process-wide registry of active ``SharedWorkerPool`` instances."""

    def __init__(self, policy_store: TenantPolicyStore | None = None) -> None:
        self._policy_store = policy_store
        self._lock = threading.RLock()
        self._pools: dict[str, SharedWorkerPool] = {}
        self._migration_handler: MigrationHandler | None = None
        self._recovery_tasks: set[asyncio.Task[Any]] = set()

    def spawn_recovery_task(
        self,
        coro: Awaitable[Any],
        *,
        name: str,
    ) -> asyncio.Task[Any]:
        """Run a pool-independent recovery/demotion task that survives individual pool retirement."""
        task = asyncio.create_task(coro, name=name, context=contextvars.Context())
        with self._lock:
            self._recovery_tasks.add(task)

        def _finish(done_task: asyncio.Task[Any]) -> None:
            with self._lock:
                self._recovery_tasks.discard(done_task)
            if not done_task.cancelled():
                exc = done_task.exception()
                if exc is not None:
                    logger.warning("Shared host recovery task '{}' failed: {}", name, exc)

        task.add_done_callback(_finish)
        return task

    @property
    def policy_store(self) -> TenantPolicyStore:
        return self._policy_store or get_tenant_policy_store()

    def set_migration_handler(self, handler: MigrationHandler | None) -> None:
        with self._lock:
            self._migration_handler = handler

    def get_migration_handler(self) -> MigrationHandler | None:
        with self._lock:
            return self._migration_handler

    def get_or_create_pool(self, pool_id: str) -> SharedWorkerPool:
        pid = str(pool_id or "").strip()
        if not pid:
            raise ValueError("pool_id must be non-empty")
        with self._lock:
            pool = self._pools.get(pid)
            if pool is None:
                pool = SharedWorkerPool(pid, manager=self, policy_store=self.policy_store)
                self._pools[pid] = pool
            return pool

    def get_pool(self, pool_id: str) -> SharedWorkerPool | None:
        with self._lock:
            return self._pools.get(str(pool_id or "").strip())

    def pool_member_counts(self) -> dict[str, int]:
        with self._lock:
            return {pid: pool.member_count() for pid, pool in self._pools.items()}

    def get_runtime_telemetry_snapshot(self) -> dict[str, dict[str, Any]]:
        """Return a non-blocking snapshot of pool & tenant telemetry keyed by ``pool_id``."""
        with self._lock:
            pools = list(self._pools.values())
        return {pool.pool_id: pool.telemetry_snapshot() for pool in pools}

    def get_tenant_profile(self, plugin_id: str) -> dict[str, Any] | None:
        with self._lock:
            pools = list(self._pools.values())
        for pool in pools:
            prof = pool._profiles.get(plugin_id)
            if prof is not None:
                return prof.to_dict()
        return None

    async def refresh_all_telemetry(self, *, timeout: float = 2.0) -> dict[str, dict[str, Any]]:
        with self._lock:
            pools = list(self._pools.values())
        if not pools:
            return {}
        results = await asyncio.gather(
            *(pool.refresh_telemetry(timeout=timeout) for pool in pools),
            return_exceptions=True,
        )
        out: dict[str, dict[str, Any]] = {}
        for pool, res in zip(pools, results):
            out[pool.pool_id] = res if isinstance(res, dict) else pool.telemetry_snapshot()
        return out

    async def sync_pool_policy(self, policy: PoolPolicy) -> dict[str, Any]:
        pool = self.get_pool(policy.pool_id)
        if pool is None:
            return {"applied": True, "live_worker": False, "pending_sync": False}
        return await pool.apply_policy_update(policy)

    def _evict_if_same(self, pool_id: str, pool: SharedWorkerPool) -> None:
        pid = str(pool_id or "").strip()
        with self._lock:
            if self._pools.get(pid) is pool:
                self._pools.pop(pid, None)

    async def shutdown_pool(self, pool_id: str, *, timeout: float = PLUGIN_SHUTDOWN_TIMEOUT) -> bool:
        pid = str(pool_id or "").strip()
        with self._lock:
            pool = self._pools.get(pid)
        if pool is None:
            return True
        exited = await pool.shutdown(timeout=timeout, retire=True)
        if exited:
            self._evict_if_same(pid, pool)
        return exited

    async def shutdown_all(self, *, timeout: float = PLUGIN_SHUTDOWN_TIMEOUT) -> None:
        with self._lock:
            items = list(self._pools.items())
            recovery_tasks = list(self._recovery_tasks)
        if items:
            results = await asyncio.gather(
                *(pool.shutdown(timeout=timeout, retire=True) for _, pool in items),
                return_exceptions=True,
            )
            with self._lock:
                for (pid, pool), exited in zip(items, results):
                    if exited is True and self._pools.get(pid) is pool:
                        self._pools.pop(pid, None)
        with self._lock:
            recovery_tasks = list(set(recovery_tasks) | set(self._recovery_tasks))
        if recovery_tasks:
            for task in recovery_tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*recovery_tasks, return_exceptions=True)
            with self._lock:
                for task in recovery_tasks:
                    self._recovery_tasks.discard(task)

    def clear_inherited_references_after_fork(self) -> None:
        """Scrub all inherited shared pool/tenant references & secrets in a forked child."""
        self._lock = threading.RLock()
        pools = list(self._pools.values())
        self._pools.clear()
        self._recovery_tasks.clear()
        self._migration_handler = None
        for pool in pools:
            for host in list(pool._tenants.values()):
                try:
                    host.clear_inherited_credentials(keep_launch_options=False)
                except Exception:
                    pass
            pool._tenants.clear()
            pool._control_transport = None
            pool._process = None
            pool._owner_loop = None

    def reset_for_tests(self) -> None:
        with self._lock:
            self._pools.clear()
            self._recovery_tasks.clear()
            self._migration_handler = None


_GLOBAL_SHARED_HOST_MANAGER = SharedHostManager()


def _scrub_shared_host_manager_on_fork() -> None:
    try:
        _GLOBAL_SHARED_HOST_MANAGER.clear_inherited_references_after_fork()
    except Exception:
        pass


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_scrub_shared_host_manager_on_fork)


def get_shared_host_manager() -> SharedHostManager:
    return _GLOBAL_SHARED_HOST_MANAGER


__all__ = [
    "PoolCapacityFullError",
    "PoolUnavailableError",
    "SharedHostManager",
    "SharedPluginHost",
    "SharedWorkerPool",
    "TenantWatchdogProfile",
    "get_shared_host_manager",
]
