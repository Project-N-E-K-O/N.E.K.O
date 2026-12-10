from __future__ import annotations

import asyncio
import contextvars
from contextlib import contextmanager, suppress
import itertools
from threading import Lock
from typing import Callable, Dict, Iterator, Optional, Protocol

__all__ = [
    "_watcher_set",
    "_watcher_pop",
    "active_watcher_count",
    "allocate_watcher_generation",
    "bus_watcher_owner_scope",
    "current_watcher_owner",
    "current_watcher_owner_generation",
    "dispatch_bus_change",
    "set_tenant_callback_executor",
    "unregister_plugin_watchers",
]


class _WatcherSink(Protocol):
    def _on_remote_change(self, *, bus: str, op: str, delta: Dict[str, object]) -> None: ...


_WATCHER_REGISTRY: Dict[str, _WatcherSink] = {}
_WATCHER_OWNERS: Dict[str, str] = {}
_WATCHER_CONTEXTS: Dict[str, contextvars.Context] = {}
_WATCHER_UNREGISTERED_EPOCHS: Dict[str, int] = {}
_WATCHER_GEN_COUNTER = itertools.count(1)
_WATCHER_REGISTRY_LOCK = Lock()
_TENANT_CALLBACK_EXECUTOR: Optional[Callable[[str, Callable[[], None]], None]] = None
_WATCHER_OWNER_CTX: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "_neko_bus_watcher_owner",
    default=None,
)
_WATCHER_OWNER_GEN_CTX: contextvars.ContextVar[tuple[str, int] | None] = contextvars.ContextVar(
    "_neko_bus_watcher_owner_gen",
    default=None,
)
_RECEIVER_LOOP: asyncio.AbstractEventLoop | None = None
_READ_CAPACITY_NOTIFY_PENDING = False


def allocate_watcher_generation() -> int:
    """Allocate a process-wide monotonic generation token for shared-worker tenant loads."""
    return next(_WATCHER_GEN_COUNTER)


@contextmanager
def bus_watcher_owner_scope(
    plugin_id: str | None,
    *,
    generation: int | None = None,
) -> Iterator[None]:
    """Bind the active shared-worker tenant ID (and optional load generation) for bus watcher ownership."""
    owner = plugin_id.strip() if isinstance(plugin_id, str) and plugin_id.strip() else None
    token = _WATCHER_OWNER_CTX.set(owner)
    gen_token: contextvars.Token[tuple[str, int] | None] | None = None
    if owner is not None and isinstance(generation, int) and generation > 0:
        gen_token = _WATCHER_OWNER_GEN_CTX.set((owner, generation))
    elif owner is None:
        gen_token = _WATCHER_OWNER_GEN_CTX.set(None)
    try:
        yield
    finally:
        if gen_token is not None:
            _WATCHER_OWNER_GEN_CTX.reset(gen_token)
        _WATCHER_OWNER_CTX.reset(token)


def current_watcher_owner() -> str | None:
    """Return the active shared-worker tenant ID for bus watcher registration, if any."""
    return _WATCHER_OWNER_CTX.get()


def current_watcher_owner_generation() -> tuple[str, int] | None:
    """Return the active shared-worker ``(plugin_id, generation)`` pair, if bound."""
    return _WATCHER_OWNER_GEN_CTX.get()


def _close_watcher_sink_best_effort(sink: object) -> None:
    on_closed = getattr(sink, "_on_host_closed", None)
    if callable(on_closed):
        with suppress(Exception):
            on_closed()
        return
    stop_fn = getattr(sink, "stop", None)
    if callable(stop_fn):
        with suppress(Exception):
            stop_fn()


def _watcher_get(sub_id: str) -> Optional[_WatcherSink]:
    with _WATCHER_REGISTRY_LOCK:
        return _WATCHER_REGISTRY.get(sub_id)


def set_tenant_callback_executor(
    executor: Optional[Callable[[str, Callable[[], None]], None]],
) -> None:
    """Register (or clear) the shared-worker callback wrapper that restores tenant scope."""
    global _TENANT_CALLBACK_EXECUTOR
    with _WATCHER_REGISTRY_LOCK:
        _TENANT_CALLBACK_EXECUTOR = executor


def _invoke_watcher_callback(
    watcher: object,
    owner: str | None,
    owner_ctx: contextvars.Context | None,
    attr_name: str,
) -> None:
    callback = getattr(watcher, attr_name, None)
    if not callable(callback):
        return
    with _WATCHER_REGISTRY_LOCK:
        executor = _TENANT_CALLBACK_EXECUTOR
    with suppress(Exception):
        if executor is not None and owner is not None:
            executor(owner, callback)
        elif owner_ctx is not None:
            owner_ctx.copy().run(callback)
        else:
            callback()


def _watcher_set(
    sub_id: str,
    watcher: _WatcherSink,
    *,
    plugin_id: str | None = None,
    generation: int | None = None,
    close_on_reject: bool = True,
) -> bool:
    owner = plugin_id.strip() if isinstance(plugin_id, str) and plugin_id.strip() else None
    eff_gen: int | None = generation if isinstance(generation, int) and generation > 0 else None
    if eff_gen is None and owner is not None:
        ctx_pair = _WATCHER_OWNER_GEN_CTX.get()
        if ctx_pair is not None and ctx_pair[0] == owner:
            eff_gen = ctx_pair[1]
    captured_ctx = contextvars.copy_context()
    rejected = False
    with _WATCHER_REGISTRY_LOCK:
        if (
            owner is not None
            and eff_gen is not None
            and eff_gen <= _WATCHER_UNREGISTERED_EPOCHS.get(owner, 0)
        ):
            rejected = True
        else:
            _WATCHER_REGISTRY[sub_id] = watcher
            _WATCHER_CONTEXTS[sub_id] = captured_ctx
            if owner is not None:
                _WATCHER_OWNERS[sub_id] = owner
            else:
                _WATCHER_OWNERS.pop(sub_id, None)
    if rejected:
        if close_on_reject:
            _close_watcher_sink_best_effort(watcher)
        return False
    return True


def _watcher_pop(sub_id: str) -> None:
    with _WATCHER_REGISTRY_LOCK:
        _WATCHER_REGISTRY.pop(sub_id, None)
        _WATCHER_OWNERS.pop(sub_id, None)
        _WATCHER_CONTEXTS.pop(sub_id, None)


def unregister_plugin_watchers(
    plugin_id: str,
    *,
    generation: int | None = None,
) -> int:
    """Remove every bus watcher registered by ``plugin_id`` in a shared worker.

    When ``generation`` is provided, also fence any delayed registration from
    that generation (or older) so in-flight ``asyncio.to_thread(watcher.start)``
    calls cannot re-register after teardown finishes.
    """
    target = str(plugin_id or "").strip()
    if not target:
        return 0
    removed: list[_WatcherSink] = []
    with _WATCHER_REGISTRY_LOCK:
        if isinstance(generation, int) and generation > 0:
            prev = _WATCHER_UNREGISTERED_EPOCHS.get(target, 0)
            if generation > prev:
                _WATCHER_UNREGISTERED_EPOCHS[target] = generation
        owned_ids = [sid for sid, owner in _WATCHER_OWNERS.items() if owner == target]
        for sid in owned_ids:
            _WATCHER_OWNERS.pop(sid, None)
            _WATCHER_CONTEXTS.pop(sid, None)
            sink = _WATCHER_REGISTRY.pop(sid, None)
            if sink is not None:
                removed.append(sink)
    for sink in removed:
        _close_watcher_sink_best_effort(sink)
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
    owner: str | None = None
    owner_ctx: contextvars.Context | None = None
    with _WATCHER_REGISTRY_LOCK:
        loop = _RECEIVER_LOOP
        for sid, sink in _WATCHER_REGISTRY.items():
            if sink is watcher:
                owner = _WATCHER_OWNERS.get(sid)
                owner_ctx = _WATCHER_CONTEXTS.get(sid)
                break
    ready = getattr(watcher, "_on_receiver_ready", None)
    if loop is not None and not loop.is_closed() and callable(ready):
        with suppress(RuntimeError):
            loop.call_soon_threadsafe(
                _invoke_watcher_callback,
                watcher,
                owner,
                owner_ctx,
                "_on_receiver_ready",
                context=contextvars.Context(),
            )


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
        # Use a clean Context so fan-out never inherits the notifying tenant's contextvars.
        loop.call_soon_threadsafe(
            _dispatch_conversation_read_capacity,
            context=contextvars.Context(),
        )
    except RuntimeError:
        with _WATCHER_REGISTRY_LOCK:
            _READ_CAPACITY_NOTIFY_PENDING = False


def _dispatch_conversation_read_capacity() -> None:
    global _READ_CAPACITY_NOTIFY_PENDING
    with _WATCHER_REGISTRY_LOCK:
        _READ_CAPACITY_NOTIFY_PENDING = False
        entries = tuple(
            (sink, _WATCHER_OWNERS.get(sid), _WATCHER_CONTEXTS.get(sid))
            for sid, sink in _WATCHER_REGISTRY.items()
        )
    for watcher, owner, owner_ctx in entries:
        _invoke_watcher_callback(
            watcher,
            owner,
            owner_ctx,
            "_on_read_capacity_available",
        )
