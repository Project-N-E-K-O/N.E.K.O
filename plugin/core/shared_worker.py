"""Multi-tenant Shared Extension Host worker subprocess.

Runs one lightweight Python subprocess per shared worker pool (``pool_id``),
hosting multiple eligible plugins concurrently on a single ``asyncio`` event
loop while preserving per-plugin isolation boundaries:

- Isolated per-plugin ``ChildTransport`` + ``PluginContext`` + credentials
  (sharing only the worker's two ZMQ I/O contexts).
- Isolated per-plugin logging namespace (``N.E.K.O.Plugin_<id>``) routed via
  ``plugin_log_service_scope``.
- Isolated per-plugin ``SystemAuditor`` routed via ``MultiPluginSystemAuditor``
  and ``plugin_audit_scope`` (also providing per-plugin lingering-thread
  detection on unload).
- Strict #4510 Host-SSoT config boundary: plugins receive ``initial_config``
  (with ``config_rev``) in ``LOAD_PLUGIN`` and hot updates via
  ``CONFIG_UPDATE``; the shared worker never falls back to reading plugin
  config files from disk via ``config_paths`` / ``config_resolver``.
- Built-in event-loop lag probe and per-step synchronous-block watchdog
  attributing slow synchronous code to the exact offending ``plugin_id``.
"""
from __future__ import annotations

import asyncio
import collections
import concurrent.futures
import contextvars
import copy
import functools
import importlib
import inspect
import json
import logging
import os
import sys
import threading
import time
import uuid
import weakref
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import zmq
import zmq.asyncio

from plugin.core import system_audit
from plugin.core.bus.rev import (
    active_watcher_count,
    allocate_watcher_generation,
    bus_watcher_owner_scope,
    dispatch_bus_change,
    notify_receiver_ready,
    set_tenant_callback_executor,
    unregister_plugin_watchers,
)
from plugin.core.child_runner import (
    _ContextCopyingThreadPoolExecutor,
    _await_within_budget,
    _collect_entry_tables,
    _evict_plugin_module_tree,
    _find_project_root,
    _handle_config_update_command,
    _import_plugin_module,
    _inherited_host_sockets_closed,
    _initial_entry_tables,
    _iter_plugin_methods,
    _module_is_loaded_from_plugin_dir,
    _persist_plugin_state,
    _prepare_child_current_plugin_import_root,
    _prepare_child_plugin_import_roots,
    _resolve_cancel_run_id,
    _resolve_persist_mode,
    _resolve_trigger_task_key,
    _ui_context_provider_budget,
    evict_cached_plugin_modules,
)
from plugin.core.child_settings import (
    STARTUP_RESULT_REQ_ID,
    get_builtin_plugin_config_root,
    get_plugin_trigger_timeout,
    get_queue_get_timeout,
)
from plugin._types.events import EVENT_META_ATTR
from plugin.core.config_fingerprint import fingerprint_config
from plugin.core.context import PluginContext
from plugin.core.entry_executor import EntryExecutor, execute_entry_command
from plugin.core.entry_points import normalize_plugin_entry_point
from plugin.core.json_sanitize import sanitize_json_value
from plugin.core.rpc import request_deadline
from plugin.core.system_audit import (
    MultiPluginSystemAuditor,
    SystemAuditor,
    install_multi,
    plugin_audit_scope,
)
from plugin.core.zmq_transport import (
    CH_CMD,
    CH_COMM,
    CH_MSG,
    CH_RES,
    CH_RESP,
    CH_STS,
    ChildTransport,
)
from plugin.logging_config import (
    close_tenant_plugin_logging,
    plugin_log_service_scope,
    resolve_plugin_log_directory,
    setup_plugin_logging,
    setup_tenant_plugin_logging,
)
from plugin.logging_layout import plugin_log_service_name
from plugin.sdk import PERSIST_ATTR
from plugin.sdk.plugin.ui import UI_ACTION_META_ATTR, UI_CONTEXT_META_ATTR
from plugin.sdk.shared.core.base_runtime import (
    resolve_plugin_shared_dir,
    resolve_plugin_storage_dir,
)
from plugin.sdk.shared.core.call_chain_view import call_chain_scope
from plugin.sdk.shared.core.finish import normalize_structured_data
from plugin.sdk.shared.core.result_contract import model_schema_from_type
from plugin.sdk.shared.core.router import PluginRouter
from plugin.sdk.shared.permissions.runtime import PERMISSIONS_UPDATE, PluginPermissions

WORKER_READY_REQ_ID = "__shared_worker_ready__"
WATCHDOG_EVENT_TYPE = "WATCHDOG_EVENT"
WORKER_HEARTBEAT_TYPE = "WORKER_HEARTBEAT"

_UI_CONTEXT_MIN_SENSIBLE_BUDGET = 0.05
_WATCHDOG_PROBE_INTERVAL_SECONDS = 0.25
_LAG_WINDOW_SIZE = 120
_LINGERING_THREAD_GRACE_SECONDS = 0.25

_ACTIVE_TENANT_ID: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "_neko_shared_worker_tenant_id",
    default=None,
)
_ACTIVE_COLD_START: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "_neko_shared_worker_cold_start",
    default=False,
)


@contextmanager
def _tenant_execution_scope(
    plugin_id: str,
    service_name: str,
    *,
    cold_start: bool | None = None,
    watcher_gen: int | None = None,
):
    """Combine tenant ID, log namespace, audit, bus-watcher, and cold-start contextvars."""
    token = _ACTIVE_TENANT_ID.set(plugin_id)
    cold_token = _ACTIVE_COLD_START.set(bool(cold_start)) if cold_start is not None else None
    try:
        with (
            plugin_log_service_scope(service_name),
            plugin_audit_scope(plugin_id),
            bus_watcher_owner_scope(plugin_id, generation=watcher_gen),
        ):
            yield
    finally:
        if cold_token is not None:
            _ACTIVE_COLD_START.reset(cold_token)
        _ACTIVE_TENANT_ID.reset(token)


class _TenantTrackingThreadPoolExecutor(_ContextCopyingThreadPoolExecutor):
    """Context-copying default executor that tracks in-flight synchronous jobs per tenant."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._jobs_lock = threading.Lock()
        self._active_jobs: dict[str, dict[int, tuple[concurrent.futures.Future[Any], str]]] = {}
        self._job_seq = 0

    @system_audit.pass_through
    def submit(self, fn, /, *args, **kwargs):
        owner = _ACTIVE_TENANT_ID.get()
        if not owner:
            return super().submit(fn, *args, **kwargs)
        ctx = contextvars.copy_context()
        job_name = getattr(fn, "__qualname__", None) or getattr(fn, "__name__", None) or type(fn).__name__
        if isinstance(fn, functools.partial):
            inner = fn.func
            if getattr(inner, "__name__", "") == "run" and fn.args:
                inner = fn.args[0]
            job_name = getattr(inner, "__qualname__", None) or getattr(inner, "__name__", job_name)
        with self._jobs_lock:
            self._job_seq += 1
            job_id = self._job_seq

        def _tracked_run():
            try:
                return ctx.run(fn, *args, **kwargs)
            finally:
                self._discard_job(owner, job_id)

        fut = concurrent.futures.ThreadPoolExecutor.submit(self, _tracked_run)
        with self._jobs_lock:
            if not fut.done():
                self._active_jobs.setdefault(owner, {})[job_id] = (fut, str(job_name))
        fut.add_done_callback(lambda _f, o=owner, j=job_id: self._discard_job(o, j))
        return fut

    def _discard_job(self, owner: str, job_id: int) -> None:
        with self._jobs_lock:
            bucket = self._active_jobs.get(owner)
            if bucket is not None:
                bucket.pop(job_id, None)
                if not bucket:
                    self._active_jobs.pop(owner, None)

    def active_jobs_for_plugin(self, plugin_id: str) -> list[tuple[concurrent.futures.Future[Any], str]]:
        target = str(plugin_id or "").strip()
        if not target:
            return []
        with self._jobs_lock:
            bucket = self._active_jobs.get(target)
            if not bucket:
                return []
            return [(fut, name) for fut, name in bucket.values() if not fut.done()]

    async def wait_and_list_lingering_jobs(
        self,
        plugin_id: str,
        *,
        timeout: float,
    ) -> list[str]:
        """Cancel queued jobs and wait up to ``timeout`` for running jobs of ``plugin_id``."""
        deadline = time.monotonic() + max(0.0, float(timeout))
        while True:
            entries = self.active_jobs_for_plugin(plugin_id)
            if not entries:
                return []
            pending_wrapped: list[asyncio.Future[Any]] = []
            for fut, _name in entries:
                # Cancels queued futures that have not started running yet; no-op for running ones.
                fut.cancel()
                if not fut.done():
                    pending_wrapped.append(asyncio.wrap_future(fut))
            if not pending_wrapped:
                return []
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            await asyncio.wait(pending_wrapped, timeout=remaining)
            if time.monotonic() >= deadline:
                break
        remaining_entries = self.active_jobs_for_plugin(plugin_id)
        return sorted(f"shared-executor:{name}" for _fut, name in remaining_entries)


def _resolve_tenant_package_keys(entry_point: str) -> tuple[str, ...]:
    """Return canonical Python package prefixes reserved by a tenant's entry point."""
    module_path = str(entry_point or "").split(":", 1)[0].strip()
    if not module_path:
        return ()
    parts = [p for p in module_path.split(".") if p]
    if len(parts) >= 2 and parts[0] == "plugins":
        return (f"plugins.{parts[1]}", f"plugin.plugins.{parts[1]}")
    if len(parts) >= 3 and parts[:2] == ["plugin", "plugins"]:
        return (f"plugins.{parts[2]}", f"plugin.plugins.{parts[2]}")
    if parts:
        return (parts[0],)
    return ()


def _evict_tenant_modules(
    plugin_id: str,
    *,
    entry_point: str = "",
    config_path: Path | None = None,
    skip_package_keys: frozenset[str] = frozenset(),
) -> None:
    """Evict cached modules for a shared tenant by both plugin_id and its actual entry package."""
    seen_ids: set[str] = set()

    def _evict_pkg_id(pkg_id: str) -> None:
        norm = str(pkg_id or "").strip()
        if not norm or "." in norm or norm in seen_ids:
            return
        if f"plugins.{norm}" in skip_package_keys or f"plugin.plugins.{norm}" in skip_package_keys:
            return
        seen_ids.add(norm)
        evict_cached_plugin_modules(norm)

    _evict_pkg_id(plugin_id)

    module_path = str(entry_point or "").split(":", 1)[0].strip()
    if not module_path:
        return
    parts = [p for p in module_path.split(".") if p]
    if len(parts) >= 2 and parts[0] == "plugins":
        _evict_pkg_id(parts[1])
        return
    if len(parts) >= 3 and parts[:2] == ["plugin", "plugins"]:
        _evict_pkg_id(parts[2])
        return
    if config_path is not None and parts:
        try:
            plugin_dir = Path(config_path).resolve().parent
        except OSError:
            return
        top_pkg = parts[0]
        if top_pkg in skip_package_keys or module_path in skip_package_keys:
            return
        top_mod = sys.modules.get(top_pkg)
        target_mod = sys.modules.get(module_path)
        evicted_any = False
        if top_mod is not None and _module_is_loaded_from_plugin_dir(top_mod, plugin_dir):
            _evict_plugin_module_tree(top_pkg)
            evicted_any = True
        elif target_mod is not None and _module_is_loaded_from_plugin_dir(target_mod, plugin_dir):
            _evict_plugin_module_tree(module_path)
            evicted_any = True
        if evicted_any:
            importlib.invalidate_caches()


async def _await_non_coroutine(awaitable: Any) -> Any:
    return await awaitable


class _TimedTenantCoroutine:
    """Awaitable proxy measuring each synchronous step of a tenant awaitable."""

    __slots__ = ("_coro", "_plugin_id", "_handler", "_worker", "_cold_start", "_cold_start_gen")

    def __init__(
        self,
        coro: Any,
        plugin_id: str,
        handler: str,
        worker: "_SharedWorkerRuntime",
        *,
        cold_start: bool = False,
        cold_start_gen: int | None = None,
    ) -> None:
        self._coro = coro if inspect.iscoroutine(coro) else _await_non_coroutine(coro)
        self._plugin_id = plugin_id
        self._handler = handler
        self._worker = worker
        self._cold_start = bool(cold_start)
        self._cold_start_gen = cold_start_gen

    def __await__(self):
        coro = self._coro
        send = coro.send
        throw = coro.throw
        worker = self._worker
        pid = self._plugin_id
        handler = self._handler
        cold_start = self._cold_start
        cold_start_gen = self._cold_start_gen
        val: Any = None
        exc: BaseException | None = None
        try:
            while True:
                step_cold_start = cold_start or (
                    cold_start_gen is not None
                    and worker._cold_start_gens.get(pid) == cold_start_gen
                )
                started = time.perf_counter()
                prev_owner = worker._active_sync_owner
                worker._active_sync_owner = (pid, handler, started, step_cold_start)
                try:
                    if exc is None:
                        yielded = send(val)
                    else:
                        to_throw = exc
                        exc = None
                        yielded = throw(to_throw)
                except StopIteration as stop:
                    return stop.value
                finally:
                    worker._active_sync_owner = prev_owner
                    elapsed_ms = (time.perf_counter() - started) * 1000.0
                    if elapsed_ms >= worker.soft_lag_ms:
                        worker._record_sync_block(
                            pid,
                            handler,
                            elapsed_ms,
                            cold_start=step_cold_start,
                        )
                try:
                    val = yield yielded
                except BaseException as incoming:
                    exc = incoming
        finally:
            try:
                coro.close()
            except Exception:
                # Best-effort generator teardown on cancellation/error.
                pass


async def _drive_timed_coro(
    coro: Any,
    plugin_id: str,
    service_name: str,
    handler: str,
    worker: "_SharedWorkerRuntime",
    *,
    cold_start: bool = False,
    cold_start_gen: int | None = None,
    watcher_gen: int | None = None,
) -> Any:
    timed = _TimedTenantCoroutine(
        coro,
        plugin_id,
        handler,
        worker,
        cold_start=cold_start,
        cold_start_gen=cold_start_gen,
    )
    eff_watcher_gen = watcher_gen
    if eff_watcher_gen is None:
        tenant = worker.tenants.get(plugin_id)
        if tenant is not None and tenant.watcher_gen > 0:
            eff_watcher_gen = tenant.watcher_gen
        else:
            eff_watcher_gen = worker._active_watcher_gens.get(plugin_id)
    try:
        with _tenant_execution_scope(plugin_id, service_name, watcher_gen=eff_watcher_gen):
            return await timed
    finally:
        if inspect.iscoroutine(coro):
            try:
                coro.close()
            except Exception:
                # Best-effort coroutine cleanup on cancellation/error.
                pass


@dataclass
class _TenantWatchdogStats:
    blocking_events_count: int = 0
    severe_blocking_count: int = 0
    soft_warnings_count: int = 0
    max_blocking_ms: float = 0.0
    last_handler: str | None = None
    last_blocking_at: float | None = None
    spawned_threads_peak: int = 0


@dataclass
class _SharedPluginTenant:
    """In-worker runtime state for one plugin hosted in a shared worker pool."""

    plugin_id: str
    service_name: str
    entry_point: str
    config_path: Path
    logger: Any
    ctx: PluginContext
    instance: Any
    child_transport: ChildTransport
    res_sender: Any
    status_sender: Any
    message_sender: Any
    comm_sender: Any
    entry_map: dict[str, Any]
    entry_meta_map: dict[str, Any]
    events_by_type: dict[str, dict[str, Any]]
    ui_context_map: dict[str, Any]
    freezable_keys: list[str]
    persist_mode: str
    executor: EntryExecutor
    load_gen: int = 0
    watcher_gen: int = 0
    auditor: SystemAuditor | None = None
    pending_downlink: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    run_tasks: dict[str, asyncio.Task[Any]] = field(default_factory=dict)
    timer_tasks: list[asyncio.Task[Any]] = field(default_factory=list)
    bg_tasks: weakref.WeakSet[asyncio.Task[Any]] = field(default_factory=weakref.WeakSet)
    command_loop_task: asyncio.Task[Any] | None = None
    startup_task: asyncio.Task[Any] | None = None
    startup_send_lock: threading.Lock = field(default_factory=threading.Lock)
    startup_send_cancelled: bool = False
    startup_send_waiter: tuple[asyncio.AbstractEventLoop, asyncio.Event] | None = None
    stop_requested: bool = False
    unloading: bool = False
    cleanup_done: bool = False
    last_cleanup_result: dict[str, Any] | None = None
    loaded_at: float = field(default_factory=time.monotonic)
    watchdog_stats: _TenantWatchdogStats = field(default_factory=_TenantWatchdogStats)


def _compute_p95(samples: collections.deque[float]) -> float:
    if not samples:
        return 0.0
    ordered = sorted(samples)
    idx = min(len(ordered) - 1, max(0, int(round(0.95 * (len(ordered) - 1)))))
    return round(ordered[idx], 2)


def _build_tenant_system_auditor(
    *,
    plugin_id: str,
    config_path: Path,
    project_root: Path,
    permissions: Any,
    message_sender: Any,
) -> SystemAuditor:
    from types import SimpleNamespace
    from utils.logging_layout import is_service_log_file

    exempt_dirs = [
        resolve_plugin_storage_dir(SimpleNamespace(plugin_id=plugin_id)),
        resolve_plugin_shared_dir(plugin_id),
    ]
    own_files = None
    try:
        service = plugin_log_service_name(plugin_id)
        own_files = (
            resolve_plugin_log_directory(log_subdir="plugin"),
            lambda name: is_service_log_file(name, service),
        )
    except Exception:
        pass
    return SystemAuditor(
        plugin_dir=config_path.parent,
        exempt_dirs=exempt_dirs,
        read_exempt_dirs=(),
        project_root=project_root,
        permissions=permissions,
        sender=message_sender.put_nowait,
        own_files=own_files,
    )


class _SharedWorkerRuntime:
    """Event-loop runtime owning all tenants, ZMQ contexts, and watchdog state in one pool worker."""

    def __init__(
        self,
        *,
        pool_id: str,
        control_transport: ChildTransport,
        sync_ctx: zmq.Context,
        async_ctx: zmq.asyncio.Context,
        multi_auditor: MultiPluginSystemAuditor,
        project_root: Path,
        worker_logger: Any,
        stop_event: Any | None = None,
        soft_lag_ms: float = 100.0,
        severe_block_ms: float = 200.0,
        catastrophic_block_ms: float = 1000.0,
    ) -> None:
        self.pool_id = pool_id
        self.control_transport = control_transport
        self.control_res_sender = control_transport.channel_sender(CH_RES)
        self.control_status_sender = control_transport.channel_sender(CH_STS)
        self.sync_ctx = sync_ctx
        self.async_ctx = async_ctx
        self.multi_auditor = multi_auditor
        self.project_root = project_root
        self.logger = worker_logger
        self.stop_event = stop_event
        self.soft_lag_ms = max(10.0, float(soft_lag_ms))
        self.severe_block_ms = max(self.soft_lag_ms, float(severe_block_ms))
        self.catastrophic_block_ms = max(self.severe_block_ms, float(catastrophic_block_ms))

        self.tenants: dict[str, _SharedPluginTenant] = {}
        self._lag_samples: collections.deque[float] = collections.deque(maxlen=_LAG_WINDOW_SIZE)
        self._active_sync_owner: tuple[str, str, float, bool] | None = None
        self._last_loop_heartbeat: float = time.perf_counter()
        self._stall_stop_event = threading.Event()
        self._stall_monitor_thread: threading.Thread | None = None
        self._shared_executor: _TenantTrackingThreadPoolExecutor | None = None
        self._shutdown_requested = False
        self._watchdog_task: asyncio.Task[Any] | None = None
        self._control_tasks: set[asyncio.Task[Any]] = set()
        self._load_gen: dict[str, int] = {}
        self._loading_tasks: dict[str, tuple[int, asyncio.Task[Any]]] = {}
        self._cancelled_load_gens: dict[str, int] = {}
        self._unloading_tasks: dict[str, asyncio.Task[dict[str, Any]]] = {}
        self._completed_unload_results: dict[str, tuple[int, dict[str, Any]]] = {}
        self._provisional_bg_tasks: dict[str, tuple[int, weakref.WeakSet[asyncio.Task[Any]]]] = {}
        self._provisional_service_names: dict[str, tuple[int, str]] = {}
        self._active_watcher_gens: dict[str, int] = {}
        self._cold_start_gens: dict[str, int] = {}
        self._internal_task_coros: set[int] = set()
        self._reserved_package_keys: dict[str, str] = {}

    def install_shared_executor(
        self,
        loop: asyncio.AbstractEventLoop,
    ) -> _TenantTrackingThreadPoolExecutor:
        """Install and register the tenant-tracking default thread pool executor on ``loop``."""
        executor = _TenantTrackingThreadPoolExecutor(
            thread_name_prefix="neko-shared-exec",
            initializer=self.multi_auditor.register_host_thread,
        )
        self._shared_executor = executor
        self.multi_auditor.register_shared_executor(executor)
        loop.set_default_executor(executor)
        return executor

    def _clear_provisional_tracking(self, plugin_id: str, load_gen: int) -> None:
        cur_tasks = self._provisional_bg_tasks.get(plugin_id)
        if cur_tasks is not None and cur_tasks[0] == load_gen:
            self._provisional_bg_tasks.pop(plugin_id, None)
        cur_svc = self._provisional_service_names.get(plugin_id)
        if cur_svc is not None and cur_svc[0] == load_gen:
            self._provisional_service_names.pop(plugin_id, None)

    async def _cancel_and_drain_tasks(
        self,
        initial_tasks: Sequence[asyncio.Task[Any]],
        *,
        tracked_set: weakref.WeakSet[asyncio.Task[Any]] | None,
        deadline: float,
        max_rounds: int = 16,
    ) -> int:
        """Cancel ``initial_tasks`` and any child tasks registered in ``tracked_set`` until drained or budget expires.

        Keeps scanning ``tracked_set`` across cancellation rounds so tasks spawned
        in ``finally`` / ``CancelledError`` handlers cannot escape cleanup.
        """
        current = asyncio.current_task()
        seen: set[asyncio.Task[Any]] = set()
        for t in initial_tasks:
            if t is not current and not t.done():
                seen.add(t)
        if tracked_set is not None:
            for t in list(tracked_set):
                if t is not current and not t.done():
                    seen.add(t)

        rounds = 0
        while rounds < max_rounds:
            rounds += 1
            if tracked_set is not None:
                for t in list(tracked_set):
                    if t is not current and not t.done():
                        seen.add(t)
            pending = [t for t in seen if not t.done()]
            if not pending:
                break
            for t in pending:
                t.cancel()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            await asyncio.wait(pending, timeout=remaining)
            if tracked_set is not None:
                for t in list(tracked_set):
                    if t is not current and not t.done():
                        seen.add(t)
            if not any(not t.done() for t in seen):
                break
            if time.monotonic() >= deadline:
                break

        if tracked_set is not None:
            for t in list(tracked_set):
                if t is not current and not t.done():
                    seen.add(t)
                    t.cancel()
        return sum(1 for t in seen if not t.done())

    def _run_tenant_watcher_callback(self, owner: str, fn: Callable[[], None]) -> None:
        """Execute a cross-tenant watcher notification inside ``owner``'s tenant scope."""
        tenant = self.tenants.get(owner)
        if tenant is not None:
            with _tenant_execution_scope(
                tenant.plugin_id,
                tenant.service_name,
                watcher_gen=tenant.watcher_gen or None,
            ):
                with self._sync_owner_scope(tenant.plugin_id, "watcher.callback"):
                    fn()
            return
        prov_svc = self._provisional_service_names.get(owner)
        if prov_svc is not None:
            with _tenant_execution_scope(
                owner,
                prov_svc[1],
                cold_start=True,
                watcher_gen=self._active_watcher_gens.get(owner),
            ):
                with self._sync_owner_scope(owner, "watcher.callback", cold_start=True):
                    fn()

    def _create_internal_task(self, coro: Any, *, name: str) -> asyncio.Task[Any]:
        """Spawn a worker-internal task excluded from tenant wrapping and bg_tasks tracking.

        Python 3.11's ``BaseEventLoop.create_task`` sets the task name *after* calling
        the task factory, so internal tasks cannot be identified via ``kwargs['name']``.
        """
        coro_id = id(coro)
        self._internal_task_coros.add(coro_id)
        try:
            return asyncio.create_task(coro, name=name)
        finally:
            self._internal_task_coros.discard(coro_id)

    def install_task_factory(self, loop: asyncio.AbstractEventLoop) -> None:
        """Tag and instrument any task spawned while a tenant contextvar is active."""

        def _factory(
            target_loop: asyncio.AbstractEventLoop,
            coro: Any,
            **kwargs: Any,
        ) -> asyncio.Task[Any]:
            tenant_id = _ACTIVE_TENANT_ID.get()
            is_internal = id(coro) in self._internal_task_coros
            tenant = self.tenants.get(tenant_id) if tenant_id else None
            provisional_entry = (
                self._provisional_bg_tasks.get(tenant_id)
                if tenant is None and tenant_id
                else None
            )
            provisional_tasks = provisional_entry[1] if provisional_entry is not None else None
            if tenant is not None:
                service_name: str | None = tenant.service_name
                watcher_gen: int | None = tenant.watcher_gen or None
            elif tenant_id:
                prov_svc = self._provisional_service_names.get(tenant_id)
                service_name = prov_svc[1] if prov_svc is not None else None
                watcher_gen = self._active_watcher_gens.get(tenant_id)
            else:
                service_name = None
                watcher_gen = None
            if (
                tenant_id
                and (tenant is not None or provisional_tasks is not None)
                and service_name
                and not is_internal
                and not isinstance(coro, _TimedTenantCoroutine)
            ):
                handler_name = getattr(coro, "__qualname__", None) or getattr(coro, "__name__", "task")
                if handler_name != "_drive_timed_coro" and not str(handler_name).endswith("._pump"):
                    # Bind spawned startup tasks to the current cold-start load generation
                    # so protection ends automatically once startup completes.
                    active_cs_gen = (
                        self._cold_start_gens.get(tenant_id)
                        if _ACTIVE_COLD_START.get()
                        else None
                    )
                    coro = _drive_timed_coro(
                        coro,
                        tenant_id,
                        service_name,
                        str(handler_name),
                        self,
                        cold_start=False,
                        cold_start_gen=active_cs_gen,
                        watcher_gen=watcher_gen,
                    )
            task = asyncio.Task(coro, loop=target_loop, **kwargs)
            if tenant_id and not is_internal:
                if tenant is not None:
                    tenant.bg_tasks.add(task)
                elif provisional_tasks is not None:
                    provisional_tasks.add(task)
            return task

        loop.set_task_factory(_factory)

    def _emit_watchdog_event(
        self,
        *,
        kind: str,
        plugin_id: str,
        handler: str,
        duration_ms: float,
        loop_lag_ms: float,
        attributed: bool = True,
        cold_start: bool = False,
    ) -> None:
        stats = self.tenants[plugin_id].watchdog_stats if plugin_id and plugin_id in self.tenants else None
        is_catastrophic = (
            False
            if cold_start and kind != "sustained_blocking"
            else duration_ms >= self.catastrophic_block_ms
        )
        payload = {
            "type": WATCHDOG_EVENT_TYPE,
            "pool_id": self.pool_id,
            "kind": kind,
            "plugin_id": plugin_id,
            "attributed": bool(attributed and bool(plugin_id)),
            "is_cold_start": bool(cold_start),
            "handler": str(handler)[:128],
            "duration_ms": round(duration_ms, 2),
            "loop_lag_ms": round(loop_lag_ms, 2),
            "p95_lag_ms": _compute_p95(self._lag_samples),
            "blocking_count": stats.blocking_events_count if stats else 1,
            "severe_count": stats.severe_blocking_count if stats else (1 if kind in {"severe_blocking", "sustained_blocking"} else 0),
            "catastrophic": is_catastrophic,
            "timestamp": time.time(),
        }
        try:
            self.control_status_sender.put_nowait(payload)
        except Exception:
            pass

    def _loop_stall_monitor_worker(self) -> None:
        """Out-of-loop watchdog thread detecting hung sync callbacks that block asyncio."""
        last_reported_owner: tuple[str, str, float, bool] | None = None
        last_reported_hb: float = 0.0
        last_cold_start_ping: float = 0.0
        while not self._stall_stop_event.wait(_WATCHDOG_PROBE_INTERVAL_SECONDS):
            if self._shutdown_requested:
                break
            now = time.perf_counter()
            owner = self._active_sync_owner
            if owner is not None:
                pid, handler, started, cold_start = owner
                elapsed_ms = (now - started) * 1000.0
                stall_threshold = (
                    max(self.catastrophic_block_ms * 5.0, 15000.0)
                    if cold_start
                    else self.catastrophic_block_ms
                )
                if elapsed_ms >= stall_threshold and owner != last_reported_owner:
                    last_reported_owner = owner
                    self._emit_watchdog_event(
                        kind="sustained_blocking",
                        plugin_id=pid,
                        handler=handler,
                        duration_ms=elapsed_ms,
                        loop_lag_ms=elapsed_ms,
                        attributed=True,
                        cold_start=cold_start,
                    )
                elif (
                    cold_start
                    and elapsed_ms >= 1000.0
                    and elapsed_ms < stall_threshold
                    and (now - last_cold_start_ping) >= 2.0
                ):
                    # Provide positive out-of-loop evidence to the host that the
                    # current event-loop silence is legitimate cold-start sync work.
                    last_cold_start_ping = now
                    try:
                        self.control_status_sender.put_nowait(
                            {
                                "type": WORKER_HEARTBEAT_TYPE,
                                "pool_id": self.pool_id,
                                "cold_start_active": True,
                                "plugin_id": pid,
                                "handler": str(handler)[:128],
                                "timestamp": time.time(),
                            }
                        )
                    except Exception:
                        # Best-effort out-of-loop telemetry send.
                        pass
                continue
            if self.tenants:
                hb = self._last_loop_heartbeat
                stall_ms = (now - hb) * 1000.0
                threshold_ms = max(self.catastrophic_block_ms, 1500.0)
                if stall_ms >= threshold_ms and hb != last_reported_hb:
                    last_reported_hb = hb
                    self._emit_watchdog_event(
                        kind="loop_stall",
                        plugin_id="",
                        handler="event_loop",
                        duration_ms=stall_ms,
                        loop_lag_ms=stall_ms,
                        attributed=False,
                    )

    def _record_sync_block(
        self,
        plugin_id: str,
        handler: str,
        duration_ms: float,
        *,
        cold_start: bool = False,
    ) -> None:
        self._lag_samples.append(duration_ms)
        tenant = self.tenants.get(plugin_id)
        if tenant is not None:
            stats = tenant.watchdog_stats
            stats.blocking_events_count += 1
            stats.max_blocking_ms = max(stats.max_blocking_ms, round(duration_ms, 2))
            stats.last_handler = handler
            stats.last_blocking_at = time.time()
            if not cold_start and duration_ms >= self.severe_block_ms:
                stats.severe_blocking_count += 1
            else:
                stats.soft_warnings_count += 1

        # One-time cold-start import/init/startup work records telemetry only so
        # a slow first-time disk/AV import never permanently demotes a healthy plugin.
        kind = "soft_lag" if cold_start else ("severe_blocking" if duration_ms >= self.severe_block_ms else "soft_lag")
        self._emit_watchdog_event(
            kind=kind,
            plugin_id=plugin_id,
            handler=handler,
            duration_ms=duration_ms,
            loop_lag_ms=duration_ms,
            cold_start=cold_start,
        )

    async def _watchdog_loop(self) -> None:
        interval = _WATCHDOG_PROBE_INTERVAL_SECONDS
        tick = 0
        while not self._shutdown_requested:
            expected = time.perf_counter() + interval
            try:
                await asyncio.sleep(interval)
            except asyncio.CancelledError:
                break
            now = time.perf_counter()
            self._last_loop_heartbeat = now
            lag_ms = max(0.0, (now - expected) * 1000.0)
            self._lag_samples.append(lag_ms)
            for pid, tenant in list(self.tenants.items()):
                live = len(self.multi_auditor.live_threads_for_plugin(pid))
                if live > tenant.watchdog_stats.spawned_threads_peak:
                    tenant.watchdog_stats.spawned_threads_peak = live
            tick += 1
            if tick % 4 == 0:
                try:
                    self.control_status_sender.put_nowait(
                        {
                            "type": WORKER_HEARTBEAT_TYPE,
                            "pool_id": self.pool_id,
                            "p95_lag_ms": _compute_p95(self._lag_samples),
                            "tenant_count": len(self.tenants),
                            "timestamp": time.time(),
                        }
                    )
                except Exception:
                    pass

    def _collect_telemetry(self) -> dict[str, Any]:
        tenants_info: dict[str, dict[str, Any]] = {}
        for pid, tenant in sorted(self.tenants.items()):
            live_threads = self.multi_auditor.live_threads_for_plugin(pid)
            stats = tenant.watchdog_stats
            tenants_info[pid] = {
                "plugin_id": pid,
                "pool_id": self.pool_id,
                "blocking_events_count": stats.blocking_events_count,
                "severe_blocking_count": stats.severe_blocking_count,
                "soft_warnings_count": stats.soft_warnings_count,
                "max_blocking_ms": round(stats.max_blocking_ms, 2),
                "last_handler": stats.last_handler,
                "active_watchers": active_watcher_count(pid),
                "active_tasks": len(tenant.run_tasks),
                "spawned_threads": len(live_threads),
                "spawned_threads_peak": max(stats.spawned_threads_peak, len(live_threads)),
                "uptime_seconds": round(max(0.0, time.monotonic() - tenant.loaded_at), 2),
            }
        return {
            "pool_id": self.pool_id,
            "pid": os.getpid(),
            "active_plugins": sorted(self.tenants.keys()),
            "plugin_count": len(self.tenants),
            "event_loop_lag_ms_p95": _compute_p95(self._lag_samples),
            "tenants": tenants_info,
        }

    # ── Tenant loading / lifecycle ──────────────────────────────────

    def _is_tenant_startup_cancelled(self, tenant: _SharedPluginTenant, load_gen: int) -> bool:
        return (
            tenant.startup_send_cancelled
            or self._shutdown_requested
            or self._cancelled_load_gens.get(tenant.plugin_id, 0) >= load_gen
            or tenant.unloading
            or self.tenants.get(tenant.plugin_id) is not tenant
        )

    def _fence_tenant_startup_send(self, tenant: _SharedPluginTenant) -> None:
        """Synchronously fence any in-flight startup sender thread for ``tenant``."""
        with tenant.startup_send_lock:
            tenant.startup_send_cancelled = True

    def _send_tenant_startup_result(
        self,
        tenant: _SharedPluginTenant,
        *,
        load_gen: int,
        startup_error: str | None,
        startup_config_fingerprint: str | None,
    ) -> bool:
        if self._is_tenant_startup_cancelled(tenant, load_gen):
            return False
        startup_success = startup_error is None
        startup_data: dict[str, Any] = {
            "status": "ready" if startup_success else "failed",
            "pool_id": self.pool_id,
        }
        current_cfg = tenant.ctx.get_effective_config_copy()
        effective_fp = (
            fingerprint_config(current_cfg)
            if isinstance(current_cfg, Mapping)
            else startup_config_fingerprint
        )
        if effective_fp:
            startup_data["config_fingerprint"] = effective_fp
        if startup_error is not None:
            startup_data["startup_error"] = startup_error
        payload = {
            "req_id": STARTUP_RESULT_REQ_ID,
            "success": startup_success,
            "data": startup_data,
            "error": startup_error,
        }
        try:
            with tenant.startup_send_lock:
                if self._is_tenant_startup_cancelled(tenant, load_gen):
                    return False
                try:
                    tenant.res_sender.put(payload, timeout=10.0)
                    return True
                except Exception:
                    tenant.logger.exception("[SharedWorker] Failed to send startup result")
                    return False
        finally:
            waiter = tenant.startup_send_waiter
            if waiter is not None:
                w_loop, w_ev = waiter
                if not w_loop.is_closed() and w_loop.is_running():
                    try:
                        w_loop.call_soon_threadsafe(w_ev.set)
                    except RuntimeError:
                        pass

    async def _run_tenant_with_downlink(
        self,
        tenant: _SharedPluginTenant,
        awaitable: Any,
        *,
        handler_name: str,
        cold_start: bool = False,
    ) -> Any:
        stop_ev = asyncio.Event()
        poll_ms = max(1, int(get_queue_get_timeout() * 1000))

        async def _pump() -> None:
            while not stop_ev.is_set():
                result = await tenant.child_transport.recv_downlink(timeout_ms=poll_ms)
                if result is None:
                    continue
                ch, msg = result
                if ch == CH_RESP:
                    if not tenant.ctx._dispatch_rpc_response(msg):
                        tenant.logger.warning("Unknown plugin RPC response type")
                    continue
                if isinstance(msg, dict):
                    tenant.pending_downlink.append((ch, msg))

        pump_task = self._create_internal_task(_pump(), name=f"shared-downlink-pump:{tenant.plugin_id}")
        pump_scope_fn = getattr(tenant.ctx, "_downlink_pump_scope", None)
        timed = _drive_timed_coro(
            awaitable,
            tenant.plugin_id,
            tenant.service_name,
            handler_name,
            self,
            cold_start=cold_start,
        )
        try:
            if callable(pump_scope_fn):
                with pump_scope_fn():
                    return await timed
            return await timed
        finally:
            stop_ev.set()
            pump_task.cancel()
            try:
                await pump_task
            except asyncio.CancelledError:
                pass

    async def _handle_load_plugin(self, msg: dict[str, Any]) -> dict[str, Any]:
        plugin_id = str(msg.get("plugin_id") or "").strip()
        entry_point = str(msg.get("entry_point") or "").strip()
        raw_config_path = msg.get("config_path")
        downlink_endpoint = str(msg.get("downlink_endpoint") or "").strip()
        uplink_endpoint = str(msg.get("uplink_endpoint") or "").strip()
        uplink_token = str(msg.get("uplink_token") or "").strip()
        message_uplink_endpoint = str(msg.get("message_uplink_endpoint") or "").strip()
        image_uplink_endpoint = msg.get("image_uplink_endpoint")
        startup_options = msg.get("startup_options") if isinstance(msg.get("startup_options"), dict) else {}
        model_gateway_options = (
            msg.get("model_gateway_options") if isinstance(msg.get("model_gateway_options"), dict) else {}
        )
        service_options = msg.get("service_options") if isinstance(msg.get("service_options"), dict) else {}

        if not plugin_id or not entry_point or not raw_config_path or not uplink_token:
            return {"success": False, "error": "Invalid LOAD_PLUGIN arguments"}
        in_progress_unload = self._unloading_tasks.get(plugin_id)
        if in_progress_unload is not None and not in_progress_unload.done():
            await asyncio.wait({in_progress_unload}, timeout=5.0)
            if not in_progress_unload.done():
                return {
                    "success": False,
                    "error": f"Previous unload for '{plugin_id}' is still in progress in pool '{self.pool_id}'",
                }
        if plugin_id in self.tenants or plugin_id in self._loading_tasks:
            return {"success": False, "error": f"Plugin '{plugin_id}' is already loaded in pool '{self.pool_id}'"}

        config_path = Path(str(raw_config_path)).resolve(strict=False)
        # Defense-in-depth 1B guard inside the worker process.
        if startup_options.get("source_only") is True:
            return {"success": False, "error": "Shared worker rejects source_only plugins"}
        if startup_options.get("vendor_key") or (config_path.parent / "vendor").is_dir():
            return {"success": False, "error": "Shared worker rejects plugins with private vendor environments"}

        # Strict #4510 Host-SSoT config boundary: never fall back to reading disk.
        initial_config = startup_options.get("initial_config")
        if not isinstance(initial_config, Mapping):
            return {
                "success": False,
                "error": "Shared worker requires Host-SSoT initial_config snapshot",
            }
        initial_config_rev = startup_options.get("initial_config_rev")
        rev = (
            int(initial_config_rev)
            if isinstance(initial_config_rev, int)
            and not isinstance(initial_config_rev, bool)
            and initial_config_rev > 0
            else 1
        )
        raw_fp = startup_options.get("initial_config_fingerprint")
        startup_config_fingerprint = (
            raw_fp if isinstance(raw_fp, str) and raw_fp else fingerprint_config(dict(initial_config))
        )
        startup_failure_policy = str(startup_options.get("startup_failure") or "warn").strip().lower()

        service_name = plugin_log_service_name(plugin_id)
        for existing_pid, existing_tenant in self.tenants.items():
            if existing_pid != plugin_id and existing_tenant.service_name == service_name:
                return {
                    "success": False,
                    "error_code": "log_namespace_collision",
                    "error": (
                        f"Plugin '{plugin_id}' log namespace '{service_name}' collides with active "
                        f"roommate '{existing_pid}' in pool '{self.pool_id}'"
                    ),
                }
        for existing_pid, (_gen, prov_svc) in self._provisional_service_names.items():
            if existing_pid != plugin_id and prov_svc == service_name:
                return {
                    "success": False,
                    "error_code": "log_namespace_collision",
                    "error": (
                        f"Plugin '{plugin_id}' log namespace '{service_name}' collides with loading "
                        f"roommate '{existing_pid}' in pool '{self.pool_id}'"
                    ),
                }
        try:
            entry_point = normalize_plugin_entry_point(
                entry_point,
                config_path=config_path,
                builtin_plugin_root=get_builtin_plugin_config_root(),
            )
        except Exception:
            # Keep raw entry_point if normalization fails; import step will report cleanly.
            pass
        package_keys = _resolve_tenant_package_keys(entry_point)
        for pkg_key in package_keys:
            owner_pid = self._reserved_package_keys.get(pkg_key)
            if owner_pid is not None and owner_pid != plugin_id:
                return {
                    "success": False,
                    "error_code": "package_namespace_collision",
                    "error": (
                        f"Plugin '{plugin_id}' entry package '{pkg_key}' collides with active "
                        f"roommate '{owner_pid}' in pool '{self.pool_id}'"
                    ),
                }
        tenant_logger, _log_cfg = setup_tenant_plugin_logging(plugin_id)

        child_transport_kwargs: dict[str, Any] = {
            "message_uplink_endpoint": message_uplink_endpoint,
            "sync_ctx": self.sync_ctx,
            "async_ctx": self.async_ctx,
        }
        if image_uplink_endpoint:
            child_transport_kwargs["image_uplink_endpoint"] = str(image_uplink_endpoint)
        child_transport = ChildTransport(
            downlink_endpoint,
            uplink_endpoint,
            uplink_token,
            **child_transport_kwargs,
        )
        res_sender = child_transport.channel_sender(CH_RES)
        status_sender = child_transport.channel_sender(CH_STS)
        message_sender = child_transport.channel_sender(CH_MSG)
        comm_sender = child_transport.channel_sender(CH_COMM)

        launch_permissions = PluginPermissions(tenant_logger)
        initial_permissions = startup_options.get("permissions")
        if initial_permissions is not None:
            launch_permissions.apply(initial_permissions)

        auditor = _build_tenant_system_auditor(
            plugin_id=plugin_id,
            config_path=config_path,
            project_root=self.project_root,
            permissions=launch_permissions,
            message_sender=message_sender,
        )
        self.multi_auditor.register(plugin_id, auditor)

        ctx: PluginContext | None = None
        load_gen = self._load_gen.get(plugin_id, 0) + 1
        self._load_gen[plugin_id] = load_gen
        watcher_gen = allocate_watcher_generation()
        self._active_watcher_gens[plugin_id] = watcher_gen
        self._completed_unload_results.pop(plugin_id, None)
        current_task = asyncio.current_task()
        if current_task is not None:
            self._loading_tasks[plugin_id] = (load_gen, current_task)

        def _load_is_cancelled(cur_tenant: _SharedPluginTenant | None = None) -> bool:
            if self._shutdown_requested or self._cancelled_load_gens.get(plugin_id, 0) >= load_gen:
                return True
            if cur_tenant is not None and (cur_tenant.unloading or self.tenants.get(plugin_id) is not cur_tenant):
                return True
            return False

        provisional_tasks: weakref.WeakSet[asyncio.Task[Any]] = weakref.WeakSet()
        self._provisional_bg_tasks[plugin_id] = (load_gen, provisional_tasks)
        self._provisional_service_names[plugin_id] = (load_gen, service_name)
        self._cold_start_gens[plugin_id] = load_gen

        async def _cancel_provisional_tasks() -> int:
            try:
                return await self._cancel_and_drain_tasks(
                    [],
                    tracked_set=provisional_tasks,
                    deadline=time.monotonic() + 1.0,
                )
            finally:
                self._clear_provisional_tracking(plugin_id, load_gen)

        async def _cleanup_failed_load() -> None:
            unclean_provisional = await _cancel_provisional_tasks()
            unregister_plugin_watchers(plugin_id, generation=watcher_gen)
            lingering_exec_jobs: list[str] = []
            if self._shared_executor is not None:
                lingering_exec_jobs = await self._shared_executor.wait_and_list_lingering_jobs(
                    plugin_id,
                    timeout=0.5,
                )
            self.multi_auditor.unregister(plugin_id, timeout=1.0, expected_auditor=auditor)
            if ctx is not None:
                models = getattr(ctx, "_models", None)
                aclose = getattr(models, "aclose", None) if models is not None else None
                if callable(aclose):
                    try:
                        await aclose()
                    except Exception:
                        # Best-effort teardown of tenant model client on failed load.
                        pass
                try:
                    ctx.close()
                except Exception:
                    # Best-effort teardown of tenant context on failed load.
                    pass
            try:
                child_transport.close()
            except Exception:
                # Best-effort transport close on failed load.
                pass
            close_tenant_plugin_logging(plugin_id)
            if self._active_watcher_gens.get(plugin_id) == watcher_gen:
                self._active_watcher_gens.pop(plugin_id, None)
            lingering = sorted(
                set(self.multi_auditor.live_threads_for_plugin(plugin_id))
                | set(lingering_exec_jobs)
            )
            if unclean_provisional == 0 and not lingering:
                for pkg_key in [k for k, owner in self._reserved_package_keys.items() if owner == plugin_id]:
                    self._reserved_package_keys.pop(pkg_key, None)
                _evict_tenant_modules(
                    plugin_id,
                    entry_point=entry_point,
                    config_path=config_path,
                    skip_package_keys=frozenset(self._reserved_package_keys),
                )
            else:
                self._completed_unload_results[plugin_id] = (
                    load_gen,
                    {
                        "unloaded": True,
                        "plugin_id": plugin_id,
                        "pool_id": self.pool_id,
                        "lingering_threads": lingering,
                        "unclean_tasks_count": unclean_provisional,
                        "clean": False,
                        "unload_ms": 0.0,
                    },
                )

        for pkg_key in package_keys:
            self._reserved_package_keys[pkg_key] = plugin_id
        try:
            with _tenant_execution_scope(
                plugin_id,
                service_name,
                cold_start=True,
                watcher_gen=watcher_gen,
            ):
                _prepare_child_current_plugin_import_root(config_path, tenant_logger)
                module_path, class_name = entry_point.split(":", 1)
                import_started = time.perf_counter()
                prev_owner = self._active_sync_owner
                self._active_sync_owner = (plugin_id, "import", import_started, True)
                try:
                    mod = _import_plugin_module(
                        module_path,
                        config_path,
                        tenant_logger,
                        source_only=False,
                    )
                finally:
                    self._active_sync_owner = prev_owner
                import_ms = (time.perf_counter() - import_started) * 1000.0
                if import_ms >= self.soft_lag_ms:
                    self._record_sync_block(plugin_id, "import", import_ms, cold_start=True)
                cls = getattr(mod, class_name)

                if isinstance(cls, type) and issubclass(cls, PluginRouter):
                    raise TypeError(
                        f"Plugin '{plugin_id}' entry is a PluginRouter, not a NekoPluginBase."
                    )

                ctx = PluginContext(
                    plugin_id=plugin_id,
                    logger=tenant_logger,
                    config_path=config_path,
                    status_queue=status_sender,
                    message_queue=message_sender,
                    _plugin_comm_queue=comm_sender,
                    _image_transport=child_transport,
                    _entry_map=None,
                    _instance=None,
                    _model_gateway_base_url=str(model_gateway_options.get("base_url") or ""),
                    _model_gateway_token=str(model_gateway_options.get("token") or ""),
                    _service_enabled=bool(service_options.get("enabled", False)),
                    _service_websocket=bool(service_options.get("websocket", False)),
                    _service_token=str(service_options.get("token") or ""),
                    _service_host_base_url=str(service_options.get("host_base_url") or ""),
                    _service_public_path=str(service_options.get("public_path") or ""),
                    _service_permission_checks_disabled=bool(
                        service_options.get("permission_checks_disabled", False)
                    ),
                )
                model_gateway_options.clear()
                service_options.clear()
                ctx._permissions = launch_permissions
                ctx._downlink_ready = threading.Event()
                setattr(ctx, "_shared_watcher_gen", watcher_gen)

                effective_cfg = copy.deepcopy(dict(initial_config))
                ctx._apply_config_snapshot(
                    effective_cfg,
                    config_rev=rev,
                    allow_equal_rev=True,
                    notify=False,
                )

                init_started = time.perf_counter()
                prev_owner = self._active_sync_owner
                self._active_sync_owner = (plugin_id, "init", init_started, True)
                try:
                    instance = cls(ctx)
                finally:
                    self._active_sync_owner = prev_owner
                init_ms = (time.perf_counter() - init_started) * 1000.0
                if init_ms >= self.soft_lag_ms:
                    self._record_sync_block(plugin_id, "init", init_ms, cold_start=True)

                freezable_keys = list(getattr(instance, "__freezable__", []) or [])
                try:
                    persist_mode = _resolve_persist_mode(instance, effective_cfg, plugin_id, tenant_logger)
                except Exception:
                    persist_mode = "off"

                ctx._restored_from_freeze = False
                if freezable_keys:
                    state_persistence = getattr(instance, "_state_persistence", None) or getattr(
                        instance, "_freeze_checkpoint", None
                    )
                    if state_persistence is not None:
                        try:
                            has_saved = await state_persistence.has_saved_state()
                            if callable(getattr(has_saved, "is_ok", None)):
                                has_saved = has_saved.value if has_saved.is_ok() else False
                            if bool(has_saved):
                                loaded = await state_persistence.load(instance)
                                if callable(getattr(loaded, "is_ok", None)):
                                    loaded = loaded.value if loaded.is_ok() else False
                                if bool(loaded):
                                    cleared = await state_persistence.clear()
                                    if callable(getattr(cleared, "is_ok", None)):
                                        cleared = cleared.value if cleared.is_ok() else False
                                    if bool(cleared):
                                        ctx._restored_from_freeze = True
                        except Exception as exc:
                            tenant_logger.warning("[SharedWorker] Failed to restore saved state: {}", exc)

                entry_map: dict[str, Any] = {}
                entry_meta_map: dict[str, Any] = {}
                events_by_type: dict[str, dict[str, Any]] = {}
                ui_context_map: dict[str, Any] = {}

                initial_maps_generation = getattr(instance, "_components_generation", None)
                init_map, init_meta, init_events = _initial_entry_tables(instance, tenant_logger)
                entry_map.update(init_map)
                entry_meta_map.update(init_meta)
                events_by_type.update(init_events)
                ctx._entry_map = entry_map
                ctx._instance = instance

                def _rebuild_entry_map() -> None:
                    new_entries, new_metadata, new_events = _collect_entry_tables(instance)
                    entry_map.clear()
                    entry_map.update(new_entries)
                    entry_meta_map.clear()
                    entry_meta_map.update(new_metadata)
                    events_by_type.clear()
                    events_by_type.update(new_events)
                    ctx._entry_map = entry_map

                def _should_persist(method: Any) -> bool:
                    if not freezable_keys or persist_mode == "off":
                        return False
                    method_persist = getattr(method, PERSIST_ATTR, None)
                    if method_persist is not None:
                        return bool(method_persist)
                    return persist_mode == "auto"

                async def _save_plugin_state(reason: str) -> None:
                    await _persist_plugin_state(instance, freezable_keys, reason, log=tenant_logger)

                executor = EntryExecutor(
                    plugin_id=plugin_id,
                    context=ctx,
                    instance=instance,
                    entries=entry_map,
                    metadata=entry_meta_map,
                    events=events_by_type,
                    default_timeout=get_plugin_trigger_timeout(),
                    refresh=_rebuild_entry_map,
                    should_persist=_should_persist,
                    persist=_save_plugin_state,
                    logger=tenant_logger,
                    maps_generation=initial_maps_generation,
                    manifest_entry_ids=startup_options.get("manifest_entry_ids"),
                )

                tenant = _SharedPluginTenant(
                    plugin_id=plugin_id,
                    service_name=service_name,
                    entry_point=entry_point,
                    config_path=config_path,
                    logger=tenant_logger,
                    ctx=ctx,
                    instance=instance,
                    child_transport=child_transport,
                    res_sender=res_sender,
                    status_sender=status_sender,
                    message_sender=message_sender,
                    comm_sender=comm_sender,
                    entry_map=entry_map,
                    entry_meta_map=entry_meta_map,
                    events_by_type=events_by_type,
                    ui_context_map=ui_context_map,
                    freezable_keys=freezable_keys,
                    persist_mode=persist_mode,
                    executor=executor,
                    load_gen=load_gen,
                    watcher_gen=watcher_gen,
                    auditor=auditor,
                )
                self._rebuild_ui_context_map(tenant)
                if _load_is_cancelled():
                    raise asyncio.CancelledError("LOAD_PLUGIN cancelled before activation")
                self._clear_provisional_tracking(plugin_id, load_gen)
                for bg_task in list(provisional_tasks):
                    tenant.bg_tasks.add(bg_task)
                self.tenants[plugin_id] = tenant

            # Launch lifecycle.startup / unfreeze + command loop asynchronously so
            # LOAD_PLUGIN returns right after import/init without holding pool locks
            # or blocking roommate loads when a plugin has a slow startup hook.
            tenant.startup_task = self._create_internal_task(
                self._run_tenant_startup_and_loops(
                    tenant,
                    load_gen=load_gen,
                    startup_failure_policy=startup_failure_policy,
                    startup_config_fingerprint=startup_config_fingerprint,
                ),
                name=f"shared-tenant-startup:{plugin_id}",
            )
            return {
                "success": True,
                "data": {
                    "plugin_id": plugin_id,
                    "pool_id": self.pool_id,
                    "pid": os.getpid(),
                    "startup_async": True,
                },
            }
        except asyncio.CancelledError:
            tenant_logger.info("[SharedWorker] LOAD_PLUGIN cancelled for '{}' (gen={})", plugin_id, load_gen)
            if self._cold_start_gens.get(plugin_id) == load_gen:
                self._cold_start_gens.pop(plugin_id, None)
            existing = self.tenants.get(plugin_id)
            if existing is not None:
                await self._cleanup_tenant(existing, run_shutdown_hook=False, timeout=2.0)
            else:
                await _cleanup_failed_load()
            return {"success": False, "error": f"LOAD_PLUGIN cancelled for '{plugin_id}'"}
        except Exception as exc:
            tenant_logger.exception("[SharedWorker] Failed to load plugin '{}'", plugin_id)
            if self._cold_start_gens.get(plugin_id) == load_gen:
                self._cold_start_gens.pop(plugin_id, None)
            try:
                res_sender.put(
                    {
                        "req_id": STARTUP_RESULT_REQ_ID,
                        "success": False,
                        "data": {"status": "failed", "startup_error": str(exc)},
                        "error": str(exc),
                    },
                    timeout=5.0,
                )
            except Exception:
                # Best-effort failure report; host still observes LOAD_PLUGIN error reply.
                pass
            existing = self.tenants.get(plugin_id)
            if existing is not None:
                await self._cleanup_tenant(existing, run_shutdown_hook=False, timeout=2.0)
            else:
                await _cleanup_failed_load()
            return {"success": False, "error": str(exc)}
        finally:
            self._clear_provisional_tracking(plugin_id, load_gen)
            cur_entry = self._loading_tasks.get(plugin_id)
            if cur_entry is not None and cur_entry[0] == load_gen:
                self._loading_tasks.pop(plugin_id, None)

    async def _run_tenant_startup_and_loops(
        self,
        tenant: _SharedPluginTenant,
        *,
        load_gen: int,
        startup_failure_policy: str,
        startup_config_fingerprint: str | None,
    ) -> None:
        plugin_id = tenant.plugin_id
        ctx = tenant.ctx
        tenant_logger = tenant.logger
        events_by_type = tenant.events_by_type

        def _cancelled() -> bool:
            return (
                self._shutdown_requested
                or self._cancelled_load_gens.get(plugin_id, 0) >= load_gen
                or tenant.unloading
                or self.tenants.get(plugin_id) is not tenant
            )

        startup_error: str | None = None
        try:
            with _tenant_execution_scope(
                plugin_id,
                tenant.service_name,
                cold_start=True,
                watcher_gen=tenant.watcher_gen or None,
            ):
                lifecycle_events = events_by_type.get("lifecycle", {})
                startup_fn = lifecycle_events.get("startup")
                if startup_fn is not None:
                    try:
                        with ctx._handler_scope("lifecycle.startup"):
                            sync_started = time.perf_counter()
                            prev_owner = self._active_sync_owner
                            self._active_sync_owner = (plugin_id, "lifecycle.startup", sync_started, True)
                            try:
                                res = startup_fn()
                            finally:
                                self._active_sync_owner = prev_owner
                            elapsed_ms = (time.perf_counter() - sync_started) * 1000.0
                            if elapsed_ms >= self.soft_lag_ms:
                                self._record_sync_block(plugin_id, "lifecycle.startup", elapsed_ms, cold_start=True)
                            if inspect.isawaitable(res):
                                await self._run_tenant_with_downlink(
                                    tenant,
                                    res,
                                    handler_name="lifecycle.startup",
                                    cold_start=True,
                                )
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        startup_error = f"Error in lifecycle.startup: {exc}"
                        tenant_logger.exception(startup_error)

                if _cancelled():
                    return

                unfreeze_fn = lifecycle_events.get("unfreeze")
                if unfreeze_fn is not None and getattr(ctx, "_restored_from_freeze", False):
                    try:
                        with ctx._handler_scope("lifecycle.unfreeze"):
                            sync_started = time.perf_counter()
                            prev_owner = self._active_sync_owner
                            self._active_sync_owner = (plugin_id, "lifecycle.unfreeze", sync_started, True)
                            try:
                                res = unfreeze_fn()
                            finally:
                                self._active_sync_owner = prev_owner
                            if inspect.isawaitable(res):
                                await self._run_tenant_with_downlink(
                                    tenant,
                                    res,
                                    handler_name="lifecycle.unfreeze",
                                    cold_start=True,
                                )
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        tenant_logger.exception("Error in lifecycle.unfreeze: {}", exc)

            if _cancelled():
                return

            # Send startup result outside tenant execution scope so the internal control
            # put() is governed by startup_send_lock rather than plugin executor job tracking.
            await asyncio.to_thread(
                self._send_tenant_startup_result,
                tenant,
                load_gen=load_gen,
                startup_error=startup_error,
                startup_config_fingerprint=startup_config_fingerprint,
            )

            if _cancelled():
                return

            if startup_error is not None and startup_failure_policy == "fail":
                await self._cleanup_tenant(tenant, run_shutdown_hook=False, timeout=2.0)
                return

            if _cancelled():
                return

            # Cold-start phase has completed: spawned background tasks now switch
            # dynamically to runtime blocking thresholds on their very next step.
            if self._cold_start_gens.get(plugin_id) == load_gen:
                self._cold_start_gens.pop(plugin_id, None)

            self._start_tenant_background_events(tenant)
            tenant.command_loop_task = self._create_internal_task(
                self._tenant_command_loop(tenant),
                name=f"shared-tenant-loop:{plugin_id}",
            )
        except asyncio.CancelledError:
            if self._cold_start_gens.get(plugin_id) == load_gen:
                self._cold_start_gens.pop(plugin_id, None)
            tenant_logger.info("[SharedWorker] Startup task cancelled for '{}' (gen={})", plugin_id, load_gen)
            return
        except Exception as exc:
            if self._cold_start_gens.get(plugin_id) == load_gen:
                self._cold_start_gens.pop(plugin_id, None)
            tenant_logger.exception("[SharedWorker] Unexpected startup failure for '{}'", plugin_id)
            if not _cancelled():
                await asyncio.to_thread(
                    self._send_tenant_startup_result,
                    tenant,
                    load_gen=load_gen,
                    startup_error=f"Startup failed: {exc}",
                    startup_config_fingerprint=startup_config_fingerprint,
                )
                if startup_failure_policy == "fail":
                    await self._cleanup_tenant(tenant, run_shutdown_hook=False, timeout=2.0)

    def _start_tenant_background_events(self, tenant: _SharedPluginTenant) -> None:
        timer_events = tenant.events_by_type.get("timer", {})
        for eid, fn in timer_events.items():
            meta = getattr(fn, EVENT_META_ATTR, None)
            if not meta or not getattr(meta, "auto_start", False):
                continue
            mode = getattr(meta, "extra", {}).get("mode")
            if mode == "interval":
                seconds = getattr(meta, "extra", {}).get("seconds", 0)
                if seconds and seconds > 0:
                    task = self._create_internal_task(
                        self._run_tenant_timer_interval(tenant, fn, float(seconds), eid),
                        name=f"shared-timer:{tenant.plugin_id}:{eid}",
                    )
                    tenant.timer_tasks.append(task)

        for event_type, events in tenant.events_by_type.items():
            if event_type in ("plugin_entry", "lifecycle", "message", "timer"):
                continue
            for eid, fn in events.items():
                meta = getattr(fn, EVENT_META_ATTR, None)
                if not meta or not getattr(meta, "auto_start", False):
                    continue
                if getattr(meta, "extra", {}).get("trigger_method", "auto") == "auto":
                    task = self._create_internal_task(
                        self._run_tenant_custom_auto(tenant, fn, eid, event_type),
                        name=f"shared-custom-auto:{tenant.plugin_id}:{event_type}:{eid}",
                    )
                    tenant.timer_tasks.append(task)

    async def _run_tenant_timer_interval(
        self,
        tenant: _SharedPluginTenant,
        fn: Any,
        interval_seconds: float,
        fn_name: str,
    ) -> None:
        while not tenant.stop_requested and not self._shutdown_requested:
            try:
                with _tenant_execution_scope(tenant.plugin_id, tenant.service_name):
                    with tenant.ctx._handler_scope(f"timer.{fn_name}"):
                        started = time.perf_counter()
                        prev_owner = self._active_sync_owner
                        self._active_sync_owner = (tenant.plugin_id, f"timer.{fn_name}", started, False)
                        try:
                            res = fn()
                        finally:
                            self._active_sync_owner = prev_owner
                        if inspect.isawaitable(res):
                            await _drive_timed_coro(
                                res,
                                tenant.plugin_id,
                                tenant.service_name,
                                f"timer.{fn_name}",
                                self,
                            )
                        else:
                            elapsed_ms = (time.perf_counter() - started) * 1000.0
                            if elapsed_ms >= self.soft_lag_ms:
                                self._record_sync_block(tenant.plugin_id, f"timer.{fn_name}", elapsed_ms)
            except asyncio.CancelledError:
                break
            except Exception:
                tenant.logger.exception("Timer '{}' failed", fn_name)
            try:
                await asyncio.sleep(interval_seconds)
            except asyncio.CancelledError:
                break

    async def _run_tenant_custom_auto(
        self,
        tenant: _SharedPluginTenant,
        fn: Any,
        fn_name: str,
        event_type: str,
    ) -> None:
        try:
            with _tenant_execution_scope(tenant.plugin_id, tenant.service_name):
                with tenant.ctx._handler_scope(f"{event_type}.{fn_name}"):
                    started = time.perf_counter()
                    prev_owner = self._active_sync_owner
                    self._active_sync_owner = (tenant.plugin_id, f"{event_type}.{fn_name}", started, False)
                    try:
                        res = fn()
                    finally:
                        self._active_sync_owner = prev_owner
                    if inspect.isawaitable(res):
                        await _drive_timed_coro(
                            res,
                            tenant.plugin_id,
                            tenant.service_name,
                            f"{event_type}.{fn_name}",
                            self,
                        )
        except asyncio.CancelledError:
            return
        except Exception:
            tenant.logger.exception("Custom event '{}' (type: {}) failed", fn_name, event_type)

    # ── UI context & entry helpers ──────────────────────────────────

    @staticmethod
    def _get_meta_attr(member: Any, attr_name: str) -> dict[str, Any] | None:
        candidates: list[Any] = [member]
        if hasattr(member, "__func__"):
            candidates.append(member.__func__)
        current = getattr(member, "__wrapped__", None)
        seen: set[int] = set()
        while current is not None and id(current) not in seen:
            seen.add(id(current))
            candidates.append(current)
            if hasattr(current, "__func__"):
                candidates.append(current.__func__)
            current = getattr(current, "__wrapped__", None)
        for candidate in candidates:
            meta = getattr(candidate, attr_name, None)
            if isinstance(meta, dict):
                return dict(meta)
        return None

    def _rebuild_ui_context_map(self, tenant: _SharedPluginTenant) -> None:
        tenant.ui_context_map.clear()
        for _name, member in _iter_plugin_methods(tenant.instance):
            meta = self._get_meta_attr(member, UI_CONTEXT_META_ATTR)
            if not meta:
                continue
            context_id = str(meta.get("id") or "main").strip() or "main"
            tenant.ui_context_map[context_id] = member

    def _collect_ui_actions(self, tenant: _SharedPluginTenant) -> list[dict[str, Any]]:
        actions: list[dict[str, Any]] = []
        for entry_id, handler in tenant.entry_map.items():
            try:
                entry_meta = tenant.entry_meta_map.get(entry_id)
                if (getattr(entry_meta, "event_type", None) or "plugin_entry") != "plugin_entry":
                    continue
                ui_meta = self._get_meta_attr(handler, UI_ACTION_META_ATTR)
                if not ui_meta:
                    continue
                action_id = str(ui_meta.get("id") or entry_id)
                raw_schema = getattr(entry_meta, "input_schema", None)
                actions.append(
                    {
                        "id": action_id,
                        "entry_id": entry_id,
                        "label": ui_meta.get("label") or getattr(entry_meta, "name", entry_id),
                        "description": getattr(entry_meta, "description", ""),
                        "input_schema": dict(raw_schema) if isinstance(raw_schema, dict) else {},
                        "icon": ui_meta.get("icon"),
                        "tone": ui_meta.get("tone") or "default",
                        "group": ui_meta.get("group"),
                        "order": int(ui_meta.get("order") or 0),
                        "confirm": ui_meta.get("confirm") or False,
                        "refresh_context": bool(ui_meta.get("refresh_context", True)),
                    }
                )
            except Exception:
                tenant.logger.exception("Skipping malformed UI action metadata for entry '{}'", entry_id)
        actions.sort(
            key=lambda item: (
                str(item.get("group") or ""),
                int(item.get("order") or 0),
                str(item.get("label") or item.get("id")),
            )
        )
        return json.loads(
            json.dumps(
                sanitize_json_value(normalize_structured_data(actions)),
                default=str,
                ensure_ascii=False,
                allow_nan=False,
            )
        )

    @staticmethod
    def _serialize_ui_context_result(result: Any) -> dict[str, Any]:
        schema: dict[str, Any] | None = None
        if callable(getattr(result, "model_dump", None)):
            data = normalize_structured_data(result)
            schema = model_schema_from_type(type(result))
        elif isinstance(result, (dict, list)):
            data = normalize_structured_data(result)
        else:
            data = {"value": normalize_structured_data(result)}
        data = json.loads(
            json.dumps(sanitize_json_value(data), default=str, ensure_ascii=False, allow_nan=False)
        )
        if schema is not None:
            schema = json.loads(
                json.dumps(sanitize_json_value(schema), default=str, ensure_ascii=False, allow_nan=False)
            )
        return {"state": data, "state_schema": schema}

    @contextmanager
    def _sync_owner_scope(
        self,
        plugin_id: str,
        handler: str,
        *,
        cold_start: bool = False,
        record_block: bool = True,
    ) -> Iterator[None]:
        """Attribute a synchronous plugin callback to ``plugin_id`` for stall & lag watchdogs."""
        started = time.perf_counter()
        prev_owner = self._active_sync_owner
        self._active_sync_owner = (plugin_id, handler, started, cold_start)
        try:
            yield
        finally:
            self._active_sync_owner = prev_owner
            if record_block:
                elapsed_ms = (time.perf_counter() - started) * 1000.0
                if elapsed_ms >= self.soft_lag_ms:
                    self._record_sync_block(plugin_id, handler, elapsed_ms, cold_start=cold_start)

    async def _handle_tenant_entry(self, tenant: _SharedPluginTenant, msg: dict[str, Any]) -> None:
        entry_label = str(msg.get("event_id") or msg.get("entry_id") or "entry")
        with _tenant_execution_scope(tenant.plugin_id, tenant.service_name):
            with call_chain_scope(tenant.plugin_id, msg.get("_call_chain")):
                ret = await _drive_timed_coro(
                    execute_entry_command(tenant.executor, msg),
                    tenant.plugin_id,
                    tenant.service_name,
                    f"entry.{entry_label}",
                    self,
                )
        try:
            await asyncio.to_thread(tenant.res_sender.put, ret, timeout=10.0)
        except Exception:
            tenant.logger.exception("Failed to send response for req_id={}", msg.get("req_id"))

    async def _handle_tenant_ui_context(self, tenant: _SharedPluginTenant, msg: dict[str, Any]) -> None:
        req_id = msg.get("req_id", "unknown")
        context_id = str(msg.get("context_id") or "main")
        ret: dict[str, Any] = {"req_id": req_id, "success": False, "data": None, "error": None}
        actions: list[dict[str, Any]] = []
        context_payload: dict[str, Any] = {"state": {}, "state_schema": None}
        context_error: str | None = None
        try:
            with _tenant_execution_scope(tenant.plugin_id, tenant.service_name):
                actions = self._collect_ui_actions(tenant)
                if context_id == "__chat_card__":
                    ret.update(success=True, data={"state": {}, "actions": actions})
                    return
                provider_budget = _ui_context_provider_budget(msg.get("timeout"))
                deadline = request_deadline(msg, None)
                if deadline is not None:
                    remaining = deadline - time.monotonic()
                    provider_budget = (
                        min(provider_budget, _ui_context_provider_budget(remaining))
                        if remaining >= _UI_CONTEXT_MIN_SENSIBLE_BUDGET
                        else 0.0
                    )
                provider = tenant.ui_context_map.get(context_id)
                if provider is None:
                    try:
                        self._rebuild_ui_context_map(tenant)
                    except Exception:
                        tenant.logger.exception("Failed to rebuild UI context map for '{}'", context_id)
                    provider = tenant.ui_context_map.get(context_id)
                if provider is None:
                    context_error = f"UI context '{context_id}' not found"
                else:
                    try:
                        with self._sync_owner_scope(
                            tenant.plugin_id,
                            f"ui_context.{context_id}",
                        ):
                            result = provider()
                        completed = True
                        if inspect.isawaitable(result):
                            completed, result = await _await_within_budget(
                                _drive_timed_coro(
                                    result,
                                    tenant.plugin_id,
                                    tenant.service_name,
                                    f"ui_context.{context_id}",
                                    self,
                                ),
                                provider_budget,
                            )
                        if completed:
                            context_payload = self._serialize_ui_context_result(result)
                        else:
                            context_error = f"UI context '{context_id}' timed out after {provider_budget}s"
                    except Exception as exc:
                        tenant.logger.exception("Failed to execute UI context '{}'", context_id)
                        context_error = str(exc) or type(exc).__name__
                ret["success"] = True
                ret["data"] = {
                    **context_payload,
                    "actions": actions,
                    "context_error": context_error,
                }
        except Exception as exc:
            reason = str(exc) or type(exc).__name__
            if actions:
                ret["success"] = True
                ret["data"] = {
                    "state": {},
                    "state_schema": None,
                    "actions": actions,
                    "context_error": reason,
                }
            else:
                ret["error"] = reason
        finally:
            try:
                await asyncio.to_thread(tenant.res_sender.put, ret, timeout=10.0)
            except Exception:
                tenant.logger.exception("Failed to send UI context response for req_id={}", req_id)

    async def _tenant_command_loop(self, tenant: _SharedPluginTenant) -> None:
        poll_ms = max(1, min(200, int(get_queue_get_timeout() * 1000)))
        with _tenant_execution_scope(tenant.plugin_id, tenant.service_name):
            on_start = getattr(tenant.instance, "_on_command_loop_start", None)
            if callable(on_start):
                try:
                    with tenant.ctx._handler_scope("lifecycle.command_loop_start"):
                        with self._sync_owner_scope(tenant.plugin_id, "lifecycle.command_loop_start"):
                            res = on_start()
                        if inspect.isawaitable(res):
                            await _drive_timed_coro(
                                res,
                                tenant.plugin_id,
                                tenant.service_name,
                                "lifecycle.command_loop_start",
                                self,
                            )
                except Exception:
                    tenant.logger.exception("[SharedWorker] _on_command_loop_start failed")

            try:
                tenant.ctx._downlink_ready.set()
                notify_receiver_ready(plugin_id=tenant.plugin_id)
            except Exception:
                tenant.logger.exception("[SharedWorker] failed to mark downlink ready")

        try:
            while not tenant.stop_requested and not self._shutdown_requested:
                try:
                    if tenant.pending_downlink:
                        result = tenant.pending_downlink.pop(0)
                    else:
                        result = await tenant.child_transport.recv_downlink(timeout_ms=poll_ms)
                except asyncio.CancelledError:
                    break
                except Exception:
                    if tenant.stop_requested or self._shutdown_requested:
                        break
                    await asyncio.sleep(0.05)
                    continue
                if result is None:
                    continue
                ch, msg = result
                if ch == CH_RESP:
                    if not tenant.ctx._dispatch_rpc_response(msg):
                        tenant.logger.warning("Unknown plugin RPC response type")
                    continue
                if ch != CH_CMD or not isinstance(msg, dict):
                    continue
                msg_type = msg.get("type")
                if not msg_type:
                    continue

                if msg_type == "STOP":
                    tenant.stop_requested = True
                    break

                if msg_type == "CANCEL_RUN":
                    run_id = _resolve_cancel_run_id(msg)
                    task = tenant.run_tasks.get(run_id) if run_id else None
                    if task and not task.done():
                        task.cancel()
                    continue

                if msg_type == "FREEZE":
                    req_id = msg.get("req_id", "unknown")
                    tenant.ctx._image_uploads_blocked = True
                    ret: dict[str, Any] = {"req_id": req_id, "success": False, "data": None, "error": None}
                    try:
                        with _tenant_execution_scope(tenant.plugin_id, tenant.service_name):
                            freeze_fn = tenant.events_by_type.get("lifecycle", {}).get("freeze")
                            if freeze_fn is not None:
                                with tenant.ctx._handler_scope("lifecycle.freeze"):
                                    with self._sync_owner_scope(tenant.plugin_id, "lifecycle.freeze"):
                                        res = freeze_fn()
                                    if inspect.isawaitable(res):
                                        await self._run_tenant_with_downlink(
                                            tenant,
                                            res,
                                            handler_name="lifecycle.freeze",
                                        )
                            if tenant.freezable_keys:
                                await _persist_plugin_state(
                                    tenant.instance,
                                    tenant.freezable_keys,
                                    "freeze",
                                    log=tenant.logger,
                                )
                        ret["success"] = True
                        ret["data"] = {"frozen": True, "freezable_keys": tenant.freezable_keys}
                    except Exception as exc:
                        ret["error"] = str(exc)
                    await asyncio.to_thread(tenant.res_sender.put, ret, timeout=10.0)
                    if ret["success"]:
                        tenant.stop_requested = True
                        break
                    tenant.ctx._image_uploads_blocked = False
                    continue

                if msg_type == "BUS_CHANGE":
                    try:
                        bus_name = str(msg.get("bus") or "")
                        with _tenant_execution_scope(tenant.plugin_id, tenant.service_name):
                            with self._sync_owner_scope(
                                tenant.plugin_id,
                                f"bus_change.{bus_name or 'unknown'}",
                            ):
                                dispatch_bus_change(
                                    sub_id=str(msg.get("sub_id") or ""),
                                    bus=bus_name,
                                    op=str(msg.get("op") or ""),
                                    delta=msg.get("delta") if isinstance(msg.get("delta"), dict) else None,
                                )
                    except Exception as exc:
                        tenant.logger.debug("Failed to dispatch bus change: {}", exc)
                    continue

                if msg_type == PERMISSIONS_UPDATE:
                    try:
                        with _tenant_execution_scope(tenant.plugin_id, tenant.service_name):
                            with tenant.ctx._handler_scope("lifecycle.permissions_update"):
                                with self._sync_owner_scope(tenant.plugin_id, "lifecycle.permissions_update"):
                                    tenant.ctx.permissions.apply(msg)
                    except Exception:
                        tenant.logger.exception("[SharedWorker] failed to apply permission update")
                    continue

                if msg_type == "CONFIG_UPDATE":
                    tenant.ctx._downlink_ready.clear()
                    try:
                        with _tenant_execution_scope(tenant.plugin_id, tenant.service_name):
                            await self._run_tenant_with_downlink(
                                tenant,
                                _handle_config_update_command(
                                    msg=msg,
                                    ctx=tenant.ctx,
                                    events_by_type=tenant.events_by_type,
                                    plugin_id=tenant.plugin_id,
                                    res_sender=tenant.res_sender,
                                    logger=tenant.logger,
                                ),
                                handler_name="lifecycle.config_update",
                            )
                    finally:
                        tenant.ctx._downlink_ready.set()
                    continue

                if msg_type == "TRIGGER_CUSTOM":
                    req_id = str(msg.get("req_id") or uuid.uuid4())
                    task_key = f"custom:{req_id}"
                    task = self._create_internal_task(
                        self._handle_tenant_entry(tenant, msg),
                        name=f"shared-custom:{tenant.plugin_id}:{req_id}",
                    )
                    tenant.run_tasks[task_key] = task
                    task.add_done_callback(
                        lambda _t, key=task_key, t=tenant: t.run_tasks.pop(key, None)
                    )
                    continue

                if msg_type == "UI_CONTEXT":
                    req_id = str(msg.get("req_id") or uuid.uuid4())
                    task_key = f"ui_context:{req_id}"
                    task = self._create_internal_task(
                        self._handle_tenant_ui_context(tenant, msg),
                        name=f"shared-ui-ctx:{tenant.plugin_id}:{req_id}",
                    )
                    tenant.run_tasks[task_key] = task
                    task.add_done_callback(
                        lambda _t, key=task_key, t=tenant: t.run_tasks.pop(key, None)
                    )
                    continue

                if msg_type == "TRIGGER":
                    task_key = _resolve_trigger_task_key(msg)
                    task = self._create_internal_task(
                        self._handle_tenant_entry(tenant, msg),
                        name=f"shared-trigger:{tenant.plugin_id}:{task_key}",
                    )
                    tenant.run_tasks[task_key] = task
                    task.add_done_callback(
                        lambda _t, key=task_key, t=tenant: (
                            t.run_tasks.pop(key, None) if t.run_tasks.get(key) is _t else None
                        )
                    )
                    continue
        finally:
            if (
                not self._shutdown_requested
                and not tenant.unloading
                and not tenant.cleanup_done
                and tenant.plugin_id in self.tenants
                and tenant.plugin_id not in self._unloading_tasks
            ):
                # Self-initiated STOP or FREEZE exit: track cleanup task so a
                # concurrent UNLOAD_PLUGIN waits for shutdown hooks to finish.
                self._start_cleanup_task(tenant, run_shutdown_hook=True, timeout=5.0)

    def _start_cleanup_task(
        self,
        tenant: _SharedPluginTenant,
        *,
        run_shutdown_hook: bool,
        timeout: float,
    ) -> asyncio.Task[dict[str, Any]]:
        existing = self._unloading_tasks.get(tenant.plugin_id)
        if existing is not None and not existing.done():
            return existing
        tenant.unloading = True
        tenant.startup_send_cancelled = True
        tenant.stop_requested = True

        async def _runner() -> dict[str, Any]:
            try:
                return await self._cleanup_tenant_impl(
                    tenant,
                    run_shutdown_hook=run_shutdown_hook,
                    timeout=timeout,
                )
            finally:
                cur = self._unloading_tasks.get(tenant.plugin_id)
                if cur is task:
                    self._unloading_tasks.pop(tenant.plugin_id, None)

        task: asyncio.Task[dict[str, Any]] = self._create_internal_task(
            _runner(),
            name=f"shared-cleanup:{tenant.plugin_id}",
        )
        self._unloading_tasks[tenant.plugin_id] = task
        return task

    async def _cleanup_tenant(
        self,
        tenant: _SharedPluginTenant,
        *,
        run_shutdown_hook: bool,
        timeout: float,
    ) -> dict[str, Any]:
        task = self._start_cleanup_task(
            tenant,
            run_shutdown_hook=run_shutdown_hook,
            timeout=timeout,
        )
        return await asyncio.shield(task)

    async def _cleanup_tenant_impl(
        self,
        tenant: _SharedPluginTenant,
        *,
        run_shutdown_hook: bool,
        timeout: float,
    ) -> dict[str, Any]:
        if tenant.cleanup_done and tenant.last_cleanup_result is not None:
            return dict(tenant.last_cleanup_result)
        started = time.perf_counter()
        deadline = time.monotonic() + max(0.5, float(timeout))
        tenant.unloading = True
        tenant.startup_send_cancelled = True
        tenant.stop_requested = True
        if self.tenants.get(tenant.plugin_id) is tenant:
            self.tenants.pop(tenant.plugin_id, None)
        if self._cold_start_gens.get(tenant.plugin_id) == tenant.load_gen:
            self._cold_start_gens.pop(tenant.plugin_id, None)

        unclean_tasks_count = 0
        # Keep provisional task registration active across Phase 1 cancellation,
        # lifecycle.shutdown execution, and shutdown-hook cancellation so child
        # tasks spawned in finally/CancelledError blocks cannot escape cleanup.
        phase1_bg_tasks: weakref.WeakSet[asyncio.Task[Any]] = weakref.WeakSet()
        self._provisional_bg_tasks[tenant.plugin_id] = (tenant.load_gen, phase1_bg_tasks)
        self._provisional_service_names[tenant.plugin_id] = (tenant.load_gen, tenant.service_name)
        watcher_gen_fence = tenant.watcher_gen if tenant.watcher_gen > 0 else None

        try:
            # Non-blocking fast path: if no startup put() currently holds startup_send_lock,
            # mark cancelled immediately without touching the shared executor (so roommate
            # executor saturation can never falsely flag this tenant unclean).
            fence_budget = max(0.1, min(deadline - time.monotonic(), 2.0))
            if tenant.startup_send_lock.acquire(blocking=False):
                try:
                    tenant.startup_send_cancelled = True
                finally:
                    tenant.startup_send_lock.release()
            else:
                fence_ev = asyncio.Event()
                tenant.startup_send_waiter = (asyncio.get_running_loop(), fence_ev)
                try:
                    if tenant.startup_send_lock.acquire(blocking=False):
                        try:
                            tenant.startup_send_cancelled = True
                        finally:
                            tenant.startup_send_lock.release()
                    else:
                        try:
                            await asyncio.wait_for(fence_ev.wait(), timeout=fence_budget)
                        except TimeoutError:
                            # Re-check non-blockingly in case the sender released the lock
                            # right before the wake-up callback arrived on this loop.
                            if tenant.startup_send_lock.acquire(blocking=False):
                                tenant.startup_send_lock.release()
                            else:
                                # An in-flight startup put() exceeded the fence budget; flag unload
                                # unclean so the host recycles the tainted worker process.
                                unclean_tasks_count += 1
                finally:
                    tenant.startup_send_waiter = None

            current = asyncio.current_task()
            to_cancel: list[asyncio.Task[Any]] = []
            if (
                tenant.startup_task is not None
                and tenant.startup_task is not current
                and not tenant.startup_task.done()
            ):
                to_cancel.append(tenant.startup_task)
            if (
                tenant.command_loop_task is not None
                and tenant.command_loop_task is not current
                and not tenant.command_loop_task.done()
            ):
                to_cancel.append(tenant.command_loop_task)
            for task in list(tenant.timer_tasks):
                if task is not current and not task.done():
                    to_cancel.append(task)
            for task in list(tenant.run_tasks.values()):
                if task is not current and not task.done():
                    to_cancel.append(task)
            for task in list(tenant.bg_tasks):
                if task is not current and not task.done():
                    to_cancel.append(task)

            phase1_deadline = time.monotonic() + max(0.1, min(deadline - time.monotonic(), 5.0))
            unclean_tasks_count += await self._cancel_and_drain_tasks(
                to_cancel,
                tracked_set=phase1_bg_tasks,
                deadline=phase1_deadline,
            )
            tenant.timer_tasks.clear()
            tenant.run_tasks.clear()

            shutdown_fn = (
                tenant.events_by_type.get("lifecycle", {}).get("shutdown")
                if run_shutdown_hook
                else None
            )
            if shutdown_fn is not None:
                unregister_plugin_watchers(tenant.plugin_id)
                shutdown_bg_tasks: weakref.WeakSet[asyncio.Task[Any]] = weakref.WeakSet()
                self._provisional_bg_tasks[tenant.plugin_id] = (tenant.load_gen, shutdown_bg_tasks)
                try:
                    with _tenant_execution_scope(
                        tenant.plugin_id,
                        tenant.service_name,
                        watcher_gen=watcher_gen_fence,
                    ):
                        with tenant.ctx._handler_scope("lifecycle.shutdown"):
                            sync_started = time.perf_counter()
                            prev_owner = self._active_sync_owner
                            self._active_sync_owner = (tenant.plugin_id, "lifecycle.shutdown", sync_started, False)
                            try:
                                res = shutdown_fn()
                            finally:
                                self._active_sync_owner = prev_owner
                            if inspect.isawaitable(res):
                                sd_task = self._create_internal_task(
                                    self._run_tenant_with_downlink(
                                        tenant,
                                        res,
                                        handler_name="lifecycle.shutdown",
                                    ),
                                    name=f"shared-shutdown-hook:{tenant.plugin_id}",
                                )
                                sd_budget = max(0.1, deadline - time.monotonic())
                                _sd_done, sd_pending = await asyncio.wait({sd_task}, timeout=sd_budget)
                                if sd_pending:
                                    sd_task.cancel()
                                    _sd_done2, sd_pending2 = await asyncio.wait({sd_task}, timeout=0.1)
                                    if sd_pending2:
                                        unclean_tasks_count += 1
                                        tenant.logger.warning(
                                            "lifecycle.shutdown for '{}' exceeded unload deadline",
                                            tenant.plugin_id,
                                        )
                                else:
                                    try:
                                        sd_task.result()
                                    except asyncio.CancelledError:
                                        pass
                except Exception as exc:
                    tenant.logger.exception("Error in lifecycle.shutdown: {}", exc)
                finally:
                    # Keep provisional tracking registered while draining shutdown-hook
                    # child tasks so tasks spawned in cancellation finally-blocks are caught.
                    hook_deadline = time.monotonic() + max(0.1, min(deadline - time.monotonic(), 2.0))
                    unclean_tasks_count += await self._cancel_and_drain_tasks(
                        [],
                        tracked_set=shutdown_bg_tasks,
                        deadline=hook_deadline,
                    )
                    # Sweep and fence bus watchers for this load generation so delayed
                    # asyncio.to_thread(watcher.start) calls cannot register post-teardown.
                    unregister_plugin_watchers(tenant.plugin_id, generation=watcher_gen_fence)
            else:
                unregister_plugin_watchers(tenant.plugin_id, generation=watcher_gen_fence)
        finally:
            self._clear_provisional_tracking(tenant.plugin_id, tenant.load_gen)

        # Wait within remaining unload budget for any synchronous jobs running on the
        # shared thread-pool executor (asyncio.to_thread / run_in_executor) BEFORE
        # tearing down the tenant context and auditor.
        lingering_exec_jobs: list[str] = []
        if self._shared_executor is not None:
            exec_budget = max(0.05, min(deadline - time.monotonic(), 1.0))
            lingering_exec_jobs = await self._shared_executor.wait_and_list_lingering_jobs(
                tenant.plugin_id,
                timeout=exec_budget,
            )

        # Ensure per-tenant model clients close before tearing down context/transport.
        models = getattr(tenant.ctx, "_models", None)
        if models is not None:
            aclose = getattr(models, "aclose", None)
            if callable(aclose):
                try:
                    await aclose()
                except Exception:
                    pass

        try:
            tenant.ctx.close()
        except Exception:
            pass

        # Flush and stop only this tenant's auditor instance BEFORE closing its
        # message transport so queued audit records reach the host without risking
        # removal of a replacement instance's auditor.
        self.multi_auditor.unregister(
            tenant.plugin_id,
            timeout=1.0,
            expected_auditor=tenant.auditor,
        )
        try:
            tenant.child_transport.close()
        except Exception:
            pass
        close_tenant_plugin_logging(tenant.plugin_id)
        if watcher_gen_fence is not None and self._active_watcher_gens.get(tenant.plugin_id) == watcher_gen_fence:
            self._active_watcher_gens.pop(tenant.plugin_id, None)

        # Allow briefly-exiting daemon threads / executor jobs a short grace period before flagging zombies.
        lingering = self.multi_auditor.live_threads_for_plugin(tenant.plugin_id)
        if self._shared_executor is not None and lingering_exec_jobs:
            lingering_exec_jobs = await self._shared_executor.wait_and_list_lingering_jobs(
                tenant.plugin_id,
                timeout=0.0,
            )
        if lingering or lingering_exec_jobs:
            await asyncio.sleep(_LINGERING_THREAD_GRACE_SECONDS)
            lingering = self.multi_auditor.live_threads_for_plugin(tenant.plugin_id)
            if self._shared_executor is not None:
                lingering_exec_jobs = await self._shared_executor.wait_and_list_lingering_jobs(
                    tenant.plugin_id,
                    timeout=0.0,
                )
        lingering = sorted(set(lingering) | set(lingering_exec_jobs))
        is_clean = len(lingering) == 0 and unclean_tasks_count == 0
        # Only release reserved package prefixes and evict sys.modules once the
        # departing tenant is confirmed to have no lingering work; if still unclean,
        # keep the reservation until the host recycles this tainted worker so any
        # colliding tenant falls back to a dedicated host instead of overlapping.
        if is_clean:
            for pkg_key in [k for k, owner in self._reserved_package_keys.items() if owner == tenant.plugin_id]:
                self._reserved_package_keys.pop(pkg_key, None)
            _evict_tenant_modules(
                tenant.plugin_id,
                entry_point=tenant.entry_point,
                config_path=tenant.config_path,
                skip_package_keys=frozenset(self._reserved_package_keys),
            )

        unload_ms = round((time.perf_counter() - started) * 1000.0, 2)
        result = {
            "unloaded": True,
            "plugin_id": tenant.plugin_id,
            "pool_id": self.pool_id,
            "lingering_threads": lingering,
            "unclean_tasks_count": unclean_tasks_count,
            "clean": is_clean,
            "unload_ms": unload_ms,
        }
        tenant.cleanup_done = True
        tenant.last_cleanup_result = dict(result)
        self._completed_unload_results[tenant.plugin_id] = (tenant.load_gen, dict(result))
        return result

    async def _handle_unload_plugin(self, msg: dict[str, Any]) -> dict[str, Any]:
        plugin_id = str(msg.get("plugin_id") or "").strip()
        timeout = float(msg.get("timeout") or 5.0)
        deadline = time.monotonic() + max(0.5, timeout)

        # Immediately fence any active tenant startup sender before cancelling tasks.
        active_tenant = self.tenants.get(plugin_id)
        if active_tenant is not None:
            active_tenant.unloading = True
            active_tenant.startup_send_cancelled = True
            active_tenant.stop_requested = True

        # Cancel and fence any in-flight LOAD_PLUGIN or async startup task first.
        loading = self._loading_tasks.get(plugin_id)
        if loading is not None:
            gen, load_task = loading
            self._cancelled_load_gens[plugin_id] = max(self._cancelled_load_gens.get(plugin_id, 0), gen)
            if not load_task.done():
                load_task.cancel()
                _ld_done, ld_pending = await asyncio.wait(
                    {load_task},
                    timeout=max(0.2, min(deadline - time.monotonic(), 2.0)),
                )
                if ld_pending:
                    return {
                        "success": True,
                        "data": {
                            "unloaded": False,
                            "plugin_id": plugin_id,
                            "pool_id": self.pool_id,
                            "lingering_threads": self.multi_auditor.live_threads_for_plugin(plugin_id),
                            "unclean_tasks_count": 1,
                            "clean": False,
                            "unload_ms": round(max(0.0, timeout) * 1000.0, 2),
                        },
                    }
        else:
            cur_gen = self._load_gen.get(plugin_id, 0)
            if cur_gen > 0:
                self._cancelled_load_gens[plugin_id] = max(self._cancelled_load_gens.get(plugin_id, 0), cur_gen)

        # If cleanup is already running (e.g. triggered by freeze/self-stop), await its real result.
        existing_cleanup = self._unloading_tasks.get(plugin_id)
        if existing_cleanup is not None:
            wait_budget = max(0.2, deadline - time.monotonic())
            done, _pending = await asyncio.wait({existing_cleanup}, timeout=wait_budget)
            if done:
                data = existing_cleanup.result()
                self._completed_unload_results.pop(plugin_id, None)
                return {"success": True, "data": data}
            return {
                "success": True,
                "data": {
                    "unloaded": False,
                    "plugin_id": plugin_id,
                    "pool_id": self.pool_id,
                    "lingering_threads": self.multi_auditor.live_threads_for_plugin(plugin_id),
                    "unclean_tasks_count": 1,
                    "clean": False,
                    "unload_ms": round(max(0.0, timeout) * 1000.0, 2),
                },
            }

        tenant = self.tenants.get(plugin_id)
        if tenant is None:
            completed = self._completed_unload_results.pop(plugin_id, None)
            if completed is not None:
                _completed_gen, completed_data = completed
                return {"success": True, "data": dict(completed_data)}
            return {
                "success": True,
                "data": {
                    "unloaded": True,
                    "plugin_id": plugin_id,
                    "pool_id": self.pool_id,
                    "lingering_threads": [],
                    "unclean_tasks_count": 0,
                    "clean": True,
                    "unload_ms": 0.0,
                },
            }
        data = await self._cleanup_tenant(
            tenant,
            run_shutdown_hook=True,
            timeout=max(0.2, deadline - time.monotonic()),
        )
        self._completed_unload_results.pop(plugin_id, None)
        return {"success": True, "data": data}

    async def _dispatch_control_command(self, msg: dict[str, Any]) -> None:
        req_id = str(msg.get("req_id") or "unknown")
        cmd_type = str(msg.get("type") or "")
        reply: dict[str, Any]
        try:
            if cmd_type == "LOAD_PLUGIN":
                res = await self._handle_load_plugin(msg)
                reply = {
                    "req_id": req_id,
                    "success": bool(res.get("success", False)),
                    "data": res.get("data"),
                    "error": res.get("error"),
                    "error_code": res.get("error_code"),
                }
            elif cmd_type == "UNLOAD_PLUGIN":
                res = await self._handle_unload_plugin(msg)
                reply = {
                    "req_id": req_id,
                    "success": bool(res.get("success", False)),
                    "data": res.get("data"),
                    "error": res.get("error"),
                    "error_code": res.get("error_code"),
                }
            elif cmd_type == "GET_TELEMETRY":
                reply = {
                    "req_id": req_id,
                    "success": True,
                    "data": self._collect_telemetry(),
                    "error": None,
                }
            elif cmd_type == "SET_WATCHDOG_CONFIG":
                if isinstance(msg.get("soft_lag_ms"), (int, float)):
                    self.soft_lag_ms = max(10.0, float(msg["soft_lag_ms"]))
                if isinstance(msg.get("severe_block_ms"), (int, float)):
                    self.severe_block_ms = max(self.soft_lag_ms, float(msg["severe_block_ms"]))
                if isinstance(msg.get("catastrophic_block_ms"), (int, float)):
                    self.catastrophic_block_ms = max(
                        self.severe_block_ms,
                        float(msg["catastrophic_block_ms"]),
                    )
                reply = {"req_id": req_id, "success": True, "data": {"updated": True}, "error": None}
            else:
                reply = {
                    "req_id": req_id,
                    "success": False,
                    "data": None,
                    "error": f"Unknown worker control command: {cmd_type}",
                }
        except Exception as exc:
            self.logger.exception("[SharedWorker] Control command '{}' failed", cmd_type)
            reply = {"req_id": req_id, "success": False, "data": None, "error": str(exc)}
        try:
            await asyncio.to_thread(self.control_res_sender.put, reply, timeout=10.0)
        except Exception:
            self.logger.exception("[SharedWorker] Failed to send control reply for req_id={}", req_id)

    async def run(self) -> None:
        loop = asyncio.get_running_loop()
        # Install a single loop-level tenant-tracking context-copying executor and register
        # its real Thread identities with the auditor so idle pool threads are never blamed
        # while in-flight tenant executor jobs are still tracked and awaited on unload.
        self.install_shared_executor(loop)
        self.install_task_factory(loop)
        set_tenant_callback_executor(self._run_tenant_watcher_callback)
        notify_receiver_ready()
        self._last_loop_heartbeat = time.perf_counter()
        self._stall_stop_event.clear()
        self._stall_monitor_thread = threading.Thread(
            target=self._loop_stall_monitor_worker,
            name="neko-shared-exec-watchdog",
            daemon=True,
        )
        self.multi_auditor.register_host_thread(self._stall_monitor_thread)
        self._stall_monitor_thread.start()
        self._watchdog_task = self._create_internal_task(
            self._watchdog_loop(),
            name=f"shared-watchdog:{self.pool_id}",
        )

        # Signal host that the shared worker event loop is ready to accept LOAD_PLUGIN.
        await asyncio.to_thread(
            self.control_res_sender.put,
            {
                "req_id": WORKER_READY_REQ_ID,
                "success": True,
                "data": {"pool_id": self.pool_id, "pid": os.getpid()},
                "error": None,
            },
            timeout=10.0,
        )

        poll_ms = max(1, min(200, int(get_queue_get_timeout() * 1000)))
        try:
            while not self._shutdown_requested:
                try:
                    if self.stop_event is not None and self.stop_event.is_set():
                        self._shutdown_requested = True
                        break
                except Exception:
                    pass
                try:
                    result = await self.control_transport.recv_downlink(timeout_ms=poll_ms)
                except asyncio.CancelledError:
                    break
                if result is None:
                    continue
                ch, msg = result
                if ch != CH_CMD or not isinstance(msg, dict):
                    continue
                cmd_type = str(msg.get("type") or "")
                if cmd_type == "STOP_WORKER":
                    req_id = str(msg.get("req_id") or "")
                    self._shutdown_requested = True
                    await self._unload_all_tenants(timeout=float(msg.get("timeout") or 5.0))
                    if req_id:
                        try:
                            await asyncio.to_thread(
                                self.control_res_sender.put,
                                {
                                    "req_id": req_id,
                                    "success": True,
                                    "data": {"stopped": True, "pool_id": self.pool_id},
                                    "error": None,
                                },
                                timeout=5.0,
                            )
                        except Exception:
                            pass
                    break
                task = self._create_internal_task(
                    self._dispatch_control_command(msg),
                    name=f"shared-ctrl:{self.pool_id}:{cmd_type}",
                )
                self._control_tasks.add(task)
                task.add_done_callback(self._control_tasks.discard)
        finally:
            set_tenant_callback_executor(None)
            self._shutdown_requested = True
            self._stall_stop_event.set()
            if self._stall_monitor_thread is not None and self._stall_monitor_thread.is_alive():
                await asyncio.to_thread(self._stall_monitor_thread.join, 1.0)
            self._stall_monitor_thread = None
            if self._watchdog_task is not None and not self._watchdog_task.done():
                self._watchdog_task.cancel()
                try:
                    await self._watchdog_task
                except asyncio.CancelledError:
                    pass
            if self._control_tasks:
                for task in list(self._control_tasks):
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*list(self._control_tasks), return_exceptions=True)
                self._control_tasks.clear()
            await self._unload_all_tenants(timeout=3.0)
            if self._unloading_tasks:
                pending_cleanups = [t for t in self._unloading_tasks.values() if not t.done()]
                if pending_cleanups:
                    await asyncio.wait(pending_cleanups, timeout=3.0)
                self._unloading_tasks.clear()
            if self._shared_executor is not None:
                self.multi_auditor.register_shared_executor(None)
                try:
                    self._shared_executor.shutdown(wait=False, cancel_futures=True)
                except Exception:
                    pass
                self._shared_executor = None

    async def _unload_all_tenants(self, *, timeout: float) -> None:
        for tenant in list(self.tenants.values()):
            try:
                await self._cleanup_tenant(tenant, run_shutdown_hook=True, timeout=timeout)
            except Exception:
                self.logger.exception(
                    "[SharedWorker] Error unloading tenant '{}' during worker stop",
                    tenant.plugin_id,
                )


def _shared_worker_process_runner(
    pool_id: str,
    control_downlink_endpoint: str,
    control_uplink_endpoint: str,
    control_uplink_token: str,
    stop_event: Any | None = None,
    worker_options: dict[str, Any] | None = None,
    *,
    control_message_uplink_endpoint: str,
) -> None:
    """Entrypoint executed inside a spawned Shared Extension Host worker subprocess."""
    token = str(control_uplink_token or "").strip()
    if not token:
        raise ValueError("Shared worker requires a control uplink token")

    opts = worker_options if isinstance(worker_options, dict) else {}
    project_root = _find_project_root(Path(__file__).resolve())
    if str(project_root) not in sys.path:
        sys.path.insert(0, str(project_root))

    worker_service = f"SharedWorker_{pool_id}"
    worker_logger, _ = setup_plugin_logging(worker_service, own_root=False, log_level=logging.INFO)
    _prepare_child_plugin_import_roots(worker_logger)

    released_sockets = _inherited_host_sockets_closed()
    if released_sockets:
        worker_logger.info(
            "[SharedWorker:{}] released {} inherited host socket(s)",
            pool_id,
            released_sockets,
        )

    if sys.platform == "win32":
        policy_cls = getattr(asyncio, "WindowsSelectorEventLoopPolicy", None)
        if policy_cls is not None:
            try:
                asyncio.set_event_loop_policy(policy_cls())
            except Exception:
                pass

    sync_ctx = zmq.Context()
    async_ctx = zmq.asyncio.Context()
    control_transport = ChildTransport(
        control_downlink_endpoint,
        control_uplink_endpoint,
        token,
        message_uplink_endpoint=control_message_uplink_endpoint,
        sync_ctx=sync_ctx,
        async_ctx=async_ctx,
    )
    multi_auditor = install_multi(project_root=project_root)
    runtime = _SharedWorkerRuntime(
        pool_id=pool_id,
        control_transport=control_transport,
        sync_ctx=sync_ctx,
        async_ctx=async_ctx,
        multi_auditor=multi_auditor,
        project_root=project_root,
        worker_logger=worker_logger,
        stop_event=stop_event,
        soft_lag_ms=float(opts.get("soft_lag_ms") or 100.0),
        severe_block_ms=float(opts.get("severe_block_ms") or 200.0),
        catastrophic_block_ms=float(opts.get("catastrophic_block_ms") or 1000.0),
    )

    try:
        asyncio.run(runtime.run())
    except (KeyboardInterrupt, SystemExit):
        worker_logger.info("[SharedWorker:{}] interrupted", pool_id)
    except Exception as exc:
        worker_logger.exception("[SharedWorker:{}] crashed", pool_id)
        try:
            control_transport.channel_sender(CH_RES).put(
                {
                    "req_id": WORKER_READY_REQ_ID,
                    "success": False,
                    "data": None,
                    "error": f"Shared worker crashed: {exc}",
                },
                timeout=5.0,
            )
        except Exception:
            pass
        raise
    finally:
        multi_auditor.close(timeout=1.0)
        try:
            control_transport.close()
        except Exception:
            pass
        for ctx_obj in (async_ctx, sync_ctx):
            try:
                ctx_obj.term()
            except Exception:
                pass


__all__ = [
    "WATCHDOG_EVENT_TYPE",
    "WORKER_HEARTBEAT_TYPE",
    "WORKER_READY_REQ_ID",
    "_SharedWorkerRuntime",
    "_shared_worker_process_runner",
]
