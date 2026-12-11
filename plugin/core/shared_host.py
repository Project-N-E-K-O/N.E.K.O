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
import inspect
import multiprocessing
import os
import sys
import threading
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from plugin._types.exceptions import PluginLifecycleError
from plugin.core.communication import PluginCommunicationResourceManager
from utils import process_creation
from plugin.core.host import (
    _PLUGIN_HOSTS,
    PluginHostBase,
    _refresh_child_storage_layout_env,
)
from plugin.core.shared_worker import (
    TENANT_EXITED_TYPE,
    WATCHDOG_EVENT_TYPE,
    WORKER_HEARTBEAT_TYPE,
    WORKER_READY_REQ_ID,
    _shared_worker_process_runner,
)
from plugin.core.state import state
from plugin.core.tenant_policy_types import (
    WATCHDOG_THRESHOLDS,
    DemotionReasonCode,
    PoolPolicy,
    TenantPolicySnapshot,
    TenantPolicyStoreProtocol,
    get_default_tenant_policy_store,
    is_shared_host_env_enabled,
)
from plugin.core.zmq_transport import CH_RES, CH_STS, HostTransport
from plugin.logging_config import get_logger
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
_EXITED_WORKER_CLEANUP_RETRY_DELAYS_S: tuple[float, ...] = (0.05, 0.2, 0.5)

MigrationHandler = Callable[..., Awaitable[None]]


def _invoke_migration_handler(
    handler: MigrationHandler,
    plugin_id: str,
    reason: str,
    *,
    host_instance_id: str | None = None,
) -> Awaitable[None]:
    """Invoke ``handler`` forwarding ``host_instance_id`` when supported by its signature."""
    if host_instance_id is not None:
        try:
            params = inspect.signature(handler).parameters
            if "host_instance_id" in params or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
            ):
                return handler(plugin_id, reason, host_instance_id=host_instance_id)
        except (TypeError, ValueError):
            pass
    return handler(plugin_id, reason)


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


class _WorkerStoppedError(RuntimeError):
    """Internal sentinel raised on pending control RPCs when the pool recycles/stops its worker."""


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


class SharedPluginHost(PluginHostBase):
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
        planned_reason_code: str | None = None,
    ) -> None:
        self._init_common_host_state(
            plugin_id,
            entry_point,
            config_path,
            isolation_mode="shared",
            pool_id=pool_id,
            host_logger=logger.bind(plugin_id=plugin_id, pool_id=pool_id, host=True),
        )
        self._expected_pool_instance_id: str | None = pool_instance_id
        self._planned_reason_code: str | None = planned_reason_code
        self.plugin_version: str = str(plugin_version or "").strip()
        self.install_channel: str = str(install_channel or "").strip().lower()

        self._pool_manager = pool_manager or get_shared_host_manager()
        self._pool: SharedWorkerPool | None = None
        self._host_instance_id: str = str(uuid.uuid4())
        self._worker_gen: int | None = None
        self._loaded_worker_gen: int | None = None
        self._remote_load_dispatched: bool = False
        self._admission_rolled_back: bool = False
        self._startup_aborted: bool = False
        self._shutdown_aborted: bool = False
        self._startup_fingerprint_fence: threading.Event | None = None
        self._unreported_exit_handling: bool = False
        self._unreported_exit_unload_task: asyncio.Task[Any] | None = None
        self._shutdown_task: asyncio.Task[Any] | None = None
        self._shutdown_future: concurrent.futures.Future[Any] | None = None
        self._comm_cleaned: bool = False
        self._transport_closed: bool = False
        self._remote_unload_attempted: bool = False
        self._remote_unload_pending: bool = False
        self._remote_unload_proc: Any = None
        self._local_resources_cleaned: bool = False
        self._host_table_cleaned: bool = False
        self._shutdown_completed: bool = False
        self._draining_shutdown_rpc: bool = False
        self._loaded = False
        self._stopped = False
        self._crashed_exitcode: int | None = None
        self._loaded_at: float | None = None
        self._in_flight_count = 0
        self._state_lock = threading.Lock()

        self.process = _SharedProcessProxy(self)
        self.comm_manager = PluginCommunicationResourceManager(
            plugin_id=plugin_id,
            transport=self.transport,
            process_status=lambda: (
                (self._tenant_is_alive() or self._draining_shutdown_rpc)
                if (self._loaded or self._stopped or self._crashed_exitcode is not None)
                else None
            ),
            on_process_exit=self._on_tenant_exit,
        )
        self.comm_manager._host_instance_id = self._host_instance_id  # type: ignore[attr-defined]
        _PLUGIN_HOSTS.add(self)  # type: ignore[arg-type]

    def _runtime_is_alive(self) -> bool:
        return self._tenant_is_alive()

    def _health_process_info(self) -> tuple[bool, int | None, int | None]:
        alive = self.is_alive()
        exitcode = self._effective_exitcode()
        pid = self._worker_pid() if alive else None
        return alive, exitcode, pid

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

    def _prepare_startup_config_snapshot(self) -> tuple[dict[str, Any], int, str | None]:
        """Resolve mandatory Host-SSoT startup config snapshot without mutating disk or host state."""
        snapshot = self._prepare_startup_config_snapshot_core(
            fail_closed=True,
            commit_state=False,
            initialize_runtime_config=False,
        )
        assert snapshot is not None
        return snapshot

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

        should_wait_for_startup = startup_timeout is not None and startup_timeout > 0
        startup_failure_policy = str(startup_failure or "warn").strip().lower()
        self._startup_options["startup_failure"] = startup_failure_policy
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
        self._shutdown_aborted = False

        # Register the in-flight startup with SharedHostManager BEFORE opening
        # comm_manager or downlink senders so global shutdown_all() rejects new
        # starts and accounts for already-started hosts until they finish or roll back.
        startup_handle = self._pool_manager._begin_host_startup(
            self,
            asyncio.current_task(),
        )
        try:
            try:
                state.register_downlink_sender(
                    self.plugin_id,
                    self.comm_manager.send_plugin_response,
                )
                await self.comm_manager.start()
                if should_wait_for_startup:
                    await self.comm_manager.prepare_startup_wait()
                if self._startup_aborted or self._pool_manager.is_shutting_down():
                    raise PluginLifecycleError(
                        self.plugin_id,
                        "startup",
                        "SharedHostManager is shutting down; shared plugin startup aborted",
                    )

                pre_budget = deadline - time.monotonic()
                if pre_budget <= 0:
                    raise TimeoutError("startup deadline expired before checking shared pool policy")
                pre_loop_deadline = asyncio.get_running_loop().time() + pre_budget
                try:
                    async with asyncio.timeout_at(pre_loop_deadline):
                        active_policy = await asyncio.to_thread(
                            self._pool_manager.policy_store.get_pool,
                            pool_id,
                        )
                except (asyncio.TimeoutError, TimeoutError):
                    raise TimeoutError(
                        "startup deadline expired while checking shared pool policy"
                    ) from None
                if time.monotonic() >= deadline:
                    raise TimeoutError(
                        "startup deadline expired while checking shared pool policy"
                    )
                if self._startup_aborted or self._pool_manager.is_shutting_down():
                    raise PluginLifecycleError(
                        self.plugin_id,
                        "startup",
                        "SharedHostManager is shutting down; shared plugin startup aborted",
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

                self._issue_launch_credentials()
                _refresh_child_storage_layout_env(self.logger)
                snap_remaining = deadline - time.monotonic()
                if snap_remaining <= 0:
                    raise TimeoutError(
                        "startup deadline expired before reading startup config snapshot"
                    )
                snap_loop_deadline = asyncio.get_running_loop().time() + snap_remaining
                try:
                    async with asyncio.timeout_at(snap_loop_deadline):
                        initial_cfg, initial_rev, initial_fp = await asyncio.to_thread(
                            self._prepare_startup_config_snapshot
                        )
                except (asyncio.TimeoutError, TimeoutError):
                    raise TimeoutError(
                        "startup deadline expired while reading startup config snapshot"
                    ) from None
                if time.monotonic() >= deadline:
                    raise TimeoutError(
                        "startup deadline expired while reading startup config snapshot"
                    )
                if self._startup_aborted or self._pool_manager.is_shutting_down():
                    raise PluginLifecycleError(
                        self.plugin_id,
                        "startup",
                        "SharedHostManager is shutting down; shared plugin startup aborted",
                    )
                if _startup_snapshot_requires_dedicated(initial_cfg):
                    raise PoolUnavailableError(
                        self.plugin_id,
                        pool_id,
                        "runtime_config_requires_dedicated",
                    )
                self._config_rev = initial_rev
                self._live_config = None
                self._startup_options["initial_config"] = initial_cfg
                self._startup_options["initial_config_rev"] = initial_rev
                if initial_fp:
                    self._startup_options["initial_config_fingerprint"] = initial_fp

                load_payload: dict[str, Any] = {
                    "plugin_id": self.plugin_id,
                    "host_instance_id": self._host_instance_id,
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

                if self._startup_aborted or self._pool_manager.is_shutting_down():
                    raise PluginLifecycleError(
                        self.plugin_id,
                        "startup",
                        "SharedHostManager is shutting down; shared plugin startup aborted",
                    )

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
            except TimeoutError as exc:
                self._startup_aborted = True
                await self._abort_startup_after_failure(
                    timeout=min(
                        float(startup_timeout or PLUGIN_SHUTDOWN_TIMEOUT),
                        PLUGIN_SHUTDOWN_TIMEOUT,
                    ),
                    unload_remote=self._remote_load_dispatched,
                    release_slot=not self._admission_rolled_back,
                )
                timeout_val = (
                    startup_timeout
                    if should_wait_for_startup
                    else _WORKER_START_TIMEOUT_SECONDS
                )
                self.logger.error(
                    "Shared plugin {} startup timed out after {}s ({})",
                    self.plugin_id,
                    timeout_val,
                    str(exc),
                )
                raise PluginLifecycleError(
                    self.plugin_id,
                    "startup",
                    f"startup timed out after {timeout_val}s",
                ) from exc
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
                self._clear_launch_options()

            if not should_wait_for_startup:
                self.last_startup_ms = round((_perf_counter() - startup_started_at) * 1000.0, 2)
                return None

            fp_cancel = threading.Event()
            self._arm_startup_fingerprint_fence(fp_cancel, deadline=deadline)
            try:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("startup deadline expired during shared tenant load")
                startup_result = await self.comm_manager.wait_for_startup(
                    timeout=remaining,
                    allow_startup_error=startup_failure_policy != "fail",
                )
                if self._startup_aborted or self._pool_manager.is_shutting_down():
                    self._abort_startup_fingerprint_fence(fp_cancel, mark_aborted=True)
                    raise PluginLifecycleError(
                        self.plugin_id,
                        "startup",
                        "SharedHostManager is shutting down; shared plugin startup aborted",
                    )
                if isinstance(startup_result, dict) and (
                    startup_result.get("status") == "ready"
                    or (
                        startup_failure_policy != "fail"
                        and startup_result.get("status") == "failed"
                        and startup_result.get("startup_error")
                    )
                ):
                    if not self._tenant_is_alive():
                        self._abort_startup_fingerprint_fence(fp_cancel, mark_aborted=True)
                        raise PluginLifecycleError(
                            self.plugin_id,
                            "startup",
                            f"Shared plugin '{self.plugin_id}' exited before startup completed",
                        )
                    fingerprint = startup_result.get("config_fingerprint")
                    if isinstance(fingerprint, str) and fingerprint:
                        fp_remaining = deadline - time.monotonic()
                        if fp_remaining <= 0:
                            self._abort_startup_fingerprint_fence(fp_cancel, mark_aborted=True)
                            raise TimeoutError(
                                "startup deadline expired before recording config fingerprint"
                            )
                        loop_deadline = asyncio.get_running_loop().time() + fp_remaining
                        try:
                            async with asyncio.timeout_at(loop_deadline):
                                await asyncio.to_thread(
                                    self._record_startup_config_fingerprint_sync,
                                    fingerprint,
                                    fence=fp_cancel,
                                    deadline=deadline,
                                )
                        except (asyncio.TimeoutError, TimeoutError):
                            self._abort_startup_fingerprint_fence(fp_cancel, mark_aborted=True)
                            raise TimeoutError(
                                "startup deadline expired while recording config fingerprint"
                            ) from None
                        if time.monotonic() >= deadline:
                            self._abort_startup_fingerprint_fence(fp_cancel, mark_aborted=True)
                            raise TimeoutError(
                                "startup deadline expired while recording config fingerprint"
                            )
                    if self._startup_aborted or self._pool_manager.is_shutting_down():
                        self._abort_startup_fingerprint_fence(fp_cancel, mark_aborted=True)
                        raise PluginLifecycleError(
                            self.plugin_id,
                            "startup",
                            "SharedHostManager is shutting down; shared plugin startup aborted",
                        )
                    if not self._tenant_is_alive():
                        self._abort_startup_fingerprint_fence(fp_cancel, mark_aborted=True)
                        raise PluginLifecycleError(
                            self.plugin_id,
                            "startup",
                            f"Shared plugin '{self.plugin_id}' exited before startup completed",
                        )
                    self.last_startup_ms = round((_perf_counter() - startup_started_at) * 1000.0, 2)
                return startup_result
            except asyncio.CancelledError:
                self._abort_startup_fingerprint_fence(fp_cancel, mark_aborted=True)
                await self._abort_startup_after_failure(timeout=PLUGIN_SHUTDOWN_TIMEOUT)
                raise
            except TimeoutError as exc:
                self._abort_startup_fingerprint_fence(fp_cancel, mark_aborted=True)
                await self._abort_startup_after_failure(
                    timeout=min(
                        float(startup_timeout or PLUGIN_SHUTDOWN_TIMEOUT),
                        PLUGIN_SHUTDOWN_TIMEOUT,
                    )
                )
                raise PluginLifecycleError(
                    self.plugin_id,
                    "startup",
                    f"startup timed out after {startup_timeout}s",
                ) from exc
            except Exception as exc:
                self._abort_startup_fingerprint_fence(fp_cancel, mark_aborted=True)
                await self._abort_startup_after_failure(timeout=PLUGIN_SHUTDOWN_TIMEOUT)
                if isinstance(exc, PluginLifecycleError):
                    raise
                raise PluginLifecycleError(self.plugin_id, "startup", str(exc)) from exc
            finally:
                if pool is not None:
                    pool.clear_cold_start_deadline(self.plugin_id, self._worker_gen)
        finally:
            self._pool_manager._end_host_startup(startup_handle)

    async def _run_abort_startup_body(
        self,
        *,
        pool: SharedWorkerPool | None,
        timeout: float,
        unload_remote: bool,
        release_slot: bool,
    ) -> None:
        cur_task = asyncio.current_task()
        remote_unload_pending = self._remote_unload_pending
        try:
            if pool is not None:
                pool.clear_cold_start_deadline(self.plugin_id, self._worker_gen)
                if unload_remote:
                    try:
                        _, remote_unload_pending = await self._execute_remote_unload(
                            pool=pool,
                            timeout=timeout,
                        )
                    except Exception:
                        # Best-effort remote unload during failed-startup rollback;
                        # keep pending until confirmed or the original worker exits.
                        remote_unload_pending = True
                elif release_slot:
                    try:
                        await pool.release_reserved_slot(self, timeout=min(timeout, 2.0))
                    except Exception:
                        # Best-effort reserved-slot rollback during pre-dispatch failure/cancel.
                        pass
        finally:
            self._draining_shutdown_rpc = False
            state.remove_downlink_sender(
                self.plugin_id,
                expected_sender=self.comm_manager.send_plugin_response,
                host_instance_id=self._host_instance_id,
            )
            self._clear_host_bus_subscriptions()
            comm_cleaned = self._comm_cleaned
            try:
                if not comm_cleaned:
                    await self.comm_manager.shutdown(timeout=timeout)
                    comm_cleaned = True
            except Exception:
                # Best-effort comm manager teardown during failed-startup rollback.
                pass
            transport_closed = self._transport_closed
            try:
                if not transport_closed:
                    transport_closed = await self._close_transport_async(timeout=timeout)
            except Exception:
                # Best-effort transport close during failed-startup rollback.
                transport_closed = bool(getattr(self.transport, "_resources_closed", False))
            with self._state_lock:
                if comm_cleaned:
                    self._comm_cleaned = True
                if transport_closed:
                    self._transport_closed = True
                self._remote_unload_pending = remote_unload_pending
                self._local_resources_cleaned = self._comm_cleaned and self._transport_closed
                self._shutdown_completed = (
                    self._local_resources_cleaned
                    and self._host_table_cleaned
                    and not self._remote_unload_pending
                )
                if self._shutdown_task is cur_task:
                    self._shutdown_task = None
            self._sync_pending_cleanup_tracking(
                cleaned=self._local_resources_cleaned and not self._remote_unload_pending
            )

    async def _abort_startup_after_failure(
        self,
        *,
        timeout: float,
        unload_remote: bool = True,
        release_slot: bool = True,
    ) -> None:
        join_task: asyncio.Task[Any] | None = None
        join_future: concurrent.futures.Future[Any] | None = None
        abort_task: asyncio.Task[Any] | None = None
        pool: SharedWorkerPool | None = None
        cur_task = asyncio.current_task()
        with self._state_lock:
            self._startup_aborted = True
            existing_task = self._active_shutdown_task_locked(cur_task)
            if existing_task is not None:
                join_task = existing_task
            elif self._shutdown_future is not None and not self._shutdown_future.done():
                join_future = self._shutdown_future
            elif not self._local_resources_cleaned or self._remote_unload_pending:
                self._unreported_exit_handling = True
                if self._remote_unload_pending:
                    pool = self._pool
                    effective_unload_remote = pool is not None
                else:
                    pool = (
                        None
                        if (self._remote_unload_attempted or self._transport_closed)
                        else self._pool
                    )
                    effective_unload_remote = bool(unload_remote and pool is not None)
                if pool is not None:
                    self._remote_unload_attempted = True
                    if effective_unload_remote:
                        self._remote_unload_pending = True
                if pool is not None and effective_unload_remote and not self._comm_cleaned:
                    # Keep CH_COMM RPCs (e.g. self.config.base_dump()) open while remote
                    # UNLOAD_PLUGIN runs lifecycle.shutdown after a startup timeout;
                    # pre-dispatch local rollbacks do not enable draining.
                    self._draining_shutdown_rpc = True
                self._loaded = False
                self._stopped = True
                abort_task = asyncio.create_task(
                    self._run_abort_startup_body(
                        pool=pool,
                        timeout=timeout,
                        unload_remote=effective_unload_remote,
                        release_slot=bool(
                            release_slot and pool is not None and not effective_unload_remote
                        ),
                    ),
                    name=f"shared-startup-abort:{self.plugin_id}",
                )
                self._shutdown_task = abort_task

        teardown_pool = self._pool
        if abort_task is not None:
            if teardown_pool is not None:
                teardown_pool._register_host_teardown_task(abort_task)
            else:
                self._pool_manager._register_host_teardown_task(abort_task)

        self.comm_manager.reject_startup_results()
        self._revoke_model_gateway_access()
        self._revoke_service_access()

        if join_task is not None:
            try:
                await self._await_unload_task(join_task)
            except Exception:
                pass
            return
        if join_future is not None:
            try:
                await self._await_unload_future(join_future)
            except Exception:
                pass
            return
        if abort_task is None:
            return
        await asyncio.shield(abort_task)

    def _active_shutdown_task_locked(
        self,
        cur_task: asyncio.Task[Any] | None,
    ) -> asyncio.Task[Any] | None:
        """Return an already-published in-flight unload/shutdown task owned by this host.

        Caller must hold ``self._state_lock``.
        """
        for candidate in (self._shutdown_task, self._unreported_exit_unload_task):
            if candidate is not None and not candidate.done() and candidate is not cur_task:
                return candidate
        return None

    def _active_shutdown_task(self) -> asyncio.Task[Any] | None:
        """Return an already-published in-flight unload/shutdown task owned by this host."""
        try:
            cur = asyncio.current_task()
        except RuntimeError:
            cur = None
        with self._state_lock:
            return self._active_shutdown_task_locked(cur)

    async def _await_unload_future(
        self,
        fut: concurrent.futures.Future[Any],
    ) -> dict[str, Any] | None:
        """Await a cross-thread unload Future without cancelling it if this waiter cancels."""
        caller_loop = asyncio.get_running_loop()
        bridge: asyncio.Future[Any] = caller_loop.create_future()

        def _propagate(done_cf: concurrent.futures.Future[Any]) -> None:
            def _resolve() -> None:
                if bridge.done():
                    return
                if done_cf.cancelled():
                    bridge.set_result(None)
                    return
                exc = done_cf.exception()
                if exc is not None:
                    bridge.set_exception(exc)
                else:
                    bridge.set_result(done_cf.result())

            if not caller_loop.is_closed():
                try:
                    caller_loop.call_soon_threadsafe(_resolve)
                except RuntimeError:
                    pass

        fut.add_done_callback(_propagate)
        return await bridge

    async def _await_unload_task(
        self,
        task: asyncio.Task[Any],
    ) -> dict[str, Any] | None:
        owner_loop = task.get_loop()
        caller_loop = asyncio.get_running_loop()
        if owner_loop is caller_loop:
            return await asyncio.shield(task)

        def _incomplete_error(reason: str) -> RuntimeError:
            return RuntimeError(
                f"In-flight shutdown task for shared plugin '{self.plugin_id}' "
                f"did not complete ({reason})"
            )

        def _read_done_task() -> dict[str, Any] | None:
            if task.cancelled():
                raise _incomplete_error("cancelled")
            exc = task.exception()
            if exc is not None:
                raise exc
            return task.result()

        if task.done():
            return _read_done_task()

        bridge: asyncio.Future[Any] = caller_loop.create_future()
        detached = False

        def _resolve_bridge(done_task: asyncio.Task[Any]) -> None:
            if detached:
                return
            if done_task.cancelled():
                exc: BaseException | None = _incomplete_error("cancelled")
                value: dict[str, Any] | None = None
            else:
                exc = done_task.exception()
                value = None if exc is not None else done_task.result()

            def _finish() -> None:
                if detached or bridge.done():
                    return
                if exc is not None:
                    bridge.set_exception(exc)
                    return
                bridge.set_result(value)

            if not caller_loop.is_closed():
                try:
                    caller_loop.call_soon_threadsafe(_finish)
                except RuntimeError:
                    pass

        def _attach_on_owner() -> None:
            if detached:
                return
            if task.done():
                _resolve_bridge(task)
            else:
                task.add_done_callback(_resolve_bridge)

        if not owner_loop.is_closed() and owner_loop.is_running():
            try:
                owner_loop.call_soon_threadsafe(_attach_on_owner)
            except RuntimeError as exc:
                if task.done():
                    return _read_done_task()
                raise _incomplete_error("owner loop closed") from exc
            try:
                while not bridge.done():
                    try:
                        return await asyncio.wait_for(asyncio.shield(bridge), timeout=0.05)
                    except (asyncio.TimeoutError, TimeoutError):
                        if task.done():
                            return _read_done_task()
                        if owner_loop.is_closed() or not owner_loop.is_running():
                            if task.done():
                                return _read_done_task()
                            raise _incomplete_error("owner loop stopped")
                return await bridge
            finally:
                detached = True
                if bridge.done() and not bridge.cancelled():
                    bridge.exception()
                if not owner_loop.is_closed() and owner_loop.is_running():
                    try:
                        owner_loop.call_soon_threadsafe(
                            task.remove_done_callback,
                            _resolve_bridge,
                        )
                    except RuntimeError:
                        pass
        if task.done():
            return _read_done_task()
        raise _incomplete_error("owner loop not running")

    @staticmethod
    def _is_remote_unload_confirmed(unload_res: dict[str, Any] | None) -> bool:
        if not isinstance(unload_res, Mapping):
            return False
        unload_data = unload_res.get("data")
        worker_exited = bool(
            isinstance(unload_data, Mapping) and unload_data.get("worker_exited") is True
        )
        unloaded_ok = (
            unload_res.get("success") is True
            and (not isinstance(unload_data, Mapping) or unload_data.get("unloaded") is not False)
        )
        return unloaded_ok or worker_exited

    async def _execute_remote_unload(
        self,
        *,
        pool: SharedWorkerPool,
        timeout: float,
    ) -> tuple[dict[str, Any] | None, bool]:
        if (
            self._remote_unload_proc is not None
            and SharedWorkerPool._is_process_exited(self._remote_unload_proc)
        ):
            pool.detach_tenant(self.plugin_id, expected_host=self)
            schedule_cleanup = getattr(pool, "schedule_exited_worker_cleanup", None)
            if callable(schedule_cleanup):
                schedule_cleanup(
                    expected_proc=self._remote_unload_proc,
                    expected_gen=self._loaded_worker_gen,
                )
            return (
                {
                    "success": True,
                    "data": {
                        "unloaded": True,
                        "plugin_id": self.plugin_id,
                        "pool_id": pool.pool_id,
                        "worker_exited": True,
                    },
                },
                False,
            )
        if self._remote_unload_proc is None and self._loaded_worker_gen is None:
            pool_gen = getattr(pool, "_worker_gen", None)
            if self._worker_gen is None or self._worker_gen == pool_gen:
                self._remote_unload_proc = getattr(pool, "_process", None)
                if isinstance(pool_gen, int) and pool_gen > 0 and self._remote_unload_proc is not None:
                    self._loaded_worker_gen = pool_gen
        unload_result = await pool.unload_tenant(self, timeout=timeout)
        return unload_result, not self._is_remote_unload_confirmed(unload_result)

    def _sync_pending_cleanup_tracking(self, *, cleaned: bool) -> None:
        cleanup_pool = self._pool
        if cleaned:
            if cleanup_pool is not None:
                cleanup_pool._clear_pending_host_cleanup(self)
            self._pool_manager._clear_pending_host_cleanup(self)
        elif cleanup_pool is not None:
            cleanup_pool._track_pending_host_cleanup(self)
        else:
            self._pool_manager._track_pending_host_cleanup(self)

    def _pop_host_table_entry_sync(self, *, lock_timeout: float) -> None:
        try:
            lock_cm = state.acquire_plugin_hosts_write_lock(timeout=lock_timeout)
        except TypeError:
            # Test fakes may patch acquire_plugin_hosts_write_lock with a 0-arg callable.
            lock_cm = state.acquire_plugin_hosts_write_lock()
        with lock_cm:
            if state.plugin_hosts.get(self.plugin_id) is self:
                state.plugin_hosts.pop(self.plugin_id, None)
            state.remove_downlink_sender(
                self.plugin_id,
                expected_sender=self.comm_manager.send_plugin_response,
                host_instance_id=self._host_instance_id,
            )

    async def _cleanup_host_table_async(self, *, timeout: float) -> None:
        lock_timeout = max(0.01, float(timeout))
        await asyncio.to_thread(self._pop_host_table_entry_sync, lock_timeout=lock_timeout)

    async def _close_transport_async(self, *, timeout: float) -> bool:
        if self._transport_closed:
            return True
        self.transport.close()
        closed = bool(getattr(self.transport, "_resources_closed", True))
        if (
            not closed
            and bool(getattr(self.transport, "_sockets_closed", False))
            and not bool(getattr(self.transport, "_pending_closed", True))
        ):
            await_pending = getattr(self.transport, "_await_pending_close", None)
            if callable(await_pending):
                await await_pending(timeout=min(1.0, max(0.05, float(timeout))))
                closed = bool(getattr(self.transport, "_resources_closed", True))
        return closed

    async def _run_shutdown_body(
        self,
        *,
        pool: SharedWorkerPool | None,
        was_loaded: bool,
        timeout: float,
        retry_host_table_only: bool = False,
    ) -> dict[str, Any] | None:
        cur_task = asyncio.current_task()
        shutdown_deadline = time.monotonic() + max(0.0, float(timeout))
        if retry_host_table_only:
            host_table_cleaned = False
            try:
                await self._cleanup_host_table_async(timeout=timeout)
                host_table_cleaned = True
            finally:
                with self._state_lock:
                    if host_table_cleaned:
                        self._host_table_cleaned = True
                    self._shutdown_completed = (
                        self._local_resources_cleaned
                        and self._host_table_cleaned
                        and not self._remote_unload_pending
                    )
                    if self._shutdown_task is cur_task:
                        self._shutdown_task = None
                self._sync_pending_cleanup_tracking(cleaned=self._shutdown_completed)
            return None

        unload_result: dict[str, Any] | None = None
        remote_unload_pending = self._remote_unload_pending
        try:
            if pool is not None and was_loaded:
                unload_result, remote_unload_pending = await self._execute_remote_unload(
                    pool=pool,
                    timeout=timeout,
                )
            elif pool is not None:
                pool.clear_cold_start_deadline(self.plugin_id)
                pool.detach_tenant(self.plugin_id, expected_host=self)
        finally:
            self._draining_shutdown_rpc = False
            comm_cleaned = self._comm_cleaned
            try:
                if not comm_cleaned:
                    await self.comm_manager.shutdown(timeout=timeout)
                    comm_cleaned = True
            finally:
                host_table_cleaned = self._host_table_cleaned
                transport_closed = self._transport_closed
                state.remove_downlink_sender(
                    self.plugin_id,
                    expected_sender=self.comm_manager.send_plugin_response,
                    host_instance_id=self._host_instance_id,
                )
                self._clear_host_bus_subscriptions()
                try:
                    if not transport_closed:
                        remaining_tr = max(0.05, shutdown_deadline - time.monotonic())
                        transport_closed = await self._close_transport_async(timeout=remaining_tr)
                    if (
                        comm_cleaned
                        and transport_closed
                        and not remote_unload_pending
                        and not host_table_cleaned
                    ):
                        remaining_lock = max(
                            0.01,
                            min(float(timeout), shutdown_deadline - time.monotonic()),
                        )
                        await self._cleanup_host_table_async(timeout=remaining_lock)
                        host_table_cleaned = True
                    elif comm_cleaned and not transport_closed:
                        raise RuntimeError(
                            f"Failed to close transport resources for shared plugin '{self.plugin_id}'"
                        )
                finally:
                    with self._state_lock:
                        if comm_cleaned:
                            self._comm_cleaned = True
                        if transport_closed:
                            self._transport_closed = True
                        self._remote_unload_pending = remote_unload_pending
                        self._local_resources_cleaned = (
                            self._comm_cleaned and self._transport_closed
                        )
                        if host_table_cleaned:
                            self._host_table_cleaned = True
                        self._shutdown_completed = (
                            self._local_resources_cleaned
                            and self._host_table_cleaned
                            and not self._remote_unload_pending
                        )
                        if self._shutdown_task is cur_task:
                            self._shutdown_task = None
                    self._sync_pending_cleanup_tracking(cleaned=self._shutdown_completed)
        return unload_result

    async def _shutdown_with_result(
        self,
        timeout: float = PLUGIN_SHUTDOWN_TIMEOUT,
    ) -> dict[str, Any] | None:
        """Unload only this tenant from the shared worker and return the unload report."""
        cur_task = asyncio.current_task()
        join_task: asyncio.Task[Any] | None = None
        join_future: concurrent.futures.Future[Any] | None = None
        created_task: asyncio.Task[Any] | None = None
        run_inline = False
        retry_host_table_only = False
        pool: SharedWorkerPool | None = None
        was_loaded = False

        with self._state_lock:
            is_exit_runner = (
                cur_task is not None and cur_task is self._unreported_exit_unload_task
            )
            if not is_exit_runner:
                in_flight = self._active_shutdown_task_locked(cur_task)
                if in_flight is not None:
                    join_task = in_flight
                elif self._shutdown_future is not None and not self._shutdown_future.done():
                    join_future = self._shutdown_future

            if join_task is None and join_future is None:
                if self._shutdown_completed:
                    return None
                retry_host_table_only = (
                    self._comm_cleaned
                    and self._transport_closed
                    and not self._remote_unload_pending
                    and not self._host_table_cleaned
                )
                if retry_host_table_only:
                    if is_exit_runner:
                        run_inline = True
                    else:
                        created_task = asyncio.create_task(
                            self._run_shutdown_body(
                                pool=None,
                                was_loaded=False,
                                timeout=timeout,
                                retry_host_table_only=True,
                            ),
                            name=f"shared-host-shutdown:{self.plugin_id}",
                        )
                        self._shutdown_task = created_task
                else:
                    self._unreported_exit_handling = True
                    self._startup_aborted = True
                    # If an earlier remote unload was unconfirmed and the worker had
                    # not exited, retry remote unload/exit confirmation; otherwise skip
                    # remote unload once already attempted or after shutdown_sync fallback.
                    if self._remote_unload_pending:
                        pool = self._pool
                        was_loaded = pool is not None
                    else:
                        pool = (
                            None
                            if (self._remote_unload_attempted or self._transport_closed)
                            else self._pool
                        )
                        was_loaded = False if pool is None else self._loaded
                    if pool is not None:
                        self._remote_unload_attempted = True
                        if was_loaded:
                            self._remote_unload_pending = True
                    if pool is not None and was_loaded and not self._comm_cleaned:
                        # Keep CH_COMM RPCs (e.g. self.config.base_dump()) open while UNLOAD_PLUGIN
                        # runs lifecycle.shutdown, while immediately revoking is_alive() and trigger().
                        self._draining_shutdown_rpc = True
                    self._stopped = True
                    self._loaded = False
                    if is_exit_runner:
                        run_inline = True
                    else:
                        created_task = asyncio.create_task(
                            self._run_shutdown_body(
                                pool=pool,
                                was_loaded=was_loaded,
                                timeout=timeout,
                                retry_host_table_only=False,
                            ),
                            name=f"shared-host-shutdown:{self.plugin_id}",
                        )
                        self._shutdown_task = created_task

        teardown_pool = self._pool
        if created_task is not None:
            if teardown_pool is not None:
                teardown_pool._register_host_teardown_task(created_task)
            else:
                self._pool_manager._register_host_teardown_task(created_task)

        if join_task is not None:
            return await self._await_unload_task(join_task)
        if join_future is not None:
            return await self._await_unload_future(join_future)

        if not retry_host_table_only:
            self.logger.info("Shutting down shared plugin {}", self.plugin_id)
            self.comm_manager.reject_startup_results()
            self._revoke_model_gateway_access()
            self._revoke_service_access()

        if run_inline:
            return await self._run_shutdown_body(
                pool=pool,
                was_loaded=was_loaded,
                timeout=timeout,
                retry_host_table_only=retry_host_table_only,
            )

        assert created_task is not None
        return await asyncio.shield(created_task)

    async def shutdown(self, timeout: float = PLUGIN_SHUTDOWN_TIMEOUT) -> None:
        """Unload only this tenant from the shared worker without disturbing roommates."""
        unload_res = await self._shutdown_with_result(timeout=timeout)
        if self._remote_unload_pending:
            err_msg = (
                str(unload_res.get("error") or "")
                if isinstance(unload_res, Mapping)
                else ""
            ) or f"Remote unload not confirmed for shared plugin '{self.plugin_id}'"
            raise PluginLifecycleError(self.plugin_id, "shutdown", err_msg)

    def _create_sync_unload_task_locked(
        self,
        *,
        pool: SharedWorkerPool,
        timeout: float,
    ) -> asyncio.Task[Any]:
        """Create and publish the outer sync-unload task on the current loop.

        Caller must hold ``self._state_lock`` on ``target_loop`` and must call
        ``pool._mark_unload_started()``, ``pool._mark_unload_op_started()``, and
        ``pool._register_host_teardown_task(task)`` synchronously after releasing
        ``self._state_lock``.
        """
        async def _run_sync_unload() -> dict[str, Any] | None:
            try:
                return await self._shutdown_with_result(timeout=timeout)
            except Exception:
                self.logger.exception(
                    "Failed scheduled sync unload for shared tenant '{}'",
                    self.plugin_id,
                )
                return None
            finally:
                with self._state_lock:
                    if self._unreported_exit_unload_task is asyncio.current_task():
                        self._unreported_exit_unload_task = None
                pool._mark_unload_finished()
                pool._mark_unload_op_finished()
                pool._schedule_idle_worker_cleanup()

        task = asyncio.create_task(
            _run_sync_unload(),
            name=f"shared-sync-unload:{pool.pool_id}:{self.plugin_id}",
            context=contextvars.Context(),
        )
        self._unreported_exit_unload_task = task
        return task

    async def _dispatch_sync_unload_on_target(
        self,
        *,
        pool: SharedWorkerPool,
        timeout: float,
    ) -> dict[str, Any] | None:
        spawned_here = False
        with self._state_lock:
            existing = self._active_shutdown_task_locked(None)
            if existing is not None:
                task = existing
            else:
                task = self._create_sync_unload_task_locked(pool=pool, timeout=timeout)
                spawned_here = True
        if spawned_here:
            pool._mark_unload_started()
            pool._mark_unload_op_started()
            pool._register_host_teardown_task(task)
        return await asyncio.shield(task)

    def shutdown_sync(self, timeout: float = PLUGIN_SHUTDOWN_TIMEOUT) -> None:
        self._startup_aborted = True
        if getattr(self, "comm_manager", None) is not None:
            self.comm_manager.reject_startup_results()
        self._revoke_model_gateway_access()
        self._revoke_service_access()

        try:
            running_loop: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
        except RuntimeError:
            running_loop = None

        pool = self._pool
        existing_task: asyncio.Task[Any] | None = None
        existing_future: concurrent.futures.Future[Any] | None = None
        spawned_same_loop_task: asyncio.Task[Any] | None = None
        dispatched_cf: concurrent.futures.Future[Any] | None = None
        target_loop: asyncio.AbstractEventLoop | None = None

        with self._state_lock:
            existing_task = self._active_shutdown_task_locked(None)
            if (
                existing_task is None
                and self._shutdown_future is not None
                and not self._shutdown_future.done()
            ):
                existing_future = self._shutdown_future

            if existing_task is None and existing_future is None:
                if self._shutdown_completed or self._transport_closed:
                    return
                if pool is not None and self._loaded:
                    owner_loop = getattr(pool, "_owner_loop", None)
                    if (
                        owner_loop is not None
                        and not owner_loop.is_closed()
                        and owner_loop.is_running()
                    ):
                        target_loop = owner_loop
                    else:
                        target_loop = running_loop

                    if target_loop is not None:
                        self._unreported_exit_handling = True
                        self._draining_shutdown_rpc = True
                        self._stopped = True
                        if running_loop is target_loop:
                            spawned_same_loop_task = self._create_sync_unload_task_locked(
                                pool=pool,
                                timeout=timeout,
                            )
                        else:
                            coro = self._dispatch_sync_unload_on_target(
                                pool=pool,
                                timeout=timeout,
                            )
                            try:
                                dispatched_cf = asyncio.run_coroutine_threadsafe(coro, target_loop)
                                self._shutdown_future = dispatched_cf
                            except RuntimeError:
                                coro.close()
                                self._unreported_exit_handling = False
                                self._draining_shutdown_rpc = False
                                target_loop = None
                if spawned_same_loop_task is None and dispatched_cf is None:
                    self._stopped = True
                    self._loaded = False

        if spawned_same_loop_task is not None and pool is not None:
            pool._mark_unload_started()
            pool._mark_unload_op_started()
            pool._register_host_teardown_task(spawned_same_loop_task)
            return

        if dispatched_cf is not None:
            def _clear_shutdown_future(done_cf: concurrent.futures.Future[Any]) -> None:
                with self._state_lock:
                    if self._shutdown_future is done_cf:
                        self._shutdown_future = None
                if not done_cf.cancelled():
                    done_cf.exception()

            dispatched_cf.add_done_callback(_clear_shutdown_future)
            if running_loop is not None:
                # Never block a different running event loop Y (which may host CH_COMM
                # consumers needed by lifecycle.shutdown); fire-and-observe on target_loop.
                return
            wait_timeout = max(0.5, float(timeout) + 1.5)
            try:
                dispatched_cf.result(timeout=wait_timeout)
                return
            except TimeoutError:
                # Let UNLOAD_PLUGIN finish on target_loop while unload fences stay held.
                self.logger.warning(
                    "shutdown_sync timed out waiting for shared tenant '{}' unload after {:.2f}s; continuing on owner loop",
                    self.plugin_id,
                    wait_timeout,
                )
                return
            except Exception:
                self.logger.exception(
                    "shutdown_sync remote unload failed for shared tenant '{}'",
                    self.plugin_id,
                )
                if target_loop is not None and not target_loop.is_closed() and target_loop.is_running():
                    return

        if existing_task is not None or existing_future is not None:
            if running_loop is not None:
                return
            wait_timeout = max(0.5, float(timeout) + 1.5)
            if existing_future is not None:
                try:
                    existing_future.result(timeout=wait_timeout)
                except TimeoutError:
                    self.logger.warning(
                        "shutdown_sync timed out waiting for in-flight shared tenant '{}' unload after {:.2f}s",
                        self.plugin_id,
                        wait_timeout,
                    )
                except Exception:
                    self.logger.exception(
                        "shutdown_sync observed failed in-flight unload for shared tenant '{}'",
                        self.plugin_id,
                    )
                return
            assert existing_task is not None
            task_loop = existing_task.get_loop()
            if not task_loop.is_closed() and task_loop.is_running():
                async def _await_existing_shielded() -> dict[str, Any] | None:
                    return await asyncio.shield(existing_task)

                coro_existing = _await_existing_shielded()
                try:
                    cf_existing = asyncio.run_coroutine_threadsafe(coro_existing, task_loop)
                except RuntimeError:
                    coro_existing.close()
                else:
                    try:
                        cf_existing.result(timeout=wait_timeout)
                        return
                    except TimeoutError:
                        self.logger.warning(
                            "shutdown_sync timed out waiting for in-flight shared tenant '{}' unload after {:.2f}s",
                            self.plugin_id,
                            wait_timeout,
                        )
                        return
                    except Exception:
                        self.logger.exception(
                            "shutdown_sync observed failed in-flight unload for shared tenant '{}'",
                            self.plugin_id,
                        )
                        if not task_loop.is_closed() and task_loop.is_running():
                            return

        self._mark_locally_stopped()
        if pool is not None:
            pool.clear_cold_start_deadline(self.plugin_id)
            pool.detach_tenant(self.plugin_id, expected_host=self)
        if getattr(self, "comm_manager", None) is not None:
            ev = getattr(self.comm_manager, "_shutdown_event", None)
            if ev is not None:
                try:
                    ev.set()
                except Exception:
                    # Best-effort sync shutdown signal; comm manager may already be closed.
                    pass
        self._draining_shutdown_rpc = False
        sender = (
            getattr(self.comm_manager, "send_plugin_response", None)
            if getattr(self, "comm_manager", None) is not None
            else None
        )
        state.remove_downlink_sender(
            self.plugin_id,
            expected_sender=sender,
            host_instance_id=self._host_instance_id,
        )
        self._clear_host_bus_subscriptions()
        transport_closed = self._transport_closed
        try:
            if not transport_closed:
                self.transport.close()
                transport_closed = bool(getattr(self.transport, "_resources_closed", True))
        finally:
            with self._state_lock:
                self._remote_unload_attempted = True
                if transport_closed:
                    self._transport_closed = True
                self._local_resources_cleaned = self._comm_cleaned and self._transport_closed
                self._shutdown_completed = (
                    self._local_resources_cleaned
                    and self._host_table_cleaned
                    and not self._remote_unload_pending
                )
            self._sync_pending_cleanup_tracking(cleaned=self._shutdown_completed)

    async def trigger(
        self,
        entry_id: str,
        args: dict[str, Any],
        timeout: float | None = PLUGIN_TRIGGER_TIMEOUT,
    ) -> Any:
        if self._draining_shutdown_rpc:
            raise RuntimeError(f"Plugin '{self.plugin_id}' is shutting down")
        with self._state_lock:
            self._in_flight_count += 1
        try:
            return await self.comm_manager.trigger(entry_id, args, timeout)
        finally:
            with self._state_lock:
                self._in_flight_count = max(0, self._in_flight_count - 1)

    async def trigger_custom_event(
        self,
        event_type: str,
        event_id: str,
        args: dict[str, Any],
        timeout: float = PLUGIN_TRIGGER_TIMEOUT,
    ) -> Any:
        if self._draining_shutdown_rpc:
            raise RuntimeError(f"Plugin '{self.plugin_id}' is shutting down")
        with self._state_lock:
            self._in_flight_count += 1
        try:
            return await self.comm_manager.trigger_custom_event(event_type, event_id, args, timeout)
        finally:
            with self._state_lock:
                self._in_flight_count = max(0, self._in_flight_count - 1)

    async def freeze(self, timeout: float = PLUGIN_TRIGGER_TIMEOUT) -> dict[str, Any]:
        result = await self.comm_manager.send_freeze_command(timeout=timeout)
        if not isinstance(result, Mapping):
            return {"success": False, "error": "invalid freeze result"}
        payload = dict(result)
        if payload.get("success"):
            was_loaded_before = self._loaded and self._pool is not None
            unload_res = await self._shutdown_with_result(timeout=timeout)
            confirmed = (
                True
                if not was_loaded_before
                else self._is_remote_unload_confirmed(unload_res)
            )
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
        policy_store: TenantPolicyStoreProtocol | None = None,
    ) -> None:
        self.pool_id = pool_id
        self._manager = manager
        self._policy_store = policy_store or get_default_tenant_policy_store()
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
        self._exited_cleanup_targets: set[tuple[int | None, int]] = set()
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
        self._retiring = False
        self._shutdown_in_progress = 0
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
        self._background_tasks_lock = threading.Lock()
        self._background_tasks: set[asyncio.Task[Any]] = set()
        self._host_teardown_tasks: set[asyncio.Task[Any]] = set()
        self._pending_cleanup_hosts: set[SharedPluginHost] = set()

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

        try:
            prev_exited = await self._cleanup_worker_resources_locked(join_timeout=1.0)
        finally:
            if dead_tenants:
                self._manager.spawn_recovery_task(
                    self._finalize_worker_crash_handoff(dead_tenants, dead_exitcode),
                    name=f"shared-crash-handoff:{self.pool_id}",
                )
        if not prev_exited:
            raise RuntimeError(
                f"Previous shared worker process for pool '{self.pool_id}' failed to exit"
            )
        self._tainted_worker_gen = None
        self._stopping_worker = False
        self._starting_worker = True

        loop = asyncio.get_running_loop()
        self._owner_loop = loop
        transport: HostTransport | None = None
        creation_cancelled = threading.Event()
        start_task: asyncio.Task[None] | None = None
        try:
            raw_worker_timeout = float(timeout)
            if raw_worker_timeout <= 0:
                raise TimeoutError(
                    f"Shared worker pool '{self.pool_id}' startup deadline expired before launch"
                )
            deadline = time.monotonic() + raw_worker_timeout
            pol_remaining = deadline - time.monotonic()
            if pol_remaining <= 0:
                raise TimeoutError(
                    f"Shared worker pool '{self.pool_id}' startup deadline expired before reading pool policy"
                )
            try:
                async with asyncio.timeout_at(loop.time() + pol_remaining):
                    policy = await asyncio.to_thread(self._pool_policy)
            except (asyncio.TimeoutError, TimeoutError):
                raise TimeoutError(
                    f"Shared worker pool '{self.pool_id}' startup deadline expired while reading pool policy"
                ) from None
            if time.monotonic() >= deadline:
                raise TimeoutError(
                    f"Shared worker pool '{self.pool_id}' startup deadline expired while reading pool policy"
                )
            transport = HostTransport()
            context = multiprocessing
            if sys.platform == "darwin" and multiprocessing.get_start_method() == "fork":
                context = multiprocessing.get_context("spawn")
            stop_event = context.Event()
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
            if (deadline - time.monotonic()) <= 0:
                raise TimeoutError(
                    f"Shared worker pool '{self.pool_id}' startup deadline expired before launch"
                )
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
            try:
                async with asyncio.timeout_at(loop.time() + remaining):
                    ready = await ready_future
            except (asyncio.TimeoutError, TimeoutError):
                raise TimeoutError(
                    f"Shared worker pool '{self.pool_id}' startup deadline expired waiting for WORKER_READY"
                ) from None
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
            # Keep both policy-store reads and live push off the tenant startup critical
            # path so policy sync cannot block startup or hold the pool lock past deadline.
            deferred_policy: PoolPolicy | None = None
            deferred_version: int | None = None
            pending = self._pending_policy
            if self._pending_policy_sync and pending is not None:
                pending_ver, pending_pol = pending
                if pending_ver == self._policy_sync_version:
                    deferred_version = pending_ver
                    deferred_policy = pending_pol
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
                baseline_version = self._policy_sync_version
                baseline_sensitivity = self._effective_sensitivity
                self._applied_policy_version = max(
                    self._applied_policy_version,
                    baseline_version,
                )
                self._pending_policy_sync = False
                self._pending_policy = None
                self._starting_worker = False
                self._spawn_background_task(
                    self._reconcile_policy_after_worker_start(
                        expected_gen=cur_gen,
                        baseline_version=baseline_version,
                        baseline_sensitivity=baseline_sensitivity,
                    ),
                    name=f"shared-policy-reconcile:{self.pool_id}",
                )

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
                self._control_transport = transport
            await self._cleanup_worker_resources_locked(join_timeout=2.0)
            raise
        finally:
            self._starting_worker = False

    async def _reconcile_policy_after_worker_start(
        self,
        *,
        expected_gen: int,
        baseline_version: int,
        baseline_sensitivity: str,
    ) -> None:
        """Re-read pool policy off the startup critical path and push any drift to the live worker."""
        try:
            latest_policy = await asyncio.to_thread(self._pool_policy)
        except Exception as exc:
            self.logger.debug(
                "Post-start policy reconcile read failed for pool '{}': {}",
                self.pool_id,
                exc,
            )
            return
        if (
            self._retired
            or self._retiring
            or self._stopping_worker
            or self._worker_gen != expected_gen
            or not self.is_alive()
        ):
            return
        if self._policy_sync_version != baseline_version or self._pending_policy_sync:
            return
        if latest_policy.watchdog_sensitivity == baseline_sensitivity:
            return
        self._policy_sync_version += 1
        target_version = self._policy_sync_version
        self._pending_policy_sync = True
        self._pending_policy = (target_version, latest_policy)
        await self._apply_policy_update_on_owner_loop(
            latest_policy,
            sync_version=target_version,
        )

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
            try:
                async with asyncio.timeout(budget):
                    try:
                        await transport.send_command(wire)
                    except Exception:
                        if fut.done() and not fut.cancelled():
                            fut_exc = fut.exception()
                            if isinstance(fut_exc, _WorkerStoppedError):
                                raise fut_exc from None
                        if self._stopping_worker or self._control_transport is not transport:
                            raise _WorkerStoppedError(
                                f"Shared worker pool '{self.pool_id}' stopped before '{cmd_type}' was sent"
                            ) from None
                        raise
                    result = await fut
            except (asyncio.TimeoutError, TimeoutError):
                if fut.done() and not fut.cancelled():
                    fut_exc = fut.exception()
                    if isinstance(fut_exc, _WorkerStoppedError):
                        raise fut_exc from None
                if self._stopping_worker or self._control_transport is not transport:
                    raise _WorkerStoppedError(
                        f"Shared worker pool '{self.pool_id}' stopped before '{cmd_type}' completed"
                    ) from None
                raise
            self._last_worker_heartbeat = time.monotonic()
            return dict(result) if isinstance(result, Mapping) else {"success": False, "error": "invalid reply"}
        finally:
            self._pending_control.pop(req_id, None)
            if fut.done() and not fut.cancelled():
                fut.exception()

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
                        unreported_exits = payload.get("unreported_exits")
                        if isinstance(unreported_exits, list):
                            for exit_item in unreported_exits:
                                if isinstance(exit_item, Mapping):
                                    self._handle_tenant_exited_event(exit_item)
                elif msg_type == WATCHDOG_EVENT_TYPE:
                    self._handle_watchdog_event(payload)
                elif msg_type == TENANT_EXITED_TYPE:
                    self._handle_tenant_exited_event(payload)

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
                            expected_worker_gen=worker_gen if worker_gen is not None else self._worker_gen,
                        ),
                        name=f"shared-heartbeat-stall:{self.pool_id}",
                    )
                    break

    def _track_pending_host_cleanup(self, host: SharedPluginHost) -> None:
        handoff_to_manager = False
        with self._background_tasks_lock:
            if self._retired:
                handoff_to_manager = True
            else:
                self._pending_cleanup_hosts.add(host)
        if handoff_to_manager:
            self._manager._track_pending_host_cleanup(host)

    def _clear_pending_host_cleanup(self, host: SharedPluginHost) -> None:
        with self._background_tasks_lock:
            self._pending_cleanup_hosts.discard(host)

    def _register_host_teardown_task(self, task: asyncio.Task[Any]) -> None:
        if task.done():
            return
        handoff_to_manager = False
        with self._background_tasks_lock:
            if self._retired:
                handoff_to_manager = True
            else:
                self._background_tasks.add(task)
                self._host_teardown_tasks.add(task)
        if handoff_to_manager:
            self._manager._register_host_teardown_task(task)
            return

        def _cleanup_done(done_task: asyncio.Task[Any]) -> None:
            with self._background_tasks_lock:
                self._background_tasks.discard(done_task)
                self._host_teardown_tasks.discard(done_task)

        task_loop = task.get_loop()
        try:
            running_loop: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
        except RuntimeError:
            running_loop = None
        if running_loop is task_loop:
            task.add_done_callback(_cleanup_done)
        elif not task_loop.is_closed():
            try:
                task_loop.call_soon_threadsafe(task.add_done_callback, _cleanup_done)
            except RuntimeError:
                if task.done():
                    _cleanup_done(task)
            else:
                if task.done():
                    _cleanup_done(task)
        elif task.done():
            _cleanup_done(task)

    def _spawn_background_task(
        self,
        coro: Awaitable[Any],
        *,
        name: str,
        teardown: bool = False,
    ) -> asyncio.Task[Any]:
        # Use a clean Context so background pool tasks never inherit an HTTP
        # request's bounded_operation_wait budget.
        task = asyncio.create_task(coro, name=name, context=contextvars.Context())
        if teardown:
            self._register_host_teardown_task(task)
        else:
            with self._background_tasks_lock:
                self._background_tasks.add(task)

            def _cleanup_bg(done_task: asyncio.Task[Any]) -> None:
                with self._background_tasks_lock:
                    self._background_tasks.discard(done_task)

            task.add_done_callback(_cleanup_bg)
        return task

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

    def _handle_tenant_exited_event(self, payload: Mapping[str, Any]) -> None:
        plugin_id = str(payload.get("plugin_id") or "").strip()
        if not plugin_id:
            return
        expected_host_id = str(payload.get("host_instance_id") or "").strip() or None
        reason = str(payload.get("reason") or "tenant_exited")
        with self._tenants_lock:
            host = self._tenants.get(plugin_id)
            if host is None:
                return
            if expected_host_id is not None and host._host_instance_id != expected_host_id:
                return

        try:
            asyncio.get_running_loop()
            has_loop = True
        except RuntimeError:
            has_loop = False

        async def _collect_unload_and_teardown() -> dict[str, Any] | None:
            try:
                return await host._shutdown_with_result(timeout=PLUGIN_SHUTDOWN_TIMEOUT)
            except Exception:
                self.logger.exception(
                    "Failed to collect unload result for unexpectedly exited tenant '{}' in pool '{}'",
                    plugin_id,
                    self.pool_id,
                )
                return None
            finally:
                with host._state_lock:
                    if host._unreported_exit_unload_task is asyncio.current_task():
                        host._unreported_exit_unload_task = None
                self._mark_unload_finished()
                self._mark_unload_op_finished()
                self._schedule_idle_worker_cleanup()

        exit_task: asyncio.Task[Any] | None = None
        with host._state_lock:
            if (
                host._unreported_exit_handling
                or host._transport_closed
                or host._comm_cleaned
                or host._shutdown_completed
                or host._active_shutdown_task_locked(None) is not None
                or (host._shutdown_future is not None and not host._shutdown_future.done())
            ):
                return
            host._unreported_exit_handling = True
            host._startup_aborted = True
            host._draining_shutdown_rpc = has_loop
            host._stopped = True
            if has_loop:
                exit_task = asyncio.create_task(
                    _collect_unload_and_teardown(),
                    name=f"shared-tenant-exit-unload:{self.pool_id}:{plugin_id}",
                    context=contextvars.Context(),
                )
                host._unreported_exit_unload_task = exit_task

        if exit_task is not None:
            # Hold both remote-unload and full unload-op fences synchronously before yielding
            # so replacement load_tenant and DELETE pool waits both observe completion through
            # comm_manager.shutdown() teardown.
            self._mark_unload_started()
            self._mark_unload_op_started()
            self._register_host_teardown_task(exit_task)

        self.logger.warning(
            "Shared tenant '{}' exited unexpectedly in pool '{}' ({}); revoking liveness and collecting unload report",
            plugin_id,
            self.pool_id,
            reason,
        )
        self.clear_cold_start_deadline(plugin_id, host._worker_gen)
        comm_manager = getattr(host, "comm_manager", None)
        if comm_manager is not None:
            reject_startup = getattr(comm_manager, "reject_startup_results", None)
            if callable(reject_startup):
                reject_startup()
        host._revoke_model_gateway_access()
        host._revoke_service_access()

        if exit_task is not None:
            return

        host._draining_shutdown_rpc = False
        with self._tenants_lock:
            if self._tenants.get(plugin_id) is host:
                self._tenants.pop(plugin_id, None)
        host._mark_locally_stopped()
        host_table_cleaned = False
        try:
            with state.acquire_plugin_hosts_write_lock():
                if state.plugin_hosts.get(plugin_id) is host:
                    state.plugin_hosts.pop(plugin_id, None)
                sender = getattr(comm_manager, "send_plugin_response", None)
                state.remove_downlink_sender(
                    plugin_id,
                    expected_sender=sender,
                    host_instance_id=host._host_instance_id,
                )
                host_table_cleaned = True
        finally:
            if not host_table_cleaned:
                sender = getattr(comm_manager, "send_plugin_response", None)
                state.remove_downlink_sender(
                    plugin_id,
                    expected_sender=sender,
                    host_instance_id=host._host_instance_id,
                )
            transport = getattr(host, "transport", None)
            close_fn = getattr(transport, "close", None)
            if callable(close_fn):
                try:
                    close_fn()
                except Exception:
                    pass
            with host._state_lock:
                host._transport_closed = True
                host._local_resources_cleaned = host._comm_cleaned and host._transport_closed
                if host_table_cleaned:
                    host._host_table_cleaned = True
                host._shutdown_completed = (
                    host._local_resources_cleaned and host._host_table_cleaned
                )

    def _match_watchdog_host(
        self,
        plugin_id: str,
        event_host_instance_id: str | None,
    ) -> SharedPluginHost | None:
        """Resolve the tenant host matching ``event_host_instance_id`` without blaming a replacement."""
        with self._tenants_lock:
            cur_tenant = self._tenants.get(plugin_id)
            unloading_tenant = self._unloading_tenants.get(plugin_id)
        if event_host_instance_id is not None:
            if cur_tenant is not None and cur_tenant._host_instance_id == event_host_instance_id:
                return cur_tenant
            if (
                unloading_tenant is not None
                and unloading_tenant._host_instance_id == event_host_instance_id
            ):
                return unloading_tenant
            return None
        return cur_tenant or unloading_tenant

    def _handle_watchdog_event(self, payload: dict[str, Any]) -> None:
        kind = str(payload.get("kind") or "soft_lag")
        plugin_id = str(payload.get("plugin_id") or "").strip()
        event_host_instance_id = str(payload.get("host_instance_id") or "").strip() or None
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
                    expected_worker_gen=self._worker_gen,
                ),
                name=f"shared-stall-recycle:{self.pool_id}",
            )
            return

        if not plugin_id:
            return

        if kind == "sustained_blocking":
            active_host = self._match_watchdog_host(plugin_id, event_host_instance_id)
            if event_host_instance_id is not None and active_host is None:
                # Stale host instance already replaced: recycle the stalled worker without
                # polluting the replacement instance's profile or persisting a wrong-version demotion.
                self._manager.spawn_recovery_task(
                    self._recycle_worker_and_recover(
                        reason="worker_stall_recovery",
                        blamed_plugin_id=None,
                        blamed_reason=None,
                        blamed_evidence=None,
                        expected_worker_gen=self._worker_gen,
                    ),
                    name=f"shared-sustained-recycle:{self.pool_id}:{plugin_id}",
                )
                return
            profile = self._profile_for(plugin_id)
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
                    expected_worker_gen=self._worker_gen,
                    blamed_version=(
                        active_host.plugin_version if active_host is not None else None
                    ),
                    blamed_channel=(
                        active_host.install_channel if active_host is not None else None
                    ),
                ),
                name=f"shared-sustained-recycle:{self.pool_id}:{plugin_id}",
            )
            return

        self._last_worker_heartbeat = time.monotonic()
        active_host = self._match_watchdog_host(plugin_id, event_host_instance_id)
        if event_host_instance_id is not None and active_host is None:
            # Reject stale watchdog frames from a replaced/gone host instance before updating
            # blocking history or persisting a version-bound demotion against a replacement host.
            return
        profile = self._profile_for(plugin_id)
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
                migrate_now=active_host is not None,
                host_instance_id=(
                    getattr(active_host, "_host_instance_id", None)
                    if active_host is not None
                    else event_host_instance_id
                ),
                plugin_version=(
                    active_host.plugin_version if active_host is not None else None
                ),
                install_channel=(
                    active_host.install_channel if active_host is not None else None
                ),
            )

    def _can_auto_demote(self, plugin_id: str) -> bool:
        policy = self._pool_policy()
        if not policy.auto_demote:
            return False
        policy_snap_fn = getattr(self._policy_store, "policy_snapshot", None)
        snap = policy_snap_fn() if callable(policy_snap_fn) else self._policy_store.snapshot()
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
        host_instance_id: str | None = None,
        plugin_version: str | None = None,
        install_channel: str | None = None,
    ) -> None:
        if plugin_version is None or install_channel is None:
            resolved_version, resolved_channel = self._resolve_tenant_identity(plugin_id)
            if plugin_version is None:
                plugin_version = resolved_version
            if install_channel is None:
                install_channel = resolved_channel
        target_host_instance_id = host_instance_id
        if target_host_instance_id is None:
            with self._tenants_lock:
                target_host = self._tenants.get(plugin_id) or self._unloading_tenants.get(plugin_id)
                target_host_instance_id = (
                    getattr(target_host, "_host_instance_id", None)
                    if target_host is not None
                    else None
                )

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
                if migrate_now and target_host_instance_id is not None:
                    handler = self._manager.get_migration_handler()
                    if handler is not None:
                        await _invoke_migration_handler(
                            handler,
                            plugin_id,
                            reason_code,
                            host_instance_id=target_host_instance_id,
                        )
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
        expected_worker_gen: int | None = None,
        blamed_version: str | None = None,
        blamed_channel: str | None = None,
    ) -> None:
        """Tear down a tainted or stalled worker and recover every active tenant."""
        if self._recycle_in_progress:
            return
        self._recycle_in_progress = True
        try:
            resolved_blamed_version = blamed_version or ""
            resolved_blamed_channel = blamed_channel or ""
            async with self._get_lock():
                if self._stopping_worker:
                    return
                if expected_worker_gen is not None and self._worker_gen != expected_worker_gen:
                    return
                if blamed_plugin_id and (blamed_version is None or blamed_channel is None):
                    live_ver, live_chan = self._resolve_tenant_identity(blamed_plugin_id)
                    if blamed_version is None:
                        resolved_blamed_version = live_ver
                    if blamed_channel is None:
                        resolved_blamed_channel = live_chan
                affected = self._detach_dead_tenants_locked(
                    exitcode=-1,
                    only_worker_gen=self._worker_gen,
                )
                await self._stop_worker_locked(timeout=2.0)

            to_recover: list[tuple[str, str, str]] = []
            if blamed_plugin_id and blamed_reason is not None:
                plugin_version = resolved_blamed_version
                install_channel = resolved_blamed_channel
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
                to_recover.append((host.plugin_id, host_reason, host._host_instance_id))

            handler = self._manager.get_migration_handler()
            if handler is not None:
                for pid, rec_reason, rec_host_id in to_recover:
                    self._manager.spawn_recovery_task(
                        _invoke_migration_handler(
                            handler,
                            pid,
                            rec_reason,
                            host_instance_id=rec_host_id,
                        ),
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
        to_recover: list[tuple[str, str, str]] = []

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
            to_recover.append((host.plugin_id, reason, host._host_instance_id))

        handler = self._manager.get_migration_handler()
        if handler is not None:
            for plugin_id, reason, rec_host_id in to_recover:
                self._manager.spawn_recovery_task(
                    _invoke_migration_handler(
                        handler,
                        plugin_id,
                        reason,
                        host_instance_id=rec_host_id,
                    ),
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

        def _startup_abort_exc(message: str) -> BaseException:
            if host._shutdown_aborted or self._manager.is_shutting_down():
                return PluginLifecycleError(host.plugin_id, "startup", message)
            return asyncio.CancelledError(message)

        if host._startup_aborted:
            raise _startup_abort_exc(f"startup aborted before loading '{host.plugin_id}'")

        # Synchronize policy-existence, pool-generation, and tenant slot admission
        # under TenantPolicyStore._lock WITHOUT holding self._get_lock(), so a slow
        # policy-store write or cancelled startup never blocks concurrent pool
        # unloads/shutdowns. A lock-free threading.Event coordinates cancel / deadline
        # fencing without ever blocking the event loop on the admission worker thread.
        admit_cancelled = threading.Event()
        admit_committed = False

        def _admit_from_state(
            policy: PoolPolicy | None,
            *,
            eff_enabled: bool,
            override: Any | None = None,
            active_demotion: Any | None = None,
        ) -> str | None:
            nonlocal admit_committed
            if admit_cancelled.is_set() or host._startup_aborted:
                return "startup_aborted"
            if time.monotonic() >= deadline:
                return "startup_timeout"
            if not eff_enabled:
                return "shared_host_disabled"
            if override is not None:
                override_mode = getattr(override, "target_mode", None)
                override_pool = getattr(override, "pool_id", None)
                if override_mode == "dedicated":
                    return "assignment_changed_to_dedicated"
                if override_mode == "shared" and override_pool and override_pool != self.pool_id:
                    return "assignment_pool_changed"
                if host._planned_reason_code == "user_override_shared" and (
                    override_mode != "shared" or override_pool != self.pool_id
                ):
                    return "assignment_override_cleared"
            elif host._planned_reason_code == "user_override_shared":
                return "assignment_override_cleared"
            if active_demotion is not None:
                locked_override = bool(
                    override is not None
                    and getattr(override, "target_mode", None) == "shared"
                    and getattr(override, "lock_assignment", False)
                )
                if not locked_override:
                    return "watchdog_demoted"
            if policy is None:
                with self._tenants_lock:
                    no_tenants = (
                        not self._tenants
                        and not self._pending_admissions
                        and not self._retiring
                        and self._shutdown_in_progress == 0
                    )
                should_evict = False
                if (
                    no_tenants
                    and self._active_unloads == 0
                    and self._active_unload_ops == 0
                    and not self.is_alive()
                    and self._control_transport is None
                    and not self._starting_worker
                ):
                    with self._background_tasks_lock:
                        has_pending_teardown = (
                            any(not t.done() for t in self._host_teardown_tasks)
                            or bool(self._pending_cleanup_hosts)
                        )
                        if not has_pending_teardown:
                            self._retired = True
                            should_evict = True
                if should_evict:
                    self._manager._evict_if_same(self.pool_id, self)
                return "pool_policy_deleted"
            if (
                host._expected_pool_instance_id is not None
                and policy.pool_instance_id != host._expected_pool_instance_id
            ):
                return "pool_generation_changed"
            with self._tenants_lock:
                if admit_cancelled.is_set() or host._startup_aborted:
                    return "startup_aborted"
                if (
                    self._retired
                    or self._retiring
                    or self._shutdown_in_progress > 0
                    or self._manager.get_pool(self.pool_id) is not self
                ):
                    return "pool_retired"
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
                if admit_cancelled.is_set() or host._startup_aborted:
                    if self._pending_admissions.get(host.plugin_id) is host:
                        self._pending_admissions.pop(host.plugin_id, None)
                    admit_committed = False
                    return "startup_aborted"
            return None

        def _admit_with_policy_snapshot(snap: TenantPolicySnapshot) -> str | None:
            env_override = is_shared_host_env_enabled()
            eff_enabled = env_override if env_override is not None else bool(snap.shared_host_enabled)
            policy = snap.pools.get(self.pool_id)
            override = snap.user_overrides.get(host.plugin_id)
            demotion_rec = snap.watchdog_demotions.get(host.plugin_id)
            active_demotion = None
            if demotion_rec is not None:
                rec_ver = str(getattr(demotion_rec, "plugin_version", "") or "").strip()
                cur_ver = str(host.plugin_version or "").strip()
                if not rec_ver or not cur_ver or rec_ver == cur_ver:
                    active_demotion = demotion_rec
            return _admit_from_state(
                policy,
                eff_enabled=eff_enabled,
                override=override,
                active_demotion=active_demotion,
            )

        def _admit_tenant_locked(policy: PoolPolicy | None) -> str | None:
            eff_enabled_fn = getattr(self._policy_store, "effective_shared_host_enabled", None)
            eff_enabled = bool(eff_enabled_fn()) if callable(eff_enabled_fn) else True
            return _admit_from_state(policy, eff_enabled=eff_enabled)

        run_with_policy_lock = getattr(self._policy_store, "run_with_policy_lock", None)
        pool_lock_patched = "run_with_pool_lock" in getattr(self._policy_store, "__dict__", {})
        if callable(run_with_policy_lock) and not pool_lock_patched:
            admit_coro = asyncio.to_thread(
                run_with_policy_lock,
                _admit_with_policy_snapshot,
            )
        else:
            admit_coro = asyncio.to_thread(
                self._policy_store.run_with_pool_lock,
                self.pool_id,
                _admit_tenant_locked,
            )

        admit_task = asyncio.create_task(
            admit_coro,
            name=f"shared-admit-tenant:{self.pool_id}:{host.plugin_id}",
            context=contextvars.Context(),
        )
        with self._background_tasks_lock:
            self._background_tasks.add(admit_task)

        def _finish_admit_task(task: asyncio.Task[Any]) -> None:
            with self._background_tasks_lock:
                self._background_tasks.discard(task)
            if not task.cancelled():
                task.exception()
            if admit_cancelled.is_set():
                if admit_committed:
                    _rollback_pending_reservation()
                else:
                    host._admission_rolled_back = True
                    with self._tenants_lock:
                        no_tenants = not self._tenants and not self._pending_admissions
                    if no_tenants:
                        self._schedule_idle_worker_cleanup()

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
            host._startup_aborted = True
            host._admission_rolled_back = True
            admit_cancelled.set()
            if admit_task.done() and admit_committed:
                _rollback_pending_reservation()

        admit_budget = deadline - time.monotonic()
        if admit_budget <= 0:
            _abort_admission()
            raise TimeoutError(f"startup deadline expired before loading '{host.plugin_id}'")
        try:
            reject_reason = await asyncio.wait_for(asyncio.shield(admit_task), timeout=admit_budget)
        except asyncio.CancelledError:
            _abort_admission()
            cur_task = asyncio.current_task()
            caller_cancelled = cur_task is not None and cur_task.cancelling() > 0
            if not caller_cancelled and (
                host._shutdown_aborted
                or self._manager.is_shutting_down()
                or self._retiring
            ):
                raise PluginLifecycleError(
                    host.plugin_id,
                    "startup",
                    f"startup aborted during admission for '{host.plugin_id}'",
                ) from None
            raise asyncio.CancelledError(f"startup aborted during admission for '{host.plugin_id}'") from None
        except (asyncio.TimeoutError, TimeoutError):
            _abort_admission()
            raise TimeoutError(f"startup deadline expired during admission for '{host.plugin_id}'") from None

        if reject_reason == "startup_aborted":
            host._admission_rolled_back = True
            raise _startup_abort_exc(f"startup aborted before loading '{host.plugin_id}'")
        if reject_reason == "startup_timeout":
            host._admission_rolled_back = True
            raise TimeoutError(f"startup deadline expired during admission for '{host.plugin_id}'")
        if reject_reason is not None:
            host._admission_rolled_back = True
            raise PoolUnavailableError(host.plugin_id, self.pool_id, reject_reason)
        host._admission_rolled_back = False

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
                        raise _startup_abort_exc(f"startup aborted before loading '{host.plugin_id}'")
                    if (
                        self._retired
                        or self._retiring
                        or self._shutdown_in_progress > 0
                        or self._manager.get_pool(self.pool_id) is not self
                    ):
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
                raise _startup_abort_exc(
                    f"startup aborted before sending LOAD_PLUGIN for '{host.plugin_id}'"
                )
            raise TimeoutError(f"startup deadline expired before sending LOAD_PLUGIN for '{host.plugin_id}'")
        with self._tenants_lock:
            reservation_active = (
                self._tenants.get(host.plugin_id) is host
                and host._worker_gen is not None
                and host._worker_gen == self._worker_gen
            )
            load_worker_gen = self._worker_gen if reservation_active else None
            load_worker_proc = self._process if reservation_active else None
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
            host._loaded_worker_gen = load_worker_gen
            host._remote_unload_proc = load_worker_proc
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
        stale_target_exited = False
        stale_target_alive = False
        exited_cleanup_target: tuple[Any, int | None] | None = None
        unload_worker_gen = 0
        unload_proc: Any = None
        should_send_unload = False
        async with self._get_lock():
            with self._tenants_lock:
                if self._tenants.get(host.plugin_id) is host:
                    self._tenants.pop(host.plugin_id, None)
                if self._pending_admissions.get(host.plugin_id) is host:
                    self._pending_admissions.pop(host.plugin_id, None)
            target_gen = (
                host._loaded_worker_gen
                if host._loaded_worker_gen is not None
                else host._worker_gen
            )
            target_proc = host._remote_unload_proc
            host._worker_gen = None
            if target_proc is not None and self._is_process_exited(target_proc):
                stale_target_exited = True
                same_worker = (
                    (
                        self._process is target_proc
                        or (
                            self._process is None
                            and self._control_transport is not None
                        )
                    )
                    and (target_gen is None or target_gen == self._worker_gen)
                )
                if same_worker and self._active_unloads == 0:
                    with self._tenants_lock:
                        no_tenants_exited = (
                            not self._tenants and not self._pending_admissions
                        )
                    if no_tenants_exited:
                        exited_cleanup_target = (target_proc, target_gen)
            elif (
                (target_gen is not None and target_gen != self._worker_gen)
                or (target_proc is not None and target_proc is not self._process)
            ):
                if target_proc is not None and not self._is_process_exited(target_proc):
                    stale_target_alive = True
                else:
                    stale_target_exited = True
            else:
                with self._tenants_lock:
                    self._unloading_tenants[host.plugin_id] = host
                profile = self._profile_for(host.plugin_id)
                profile.sync_version(host.plugin_version, install_channel=host.install_channel)
                unload_worker_gen = self._worker_gen
                unload_proc = self._process
                if host._remote_unload_proc is None and unload_proc is not None:
                    host._remote_unload_proc = unload_proc
                if (
                    host._loaded_worker_gen is None
                    and unload_worker_gen > 0
                    and unload_proc is not None
                ):
                    host._loaded_worker_gen = unload_worker_gen
                should_send_unload = self.is_alive() and self._control_transport is not None
                if should_send_unload:
                    self._mark_unload_started()

        if stale_target_exited:
            if exited_cleanup_target is not None:
                self.schedule_exited_worker_cleanup(
                    expected_proc=exited_cleanup_target[0],
                    expected_gen=exited_cleanup_target[1],
                )
            return {
                "success": True,
                "data": {
                    "unloaded": True,
                    "plugin_id": host.plugin_id,
                    "pool_id": self.pool_id,
                    "lingering_threads": [],
                    "unclean_tasks_count": 0,
                    "clean": True,
                    "worker_exited": True,
                },
            }
        if stale_target_alive:
            return {
                "success": False,
                "error": "Original worker process is still alive after pool generation changed",
                "data": {
                    "unloaded": False,
                    "plugin_id": host.plugin_id,
                    "pool_id": self.pool_id,
                    "worker_exited": False,
                },
            }

        unclean_reported = False
        unclean_unload = False
        worker_stopped_during_unload = False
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
                except _WorkerStoppedError as exc:
                    # Another roommate's unclean unload or pool recycle tore down the
                    # shared worker while this tenant's UNLOAD_PLUGIN was in flight.
                    # Do not masquerade as caller cancellation or falsely blame/demote
                    # this roommate; confirm old process exit after acquiring the lock.
                    worker_stopped_during_unload = True
                    unload_error = str(exc) or type(exc).__name__
                    self.logger.info(
                        "UNLOAD_PLUGIN for '{}' in pool '{}' interrupted by worker stop/recycle",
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
            if (
                should_send_unload
                and not unload_timed_out
                and not unload_failed
                and not worker_stopped_during_unload
            ):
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
                            _invoke_migration_handler(
                                handler,
                                roommate.plugin_id,
                                "worker_recycle_recovery",
                                host_instance_id=roommate._host_instance_id,
                            ),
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

    def detach_tenant(
        self,
        plugin_id: str,
        *,
        expected_host: SharedPluginHost | None = None,
    ) -> None:
        with self._tenants_lock:
            if expected_host is None:
                self._pending_admissions.pop(plugin_id, None)
                self._tenants.pop(plugin_id, None)
            else:
                if self._pending_admissions.get(plugin_id) is expected_host:
                    self._pending_admissions.pop(plugin_id, None)
                if self._tenants.get(plugin_id) is expected_host:
                    self._tenants.pop(plugin_id, None)

    def schedule_exited_worker_cleanup(
        self,
        *,
        expected_proc: Any,
        expected_gen: int | None = None,
    ) -> None:
        """Schedule a pool-tracked background task to close control transport for an exited idle worker.

        Keeps tenant exit confirmation non-blocking while performing bounded retries
        if closing the control transport returns ``False``. Every attempt re-checks
        worker generation and pool membership so a replacement worker is never touched.
        """
        if expected_proc is None or not self._is_process_exited(expected_proc):
            return
        with self._tenants_lock:
            if self._tenants or self._pending_admissions:
                return
        if self._process is not expected_proc and self._control_transport is None:
            return

        target_key = (expected_gen, id(expected_proc))

        def _is_target_eligible_locked() -> bool:
            with self._tenants_lock:
                if self._tenants or self._pending_admissions:
                    return False
            if self._active_unloads != 0 or self._starting_worker:
                return False
            if expected_gen is not None and self._worker_gen != expected_gen:
                return False
            if self._process is expected_proc:
                return self._is_process_exited(expected_proc)
            return self._process is None and self._control_transport is not None

        async def _cleanup_exited_worker_bg() -> None:
            retry_delays = (0.0, *_EXITED_WORKER_CLEANUP_RETRY_DELAYS_S)
            for delay in retry_delays:
                if delay > 0.0:
                    await asyncio.sleep(delay)
                async with self._get_lock():
                    if not _is_target_eligible_locked():
                        return
                    closed = await self._stop_worker_locked(timeout=2.0)
                    if closed or (self._process is None and self._control_transport is None):
                        return

        def _spawn() -> None:
            with self._tenants_lock:
                if self._tenants or self._pending_admissions:
                    return
            with self._background_tasks_lock:
                if target_key in self._exited_cleanup_targets:
                    return
                self._exited_cleanup_targets.add(target_key)

            async def _runner() -> None:
                try:
                    await _cleanup_exited_worker_bg()
                finally:
                    with self._background_tasks_lock:
                        self._exited_cleanup_targets.discard(target_key)

            try:
                self._spawn_background_task(
                    _runner(),
                    name=f"shared-exited-cleanup:{self.pool_id}",
                )
            except Exception:
                with self._background_tasks_lock:
                    self._exited_cleanup_targets.discard(target_key)

        owner = self._owner_loop
        try:
            cur_loop: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
        except RuntimeError:
            cur_loop = None
        if owner is not None and not owner.is_closed() and owner.is_running():
            if cur_loop is owner:
                _spawn()
            else:
                try:
                    owner.call_soon_threadsafe(_spawn)
                except RuntimeError:
                    if cur_loop is not None:
                        _spawn()
        elif cur_loop is not None:
            _spawn()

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
            # Keep _last_known_policy synced with the newly committed policy immediately
            # so deleting the pool later can never revert to a stale pre-PUT auto_demote flag.
            self._last_known_policy = policy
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
            self._last_known_policy = policy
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

    @staticmethod
    def _observe_foreign_task_done(
        task: asyncio.Task[Any],
        target_loop: asyncio.AbstractEventLoop,
    ) -> tuple[asyncio.Future[None], Callable[[], None]]:
        """Return ``(bridge_fut, detach)`` observing foreign-loop ``task`` on ``target_loop``.

        Observes completion on ``task.get_loop()`` via ``call_soon_threadsafe`` without
        ever cancelling ``task``. Calling ``detach()`` removes the done callback on
        ``task.get_loop()`` (and suppresses late hook installation) so repeated retries
        or caller cancellations never accumulate callbacks on the foreign task.
        """
        bridge_fut: asyncio.Future[None] = target_loop.create_future()
        task_loop = task.get_loop()
        if task.done() or task_loop.is_closed():
            bridge_fut.set_result(None)
            return bridge_fut, lambda: None

        detached = False

        def _resolve_on_target() -> None:
            if not bridge_fut.done():
                bridge_fut.set_result(None)

        def _signal_done(_finished: asyncio.Task[Any] | None = None) -> None:
            if detached or target_loop.is_closed():
                return
            try:
                target_loop.call_soon_threadsafe(_resolve_on_target)
            except RuntimeError:
                pass

        def _hook_on_task_loop() -> None:
            if detached:
                return
            if task.done():
                _signal_done(task)
            else:
                task.add_done_callback(_signal_done)

        def _unhook_on_task_loop() -> None:
            if not task.done():
                task.remove_done_callback(_signal_done)

        def _detach() -> None:
            nonlocal detached
            if detached:
                return
            detached = True
            if not bridge_fut.done():
                bridge_fut.cancel()
            if not task_loop.is_closed():
                try:
                    task_loop.call_soon_threadsafe(_unhook_on_task_loop)
                except RuntimeError:
                    pass

        try:
            task_loop.call_soon_threadsafe(_hook_on_task_loop)
        except RuntimeError:
            _resolve_on_target()
        return bridge_fut, _detach

    async def _shutdown_on_owner_loop(
        self,
        *,
        timeout: float = PLUGIN_SHUTDOWN_TIMEOUT,
        retire: bool = False,
    ) -> bool:
        shutdown_entered = False
        try:
            async with self._get_lock():
                with self._tenants_lock:
                    self._shutdown_in_progress += 1
                    shutdown_entered = True
                    if retire:
                        self._retiring = True
                    hosts_to_stop = list(self._tenants.values()) + list(self._pending_admissions.values())
                    self._tenants.clear()
                    self._pending_admissions.clear()
                for host in hosts_to_stop:
                    host._mark_locally_stopped()
                await self._stop_worker_locked(timeout=timeout)
            running_loop = asyncio.get_running_loop()
            cur_task = asyncio.current_task()
            bg_deadline = running_loop.time() + min(max(0.2, float(timeout)), 2.0)
            while True:
                with self._background_tasks_lock:
                    bg_snapshot = list(self._background_tasks)
                    teardown_snapshot = set(self._host_teardown_tasks)
                pending_bg = [
                    task for task in bg_snapshot
                    if task is not cur_task and not task.done()
                ]
                if not pending_bg:
                    break
                remaining_grace = bg_deadline - running_loop.time()
                if remaining_grace <= 0:
                    cancellable_late = [t for t in pending_bg if t not in teardown_snapshot]
                    if cancellable_late:
                        late_waiters: list[asyncio.Future[Any]] = []
                        late_detaches: list[Callable[[], None]] = []
                        try:
                            for task in cancellable_late:
                                if not task.done():
                                    task_loop = task.get_loop()
                                    if task_loop is running_loop:
                                        task.cancel()
                                        late_waiters.append(task)
                                    elif not task_loop.is_closed():
                                        bridge, detach = self._observe_foreign_task_done(task, running_loop)
                                        late_waiters.append(bridge)
                                        late_detaches.append(detach)
                                        try:
                                            task_loop.call_soon_threadsafe(task.cancel)
                                        except RuntimeError:
                                            pass
                            if late_waiters:
                                cancel_grace = min(max(0.2, float(timeout)), 1.0)
                                await asyncio.wait(late_waiters, timeout=cancel_grace)
                        finally:
                            for detach in late_detaches:
                                detach()
                    break
                waiter_to_task: dict[asyncio.Future[Any], asyncio.Task[Any]] = {}
                foreign_detaches: list[Callable[[], None]] = []
                try:
                    for task in pending_bg:
                        if task.get_loop() is running_loop:
                            waiter_to_task[task] = task
                        else:
                            bridge, detach = self._observe_foreign_task_done(task, running_loop)
                            waiter_to_task[bridge] = task
                            foreign_detaches.append(detach)
                    _done, still_pending_waiters = await asyncio.wait(
                        list(waiter_to_task.keys()),
                        timeout=remaining_grace,
                    )
                    still_pending_pairs: list[tuple[asyncio.Future[Any], asyncio.Task[Any]]] = [
                        (w, waiter_to_task[w])
                        for w in still_pending_waiters
                        if not waiter_to_task[w].done()
                    ]
                    seen_pending_tasks = {t for _, t in still_pending_pairs}
                    for w, t in waiter_to_task.items():
                        if t not in seen_pending_tasks and not t.done():
                            still_pending_pairs.append((w, t))
                            seen_pending_tasks.add(t)
                    if still_pending_pairs:
                        # Never cancel host teardown tasks mid-comm_manager.shutdown(): cancelling
                        # would abort consumer cleanup and make finally close transport prematurely
                        # while falsely reporting the pool settled. Keep them running & retryable.
                        cancellable_pairs = [
                            (w, t) for w, t in still_pending_pairs if t not in teardown_snapshot
                        ]
                        if cancellable_pairs:
                            for _w, task in cancellable_pairs:
                                if not task.done():
                                    task_loop = task.get_loop()
                                    if task_loop is running_loop:
                                        task.cancel()
                                    elif not task_loop.is_closed():
                                        try:
                                            task_loop.call_soon_threadsafe(task.cancel)
                                        except RuntimeError:
                                            pass
                            cancel_grace = min(max(0.2, float(timeout)), 1.0)
                            cancel_waiters = [w for w, _ in cancellable_pairs if not w.done()]
                            if cancel_waiters:
                                await asyncio.wait(cancel_waiters, timeout=cancel_grace)
                        break
                finally:
                    for detach in foreign_detaches:
                        detach()
            pending_cleanup_settled = True
            with self._background_tasks_lock:
                pending_hosts = list(self._pending_cleanup_hosts)
            for pending_host in pending_hosts:
                remaining_cleanup = bg_deadline - running_loop.time()
                if remaining_cleanup <= 0:
                    pending_cleanup_settled = False
                    break
                inner_timeout = min(remaining_cleanup, max(0.01, remaining_cleanup * 0.8))
                try:
                    await asyncio.wait_for(
                        pending_host._shutdown_with_result(timeout=inner_timeout),
                        timeout=remaining_cleanup,
                    )
                except Exception:
                    pending_cleanup_settled = False
                if not pending_host._shutdown_completed:
                    pending_cleanup_settled = False
            # Re-check any worker process retained after an initial stop timeout: if
            # it exited during background/pending drain, clear the handle before final
            # settlement; otherwise keep retaining it so settled remains False.
            retained_proc = self._process
            if retained_proc is not None and self._is_process_exited(retained_proc):
                if self._process is retained_proc:
                    self._process = None
            # Evaluate final drain state and commit pool retirement atomically under
            # _background_tasks_lock so cross-loop teardown / pending host registrations
            # either block retirement here or observe _retired=True and hand off to
            # SharedHostManager without being orphaned on an evicted pool.
            with self._background_tasks_lock:
                done_tasks = [task for task in list(self._background_tasks) if task.done()]
                for task in done_tasks:
                    self._background_tasks.discard(task)
                    self._host_teardown_tasks.discard(task)
                bg_settled = not any(
                    task is not cur_task and not task.done()
                    for task in self._background_tasks
                )
                if self._pending_cleanup_hosts:
                    pending_cleanup_settled = False
                settled = bool(
                    self._process is None
                    and self._control_transport is None
                    and not self._starting_worker
                    and bg_settled
                    and pending_cleanup_settled
                )
                if settled and retire:
                    self._retired = True
            for task in done_tasks:
                if not task.cancelled():
                    try:
                        task.exception()
                    except Exception:
                        pass
            return settled
        finally:
            if shutdown_entered:
                with self._tenants_lock:
                    self._shutdown_in_progress = max(0, self._shutdown_in_progress - 1)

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
        stop_err = _WorkerStoppedError(
            f"Shared worker pool '{self.pool_id}' stopped while control request was pending"
        )
        for fut in list(self._pending_control.values()):
            if not fut.done():
                fut.set_exception(stop_err)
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
            if self._is_process_exited(proc):
                # Avoid queuing already-exited process checks onto the default executor
                # while holding the pool lock.
                proc_exited = True
            else:
                proc_exited = await asyncio.to_thread(
                    self._terminate_process_sync, proc, join_timeout
                )
            if proc_exited and self._process is proc:
                self._process = None

        transport = self._control_transport
        transport_closed = True
        if transport is not None:
            try:
                transport.close()
                transport_closed = bool(getattr(transport, "_resources_closed", True))
                if (
                    not transport_closed
                    and bool(getattr(transport, "_sockets_closed", False))
                    and not bool(getattr(transport, "_pending_closed", True))
                ):
                    await_pending = getattr(transport, "_await_pending_close", None)
                    if callable(await_pending):
                        await await_pending(timeout=min(1.0, max(0.05, float(join_timeout))))
                        transport_closed = bool(getattr(transport, "_resources_closed", True))
            except Exception:
                transport_closed = bool(getattr(transport, "_resources_closed", False))
            if transport_closed and self._control_transport is transport:
                self._control_transport = None
        if transport_closed:
            self._owner_loop = None
            self._stop_event = None
        return bool(proc_exited and transport_closed)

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


class _ActiveStartupHandle:
    """Thread-safe completion handle for an in-flight ``SharedPluginHost.start()``."""

    __slots__ = ("host", "owner_task", "_lock", "_done", "_waiters")

    def __init__(
        self,
        host: SharedPluginHost,
        *,
        owner_task: asyncio.Task[Any] | None = None,
    ) -> None:
        self.host = host
        self.owner_task = owner_task
        self._lock = threading.Lock()
        self._done = False
        self._waiters: list[tuple[asyncio.AbstractEventLoop, asyncio.Future[None]]] = []

    @property
    def done(self) -> bool:
        return self._done

    @staticmethod
    def _resolve_waiter(fut: asyncio.Future[None]) -> None:
        if not fut.done():
            fut.set_result(None)

    def mark_done(self) -> None:
        with self._lock:
            if self._done:
                return
            self._done = True
            waiters = list(self._waiters)
            self._waiters.clear()
        for loop, fut in waiters:
            if not loop.is_closed():
                try:
                    loop.call_soon_threadsafe(self._resolve_waiter, fut)
                except RuntimeError:
                    pass

    def observe(
        self,
        target_loop: asyncio.AbstractEventLoop,
    ) -> tuple[asyncio.Future[None], Callable[[], None]]:
        fut: asyncio.Future[None] = target_loop.create_future()
        entry = (target_loop, fut)
        with self._lock:
            if self._done:
                fut.set_result(None)
                return fut, lambda: None
            self._waiters.append(entry)

        def _detach() -> None:
            with self._lock:
                try:
                    self._waiters.remove(entry)
                except ValueError:
                    pass
            if not fut.done():
                fut.cancel()

        return fut, _detach


class SharedHostManager:
    """Process-wide registry of active ``SharedWorkerPool`` instances."""

    def __init__(self, policy_store: TenantPolicyStoreProtocol | None = None) -> None:
        self._policy_store = policy_store
        self._lock = threading.RLock()
        self._pools: dict[str, SharedWorkerPool] = {}
        self._migration_handler: MigrationHandler | None = None
        self._shutting_down: bool = False
        self._active_startups: set[_ActiveStartupHandle] = set()
        self._recovery_tasks: set[asyncio.Task[Any]] = set()
        self._host_teardown_tasks: set[asyncio.Task[Any]] = set()
        self._retiring_pool_retry_tasks: dict[SharedWorkerPool, asyncio.Task[Any]] = {}
        self._pending_cleanup_hosts: set[SharedPluginHost] = set()

    def is_shutting_down(self) -> bool:
        with self._lock:
            return self._shutting_down

    def reopen(self) -> None:
        """Reopen the global shutdown gate when the plugin server restarts in-process."""
        with self._lock:
            self._shutting_down = False

    def _begin_host_startup(
        self,
        host: SharedPluginHost,
        owner_task: asyncio.Task[Any] | None = None,
    ) -> _ActiveStartupHandle:
        with self._lock:
            if self._shutting_down:
                raise PluginLifecycleError(
                    host.plugin_id,
                    "startup",
                    "SharedHostManager is shutting down; shared plugin startup rejected",
                )
            handle = _ActiveStartupHandle(host, owner_task=owner_task)
            self._active_startups.add(handle)
            return handle

    def _end_host_startup(self, handle: _ActiveStartupHandle) -> None:
        with self._lock:
            self._active_startups.discard(handle)
        handle.mark_done()

    async def _drain_active_startups(self, *, deadline: float) -> None:
        """Wait for in-flight shared host startups to complete or roll back without cancelling them."""
        running_loop = asyncio.get_running_loop()
        cur_task = asyncio.current_task()
        while True:
            with self._lock:
                snapshot = list(self._active_startups)
            pending = [
                handle for handle in snapshot
                if handle.owner_task is not cur_task and not handle.done
            ]
            if not pending:
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            waiters: list[asyncio.Future[None]] = []
            detaches: list[Callable[[], None]] = []
            try:
                for handle in pending:
                    fut, detach = handle.observe(running_loop)
                    waiters.append(fut)
                    detaches.append(detach)
                await asyncio.wait(waiters, timeout=remaining)
            finally:
                for detach in detaches:
                    detach()
            if any(not handle.done for handle in pending):
                break

    def _register_host_teardown_task(self, task: asyncio.Task[Any]) -> None:
        if task.done():
            return
        with self._lock:
            self._host_teardown_tasks.add(task)

        def _cleanup_done(done_task: asyncio.Task[Any]) -> None:
            with self._lock:
                self._host_teardown_tasks.discard(done_task)

        task_loop = task.get_loop()
        try:
            running_loop: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
        except RuntimeError:
            running_loop = None
        if running_loop is task_loop:
            task.add_done_callback(_cleanup_done)
        elif not task_loop.is_closed():
            try:
                task_loop.call_soon_threadsafe(task.add_done_callback, _cleanup_done)
            except RuntimeError:
                if task.done():
                    _cleanup_done(task)
            else:
                if task.done():
                    _cleanup_done(task)
        elif task.done():
            _cleanup_done(task)

    async def _drain_host_teardown_tasks(
        self,
        *,
        timeout: float | None = None,
        deadline: float | None = None,
    ) -> None:
        """Wait for manager-tracked host teardown tasks without cancelling them."""
        running_loop = asyncio.get_running_loop()
        cur_task = asyncio.current_task()
        if deadline is None:
            budget = min(max(0.0, float(timeout if timeout is not None else 2.0)), 2.0)
            effective_deadline = time.monotonic() + budget
        else:
            effective_deadline = deadline
        while True:
            with self._lock:
                snapshot = list(self._host_teardown_tasks)
            pending = [
                task for task in snapshot
                if task is not cur_task and not task.done()
            ]
            if not pending:
                break
            remaining = effective_deadline - time.monotonic()
            if remaining <= 0:
                break
            waiter_to_task: dict[asyncio.Future[Any], asyncio.Task[Any]] = {}
            foreign_detaches: list[Callable[[], None]] = []
            try:
                for task in pending:
                    if task.get_loop() is running_loop:
                        waiter_to_task[task] = task
                    else:
                        bridge, detach = SharedWorkerPool._observe_foreign_task_done(
                            task,
                            running_loop,
                        )
                        waiter_to_task[bridge] = task
                        foreign_detaches.append(detach)
                await asyncio.wait(list(waiter_to_task.keys()), timeout=remaining)
            finally:
                for detach in foreign_detaches:
                    detach()
            if any(not task.done() for task in pending):
                break

    def _track_pending_host_cleanup(self, host: SharedPluginHost) -> None:
        with self._lock:
            self._pending_cleanup_hosts.add(host)

    def _clear_pending_host_cleanup(self, host: SharedPluginHost) -> None:
        with self._lock:
            self._pending_cleanup_hosts.discard(host)

    async def retry_pending_host_cleanups(
        self,
        *,
        timeout: float = 2.0,
        _deadline: float | None = None,
        _hosts: list[SharedPluginHost] | None = None,
    ) -> bool:
        """Retry local cleanup for unattached shared hosts whose startup rollback did not finish."""
        if _hosts is not None:
            pending_hosts = list(_hosts)
        else:
            with self._lock:
                pending_hosts = list(self._pending_cleanup_hosts)
        if not pending_hosts:
            return True
        deadline = (
            _deadline
            if _deadline is not None
            else (time.monotonic() + max(0.05, float(timeout)))
        )
        all_cleaned = True
        for host in pending_hosts:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                all_cleaned = False
                break
            inner_timeout = min(remaining, max(0.01, remaining * 0.8))
            try:
                await asyncio.wait_for(
                    host._shutdown_with_result(timeout=inner_timeout),
                    timeout=remaining,
                )
            except Exception:
                all_cleaned = False
            if not host._shutdown_completed:
                all_cleaned = False
        with self._lock:
            if self._pending_cleanup_hosts:
                all_cleaned = False
        return all_cleaned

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
    def policy_store(self) -> TenantPolicyStoreProtocol:
        return self._policy_store or get_default_tenant_policy_store()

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
        while True:
            with self._lock:
                if self._shutting_down:
                    raise RuntimeError(
                        f"SharedHostManager is shutting down; cannot obtain shared pool '{pid}'"
                    )
                pool = self._pools.get(pid)
                if pool is None:
                    pool = SharedWorkerPool(pid, manager=self, policy_store=self.policy_store)
                    self._pools[pid] = pool
                    return pool
                if not (getattr(pool, "_retiring", False) or getattr(pool, "_retired", False)):
                    return pool
            # Re-check drained retiring pools OUTSIDE self._lock so lock ordering never
            # nests manager._lock -> pool._tenants_lock; evict only if fully drained.
            if not self._try_retire_drained_pool_sync(pool):
                if self._needs_retiring_pool_retry(pool):
                    self._schedule_retiring_pool_retry(pid, pool)
                return pool
            self._evict_if_same(pid, pool)

    def get_pool(self, pool_id: str) -> SharedWorkerPool | None:
        with self._lock:
            return self._pools.get(str(pool_id or "").strip())

    def list_pools(self) -> list[SharedWorkerPool]:
        with self._lock:
            return list(self._pools.values())

    def pool_member_counts(self) -> dict[str, int]:
        with self._lock:
            pools = list(self._pools.items())
        return {pid: pool.member_count() for pid, pool in pools}

    def get_runtime_telemetry_snapshot(self) -> dict[str, dict[str, Any]]:
        """Return a non-blocking snapshot of pool & tenant telemetry keyed by ``pool_id``."""
        with self._lock:
            pools = list(self._pools.values())
        return {pool.pool_id: pool.telemetry_snapshot() for pool in pools}

    def get_tenant_profile(
        self,
        plugin_id: str,
        *,
        preferred_pool_id: str | None = None,
    ) -> dict[str, Any] | None:
        norm_preferred = (
            str(preferred_pool_id).strip()
            if isinstance(preferred_pool_id, str) and preferred_pool_id.strip()
            else None
        )
        with self._lock:
            pools = list(self._pools.values())
            preferred_pool = self._pools.get(norm_preferred) if norm_preferred is not None else None
        if norm_preferred is not None:
            if preferred_pool is None:
                return None
            prof = preferred_pool._profiles.get(plugin_id)
            return prof.to_dict() if prof is not None else None
        unloading_found = False
        unloading_prof: TenantWatchdogProfile | None = None
        fallback: TenantWatchdogProfile | None = None
        for pool in pools:
            with pool._tenants_lock:
                tenant_host = pool._tenants.get(plugin_id)
                is_running = (
                    (tenant_host is not None and not getattr(tenant_host, "_stopped", False))
                    or plugin_id in pool._pending_admissions
                )
                is_unloading = (
                    plugin_id in pool._unloading_tenants
                    or (tenant_host is not None and bool(getattr(tenant_host, "_stopped", False)))
                )
            prof = pool._profiles.get(plugin_id)
            if is_running:
                return prof.to_dict() if prof is not None else None
            if is_unloading:
                unloading_found = True
                if prof is not None and (
                    unloading_prof is None
                    or (prof.last_event_at or 0.0) >= (unloading_prof.last_event_at or 0.0)
                ):
                    unloading_prof = prof
            elif prof is not None and (
                fallback is None or (prof.last_event_at or 0.0) >= (fallback.last_event_at or 0.0)
            ):
                fallback = prof
        if unloading_found:
            return unloading_prof.to_dict() if unloading_prof is not None else None
        return fallback.to_dict() if fallback is not None else None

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

    @staticmethod
    def _try_retire_drained_pool_sync(pool: SharedWorkerPool) -> bool:
        """Atomically retire a retiring pool only when all resources and tasks are drained.

        Non-blocking: never spawns executor threads or cancels teardown tasks, and keeps
        the pool retained whenever a live worker, open transport, active shutdown/unload,
        unfinished background task, or pending cleanup host remains.
        """
        tenants_lock = getattr(pool, "_tenants_lock", None)
        if tenants_lock is not None:
            with tenants_lock:
                if (
                    getattr(pool, "_tenants", None)
                    or getattr(pool, "_pending_admissions", None)
                    or int(getattr(pool, "_shutdown_in_progress", 0) or 0) > 0
                ):
                    return False
        if (
            int(getattr(pool, "_active_unloads", 0) or 0) != 0
            or int(getattr(pool, "_active_unload_ops", 0) or 0) != 0
            or getattr(pool, "_starting_worker", False)
            or getattr(pool, "_control_transport", None) is not None
        ):
            return False
        retained_proc = getattr(pool, "_process", None)
        if retained_proc is not None:
            if not SharedWorkerPool._is_process_exited(retained_proc):
                return False
            if getattr(pool, "_process", None) is retained_proc:
                pool._process = None
        bg_lock = getattr(pool, "_background_tasks_lock", None)
        done_tasks: list[asyncio.Task[Any]] = []
        if bg_lock is not None:
            with bg_lock:
                bg_tasks = getattr(pool, "_background_tasks", None)
                td_tasks = getattr(pool, "_host_teardown_tasks", None)
                if bg_tasks is not None:
                    done_tasks = [t for t in list(bg_tasks) if t.done()]
                    for t in done_tasks:
                        bg_tasks.discard(t)
                        if td_tasks is not None:
                            td_tasks.discard(t)
                    if any(not t.done() for t in bg_tasks):
                        return False
                if getattr(pool, "_pending_cleanup_hosts", None):
                    return False
                if (
                    getattr(pool, "_process", None) is not None
                    or getattr(pool, "_control_transport", None) is not None
                    or getattr(pool, "_starting_worker", False)
                ):
                    return False
                pool._retired = True
        else:
            pool._retired = True
        for t in done_tasks:
            if not t.cancelled():
                try:
                    t.exception()
                except Exception:
                    pass
        return True

    @staticmethod
    def _needs_retiring_pool_retry(pool: SharedWorkerPool) -> bool:
        """Return True when a retiring pool's worker has exited but transport or host cleanup remains."""
        if not getattr(pool, "_retiring", False) or getattr(pool, "_retired", False):
            return False
        tenants_lock = getattr(pool, "_tenants_lock", None)
        if tenants_lock is not None:
            with tenants_lock:
                if (
                    getattr(pool, "_tenants", None)
                    or getattr(pool, "_pending_admissions", None)
                    or int(getattr(pool, "_shutdown_in_progress", 0) or 0) > 0
                ):
                    return False
        if (
            int(getattr(pool, "_active_unloads", 0) or 0) != 0
            or int(getattr(pool, "_active_unload_ops", 0) or 0) != 0
            or getattr(pool, "_starting_worker", False)
        ):
            return False
        if not SharedWorkerPool._is_process_exited(getattr(pool, "_process", None)):
            return False
        if getattr(pool, "_control_transport", None) is not None:
            return True
        bg_lock = getattr(pool, "_background_tasks_lock", None)
        if bg_lock is not None:
            with bg_lock:
                return bool(getattr(pool, "_pending_cleanup_hosts", None))
        return bool(getattr(pool, "_pending_cleanup_hosts", None))

    def _schedule_retiring_pool_retry(
        self,
        pool_id: str,
        pool: SharedWorkerPool,
        *,
        allow_while_shutting_down: bool = False,
    ) -> asyncio.Task[Any] | None:
        """Schedule a deduplicated, manager-tracked background task to retry closing a retiring pool."""
        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            return None
        if running_loop.is_closed():
            return None
        with self._lock:
            if self._shutting_down and not allow_while_shutting_down:
                return None
            if self._pools.get(pool_id) is not pool:
                return None
            existing = self._retiring_pool_retry_tasks.get(pool)
            if existing is not None and not existing.done():
                return existing

            async def _retry_retiring_pool() -> bool:
                try:
                    exited = await pool.shutdown(
                        timeout=min(PLUGIN_SHUTDOWN_TIMEOUT, 0.5),
                        retire=True,
                    )
                except Exception as exc:
                    logger.warning(
                        "Background retry closing retiring shared pool '{}' failed: {}",
                        pool_id,
                        exc,
                    )
                    return False
                if exited:
                    self._evict_if_same(pool_id, pool)
                return exited

            task = running_loop.create_task(
                _retry_retiring_pool(),
                name=f"shared-pool-retry-close:{pool_id}",
                context=contextvars.Context(),
            )
            self._retiring_pool_retry_tasks[pool] = task
            self._host_teardown_tasks.add(task)

            def _cleanup_done(done_task: asyncio.Task[Any]) -> None:
                with self._lock:
                    if self._retiring_pool_retry_tasks.get(pool) is done_task:
                        self._retiring_pool_retry_tasks.pop(pool, None)
                    self._host_teardown_tasks.discard(done_task)
                if not done_task.cancelled():
                    try:
                        exc = done_task.exception()
                        if exc is not None:
                            logger.warning(
                                "Retiring shared pool retry task '{}' failed: {}",
                                pool_id,
                                exc,
                            )
                    except Exception:
                        pass

            task.add_done_callback(_cleanup_done)
            return task

    def settle_retiring_pools(self, *, schedule_retry: bool = True) -> bool:
        """Non-blockingly retire and evict drained retiring pools, optionally scheduling transport retries."""
        with self._lock:
            retiring_items = [
                (pid, pool)
                for pid, pool in self._pools.items()
                if getattr(pool, "_retiring", False) or getattr(pool, "_retired", False)
            ]
        if not retiring_items:
            return True
        all_settled = True
        for pid, pool in retiring_items:
            if self._try_retire_drained_pool_sync(pool):
                self._evict_if_same(pid, pool)
            else:
                all_settled = False
                if schedule_retry and self._needs_retiring_pool_retry(pool):
                    self._schedule_retiring_pool_retry(
                        pid,
                        pool,
                        allow_while_shutting_down=True,
                    )
        return all_settled

    async def shutdown_all(self, *, timeout: float = PLUGIN_SHUTDOWN_TIMEOUT) -> bool:
        all_settled = True
        unsettled_pools: list[tuple[str, SharedWorkerPool]] = []
        with self._lock:
            self._shutting_down = True
            items = list(self._pools.items())
            recovery_tasks = list(self._recovery_tasks)
            active_startup_hosts = [handle.host for handle in self._active_startups]
        for startup_host in active_startup_hosts:
            startup_host._shutdown_aborted = True
            startup_host._startup_aborted = True
            try:
                startup_host.comm_manager.reject_startup_results()
            except Exception:
                pass
        if items:
            results = await asyncio.gather(
                *(pool.shutdown(timeout=timeout, retire=True) for _, pool in items),
                return_exceptions=True,
            )
            with self._lock:
                for (pid, pool), exited in zip(items, results):
                    if exited is True and self._pools.get(pid) is pool:
                        self._pools.pop(pid, None)
                    elif exited is not True:
                        unsettled_pools.append((pid, pool))
        with self._lock:
            recovery_tasks = list(set(recovery_tasks) | set(self._recovery_tasks))
        if recovery_tasks:
            running_loop = asyncio.get_running_loop()
            same_loop_tasks: list[asyncio.Task[Any]] = []
            foreign_loop_tasks: list[tuple[asyncio.AbstractEventLoop, asyncio.Task[Any]]] = []
            for task in recovery_tasks:
                task_loop = task.get_loop()
                if task_loop is running_loop:
                    if not task.done():
                        task.cancel()
                    same_loop_tasks.append(task)
                else:
                    foreign_loop_tasks.append((task_loop, task))

            async def _cancel_and_await_foreign(
                task_loop: asyncio.AbstractEventLoop,
                task: asyncio.Task[Any],
            ) -> None:
                if task.done() or task_loop.is_closed():
                    return
                done_fut: concurrent.futures.Future[Any] = concurrent.futures.Future()

                def _cancel_and_hook() -> None:
                    if not task.done():
                        task.cancel()
                    if task.done():
                        if not done_fut.done():
                            done_fut.set_result(None)
                        return

                    def _on_done(_finished: asyncio.Task[Any]) -> None:
                        if not done_fut.done():
                            done_fut.set_result(None)

                    task.add_done_callback(_on_done)

                try:
                    task_loop.call_soon_threadsafe(_cancel_and_hook)
                except RuntimeError:
                    return
                wait_budget = max(float(timeout), 0.0)
                await asyncio.wait_for(
                    asyncio.wrap_future(done_fut, loop=running_loop),
                    timeout=wait_budget,
                )

            wait_budget = max(float(timeout), 0.0)
            foreign_wrappers: list[asyncio.Task[Any]] = [
                asyncio.create_task(_cancel_and_await_foreign(task_loop, task))
                for task_loop, task in foreign_loop_tasks
            ]
            pending_waiters: list[asyncio.Task[Any]] = [*same_loop_tasks, *foreign_wrappers]
            if pending_waiters:
                try:
                    done, still_pending = await asyncio.wait(pending_waiters, timeout=wait_budget)
                    for finished in done:
                        if not finished.cancelled():
                            finished.exception()
                    foreign_set = set(foreign_wrappers)
                    leftover_foreign = [t for t in still_pending if t in foreign_set]
                    for wrapper in leftover_foreign:
                        wrapper.cancel()
                    if leftover_foreign:
                        await asyncio.gather(*leftover_foreign, return_exceptions=True)
                except asyncio.CancelledError:
                    for wrapper in foreign_wrappers:
                        if not wrapper.done():
                            wrapper.cancel()
                    if foreign_wrappers:
                        await asyncio.gather(*foreign_wrappers, return_exceptions=True)
                    raise
            unsettled_names: list[str] = []
            with self._lock:
                for task in recovery_tasks:
                    if task.done():
                        self._recovery_tasks.discard(task)
                    else:
                        unsettled_names.append(task.get_name())
            if unsettled_names:
                all_settled = False
                logger.warning(
                    "SharedHostManager.shutdown_all() left {} unsettled recovery task(s): {}",
                    len(unsettled_names),
                    ", ".join(sorted(unsettled_names)),
                )
        cur_task = asyncio.current_task()
        cleanup_budget = min(max(0.0, float(timeout)), 2.0)
        cleanup_deadline = time.monotonic() + cleanup_budget
        attempted_pending_hosts: set[SharedPluginHost] = set()
        while True:
            await self._drain_active_startups(deadline=cleanup_deadline)
            await self._drain_host_teardown_tasks(deadline=cleanup_deadline)
            with self._lock:
                new_pending_hosts = [
                    h for h in self._pending_cleanup_hosts if h not in attempted_pending_hosts
                ]
            if new_pending_hosts and (cleanup_deadline - time.monotonic()) > 0:
                attempted_pending_hosts.update(new_pending_hosts)
                await self.retry_pending_host_cleanups(
                    timeout=cleanup_budget,
                    _deadline=cleanup_deadline,
                    _hosts=new_pending_hosts,
                )
                if (cleanup_deadline - time.monotonic()) > 0:
                    with self._lock:
                        has_more_work = bool(
                            any(
                                handle.owner_task is not cur_task and not handle.done
                                for handle in self._active_startups
                            )
                            or any(
                                task is not cur_task and not task.done()
                                for task in self._host_teardown_tasks
                            )
                            or any(
                                host not in attempted_pending_hosts
                                for host in self._pending_cleanup_hosts
                            )
                        )
                    if has_more_work:
                        continue
            break
        if unsettled_pools:
            self.settle_retiring_pools(schedule_retry=False)
            with self._lock:
                if any(
                    not getattr(pool, "_retired", False) or self._pools.get(pid) is pool
                    for pid, pool in unsettled_pools
                ):
                    all_settled = False
        with self._lock:
            done_teardowns = [
                task for task in list(self._host_teardown_tasks) if task.done()
            ]
            for task in done_teardowns:
                self._host_teardown_tasks.discard(task)
            unsettled_startups = [
                handle.host.plugin_id
                for handle in self._active_startups
                if handle.owner_task is not cur_task and not handle.done
            ]
            unsettled_teardowns = [
                task.get_name()
                for task in self._host_teardown_tasks
                if task is not cur_task and not task.done()
            ]
            if self._pending_cleanup_hosts:
                all_settled = False
        for task in done_teardowns:
            if not task.cancelled():
                try:
                    task.exception()
                except Exception:
                    pass
        if unsettled_startups:
            all_settled = False
            logger.warning(
                "SharedHostManager.shutdown_all() left {} unsettled in-flight startup(s): {}",
                len(unsettled_startups),
                ", ".join(sorted(unsettled_startups)),
            )
        if unsettled_teardowns:
            all_settled = False
            logger.warning(
                "SharedHostManager.shutdown_all() left {} unsettled host teardown task(s): {}",
                len(unsettled_teardowns),
                ", ".join(sorted(unsettled_teardowns)),
            )
        return all_settled

    def clear_inherited_references_after_fork(self) -> None:
        """Scrub all inherited shared pool/tenant references & secrets in a forked child."""
        self._lock = threading.RLock()
        pools = list(self._pools.values())
        self._pools.clear()
        self._shutting_down = False
        self._active_startups.clear()
        self._recovery_tasks.clear()
        self._host_teardown_tasks.clear()
        self._retiring_pool_retry_tasks.clear()
        self._pending_cleanup_hosts.clear()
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
            self._shutting_down = False
            self._active_startups.clear()
            self._recovery_tasks.clear()
            self._host_teardown_tasks.clear()
            self._pending_cleanup_hosts.clear()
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
