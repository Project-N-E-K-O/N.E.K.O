"""Plugin runtime-state facade module.

Provides the process-wide ``GlobalState`` thin read/write facade (and its
``state`` singleton) over three orthogonal services:

- ``PluginRuntimeRegistry`` (``plugin.core.runtime_registry``): plugin
  metadata, hosts, event handlers, frozen state, RWLocks, and snapshot cache.
- ``BusMemoryStore`` (``plugin.core.bus_store``): message/event/lifecycle
  deques, queues, tombstones, pending deletes, subscriptions, downlink senders,
  and ``BusChangeHub``.
- ``UserContextCache`` (``plugin.core.user_context_cache``): per-bucket
  user-context ring buffer and utterance-bus self-registration.

Module-level constants, ``time``, ``logger``, and transport helpers live here
as the authoritative patch surface; the three sub-modules read them late-bound
through ``sys.modules.get("plugin.core.state")`` so monkeypatches on
``plugin.core.state`` continue to take effect.
"""

from __future__ import annotations

import asyncio
import importlib  # noqa: F401 - retained for facade patch compatibility
import itertools  # noqa: F401 - retained for facade patch compatibility
import math  # noqa: F401 - retained for facade patch compatibility
import sys  # noqa: F401 - retained for facade patch compatibility
import threading
import time  # noqa: F401 - late-bound by sub-modules and patched by fake_clock
import uuid  # noqa: F401 - retained for facade patch compatibility
import weakref
from collections import deque  # noqa: F401 - retained for facade patch compatibility
from contextlib import contextmanager  # noqa: F401 - retained for facade patch compatibility
from typing import Any, Callable, Deque, Dict, List, Optional, Set, Tuple

from plugin._types.events import EventHandler
from plugin.core.child_settings import (
    get_event_queue_max as _get_event_queue_max,
    get_lifecycle_queue_max as _get_lifecycle_queue_max,
    get_message_plane_store_maxlen as _get_message_plane_store_maxlen,
    get_message_queue_max as _get_message_queue_max,
    resolve_message_plane_rpc_endpoint,  # noqa: F401 - late-bound by bus_store
)
from plugin.core.message_plane_transport import (
    format_rpc_error,  # noqa: F401 - late-bound by bus_store
)
from plugin.logging_config import get_logger

EVENT_QUEUE_MAX = _get_event_queue_max()
LIFECYCLE_QUEUE_MAX = _get_lifecycle_queue_max()
MESSAGE_PLANE_STORE_MAXLEN = _get_message_plane_store_maxlen()
MESSAGE_QUEUE_MAX = _get_message_queue_max()

try:
    import zmq  # noqa: F401 - late-bound by bus_store
except Exception:  # pragma: no cover
    zmq = None

try:
    import ormsgpack  # noqa: F401 - late-bound by bus_store
except Exception:  # pragma: no cover
    ormsgpack = None

MAX_DELETED_BUS_IDS = 20000
MAX_PUBLISHED_BUS_IDS = max(
    MAX_DELETED_BUS_IDS,
    MESSAGE_PLANE_STORE_MAXLEN,
    EVENT_QUEUE_MAX,
    LIFECYCLE_QUEUE_MAX,
)
MAX_CONVERSATION_SUBSCRIPTIONS = 4096
MAX_PLUGIN_CONVERSATION_SUBSCRIPTIONS = 128
_PENDING_DELETE_RETRY_BACKOFF_SECONDS = 1.0
_PENDING_DELETE_FLUSH_BATCH_SIZE = 500

# Default lock timeout in seconds.
DEFAULT_LOCK_TIMEOUT = 10.0

logger = get_logger("core.state")

# Sub-modules MUST be imported AFTER constants and ``logger`` are bound above,
# and none of them may import ``plugin.core.state`` at module top level.
from plugin.core.bus_store import BusChangeHub, BusMemoryStore  # noqa: E402
from plugin.core.runtime_registry import (  # noqa: E402
    PluginRuntimeRegistry,
    RWLock,
    timed_lock,  # noqa: F401 - re-exported on facade module
)
from plugin.core.user_context_cache import (  # noqa: E402
    UserContextCache,
    register_user_utterance_context_sink,
)


class GlobalState:
    """Thin read/write facade composing runtime registry, bus store, and user-context cache."""

    def __init__(self) -> None:
        gs_ref = weakref.ref(self)
        reg_ref: list[weakref.ref[PluginRuntimeRegistry]] = []
        bus_ref: list[weakref.ref[BusMemoryStore]] = []

        def _on_invalidate_snapshot_cache(cache_type: Optional[str] = None) -> None:
            gs = gs_ref()
            if gs is not None:
                gs.invalidate_snapshot_cache(cache_type)
                return
            reg = reg_ref[0]() if reg_ref else None
            if reg is not None:
                reg.invalidate_snapshot_cache(cache_type)

        def _on_rpc_get_recent_messages(*, limit: int, timeout: float) -> List[Dict[str, Any]]:
            gs = gs_ref()
            if gs is not None:
                return gs._message_plane_rpc_get_recent_messages(limit=limit, timeout=timeout)
            store = bus_ref[0]() if bus_ref else None
            if store is not None:
                return store._message_plane_rpc_get_recent_messages(limit=limit, timeout=timeout)
            raise RuntimeError("BusMemoryStore is no longer alive")

        def _on_flush_pending_deletes() -> None:
            gs = gs_ref()
            if gs is not None:
                gs.flush_pending_message_plane_deletes()
                return
            store = bus_ref[0]() if bus_ref else None
            if store is not None:
                store.flush_pending_message_plane_deletes()

        self.runtime_registry = PluginRuntimeRegistry(
            on_invalidate_snapshot_cache=_on_invalidate_snapshot_cache,
        )
        reg_ref.append(weakref.ref(self.runtime_registry))
        self.bus_store = BusMemoryStore(
            rpc_get_recent_messages=_on_rpc_get_recent_messages,
            flush_pending_deletes=_on_flush_pending_deletes,
        )
        bus_ref.append(weakref.ref(self.bus_store))
        self.user_context = UserContextCache()

    # ── Runtime registry read/write property proxies ────────────────────────

    @property
    def plugins(self) -> Dict[str, Dict[str, Any]]:
        return self.runtime_registry.plugins

    @plugins.setter
    def plugins(self, value: Dict[str, Dict[str, Any]]) -> None:
        self.runtime_registry.plugins = value

    @property
    def plugin_instances(self) -> Dict[str, Any]:
        return self.runtime_registry.plugin_instances

    @plugin_instances.setter
    def plugin_instances(self, value: Dict[str, Any]) -> None:
        self.runtime_registry.plugin_instances = value

    @property
    def event_handlers(self) -> Dict[str, EventHandler]:
        return self.runtime_registry.event_handlers

    @event_handlers.setter
    def event_handlers(self, value: Dict[str, EventHandler]) -> None:
        self.runtime_registry.event_handlers = value

    @property
    def plugin_status(self) -> Dict[str, Dict[str, Any]]:
        return self.runtime_registry.plugin_status

    @plugin_status.setter
    def plugin_status(self, value: Dict[str, Dict[str, Any]]) -> None:
        self.runtime_registry.plugin_status = value

    @property
    def plugin_hosts(self) -> Dict[str, Any]:
        return self.runtime_registry.plugin_hosts

    @plugin_hosts.setter
    def plugin_hosts(self, value: Dict[str, Any]) -> None:
        self.runtime_registry.plugin_hosts = value

    @property
    def plugin_status_lock(self) -> threading.Lock:
        return self.runtime_registry.plugin_status_lock

    @plugin_status_lock.setter
    def plugin_status_lock(self, value: threading.Lock) -> None:
        self.runtime_registry.plugin_status_lock = value

    @property
    def _plugins_rwlock(self) -> RWLock:
        return self.runtime_registry._plugins_rwlock

    @_plugins_rwlock.setter
    def _plugins_rwlock(self, value: RWLock) -> None:
        self.runtime_registry._plugins_rwlock = value

    @property
    def _plugin_hosts_rwlock(self) -> RWLock:
        return self.runtime_registry._plugin_hosts_rwlock

    @_plugin_hosts_rwlock.setter
    def _plugin_hosts_rwlock(self, value: RWLock) -> None:
        self.runtime_registry._plugin_hosts_rwlock = value

    @property
    def _event_handlers_rwlock(self) -> RWLock:
        return self.runtime_registry._event_handlers_rwlock

    @_event_handlers_rwlock.setter
    def _event_handlers_rwlock(self, value: RWLock) -> None:
        self.runtime_registry._event_handlers_rwlock = value

    @property
    def _frozen_states(self) -> Dict[str, bytes]:
        return self.runtime_registry._frozen_states

    @_frozen_states.setter
    def _frozen_states(self, value: Dict[str, bytes]) -> None:
        self.runtime_registry._frozen_states = value

    @property
    def _frozen_states_lock(self) -> threading.Lock:
        return self.runtime_registry._frozen_states_lock

    @_frozen_states_lock.setter
    def _frozen_states_lock(self, value: threading.Lock) -> None:
        self.runtime_registry._frozen_states_lock = value

    @property
    def _frozen_plugins(self) -> Set[str]:
        return self.runtime_registry._frozen_plugins

    @_frozen_plugins.setter
    def _frozen_plugins(self, value: Set[str]) -> None:
        self.runtime_registry._frozen_plugins = value

    @property
    def _frozen_plugins_lock(self) -> threading.Lock:
        return self.runtime_registry._frozen_plugins_lock

    @_frozen_plugins_lock.setter
    def _frozen_plugins_lock(self, value: threading.Lock) -> None:
        self.runtime_registry._frozen_plugins_lock = value

    @property
    def _snapshot_cache_lock(self) -> threading.Lock:
        return self.runtime_registry._snapshot_cache_lock

    @_snapshot_cache_lock.setter
    def _snapshot_cache_lock(self, value: threading.Lock) -> None:
        self.runtime_registry._snapshot_cache_lock = value

    @property
    def _snapshot_cache(self) -> Dict[str, Dict[str, Any]]:
        return self.runtime_registry._snapshot_cache

    @_snapshot_cache.setter
    def _snapshot_cache(self, value: Dict[str, Dict[str, Any]]) -> None:
        self.runtime_registry._snapshot_cache = value

    @property
    def _snapshot_cache_ttl(self) -> float:
        return self.runtime_registry._snapshot_cache_ttl

    @_snapshot_cache_ttl.setter
    def _snapshot_cache_ttl(self, value: float) -> None:
        self.runtime_registry._snapshot_cache_ttl = value

    @property
    def _snapshot_cache_gen(self) -> Dict[str, int]:
        return self.runtime_registry._snapshot_cache_gen

    @_snapshot_cache_gen.setter
    def _snapshot_cache_gen(self, value: Dict[str, int]) -> None:
        self.runtime_registry._snapshot_cache_gen = value

    # ── Bus store read/write property proxies ───────────────────────────────

    @property
    def _lock(self) -> threading.Lock:
        return self.bus_store._lock

    @_lock.setter
    def _lock(self, value: threading.Lock) -> None:
        self.bus_store._lock = value

    @property
    def _next_id(self) -> int:
        return self.bus_store._next_id

    @_next_id.setter
    def _next_id(self, value: int) -> None:
        self.bus_store._next_id = value

    @property
    def _subs(self) -> Dict[str, Dict[int, Callable[[str, Dict[str, Any]], None]]]:
        return self.bus_store._subs

    @_subs.setter
    def _subs(self, value: Dict[str, Dict[int, Callable[[str, Dict[str, Any]], None]]]) -> None:
        self.bus_store._subs = value

    @property
    def _event_queue(self) -> Optional[asyncio.Queue]:
        return self.bus_store._event_queue

    @_event_queue.setter
    def _event_queue(self, value: Optional[asyncio.Queue]) -> None:
        self.bus_store._event_queue = value

    @property
    def _lifecycle_queue(self) -> Optional[asyncio.Queue]:
        return self.bus_store._lifecycle_queue

    @_lifecycle_queue.setter
    def _lifecycle_queue(self, value: Optional[asyncio.Queue]) -> None:
        self.bus_store._lifecycle_queue = value

    @property
    def _plugin_comm_queue(self) -> Optional[asyncio.Queue]:
        return self.bus_store._plugin_comm_queue

    @_plugin_comm_queue.setter
    def _plugin_comm_queue(self, value: Optional[asyncio.Queue]) -> None:
        self.bus_store._plugin_comm_queue = value

    @property
    def _plugin_comm_lock(self) -> threading.Lock:
        return self.bus_store._plugin_comm_lock

    @_plugin_comm_lock.setter
    def _plugin_comm_lock(self, value: threading.Lock) -> None:
        self.bus_store._plugin_comm_lock = value

    @property
    def plugin_control_ingress(self) -> Optional[Any]:
        return self.bus_store.plugin_control_ingress

    @plugin_control_ingress.setter
    def plugin_control_ingress(self, value: Optional[Any]) -> None:
        self.bus_store.plugin_control_ingress = value

    @property
    def _plugin_downlink_senders(self) -> Dict[str, Any]:
        return self.bus_store._plugin_downlink_senders

    @_plugin_downlink_senders.setter
    def _plugin_downlink_senders(self, value: Dict[str, Any]) -> None:
        self.bus_store._plugin_downlink_senders = value

    @property
    def _plugin_downlink_senders_lock(self) -> threading.Lock:
        return self.bus_store._plugin_downlink_senders_lock

    @_plugin_downlink_senders_lock.setter
    def _plugin_downlink_senders_lock(self, value: threading.Lock) -> None:
        self.bus_store._plugin_downlink_senders_lock = value

    @property
    def _bus_store_lock(self) -> threading.RLock:
        return self.bus_store._bus_store_lock

    @_bus_store_lock.setter
    def _bus_store_lock(self, value: threading.RLock) -> None:
        self.bus_store._bus_store_lock = value

    @property
    def _message_store(self) -> Deque[Dict[str, Any]]:
        return self.bus_store._message_store

    @_message_store.setter
    def _message_store(self, value: Deque[Dict[str, Any]]) -> None:
        self.bus_store._message_store = value

    @property
    def _event_store(self) -> Deque[Dict[str, Any]]:
        return self.bus_store._event_store

    @_event_store.setter
    def _event_store(self, value: Deque[Dict[str, Any]]) -> None:
        self.bus_store._event_store = value

    @property
    def _lifecycle_store(self) -> Deque[Dict[str, Any]]:
        return self.bus_store._lifecycle_store

    @_lifecycle_store.setter
    def _lifecycle_store(self, value: Deque[Dict[str, Any]]) -> None:
        self.bus_store._lifecycle_store = value

    @property
    def _deleted_message_ids(self) -> Set[str]:
        return self.bus_store._deleted_message_ids

    @_deleted_message_ids.setter
    def _deleted_message_ids(self, value: Set[str]) -> None:
        self.bus_store._deleted_message_ids = value

    @property
    def _deleted_event_ids(self) -> Set[str]:
        return self.bus_store._deleted_event_ids

    @_deleted_event_ids.setter
    def _deleted_event_ids(self, value: Set[str]) -> None:
        self.bus_store._deleted_event_ids = value

    @property
    def _deleted_lifecycle_ids(self) -> Set[str]:
        return self.bus_store._deleted_lifecycle_ids

    @_deleted_lifecycle_ids.setter
    def _deleted_lifecycle_ids(self, value: Set[str]) -> None:
        self.bus_store._deleted_lifecycle_ids = value

    @property
    def _deleted_message_ids_order(self) -> Deque[str]:
        return self.bus_store._deleted_message_ids_order

    @_deleted_message_ids_order.setter
    def _deleted_message_ids_order(self, value: Deque[str]) -> None:
        self.bus_store._deleted_message_ids_order = value

    @property
    def _deleted_event_ids_order(self) -> Deque[str]:
        return self.bus_store._deleted_event_ids_order

    @_deleted_event_ids_order.setter
    def _deleted_event_ids_order(self, value: Deque[str]) -> None:
        self.bus_store._deleted_event_ids_order = value

    @property
    def _deleted_lifecycle_ids_order(self) -> Deque[str]:
        return self.bus_store._deleted_lifecycle_ids_order

    @_deleted_lifecycle_ids_order.setter
    def _deleted_lifecycle_ids_order(self, value: Deque[str]) -> None:
        self.bus_store._deleted_lifecycle_ids_order = value

    @property
    def _pending_event_deletes(self) -> Dict[str, Dict[str, Any]]:
        return self.bus_store._pending_event_deletes

    @_pending_event_deletes.setter
    def _pending_event_deletes(self, value: Dict[str, Dict[str, Any]]) -> None:
        self.bus_store._pending_event_deletes = value

    @property
    def _pending_lifecycle_deletes(self) -> Dict[str, Dict[str, Any]]:
        return self.bus_store._pending_lifecycle_deletes

    @_pending_lifecycle_deletes.setter
    def _pending_lifecycle_deletes(self, value: Dict[str, Dict[str, Any]]) -> None:
        self.bus_store._pending_lifecycle_deletes = value

    @property
    def _unpublished_event_counts(self) -> Dict[str, int]:
        return self.bus_store._unpublished_event_counts

    @_unpublished_event_counts.setter
    def _unpublished_event_counts(self, value: Dict[str, int]) -> None:
        self.bus_store._unpublished_event_counts = value

    @property
    def _unpublished_lifecycle_counts(self) -> Dict[str, int]:
        return self.bus_store._unpublished_lifecycle_counts

    @_unpublished_lifecycle_counts.setter
    def _unpublished_lifecycle_counts(self, value: Dict[str, int]) -> None:
        self.bus_store._unpublished_lifecycle_counts = value

    @property
    def _published_event_ids(self) -> Dict[str, None]:
        return self.bus_store._published_event_ids

    @_published_event_ids.setter
    def _published_event_ids(self, value: Dict[str, None]) -> None:
        self.bus_store._published_event_ids = value

    @property
    def _published_lifecycle_ids(self) -> Dict[str, None]:
        return self.bus_store._published_lifecycle_ids

    @_published_lifecycle_ids.setter
    def _published_lifecycle_ids(self, value: Dict[str, None]) -> None:
        self.bus_store._published_lifecycle_ids = value

    @property
    def _dropped_pending_delete_counts(self) -> Dict[str, int]:
        return self.bus_store._dropped_pending_delete_counts

    @_dropped_pending_delete_counts.setter
    def _dropped_pending_delete_counts(self, value: Dict[str, int]) -> None:
        self.bus_store._dropped_pending_delete_counts = value

    @property
    def _pending_delete_retry_after(self) -> Dict[str, float]:
        return self.bus_store._pending_delete_retry_after

    @_pending_delete_retry_after.setter
    def _pending_delete_retry_after(self, value: Dict[str, float]) -> None:
        self.bus_store._pending_delete_retry_after = value

    @property
    def _plane_bridge_hook_lock(self) -> threading.Lock:
        return self.bus_store._plane_bridge_hook_lock

    @_plane_bridge_hook_lock.setter
    def _plane_bridge_hook_lock(self, value: threading.Lock) -> None:
        self.bus_store._plane_bridge_hook_lock = value

    @property
    def _plane_bridge_flush_hook_registered(self) -> bool:
        return self.bus_store._plane_bridge_flush_hook_registered

    @_plane_bridge_flush_hook_registered.setter
    def _plane_bridge_flush_hook_registered(self, value: bool) -> None:
        self.bus_store._plane_bridge_flush_hook_registered = value

    @property
    def _bus_rev_lock(self) -> threading.Lock:
        return self.bus_store._bus_rev_lock

    @_bus_rev_lock.setter
    def _bus_rev_lock(self, value: threading.Lock) -> None:
        self.bus_store._bus_rev_lock = value

    @property
    def _bus_rev(self) -> Dict[str, int]:
        return self.bus_store._bus_rev

    @_bus_rev.setter
    def _bus_rev(self, value: Dict[str, int]) -> None:
        self.bus_store._bus_rev = value

    @property
    def bus_change_hub(self) -> BusChangeHub:
        return self.bus_store.bus_change_hub

    @bus_change_hub.setter
    def bus_change_hub(self, value: BusChangeHub) -> None:
        self.bus_store.bus_change_hub = value

    @property
    def _bus_subscriptions_lock(self) -> threading.Lock:
        return self.bus_store._bus_subscriptions_lock

    @_bus_subscriptions_lock.setter
    def _bus_subscriptions_lock(self, value: threading.Lock) -> None:
        self.bus_store._bus_subscriptions_lock = value

    @property
    def _bus_subscriptions(self) -> Dict[str, Dict[str, Dict[str, Any]]]:
        return self.bus_store._bus_subscriptions

    @_bus_subscriptions.setter
    def _bus_subscriptions(self, value: Dict[str, Dict[str, Dict[str, Any]]]) -> None:
        self.bus_store._bus_subscriptions = value

    @property
    def _message_plane_rpc_lock(self) -> threading.Lock:
        return self.bus_store._message_plane_rpc_lock

    @_message_plane_rpc_lock.setter
    def _message_plane_rpc_lock(self, value: threading.Lock) -> None:
        self.bus_store._message_plane_rpc_lock = value

    @property
    def _message_plane_rpc(self) -> Optional[Any]:
        return self.bus_store._message_plane_rpc

    @_message_plane_rpc.setter
    def _message_plane_rpc(self, value: Optional[Any]) -> None:
        self.bus_store._message_plane_rpc = value

    @property
    def _messages_cache_last_sync_ts(self) -> float:
        return self.bus_store._messages_cache_last_sync_ts

    @_messages_cache_last_sync_ts.setter
    def _messages_cache_last_sync_ts(self, value: float) -> None:
        self.bus_store._messages_cache_last_sync_ts = value

    @property
    def _messages_cache_limit(self) -> int:
        return self.bus_store._messages_cache_limit

    @_messages_cache_limit.setter
    def _messages_cache_limit(self, value: int) -> None:
        self.bus_store._messages_cache_limit = value

    @property
    def _messages_cache_sync_lock(self) -> threading.Lock:
        return self.bus_store._messages_cache_sync_lock

    @_messages_cache_sync_lock.setter
    def _messages_cache_sync_lock(self, value: threading.Lock) -> None:
        self.bus_store._messages_cache_sync_lock = value

    # ── User context cache read/write property proxies ──────────────────────

    @property
    def _user_context_lock(self) -> threading.Lock:
        return self.user_context._user_context_lock

    @_user_context_lock.setter
    def _user_context_lock(self, value: threading.Lock) -> None:
        self.user_context._user_context_lock = value

    @property
    def _user_context_store(self) -> Dict[str, Deque[Dict[str, Any]]]:
        return self.user_context._user_context_store

    @_user_context_store.setter
    def _user_context_store(self, value: Dict[str, Deque[Dict[str, Any]]]) -> None:
        self.user_context._user_context_store = value

    @property
    def _user_context_default_maxlen(self) -> int:
        return self.user_context._user_context_default_maxlen

    @_user_context_default_maxlen.setter
    def _user_context_default_maxlen(self, value: int) -> None:
        self.user_context._user_context_default_maxlen = value

    @property
    def _user_context_ttl_seconds(self) -> float:
        return self.user_context._user_context_ttl_seconds

    @_user_context_ttl_seconds.setter
    def _user_context_ttl_seconds(self, value: float) -> None:
        self.user_context._user_context_ttl_seconds = value

    # ── Lazy queue properties ───────────────────────────────────────────────

    @property
    def event_queue(self) -> asyncio.Queue:
        return self.bus_store.event_queue

    @property
    def lifecycle_queue(self) -> asyncio.Queue:
        return self.bus_store.lifecycle_queue

    @property
    def plugin_comm_queue(self) -> asyncio.Queue:
        """Central in-process queue for plugin-to-plugin requests (asyncio.Queue)."""
        return self.bus_store.plugin_comm_queue

    # ── Delegated runtime registry methods ──────────────────────────────────

    def acquire_plugins_write_lock(self, timeout: Optional[float] = None):
        return self.runtime_registry.acquire_plugins_write_lock(timeout)

    def acquire_plugin_hosts_write_lock(self, timeout: Optional[float] = None):
        return self.runtime_registry.acquire_plugin_hosts_write_lock(timeout)

    def acquire_event_handlers_write_lock(self, timeout: Optional[float] = None):
        return self.runtime_registry.acquire_event_handlers_write_lock(timeout)

    def acquire_plugins_read_lock(self, timeout: Optional[float] = None):
        return self.runtime_registry.acquire_plugins_read_lock(timeout)

    def acquire_plugin_hosts_read_lock(self, timeout: Optional[float] = None):
        return self.runtime_registry.acquire_plugin_hosts_read_lock(timeout)

    def acquire_event_handlers_read_lock(self, timeout: Optional[float] = None):
        return self.runtime_registry.acquire_event_handlers_read_lock(timeout)

    def get_plugins_snapshot(self, timeout: float = 2.0) -> Dict[str, Dict[str, Any]]:
        return self.runtime_registry.get_plugins_snapshot(timeout=timeout)

    def get_plugin_hosts_snapshot(self, timeout: float = 2.0) -> Dict[str, Any]:
        return self.runtime_registry.get_plugin_hosts_snapshot(timeout=timeout)

    def get_event_handlers_snapshot(self, timeout: float = 2.0) -> Dict[str, EventHandler]:
        return self.runtime_registry.get_event_handlers_snapshot(timeout=timeout)

    def _snapshot_cache_generation(self, cache_type: str) -> int:
        return self.runtime_registry._snapshot_cache_generation(cache_type)

    def get_event_handlers_revision(self) -> int:
        return self.runtime_registry.get_event_handlers_revision()

    def _store_snapshot_cache(
        self,
        cache_type: str,
        snapshot: Dict[str, Any],
        now: float,
        generation: int,
    ) -> None:
        self.runtime_registry._store_snapshot_cache(cache_type, snapshot, now, generation)

    def _get_snapshot_nowait_with_freshness(
        self,
        cache_type: str,
        rwlock: RWLock,
        source: Dict[str, Any],
    ) -> Tuple[Optional[Dict[str, Any]], bool]:
        return self.runtime_registry._get_snapshot_nowait_with_freshness(
            cache_type, rwlock, source
        )

    def _get_snapshot_nowait(
        self,
        cache_type: str,
        rwlock: RWLock,
        source: Dict[str, Any],
    ) -> Optional[Dict[str, Any]]:
        return self.runtime_registry._get_snapshot_nowait(cache_type, rwlock, source)

    def get_plugins_snapshot_nowait(self) -> Optional[Dict[str, Dict[str, Any]]]:
        return self.runtime_registry.get_plugins_snapshot_nowait()

    def get_plugins_snapshot_nowait_with_freshness(
        self,
    ) -> Tuple[Optional[Dict[str, Dict[str, Any]]], bool]:
        return self.runtime_registry.get_plugins_snapshot_nowait_with_freshness()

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
        return self.runtime_registry._get_snapshot_cached_with_freshness(
            cache_type,
            rwlock,
            source,
            timeout=timeout,
            force=force,
            label=label,
        )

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
        return self.runtime_registry._get_snapshot_cached(
            cache_type,
            rwlock,
            source,
            timeout=timeout,
            force=force,
            label=label,
        )

    def get_plugins_snapshot_cached(
        self,
        timeout: float = 2.0,
        force: bool = False,
    ) -> Dict[str, Dict[str, Any]]:
        return self.runtime_registry.get_plugins_snapshot_cached(timeout=timeout, force=force)

    def get_plugins_snapshot_cached_with_freshness(
        self,
        timeout: float = 2.0,
        force: bool = False,
    ) -> Tuple[Dict[str, Dict[str, Any]], bool]:
        return self.runtime_registry.get_plugins_snapshot_cached_with_freshness(
            timeout=timeout, force=force
        )

    def get_plugin_hosts_snapshot_cached(
        self,
        timeout: float = 2.0,
        force: bool = False,
    ) -> Dict[str, Any]:
        return self.runtime_registry.get_plugin_hosts_snapshot_cached(
            timeout=timeout, force=force
        )

    def get_plugin_hosts_snapshot_cached_with_freshness(
        self,
        timeout: float = 2.0,
        force: bool = False,
    ) -> Tuple[Dict[str, Any], bool]:
        return self.runtime_registry.get_plugin_hosts_snapshot_cached_with_freshness(
            timeout=timeout, force=force
        )

    def get_plugin_hosts_snapshot_nowait(self) -> Optional[Dict[str, Any]]:
        return self.runtime_registry.get_plugin_hosts_snapshot_nowait()

    def get_plugin_hosts_snapshot_nowait_with_freshness(
        self,
    ) -> Tuple[Optional[Dict[str, Any]], bool]:
        return self.runtime_registry.get_plugin_hosts_snapshot_nowait_with_freshness()

    def get_event_handlers_snapshot_cached(
        self,
        timeout: float = 2.0,
        force: bool = False,
    ) -> Dict[str, EventHandler]:
        return self.runtime_registry.get_event_handlers_snapshot_cached(
            timeout=timeout, force=force
        )

    def get_event_handlers_snapshot_cached_with_freshness(
        self,
        timeout: float = 2.0,
        force: bool = False,
    ) -> Tuple[Dict[str, EventHandler], bool]:
        return self.runtime_registry.get_event_handlers_snapshot_cached_with_freshness(
            timeout=timeout, force=force
        )

    def _mark_snapshot_cache_invalidated(self, cache_type: Optional[str] = None) -> None:
        self.runtime_registry._mark_snapshot_cache_invalidated(cache_type)

    def invalidate_snapshot_cache(self, cache_type: Optional[str] = None) -> None:
        self.runtime_registry.invalidate_snapshot_cache(cache_type)

    def register_event_handler(self, plugin_id: str, handler: EventHandler) -> None:
        self.runtime_registry.register_event_handler(plugin_id, handler)

    def unregister_event_handler(
        self,
        plugin_id: str,
        entry_id: str,
        event_type: str = "plugin_entry",
    ) -> None:
        self.runtime_registry.unregister_event_handler(
            plugin_id, entry_id, event_type=event_type
        )

    def acquire_locks_in_order(self, *lock_names: str, timeout: Optional[float] = None):
        return self.runtime_registry.acquire_locks_in_order(*lock_names, timeout=timeout)

    def save_frozen_state_memory(self, plugin_id: str, state_data: bytes) -> None:
        self.runtime_registry.save_frozen_state_memory(plugin_id, state_data)

    def get_frozen_state_memory(self, plugin_id: str) -> Optional[bytes]:
        return self.runtime_registry.get_frozen_state_memory(plugin_id)

    def clear_frozen_state_memory(self, plugin_id: str) -> None:
        self.runtime_registry.clear_frozen_state_memory(plugin_id)

    def has_frozen_state_memory(self, plugin_id: str) -> bool:
        return self.runtime_registry.has_frozen_state_memory(plugin_id)

    def mark_plugin_frozen(self, plugin_id: str) -> None:
        self.runtime_registry.mark_plugin_frozen(plugin_id)

    def unmark_plugin_frozen(self, plugin_id: str) -> None:
        self.runtime_registry.unmark_plugin_frozen(plugin_id)

    def is_plugin_frozen(self, plugin_id: str) -> bool:
        return self.runtime_registry.is_plugin_frozen(plugin_id)

    def get_frozen_plugins(self) -> List[str]:
        return self.runtime_registry.get_frozen_plugins()

    # ── Fork-safe cross-service cleanup ─────────────────────────────────────

    def clear_inherited_plugin_references(self) -> None:
        """Drop parent-only references without acquiring inherited locks after fork."""
        self.plugin_control_ingress = None
        self._plugin_comm_queue = None
        self._plugin_comm_lock = threading.Lock()
        self.plugin_hosts.clear()
        self._plugin_downlink_senders.clear()
        self._plugin_downlink_senders_lock = threading.Lock()

    # ── Delegated bus store methods ─────────────────────────────────────────

    def _bump_bus_rev(self, bus: str) -> int:
        return self.bus_store._bump_bus_rev(bus)

    def get_bus_rev(self, bus: str) -> int:
        return self.bus_store.get_bus_rev(bus)

    def register_downlink_sender(self, plugin_id: str, sender: Any) -> None:
        self.bus_store.register_downlink_sender(plugin_id, sender)

    def get_downlink_sender(self, plugin_id: str) -> Any:
        return self.bus_store.get_downlink_sender(plugin_id)

    def remove_downlink_sender(
        self,
        plugin_id: str,
        *,
        expected_sender: Any = None,
        host_instance_id: str | None = None,
    ) -> None:
        self.bus_store.remove_downlink_sender(
            plugin_id,
            expected_sender=expected_sender,
            host_instance_id=host_instance_id,
        )

    def append_message_record(self, record: Dict[str, Any]) -> None:
        self.bus_store.append_message_record(record)

    def extend_message_records(self, records: List[Dict[str, Any]]) -> int:
        return self.bus_store.extend_message_records(records)

    def extend_message_records_coalesced(self, records: List[Dict[str, Any]]) -> int:
        return self.bus_store.extend_message_records_coalesced(records)

    @staticmethod
    def _extract_bus_record_id(record: Any, id_field: str) -> Optional[str]:
        return BusMemoryStore._extract_bus_record_id(record, id_field)

    def _bus_publish_tracking_for_store(
        self,
        store: str,
    ) -> tuple[Dict[str, int], Dict[str, None]]:
        return self.bus_store._bus_publish_tracking_for_store(store)

    def _mark_bus_id_published_locked(
        self,
        published_ids: Dict[str, None],
        record_id: str,
    ) -> None:
        self.bus_store._mark_bus_id_published_locked(published_ids, record_id)

    def _reset_published_bus_ids_locked(
        self,
        store: str,
        items: List[Dict[str, Any]],
        id_field: str,
    ) -> None:
        self.bus_store._reset_published_bus_ids_locked(store, items, id_field)

    def _append_local_bus_record_locked(
        self,
        store_dq: Deque[Dict[str, Any]],
        unpublished_counts: Dict[str, int],
        record: Dict[str, Any],
        id_field: str,
    ) -> None:
        self.bus_store._append_local_bus_record_locked(
            store_dq, unpublished_counts, record, id_field
        )

    def _record_bus_publish_outcome_locked(
        self,
        store: str,
        record_id: Any,
        published: bool,
        *,
        retained: bool = True,
    ) -> None:
        self.bus_store._record_bus_publish_outcome_locked(
            store, record_id, published, retained=retained
        )

    def append_event_record(self, record: Dict[str, Any]) -> None:
        self.bus_store.append_event_record(record)

    def extend_event_records(self, records: List[Dict[str, Any]]) -> int:
        return self.bus_store.extend_event_records(records)

    def append_lifecycle_record(self, record: Dict[str, Any]) -> None:
        self.bus_store.append_lifecycle_record(record)

    def extend_lifecycle_records(self, records: List[Dict[str, Any]]) -> int:
        return self.bus_store.extend_lifecycle_records(records)

    def list_message_records(self) -> List[Dict[str, Any]]:
        return self.bus_store.list_message_records()

    def list_message_records_tail(self, n: int) -> List[Dict[str, Any]]:
        return self.bus_store.list_message_records_tail(n)

    def _ensure_messages_cache_state(self) -> None:
        self.bus_store._ensure_messages_cache_state()

    def _message_plane_rpc_get_recent_messages(
        self,
        *,
        limit: int,
        timeout: float,
    ) -> List[Dict[str, Any]]:
        return self.bus_store._message_plane_rpc_get_recent_messages(
            limit=limit, timeout=timeout
        )

    @staticmethod
    def _extract_message_id(rec: Any) -> Optional[str]:
        return BusMemoryStore._extract_message_id(rec)

    def snapshot_messages_from_message_plane(
        self,
        *,
        limit: int,
        timeout: float,
        ttl_seconds: float = 0.5,
        force: bool = False,
    ) -> List[Dict[str, Any]]:
        return self.bus_store.snapshot_messages_from_message_plane(
            limit=limit,
            timeout=timeout,
            ttl_seconds=ttl_seconds,
            force=force,
        )

    def refresh_messages_cache_from_message_plane(
        self,
        *,
        limit: int,
        timeout: float,
        ttl_seconds: float = 0.5,
        force: bool = False,
    ) -> int:
        snap = self.snapshot_messages_from_message_plane(
            limit=limit,
            timeout=timeout,
            ttl_seconds=ttl_seconds,
            force=force,
        )
        return int(len(snap))

    def message_store_len(self) -> int:
        return self.bus_store.message_store_len()

    def iter_message_records_reverse(self):
        return self.bus_store.iter_message_records_reverse()

    def list_event_records(self) -> List[Dict[str, Any]]:
        return self.bus_store.list_event_records()

    def list_event_records_tail(self, n: int) -> List[Dict[str, Any]]:
        return self.bus_store.list_event_records_tail(n)

    def event_store_len(self) -> int:
        return self.bus_store.event_store_len()

    def iter_event_records_reverse(self):
        return self.bus_store.iter_event_records_reverse()

    def list_lifecycle_records(self) -> List[Dict[str, Any]]:
        return self.bus_store.list_lifecycle_records()

    def list_lifecycle_records_tail(self, n: int) -> List[Dict[str, Any]]:
        return self.bus_store.list_lifecycle_records_tail(n)

    def lifecycle_store_len(self) -> int:
        return self.bus_store.lifecycle_store_len()

    def iter_lifecycle_records_reverse(self):
        return self.bus_store.iter_lifecycle_records_reverse()

    def sync_message_plane_messages(self) -> int:
        try:
            with self._bus_store_lock:
                cached_limit = int(getattr(self, "_messages_cache_limit", 0) or 0)
            return int(
                self.refresh_messages_cache_from_message_plane(
                    limit=max(500, cached_limit),
                    timeout=1.0,
                    ttl_seconds=0.0,
                    force=True,
                )
            )
        except Exception:
            return 0

    def sync_message_plane_events(self) -> int:
        return self.bus_store.sync_message_plane_events()

    def sync_message_plane_lifecycle(self) -> int:
        return self.bus_store.sync_message_plane_lifecycle()

    def _resolve_plane_bridge(self) -> Any | None:
        return self.bus_store._resolve_plane_bridge()

    def _ensure_plane_bridge_flush_hook_registered(
        self,
        *,
        plane_bridge_mod: Any | None = None,
    ) -> bool:
        return self.bus_store._ensure_plane_bridge_flush_hook_registered(
            plane_bridge_mod=plane_bridge_mod
        )

    def flush_pending_message_plane_deletes(self) -> None:
        self.bus_store.flush_pending_message_plane_deletes()

    def _pending_deletes_for_store(self, store: str) -> Optional[Dict[str, Dict[str, Any]]]:
        return self.bus_store._pending_deletes_for_store(store)

    def _flush_pending_message_plane_deletes_locked(
        self,
        store: str,
        *,
        force: bool = False,
        plane_bridge: Any | None = None,
        reserve_slots: int = 0,
    ) -> str:
        return self.bus_store._flush_pending_message_plane_deletes_locked(
            store,
            force=force,
            plane_bridge=plane_bridge,
            reserve_slots=reserve_slots,
        )

    def _delete_message_plane_record(
        self,
        store: str,
        record: Dict[str, Any],
        *,
        record_id: str | None = None,
        plane_bridge: Any | None = None,
    ) -> bool:
        return self.bus_store._delete_message_plane_record(
            store,
            record,
            record_id=record_id,
            plane_bridge=plane_bridge,
        )

    def delete_message(self, message_id: str) -> bool:
        return self.bus_store.delete_message(message_id)

    def add_bus_subscription(self, bus: str, sub_id: str, info: Dict[str, Any]) -> None:
        self.bus_store.add_bus_subscription(bus, sub_id, info)

    def remove_bus_subscription(
        self,
        bus: str,
        sub_id: str,
        *,
        from_plugin: str | None = None,
    ) -> bool:
        return self.bus_store.remove_bus_subscription(bus, sub_id, from_plugin=from_plugin)

    def remove_bus_subscriptions_for_plugin(
        self,
        plugin_id: str,
        *,
        host_instance_id: str | None = None,
    ) -> int:
        return self.bus_store.remove_bus_subscriptions_for_plugin(
            plugin_id, host_instance_id=host_instance_id
        )

    def get_bus_subscriptions(self, bus: str) -> Dict[str, Dict[str, Any]]:
        return self.bus_store.get_bus_subscriptions(bus)

    def delete_event(self, event_id: str) -> bool:
        return self.bus_store.delete_event(event_id)

    def delete_lifecycle(self, lifecycle_id: str) -> bool:
        return self.bus_store.delete_lifecycle(lifecycle_id)

    def close_plugin_resources(self) -> None:
        self.bus_store.close_plugin_resources()

    # ── Delegated user-context cache methods ────────────────────────────────

    def add_user_context_event(self, bucket_id: str, event: Dict[str, Any]) -> None:
        self.user_context.add_user_context_event(bucket_id, event)

    def get_user_context(self, bucket_id: str, limit: int = 20) -> List[Dict[str, Any]]:
        return self.user_context.get_user_context(bucket_id, limit=limit)


# Global state instance.
state = GlobalState()

# Self-register the user-context bus consumer with main_logic's event bus.
register_user_utterance_context_sink(state.add_user_context_event)
