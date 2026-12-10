from __future__ import annotations

import asyncio
import contextvars
from contextlib import contextmanager, suppress
from threading import Lock
from typing import Dict, Iterator, Optional, Protocol

__all__ = [
    "_watcher_set",
    "_watcher_pop",
    "active_watcher_count",
    "bus_watcher_owner_scope",
    "current_watcher_owner",
    "dispatch_bus_change",
    "unregister_plugin_watchers",
]


class _WatcherSink(Protocol):
    def _on_remote_change(self, *, bus: str, op: str, delta: Dict[str, object]) -> None: ...


_WATCHER_REGISTRY: Dict[str, _WatcherSink] = {}
_WATCHER_OWNERS: Dict[str, str] = {}
_WATCHER_REGISTRY_LOCK = Lock()
_WATCHER_OWNER_CTX: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "_neko_bus_watcher_owner",
    default=None,
)
_RECEIVER_LOOP: asyncio.AbstractEventLoop | None = None
_READ_CAPACITY_NOTIFY_PENDING = False


@contextmanager
def bus_watcher_owner_scope(plugin_id: str | None) -> Iterator[None]:
    """Bind the active shared-worker tenant ID for bus watcher ownership."""
    owner = plugin_id.strip() if isinstance(plugin_id, str) and plugin_id.strip() else None
    token = _WATCHER_OWNER_CTX.set(owner)
    try:
        yield
    finally:
        _WATCHER_OWNER_CTX.reset(token)


def current_watcher_owner() -> str | None:
    """Return the active shared-worker tenant ID for bus watcher registration, if any."""
    return _WATCHER_OWNER_CTX.get()


def _watcher_get(sub_id: str) -> Optional[_WatcherSink]:
    with _WATCHER_REGISTRY_LOCK:
        return _WATCHER_REGISTRY.get(sub_id)


def _watcher_set(
    sub_id: str,
    watcher: _WatcherSink,
    *,
    plugin_id: str | None = None,
) -> None:
    owner = plugin_id.strip() if isinstance(plugin_id, str) and plugin_id.strip() else None
    with _WATCHER_REGISTRY_LOCK:
        _WATCHER_REGISTRY[sub_id] = watcher
        if owner is not None:
            _WATCHER_OWNERS[sub_id] = owner
        else:
            _WATCHER_OWNERS.pop(sub_id, None)


def _watcher_pop(sub_id: str) -> None:
    with _WATCHER_REGISTRY_LOCK:
        _WATCHER_REGISTRY.pop(sub_id, None)
        _WATCHER_OWNERS.pop(sub_id, None)


def unregister_plugin_watchers(plugin_id: str) -> int:
    """Remove every bus watcher registered by ``plugin_id`` in a shared worker."""
    target = str(plugin_id or "").strip()
    if not target:
        return 0
    removed: list[_WatcherSink] = []
    with _WATCHER_REGISTRY_LOCK:
        owned_ids = [sid for sid, owner in _WATCHER_OWNERS.items() if owner == target]
        for sid in owned_ids:
            _WATCHER_OWNERS.pop(sid, None)
            sink = _WATCHER_REGISTRY.pop(sid, None)
            if sink is not None:
                removed.append(sink)
    for sink in removed:
        on_closed = getattr(sink, "_on_host_closed", None)
        if callable(on_closed):
            with suppress(Exception):
                on_closed()
            continue
        stop_fn = getattr(sink, "stop", None)
        if callable(stop_fn):
            with suppress(Exception):
                stop_fn()
    return len(removed)


def active_watcher_count(plugin_id: str | None = None) -> int:
    """Return active watcher count globally or for one tenant ``plugin_id``."""
    with _WATCHER_REGISTRY_LOCK:
        if plugin_id is None:
            return len(_WATCHER_REGISTRY)
        target = str(plugin_id).strip()
        return sum(1 for sid, owner in _WATCHER_OWNERS.items() if owner == target and sid in _WATCHER_REGISTRY)


def dispatch_bus_change(
    *,
    sub_id: str,
    bus: str,
    op: str,
    delta: Optional[Dict[str, object]] = None,
) -> None:
    sub_id_norm = str(sub_id).strip()
    if not sub_id_norm:
        return
    watcher = _watcher_get(sub_id_norm)
    if watcher is None:
        return
    with suppress(Exception):
        watcher._on_remote_change(bus=str(bus), op=str(op), delta=dict(delta or {}))


def notify_receiver_ready(*, plugin_id: str | None = None) -> None:
    """Hand newly registered async sinks to the persistent receive loop.

    When ``plugin_id`` is provided (shared worker mode), only watchers owned by
    that plugin are notified so already-active roommates are not triggered twice.
    """
    global _RECEIVER_LOOP, _READ_CAPACITY_NOTIFY_PENDING
    target = plugin_id.strip() if isinstance(plugin_id, str) and plugin_id.strip() else None
    with _WATCHER_REGISTRY_LOCK:
        _RECEIVER_LOOP = asyncio.get_running_loop()
        _READ_CAPACITY_NOTIFY_PENDING = False
        if target is None:
            watchers = tuple(_WATCHER_REGISTRY.values())
        else:
            watchers = tuple(
                sink
                for sid, sink in _WATCHER_REGISTRY.items()
                if _WATCHER_OWNERS.get(sid) == target
            )
    for watcher in watchers:
        ready = getattr(watcher, "_on_receiver_ready", None)
        if callable(ready):
            with suppress(Exception):
                ready()


def activate_watcher(watcher: object) -> None:
    """Schedule only on the host's established receiver, never a startup loop."""
    with _WATCHER_REGISTRY_LOCK:
        loop = _RECEIVER_LOOP
    ready = getattr(watcher, "_on_receiver_ready", None)
    if loop is not None and not loop.is_closed() and callable(ready):
        with suppress(RuntimeError):
            loop.call_soon_threadsafe(ready)


def notify_conversation_read_capacity() -> None:
    """Coalesce successful-read capacity hints on the persistent receiver."""
    global _READ_CAPACITY_NOTIFY_PENDING
    with _WATCHER_REGISTRY_LOCK:
        loop = _RECEIVER_LOOP
        if (
            not _WATCHER_REGISTRY or _READ_CAPACITY_NOTIFY_PENDING
            or loop is None or loop.is_closed() or not loop.is_running()
        ):
            return
        _READ_CAPACITY_NOTIFY_PENDING = True
    try:
        loop.call_soon_threadsafe(_dispatch_conversation_read_capacity)
    except RuntimeError:
        with _WATCHER_REGISTRY_LOCK:
            _READ_CAPACITY_NOTIFY_PENDING = False


def _dispatch_conversation_read_capacity() -> None:
    global _READ_CAPACITY_NOTIFY_PENDING
    with _WATCHER_REGISTRY_LOCK:
        _READ_CAPACITY_NOTIFY_PENDING = False
        watchers = tuple(_WATCHER_REGISTRY.values())
    for watcher in watchers:
        ready = getattr(watcher, "_on_read_capacity_available", None)
        if callable(ready):
            with suppress(Exception):
                ready()
