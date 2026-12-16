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

import sys
import threading
import time as _stdlib_time
from contextlib import contextmanager
from typing import Any, Callable, Dict, List, Optional, Set

from plugin._types.events import EventHandler
from plugin.logging_config import get_logger

_DEFAULT_LOCK_TIMEOUT = 10.0
_FALLBACK_LOGGER = get_logger("core.state")
_LOCK_ORDER: Dict[str, int] = {"plugins": 1, "hosts": 2, "handlers": 3}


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
        """Acquire a read lock."""
        resolved_timeout = _resolve_lock_timeout(timeout)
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
        """Acquire a write lock."""
        resolved_timeout = _resolve_lock_timeout(timeout)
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
        """Read-lock context manager."""
        resolved_timeout = _resolve_lock_timeout(timeout)
        if not self.acquire_read(resolved_timeout):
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
        """Write-lock context manager."""
        resolved_timeout = _resolve_lock_timeout(timeout)
        if not self.acquire_write(resolved_timeout):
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
    """Owns plugin metadata/host/handler tables, frozen state, RWLocks, and snapshot cache."""

    def __init__(
        self,
        *,
        on_invalidate_snapshot_cache: Optional[Callable[[Optional[str]], None]] = None,
    ) -> None:
        self._on_invalidate_snapshot_cache = on_invalidate_snapshot_cache

        # In-memory freeze storage.
        self._frozen_states: Dict[str, bytes] = {}
        self._frozen_states_lock = threading.Lock()

        # Track frozen plugins.
        self._frozen_plugins: Set[str] = set()
        self._frozen_plugins_lock = threading.Lock()

        self.plugins: Dict[str, Dict[str, Any]] = {}
        self.plugin_instances: Dict[str, Any] = {}
        self.event_handlers: Dict[str, EventHandler] = {}
        self.plugin_status: Dict[str, Dict[str, Any]] = {}
        self.plugin_hosts: Dict[str, Any] = {}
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
        """Acquire plugin_hosts read lock for concurrent reads."""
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
        now = _facade_time().time()
        with self._snapshot_cache_lock:
            cache = self._snapshot_cache[cache_type]
            cached = cache["data"]
            if cached is not None and (now - cache["timestamp"]) < self._snapshot_cache_ttl:
                return dict(cached)
            generation = self._snapshot_cache_gen[cache_type]
        if not rwlock.acquire_read(timeout=0):
            return dict(cached) if cached is not None else None
        try:
            snapshot = dict(source)
        finally:
            rwlock.release_read()
        self._store_snapshot_cache(cache_type, snapshot, now, generation)
        return dict(snapshot)

    def get_plugins_snapshot_nowait(self) -> Optional[Dict[str, Dict[str, Any]]]:
        """Nonwaiting plugins snapshot; see _get_snapshot_nowait semantics."""
        return self._get_snapshot_nowait("plugins", self._plugins_rwlock, self.plugins)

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
                return dict(cached)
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
                return stale_snapshot
            _facade_logger().warning(
                "Failed to acquire {} read lock within {}s, skipping cache update and returning empty snapshot",
                label,
                timeout,
            )
            return {}

        try:
            snapshot = dict(source)
            captured_at = clock.time()
        finally:
            rwlock.release_read()

        self._store_snapshot_cache(cache_type, snapshot, captured_at, generation)
        return dict(snapshot)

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

    def get_plugin_hosts_snapshot_nowait(self) -> Optional[Dict[str, Any]]:
        """Nonwaiting plugin_hosts snapshot; see _get_snapshot_nowait semantics."""
        return self._get_snapshot_nowait("hosts", self._plugin_hosts_rwlock, self.plugin_hosts)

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

    def register_event_handler(self, plugin_id: str, handler: EventHandler) -> None:
        """Register an event handler for ``plugin_id`` and invalidate handlers cache."""
        meta = getattr(handler, "meta", None)
        event_type = getattr(meta, "event_type", None) or "plugin_entry"
        entry_id = getattr(meta, "id", None)
        if not isinstance(plugin_id, str) or not plugin_id:
            raise ValueError("plugin_id is required")
        if not isinstance(entry_id, str) or not entry_id:
            raise ValueError("handler.meta.id is required")

        with self.acquire_event_handlers_write_lock():
            if event_type == "plugin_entry":
                self.event_handlers[f"{plugin_id}.{entry_id}"] = handler
                self.event_handlers[f"{plugin_id}:plugin_entry:{entry_id}"] = handler
            else:
                self.event_handlers[f"{plugin_id}:{event_type}:{entry_id}"] = handler
        self._notify_invalidate_snapshot_cache("handlers")

    def unregister_event_handler(
        self,
        plugin_id: str,
        entry_id: str,
        event_type: str = "plugin_entry",
    ) -> None:
        """Unregister an event handler for ``plugin_id`` and invalidate handlers cache."""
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
        self._notify_invalidate_snapshot_cache("handlers")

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
        self.plugin_hosts.clear()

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
        """Mark plugin as frozen."""
        with self._frozen_plugins_lock:
            self._frozen_plugins.add(plugin_id)

    def unmark_plugin_frozen(self, plugin_id: str) -> None:
        """Unmark plugin as frozen."""
        with self._frozen_plugins_lock:
            self._frozen_plugins.discard(plugin_id)

    def is_plugin_frozen(self, plugin_id: str) -> bool:
        """Check whether a plugin is frozen."""
        with self._frozen_plugins_lock:
            return plugin_id in self._frozen_plugins

    def get_frozen_plugins(self) -> List[str]:
        """List all frozen plugin IDs."""
        with self._frozen_plugins_lock:
            return list(self._frozen_plugins)
