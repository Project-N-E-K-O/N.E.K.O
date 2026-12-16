"""Unit tests for the unified ``PluginRuntimeRegistry`` lifecycle state machine (1C2-PR2).

Verifies:
1. Legal and illegal ``PluginLifecycleState`` transitions plus ``expected_generation``
   and ``expected_stop_generation`` concurrency guards.
2. Consolidation of all five state sources and all runtime writers (no raw writes
   to ``state.plugins`` / ``state.plugin_hosts`` / ``state.event_handlers`` that
   bypass ``PluginRuntimeRegistry``).
3. Fork-scrub WeakSet sync, ``SharedWorkerPool`` execution-handle binding,
   ``LazyActivationService`` single-source-of-truth delegation, manual vs. idle
   freeze separation, snapshot-cache spy observability, and lock-free fork cleanup.
"""

from __future__ import annotations

import ast
import copy
import threading
import weakref
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from plugin._types.models import PluginMeta
from plugin.core import host as host_module
from plugin.core import registry as registry_module
from plugin.core.runtime_registry import (
    InvalidLifecycleTransitionError,
    LifecycleGenerationConflictError,
    PluginLifecycleState,
    PluginRuntimeRegistry,
    ScheduledWakeRecord,
)
from plugin.core.state import GlobalState, state as global_state
from plugin.server.application.plugins import lifecycle_service as lifecycle_service_module
from plugin.server.application.plugins.installation_transactions import (
    transaction as transaction_module,
)
from plugin.server.application.runtime.lazy_activation_service import LazyActivationService
from plugin.server.domain.errors import ServerDomainError
from plugin.server.lifecycle import ServerLifecycleService

pytestmark = pytest.mark.plugin_unit

_REPO_ROOT = Path(__file__).resolve().parents[4]

_STRICT_TRANSACTIONAL_WRITER_FILES = (
    "plugin/core/host.py",
    "plugin/core/registry.py",
    "plugin/server/lifecycle.py",
    "plugin/server/application/runtime/lazy_activation_service.py",
    "plugin/server/application/plugins/lifecycle_service.py",
    "plugin/server/application/plugins/registry_service.py",
    "plugin/server/application/plugins/installation_transactions/transaction.py",
    "plugin/server/application/plugin_projects.py",
)


class _WeakHost:
    def __init__(self, plugin_id: str, *, mode: str = "isolated", pool_id: str | None = None) -> None:
        self.plugin_id = plugin_id
        self.isolation_mode = mode
        self.pool_id = pool_id
        self.alive = True
        self.process = SimpleNamespace(pid=4242, is_alive=lambda: self.alive, exitcode=None)

    def is_alive(self) -> bool:
        return self.alive


def _snapshot_global_state():
    return (
        copy.deepcopy(global_state.plugins),
        dict(global_state.plugin_hosts),
        dict(global_state.event_handlers),
        set(global_state.get_frozen_plugins()),
        copy.deepcopy(global_state._snapshot_cache),
        dict(global_state._snapshot_cache_gen),
        copy.deepcopy(global_state.runtime_registry._records),
    )


def _restore_global_state(saved) -> None:
    (
        plugins_backup,
        hosts_backup,
        handlers_backup,
        frozen_backup,
        cache_backup,
        cache_gen_backup,
        records_backup,
    ) = saved
    with global_state.acquire_locks_in_order("plugins", "hosts", "handlers"):
        global_state.plugins.clear()
        global_state.plugins.update(plugins_backup)
        global_state.plugin_hosts.clear()
        global_state.plugin_hosts.update(hosts_backup)
        global_state.event_handlers.clear()
        global_state.event_handlers.update(handlers_backup)
        with global_state.runtime_registry._lifecycle_lock:
            global_state.runtime_registry._records.clear()
            global_state.runtime_registry._records.update(records_backup)
            with global_state._frozen_plugins_lock:
                global_state._frozen_plugins.clear()
                global_state._frozen_plugins.update(frozen_backup)
    with global_state._snapshot_cache_lock:
        global_state._snapshot_cache = cache_backup
        global_state._snapshot_cache_gen = cache_gen_backup


@pytest.fixture
def clean_global_registry():
    saved = _snapshot_global_state()
    global_state.runtime_registry.clear_all(clear_lazy_state=True)
    try:
        yield global_state.runtime_registry
    finally:
        _restore_global_state(saved)


# ── 1. State-machine transitions & generation guards ─────────────────────────


def test_full_legal_lifecycle_transitions_and_generation_cas() -> None:
    reg = PluginRuntimeRegistry()
    host = _WeakHost("demo")

    assert reg.get_lifecycle_state("demo") is PluginLifecycleState.UNLOADED

    rec = reg.register_plugin_meta("demo", {"id": "demo", "name": "Demo"})
    assert rec.state is PluginLifecycleState.REGISTERED
    assert rec.lifecycle_generation == 1
    assert reg.check_state_consistency() == []

    # Move REGISTERED -> STANDBY with matching expected_generation.
    rec = reg.transition(
        "demo",
        PluginLifecycleState.STANDBY,
        expected_generation=rec.lifecycle_generation,
    )
    assert rec.state is PluginLifecycleState.STANDBY
    assert rec.lifecycle_generation == 2

    # Stale expected_generation must be rejected without mutating state.
    with pytest.raises(LifecycleGenerationConflictError):
        reg.transition(
            "demo",
            PluginLifecycleState.STARTING,
            expected_generation=1,
        )
    assert reg.get_lifecycle_state("demo") is PluginLifecycleState.STANDBY

    # STANDBY -> STARTING -> RUNNING
    rec = reg.begin_start("demo", expected_generation=2, expected_stop_generation=0)
    assert rec.state is PluginLifecycleState.STARTING
    attached, count, prev = reg.attach_host("demo", host, clear_manual_stop=True)
    assert attached is True
    assert count == 1
    assert prev is None
    assert reg.get_lifecycle_state("demo") is PluginLifecycleState.RUNNING
    assert reg.check_state_consistency() == []

    # RUNNING -> FREEZING -> RUNNING (abort/veto) -> FREEZING -> FROZEN
    reg.begin_freeze("demo")
    assert reg.get_lifecycle_state("demo") is PluginLifecycleState.FREEZING
    reg.abort_freeze("demo")
    assert reg.get_lifecycle_state("demo") is PluginLifecycleState.RUNNING

    reg.begin_freeze("demo")
    wake = ScheduledWakeRecord(wake_at_epoch=2000.0, wake_at_iso="2026-12-16T00:00:00+00:00")
    popped = reg.commit_freeze("demo", expected_host=host, scheduled_wake=wake)
    assert popped is host
    assert reg.get_lifecycle_state("demo") is PluginLifecycleState.FROZEN
    assert reg.is_plugin_frozen("demo") is False  # Idle freeze must NOT set manual-freeze gate
    assert reg.get_next_wake_at("demo") == wake.wake_at_iso
    assert reg.check_state_consistency() == []

    # FROZEN -> STARTING -> RUNNING -> STOPPING -> STOPPED
    reg.begin_start("demo", expected_stop_generation=0)
    host2 = _WeakHost("demo")
    reg.attach_host("demo", host2, clear_manual_stop=True)
    assert reg.get_lifecycle_state("demo") is PluginLifecycleState.RUNNING

    reg.begin_stop("demo", manual=True)
    assert reg.get_lifecycle_state("demo") is PluginLifecycleState.STOPPING
    assert reg.is_manually_stopped("demo") is True
    assert reg.get_stop_generation("demo") == 1

    popped2 = reg.detach_host("demo", target_state=PluginLifecycleState.STOPPED)
    assert popped2 is host2
    assert reg.get_lifecycle_state("demo") is PluginLifecycleState.STOPPED
    assert reg.check_state_consistency() == []


@pytest.mark.parametrize(
    ("start_state", "illegal_target"),
    [
        (PluginLifecycleState.UNLOADED, PluginLifecycleState.RUNNING),
        (PluginLifecycleState.UNLOADED, PluginLifecycleState.FREEZING),
        (PluginLifecycleState.UNLOADED, PluginLifecycleState.FROZEN),
        (PluginLifecycleState.UNLOADED, PluginLifecycleState.STOPPING),
        (PluginLifecycleState.REGISTERED, PluginLifecycleState.RUNNING),
        (PluginLifecycleState.REGISTERED, PluginLifecycleState.FREEZING),
        (PluginLifecycleState.REGISTERED, PluginLifecycleState.FROZEN),
        (PluginLifecycleState.STANDBY, PluginLifecycleState.RUNNING),
        (PluginLifecycleState.STANDBY, PluginLifecycleState.FREEZING),
        (PluginLifecycleState.STANDBY, PluginLifecycleState.FROZEN),
        (PluginLifecycleState.STOPPED, PluginLifecycleState.RUNNING),
        (PluginLifecycleState.STOPPED, PluginLifecycleState.FREEZING),
        (PluginLifecycleState.STOPPED, PluginLifecycleState.FROZEN),
        (PluginLifecycleState.FROZEN, PluginLifecycleState.RUNNING),
        (PluginLifecycleState.FROZEN, PluginLifecycleState.FREEZING),
        (PluginLifecycleState.STOPPING, PluginLifecycleState.RUNNING),
        (PluginLifecycleState.STOPPING, PluginLifecycleState.STARTING),
        (PluginLifecycleState.STOPPING, PluginLifecycleState.FREEZING),
        (PluginLifecycleState.STOPPING, PluginLifecycleState.FROZEN),
        (PluginLifecycleState.FAILED, PluginLifecycleState.RUNNING),
        (PluginLifecycleState.FAILED, PluginLifecycleState.FREEZING),
        (PluginLifecycleState.FAILED, PluginLifecycleState.FROZEN),
    ],
)
def test_illegal_lifecycle_transitions_raise(
    start_state: PluginLifecycleState,
    illegal_target: PluginLifecycleState,
) -> None:
    reg = PluginRuntimeRegistry()
    # Seed the exact start_state on the record directly for exhaustive matrix testing.
    with reg._lifecycle_lock:
        rec = reg._ensure_record_locked("demo")
        rec.state = start_state

    with pytest.raises(InvalidLifecycleTransitionError):
        reg.transition("demo", illegal_target)
    assert reg.get_lifecycle_state("demo") is start_state


def test_manual_stop_invalidates_stale_stop_generation_auto_wake() -> None:
    """Mutation M2 guard: STOPPED must never be woken by a stale stop_generation."""
    reg = PluginRuntimeRegistry()
    reg.register_plugin_meta("demo", {"id": "demo"})
    reg.transition("demo", PluginLifecycleState.STANDBY)
    reg.schedule_wake("demo", 1000.0, "2026-12-16T00:00:00+00:00", reason="alarm")
    stale_gen = reg.get_stop_generation("demo")
    assert stale_gen == 0

    # Manual stop bumps stop_generation and clears pending alarm.
    stopped_rec = reg.begin_stop("demo", manual=True)
    assert stopped_rec.state is PluginLifecycleState.STOPPED
    assert stopped_rec.manually_stopped is True
    assert stopped_rec.stop_generation == 1
    assert reg.get_next_wake_at("demo") is None

    # Auto-wake with stale stop_generation MUST fail.
    with pytest.raises(LifecycleGenerationConflictError):
        reg.begin_start("demo", expected_stop_generation=stale_gen)
    with pytest.raises(LifecycleGenerationConflictError):
        reg.transition(
            "demo",
            PluginLifecycleState.STARTING,
            expected_stop_generation=stale_gen,
        )
    # Even passing the bumped stop_generation while manually_stopped=True MUST fail.
    with pytest.raises(LifecycleGenerationConflictError):
        reg.begin_start("demo", expected_stop_generation=1)
    assert reg.get_lifecycle_state("demo") is PluginLifecycleState.STOPPED

    # Explicit manual start (no expected_stop_generation) IS permitted and clears manual stop on attach.
    reg.begin_start("demo")
    assert reg.get_lifecycle_state("demo") is PluginLifecycleState.STARTING
    host = _WeakHost("demo")
    reg.attach_host("demo", host, clear_manual_stop=True)
    assert reg.get_lifecycle_state("demo") is PluginLifecycleState.RUNNING
    assert reg.is_manually_stopped("demo") is False


@pytest.mark.asyncio
async def test_lazy_activation_and_lifecycle_service_reject_stale_stop_generation(
    clean_global_registry: PluginRuntimeRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """End-to-end M2 guard through LazyActivationService and PluginLifecycleService."""
    lazy = LazyActivationService()
    monkeypatch.setattr(
        "plugin.server.application.runtime.lazy_activation_service.get_lazy_activation_service",
        lambda: lazy,
    )
    clean_global_registry.register_plugin_meta(
        "wake_race",
        {
            "id": "wake_race",
            "name": "Wake Race",
            "type": "plugin",
            "runtime_enabled": True,
            "runtime_auto_start": True,
            "runtime_activation": "on_demand",
            "entries_preview": [{"id": "ping", "input_schema": {"type": "object", "properties": {}}}],
        },
        target_state=PluginLifecycleState.STANDBY,
    )
    stale_gen = lazy.get_stop_generation("wake_race")
    assert stale_gen == 0

    # User manually stops the plugin while an auto-wake holds stale_gen.
    clean_global_registry.begin_stop("wake_race", manual=True)
    assert lazy.is_manually_stopped("wake_race") is True
    assert lazy.get_stop_generation("wake_race") == 1
    assert clean_global_registry.get_lifecycle_state("wake_race") is PluginLifecycleState.STOPPED

    with pytest.raises(ServerDomainError) as exc_lazy:
        await lazy.ensure_awake("wake_race", expected_stop_generation=stale_gen)
    assert exc_lazy.value.code == "PLUGIN_STOPPED"
    assert exc_lazy.value.status_code == 409

    with pytest.raises(ServerDomainError) as exc_lc:
        await lifecycle_service_module.PluginLifecycleService().start_standby_plugin(
            "wake_race",
            expected_stop_generation=stale_gen,
        )
    assert exc_lc.value.code == "PLUGIN_STOPPED"
    assert exc_lc.value.status_code == 409
    assert clean_global_registry.get_lifecycle_state("wake_race") is PluginLifecycleState.STOPPED


# ── 2. Consolidation of all writers & M1 consistency guard ───────────────────


def test_registry_register_plugin_and_writers_keep_state_machine_consistent(
    clean_global_registry: PluginRuntimeRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Mutation M1 guard: bypassing PluginRuntimeRegistry in registry.py turns consistency red."""
    monkeypatch.setattr(registry_module, "notify_plugin_status_available", lambda: None)
    monkeypatch.setattr(lifecycle_service_module, "notify_plugin_status_available", lambda: None)

    resolved = registry_module.register_plugin(
        PluginMeta(id="m1_demo", name="M1 Demo", type="plugin", version="1.0.0")
    )
    assert resolved == "m1_demo"
    assert clean_global_registry.get_lifecycle_state("m1_demo") is PluginLifecycleState.REGISTERED
    assert clean_global_registry.check_state_consistency() == []

    # Attach host via lifecycle_service helper -> RUNNING.
    host = _WeakHost("m1_demo")
    count = lifecycle_service_module._register_or_replace_host_sync("m1_demo", host)
    assert count == 1
    assert clean_global_registry.get_lifecycle_state("m1_demo") is PluginLifecycleState.RUNNING
    assert clean_global_registry.check_state_consistency() == []

    # Metadata refresh while RUNNING must preserve RUNNING state.
    refreshed_rec = clean_global_registry.register_plugin_meta(
        "m1_demo",
        {"id": "m1_demo", "name": "M1 Demo Refreshed", "type": "plugin", "version": "1.0.1"},
    )
    assert refreshed_rec.state is PluginLifecycleState.RUNNING
    assert clean_global_registry.get_lifecycle_state("m1_demo") is PluginLifecycleState.RUNNING
    assert clean_global_registry.check_state_consistency() == []

    # ID migration moves host, handlers, and lifecycle record atomically.
    registry_module._migrate_plugin_id("m1_demo", "m1_demo_renamed", None, registry_module.logger)
    assert "m1_demo_renamed" in global_state.plugin_hosts
    assert clean_global_registry.get_lifecycle_state("m1_demo_renamed") is PluginLifecycleState.RUNNING
    assert clean_global_registry.get_lifecycle_state("m1_demo") is PluginLifecycleState.UNLOADED

    # Transaction uninstall removes host + handlers + meta atomically -> UNLOADED.
    transaction_module._default_remove_runtime_metadata("m1_demo")
    transaction_module._default_remove_runtime_metadata("m1_demo_renamed")
    assert "m1_demo" not in global_state.plugins
    assert "m1_demo_renamed" not in global_state.plugin_hosts
    assert clean_global_registry.get_lifecycle_state("m1_demo_renamed") is PluginLifecycleState.UNLOADED
    assert clean_global_registry.check_state_consistency() == []

    # ServerLifecycleService._clear_runtime_state clears everything consistently.
    registry_module.register_plugin(
        PluginMeta(id="m1_clear", name="M1 Clear", type="plugin", version="1.0.0")
    )
    lifecycle_service_module._register_or_replace_host_sync("m1_clear", _WeakHost("m1_clear"))
    assert clean_global_registry.check_state_consistency() == []
    ServerLifecycleService._clear_runtime_state()
    assert global_state.plugins == {}
    assert global_state.plugin_hosts == {}
    assert clean_global_registry.get_lifecycle_state("m1_clear") is PluginLifecycleState.UNLOADED
    assert clean_global_registry.check_state_consistency() == []


def test_consistency_check_catches_raw_bypass_write() -> None:
    """Verify ``check_state_consistency`` flags direct raw writes bypassing the registry."""
    reg = PluginRuntimeRegistry()
    # Simulate a rogue caller writing directly into state.plugins.
    reg.plugins["rogue_meta"] = {"id": "rogue_meta"}
    violations = reg.check_state_consistency()
    assert any("rogue_meta" in msg for msg in violations)

    reg.plugins.clear()
    reg.plugin_hosts["rogue_host"] = _WeakHost("rogue_host")
    violations_host = reg.check_state_consistency()
    assert any("rogue_host" in msg for msg in violations_host)


def test_no_raw_state_table_writes_in_migrated_writers() -> None:
    """AST guardrail: none of the migrated production writers may mutate state tables raw."""
    mutating_methods = {"pop", "clear", "update", "setdefault", "popitem"}
    table_attrs = {"plugins", "plugin_hosts", "event_handlers"}
    violations: list[str] = []

    def _is_state_table_attr(node: ast.AST) -> bool:
        return (
            isinstance(node, ast.Attribute)
            and node.attr in table_attrs
            and isinstance(node.value, ast.Name)
            and node.value.id == "state"
        )

    for rel in _STRICT_TRANSACTIONAL_WRITER_FILES:
        path = _REPO_ROOT / rel
        tree = ast.parse(path.read_bytes(), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, (ast.Assign, ast.AugAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                for target in targets:
                    if isinstance(target, ast.Subscript) and _is_state_table_attr(target.value):
                        violations.append(f"{rel}:{node.lineno} direct subscript write")
            elif isinstance(node, ast.Delete):
                for target in node.targets:
                    if isinstance(target, ast.Subscript) and _is_state_table_attr(target.value):
                        violations.append(f"{rel}:{node.lineno} direct del subscript")
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if node.func.attr in mutating_methods and _is_state_table_attr(node.func.value):
                    violations.append(f"{rel}:{node.lineno} direct .{node.func.attr}() call")

    assert violations == [], f"Found raw state table writes bypassing PluginRuntimeRegistry: {violations}"


# ── 3. State sources #3, #4, #5 + snapshot spy + lock-free fork scrub ────────


def test_attach_detach_and_clear_all_drive_fork_scrub_weakset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hosts_ws: weakref.WeakSet[Any] = weakref.WeakSet()
    monkeypatch.setattr(host_module, "_PLUGIN_HOSTS", hosts_ws)

    reg = PluginRuntimeRegistry()
    h1 = _WeakHost("p1")
    h2 = _WeakHost("p2")

    reg.attach_host("p1", h1)
    assert h1 in hosts_ws

    reg.detach_host("p1")
    assert h1 not in hosts_ws

    reg.attach_host("p2", h2)
    assert h2 in hosts_ws
    reg.clear_all()
    assert h2 not in hosts_ws

    # Non-weakrefable test sentinels must not raise TypeError.
    sentinel = object()
    attached, _count, _prev = reg.attach_host("sentinel_plugin", sentinel)
    assert attached is True
    assert reg.detach_host("sentinel_plugin") is sentinel


def test_shared_worker_bind_execution_handle_and_mode_isolation() -> None:
    reg = PluginRuntimeRegistry()
    shared_h = _WeakHost("shared_p", mode="shared", pool_id="pool_alpha")
    stale_h = _WeakHost("shared_p", mode="shared", pool_id="pool_old")

    rec = reg.bind_execution_handle("shared_p", shared_h, mode="shared", pool_id="pool_alpha")
    assert rec.execution_handle is shared_h
    assert rec.execution_mode == "shared"
    assert rec.pool_id == "pool_alpha"
    assert rec.state is PluginLifecycleState.STARTING

    # Mismatched expected_handle must be a safe no-op.
    rec_after_stale = reg.bind_execution_handle(
        "shared_p",
        None,
        mode="shared",
        pool_id=None,
        expected_handle=stale_h,
        target_state=PluginLifecycleState.FAILED,
    )
    assert rec_after_stale.execution_handle is shared_h
    assert rec_after_stale.state is PluginLifecycleState.STARTING

    # Matching expected_handle clears binding and applies target_state + error.
    rec_failed = reg.bind_execution_handle(
        "shared_p",
        None,
        mode="shared",
        pool_id=None,
        expected_handle=shared_h,
        target_state=PluginLifecycleState.FAILED,
        error="worker crashed",
    )
    assert rec_failed.execution_handle is None
    assert rec_failed.pool_id is None
    assert rec_failed.state is PluginLifecycleState.FAILED
    assert rec_failed.last_error == "worker crashed"


def test_lazy_activation_service_uses_runtime_registry_as_single_source() -> None:
    reg = PluginRuntimeRegistry()
    svc = LazyActivationService(runtime_registry=reg)

    svc.schedule_wake("p1", 1234.5, "2026-12-16T01:00:00+00:00", reason="timer")
    assert reg.get_next_wake_at("p1") == "2026-12-16T01:00:00+00:00"
    assert "p1" in svc._scheduled_wakes

    svc.record_standby_wake_completed("p1")
    assert svc._wake_counts.get("p1") == 1
    assert reg.get_record("p1").wake_count == 1  # type: ignore[union-attr]
    assert reg.get_next_wake_at("p1") is None

    svc.mark_manually_stopped("p1")
    assert reg.is_manually_stopped("p1") is True
    assert reg.get_stop_generation("p1") == 1
    assert "p1" in svc._manually_stopped
    assert svc._stop_generations["p1"] == 1

    svc.clear_manually_stopped("p1")
    assert reg.is_manually_stopped("p1") is False
    assert "p1" not in svc._manually_stopped

    svc.reset_for_tests()
    assert svc._wake_counts == {}
    assert svc._stop_generations == {}


def test_manual_freeze_blocks_begin_start_until_restore_state() -> None:
    reg = PluginRuntimeRegistry()
    reg.register_plugin_meta("frozen_p", {"id": "frozen_p"})
    reg.mark_plugin_frozen("frozen_p")

    assert reg.is_plugin_frozen("frozen_p") is True
    assert reg.get_lifecycle_state("frozen_p") is PluginLifecycleState.FROZEN
    assert reg.check_state_consistency() == []

    with pytest.raises(InvalidLifecycleTransitionError):
        reg.begin_start("frozen_p", allow_from_frozen=False)

    rec = reg.begin_start("frozen_p", allow_from_frozen=True)
    assert rec.state is PluginLifecycleState.STARTING

    # Attaching a live host clears manual-freeze marker so RUNNING stays consistent.
    reg.attach_host("frozen_p", _WeakHost("frozen_p"))
    assert reg.is_plugin_frozen("frozen_p") is False
    assert reg.get_lifecycle_state("frozen_p") is PluginLifecycleState.RUNNING
    assert reg.check_state_consistency() == []


def test_commit_freeze_mismatched_host_and_begin_stop_stale_gen_do_not_mutate() -> None:
    reg = PluginRuntimeRegistry()
    live_host = _WeakHost("p")
    stale_host = _WeakHost("p")
    reg.register_plugin_meta("p", {"id": "p"})
    reg.attach_host("p", live_host)
    reg.begin_freeze("p")

    wake = ScheduledWakeRecord(wake_at_epoch=3000.0, wake_at_iso="2026-12-16T02:00:00+00:00")
    popped = reg.commit_freeze("p", expected_host=stale_host, scheduled_wake=wake)
    assert popped is None
    assert reg.get_lifecycle_state("p") is PluginLifecycleState.FREEZING
    assert reg.get_next_wake_at("p") is None
    assert reg.get_idle_freeze_counts_snapshot() == {}

    # begin_stop with stale expected_generation must not mutate UNLOADED state.
    reg2 = PluginRuntimeRegistry()
    with pytest.raises(LifecycleGenerationConflictError):
        reg2.begin_stop("fresh", manual=True, expected_generation=99, has_active_host=True)
    assert reg2.get_lifecycle_state("fresh") is PluginLifecycleState.UNLOADED
    assert reg2.is_manually_stopped("fresh") is False


def test_transactional_methods_hit_facade_invalidate_snapshot_cache_spy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gs = GlobalState()
    calls: list[str | None] = []
    orig = gs.invalidate_snapshot_cache

    def _spy(cache_type: str | None = None) -> None:
        calls.append(cache_type)
        orig(cache_type)

    monkeypatch.setattr(gs, "invalidate_snapshot_cache", _spy)
    reg = gs.runtime_registry

    reg.register_plugin_meta("spy_p", {"id": "spy_p"})
    assert calls == ["plugins"]

    host = _WeakHost("spy_p")
    reg.attach_host("spy_p", host)
    assert calls == ["plugins", "hosts"]

    reg.detach_host("spy_p")
    assert calls == ["plugins", "hosts", "hosts"]

    reg.unregister_plugin("spy_p")
    assert calls == ["plugins", "hosts", "hosts", "plugins"]

    reg.clear_all()
    assert calls[-1] is None


def test_clear_inherited_host_references_scrubs_records_without_locks() -> None:
    class _ForbiddenLock:
        def acquire(self, *args: object, **kwargs: object) -> bool:
            raise AssertionError("must not acquire inherited lock after fork")

        def release(self) -> None:
            raise AssertionError("must not release inherited lock after fork")

        def __enter__(self) -> "_ForbiddenLock":
            raise AssertionError("must not enter inherited lock after fork")

        def __exit__(self, *args: object) -> None:
            return None

    reg = PluginRuntimeRegistry()
    host = _WeakHost("fork_p")
    reg.register_plugin_meta("fork_p", {"id": "fork_p"})
    reg.attach_host("fork_p", host)
    reg.set_wake_inflight("fork_p", (object(), object(), 0))

    forbidden = _ForbiddenLock()
    reg._lifecycle_lock = forbidden  # type: ignore[assignment]
    reg.clear_inherited_host_references()

    assert reg.plugin_hosts == {}
    assert reg._lifecycle_lock is not forbidden
    assert reg._lifecycle_lock.acquire(blocking=False)
    reg._lifecycle_lock.release()
    rec = reg.get_record("fork_p")
    assert rec is not None
    assert rec.execution_handle is None
    assert rec.wake_inflight is None
    assert rec.state is PluginLifecycleState.REGISTERED


def test_abort_stop_reverts_stopping_to_running_and_restores_manual_stop() -> None:
    reg = PluginRuntimeRegistry()
    host = _WeakHost("stubborn_p")
    reg.register_plugin_meta("stubborn_p", {"id": "stubborn_p"})
    reg.attach_host("stubborn_p", host)

    reg.begin_stop("stubborn_p", manual=True, has_active_host=True)
    assert reg.get_lifecycle_state("stubborn_p") is PluginLifecycleState.STOPPING
    assert reg.is_manually_stopped("stubborn_p") is True

    reverted = reg.abort_stop("stubborn_p", restore_manual_stop=False)
    assert reverted.state is PluginLifecycleState.RUNNING
    assert reverted.manually_stopped is False
    assert reg.check_state_consistency() == []


def test_concurrent_readers_and_transactional_writers_respect_lock_order() -> None:
    reg = PluginRuntimeRegistry()
    errors: list[BaseException] = []
    stop_event = threading.Event()

    def _reader() -> None:
        try:
            while not stop_event.is_set():
                reg.get_plugins_snapshot_cached(timeout=1.0)
                reg.get_plugin_hosts_snapshot_cached(timeout=1.0)
                reg.check_state_consistency()
        except BaseException as exc:
            errors.append(exc)

    reader = threading.Thread(target=_reader, daemon=True)
    reader.start()
    try:
        for i in range(25):
            pid = f"conc_{i}"
            host = _WeakHost(pid)
            reg.register_plugin_meta(pid, {"id": pid})
            reg.begin_start(pid)
            reg.attach_host(pid, host)
            reg.begin_stop(pid, manual=True)
            reg.detach_host(pid, target_state=PluginLifecycleState.STOPPED)
            reg.unregister_plugin(pid)
    finally:
        stop_event.set()
        reader.join(timeout=5.0)

    assert errors == []
    assert reg.check_state_consistency() == []
