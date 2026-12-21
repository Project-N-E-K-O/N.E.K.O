"""Plugin runtime registry, lock primitives, frozen state, and snapshot cache.

Extracted from ``plugin.core.state`` to separate runtime registration and
snapshot caching from bus storage and user-context buffering.

Late-binding contract
---------------------
Never import ``plugin.core.state`` at module scope (doing so would create a
circular import with ``plugin/core/__init__.py`` eager re-exports). Instead,
read ``logger``, ``time``, and ``DEFAULT_LOCK_TIMEOUT`` through
``sys.modules.get("plugin.core.state")`` at call time so tests monkeypatching
those attributes on ``plugin.core.state`` continue to take effect.

Global lock order (non-nested across sibling services):
    1. ``_plugins_rwlock``
    2. ``_plugin_hosts_rwlock``
    3. ``_event_handlers_rwlock``
    4. ``plugin_status_lock``
    5. lifecycle locks (managed by lifecycle services)
    6. ``_snapshot_cache_lock``
"""

from __future__ import annotations

import copy
import sys
import threading
import time as _stdlib_time
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, replace
from enum import Enum
from typing import Any, Callable, Collection, Dict, List, Optional, Set, Tuple

from plugin._types.events import EventHandler
from plugin.logging_config import get_logger

_DEFAULT_LOCK_TIMEOUT = 10.0
_FALLBACK_LOGGER = get_logger("core.state")
_LOCK_ORDER: Dict[str, int] = {"plugins": 1, "hosts": 2, "handlers": 3}


class PluginLifecycleState(str, Enum):
    """Canonical runtime lifecycle state for a plugin."""

    UNLOADED = "unloaded"
    REGISTERED = "registered"
    STANDBY = "standby"
    STARTING = "starting"
    RUNNING = "running"
    FREEZING = "freezing"
    FROZEN = "frozen"
    STOPPING = "stopping"
    STOPPED = "stopped"
    FAILED = "failed"


_ALLOWED_LIFECYCLE_TRANSITIONS: Dict[PluginLifecycleState, frozenset[PluginLifecycleState]] = {
    PluginLifecycleState.UNLOADED: frozenset({
        PluginLifecycleState.REGISTERED,
        PluginLifecycleState.STANDBY,
        PluginLifecycleState.STARTING,
        PluginLifecycleState.FAILED,
        PluginLifecycleState.STOPPED,
    }),
    PluginLifecycleState.REGISTERED: frozenset({
        PluginLifecycleState.REGISTERED,
        PluginLifecycleState.STANDBY,
        PluginLifecycleState.STARTING,
        PluginLifecycleState.STOPPING,
        PluginLifecycleState.STOPPED,
        PluginLifecycleState.FAILED,
        PluginLifecycleState.UNLOADED,
    }),
    PluginLifecycleState.STANDBY: frozenset({
        PluginLifecycleState.REGISTERED,
        PluginLifecycleState.STANDBY,
        PluginLifecycleState.STARTING,
        PluginLifecycleState.STOPPING,
        PluginLifecycleState.STOPPED,
        PluginLifecycleState.FAILED,
        PluginLifecycleState.UNLOADED,
    }),
    PluginLifecycleState.STARTING: frozenset({
        PluginLifecycleState.RUNNING,
        PluginLifecycleState.STOPPING,
        PluginLifecycleState.STOPPED,
        PluginLifecycleState.REGISTERED,
        PluginLifecycleState.STANDBY,
        PluginLifecycleState.FROZEN,
        PluginLifecycleState.FAILED,
        PluginLifecycleState.UNLOADED,
    }),
    PluginLifecycleState.RUNNING: frozenset({
        PluginLifecycleState.RUNNING,
        PluginLifecycleState.FREEZING,
        PluginLifecycleState.STOPPING,
        PluginLifecycleState.STOPPED,
        PluginLifecycleState.FAILED,
        PluginLifecycleState.UNLOADED,
    }),
    PluginLifecycleState.FREEZING: frozenset({
        PluginLifecycleState.RUNNING,
        PluginLifecycleState.FROZEN,
        PluginLifecycleState.STOPPING,
        PluginLifecycleState.STOPPED,
        PluginLifecycleState.FAILED,
        PluginLifecycleState.UNLOADED,
    }),
    PluginLifecycleState.FROZEN: frozenset({
        PluginLifecycleState.STANDBY,
        PluginLifecycleState.STARTING,
        PluginLifecycleState.STOPPING,
        PluginLifecycleState.STOPPED,
        PluginLifecycleState.REGISTERED,
        PluginLifecycleState.FAILED,
        PluginLifecycleState.UNLOADED,
    }),
    PluginLifecycleState.STOPPING: frozenset({
        PluginLifecycleState.STOPPED,
        PluginLifecycleState.REGISTERED,
        PluginLifecycleState.STANDBY,
        PluginLifecycleState.FAILED,
        PluginLifecycleState.UNLOADED,
    }),
    PluginLifecycleState.STOPPED: frozenset({
        PluginLifecycleState.STOPPED,
        PluginLifecycleState.REGISTERED,
        PluginLifecycleState.STANDBY,
        PluginLifecycleState.STARTING,
        PluginLifecycleState.FAILED,
        PluginLifecycleState.UNLOADED,
    }),
    PluginLifecycleState.FAILED: frozenset({
        PluginLifecycleState.FAILED,
        PluginLifecycleState.REGISTERED,
        PluginLifecycleState.STANDBY,
        PluginLifecycleState.STARTING,
        PluginLifecycleState.STOPPING,
        PluginLifecycleState.STOPPED,
        PluginLifecycleState.UNLOADED,
    }),
}

_ACTIVE_LIFECYCLE_STATES = frozenset({
    PluginLifecycleState.STARTING,
    PluginLifecycleState.RUNNING,
    PluginLifecycleState.FREEZING,
    PluginLifecycleState.STOPPING,
})

_HOST_COMPATIBLE_STATES = frozenset({
    PluginLifecycleState.STARTING,
    PluginLifecycleState.RUNNING,
    PluginLifecycleState.FREEZING,
    PluginLifecycleState.STOPPING,
    PluginLifecycleState.FAILED,
})


class LifecycleTransitionError(RuntimeError):
    """Base error raised when a plugin lifecycle transition violates state-machine invariants."""

    def __init__(
        self,
        plugin_id: str,
        current_state: PluginLifecycleState,
        target_state: PluginLifecycleState,
        reason: str,
    ) -> None:
        self.plugin_id = plugin_id
        self.current_state = current_state
        self.target_state = target_state
        self.reason = reason
        super().__init__(
            f"Plugin '{plugin_id}' lifecycle transition {current_state.value} -> "
            f"{target_state.value} rejected: {reason}"
        )


class InvalidLifecycleTransitionError(LifecycleTransitionError):
    """Raised when ``current_state -> target_state`` is not permitted by the transition table."""


class LifecycleGenerationConflictError(LifecycleTransitionError):
    """Raised when ``expected_generation`` or ``expected_stop_generation`` does not match."""


@dataclass(frozen=True)
class ScheduledWakeRecord:
    """Host-managed scheduled wake alarm stored on ``PluginRuntimeRecord``."""

    wake_at_epoch: float
    wake_at_iso: str
    reason: Optional[str] = None
    attempts: int = 0


@dataclass
class PluginRuntimeRecord:
    """Unified per-plugin lifecycle, execution-handle, and lazy-activation state."""

    plugin_id: str
    state: PluginLifecycleState = PluginLifecycleState.UNLOADED
    lifecycle_generation: int = 0
    execution_mode: Optional[str] = None
    execution_handle: Optional[Any] = None
    pool_id: Optional[str] = None
    manually_stopped: bool = False
    stop_generation: int = 0
    wake_schedule_generation: int = 0
    scheduled_wake: Optional[ScheduledWakeRecord] = None
    last_freeze_veto: Optional[Dict[str, Any]] = None
    wake_inflight: Optional[Tuple[Any, Any, int]] = None
    idle_freeze_count: int = 0
    wake_count: int = 0
    last_error: Optional[str] = None
    pending_load_recovery: bool = False
    updated_at: float = 0.0

    def snapshot(self) -> "PluginRuntimeRecord":
        """Return a shallow defensive copy suitable for callers outside locks."""
        return replace(
            self,
            scheduled_wake=(
                replace(self.scheduled_wake) if self.scheduled_wake is not None else None
            ),
            last_freeze_veto=(
                copy.deepcopy(self.last_freeze_veto)
                if self.last_freeze_veto is not None
                else None
            ),
        )


def _host_module() -> Any | None:
    return sys.modules.get("plugin.core.host")


def _track_host_for_fork_scrub(host: Any) -> None:
    """Best-effort register ``host`` in ``plugin.core.host._PLUGIN_HOSTS`` without circular import."""
    if host is None:
        return
    mod = _host_module()
    if mod is None:
        return
    helper = getattr(mod, "_track_host_weakref", None)
    if callable(helper):
        helper(host)
        return
    hosts_ws = getattr(mod, "_PLUGIN_HOSTS", None)
    hosts_lock = getattr(mod, "_PLUGIN_HOSTS_LOCK", None)
    if hosts_ws is None:
        return
    try:
        if hosts_lock is not None:
            with hosts_lock:
                hosts_ws.add(host)
        else:
            hosts_ws.add(host)
    except TypeError:
        # Non-weakrefable test sentinels (e.g. bare object()) cannot enter WeakSet.
        pass


def _untrack_host_for_fork_scrub(host: Any) -> None:
    """Best-effort remove ``host`` from ``plugin.core.host._PLUGIN_HOSTS``."""
    if host is None:
        return
    mod = _host_module()
    if mod is None:
        return
    helper = getattr(mod, "_untrack_host_weakref", None)
    if callable(helper):
        helper(host)
        return
    hosts_ws = getattr(mod, "_PLUGIN_HOSTS", None)
    hosts_lock = getattr(mod, "_PLUGIN_HOSTS_LOCK", None)
    if hosts_ws is None:
        return
    try:
        if hosts_lock is not None:
            with hosts_lock:
                hosts_ws.discard(host)
        else:
            hosts_ws.discard(host)
    except TypeError:
        # Ignore non-weakrefable test sentinels that cannot reside in WeakSet.
        pass


def _state_module() -> Any | None:
    return sys.modules.get("plugin.core.state")


def _facade_logger() -> Any:
    mod = _state_module()
    return getattr(mod, "logger", _FALLBACK_LOGGER) if mod is not None else _FALLBACK_LOGGER


def _facade_time() -> Any:
    mod = _state_module()
    return getattr(mod, "time", _stdlib_time) if mod is not None else _stdlib_time


def _resolve_lock_timeout(timeout: Optional[float]) -> float:
    if timeout is not None:
        return timeout
    mod = _state_module()
    if mod is not None:
        return float(getattr(mod, "DEFAULT_LOCK_TIMEOUT", _DEFAULT_LOCK_TIMEOUT))
    return _DEFAULT_LOCK_TIMEOUT


class RWLock:
    """Reader/writer lock implementation.

    Allow concurrent reads but exclusive writes.
    Writers wait for all readers; readers wait for writers.
    """

    def __init__(self) -> None:
        self._read_ready = threading.Condition(threading.Lock())
        self._readers = 0
        self._writers_waiting = 0
        self._writer_active = False

    def acquire_read(self, timeout: Optional[float] = None) -> bool:
        """Acquire a read lock; ``timeout <= 0`` performs a non-blocking try-acquire."""
        resolved_timeout = _resolve_lock_timeout(timeout)
        if resolved_timeout <= 0:
            with self._read_ready:
                if self._writer_active or self._writers_waiting > 0:
                    return False
                self._readers += 1
            return True
        clock = _facade_time()
        deadline = clock.time() + resolved_timeout
        with self._read_ready:
            while self._writer_active or self._writers_waiting > 0:
                remaining = deadline - clock.time()
                if remaining <= 0:
                    return False
                if not self._read_ready.wait(timeout=remaining):
                    return False
            self._readers += 1
        return True

    def release_read(self) -> None:
        """Release a read lock."""
        with self._read_ready:
            self._readers -= 1
            if self._readers == 0:
                self._read_ready.notify_all()

    def acquire_write(self, timeout: Optional[float] = None) -> bool:
        """Acquire a write lock; ``timeout <= 0`` performs a non-blocking try-acquire."""
        resolved_timeout = _resolve_lock_timeout(timeout)
        if resolved_timeout <= 0:
            with self._read_ready:
                if self._readers > 0 or self._writer_active:
                    return False
                self._writer_active = True
            return True
        clock = _facade_time()
        deadline = clock.time() + resolved_timeout
        with self._read_ready:
            self._writers_waiting += 1
            try:
                while self._readers > 0 or self._writer_active:
                    remaining = deadline - clock.time()
                    if remaining <= 0:
                        return False
                    if not self._read_ready.wait(timeout=remaining):
                        return False
                self._writer_active = True
            finally:
                self._writers_waiting -= 1
        return True

    def release_write(self) -> None:
        """Release a write lock."""
        with self._read_ready:
            self._writer_active = False
            self._read_ready.notify_all()

    @contextmanager
    def read_lock(self, timeout: Optional[float] = None, name: str = "unknown"):
        """Read-lock context manager; ``timeout <= 0`` probes without blocking or error logging."""
        resolved_timeout = _resolve_lock_timeout(timeout)
        if not self.acquire_read(resolved_timeout):
            if resolved_timeout > 0:
                _facade_logger().error(
                    f"Failed to acquire read lock '{name}' within {resolved_timeout}s"
                )
            raise TimeoutError(
                f"Failed to acquire read lock '{name}' within {resolved_timeout}s"
            )
        try:
            yield
        finally:
            self.release_read()

    @contextmanager
    def write_lock(self, timeout: Optional[float] = None, name: str = "unknown"):
        """Write-lock context manager; ``timeout <= 0`` probes without blocking or error logging."""
        resolved_timeout = _resolve_lock_timeout(timeout)
        if not self.acquire_write(resolved_timeout):
            if resolved_timeout > 0:
                _facade_logger().error(
                    f"Failed to acquire write lock '{name}' within {resolved_timeout}s"
                )
            raise TimeoutError(
                f"Failed to acquire write lock '{name}' within {resolved_timeout}s"
            )
        try:
            yield
        finally:
            self.release_write()


@contextmanager
def timed_lock(
    lock: threading.Lock,
    timeout: Optional[float] = None,
    name: str = "unknown",
):
    """Context manager for timed lock acquisition.

    Args:
        lock: Lock to acquire.
        timeout: Timeout in seconds.
        name: Lock name for logging.

    Raises:
        TimeoutError: If acquisition exceeds timeout.
    """
    resolved_timeout = _resolve_lock_timeout(timeout)
    acquired = lock.acquire(timeout=resolved_timeout)
    if not acquired:
        _facade_logger().error(
            "Failed to acquire lock '{}' within {}s - possible deadlock detected",
            name,
            resolved_timeout,
        )
        raise TimeoutError(
            f"Failed to acquire lock '{name}' within {resolved_timeout}s"
        )
    try:
        yield
    finally:
        lock.release()


class PluginRuntimeRegistry:
    """Owns plugin metadata/host/handler tables, lifecycle records, frozen state, RWLocks, and snapshot cache."""

    def __init__(
        self,
        *,
        on_invalidate_snapshot_cache: Optional[Callable[[Optional[str]], None]] = None,
    ) -> None:
        self._on_invalidate_snapshot_cache = on_invalidate_snapshot_cache

        # Unified lifecycle state-machine records (lock level 5).
        self._lifecycle_lock = threading.RLock()
        self._records: Dict[str, PluginRuntimeRecord] = {}

        # In-memory freeze storage.
        self._frozen_states: Dict[str, bytes] = {}
        self._frozen_states_lock = threading.Lock()

        # Track manually frozen plugins.
        self._frozen_plugins: Set[str] = set()
        self._frozen_plugins_lock = threading.Lock()

        self._plugins: Dict[str, Dict[str, Any]] = {}
        self.plugin_instances: Dict[str, Any] = {}
        self.event_handlers: Dict[str, EventHandler] = {}
        self.plugin_status: Dict[str, Dict[str, Any]] = {}
        self._plugin_hosts: Dict[str, Any] = {}
        self.plugin_status_lock = threading.Lock()

        # Reader/writer locks for concurrent reads.
        self._plugins_rwlock = RWLock()
        self._plugin_hosts_rwlock = RWLock()
        self._event_handlers_rwlock = RWLock()

        # Snapshot caching reduces lock contention.
        self._snapshot_cache_lock = threading.Lock()
        self._snapshot_cache: Dict[str, Dict[str, Any]] = {
            "plugins": {"data": None, "timestamp": 0.0},
            "hosts": {"data": None, "timestamp": 0.0},
            "handlers": {"data": None, "timestamp": 0.0},
        }
        self._snapshot_cache_ttl: float = 0.5  # 500 ms cache TTL.
        # Increment generation on invalidation; readers capture it before snapshotting and refuse
        # stale cache writes if an intervening mutation changed generations.
        self._snapshot_cache_gen: Dict[str, int] = {
            key: 0 for key in self._snapshot_cache
        }

    def _prune_orphaned_records_locked(self) -> None:
        """Drop stale records when test harnesses rebind ``plugins`` / ``plugin_hosts`` to ``{}``."""
        plugins_obj = self._plugins
        hosts_obj = self._plugin_hosts
        has_plugins_dict = isinstance(plugins_obj, dict)
        has_hosts_dict = isinstance(hosts_obj, dict)
        for pid in list(self._records.keys()):
            in_plugins = has_plugins_dict and pid in plugins_obj
            in_hosts = has_hosts_dict and pid in hosts_obj
            if not in_plugins and not in_hosts:
                self._records.pop(pid, None)

    @property
    def plugins(self) -> Dict[str, Dict[str, Any]]:
        return self._plugins

    @plugins.setter
    def plugins(self, value: Dict[str, Dict[str, Any]]) -> None:
        self._plugins = value
        if isinstance(value, dict) and not value:
            with self._lifecycle_lock:
                self._prune_orphaned_records_locked()

    @property
    def plugin_hosts(self) -> Dict[str, Any]:
        return self._plugin_hosts

    @plugin_hosts.setter
    def plugin_hosts(self, value: Dict[str, Any]) -> None:
        self._plugin_hosts = value
        if isinstance(value, dict) and not value:
            with self._lifecycle_lock:
                self._prune_orphaned_records_locked()

    # RWLock write contexts for mutations.
    @contextmanager
    def acquire_plugins_write_lock(self, timeout: Optional[float] = None):
        """Acquire plugins write lock for mutations."""
        with self._plugins_rwlock.write_lock(timeout, "plugins_write"):
            try:
                yield
            finally:
                self._mark_snapshot_cache_invalidated("plugins")

    @contextmanager
    def acquire_plugin_hosts_write_lock(self, timeout: Optional[float] = None):
        """Acquire plugin_hosts write lock for mutations."""
        with self._plugin_hosts_rwlock.write_lock(timeout, "plugin_hosts_write"):
            try:
                yield
            finally:
                self._mark_snapshot_cache_invalidated("hosts")

    @contextmanager
    def acquire_event_handlers_write_lock(self, timeout: Optional[float] = None):
        """Acquire event_handlers write lock for mutations."""
        with self._event_handlers_rwlock.write_lock(timeout, "event_handlers_write"):
            try:
                yield
            finally:
                self._mark_snapshot_cache_invalidated("handlers")

    # RWLock read contexts for reads.
    @contextmanager
    def acquire_plugins_read_lock(self, timeout: Optional[float] = None):
        """Acquire plugins read lock for concurrent reads."""
        with self._plugins_rwlock.read_lock(timeout, "plugins_read"):
            yield

    @contextmanager
    def acquire_plugin_hosts_read_lock(self, timeout: Optional[float] = None):
        """Acquire ``plugin_hosts`` read lock for concurrent reads.

        Passing ``timeout=0`` performs a strict non-blocking try-acquire that
        immediately raises ``TimeoutError`` if a writer is active or waiting.
        """
        with self._plugin_hosts_rwlock.read_lock(timeout, "plugin_hosts_read"):
            yield

    @contextmanager
    def acquire_event_handlers_read_lock(self, timeout: Optional[float] = None):
        """Acquire event_handlers read lock for concurrent reads."""
        with self._event_handlers_rwlock.read_lock(timeout, "event_handlers_read"):
            yield

    def get_plugins_snapshot(self, timeout: float = 2.0) -> Dict[str, Dict[str, Any]]:
        """Snapshot plugins using reader/writer read locks, allowing concurrent reads."""
        if not self._plugins_rwlock.acquire_read(timeout=timeout):
            _facade_logger().warning(
                "Failed to acquire plugins read lock within {}s, returning empty snapshot",
                timeout,
            )
            return {}
        try:
            return dict(self.plugins)
        finally:
            self._plugins_rwlock.release_read()

    def get_plugin_hosts_snapshot(self, timeout: float = 2.0) -> Dict[str, Any]:
        """Snapshot plugin_hosts using reader/writer read locks, allowing concurrent reads."""
        if not self._plugin_hosts_rwlock.acquire_read(timeout=timeout):
            _facade_logger().warning(
                "Failed to acquire plugin_hosts read lock within {}s, returning empty snapshot",
                timeout,
            )
            return {}
        try:
            return dict(self.plugin_hosts)
        finally:
            self._plugin_hosts_rwlock.release_read()

    def get_event_handlers_snapshot(self, timeout: float = 2.0) -> Dict[str, EventHandler]:
        """Snapshot event_handlers using reader/writer read locks, allowing concurrent reads."""
        if not self._event_handlers_rwlock.acquire_read(timeout=timeout):
            _facade_logger().warning(
                "Failed to acquire event_handlers read lock within {}s, returning empty snapshot",
                timeout,
            )
            return {}
        try:
            return dict(self.event_handlers)
        finally:
            self._event_handlers_rwlock.release_read()

    def _snapshot_cache_generation(self, cache_type: str) -> int:
        with self._snapshot_cache_lock:
            return self._snapshot_cache_gen[cache_type]

    def get_event_handlers_revision(self) -> int:
        """Increment on entry registration/removal, including dynamic enablement, not execution.

        Acquire only the short snapshot-cache lock, never handler RWLocks; safe synchronously on
        event loops.
        """
        return self._snapshot_cache_generation("handlers")

    def _store_snapshot_cache(
        self,
        cache_type: str,
        snapshot: Dict[str, Any],
        now: float,
        generation: int,
    ) -> None:
        """Cache snapshots only if no invalidation occurred while collecting them."""
        with self._snapshot_cache_lock:
            if self._snapshot_cache_gen[cache_type] != generation:
                return
            self._snapshot_cache[cache_type]["data"] = snapshot
            self._snapshot_cache[cache_type]["timestamp"] = now

    def _get_snapshot_nowait_with_freshness(
        self,
        cache_type: str,
        rwlock: RWLock,
        source: Dict[str, Any],
    ) -> Tuple[Optional[Dict[str, Any]], bool]:
        """Non-blocking cached snapshot returning ``(snapshot, is_fresh)``.

        Returns ``(dict(snapshot), True)`` when served from a non-invalidated,
        in-TTL cache entry or freshly read via a non-blocking read lock.
        Returns ``(dict(cached), False)`` when write-lock contention prevents
        refreshing an invalidated or expired cache entry, or ``(None, False)``
        when contended with a cold cache. Contention never poisons shared caches.
        """
        clock = _facade_time()
        now = clock.time()
        with self._snapshot_cache_lock:
            cache = self._snapshot_cache[cache_type]
            cached = cache["data"]
            if (
                cached is not None
                and cache["timestamp"] > 0.0
                and (now - cache["timestamp"]) < self._snapshot_cache_ttl
            ):
                return dict(cached), True
            generation = self._snapshot_cache_gen[cache_type]
        if not rwlock.acquire_read(timeout=0):
            return (dict(cached), False) if cached is not None else (None, False)
        try:
            snapshot = dict(source)
            captured_at = clock.time()
        finally:
            rwlock.release_read()
        self._store_snapshot_cache(cache_type, snapshot, captured_at, generation)
        return dict(snapshot), True

    def _get_snapshot_nowait(
        self,
        cache_type: str,
        rwlock: RWLock,
        source: Dict[str, Any],
    ) -> Optional[Dict[str, Any]]:
        """Cached snapshots never wait for RWLocks and are safe on event-loop threads.

        Return fresh cache immediately; otherwise try a nonblocking read lock once and refresh on
        success. If writers hold/queue the lock, return prior possibly stale snapshots, or None if
        never cached. Contention never stores empty dictionaries in shared caches.
        """
        snapshot, _is_fresh = self._get_snapshot_nowait_with_freshness(
            cache_type, rwlock, source
        )
        return snapshot

    def get_plugins_snapshot_nowait(self) -> Optional[Dict[str, Dict[str, Any]]]:
        """Nonwaiting plugins snapshot; see _get_snapshot_nowait semantics."""
        return self._get_snapshot_nowait("plugins", self._plugins_rwlock, self.plugins)

    def get_plugins_snapshot_nowait_with_freshness(
        self,
    ) -> Tuple[Optional[Dict[str, Dict[str, Any]]], bool]:
        """Nonwaiting plugins snapshot with freshness flag; see _get_snapshot_nowait_with_freshness."""
        return self._get_snapshot_nowait_with_freshness(
            "plugins", self._plugins_rwlock, self.plugins
        )

    def _get_snapshot_cached_with_freshness(
        self,
        cache_type: str,
        rwlock: RWLock,
        source: Dict[str, Any],
        *,
        timeout: float,
        force: bool,
        label: str,
    ) -> Tuple[Dict[str, Any], bool]:
        """Cached snapshot helper returning ``(snapshot, is_fresh)`` without poisoning cache.

        Returns ``(dict(snapshot), True)`` when served from a non-invalidated,
        in-TTL cache entry or freshly read under the read lock. Returns
        ``(stale_or_empty, False)`` when read-lock acquisition times out so
        callers can distinguish an unresolved lookup from a confirmed empty table.
        """
        clock = _facade_time()
        now = clock.time()
        with self._snapshot_cache_lock:
            cache = self._snapshot_cache[cache_type]
            cached = cache["data"]
            if (
                not force
                and cached is not None
                and cache["timestamp"] > 0.0
                and (now - cache["timestamp"]) < self._snapshot_cache_ttl
            ):
                return dict(cached), True
            generation = self._snapshot_cache_gen[cache_type]

        if not rwlock.acquire_read(timeout=timeout):
            stale_snapshot: Optional[Dict[str, Any]] = None
            if not force:
                with self._snapshot_cache_lock:
                    cache = self._snapshot_cache[cache_type]
                    if cache["data"] is not None and cache["timestamp"] > 0.0:
                        stale_snapshot = dict(cache["data"])
            if stale_snapshot is not None:
                _facade_logger().warning(
                    "Failed to acquire {} read lock within {}s, skipping cache update and returning stale cached snapshot",
                    label,
                    timeout,
                )
                return stale_snapshot, False
            _facade_logger().warning(
                "Failed to acquire {} read lock within {}s, skipping cache update and returning empty snapshot",
                label,
                timeout,
            )
            return {}, False

        try:
            snapshot = dict(source)
            captured_at = clock.time()
        finally:
            rwlock.release_read()

        self._store_snapshot_cache(cache_type, snapshot, captured_at, generation)
        return dict(snapshot), True

    def _get_snapshot_cached(
        self,
        cache_type: str,
        rwlock: RWLock,
        source: Dict[str, Any],
        *,
        timeout: float,
        force: bool,
        label: str,
    ) -> Dict[str, Any]:
        """Cached snapshot helper that never poisons the shared cache on lock timeout."""
        snapshot, _is_fresh = self._get_snapshot_cached_with_freshness(
            cache_type,
            rwlock,
            source,
            timeout=timeout,
            force=force,
            label=label,
        )
        return snapshot

    def get_plugins_snapshot_cached(
        self,
        timeout: float = 2.0,
        force: bool = False,
    ) -> Dict[str, Dict[str, Any]]:
        """Cached plugins snapshot reducing contention."""
        return self._get_snapshot_cached(
            "plugins",
            self._plugins_rwlock,
            self.plugins,
            timeout=timeout,
            force=force,
            label="plugins",
        )

    def get_plugins_snapshot_cached_with_freshness(
        self,
        timeout: float = 2.0,
        force: bool = False,
    ) -> Tuple[Dict[str, Dict[str, Any]], bool]:
        """Cached plugins snapshot with freshness flag; see _get_snapshot_cached_with_freshness."""
        return self._get_snapshot_cached_with_freshness(
            "plugins",
            self._plugins_rwlock,
            self.plugins,
            timeout=timeout,
            force=force,
            label="plugins",
        )

    def get_plugin_hosts_snapshot_cached(
        self,
        timeout: float = 2.0,
        force: bool = False,
    ) -> Dict[str, Any]:
        """Cached plugin_hosts snapshot reducing contention."""
        return self._get_snapshot_cached(
            "hosts",
            self._plugin_hosts_rwlock,
            self.plugin_hosts,
            timeout=timeout,
            force=force,
            label="plugin_hosts",
        )

    def get_plugin_hosts_snapshot_cached_with_freshness(
        self,
        timeout: float = 2.0,
        force: bool = False,
    ) -> Tuple[Dict[str, Any], bool]:
        """Cached plugin_hosts snapshot with freshness flag; see _get_snapshot_cached_with_freshness."""
        return self._get_snapshot_cached_with_freshness(
            "hosts",
            self._plugin_hosts_rwlock,
            self.plugin_hosts,
            timeout=timeout,
            force=force,
            label="plugin_hosts",
        )

    def get_plugin_hosts_snapshot_nowait(self) -> Optional[Dict[str, Any]]:
        """Nonwaiting plugin_hosts snapshot; see _get_snapshot_nowait semantics."""
        return self._get_snapshot_nowait("hosts", self._plugin_hosts_rwlock, self.plugin_hosts)

    def get_plugin_hosts_snapshot_nowait_with_freshness(
        self,
    ) -> Tuple[Optional[Dict[str, Any]], bool]:
        """Nonwaiting plugin_hosts snapshot with freshness flag; see _get_snapshot_nowait_with_freshness."""
        return self._get_snapshot_nowait_with_freshness(
            "hosts", self._plugin_hosts_rwlock, self.plugin_hosts
        )

    def get_event_handlers_snapshot_cached(
        self,
        timeout: float = 2.0,
        force: bool = False,
    ) -> Dict[str, EventHandler]:
        """Cached event_handlers snapshot reducing contention."""
        return self._get_snapshot_cached(
            "handlers",
            self._event_handlers_rwlock,
            self.event_handlers,
            timeout=timeout,
            force=force,
            label="event_handlers",
        )

    def get_event_handlers_snapshot_cached_with_freshness(
        self,
        timeout: float = 2.0,
        force: bool = False,
    ) -> Tuple[Dict[str, EventHandler], bool]:
        """Cached event_handlers snapshot with freshness flag; see _get_snapshot_cached_with_freshness."""
        return self._get_snapshot_cached_with_freshness(
            "handlers",
            self._event_handlers_rwlock,
            self.event_handlers,
            timeout=timeout,
            force=force,
            label="event_handlers",
        )

    def _mark_snapshot_cache_invalidated(self, cache_type: Optional[str] = None) -> None:
        """Mark snapshot cache entries invalidated and bump their generation counters."""
        with self._snapshot_cache_lock:
            if cache_type is None:
                for key in self._snapshot_cache:
                    self._snapshot_cache[key]["timestamp"] = 0.0
                    self._snapshot_cache_gen[key] += 1
            elif cache_type in self._snapshot_cache:
                self._snapshot_cache[cache_type]["timestamp"] = 0.0
                self._snapshot_cache_gen[cache_type] += 1

    def invalidate_snapshot_cache(self, cache_type: Optional[str] = None) -> None:
        """Invalidate snapshot caches.

        Args:
            cache_type: plugins/hosts/handlers, or None for all.
        """
        self._mark_snapshot_cache_invalidated(cache_type)

    def _notify_invalidate_snapshot_cache(self, cache_type: Optional[str] = None) -> None:
        if self._on_invalidate_snapshot_cache is not None:
            self._on_invalidate_snapshot_cache(cache_type)
        else:
            self.invalidate_snapshot_cache(cache_type)

    def register_event_handler(
        self,
        plugin_id: str,
        handler: EventHandler,
        *,
        entry_id: Optional[str] = None,
        event_type: Optional[str] = None,
        invalidate_cache: bool = True,
    ) -> None:
        """Register an event handler for ``plugin_id`` and optionally invalidate handlers cache."""
        meta = getattr(handler, "meta", None)
        resolved_event_type = event_type or getattr(meta, "event_type", None) or "plugin_entry"
        resolved_entry_id = entry_id if entry_id is not None else getattr(meta, "id", None)
        if not isinstance(plugin_id, str) or not plugin_id:
            raise ValueError("plugin_id is required")
        if not isinstance(resolved_entry_id, str) or not resolved_entry_id:
            raise ValueError("handler.meta.id is required")

        with self.acquire_event_handlers_write_lock():
            if resolved_event_type == "plugin_entry":
                self.event_handlers[f"{plugin_id}.{resolved_entry_id}"] = handler
                self.event_handlers[f"{plugin_id}:plugin_entry:{resolved_entry_id}"] = handler
            else:
                self.event_handlers[f"{plugin_id}:{resolved_event_type}:{resolved_entry_id}"] = handler
        if invalidate_cache:
            self._notify_invalidate_snapshot_cache("handlers")

    def unregister_event_handler(
        self,
        plugin_id: str,
        entry_id: str,
        event_type: str = "plugin_entry",
        *,
        invalidate_cache: bool = True,
    ) -> None:
        """Unregister an event handler for ``plugin_id`` and optionally invalidate handlers cache."""
        if not isinstance(plugin_id, str) or not plugin_id:
            raise ValueError("plugin_id is required")
        if not isinstance(entry_id, str) or not entry_id:
            raise ValueError("entry_id is required")

        with self.acquire_event_handlers_write_lock():
            if event_type == "plugin_entry":
                self.event_handlers.pop(f"{plugin_id}.{entry_id}", None)
                self.event_handlers.pop(f"{plugin_id}:plugin_entry:{entry_id}", None)
            else:
                self.event_handlers.pop(f"{plugin_id}:{event_type}:{entry_id}", None)
        if invalidate_cache:
            self._notify_invalidate_snapshot_cache("handlers")

    def unregister_plugin_event_handlers(
        self,
        plugin_id: str,
        *,
        invalidate_cache: bool = True,
    ) -> int:
        """Remove all registered event handlers belonging to ``plugin_id``."""
        if not isinstance(plugin_id, str) or not plugin_id:
            return 0
        prefix_dot = f"{plugin_id}."
        prefix_colon = f"{plugin_id}:"
        removed = 0
        with self.acquire_event_handlers_write_lock():
            keys_to_remove = [
                key
                for key in list(self.event_handlers.keys())
                if key.startswith(prefix_dot) or key.startswith(prefix_colon)
            ]
            for key in keys_to_remove:
                del self.event_handlers[key]
                removed += 1
        if removed > 0 and invalidate_cache:
            self._notify_invalidate_snapshot_cache("handlers")
        return removed

    @contextmanager
    def acquire_locks_in_order(self, *lock_names: str, timeout: Optional[float] = None):
        """Acquire multiple write locks in fixed order to prevent deadlocks.

        Args:
            lock_names: Names in required plugins/hosts/handlers order.
            timeout: Acquisition timeout per lock.
        """
        resolved_timeout = _resolve_lock_timeout(timeout)
        lock_map = {
            "plugins": self._plugins_rwlock,
            "hosts": self._plugin_hosts_rwlock,
            "handlers": self._event_handlers_rwlock,
        }

        for name in lock_names:
            if name not in _LOCK_ORDER:
                raise ValueError(f"Unknown lock name: {name}")

        sorted_names = sorted(lock_names, key=lambda n: _LOCK_ORDER[n])
        if list(lock_names) != sorted_names:
            _facade_logger().warning(
                "Lock acquisition order violation detected! Expected: {}, Got: {}",
                sorted_names,
                list(lock_names),
            )
            raise RuntimeError(
                f"Lock order violation: {list(lock_names)} should be {sorted_names}"
            )

        acquired_locks: List[tuple[str, RWLock]] = []
        entered_body = False
        try:
            for name in lock_names:
                rwlock = lock_map[name]
                if not rwlock.acquire_write(timeout=resolved_timeout):
                    _facade_logger().error(
                        "Failed to acquire {} lock within {}s",
                        name,
                        resolved_timeout,
                    )
                    raise TimeoutError(
                        f"Failed to acquire {name} lock within {resolved_timeout}s"
                    )
                acquired_locks.append((name, rwlock))
            entered_body = True
            yield
        finally:
            # Invalidate caches before releasing write locks in reverse order.
            for name, rwlock in reversed(acquired_locks):
                if entered_body:
                    try:
                        self._mark_snapshot_cache_invalidated(name)
                    except Exception:
                        pass
                try:
                    rwlock.release_write()
                except Exception:
                    pass

    def clear_inherited_host_references(self) -> None:
        """Drop parent-only host references without acquiring inherited locks after fork."""
        self._lifecycle_lock = threading.RLock()
        if isinstance(self._plugin_hosts, dict):
            self._plugin_hosts.clear()
        plugins_dict = self._plugins if isinstance(self._plugins, dict) else {}
        for rec in list(self._records.values()):
            rec.execution_handle = None
            rec.execution_mode = None
            rec.pool_id = None
            rec.wake_inflight = None
            if rec.state in _ACTIVE_LIFECYCLE_STATES:
                rec.state = (
                    PluginLifecycleState.REGISTERED
                    if rec.plugin_id in plugins_dict
                    else PluginLifecycleState.UNLOADED
                )
                rec.pending_load_recovery = False
            elif rec.state is PluginLifecycleState.FAILED and rec.pending_load_recovery:
                rec.pending_load_recovery = False
                if rec.plugin_id in plugins_dict:
                    rec.state = PluginLifecycleState.REGISTERED
                    rec.last_error = None

    def save_frozen_state_memory(self, plugin_id: str, state_data: bytes) -> None:
        """Store plugin frozen state in memory."""
        with self._frozen_states_lock:
            self._frozen_states[plugin_id] = state_data

    def get_frozen_state_memory(self, plugin_id: str) -> Optional[bytes]:
        """Get plugin frozen state from memory."""
        with self._frozen_states_lock:
            return self._frozen_states.get(plugin_id)

    def clear_frozen_state_memory(self, plugin_id: str) -> None:
        """Clear plugin frozen state from memory."""
        with self._frozen_states_lock:
            self._frozen_states.pop(plugin_id, None)

    def has_frozen_state_memory(self, plugin_id: str) -> bool:
        """Check whether plugin frozen state exists in memory."""
        with self._frozen_states_lock:
            return plugin_id in self._frozen_states

    def mark_plugin_frozen(self, plugin_id: str) -> None:
        """Mark plugin as manually frozen and synchronize its runtime record."""
        pid = str(plugin_id or "").strip()
        if not pid:
            return
        now = _facade_time().time()
        with self._lifecycle_lock:
            with self._frozen_plugins_lock:
                self._frozen_plugins.add(pid)
            rec = self._ensure_record_locked(pid)
            rec.pending_load_recovery = False
            if rec.state is not PluginLifecycleState.FROZEN:
                rec.state = PluginLifecycleState.FROZEN
                rec.lifecycle_generation += 1
            rec.updated_at = now

    def unmark_plugin_frozen(self, plugin_id: str) -> None:
        """Clear manual-freeze marker and transition a ``FROZEN`` record back to non-frozen."""
        pid = str(plugin_id or "").strip()
        if not pid:
            return
        in_plugins: Optional[bool] = None
        if self._plugins_rwlock.acquire_read(timeout=0):
            try:
                in_plugins = isinstance(self._plugins, dict) and pid in self._plugins
            finally:
                self._plugins_rwlock.release_read()
        now = _facade_time().time()
        with self._lifecycle_lock:
            with self._frozen_plugins_lock:
                self._frozen_plugins.discard(pid)
            rec = self._records.get(pid)
            if rec is not None and rec.state is PluginLifecycleState.FROZEN:
                if in_plugins is True:
                    rec.state = PluginLifecycleState.REGISTERED
                elif in_plugins is False:
                    rec.state = PluginLifecycleState.UNLOADED
                else:
                    rec.state = PluginLifecycleState.STOPPED
                rec.lifecycle_generation += 1
                rec.updated_at = now

    def is_plugin_frozen(self, plugin_id: str) -> bool:
        """Check whether a plugin is manually frozen."""
        with self._frozen_plugins_lock:
            return plugin_id in self._frozen_plugins

    def get_frozen_plugins(self) -> List[str]:
        """List all manually frozen plugin IDs."""
        with self._frozen_plugins_lock:
            return list(self._frozen_plugins)

    # ── Unified lifecycle state machine & transactional registry API ────────

    @staticmethod
    def _normalize_plugin_id(plugin_id: str) -> str:
        pid = str(plugin_id or "").strip()
        if not pid:
            raise ValueError("plugin_id must be a non-empty string")
        return pid

    def _ensure_record_locked(self, plugin_id: str) -> PluginRuntimeRecord:
        rec = self._records.get(plugin_id)
        if rec is None:
            rec = PluginRuntimeRecord(plugin_id=plugin_id)
            self._records[plugin_id] = rec
        return rec

    def _apply_meta_state_locked(
        self,
        plugin_id: str,
        meta: Dict[str, Any],
        *,
        target_state: Optional[PluginLifecycleState] = None,
        error: Optional[str] = None,
        prev_load_failed: bool = False,
        has_attached_host: Optional[bool] = None,
    ) -> PluginRuntimeRecord:
        rec = self._ensure_record_locked(plugin_id)
        now = _facade_time().time()
        prev_state = rec.state
        with self._frozen_plugins_lock:
            manually_frozen = plugin_id in self._frozen_plugins
        if target_state is not None:
            rec.state = target_state
            rec.pending_load_recovery = False
            if target_state is not PluginLifecycleState.FROZEN and manually_frozen:
                with self._frozen_plugins_lock:
                    self._frozen_plugins.discard(plugin_id)
        elif rec.state in _ACTIVE_LIFECYCLE_STATES:
            # Metadata refresh for an active plugin never downgrades its running state.
            rec.pending_load_recovery = False
        elif manually_frozen:
            rec.state = PluginLifecycleState.FROZEN
            rec.pending_load_recovery = False
        elif meta.get("runtime_load_state") == "failed":
            rec.state = PluginLifecycleState.FAILED
            rec.pending_load_recovery = False
        elif self._awaits_wake_locked(rec) and (
            meta.get("runtime_enabled") is False
            or meta.get("runtime_auto_start") is False
            or meta.get("runtime_source_missing") is True
        ):
            rec.state = PluginLifecycleState.REGISTERED
            rec.pending_load_recovery = False
        elif rec.state is PluginLifecycleState.UNLOADED:
            rec.state = PluginLifecycleState.REGISTERED
            rec.pending_load_recovery = False
        elif rec.state is PluginLifecycleState.FAILED and (
            prev_load_failed or rec.pending_load_recovery
        ):
            if rec.execution_handle is None and not has_attached_host:
                rec.state = PluginLifecycleState.REGISTERED
                rec.pending_load_recovery = False
            elif error is None:
                rec.pending_load_recovery = True
            else:
                rec.pending_load_recovery = False
        elif rec.state is not PluginLifecycleState.FAILED:
            rec.pending_load_recovery = False
        if error is not None:
            rec.last_error = error
        elif meta.get("runtime_load_state") == "failed":
            msg = meta.get("runtime_load_error_message")
            if isinstance(msg, str) and msg:
                rec.last_error = msg
        elif rec.state in (
            PluginLifecycleState.REGISTERED,
            PluginLifecycleState.STANDBY,
            PluginLifecycleState.RUNNING,
        ):
            rec.last_error = None
        if rec.state is not prev_state:
            rec.lifecycle_generation += 1
        rec.updated_at = now
        return rec

    def get_lifecycle_state(self, plugin_id: str) -> PluginLifecycleState:
        """Return the current lifecycle state for ``plugin_id`` (``UNLOADED`` if unknown)."""
        pid = str(plugin_id or "").strip()
        if not pid:
            return PluginLifecycleState.UNLOADED
        with self._lifecycle_lock:
            rec = self._records.get(pid)
            return rec.state if rec is not None else PluginLifecycleState.UNLOADED

    def get_lifecycle_state_nowait(self, plugin_id: str) -> Optional[PluginLifecycleState]:
        """Non-blocking read of ``plugin_id``'s lifecycle state; returns ``None`` if locked or unknown."""
        pid = str(plugin_id or "").strip()
        if not pid:
            return None
        if not self._lifecycle_lock.acquire(blocking=False):
            return None
        try:
            rec = self._records.get(pid)
            return rec.state if rec is not None else None
        finally:
            self._lifecycle_lock.release()

    def get_lifecycle_states_snapshot_nowait(self) -> Optional[Dict[str, PluginLifecycleState]]:
        """Non-blocking snapshot of all tracked lifecycle states; returns ``None`` if lock is contended."""
        if not self._lifecycle_lock.acquire(blocking=False):
            return None
        try:
            return {pid: rec.state for pid, rec in self._records.items()}
        finally:
            self._lifecycle_lock.release()

    def get_record(self, plugin_id: str) -> Optional[PluginRuntimeRecord]:
        """Return a defensive copy of ``plugin_id``'s runtime record, or ``None``."""
        pid = str(plugin_id or "").strip()
        if not pid:
            return None
        with self._lifecycle_lock:
            rec = self._records.get(pid)
            return rec.snapshot() if rec is not None else None

    def list_records(self) -> Dict[str, PluginRuntimeRecord]:
        """Return defensive copies of all tracked ``PluginRuntimeRecord`` instances."""
        with self._lifecycle_lock:
            return {pid: rec.snapshot() for pid, rec in self._records.items()}

    def get_lifecycle_generation(self, plugin_id: str) -> int:
        """Return the monotonic lifecycle generation counter for ``plugin_id``."""
        pid = str(plugin_id or "").strip()
        if not pid:
            return 0
        with self._lifecycle_lock:
            rec = self._records.get(pid)
            return rec.lifecycle_generation if rec is not None else 0

    def get_stop_generation(self, plugin_id: str) -> int:
        """Return the monotonic manual-stop generation counter for ``plugin_id``."""
        pid = str(plugin_id or "").strip()
        if not pid:
            return 0
        with self._lifecycle_lock:
            rec = self._records.get(pid)
            return rec.stop_generation if rec is not None else 0

    def is_manually_stopped(self, plugin_id: str) -> bool:
        """Return True when ``plugin_id`` was explicitly stopped by the user."""
        pid = str(plugin_id or "").strip()
        if not pid:
            return False
        with self._lifecycle_lock:
            rec = self._records.get(pid)
            return bool(rec.manually_stopped) if rec is not None else False

    @staticmethod
    def _is_host_alive(host: Any) -> bool:
        """Return False when ``host.is_alive()`` reports an exited process or raises."""
        is_alive_fn = getattr(host, "is_alive", None)
        if callable(is_alive_fn):
            try:
                return bool(is_alive_fn())
            except Exception:
                return False
        return True

    @staticmethod
    def _extract_host_exitcode(host: Any) -> Optional[int]:
        proc = getattr(host, "process", None)
        raw = getattr(proc, "exitcode", None) if proc is not None else None
        if isinstance(raw, int) and not isinstance(raw, bool):
            return raw
        return None

    def sync_record_with_tables(self, plugin_id: str) -> Optional[PluginRuntimeRecord]:
        """Reconcile a plugin's lifecycle record if test harnesses mutated tables in-place.

        Follows strict global lock order (1 -> 2 -> 5) and never modifies ``plugins`` or
        ``plugin_hosts`` or clears ``manually_stopped`` / ``stop_generation``.
        """
        pid = str(plugin_id or "").strip()
        if not pid:
            return None
        now = _facade_time().time()
        with self.acquire_plugins_read_lock():
            with self.acquire_plugin_hosts_read_lock():
                with self._lifecycle_lock:
                    plugins_map = self._plugins if isinstance(self._plugins, dict) else {}
                    hosts_map = self._plugin_hosts if isinstance(self._plugin_hosts, dict) else {}
                    live_host = hosts_map.get(pid)
                    has_meta = pid in plugins_map
                    rec = self._records.get(pid)
                    if live_host is not None:
                        rec = self._ensure_record_locked(pid)
                        host_alive = self._is_host_alive(live_host)
                        if not host_alive:
                            if (
                                rec.state is PluginLifecycleState.RUNNING
                                or rec.state not in _HOST_COMPATIBLE_STATES
                            ):
                                rec.execution_handle = None
                                rec.execution_mode = None
                                rec.pool_id = None
                                rec.state = PluginLifecycleState.FAILED
                                rec.lifecycle_generation += 1
                                rec.updated_at = now
                        elif rec.state not in _HOST_COMPATIBLE_STATES:
                            rec.state = PluginLifecycleState.RUNNING
                            rec.execution_handle = live_host
                            rec.execution_mode = (
                                getattr(live_host, "isolation_mode", None) or "isolated"
                            )
                            pool_id = getattr(live_host, "pool_id", None)
                            rec.pool_id = str(pool_id) if pool_id else None
                            rec.lifecycle_generation += 1
                            rec.updated_at = now
                        return rec.snapshot()
                    if rec is None:
                        return None
                    if rec.state in (
                        PluginLifecycleState.RUNNING,
                        PluginLifecycleState.FREEZING,
                        PluginLifecycleState.STOPPING,
                    ):
                        rec.execution_handle = None
                        rec.execution_mode = None
                        rec.pool_id = None
                        rec.pending_load_recovery = False
                        rec.state = (
                            PluginLifecycleState.REGISTERED
                            if has_meta
                            else PluginLifecycleState.UNLOADED
                        )
                        rec.lifecycle_generation += 1
                        rec.updated_at = now
                    elif rec.state is PluginLifecycleState.FAILED and rec.pending_load_recovery:
                        if not has_meta:
                            rec.pending_load_recovery = False
                        elif rec.execution_handle is None:
                            self._complete_deferred_load_recovery_locked(pid, rec, now)
                    return rec.snapshot()

    def check_state_consistency(self) -> List[str]:
        """Verify runtime tables and lifecycle state-machine records remain mutually consistent."""
        violations: List[str] = []
        with self.acquire_plugins_read_lock():
            with self.acquire_plugin_hosts_read_lock():
                with self._lifecycle_lock:
                    with self._frozen_plugins_lock:
                        frozen_ids = set(self._frozen_plugins)
                    plugins_map = self._plugins if isinstance(self._plugins, dict) else {}
                    hosts_map = self._plugin_hosts if isinstance(self._plugin_hosts, dict) else {}

                    for pid in sorted(plugins_map):
                        rec = self._records.get(pid)
                        if rec is None:
                            violations.append(
                                f"plugin '{pid}' is in state.plugins without a PluginRuntimeRecord"
                            )
                        elif rec.state is PluginLifecycleState.UNLOADED:
                            violations.append(
                                f"plugin '{pid}' is in state.plugins while lifecycle state is UNLOADED"
                            )

                    for pid, host in sorted(hosts_map.items()):
                        rec = self._records.get(pid)
                        if rec is None:
                            violations.append(
                                f"plugin '{pid}' is in state.plugin_hosts without a PluginRuntimeRecord"
                            )
                            continue
                        if rec.state not in _HOST_COMPATIBLE_STATES:
                            violations.append(
                                f"plugin '{pid}' is in state.plugin_hosts with incompatible state {rec.state.value}"
                            )
                        if rec.state is PluginLifecycleState.RUNNING and rec.execution_handle is not host:
                            violations.append(
                                f"plugin '{pid}' RUNNING execution_handle diverges from state.plugin_hosts"
                            )

                    for pid, rec in sorted(self._records.items()):
                        if rec.state is PluginLifecycleState.RUNNING:
                            if pid not in hosts_map:
                                violations.append(
                                    f"plugin '{pid}' lifecycle state is RUNNING but absent from state.plugin_hosts"
                                )
                            elif rec.execution_handle is not hosts_map[pid]:
                                violations.append(
                                    f"plugin '{pid}' RUNNING execution_handle does not match state.plugin_hosts"
                                )
                        elif rec.state is PluginLifecycleState.UNLOADED:
                            if pid in plugins_map:
                                violations.append(
                                    f"plugin '{pid}' lifecycle state is UNLOADED but still present in state.plugins"
                                )
                            if pid in hosts_map:
                                violations.append(
                                    f"plugin '{pid}' lifecycle state is UNLOADED but still present in state.plugin_hosts"
                                )
                            if rec.execution_handle is not None:
                                violations.append(
                                    f"plugin '{pid}' lifecycle state is UNLOADED with dangling execution_handle"
                                )

                    for pid in sorted(frozen_ids):
                        rec = self._records.get(pid)
                        if rec is None or rec.state is not PluginLifecycleState.FROZEN:
                            actual = rec.state.value if rec is not None else "missing"
                            violations.append(
                                f"plugin '{pid}' is in _frozen_plugins but lifecycle state is {actual}"
                            )
        return violations

    def transition(
        self,
        plugin_id: str,
        target_state: PluginLifecycleState,
        *,
        expected_generation: Optional[int] = None,
        expected_stop_generation: Optional[int] = None,
        expected_states: Optional[Collection[PluginLifecycleState]] = None,
        manual: bool = False,
        clear_manual_stop: bool = False,
        error: Optional[str] = None,
        allow_same_state: bool = False,
    ) -> PluginRuntimeRecord:
        """Atomically validate and apply a plugin lifecycle state transition."""
        pid = self._normalize_plugin_id(plugin_id)
        now = _facade_time().time()
        with self._lifecycle_lock:
            rec = self._ensure_record_locked(pid)
            if expected_generation is not None and rec.lifecycle_generation != int(expected_generation):
                raise LifecycleGenerationConflictError(
                    pid,
                    rec.state,
                    target_state,
                    f"expected lifecycle_generation={expected_generation}, actual={rec.lifecycle_generation}",
                )
            if expected_stop_generation is not None:
                if rec.manually_stopped or rec.stop_generation != int(expected_stop_generation):
                    raise LifecycleGenerationConflictError(
                        pid,
                        rec.state,
                        target_state,
                        (
                            f"stale stop_generation (expected={expected_stop_generation}, "
                            f"actual={rec.stop_generation}, manually_stopped={rec.manually_stopped})"
                        ),
                    )
            if expected_states is not None and rec.state not in expected_states:
                raise InvalidLifecycleTransitionError(
                    pid,
                    rec.state,
                    target_state,
                    f"current state {rec.state.value} not in allowed source states",
                )
            if not (allow_same_state and rec.state is target_state):
                allowed = _ALLOWED_LIFECYCLE_TRANSITIONS.get(rec.state, frozenset())
                if target_state not in allowed:
                    raise InvalidLifecycleTransitionError(
                        pid,
                        rec.state,
                        target_state,
                        f"transition {rec.state.value} -> {target_state.value} is not allowed",
                    )

            rec.state = target_state
            rec.pending_load_recovery = False
            rec.lifecycle_generation += 1
            rec.updated_at = now
            if error is not None:
                rec.last_error = error
            elif target_state in (
                PluginLifecycleState.RUNNING,
                PluginLifecycleState.REGISTERED,
                PluginLifecycleState.STANDBY,
            ):
                rec.last_error = None
            if manual and target_state in (
                PluginLifecycleState.STOPPING,
                PluginLifecycleState.STOPPED,
                PluginLifecycleState.FROZEN,
            ):
                rec.manually_stopped = True
                rec.stop_generation += 1
                rec.wake_schedule_generation += 1
                rec.scheduled_wake = None
                rec.last_freeze_veto = None
            if clear_manual_stop:
                rec.manually_stopped = False
            return rec.snapshot()

    def begin_start(
        self,
        plugin_id: str,
        *,
        expected_generation: Optional[int] = None,
        expected_stop_generation: Optional[int] = None,
        allow_from_frozen: bool = False,
    ) -> PluginRuntimeRecord:
        """Transition ``plugin_id`` into ``STARTING`` (callers hold operation_lock)."""
        pid = self._normalize_plugin_id(plugin_id)
        with self._lifecycle_lock:
            if not allow_from_frozen:
                with self._frozen_plugins_lock:
                    manually_frozen = pid in self._frozen_plugins
                if manually_frozen:
                    cur = self._ensure_record_locked(pid).state
                    raise InvalidLifecycleTransitionError(
                        pid,
                        cur,
                        PluginLifecycleState.STARTING,
                        "plugin is manually frozen; restore_state is required",
                    )
            return self.transition(
                pid,
                PluginLifecycleState.STARTING,
                expected_generation=expected_generation,
                expected_stop_generation=expected_stop_generation,
            )

    def begin_stop(
        self,
        plugin_id: str,
        *,
        manual: bool = False,
        expected_generation: Optional[int] = None,
        has_active_host: bool = False,
    ) -> PluginRuntimeRecord:
        """Transition into ``STOPPING`` (if active) or ``STOPPED`` (if idle).

        When ``manual=True``, increments ``stop_generation`` and sets
        ``manually_stopped=True`` atomically so any in-flight automatic wake is
        invalidated immediately.
        """
        pid = self._normalize_plugin_id(plugin_id)
        with self._lifecycle_lock:
            rec = self._ensure_record_locked(pid)
            is_active = has_active_host or rec.state in (
                PluginLifecycleState.STARTING,
                PluginLifecycleState.RUNNING,
                PluginLifecycleState.FREEZING,
            )
            with self._frozen_plugins_lock:
                manually_frozen = pid in self._frozen_plugins
            if is_active:
                target = PluginLifecycleState.STOPPING
            elif manually_frozen:
                target = PluginLifecycleState.FROZEN
            else:
                target = PluginLifecycleState.STOPPED
            if expected_generation is not None and rec.lifecycle_generation != int(expected_generation):
                raise LifecycleGenerationConflictError(
                    pid,
                    rec.state,
                    target,
                    f"expected lifecycle_generation={expected_generation}, actual={rec.lifecycle_generation}",
                )
            if has_active_host and rec.state in (
                PluginLifecycleState.UNLOADED,
                PluginLifecycleState.STOPPED,
            ):
                rec.state = PluginLifecycleState.RUNNING
            return self.transition(
                pid,
                target,
                expected_generation=expected_generation,
                manual=manual,
                allow_same_state=True,
            )

    def abort_stop(
        self,
        plugin_id: str,
        *,
        restore_manual_stop: Optional[bool] = None,
    ) -> PluginRuntimeRecord:
        """Revert ``STOPPING`` back to ``RUNNING`` if host remains attached, else finalize ``STOPPED``."""
        pid = self._normalize_plugin_id(plugin_id)
        now = _facade_time().time()
        with self.acquire_plugin_hosts_read_lock():
            with self._lifecycle_lock:
                rec = self._ensure_record_locked(pid)
                if rec.state is PluginLifecycleState.STOPPING:
                    live_host = (
                        self._plugin_hosts.get(pid)
                        if isinstance(self._plugin_hosts, dict)
                        else None
                    )
                    if live_host is not None and self._is_host_alive(live_host):
                        rec.state = PluginLifecycleState.RUNNING
                        rec.execution_handle = live_host
                        if restore_manual_stop is not None:
                            rec.manually_stopped = bool(restore_manual_stop)
                    elif live_host is not None:
                        exitcode = self._extract_host_exitcode(live_host)
                        rec.execution_handle = None
                        rec.execution_mode = None
                        rec.pool_id = None
                        rec.state = PluginLifecycleState.FAILED
                        rec.last_error = (
                            f"plugin process exited during stop (exitcode={exitcode})"
                            if exitcode is not None
                            else "plugin process exited during stop"
                        )
                        if restore_manual_stop is not None:
                            rec.manually_stopped = bool(restore_manual_stop)
                    else:
                        rec.execution_handle = None
                        rec.execution_mode = None
                        rec.pool_id = None
                        rec.state = PluginLifecycleState.STOPPED
                    rec.lifecycle_generation += 1
                    rec.updated_at = now
                return rec.snapshot()

    def begin_freeze(
        self,
        plugin_id: str,
        *,
        expected_generation: Optional[int] = None,
    ) -> PluginRuntimeRecord:
        """Transition a ``RUNNING`` plugin into ``FREEZING``."""
        return self.transition(
            plugin_id,
            PluginLifecycleState.FREEZING,
            expected_generation=expected_generation,
            expected_states=(PluginLifecycleState.RUNNING,),
        )

    def abort_freeze(
        self,
        plugin_id: str,
        *,
        error: Optional[str] = None,
    ) -> PluginRuntimeRecord:
        """Return a vetoed/failed ``FREEZING`` plugin to ``RUNNING`` if attached, else ``FAILED``/``STOPPED``."""
        pid = self._normalize_plugin_id(plugin_id)
        now = _facade_time().time()
        with self.acquire_plugin_hosts_read_lock():
            with self._lifecycle_lock:
                rec = self._ensure_record_locked(pid)
                if rec.state is PluginLifecycleState.FREEZING:
                    live_host = (
                        self._plugin_hosts.get(pid)
                        if isinstance(self._plugin_hosts, dict)
                        else None
                    )
                    if live_host is not None and self._is_host_alive(live_host):
                        rec.state = PluginLifecycleState.RUNNING
                        rec.execution_handle = live_host
                        rec.last_error = None
                    elif live_host is not None:
                        exitcode = self._extract_host_exitcode(live_host)
                        rec.execution_handle = None
                        rec.execution_mode = None
                        rec.pool_id = None
                        rec.state = PluginLifecycleState.FAILED
                        rec.last_error = error or (
                            f"plugin process exited during freeze (exitcode={exitcode})"
                            if exitcode is not None
                            else "plugin process exited during freeze"
                        )
                    else:
                        rec.execution_handle = None
                        rec.execution_mode = None
                        rec.pool_id = None
                        rec.state = (
                            PluginLifecycleState.FAILED
                            if error
                            else PluginLifecycleState.STOPPED
                        )
                        if error:
                            rec.last_error = error
                    rec.lifecycle_generation += 1
                    rec.updated_at = now
                return rec.snapshot()

    def commit_freeze(
        self,
        plugin_id: str,
        *,
        expected_host: Optional[Any] = None,
        scheduled_wake: Optional[ScheduledWakeRecord] = None,
        clear_manual_stop: bool = True,
        increment_idle_freeze_count: bool = True,
        invalidate_cache: bool = True,
    ) -> Optional[Any]:
        """Atomically detach host and transition a ``FREEZING``/``RUNNING`` plugin to ``FROZEN``."""
        pid = self._normalize_plugin_id(plugin_id)
        now = _facade_time().time()
        popped: Optional[Any] = None
        committed = False
        if not self._plugin_hosts_rwlock.acquire_write(timeout=_resolve_lock_timeout(None)):
            raise TimeoutError("Failed to acquire plugin_hosts_write lock during commit_freeze")
        try:
            existing = self._plugin_hosts.get(pid)
            if expected_host is None or existing is expected_host:
                popped = self._plugin_hosts.pop(pid, None)
            with self._lifecycle_lock:
                rec = self._ensure_record_locked(pid)
                host_matches = (
                    expected_host is None
                    or popped is not None
                    or (
                        existing is None
                        and rec.execution_handle in (None, expected_host)
                        and rec.state is PluginLifecycleState.FREEZING
                    )
                )
                if host_matches:
                    rec.execution_handle = None
                    rec.execution_mode = None
                    rec.pool_id = None
                    rec.state = PluginLifecycleState.FROZEN
                    rec.pending_load_recovery = False
                    rec.lifecycle_generation += 1
                    rec.updated_at = now
                    if clear_manual_stop:
                        rec.manually_stopped = False
                    rec.last_freeze_veto = None
                    if increment_idle_freeze_count:
                        rec.idle_freeze_count += 1
                    if scheduled_wake is not None:
                        rec.wake_schedule_generation += 1
                        rec.scheduled_wake = replace(scheduled_wake)
                    committed = True
            if popped is not None or committed:
                self._mark_snapshot_cache_invalidated("hosts")
        finally:
            self._plugin_hosts_rwlock.release_write()

        if invalidate_cache and (popped is not None or committed):
            self._notify_invalidate_snapshot_cache("hosts")
        return popped

    def mark_failed(
        self,
        plugin_id: str,
        *,
        error: Optional[str] = None,
    ) -> PluginRuntimeRecord:
        """Transition ``plugin_id`` into ``FAILED`` (preserving manual-freeze state if set)."""
        pid = self._normalize_plugin_id(plugin_id)
        with self._lifecycle_lock:
            with self._frozen_plugins_lock:
                manually_frozen = pid in self._frozen_plugins
            if manually_frozen:
                rec = self._ensure_record_locked(pid)
                rec.state = PluginLifecycleState.FROZEN
                rec.pending_load_recovery = False
                rec.last_error = error
                rec.lifecycle_generation += 1
                rec.updated_at = _facade_time().time()
                return rec.snapshot()
            return self.transition(
                pid,
                PluginLifecycleState.FAILED,
                error=error,
                allow_same_state=True,
            )

    def mark_host_exited(
        self,
        plugin_id: str,
        *,
        expected_host: Any,
        exitcode: Optional[int] = None,
        error: Optional[str] = None,
        invalidate_cache: bool = True,
    ) -> Optional[PluginRuntimeRecord]:
        """Record an unexpected exit for a ``RUNNING`` host matching ``expected_host``.

        Acquires only ``_lifecycle_lock`` (lock level 5) and never mutates
        ``plugin_hosts``, preserving stale-host detection while lifecycle getters
        immediately stop reporting ``RUNNING``.
        """
        pid = str(plugin_id or "").strip()
        if not pid or expected_host is None:
            return None
        now = _facade_time().time()
        changed = False
        with self._lifecycle_lock:
            rec = self._records.get(pid)
            if rec is None or rec.execution_handle is not expected_host:
                return None
            if rec.state is not PluginLifecycleState.RUNNING:
                return rec.snapshot()
            rec.execution_handle = None
            rec.execution_mode = None
            rec.pool_id = None
            rec.state = PluginLifecycleState.FAILED
            rec.pending_load_recovery = False
            rec.last_error = error or (
                f"plugin process exited unexpectedly (exitcode={exitcode})"
                if exitcode is not None
                else "plugin process exited unexpectedly"
            )
            rec.lifecycle_generation += 1
            rec.updated_at = now
            changed = True
            self._mark_snapshot_cache_invalidated("hosts")
            snap = rec.snapshot()
        if changed and invalidate_cache:
            self._notify_invalidate_snapshot_cache("hosts")
        return snap

    def _awaits_wake_locked(self, rec: PluginRuntimeRecord) -> bool:
        """Return whether ``rec`` is down only because lazy activation put it to sleep.

        Covers startup deferral (``STANDBY``) and an idle freeze (``FROZEN`` without
        the manual-freeze marker). Caller MUST hold ``_lifecycle_lock`` (level 5).
        """
        if rec.state is PluginLifecycleState.STANDBY:
            return True
        if rec.state is not PluginLifecycleState.FROZEN:
            return False
        with self._frozen_plugins_lock:
            return rec.plugin_id not in self._frozen_plugins

    def awaits_wake(self, plugin_id: str) -> bool:
        """Return True when only lazy activation keeps ``plugin_id`` from running."""
        pid = str(plugin_id or "").strip()
        with self._lifecycle_lock:
            rec = self._records.get(pid)
            return rec is not None and self._awaits_wake_locked(rec)

    def mark_standby_plugins(
        self,
        standby_ids: Collection[str],
        *,
        demote_ids: Collection[str] = (),
        invalidate_cache: bool = True,
    ) -> List[str]:
        """Record ``STANDBY`` for eligible deferred plugins after startup dependency promotion.

        Follows strict global lock order (1 -> 2 -> 5 -> leaf) and never downgrades
        running/attached hosts, manually frozen plugins, or manually stopped plugins.
        """
        normalized_standby = [str(pid or "").strip() for pid in standby_ids if str(pid or "").strip()]
        normalized_demote = [str(pid or "").strip() for pid in demote_ids if str(pid or "").strip()]
        if not normalized_standby and not normalized_demote:
            return []
        now = _facade_time().time()
        transitioned: List[str] = []
        changed = False
        with self.acquire_plugins_read_lock():
            with self.acquire_plugin_hosts_read_lock():
                with self._lifecycle_lock:
                    plugins_map = self._plugins if isinstance(self._plugins, dict) else {}
                    hosts_map = self._plugin_hosts if isinstance(self._plugin_hosts, dict) else {}
                    with self._frozen_plugins_lock:
                        frozen_ids = set(self._frozen_plugins)
                    for pid in normalized_standby:
                        if pid not in plugins_map or pid in hosts_map or pid in frozen_ids:
                            continue
                        rec = self._ensure_record_locked(pid)
                        if rec.manually_stopped or rec.execution_handle is not None:
                            continue
                        if rec.state in (
                            PluginLifecycleState.REGISTERED,
                            PluginLifecycleState.STOPPED,
                        ):
                            rec.state = PluginLifecycleState.STANDBY
                            rec.last_error = None
                            rec.lifecycle_generation += 1
                            rec.updated_at = now
                            transitioned.append(pid)
                            changed = True
                    standby_set = set(normalized_standby)
                    for pid in normalized_demote:
                        if pid in standby_set or pid in hosts_map or pid in frozen_ids:
                            continue
                        rec = self._records.get(pid)
                        if rec is not None and self._awaits_wake_locked(rec):
                            rec.state = (
                                PluginLifecycleState.REGISTERED
                                if pid in plugins_map
                                else PluginLifecycleState.UNLOADED
                            )
                            rec.lifecycle_generation += 1
                            rec.updated_at = now
                            changed = True
                    if changed:
                        self._mark_snapshot_cache_invalidated("hosts")
        if changed and invalidate_cache:
            self._notify_invalidate_snapshot_cache("hosts")
        return transitioned

    # ── Lazy-activation & wake-coordination record operations (lock level 5) ──

    def mark_manually_stopped(self, plugin_id: str) -> Optional[PluginRuntimeRecord]:
        """Mark ``plugin_id`` manually stopped, bumping ``stop_generation`` and clearing alarms."""
        pid = str(plugin_id or "").strip()
        if not pid:
            return None
        return self.begin_stop(pid, manual=True)

    def clear_manually_stopped(self, plugin_id: str) -> Optional[PluginRuntimeRecord]:
        """Clear manual-stop flag on ``plugin_id`` without changing active state."""
        pid = str(plugin_id or "").strip()
        if not pid:
            return None
        with self._lifecycle_lock:
            rec = self._records.get(pid)
            if rec is None:
                return None
            rec.manually_stopped = False
            rec.updated_at = _facade_time().time()
            return rec.snapshot()

    def schedule_wake(
        self,
        plugin_id: str,
        wake_at_epoch: float,
        wake_at_iso: str,
        *,
        reason: Optional[str] = None,
        attempts: int = 0,
    ) -> Optional[PluginRuntimeRecord]:
        """Register a host-managed wake alarm on ``plugin_id``'s runtime record."""
        pid = str(plugin_id or "").strip()
        if not pid:
            return None
        with self._lifecycle_lock:
            rec = self._ensure_record_locked(pid)
            rec.wake_schedule_generation += 1
            rec.scheduled_wake = ScheduledWakeRecord(
                wake_at_epoch=float(wake_at_epoch),
                wake_at_iso=str(wake_at_iso),
                reason=reason,
                attempts=int(attempts),
            )
            rec.updated_at = _facade_time().time()
            return rec.snapshot()

    def cancel_scheduled_wake(self, plugin_id: str) -> None:
        """Cancel any pending wake alarm for ``plugin_id`` and bump wake generation."""
        pid = str(plugin_id or "").strip()
        if not pid:
            return
        with self._lifecycle_lock:
            rec = self._ensure_record_locked(pid)
            rec.wake_schedule_generation += 1
            rec.scheduled_wake = None
            rec.updated_at = _facade_time().time()

    def get_next_wake_at(self, plugin_id: str) -> Optional[str]:
        """Return ISO timestamp of the pending wake alarm for ``plugin_id`` if any."""
        pid = str(plugin_id or "").strip()
        if not pid:
            return None
        with self._lifecycle_lock:
            rec = self._records.get(pid)
            if rec is None or rec.scheduled_wake is None:
                return None
            return rec.scheduled_wake.wake_at_iso

    def pop_due_scheduled_wakes(
        self, now_epoch: float
    ) -> List[Tuple[str, ScheduledWakeRecord, int, int]]:
        """Atomically pop all scheduled wake alarms due at or before ``now_epoch``."""
        due: List[Tuple[str, ScheduledWakeRecord, int, int]] = []
        with self._lifecycle_lock:
            for pid, rec in list(self._records.items()):
                wake = rec.scheduled_wake
                if wake is not None and wake.wake_at_epoch <= now_epoch:
                    due.append(
                        (
                            pid,
                            wake,
                            rec.stop_generation,
                            rec.wake_schedule_generation,
                        )
                    )
                    rec.scheduled_wake = None
        return due

    def is_wake_stale(
        self,
        plugin_id: str,
        *,
        expected_stop_generation: int,
        expected_wake_generation: Optional[int] = None,
    ) -> bool:
        """Return True if a pending wake has been superseded by manual stop or alarm update."""
        pid = str(plugin_id or "").strip()
        if not pid:
            return True
        with self._lifecycle_lock:
            rec = self._records.get(pid)
            if rec is None:
                return expected_stop_generation != 0 or (
                    expected_wake_generation is not None and expected_wake_generation != 0
                )
            if rec.manually_stopped or rec.stop_generation != int(expected_stop_generation):
                return True
            if (
                expected_wake_generation is not None
                and rec.wake_schedule_generation != int(expected_wake_generation)
            ):
                return True
            return False

    def reschedule_wake_if_unchanged(
        self,
        plugin_id: str,
        wake: ScheduledWakeRecord,
        *,
        expected_stop_generation: int,
        expected_wake_generation: int,
    ) -> bool:
        """Store retry ``wake`` only if neither stop nor wake generation changed and no alarm exists."""
        pid = str(plugin_id or "").strip()
        if not pid:
            return False
        with self._lifecycle_lock:
            rec = self._ensure_record_locked(pid)
            if (
                rec.manually_stopped
                or rec.stop_generation != int(expected_stop_generation)
                or rec.wake_schedule_generation != int(expected_wake_generation)
                or rec.scheduled_wake is not None
            ):
                return False
            rec.scheduled_wake = replace(wake)
            rec.updated_at = _facade_time().time()
            return True

    def record_freeze_veto(self, plugin_id: str, veto: Dict[str, Any]) -> None:
        """Record the latest idle-freeze veto diagnostics for ``plugin_id``."""
        pid = str(plugin_id or "").strip()
        if not pid:
            return
        with self._lifecycle_lock:
            rec = self._ensure_record_locked(pid)
            rec.last_freeze_veto = dict(veto)
            rec.updated_at = _facade_time().time()

    def record_standby_wake_completed(self, plugin_id: str) -> None:
        """Increment standby wake counter and clear alarm/veto without touching ``manually_stopped``."""
        pid = str(plugin_id or "").strip()
        if not pid:
            return
        with self._lifecycle_lock:
            rec = self._ensure_record_locked(pid)
            rec.scheduled_wake = None
            rec.last_freeze_veto = None
            rec.wake_count += 1
            rec.updated_at = _facade_time().time()

    def get_lazy_telemetry_fields(
        self, plugin_id: str
    ) -> Tuple[Optional[ScheduledWakeRecord], Optional[Dict[str, Any]], int, int, bool]:
        """Return ``(scheduled_wake, last_freeze_veto, idle_freeze_count, wake_count, manually_stopped)``."""
        pid = str(plugin_id or "").strip()
        if not pid:
            return None, None, 0, 0, False
        with self._lifecycle_lock:
            rec = self._records.get(pid)
            if rec is None:
                return None, None, 0, 0, False
            wake_copy = replace(rec.scheduled_wake) if rec.scheduled_wake is not None else None
            veto_copy = dict(rec.last_freeze_veto) if rec.last_freeze_veto is not None else None
            return (
                wake_copy,
                veto_copy,
                rec.idle_freeze_count,
                rec.wake_count,
                rec.manually_stopped,
            )

    def reset_lazy_state(self, *, include_counts_and_inflight: bool = False) -> None:
        """Clear transient lazy-activation fields across all runtime records."""
        with self._lifecycle_lock:
            for rec in self._records.values():
                rec.manually_stopped = False
                rec.stop_generation = 0
                rec.wake_schedule_generation = 0
                rec.scheduled_wake = None
                rec.last_freeze_veto = None
                if include_counts_and_inflight:
                    rec.idle_freeze_count = 0
                    rec.wake_count = 0
                    rec.wake_inflight = None

    def get_manually_stopped_ids(self) -> Set[str]:
        with self._lifecycle_lock:
            return {pid for pid, rec in self._records.items() if rec.manually_stopped}

    def get_stop_generations_snapshot(self) -> Dict[str, int]:
        with self._lifecycle_lock:
            return {
                pid: rec.stop_generation
                for pid, rec in self._records.items()
                if rec.stop_generation != 0
            }

    def get_wake_schedule_generations_snapshot(self) -> Dict[str, int]:
        with self._lifecycle_lock:
            return {
                pid: rec.wake_schedule_generation
                for pid, rec in self._records.items()
                if rec.wake_schedule_generation != 0
            }

    def get_scheduled_wakes_snapshot(self) -> Dict[str, ScheduledWakeRecord]:
        with self._lifecycle_lock:
            return {
                pid: rec.scheduled_wake
                for pid, rec in self._records.items()
                if rec.scheduled_wake is not None
            }

    def get_last_freeze_vetos_snapshot(self) -> Dict[str, Dict[str, Any]]:
        with self._lifecycle_lock:
            return {
                pid: dict(rec.last_freeze_veto)
                for pid, rec in self._records.items()
                if rec.last_freeze_veto is not None
            }

    def get_idle_freeze_counts_snapshot(self) -> Dict[str, int]:
        with self._lifecycle_lock:
            return {
                pid: rec.idle_freeze_count
                for pid, rec in self._records.items()
                if rec.idle_freeze_count != 0
            }

    def get_wake_counts_snapshot(self) -> Dict[str, int]:
        with self._lifecycle_lock:
            return {
                pid: rec.wake_count
                for pid, rec in self._records.items()
                if rec.wake_count != 0
            }

    def get_wake_inflight_snapshot(self) -> Dict[str, Tuple[Any, Any, int]]:
        with self._lifecycle_lock:
            return {
                pid: rec.wake_inflight
                for pid, rec in self._records.items()
                if rec.wake_inflight is not None
            }

    def get_wake_inflight(self, plugin_id: str) -> Optional[Tuple[Any, Any, int]]:
        """Return the in-flight wake entry ``(loop, task, stop_gen)`` for ``plugin_id``."""
        pid = str(plugin_id or "").strip()
        if not pid:
            return None
        with self._lifecycle_lock:
            rec = self._records.get(pid)
            return rec.wake_inflight if rec is not None else None

    def set_wake_inflight(self, plugin_id: str, entry: Tuple[Any, Any, int]) -> None:
        """Store an in-flight wake entry ``(loop, task, stop_gen)`` on ``plugin_id``."""
        pid = self._normalize_plugin_id(plugin_id)
        with self._lifecycle_lock:
            rec = self._ensure_record_locked(pid)
            rec.wake_inflight = entry
            rec.updated_at = _facade_time().time()

    def clear_wake_inflight(
        self,
        plugin_id: str,
        *,
        expected_task: Optional[Any] = None,
    ) -> bool:
        """Clear ``wake_inflight`` for ``plugin_id`` if present (and matching ``expected_task``)."""
        pid = str(plugin_id or "").strip()
        if not pid:
            return False
        with self._lifecycle_lock:
            rec = self._records.get(pid)
            if rec is None or rec.wake_inflight is None:
                return False
            if expected_task is not None and rec.wake_inflight[1] is not expected_task:
                return False
            rec.wake_inflight = None
            return True

    def prune_stale_wake_inflight(
        self,
        is_stale: Callable[[Tuple[Any, Any, int]], bool],
    ) -> List[Tuple[str, Any]]:
        """Remove stale ``wake_inflight`` entries and return ``[(plugin_id, task), ...]``."""
        removed: List[Tuple[str, Any]] = []
        with self._lifecycle_lock:
            for pid, rec in list(self._records.items()):
                entry = rec.wake_inflight
                if entry is not None and is_stale(entry):
                    rec.wake_inflight = None
                    removed.append((pid, entry[1]))
        return removed

    # ── Transactional metadata / host / execution-handle / cleanup methods ──

    def register_plugin_meta(
        self,
        plugin_id: str,
        meta: Dict[str, Any],
        *,
        target_state: Optional[PluginLifecycleState] = None,
        error: Optional[str] = None,
        invalidate_cache: bool = True,
    ) -> PluginRuntimeRecord:
        """Atomically write ``plugins[plugin_id]`` and synchronize its lifecycle record."""
        pid = self._normalize_plugin_id(plugin_id)
        if not self._plugins_rwlock.acquire_write(timeout=_resolve_lock_timeout(None)):
            raise TimeoutError("Failed to acquire plugins_write lock during register_plugin_meta")
        try:
            prev_meta = self._plugins.get(pid)
            prev_load_failed = (
                isinstance(prev_meta, dict)
                and prev_meta.get("runtime_load_state") == "failed"
            )
            clears_load_failure = meta.get("runtime_load_state") != "failed"
            needs_hosts_read_lock = clears_load_failure and (
                prev_load_failed or self._has_pending_load_recovery(pid)
            )
            if needs_hosts_read_lock:
                with self.acquire_plugin_hosts_read_lock():
                    self._plugins[pid] = meta
                    with self._lifecycle_lock:
                        rec = self._apply_meta_state_locked(
                            pid,
                            meta,
                            target_state=target_state,
                            error=error,
                            prev_load_failed=prev_load_failed,
                            has_attached_host=self._has_attached_host_locked(pid),
                        )
                        snapshot = rec.snapshot()
            else:
                self._plugins[pid] = meta
                with self._lifecycle_lock:
                    rec = self._apply_meta_state_locked(
                        pid,
                        meta,
                        target_state=target_state,
                        error=error,
                        prev_load_failed=prev_load_failed,
                    )
                    snapshot = rec.snapshot()
            self._mark_snapshot_cache_invalidated("plugins")
        finally:
            self._plugins_rwlock.release_write()
        if invalidate_cache:
            self._notify_invalidate_snapshot_cache("plugins")
        return snapshot

    def _has_pending_load_recovery(self, pid: str) -> bool:
        """Return whether ``pid`` currently has a deferred load-failure recovery armed."""
        with self._lifecycle_lock:
            rec = self._records.get(pid)
            return bool(rec is not None and rec.pending_load_recovery)

    def _complete_deferred_load_recovery_locked(
        self,
        pid: str,
        rec: PluginRuntimeRecord,
        now: float,
    ) -> bool:
        """Complete deferred load-failure recovery once no host or handle remains.

        Caller MUST hold ``_lifecycle_lock`` (level 5) and have already verified that
        ``pid`` has no entry in ``_plugin_hosts`` and ``rec.execution_handle is None``.
        """
        if rec.state is not PluginLifecycleState.FAILED or not rec.pending_load_recovery:
            return False
        with self._frozen_plugins_lock:
            manually_frozen = pid in self._frozen_plugins
        rec.state = (
            PluginLifecycleState.FROZEN
            if manually_frozen
            else PluginLifecycleState.REGISTERED
        )
        rec.pending_load_recovery = False
        if rec.state is PluginLifecycleState.REGISTERED:
            rec.last_error = None
        rec.lifecycle_generation += 1
        rec.updated_at = now
        return True

    def _has_attached_host_locked(self, pid: str) -> bool:
        """Return whether ``pid`` still has an attached host or execution handle.

        Caller MUST hold ``_plugin_hosts_rwlock`` (read or write, level 2) and
        ``_lifecycle_lock`` (level 5).
        """
        if isinstance(self._plugin_hosts, dict) and pid in self._plugin_hosts:
            return True
        rec = self._records.get(pid)
        return rec is not None and rec.execution_handle is not None

    def _mark_meta_removed_locked(self, pid: str, now: float) -> Optional[PluginRuntimeRecord]:
        """Clear manual-freeze markers and mark a hostless removed plugin ``UNLOADED``.

        Caller MUST hold ``_plugins_rwlock`` (write, level 1),
        ``_plugin_hosts_rwlock`` (read or write, level 2), and
        ``_lifecycle_lock`` (level 5).
        """
        if self._has_attached_host_locked(pid):
            rec = self._records.get(pid)
            if rec is not None:
                rec.pending_load_recovery = False
            return None
        rec = self._records.get(pid)
        with self._frozen_plugins_lock:
            self._frozen_plugins.discard(pid)
        with self._frozen_states_lock:
            self._frozen_states.pop(pid, None)
        if rec is not None:
            rec.state = PluginLifecycleState.UNLOADED
            rec.pending_load_recovery = False
            rec.scheduled_wake = None
            rec.last_freeze_veto = None
            rec.lifecycle_generation += 1
            rec.updated_at = now
            return rec
        return None

    def update_plugin_meta(
        self,
        plugin_id: str,
        updater: Callable[[Optional[Dict[str, Any]]], Optional[Dict[str, Any]]],
        *,
        target_state: Optional[PluginLifecycleState] = None,
        error: Optional[str] = None,
        remove_if_none: bool = False,
        invalidate_cache: bool = True,
        always_invalidate: bool = False,
    ) -> Tuple[bool, Optional[PluginRuntimeRecord]]:
        """Atomically read-modify-write ``plugins[plugin_id]`` and sync lifecycle state.

        Acquires ``1 (_plugins_rwlock write)`` and, when ``remove_if_none``,
        prior load failure, or ``pending_load_recovery`` requires host
        inspection, ``2 (_plugin_hosts_rwlock read)`` before invoking
        ``updater``; acquires ``5 (_lifecycle_lock)`` on demand only *after*
        ``updater`` returns to sync lifecycle records (``updater`` does not run
        under ``_lifecycle_lock``). When the hosts read lock is held,
        ``updater`` MUST remain lightweight (preferring in-memory metadata
        transforms or low-latency local persistence, targeting sub-millisecond
        execution) and MUST NOT introduce heavy I/O, network calls, or nested
        registry lock acquisitions.

        Uses explicit ``acquire_write``/``release_write`` rather than a generator
        context manager so frozen-dataclass exceptions (e.g. ``ServerDomainError``)
        propagate cleanly without Python generator ``throw()`` issues.
        """
        pid = self._normalize_plugin_id(plugin_id)
        changed = False
        snapshot: Optional[PluginRuntimeRecord] = None
        if not self._plugins_rwlock.acquire_write(timeout=_resolve_lock_timeout(None)):
            raise TimeoutError("Failed to acquire plugins_write lock during update_plugin_meta")
        try:
            current = self._plugins.get(pid)
            current_dict = current if isinstance(current, dict) else None
            prev_load_failed = (
                current_dict is not None
                and current_dict.get("runtime_load_state") == "failed"
            )
            need_hosts_read_lock = (
                (remove_if_none and pid in self._plugins)
                or prev_load_failed
                or self._has_pending_load_recovery(pid)
            )
            with (
                self.acquire_plugin_hosts_read_lock()
                if need_hosts_read_lock
                else nullcontext()
            ):
                updated = updater(current_dict)
                if updated is None:
                    if remove_if_none and pid in self._plugins:
                        self._plugins.pop(pid, None)
                        changed = True
                        with self._lifecycle_lock:
                            rec = self._mark_meta_removed_locked(pid, _facade_time().time())
                            if rec is not None:
                                snapshot = rec.snapshot()
                else:
                    self._plugins[pid] = updated
                    changed = True
                    with self._lifecycle_lock:
                        rec = self._apply_meta_state_locked(
                            pid,
                            updated,
                            target_state=target_state,
                            error=error,
                            prev_load_failed=prev_load_failed,
                            has_attached_host=(
                                self._has_attached_host_locked(pid)
                                if need_hosts_read_lock
                                else None
                            ),
                        )
                        snapshot = rec.snapshot()
            if changed or always_invalidate:
                self._mark_snapshot_cache_invalidated("plugins")
        finally:
            self._plugins_rwlock.release_write()
        if invalidate_cache and (changed or always_invalidate):
            self._notify_invalidate_snapshot_cache("plugins")
        return changed, snapshot

    def pop_plugin_meta_locked(
        self,
        plugin_id: str,
        *,
        hosts_lock_held: bool = False,
    ) -> Optional[Dict[str, Any]]:
        """Remove ``plugin_id`` from ``plugins`` and update its lifecycle record.

        Caller MUST already hold ``acquire_plugins_write_lock()`` (level 1) and
        MUST NOT hold ``_lifecycle_lock`` (level 5). When ``hosts_lock_held=True``,
        caller MUST also already hold ``acquire_plugin_hosts_read_lock()`` (or
        write lock, level 2); otherwise this method acquires the hosts read lock
        internally.
        """
        pid = self._normalize_plugin_id(plugin_id)
        if pid not in self._plugins:
            return None
        with (
            nullcontext()
            if hosts_lock_held
            else self.acquire_plugin_hosts_read_lock()
        ):
            popped = self._plugins.pop(pid, None)
            if popped is not None:
                now = _facade_time().time()
                with self._lifecycle_lock:
                    self._mark_meta_removed_locked(pid, now)
        return popped

    def update_plugins_batch(
        self,
        mutator: Callable[[Dict[str, Dict[str, Any]]], Tuple[Collection[str], Collection[str]]],
        *,
        invalidate_cache: bool = True,
        always_invalidate: bool = False,
    ) -> Tuple[List[str], List[str]]:
        """Atomically apply a batch mutation to ``plugins`` and sync lifecycle records.

        ``mutator(plugins_dict)`` mutates ``plugins_dict`` in place and returns
        ``(updated_ids, removed_ids)``.

        Acquires ``1 (_plugins_rwlock write) -> 2 (_plugin_hosts_rwlock read)``
        before invoking ``mutator`` so a hosts read-lock timeout aborts cleanly
        without half-applied metadata changes, then acquires ``5 (_lifecycle_lock)``
        on demand only *after* ``mutator`` returns (when ``updated_ids`` or
        ``actual_removed_ids`` is non-empty); ``mutator`` itself does not run
        under ``_lifecycle_lock``. Because ``mutator`` executes while holding
        the ``plugin_hosts`` read lock, it MUST remain lightweight (preferring
        in-memory metadata updates or low-latency local persistence, targeting
        sub-millisecond execution) and MUST NOT introduce heavy I/O, network
        calls, or nested registry lock acquisitions.
        """
        if not self._plugins_rwlock.acquire_write(timeout=_resolve_lock_timeout(None)):
            raise TimeoutError("Failed to acquire plugins_write lock during update_plugins_batch")
        updated_ids: List[str] = []
        removed_ids: List[str] = []
        invalidate_plugins = False
        try:
            with self.acquire_plugin_hosts_read_lock():
                prev_load_failed_ids = {
                    pid
                    for pid, m in self._plugins.items()
                    if isinstance(m, dict) and m.get("runtime_load_state") == "failed"
                }
                raw_updated, raw_removed = mutator(self._plugins)
                updated_ids = list(raw_updated)
                removed_ids = list(raw_removed)
                invalidate_plugins = bool(updated_ids or removed_ids or always_invalidate)
                actual_removed_ids = [pid for pid in removed_ids if pid not in self._plugins]
                if updated_ids or actual_removed_ids:
                    now = _facade_time().time()
                    with self._lifecycle_lock:
                        for pid in updated_ids:
                            meta = self._plugins.get(pid)
                            if isinstance(meta, dict):
                                self._apply_meta_state_locked(
                                    pid,
                                    meta,
                                    prev_load_failed=pid in prev_load_failed_ids,
                                    has_attached_host=self._has_attached_host_locked(pid),
                                )
                        for pid in actual_removed_ids:
                            self._mark_meta_removed_locked(pid, now)
        finally:
            if invalidate_plugins:
                self._mark_snapshot_cache_invalidated("plugins")
            self._plugins_rwlock.release_write()
        if invalidate_cache and invalidate_plugins:
            self._notify_invalidate_snapshot_cache("plugins")
        return updated_ids, removed_ids

    def track_host_instance(self, host: Any) -> None:
        """Register an in-flight or active host in the fork credential-scrub WeakSet."""
        _track_host_for_fork_scrub(host)

    def untrack_host_instance(self, host: Any) -> None:
        """Remove a host from the fork credential-scrub WeakSet."""
        _untrack_host_for_fork_scrub(host)

    def attach_host(
        self,
        plugin_id: str,
        host: Any,
        *,
        mode: Optional[str] = None,
        pool_id: Optional[str] = None,
        precheck: Optional[Callable[[Optional[Any]], bool]] = None,
        clear_manual_stop: bool = False,
        invalidate_cache: bool = True,
    ) -> Tuple[bool, int, Optional[Any]]:
        """Atomically attach ``host`` into ``plugin_hosts`` and transition to ``RUNNING``.

        Returns ``(attached, host_count, previous_host)``. When ``precheck(existing_host)``
        returns False, no mutation occurs and ``(False, host_count, existing_host)`` is returned.
        """
        pid = self._normalize_plugin_id(plugin_id)
        resolved_mode = mode or getattr(host, "isolation_mode", None) or "isolated"
        resolved_pool = pool_id if pool_id is not None else getattr(host, "pool_id", None)
        attached = False
        host_count = 0
        previous_host: Optional[Any] = None
        now = _facade_time().time()

        if not self._plugin_hosts_rwlock.acquire_write(timeout=_resolve_lock_timeout(None)):
            raise TimeoutError("Failed to acquire plugin_hosts_write lock during attach_host")
        try:
            previous_host = self._plugin_hosts.get(pid)
            if precheck is not None and not precheck(previous_host):
                host_count = len(self._plugin_hosts)
            else:
                with self._lifecycle_lock:
                    rec = self._ensure_record_locked(pid)
                    if rec.state not in (
                        PluginLifecycleState.STARTING,
                        PluginLifecycleState.RUNNING,
                    ):
                        if PluginLifecycleState.STARTING not in _ALLOWED_LIFECYCLE_TRANSITIONS.get(
                            rec.state, frozenset()
                        ):
                            raise InvalidLifecycleTransitionError(
                                pid,
                                rec.state,
                                PluginLifecycleState.RUNNING,
                                f"cannot attach host while in state {rec.state.value}",
                            )
                    self._plugin_hosts[pid] = host
                    host_count = len(self._plugin_hosts)
                    with self._frozen_plugins_lock:
                        self._frozen_plugins.discard(pid)
                    rec.execution_handle = host
                    rec.execution_mode = str(resolved_mode)
                    rec.pool_id = str(resolved_pool) if resolved_pool else None
                    rec.state = PluginLifecycleState.RUNNING
                    rec.pending_load_recovery = False
                    rec.lifecycle_generation += 1
                    rec.last_error = None
                    rec.updated_at = now
                    if clear_manual_stop:
                        rec.manually_stopped = False
                        rec.scheduled_wake = None
                        rec.last_freeze_veto = None
                    attached = True
                self._mark_snapshot_cache_invalidated("hosts")
        finally:
            self._plugin_hosts_rwlock.release_write()

        if attached:
            _track_host_for_fork_scrub(host)
            if invalidate_cache:
                self._notify_invalidate_snapshot_cache("hosts")
        return attached, host_count, previous_host

    def detach_host(
        self,
        plugin_id: str,
        *,
        expected_host: Optional[Any] = None,
        target_state: Optional[PluginLifecycleState] = None,
        manual: bool = False,
        error: Optional[str] = None,
        preserve_freezing_state: bool = False,
        invalidate_cache: bool = True,
    ) -> Optional[Any]:
        """Atomically detach ``plugin_id`` from ``plugin_hosts`` and update lifecycle state.

        Acquires ``_plugin_hosts_rwlock`` write lock (level 2) followed by
        ``_lifecycle_lock`` (level 5). On a clean detach (``target_state is None``,
        ``not manual``, ``error is None``) for a ``FAILED`` record with
        ``pending_load_recovery=True``, deferred load recovery completes atomically
        once no host or handle remains attached—covering both the unconditional
        ``expected_host is None`` path and the ``expected_host`` mismatch branch
        when ``existing is None`` and ``rec.execution_handle`` is either
        ``expected_host`` or already ``None`` (e.g., unbound earlier by
        ``bind_execution_handle(None)`` whose ``timeout=0`` hosts-read probe hit
        write-lock contention).
        """
        pid = self._normalize_plugin_id(plugin_id)
        popped: Optional[Any] = None
        now = _facade_time().time()
        if not self._plugin_hosts_rwlock.acquire_write(timeout=_resolve_lock_timeout(None)):
            raise TimeoutError("Failed to acquire plugin_hosts_write lock during detach_host")
        try:
            existing = self._plugin_hosts.get(pid)
            if expected_host is not None and existing is not expected_host:
                with self._lifecycle_lock:
                    rec = self._records.get(pid)
                    if rec is not None and rec.execution_handle is expected_host and existing is None:
                        rec.execution_handle = None
                        rec.execution_mode = None
                        rec.pool_id = None
                        if target_state is not None and not (
                            preserve_freezing_state and rec.state is PluginLifecycleState.FREEZING
                        ):
                            rec.state = target_state
                            rec.pending_load_recovery = False
                            rec.lifecycle_generation += 1
                        elif (
                            target_state is None
                            and not manual
                            and error is None
                            and rec.state is PluginLifecycleState.FAILED
                            and rec.pending_load_recovery
                        ):
                            self._complete_deferred_load_recovery_locked(pid, rec, now)
                        elif manual or error is not None:
                            rec.pending_load_recovery = False
                        rec.updated_at = now
                    elif (
                        rec is not None
                        and existing is None
                        and rec.execution_handle is None
                        and target_state is None
                        and not manual
                        and error is None
                        and rec.state is PluginLifecycleState.FAILED
                        and rec.pending_load_recovery
                    ):
                        self._complete_deferred_load_recovery_locked(pid, rec, now)
            else:
                popped = self._plugin_hosts.pop(pid, None)
                with self._lifecycle_lock:
                    rec = self._records.get(pid)
                    if rec is not None or popped is not None or manual or target_state is not None:
                        rec = self._ensure_record_locked(pid)
                        rec.execution_handle = None
                        rec.execution_mode = None
                        rec.pool_id = None
                        recovered_from_deferred_load = False
                        if target_state is not None:
                            if target_state is PluginLifecycleState.FAILED:
                                with self._frozen_plugins_lock:
                                    manually_frozen = pid in self._frozen_plugins
                                next_state = (
                                    PluginLifecycleState.FROZEN
                                    if manually_frozen
                                    else PluginLifecycleState.FAILED
                                )
                            else:
                                next_state = target_state
                            rec.pending_load_recovery = False
                        elif manual:
                            next_state = PluginLifecycleState.STOPPED
                            rec.pending_load_recovery = False
                        elif preserve_freezing_state and rec.state is PluginLifecycleState.FREEZING:
                            next_state = PluginLifecycleState.FREEZING
                        elif rec.state in _ACTIVE_LIFECYCLE_STATES:
                            next_state = PluginLifecycleState.STOPPED
                            rec.pending_load_recovery = False
                        elif (
                            rec.state is PluginLifecycleState.FAILED
                            and rec.pending_load_recovery
                            and error is None
                        ):
                            with self._frozen_plugins_lock:
                                manually_frozen = pid in self._frozen_plugins
                            next_state = (
                                PluginLifecycleState.FROZEN
                                if manually_frozen
                                else PluginLifecycleState.REGISTERED
                            )
                            rec.pending_load_recovery = False
                            recovered_from_deferred_load = (
                                next_state is PluginLifecycleState.REGISTERED
                            )
                        else:
                            next_state = rec.state
                            if error is not None:
                                rec.pending_load_recovery = False
                        if rec.state is not next_state or popped is not None or manual:
                            rec.state = next_state
                            rec.lifecycle_generation += 1
                        if error is not None:
                            rec.last_error = error
                        elif recovered_from_deferred_load:
                            rec.last_error = None
                        if manual:
                            rec.manually_stopped = True
                            rec.stop_generation += 1
                            rec.wake_schedule_generation += 1
                            rec.scheduled_wake = None
                            rec.last_freeze_veto = None
                        rec.updated_at = now
                if popped is not None:
                    self._mark_snapshot_cache_invalidated("hosts")
        finally:
            self._plugin_hosts_rwlock.release_write()

        if popped is not None and invalidate_cache:
            self._notify_invalidate_snapshot_cache("hosts")
        return popped

    def bind_execution_handle(
        self,
        plugin_id: str,
        handle: Optional[Any],
        *,
        mode: str = "isolated",
        pool_id: Optional[str] = None,
        expected_handle: Optional[Any] = None,
        target_state: Optional[PluginLifecycleState] = None,
        error: Optional[str] = None,
        preserve_freezing_state: bool = False,
    ) -> PluginRuntimeRecord:
        """Bind or unbind a plugin execution handle (shared worker tenant or isolated host).

        Updates ``PluginRuntimeRecord`` under ``_lifecycle_lock`` (lock level 5) without
        mutating ``plugin_hosts`` directly, preserving crash-recovery host-instance checks.

        When unbinding (``handle=None``) triggers deferred load-failure recovery, this
        method follows lock order ``2 (_plugin_hosts_rwlock read) -> 5 (_lifecycle_lock)``
        using a non-blocking ``acquire_plugin_hosts_read_lock(timeout=0)`` probe so async
        cleanup callers never stall the event loop under write-lock contention. If the
        probe hits contention (``TimeoutError``), ``pending_load_recovery=True`` remains
        armed for self-healing on either a subsequent clean ``detach_host``
        (``target_state is None``, ``not manual``, ``error is None``—including the
        ``expected_host`` mismatch branch once ``existing is None`` and
        ``rec.execution_handle is None``, as called by
        ``SharedPluginHost._pop_host_table_entry_sync``) or a subsequent healthy metadata
        refresh (``register_plugin_meta`` / ``update_plugin_meta``).
        """
        pid = self._normalize_plugin_id(plugin_id)
        now = _facade_time().time()
        should_complete_recovery = False
        with self._lifecycle_lock:
            rec = self._ensure_record_locked(pid)
            if handle is not None:
                if expected_handle is None or rec.execution_handle is expected_handle:
                    rec.execution_handle = handle
                    rec.execution_mode = str(mode)
                    rec.pool_id = str(pool_id) if pool_id else None
                    rec.pending_load_recovery = False
                    if preserve_freezing_state and rec.state is PluginLifecycleState.FREEZING:
                        pass
                    elif target_state is not None:
                        if rec.state is not target_state:
                            rec.state = target_state
                            rec.lifecycle_generation += 1
                    elif rec.state not in (
                        PluginLifecycleState.STARTING,
                        PluginLifecycleState.RUNNING,
                    ):
                        rec.state = PluginLifecycleState.STARTING
                        rec.lifecycle_generation += 1
                    if error is not None:
                        rec.last_error = error
                    rec.updated_at = now
                snap = rec.snapshot()
            else:
                if expected_handle is None or rec.execution_handle is expected_handle:
                    rec.execution_handle = None
                    if pool_id is None:
                        rec.pool_id = None
                    if preserve_freezing_state and rec.state is PluginLifecycleState.FREEZING:
                        pass
                    elif target_state is not None:
                        rec.state = target_state
                        rec.pending_load_recovery = False
                        rec.lifecycle_generation += 1
                    elif rec.state is PluginLifecycleState.RUNNING:
                        rec.state = PluginLifecycleState.STOPPED
                        rec.pending_load_recovery = False
                        rec.lifecycle_generation += 1
                    elif (
                        rec.state is PluginLifecycleState.FAILED
                        and rec.pending_load_recovery
                        and error is None
                    ):
                        should_complete_recovery = True
                    if error is not None:
                        rec.last_error = error
                        rec.pending_load_recovery = False
                    rec.updated_at = now
                snap = rec.snapshot()
        if should_complete_recovery:
            try:
                with self.acquire_plugin_hosts_read_lock(timeout=0):
                    with self._lifecycle_lock:
                        rec = self._records.get(pid)
                        if rec is not None and not self._has_attached_host_locked(pid):
                            self._complete_deferred_load_recovery_locked(
                                pid, rec, _facade_time().time()
                            )
                        if rec is not None:
                            snap = rec.snapshot()
            except TimeoutError:
                _facade_logger().debug(
                    "Deferred load recovery check for plugin '{}' skipped on hosts read lock timeout; "
                    "pending_load_recovery remains armed for subsequent detach or refresh",
                    pid,
                )
        if handle is not None:
            _track_host_for_fork_scrub(handle)
        return snap

    def migrate_plugin_id(
        self,
        old_pid: str,
        new_pid: str,
        *,
        fallback_host: Optional[Any] = None,
        invalidate_cache: bool = True,
    ) -> Tuple[str, Optional[Any]]:
        """Atomically migrate host, event handlers, and lifecycle record from ``old_pid`` to ``new_pid``.

        When ``old_pid`` remains present in ``plugins`` (ID-collision rename of a newly loaded
        plugin), ``old_pid``'s existing ``PluginRuntimeRecord`` and counters are preserved intact
        while ``new_pid`` receives the migrated host cleanly.

        Returns ``(host_status, host_obj)`` where ``host_status`` is one of
        ``"moved"``, ``"fallback"``, or ``"missing"``.
        """
        old_id = self._normalize_plugin_id(old_pid)
        new_id = self._normalize_plugin_id(new_pid)
        host_status = "missing"
        migrated_host: Optional[Any] = None
        handlers_migrated = False
        now = _facade_time().time()

        with self.acquire_locks_in_order("plugins", "hosts", "handlers"):
            if old_id in self._plugin_hosts:
                migrated_host = self._plugin_hosts.pop(old_id)
                self._plugin_hosts[new_id] = migrated_host
                if hasattr(migrated_host, "plugin_id"):
                    migrated_host.plugin_id = new_id
                host_status = "moved"
            elif fallback_host is not None:
                migrated_host = fallback_host
                self._plugin_hosts[new_id] = migrated_host
                if hasattr(migrated_host, "plugin_id"):
                    migrated_host.plugin_id = new_id
                host_status = "fallback"

            prefix_dot = f"{old_id}."
            prefix_colon = f"{old_id}:"
            keys_to_migrate = [
                key
                for key in list(self.event_handlers.keys())
                if key.startswith(prefix_dot) or key.startswith(prefix_colon)
            ]
            for old_key in keys_to_migrate:
                if old_key.startswith(prefix_dot):
                    new_key = old_key.replace(prefix_dot, f"{new_id}.", 1)
                else:
                    new_key = old_key.replace(prefix_colon, f"{new_id}:", 1)
                self.event_handlers[new_key] = self.event_handlers.pop(old_key)
                handlers_migrated = True

            old_has_meta = isinstance(self._plugins, dict) and old_id in self._plugins
            old_has_host = old_id in self._plugin_hosts
            with self._lifecycle_lock:
                if old_has_meta:
                    # ID-collision rename: keep old_id's independent record & counters intact.
                    old_rec = self._ensure_record_locked(old_id)
                    if not old_has_host and (
                        (migrated_host is not None and old_rec.execution_handle is migrated_host)
                        or old_rec.state in _ACTIVE_LIFECYCLE_STATES
                        or old_rec.state is PluginLifecycleState.UNLOADED
                    ):
                        old_rec.execution_handle = None
                        old_rec.execution_mode = None
                        old_rec.pool_id = None
                        with self._frozen_plugins_lock:
                            old_frozen = old_id in self._frozen_plugins
                        if old_frozen:
                            old_rec.state = PluginLifecycleState.FROZEN
                        elif old_rec.manually_stopped:
                            old_rec.state = PluginLifecycleState.STOPPED
                        else:
                            old_rec.state = PluginLifecycleState.REGISTERED
                        old_rec.pending_load_recovery = False
                        old_rec.lifecycle_generation += 1
                        old_rec.updated_at = now
                    elif (
                        not old_has_host
                        and old_rec.execution_handle is None
                        and old_rec.state is PluginLifecycleState.FAILED
                        and old_rec.pending_load_recovery
                    ):
                        self._complete_deferred_load_recovery_locked(old_id, old_rec, now)
                    if migrated_host is not None:
                        new_rec = self._ensure_record_locked(new_id)
                        with self._frozen_plugins_lock:
                            self._frozen_plugins.discard(new_id)
                        new_rec.execution_handle = migrated_host
                        new_rec.execution_mode = (
                            getattr(migrated_host, "isolation_mode", None) or "isolated"
                        )
                        pool_id = getattr(migrated_host, "pool_id", None)
                        new_rec.pool_id = str(pool_id) if pool_id else None
                        new_rec.state = PluginLifecycleState.RUNNING
                        new_rec.pending_load_recovery = False
                        new_rec.last_error = None
                        new_rec.lifecycle_generation += 1
                        new_rec.updated_at = now
                else:
                    # Full rename where old_id is no longer in plugins: move old_rec to new_id.
                    with self._frozen_plugins_lock:
                        old_was_frozen = old_id in self._frozen_plugins
                        if old_was_frozen:
                            self._frozen_plugins.discard(old_id)
                            if migrated_host is None:
                                self._frozen_plugins.add(new_id)
                        if migrated_host is not None:
                            self._frozen_plugins.discard(new_id)
                        target_is_frozen = new_id in self._frozen_plugins
                    with self._frozen_states_lock:
                        old_frozen_blob = self._frozen_states.pop(old_id, None)
                        if old_frozen_blob is not None and new_id not in self._frozen_states:
                            self._frozen_states[new_id] = old_frozen_blob

                    old_rec = self._records.pop(old_id, None)
                    new_rec = self._records.get(new_id)
                    if old_rec is not None:
                        old_rec.plugin_id = new_id
                        if new_rec is not None:
                            new_rec.stop_generation = max(
                                new_rec.stop_generation,
                                old_rec.stop_generation,
                            )
                            new_rec.wake_schedule_generation = max(
                                new_rec.wake_schedule_generation,
                                old_rec.wake_schedule_generation,
                            )
                            new_rec.idle_freeze_count += old_rec.idle_freeze_count
                            new_rec.wake_count += old_rec.wake_count
                            if migrated_host is not None:
                                new_rec.execution_handle = migrated_host
                                new_rec.execution_mode = (
                                    old_rec.execution_mode
                                    or getattr(migrated_host, "isolation_mode", None)
                                    or "isolated"
                                )
                                new_rec.pool_id = (
                                    old_rec.pool_id or getattr(migrated_host, "pool_id", None)
                                )
                                new_rec.state = PluginLifecycleState.RUNNING
                                new_rec.pending_load_recovery = False
                                new_rec.last_error = None
                                new_rec.lifecycle_generation += 1
                                new_rec.updated_at = now
                            else:
                                if old_rec.manually_stopped:
                                    new_rec.manually_stopped = True
                                if new_rec.scheduled_wake is None and old_rec.scheduled_wake is not None:
                                    new_rec.scheduled_wake = replace(old_rec.scheduled_wake)
                                new_rec.updated_at = now
                        else:
                            if migrated_host is not None:
                                old_rec.execution_handle = migrated_host
                                old_rec.state = PluginLifecycleState.RUNNING
                                old_rec.pending_load_recovery = False
                                old_rec.last_error = None
                            old_rec.lifecycle_generation += 1
                            old_rec.updated_at = now
                            self._records[new_id] = old_rec
                    elif migrated_host is not None:
                        rec = self._ensure_record_locked(new_id)
                        rec.execution_handle = migrated_host
                        rec.execution_mode = (
                            getattr(migrated_host, "isolation_mode", None) or "isolated"
                        )
                        rec.pool_id = getattr(migrated_host, "pool_id", None)
                        rec.state = PluginLifecycleState.RUNNING
                        rec.last_error = None
                        rec.lifecycle_generation += 1
                        rec.updated_at = now

                    if target_is_frozen and migrated_host is None:
                        frozen_rec = self._ensure_record_locked(new_id)
                        frozen_rec.execution_handle = None
                        frozen_rec.execution_mode = None
                        frozen_rec.pool_id = None
                        if frozen_rec.state is not PluginLifecycleState.FROZEN:
                            frozen_rec.state = PluginLifecycleState.FROZEN
                            frozen_rec.lifecycle_generation += 1
                        frozen_rec.updated_at = now

        if migrated_host is not None:
            _track_host_for_fork_scrub(migrated_host)
        if invalidate_cache:
            if host_status != "missing":
                self._notify_invalidate_snapshot_cache("hosts")
            if handlers_migrated:
                self._notify_invalidate_snapshot_cache("handlers")
        return host_status, migrated_host

    def unregister_plugin(
        self,
        plugin_id: str,
        *,
        remove_meta: bool = True,
        remove_host: bool = True,
        remove_handlers: bool = True,
        reset_manual_stop: bool = False,
        invalidate_cache: bool = True,
    ) -> Dict[str, Any]:
        """Atomically remove plugin metadata, host, handlers, and update lifecycle record.

        Preserves ``manually_stopped`` by default (matching metadata removal during
        registry refresh and pre-refactor uninstall cleanup so uninstalling a user
        override that restores a builtin plugin does not clear the user's stop intent).
        """
        pid = self._normalize_plugin_id(plugin_id)
        lock_names: List[str] = []
        if remove_meta:
            lock_names.append("plugins")
        if remove_host:
            lock_names.append("hosts")
        if remove_handlers:
            lock_names.append("handlers")

        removed_meta = False
        popped_host: Optional[Any] = None
        removed_handlers = 0
        now = _facade_time().time()

        with self.acquire_locks_in_order(*lock_names):
            if remove_meta and pid in self._plugins:
                self._plugins.pop(pid, None)
                removed_meta = True
            if remove_host:
                popped_host = self._plugin_hosts.pop(pid, None)
            if remove_handlers:
                prefix_dot = f"{pid}."
                prefix_colon = f"{pid}:"
                keys_to_remove = [
                    key
                    for key in list(self.event_handlers.keys())
                    if key.startswith(prefix_dot) or key.startswith(prefix_colon)
                ]
                for key in keys_to_remove:
                    del self.event_handlers[key]
                    removed_handlers += 1

            has_meta = pid in self._plugins
            has_host = pid in self._plugin_hosts
            with self._lifecycle_lock:
                with self._frozen_plugins_lock:
                    if not has_meta and not has_host:
                        self._frozen_plugins.discard(pid)
                with self._frozen_states_lock:
                    if not has_meta and not has_host:
                        self._frozen_states.pop(pid, None)
                rec = self._records.get(pid)
                if rec is not None:
                    if not has_host:
                        rec.execution_handle = None
                        rec.execution_mode = None
                        rec.pool_id = None
                    if not has_meta and not has_host:
                        rec.state = PluginLifecycleState.UNLOADED
                        rec.pending_load_recovery = False
                        if reset_manual_stop:
                            rec.manually_stopped = False
                        rec.stop_generation += 1
                        rec.wake_schedule_generation += 1
                        rec.scheduled_wake = None
                        rec.last_freeze_veto = None
                        rec.last_error = None
                        rec.lifecycle_generation += 1
                        rec.updated_at = now
                    elif not has_meta:
                        rec.pending_load_recovery = False
                    elif not has_host and rec.state in _ACTIVE_LIFECYCLE_STATES:
                        rec.state = PluginLifecycleState.STOPPED
                        rec.pending_load_recovery = False
                        rec.lifecycle_generation += 1
                        rec.updated_at = now
                    elif (
                        not has_host
                        and rec.state is PluginLifecycleState.FAILED
                        and rec.pending_load_recovery
                    ):
                        self._complete_deferred_load_recovery_locked(pid, rec, now)

        if invalidate_cache:
            if removed_meta:
                self._notify_invalidate_snapshot_cache("plugins")
            if popped_host is not None:
                self._notify_invalidate_snapshot_cache("hosts")
            if removed_handlers > 0:
                self._notify_invalidate_snapshot_cache("handlers")
        return {
            "removed_meta": removed_meta,
            "removed_host": popped_host,
            "removed_handlers": removed_handlers,
        }

    def clear_all(
        self,
        *,
        clear_lazy_state: bool = False,
        invalidate_cache: bool = True,
    ) -> List[Tuple[str, Any]]:
        """Atomically clear plugins, hosts, handlers, frozen state, and lifecycle records.

        Returns the list of ``(plugin_id, host)`` pairs that were detached so callers
        can terminate stale processes outside registry locks.
        """
        stale_hosts: List[Tuple[str, Any]] = []
        now = _facade_time().time()
        with self.acquire_locks_in_order("plugins", "hosts", "handlers"):
            stale_hosts = list(self._plugin_hosts.items())
            self._plugin_hosts.clear()
            self._plugins.clear()
            self.event_handlers.clear()
            with self._lifecycle_lock:
                with self._frozen_plugins_lock:
                    self._frozen_plugins.clear()
                with self._frozen_states_lock:
                    self._frozen_states.clear()
                if clear_lazy_state:
                    self._records.clear()
                else:
                    for rec in self._records.values():
                        rec.state = PluginLifecycleState.UNLOADED
                        rec.execution_handle = None
                        rec.execution_mode = None
                        rec.pool_id = None
                        rec.last_error = None
                        rec.pending_load_recovery = False
                        rec.lifecycle_generation += 1
                        rec.updated_at = now

        if invalidate_cache:
            self._notify_invalidate_snapshot_cache(None)
        return stale_hosts
