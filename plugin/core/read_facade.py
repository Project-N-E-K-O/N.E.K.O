"""Cross-thread, non-blocking read facade and user-context boundary for plugin host state.

Provides an isolated boundary between the embedded plugin server thread
(``plugin.core.state``) and callers running on other threads or event loops
such as ``app/agent_server`` and ``plugin/runs``:

- Read paths use non-blocking snapshots only (fresh cache or ``timeout=0``
  try-lock) and NEVER fall back to blocking ``acquire_*_read_lock()`` calls on
  the caller's event loop.
- Returned views (``PluginSummaryView``) and tuples contain only immutable
  scalars (``str``, ``bool``, ``int``), never mutable metadata dicts or live
  ``PluginHost`` handles.
- Lifecycle-change subscriptions late-bind through
  ``plugin.core.state.state.bus_change_hub.subscribe`` so test monkeypatches on
  ``state.bus_change_hub`` remain fully effective.
- Cross-thread user-context writes isolate the payload dict at the boundary and
  delegate to ``plugin.core.state.state.add_user_context_event`` (in-memory
  lock, zero blocking I/O).
- ``PluginSummaryView.lifecycle_state`` is compatible with both pre- and
  post-``PluginLifecycleState`` runtimes: it reads an explicit
  ``lifecycle_state`` field when available and deterministically derives one
  from ``plugin_status``, frozen state, load metadata, and ``is_alive`` when
  absent, without importing ``PluginLifecycleState``.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
import importlib
import sys
from typing import Any, Callable, Dict, Optional

_TRANSITIONAL_LIVE_STATES = frozenset({"starting", "stopping", "freezing"})


@dataclass(frozen=True)
class PluginSummaryView:
    """Immutable, deeply-safe cross-thread snapshot of one plugin's runtime summary."""

    plugin_id: str
    name: str
    lifecycle_state: str
    runtime_load_state: str
    runtime_source_missing: bool
    is_alive: bool


def _default_state() -> Any:
    """Late-bind ``plugin.core.state.state`` without creating a top-level import cycle."""
    mod = sys.modules.get("plugin.core.state")
    if mod is None:
        mod = importlib.import_module("plugin.core.state")
    return mod.state


def _normalize_state_token(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, Enum):
        value = value.value
    if isinstance(value, str):
        token = value.strip().lower()
        return token or None
    return None


def _safe_host_is_alive(host: Any) -> bool:
    if host is None:
        return False
    is_alive = getattr(host, "is_alive", None)
    if not callable(is_alive):
        return False
    try:
        return bool(is_alive())
    except Exception:
        return False


def _safe_host_is_freezing(host: Any) -> bool:
    if host is None:
        return False
    try:
        return bool(getattr(host, "is_freezing", False))
    except Exception:
        return False


def _safe_host_exitcode(host: Any) -> Optional[int]:
    if host is None:
        return None
    try:
        proc = getattr(host, "process", None)
        if proc is None:
            return None
        exitcode = getattr(proc, "exitcode", None)
        return exitcode if isinstance(exitcode, int) and not isinstance(exitcode, bool) else None
    except Exception:
        return None


def _is_plugin_meta_unavailable(meta: Any) -> bool:
    return isinstance(meta, Mapping) and (
        meta.get("runtime_source_missing") is True
        or meta.get("runtime_load_state") == "failed"
    )


def _extract_display_name(meta: Any) -> Optional[str]:
    if not isinstance(meta, Mapping):
        return None
    raw_name = meta.get("name")
    if isinstance(raw_name, str) and raw_name.strip():
        return raw_name
    raw_id = meta.get("id")
    if isinstance(raw_id, str) and raw_id.strip():
        return raw_id
    return None


def _extract_status_token(status_entry: Any) -> Optional[str]:
    if isinstance(status_entry, str):
        return _normalize_state_token(status_entry)
    if not isinstance(status_entry, Mapping):
        return None
    nested = status_entry.get("status")
    if isinstance(nested, Mapping):
        return _normalize_state_token(nested.get("status"))
    return _normalize_state_token(nested)


def _extract_explicit_status_lifecycle(status_entry: Any) -> Optional[str]:
    if not isinstance(status_entry, Mapping):
        return None
    top = _normalize_state_token(status_entry.get("lifecycle_state"))
    if top is not None:
        return top
    nested = status_entry.get("status")
    if isinstance(nested, Mapping):
        return _normalize_state_token(nested.get("lifecycle_state"))
    return None


def _try_snapshot_plugin_status_nowait(state_obj: Any) -> Optional[Dict[str, Any]]:
    """Snapshot ``plugin_status`` without blocking; return ``None`` if lock is contended."""
    status_map = getattr(state_obj, "plugin_status", None)
    if not isinstance(status_map, Mapping):
        return {}
    lock = getattr(state_obj, "plugin_status_lock", None)
    if lock is None or not hasattr(lock, "acquire"):
        try:
            return dict(status_map)
        except Exception:
            return None
    try:
        if not lock.acquire(blocking=False):
            return None
    except Exception:
        return None
    try:
        return dict(status_map)
    except Exception:
        return None
    finally:
        lock.release()


def _try_snapshot_frozen_plugins_nowait(state_obj: Any) -> Optional[frozenset[str]]:
    """Snapshot ``_frozen_plugins`` without blocking; return ``None`` if lock is contended."""
    frozen = getattr(state_obj, "_frozen_plugins", None)
    if not isinstance(frozen, (set, frozenset)):
        return frozenset()
    lock = getattr(state_obj, "_frozen_plugins_lock", None)
    if lock is None or not hasattr(lock, "acquire"):
        try:
            return frozenset(str(pid) for pid in frozen)
        except Exception:
            return None
    try:
        if not lock.acquire(blocking=False):
            return None
    except Exception:
        return None
    try:
        return frozenset(str(pid) for pid in frozen)
    except Exception:
        return None
    finally:
        lock.release()


def _try_snapshot_lifecycle_states_nowait(state_obj: Any) -> Dict[str, str]:
    """Read optional batch lifecycle-state map if exposed by a newer registry."""
    for owner in (state_obj, getattr(state_obj, "runtime_registry", None)):
        if owner is None:
            continue
        getter = getattr(owner, "get_lifecycle_states_snapshot_nowait", None)
        if not callable(getter):
            continue
        try:
            raw = getter()
        except Exception:
            continue
        if isinstance(raw, Mapping):
            resolved: Dict[str, str] = {}
            for k, v in raw.items():
                tok = _normalize_state_token(v)
                if tok is not None:
                    resolved[str(k)] = tok
            return resolved
    return {}


def _try_get_single_lifecycle_state_nowait(state_obj: Any, plugin_id: str) -> Optional[str]:
    """Read optional per-plugin non-blocking lifecycle state if exposed by registry."""
    for owner in (state_obj, getattr(state_obj, "runtime_registry", None)):
        if owner is None:
            continue
        getter = getattr(owner, "get_lifecycle_state_nowait", None)
        if not callable(getter):
            continue
        try:
            tok = _normalize_state_token(getter(plugin_id))
        except Exception:
            continue
        if tok is not None:
            return tok
    return None


def _resolve_lifecycle_state(
    plugin_id: str,
    *,
    state_obj: Any,
    meta: Any,
    host: Any,
    is_alive: bool,
    is_frozen: bool,
    runtime_source_missing: bool,
    runtime_load_state: str,
    status_entry: Any,
    batch_lifecycle_states: Mapping[str, str],
) -> str:
    """Resolve lifecycle state, preferring explicit fields and falling back deterministically."""
    explicit = batch_lifecycle_states.get(plugin_id)
    if explicit is None:
        explicit = _try_get_single_lifecycle_state_nowait(state_obj, plugin_id)
    if explicit is None and isinstance(meta, Mapping):
        explicit = _normalize_state_token(meta.get("lifecycle_state"))
    if explicit is None and host is not None:
        try:
            explicit = _normalize_state_token(getattr(host, "lifecycle_state", None))
        except Exception:
            explicit = None
    if explicit is None:
        explicit = _extract_explicit_status_lifecycle(status_entry)
    if explicit is not None:
        return explicit

    if runtime_source_missing or runtime_load_state == "failed":
        return "failed"

    status_token = _extract_status_token(status_entry)
    if is_alive:
        if _safe_host_is_freezing(host):
            return "freezing"
        if status_token in _TRANSITIONAL_LIVE_STATES:
            return status_token
        return "running"

    if is_frozen:
        return "frozen"
    if status_token is not None and status_token != "running":
        return status_token
    if host is not None:
        exitcode = _safe_host_exitcode(host)
        if exitcode is not None and exitcode != 0:
            return "failed"
        return "stopped"
    if isinstance(meta, Mapping):
        return "stopped"
    return "unloaded"


class PluginHostReadFacade:
    """Thread-safe, non-blocking read facade and user-context write boundary over plugin state."""

    def __init__(self, state_obj: Any = None) -> None:
        self._state = state_obj

    def _resolve_state(self) -> Any:
        if self._state is not None:
            return self._state
        return _default_state()

    def _build_summary_view(
        self,
        plugin_id: str,
        *,
        state_obj: Any,
        meta: Any,
        host: Any,
        status_snapshot: Mapping[str, Any],
        frozen_plugins: frozenset[str],
        batch_lifecycle_states: Mapping[str, str],
    ) -> PluginSummaryView:
        display_name = _extract_display_name(meta) or plugin_id
        runtime_source_missing = bool(
            isinstance(meta, Mapping) and meta.get("runtime_source_missing") is True
        )
        raw_load_state = meta.get("runtime_load_state") if isinstance(meta, Mapping) else None
        runtime_load_state = (
            raw_load_state.strip()
            if isinstance(raw_load_state, str)
            else ""
        )
        is_alive = _safe_host_is_alive(host)
        lifecycle_state = _resolve_lifecycle_state(
            plugin_id,
            state_obj=state_obj,
            meta=meta,
            host=host,
            is_alive=is_alive,
            is_frozen=plugin_id in frozen_plugins,
            runtime_source_missing=runtime_source_missing,
            runtime_load_state=runtime_load_state,
            status_entry=status_snapshot.get(plugin_id),
            batch_lifecycle_states=batch_lifecycle_states,
        )
        return PluginSummaryView(
            plugin_id=plugin_id,
            name=display_name,
            lifecycle_state=lifecycle_state,
            runtime_load_state=runtime_load_state,
            runtime_source_missing=runtime_source_missing,
            is_alive=is_alive,
        )

    def get_plugin_display_name_nowait(self, plugin_id: str) -> Optional[str]:
        """Return a plugin's display name without ever blocking on RWLocks.

        Delegates to ``get_plugins_snapshot_nowait()`` (fresh cache, non-blocking
        ``timeout=0`` refresh, or last cached snapshot under write-lock
        contention — never blocking on ``acquire_plugins_read_lock()``).
        Returns ``None`` on cold-cache contention or unknown plugin so callers
        can fall back to ``plugin_id``.
        """
        if not isinstance(plugin_id, str) or not plugin_id.strip():
            return None
        state_obj = self._resolve_state()
        plugins_meta = state_obj.get_plugins_snapshot_nowait()
        if not isinstance(plugins_meta, Mapping):
            return None
        return _extract_display_name(plugins_meta.get(plugin_id))

    def get_alive_plugins_and_revision_nowait(
        self,
    ) -> tuple[tuple[int, int], tuple[str, ...]]:
        """Return ``((lifecycle_rev, handlers_rev), sorted_alive_plugin_ids)`` without blocking.

        Evaluates ``host.is_alive()`` inside the facade and returns only immutable
        tuples so callers on other threads never touch mutable metadata dicts or
        live ``PluginHost`` handles.

        Raises:
            RuntimeError: If either the hosts or plugins snapshot cannot be
                obtained without blocking.
        """
        state_obj = self._resolve_state()
        hosts = state_obj.get_plugin_hosts_snapshot_nowait()
        plugins_meta = state_obj.get_plugins_snapshot_nowait()
        if hosts is None or plugins_meta is None:
            raise RuntimeError("plugin snapshot unavailable without blocking")
        alive: list[str] = []
        for plugin_id, host in hosts.items():
            meta = plugins_meta.get(plugin_id)
            if _is_plugin_meta_unavailable(meta):
                continue
            if _safe_host_is_alive(host):
                alive.append(str(plugin_id))
        revision = (
            int(state_obj.get_bus_rev("lifecycle")),
            int(state_obj.get_event_handlers_revision()),
        )
        return revision, tuple(sorted(alive))

    def get_plugin_summaries_nowait(self) -> Optional[tuple[PluginSummaryView, ...]]:
        """Return an immutable tuple of ``PluginSummaryView`` objects without blocking.

        Returns ``None`` if any required runtime snapshot (``plugins``,
        ``plugin_hosts``, ``plugin_status``, or ``_frozen_plugins``) is
        unavailable without blocking, so callers never mistake lock contention
        for a real lifecycle state change.
        """
        state_obj = self._resolve_state()
        plugins_meta = state_obj.get_plugins_snapshot_nowait()
        hosts = state_obj.get_plugin_hosts_snapshot_nowait()
        if plugins_meta is None or hosts is None:
            return None
        status_snapshot = _try_snapshot_plugin_status_nowait(state_obj)
        frozen_plugins = _try_snapshot_frozen_plugins_nowait(state_obj)
        if status_snapshot is None or frozen_plugins is None:
            return None
        batch_lifecycle_states = _try_snapshot_lifecycle_states_nowait(state_obj)

        all_keys = sorted(set(plugins_meta.keys()) | set(hosts.keys()), key=str)
        summaries = [
            self._build_summary_view(
                str(raw_pid),
                state_obj=state_obj,
                meta=plugins_meta.get(raw_pid),
                host=hosts.get(raw_pid),
                status_snapshot=status_snapshot,
                frozen_plugins=frozen_plugins,
                batch_lifecycle_states=batch_lifecycle_states,
            )
            for raw_pid in all_keys
        ]
        return tuple(summaries)

    def get_plugin_summary_nowait(self, plugin_id: str) -> Optional[PluginSummaryView]:
        """Return one frozen ``PluginSummaryView`` without blocking, or ``None``.

        Returns ``None`` for unknown plugins or whenever any required runtime
        snapshot (``plugins``, ``plugin_hosts``, ``plugin_status``, or
        ``_frozen_plugins``) cannot be read without blocking.
        """
        if not isinstance(plugin_id, str) or not plugin_id.strip():
            return None
        state_obj = self._resolve_state()
        plugins_meta = state_obj.get_plugins_snapshot_nowait()
        hosts = state_obj.get_plugin_hosts_snapshot_nowait()
        if plugins_meta is None or hosts is None:
            return None
        if plugin_id not in plugins_meta and plugin_id not in hosts:
            return None
        status_snapshot = _try_snapshot_plugin_status_nowait(state_obj)
        frozen_plugins = _try_snapshot_frozen_plugins_nowait(state_obj)
        if status_snapshot is None or frozen_plugins is None:
            return None
        batch_lifecycle_states = _try_snapshot_lifecycle_states_nowait(state_obj)
        return self._build_summary_view(
            plugin_id,
            state_obj=state_obj,
            meta=plugins_meta.get(plugin_id),
            host=hosts.get(plugin_id),
            status_snapshot=status_snapshot,
            frozen_plugins=frozen_plugins,
            batch_lifecycle_states=batch_lifecycle_states,
        )

    def is_plugin_running_and_not_freezing_nowait(self, plugin_id: str) -> Optional[bool]:
        """Return whether ``plugin_id`` has a live non-freezing host without blocking.

        Returns ``None`` when the hosts snapshot is unavailable without blocking.
        """
        if not isinstance(plugin_id, str) or not plugin_id.strip():
            return False
        state_obj = self._resolve_state()
        hosts = state_obj.get_plugin_hosts_snapshot_nowait()
        if hosts is None:
            return None
        host = hosts.get(plugin_id)
        return _safe_host_is_alive(host) and not _safe_host_is_freezing(host)

    def subscribe_lifecycle_changes(
        self,
        callback: Callable[[str, Dict[str, Any]], None],
    ) -> Callable[[], None]:
        """Subscribe to lifecycle bus mutations via late-bound ``bus_change_hub``."""
        state_obj = self._resolve_state()
        return state_obj.bus_change_hub.subscribe("lifecycle", callback)

    def record_user_context_event(
        self,
        bucket_id: str,
        payload: Mapping[str, Any],
    ) -> None:
        """Thread-safely record one user-context event into the plugin cache.

        Isolates ``payload`` at the cross-thread boundary before delegating to
        ``plugin.core.state.state.add_user_context_event`` (pure in-memory lock,
        zero blocking I/O).
        """
        from plugin.core.bus_store import isolate_bus_payload

        state_obj = self._resolve_state()
        isolated = (
            isolate_bus_payload(payload)
            if isinstance(payload, Mapping)
            else {"event": payload}
        )
        state_obj.add_user_context_event(bucket_id, isolated)


read_facade = PluginHostReadFacade()


def get_plugin_host_read_facade() -> PluginHostReadFacade:
    """Return the process-wide ``PluginHostReadFacade`` singleton."""
    return read_facade


__all__ = [
    "PluginHostReadFacade",
    "PluginSummaryView",
    "get_plugin_host_read_facade",
    "read_facade",
]
