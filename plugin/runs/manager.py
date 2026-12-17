from __future__ import annotations

import asyncio
import collections
import os
import sys
import threading
import time
import uuid
import weakref
from typing import Any, Dict, List, Literal, Optional, Protocol, Tuple

from pydantic import BaseModel, Field

from plugin.logging_config import logger

from plugin.core.bus_store import isolate_bus_payload
from plugin.core.read_facade import PluginHostReadFacade, get_plugin_host_read_facade
from plugin.core.state import state
from plugin._types.models import RunCreateRequest, RunCreateResponse, RunStatus
from plugin.core.call_registry import CallLink, Origin, delivery_link
from plugin.runs.trigger_service import resolve_entry_execution_timeout, trigger_plugin
from plugin.server.messaging.plane_bridge import publish_record as _publish_record_impl
from plugin.settings import RUN_EXECUTION_TIMEOUT, RUN_STORE_MAX_COMPLETED

_TIMEOUT_UNSET = object()
_TIMEOUT_ERROR_CODES = frozenset({"TIMEOUT", "DEADLINE_EXCEEDED", "OPERATION_TIMEOUT"})
_RUN_GUARD_TIMEOUT_GRACE_SECONDS = 5.0
_DEFAULT_PLUGIN_STATE = state
_DEFAULT_TRIGGER_PLUGIN = trigger_plugin
_BOUND_HOST_EXPIRED = object()
_BOUND_HOST_PENDING_DISPATCH = object()


class _RunCanceledBeforeDispatchError(Exception):
    """Internal sentinel raised by ``on_host_resolved`` to abort dispatch for a canceled run."""


ExportType = Literal["text", "json", "url", "binary_url", "binary"]
ExportCategory = Literal["system", "user"]


class RunCancelRequest(BaseModel):
    reason: Optional[str] = None


class RunError(BaseModel):
    code: str
    message: str
    details: Optional[Dict[str, Any]] = None


class ExportItem(BaseModel):
    model_config = {"populate_by_name": True}

    export_item_id: str
    run_id: str
    type: ExportType
    category: ExportCategory = "user"
    created_at: float
    label: Optional[str] = None
    description: Optional[str] = None
    text: Optional[str] = None
    json_data: Optional[Dict[str, Any]] = Field(default=None, alias="json")
    url: Optional[str] = None
    binary_url: Optional[str] = None
    binary: Optional[str] = None
    mime: Optional[str] = None
    metadata: Dict[str, Any] = Field(default_factory=dict)


class ExportListResponse(BaseModel):
    items: List[ExportItem]
    next_after: Optional[str] = None


class RunRecord(BaseModel):
    # ── identity ──
    run_id: str
    plugin_id: str
    entry_id: str
    status: RunStatus
    created_at: float
    updated_at: float

    # ── correlation ──
    task_id: Optional[str] = None
    trace_id: Optional[str] = None
    idempotency_key: Optional[str] = None
    wake_headroom_seconds: Optional[float] = Field(default=None, exclude=True)

    # ── lifecycle timestamps ──
    started_at: Optional[float] = None
    finished_at: Optional[float] = None

    # ── progress (meaningful only while status in {running, cancel_requested}) ──
    progress: Optional[float] = None
    stage: Optional[str] = None
    message: Optional[str] = None
    step: Optional[int] = None
    step_total: Optional[int] = None
    eta_seconds: Optional[float] = None
    metrics: Dict[str, Any] = Field(default_factory=dict)

    # ── cancellation ──
    cancel_requested: bool = False
    cancel_reason: Optional[str] = None
    cancel_requested_at: Optional[float] = None

    # ── result ──
    error: Optional[RunError] = None
    result_refs: List[str] = Field(default_factory=list)


class ExportStore(Protocol):
    def append(self, item: ExportItem) -> None: ...

    def list_for_run(
        self, *, run_id: str, after: Optional[str], limit: int,
        category: Optional[ExportCategory] = None,
    ) -> Tuple[List[ExportItem], Optional[str]]: ...

    def remove_for_run(self, run_id: str) -> None: ...


class RunStore(Protocol):
    def create(self, rec: RunRecord) -> None: ...

    # Required: ``create_run`` calls it for every request with an idempotency
    # key. There is deliberately no fallback to ``create`` for stores lacking
    # it, since that would silently execute retried calls twice.
    def create_or_get_idempotent(self, rec: RunRecord) -> Tuple[RunRecord, bool]: ...

    def get(self, run_id: str) -> Optional[RunRecord]: ...

    def update(self, run_id: str, **patch: Any) -> Optional[RunRecord]: ...

    def commit_terminal(
        self,
        run_id: str,
        *,
        status: RunStatus,
        error: Optional[RunError],
        result_refs: List[str],
    ) -> Optional[RunRecord]: ...


class InMemoryExportStore:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._by_run: Dict[str, List[str]] = {}
        self._items: Dict[str, ExportItem] = {}

    def append(self, item: ExportItem) -> None:
        with self._lock:
            self._items[item.export_item_id] = item
            self._by_run.setdefault(item.run_id, []).append(item.export_item_id)

    def list_for_run(
        self, *, run_id: str, after: Optional[str], limit: int,
        category: Optional[ExportCategory] = None,
    ) -> Tuple[List[ExportItem], Optional[str]]:
        with self._lock:
            ids = self._by_run.get(run_id, [])
            start = 0
            if after:
                try:
                    start = ids.index(after) + 1
                except ValueError:
                    start = 0
            # Apply category filter before pagination
            if category is not None:
                ids = [i for i in ids[start:] if i in self._items and self._items[i].category == category]
                start = 0
            page_size = max(1, int(limit))
            slice_ids = ids[start : start + page_size]
            items = [self._items[i] for i in slice_ids if i in self._items]
            next_after = None
            if start + len(slice_ids) < len(ids) and slice_ids:
                next_after = slice_ids[-1]
            return items, next_after

    def remove_for_run(self, run_id: str) -> None:
        with self._lock:
            ids = self._by_run.pop(run_id, [])
            for eid in ids:
                self._items.pop(eid, None)


_TERMINAL_STATUSES = frozenset(("succeeded", "failed", "canceled", "timeout"))


class InvalidRunTransition(RuntimeError):
    """Raised when an illegal Run status transition is attempted."""
    def __init__(self, current: str, target: str) -> None:
        self.current = current
        self.target = target
        super().__init__(f"invalid transition: {current} -> {target}")


_ALLOWED_TRANSITIONS: Dict[str, frozenset] = {
    "queued":           frozenset(("running", "canceled")),
    "running":          frozenset(("succeeded", "failed", "timeout", "cancel_requested")),
    "cancel_requested": frozenset(("succeeded", "failed", "canceled", "timeout")),
    "succeeded":        frozenset(),
    "failed":           frozenset(),
    "canceled":         frozenset(),
    "timeout":          frozenset(),
}


def validate_run_transition(current: str, target: str) -> None:
    """Raise InvalidRunTransition if *current* → *target* is not a legal transition."""
    allowed = _ALLOWED_TRANSITIONS.get(current)
    if allowed is None or target not in allowed:
        raise InvalidRunTransition(current, target)


def _has_idempotency_key(key: Optional[str]) -> bool:
    """A key that is empty or only whitespace counts as no key."""
    return bool(key and key.strip())


class InMemoryRunStore:
    def __init__(self, max_completed: int = 0) -> None:
        self._lock = threading.Lock()
        self._runs: Dict[str, RunRecord] = {}
        # (plugin_id, entry_id, idempotency_key) -> run_id, for runs still held
        # in ``_runs``. An entry lives exactly as long as its run record does:
        # it is dropped when the record is evicted.
        self._by_idempotency: Dict[Tuple[str, str, str], str] = {}
        self._completed_order: collections.deque[str] = collections.deque()
        self._max_completed = max_completed if max_completed > 0 else int(RUN_STORE_MAX_COMPLETED)

    @staticmethod
    def _idempotency_index_key(rec: RunRecord) -> Optional[Tuple[str, str, str]]:
        key = rec.idempotency_key
        if not _has_idempotency_key(key):
            return None
        # Same normalization as the "has a key" test: surrounding whitespace
        # does not make a different key.
        return (rec.plugin_id, rec.entry_id, key.strip())

    def create(self, rec: RunRecord) -> None:
        with self._lock:
            self._runs[rec.run_id] = rec
            key = self._idempotency_index_key(rec)
            if key is not None:
                self._by_idempotency[key] = rec.run_id

    def create_or_get_idempotent(self, rec: RunRecord) -> Tuple[RunRecord, bool]:
        """Insert ``rec`` unless a held run already has its idempotency key.

        The lookup and the insert happen under one lock, so concurrent
        requests with the same ``(plugin_id, entry_id, idempotency_key)``
        create at most one run. Returns ``(record, created)``; when
        ``created`` is False the record is a copy of the existing run.
        A record without an idempotency key is always inserted.
        """
        with self._lock:
            key = self._idempotency_index_key(rec)
            if key is not None:
                existing_id = self._by_idempotency.get(key)
                existing = self._runs.get(existing_id) if existing_id is not None else None
                if existing is not None:
                    return existing.model_copy(deep=True), False
                self._by_idempotency[key] = rec.run_id
            self._runs[rec.run_id] = rec
            return rec.model_copy(deep=True), True

    def get(self, run_id: str) -> Optional[RunRecord]:
        with self._lock:
            r = self._runs.get(run_id)
            return r.model_copy(deep=True) if r is not None else None

    def update(self, run_id: str, **patch: Any) -> Optional[RunRecord]:
        terminal_reached = False
        with self._lock:
            r = self._runs.get(run_id)
            if r is None:
                return None
            if r.status in _TERMINAL_STATUSES:
                return r.model_copy(deep=True)
            new_status = patch.get("status")
            if new_status is not None and new_status != r.status:
                allowed = _ALLOWED_TRANSITIONS.get(r.status)
                if allowed is not None and new_status not in allowed:
                    logger.warning("Blocked illegal run transition: {} -> {} (run={})", r.status, new_status, run_id)
                    return r.model_copy(deep=True)
            data = r.model_dump()
            if r.wake_headroom_seconds is not None and "wake_headroom_seconds" not in patch:
                data["wake_headroom_seconds"] = r.wake_headroom_seconds
            data.update(patch)
            data["updated_at"] = float(time.time())
            nr = RunRecord.model_validate(data)
            self._runs[run_id] = nr
            terminal_reached = nr.status in _TERMINAL_STATUSES
            result = nr.model_copy(deep=True)
        if terminal_reached:
            unbind_run_execution_host(run_id)
        return result

    def list_runs(self) -> List[RunRecord]:
        with self._lock:
            items = list(self._runs.values())
        out: List[RunRecord] = []
        for r in items:
            try:
                out.append(r.model_copy(deep=True))
            except Exception:
                pass
        return out

    def commit_terminal(self, run_id: str, *, status: RunStatus, error: Optional[RunError], result_refs: List[str]) -> Optional[RunRecord]:
        already_terminal = False
        evicted: List[str] = []
        with self._lock:
            r = self._runs.get(run_id)
            if r is None:
                return None
            if r.status in ("succeeded", "failed", "canceled", "timeout"):
                already_terminal = True
                result = r.model_copy(deep=True)
            else:
                now = float(time.time())
                data = r.model_dump()

                if status == "succeeded":
                    try:
                        pv = data.get("progress")
                        if pv is None or float(pv) < 1.0:
                            data["progress"] = 1.0
                    except Exception:
                        data["progress"] = 1.0
                    if not (isinstance(data.get("stage"), str) and str(data.get("stage") or "").strip()):
                        data["stage"] = "done"
                    if not (isinstance(data.get("message"), str) and str(data.get("message") or "").strip()):
                        data["message"] = "done"

                data.update(
                    {
                        "status": status,
                        "finished_at": now,
                        "updated_at": now,
                        "error": error.model_dump() if isinstance(error, RunError) else None,
                        "result_refs": list(result_refs or []),
                    }
                )
                nr = RunRecord.model_validate(data)
                self._runs[run_id] = nr
                self._completed_order.append(run_id)
                evicted = self._evict_completed_locked()
                result = nr.model_copy(deep=True)

        unbind_run_execution_host(run_id)
        if already_terminal:
            return result

        for rid in evicted:
            unbind_run_execution_host(rid)
            try:
                _export_store.remove_for_run(rid)
            except Exception:
                pass
            try:
                with _runs_emit_lock:
                    _runs_last_emit_at.pop(rid, None)
            except Exception:
                pass

        return result

    def _evict_completed_locked(self) -> List[str]:
        """Evict oldest terminal Runs when exceeding max_completed.

        Returns a list of evicted run IDs whose external cleanup (export store,
        emit tracking) must be performed by the caller outside ``self._lock``.
        """
        evicted: List[str] = []
        if self._max_completed <= 0:
            return evicted
        while len(self._completed_order) > self._max_completed:
            rid = self._completed_order.popleft()
            r = self._runs.get(rid)
            if r is not None and r.status in _TERMINAL_STATUSES:
                self._runs.pop(rid, None)
                key = self._idempotency_index_key(r)
                if key is not None and self._by_idempotency.get(key) == rid:
                    del self._by_idempotency[key]
                evicted.append(rid)
        return evicted


_run_store: RunStore = InMemoryRunStore()
_export_store: ExportStore = InMemoryExportStore()

_active_run_tasks: Dict[str, asyncio.Task] = {}
_pending_cancel_tasks: set[asyncio.Task] = set()

# NOTE: threading.Lock (not asyncio.Lock) because update_run_from_plugin is a
# sync function called from both asyncio coroutines and IPC handler threads.
_runs_emit_lock = threading.Lock()
_runs_last_emit_at: Dict[str, float] = {}
_runs_emit_min_interval_s: float = 0.2

# Out-of-band execution-time host bindings for cancel delivery (kept outside
# Pydantic RunRecord so live host objects never enter serialized state).
_run_execution_hosts_lock = threading.Lock()
_RUN_EXECUTION_HOSTS: Dict[str, Tuple[bool, Any]] = {}


def _reset_run_execution_hosts_after_fork() -> None:
    """Reinitialize run-host binding lock and side-table in a forked child."""
    global _run_execution_hosts_lock, _RUN_EXECUTION_HOSTS
    _run_execution_hosts_lock = threading.Lock()
    _RUN_EXECUTION_HOSTS = {}


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_reset_run_execution_hosts_after_fork)


def bind_run_execution_host(run_id: str, host: Any) -> None:
    """Bind ``run_id`` to its execution-time host instance for direct cancel delivery.

    Stores a ``weakref.ref`` when ``host`` supports weak references so active
    run bookkeeping never blocks host GC; falls back to a direct reference only
    for non-weakrefable test doubles and clears the slot on terminal commit,
    eviction, shutdown, store reset, or explicit unbind. Passing ``host=None``
    removes any existing binding for ``run_id``.
    """
    rid = str(run_id or "").strip()
    if not rid:
        return
    if host is None:
        unbind_run_execution_host(rid)
        return
    try:
        entry: Tuple[bool, Any] = (True, weakref.ref(host))
    except TypeError:
        entry = (False, host)
    with _run_execution_hosts_lock:
        _RUN_EXECUTION_HOSTS[rid] = entry


def unbind_run_execution_host(run_id: str) -> None:
    """Remove any execution-time host binding recorded for ``run_id``."""
    rid = str(run_id or "").strip()
    if not rid:
        return
    with _run_execution_hosts_lock:
        _RUN_EXECUTION_HOSTS.pop(rid, None)


def clear_run_execution_hosts() -> None:
    """Clear all recorded execution-time run-to-host bindings."""
    with _run_execution_hosts_lock:
        _RUN_EXECUTION_HOSTS.clear()


def _mark_run_dispatch_pending(run_id: str) -> None:
    """Mark ``run_id`` as host-callback-managed and currently awaiting host dispatch.

    While a run executed through the default ``trigger_plugin`` is waiting on
    initial standby wake or ``HostFreezingError`` re-wake, no host is actively
    executing it. Recording this sentinel lets ``_propagate_cancel_to_plugin``
    and ``_deferred_cancel`` skip global ``plugin_hosts`` snapshot fallbacks
    (preventing spurious ``CANCEL_RUN`` delivery to a freezing old host or a
    newly woken replacement host after pre-dispatch abort) while preserving the
    snapshot fallback path for legacy / unmanaged callers.
    """
    rid = str(run_id or "").strip()
    if not rid:
        return
    with _run_execution_hosts_lock:
        _RUN_EXECUTION_HOSTS[rid] = (False, _BOUND_HOST_PENDING_DISPATCH)


def _get_bound_run_execution_host(
    run_id: str,
    *,
    _expired_sentinel: Any = None,
    _pending_sentinel: Any = None,
) -> Optional[Any]:
    """Return the live execution host bound to ``run_id``, or ``None`` if unbound.

    When a weak-referenced host has already been garbage-collected, replaces the
    dead weakref with an expired tombstone and returns ``_expired_sentinel`` so
    repeated cancellation calls keep distinguishing an already-gone execution
    host from an unbound run without falling back to a newer replacement host in
    ``plugin_hosts``. When ``run_id`` is managed by ``on_host_resolved`` and
    currently awaiting host dispatch (pre-dispatch or wake window), returns
    ``_pending_sentinel``. Both sentinels are cleared when the run terminates or
    unbinds.
    """
    rid = str(run_id or "").strip()
    if not rid:
        return None
    with _run_execution_hosts_lock:
        entry = _RUN_EXECUTION_HOSTS.get(rid)
        if entry is None:
            return None
        is_weak, target = entry
        if not is_weak:
            if target is _BOUND_HOST_EXPIRED:
                return _expired_sentinel
            if target is _BOUND_HOST_PENDING_DISPATCH:
                return _pending_sentinel
            return target
        host = target()
        if host is None:
            _RUN_EXECUTION_HOSTS[rid] = (False, _BOUND_HOST_EXPIRED)
            return _expired_sentinel
        return host


def _publish_bus_record(*, store: str, record: Dict[str, Any]) -> None:
    try:
        _publish_record_impl(store=str(store), record=dict(record), topic="all")
    except Exception:
        pass


def set_run_store(store: RunStore) -> None:
    global _run_store
    _run_store = store
    clear_run_execution_hosts()


def set_export_store(store: ExportStore) -> None:
    global _export_store
    _export_store = store


def _emit_runs(op: str, rec: RunRecord) -> None:
    active_state = _current_state()
    try:
        rev = active_state._bump_bus_rev("runs")
    except Exception:
        rev = None
    metrics_payload = rec.metrics
    if isinstance(metrics_payload, dict):
        try:
            metrics_payload = isolate_bus_payload(metrics_payload)
        except Exception:
            logger.debug(
                "Failed to isolate run metrics for run {}; falling back to shallow copy",
                rec.run_id,
                exc_info=True,
            )
            metrics_payload = dict(metrics_payload)
    payload: Dict[str, Any] = {
        "source": "runs",
        "kind": "runs",
        "type": str(op),
        "priority": 0,
        "timestamp": rec.updated_at,
        "id": rec.run_id,
        "run_id": rec.run_id,
        "status": rec.status,
        "progress": rec.progress,
        "stage": rec.stage,
        "message": rec.message,
        "step": rec.step,
        "step_total": rec.step_total,
        "eta_seconds": rec.eta_seconds,
        "metrics": metrics_payload,
        "updated_at": rec.updated_at,
        "rev": rev,
    }
    try:
        if rec.task_id:
            payload["task_id"] = rec.task_id
        payload["plugin_id"] = rec.plugin_id
        payload["entry_id"] = rec.entry_id
    except Exception:
        pass
    try:
        _publish_bus_record(store="runs", record=payload)
    except Exception:
        pass
    active_state.bus_change_hub.emit("runs", str(op), payload)


def _emit_export(op: str, item: ExportItem) -> None:
    active_state = _current_state()
    try:
        rev = active_state._bump_bus_rev("export")
    except Exception:
        rev = None
    payload: Dict[str, Any] = {
        "source": "export",
        "kind": "export",
        "type": str(op),
        "priority": 0,
        "timestamp": item.created_at,
        "id": item.export_item_id,
        "run_id": item.run_id,
        "export_item_id": item.export_item_id,
        "export_type": item.type,
        "created_at": item.created_at,
        "rev": rev,
    }
    try:
        r = get_run(item.run_id)
        if r is not None:
            payload["plugin_id"] = r.plugin_id
    except Exception:
        pass
    try:
        _publish_bus_record(store="export", record=payload)
    except Exception:
        pass
    active_state.bus_change_hub.emit("export", str(op), payload)


def get_run(run_id: str) -> Optional[RunRecord]:
    return _run_store.get(str(run_id))


def list_runs(*, plugin_id: Optional[str] = None) -> List[RunRecord]:
    fn = getattr(_run_store, "list_runs", None)
    if fn is None:
        return []
    try:
        items = fn()
    except Exception:
        return []
    if plugin_id is None:
        return items
    pid = str(plugin_id)
    if not pid:
        return items
    out: List[RunRecord] = []
    for r in items:
        try:
            if r.plugin_id == pid:
                out.append(r)
        except Exception:
            continue
    return out


def list_export_for_run(
    *, run_id: str, after: Optional[str], limit: int,
    category: Optional[ExportCategory] = None,
) -> ExportListResponse:
    items, next_after = _export_store.list_for_run(
        run_id=str(run_id), after=after, limit=int(limit), category=category,
    )
    return ExportListResponse(items=items, next_after=next_after)


def append_export_item(item: ExportItem) -> None:
    _export_store.append(item)
    _emit_export("add", item)


def update_run_from_plugin(*, from_plugin: str, run_id: str, patch: Dict[str, Any]) -> Tuple[Optional[RunRecord], bool]:
    rid = str(run_id).strip()
    rec = _run_store.get(rid)
    if rec is None:
        return None, False
    if str(from_plugin) != rec.plugin_id:
        raise RuntimeError("forbidden")
    if rec.status not in ("running", "cancel_requested"):
        return rec, False

    patch2: Dict[str, Any] = {}

    status = patch.get("status")
    if isinstance(status, str) and status.strip():
        st = status.strip()
        if st != "running":
            raise RuntimeError("invalid status")
        patch2["status"] = st

    if "progress" in patch:
        v = patch.get("progress")
        if v is None:
            patch2["progress"] = None
        else:
            pv = float(v)
            if pv < 0.0 or pv > 1.0:
                raise RuntimeError("invalid progress")
            patch2["progress"] = pv

    for k in ("stage", "message"):
        vv = patch.get(k)
        if vv is None:
            continue
        if isinstance(vv, str):
            if k == "stage" and len(vv) > 128:
                raise RuntimeError("stage too long")
            if k == "message" and len(vv) > 512:
                raise RuntimeError("message too long")
            patch2[k] = vv

    for k in ("step", "step_total"):
        vv = patch.get(k)
        if vv is None:
            continue
        try:
            patch2[k] = int(vv)
        except Exception as e:
            raise RuntimeError(f"invalid {k}") from e

    step_v = patch2.get("step")
    step_total_v = patch2.get("step_total")
    if isinstance(step_v, int) and step_v < 0:
        raise RuntimeError("invalid step")
    if isinstance(step_total_v, int) and step_total_v < 0:
        raise RuntimeError("invalid step_total")
    if isinstance(step_v, int) and isinstance(step_total_v, int):
        if step_v > step_total_v:
            raise RuntimeError("invalid step")

    if "eta_seconds" in patch:
        vv = patch.get("eta_seconds")
        if vv is None:
            patch2["eta_seconds"] = None
        else:
            ev = float(vv)
            if ev < 0.0:
                raise RuntimeError("invalid eta_seconds")
            patch2["eta_seconds"] = ev

    metrics = patch.get("metrics")
    if metrics is not None:
        if not isinstance(metrics, dict):
            raise RuntimeError("invalid metrics")
        patch2["metrics"] = dict(metrics)

    if not patch2:
        return rec, False

    updated = _run_store.update(rid, **patch2)
    if updated is None:
        return None, False

    now = float(time.time())
    should_emit = True
    try:
        with _runs_emit_lock:
            last = float(_runs_last_emit_at.get(rid, 0.0))
            if last > 0.0 and (now - last) < float(_runs_emit_min_interval_s):
                should_emit = False
            if should_emit:
                _runs_last_emit_at[rid] = now
    except Exception:
        should_emit = True

    if should_emit:
        _emit_runs("change", updated)
    return updated, True


def cancel_run(run_id: str, *, reason: Optional[str]) -> Optional[RunRecord]:
    rid = str(run_id)
    now = float(time.time())
    rec = _run_store.get(rid)
    if rec is None:
        return None
    if rec.status == "queued":
        # Queued runs haven't started yet — cancel the pending task and
        # commit terminal state immediately.
        task = _active_run_tasks.get(rid)
        if task and not task.done():
            task.cancel()
        updated = _run_store.commit_terminal(rid, status="canceled", error=RunError(code="CANCELED", message="canceled"), result_refs=[])
        unbind_run_execution_host(rid)
        if updated is not None:
            _emit_runs("change", updated)
        return updated
    if rec.status in ("running", "cancel_requested"):
        updated = _run_store.update(
            rid,
            cancel_requested=True,
            cancel_reason=str(reason) if isinstance(reason, str) and reason else rec.cancel_reason,
            cancel_requested_at=now,
            status="cancel_requested",
        )
        if updated is not None:
            _emit_runs("change", updated)
        # Propagate cancellation to the child process so the running entry
        # can be interrupted (async / worker entries).
        _propagate_cancel_to_plugin(rec.plugin_id, rid)
        return updated
    return rec


def _current_state() -> Any:
    """Resolve active plugin state, honoring patches on this module or ``plugin.core.state``."""
    if state is not _DEFAULT_PLUGIN_STATE:
        return state
    state_mod = sys.modules.get("plugin.core.state")
    if state_mod is not None and hasattr(state_mod, "state"):
        return state_mod.state
    return state


def _read_facade() -> PluginHostReadFacade:
    """Return the shared read facade, or wrap ``state`` if tests rebound this module's binding."""
    if state is _DEFAULT_PLUGIN_STATE:
        return get_plugin_host_read_facade()
    return PluginHostReadFacade(state)


def _uses_patched_cached_hosts_snapshot(active_state: Any) -> bool:
    """Return True when tests monkeypatched ``state.get_plugin_hosts_snapshot_cached``."""
    return "get_plugin_hosts_snapshot_cached" in getattr(
        active_state, "__dict__", {}
    ) or (
        not callable(
            getattr(active_state, "get_plugin_hosts_snapshot_nowait_with_freshness", None)
        )
        and not callable(getattr(active_state, "get_plugin_hosts_snapshot_nowait", None))
    )


def _lookup_host_for_cancel_nowait(plugin_id: str, active_state: Any) -> tuple[Any, bool]:
    """Resolve ``(host, resolved)`` without blocking the event loop on RWLocks.

    Uses ``get_plugin_hosts_snapshot_nowait_with_freshness()`` when available so:
    - A fresh snapshot (including a fresh empty ``{}``) resolves immediately as
      ``(hosts_snapshot.get(plugin_id), True)`` without spawning an off-loop refresh.
    - A stale, invalidated, or cold snapshot returns ``(None, False)`` so
      ``_propagate_cancel_to_plugin`` schedules an off-loop refresh instead of
      either dropping ``CANCEL_RUN`` on an invalidated empty cache or canceling
      a superseded host from an invalidated cache.
    """
    if _uses_patched_cached_hosts_snapshot(active_state):
        hosts_snapshot = active_state.get_plugin_hosts_snapshot_cached(timeout=0.5)
        return (
            hosts_snapshot.get(plugin_id) if isinstance(hosts_snapshot, dict) else None,
            True,
        )
    state_dict = getattr(active_state, "__dict__", {})
    nowait_with_freshness = getattr(
        active_state, "get_plugin_hosts_snapshot_nowait_with_freshness", None
    )
    if callable(nowait_with_freshness) and "get_plugin_hosts_snapshot_nowait" not in state_dict:
        hosts_snapshot, is_fresh = nowait_with_freshness()
        if not is_fresh or not isinstance(hosts_snapshot, dict):
            return None, False
        return hosts_snapshot.get(plugin_id), True
    hosts_snapshot = active_state.get_plugin_hosts_snapshot_nowait()
    host = hosts_snapshot.get(plugin_id) if isinstance(hosts_snapshot, dict) else None
    if host is None:
        return None, False
    return host, True


_DEFERRED_CANCEL_LOCK_TIMEOUT: float = 0.5
_DEFERRED_CANCEL_MAX_ATTEMPTS: int = 10
_DEFERRED_CANCEL_RETRY_DELAY: float = 0.05


def _propagate_cancel_to_plugin(plugin_id: str, run_id: str) -> None:
    """Best-effort: send CANCEL_RUN IPC to the plugin's child process without blocking the loop.

    Prefers the execution-time host bound to ``run_id`` via
    ``bind_run_execution_host`` so cancellation targets the exact host instance
    executing this run without consulting global ``plugin_hosts`` snapshot
    caches or contending on RWLocks. Falls back to the non-blocking snapshot +
    ``_deferred_cancel`` path only when no execution host is bound yet (e.g.
    pre-dispatch or legacy tests mocking snapshot getters).
    """
    try:
        loop = asyncio.get_running_loop()
        bound_host = _get_bound_run_execution_host(
            run_id,
            _expired_sentinel=_BOUND_HOST_EXPIRED,
            _pending_sentinel=_BOUND_HOST_PENDING_DISPATCH,
        )
        if (
            bound_host is _BOUND_HOST_EXPIRED
            or bound_host is _BOUND_HOST_PENDING_DISPATCH
        ):
            return
        if bound_host is not None:
            host: Any = bound_host
            resolved = True
        else:
            active_state = _current_state()
            host, resolved = _lookup_host_for_cancel_nowait(plugin_id, active_state)
        if resolved:
            if host is None:
                return

            async def _send_cancel(target_host: Any = host) -> None:
                try:
                    await target_host.cancel_run(run_id)
                except Exception:
                    logger.debug(
                        "Failed to propagate cancel for run {} to plugin {}",
                        run_id,
                        plugin_id,
                        exc_info=True,
                    )

            task = loop.create_task(_send_cancel(), name=f"cancel_run:{run_id}")
        else:
            async def _deferred_cancel(target_state: Any = active_state) -> None:
                async def _try_bound_host() -> bool:
                    late_bound = _get_bound_run_execution_host(
                        run_id,
                        _expired_sentinel=_BOUND_HOST_EXPIRED,
                        _pending_sentinel=_BOUND_HOST_PENDING_DISPATCH,
                    )
                    if (
                        late_bound is _BOUND_HOST_EXPIRED
                        or late_bound is _BOUND_HOST_PENDING_DISPATCH
                    ):
                        return True
                    if late_bound is not None:
                        await late_bound.cancel_run(run_id)
                        return True
                    return False

                try:
                    if await _try_bound_host():
                        return
                    state_dict = getattr(target_state, "__dict__", {})
                    cached_with_freshness = getattr(
                        target_state,
                        "get_plugin_hosts_snapshot_cached_with_freshness",
                        None,
                    )
                    use_freshness = (
                        callable(cached_with_freshness)
                        and "get_plugin_hosts_snapshot_cached" not in state_dict
                    )
                    if not use_freshness:
                        hosts_snapshot = await asyncio.to_thread(
                            target_state.get_plugin_hosts_snapshot_cached,
                            timeout=_DEFERRED_CANCEL_LOCK_TIMEOUT,
                        )
                        if await _try_bound_host():
                            return
                        deferred_host = (
                            hosts_snapshot.get(plugin_id)
                            if isinstance(hosts_snapshot, dict)
                            else None
                        )
                        if deferred_host is not None:
                            await deferred_host.cancel_run(run_id)
                        return

                    attempts = max(1, int(_DEFERRED_CANCEL_MAX_ATTEMPTS))
                    last_stale_host: Any = None
                    for attempt in range(attempts):
                        if await _try_bound_host():
                            return
                        hosts_snapshot, is_fresh = await asyncio.to_thread(
                            cached_with_freshness,
                            timeout=_DEFERRED_CANCEL_LOCK_TIMEOUT,
                        )
                        if await _try_bound_host():
                            return
                        deferred_host = (
                            hosts_snapshot.get(plugin_id)
                            if isinstance(hosts_snapshot, dict)
                            else None
                        )
                        if is_fresh:
                            if deferred_host is not None:
                                await deferred_host.cancel_run(run_id)
                            return
                        last_stale_host = deferred_host
                        if attempt + 1 < attempts:
                            await asyncio.sleep(_DEFERRED_CANCEL_RETRY_DELAY)

                    if await _try_bound_host():
                        return
                    if last_stale_host is not None:
                        logger.warning(
                            "Timed out acquiring fresh plugin_hosts snapshot after {} attempts "
                            "for cancel of run {} on plugin {}; falling back to stale host",
                            attempts,
                            run_id,
                            plugin_id,
                        )
                        await last_stale_host.cancel_run(run_id)
                        return

                    logger.warning(
                        "Timed out acquiring fresh plugin_hosts snapshot after {} attempts "
                        "for cancel of run {} on plugin {}; cancellation could not be delivered",
                        attempts,
                        run_id,
                        plugin_id,
                    )
                except Exception:
                    logger.debug(
                        "Failed deferred cancel for run {} to plugin {}",
                        run_id,
                        plugin_id,
                        exc_info=True,
                    )

            task = loop.create_task(_deferred_cancel(), name=f"cancel_run:{run_id}")
        _pending_cancel_tasks.add(task)
        task.add_done_callback(_pending_cancel_tasks.discard)
    except Exception:
        logger.debug("Failed to propagate cancel for run {} to plugin {}", run_id, plugin_id, exc_info=True)


async def shutdown_runs(*, timeout: float = 5.0) -> None:
    """Cancel and await all active run tasks.

    Should be called during server shutdown to prevent dangling coroutines.
    """
    tasks = dict(_active_run_tasks)
    if not tasks:
        clear_run_execution_hosts()
        return
    logger.info("Shutting down {} active run task(s)", len(tasks))
    for t in tasks.values():
        t.cancel()
    done, pending = await asyncio.wait(tasks.values(), timeout=timeout)
    if pending:
        logger.warning("shutdown_runs: {} task(s) still pending after {}s timeout", len(pending), timeout)
        for t in pending:
            t.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
    _active_run_tasks.clear()
    clear_run_execution_hosts()


async def _execute_run(
    run_id: str,
    *,
    plugin_id: str,
    entry_id: str,
    args: Dict[str, Any],
    task_id: Optional[str],
    client_host: Optional[str],
) -> None:
    """Execute a single Run: transition to running, trigger plugin, commit result.

    Extracted from ``create_run`` so it can be tested and reused independently.
    """
    managed_host_binding = trigger_plugin is _DEFAULT_TRIGGER_PLUGIN
    if managed_host_binding:
        _mark_run_dispatch_pending(run_id)
    try:
        started = _run_store.update(run_id, status="running", started_at=float(time.time()))
        if started is None or started.status != "running":
            if managed_host_binding:
                unbind_run_execution_host(run_id)
            return
        _emit_runs("change", started)
    except BaseException:
        if managed_host_binding:
            unbind_run_execution_host(run_id)
        raise

    if started.cancel_requested:
        term = _run_store.commit_terminal(
            run_id,
            status="canceled",
            error=RunError(code="CANCELED", message="canceled"),
            result_refs=[],
        )
        unbind_run_execution_host(run_id)
        if term is not None:
            _emit_runs("change", term)
        return

    try:
        trigger_args = dict(args or {})
        try:
            ctx_obj = trigger_args.get("_ctx")
            if not isinstance(ctx_obj, dict):
                ctx_obj = {}
            else:
                ctx_obj = dict(ctx_obj)
            if "run_id" not in ctx_obj:
                ctx_obj["run_id"] = run_id
            ctx_obj["channel"] = "run"
            trigger_args["_ctx"] = ctx_obj
        except Exception:
            logger.debug("Failed to inject run_id into _ctx for run {}", run_id, exc_info=True)

        def _on_host_resolved(resolved_host: Any) -> None:
            if resolved_host is None:
                _mark_run_dispatch_pending(run_id)
                return
            latest = _run_store.get(run_id)
            if latest is not None and (
                latest.cancel_requested or latest.status in _TERMINAL_STATUSES
            ):
                _mark_run_dispatch_pending(run_id)
                raise _RunCanceledBeforeDispatchError(latest.cancel_reason or "canceled")
            bind_run_execution_host(run_id, resolved_host)
            latest_after = _run_store.get(run_id)
            if latest_after is not None and (
                latest_after.cancel_requested or latest_after.status in _TERMINAL_STATUSES
            ):
                _mark_run_dispatch_pending(run_id)
                raise _RunCanceledBeforeDispatchError(
                    latest_after.cancel_reason or "canceled"
                )

        with delivery_link(CallLink(Origin.of("run", run_id))):
            if managed_host_binding:
                resp = await trigger_plugin(
                    plugin_id=plugin_id,
                    entry_id=entry_id,
                    args=trigger_args,
                    task_id=task_id,
                    client_host=client_host,
                    on_host_resolved=_on_host_resolved,
                )
            else:
                resp = await trigger_plugin(
                    plugin_id=plugin_id,
                    entry_id=entry_id,
                    args=trigger_args,
                    task_id=task_id,
                    client_host=client_host,
                )

        # Extract the inner plugin_response from the TriggerResult.
        # The wrapper contains metadata (plugin_id, args, etc.) that is
        # redundant with the RunRecord; only the plugin_response
        # (the ok()/fail() envelope from the actual plugin) is stored as
        # the export payload.
        pr: Any = resp.plugin_response
        if not isinstance(pr, dict):
            pr = resp.model_dump()

        export_item_id = str(uuid.uuid4())
        item = ExportItem.model_validate({
            "export_item_id": export_item_id,
            "run_id": run_id,
            "type": "json",
            "category": "system",
            "created_at": float(time.time()),
            "label": "trigger_response",
            "description": "Structured response from trigger_plugin",
            "json": pr,
            "metadata": {"kind": "trigger_response"},
        })
        _export_store.append(item)
        _emit_export("add", item)

        is_ok = bool(pr.get("success")) if isinstance(pr, dict) else False
        if is_ok:
            term = _run_store.commit_terminal(run_id, status="succeeded", error=None, result_refs=[export_item_id])
        else:
            err_obj = pr.get("error") if isinstance(pr, dict) else None

            if isinstance(err_obj, dict):
                code = str(err_obj.get("code") or "PLUGIN_ERROR")
                msg = str(err_obj.get("message") or "plugin returned failure")
                details = err_obj.get("details")
                if details is not None and not isinstance(details, dict):
                    details = {"details": details}
                run_err = RunError(code=code, message=msg, details=details if isinstance(details, dict) else None)
            elif isinstance(err_obj, str) and err_obj:
                run_err = RunError(code="PLUGIN_ERROR", message=err_obj)
            else:
                run_err = RunError(code="PLUGIN_ERROR", message="plugin returned failure")

            latest = _run_store.get(run_id)
            was_cancel_requested = bool(latest is not None and latest.cancel_requested)
            is_cancel_code = run_err.code.upper() in ("CANCELED", "CANCELLED", "CANCELLED_BY_USER")
            if was_cancel_requested or is_cancel_code:
                cancel_msg = (
                    latest.cancel_reason
                    if (was_cancel_requested and latest is not None and latest.cancel_reason and not is_cancel_code)
                    else run_err.message
                )
                term = _run_store.commit_terminal(
                    run_id,
                    status="canceled",
                    error=RunError(code="CANCELED", message=cancel_msg, details=run_err.details),
                    result_refs=[export_item_id],
                )
            elif run_err.code.upper() in _TIMEOUT_ERROR_CODES:
                _propagate_cancel_to_plugin(plugin_id, run_id)
                term = _run_store.commit_terminal(
                    run_id,
                    status="timeout",
                    error=run_err,
                    result_refs=[export_item_id],
                )
            else:
                term = _run_store.commit_terminal(
                    run_id,
                    status="failed",
                    error=run_err,
                    result_refs=[export_item_id],
                )
        unbind_run_execution_host(run_id)
        if term is not None:
            _emit_runs("change", term)
    except _RunCanceledBeforeDispatchError as cancel_exc:
        latest = _run_store.get(run_id)
        if latest is None or latest.status not in _TERMINAL_STATUSES:
            cancel_msg = (
                latest.cancel_reason
                if (latest is not None and latest.cancel_reason)
                else (str(cancel_exc) or "canceled")
            )
            term = _run_store.commit_terminal(
                run_id,
                status="canceled",
                error=RunError(code="CANCELED", message=cancel_msg),
                result_refs=[],
            )
            if term is not None:
                _emit_runs("change", term)
        unbind_run_execution_host(run_id)
    except Exception as e:
        latest = _run_store.get(run_id)
        if latest is not None and latest.cancel_requested:
            term = _run_store.commit_terminal(
                run_id,
                status="canceled",
                error=RunError(code="CANCELED", message=latest.cancel_reason or str(e) or "canceled"),
                result_refs=[],
            )
        else:
            term = _run_store.commit_terminal(
                run_id,
                status="failed",
                error=RunError(code="INTERNAL", message=str(e)),
                result_refs=[],
            )
        unbind_run_execution_host(run_id)
        if term is not None:
            _emit_runs("change", term)


def has_active_runs_for_plugin(plugin_id: str) -> bool:
    """Return True if any non-terminal run task is active for ``plugin_id``."""
    for run_id, task in list(_active_run_tasks.items()):
        if task.done():
            continue
        rec = _run_store.get(run_id)
        if rec is not None and rec.plugin_id == plugin_id and rec.status not in _TERMINAL_STATUSES:
            return True
    return False


def _resolve_standby_wake_headroom_sync(plugin_id: str) -> float | None:
    """Return cumulative wake headroom seconds when ``plugin_id`` is standby or freezing."""
    from plugin.server.application.runtime.lazy_activation_service import (
        get_lazy_activation_service,
    )

    lazy_service = get_lazy_activation_service()
    if lazy_service.is_standby_sync(plugin_id, allow_freezing_host=True):
        return lazy_service.resolve_cumulative_wake_headroom_sync(plugin_id)
    return None


def _host_is_running_and_not_freezing(host_obj: Any) -> bool:
    if host_obj is None:
        return False
    try:
        return bool(
            hasattr(host_obj, "is_alive")
            and host_obj.is_alive()
            and not bool(getattr(host_obj, "is_freezing", False))
        )
    except Exception:
        return False


def _resolve_run_guard_budget(
    args: Dict[str, Any],
    *,
    plugin_id: str,
    entry_id: str,
    precomputed_wake_headroom: float | None = None,
) -> tuple[float | None, float]:
    """Resolve ``(entry_timeout, standby_wake_headroom)`` in one thread hop."""
    timeout = _resolve_run_execution_timeout(
        args,
        plugin_id=plugin_id,
        entry_id=entry_id,
    )
    if timeout is None or timeout <= 0:
        return timeout, 0.0
    if precomputed_wake_headroom is not None and precomputed_wake_headroom > 0:
        return timeout, float(precomputed_wake_headroom)
    active_state = _current_state()
    if _uses_patched_cached_hosts_snapshot(active_state):
        hosts_snapshot = active_state.get_plugin_hosts_snapshot_cached(timeout=0.5)
        host_obj = hosts_snapshot.get(plugin_id) if isinstance(hosts_snapshot, dict) else None
        if _host_is_running_and_not_freezing(host_obj):
            return timeout, 0.0
    else:
        running_ready = _read_facade().is_plugin_running_and_not_freezing_nowait(plugin_id)
        if running_ready is True:
            return timeout, 0.0
        if running_ready is None:
            hosts_snapshot = active_state.get_plugin_hosts_snapshot_cached(timeout=0.5)
            host_obj = hosts_snapshot.get(plugin_id) if isinstance(hosts_snapshot, dict) else None
            if _host_is_running_and_not_freezing(host_obj):
                return timeout, 0.0
    headroom = _resolve_standby_wake_headroom_sync(plugin_id)
    if headroom is not None and headroom > 0:
        return timeout, headroom
    return timeout, 0.0


async def _execute_run_guarded(
    run_id: str,
    *,
    plugin_id: str,
    entry_id: str,
    args: Dict[str, Any],
    task_id: Optional[str],
    client_host: Optional[str],
    precomputed_wake_headroom: float | None = None,
) -> None:
    """Wrap ``_execute_run`` with a timeout guard."""
    timeout, wake_headroom = await asyncio.to_thread(
        _resolve_run_guard_budget,
        args,
        plugin_id=plugin_id,
        entry_id=entry_id,
        precomputed_wake_headroom=precomputed_wake_headroom,
    )
    guard_timeout = (
        timeout + _RUN_GUARD_TIMEOUT_GRACE_SECONDS + wake_headroom
        if timeout is not None and timeout > 0
        else None
    )
    try:
        if guard_timeout is None:
            await _execute_run(
                run_id, plugin_id=plugin_id, entry_id=entry_id,
                args=args, task_id=task_id, client_host=client_host,
            )
        else:
            await asyncio.wait_for(
                _execute_run(
                    run_id, plugin_id=plugin_id, entry_id=entry_id,
                    args=args, task_id=task_id, client_host=client_host,
                ),
                timeout=guard_timeout,
            )
    except asyncio.CancelledError:
        _propagate_cancel_to_plugin(plugin_id, run_id)
        term = _run_store.commit_terminal(
            run_id,
            status="canceled",
            error=RunError(code="CANCELED", message="Run was canceled"),
            result_refs=[],
        )
        if term is not None:
            _emit_runs("change", term)
    except asyncio.TimeoutError:
        _propagate_cancel_to_plugin(plugin_id, run_id)
        term = _run_store.commit_terminal(
            run_id,
            status="timeout",
            error=RunError(code="TIMEOUT", message=f"Run exceeded {timeout}s timeout"),
            result_refs=[],
        )
        if term is not None:
            _emit_runs("change", term)
    finally:
        unbind_run_execution_host(run_id)


def _normalize_timeout_value(value: object) -> float | None | object:
    if value is _TIMEOUT_UNSET:
        return _TIMEOUT_UNSET
    if value is None:
        return _TIMEOUT_UNSET
    if isinstance(value, bool):
        return _TIMEOUT_UNSET
    try:
        timeout = float(value)
    except (TypeError, ValueError):
        return _TIMEOUT_UNSET
    return timeout if timeout > 0 else _TIMEOUT_UNSET


def _resolve_run_execution_timeout(
    args: Dict[str, Any],
    *,
    plugin_id: Optional[str] = None,
    entry_id: Optional[str] = None,
) -> float | None:
    default_timeout = float(RUN_EXECUTION_TIMEOUT)
    ctx_obj = args.get("_ctx") if isinstance(args, dict) else None
    if isinstance(ctx_obj, dict) and "entry_timeout" in ctx_obj:
        entry_timeout = _normalize_timeout_value(ctx_obj.get("entry_timeout"))
        if entry_timeout is not _TIMEOUT_UNSET:
            return entry_timeout
    if plugin_id and entry_id:
        return resolve_entry_execution_timeout(plugin_id, entry_id, default_timeout)
    return default_timeout


async def create_run(req: RunCreateRequest, *, client_host: Optional[str]) -> RunCreateResponse:
    """Create a run and start executing it.

    With a non-blank ``idempotency_key`` the request is deduplicated against
    runs the store still holds for the same ``(plugin_id, entry_id)``: a retry
    whose first response was lost gets the original ``run_id`` and its current
    status back, and the entry is not executed a second time. A key stops
    matching once its run record is evicted (terminal runs beyond
    ``RUN_STORE_MAX_COMPLETED``). ``args`` are not compared: reusing a key for
    a different call returns the earlier run.
    """
    # Resolve standby wake headroom *before* persisting the run record so
    # caller cancellation during the off-loop check can never leave an
    # unexecuted queued run behind in _run_store.
    wake_headroom: float | None = None
    active_state = _current_state()
    if _uses_patched_cached_hosts_snapshot(active_state):
        hosts_snapshot = active_state.get_plugin_hosts_snapshot_cached(timeout=0.1)
        host_obj = hosts_snapshot.get(req.plugin_id) if isinstance(hosts_snapshot, dict) else None
        is_running_ready = _host_is_running_and_not_freezing(host_obj)
    else:
        is_running_ready = (
            _read_facade().is_plugin_running_and_not_freezing_nowait(req.plugin_id)
            is True
        )
    if not is_running_ready:
        try:
            wake_headroom = await asyncio.to_thread(_resolve_standby_wake_headroom_sync, req.plugin_id)
        except Exception:
            wake_headroom = None

    run_id = str(uuid.uuid4())
    now = float(time.time())
    rec = RunRecord(
        run_id=run_id,
        plugin_id=req.plugin_id,
        entry_id=req.entry_id,
        status="queued",
        created_at=now,
        updated_at=now,
        task_id=req.task_id,
        trace_id=req.trace_id,
        idempotency_key=req.idempotency_key,
        wake_headroom_seconds=wake_headroom,
        cancel_requested=False,
        result_refs=[],
    )
    if _has_idempotency_key(req.idempotency_key):
        stored, created = _run_store.create_or_get_idempotent(rec)
        if not created:
            logger.debug(
                "create_run: idempotency key matched existing run {} (plugin={}, entry={})",
                stored.run_id, stored.plugin_id, stored.entry_id,
            )
            return RunCreateResponse(
                run_id=stored.run_id,
                status=stored.status,
                wake_headroom_seconds=(
                    stored.wake_headroom_seconds if stored.status not in _TERMINAL_STATUSES else None
                ),
            )
    else:
        _run_store.create(rec)
    _emit_runs("add", rec)

    task = asyncio.create_task(
        _execute_run_guarded(
            run_id,
            plugin_id=req.plugin_id,
            entry_id=req.entry_id,
            args=dict(req.args or {}),
            task_id=req.task_id,
            client_host=client_host,
            precomputed_wake_headroom=wake_headroom,
        ),
        name=f"run:{run_id}",
    )
    _active_run_tasks[run_id] = task

    def _on_run_task_done(_t: asyncio.Task, rid: str = run_id) -> None:
        _active_run_tasks.pop(rid, None)
        unbind_run_execution_host(rid)

    task.add_done_callback(_on_run_task_done)
    return RunCreateResponse(
        run_id=run_id,
        status="queued",
        wake_headroom_seconds=wake_headroom,
    )
