"""Tests for ``PluginHostReadFacade``, cross-thread safety, and agent_server decoupling.

Covers the ``1C2-PR3`` contracts:
1. ``PluginSummaryView`` is frozen and deeply immutable (scalars only, no leaked
   mutable ``meta`` dicts or live ``PluginHost`` handles).
2. ``get_plugin_display_name_nowait`` and ``app.agent_server.plugin_host`` NEVER
   block on ``acquire_plugins_read_lock()`` when the cache is cold or write-locked.
3. ``get_alive_plugins_and_revision_nowait`` evaluates ``host.is_alive()`` inside
   the facade, excludes unavailable plugins, and raises ``RuntimeError`` without
   blocking when snapshots are contended on a cold cache.
4. ``PluginSummaryView.lifecycle_state`` works both with explicit
   ``lifecycle_state`` fields (post-``1C2-PR2``) and deterministic fallback from
   load/source metadata, host liveness/exitcode, and frozen state (pre-``1C2-PR2``),
   without importing ``PluginLifecycleState``.
5. ``subscribe_lifecycle_changes`` late-binds through
   ``plugin.core.state.state.bus_change_hub.subscribe`` so monkeypatches remain
   effective, and ``BusChangeHub.emit`` delivers deeply-isolated payload copies
   outside all locks.
6. ``record_user_context_event`` isolates cross-thread user-context payloads and
   ``app/agent_server/`` has zero direct imports of ``plugin.core.state``.
7. ``plugin/runs/manager.py`` does not block the event loop on ``plugin_hosts``
   RWLocks during ``create_run`` or ``_propagate_cancel_to_plugin``.
"""

from __future__ import annotations

import ast
import asyncio
from dataclasses import FrozenInstanceError, asdict
from enum import Enum
import importlib
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest

from plugin.core.bus_store import BusChangeHub, isolate_bus_payload
from plugin.core.read_facade import (
    PluginHostReadFacade,
    PluginSummaryView,
    get_plugin_host_read_facade,
)
from plugin.core.state import GlobalState
from tests.process_isolation import child_process_env

pytestmark = pytest.mark.plugin_unit

state_module = importlib.import_module("plugin.core.state")

_REPO_ROOT = Path(__file__).resolve().parents[4]
_PLUGIN_CORE_DIR = _REPO_ROOT / "plugin" / "core"
_AGENT_SERVER_DIR = _REPO_ROOT / "app" / "agent_server"


class _FakeHost:
    def __init__(
        self,
        *,
        alive: bool = True,
        freezing: bool = False,
        exitcode: int | None = None,
        lifecycle_state: Any = None,
        raise_on_is_alive: bool = False,
    ) -> None:
        self._alive = alive
        self.is_freezing = freezing
        self.process = SimpleNamespace(exitcode=exitcode)
        if lifecycle_state is not None:
            self.lifecycle_state = lifecycle_state
        self._raise_on_is_alive = raise_on_is_alive
        self.cancelled_runs: list[str] = []

    def is_alive(self) -> bool:
        if self._raise_on_is_alive:
            raise RuntimeError("host probe failed")
        return self._alive

    async def cancel_run(self, run_id: str) -> None:
        self.cancelled_runs.append(run_id)


def _hold_write_lock(rwlock: Any) -> tuple[threading.Thread, threading.Event]:
    acquired = threading.Event()
    release = threading.Event()

    def _worker() -> None:
        assert rwlock.acquire_write(timeout=2.0)
        try:
            acquired.set()
            release.wait(timeout=5.0)
        finally:
            rwlock.release_write()

    thread = threading.Thread(target=_worker, daemon=True)
    thread.start()
    assert acquired.wait(timeout=2.0), "writer thread failed to acquire write lock"
    return thread, release


def _hold_mutex(lock: threading.Lock) -> tuple[threading.Thread, threading.Event]:
    acquired = threading.Event()
    release = threading.Event()

    def _worker() -> None:
        assert lock.acquire(timeout=2.0)
        try:
            acquired.set()
            release.wait(timeout=5.0)
        finally:
            lock.release()

    thread = threading.Thread(target=_worker, daemon=True)
    thread.start()
    assert acquired.wait(timeout=2.0), "worker failed to acquire mutex"
    return thread, release


def test_plugin_summary_view_is_frozen_scalar_and_isolated_from_source_mutation() -> None:
    gs = GlobalState()
    meta: Dict[str, Any] = {
        "id": "weather",
        "name": "Weather Plugin",
        "runtime_load_state": "loaded",
        "runtime_source_missing": False,
        "extra": {"mutable": [1, 2]},
    }
    gs.plugins["weather"] = meta
    gs.plugin_hosts["weather"] = _FakeHost(alive=True)

    facade = PluginHostReadFacade(gs)
    view = facade.get_plugin_summary_nowait("weather")
    assert isinstance(view, PluginSummaryView)
    assert view == PluginSummaryView(
        plugin_id="weather",
        name="Weather Plugin",
        lifecycle_state="running",
        runtime_load_state="loaded",
        runtime_source_missing=False,
        is_alive=True,
    )

    # Frozen dataclass rejects field mutation, deletion, and arbitrary attribute injection.
    with pytest.raises(FrozenInstanceError):
        view.name = "Tampered"  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        view.is_alive = False  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        del view.name  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        view.injected = "nope"  # type: ignore[attr-defined]

    # Hashable and pure JSON-serializable scalar fields only.
    assert hash(view) == hash(view)
    serialized = asdict(view)
    assert json.loads(json.dumps(serialized)) == serialized
    assert all(isinstance(v, (str, bool)) for v in serialized.values())

    # Mutating underlying state metadata after read does not alter returned view.
    meta["name"] = "Mutated After Read"
    meta["runtime_source_missing"] = True
    assert view.name == "Weather Plugin"
    assert view.runtime_source_missing is False


def test_get_plugin_display_name_nowait_never_blocks_under_write_lock_contention() -> None:
    gs = GlobalState()
    gs.plugins["demo"] = {"id": "demo", "name": "Demo Display Name"}
    facade = PluginHostReadFacade(gs)

    # Cold cache + active write lock MUST return None immediately (zero blocking).
    thread, release = _hold_write_lock(gs._plugins_rwlock)
    try:
        t0 = time.monotonic()
        result = facade.get_plugin_display_name_nowait("demo")
        elapsed = time.monotonic() - t0
    finally:
        release.set()
        thread.join(timeout=2.0)

    assert result is None
    assert elapsed < 0.2, f"cold-cache contended lookup blocked for {elapsed:.3f}s"

    # Uncontended call succeeds and populates warm cache.
    assert facade.get_plugin_display_name_nowait("demo") == "Demo Display Name"
    assert facade.get_plugin_display_name_nowait("unknown") is None
    assert facade.get_plugin_display_name_nowait("") is None

    # Warm cache + active write lock returns cached display name without blocking.
    thread2, release2 = _hold_write_lock(gs._plugins_rwlock)
    try:
        t0 = time.monotonic()
        warm_result = facade.get_plugin_display_name_nowait("demo")
        warm_elapsed = time.monotonic() - t0
    finally:
        release2.set()
        thread2.join(timeout=2.0)

    assert warm_result == "Demo Display Name"
    assert warm_elapsed < 0.2, f"warm-cache contended lookup blocked for {warm_elapsed:.3f}s"

    # Falls back to meta["id"] when "name" is empty/missing.
    with gs.acquire_plugins_write_lock():
        gs.plugins["id_only"] = {"id": "id_only_fallback", "name": "   "}
    assert facade.get_plugin_display_name_nowait("id_only") == "id_only_fallback"


@pytest.mark.asyncio
async def test_agent_server_plugin_host_fallback_never_blocks_event_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.agent_server import plugin_host
    from utils import internal_http_client

    gs = GlobalState()
    gs.plugins["p_locked"] = {"id": "p_locked", "name": "Locked Plugin"}
    monkeypatch.setattr(state_module, "state", gs)
    monkeypatch.setattr(plugin_host, "_plugin_name_cache", {})
    monkeypatch.setattr(plugin_host, "_plugin_name_cache_time", 0.0)

    class _FailingClient:
        async def get(self, *_args: Any, **_kwargs: Any) -> Any:
            raise ConnectionError("embedded plugin server unreachable")

    monkeypatch.setattr(
        internal_http_client, "get_internal_http_client", lambda: _FailingClient()
    )

    # Cold cache + write lock held: _get_plugin_display_id must fall back to plugin_id immediately.
    thread, release = _hold_write_lock(gs._plugins_rwlock)
    try:
        t0 = time.monotonic()
        friendly = await plugin_host._get_plugin_friendly_name("p_locked")
        display_id = await plugin_host._get_plugin_display_id("p_locked")
        elapsed = time.monotonic() - t0
    finally:
        release.set()
        thread.join(timeout=2.0)

    assert friendly is None
    assert display_id == "p_locked"
    assert elapsed < 0.2, f"agent_server plugin_host blocked event loop for {elapsed:.3f}s"

    # Once unlocked, HTTP failure still resolves display name via non-blocking facade.
    assert await plugin_host._get_plugin_display_id("p_locked") == "Locked Plugin"


def test_get_alive_plugins_and_revision_nowait_filters_unavailable_and_raises_under_contention(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.agent_server import api_runtime

    gs = GlobalState()
    gs.plugins["alpha"] = {"id": "alpha", "name": "Alpha"}
    gs.plugins["beta"] = {"id": "beta", "name": "Beta", "runtime_source_missing": True}
    gs.plugins["gamma"] = {"id": "gamma", "name": "Gamma", "runtime_load_state": "failed"}
    gs.plugins["delta"] = {"id": "delta", "name": "Delta"}
    gs.plugins["broken"] = {"id": "broken", "name": "Broken"}
    gs.plugin_hosts["alpha"] = _FakeHost(alive=True)
    gs.plugin_hosts["beta"] = _FakeHost(alive=True)
    gs.plugin_hosts["gamma"] = _FakeHost(alive=True)
    gs.plugin_hosts["delta"] = _FakeHost(alive=False)
    gs.plugin_hosts["broken"] = _FakeHost(alive=True, raise_on_is_alive=True)
    gs.plugin_hosts["zeta"] = _FakeHost(alive=True)  # host without plugins meta

    monkeypatch.setattr(state_module, "state", gs)

    # Cold cache + contended hosts write lock -> raises immediately without blocking.
    thread, release = _hold_write_lock(gs._plugin_hosts_rwlock)
    try:
        t0 = time.monotonic()
        with pytest.raises(RuntimeError, match="unavailable without blocking"):
            api_runtime._plugin_list_change_token()
        elapsed = time.monotonic() - t0
    finally:
        release.set()
        thread.join(timeout=2.0)
    assert elapsed < 0.2

    rev, alive = api_runtime._plugin_list_change_token()
    assert isinstance(rev, tuple) and len(rev) == 2
    assert isinstance(alive, tuple)
    assert alive == ("alpha", "zeta")

    # Bumping lifecycle rev and invalidating handlers cache advances the revision tuple.
    gs._bump_bus_rev("lifecycle")
    gs.invalidate_snapshot_cache("handlers")
    rev2, alive2 = api_runtime._plugin_list_change_token()
    assert rev2 == (rev[0] + 1, rev[1] + 1)
    assert alive2 == ("alpha", "zeta")


def test_lifecycle_state_compatibility_with_explicit_and_derived_modes() -> None:
    class _SimulatedLifecycleEnum(str, Enum):
        STANDBY = "standby"
        RUNNING = "running"

    gs = GlobalState()
    gs.plugins["explicit_meta_enum"] = {
        "id": "explicit_meta_enum",
        "name": "Meta Enum",
        "lifecycle_state": _SimulatedLifecycleEnum.STANDBY,
    }
    gs.plugins["explicit_meta_str"] = {
        "id": "explicit_meta_str",
        "name": "Meta Str",
        "lifecycle_state": "STARTING",
    }
    gs.plugins["derived_running"] = {"id": "derived_running", "name": "Live"}
    gs.plugin_hosts["derived_running"] = _FakeHost(alive=True)

    gs.plugins["derived_freezing"] = {"id": "derived_freezing", "name": "Freezing"}
    gs.plugin_hosts["derived_freezing"] = _FakeHost(alive=True, freezing=True)

    gs.plugins["derived_frozen"] = {"id": "derived_frozen", "name": "Frozen"}
    gs.mark_plugin_frozen("derived_frozen")

    gs.plugins["derived_dead_crash"] = {"id": "derived_dead_crash", "name": "Crashed"}
    gs.plugin_hosts["derived_dead_crash"] = _FakeHost(alive=False, exitcode=137)

    gs.plugins["derived_dead_clean"] = {"id": "derived_dead_clean", "name": "CleanExit"}
    gs.plugin_hosts["derived_dead_clean"] = _FakeHost(alive=False, exitcode=0)

    gs.plugins["derived_missing_src"] = {
        "id": "derived_missing_src",
        "name": "Missing",
        "runtime_source_missing": True,
    }
    gs.plugin_hosts["derived_missing_src"] = _FakeHost(alive=True)

    gs.plugins["derived_load_failed"] = {
        "id": "derived_load_failed",
        "name": "LoadFailed",
        "runtime_load_state": "failed",
    }

    gs.plugins["derived_registered_only"] = {"id": "derived_registered_only", "name": "Reg"}

    facade = PluginHostReadFacade(gs)
    summaries = facade.get_plugin_summaries_nowait()
    assert summaries is not None
    assert isinstance(summaries, tuple)
    by_id = {v.plugin_id: v for v in summaries}

    assert by_id["explicit_meta_enum"].lifecycle_state == "standby"
    assert by_id["explicit_meta_str"].lifecycle_state == "starting"
    assert by_id["derived_running"].lifecycle_state == "running"
    assert by_id["derived_running"].is_alive is True
    assert by_id["derived_freezing"].lifecycle_state == "freezing"
    assert by_id["derived_frozen"].lifecycle_state == "frozen"
    assert by_id["derived_dead_crash"].lifecycle_state == "failed"
    assert by_id["derived_dead_clean"].lifecycle_state == "stopped"
    assert by_id["derived_missing_src"].lifecycle_state == "failed"
    assert by_id["derived_missing_src"].runtime_source_missing is True
    assert by_id["derived_load_failed"].lifecycle_state == "failed"
    assert by_id["derived_load_failed"].runtime_load_state == "failed"
    assert by_id["derived_registered_only"].lifecycle_state == "stopped"

    # Optional registry-level non-blocking lifecycle getter (future 1C2-PR2 shape) takes precedence.
    gs.runtime_registry.get_lifecycle_states_snapshot_nowait = lambda: {  # type: ignore[attr-defined]
        "derived_registered_only": _SimulatedLifecycleEnum.RUNNING
    }
    refreshed = facade.get_plugin_summary_nowait("derived_registered_only")
    assert refreshed is not None
    assert refreshed.lifecycle_state == "running"

    # Single-plugin non-blocking lifecycle getter and host.lifecycle_state take precedence.
    gs2 = GlobalState()
    gs2.plugins["p_single"] = {"id": "p_single", "name": "Single"}
    gs2.plugins["p_host_lc"] = {"id": "p_host_lc", "name": "HostLC"}
    gs2.plugin_hosts["p_host_lc"] = _FakeHost(alive=True, lifecycle_state="STOPPING")
    gs2.runtime_registry.get_lifecycle_state_nowait = (  # type: ignore[attr-defined]
        lambda pid: _SimulatedLifecycleEnum.STANDBY if pid == "p_single" else None
    )
    facade2 = PluginHostReadFacade(gs2)
    assert facade2.get_plugin_summary_nowait("p_single").lifecycle_state == "standby"  # type: ignore[union-attr]
    assert facade2.get_plugin_summary_nowait("p_host_lc").lifecycle_state == "stopping"  # type: ignore[union-attr]

    # Contended cold hosts cache returns None for summary (never fabricates partial is_alive=False).
    gs3 = GlobalState()
    gs3.plugins["p_cold"] = {"id": "p_cold", "name": "Cold"}
    gs3.plugin_hosts["p_cold"] = _FakeHost(alive=True)
    facade3 = PluginHostReadFacade(gs3)
    thread, release = _hold_write_lock(gs3._plugin_hosts_rwlock)
    try:
        assert facade3.get_plugin_summary_nowait("p_cold") is None
        assert facade3.get_plugin_summaries_nowait() is None
        assert facade3.is_plugin_running_and_not_freezing_nowait("p_cold") is None
    finally:
        release.set()
        thread.join(timeout=2.0)


def test_get_plugin_summaries_nowait_returns_none_without_blocking_on_contended_frozen_lock() -> None:
    gs = GlobalState()
    gs.plugins["p_frozen"] = {"id": "p_frozen", "name": "Frozen Plugin"}
    gs.mark_plugin_frozen("p_frozen")
    facade = PluginHostReadFacade(gs)

    # Warm primary snapshots first so only _frozen_plugins_lock is contended.
    warm = facade.get_plugin_summaries_nowait()
    assert warm is not None
    warm_by_id = {v.plugin_id: v for v in warm}
    assert warm_by_id["p_frozen"].lifecycle_state == "frozen"

    # Contended _frozen_plugins_lock must return None immediately rather than
    # misreporting a frozen plugin (without host or explicit lifecycle_state) as "stopped".
    t_frozen, rel_frozen = _hold_mutex(gs._frozen_plugins_lock)
    try:
        t0 = time.monotonic()
        summaries_frozen = facade.get_plugin_summaries_nowait()
        single_frozen = facade.get_plugin_summary_nowait("p_frozen")
        elapsed_frozen = time.monotonic() - t0
    finally:
        rel_frozen.set()
        t_frozen.join(timeout=2.0)

    assert summaries_frozen is None
    assert single_frozen is None
    assert elapsed_frozen < 0.2

    # Once the lock is released, the exact frozen state returns immediately.
    after_frozen = facade.get_plugin_summary_nowait("p_frozen")
    assert after_frozen is not None and after_frozen.lifecycle_state == "frozen"


def test_subscribe_lifecycle_changes_late_binds_bus_change_hub_monkeypatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gs = GlobalState()
    monkeypatch.setattr(state_module, "state", gs)

    recorded: list[tuple[str, Any]] = []
    unsubscribed: list[str] = []

    def _patched_subscribe(bus: str, cb: Any) -> Any:
        recorded.append((bus, cb))
        return lambda: unsubscribed.append(bus)

    monkeypatch.setattr(gs.bus_change_hub, "subscribe", _patched_subscribe)

    def _on_change(_op: str, _payload: Dict[str, Any]) -> None:
        return None

    unsub = get_plugin_host_read_facade().subscribe_lifecycle_changes(_on_change)
    assert recorded == [("lifecycle", _on_change)]
    unsub()
    assert unsubscribed == ["lifecycle"]


def test_bus_change_hub_deep_payload_isolation_and_lock_free_dispatch() -> None:
    hub = BusChangeHub()
    original_record: Dict[str, Any] = {
        "lifecycle_id": "lc-1",
        "nested": {"items": [1, 2], "meta": {"ok": True}},
    }
    received_second: list[Dict[str, Any]] = []
    lock_free_observed = False

    def _mutating_subscriber(_op: str, payload: Dict[str, Any]) -> None:
        nonlocal lock_free_observed
        # Lock must NOT be held during callback dispatch.
        acquired = hub._lock.acquire(blocking=False)
        if acquired:
            lock_free_observed = True
            hub._lock.release()
        payload["record"]["nested"]["items"].append(999)
        payload["record"]["nested"]["meta"]["ok"] = False
        payload["tampered"] = True

    def _observer_subscriber(_op: str, payload: Dict[str, Any]) -> None:
        received_second.append(payload)

    unsub1 = hub.subscribe("lifecycle", _mutating_subscriber)
    unsub2 = hub.subscribe("lifecycle", _observer_subscriber)
    try:
        hub.emit("lifecycle", "add", {"record": original_record, "rev": 1})
    finally:
        unsub1()
        unsub2()

    assert lock_free_observed is True
    assert original_record["nested"]["items"] == [1, 2]
    assert original_record["nested"]["meta"]["ok"] is True
    assert len(received_second) == 1
    assert received_second[0]["record"]["nested"]["items"] == [1, 2]
    assert received_second[0]["record"]["nested"]["meta"]["ok"] is True
    assert "tampered" not in received_second[0]

    # Cyclic structures and uncopyable objects never crash isolate_bus_payload.
    cyclic: Dict[str, Any] = {"name": "loop", "lock": threading.Lock()}
    cyclic["self"] = cyclic
    cloned = isolate_bus_payload(cyclic)
    assert cloned is not cyclic
    assert cloned["self"] is cloned
    assert cloned["name"] == "loop"

    # End-to-end GlobalState lifecycle emission isolates internal _lifecycle_store records.
    gs = GlobalState()
    seen_after: list[Dict[str, Any]] = []

    def _corrupt_store_subscriber(_op: str, payload: Dict[str, Any]) -> None:
        payload["record"]["detail"]["nested"].append("mutated")

    def _clean_store_subscriber(_op: str, payload: Dict[str, Any]) -> None:
        seen_after.append(payload)

    unsub_a = gs.bus_change_hub.subscribe("lifecycle", _corrupt_store_subscriber)
    unsub_b = gs.bus_change_hub.subscribe("lifecycle", _clean_store_subscriber)
    try:
        gs.append_lifecycle_record(
            {"lifecycle_id": "lc-store-1", "detail": {"nested": ["ok"]}}
        )
    finally:
        unsub_a()
        unsub_b()

    assert seen_after[0]["record"]["detail"]["nested"] == ["ok"]
    assert gs.list_lifecycle_records()[-1]["detail"]["nested"] == ["ok"]


def test_bus_change_hub_emit_falls_back_to_shallow_copy_when_isolation_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.core import bus_store

    hub = BusChangeHub()
    original: Dict[str, Any] = {"rev": 7, "kind": "reload"}
    received: list[tuple[str, Dict[str, Any]]] = []

    def _boom(_payload: Any) -> Dict[str, Any]:
        raise RecursionError("simulated deep payload")

    monkeypatch.setattr(bus_store, "isolate_bus_payload", _boom)

    def _first(op: str, data: Dict[str, Any]) -> None:
        data["extra"] = "mutated"
        received.append((op, data))

    def _second(op: str, data: Dict[str, Any]) -> None:
        received.append((op, data))

    unsub1 = hub.subscribe("lifecycle", _first)
    unsub2 = hub.subscribe("lifecycle", _second)
    try:
        hub.emit("lifecycle", "add", original)
    finally:
        unsub1()
        unsub2()

    assert len(received) == 2
    assert received[0][0] == "add"
    assert received[1] == ("add", {"rev": 7, "kind": "reload"})
    assert received[1][1] is not original
    assert "extra" not in original
    assert "extra" not in received[1][1]


def test_record_user_context_event_isolates_payload_and_routes_api_runtime(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.agent_server import api_runtime

    gs = GlobalState()
    monkeypatch.setattr(state_module, "state", gs)
    monkeypatch.setattr(api_runtime, "_user_plugins_enabled", lambda: True)

    facade = get_plugin_host_read_facade()
    raw_payload: Dict[str, Any] = {
        "type": "user_message",
        "event_id": "evt-isolate-1",
        "_ts": time.time(),
        "content": "hello",
        "meta": {"tags": ["a"]},
    }
    facade.record_user_context_event("YUI", raw_payload)
    # Mutating caller's dict after boundary call must not alter stored record.
    raw_payload["content"] = "tampered"
    raw_payload["meta"]["tags"].append("b")

    stored = gs.get_user_context("YUI")
    assert len(stored) == 1
    assert stored[0]["content"] == "hello"
    assert stored[0]["meta"]["tags"] == ["a"]

    # Spy PluginHostReadFacade.record_user_context_event to verify api_runtime routes through it.
    routed_calls: list[tuple[str, Dict[str, Any]]] = []
    original_record = PluginHostReadFacade.record_user_context_event

    def _spy_record(self: PluginHostReadFacade, bucket_id: str, payload: Any) -> None:
        routed_calls.append((bucket_id, dict(payload)))
        original_record(self, bucket_id, payload)

    monkeypatch.setattr(PluginHostReadFacade, "record_user_context_event", _spy_record)

    event = {
        "event_type": "conversation_turn_observed",
        "event_id": "evt-route-1",
        "lanlan_name": "Lan",
        "turn_type": "user_message",
        "content": "forwarded utterance",
        "source": "main_logic.core",
        "ts": time.time(),
        "metadata": {"is_voice": False},
    }
    api_runtime._forward_user_context(event)

    assert [bucket for bucket, _ in routed_calls] == ["default", "Lan"]
    assert gs.get_user_context("default")[-1]["event_id"] == "evt-route-1"
    assert gs.get_user_context("Lan")[-1]["event_id"] == "evt-route-1"


@pytest.mark.asyncio
async def test_runs_manager_create_and_cancel_never_block_loop_under_hosts_write_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin._types.models import RunCreateRequest
    from plugin.runs import manager as runs_manager

    gs = GlobalState()
    host = _FakeHost(alive=True)
    gs.plugin_hosts["demo_run"] = host

    monkeypatch.setattr(state_module, "state", gs)
    monkeypatch.setattr(runs_manager, "state", gs)
    monkeypatch.setattr(runs_manager, "_run_store", runs_manager.InMemoryRunStore())
    monkeypatch.setattr(runs_manager, "_export_store", runs_manager.InMemoryExportStore())
    monkeypatch.setattr(runs_manager, "_active_run_tasks", {})
    monkeypatch.setattr(runs_manager, "_emit_runs", lambda *_a, **_k: None)
    monkeypatch.setattr(runs_manager, "_emit_export", lambda *_a, **_k: None)
    monkeypatch.setattr(runs_manager, "_resolve_standby_wake_headroom_sync", lambda _pid: None)

    async def _noop_exec(*_a: Any, **_kw: Any) -> None:
        return None

    monkeypatch.setattr(runs_manager, "_execute_run_guarded", _noop_exec)

    # Hold hosts write lock with a COLD cache; create_run and _propagate_cancel_to_plugin
    # must return immediately without waiting on the RWLock, and deferred cancel must
    # still deliver once the write lock is released.
    thread, release = _hold_write_lock(gs._plugin_hosts_rwlock)
    try:
        t0 = time.monotonic()
        resp = await runs_manager.create_run(
            RunCreateRequest(plugin_id="demo_run", entry_id="ping", args={}),
            client_host="127.0.0.1",
        )
        runs_manager._propagate_cancel_to_plugin("demo_run", resp.run_id)
        elapsed = time.monotonic() - t0
    finally:
        release.set()
        thread.join(timeout=2.0)

    assert elapsed < 0.2, f"runs/manager blocked event loop under hosts write lock ({elapsed:.3f}s)"
    pending = list(runs_manager._pending_cancel_tasks)
    if pending:
        await asyncio.gather(*pending)
    assert host.cancelled_runs == [resp.run_id]

    # When host is running and not freezing, create_run fast-path skips standby headroom lookup.
    standby_calls: list[str] = []
    monkeypatch.setattr(
        runs_manager,
        "_resolve_standby_wake_headroom_sync",
        lambda pid: standby_calls.append(pid) or 42.0,
    )
    resp_fast = await runs_manager.create_run(
        RunCreateRequest(plugin_id="demo_run", entry_id="ping", args={}),
        client_host="127.0.0.1",
    )
    assert resp_fast.wake_headroom_seconds is None
    assert standby_calls == []

    # Stale cached hosts snapshot (missing a newly registered plugin) under write-lock
    # contention must NOT drop CANCEL_RUN: it must schedule off-loop resolution and
    # deliver cancel once the write lock is released.
    gs_stale = GlobalState()
    gs_stale.plugin_hosts["other_plugin"] = _FakeHost(alive=True)
    assert gs_stale.get_plugin_hosts_snapshot_nowait() is not None  # warm stale cache
    newly_started_host = _FakeHost(alive=True)
    with gs_stale.acquire_plugin_hosts_write_lock():
        gs_stale.plugin_hosts["new_plugin"] = newly_started_host
    # Cache now holds stale {"other_plugin": ...} with timestamp=0.0 while new_plugin is live.
    monkeypatch.setattr(state_module, "state", gs_stale)
    monkeypatch.setattr(runs_manager, "state", gs_stale)
    thread_stale, release_stale = _hold_write_lock(gs_stale._plugin_hosts_rwlock)
    try:
        t0 = time.monotonic()
        runs_manager._propagate_cancel_to_plugin("new_plugin", "run-stale-cache-cancel")
        elapsed_stale = time.monotonic() - t0
    finally:
        release_stale.set()
        thread_stale.join(timeout=2.0)

    assert elapsed_stale < 0.2
    pending_stale = list(runs_manager._pending_cancel_tasks)
    if pending_stale:
        await asyncio.gather(*pending_stale)
    assert newly_started_host.cancelled_runs == ["run-stale-cache-cancel"]


def test_runs_manager_emit_runs_isolates_metrics_across_subscribers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.runs import manager as runs_manager

    gs = GlobalState()
    monkeypatch.setattr(runs_manager, "state", gs)
    monkeypatch.setattr(runs_manager, "_publish_bus_record", lambda **_kw: None)

    second_seen: list[Dict[str, Any]] = []

    def _sub1(_op: str, payload: Dict[str, Any]) -> None:
        payload["metrics"]["nested"]["count"] = 999

    def _sub2(_op: str, payload: Dict[str, Any]) -> None:
        second_seen.append(payload)

    u1 = gs.bus_change_hub.subscribe("runs", _sub1)
    u2 = gs.bus_change_hub.subscribe("runs", _sub2)
    try:
        rec = runs_manager.RunRecord(
            run_id="run-metrics-1",
            plugin_id="demo",
            entry_id="work",
            status="running",
            created_at=1.0,
            updated_at=2.0,
            metrics={"nested": {"count": 1}},
        )
        runs_manager._emit_runs("change", rec)
    finally:
        u1()
        u2()

    assert rec.metrics["nested"]["count"] == 1
    assert second_seen[0]["metrics"]["nested"]["count"] == 1


def test_agent_server_has_no_direct_plugin_core_state_imports_or_blocking_read_locks() -> None:
    """AST guard: app/agent_server/ must reach plugin state only via read_facade."""
    violations: List[str] = []
    for path in sorted(_AGENT_SERVER_DIR.glob("*.py")):
        tree = ast.parse(path.read_bytes(), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "plugin.core.state" or alias.name.startswith(
                        "plugin.core.state."
                    ):
                        violations.append(f"{path.name}:{node.lineno}: import {alias.name}")
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                if mod == "plugin.core.state" or mod.startswith("plugin.core.state."):
                    violations.append(f"{path.name}:{node.lineno}: from {mod} import ...")
                elif mod == "plugin.core" and any(a.name == "state" for a in node.names):
                    violations.append(f"{path.name}:{node.lineno}: from plugin.core import state")
            elif isinstance(node, ast.Attribute) and node.attr == "acquire_plugins_read_lock":
                violations.append(
                    f"{path.name}:{node.lineno}: blocking acquire_plugins_read_lock"
                )
    assert violations == [], f"Direct plugin.core.state access found in app/agent_server/: {violations}"


def test_read_facade_has_no_top_level_state_or_lifecycle_enum_imports_and_imports_cleanly(
    tmp_path: Path,
) -> None:
    path = _PLUGIN_CORE_DIR / "read_facade.py"
    tree = ast.parse(path.read_bytes(), filename=str(path))

    # No top-level import of plugin.core.state (avoids circular imports).
    for stmt in tree.body:
        if isinstance(stmt, ast.Import):
            for alias in stmt.names:
                assert not alias.name.startswith("plugin.core.state")
        elif isinstance(stmt, ast.ImportFrom):
            assert not (stmt.module or "").startswith("plugin.core.state")
            assert not (stmt.module == "plugin.core" and any(a.name == "state" for a in stmt.names))

    # Must never hard-depend on PluginLifecycleState (parallel 1C2-PR2 compatibility).
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            assert all(a.name != "PluginLifecycleState" for a in node.names)
        elif isinstance(node, ast.Name):
            assert node.id != "PluginLifecycleState"

    env = child_process_env(tmp_path)
    env["PYTHONPATH"] = os.pathsep.join(
        filter(None, (str(_REPO_ROOT), env.get("PYTHONPATH")))
    )
    script = (
        "import plugin.core.read_facade as rf\n"
        "from plugin.core import state\n"
        "assert rf.get_plugin_host_read_facade()._resolve_state() is state\n"
        "print('ok')\n"
    )
    completed = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(_REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    assert completed.stdout.strip().splitlines()[-1] == "ok"


def test_snapshot_nowait_with_freshness_distinguishes_fresh_empty_from_invalidated_and_cold(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """nowait_with_freshness separates fresh empty snapshots from invalidated/expired/cold contention."""
    fake_now = [0.05]  # Smaller than TTL so timestamp==0.0 must still be treated as invalidated.
    monkeypatch.setattr(state_module, "time", SimpleNamespace(time=lambda: fake_now[0]))

    gs = GlobalState()

    # 1. Cold caches under write-lock contention -> (None, False).
    t_hosts, rel_hosts = _hold_write_lock(gs._plugin_hosts_rwlock)
    t_plugins, rel_plugins = _hold_write_lock(gs._plugins_rwlock)
    try:
        assert gs.get_plugin_hosts_snapshot_nowait_with_freshness() == (None, False)
        assert gs.get_plugins_snapshot_nowait_with_freshness() == (None, False)
    finally:
        rel_hosts.set()
        rel_plugins.set()
        t_hosts.join(timeout=2.0)
        t_plugins.join(timeout=2.0)

    # 2. Uncontended empty tables warm fresh empty caches -> ({}, True).
    assert gs.get_plugin_hosts_snapshot_nowait_with_freshness() == ({}, True)
    assert gs.get_plugins_snapshot_nowait_with_freshness() == ({}, True)

    # 3. Fresh in-TTL empty cache hit even while a writer holds the raw RWLock without invalidating yet.
    t_hosts2, rel_hosts2 = _hold_write_lock(gs._plugin_hosts_rwlock)
    try:
        assert gs.get_plugin_hosts_snapshot_nowait_with_freshness() == ({}, True)
    finally:
        rel_hosts2.set()
        t_hosts2.join(timeout=2.0)

    # 4. Invalidate empty caches (timestamp=0.0) and hold write locks -> ({}, False), NOT ({}, True).
    gs.invalidate_snapshot_cache(None)
    t_hosts3, rel_hosts3 = _hold_write_lock(gs._plugin_hosts_rwlock)
    t_plugins3, rel_plugins3 = _hold_write_lock(gs._plugins_rwlock)
    try:
        assert gs.get_plugin_hosts_snapshot_nowait_with_freshness() == ({}, False)
        assert gs.get_plugins_snapshot_nowait_with_freshness() == ({}, False)
    finally:
        rel_hosts3.set()
        rel_plugins3.set()
        t_hosts3.join(timeout=2.0)
        t_plugins3.join(timeout=2.0)

    # 5. Populate, warm, then invalidate under write lock -> returns (stale_copy, False), then refreshes to True.
    old_host = _FakeHost(alive=True)
    new_host = _FakeHost(alive=True)
    with gs.acquire_plugin_hosts_write_lock():
        gs.plugin_hosts["demo"] = old_host
    assert gs.get_plugin_hosts_snapshot_nowait_with_freshness() == ({"demo": old_host}, True)

    with gs.acquire_plugin_hosts_write_lock():
        gs.plugin_hosts["demo"] = new_host
    # Write lock marked hosts cache invalidated while retaining old_host in cache["data"].
    t_hosts4, rel_hosts4 = _hold_write_lock(gs._plugin_hosts_rwlock)
    try:
        snap, is_fresh = gs.get_plugin_hosts_snapshot_nowait_with_freshness()
        assert is_fresh is False
        assert snap == {"demo": old_host}
    finally:
        rel_hosts4.set()
        t_hosts4.join(timeout=2.0)

    assert gs.get_plugin_hosts_snapshot_nowait_with_freshness() == ({"demo": new_host}, True)


@pytest.mark.asyncio
async def test_propagate_cancel_distinguishes_fresh_empty_from_invalidated_empty_and_stale_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cancel propagation skips thread hop on fresh empty cache, but defers off-loop on invalidated caches."""
    from plugin.runs import manager as runs_manager

    # Subcase 1: Fresh empty cache resolves immediately as (None, True) with zero deferred tasks.
    gs_empty = GlobalState()
    assert gs_empty.get_plugin_hosts_snapshot_nowait_with_freshness() == ({}, True)
    monkeypatch.setattr(state_module, "state", gs_empty)
    monkeypatch.setattr(runs_manager, "state", gs_empty)
    runs_manager._pending_cancel_tasks.clear()

    host, resolved = runs_manager._lookup_host_for_cancel_nowait("absent_plugin", gs_empty)
    assert (host, resolved) == (None, True)
    runs_manager._propagate_cancel_to_plugin("absent_plugin", "run-fresh-empty")
    assert len(runs_manager._pending_cancel_tasks) == 0

    # Subcase 2: Invalidated empty cache under write-lock contention resolves as (None, False)
    # and cancels the newly attached host off-loop once the write lock releases.
    gs_inv_empty = GlobalState()
    assert gs_inv_empty.get_plugin_hosts_snapshot_nowait_with_freshness() == ({}, True)
    new_host = _FakeHost(alive=True)
    with gs_inv_empty.acquire_plugin_hosts_write_lock():
        gs_inv_empty.plugin_hosts["fresh_p"] = new_host
    monkeypatch.setattr(state_module, "state", gs_inv_empty)
    monkeypatch.setattr(runs_manager, "state", gs_inv_empty)
    thread_e, rel_e = _hold_write_lock(gs_inv_empty._plugin_hosts_rwlock)
    try:
        assert runs_manager._lookup_host_for_cancel_nowait("fresh_p", gs_inv_empty) == (None, False)
        runs_manager._propagate_cancel_to_plugin("fresh_p", "run-inv-empty")
        assert len(runs_manager._pending_cancel_tasks) == 1
    finally:
        rel_e.set()
        await asyncio.to_thread(thread_e.join, 2.0)
    pending = list(runs_manager._pending_cancel_tasks)
    if pending:
        await asyncio.gather(*pending)
    assert new_host.cancelled_runs == ["run-inv-empty"]

    # Subcase 3: Invalidated cache holding a superseded old_host under write-lock contention
    # must NOT cancel old_host; it must defer off-loop and cancel replacement_host.
    gs_replaced = GlobalState()
    old_host = _FakeHost(alive=True)
    replacement_host = _FakeHost(alive=True)
    with gs_replaced.acquire_plugin_hosts_write_lock():
        gs_replaced.plugin_hosts["swap_p"] = old_host
    assert gs_replaced.get_plugin_hosts_snapshot_nowait_with_freshness() == ({"swap_p": old_host}, True)
    with gs_replaced.acquire_plugin_hosts_write_lock():
        gs_replaced.plugin_hosts["swap_p"] = replacement_host
    monkeypatch.setattr(state_module, "state", gs_replaced)
    monkeypatch.setattr(runs_manager, "state", gs_replaced)
    thread_r, rel_r = _hold_write_lock(gs_replaced._plugin_hosts_rwlock)
    try:
        assert runs_manager._lookup_host_for_cancel_nowait("swap_p", gs_replaced) == (None, False)
        runs_manager._propagate_cancel_to_plugin("swap_p", "run-replaced-host")
    finally:
        rel_r.set()
        await asyncio.to_thread(thread_r.join, 2.0)
    pending_r = list(runs_manager._pending_cancel_tasks)
    if pending_r:
        await asyncio.gather(*pending_r)
    assert old_host.cancelled_runs == []
    assert replacement_host.cancelled_runs == ["run-replaced-host"]


def test_is_plugin_running_and_not_freezing_nowait_returns_none_on_invalidated_empty_cache() -> None:
    """Invalidated empty hosts cache under write-lock contention returns None so callers fall back off-loop."""
    gs = GlobalState()
    facade = PluginHostReadFacade(gs)
    assert facade.is_plugin_running_and_not_freezing_nowait("demo") is False

    live_host = _FakeHost(alive=True)
    with gs.acquire_plugin_hosts_write_lock():
        gs.plugin_hosts["demo"] = live_host

    thread, release = _hold_write_lock(gs._plugin_hosts_rwlock)
    try:
        assert facade.is_plugin_running_and_not_freezing_nowait("demo") is None
    finally:
        release.set()
        thread.join(timeout=2.0)

    assert facade.is_plugin_running_and_not_freezing_nowait("demo") is True


def test_runs_manager_emit_runs_falls_back_to_shallow_copy_when_isolate_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If isolate_bus_payload raises on rec.metrics, _emit_runs falls back to a shallow copy without dropping events."""
    from plugin.runs import manager as runs_manager

    gs = GlobalState()
    monkeypatch.setattr(runs_manager, "state", gs)
    published: list[Dict[str, Any]] = []
    monkeypatch.setattr(runs_manager, "_publish_bus_record", lambda **kw: published.append(kw["record"]))
    monkeypatch.setattr(
        runs_manager,
        "isolate_bus_payload",
        lambda _payload: (_ for _ in ()).throw(TypeError("uncopyable metric")),
    )

    seen: list[Dict[str, Any]] = []
    unsub = gs.bus_change_hub.subscribe("runs", lambda _op, payload: seen.append(payload))
    try:
        rec = runs_manager.RunRecord(
            run_id="run-metrics-fallback",
            plugin_id="demo",
            entry_id="work",
            status="running",
            created_at=1.0,
            updated_at=2.0,
            metrics={"k": "v"},
        )
        runs_manager._emit_runs("change", rec)
    finally:
        unsub()

    assert len(published) == 1
    assert published[0]["metrics"] == {"k": "v"}
    assert published[0]["metrics"] is not rec.metrics
    assert len(seen) == 1
    assert seen[0]["metrics"] == {"k": "v"}


def test_snapshot_cached_with_freshness_distinguishes_fresh_empty_vs_timeout() -> None:
    """Cached snapshot freshness helpers distinguish confirmed empty tables from lock-timeout fallbacks."""
    gs = GlobalState()
    assert gs.get_plugin_hosts_snapshot_cached_with_freshness(timeout=0.1) == ({}, True)
    assert gs.get_plugins_snapshot_cached_with_freshness(timeout=0.1) == ({}, True)
    assert gs.get_event_handlers_snapshot_cached_with_freshness(timeout=0.1) == ({}, True)

    host = _FakeHost(alive=True)
    with gs.acquire_plugin_hosts_write_lock():
        gs.plugin_hosts["demo"] = host

    # Invalidated cache under write-lock timeout -> ({}, False), NOT confirmed empty.
    thread, release = _hold_write_lock(gs._plugin_hosts_rwlock)
    try:
        assert gs.get_plugin_hosts_snapshot_cached_with_freshness(timeout=0.02) == ({}, False)
    finally:
        release.set()
        thread.join(timeout=2.0)

    # Fresh read after lock release -> ({"demo": host}, True).
    assert gs.get_plugin_hosts_snapshot_cached_with_freshness(timeout=0.5) == ({"demo": host}, True)

    # Expired (non-invalidated) cache under write-lock timeout -> (stale_dict, False).
    gs._snapshot_cache["hosts"]["timestamp"] = 1.0
    thread2, release2 = _hold_write_lock(gs._plugin_hosts_rwlock)
    try:
        snap, is_fresh = gs.get_plugin_hosts_snapshot_cached_with_freshness(timeout=0.02)
        assert snap == {"demo": host}
        assert is_fresh is False
    finally:
        release2.set()
        thread2.join(timeout=2.0)


@pytest.mark.asyncio
async def test_propagate_cancel_retries_after_deferred_timeout_and_stops_on_confirmed_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Deferred cancel retries unresolved lock timeouts and stops immediately on confirmed-missing fresh snapshots."""
    from plugin.runs import manager as runs_manager

    monkeypatch.setattr(runs_manager, "_DEFERRED_CANCEL_LOCK_TIMEOUT", 0.02)
    monkeypatch.setattr(runs_manager, "_DEFERRED_CANCEL_MAX_ATTEMPTS", 8)
    monkeypatch.setattr(runs_manager, "_DEFERRED_CANCEL_RETRY_DELAY", 0.01)

    # Subcase 1: Write lock held past the first deferred attempt timeout with invalidated empty cache.
    gs_retry = GlobalState()
    assert gs_retry.get_plugin_hosts_snapshot_nowait_with_freshness() == ({}, True)
    target_host = _FakeHost(alive=True)
    with gs_retry.acquire_plugin_hosts_write_lock():
        gs_retry.plugin_hosts["slow_p"] = target_host

    loop = asyncio.get_running_loop()
    first_timeout_seen = asyncio.Event()
    retry_calls = 0
    orig_cached_with_freshness = gs_retry.get_plugin_hosts_snapshot_cached_with_freshness

    def _spy_cached_with_freshness(
        *, timeout: float = 0.5, force: bool = False
    ) -> tuple[Dict[str, Any], bool]:
        nonlocal retry_calls
        retry_calls += 1
        snap, fresh = orig_cached_with_freshness(timeout=timeout, force=force)
        if not fresh:
            loop.call_soon_threadsafe(first_timeout_seen.set)
        return snap, fresh

    monkeypatch.setattr(gs_retry, "get_plugin_hosts_snapshot_cached_with_freshness", _spy_cached_with_freshness)
    monkeypatch.setattr(state_module, "state", gs_retry)
    monkeypatch.setattr(runs_manager, "state", gs_retry)
    runs_manager._pending_cancel_tasks.clear()

    thread, release = _hold_write_lock(gs_retry._plugin_hosts_rwlock)
    try:
        runs_manager._propagate_cancel_to_plugin("slow_p", "run-retry-deliver")
        assert len(runs_manager._pending_cancel_tasks) == 1
        # Keep the write lock held until at least one unresolved timeout has been observed.
        async with asyncio.timeout(2.0):
            await first_timeout_seen.wait()
    finally:
        release.set()
        await asyncio.to_thread(thread.join, 2.0)

    pending = list(runs_manager._pending_cancel_tasks)
    if pending:
        await asyncio.gather(*pending)
    assert retry_calls >= 2
    assert target_host.cancelled_runs == ["run-retry-deliver"]

    # Subcase 2: Confirmed missing host (is_fresh=True, {}) stops after 1 attempt without retrying.
    gs_absent = GlobalState()
    calls = 0

    def _fresh_empty(*, timeout: float = 0.5, force: bool = False) -> tuple[Dict[str, Any], bool]:
        nonlocal calls
        calls += 1
        return {}, True

    monkeypatch.setattr(gs_absent, "get_plugin_hosts_snapshot_nowait_with_freshness", lambda: ({}, False))
    monkeypatch.setattr(gs_absent, "get_plugin_hosts_snapshot_cached_with_freshness", _fresh_empty)
    monkeypatch.setattr(state_module, "state", gs_absent)
    monkeypatch.setattr(runs_manager, "state", gs_absent)
    runs_manager._pending_cancel_tasks.clear()

    runs_manager._propagate_cancel_to_plugin("absent_p", "run-confirmed-absent")
    pending_absent = list(runs_manager._pending_cancel_tasks)
    if pending_absent:
        await asyncio.gather(*pending_absent)
    assert calls == 1

    # Subcase 3: Exhausting retries on an invalidated cache exits cleanly without raising.
    monkeypatch.setattr(runs_manager, "_DEFERRED_CANCEL_MAX_ATTEMPTS", 2)
    gs_exhaust = GlobalState()
    with gs_exhaust.acquire_plugin_hosts_write_lock():
        gs_exhaust.plugin_hosts["busy_p"] = _FakeHost(alive=True)
    monkeypatch.setattr(state_module, "state", gs_exhaust)
    monkeypatch.setattr(runs_manager, "state", gs_exhaust)
    runs_manager._pending_cancel_tasks.clear()

    thread_e, release_e = _hold_write_lock(gs_exhaust._plugin_hosts_rwlock)
    try:
        runs_manager._propagate_cancel_to_plugin("busy_p", "run-exhaust-timeout")
        pending_e = list(runs_manager._pending_cancel_tasks)
        if pending_e:
            await asyncio.gather(*pending_e)
    finally:
        release_e.set()
        await asyncio.to_thread(thread_e.join, 2.0)
    assert len(runs_manager._pending_cancel_tasks) == 0

    # Subcase 4: Attempt 0 sees TTL-expired old_host, then cache becomes invalidated ({}, False)
    # for the remaining attempts -> must NOT fall back to the invalidated old_host on exhaustion.
    monkeypatch.setattr(runs_manager, "_DEFERRED_CANCEL_MAX_ATTEMPTS", 3)
    gs_inv_mid = GlobalState()
    old_host_mid = _FakeHost(alive=True)
    mid_calls = 0

    def _expired_then_invalidated(
        *, timeout: float = 0.5, force: bool = False
    ) -> tuple[Dict[str, Any], bool]:
        nonlocal mid_calls
        mid_calls += 1
        if mid_calls == 1:
            return {"mid_p": old_host_mid}, False
        return {}, False

    monkeypatch.setattr(
        gs_inv_mid, "get_plugin_hosts_snapshot_nowait_with_freshness", lambda: ({"mid_p": old_host_mid}, False)
    )
    monkeypatch.setattr(
        gs_inv_mid, "get_plugin_hosts_snapshot_cached_with_freshness", _expired_then_invalidated
    )
    monkeypatch.setattr(state_module, "state", gs_inv_mid)
    monkeypatch.setattr(runs_manager, "state", gs_inv_mid)
    runs_manager._pending_cancel_tasks.clear()

    runs_manager._propagate_cancel_to_plugin("mid_p", "run-mid-invalidated")
    pending_mid = list(runs_manager._pending_cancel_tasks)
    if pending_mid:
        await asyncio.gather(*pending_mid)
    assert mid_calls == 3
    assert old_host_mid.cancelled_runs == []

    # Subcase 5: Non-invalidated TTL-expired cache remains valid across all retries -> falls back
    # to last_stale_host after exhaustion so cancellation is still delivered.
    monkeypatch.setattr(runs_manager, "_DEFERRED_CANCEL_MAX_ATTEMPTS", 2)
    gs_exp_fb = GlobalState()
    live_host_fb = _FakeHost(alive=True)
    with gs_exp_fb.acquire_plugin_hosts_write_lock():
        gs_exp_fb.plugin_hosts["exp_p"] = live_host_fb
    assert gs_exp_fb.get_plugin_hosts_snapshot_cached_with_freshness(timeout=0.5) == (
        {"exp_p": live_host_fb},
        True,
    )
    # Expire the cache TTL without invalidating it (timestamp > 0.0).
    gs_exp_fb._snapshot_cache["hosts"]["timestamp"] = 1.0
    monkeypatch.setattr(state_module, "state", gs_exp_fb)
    monkeypatch.setattr(runs_manager, "state", gs_exp_fb)
    runs_manager._pending_cancel_tasks.clear()

    thread_fb, release_fb = _hold_write_lock(gs_exp_fb._plugin_hosts_rwlock)
    try:
        runs_manager._propagate_cancel_to_plugin("exp_p", "run-expired-fallback")
        pending_fb = list(runs_manager._pending_cancel_tasks)
        if pending_fb:
            await asyncio.gather(*pending_fb)
    finally:
        release_fb.set()
        await asyncio.to_thread(thread_fb.join, 2.0)
    assert live_host_fb.cancelled_runs == ["run-expired-fallback"]
