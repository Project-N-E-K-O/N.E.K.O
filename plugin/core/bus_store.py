"""In-memory bus queues, stores, tombstones, subscriptions, and change hub.

Extracted from ``plugin.core.state`` to isolate bus storage, message-plane
synchronization, downlink routing, and change notifications from plugin runtime
registration and user-context buffering.

Late-binding contract
---------------------
Never import ``plugin.core.state`` at module scope (doing so would create a
circular import with ``plugin/core/__init__.py`` eager re-exports). All module
globals (``logger``, ``time``, queue limits, tombstone limits, subscription
limits, and transport helpers) are resolved at runtime through
``sys.modules.get("plugin.core.state")`` so monkeypatches on
``plugin.core.state`` continue to work identically.
"""

from __future__ import annotations

import asyncio
import copy
import importlib
import itertools
import sys
import threading
import time as _stdlib_time
import uuid
import weakref
from collections import deque
from collections.abc import Mapping
from typing import Any, Callable, Deque, Dict, List, Optional, Set

from plugin.core.child_settings import (
    get_event_queue_max as _get_event_queue_max,
    get_lifecycle_queue_max as _get_lifecycle_queue_max,
    get_message_plane_store_maxlen as _get_message_plane_store_maxlen,
    get_message_queue_max as _get_message_queue_max,
    resolve_message_plane_rpc_endpoint as _default_resolve_message_plane_rpc_endpoint,
)
from plugin.core.message_plane_transport import (
    format_rpc_error as _default_format_rpc_error,
)
from plugin.logging_config import get_logger

try:
    import zmq as _default_zmq
except Exception:  # pragma: no cover
    _default_zmq = None

try:
    import ormsgpack as _default_ormsgpack
except Exception:  # pragma: no cover
    _default_ormsgpack = None

_FALLBACK_LOGGER = get_logger("core.state")
_DEFAULT_MAX_DELETED_BUS_IDS = 20000
_DEFAULT_MAX_CONVERSATION_SUBSCRIPTIONS = 4096
_DEFAULT_MAX_PLUGIN_CONVERSATION_SUBSCRIPTIONS = 128
_DEFAULT_PENDING_DELETE_RETRY_BACKOFF_SECONDS = 1.0
_DEFAULT_PENDING_DELETE_FLUSH_BATCH_SIZE = 500


def _state_module() -> Any | None:
    return sys.modules.get("plugin.core.state")


def _facade_attr(name: str, default: Any) -> Any:
    mod = _state_module()
    if mod is not None and hasattr(mod, name):
        return getattr(mod, name)
    return default


def _facade_logger() -> Any:
    return _facade_attr("logger", _FALLBACK_LOGGER)


def _facade_time() -> Any:
    return _facade_attr("time", _stdlib_time)


def _facade_message_queue_max() -> int:
    mod = _state_module()
    if mod is not None and hasattr(mod, "MESSAGE_QUEUE_MAX"):
        return int(mod.MESSAGE_QUEUE_MAX)
    return int(_get_message_queue_max())


def _facade_event_queue_max() -> int:
    mod = _state_module()
    if mod is not None and hasattr(mod, "EVENT_QUEUE_MAX"):
        return int(mod.EVENT_QUEUE_MAX)
    return int(_get_event_queue_max())


def _facade_lifecycle_queue_max() -> int:
    mod = _state_module()
    if mod is not None and hasattr(mod, "LIFECYCLE_QUEUE_MAX"):
        return int(mod.LIFECYCLE_QUEUE_MAX)
    return int(_get_lifecycle_queue_max())


def _facade_max_deleted_bus_ids() -> int:
    return int(_facade_attr("MAX_DELETED_BUS_IDS", _DEFAULT_MAX_DELETED_BUS_IDS))


def _facade_max_published_bus_ids() -> int:
    mod = _state_module()
    if mod is not None and hasattr(mod, "MAX_PUBLISHED_BUS_IDS"):
        return int(mod.MAX_PUBLISHED_BUS_IDS)
    return max(
        _DEFAULT_MAX_DELETED_BUS_IDS,
        int(_get_message_plane_store_maxlen()),
        int(_get_event_queue_max()),
        int(_get_lifecycle_queue_max()),
    )


def _facade_pending_delete_flush_batch_size() -> int:
    return int(
        _facade_attr(
            "_PENDING_DELETE_FLUSH_BATCH_SIZE",
            _DEFAULT_PENDING_DELETE_FLUSH_BATCH_SIZE,
        )
    )


def _facade_pending_delete_retry_backoff_seconds() -> float:
    return float(
        _facade_attr(
            "_PENDING_DELETE_RETRY_BACKOFF_SECONDS",
            _DEFAULT_PENDING_DELETE_RETRY_BACKOFF_SECONDS,
        )
    )


def _facade_max_conversation_subscriptions() -> int:
    return int(
        _facade_attr(
            "MAX_CONVERSATION_SUBSCRIPTIONS",
            _DEFAULT_MAX_CONVERSATION_SUBSCRIPTIONS,
        )
    )


def _facade_max_plugin_conversation_subscriptions() -> int:
    return int(
        _facade_attr(
            "MAX_PLUGIN_CONVERSATION_SUBSCRIPTIONS",
            _DEFAULT_MAX_PLUGIN_CONVERSATION_SUBSCRIPTIONS,
        )
    )


def _isolate_bus_value(value: Any, _seen: Optional[Dict[int, Any]] = None) -> Any:
    """Return a deeply-isolated copy of mutable container values for bus delivery.

    Immutable scalars pass through untouched; ``dict``/``list``/``tuple``/``set``
    and generic ``Mapping`` values are cloned recursively with cycle protection
    so subscribers on other threads cannot mutate each other's payloads or
    internal store records. Unknown objects fall back to ``copy.deepcopy`` when
    possible and pass through safely if uncopyable (e.g. test sentinels/locks).
    """
    if value is None or isinstance(value, (str, int, float, bool, bytes)):
        return value
    if isinstance(value, dict):
        if _seen is None:
            _seen = {}
        obj_id = id(value)
        if obj_id in _seen:
            return _seen[obj_id]
        cloned_dict: Dict[Any, Any] = {}
        _seen[obj_id] = cloned_dict
        for k, v in value.items():
            cloned_dict[k] = _isolate_bus_value(v, _seen)
        return cloned_dict
    if isinstance(value, list):
        if _seen is None:
            _seen = {}
        obj_id = id(value)
        if obj_id in _seen:
            return _seen[obj_id]
        cloned_list: List[Any] = []
        _seen[obj_id] = cloned_list
        cloned_list.extend(_isolate_bus_value(item, _seen) for item in value)
        return cloned_list
    if isinstance(value, tuple):
        seen = _seen if _seen is not None else {}
        return tuple(_isolate_bus_value(item, seen) for item in value)
    if isinstance(value, set):
        seen = _seen if _seen is not None else {}
        return {_isolate_bus_value(item, seen) for item in value}
    if isinstance(value, frozenset):
        seen = _seen if _seen is not None else {}
        return frozenset(_isolate_bus_value(item, seen) for item in value)
    if isinstance(value, Mapping):
        if _seen is None:
            _seen = {}
        obj_id = id(value)
        if obj_id in _seen:
            return _seen[obj_id]
        cloned_map: Dict[Any, Any] = {}
        _seen[obj_id] = cloned_map
        for k, v in value.items():
            cloned_map[k] = _isolate_bus_value(v, _seen)
        return cloned_map
    try:
        return copy.deepcopy(value)
    except Exception:
        return value


def isolate_bus_payload(payload: Any) -> Dict[str, Any]:
    """Return an isolated plain ``dict`` copy of a bus change payload."""
    if not payload or not isinstance(payload, Mapping):
        return {}
    cloned = _isolate_bus_value(payload)
    return cloned if isinstance(cloned, dict) else dict(payload)


class BusChangeHub:
    """In-process pub/sub hub for bus mutation notifications.

    Callbacks are always invoked outside ``self._lock`` with an isolated deep
    copy of the payload dict so cross-thread subscribers cannot corrupt shared
    state or each other's view.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subs: Dict[str, Dict[int, Callable[[str, Dict[str, Any]], None]]] = {}
        self._next_id = 1

    def subscribe(
        self,
        bus: str,
        cb: Callable[[str, Dict[str, Any]], None],
    ) -> Callable[[], None]:
        b = str(bus).strip()
        if not b:
            raise ValueError("bus is required")
        if not callable(cb):
            raise TypeError("callback must be callable")
        with self._lock:
            sid = int(self._next_id)
            self._next_id += 1
            d = self._subs.setdefault(b, {})
            d[sid] = cb

        def _unsub() -> None:
            with self._lock:
                m = self._subs.get(b)
                if not m:
                    return
                m.pop(sid, None)
                if not m:
                    self._subs.pop(b, None)

        return _unsub

    def emit(self, bus: str, op: str, payload: Dict[str, Any]) -> None:
        b = str(bus).strip()
        if not b:
            return
        with self._lock:
            subs = list((self._subs.get(b) or {}).values())
        if not subs:
            return
        op_str = str(op)
        for cb in subs:
            try:
                cb_payload = isolate_bus_payload(payload)
            except Exception:
                _facade_logger().bind(component="server").debug(
                    f"BusChangeHub payload isolation failed for bus={b}; falling back to shallow copy",
                    exc_info=True,
                )
                cb_payload = dict(payload) if isinstance(payload, Mapping) else {}
            try:
                cb(op_str, cb_payload)
            except Exception:
                _facade_logger().bind(component="server").debug(
                    f"BusChangeHub callback failed for bus={b}", exc_info=True
                )
                continue


class BusMemoryStore:
    """Owns bus deques, queues, tombstones, pending deletes, subscriptions, and downlink senders."""

    def __init__(
        self,
        *,
        rpc_get_recent_messages: Optional[Callable[..., List[Dict[str, Any]]]] = None,
        flush_pending_deletes: Optional[Callable[[], None]] = None,
    ) -> None:
        self._rpc_get_recent_messages_hook = rpc_get_recent_messages
        self._flush_pending_deletes_hook = flush_pending_deletes

        self._lock = threading.Lock()
        self._next_id = 1
        self._subs: Dict[str, Dict[int, Callable[[str, Dict[str, Any]], None]]] = {
            "messages": {},
            "events": {},
            "lifecycle": {},
            "runs": {},
            "export": {},
        }

        self._event_queue: Optional[asyncio.Queue] = None
        self._lifecycle_queue: Optional[asyncio.Queue] = None
        self._plugin_comm_queue: Optional[asyncio.Queue] = None
        self._plugin_comm_lock = threading.Lock()
        self.plugin_control_ingress: Optional[Any] = None

        # Per-plugin downlink senders for routing plugin-to-plugin responses.
        self._plugin_downlink_senders: Dict[str, Any] = {}
        self._plugin_downlink_senders_lock = threading.Lock()

        self._bus_store_lock = threading.RLock()
        self._message_store: Deque[Dict[str, Any]] = deque(maxlen=_facade_message_queue_max())
        self._event_store: Deque[Dict[str, Any]] = deque(maxlen=_facade_event_queue_max())
        self._lifecycle_store: Deque[Dict[str, Any]] = deque(maxlen=_facade_lifecycle_queue_max())
        self._deleted_message_ids: Set[str] = set()
        self._deleted_event_ids: Set[str] = set()
        self._deleted_lifecycle_ids: Set[str] = set()
        self._deleted_message_ids_order: Deque[str] = deque()
        self._deleted_event_ids_order: Deque[str] = deque()
        self._deleted_lifecycle_ids_order: Deque[str] = deque()
        self._pending_event_deletes: Dict[str, Dict[str, Any]] = {}
        self._pending_lifecycle_deletes: Dict[str, Dict[str, Any]] = {}
        self._unpublished_event_counts: Dict[str, int] = {}
        self._unpublished_lifecycle_counts: Dict[str, int] = {}
        self._published_event_ids: Dict[str, None] = {}
        self._published_lifecycle_ids: Dict[str, None] = {}
        self._dropped_pending_delete_counts: Dict[str, int] = {
            "events": 0,
            "lifecycle": 0,
        }
        self._pending_delete_retry_after: Dict[str, float] = {
            "events": 0.0,
            "lifecycle": 0.0,
        }
        self._plane_bridge_hook_lock = threading.Lock()
        self._plane_bridge_flush_hook_registered: bool = False
        pb_mod = sys.modules.get("plugin.server.messaging.plane_bridge")
        if pb_mod is not None:
            self._ensure_plane_bridge_flush_hook_registered(plane_bridge_mod=pb_mod)

        self._bus_rev_lock = threading.Lock()
        self._bus_rev: Dict[str, int] = {
            "conversations": 0,
            "messages": 0,
            "events": 0,
            "lifecycle": 0,
            "runs": 0,
            "export": 0,
        }

        self.bus_change_hub = BusChangeHub()

        self._bus_subscriptions_lock = threading.Lock()
        self._bus_subscriptions: Dict[str, Dict[str, Dict[str, Any]]] = {
            "conversations": {},
            "messages": {},
            "events": {},
            "lifecycle": {},
            "runs": {},
            "export": {},
        }

        self._message_plane_rpc_lock = threading.Lock()
        self._message_plane_rpc: Optional[Any] = None

        self._messages_cache_last_sync_ts: float = 0.0
        self._messages_cache_limit: int = 0
        self._messages_cache_sync_lock = threading.Lock()

    def _bump_bus_rev(self, bus: str) -> int:
        b = str(bus).strip()
        with self._bus_rev_lock:
            cur = int(self._bus_rev.get(b, 0))
            cur += 1
            self._bus_rev[b] = cur
            return cur

    def get_bus_rev(self, bus: str) -> int:
        b = str(bus).strip()
        with self._bus_rev_lock:
            return int(self._bus_rev.get(b, 0))

    @property
    def event_queue(self) -> asyncio.Queue:
        if self._event_queue is None:
            self._event_queue = asyncio.Queue(maxsize=_facade_event_queue_max())
        return self._event_queue

    @property
    def lifecycle_queue(self) -> asyncio.Queue:
        if self._lifecycle_queue is None:
            self._lifecycle_queue = asyncio.Queue(maxsize=_facade_lifecycle_queue_max())
        return self._lifecycle_queue

    @property
    def plugin_comm_queue(self) -> asyncio.Queue:
        """Central in-process queue for plugin-to-plugin requests (asyncio.Queue)."""
        if self._plugin_comm_queue is None:
            with self._plugin_comm_lock:
                if self._plugin_comm_queue is None:
                    self._plugin_comm_queue = asyncio.Queue(maxsize=_facade_message_queue_max())
        return self._plugin_comm_queue

    def clear_inherited_bus_references(self) -> None:
        """Drop parent-only bus references without acquiring inherited locks after fork."""
        self.plugin_control_ingress = None
        self._plugin_comm_queue = None
        self._plugin_comm_lock = threading.Lock()
        self._plugin_downlink_senders.clear()
        self._plugin_downlink_senders_lock = threading.Lock()

    def register_downlink_sender(self, plugin_id: str, sender: Any) -> None:
        """Register a comm_manager's ``send_plugin_response`` coroutine for routing."""
        pid = str(plugin_id).strip()
        if not pid:
            return
        with self._plugin_downlink_senders_lock:
            self._plugin_downlink_senders[pid] = sender

    def get_downlink_sender(self, plugin_id: str) -> Any:
        pid = str(plugin_id).strip()
        if not pid:
            return None
        with self._plugin_downlink_senders_lock:
            return self._plugin_downlink_senders.get(pid)

    def remove_downlink_sender(
        self,
        plugin_id: str,
        *,
        expected_sender: Any = None,
        host_instance_id: str | None = None,
    ) -> None:
        pid = str(plugin_id).strip()
        if not pid:
            return
        with self._plugin_downlink_senders_lock:
            if expected_sender is not None:
                if self._plugin_downlink_senders.get(pid) == expected_sender:
                    self._plugin_downlink_senders.pop(pid, None)
            else:
                self._plugin_downlink_senders.pop(pid, None)
        # The process can no longer own observation registrations. Do not keep
        # stale v2 subscriptions through freeze/reload or dispatch them to a new
        # process later started with the same plugin id.
        with self._bus_subscriptions_lock:
            subscriptions = self._bus_subscriptions.get("conversations", {})
            for sid, info in list(subscriptions.items()):
                if info.get("from_plugin") != pid:
                    continue
                if host_instance_id is not None:
                    if info.get("host_instance_id") != host_instance_id:
                        continue
                subscriptions.pop(sid, None)

    def append_message_record(self, record: Dict[str, Any]) -> None:
        if not isinstance(record, dict):
            return
        mid = self._extract_message_id(record)
        with self._bus_store_lock:
            if isinstance(mid, str) and mid in self._deleted_message_ids:
                return
            self._message_store.append(record)
        # NOTE: messages are authoritative in message_plane. The control-plane keeps only a cache.
        # Do NOT mirror/forward control-plane messages into message_plane.
        try:
            rev = self._bump_bus_rev("messages")
            payload: Dict[str, Any] = {"rev": rev}
            if isinstance(mid, str) and mid:
                payload["message_id"] = mid
            try:
                payload["priority"] = int(record.get("priority", 0))
            except Exception:
                payload["priority"] = 0
            try:
                src = record.get("source")
                if isinstance(src, str) and src:
                    payload["source"] = src
            except Exception:
                pass
            if "export" in record:
                payload["export"] = record.get("export")
            self.bus_change_hub.emit("messages", "add", payload)
        except Exception:
            pass

    def extend_message_records(self, records: List[Dict[str, Any]]) -> int:
        if not isinstance(records, list) or not records:
            return 0
        candidates: List[Dict[str, Any]] = []
        for rec in records:
            if not isinstance(rec, dict):
                continue
            candidates.append(rec)

        kept: List[Dict[str, Any]] = []
        with self._bus_store_lock:
            for rec in candidates:
                mid = self._extract_message_id(rec)
                if isinstance(mid, str) and mid in self._deleted_message_ids:
                    continue
                self._message_store.append(rec)
                kept.append(rec)
        if not kept:
            return 0
        # NOTE: messages are authoritative in message_plane. The control-plane keeps only a cache.
        # Do NOT mirror/forward control-plane messages into message_plane.
        for rec in kept:
            try:
                rev = self._bump_bus_rev("messages")
                mid = self._extract_message_id(rec)
                payload: Dict[str, Any] = {"rev": rev}
                if isinstance(mid, str) and mid:
                    payload["message_id"] = mid
                try:
                    payload["priority"] = int(rec.get("priority", 0))
                except Exception:
                    payload["priority"] = 0
                try:
                    src = rec.get("source")
                    if isinstance(src, str) and src:
                        payload["source"] = src
                except Exception:
                    pass
                if "export" in rec:
                    payload["export"] = rec.get("export")
                self.bus_change_hub.emit("messages", "add", payload)
            except Exception:
                pass
        return len(kept)

    def extend_message_records_coalesced(self, records: List[Dict[str, Any]]) -> int:
        if not isinstance(records, list) or not records:
            return 0
        # Fast path: no deletions tracked => no need to filter by message_id.
        # This keeps the critical section minimal (single deque.extend).
        try:
            if not self._deleted_message_ids:
                last_mid_fast: Optional[str] = None
                last_priority_fast: int = 0
                last_source_fast: Optional[str] = None
                kept_fast = [r for r in records if isinstance(r, dict)]
                if not kept_fast:
                    return 0
                for rec in kept_fast:
                    mid = self._extract_message_id(rec)
                    if isinstance(mid, str) and mid:
                        last_mid_fast = mid
                    try:
                        last_priority_fast = int(rec.get("priority", last_priority_fast))
                    except Exception:
                        last_priority_fast = last_priority_fast
                    try:
                        src = rec.get("source")
                        if isinstance(src, str) and src:
                            last_source_fast = src
                    except Exception:
                        last_source_fast = last_source_fast

                with self._bus_store_lock:
                    if self._deleted_message_ids:
                        raise RuntimeError("deleted_message_ids changed")
                    self._message_store.extend(kept_fast)

                rev = self._bump_bus_rev("messages")
                payload_fast: Dict[str, Any] = {
                    "rev": rev,
                    "count": int(len(kept_fast)),
                    "batch": True,
                }
                if isinstance(last_mid_fast, str) and last_mid_fast:
                    payload_fast["message_id"] = last_mid_fast
                payload_fast["priority"] = int(last_priority_fast)
                if isinstance(last_source_fast, str) and last_source_fast:
                    payload_fast["source"] = last_source_fast
                self.bus_change_hub.emit("messages", "add", payload_fast)
                return int(len(kept_fast))
        except Exception:
            # Fall back to filtered path.
            pass

        candidates: List[Dict[str, Any]] = []
        for rec in records:
            if not isinstance(rec, dict):
                continue
            candidates.append(rec)

        kept: List[Dict[str, Any]] = []
        last_mid: Optional[str] = None
        last_priority: int = 0
        last_source: Optional[str] = None
        with self._bus_store_lock:
            for rec in candidates:
                mid = self._extract_message_id(rec)
                if isinstance(mid, str) and mid in self._deleted_message_ids:
                    continue
                kept.append(rec)
                if isinstance(mid, str) and mid:
                    last_mid = mid
                try:
                    last_priority = int(rec.get("priority", 0))
                except Exception:
                    last_priority = last_priority
                try:
                    src = rec.get("source")
                    if isinstance(src, str) and src:
                        last_source = src
                except Exception:
                    last_source = last_source
            try:
                if kept:
                    self._message_store.extend(kept)
            except Exception:
                for rec in kept:
                    self._message_store.append(rec)
        if not kept:
            return 0
        try:
            rev = self._bump_bus_rev("messages")
            payload: Dict[str, Any] = {
                "rev": rev,
                "count": int(len(kept)),
                "batch": True,
            }
            if isinstance(last_mid, str) and last_mid:
                payload["message_id"] = last_mid
            payload["priority"] = int(last_priority)
            if isinstance(last_source, str) and last_source:
                payload["source"] = last_source
            self.bus_change_hub.emit("messages", "add", payload)
        except Exception:
            pass
        return int(len(kept))

    @staticmethod
    def _extract_bus_record_id(record: Any, id_field: str) -> Optional[str]:
        if not isinstance(record, dict):
            return None
        rid = record.get(id_field) or record.get("trace_id")
        if isinstance(rid, str) and rid:
            return rid
        return None

    def _bus_publish_tracking_for_store(
        self,
        store: str,
    ) -> tuple[Dict[str, int], Dict[str, None]]:
        if store == "events":
            return self._unpublished_event_counts, self._published_event_ids
        return self._unpublished_lifecycle_counts, self._published_lifecycle_ids

    def _mark_bus_id_published_locked(
        self,
        published_ids: Dict[str, None],
        record_id: str,
    ) -> None:
        # Refresh LRU recency so repeated IDs stay tracked across deque evictions.
        published_ids.pop(record_id, None)
        published_ids[record_id] = None
        limit = max(1, _facade_max_published_bus_ids())
        while len(published_ids) > limit:
            oldest = next(iter(published_ids))
            published_ids.pop(oldest, None)

    def _reset_published_bus_ids_locked(
        self,
        store: str,
        items: List[Dict[str, Any]],
        id_field: str,
    ) -> None:
        unpublished_counts, published_ids = self._bus_publish_tracking_for_store(store)
        unpublished_counts.clear()
        published_ids.clear()
        for rec in items:
            rid = self._extract_bus_record_id(rec, id_field)
            if rid is not None:
                self._mark_bus_id_published_locked(published_ids, rid)

    def _append_local_bus_record_locked(
        self,
        store_dq: Deque[Dict[str, Any]],
        unpublished_counts: Dict[str, int],
        record: Dict[str, Any],
        id_field: str,
    ) -> None:
        maxlen = store_dq.maxlen
        if maxlen is not None and maxlen > 0 and len(store_dq) >= maxlen:
            old_id = self._extract_bus_record_id(store_dq[0], id_field)
            if old_id is not None:
                remaining = unpublished_counts.get(old_id, 0) - 1
                if remaining > 0:
                    unpublished_counts[old_id] = remaining
                else:
                    unpublished_counts.pop(old_id, None)
        store_dq.append(record)

    def _record_bus_publish_outcome_locked(
        self,
        store: str,
        record_id: Any,
        published: bool,
        *,
        retained: bool = True,
    ) -> None:
        if not isinstance(record_id, str) or not record_id:
            return
        unpublished_counts, published_ids = self._bus_publish_tracking_for_store(store)
        if published:
            self._mark_bus_id_published_locked(published_ids, record_id)
            unpublished_counts.pop(record_id, None)
        elif retained and record_id not in published_ids:
            unpublished_counts[record_id] = unpublished_counts.get(record_id, 0) + 1

    def append_event_record(self, record: Dict[str, Any]) -> None:
        if not isinstance(record, dict):
            return
        eid = self._extract_bus_record_id(record, "event_id")
        plane_bridge = self._resolve_plane_bridge()
        with self._bus_store_lock:
            if eid is not None and eid in self._deleted_event_ids:
                return
            self._append_local_bus_record_locked(
                self._event_store,
                self._unpublished_event_counts,
                record,
                "event_id",
            )
            self._flush_pending_message_plane_deletes_locked(
                "events",
                plane_bridge=plane_bridge,
                reserve_slots=1,
            )
            published = False
            if plane_bridge is not None:
                try:
                    published = (
                        plane_bridge.publish_record(
                            store="events",
                            record=dict(record),
                            topic="all",
                        )
                        is not False
                    )
                except Exception:
                    published = False
            maxlen = self._event_store.maxlen
            retained = maxlen is None or maxlen > 0
            self._record_bus_publish_outcome_locked(
                "events", eid, published, retained=retained
            )
        try:
            rev = self._bump_bus_rev("events")
            self.bus_change_hub.emit("events", "add", {"record": dict(record), "rev": rev})
        except Exception:
            pass

    def extend_event_records(self, records: List[Dict[str, Any]]) -> int:
        if not isinstance(records, list) or not records:
            return 0
        candidates: List[Dict[str, Any]] = []
        for rec in records:
            if not isinstance(rec, dict):
                continue
            candidates.append(rec)

        kept: List[Dict[str, Any]] = []
        plane_bridge = self._resolve_plane_bridge()
        with self._bus_store_lock:
            for rec in candidates:
                eid = self._extract_bus_record_id(rec, "event_id")
                if eid is not None and eid in self._deleted_event_ids:
                    continue
                self._append_local_bus_record_locked(
                    self._event_store,
                    self._unpublished_event_counts,
                    rec,
                    "event_id",
                )
                kept.append(rec)
            if not kept:
                return 0
            self._flush_pending_message_plane_deletes_locked(
                "events",
                plane_bridge=plane_bridge,
                reserve_slots=1,
            )
            maxlen = self._event_store.maxlen
            if maxlen is None:
                retained_start = 0
            elif maxlen <= 0:
                retained_start = len(kept)
            else:
                retained_start = max(0, len(kept) - maxlen)
            for idx, rec in enumerate(kept):
                if not isinstance(rec, dict):
                    continue
                eid = self._extract_bus_record_id(rec, "event_id")
                published = False
                if plane_bridge is not None:
                    try:
                        published = (
                            plane_bridge.publish_record(
                                store="events",
                                record=dict(rec),
                                topic="all",
                            )
                            is not False
                        )
                    except Exception:
                        published = False
                self._record_bus_publish_outcome_locked(
                    "events",
                    eid,
                    published,
                    retained=idx >= retained_start,
                )
        for rec in kept:
            try:
                rev = self._bump_bus_rev("events")
                self.bus_change_hub.emit("events", "add", {"record": dict(rec), "rev": rev})
            except Exception:
                pass
        return len(kept)

    def append_lifecycle_record(self, record: Dict[str, Any]) -> None:
        if not isinstance(record, dict):
            return
        lid = self._extract_bus_record_id(record, "lifecycle_id")
        plane_bridge = self._resolve_plane_bridge()
        with self._bus_store_lock:
            if lid is not None and lid in self._deleted_lifecycle_ids:
                return
            self._append_local_bus_record_locked(
                self._lifecycle_store,
                self._unpublished_lifecycle_counts,
                record,
                "lifecycle_id",
            )
            self._flush_pending_message_plane_deletes_locked(
                "lifecycle",
                plane_bridge=plane_bridge,
                reserve_slots=1,
            )
            published = False
            if plane_bridge is not None:
                try:
                    published = (
                        plane_bridge.publish_record(
                            store="lifecycle",
                            record=dict(record),
                            topic="all",
                        )
                        is not False
                    )
                except Exception:
                    published = False
            maxlen = self._lifecycle_store.maxlen
            retained = maxlen is None or maxlen > 0
            self._record_bus_publish_outcome_locked(
                "lifecycle", lid, published, retained=retained
            )
        try:
            rev = self._bump_bus_rev("lifecycle")
            self.bus_change_hub.emit("lifecycle", "add", {"record": dict(record), "rev": rev})
        except Exception:
            pass

    def extend_lifecycle_records(self, records: List[Dict[str, Any]]) -> int:
        if not isinstance(records, list) or not records:
            return 0
        candidates: List[Dict[str, Any]] = []
        for rec in records:
            if not isinstance(rec, dict):
                continue
            candidates.append(rec)

        kept: List[Dict[str, Any]] = []
        plane_bridge = self._resolve_plane_bridge()
        with self._bus_store_lock:
            for rec in candidates:
                lid = self._extract_bus_record_id(rec, "lifecycle_id")
                if lid is not None and lid in self._deleted_lifecycle_ids:
                    continue
                self._append_local_bus_record_locked(
                    self._lifecycle_store,
                    self._unpublished_lifecycle_counts,
                    rec,
                    "lifecycle_id",
                )
                kept.append(rec)
            if not kept:
                return 0
            self._flush_pending_message_plane_deletes_locked(
                "lifecycle",
                plane_bridge=plane_bridge,
                reserve_slots=1,
            )
            maxlen = self._lifecycle_store.maxlen
            if maxlen is None:
                retained_start = 0
            elif maxlen <= 0:
                retained_start = len(kept)
            else:
                retained_start = max(0, len(kept) - maxlen)
            for idx, rec in enumerate(kept):
                if not isinstance(rec, dict):
                    continue
                lid = self._extract_bus_record_id(rec, "lifecycle_id")
                published = False
                if plane_bridge is not None:
                    try:
                        published = (
                            plane_bridge.publish_record(
                                store="lifecycle",
                                record=dict(rec),
                                topic="all",
                            )
                            is not False
                        )
                    except Exception:
                        published = False
                self._record_bus_publish_outcome_locked(
                    "lifecycle",
                    lid,
                    published,
                    retained=idx >= retained_start,
                )
        for rec in kept:
            try:
                rev = self._bump_bus_rev("lifecycle")
                self.bus_change_hub.emit("lifecycle", "add", {"record": dict(rec), "rev": rev})
            except Exception:
                pass
        return len(kept)

    def list_message_records(self) -> List[Dict[str, Any]]:
        with self._bus_store_lock:
            return list(self._message_store)

    def list_message_records_tail(self, n: int) -> List[Dict[str, Any]]:
        nn = int(n)
        if nn <= 0:
            return []
        with self._bus_store_lock:
            try:
                tail_rev = list(itertools.islice(reversed(self._message_store), nn))
                tail_rev.reverse()
                return tail_rev
            except Exception:
                return list(self._message_store)

    def _ensure_messages_cache_state(self) -> None:
        if not hasattr(self, "_messages_cache_last_sync_ts"):
            self._messages_cache_last_sync_ts = 0.0
        if not hasattr(self, "_messages_cache_limit"):
            self._messages_cache_limit = 0
        if not hasattr(self, "_messages_cache_sync_lock") or self._messages_cache_sync_lock is None:
            self._messages_cache_sync_lock = threading.Lock()

    def _message_plane_rpc_get_recent_messages(
        self,
        *,
        limit: int,
        timeout: float,
    ) -> List[Dict[str, Any]]:
        zmq_mod = _facade_attr("zmq", _default_zmq)
        ormsgpack_mod = _facade_attr("ormsgpack", _default_ormsgpack)
        resolve_endpoint = _facade_attr(
            "resolve_message_plane_rpc_endpoint",
            _default_resolve_message_plane_rpc_endpoint,
        )
        fmt_rpc_error = _facade_attr("format_rpc_error", _default_format_rpc_error)
        clock = _facade_time()

        if zmq_mod is None or ormsgpack_mod is None:
            raise RuntimeError("message_plane RPC requires pyzmq and ormsgpack")
        ctx = zmq_mod.Context.instance()
        sock = ctx.socket(zmq_mod.DEALER)
        try:
            sock.setsockopt(zmq_mod.LINGER, 0)
        except Exception:
            pass
        try:
            # Prefer environment ports: runners relocate planes on conflicts,
            # while module constants freeze at import time. See
            # settings.resolve_message_plane_rpc_endpoint.
            sock.connect(resolve_endpoint())
        except Exception as e:
            try:
                sock.close(0)
            except Exception:
                pass
            raise RuntimeError(f"Failed to connect message_plane RPC: {e}") from e

        try:
            req_id = str(uuid.uuid4())
            req = {
                "v": 1,
                "op": "bus.get_recent",
                "req_id": req_id,
                "from_plugin": "control_plane",
                "args": {
                    "store": "messages",
                    "topic": "all",
                    "limit": int(limit),
                    "light": False,
                },
            }
            raw = ormsgpack_mod.packb(req)
            try:
                sock.send(raw, flags=0)
            except Exception as e:
                raise RuntimeError(f"Failed to send message_plane RPC request: {e}") from e

            deadline = clock.time() + max(0.0, float(timeout))
            while True:
                remaining = deadline - clock.time()
                if remaining <= 0:
                    raise TimeoutError(
                        f"message_plane bus.get_recent timed out after {timeout}s"
                    )
                try:
                    if sock.poll(timeout=int(remaining * 1000), flags=zmq_mod.POLLIN) == 0:
                        continue
                except Exception as e:
                    raise RuntimeError(f"message_plane RPC poll failed: {e}") from e
                try:
                    resp_raw = sock.recv(flags=0)
                except Exception as e:
                    raise RuntimeError(f"message_plane RPC recv failed: {e}") from e
                try:
                    resp = ormsgpack_mod.unpackb(resp_raw)
                except Exception:
                    continue
                if not isinstance(resp, dict):
                    continue
                if resp.get("req_id") != req_id:
                    continue
                if resp.get("error"):
                    raise RuntimeError(fmt_rpc_error(resp.get("error")))
                if not resp.get("ok"):
                    raise RuntimeError(
                        fmt_rpc_error(resp.get("error") or "message_plane error")
                    )
                result = resp.get("result")
                if isinstance(result, dict) and isinstance(result.get("items"), list):
                    items = list(result.get("items") or [])
                else:
                    items = []
                out: List[Dict[str, Any]] = []
                for it in items:
                    if isinstance(it, dict):
                        out.append(dict(it))
                return out
        finally:
            try:
                sock.close(0)
            except Exception:
                pass

    @staticmethod
    def _extract_message_id(rec: Any) -> Optional[str]:
        if not isinstance(rec, dict):
            return None
        mid = rec.get("message_id")
        if isinstance(mid, str) and mid:
            return mid
        payload = rec.get("payload")
        if isinstance(payload, dict):
            pmid = payload.get("message_id")
            if isinstance(pmid, str) and pmid:
                return pmid
        index = rec.get("index")
        if isinstance(index, dict):
            imid = index.get("id")
            if isinstance(imid, str) and imid:
                return imid
        return None

    def snapshot_messages_from_message_plane(
        self,
        *,
        limit: int,
        timeout: float,
        ttl_seconds: float = 0.5,
        force: bool = False,
    ) -> List[Dict[str, Any]]:
        """Refresh control-plane messages cache if needed and return a consistent snapshot."""
        self._ensure_messages_cache_state()
        clock = _facade_time()
        requested_limit = max(0, int(limit))
        now_ts = clock.time()
        with self._bus_store_lock:
            try:
                last_ts = float(getattr(self, "_messages_cache_last_sync_ts", 0.0) or 0.0)
            except Exception:
                last_ts = 0.0
            try:
                cached_limit = int(getattr(self, "_messages_cache_limit", 0) or 0)
            except Exception:
                cached_limit = 0
            if (
                not force
                and ttl_seconds is not None
                and ttl_seconds > 0
                and last_ts > 0.0
                and cached_limit >= requested_limit
                and (now_ts - last_ts) < float(ttl_seconds)
            ):
                return list(self._message_store)

        lock = getattr(self, "_messages_cache_sync_lock", None)
        if lock is None:
            lock = threading.Lock()
            self._messages_cache_sync_lock = lock

        with lock:
            now_ts2 = clock.time()
            with self._bus_store_lock:
                try:
                    last_ts2 = float(getattr(self, "_messages_cache_last_sync_ts", 0.0) or 0.0)
                except Exception:
                    last_ts2 = 0.0
                try:
                    cached_limit2 = int(getattr(self, "_messages_cache_limit", 0) or 0)
                except Exception:
                    cached_limit2 = 0
                if (
                    not force
                    and ttl_seconds is not None
                    and ttl_seconds > 0
                    and last_ts2 > 0.0
                    and cached_limit2 >= requested_limit
                    and (now_ts2 - last_ts2) < float(ttl_seconds)
                ):
                    return list(self._message_store)

            rpc_getter = self._rpc_get_recent_messages_hook or self._message_plane_rpc_get_recent_messages
            items = rpc_getter(limit=requested_limit, timeout=float(timeout))
            with self._bus_store_lock:
                try:
                    self._message_store.clear()
                except Exception:
                    self._message_store = deque(maxlen=self._message_store.maxlen)
                for rec in items:
                    if not isinstance(rec, dict):
                        continue
                    mid = self._extract_message_id(rec)
                    if isinstance(mid, str) and mid in self._deleted_message_ids:
                        continue
                    self._message_store.append(rec)
                # Update cached limit before timestamp so lock-free readers never see a fresh ts
                # with a stale limit.
                self._messages_cache_limit = requested_limit
                self._messages_cache_last_sync_ts = float(clock.time())
                return list(self._message_store)

    def refresh_messages_cache_from_message_plane(
        self,
        *,
        limit: int,
        timeout: float,
        ttl_seconds: float = 0.5,
        force: bool = False,
    ) -> int:
        """Refresh control-plane messages cache from message_plane (authoritative).

        This is intentionally low-frequency: guarded by TTL + mutex to prevent UI request storms.
        """
        snap = self.snapshot_messages_from_message_plane(
            limit=limit,
            timeout=timeout,
            ttl_seconds=ttl_seconds,
            force=force,
        )
        return int(len(snap))

    def message_store_len(self) -> int:
        with self._bus_store_lock:
            return len(self._message_store)

    def iter_message_records_reverse(self):
        with self._bus_store_lock:
            snap = list(self._message_store)
        return reversed(snap)

    def list_event_records(self) -> List[Dict[str, Any]]:
        with self._bus_store_lock:
            return list(self._event_store)

    def list_event_records_tail(self, n: int) -> List[Dict[str, Any]]:
        nn = int(n)
        if nn <= 0:
            return []
        with self._bus_store_lock:
            try:
                tail_rev = list(itertools.islice(reversed(self._event_store), nn))
                tail_rev.reverse()
                return tail_rev
            except Exception:
                return list(self._event_store)

    def event_store_len(self) -> int:
        with self._bus_store_lock:
            return len(self._event_store)

    def iter_event_records_reverse(self):
        with self._bus_store_lock:
            snap = list(self._event_store)
        return reversed(snap)

    def list_lifecycle_records(self) -> List[Dict[str, Any]]:
        with self._bus_store_lock:
            return list(self._lifecycle_store)

    def list_lifecycle_records_tail(self, n: int) -> List[Dict[str, Any]]:
        nn = int(n)
        if nn <= 0:
            return []
        with self._bus_store_lock:
            try:
                tail_rev = list(itertools.islice(reversed(self._lifecycle_store), nn))
                tail_rev.reverse()
                return tail_rev
            except Exception:
                return list(self._lifecycle_store)

    def lifecycle_store_len(self) -> int:
        with self._bus_store_lock:
            return len(self._lifecycle_store)

    def iter_lifecycle_records_reverse(self):
        with self._bus_store_lock:
            snap = list(self._lifecycle_store)
        return reversed(snap)

    def sync_message_plane_messages(self) -> int:
        # Reverse sync: messages are authoritative in message_plane; control_plane keeps a cache.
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
        try:
            from plugin.server.messaging.plane_bridge import publish_snapshot

            with self._bus_store_lock:
                items = list(self._event_store)
                result = publish_snapshot(
                    store="events",
                    records=[dict(x) for x in items if isinstance(x, dict)],
                    topic="all",
                    mode="replace",
                )
                if result is not False:
                    self._pending_event_deletes.clear()
                    self._reset_published_bus_ids_locked("events", items, "event_id")
                    self._pending_delete_retry_after["events"] = 0.0
                return int(len(items))
        except Exception:
            return 0

    def sync_message_plane_lifecycle(self) -> int:
        try:
            from plugin.server.messaging.plane_bridge import publish_snapshot

            with self._bus_store_lock:
                items = list(self._lifecycle_store)
                result = publish_snapshot(
                    store="lifecycle",
                    records=[dict(x) for x in items if isinstance(x, dict)],
                    topic="all",
                    mode="replace",
                )
                if result is not False:
                    self._pending_lifecycle_deletes.clear()
                    self._reset_published_bus_ids_locked("lifecycle", items, "lifecycle_id")
                    self._pending_delete_retry_after["lifecycle"] = 0.0
                return int(len(items))
        except Exception:
            return 0

    def _resolve_plane_bridge(self) -> Any | None:
        # Resolve outside _bus_store_lock so package import locks never contend with bus mutations.
        # Always go through importlib.import_module so a partially initialized module in sys.modules
        # waits on Python's module lock until attributes like publish_record exist.
        try:
            return importlib.import_module("plugin.server.messaging.plane_bridge")
        except Exception:
            return None

    def _ensure_plane_bridge_flush_hook_registered(
        self,
        *,
        plane_bridge_mod: Any | None = None,
    ) -> bool:
        if self._plane_bridge_flush_hook_registered:
            return True
        if plane_bridge_mod is None:
            plane_bridge_mod = self._resolve_plane_bridge()
        if plane_bridge_mod is None:
            return False
        with self._plane_bridge_hook_lock:
            if self._plane_bridge_flush_hook_registered:
                return True
            try:
                self_ref = weakref.ref(self)

                def _hook() -> None:
                    store = self_ref()
                    if store is not None:
                        if store._flush_pending_deletes_hook is not None:
                            store._flush_pending_deletes_hook()
                        else:
                            store.flush_pending_message_plane_deletes()

                plane_bridge_mod.register_pending_flush_hook(_hook)
                weakref.finalize(self, plane_bridge_mod.unregister_pending_flush_hook, _hook)
                self._plane_bridge_flush_hook_registered = True
                return True
            except Exception:
                return False

    def flush_pending_message_plane_deletes(self) -> None:
        if not self._pending_event_deletes and not self._pending_lifecycle_deletes:
            return
        plane_bridge = self._resolve_plane_bridge()
        self._ensure_plane_bridge_flush_hook_registered(plane_bridge_mod=plane_bridge)
        with self._bus_store_lock:
            if self._pending_event_deletes:
                self._flush_pending_message_plane_deletes_locked(
                    "events", force=True, plane_bridge=plane_bridge
                )
            if self._pending_lifecycle_deletes:
                self._flush_pending_message_plane_deletes_locked(
                    "lifecycle", force=True, plane_bridge=plane_bridge
                )

    def _pending_deletes_for_store(self, store: str) -> Optional[Dict[str, Dict[str, Any]]]:
        if store == "events":
            return self._pending_event_deletes
        if store == "lifecycle":
            return self._pending_lifecycle_deletes
        return None

    def _flush_pending_message_plane_deletes_locked(
        self,
        store: str,
        *,
        force: bool = False,
        plane_bridge: Any | None = None,
        reserve_slots: int = 0,
    ) -> str:
        pending = self._pending_deletes_for_store(store)
        if not pending:
            return "noop"
        if plane_bridge is None:
            plane_bridge = sys.modules.get("plugin.server.messaging.plane_bridge")
        if plane_bridge is None:
            return "deferred"
        clock = _facade_time()
        try:
            is_enabled_fn = getattr(plane_bridge, "is_bridge_enabled", None)
            if callable(is_enabled_fn) and not is_enabled_fn():
                pending.clear()
                self._pending_delete_retry_after[store] = 0.0
                return "noop"
            can_enqueue_fn = getattr(plane_bridge, "can_enqueue_snapshot", None)
            reserve = max(0, int(reserve_slots))

            def _has_room() -> bool:
                if not callable(can_enqueue_fn):
                    return True
                if (
                    reserve > 0
                    and getattr(can_enqueue_fn, "_supports_reserve_slots", False) is True
                ):
                    return bool(can_enqueue_fn(reserve_slots=reserve))
                return bool(can_enqueue_fn())

            if not _has_room():
                return "deferred"
            if not force and clock.monotonic() < self._pending_delete_retry_after.get(store, 0.0):
                return "deferred"

            publish_snapshot = plane_bridge.publish_snapshot
            pass_reserve_to_publish = (
                reserve > 0
                and getattr(publish_snapshot, "_supports_reserve_slots", False) is True
            )
            batch_limit = max(1, _facade_pending_delete_flush_batch_size())
            retry_backoff = _facade_pending_delete_retry_backoff_seconds()
            while pending:
                if not _has_room():
                    return "deferred"
                batch_keys = list(itertools.islice(pending.keys(), batch_limit))
                snap_kwargs: Dict[str, Any] = {
                    "store": store,
                    "records": [dict(pending[k]) for k in batch_keys],
                    "topic": "all",
                    "mode": "delete",
                }
                if pass_reserve_to_publish:
                    snap_kwargs["reserve_slots"] = reserve
                result = publish_snapshot(**snap_kwargs)
                if result is False:
                    if reserve > 0 and not _has_room():
                        return "deferred"
                    self._pending_delete_retry_after[store] = clock.monotonic() + retry_backoff
                    return "deferred"
                for k in batch_keys:
                    pending.pop(k, None)
            self._pending_delete_retry_after[store] = 0.0
            return "flushed_delete"
        except Exception:
            self._pending_delete_retry_after[store] = (
                clock.monotonic() + _facade_pending_delete_retry_backoff_seconds()
            )
            return "deferred"

    def _delete_message_plane_record(
        self,
        store: str,
        record: Dict[str, Any],
        *,
        record_id: str | None = None,
        plane_bridge: Any | None = None,
    ) -> bool:
        with self._bus_store_lock:
            if plane_bridge is None:
                plane_bridge = sys.modules.get("plugin.server.messaging.plane_bridge")
            if plane_bridge is not None:
                try:
                    is_enabled_fn = getattr(plane_bridge, "is_bridge_enabled", None)
                    if callable(is_enabled_fn) and not is_enabled_fn():
                        return False
                except Exception:
                    pass
            pending = self._pending_deletes_for_store(store)
            if pending is None:
                if plane_bridge is None:
                    return False
                try:
                    return (
                        plane_bridge.publish_snapshot(
                            store=store,
                            records=[dict(record)],
                            topic="all",
                            mode="delete",
                        )
                        is not False
                    )
                except Exception:
                    return False
            key = record_id
            if not isinstance(key, str) or not key:
                for field in ("event_id", "lifecycle_id", "trace_id", "message_id", "id"):
                    val = record.get(field)
                    if isinstance(val, str) and val:
                        key = val
                        break
            max_deleted = _facade_max_deleted_bus_ids()
            if isinstance(key, str) and key:
                if key not in pending:
                    if len(pending) >= max_deleted:
                        self._flush_pending_message_plane_deletes_locked(
                            store, force=True, plane_bridge=plane_bridge
                        )
                    evicted = 0
                    while len(pending) >= max_deleted:
                        oldest = next(iter(pending))
                        pending.pop(oldest, None)
                        evicted += 1
                    if evicted:
                        total_dropped = self._dropped_pending_delete_counts.get(store, 0) + evicted
                        self._dropped_pending_delete_counts[store] = total_dropped
                        _facade_logger().warning(
                            "Pending message-plane deletes for store '{}' exceeded MAX_DELETED_BUS_IDS ({}); "
                            "evicted {} oldest pending delete(s) FIFO (total_dropped={}) instead of issuing full replace",
                            store,
                            max_deleted,
                            evicted,
                            total_dropped,
                        )
                pending[key] = dict(record)
            return (
                self._flush_pending_message_plane_deletes_locked(
                    store, plane_bridge=plane_bridge
                )
                == "flushed_delete"
            )

    def delete_message(self, message_id: str) -> bool:
        if not isinstance(message_id, str) or not message_id:
            return False
        removed = False
        max_deleted = _facade_max_deleted_bus_ids()
        with self._bus_store_lock:
            if message_id not in self._deleted_message_ids:
                self._deleted_message_ids.add(message_id)
                self._deleted_message_ids_order.append(message_id)
                while len(self._deleted_message_ids) > max_deleted:
                    old = self._deleted_message_ids_order.popleft()
                    self._deleted_message_ids.discard(old)
            new_store = deque(maxlen=self._message_store.maxlen)
            for rec in self._message_store:
                if self._extract_message_id(rec) == message_id:
                    removed = True
                else:
                    new_store.append(rec)
            self._message_store = new_store
        if removed:
            try:
                rev = self._bump_bus_rev("messages")
                self.bus_change_hub.emit(
                    "messages", "del", {"message_id": message_id, "rev": rev}
                )
            except Exception:
                pass
        return removed

    def add_bus_subscription(self, bus: str, sub_id: str, info: Dict[str, Any]) -> None:
        b = str(bus).strip()
        if b not in self._bus_subscriptions:
            raise ValueError(f"Unknown bus: {bus!r}")
        sid = str(sub_id).strip()
        if not sid:
            raise ValueError("sub_id is required")
        payload = dict(info) if isinstance(info, dict) else {}
        max_total = _facade_max_conversation_subscriptions()
        max_per_plugin = _facade_max_plugin_conversation_subscriptions()
        with self._bus_subscriptions_lock:
            if b == "conversations" and sid not in self._bus_subscriptions[b]:
                subscriptions = self._bus_subscriptions[b]
                owner = payload.get("from_plugin")
                if len(subscriptions) >= max_total or sum(
                    item.get("from_plugin") == owner for item in subscriptions.values()
                ) >= max_per_plugin:
                    raise OverflowError("Conversation subscription capacity exhausted")
            self._bus_subscriptions[b][sid] = payload

    def remove_bus_subscription(
        self,
        bus: str,
        sub_id: str,
        *,
        from_plugin: str | None = None,
    ) -> bool:
        b = str(bus).strip()
        sid = str(sub_id).strip()
        if b not in self._bus_subscriptions or not sid:
            return False
        with self._bus_subscriptions_lock:
            if from_plugin is not None:
                info = self._bus_subscriptions[b].get(sid)
                if info is None or info.get("from_plugin") != from_plugin:
                    return False
            return self._bus_subscriptions[b].pop(sid, None) is not None

    def remove_bus_subscriptions_for_plugin(
        self,
        plugin_id: str,
        *,
        host_instance_id: str | None = None,
    ) -> int:
        """Remove host-side bus subscriptions owned by ``plugin_id``.

        When ``host_instance_id`` is provided, only subscriptions registered by
        that specific host instance are removed so a delayed exit callback from
        an older host cannot wipe subscriptions created by a restarted host.
        """
        target = str(plugin_id or "").strip()
        if not target:
            return 0
        target_host_id = (
            str(host_instance_id).strip()
            if isinstance(host_instance_id, str) and host_instance_id.strip()
            else None
        )
        removed = 0
        with self._bus_subscriptions_lock:
            for subs in self._bus_subscriptions.values():
                stale = [
                    sid
                    for sid, info in subs.items()
                    if isinstance(info, dict)
                    and info.get("from_plugin") == target
                    and (
                        target_host_id is None
                        or info.get("host_instance_id") == target_host_id
                    )
                ]
                for sid in stale:
                    if subs.pop(sid, None) is not None:
                        removed += 1
        return removed

    def get_bus_subscriptions(self, bus: str) -> Dict[str, Dict[str, Any]]:
        b = str(bus).strip()
        if b not in self._bus_subscriptions:
            return {}
        with self._bus_subscriptions_lock:
            return {k: dict(v) for k, v in self._bus_subscriptions[b].items()}

    def delete_event(self, event_id: str) -> bool:
        if not isinstance(event_id, str) or not event_id:
            return False
        removed_count = 0
        max_deleted = _facade_max_deleted_bus_ids()
        plane_bridge = self._resolve_plane_bridge()
        self._ensure_plane_bridge_flush_hook_registered(plane_bridge_mod=plane_bridge)
        with self._bus_store_lock:
            if event_id not in self._deleted_event_ids:
                self._deleted_event_ids.add(event_id)
                self._deleted_event_ids_order.append(event_id)
                while len(self._deleted_event_ids) > max_deleted:
                    old = self._deleted_event_ids_order.popleft()
                    self._deleted_event_ids.discard(old)
            new_store = deque(maxlen=self._event_store.maxlen)
            for rec in self._event_store:
                rid = self._extract_bus_record_id(rec, "event_id")
                if rid == event_id:
                    removed_count += 1
                else:
                    new_store.append(rec)
            self._event_store = new_store
            removed = removed_count > 0
            unpublished_count = self._unpublished_event_counts.pop(event_id, 0)
            was_confirmed_unpublished = (
                removed
                and unpublished_count >= removed_count
                and event_id not in self._published_event_ids
            )
            if removed and not was_confirmed_unpublished:
                self._published_event_ids.pop(event_id, None)
                self._delete_message_plane_record(
                    "events",
                    {"event_id": event_id, "trace_id": event_id},
                    record_id=event_id,
                    plane_bridge=plane_bridge,
                )
            elif self._pending_event_deletes:
                self._flush_pending_message_plane_deletes_locked(
                    "events", plane_bridge=plane_bridge
                )
        if removed:
            try:
                rev = self._bump_bus_rev("events")
                self.bus_change_hub.emit("events", "del", {"event_id": event_id, "rev": rev})
            except Exception:
                pass
        return removed

    def delete_lifecycle(self, lifecycle_id: str) -> bool:
        if not isinstance(lifecycle_id, str) or not lifecycle_id:
            return False
        removed_count = 0
        max_deleted = _facade_max_deleted_bus_ids()
        plane_bridge = self._resolve_plane_bridge()
        self._ensure_plane_bridge_flush_hook_registered(plane_bridge_mod=plane_bridge)
        with self._bus_store_lock:
            if lifecycle_id not in self._deleted_lifecycle_ids:
                self._deleted_lifecycle_ids.add(lifecycle_id)
                self._deleted_lifecycle_ids_order.append(lifecycle_id)
                while len(self._deleted_lifecycle_ids) > max_deleted:
                    old = self._deleted_lifecycle_ids_order.popleft()
                    self._deleted_lifecycle_ids.discard(old)
            new_store = deque(maxlen=self._lifecycle_store.maxlen)
            for rec in self._lifecycle_store:
                rid = self._extract_bus_record_id(rec, "lifecycle_id")
                if rid == lifecycle_id:
                    removed_count += 1
                else:
                    new_store.append(rec)
            self._lifecycle_store = new_store
            removed = removed_count > 0
            unpublished_count = self._unpublished_lifecycle_counts.pop(lifecycle_id, 0)
            was_confirmed_unpublished = (
                removed
                and unpublished_count >= removed_count
                and lifecycle_id not in self._published_lifecycle_ids
            )
            if removed and not was_confirmed_unpublished:
                self._published_lifecycle_ids.pop(lifecycle_id, None)
                self._delete_message_plane_record(
                    "lifecycle",
                    {"lifecycle_id": lifecycle_id, "trace_id": lifecycle_id},
                    record_id=lifecycle_id,
                    plane_bridge=plane_bridge,
                )
            elif self._pending_lifecycle_deletes:
                self._flush_pending_message_plane_deletes_locked(
                    "lifecycle", plane_bridge=plane_bridge
                )
        if removed:
            try:
                rev = self._bump_bus_rev("lifecycle")
                self.bus_change_hub.emit(
                    "lifecycle", "del", {"lifecycle_id": lifecycle_id, "rev": rev}
                )
            except Exception:
                pass
        return removed

    def close_plugin_resources(self) -> None:
        """Drop run-owned routing references after the router has stopped."""
        self._plugin_comm_queue = None
        self.plugin_control_ingress = None
        with self._plugin_downlink_senders_lock:
            self._plugin_downlink_senders.clear()
