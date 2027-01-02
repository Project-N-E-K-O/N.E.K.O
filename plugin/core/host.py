from __future__ import annotations

import asyncio
import copy
import math
import multiprocessing
import os
import socket
import sys
import threading
import time
import uuid
import weakref
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, Iterator, Protocol
from urllib.parse import quote

from config import (
    MAIN_SERVER_PORT,
    MEMORY_SERVER_PORT,
    TOOL_SERVER_PORT,
    USER_PLUGIN_SERVER_PORT,
)
from plugin._types.events import EVENT_META_ATTR  # noqa: F401
from plugin.core.communication import (
    STARTUP_RESULT_REQ_ID,  # noqa: F401
    PluginCommunicationResourceManager,
)
from plugin.core.context import PluginContext  # noqa: F401
from plugin.core.model_gateway_access import model_gateway_access
from plugin.core.service_proxy_registry import plugin_service_registry
from plugin.core.source_imports import ensure_plugins_namespace as _ensure_plugins_namespace  # noqa: F401
from plugin.core.state import state
from plugin.logging_config import logger

if TYPE_CHECKING:
    # Keep server API models out of the child startup import path. The SDK
    # still uses pydantic; health_check constructs this API response on demand.
    from plugin._types.models import HealthCheckResponse

from plugin._types.exceptions import (
    HostFreezingError,
    PluginLifecycleError,
)
from plugin.core.zmq_transport import (
    CH_CMD,  # noqa: F401
    CH_COMM,  # noqa: F401
    CH_MSG,  # noqa: F401
    CH_RES,  # noqa: F401
    CH_RESP,  # noqa: F401
    CH_STS,  # noqa: F401
    ChildTransport,  # noqa: F401
    HostTransport,
    _ThreadSafeWeakSet,
)
from plugin.sdk.shared.core.router import PluginRouter  # noqa: F401
from plugin.settings import (
    PLUGIN_SHUTDOWN_TIMEOUT,
    PLUGIN_TRIGGER_TIMEOUT,
    PROCESS_SHUTDOWN_TIMEOUT,
    PROCESS_TERMINATE_TIMEOUT,
    QUEUE_GET_TIMEOUT,  # noqa: F401
)
from utils import process_creation

_perf_counter = time.perf_counter
_activity_monotonic = time.monotonic


def _resolve_current_storage_layout() -> dict[str, Any]:
    from utils.config_manager import get_config_manager
    from utils.storage_layout import build_storage_layout
    from utils.storage_policy import resolve_policy_anchor_root

    # The launcher has already selected the runtime layout. Reading the default
    # policy again can redirect an isolated or recovering instance's plugins.
    manager = get_config_manager(migrate=False)
    return build_storage_layout(
        selected_root=manager.app_docs_dir,
        anchor_root=manager.anchor_root,
        source="active_runtime",
        policy_anchor_root=resolve_policy_anchor_root(manager),
    )


def _refresh_child_storage_layout_env(logger_obj: Any) -> None:
    try:
        from utils.storage_layout import export_storage_layout_to_env

        layout = _resolve_current_storage_layout()
        export_storage_layout_to_env(layout)
        logger_obj.debug(
            "Plugin child storage layout env refreshed: selected_root={}, anchor_root={}, source={}",
            layout.get("selected_root"),
            layout.get("anchor_root"),
            layout.get("source"),
        )
    except Exception as exc:
        logger_obj.warning(
            "Failed to refresh plugin child storage layout env; plugin data root may use fallback: err_type={}, err={}",
            type(exc).__name__,
            str(exc),
        )


# ============================================================================
# Drop inherited host HTTP sockets after fork.
# ============================================================================

# Where plugins use fork, children inherit the entire
# host descriptor table, including HTTP listeners and every accepted browser connection.
# Children never read them, and TCP disconnects only when the last reference closes;
# closing host copies therefore sends no FIN. Browsers/internal httpx-pool callers retain
# idle keepalives, reuse them, and queue requests in kernel buffers with no reader,
# hanging forever. Plugin-manager pages spin and stop responding, recover after refresh,
# then hang again later.
#
# Identify sockets by local ports served by this process: listeners and accepted connections share
# those ports, while client sockets use ephemeral local ports, naturally restricting matches
# to host HTTP services without harming other sockets.
#
# Drop all four ports because topology determines the parent: source mode forks from
# agent_server, hosting agent/plugin services only; packaged defaults use merged
# topology (launcher_core.runtime._should_use_merged_mode), sharing main/memory/agent/
# plugin in one process. Children also inherit main 48911 and memory 48912 listeners/accepted
# connections; dropping only the other two leaves the main UI blackholed too.
# NEKO_* environment and config globals synchronize before imports in each process via launcher's
# _reload_runtime_config_from_env / _sync_runtime_config_globals, so these are actual
# bound ports. Add future merged HTTP services at this single change point.
#
# Do not enumerate all process listeners: libzmq TCP listeners are also ordinary AF_INET sockets
# in the descriptor table, and ZMQ must remain untouched below.
#
# Never touch ZMQ: zmq.Context.instance() retains descriptor numbers in libzmq accounting after fork.
# Closing/reusing those numbers makes zmq_ctx_term close unrelated fds. Leave AF_UNIX
# untouched too: local IPC users may still own those descriptors.
# Local IPC ownership remains with its original runtime.
#
# Inherited client-direction sockets are outside this change: children may inherit host clients targeting
# these ports, but ephemeral local ports exclude them. They do not hang peers, merely delay closure
# by one keepalive cycle; leave unchanged.
_HOST_HTTP_PORTS = frozenset({
    MAIN_SERVER_PORT,
    MEMORY_SERVER_PORT,
    TOOL_SERVER_PORT,
    USER_PLUGIN_SERVER_PORT,
})
_INET_FAMILIES = frozenset({socket.AF_INET, socket.AF_INET6})

_INHERITED_HOST_SOCKETS_CLOSED = 0


def _iter_open_fds() -> Iterator[int]:
    """Current process file descriptors, excluding standard I/O.

    Fork inheritance applies only where per-process fd directories are enumerable: Linux /proc/self/fd,
    macOS/BSD fdescfs /dev/fd, both process-local numeric listings. Without either,
    enumerate nothing, typically Windows spawn where children re-execute without host descriptors.
    Raw forks can also run this hook on macOS, where /dev/fd is available.
    """
    for directory in ("/proc/self/fd", "/dev/fd"):
        try:
            entries = os.listdir(directory)
        except OSError:
            continue
        for entry in entries:
            try:
                fd = int(entry)
            except ValueError:
                continue
            if fd > 2:
                yield fd
        return


def _is_host_http_socket(fd: int) -> bool:
    """Determine whether fd is a host HTTP listener or one of its accepted connections.

    Caller owns fd; borrow a wrapper and detach so destruction cannot close it again.
    Read wrapper.family: CPython derives it from getsockname() sa_family for fileno-only
    construction (Modules/socketmodule.c sock_initobj), independent of SO_DOMAIN,
    absent from both Windows and Darwin headers.
    """
    try:
        probe = socket.socket(fileno=fd)
    except OSError:
        return False  # Pipes/files/epoll/signalfd are not sockets.
    try:
        # AF_UNIX getsockname() returns path strings or empty for unnamed sockets; check family before
        # extracting ports, with short-circuit and preventing string indexing there.
        return probe.family in _INET_FAMILIES and probe.getsockname()[1] in _HOST_HTTP_PORTS
    except OSError:
        return False
    finally:
        probe.detach()


def _close_inherited_host_sockets() -> None:
    """Drop host HTTP sockets via registered after_in_child hooks.

    Run immediately after fork, before child sockets/plugin code. Never raise:
    CPython reports hook failures as unraisable stderr errors but continues children
    with partially closed descriptor tables.

    Separate os.close from identification so tests can exercise identification on all platforms;
    closing bare socket fds is POSIX-specific, while hooks themselves run only
    on fork platforms anyway.
    """
    global _INHERITED_HOST_SOCKETS_CLOSED
    closed = 0
    for fd in _iter_open_fds():
        if not _is_host_http_socket(fd):
            continue
        try:
            os.close(fd)
            closed += 1
        except OSError:
            pass
    _INHERITED_HOST_SOCKETS_CLOSED = closed


def inherited_host_sockets_closed() -> int:
    """Number of host sockets dropped by the last fork, observable in child startup logs."""
    return _INHERITED_HOST_SOCKETS_CLOSED


_FORK_SOCKET_HOOK_REGISTERED = False

if hasattr(os, "register_at_fork"):
    # POSIX only; spawn platforms re-execute children and inherit no such descriptors.
    os.register_at_fork(after_in_child=_close_inherited_host_sockets)
    _FORK_SOCKET_HOOK_REGISTERED = True
    # A parent thread may hold stdout/stderr buffer locks at fork; see the hook.
    from plugin._logging_runtime import reopen_inherited_std_streams as _reopen_inherited_std_streams
    os.register_at_fork(after_in_child=_reopen_inherited_std_streams)

    def _clear_inherited_standby_shells() -> None:
        pool_mod = sys.modules.get("plugin.core.standby_pool")
        clear_fn = getattr(pool_mod, "clear_inherited_standby_pool_after_fork", None) if pool_mod is not None else None
        if callable(clear_fn):
            try:
                clear_fn()
            except Exception:
                pass

    os.register_at_fork(after_in_child=_clear_inherited_standby_shells)


# Re-export child-runner helpers and entry point on the host facade so existing
# imports and monkeypatches targeting ``plugin.core.host`` remain compatible.
from plugin.core.child_runner import (  # noqa: F401
    _ContextCopyingThreadPoolExecutor,
    _UI_CONTEXT_DEFAULT_BUDGET,
    _UI_CONTEXT_MIN_REPLY_SHARE,
    _UI_CONTEXT_MIN_SENSIBLE_BUDGET,
    _UI_CONTEXT_REPLY_HEADROOM,
    _await_within_budget,
    _close_system_audit,
    _collect_entry_tables,
    _discard_abandoned_task_result,
    _entry_tables_from_handlers,
    _evict_cached_plugin_source,
    _evict_plugin_module_tree,
    _find_project_root,
    _handle_config_update_command,
    _import_current_plugin_from_config,
    _import_plugin_module,
    _initial_entry_tables,
    _install_system_audit,
    _is_target_module_missing,
    _iter_plugin_methods,
    _module_is_loaded_from_plugin_dir,
    _persist_plugin_state,
    _plugin_process_runner,
    _prepare_child_current_plugin_import_root,
    _prepare_child_plugin_import_roots,
    _prepare_child_plugin_vendor_path,
    _resolve_cancel_run_id,
    _resolve_configured_persist_mode,
    _resolve_persist_mode,
    _resolve_trigger_task_key,
    _run_with_model_client_cleanup,
    _setup_plugin_logger,
    _ui_context_provider_budget,
    evict_cached_plugin_modules,
    resolve_child_plugin_external_vendor_dir,
)

_PLUGIN_HOSTS_LOCK = threading.RLock()
_PLUGIN_HOSTS: weakref.WeakSet[PluginHost] = _ThreadSafeWeakSet(_PLUGIN_HOSTS_LOCK)
_FORKING_HOST = threading.local()


def _track_host_weakref(host: Any) -> None:
    """Add ``host`` to the fork credential-scrub WeakSet (ignoring non-weakrefable sentinels)."""
    with _PLUGIN_HOSTS_LOCK:
        try:
            _PLUGIN_HOSTS.add(host)
        except TypeError:
            # Non-weakrefable test sentinels cannot be tracked in WeakSet.
            pass


def _untrack_host_weakref(host: Any) -> None:
    """Remove ``host`` from the fork credential-scrub WeakSet."""
    with _PLUGIN_HOSTS_LOCK:
        try:
            _PLUGIN_HOSTS.discard(host)
        except TypeError:
            # Non-weakrefable test sentinels cannot reside in WeakSet.
            pass


def _track_host_via_registry(host: Any) -> None:
    reg = getattr(state, "runtime_registry", None)
    if reg is not None:
        reg.track_host_instance(host)
    else:
        _track_host_weakref(host)


def _untrack_host_via_registry(host: Any) -> None:
    reg = getattr(state, "runtime_registry", None)
    if reg is not None:
        reg.untrack_host_instance(host)
    else:
        _untrack_host_weakref(host)


def _scrub_inherited_host_credentials() -> None:
    global _PLUGIN_HOSTS_LOCK
    # Reinitialize the lock in the fork child without acquiring a potentially held parent lock.
    _PLUGIN_HOSTS_LOCK = threading.RLock()
    reset_lock = getattr(_PLUGIN_HOSTS, "reset_lock_after_fork", None)
    if callable(reset_lock):
        reset_lock(_PLUGIN_HOSTS_LOCK)
    current = getattr(_FORKING_HOST, "host", None)
    for host in tuple(_PLUGIN_HOSTS):
        try:
            host.clear_inherited_credentials(keep_launch_options=host is current)
        except Exception:
            # Best-effort credential scrub; continue scrubbing remaining hosts.
            pass
    _PLUGIN_HOSTS.clear()
    try:
        state.clear_inherited_plugin_references()
    except Exception:
        # Best-effort reference scrub; never raise from an after_in_child fork hook.
        pass
    try:
        reg = getattr(state, "runtime_registry", None)
        clear_records = getattr(reg, "clear_inherited_host_references", None)
        if callable(clear_records):
            clear_records()
    except Exception:
        # Best-effort registry record scrub & lock reset; never raise from an after_in_child fork hook.
        pass


_HOST_CREDENTIAL_FORK_HOOK_REGISTERED = False
if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_scrub_inherited_host_credentials)
    _HOST_CREDENTIAL_FORK_HOOK_REGISTERED = True


def merge_live_config_overlay(
    base_snapshot: Mapping[str, Any],
    updates: Mapping[str, Any],
) -> dict[str, Any]:
    """Merge ``updates`` onto ``base_snapshot`` while preserving manifest ``[plugin]``."""
    from plugin.core.config_merge import (
        deep_merge,
        strip_manifest_only_sections,
        strip_reserved_sections,
    )

    base_copy = copy.deepcopy(dict(base_snapshot))
    manifest_plugin = (
        copy.deepcopy(dict(base_copy["plugin"]))
        if isinstance(base_copy.get("plugin"), Mapping)
        else None
    )
    purified_updates = strip_manifest_only_sections(strip_reserved_sections(dict(updates)))
    full_snapshot = strip_reserved_sections(deep_merge(base_copy, purified_updates))
    if manifest_plugin is not None:
        full_snapshot["plugin"] = manifest_plugin
    return full_snapshot


class HostConfigState(Protocol):
    """Structural contract for host config revision, live overlay, and applied fingerprint state."""

    _config_rev: int
    _live_config: dict[str, Any] | None
    applied_config_fingerprint: str | None
    applied_config_loaded_at: str | None


def _apply_live_config_state_on_target(
    target: HostConfigState,
    *,
    mode: str,
    full_snapshot: Mapping[str, Any],
    config_rev: int | None = None,
) -> tuple[int, dict[str, Any] | None]:
    prev_live_obj = getattr(target, "_live_config", None)
    prev_live = copy.deepcopy(prev_live_obj) if isinstance(prev_live_obj, dict) else None
    if mode == "temporary":
        target._live_config = copy.deepcopy(dict(full_snapshot))
    else:
        target._live_config = None
    current_rev = int(getattr(target, "_config_rev", 0) or 0)
    if isinstance(config_rev, int) and not isinstance(config_rev, bool):
        next_rev = config_rev
        if next_rev > current_rev:
            target._config_rev = next_rev
    else:
        next_rev = current_rev + 1
        target._config_rev = next_rev
    return next_rev, prev_live


def _restore_live_config_on_target_sync(
    *,
    plugin_id: str,
    target: HostConfigState,
    expected_rev: int,
    prev_live_config: dict[str, Any] | None,
) -> None:
    from plugin.core.config_locking import get_plugin_update_lock

    with get_plugin_update_lock(plugin_id):
        if getattr(target, "_config_rev", None) == expected_rev:
            target._live_config = prev_live_config


def _commit_applied_config_on_target_sync(
    *,
    plugin_id: str,
    target: HostConfigState,
    effective_config: Mapping[str, Any] | None = None,
    snapshot_fingerprint: str | None = None,
    effective_rev: int | None = None,
    expected_start_rev: int | None = None,
) -> None:
    from plugin.core.config_fingerprint import fingerprint_config
    from plugin.core.config_locking import get_plugin_update_lock

    resolved_fp = (
        snapshot_fingerprint
        if isinstance(snapshot_fingerprint, str) and snapshot_fingerprint
        else fingerprint_config(dict(effective_config or {}))
    )
    with get_plugin_update_lock(plugin_id):
        current_rev = int(getattr(target, "_config_rev", 0) or 0)
        if effective_rev is not None:
            if current_rev <= effective_rev:
                target._config_rev = effective_rev
                target.applied_config_fingerprint = resolved_fp
                target.applied_config_loaded_at = datetime.now(timezone.utc).isoformat()
        elif expected_start_rev is not None and current_rev == expected_start_rev:
            target._config_rev = current_rev + 1
            target.applied_config_fingerprint = resolved_fp
            target.applied_config_loaded_at = datetime.now(timezone.utc).isoformat()


def _commit_persisted_config_revision_on_target_locked(
    target: HostConfigState,
    fingerprint: str,
) -> int:
    target._live_config = None
    next_rev = int(getattr(target, "_config_rev", 0) or 0) + 1
    target._config_rev = next_rev
    target.applied_config_fingerprint = fingerprint
    target.applied_config_loaded_at = datetime.now(timezone.utc).isoformat()
    return next_rev


def _read_live_config_on_target_locked(
    target: HostConfigState,
) -> tuple[int, dict[str, Any] | None]:
    rev = int(getattr(target, "_config_rev", 0) or 0)
    if rev <= 0:
        rev = 1
        target._config_rev = rev
    live = getattr(target, "_live_config", None)
    return rev, (copy.deepcopy(live) if isinstance(live, dict) else None)


def apply_host_live_config_state(
    host: HostConfigState,
    *,
    mode: str,
    full_snapshot: Mapping[str, Any],
    config_rev: int | None = None,
) -> tuple[int, dict[str, Any] | None]:
    """Update ``host._live_config`` and ``host._config_rev``; return ``(rev, prev_live)``."""
    if isinstance(host, PluginHostBase):
        return host.apply_live_config_state(
            mode=mode,
            full_snapshot=full_snapshot,
            config_rev=config_rev,
        )
    return _apply_live_config_state_on_target(
        host,
        mode=mode,
        full_snapshot=full_snapshot,
        config_rev=config_rev,
    )


def restore_host_live_config_sync(
    *,
    plugin_id: str,
    host: HostConfigState,
    expected_rev: int,
    prev_live_config: dict[str, Any] | None,
) -> None:
    """Restore ``host._live_config`` under plugin lock if ``_config_rev`` still matches."""
    if isinstance(host, PluginHostBase):
        host.restore_live_config_sync(
            expected_rev=expected_rev,
            prev_live_config=prev_live_config,
        )
        return
    _restore_live_config_on_target_sync(
        plugin_id=plugin_id,
        target=host,
        expected_rev=expected_rev,
        prev_live_config=prev_live_config,
    )


def commit_host_applied_config_sync(
    *,
    plugin_id: str,
    host: HostConfigState,
    effective_config: Mapping[str, Any] | None = None,
    snapshot_fingerprint: str | None = None,
    effective_rev: int | None = None,
    expected_start_rev: int | None = None,
) -> None:
    """Record applied config fingerprint/timestamp under lock if revision matches."""
    if isinstance(host, PluginHostBase):
        host.commit_applied_config_sync(
            effective_config=effective_config,
            snapshot_fingerprint=snapshot_fingerprint,
            effective_rev=effective_rev,
            expected_start_rev=expected_start_rev,
        )
        return
    _commit_applied_config_on_target_sync(
        plugin_id=plugin_id,
        target=host,
        effective_config=effective_config,
        snapshot_fingerprint=snapshot_fingerprint,
        effective_rev=effective_rev,
        expected_start_rev=expected_start_rev,
    )


def commit_host_persisted_config_revision_locked(
    host: HostConfigState,
    fingerprint: str,
) -> int:
    """Clear live overlay, bump ``_config_rev``, and record ``fingerprint`` under caller lock."""
    if isinstance(host, PluginHostBase):
        return host.commit_persisted_config_revision_locked(fingerprint)
    return _commit_persisted_config_revision_on_target_locked(host, fingerprint)


def read_host_live_config_locked(
    host: HostConfigState,
) -> tuple[int, dict[str, Any] | None]:
    """Return ``(host._config_rev, host._live_config copy)`` under caller lock."""
    if isinstance(host, PluginHostBase):
        return host.read_live_config_locked()
    return _read_live_config_on_target_locked(host)


class PluginHostBase:
    """Shared host-side base for both dedicated (``PluginHost``) and shared (``SharedPluginHost``) hosts.

    Unifies credential issuance/revocation, Host-SSoT startup config snapshot
    resolution, live config revision synchronization (``send_config_update``),
    common RPC proxies, liveness gating, and ``health_check()`` reporting.
    """

    plugin_id: str
    entry_point: str
    config_path: Path
    isolation_mode: str
    pool_id: str | None
    last_startup_ms: float | None
    applied_config_fingerprint: str | None
    applied_config_loaded_at: str | None
    _config_rev: int
    _live_config: dict[str, Any] | None
    _startup_fingerprint_lock: threading.Lock
    _startup_fingerprint_fence: threading.Event | None
    _startup_fingerprint_deadline: float | None
    logger: Any
    transport: HostTransport
    comm_manager: PluginCommunicationResourceManager
    _startup_options: dict[str, Any]
    _model_gateway_token: str
    _model_gateway_starting: bool
    _model_gateway_options: dict[str, str]
    _service_enabled: bool
    _service_websocket: bool
    _service_token: str
    _service_starting: bool
    _service_options: dict[str, Any]

    def _init_common_host_state(
        self,
        plugin_id: str,
        entry_point: str,
        config_path: Path,
        *,
        isolation_mode: str,
        pool_id: str | None,
        host_logger: Any,
    ) -> None:
        self.plugin_id = plugin_id
        self.entry_point = entry_point
        self.config_path = Path(config_path)
        self.isolation_mode = isolation_mode
        self.pool_id = pool_id
        self.last_startup_ms = None
        self.applied_config_fingerprint = None
        self.applied_config_loaded_at = None
        self._config_rev = 0
        self._live_config = None
        self._startup_fingerprint_lock = threading.Lock()
        self._startup_fingerprint_fence = None
        self._startup_fingerprint_deadline = None
        self.logger = host_logger
        self.transport = HostTransport()
        self._startup_options = {"startup_failure": "warn"}
        self._model_gateway_token = ""
        self._model_gateway_starting = False
        self._model_gateway_options = {}
        self._service_enabled = False
        self._service_websocket = False
        self._service_token = ""
        self._service_starting = False
        self._service_options = {}
        self._activity_lock = threading.Lock()
        self._last_activity_at: float = _activity_monotonic()
        self._in_flight_count: int = 0
        self._freeze_pending: bool = False
        self._allow_standby_shell_claim: bool | None = None

    def set_allow_standby_shell_claim(self, allowed: bool) -> None:
        """Control whether ``PluginHost.start()`` may claim a pre-warmed standby shell."""
        self._allow_standby_shell_claim = bool(allowed)

    def _ensure_activity_lock(self) -> threading.Lock:
        lock = getattr(self, "_activity_lock", None)
        if lock is None:
            lock = threading.Lock()
            self._activity_lock = lock
            if not hasattr(self, "_last_activity_at"):
                self._last_activity_at = _activity_monotonic()
            if not hasattr(self, "_in_flight_count"):
                self._in_flight_count = 0
            if not hasattr(self, "_freeze_pending"):
                self._freeze_pending = False
        return lock

    @property
    def in_flight_count(self) -> int:
        with self._ensure_activity_lock():
            return int(self._in_flight_count)

    def mark_activity(self, now_monotonic: float | None = None) -> None:
        """Record host activity so idle-freeze timing resets from now."""
        stamp = _activity_monotonic() if now_monotonic is None else float(now_monotonic)
        with self._ensure_activity_lock():
            self._last_activity_at = stamp

    def idle_seconds(self, now_monotonic: float | None = None) -> float:
        """Return seconds elapsed since the last activity, or ``0.0`` while busy."""
        now = _activity_monotonic() if now_monotonic is None else float(now_monotonic)
        with self._ensure_activity_lock():
            if self._in_flight_count > 0:
                return 0.0
            return max(0.0, now - self._last_activity_at)

    @property
    def is_freezing(self) -> bool:
        with self._ensure_activity_lock():
            return bool(self._freeze_pending)

    def try_begin_freeze(self) -> bool:
        """Atomically close trigger admission for freeze if idle and not already freezing."""
        with self._ensure_activity_lock():
            if self._in_flight_count > 0 or self._freeze_pending:
                return False
            self._freeze_pending = True
            return True

    def abort_freeze(self) -> None:
        """Reopen trigger admission after an aborted or failed freeze attempt."""
        with self._ensure_activity_lock():
            self._freeze_pending = False

    def _begin_activity(self) -> None:
        now = _activity_monotonic()
        with self._ensure_activity_lock():
            if self._freeze_pending:
                raise HostFreezingError(f"Plugin '{self.plugin_id}' is freezing into standby")
            self._in_flight_count += 1
            self._last_activity_at = now

    def _end_activity(self) -> None:
        now = _activity_monotonic()
        with self._ensure_activity_lock():
            self._in_flight_count = max(0, self._in_flight_count - 1)
            self._last_activity_at = now

    async def can_freeze(self, timeout: float = 5.0) -> Dict[str, Any]:
        """Probe the plugin ``@lifecycle(id="can_freeze")`` hook before idle freeze."""
        return await self.comm_manager.send_can_freeze_command(timeout=timeout)

    def _runtime_is_alive(self) -> bool:
        raise NotImplementedError

    def _health_process_info(self) -> tuple[bool, int | None, int | None]:
        raise NotImplementedError

    def set_service_config(self, *, enabled: bool, websocket: bool = False) -> None:
        """Configure whether this plugin exposes a local reverse-proxied HTTP/WS service."""
        self._service_enabled = bool(enabled)
        self._service_websocket = bool(enabled and websocket)

    def set_initial_permissions(self, snapshot: Dict[str, Any]) -> None:
        """Permission snapshot handed to the child with its launch options,
        so ``ctx.permissions`` is filled before plugin code runs."""
        self._startup_options["permissions"] = snapshot

    def set_manifest_entry_ids(self, entry_ids: list[str]) -> None:
        """Entry ids the effective manifest's ``entries`` table declares,
        handed to the child with its launch options (see ``EntryExecutor``)."""
        self._startup_options["manifest_entry_ids"] = [str(eid) for eid in entry_ids]

    def clear_inherited_credentials(self, *, keep_launch_options: bool = False) -> None:
        """Erase copied host secrets while optionally retaining this child's launch arguments."""
        self._model_gateway_token = ""
        self._service_token = ""
        options = getattr(self, "_model_gateway_options", None)
        if not keep_launch_options and options is not None:
            options.clear()
        svc_options = getattr(self, "_service_options", None)
        if not keep_launch_options and svc_options is not None:
            svc_options.clear()

    def _issue_launch_credentials(self) -> None:
        """Issue ephemeral model-gateway and optional service-proxy tokens before launch."""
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

    def _clear_launch_options(self) -> None:
        """Scrub ephemeral launch credentials and startup config snapshots after handoff."""
        self._model_gateway_starting = False
        self._service_starting = False
        self._model_gateway_options.clear()
        self._service_options.clear()
        self._startup_options.pop("initial_config", None)
        self._startup_options.pop("initial_config_rev", None)
        self._startup_options.pop("initial_config_fingerprint", None)

    def _prepare_startup_config_snapshot_core(
        self,
        *,
        fail_closed: bool,
        commit_state: bool = True,
        initialize_runtime_config: bool = True,
    ) -> tuple[dict[str, Any], int, str | None] | None:
        """Resolve the initial Host-SSoT effective config snapshot under the per-plugin lock."""
        from plugin.core.config_locking import get_plugin_update_lock
        from plugin.server.infrastructure.config_resolver import (
            read_plugin_config_from_path,
            resolve_plugin_config_from_path,
        )

        resolver_fn = (
            resolve_plugin_config_from_path
            if initialize_runtime_config
            else read_plugin_config_from_path
        )
        try:
            with get_plugin_update_lock(self.plugin_id):
                resolved = resolver_fn(
                    self.plugin_id,
                    config_path=Path(self.config_path),
                    include_effective_config=True,
                    validate_schema=False,
                    strict_profile_read=fail_closed,
                )
                effective = resolved.get("effective_config")
                if not isinstance(effective, dict):
                    raise TypeError("Startup effective config must be a mapping")
                fp_obj = resolved.get("config_fingerprint")
                fingerprint = fp_obj if isinstance(fp_obj, str) and fp_obj else None
                if commit_state:
                    self._config_rev = 1
                    self._live_config = None
                return copy.deepcopy(effective), 1, fingerprint
        except Exception as exc:
            if fail_closed:
                raise
            self.logger.debug(
                "Plugin {} could not precompute startup config snapshot: err_type={}, err={}",
                self.plugin_id,
                type(exc).__name__,
                str(exc),
            )
            return None

    def _arm_startup_fingerprint_fence(
        self,
        fence: threading.Event,
        *,
        deadline: float | None = None,
    ) -> None:
        fp_lock = getattr(self, "_startup_fingerprint_lock", None)
        if fp_lock is None:
            self._startup_fingerprint_fence = fence
            self._startup_fingerprint_deadline = deadline
            return
        with fp_lock:
            self._startup_fingerprint_fence = fence
            self._startup_fingerprint_deadline = deadline

    def _abort_startup_fingerprint_fence(
        self,
        fence: threading.Event,
        *,
        mark_aborted: bool = False,
    ) -> None:
        fp_lock = getattr(self, "_startup_fingerprint_lock", None)
        if fp_lock is None:
            fence.set()
            if mark_aborted:
                self._startup_aborted = True
            return
        with fp_lock:
            fence.set()
            if mark_aborted:
                self._startup_aborted = True
            if (
                getattr(self, "_startup_fingerprint_fence", None) is fence
                and int(getattr(self, "_config_rev", 0) or 0) <= 1
            ):
                self.applied_config_fingerprint = None
                self.applied_config_loaded_at = None

    def _record_startup_config_fingerprint_sync(
        self,
        fingerprint: str,
        *,
        fence: threading.Event | None = None,
        deadline: float | None = None,
    ) -> bool:
        from plugin.core.config_locking import get_plugin_update_lock

        active_fence = (
            fence if fence is not None else getattr(self, "_startup_fingerprint_fence", None)
        )
        active_deadline = (
            deadline
            if deadline is not None
            else getattr(self, "_startup_fingerprint_deadline", None)
        )
        fp_lock = getattr(self, "_startup_fingerprint_lock", None)

        def _commit_if_valid() -> bool:
            if (
                (active_fence is not None and active_fence.is_set())
                or (active_deadline is not None and time.monotonic() >= active_deadline)
                or getattr(self, "_startup_aborted", False)
                or getattr(self, "_stopped", False)
                or int(getattr(self, "_config_rev", 0) or 0) > 1
            ):
                return False
            self.applied_config_fingerprint = fingerprint
            self.applied_config_loaded_at = datetime.now(timezone.utc).isoformat()
            return True

        with get_plugin_update_lock(self.plugin_id):
            if fp_lock is not None:
                with fp_lock:
                    return _commit_if_valid()
            return _commit_if_valid()

    async def cancel_run(self, run_id: str) -> None:
        """Propagate a run cancellation to the plugin runtime."""
        await self.comm_manager.send_cancel_run(run_id)

    async def push_bus_change(
        self,
        *,
        sub_id: str,
        bus: str,
        op: str,
        delta: Dict[str, Any] | None = None,
    ) -> None:
        await self.comm_manager.push_bus_change(sub_id=sub_id, bus=bus, op=op, delta=delta)

    async def push_permissions(self, snapshot: Dict[str, Any]) -> None:
        """Send a newer permission snapshot to the running plugin."""
        await self.comm_manager.push_permissions(snapshot)

    async def get_ui_context(self, context_id: str = "main", timeout: float = 5.0) -> Any:
        return await self.comm_manager.get_ui_context(context_id=context_id, timeout=timeout)

    def apply_live_config_state(
        self,
        *,
        mode: str,
        full_snapshot: Mapping[str, Any],
        config_rev: int | None = None,
    ) -> tuple[int, dict[str, Any] | None]:
        """Update ``self._live_config`` and ``self._config_rev``; return ``(rev, prev_live)``."""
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
        """Restore ``self._live_config`` under plugin lock if ``_config_rev`` still matches."""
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
        """Record applied config fingerprint/timestamp under lock if revision matches."""
        _commit_applied_config_on_target_sync(
            plugin_id=self.plugin_id,
            target=self,
            effective_config=effective_config,
            snapshot_fingerprint=snapshot_fingerprint,
            effective_rev=effective_rev,
            expected_start_rev=expected_start_rev,
        )

    def commit_persisted_config_revision_locked(self, fingerprint: str) -> int:
        """Clear live overlay, bump ``_config_rev``, and record ``fingerprint`` under caller lock."""
        return _commit_persisted_config_revision_on_target_locked(self, fingerprint)

    def read_live_config_locked(self) -> tuple[int, dict[str, Any] | None]:
        """Return ``(_config_rev, _live_config copy)`` under caller lock, normalizing rev >= 1."""
        return _read_live_config_on_target_locked(self)

    def _prepare_direct_config_update_sync(
        self,
        updates: Mapping[str, Any],
        *,
        mode: str,
        config_rev: int | None,
    ) -> tuple[dict[str, Any], int, dict[str, Any] | None]:
        """Merge a partial direct update onto the host's effective config under lock."""
        from plugin.core.config_locking import get_plugin_update_lock
        from plugin.server.infrastructure.config_resolver import resolve_plugin_config_from_path

        with get_plugin_update_lock(self.plugin_id):
            if isinstance(self._live_config, dict):
                base_snapshot: Mapping[str, Any] = self._live_config
            else:
                base_snapshot = {}
                try:
                    resolved = resolve_plugin_config_from_path(
                        self.plugin_id,
                        config_path=Path(self.config_path),
                        include_effective_config=True,
                        validate_schema=False,
                    )
                    eff = resolved.get("effective_config")
                    if isinstance(eff, Mapping):
                        base_snapshot = eff
                except Exception as exc:
                    if self.isolation_mode == "shared":
                        raise
                    self.logger.debug(
                        "Plugin {} direct send_config_update could not resolve base config: err_type={}, err={}",
                        self.plugin_id,
                        type(exc).__name__,
                        str(exc),
                    )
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
        config: Dict[str, Any],
        mode: str = "temporary",
        profile: str | None = None,
        timeout: float = 10.0,
        replace: bool = False,
        config_rev: int | None = None,
    ) -> Dict[str, Any]:
        """Deliver a Host-SSoT ``CONFIG_UPDATE`` (always ``replace=True``) to the plugin."""
        effective_config: Dict[str, Any] = config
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
        cmd: Dict[str, Any] = {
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

    def is_alive(self) -> bool:
        """Check runtime liveness and revoke stale credentials if stopped/exited."""
        alive = self._runtime_is_alive()
        if not alive and not getattr(self, "_model_gateway_starting", False):
            self._revoke_model_gateway_access()
        if not alive and not getattr(self, "_service_starting", False):
            self._revoke_service_access()
        return alive

    def _model_gateway_is_alive(self) -> bool:
        return self._model_gateway_starting or self._runtime_is_alive()

    def _revoke_model_gateway_access(self) -> None:
        token = getattr(self, "_model_gateway_token", "")
        self._model_gateway_token = ""
        if token:
            model_gateway_access.revoke(token)

    def _service_is_alive(self) -> bool:
        return self._service_starting or self._runtime_is_alive()

    def _revoke_service_access(self) -> None:
        token = getattr(self, "_service_token", "")
        self._service_token = ""
        if token:
            plugin_service_registry.revoke(token)

    def health_check(self) -> HealthCheckResponse:
        """Perform health checks and return detailed status."""
        from plugin._types.models import HealthCheckResponse

        alive, exitcode, pid = self._health_process_info()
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


class PluginHost(PluginHostBase):
    """
    Plugin-process host.
    
    Manages the complete plugin-process lifecycle:
    - Startup, shutdown, and monitoring directly.
    - IPC through PluginCommunicationResourceManager.
    """

    def __init__(self, plugin_id: str, entry_point: str, config_path: Path, *, source_only: bool = False):
        _track_host_via_registry(self)
        self._init_common_host_state(
            plugin_id,
            entry_point,
            config_path,
            isolation_mode="dedicated",
            pool_id=None,
            host_logger=logger.bind(plugin_id=plugin_id, host=True),
        )
        # Preserve original config_path type if passed directly by callers.
        self.config_path = config_path

        context = multiprocessing
        if sys.platform == "darwin" and multiprocessing.get_start_method() == "fork":
            # The merged server selects fork. Native networking (e.g. getaddrinfo)
            # can crash in a forked child of the multithreaded macOS host.
            context = multiprocessing.get_context("spawn")
        self._process_stop_event: Any = context.Event()
        if source_only:
            self._startup_options["source_only"] = True

        # POSIX fork inherits all host fds; _close_inherited_host_sockets
        # drops HTTP sockets inside children, described above.
        self.process = context.Process(
            target=_plugin_process_runner,
            args=(
                plugin_id,
                entry_point,
                config_path,
                self.transport.downlink_endpoint,
                self.transport.uplink_endpoint,
                getattr(self.transport, "uplink_token", ""),
                self._process_stop_event,
                self._startup_options,
            ),
            kwargs={
                "message_uplink_endpoint": self.transport.message_uplink_endpoint,
                "video_endpoint": getattr(self.transport, "video_endpoint", None),
                "image_uplink_endpoint": getattr(
                    self.transport,
                    "image_uplink_endpoint",
                    None,
                ),
                "model_gateway_options": self._model_gateway_options,
                "service_options": self._service_options,
            },
            # Plugin code may spawn subprocesses/Managers; daemon process would forbid that.
            daemon=False,
        )

        self.comm_manager = PluginCommunicationResourceManager(
            plugin_id=plugin_id,
            transport=self.transport,
            process_status=lambda: self.process.is_alive() if self.process.pid is not None else None,
            on_process_exit=self._on_process_exit,
        )

    def _runtime_is_alive(self) -> bool:
        return self.process.is_alive() and self.process.exitcode is None

    def _health_process_info(self) -> tuple[bool, int | None, int | None]:
        alive = self.is_alive()
        exitcode = self.process.exitcode
        pid = self.process.pid if self.process.is_alive() else None
        return alive, exitcode, pid

    def _on_process_exit(self) -> None:
        self._revoke_model_gateway_access()
        self._revoke_service_access()
        reg = getattr(state, "runtime_registry", None)
        mark_exited = getattr(reg, "mark_host_exited", None) if reg is not None else None
        if callable(mark_exited):
            try:
                proc = getattr(self, "process", None)
                raw_exitcode = getattr(proc, "exitcode", None) if proc is not None else None
                exitcode = (
                    raw_exitcode
                    if isinstance(raw_exitcode, int) and not isinstance(raw_exitcode, bool)
                    else None
                )
                mark_exited(
                    self.plugin_id,
                    expected_host=self,
                    exitcode=exitcode,
                )
            except Exception:
                # Best-effort exit state notification; never disrupt process exit cleanup.
                pass

    def _prepare_startup_config_snapshot(self) -> tuple[dict[str, Any], int, str | None] | None:
        """Resolve the initial effective config under the per-plugin lock before spawn."""
        return self._prepare_startup_config_snapshot_core(fail_closed=False)

    def _start_process(
        self, *, deadline: float | None = None, cancel_event: threading.Event | None = None,
    ) -> None:
        # The fork hook must retain this child's own launch options while
        # clearing credentials of every other host, including in-flight starts.
        _FORKING_HOST.host = self
        try:
            process_creation.start(self.process, deadline=deadline, cancel_event=cancel_event)
        finally:
            del _FORKING_HOST.host

    async def start(
        self,
        startup_timeout: float | None = None,
        startup_failure: str = "warn",
    ) -> Any:
        """Start background tasks from async contexts."""
        # Register this plugin's downlink sender so plugin_router can
        # route plugin-to-plugin responses back to the child process.
        state.register_downlink_sender(self.plugin_id, self.comm_manager.send_plugin_response)

        await self.comm_manager.start()
        should_wait_for_startup = startup_timeout is not None and startup_timeout > 0
        startup_failure_policy = str(startup_failure or "warn").strip().lower()
        self._startup_options["startup_failure"] = startup_failure_policy

        if self.process.is_alive():
            self.logger.debug(
                "Plugin {} process already running (pid: {})",
                self.plugin_id,
                self.process.pid,
            )
            return

        if should_wait_for_startup:
            await self.comm_manager.prepare_startup_wait()

        self.last_startup_ms = None
        startup_started_at = _perf_counter()
        start_task: asyncio.Task | None = None
        creation_cancelled = threading.Event()
        creation_deadline: float | None = None
        try:
            self._issue_launch_credentials()
            _refresh_child_storage_layout_env(self.logger)
            startup_snapshot = await asyncio.to_thread(self._prepare_startup_config_snapshot)
            if startup_snapshot is not None:
                initial_cfg, initial_rev, initial_fp = startup_snapshot
                self._startup_options["initial_config"] = initial_cfg
                self._startup_options["initial_config_rev"] = initial_rev
                if initial_fp:
                    self._startup_options["initial_config_fingerprint"] = initial_fp
            if should_wait_for_startup:
                creation_deadline = time.monotonic() + float(startup_timeout)
            claimed_shell: tuple[Any, Any] | None = None
            allow_claim = (
                self._allow_standby_shell_claim
                if self._allow_standby_shell_claim is not None
                else (not self._startup_options.get("source_only"))
            )
            if allow_claim and not self._startup_options.get("source_only"):
                from plugin.core.standby_pool import get_standby_shell_pool

                standby_pool = get_standby_shell_pool()
                if standby_pool.has_ready_shell():
                    claim_budget = (
                        max(0.2, creation_deadline - time.monotonic())
                        if creation_deadline is not None
                        else None
                    )
                    claimed_shell = await standby_pool.try_claim(
                        plugin_id=self.plugin_id,
                        entry_point=self.entry_point,
                        config_path=self.config_path,
                        downlink_endpoint=self.transport.downlink_endpoint,
                        uplink_endpoint=self.transport.uplink_endpoint,
                        uplink_token=getattr(self.transport, "uplink_token", ""),
                        startup_options=self._startup_options,
                        message_uplink_endpoint=self.transport.message_uplink_endpoint,
                        video_endpoint=getattr(self.transport, "video_endpoint", None),
                        image_uplink_endpoint=getattr(
                            self.transport,
                            "image_uplink_endpoint",
                            None,
                        ),
                        model_gateway_options=self._model_gateway_options,
                        service_options=self._service_options,
                        timeout=claim_budget,
                    )
            if claimed_shell is not None:
                self.process, self._process_stop_event = claimed_shell
            else:
                start_task = asyncio.create_task(asyncio.to_thread(
                    self._start_process, deadline=creation_deadline, cancel_event=creation_cancelled,
                ))
                await asyncio.shield(start_task)
        except asyncio.CancelledError:
            creation_cancelled.set()
            self._revoke_model_gateway_access()
            self._revoke_service_access()
            # Canceling to_thread does not stop spawn or its argument pickling.
            # Keep launch options and transport intact until the worker exits,
            # then stop any child it created. Repeated caller cancellation must
            # not cancel this cleanup or clear arguments underneath the worker.
            cleanup_task = asyncio.create_task(self._finish_cancelled_start(start_task))
            while not cleanup_task.done():
                try:
                    await asyncio.shield(cleanup_task)
                except asyncio.CancelledError:
                    continue
            cleanup_task.result()
            raise
        except BaseException as exc:
            self._revoke_model_gateway_access()
            self._revoke_service_access()
            self.logger.error(
                "Plugin {} process failed to start, shutting down comm_manager",
                self.plugin_id,
            )
            state.remove_downlink_sender(self.plugin_id)
            try:
                self.transport.close()
            except Exception:
                pass
            await self.comm_manager.shutdown(timeout=PLUGIN_SHUTDOWN_TIMEOUT)
            if isinstance(exc, process_creation.ProcessCreationTimeout):
                raise PluginLifecycleError(
                    self.plugin_id, "startup", f"startup timed out after {startup_timeout}s",
                ) from exc
            raise
        finally:
            self._clear_launch_options()
        self.logger.info("Plugin {} process started (pid: {})", self.plugin_id, self.process.pid)

        # Validate process state.
        if not self.process.is_alive():
            self._revoke_model_gateway_access()
            self._revoke_service_access()
            exitcode = self.process.exitcode
            self.logger.error(
                "Plugin {} process is not alive after startup (exitcode: {})",
                self.plugin_id,
                exitcode,
            )
            state.remove_downlink_sender(self.plugin_id)
            try:
                self.transport.close()
            except Exception:
                pass
            await self.comm_manager.shutdown(timeout=PLUGIN_SHUTDOWN_TIMEOUT)
            raise PluginLifecycleError(
                self.plugin_id,
                "startup",
                f"process exited immediately (exitcode={exitcode})",
            )
        else:
            if not should_wait_for_startup:
                self.last_startup_ms = round((_perf_counter() - startup_started_at) * 1000.0, 2)
                self.mark_activity()
            self.logger.info(
                "Plugin {} process is alive and running (pid: {})",
                self.plugin_id,
                self.process.pid,
            )

        if should_wait_for_startup:
            try:
                remaining = creation_deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("startup deadline expired during process creation")
                startup_result = await self.comm_manager.wait_for_startup(
                    timeout=remaining,
                    allow_startup_error=startup_failure_policy != "fail",
                )
                if isinstance(startup_result, dict) and startup_result.get("startup_error"):
                    self.logger.warning(
                        "Plugin {} startup completed with warning: {}",
                        self.plugin_id,
                        startup_result["startup_error"],
                    )

                # The child owns the effective configuration it actually
                # loaded.  Record it only after the handshake succeeds and a
                # second liveness check passes. A tolerated startup warning
                # does not change which configuration the child loaded.
                # Timeouts and dead processes must not advance this identity.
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
                    and self.process.is_alive()
                ):
                    fingerprint = startup_result.get("config_fingerprint")
                    if isinstance(fingerprint, str) and fingerprint:
                        self._record_startup_config_fingerprint_sync(fingerprint)
                    service_port = startup_result.get("service_port")
                    if (
                        self._service_enabled
                        and self._service_token
                        and not self.comm_manager.has_service_port_update(self._service_token)
                        and isinstance(service_port, int)
                        and not isinstance(service_port, bool)
                        and 1 <= service_port <= 65535
                    ):
                        plugin_service_registry.bind_port(
                            self.plugin_id,
                            self._service_token,
                            service_port,
                        )
                    self.last_startup_ms = round((_perf_counter() - startup_started_at) * 1000.0, 2)
                    self.mark_activity()
                return startup_result
            except asyncio.CancelledError:
                await self._abort_startup_after_failure(timeout=PLUGIN_SHUTDOWN_TIMEOUT)
                raise
            except TimeoutError as exc:
                self.logger.error(
                    "Plugin {} startup timed out after {}s",
                    self.plugin_id,
                    startup_timeout,
                )
                await self._abort_startup_after_failure(timeout=min(float(startup_timeout), PLUGIN_SHUTDOWN_TIMEOUT))
                raise PluginLifecycleError(
                    self.plugin_id,
                    "startup",
                    f"startup timed out after {startup_timeout}s",
                ) from exc
            except Exception as exc:
                self.logger.error(
                    "Plugin {} startup failed: {}",
                    self.plugin_id,
                    exc,
                )
                await self._abort_startup_after_failure(timeout=PLUGIN_SHUTDOWN_TIMEOUT)
                raise PluginLifecycleError(
                    self.plugin_id,
                    "startup",
                    str(exc),
                ) from exc

    async def _finish_cancelled_start(self, start_task: asyncio.Task | None) -> None:
        if start_task is not None:
            try:
                await start_task
            except Exception:
                # The original caller remains cancelled whether spawn finishes
                # successfully or fails. Both paths still require teardown.
                pass
        await self._abort_startup_after_failure(timeout=PLUGIN_SHUTDOWN_TIMEOUT)

    async def _abort_startup_after_failure(self, timeout: float) -> None:
        self._revoke_model_gateway_access()
        self._revoke_service_access()
        try:
            if getattr(self, "_process_stop_event", None) is not None:
                self._process_stop_event.set()
        except Exception:
            pass
        state.remove_downlink_sender(self.plugin_id)
        try:
            await self.comm_manager.send_stop_command()
        except Exception:
            pass
        try:
            await self.comm_manager.shutdown(timeout=timeout)
        except Exception:
            pass
        await asyncio.to_thread(self._shutdown_process, timeout)
        try:
            self.transport.close()
        except Exception:
            pass
        _untrack_host_via_registry(self)
    
    async def shutdown(self, timeout: float = PLUGIN_SHUTDOWN_TIMEOUT) -> None:
        """
        Gracefully shut down plugins.
        
        Close sequentially:
        1. Send stop.
        2. Wait for process cleanup while control communication remains available.
        3. Close communication resources and transport.
        """
        self.logger.info(f"Shutting down plugin {self.plugin_id}")
        self._revoke_model_gateway_access()
        self._revoke_service_access()

        # Set out-of-band stop event first so the child can exit promptly.
        try:
            if getattr(self, "_process_stop_event", None) is not None:
                self._process_stop_event.set()
        except Exception:
            pass
        
        # 1. Send stop.
        await self.comm_manager.send_stop_command()

        try:
            success = await asyncio.to_thread(self._shutdown_process, timeout)
        finally:
            try:
                await self.comm_manager.shutdown(timeout=timeout)
            finally:
                state.remove_downlink_sender(self.plugin_id)
                self.transport.close()
                _untrack_host_via_registry(self)
        
        if success:
            self.logger.info(f"Plugin {self.plugin_id} shutdown successfully")
        else:
            self.logger.warning(f"Plugin {self.plugin_id} shutdown with issues")
    
    def shutdown_sync(self, timeout: float = PLUGIN_SHUTDOWN_TIMEOUT) -> None:
        """
        Synchronous shutdown for nonasync contexts.
        
        Does not await async tasks; prefer shutdown().
        """
        self._revoke_model_gateway_access()
        self._revoke_service_access()
        try:
            if getattr(self, "_process_stop_event", None) is not None:
                self._process_stop_event.set()
        except Exception:
            pass

        # Best-effort notify the communication manager to stop, even without waiting.
        if getattr(self, "comm_manager", None) is not None:
            try:
                _ev = getattr(self.comm_manager, "_shutdown_event", None)
                if _ev is not None:
                    _ev.set()
            except Exception:
                pass

        state.remove_downlink_sender(self.plugin_id)
        self.transport.close()
        _untrack_host_via_registry(self)

        self._shutdown_process(timeout=timeout)
    
    async def trigger(self, entry_id: str, args: dict, timeout: float | None = PLUGIN_TRIGGER_TIMEOUT) -> Any:
        """
        Trigger a plugin entry.
        
        Args:
            entry_id: Entry ID.
            args: Argument dictionary.
            timeout: Timeout.
        
        Returns:
            Plugin result.
        """
        self.logger.debug(
            "[PluginHost] Trigger called: plugin_id={}, entry_id={}",
            self.plugin_id,
            entry_id,
        )
        # Parameter values may contain schema-declared sensitive data. Keep only
        # structural diagnostics here; execution still receives the original args.
        self.logger.debug(
            "[PluginHost] Args: type={}, keys={}",
            type(args),
            list(args.keys()) if isinstance(args, dict) else "N/A",
        )
        # Send TRIGGER and await child results.
        # Delegate to the communication-resource manager.
        self._begin_activity()
        try:
            return await self.comm_manager.trigger(entry_id, args, timeout)
        finally:
            self._end_activity()

    async def trigger_custom_event(
        self,
        event_type: str,
        event_id: str,
        args: dict,
        timeout: float = PLUGIN_TRIGGER_TIMEOUT
    ) -> Any:
        """
        Trigger custom events.
        
        Args:
            event_type: Custom type, e.g. \"file_change\" / \"user_action\".
            event_id: Event ID
            args: Argument dictionary.
            timeout: Timeout.
        
        Returns:
            Event-handler result.
        
        Raises:
            PluginError: Missing event or execution failure.
        """
        self.logger.info(
            "[PluginHost] Trigger custom event: plugin_id={}, event_type={}, event_id={}",
            self.plugin_id,
            event_type,
            event_id,
        )
        self._begin_activity()
        try:
            return await self.comm_manager.trigger_custom_event(event_type, event_id, args, timeout)
        finally:
            self._end_activity()

    async def freeze(self, timeout: float = PLUGIN_TRIGGER_TIMEOUT) -> Dict[str, Any]:
        """
        Freeze plugins by saving state, then stopping processes.
        
        Args:
            timeout: Timeout.
        
        Returns:
            Freeze result with frozen status and freezable_keys.
        """
        self.logger.info(f"[PluginHost] Freezing plugin {self.plugin_id}")
        
        # Send FREEZE and await results.
        result = await self.comm_manager.send_freeze_command(timeout=timeout)
        
        if result.get("success"):
            self._revoke_model_gateway_access()
            self._revoke_service_access()
            await asyncio.to_thread(self._shutdown_process, timeout)
            await self.comm_manager.shutdown(timeout=timeout)
            state.remove_downlink_sender(self.plugin_id)
            self.transport.close()
            _untrack_host_via_registry(self)
            self.logger.info(f"[PluginHost] Plugin {self.plugin_id} frozen successfully")
        else:
            self.logger.error(f"[PluginHost] Plugin {self.plugin_id} freeze failed: {result.get('error')}")
        
        return result
    
    def _shutdown_process(self, timeout: float = PROCESS_SHUTDOWN_TIMEOUT) -> bool:
        """
        Gracefully close the process.
        
        Args:
            timeout: Process-exit wait in seconds.
        
        Returns:
            True on successful closure, False on timeout/error.
        """
        self._revoke_model_gateway_access()
        self._revoke_service_access()
        if not self.process.is_alive():
            self.logger.info(f"Plugin {self.plugin_id} process already stopped")
            return True
        
        try:
            # Attempt graceful closure first: process reads STOP from its queue and exits.
            self.process.join(timeout=timeout)
            
            if self.process.is_alive():
                self.logger.warning(
                    f"Plugin {self.plugin_id} didn't stop gracefully within {timeout}s, terminating"
                )
                self.process.terminate()
                self.process.join(timeout=PROCESS_TERMINATE_TIMEOUT)
                
                if self.process.is_alive():
                    self.logger.error(f"Plugin {self.plugin_id} failed to terminate, killing")
                    self.process.kill()
                    self.process.join(timeout=PROCESS_TERMINATE_TIMEOUT)
                    return False
            
            self.logger.info(f"Plugin {self.plugin_id} process shutdown successfully")
            return True
            
        except Exception:
            self.logger.exception("Error while shutting down plugin {}", self.plugin_id)
            return False


# Backwards-compatible alias
PluginProcessHost = PluginHost
