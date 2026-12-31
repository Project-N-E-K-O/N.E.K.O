"""Host-side Shared Extension Host pool manager, proxy hosts, and tiered watchdog (Decision 2A).

Each ``SharedWorkerPool`` owns one OS subprocess running
:func:`plugin.core.shared_worker._shared_worker_process_runner` for a single
``pool_id``. Each plugin hosted inside that pool gets its own
:class:`SharedPluginHost` implementing the full :class:`PluginHostBase` /
``PluginHostContract`` / ``TriggerHostContract`` / ``HostConfigState`` surface
with isolated per-plugin ZMQ endpoints, uplink tokens, model-gateway/service
credentials, and Host-SSoT configuration revisions.

Design contract ("95% graceful + 5% whole-worker restart fallback"):
- Common tenant loads, hot unloads, config updates, and watchdog telemetry run
  cleanly inside the shared worker on the server's single main event loop.
- Uncertain or unclean failures (hung startup/unload, lingering threads, loop
  stalls, worker crashes) tear down and recycle the whole worker process while
  automatically recovering innocent roommates and demoting the offending plugin.
"""
from __future__ import annotations

import asyncio
import collections
import contextvars
import enum
import multiprocessing
import os
import sys
import threading
import time
import uuid
from collections.abc import Awaitable, Callable, Coroutine, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeVar

from plugin._types.exceptions import PluginLifecycleError
from plugin.core.communication import PluginCommunicationResourceManager
from plugin.core.host import (
    PluginHostBase,
    _refresh_child_storage_layout_env,
    _track_host_weakref,
)
from plugin.core.runtime_registry import PluginLifecycleState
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
from utils import process_creation

logger = get_logger("core.shared_host")
_perf_counter = time.perf_counter

_WORKER_START_TIMEOUT_SECONDS = 25.0
_WORKER_CONTROL_TIMEOUT_SECONDS = 15.0
_CRASH_RECENT_LOAD_WINDOW_SECONDS = 15.0

MigrationHandler = Callable[..., Awaitable[None]]
_T = TypeVar("_T")


class _HostState(enum.Enum):
    """Explicit lifecycle state for one :class:`SharedPluginHost`."""

    INIT = "init"
    STARTING = "starting"
    RUNNING = "running"
    STOPPING = "stopping"
    STOPPED = "stopped"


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
    """Per-tenant process handle exposing the shared worker PID and tenant liveness.

    Allows :class:`MetricsCollector` to sample the shared OS process once per
    tick (deduplicating RSS/USS/CPU by PID) while reporting a stopped tenant as
    not alive without killing roommate plugins.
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


def _is_unload_confirmed(unload_res: Any) -> bool:
    """Return True when an unload result confirms the tenant stopped cleanly or its worker exited."""
    if not isinstance(unload_res, Mapping) or unload_res.get("success") is not True:
        return False
    data = unload_res.get("data")
    if not isinstance(data, Mapping):
        return False
    return data.get("unloaded") is not False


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
        self._state: _HostState = _HostState.INIT
        self._state_lock = threading.Lock()
        self._worker_gen: int | None = None
        self._loaded_worker_gen: int | None = None
        self._remote_unload_proc: Any = None
        self._remote_load_dispatched: bool = False
        self._local_resources_cleaned: bool = False
        self._crashed_exitcode: int | None = None
        self._loaded_at: float | None = None
        self._shutdown_task: asyncio.Task[Any] | None = None
        self._unreported_exit_unload_task: asyncio.Task[Any] | None = None

        self.process = _SharedProcessProxy(self)
        self.comm_manager = PluginCommunicationResourceManager(
            plugin_id=plugin_id,
            transport=self.transport,
            process_status=self._comm_process_status,
            on_process_exit=self._on_tenant_exit,
        )
        self.comm_manager._host_instance_id = self._host_instance_id  # type: ignore[attr-defined]
        reg = getattr(state, "runtime_registry", None)
        if reg is not None:
            reg.track_host_instance(self)
        else:
            _track_host_weakref(self)

    @property
    def _draining_shutdown_rpc(self) -> bool:
        return self._state is _HostState.STOPPING

    def _comm_process_status(self) -> bool | None:
        st = self._state
        if st is _HostState.STOPPING:
            return True
        if st is _HostState.RUNNING:
            return self._tenant_is_alive()
        if st is _HostState.STOPPED or self._crashed_exitcode is not None:
            return False
        return None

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
            or self._state is not _HostState.RUNNING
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
            or self._state is not _HostState.RUNNING
            or self._worker_gen is None
            or pool._worker_gen != self._worker_gen
            or pool._tenants.get(self.plugin_id) is not self
        ):
            return False
        return pool.is_alive()

    def _effective_exitcode(self) -> int | None:
        if self._crashed_exitcode is not None:
            return self._crashed_exitcode
        if self._state in (_HostState.STOPPING, _HostState.STOPPED):
            return 0
        pool = self._pool
        if pool is not None and self._state is _HostState.RUNNING and not self._tenant_is_alive():
            return pool.exitcode if pool._worker_gen == self._worker_gen else -1
        return None

    def _clear_host_bus_subscriptions(self) -> None:
        try:
            state.remove_bus_subscriptions_for_plugin(
                self.plugin_id,
                host_instance_id=self._host_instance_id,
            )
        except Exception:
            pass

    def _mark_locally_stopped(self) -> None:
        with self._state_lock:
            self._state = _HostState.STOPPED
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

    @staticmethod
    def _require_budget(deadline: float, stage: str) -> float:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(f"startup deadline expired {stage}")
        return remaining

    async def start(
        self,
        startup_timeout: float | None = None,
        startup_failure: str = "warn",
    ) -> Any:
        """Load this plugin as a tenant inside its assigned ``SharedWorkerPool``."""
        if self._state is _HostState.RUNNING and self._tenant_is_alive():
            return None

        pool_id = self.pool_id
        if not pool_id:
            raise PluginLifecycleError(self.plugin_id, "startup", "shared host missing pool_id")
        if self._pool_manager.is_shutting_down():
            raise PluginLifecycleError(
                self.plugin_id,
                "startup",
                "SharedHostManager is shutting down; shared plugin startup aborted",
            )

        should_wait = startup_timeout is not None and startup_timeout > 0
        startup_failure_policy = str(startup_failure or "warn").strip().lower()
        self._startup_options["startup_failure"] = startup_failure_policy
        self.last_startup_ms = None
        self._crashed_exitcode = None
        self._remote_load_dispatched = False
        self._local_resources_cleaned = False
        self._pool = None
        with self._state_lock:
            self._state = _HostState.STARTING

        startup_started_at = _perf_counter()
        deadline = time.monotonic() + (float(startup_timeout) if should_wait else _WORKER_START_TIMEOUT_SECONDS)
        pool: SharedWorkerPool | None = None
        fp_cancel: threading.Event | None = None
        try:
            try:
                state.register_downlink_sender(self.plugin_id, self.comm_manager.send_plugin_response)
                await self.comm_manager.start()
                if should_wait:
                    await self.comm_manager.prepare_startup_wait()

                async with asyncio.timeout(self._require_budget(deadline, "before checking shared pool policy")):
                    active_policy = await asyncio.to_thread(self._pool_manager.policy_store.get_pool, pool_id)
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

                async with asyncio.timeout(self._require_budget(deadline, "before reading startup config snapshot")):
                    initial_cfg, initial_rev, initial_fp = await asyncio.to_thread(
                        self._prepare_startup_config_snapshot
                    )
                if _startup_snapshot_requires_dedicated(initial_cfg):
                    raise PoolUnavailableError(self.plugin_id, pool_id, "runtime_config_requires_dedicated")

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
                    "video_endpoint": getattr(self.transport, "video_endpoint", None),
                    "startup_options": dict(self._startup_options),
                    "model_gateway_options": dict(self._model_gateway_options),
                    "service_options": dict(self._service_options),
                }
                load_result = await pool.load_tenant(
                    self,
                    load_payload,
                    timeout=self._require_budget(deadline, "before loading shared tenant"),
                    cold_start_deadline=deadline if should_wait else None,
                    startup_deadline=deadline,
                )
                if not isinstance(load_result, Mapping) or not load_result.get("success", False):
                    err_code = str(load_result.get("error_code") or "").strip() if isinstance(load_result, Mapping) else ""
                    if err_code in {"package_namespace_collision", "log_namespace_collision"}:
                        raise PoolUnavailableError(self.plugin_id, pool_id, err_code)
                    err = str(load_result.get("error") or "LOAD_PLUGIN failed") if isinstance(load_result, Mapping) else "LOAD_PLUGIN failed"
                    raise PluginLifecycleError(self.plugin_id, "startup", err)
                if self._pool_manager.is_shutting_down():
                    raise PluginLifecycleError(self.plugin_id, "startup", "SharedHostManager is shutting down")
                with self._state_lock:
                    self._state = _HostState.RUNNING
                    self._loaded_at = time.monotonic()
            finally:
                self._clear_launch_options()

            if not should_wait:
                self.last_startup_ms = round((_perf_counter() - startup_started_at) * 1000.0, 2)
                return None

            fp_cancel = threading.Event()
            self._arm_startup_fingerprint_fence(fp_cancel, deadline=deadline)
            startup_result = await self.comm_manager.wait_for_startup(
                timeout=self._require_budget(deadline, "during shared tenant load"),
                allow_startup_error=startup_failure_policy != "fail",
            )
            if self._pool_manager.is_shutting_down():
                raise PluginLifecycleError(self.plugin_id, "startup", "SharedHostManager is shutting down")
            if isinstance(startup_result, dict) and (
                startup_result.get("status") == "ready"
                or (
                    startup_failure_policy != "fail"
                    and startup_result.get("status") == "failed"
                    and startup_result.get("startup_error")
                )
            ):
                if not self._tenant_is_alive():
                    raise PluginLifecycleError(
                        self.plugin_id, "startup", f"Shared plugin '{self.plugin_id}' exited before startup completed"
                    )
                fingerprint = startup_result.get("config_fingerprint")
                if isinstance(fingerprint, str) and fingerprint:
                    async with asyncio.timeout(self._require_budget(deadline, "before recording config fingerprint")):
                        await asyncio.to_thread(
                            self._record_startup_config_fingerprint_sync,
                            fingerprint,
                            fence=fp_cancel,
                            deadline=deadline,
                        )
                if not self._tenant_is_alive():
                    raise PluginLifecycleError(
                        self.plugin_id, "startup", f"Shared plugin '{self.plugin_id}' exited before startup completed"
                    )
                self.last_startup_ms = round((_perf_counter() - startup_started_at) * 1000.0, 2)
                self.mark_activity()
            return startup_result
        except (PoolCapacityFullError, PoolUnavailableError):
            await self._abort_startup_after_failure(timeout=PLUGIN_SHUTDOWN_TIMEOUT, unload_remote=False)
            raise
        except asyncio.CancelledError:
            if fp_cancel is not None:
                self._abort_startup_fingerprint_fence(fp_cancel, mark_aborted=True)
            await self._abort_startup_after_failure(
                timeout=PLUGIN_SHUTDOWN_TIMEOUT, unload_remote=self._remote_load_dispatched
            )
            raise
        except TimeoutError as exc:
            if fp_cancel is not None:
                self._abort_startup_fingerprint_fence(fp_cancel, mark_aborted=True)
            await self._abort_startup_after_failure(
                timeout=min(float(startup_timeout or PLUGIN_SHUTDOWN_TIMEOUT), PLUGIN_SHUTDOWN_TIMEOUT),
                unload_remote=self._remote_load_dispatched,
            )
            timeout_val = startup_timeout if should_wait else _WORKER_START_TIMEOUT_SECONDS
            self.logger.error("Shared plugin {} startup timed out after {}s ({})", self.plugin_id, timeout_val, exc)
            raise PluginLifecycleError(self.plugin_id, "startup", f"startup timed out after {timeout_val}s") from exc
        except Exception as exc:
            if fp_cancel is not None:
                self._abort_startup_fingerprint_fence(fp_cancel, mark_aborted=True)
            await self._abort_startup_after_failure(
                timeout=PLUGIN_SHUTDOWN_TIMEOUT, unload_remote=self._remote_load_dispatched
            )
            if isinstance(exc, PluginLifecycleError):
                raise
            raise PluginLifecycleError(self.plugin_id, "startup", str(exc)) from exc
        finally:
            if pool is not None:
                pool.clear_cold_start_deadline(self.plugin_id, self._worker_gen)

    async def _abort_startup_after_failure(
        self,
        *,
        timeout: float,
        unload_remote: bool = True,
    ) -> None:
        """Roll back local and (optionally) remote resources after a failed or cancelled startup."""
        pool = self._pool
        with self._state_lock:
            self._state = _HostState.STOPPING if unload_remote and pool is not None else _HostState.STOPPED
            self._worker_gen = None
        self._revoke_model_gateway_access()
        self._revoke_service_access()

        async def _cleanup() -> None:
            try:
                if pool is not None:
                    pool.clear_cold_start_deadline(self.plugin_id)
                    if unload_remote:
                        try:
                            await pool.unload_tenant(self, timeout=timeout)
                        except Exception:
                            pool.detach_tenant(self.plugin_id, expected_host=self)
                    else:
                        pool.detach_tenant(self.plugin_id, expected_host=self)
            finally:
                await self._cleanup_local_resources(timeout=timeout)

        # Shield cleanup so caller cancellation does not leave sockets or remote tenants dangling.
        cleanup_task = asyncio.create_task(_cleanup())
        caller_cancelled = False
        while not cleanup_task.done():
            try:
                await asyncio.shield(cleanup_task)
            except asyncio.CancelledError:
                caller_cancelled = True
                continue
            except Exception:
                break
        if not cleanup_task.cancelled():
            cleanup_task.exception()
        if caller_cancelled:
            raise asyncio.CancelledError()

    def _pop_host_table_entry_sync(self, *, for_freeze: bool = False) -> None:
        try:
            reg = getattr(state, "runtime_registry", None)
            if reg is not None:
                reg.detach_host(
                    self.plugin_id,
                    expected_host=self,
                    preserve_freezing_state=for_freeze,
                )
            else:
                with state.acquire_plugin_hosts_write_lock():
                    if state.plugin_hosts.get(self.plugin_id) is self:
                        state.plugin_hosts.pop(self.plugin_id, None)
        except Exception:
            pass
        try:
            state.remove_downlink_sender(
                self.plugin_id,
                expected_sender=self.comm_manager.send_plugin_response,
                host_instance_id=self._host_instance_id,
            )
        except Exception:
            pass

    async def _cleanup_local_resources(
        self,
        *,
        timeout: float,
        for_freeze: bool = False,
    ) -> None:
        with self._state_lock:
            self._state = _HostState.STOPPED
            self._worker_gen = None
        self._clear_host_bus_subscriptions()
        try:
            await self.comm_manager.shutdown(timeout=timeout)
        except Exception:
            pass
        try:
            await asyncio.to_thread(self.transport.close)
        except Exception:
            pass
        await asyncio.to_thread(self._pop_host_table_entry_sync, for_freeze=for_freeze)
        with self._state_lock:
            self._local_resources_cleaned = bool(getattr(self.transport, "_resources_closed", True))

    async def _run_shutdown_body(
        self,
        *,
        timeout: float,
        for_freeze: bool = False,
    ) -> dict[str, Any] | None:
        pool = self._pool
        was_dispatched = self._remote_load_dispatched or self._loaded_worker_gen is not None
        unload_res: dict[str, Any] | None = None
        try:
            if pool is not None:
                pool.clear_cold_start_deadline(self.plugin_id)
                if was_dispatched:
                    unload_res = await pool.unload_tenant(
                        self,
                        timeout=timeout,
                        preserve_freezing_state=for_freeze,
                    )
                else:
                    pool.detach_tenant(
                        self.plugin_id,
                        expected_host=self,
                        preserve_freezing_state=for_freeze,
                    )
        finally:
            await self._cleanup_local_resources(timeout=timeout, for_freeze=for_freeze)
            self._pool = None
        return unload_res

    async def _shutdown_with_result(
        self,
        timeout: float = PLUGIN_SHUTDOWN_TIMEOUT,
        *,
        for_freeze: bool = False,
    ) -> dict[str, Any] | None:
        """Unload this tenant from its shared worker and release all local resources."""
        with self._state_lock:
            existing = self._shutdown_task
            if existing is not None and not existing.done():
                task = existing
            elif self._state is _HostState.STOPPED and self._local_resources_cleaned:
                return None
            else:
                self._state = _HostState.STOPPING
                self._revoke_model_gateway_access()
                self._revoke_service_access()
                task = asyncio.create_task(
                    self._run_shutdown_body(timeout=timeout, for_freeze=for_freeze),
                    name=f"shared-host-shutdown:{self.plugin_id}",
                    context=contextvars.Context(),
                )
                task.add_done_callback(lambda t: None if t.cancelled() else t.exception())
                self._shutdown_task = task

        # Keep teardown shielded in the background while letting caller cancellation return promptly.
        cur_loop = asyncio.get_running_loop()
        task_loop = task.get_loop()
        if task_loop is cur_loop:
            return await asyncio.shield(task)

        local_fut: asyncio.Future[dict[str, Any] | None] = cur_loop.create_future()

        def _relay(done_task: asyncio.Task[dict[str, Any] | None]) -> None:
            def _finish() -> None:
                if local_fut.done():
                    return
                if done_task.cancelled():
                    local_fut.cancel()
                    return
                exc = done_task.exception()
                if exc is not None:
                    local_fut.set_exception(exc)
                else:
                    local_fut.set_result(done_task.result())

            if not cur_loop.is_closed() and cur_loop.is_running():
                cur_loop.call_soon_threadsafe(_finish)

        if not task_loop.is_closed() and task_loop.is_running():
            task_loop.call_soon_threadsafe(task.add_done_callback, _relay)
        elif task.done():
            _relay(task)
        else:
            return None
        return await local_fut

    async def shutdown(self, timeout: float = PLUGIN_SHUTDOWN_TIMEOUT) -> None:
        """Gracefully unload this tenant from its shared worker and clean up local resources."""
        await self._shutdown_with_result(timeout=timeout)

    def shutdown_sync(self, timeout: float = PLUGIN_SHUTDOWN_TIMEOUT) -> None:
        """Synchronous best-effort fallback shutdown for non-async teardown paths."""
        pool = self._pool
        owner_loop = pool._owner_loop if pool is not None else None
        if owner_loop is not None and owner_loop.is_running():
            try:
                cur_loop = asyncio.get_running_loop()
            except RuntimeError:
                cur_loop = None
            if cur_loop is owner_loop:
                with self._state_lock:
                    if self._state is not _HostState.STOPPED:
                        self._state = _HostState.STOPPING
                task = owner_loop.create_task(
                    self.shutdown(timeout=timeout),
                    name=f"shared-host-shutdown-sync:{self.plugin_id}",
                    context=contextvars.Context(),
                )
                task.add_done_callback(lambda t: None if t.cancelled() else t.exception())
                return
            coro = self.shutdown(timeout=timeout)
            try:
                fut = asyncio.run_coroutine_threadsafe(coro, owner_loop)
            except RuntimeError:
                coro.close()
            else:
                with self._state_lock:
                    if self._state is not _HostState.STOPPED:
                        self._state = _HostState.STOPPING
                if cur_loop is None:
                    try:
                        fut.result(timeout=max(1.0, float(timeout) + 1.0))
                    except Exception:
                        pass
                return
        self._mark_locally_stopped()
        if pool is not None:
            pool.detach_tenant(self.plugin_id, expected_host=self)
        try:
            self.transport.close()
        except Exception:
            pass
        self._pop_host_table_entry_sync()
        with self._state_lock:
            self._local_resources_cleaned = True

    async def trigger(
        self,
        entry_id: str,
        args: dict[str, Any],
        timeout: float | None = PLUGIN_TRIGGER_TIMEOUT,
    ) -> Any:
        if self._state in (_HostState.STOPPING, _HostState.STOPPED):
            raise RuntimeError(f"Plugin '{self.plugin_id}' is shutting down")
        self._begin_activity()
        try:
            return await self.comm_manager.trigger(entry_id, args, timeout)
        finally:
            self._end_activity()

    async def trigger_custom_event(
        self,
        event_type: str,
        event_id: str,
        args: dict[str, Any],
        timeout: float = PLUGIN_TRIGGER_TIMEOUT,
    ) -> Any:
        if self._state in (_HostState.STOPPING, _HostState.STOPPED):
            raise RuntimeError(f"Plugin '{self.plugin_id}' is shutting down")
        self._begin_activity()
        try:
            return await self.comm_manager.trigger_custom_event(event_type, event_id, args, timeout)
        finally:
            self._end_activity()

    async def freeze(self, timeout: float = PLUGIN_TRIGGER_TIMEOUT) -> dict[str, Any]:
        result = await self.comm_manager.send_freeze_command(timeout=timeout)
        if not isinstance(result, Mapping):
            return {"success": False, "error": "invalid freeze result"}
        payload = dict(result)
        if payload.get("success"):
            was_loaded_before = self._state is _HostState.RUNNING and self._pool is not None
            unload_res = await self._shutdown_with_result(timeout=timeout, for_freeze=True)
            confirmed = True if not was_loaded_before else _is_unload_confirmed(unload_res)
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

        self._lock: asyncio.Lock | None = None
        self._owner_loop: asyncio.AbstractEventLoop | None = None
        self._worker_gen: int = 0
        self._tenants: dict[str, SharedPluginHost] = {}
        self._unloading_tenants: dict[str, SharedPluginHost] = {}
        self._tenants_lock = threading.RLock()
        self._profiles: dict[str, TenantWatchdogProfile] = {}
        self._crash_strikes: dict[tuple[str, str], int] = {}
        self._demotion_in_progress: set[str] = set()
        self._recycle_in_progress: bool = False
        self._active_unloads: int = 0
        self._unloads_drained: asyncio.Event | None = None
        self._tainted_worker_gen: int | None = None
        self._last_known_policy: PoolPolicy | None = None

        self._process: Any = None
        self._stop_event: Any = None
        self._control_transport: HostTransport | None = None
        self._pending_control: dict[str, asyncio.Future[Any]] = {}
        self._uplink_task: asyncio.Task[Any] | None = None
        self._monitor_task: asyncio.Task[Any] | None = None
        self._stopping_worker: bool = False
        self._starting_worker: bool = False
        self._retired: bool = False
        self._last_lag_p95_ms: float = 0.0
        self._last_worker_heartbeat: float = 0.0
        self._effective_thresholds: dict[str, float | int] = dict(WATCHDOG_THRESHOLDS["standard"])
        self._effective_sensitivity: str = "standard"
        self._pending_policy_update: PoolPolicy | None = None
        self._policy_update_seq: int = 0
        self._cold_start_lock = threading.Lock()
        self._cold_start_deadlines: dict[tuple[int, str], float] = {}
        self._background_tasks: set[asyncio.Task[Any]] = set()

    async def _run_on_owner_loop(self, coro_factory: Callable[[], Coroutine[Any, Any, _T]]) -> _T:
        """Forward pool operations onto the loop owning this worker's tasks and transport."""
        cur_loop = asyncio.get_running_loop()
        owner = self._owner_loop
        if owner is None or owner is cur_loop or owner.is_closed() or not owner.is_running():
            return await coro_factory()
        coro = coro_factory()
        try:
            cfut = asyncio.run_coroutine_threadsafe(coro, owner)
        except RuntimeError:
            coro.close()
            return await coro_factory()
        return await asyncio.wrap_future(cfut)

    def _get_lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        if (
            self._lock is None
            or self._owner_loop is None
            or (self._owner_loop is not loop and (self._owner_loop.is_closed() or not self._owner_loop.is_running()))
        ):
            self._owner_loop = loop
            self._lock = asyncio.Lock()
            self._unloads_drained = asyncio.Event()
            if self._active_unloads == 0:
                self._unloads_drained.set()
        return self._lock

    def _get_unloads_drained_event(self) -> asyncio.Event:
        self._get_lock()
        assert self._unloads_drained is not None
        return self._unloads_drained

    def _mark_unload_started(self) -> None:
        self._active_unloads += 1
        if self._unloads_drained is not None:
            self._unloads_drained.clear()

    def _mark_unload_finished(self) -> None:
        self._active_unloads = max(0, self._active_unloads - 1)
        if self._active_unloads == 0 and self._unloads_drained is not None:
            self._unloads_drained.set()

    @property
    def pid(self) -> int | None:
        proc = self._process
        if proc is None or not proc.is_alive():
            return None
        return proc.pid

    @property
    def exitcode(self) -> int | None:
        proc = self._process
        return proc.exitcode if proc is not None else None

    def is_alive(self) -> bool:
        proc = self._process
        return proc is not None and bool(proc.is_alive())

    def member_plugin_ids(self) -> list[str]:
        with self._tenants_lock:
            return sorted(self._tenants.keys())

    def member_count(self) -> int:
        with self._tenants_lock:
            return len(self._tenants)

    def active_unload_count(self) -> int:
        return self._active_unloads

    async def wait_for_active_unloads(self, *, timeout: float = PLUGIN_SHUTDOWN_TIMEOUT) -> bool:
        """Wait until all in-flight tenant unloads on this pool finish."""
        return await self._run_on_owner_loop(lambda: self._wait_for_active_unloads_impl(timeout=timeout))

    async def _wait_for_active_unloads_impl(self, *, timeout: float = PLUGIN_SHUTDOWN_TIMEOUT) -> bool:
        if self._active_unloads == 0:
            return True
        ev = self._get_unloads_drained_event()
        if self._active_unloads == 0:
            return True
        try:
            async with asyncio.timeout(max(0.1, float(timeout))):
                await ev.wait()
            return True
        except TimeoutError:
            return self._active_unloads == 0

    def register_cold_start_deadline(
        self,
        plugin_id: str,
        worker_gen: int | None,
        deadline: float,
    ) -> None:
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
        pid = str(plugin_id)
        with self._cold_start_lock:
            if worker_gen is not None:
                self._cold_start_deadlines.pop((worker_gen, pid), None)
            else:
                for key in [k for k in self._cold_start_deadlines if k[1] == pid]:
                    self._cold_start_deadlines.pop(key, None)

    def _cold_start_deadline_for(self, worker_gen: int, plugin_id: str, now: float) -> float:
        key = (worker_gen, str(plugin_id))
        with self._cold_start_lock:
            dl = self._cold_start_deadlines.get(key, 0.0)
            if dl > now:
                return dl
            self._cold_start_deadlines.pop(key, None)
        return 0.0

    def _read_policy_snapshot(self) -> TenantPolicySnapshot:
        policy_snap_fn = getattr(self._policy_store, "policy_snapshot", None)
        if callable(policy_snap_fn):
            return policy_snap_fn()
        return self._policy_store.snapshot()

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
        prof = self._profiles.get(plugin_id)
        if prof is None:
            prof = TenantWatchdogProfile(plugin_id=plugin_id, pool_id=self.pool_id)
            self._profiles[plugin_id] = prof
        return prof

    def telemetry_snapshot(self) -> dict[str, Any]:
        with self._tenants_lock:
            members = sorted(self._tenants.keys())
        return {
            "pool_id": self.pool_id,
            "alive": self.is_alive(),
            "pid": self.pid,
            "worker_gen": self._worker_gen,
            "plugin_ids": members,
            "plugin_count": len(members),
            "event_loop_lag_ms_p95": round(self._last_lag_p95_ms, 2),
            "tenants": {pid: self._profiles[pid].to_dict() for pid in members if pid in self._profiles},
        }

    def _spawn_background_task(self, coro: Awaitable[Any], *, name: str) -> asyncio.Task[Any]:
        task = asyncio.create_task(coro, name=name, context=contextvars.Context())
        self._background_tasks.add(task)

        def _done(t: asyncio.Task[Any]) -> None:
            self._background_tasks.discard(t)
            if not t.cancelled():
                exc = t.exception()
                if exc is not None:
                    self.logger.debug("Shared pool background task '{}' failed: {}", name, exc)

        task.add_done_callback(_done)
        return task

    async def _record_fault_event_safe(
        self,
        *,
        plugin_id: str,
        plugin_version: str,
        event_code: DemotionReasonCode,
        metrics_summary: dict[str, Any],
    ) -> None:
        try:
            await self._policy_store.arecord_fault_event(
                plugin_id=plugin_id,
                plugin_version=plugin_version,
                event_code=event_code,
                metrics_summary=metrics_summary,
            )
        except Exception as exc:
            self.logger.warning(
                "Failed to persist fault event '{}' for '{}' in pool '{}': {}",
                event_code,
                plugin_id,
                self.pool_id,
                type(exc).__name__,
            )

    @staticmethod
    def _bind_tenant_execution_handle(
        plugin_id: str,
        handle: Any,
        *,
        pool_id: str | None = None,
        expected_handle: Any = None,
        target_state: PluginLifecycleState | None = None,
        error: str | None = None,
        preserve_freezing_state: bool = False,
    ) -> None:
        reg = getattr(state, "runtime_registry", None)
        if reg is None:
            return
        try:
            reg.bind_execution_handle(
                plugin_id,
                handle,
                mode="shared",
                pool_id=pool_id,
                expected_handle=expected_handle,
                target_state=target_state,
                error=error,
                preserve_freezing_state=preserve_freezing_state,
            )
        except Exception:
            # Best-effort lifecycle record sync; never break shared pool tenant management.
            pass

    def _detach_dead_tenants_locked(
        self,
        exitcode: int | None,
        *,
        exclude_plugin_id: str | None = None,
        only_worker_gen: int | None = None,
    ) -> list[SharedPluginHost]:
        with self._tenants_lock:
            affected: list[SharedPluginHost] = []
            for pid, host in list(self._tenants.items()):
                if exclude_plugin_id is not None and pid == exclude_plugin_id:
                    continue
                if only_worker_gen is not None and host._worker_gen != only_worker_gen:
                    continue
                self._tenants.pop(pid, None)
                affected.append(host)
        for host in affected:
            host._crashed_exitcode = exitcode if exitcode is not None else -1
            host._mark_locally_stopped()
            self._bind_tenant_execution_handle(
                host.plugin_id,
                None,
                pool_id=None,
                expected_handle=host,
                target_state=PluginLifecycleState.FAILED,
                error=f"shared worker exited (exitcode={exitcode})",
            )
        return affected

    @staticmethod
    def _is_process_exited(proc: Any) -> bool:
        if proc is None:
            return True
        try:
            return not bool(proc.is_alive())
        except Exception:
            return True

    @staticmethod
    def _terminate_process_sync(proc: Any, join_timeout: float) -> None:
        try:
            if not proc.is_alive():
                return
            proc.join(timeout=max(0.1, join_timeout))
            if proc.is_alive():
                proc.terminate()
                proc.join(timeout=PROCESS_TERMINATE_TIMEOUT)
            if proc.is_alive():
                proc.kill()
                proc.join(timeout=1.0)
        except Exception:
            pass

    @staticmethod
    def _set_future_result_threadsafe(fut: asyncio.Future[Any], value: Any) -> None:
        if fut.done():
            return
        cur_loop = asyncio.get_running_loop()
        fut_loop = fut.get_loop()
        if fut_loop is cur_loop:
            fut.set_result(value)
        elif not fut_loop.is_closed() and fut_loop.is_running():
            fut_loop.call_soon_threadsafe(lambda: None if fut.done() else fut.set_result(value))

    @staticmethod
    def _set_future_exception_threadsafe(fut: asyncio.Future[Any], exc: BaseException) -> None:
        if fut.done():
            return
        cur_loop = asyncio.get_running_loop()
        fut_loop = fut.get_loop()
        if fut_loop is cur_loop:
            fut.set_exception(exc)
        elif not fut_loop.is_closed() and fut_loop.is_running():
            fut_loop.call_soon_threadsafe(lambda: None if fut.done() else fut.set_exception(exc))

    async def _cleanup_worker_resources_locked(self, *, join_timeout: float = 1.0) -> bool:
        stop_err = _WorkerStoppedError(f"Shared worker pool '{self.pool_id}' stopped")
        for fut in list(self._pending_control.values()):
            self._set_future_exception_threadsafe(fut, stop_err)
        self._pending_control.clear()

        cur_loop = asyncio.get_running_loop()
        for attr in ("_monitor_task", "_uplink_task"):
            task = getattr(self, attr)
            setattr(self, attr, None)
            if task is not None and not task.done():
                task_loop = task.get_loop()
                if task_loop is cur_loop:
                    task.cancel()
                    try:
                        await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), timeout=1.0)
                    except TimeoutError:
                        pass
                elif not task_loop.is_closed() and task_loop.is_running():
                    try:
                        task_loop.call_soon_threadsafe(task.cancel)
                    except RuntimeError:
                        pass

        proc = self._process
        self._process = None
        self._stop_event = None
        exited = True
        if proc is not None:
            await asyncio.to_thread(self._terminate_process_sync, proc, join_timeout)
            exited = self._is_process_exited(proc)

        transport = self._control_transport
        self._control_transport = None
        if transport is not None:
            try:
                await asyncio.to_thread(transport.close)
            except Exception:
                pass

        with self._cold_start_lock:
            self._cold_start_deadlines.clear()
        self._pending_policy_update = None
        self._last_worker_heartbeat = 0.0
        self._stopping_worker = False
        return exited

    async def _stop_worker_locked(self, *, timeout: float = PROCESS_SHUTDOWN_TIMEOUT) -> bool:
        self._stopping_worker = True
        try:
            if self._stop_event is not None:
                try:
                    self._stop_event.set()
                except Exception:
                    pass
            if self.is_alive() and self._control_transport is not None:
                try:
                    await self._send_control_request(
                        "STOP_WORKER",
                        {"timeout": min(float(timeout), 3.0)},
                        timeout=min(float(timeout), 3.0),
                    )
                except Exception:
                    pass
            return await self._cleanup_worker_resources_locked(join_timeout=min(float(timeout), 2.0))
        finally:
            self._stopping_worker = False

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

        # Hand off any dead tenants from a crashed previous worker before spawning a replacement.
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
            raise RuntimeError(f"Previous shared worker process for pool '{self.pool_id}' failed to exit")

        self._tainted_worker_gen = None
        self._stopping_worker = False
        loop = asyncio.get_running_loop()
        self._owner_loop = loop

        raw_timeout = float(timeout)
        if raw_timeout <= 0:
            raise TimeoutError(f"Shared worker pool '{self.pool_id}' startup deadline expired")
        deadline = time.monotonic() + raw_timeout

        creation_cancelled = threading.Event()
        start_task: asyncio.Task[None] | None = None
        transport: HostTransport | None = None
        self._starting_worker = True
        try:
            async with asyncio.timeout(max(0.01, deadline - time.monotonic())):
                policy = await asyncio.to_thread(self._pool_policy)
            transport = HostTransport()
            context = (
                multiprocessing.get_context("spawn")
                if sys.platform == "darwin" and multiprocessing.get_start_method() == "fork"
                else multiprocessing
            )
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
                kwargs={"control_message_uplink_endpoint": transport.message_uplink_endpoint},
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
            if deadline <= time.monotonic():
                raise TimeoutError(f"Shared worker pool '{self.pool_id}' startup deadline expired before launch")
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

            self._last_worker_heartbeat = time.monotonic()
            self._monitor_task = asyncio.create_task(
                self._monitor_worker_process(proc, worker_gen=cur_gen),
                name=f"shared-pool-monitor:{self.pool_id}",
                context=contextvars.Context(),
            )
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"Shared worker pool '{self.pool_id}' startup deadline expired before WORKER_READY")
            async with asyncio.timeout(remaining):
                ready = await ready_future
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
            self.logger.info(
                "Shared worker pool '{}' started (pid: {}, gen: {})",
                self.pool_id,
                proc.pid,
                self._worker_gen,
            )
        except BaseException:
            creation_cancelled.set()
            if start_task is not None and not start_task.done():
                while not start_task.done():
                    try:
                        await asyncio.shield(start_task)
                    except asyncio.CancelledError:
                        continue
                    except Exception:
                        break
            elif start_task is not None and not start_task.cancelled():
                start_task.exception()
            self._pending_control.pop(WORKER_READY_REQ_ID, None)
            if self._control_transport is None and transport is not None:
                self._control_transport = transport
            await self._cleanup_worker_resources_locked(join_timeout=2.0)
            raise
        finally:
            self._starting_worker = False

        pending_policy = self._pending_policy_update
        if pending_policy is not None:
            await self._apply_policy_update_impl(pending_policy)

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
        budget = float(timeout)
        if budget <= 0:
            raise asyncio.TimeoutError(f"Control request '{cmd_type}' timed out before send")

        req_id = str(uuid.uuid4())
        fut: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self._pending_control[req_id] = fut
        wire = {"type": cmd_type, "req_id": req_id, **payload}
        try:
            async with asyncio.timeout(budget):
                await transport.send_command(wire)
                result = await fut
            self._last_worker_heartbeat = time.monotonic()
            return dict(result) if isinstance(result, Mapping) else {"success": False, "error": "invalid reply"}
        except (asyncio.TimeoutError, TimeoutError):
            if fut.done() and not fut.cancelled() and isinstance(fut.exception(), _WorkerStoppedError):
                raise fut.exception() from None  # type: ignore[misc]
            if self._stopping_worker or self._control_transport is not transport:
                raise _WorkerStoppedError(
                    f"Shared worker pool '{self.pool_id}' stopped before '{cmd_type}' completed"
                ) from None
            raise
        except Exception:
            if fut.done() and not fut.cancelled() and isinstance(fut.exception(), _WorkerStoppedError):
                raise fut.exception() from None  # type: ignore[misc]
            if self._stopping_worker or self._control_transport is not transport:
                raise _WorkerStoppedError(
                    f"Shared worker pool '{self.pool_id}' stopped during '{cmd_type}'"
                ) from None
            raise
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
                req_id = str(payload.get("req_id") or "")
                fut = self._pending_control.get(req_id)
                if fut is not None and not fut.done():
                    self._set_future_result_threadsafe(fut, payload)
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

    def _handle_tenant_exited_event(self, payload: Mapping[str, Any]) -> None:
        """Revoke liveness immediately on unexpected tenant exit and collect its shutdown unload report."""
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

        with host._state_lock:
            if host._state in (_HostState.STOPPING, _HostState.STOPPED):
                return
            host._state = _HostState.STOPPING

        self.logger.warning(
            "Shared tenant '{}' exited unexpectedly in pool '{}' ({}); revoking liveness and collecting unload report",
            plugin_id,
            self.pool_id,
            reason,
        )
        self.clear_cold_start_deadline(plugin_id, host._worker_gen)
        reject_startup = getattr(host.comm_manager, "reject_startup_results", None)
        if callable(reject_startup):
            reject_startup()
        host._revoke_model_gateway_access()
        host._revoke_service_access()

        async def _collect() -> dict[str, Any] | None:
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

        try:
            asyncio.get_running_loop()
        except RuntimeError:
            host.shutdown_sync(timeout=PLUGIN_SHUTDOWN_TIMEOUT)
            return

        task = self._spawn_background_task(
            _collect(),
            name=f"shared-tenant-exit-unload:{self.pool_id}:{plugin_id}",
        )
        with host._state_lock:
            host._unreported_exit_unload_task = task

    def _match_watchdog_host(
        self,
        plugin_id: str,
        event_host_instance_id: str | None,
    ) -> SharedPluginHost | None:
        with self._tenants_lock:
            cur_tenant = self._tenants.get(plugin_id)
            unloading_tenant = self._unloading_tenants.get(plugin_id)
        if event_host_instance_id is not None:
            if cur_tenant is not None and cur_tenant._host_instance_id == event_host_instance_id:
                return cur_tenant
            if unloading_tenant is not None and unloading_tenant._host_instance_id == event_host_instance_id:
                return unloading_tenant
            return None
        return cur_tenant or unloading_tenant

    def _update_watchdog_profile(
        self,
        plugin_id: str,
        active_host: SharedPluginHost | None,
        *,
        duration_ms: float,
        handler: str,
        p95_lag_ms: float,
    ) -> TenantWatchdogProfile:
        profile = self._profile_for(plugin_id)
        if active_host is not None:
            profile.sync_version(active_host.plugin_version, install_channel=active_host.install_channel)
        profile.blocking_events_count += 1
        profile.max_blocking_ms = max(profile.max_blocking_ms, duration_ms)
        profile.last_handler = handler or profile.last_handler
        profile.last_event_at = time.time()
        profile.event_loop_lag_ms_p95 = p95_lag_ms
        return profile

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

        def _spawn_recycle(
            *,
            blamed_id: str | None = None,
            blamed_reason: DemotionReasonCode | None = None,
            blamed_evidence: dict[str, Any] | None = None,
            blamed_host: SharedPluginHost | None = None,
            tag: str = "stall",
        ) -> None:
            self._manager.spawn_recovery_task(
                self._recycle_worker_and_recover(
                    reason="worker_stall_recovery",
                    blamed_plugin_id=blamed_id,
                    blamed_reason=blamed_reason,
                    blamed_evidence=blamed_evidence,
                    expected_worker_gen=self._worker_gen,
                    blamed_version=blamed_host.plugin_version if blamed_host is not None else None,
                    blamed_channel=blamed_host.install_channel if blamed_host is not None else None,
                ),
                name=f"shared-{tag}-recycle:{self.pool_id}:{blamed_id or 'pool'}",
            )

        if kind == "loop_stall" or (kind == "sustained_blocking" and not (attributed and plugin_id)):
            _spawn_recycle()
            return
        if not plugin_id:
            return

        active_host = self._match_watchdog_host(plugin_id, event_host_instance_id)
        if kind == "sustained_blocking":
            if event_host_instance_id is not None and active_host is None:
                _spawn_recycle(tag="sustained")
                return
            profile = self._update_watchdog_profile(
                plugin_id, active_host, duration_ms=duration_ms, handler=handler, p95_lag_ms=p95_lag_ms
            )
            profile.severe_blocking_count += 1
            _spawn_recycle(
                blamed_id=plugin_id,
                blamed_reason="event_loop_blocking_demotion",
                blamed_evidence={
                    "duration_ms": round(duration_ms, 2),
                    "p95_lag_ms": round(p95_lag_ms, 2),
                    "catastrophic": True,
                    "sustained_stall": True,
                },
                blamed_host=active_host,
                tag="sustained",
            )
            return

        self._last_worker_heartbeat = time.monotonic()
        if event_host_instance_id is not None and active_host is None:
            return
        profile = self._update_watchdog_profile(
            plugin_id, active_host, duration_ms=duration_ms, handler=handler, p95_lag_ms=p95_lag_ms
        )
        if kind != "severe_blocking":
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
            self._trigger_auto_demotion(
                plugin_id,
                reason_code="event_loop_blocking_demotion",
                evidence={
                    "duration_ms": round(duration_ms, 2),
                    "severe_count_in_window": len(profile.severe_timestamps),
                    "p95_lag_ms": round(p95_lag_ms, 2),
                    "catastrophic": catastrophic,
                },
                migrate_now=active_host is not None,
                host_instance_id=(
                    active_host._host_instance_id if active_host is not None else event_host_instance_id
                ),
                plugin_version=active_host.plugin_version if active_host is not None else None,
                install_channel=active_host.install_channel if active_host is not None else None,
            )

    def _can_auto_demote(self, plugin_id: str) -> bool:
        policy = self._pool_policy()
        if not policy.auto_demote:
            return False
        override = self._read_policy_snapshot().user_overrides.get(plugin_id)
        return not (override is not None and override.lock_assignment)

    def _resolve_tenant_identity(self, plugin_id: str) -> tuple[str, str]:
        with self._tenants_lock:
            host = self._tenants.get(plugin_id) or self._unloading_tenants.get(plugin_id)
        profile = self._profiles.get(plugin_id)
        if host is not None:
            return (
                host.plugin_version or (profile.plugin_version if profile is not None else ""),
                host.install_channel or (profile.install_channel if profile is not None else ""),
            )
        return (profile.plugin_version, profile.install_channel) if profile is not None else ("", "")

    async def _record_demotion_and_fault(
        self,
        plugin_id: str,
        *,
        plugin_version: str,
        install_channel: str,
        reason_code: DemotionReasonCode,
        evidence: dict[str, Any],
    ) -> bool:
        """Persist a 2A demotion (if auto-demote is permitted) and market fault event."""
        if not await asyncio.to_thread(self._can_auto_demote, plugin_id):
            self.logger.info(
                "Watchdog observed {} for locked/non-demoting plugin '{}' in pool '{}'; telemetry only",
                reason_code,
                plugin_id,
                self.pool_id,
            )
            return False
        persisted = False
        try:
            await self._policy_store.arecord_demotion(
                plugin_id,
                plugin_version=plugin_version,
                reason_code=reason_code,
                pool_id=self.pool_id,
                evidence=evidence,
            )
            persisted = True
        except Exception as exc:
            self.logger.warning(
                "Failed to persist demotion '{}' for '{}': {}",
                reason_code,
                plugin_id,
                type(exc).__name__,
            )
        if install_channel == "market":
            await self._record_fault_event_safe(
                plugin_id=plugin_id,
                plugin_version=plugin_version,
                event_code=reason_code,
                metrics_summary=evidence,
            )
        return persisted

    def _spawn_migrations(
        self,
        entries: list[tuple[str, str, str]],
        *,
        prefix: str,
    ) -> None:
        handler = self._manager.get_migration_handler()
        if handler is None:
            return
        for plugin_id, reason, host_id in entries:
            self._manager.spawn_recovery_task(
                handler(plugin_id, reason, host_instance_id=host_id),
                name=f"{prefix}:{self.pool_id}:{plugin_id}",
            )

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
        if plugin_id in self._demotion_in_progress:
            return
        if plugin_version is None or install_channel is None:
            resolved_ver, resolved_ch = self._resolve_tenant_identity(plugin_id)
            plugin_version = resolved_ver if plugin_version is None else plugin_version
            install_channel = resolved_ch if install_channel is None else install_channel
        target_host_id = host_instance_id
        if target_host_id is None:
            with self._tenants_lock:
                target_host = self._tenants.get(plugin_id) or self._unloading_tenants.get(plugin_id)
                target_host_id = target_host._host_instance_id if target_host is not None else None
        self._demotion_in_progress.add(plugin_id)

        async def _persist_and_migrate() -> None:
            try:
                demoted = await self._record_demotion_and_fault(
                    plugin_id,
                    plugin_version=plugin_version or "",
                    install_channel=install_channel or "",
                    reason_code=reason_code,
                    evidence=evidence,
                )
                if demoted and migrate_now and target_host_id is not None:
                    handler = self._manager.get_migration_handler()
                    if handler is not None:
                        await handler(plugin_id, reason_code, host_instance_id=target_host_id)
            except Exception:
                self.logger.exception("Failed to migrate watchdog demotion for '{}' ({})", plugin_id, reason_code)
            finally:
                self._demotion_in_progress.discard(plugin_id)

        self._manager.spawn_recovery_task(_persist_and_migrate(), name=f"shared-demote:{self.pool_id}:{plugin_id}")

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
            resolved_ver = blamed_version or ""
            resolved_ch = blamed_channel or ""
            async with self._get_lock():
                if self._stopping_worker:
                    return
                if expected_worker_gen is not None and self._worker_gen != expected_worker_gen:
                    return
                if blamed_plugin_id and (blamed_version is None or blamed_channel is None):
                    live_ver, live_ch = self._resolve_tenant_identity(blamed_plugin_id)
                    resolved_ver = live_ver if blamed_version is None else resolved_ver
                    resolved_ch = live_ch if blamed_channel is None else resolved_ch
                affected = self._detach_dead_tenants_locked(exitcode=-1, only_worker_gen=self._worker_gen)
                await self._stop_worker_locked(timeout=2.0)

            if blamed_plugin_id and blamed_reason is not None:
                await self._record_demotion_and_fault(
                    blamed_plugin_id,
                    plugin_version=resolved_ver,
                    install_channel=resolved_ch,
                    reason_code=blamed_reason,
                    evidence=blamed_evidence or {},
                )
            self._spawn_migrations(
                [
                    (
                        host.plugin_id,
                        blamed_reason
                        if blamed_plugin_id and host.plugin_id == blamed_plugin_id and blamed_reason is not None
                        else reason,
                        host._host_instance_id,
                    )
                    for host in affected
                ],
                prefix="shared-recycle-recover",
            )
        finally:
            self._recycle_in_progress = False

    async def _handle_unexpected_worker_crash(self, dead_proc: Any, exitcode: int | None) -> None:
        async with self._get_lock():
            if self._process is not dead_proc or self._stopping_worker:
                return
            affected = self._detach_dead_tenants_locked(exitcode, only_worker_gen=self._worker_gen)
            await self._cleanup_worker_resources_locked(join_timeout=0.5)
        if affected:
            await self._finalize_worker_crash_handoff(affected, exitcode)

    async def _finalize_worker_crash_handoff(
        self,
        affected: list[SharedPluginHost],
        exitcode: int | None,
    ) -> None:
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
                or (host._loaded_at is not None and (now - host._loaded_at) <= _CRASH_RECENT_LOAD_WINDOW_SECONDS)
            )
            reason = "worker_crash_recovery"
            if is_suspect:
                strike_key = (host.plugin_id, host.plugin_version)
                strikes = self._crash_strikes.get(strike_key, 0) + 1
                self._crash_strikes[strike_key] = strikes
                self._profile_for(host.plugin_id).crash_strikes = strikes
                if strikes >= crash_threshold:
                    demoted = await self._record_demotion_and_fault(
                        host.plugin_id,
                        plugin_version=host.plugin_version,
                        install_channel=host.install_channel,
                        reason_code="crash_suspect",
                        evidence={
                            "exitcode": int(exitcode if exitcode is not None else -1),
                            "strikes": strikes,
                            "sole_tenant": sole_tenant,
                        },
                    )
                    if demoted:
                        reason = "crash_suspect"
            to_recover.append((host.plugin_id, reason, host._host_instance_id))

        self._spawn_migrations(to_recover, prefix="shared-crash-recover")

    def _validate_admission_policy(
        self,
        host: SharedPluginHost,
        snap: TenantPolicySnapshot,
    ) -> PoolPolicy:
        env_override = is_shared_host_env_enabled()
        eff_enabled = env_override if env_override is not None else bool(snap.shared_host_enabled)
        if not eff_enabled:
            raise PoolUnavailableError(host.plugin_id, self.pool_id, "shared_host_disabled")

        override = snap.user_overrides.get(host.plugin_id)
        if override is not None:
            if override.target_mode == "dedicated":
                raise PoolUnavailableError(host.plugin_id, self.pool_id, "assignment_changed_to_dedicated")
            if override.target_mode == "shared" and override.pool_id and override.pool_id != self.pool_id:
                raise PoolUnavailableError(host.plugin_id, self.pool_id, "assignment_pool_changed")
            if host._planned_reason_code == "user_override_shared" and (
                override.target_mode != "shared" or override.pool_id != self.pool_id
            ):
                raise PoolUnavailableError(host.plugin_id, self.pool_id, "assignment_override_cleared")
        elif host._planned_reason_code == "user_override_shared":
            raise PoolUnavailableError(host.plugin_id, self.pool_id, "assignment_override_cleared")

        demotion_rec = snap.watchdog_demotions.get(host.plugin_id)
        if demotion_rec is not None:
            rec_ver = str(demotion_rec.plugin_version or "").strip()
            cur_ver = str(host.plugin_version or "").strip()
            version_matches = not rec_ver or not cur_ver or rec_ver == cur_ver
            locked_override = bool(
                override is not None
                and override.target_mode == "shared"
                and override.lock_assignment
            )
            if version_matches and not locked_override:
                raise PoolUnavailableError(host.plugin_id, self.pool_id, "watchdog_demoted")

        policy = snap.pools.get(self.pool_id)
        if policy is None:
            raise PoolUnavailableError(host.plugin_id, self.pool_id, "pool_policy_deleted")
        if (
            host._expected_pool_instance_id is not None
            and policy.pool_instance_id != host._expected_pool_instance_id
        ):
            raise PoolUnavailableError(host.plugin_id, self.pool_id, "pool_generation_changed")
        return policy

    async def load_tenant(
        self,
        host: SharedPluginHost,
        load_payload: dict[str, Any],
        *,
        timeout: float = _WORKER_START_TIMEOUT_SECONDS,
        cold_start_deadline: float | None = None,
        startup_deadline: float | None = None,
    ) -> dict[str, Any]:
        """Admit ``host`` into this pool, ensure the worker is up, and send ``LOAD_PLUGIN``."""
        return await self._run_on_owner_loop(
            lambda: self._load_tenant_impl(
                host,
                load_payload,
                timeout=timeout,
                cold_start_deadline=cold_start_deadline,
                startup_deadline=startup_deadline,
            )
        )

    async def _load_tenant_impl(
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
        if deadline <= now:
            raise TimeoutError(f"startup deadline expired before loading '{host.plugin_id}'")

        # Wait for any in-flight unload to settle (and re-check inside the pool lock)
        # so an unclean unload recycles the worker before this incoming tenant binds to it.
        while True:
            while self._active_unloads > 0:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    raise TimeoutError(
                        f"startup deadline expired waiting for active unloads for '{host.plugin_id}'"
                    )
                async with asyncio.timeout(rem):
                    await self._get_unloads_drained_event().wait()

            rem = deadline - time.monotonic()
            if rem <= 0:
                raise TimeoutError(f"startup deadline expired waiting for pool lock for '{host.plugin_id}'")

            async with asyncio.timeout(rem):
                async with self._get_lock():
                    if self._active_unloads > 0:
                        continue
                    if (
                        self._retired
                        or self._manager.is_shutting_down()
                        or self._manager.get_pool(self.pool_id) is not self
                    ):
                        raise PoolUnavailableError(host.plugin_id, self.pool_id, "pool_retired")

                    snap = await asyncio.to_thread(self._read_policy_snapshot)
                    policy = self._validate_admission_policy(host, snap)
                    self._last_known_policy = policy

                    with self._tenants_lock:
                        if host.plugin_id not in self._tenants and len(self._tenants) >= policy.max_plugins:
                            raise PoolCapacityFullError(host.plugin_id, self.pool_id, policy.max_plugins)

                    worker_budget = deadline - time.monotonic()
                    if worker_budget <= 0:
                        raise TimeoutError(
                            f"startup deadline expired before starting worker for '{host.plugin_id}'"
                        )
                    await self._ensure_worker_started_locked(
                        timeout=worker_budget,
                        incoming_plugin_id=host.plugin_id,
                    )

                    for stale_key in [
                        k for k in self._crash_strikes
                        if k[0] == host.plugin_id and k[1] != host.plugin_version
                    ]:
                        self._crash_strikes.pop(stale_key, None)
                    profile = self._profile_for(host.plugin_id)
                    profile.sync_version(host.plugin_version, install_channel=host.install_channel)
                    profile.crash_strikes = self._crash_strikes.get((host.plugin_id, host.plugin_version), 0)

                    if (
                        self._retired
                        or self._manager.is_shutting_down()
                        or self._manager.get_pool(self.pool_id) is not self
                    ):
                        raise PoolUnavailableError(host.plugin_id, self.pool_id, "pool_retired")

                    with self._tenants_lock:
                        host._worker_gen = self._worker_gen
                        host._loaded_worker_gen = self._worker_gen
                        host._remote_unload_proc = self._process
                        self._tenants[host.plugin_id] = host
                    self._bind_tenant_execution_handle(
                        host.plugin_id,
                        host,
                        pool_id=self.pool_id,
                    )
                    if cold_start_deadline is not None:
                        self.register_cold_start_deadline(host.plugin_id, self._worker_gen, cold_start_deadline)
                    break

        # Send LOAD_PLUGIN outside self._lock so concurrent slow tenant startups
        # never block roommates from loading into the same worker.
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            await self._rollback_failed_load(host)
            raise TimeoutError(f"startup deadline expired before sending LOAD_PLUGIN for '{host.plugin_id}'")
        try:
            host._remote_load_dispatched = True
            result = await self._send_control_request("LOAD_PLUGIN", load_payload, timeout=remaining)
        except Exception:
            self.clear_cold_start_deadline(host.plugin_id)
            raise
        if not result.get("success", False):
            await self._rollback_failed_load(host)
        return result

    async def _rollback_failed_load(self, host: SharedPluginHost) -> None:
        self.clear_cold_start_deadline(host.plugin_id)
        async with self._get_lock():
            host._worker_gen = None
            with self._tenants_lock:
                if self._tenants.get(host.plugin_id) is host:
                    self._tenants.pop(host.plugin_id, None)
                no_tenants = not self._tenants
            self._bind_tenant_execution_handle(
                host.plugin_id,
                None,
                pool_id=None,
                expected_handle=host,
                target_state=PluginLifecycleState.FAILED,
            )
            if no_tenants and self._active_unloads == 0:
                await self._stop_worker_locked(timeout=2.0)

    async def unload_tenant(
        self,
        host: SharedPluginHost,
        *,
        timeout: float = PLUGIN_SHUTDOWN_TIMEOUT,
        preserve_freezing_state: bool = False,
    ) -> dict[str, Any] | None:
        """Unload one tenant; recycle the whole worker if unload is unclean or fails."""
        return await self._run_on_owner_loop(
            lambda: self._unload_tenant_impl(
                host,
                timeout=timeout,
                preserve_freezing_state=preserve_freezing_state,
            )
        )

    async def _unload_tenant_impl(
        self,
        host: SharedPluginHost,
        *,
        timeout: float = PLUGIN_SHUTDOWN_TIMEOUT,
        preserve_freezing_state: bool = False,
    ) -> dict[str, Any] | None:
        self.clear_cold_start_deadline(host.plugin_id)
        lingering_count = 0
        unclean_tasks_count = 0
        unload_timed_out = False
        unload_failed = False
        unload_error = ""
        unclean_reported = False
        worker_stopped_during_unload = False
        result: dict[str, Any] | None = None
        remaining_roommates: list[SharedPluginHost] = []

        unload_worker_gen = 0
        unload_proc: Any = None
        should_send_unload = False

        async with self._get_lock():
            with self._tenants_lock:
                if self._tenants.get(host.plugin_id) is host:
                    self._tenants.pop(host.plugin_id, None)
            self._bind_tenant_execution_handle(
                host.plugin_id,
                host,
                pool_id=self.pool_id,
                expected_handle=host,
                target_state=PluginLifecycleState.STOPPING,
                preserve_freezing_state=preserve_freezing_state,
            )
            target_gen = host._loaded_worker_gen if host._loaded_worker_gen is not None else host._worker_gen
            target_proc = host._remote_unload_proc
            host._worker_gen = None

            worker_mismatch = (
                (target_proc is not None and self._is_process_exited(target_proc))
                or (target_gen is not None and target_gen != self._worker_gen)
                or (target_proc is not None and target_proc is not self._process)
            )
            if worker_mismatch:
                if not self._tenants and self._active_unloads == 0 and self._is_process_exited(self._process):
                    await self._cleanup_worker_resources_locked(join_timeout=0.5)
                exited = self._is_process_exited(target_proc)
                self._bind_tenant_execution_handle(
                    host.plugin_id,
                    None,
                    pool_id=None,
                    expected_handle=host,
                    target_state=(
                        PluginLifecycleState.STOPPED
                        if exited
                        else PluginLifecycleState.FAILED
                    ),
                    error=(
                        None
                        if exited
                        else "Original worker process is still alive after generation change"
                    ),
                    preserve_freezing_state=preserve_freezing_state,
                )
                return {
                    "success": exited,
                    "error": None if exited else "Original worker process is still alive after generation change",
                    "data": {
                        "unloaded": exited,
                        "plugin_id": host.plugin_id,
                        "pool_id": self.pool_id,
                        "lingering_threads": [],
                        "unclean_tasks_count": 0,
                        "clean": exited,
                        "worker_exited": exited,
                    },
                }

            with self._tenants_lock:
                self._unloading_tenants[host.plugin_id] = host
            self._profile_for(host.plugin_id).sync_version(
                host.plugin_version,
                install_channel=host.install_channel,
            )
            unload_worker_gen = self._worker_gen
            unload_proc = self._process
            should_send_unload = self.is_alive() and self._control_transport is not None
            if should_send_unload:
                self._mark_unload_started()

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
                    self.logger.warning("UNLOAD_PLUGIN timed out for '{}' in pool '{}'", host.plugin_id, self.pool_id)
                except _WorkerStoppedError as exc:
                    worker_stopped_during_unload = True
                    unload_error = str(exc) or type(exc).__name__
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

            if (
                should_send_unload
                and not unload_timed_out
                and not unload_failed
                and not worker_stopped_during_unload
            ):
                if not isinstance(result, Mapping) or result.get("success") is not True:
                    unload_failed = True
                    unload_error = (
                        str(result.get("error") or "UNLOAD_PLUGIN rejected")
                        if isinstance(result, Mapping)
                        else "invalid UNLOAD_PLUGIN reply"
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
                            self._profile_for(host.plugin_id).lingering_threads_last_unload = lingering_count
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
                    no_tenants = not self._tenants
                if should_send_unload:
                    self._mark_unload_finished()

                if unclean_unload and self._worker_gen == unload_worker_gen and (
                    self.is_alive() or self._process is not None or self._control_transport is not None
                ):
                    self._tainted_worker_gen = unload_worker_gen
                    remaining_roommates = self._detach_dead_tenants_locked(
                        exitcode=-1,
                        only_worker_gen=unload_worker_gen,
                    )
                    await self._stop_worker_locked(timeout=min(float(timeout), 3.0))
                elif no_tenants and self._active_unloads == 0:
                    await self._stop_worker_locked(timeout=min(float(timeout), PROCESS_SHUTDOWN_TIMEOUT))
            self._bind_tenant_execution_handle(
                host.plugin_id,
                None,
                pool_id=None,
                expected_handle=host,
                target_state=(
                    PluginLifecycleState.FAILED
                    if unclean_unload
                    else PluginLifecycleState.STOPPED
                ),
                error=(unload_error or None) if unclean_unload else None,
                preserve_freezing_state=preserve_freezing_state,
            )

        if unclean_unload:
            reason_code: DemotionReasonCode = (
                "unclean_stop_threads" if lingering_count > 0 else "event_loop_blocking_demotion"
            )
            await self._record_demotion_and_fault(
                host.plugin_id,
                plugin_version=host.plugin_version,
                install_channel=host.install_channel,
                reason_code=reason_code,
                evidence={
                    "lingering_thread_count": lingering_count,
                    "unclean_tasks_count": unclean_tasks_count,
                    "unload_timed_out": unload_timed_out,
                    "unload_failed": unload_failed,
                },
            )
            self._spawn_migrations(
                [(rm.plugin_id, "worker_recycle_recovery", rm._host_instance_id) for rm in remaining_roommates],
                prefix="shared-recycle-roommate",
            )

        if not _is_unload_confirmed(result):
            old_worker_exited = self._is_process_exited(unload_proc)
            return {
                "success": old_worker_exited,
                "error": None if old_worker_exited else (unload_error or "shared worker process failed to exit"),
                "data": {
                    "unloaded": old_worker_exited,
                    "plugin_id": host.plugin_id,
                    "pool_id": self.pool_id,
                    "lingering_threads": [],
                    "unclean_tasks_count": unclean_tasks_count,
                    "clean": not unclean_unload if old_worker_exited else False,
                    "worker_exited": old_worker_exited,
                    **({"unload_error": unload_error} if unload_error else {}),
                },
            }
        return result

    def detach_tenant(
        self,
        plugin_id: str,
        *,
        expected_host: SharedPluginHost | None = None,
        preserve_freezing_state: bool = False,
    ) -> None:
        with self._tenants_lock:
            if expected_host is None or self._tenants.get(plugin_id) is expected_host:
                self._tenants.pop(plugin_id, None)
        self._bind_tenant_execution_handle(
            plugin_id,
            None,
            pool_id=None,
            expected_handle=expected_host,
            preserve_freezing_state=preserve_freezing_state,
        )

    async def refresh_telemetry(self, *, timeout: float = 2.0) -> dict[str, Any]:
        return await self._run_on_owner_loop(lambda: self._refresh_telemetry_impl(timeout=timeout))

    async def _refresh_telemetry_impl(self, *, timeout: float = 2.0) -> dict[str, Any]:
        if not self.is_alive() or self._control_transport is None:
            return self.telemetry_snapshot()
        pending = self._pending_policy_update
        if pending is not None:
            await self._apply_policy_update_impl(pending)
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
                            prof.blocking_events_count, int(tinfo.get("blocking_events_count") or 0)
                        )
                        prof.severe_blocking_count = max(
                            prof.severe_blocking_count, int(tinfo.get("severe_blocking_count") or 0)
                        )
                        prof.soft_warnings_count = max(
                            prof.soft_warnings_count, int(tinfo.get("soft_warnings_count") or 0)
                        )
                        prof.max_blocking_ms = max(
                            prof.max_blocking_ms, float(tinfo.get("max_blocking_ms") or 0.0)
                        )
                        prof.active_watchers = int(tinfo.get("active_watchers") or 0)
                        prof.active_tasks = int(tinfo.get("active_tasks") or 0)
                        prof.spawned_threads = int(tinfo.get("spawned_threads") or 0)
        except Exception as exc:
            self.logger.debug("Telemetry refresh failed for pool '{}': {}", self.pool_id, exc)
        return self.telemetry_snapshot()

    async def apply_policy_update(self, policy: PoolPolicy) -> dict[str, Any]:
        return await self._run_on_owner_loop(lambda: self._apply_policy_update_impl(policy))

    async def _apply_policy_update_impl(self, policy: PoolPolicy) -> dict[str, Any]:
        self._policy_update_seq += 1
        seq = self._policy_update_seq
        self._last_known_policy = policy
        if self._starting_worker:
            self._pending_policy_update = policy
            return {"applied": False, "live_worker": True, "pending_sync": True, "error": "worker starting"}
        if not self.is_alive() or self._control_transport is None:
            self._pending_policy_update = None
            return {"applied": True, "live_worker": False, "pending_sync": False}
        thresholds = WATCHDOG_THRESHOLDS.get(policy.watchdog_sensitivity, WATCHDOG_THRESHOLDS["standard"])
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
                if self._policy_update_seq == seq:
                    self._effective_thresholds = dict(thresholds)
                    self._effective_sensitivity = policy.watchdog_sensitivity
                    self._pending_policy_update = None
                return {"applied": True, "live_worker": True, "pending_sync": False}
            err = (
                str(reply.get("error") or "worker rejected SET_WATCHDOG_CONFIG")
                if isinstance(reply, Mapping)
                else "invalid reply"
            )
        except Exception as exc:
            err = str(exc) or type(exc).__name__
            self.logger.debug("Failed to push watchdog config to pool '{}': {}", self.pool_id, err)
        if self._policy_update_seq == seq:
            self._pending_policy_update = policy
        return {"applied": False, "live_worker": True, "pending_sync": True, "error": err}

    async def shutdown(
        self,
        *,
        timeout: float = PLUGIN_SHUTDOWN_TIMEOUT,
        retire: bool = False,
    ) -> bool:
        """Stop this pool's worker process and cancel pool-owned background tasks."""
        return await self._run_on_owner_loop(lambda: self._shutdown_impl(timeout=timeout, retire=retire))

    async def _shutdown_impl(
        self,
        *,
        timeout: float = PLUGIN_SHUTDOWN_TIMEOUT,
        retire: bool = False,
    ) -> bool:
        if retire:
            self._retired = True
        async with self._get_lock():
            with self._tenants_lock:
                remaining = list(self._tenants.values())
                self._tenants.clear()
            for host in remaining:
                host._mark_locally_stopped()
                self._bind_tenant_execution_handle(
                    host.plugin_id,
                    None,
                    pool_id=None,
                    expected_handle=host,
                    target_state=PluginLifecycleState.STOPPED,
                )
            exited = await self._stop_worker_locked(timeout=timeout)

        cur_loop = asyncio.get_running_loop()
        same_loop_bg = [t for t in list(self._background_tasks) if not t.done() and t.get_loop() is cur_loop]
        for t in same_loop_bg:
            t.cancel()
        if same_loop_bg:
            await asyncio.wait(same_loop_bg, timeout=1.0)
        return exited


class SharedHostManager:
    """Process-wide registry of ``SharedWorkerPool`` instances keyed by ``pool_id``."""

    def __init__(self, *, policy_store: TenantPolicyStoreProtocol | None = None) -> None:
        self._policy_store = policy_store
        self._pools: dict[str, SharedWorkerPool] = {}
        self._lock = threading.RLock()
        self._migration_handler: MigrationHandler | None = None
        self._recovery_tasks: set[asyncio.Task[Any]] = set()
        self._shutting_down: bool = False

    def is_shutting_down(self) -> bool:
        with self._lock:
            return self._shutting_down

    def reopen(self) -> None:
        with self._lock:
            self._shutting_down = False

    @property
    def policy_store(self) -> TenantPolicyStoreProtocol:
        return self._policy_store or get_default_tenant_policy_store()

    def set_migration_handler(self, handler: MigrationHandler | None) -> None:
        with self._lock:
            self._migration_handler = handler

    def get_migration_handler(self) -> MigrationHandler | None:
        with self._lock:
            return self._migration_handler

    def spawn_recovery_task(self, coro: Awaitable[Any], *, name: str) -> asyncio.Task[Any]:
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

    def get_or_create_pool(self, pool_id: str) -> SharedWorkerPool:
        pid = str(pool_id or "").strip()
        if not pid:
            raise ValueError("pool_id must be non-empty")
        with self._lock:
            if self._shutting_down:
                raise RuntimeError(
                    f"SharedHostManager is shutting down; cannot obtain shared pool '{pid}'"
                )
            pool = self._pools.get(pid)
            if pool is None or pool._retired:
                pool = SharedWorkerPool(pid, manager=self, policy_store=self.policy_store)
                self._pools[pid] = pool
            return pool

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

        fallback: TenantWatchdogProfile | None = None
        for pool in pools:
            with pool._tenants_lock:
                in_active = plugin_id in pool._tenants
            prof = pool._profiles.get(plugin_id)
            if in_active:
                return prof.to_dict() if prof is not None else None
            if prof is not None and (
                fallback is None or (prof.last_event_at or 0.0) >= (fallback.last_event_at or 0.0)
            ):
                fallback = prof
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
        return {
            pool.pool_id: res if isinstance(res, dict) else pool.telemetry_snapshot()
            for pool, res in zip(pools, results)
        }

    async def sync_pool_policy(self, policy: PoolPolicy) -> dict[str, Any]:
        pool = self.get_pool(policy.pool_id)
        if pool is None:
            return {"applied": True, "live_worker": False, "pending_sync": False}
        return await pool.apply_policy_update(policy)

    async def shutdown_pool(self, pool_id: str, *, timeout: float = PLUGIN_SHUTDOWN_TIMEOUT) -> bool:
        """Immediately evict ``pool_id`` from registry and shut down its worker."""
        pid = str(pool_id or "").strip()
        with self._lock:
            pool = self._pools.pop(pid, None)
        if pool is None:
            return True
        return await pool.shutdown(timeout=timeout, retire=True)

    async def shutdown_all(self, timeout: float = PLUGIN_SHUTDOWN_TIMEOUT) -> bool:
        """Stop all registered shared worker pools and cancel in-flight recovery tasks."""
        with self._lock:
            self._shutting_down = True
            pools = list(self._pools.values())
            self._pools.clear()
            recovery_tasks = list(self._recovery_tasks)

        cur_loop = asyncio.get_running_loop()
        same_loop_recovery: list[asyncio.Task[Any]] = []
        for task in recovery_tasks:
            if task.done():
                continue
            task_loop = task.get_loop()
            if task_loop is cur_loop:
                task.cancel()
                same_loop_recovery.append(task)
            elif not task_loop.is_closed() and task_loop.is_running():
                try:
                    task_loop.call_soon_threadsafe(task.cancel)
                except RuntimeError:
                    pass
        if same_loop_recovery:
            await asyncio.wait(same_loop_recovery, timeout=1.0)

        if not pools:
            return True
        results = await asyncio.gather(
            *(pool.shutdown(timeout=timeout, retire=True) for pool in pools),
            return_exceptions=True,
        )
        return all(res is True for res in results)

    def clear_inherited_references_after_fork(self) -> None:
        """Scrub all inherited shared pool/tenant references & secrets in a forked child."""
        self._lock = threading.RLock()
        pools = list(self._pools.values())
        self._pools.clear()
        self._shutting_down = False
        self._recovery_tasks.clear()
        self._migration_handler = None
        for pool in pools:
            for host in list(pool._tenants.values()):
                try:
                    host.clear_inherited_credentials(keep_launch_options=False)
                except Exception:
                    pass
            pool._tenants.clear()
            pool._unloading_tenants.clear()
            pool._control_transport = None
            pool._process = None
            pool._owner_loop = None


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
