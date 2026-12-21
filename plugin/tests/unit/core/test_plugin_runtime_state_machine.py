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
import asyncio
import copy
import gc
import threading
import time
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
    with global_state.acquire_locks_in_order("plugins", "hosts", "handlers"):
        plugins_backup = copy.deepcopy(global_state.plugins)
        hosts_backup = dict(global_state.plugin_hosts)
        handlers_backup = dict(global_state.event_handlers)
        with global_state.runtime_registry._lifecycle_lock:
            records_backup = global_state.runtime_registry.list_records()
            with global_state._frozen_plugins_lock:
                frozen_backup = set(global_state._frozen_plugins)
            with global_state._frozen_states_lock:
                frozen_states_backup = dict(global_state._frozen_states)
    with global_state._snapshot_cache_lock:
        cache_backup = {
            cache_type: {
                "data": (
                    copy.deepcopy(entry["data"])
                    if cache_type == "plugins" and entry["data"] is not None
                    else (dict(entry["data"]) if entry["data"] is not None else None)
                ),
                "timestamp": entry["timestamp"],
            }
            for cache_type, entry in global_state._snapshot_cache.items()
        }
        cache_gen_backup = dict(global_state._snapshot_cache_gen)
    return (
        plugins_backup,
        hosts_backup,
        handlers_backup,
        frozen_backup,
        frozen_states_backup,
        cache_backup,
        cache_gen_backup,
        records_backup,
    )


def _restore_global_state(saved) -> None:
    (
        plugins_backup,
        hosts_backup,
        handlers_backup,
        frozen_backup,
        frozen_states_backup,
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
            with global_state._frozen_states_lock:
                global_state._frozen_states.clear()
                global_state._frozen_states.update(frozen_states_backup)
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

    # ID migration moves host & handlers atomically while preserving old_id's
    # record because old_id remains present in state.plugins (ID-collision rename).
    registry_module._migrate_plugin_id("m1_demo", "m1_demo_renamed", None, registry_module.logger)
    assert "m1_demo_renamed" in global_state.plugin_hosts
    assert clean_global_registry.get_lifecycle_state("m1_demo_renamed") is PluginLifecycleState.RUNNING
    assert clean_global_registry.get_lifecycle_state("m1_demo") is PluginLifecycleState.REGISTERED
    assert clean_global_registry.check_state_consistency() == []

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


_STATE_TABLE_ATTRS = frozenset({"plugins", "plugin_hosts", "event_handlers"})
_STATE_TABLE_MUTATING_METHODS = frozenset({
    "pop",
    "clear",
    "update",
    "setdefault",
    "popitem",
    "__setitem__",
    "__delitem__",
    "__ior__",
})


def _is_state_table_attr(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Attribute)
        and node.attr in _STATE_TABLE_ATTRS
        and isinstance(node.value, ast.Name)
        and node.value.id == "state"
    )


def _iter_assignment_targets(target: ast.AST) -> list[ast.AST]:
    if isinstance(target, (ast.Tuple, ast.List)):
        flattened: list[ast.AST] = []
        for elt in target.elts:
            flattened.extend(_iter_assignment_targets(elt))
        return flattened
    if isinstance(target, ast.Starred):
        return _iter_assignment_targets(target.value)
    return [target]


def _find_raw_state_table_writes(source: bytes | str, rel: str) -> list[str]:
    """Return AST violations for raw writes or rebinds to state.{plugins,plugin_hosts,event_handlers}."""
    tree = ast.parse(source, filename=rel)
    violations: list[str] = []

    def _check_target(target: ast.AST, lineno: int, kind: str) -> None:
        for leaf in _iter_assignment_targets(target):
            if _is_state_table_attr(leaf):
                violations.append(f"{rel}:{lineno} direct {kind} attribute rebind")
            elif isinstance(leaf, ast.Subscript) and _is_state_table_attr(leaf.value):
                violations.append(f"{rel}:{lineno} direct {kind} subscript write")

    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                _check_target(target, node.lineno, "assign")
        elif isinstance(node, ast.AugAssign):
            _check_target(node.target, node.lineno, "augassign")
        elif isinstance(node, ast.AnnAssign):
            if node.value is not None:
                _check_target(node.target, node.lineno, "annassign")
        elif isinstance(node, ast.Delete):
            for target in node.targets:
                _check_target(target, node.lineno, "del")
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Attribute):
                if node.func.attr in _STATE_TABLE_MUTATING_METHODS and _is_state_table_attr(
                    node.func.value
                ):
                    violations.append(f"{rel}:{node.lineno} direct .{node.func.attr}() call")
            elif isinstance(node.func, ast.Name) and node.func.id in {"setattr", "delattr"}:
                if (
                    len(node.args) >= 2
                    and isinstance(node.args[0], ast.Name)
                    and node.args[0].id == "state"
                    and isinstance(node.args[1], ast.Constant)
                    and isinstance(node.args[1].value, str)
                    and node.args[1].value in _STATE_TABLE_ATTRS
                ):
                    violations.append(f"{rel}:{node.lineno} direct {node.func.id}() write")
    return violations


def test_no_raw_state_table_writes_in_migrated_writers() -> None:
    """AST guardrail: none of the migrated production writers may mutate state tables raw."""
    violations: list[str] = []
    for rel in _STRICT_TRANSACTIONAL_WRITER_FILES:
        path = _REPO_ROOT / rel
        violations.extend(_find_raw_state_table_writes(path.read_bytes(), rel))

    assert violations == [], f"Found raw state table writes bypassing PluginRuntimeRegistry: {violations}"


def test_raw_state_table_write_ast_guard_catches_annassign_and_attribute_rebinds() -> None:
    """Negative and positive cases for the AST guardrail protecting GlobalState tables."""
    forbidden_snippets = [
        'state.plugins["p"] = {}',
        'state.plugin_hosts["p"]: object = host',
        "state.plugin_hosts: dict[str, object] = {}",
        "state.plugin_hosts = {}",
        "state.plugins, other = {}, 1",
        "state.event_handlers |= {}",
        "del state.plugin_hosts",
        'del state.plugins["p"]',
        "state.plugins.clear()",
        'state.plugin_hosts.pop("p", None)',
        'setattr(state, "plugin_hosts", {})',
        'delattr(state, "plugins")',
    ]
    for snippet in forbidden_snippets:
        hits = _find_raw_state_table_writes(snippet, "<negative>")
        assert hits, f"AST guardrail failed to catch forbidden write: {snippet}"

    allowed_source = "\n".join(
        [
            'meta = state.plugins.get("p")',
            'host = state.plugin_hosts["p"]',
            "keys = list(state.event_handlers.keys())",
            'present = "p" in state.plugins',
            "snap = dict(state.plugin_hosts)",
            "state.plugin_hosts: dict[str, object]",
            "other.plugin_hosts = {}",
        ]
    )
    assert _find_raw_state_table_writes(allowed_source, "<positive>") == []


# ── 3. State sources #3, #4, #5 + snapshot spy + lock-free fork scrub ────────


def test_attach_detach_and_clear_all_keep_hosts_tracked_until_shutdown_or_gc(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Detaching a host before shutdown must keep it in _PLUGIN_HOSTS for fork credential scrubbing."""
    isolated_lock = threading.RLock()
    hosts_ws: weakref.WeakSet[Any] = host_module._ThreadSafeWeakSet(isolated_lock)
    monkeypatch.setattr(host_module, "_PLUGIN_HOSTS_LOCK", isolated_lock)
    monkeypatch.setattr(host_module, "_PLUGIN_HOSTS", hosts_ws)
    monkeypatch.setattr(host_module, "_FORKING_HOST", threading.local())

    class _CredentialHost(_WeakHost):
        def __init__(self, plugin_id: str) -> None:
            super().__init__(plugin_id)
            self._model_gateway_token = f"gw-secret-{plugin_id}"
            self._service_token = f"svc-secret-{plugin_id}"
            self.scrub_calls: list[bool] = []

        def clear_inherited_credentials(self, *, keep_launch_options: bool = False) -> None:
            self.scrub_calls.append(keep_launch_options)
            self._model_gateway_token = ""
            self._service_token = ""

    reg = PluginRuntimeRegistry()
    h1 = _CredentialHost("p1")
    h2 = _CredentialHost("p2")
    h3 = _CredentialHost("p3")
    h4 = _CredentialHost("p4")

    reg.attach_host("p1", h1)
    assert h1 in hosts_ws

    # Detaching before shutdown MUST keep h1 tracked so a concurrent fork scrubs its tokens.
    reg.detach_host("p1")
    assert h1 in hosts_ws

    reg.attach_host("p2", h2)
    reg.unregister_plugin("p2")
    assert h2 in hosts_ws

    reg.attach_host("p3", h3)
    reg.begin_freeze("p3")
    reg.commit_freeze("p3", expected_host=h3)
    assert h3 in hosts_ws

    reg.attach_host("p4", h4)
    reg.clear_all()
    assert h4 in hosts_ws

    # Explicit untrack (invoked by PluginHost.shutdown / freeze after token revocation) removes host.
    reg.untrack_host_instance(h1)
    assert h1 not in hosts_ws

    # Detached-but-unclosed host still gets credentials scrubbed by the fork child hook.
    monkeypatch.setattr(
        host_module,
        "state",
        SimpleNamespace(
            clear_inherited_plugin_references=lambda: None,
            runtime_registry=reg,
        ),
    )
    host_module._scrub_inherited_host_credentials()

    assert h2.scrub_calls == [False]
    assert h2._model_gateway_token == ""
    assert h2._service_token == ""
    assert h3.scrub_calls == [False]
    assert h4.scrub_calls == [False]

    # WeakSet automatically evicts detached hosts on GC when no strong reference remains.
    h5 = _CredentialHost("p5")
    reg.attach_host("p5", h5)
    reg.detach_host("p5")
    assert h5 in hosts_ws
    del h5
    gc.collect()
    assert len(hosts_ws) == 0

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
        except Exception as exc:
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


# ── P1-1: SharedPluginHost idle freeze & post-unload failure consistency ──────


@pytest.mark.asyncio
async def test_shared_host_idle_freeze_commits_frozen_state_and_wake_alarm(
    clean_global_registry: PluginRuntimeRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P1-1a: SharedPluginHost.freeze() unloads tenant and pops plugin_hosts before commit_freeze."""
    from plugin.core import shared_host as shared_host_module
    from plugin.server.application.runtime import lazy_activation_service as lazy_mod

    pid = "shared_freeze_ok"
    clean_global_registry.register_plugin_meta(
        pid,
        {"id": pid, "name": "Shared Freeze OK", "activation": "on_demand", "idle_timeout_seconds": 60},
    )

    wake_at_iso = "2026-12-17T00:00:00+00:00"

    class _FakeCommManager:
        def send_plugin_response(self, *_args: Any, **_kwargs: Any) -> None:
            return None

        async def send_can_freeze_command(self, timeout: float = 5.0) -> dict[str, Any]:
            del timeout
            return {"allow": True, "wake_at": wake_at_iso, "reason": "scheduled_alarm"}

        async def send_freeze_command(self, timeout: float = 5.0) -> dict[str, Any]:
            del timeout
            return {"success": True, "frozen": True}

        async def shutdown(self, timeout: float = 5.0) -> None:
            del timeout

    class _FakeTransport:
        _resources_closed = True

        def close(self) -> None:
            return None

    class _FakeSharedPool:
        pool_id = "pool-freeze"

        def clear_cold_start_deadline(self, plugin_id: str) -> None:
            del plugin_id

        async def unload_tenant(
            self,
            host: Any,
            *,
            timeout: float = 5.0,
            preserve_freezing_state: bool = False,
        ) -> dict[str, Any]:
            del timeout
            shared_host_module.SharedWorkerPool._bind_tenant_execution_handle(
                host.plugin_id,
                None,
                pool_id=None,
                expected_handle=host,
                target_state=PluginLifecycleState.STOPPING,
                preserve_freezing_state=preserve_freezing_state,
            )
            return {"success": True, "data": {"unloaded": True, "clean": True}}

        def detach_tenant(
            self,
            plugin_id: str,
            *,
            expected_host: Any = None,
            preserve_freezing_state: bool = False,
        ) -> None:
            shared_host_module.SharedWorkerPool._bind_tenant_execution_handle(
                plugin_id,
                None,
                pool_id=None,
                expected_handle=expected_host,
                preserve_freezing_state=preserve_freezing_state,
            )

    host = object.__new__(shared_host_module.SharedPluginHost)
    host.plugin_id = pid
    host.isolation_mode = "shared"
    host.pool_id = "pool-freeze"
    host._host_instance_id = "inst-shared-freeze-ok"
    host._state = shared_host_module._HostState.RUNNING
    host._state_lock = threading.Lock()
    host._pool = _FakeSharedPool()  # type: ignore[assignment]
    host._remote_load_dispatched = True
    host._loaded_worker_gen = 1
    host._worker_gen = 1
    host._local_resources_cleaned = False
    host._shutdown_task = None
    host.comm_manager = _FakeCommManager()  # type: ignore[assignment]
    host.transport = _FakeTransport()  # type: ignore[assignment]
    host._freezing = False
    host._activity_lock = threading.Lock()
    host._in_flight_count = 0
    host._last_activity_at = time.monotonic() - 120.0
    host._revoke_model_gateway_access = lambda: None  # type: ignore[method-assign]
    host._revoke_service_access = lambda: None  # type: ignore[method-assign]
    host._clear_host_bus_subscriptions = lambda: None  # type: ignore[method-assign]
    host.is_alive = lambda: host._state is shared_host_module._HostState.RUNNING  # type: ignore[method-assign]
    host.idle_seconds = lambda now=None: 120.0  # type: ignore[method-assign]
    host.try_begin_freeze = lambda: True  # type: ignore[method-assign]
    host.abort_freeze = lambda: None  # type: ignore[method-assign]

    clean_global_registry.begin_start(pid)
    clean_global_registry.attach_host(pid, host, mode="shared", pool_id="pool-freeze")
    assert clean_global_registry.get_lifecycle_state(pid) is PluginLifecycleState.RUNNING

    async def _noop_clear_tools(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        return {"ok": True}

    monkeypatch.setattr(lifecycle_service_module, "clear_plugin_llm_tools", _noop_clear_tools)
    monkeypatch.setattr(lifecycle_service_module, "_emit_lifecycle_event", lambda **_kw: None)
    monkeypatch.setattr(lazy_mod, "_has_active_runs_for_plugin", lambda _pid: False)
    monkeypatch.setattr(lazy_mod, "is_lazy_standby_eligible", lambda *_args, **_kw: True)
    monkeypatch.setattr(lazy_mod, "resolve_activation_config", lambda *_args, **_kw: ("on_demand", 30))

    service = LazyActivationService(runtime_registry=clean_global_registry)
    wake_at_iso = "2026-12-17T00:00:00+00:00"
    decision = lazy_mod.CanFreezeDecision(
        allow=True,
        wake_at_epoch=2_000_000_000.0,
        wake_at_iso=wake_at_iso,
        reason="scheduled_alarm",
    )

    froze = await service._freeze_idle_plugin(
        pid,
        expected_host=host,
        idle_threshold=30,
        now_monotonic=None,
        decision=decision,
    )
    assert froze is True
    assert pid not in global_state.plugin_hosts
    assert clean_global_registry.get_lifecycle_state(pid) is PluginLifecycleState.FROZEN
    assert clean_global_registry.is_plugin_frozen(pid) is False
    assert clean_global_registry.is_manually_stopped(pid) is False
    assert clean_global_registry.get_next_wake_at(pid) == wake_at_iso
    assert service._idle_freeze_counts.get(pid) == 1
    assert clean_global_registry.check_state_consistency() == []


@pytest.mark.asyncio
async def test_shared_host_idle_freeze_unconfirmed_after_detach_stays_consistent(
    clean_global_registry: PluginRuntimeRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P1-1b: When SharedPluginHost.freeze() returns unconfirmed after detaching host, abort_freeze must not revert to dangling RUNNING."""
    from plugin.core import shared_host as shared_host_module
    from plugin.server.application.runtime import lazy_activation_service as lazy_mod

    pid = "shared_freeze_fail"
    clean_global_registry.register_plugin_meta(
        pid,
        {"id": pid, "name": "Shared Freeze Fail", "activation": "on_demand", "idle_timeout_seconds": 60},
    )

    wake_at_iso = "2026-12-17T00:00:00+00:00"

    class _FakeCommManager:
        def send_plugin_response(self, *_args: Any, **_kwargs: Any) -> None:
            return None

        async def send_can_freeze_command(self, timeout: float = 5.0) -> dict[str, Any]:
            del timeout
            return {"allow": True, "wake_at": wake_at_iso, "reason": "scheduled_alarm"}

        async def send_freeze_command(self, timeout: float = 5.0) -> dict[str, Any]:
            del timeout
            return {"success": True, "frozen": True}

        async def shutdown(self, timeout: float = 5.0) -> None:
            del timeout

    class _FakeTransport:
        _resources_closed = True

        def close(self) -> None:
            return None

    class _UnconfirmedPool:
        pool_id = "pool-unconfirmed"

        def clear_cold_start_deadline(self, plugin_id: str) -> None:
            del plugin_id

        async def unload_tenant(
            self,
            host: Any,
            *,
            timeout: float = 5.0,
            preserve_freezing_state: bool = False,
        ) -> dict[str, Any]:
            del timeout
            shared_host_module.SharedWorkerPool._bind_tenant_execution_handle(
                host.plugin_id,
                None,
                pool_id=None,
                expected_handle=host,
                target_state=PluginLifecycleState.STOPPING,
                preserve_freezing_state=preserve_freezing_state,
            )
            return {"success": False, "error": "unload unconfirmed", "data": {"unloaded": False}}

    host = object.__new__(shared_host_module.SharedPluginHost)
    host.plugin_id = pid
    host.isolation_mode = "shared"
    host.pool_id = "pool-unconfirmed"
    host._host_instance_id = "inst-shared-freeze-fail"
    host._state = shared_host_module._HostState.RUNNING
    host._state_lock = threading.Lock()
    host._pool = _UnconfirmedPool()  # type: ignore[assignment]
    host._remote_load_dispatched = True
    host._loaded_worker_gen = 1
    host._worker_gen = 1
    host._local_resources_cleaned = False
    host._shutdown_task = None
    host.comm_manager = _FakeCommManager()  # type: ignore[assignment]
    host.transport = _FakeTransport()  # type: ignore[assignment]
    host._freezing = False
    host._activity_lock = threading.Lock()
    host._in_flight_count = 0
    host._last_activity_at = time.monotonic() - 120.0
    host._revoke_model_gateway_access = lambda: None  # type: ignore[method-assign]
    host._revoke_service_access = lambda: None  # type: ignore[method-assign]
    host._clear_host_bus_subscriptions = lambda: None  # type: ignore[method-assign]
    host.is_alive = lambda: host._state is shared_host_module._HostState.RUNNING  # type: ignore[method-assign]
    host.idle_seconds = lambda now=None: 120.0  # type: ignore[method-assign]
    host.try_begin_freeze = lambda: True  # type: ignore[method-assign]
    host.abort_freeze = lambda: None  # type: ignore[method-assign]

    clean_global_registry.begin_start(pid)
    clean_global_registry.attach_host(pid, host, mode="shared", pool_id="pool-unconfirmed")
    monkeypatch.setattr(lazy_mod, "_has_active_runs_for_plugin", lambda _pid: False)
    monkeypatch.setattr(lazy_mod, "is_lazy_standby_eligible", lambda *_args, **_kw: True)
    monkeypatch.setattr(lazy_mod, "resolve_activation_config", lambda *_args, **_kw: ("on_demand", 30))

    service = LazyActivationService(runtime_registry=clean_global_registry)
    decision = lazy_mod.CanFreezeDecision(allow=True)
    froze = await service._freeze_idle_plugin(
        pid,
        expected_host=host,
        idle_threshold=30,
        now_monotonic=None,
        decision=decision,
    )
    assert froze is False
    assert pid not in global_state.plugin_hosts
    assert clean_global_registry.get_lifecycle_state(pid) is PluginLifecycleState.FAILED
    assert clean_global_registry.check_state_consistency() == []
    # Can still restart cleanly after post-detach freeze failure.
    rec = clean_global_registry.begin_start(pid)
    assert rec.state is PluginLifecycleState.STARTING


# ── P1-2: Metadata removal paths clear manual-freeze markers ────────────────


@pytest.mark.parametrize(
    "removal_path",
    ("pop_plugin_meta_locked", "update_plugin_meta_remove", "update_plugins_batch", "unregister_meta_only"),
)
def test_metadata_removal_clears_manual_freeze_markers_and_allows_recreate(removal_path: str) -> None:
    """P1-2: Removing metadata for a hostless manually frozen plugin clears _frozen_plugins/_frozen_states."""
    reg = PluginRuntimeRegistry()
    pid = f"frozen_rm_{removal_path}"
    reg.register_plugin_meta(pid, {"id": pid, "name": pid})
    reg.mark_plugin_frozen(pid)
    reg.save_frozen_state_memory(pid, b"snapshot-bytes")
    assert reg.is_plugin_frozen(pid) is True
    assert reg.has_frozen_state_memory(pid) is True
    assert reg.check_state_consistency() == []

    if removal_path == "pop_plugin_meta_locked":
        with reg.acquire_plugins_write_lock():
            popped = reg.pop_plugin_meta_locked(pid)
        assert popped is not None
    elif removal_path == "update_plugin_meta_remove":
        changed, _snap = reg.update_plugin_meta(pid, lambda _m: None, remove_if_none=True)
        assert changed is True
    elif removal_path == "update_plugins_batch":
        def _remove(plugins: dict[str, dict[str, Any]]) -> tuple[list[str], list[str]]:
            plugins.pop(pid, None)
            return [], [pid]

        _upd, removed = reg.update_plugins_batch(_remove)
        assert removed == [pid]
    else:
        res = reg.unregister_plugin(pid, remove_meta=True, remove_host=False, remove_handlers=False)
        assert res["removed_meta"] is True

    assert reg.get_lifecycle_state(pid) is PluginLifecycleState.UNLOADED
    assert reg.is_plugin_frozen(pid) is False
    assert reg.has_frozen_state_memory(pid) is False
    assert reg.check_state_consistency() == []

    # Re-registering the same plugin ID must allow normal start without restore_state=True.
    reg.register_plugin_meta(pid, {"id": pid, "name": f"{pid} recreated"})
    assert reg.get_lifecycle_state(pid) is PluginLifecycleState.REGISTERED
    started = reg.begin_start(pid, allow_from_frozen=False)
    assert started.state is PluginLifecycleState.STARTING
    assert reg.check_state_consistency() == []


def test_metadata_refresh_failed_preserves_manual_freeze_invariant() -> None:
    """Updating metadata with runtime_load_state='failed' keeps manually frozen state consistent."""
    reg = PluginRuntimeRegistry()
    reg.register_plugin_meta("mf_fail", {"id": "mf_fail"})
    reg.mark_plugin_frozen("mf_fail")
    reg.register_plugin_meta(
        "mf_fail",
        {"id": "mf_fail", "runtime_load_state": "failed", "runtime_load_error_message": "bad toml"},
    )
    assert reg.get_lifecycle_state("mf_fail") is PluginLifecycleState.FROZEN
    assert reg.is_plugin_frozen("mf_fail") is True
    assert reg.check_state_consistency() == []


# ── P1-3: stop_plugin finally rollback guard on CancelledError ──────────────


@pytest.mark.asyncio
async def test_stop_plugin_cancelled_reverts_stopping_or_finalizes_detached_host(
    clean_global_registry: PluginRuntimeRegistry,
) -> None:
    """P1-3: stop_plugin cancellation reverts STOPPING -> RUNNING if host remains, or -> STOPPED if detached."""
    service = lifecycle_service_module.PluginLifecycleService()

    class _CancellableHost:
        def __init__(self, plugin_id: str, *, detach_before_cancel: bool) -> None:
            self.plugin_id = plugin_id
            self.isolation_mode = "isolated"
            self.pool_id = None
            self._detach_before_cancel = detach_before_cancel

        async def start(
            self,
            startup_timeout: float | None = None,
            startup_failure: str = "warn",
        ) -> object:
            del startup_timeout, startup_failure
            return None

        async def shutdown(self, timeout: float = 5.0) -> None:
            del timeout
            if self._detach_before_cancel:
                clean_global_registry.detach_host(
                    self.plugin_id,
                    expected_host=self,
                    target_state=PluginLifecycleState.STOPPING,
                )
            raise asyncio.CancelledError()

        def is_alive(self) -> bool:
            return not self._detach_before_cancel

        async def trigger(self, entry_id: str, args: dict[str, Any], timeout: float = 5.0) -> Any:
            del entry_id, args, timeout
            return None

    # Case 1: Host still attached when shutdown is cancelled -> must revert to RUNNING & restore manual_stop.
    pid1 = "cancel_keep_host"
    host1 = _CancellableHost(pid1, detach_before_cancel=False)
    clean_global_registry.register_plugin_meta(pid1, {"id": pid1})
    clean_global_registry.begin_start(pid1)
    clean_global_registry.attach_host(pid1, host1)
    assert clean_global_registry.is_manually_stopped(pid1) is False

    with pytest.raises(asyncio.CancelledError):
        await service.stop_plugin(pid1, mark_manual_stop=True)

    assert pid1 in global_state.plugin_hosts
    assert clean_global_registry.get_lifecycle_state(pid1) is PluginLifecycleState.RUNNING
    assert clean_global_registry.is_manually_stopped(pid1) is False
    assert clean_global_registry.check_state_consistency() == []
    # Must NOT be stuck in STOPPING: freeze and stop remain permissible.
    clean_global_registry.begin_freeze(pid1)
    clean_global_registry.abort_freeze(pid1)
    assert clean_global_registry.get_lifecycle_state(pid1) is PluginLifecycleState.RUNNING

    # Case 2: Host already detached before cancellation -> must finalize STOPPED (not stuck STOPPING).
    pid2 = "cancel_detached_host"
    host2 = _CancellableHost(pid2, detach_before_cancel=True)
    clean_global_registry.register_plugin_meta(pid2, {"id": pid2})
    clean_global_registry.begin_start(pid2)
    clean_global_registry.attach_host(pid2, host2)

    with pytest.raises(asyncio.CancelledError):
        await service.stop_plugin(pid2, mark_manual_stop=True)

    assert pid2 not in global_state.plugin_hosts
    assert clean_global_registry.get_lifecycle_state(pid2) is PluginLifecycleState.STOPPED
    assert clean_global_registry.check_state_consistency() == []


# ── P1-4: migrate_plugin_id preserves existing old_id record on collision ───


def test_migrate_plugin_id_preserves_existing_plugin_record_on_collision() -> None:
    """P1-4: Collision rename must keep old_id's record & stop_generation intact and pass consistency check."""
    reg = PluginRuntimeRegistry()
    reg.register_plugin_meta("demo", {"id": "demo", "name": "Original Demo"})
    reg.begin_stop("demo", manual=True)
    assert reg.get_lifecycle_state("demo") is PluginLifecycleState.STOPPED
    assert reg.is_manually_stopped("demo") is True
    assert reg.get_stop_generation("demo") == 1

    # Colliding plugin registers under demo_2 and migrates its fallback host from demo -> demo_2.
    colliding_host = _WeakHost("demo")
    reg.register_plugin_meta("demo_2", {"id": "demo_2", "name": "Colliding Demo"})
    status, moved = reg.migrate_plugin_id("demo", "demo_2", fallback_host=colliding_host)
    assert status == "fallback"
    assert moved is colliding_host
    assert reg.check_state_consistency() == []

    old_rec = reg.get_record("demo")
    new_rec = reg.get_record("demo_2")
    assert old_rec is not None
    assert old_rec.state is PluginLifecycleState.STOPPED
    assert old_rec.manually_stopped is True
    assert old_rec.stop_generation == 1
    assert old_rec.execution_handle is None

    assert new_rec is not None
    assert new_rec.state is PluginLifecycleState.RUNNING
    assert new_rec.execution_handle is colliding_host
    assert new_rec.manually_stopped is False
    assert new_rec.stop_generation == 0


def test_migrate_plugin_id_full_rename_when_old_meta_absent() -> None:
    """When old_id is absent from plugins, migrate_plugin_id moves record and frozen state cleanly."""
    reg = PluginRuntimeRegistry()
    host = _WeakHost("old_only")
    reg.attach_host("old_only", host)
    reg.register_plugin_meta("new_only", {"id": "new_only"})

    status, moved = reg.migrate_plugin_id("old_only", "new_only")
    assert status == "moved"
    assert moved is host
    assert reg.get_record("old_only") is None
    assert reg.get_lifecycle_state("new_only") is PluginLifecycleState.RUNNING
    assert reg.check_state_consistency() == []


# ── P1-5: start_plugin maps InvalidLifecycleTransitionError to HTTP 409 ─────


@pytest.mark.asyncio
async def test_start_plugin_maps_invalid_lifecycle_transition_to_409(
    clean_global_registry: PluginRuntimeRegistry,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P1-5: begin_start InvalidLifecycleTransitionError must raise 409 (PLUGIN_FROZEN / PLUGIN_LIFECYCLE_CONFLICT), not 500."""
    plugin_dir = tmp_path / "p_conflict"
    plugin_dir.mkdir()
    entry_file = plugin_dir / "main.py"
    entry_file.write_text("class P: pass\n", encoding="utf-8")
    toml_path = plugin_dir / "plugin.toml"
    toml_path.write_text(
        '[plugin]\nid = "p_conflict_target"\nname = "Conflict"\nentry = "main:P"\nversion = "1.0.0"\n',
        encoding="utf-8",
    )

    # Register alias ID (not frozen) and resolved target ID (manually frozen).
    clean_global_registry.register_plugin_meta(
        "p_alias",
        {"id": "p_alias", "name": "Alias", "entry": "main:P", "config_path": str(toml_path)},
    )
    clean_global_registry.register_plugin_meta(
        "p_conflict_target",
        {"id": "p_conflict_target", "name": "Conflict", "entry": "main:P", "config_path": str(toml_path)},
    )
    clean_global_registry.mark_plugin_frozen("p_conflict_target")

    async def _fake_refresh_under_lock(
        plugin_id: str,
        *,
        operation_scope: Any = None,
    ) -> dict[str, Any]:
        del plugin_id, operation_scope
        return {"plugin_id": "p_conflict_target"}

    async def _fake_refresh(plugin_id: str) -> dict[str, Any]:
        del plugin_id
        return {"plugin_id": "p_conflict_target"}

    monkeypatch.setattr(
        lifecycle_service_module.plugin_registry_service,
        "refresh_plugin_under_lock",
        _fake_refresh_under_lock,
    )
    monkeypatch.setattr(
        lifecycle_service_module.plugin_registry_service,
        "refresh_plugin",
        _fake_refresh,
    )
    monkeypatch.setattr(
        lifecycle_service_module,
        "denied_plugin_ids",
        lambda *_args, **_kwargs: frozenset(),
    )
    monkeypatch.setattr(
        lifecycle_service_module,
        "_resolve_plugin_id_conflict",
        lambda pid, *_args, **_kwargs: pid,
    )

    service = lifecycle_service_module.PluginLifecycleService()

    # Subcase A: refresh rewrites ID to a manually frozen plugin -> 409 PLUGIN_FROZEN.
    with pytest.raises(ServerDomainError) as frozen_exc:
        await service.start_plugin("p_alias", refresh_registry=True, restore_state=False)
    assert frozen_exc.value.status_code == 409
    assert frozen_exc.value.code == "PLUGIN_FROZEN"

    # Subcase B: non-frozen invalid transition from begin_start -> 409 PLUGIN_LIFECYCLE_CONFLICT.
    clean_global_registry.unmark_plugin_frozen("p_conflict_target")
    monkeypatch.setattr(
        clean_global_registry,
        "begin_start",
        lambda pid, **_kw: (_ for _ in ()).throw(
            InvalidLifecycleTransitionError(
                pid,
                PluginLifecycleState.STOPPING,
                PluginLifecycleState.STARTING,
                "transition stopping -> starting is not allowed",
            )
        ),
    )
    with pytest.raises(ServerDomainError) as conflict_exc:
        await service.start_plugin("p_alias", refresh_registry=True, restore_state=False)
    assert conflict_exc.value.status_code == 409
    assert conflict_exc.value.code == "PLUGIN_LIFECYCLE_CONFLICT"


# ── Non-blocking lifecycle getters (1C2-PR3 read_facade interop) & FAILED->STOPPING ──


def test_nowait_lifecycle_state_getters_nonblocking_on_contention() -> None:
    """get_lifecycle_state_nowait & get_lifecycle_states_snapshot_nowait never block on _lifecycle_lock."""
    reg = PluginRuntimeRegistry()
    reg.register_plugin_meta("nw_a", {"id": "nw_a"})
    reg.begin_start("nw_a")
    reg.attach_host("nw_a", _WeakHost("nw_a"))
    reg.register_plugin_meta("nw_b", {"id": "nw_b"})
    reg.mark_plugin_frozen("nw_b")

    assert reg.get_lifecycle_state_nowait("nw_a") is PluginLifecycleState.RUNNING
    assert reg.get_lifecycle_state_nowait("nw_a") == "running"
    assert reg.get_lifecycle_state_nowait("nw_b") is PluginLifecycleState.FROZEN
    assert reg.get_lifecycle_state_nowait("unknown_pid") is None
    assert reg.get_lifecycle_states_snapshot_nowait() == {
        "nw_a": PluginLifecycleState.RUNNING,
        "nw_b": PluginLifecycleState.FROZEN,
    }

    lock_acquired = threading.Event()
    release_lock = threading.Event()

    def _hold_lifecycle_lock() -> None:
        with reg._lifecycle_lock:
            lock_acquired.set()
            release_lock.wait(timeout=5.0)

    holder = threading.Thread(target=_hold_lifecycle_lock, daemon=True)
    holder.start()
    assert lock_acquired.wait(timeout=2.0)
    try:
        t0 = time.monotonic()
        assert reg.get_lifecycle_state_nowait("nw_a") is None
        assert reg.get_lifecycle_states_snapshot_nowait() is None
        elapsed = time.monotonic() - t0
        assert elapsed < 0.2
    finally:
        release_lock.set()
        holder.join(timeout=2.0)

    assert reg.get_lifecycle_state_nowait("nw_a") is PluginLifecycleState.RUNNING


def test_failed_plugin_with_attached_host_can_transition_to_stopping_and_stopped() -> None:
    """Crashed shared host left in FAILED + plugin_hosts must allow stop_plugin teardown."""
    reg = PluginRuntimeRegistry()
    host = _WeakHost("crashed_shared")
    reg.register_plugin_meta("crashed_shared", {"id": "crashed_shared"})
    reg.begin_start("crashed_shared")
    reg.attach_host("crashed_shared", host, mode="shared", pool_id="pool-x")
    reg.bind_execution_handle(
        "crashed_shared",
        None,
        mode="shared",
        pool_id=None,
        expected_handle=host,
        target_state=PluginLifecycleState.FAILED,
        error="shared worker exited (exitcode=-9)",
    )
    assert reg.get_lifecycle_state("crashed_shared") is PluginLifecycleState.FAILED
    assert "crashed_shared" in reg.plugin_hosts
    assert reg.check_state_consistency() == []

    stopping = reg.begin_stop("crashed_shared", manual=True, has_active_host=True)
    assert stopping.state is PluginLifecycleState.STOPPING
    popped = reg.detach_host("crashed_shared", target_state=PluginLifecycleState.STOPPED)
    assert popped is host
    assert reg.get_lifecycle_state("crashed_shared") is PluginLifecycleState.STOPPED
    assert reg.check_state_consistency() == []


# ── R2 review P1-A / P1-B / P1-C regression tests ──────────────────────────


@pytest.mark.asyncio
async def test_abort_stop_offloaded_off_event_loop_and_runs_once_on_alive_project(
    clean_global_registry: PluginRuntimeRegistry,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P1-A: stop_plugin offloads abort_stop off the event loop and calls it exactly once on still-alive project."""
    loop_tid = threading.get_ident()
    abort_tids: list[int] = []
    orig_abort_stop = clean_global_registry.abort_stop

    def _spy_abort_stop(plugin_id: str, *, restore_manual_stop: bool | None = None) -> Any:
        abort_tids.append(threading.get_ident())
        return orig_abort_stop(plugin_id, restore_manual_stop=restore_manual_stop)

    monkeypatch.setattr(clean_global_registry, "abort_stop", _spy_abort_stop)
    monkeypatch.setattr(
        lifecycle_service_module,
        "_project_source_dir_sync",
        lambda _pid: tmp_path,
    )

    class _StubbornProjectHost:
        def __init__(self, plugin_id: str) -> None:
            self.plugin_id = plugin_id
            self.isolation_mode = "isolated"
            self.pool_id = None

        async def start(
            self,
            startup_timeout: float | None = None,
            startup_failure: str = "warn",
        ) -> object:
            del startup_timeout, startup_failure
            return None

        async def shutdown(self, timeout: float = 5.0) -> None:
            del timeout

        def is_alive(self) -> bool:
            return True

    pid = "proj_alive_once"
    host = _StubbornProjectHost(pid)
    clean_global_registry.register_plugin_meta(pid, {"id": pid})
    clean_global_registry.begin_start(pid)
    clean_global_registry.attach_host(pid, host)

    # Hold _plugin_hosts_rwlock write lock briefly in another thread while stop_plugin rolls back
    # to prove the asyncio event loop remains responsive during abort_stop offload.
    write_locked = threading.Event()
    release_write = threading.Event()
    loop_ticks = 0

    def _brief_write_contention() -> None:
        with clean_global_registry.acquire_plugin_hosts_write_lock():
            write_locked.set()
            release_write.wait(timeout=2.0)

    async def _pump_event_loop() -> None:
        nonlocal loop_ticks
        while not release_write.is_set():
            loop_ticks += 1
            await asyncio.sleep(0.01)

    service = lifecycle_service_module.PluginLifecycleService()
    holder = threading.Thread(target=_brief_write_contention, daemon=True)
    holder.start()
    assert write_locked.wait(timeout=2.0)
    pump_task = asyncio.create_task(_pump_event_loop())
    try:
        async def _release_soon() -> None:
            await asyncio.sleep(0.06)
            release_write.set()

        releaser = asyncio.create_task(_release_soon())
        try:
            with pytest.raises(ServerDomainError) as exc_info:
                await service.stop_plugin(pid, mark_manual_stop=True)
        finally:
            await releaser
    finally:
        release_write.set()
        await pump_task
        holder.join(timeout=2.0)

    assert exc_info.value.status_code == 409
    assert exc_info.value.code == "PLUGIN_STOP_FAILED"
    assert len(abort_tids) == 1
    assert abort_tids[0] != loop_tid
    assert loop_ticks >= 2
    assert clean_global_registry.get_lifecycle_state(pid) is PluginLifecycleState.RUNNING
    assert clean_global_registry.is_manually_stopped(pid) is False
    assert clean_global_registry.check_state_consistency() == []


@pytest.mark.asyncio
async def test_idle_freeze_enter_state_failure_or_cancel_runs_host_and_registry_abort(
    clean_global_registry: PluginRuntimeRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P1-B + P1-A: Failure or cancellation during _enter_freezing_state_sync still invokes host & offloaded registry abort_freeze."""
    from plugin.server.application.runtime import lazy_activation_service as lazy_mod

    loop_tid = threading.get_ident()
    pid = "freeze_enter_fail"
    clean_global_registry.register_plugin_meta(
        pid,
        {"id": pid, "name": "Freeze Enter Fail", "activation": "on_demand", "idle_timeout_seconds": 60},
    )

    class _GateHost:
        def __init__(self) -> None:
            self.plugin_id = pid
            self.isolation_mode = "isolated"
            self.pool_id = None
            self.in_flight_count = 0
            self.freezing_gate_open = False
            self.abort_calls = 0

        def is_alive(self) -> bool:
            return True

        def idle_seconds(self, now: float | None = None) -> float:
            del now
            return 120.0

        def try_begin_freeze(self) -> bool:
            self.freezing_gate_open = True
            return True

        def abort_freeze(self) -> None:
            self.abort_calls += 1
            self.freezing_gate_open = False

        async def freeze(self, timeout: float = 5.0) -> dict[str, Any]:
            del timeout
            return {"success": True}

    host = _GateHost()
    clean_global_registry.begin_start(pid)
    clean_global_registry.attach_host(pid, host)

    abort_tids: list[int] = []
    orig_abort_freeze = clean_global_registry.abort_freeze

    def _spy_abort_freeze(plugin_id: str, *, error: str | None = None) -> Any:
        abort_tids.append(threading.get_ident())
        return orig_abort_freeze(plugin_id, error=error)

    monkeypatch.setattr(clean_global_registry, "abort_freeze", _spy_abort_freeze)
    monkeypatch.setattr(lazy_mod, "_has_active_runs_for_plugin", lambda _pid: False)
    monkeypatch.setattr(lazy_mod, "is_lazy_standby_eligible", lambda *_args, **_kw: True)
    monkeypatch.setattr(lazy_mod, "resolve_activation_config", lambda *_args, **_kw: ("on_demand", 30))

    # Subcase 1: begin_freeze raises inside _enter_freezing_state_sync -> host abort_freeze must run.
    orig_begin_freeze = clean_global_registry.begin_freeze
    monkeypatch.setattr(
        clean_global_registry,
        "begin_freeze",
        lambda _pid, **_kw: (_ for _ in ()).throw(
            InvalidLifecycleTransitionError(
                pid,
                PluginLifecycleState.STOPPING,
                PluginLifecycleState.FREEZING,
                "injected enter failure",
            )
        ),
    )

    service = LazyActivationService(runtime_registry=clean_global_registry)
    decision = lazy_mod.CanFreezeDecision(allow=True)
    did_freeze = await service._freeze_idle_plugin(
        pid,
        expected_host=host,
        idle_threshold=30,
        now_monotonic=None,
        decision=decision,
    )
    assert did_freeze is False
    assert host.abort_calls == 1
    assert host.freezing_gate_open is False
    assert len(abort_tids) == 0
    assert clean_global_registry.get_lifecycle_state(pid) is PluginLifecycleState.RUNNING

    # Subcase 2: cancellation lands while _enter_freezing_state_sync completes begin_freeze ->
    # both host.abort_freeze() and registry.abort_freeze() revert FREEZING -> RUNNING.
    entered = threading.Event()
    release_enter = threading.Event()

    def _slow_begin_freeze(target_pid: str, **kw: Any) -> Any:
        res = orig_begin_freeze(target_pid, **kw)
        entered.set()
        release_enter.wait(timeout=2.0)
        return res

    monkeypatch.setattr(clean_global_registry, "begin_freeze", _slow_begin_freeze)

    async def _run_cancel_case() -> None:
        # Call the unwrapped body so freeze_task.cancel() injects CancelledError directly at
        # await to_thread_through_cancellation(_enter_freezing_state_sync) rather than being
        # shielded by @serialized_plugin_operation.
        await LazyActivationService._freeze_idle_plugin.__wrapped__(  # type: ignore[attr-defined]
            service,
            pid,
            expected_host=host,
            idle_threshold=30,
            now_monotonic=None,
            decision=decision,
        )

    freeze_task = asyncio.create_task(_run_cancel_case())
    await asyncio.to_thread(entered.wait, 2.0)
    freeze_task.cancel()
    release_enter.set()
    with pytest.raises(asyncio.CancelledError):
        await freeze_task

    assert host.abort_calls == 2
    assert host.freezing_gate_open is False
    assert len(abort_tids) == 1
    assert abort_tids[0] != loop_tid
    assert clean_global_registry.get_lifecycle_state(pid) is PluginLifecycleState.RUNNING
    assert clean_global_registry.check_state_consistency() == []


def test_migrate_plugin_id_full_rename_frozen_without_host_keeps_consistency() -> None:
    """P1-C: Full rename of a hostless manually frozen plugin keeps _frozen_plugins and FROZEN state consistent."""
    # Subcase 1: new_id already pre-registered in REGISTERED state while old_id was manually frozen.
    reg1 = PluginRuntimeRegistry()
    reg1.mark_plugin_frozen("old_frozen")
    reg1.save_frozen_state_memory("old_frozen", b"blob-1")
    reg1.register_plugin_meta("new_target", {"id": "new_target"})
    assert reg1.get_lifecycle_state("new_target") is PluginLifecycleState.REGISTERED

    status1, host1 = reg1.migrate_plugin_id("old_frozen", "new_target")
    assert status1 == "missing"
    assert host1 is None
    assert reg1.is_plugin_frozen("old_frozen") is False
    assert reg1.is_plugin_frozen("new_target") is True
    assert reg1.get_frozen_state_memory("new_target") == b"blob-1"
    assert reg1.get_lifecycle_state("new_target") is PluginLifecycleState.FROZEN
    assert reg1.check_state_consistency() == []

    # Subcase 2: old_id only in _frozen_plugins without an existing PluginRuntimeRecord, and new_id absent.
    reg2 = PluginRuntimeRegistry()
    with reg2._frozen_plugins_lock:
        reg2._frozen_plugins.add("orphan_frozen")
    status2, host2 = reg2.migrate_plugin_id("orphan_frozen", "brand_new_frozen")
    assert status2 == "missing"
    assert host2 is None
    assert reg2.is_plugin_frozen("orphan_frozen") is False
    assert reg2.is_plugin_frozen("brand_new_frozen") is True
    assert reg2.get_lifecycle_state("brand_new_frozen") is PluginLifecycleState.FROZEN
    assert reg2.check_state_consistency() == []


# ── PR #4936 Codex P2 + Greptile P2 #1 / #2 regression tests ───────────────


def test_fork_scrub_hook_clears_runtime_registry_records_and_replaces_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Codex P2: host._scrub_inherited_host_credentials() scrubs runtime_registry records without deadlocking."""
    isolated_lock = threading.RLock()
    hosts_ws: weakref.WeakSet[Any] = host_module._ThreadSafeWeakSet(isolated_lock)
    monkeypatch.setattr(host_module, "_PLUGIN_HOSTS_LOCK", isolated_lock)
    monkeypatch.setattr(host_module, "_PLUGIN_HOSTS", hosts_ws)
    monkeypatch.setattr(host_module, "_FORKING_HOST", threading.local())

    gs = GlobalState()
    reg = gs.runtime_registry
    host = _WeakHost("fork_hook_p")
    reg.register_plugin_meta("fork_hook_p", {"id": "fork_hook_p"})
    reg.begin_start("fork_hook_p")
    reg.attach_host("fork_hook_p", host)
    reg.set_wake_inflight("fork_hook_p", (object(), object(), 0))
    assert reg.get_lifecycle_state("fork_hook_p") is PluginLifecycleState.RUNNING

    monkeypatch.setattr(host_module, "state", gs)

    # Hold _lifecycle_lock on another thread to simulate a parent thread holding it at fork().
    old_lock = reg._lifecycle_lock
    held = threading.Event()
    release = threading.Event()

    def _hold_parent_lock() -> None:
        old_lock.acquire()
        try:
            held.set()
            release.wait(timeout=5.0)
        finally:
            old_lock.release()

    t = threading.Thread(target=_hold_parent_lock, daemon=True)
    t.start()
    assert held.wait(timeout=2.0)
    try:
        host_module._scrub_inherited_host_credentials()
        assert reg._lifecycle_lock is not old_lock
        assert reg._lifecycle_lock.acquire(blocking=False)
        reg._lifecycle_lock.release()
    finally:
        release.set()
        t.join(timeout=2.0)

    assert gs.plugin_hosts == {}
    rec = reg.get_record("fork_hook_p")
    assert rec is not None
    assert rec.execution_handle is None
    assert rec.wake_inflight is None
    assert rec.state is PluginLifecycleState.REGISTERED
    assert reg.check_state_consistency() == []


def test_dedicated_host_process_exit_marks_failed_with_identity_guard(
    clean_global_registry: PluginRuntimeRegistry,
) -> None:
    """Greptile P2 #1: Dedicated PluginHost crash updates RUNNING -> FAILED and checks host identity."""

    def _make_dedicated_host(pid: str, *, alive: bool, exitcode: int | None) -> Any:
        host = object.__new__(host_module.PluginHost)
        host.plugin_id = pid
        host.isolation_mode = "isolated"
        host.pool_id = None
        host.process = SimpleNamespace(
            is_alive=lambda: alive,
            exitcode=exitcode,
            pid=12345,
        )
        host._revoke_model_gateway_access = lambda: None  # type: ignore[method-assign]
        host._revoke_service_access = lambda: None  # type: ignore[method-assign]
        return host

    # Case 1: Active dedicated host crashes unexpectedly -> RUNNING transitions to FAILED.
    pid = "dedicated_crash_p"
    dead_state = {"alive": True, "exitcode": None}
    crashed_host = object.__new__(host_module.PluginHost)
    crashed_host.plugin_id = pid
    crashed_host.isolation_mode = "isolated"
    crashed_host.pool_id = None
    crashed_host.process = SimpleNamespace(
        is_alive=lambda: bool(dead_state["alive"]),
        exitcode=None,
        pid=4242,
    )
    crashed_host._revoke_model_gateway_access = lambda: None  # type: ignore[method-assign]
    crashed_host._revoke_service_access = lambda: None  # type: ignore[method-assign]

    clean_global_registry.register_plugin_meta(pid, {"id": pid})
    clean_global_registry.begin_start(pid)
    clean_global_registry.attach_host(pid, crashed_host)
    assert clean_global_registry.get_lifecycle_state(pid) is PluginLifecycleState.RUNNING

    # Simulate unexpected process crash (SIGKILL / exitcode -9).
    dead_state["alive"] = False
    crashed_host.process.exitcode = -9
    crashed_host._on_process_exit()

    assert clean_global_registry.get_lifecycle_state(pid) is PluginLifecycleState.FAILED
    assert clean_global_registry.get_lifecycle_state_nowait(pid) is PluginLifecycleState.FAILED
    rec = clean_global_registry.get_record(pid)
    assert rec is not None
    assert rec.execution_handle is None
    assert rec.last_error is not None and "-9" in rec.last_error
    assert clean_global_registry.check_state_consistency() == []

    # sync_record_with_tables must keep FAILED while the dead host remains in plugin_hosts.
    synced = clean_global_registry.sync_record_with_tables(pid)
    assert synced is not None and synced.state is PluginLifecycleState.FAILED
    assert clean_global_registry.check_state_consistency() == []

    # Case 2: Stale host firing _on_process_exit after replacement must NOT clobber the new host.
    replacement_host = _make_dedicated_host(pid, alive=True, exitcode=None)
    clean_global_registry.detach_host(pid, expected_host=crashed_host, target_state=PluginLifecycleState.STOPPED)
    clean_global_registry.begin_start(pid)
    clean_global_registry.attach_host(pid, replacement_host)
    assert clean_global_registry.get_lifecycle_state(pid) is PluginLifecycleState.RUNNING
    crashed_host._on_process_exit()
    assert clean_global_registry.get_lifecycle_state(pid) is PluginLifecycleState.RUNNING

    # Case 3: Intentional STOPPING / FREEZING transitions must not be overwritten by _on_process_exit.
    clean_global_registry.begin_stop(pid, manual=True, has_active_host=True)
    replacement_host._on_process_exit()
    assert clean_global_registry.get_lifecycle_state(pid) is PluginLifecycleState.STOPPING


@pytest.mark.asyncio
async def test_discovery_and_startup_deferral_marks_standby_and_promotes_dependencies(
    clean_global_registry: PluginRuntimeRegistry,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Greptile P2 #2: Real discovery + startup deferral records STANDBY while keeping promoted providers eager."""
    import json
    from plugin.server.application.plugins import registry_service as registry_service_module
    from plugin.server.application.runtime import lazy_activation_service as lazy_mod
    from plugin.server.infrastructure import packaged_metadata

    plugins_root = tmp_path / "plugins"
    plugins_root.mkdir()

    def _write_plugin(
        plugin_id: str,
        *,
        activation: str = "always",
        dependencies: list[str] | None = None,
    ) -> None:
        pdir = plugins_root / plugin_id
        pdir.mkdir()
        (pdir / "main.py").write_text("class P:\n    pass\n", encoding="utf-8")
        toml_lines = [
            "[plugin]",
            f'id = "{plugin_id}"',
            f'name = "{plugin_id}"',
            'type = "plugin"',
            'version = "1.0.0"',
            'entry = "main:P"',
        ]
        if dependencies:
            deps_toml = ", ".join(f'"{dep}"' for dep in dependencies)
            toml_lines.append(f"dependencies = [{deps_toml}]")
        toml_lines.extend([
            "",
            "[plugin_runtime]",
            "enabled = true",
            "auto_start = true",
        ])
        if activation == "on_demand":
            toml_lines.extend([
                'activation = "on_demand"',
                "idle_timeout_seconds = 300",
            ])
        toml_lines.append("")
        (pdir / "plugin.toml").write_text("\n".join(toml_lines), encoding="utf-8")
        (pdir / "plugin.meta.json").write_text(
            json.dumps(
                {
                    "schema_version": packaged_metadata.PACKAGED_METADATA_SCHEMA_VERSION,
                    "sdk_version": packaged_metadata.SDK_VERSION,
                    "source_sha256": packaged_metadata.compute_source_sha256(pdir),
                    "source_files": packaged_metadata.source_file_names(pdir)[0],
                    "source_bytes": packaged_metadata.source_stat_summary(pdir).total_bytes,
                    "entries": [
                        {
                            "id": "ping",
                            "name": "Ping",
                            "description": "Ping entry",
                            "input_schema": {"type": "object", "properties": {}},
                        }
                    ],
                    "handlers": {},
                    "entry_methods": {},
                    "entries_config_sha256": packaged_metadata.entries_config_digest({}, {}),
                }
            ),
            encoding="utf-8",
        )

    _write_plugin("a_lazy_provider_p", activation="on_demand")
    _write_plugin("lazy_standby_p", activation="on_demand")

    monkeypatch.setattr(registry_service_module, "PLUGIN_CONFIG_ROOTS", (plugins_root,))
    monkeypatch.setattr(registry_service_module, "is_autostart_approved", lambda _pid: True)
    monkeypatch.setattr(lazy_mod, "is_autostart_approved", lambda _pid: True)
    monkeypatch.setattr(lazy_mod, "_get_denied_plugin_ids", lambda _pids: frozenset())

    lazy_service = LazyActivationService(runtime_registry=clean_global_registry)
    monkeypatch.setattr(
        lazy_mod,
        "get_lazy_activation_service",
        lambda: lazy_service,
    )

    reg_service = registry_service_module.PluginRegistryService()
    # Pass 1: discover both on-demand plugins; both enter STANDBY after startup deferral.
    refresh_1 = await reg_service.refresh_registry()
    assert set(refresh_1["added"]) == {"lazy_standby_p", "a_lazy_provider_p"}
    ind1, ord1 = await reg_service.list_autostart_plugin_groups()
    assert ind1 == [] and ord1 == []
    assert clean_global_registry.get_lifecycle_state("lazy_standby_p") is PluginLifecycleState.STANDBY
    assert clean_global_registry.get_lifecycle_state("a_lazy_provider_p") is PluginLifecycleState.STANDBY

    # Pass 2: add an eager consumer depending on a_lazy_provider_p -> dependency promotion pulls
    # a_lazy_provider_p back out of STANDBY into eager autostart while lazy_standby_p stays STANDBY.
    _write_plugin("z_eager_consumer_p", activation="always", dependencies=["a_lazy_provider_p"])
    refresh_2 = await reg_service.refresh_registry()
    assert refresh_2["added"] == ["z_eager_consumer_p"]
    assert refresh_2["failed"] == []

    independent, ordered = await reg_service.list_autostart_plugin_groups()
    eager_all = set(independent) | set(ordered)
    assert "lazy_standby_p" not in eager_all
    assert "a_lazy_provider_p" in eager_all
    assert "z_eager_consumer_p" in eager_all

    # Deferred on-demand plugin must be recorded as STANDBY, agreeing with lazy_service.is_standby_sync.
    assert lazy_service.is_standby_sync("lazy_standby_p") is True
    assert clean_global_registry.get_lifecycle_state("lazy_standby_p") is PluginLifecycleState.STANDBY
    assert clean_global_registry.get_lifecycle_state_nowait("lazy_standby_p") is PluginLifecycleState.STANDBY

    # Promoted dependency provider and eager consumer stay REGISTERED until start_plugins_batch starts them.
    assert clean_global_registry.get_lifecycle_state("a_lazy_provider_p") is PluginLifecycleState.REGISTERED
    assert clean_global_registry.get_lifecycle_state("z_eager_consumer_p") is PluginLifecycleState.REGISTERED
    assert clean_global_registry.check_state_consistency() == []

    # Refreshing metadata via register_plugin (fresh PluginMeta without runtime_* keys) must NOT
    # demote STANDBY -> REGISTERED, preserving agreement with lazy_service.is_standby_sync.
    refresh_3 = await reg_service.refresh_registry()
    assert refresh_3["failed"] == []
    assert clean_global_registry.get_lifecycle_state("lazy_standby_p") is PluginLifecycleState.STANDBY
    assert lazy_service.is_standby_sync("lazy_standby_p") is True

    # User-overridden on_demand plugin whose manifest has runtime_activation='always' must STAY STANDBY.
    clean_global_registry.update_plugin_meta(
        "lazy_standby_p",
        lambda meta: {**(meta or {}), "runtime_activation": "always"},
    )
    assert clean_global_registry.get_lifecycle_state("lazy_standby_p") is PluginLifecycleState.STANDBY

    # Explicitly disabling runtime_auto_start on a standby plugin demotes STANDBY -> REGISTERED.
    clean_global_registry.update_plugin_meta(
        "lazy_standby_p",
        lambda meta: {**(meta or {}), "runtime_auto_start": False},
    )
    assert clean_global_registry.get_lifecycle_state("lazy_standby_p") is PluginLifecycleState.REGISTERED
    assert clean_global_registry.check_state_consistency() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("stuck_state", [PluginLifecycleState.FREEZING, PluginLifecycleState.STOPPING])
async def test_idle_freeze_sweep_skips_stuck_plugin_and_continues_other_candidates(
    clean_global_registry: PluginRuntimeRegistry,
    monkeypatch: pytest.MonkeyPatch,
    stuck_state: PluginLifecycleState,
) -> None:
    """A plugin stuck in FREEZING/STOPPING with an attached host must not abort run_sweep_once."""
    from plugin.server.application.runtime import lazy_activation_service as lazy_mod

    class _IdleFreezeHost(_WeakHost):
        def __init__(self, plugin_id: str) -> None:
            super().__init__(plugin_id)
            self.in_flight_count = 0
            self.freeze_begun = 0
            self.freeze_aborted = 0
            self.freeze_called = 0

        def idle_seconds(self, _now: float | None = None) -> float:
            return 999.0

        async def can_freeze(self, timeout: float = 5.0) -> dict[str, Any]:
            _ = timeout
            return {"allow": True}

        def try_begin_freeze(self) -> bool:
            self.freeze_begun += 1
            return True

        def abort_freeze(self) -> None:
            self.freeze_aborted += 1

        async def freeze(self, timeout: float = 5.0) -> dict[str, Any]:
            _ = timeout
            self.freeze_called += 1
            return {"success": True}

    stuck_pid = f"a_stuck_{stuck_state.value}_p"
    healthy_pid = f"z_healthy_idle_{stuck_state.value}_p"
    meta_template = {
        "runtime_enabled": True,
        "runtime_auto_start": True,
        "runtime_activation": "on_demand",
        "runtime_idle_freeze_seconds": 60,
        "entries_preview": [
            {
                "id": "ping",
                "name": "Ping",
                "input_schema": {"type": "object", "properties": {}},
            }
        ],
    }
    clean_global_registry.register_plugin_meta(stuck_pid, {"id": stuck_pid, **meta_template})
    clean_global_registry.register_plugin_meta(healthy_pid, {"id": healthy_pid, **meta_template})

    stuck_host = _IdleFreezeHost(stuck_pid)
    healthy_host = _IdleFreezeHost(healthy_pid)
    clean_global_registry.attach_host(stuck_pid, stuck_host)
    clean_global_registry.attach_host(healthy_pid, healthy_host)

    # Simulate a previous timed-out rollback leaving stuck_pid in FREEZING or STOPPING while host remains.
    if stuck_state is PluginLifecycleState.FREEZING:
        clean_global_registry.begin_freeze(stuck_pid)
    else:
        clean_global_registry.begin_stop(stuck_pid, manual=False, has_active_host=True)
    assert clean_global_registry.get_lifecycle_state(stuck_pid) is stuck_state

    monkeypatch.setattr(lazy_mod, "is_autostart_approved", lambda _pid: True)
    monkeypatch.setattr(lazy_mod, "get_autostart_pending_snapshot_status", lambda: (frozenset(), True))
    monkeypatch.setattr(lazy_mod, "_get_denied_plugin_ids", lambda _pids: frozenset())
    monkeypatch.setattr(lazy_mod, "_has_registered_llm_tools_sync", lambda _pid: False)
    monkeypatch.setattr(lazy_mod, "_has_active_runs_for_plugin", lambda _pid: False)

    async def _noop_clear_llm_tools(_pid: str, timeout: float = 2.0) -> dict[str, Any]:
        _ = timeout
        return {"ok": True}

    monkeypatch.setattr(lifecycle_service_module, "clear_plugin_llm_tools", _noop_clear_llm_tools)

    svc = LazyActivationService(runtime_registry=clean_global_registry)
    res = await svc.run_sweep_once(now_epoch=2000.0, now_monotonic=2000.0)

    # Stuck plugin must be skipped gracefully (no uncaught exception), host freeze gate aborted,
    # freeze veto recorded, stuck state preserved, and healthy_pid frozen in the same sweep.
    assert stuck_pid not in res["frozen"]
    assert healthy_pid in res["frozen"]
    assert stuck_host.freeze_aborted == 1
    assert stuck_host.freeze_called == 0
    assert healthy_host.freeze_called == 1
    assert clean_global_registry.get_lifecycle_state(stuck_pid) is stuck_state
    assert clean_global_registry.get_lifecycle_state(healthy_pid) is PluginLifecycleState.FROZEN
    _wake, last_veto, _fc, _wc, _ms = clean_global_registry.get_lazy_telemetry_fields(stuck_pid)
    assert isinstance(last_veto, dict)
    assert "lifecycle_transition_unavailable" in str(last_veto.get("reason", ""))


@pytest.mark.asyncio
async def test_idle_freeze_sweep_skips_lock_timeout_plugin_and_continues(
    clean_global_registry: PluginRuntimeRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """TimeoutError while entering FREEZING for one candidate must not abort the rest of the sweep."""
    from plugin.server.application.runtime import lazy_activation_service as lazy_mod

    class _IdleFreezeHost(_WeakHost):
        def __init__(self, plugin_id: str) -> None:
            super().__init__(plugin_id)
            self.in_flight_count = 0
            self.freeze_aborted = 0
            self.freeze_called = 0

        def idle_seconds(self, _now: float | None = None) -> float:
            return 999.0

        async def can_freeze(self, timeout: float = 5.0) -> dict[str, Any]:
            _ = timeout
            return {"allow": True}

        def try_begin_freeze(self) -> bool:
            return True

        def abort_freeze(self) -> None:
            self.freeze_aborted += 1

        async def freeze(self, timeout: float = 5.0) -> dict[str, Any]:
            _ = timeout
            self.freeze_called += 1
            return {"success": True}

    timeout_pid = "a_lock_timeout_p"
    healthy_pid = "z_lock_healthy_p"
    meta_template = {
        "runtime_enabled": True,
        "runtime_auto_start": True,
        "runtime_activation": "on_demand",
        "runtime_idle_freeze_seconds": 60,
        "entries_preview": [
            {
                "id": "ping",
                "name": "Ping",
                "input_schema": {"type": "object", "properties": {}},
            }
        ],
    }
    clean_global_registry.register_plugin_meta(timeout_pid, {"id": timeout_pid, **meta_template})
    clean_global_registry.register_plugin_meta(healthy_pid, {"id": healthy_pid, **meta_template})

    timeout_host = _IdleFreezeHost(timeout_pid)
    healthy_host = _IdleFreezeHost(healthy_pid)
    clean_global_registry.attach_host(timeout_pid, timeout_host)
    clean_global_registry.attach_host(healthy_pid, healthy_host)

    orig_begin_freeze = clean_global_registry.begin_freeze

    def _flaky_begin_freeze(pid: str, *args: Any, **kwargs: Any):
        if pid == timeout_pid:
            raise TimeoutError("simulated lock timeout")
        return orig_begin_freeze(pid, *args, **kwargs)

    monkeypatch.setattr(clean_global_registry, "begin_freeze", _flaky_begin_freeze)
    monkeypatch.setattr(lazy_mod, "is_autostart_approved", lambda _pid: True)
    monkeypatch.setattr(lazy_mod, "get_autostart_pending_snapshot_status", lambda: (frozenset(), True))
    monkeypatch.setattr(lazy_mod, "_get_denied_plugin_ids", lambda _pids: frozenset())
    monkeypatch.setattr(lazy_mod, "_has_registered_llm_tools_sync", lambda _pid: False)
    monkeypatch.setattr(lazy_mod, "_has_active_runs_for_plugin", lambda _pid: False)

    async def _noop_clear_llm_tools(_pid: str, timeout: float = 2.0) -> dict[str, Any]:
        _ = timeout
        return {"ok": True}

    monkeypatch.setattr(lifecycle_service_module, "clear_plugin_llm_tools", _noop_clear_llm_tools)

    svc = LazyActivationService(runtime_registry=clean_global_registry)
    res = await svc.run_sweep_once(now_epoch=2000.0, now_monotonic=2000.0)

    assert timeout_pid not in res["frozen"]
    assert healthy_pid in res["frozen"]
    assert timeout_host.freeze_aborted == 1
    assert healthy_host.freeze_called == 1
    assert clean_global_registry.get_lifecycle_state(timeout_pid) is PluginLifecycleState.RUNNING
    assert clean_global_registry.get_lifecycle_state(healthy_pid) is PluginLifecycleState.FROZEN


def test_unregister_plugin_preserves_manual_stop_for_restored_builtin_unless_reset(
    clean_global_registry: PluginRuntimeRegistry,
) -> None:
    """Uninstalling a user override that restores a builtin preserves manual-stop intent by default."""
    pid = "restored_builtin_p"
    clean_global_registry.register_plugin_meta(pid, {"id": pid, "runtime_activation": "on_demand"})
    clean_global_registry.begin_stop(pid, manual=True)
    assert clean_global_registry.is_manually_stopped(pid) is True
    stop_gen_before = clean_global_registry.get_record(pid).stop_generation  # type: ignore[union-attr]

    # Uninstall transaction removes runtime metadata via _default_remove_runtime_metadata -> unregister_plugin.
    transaction_module._default_remove_runtime_metadata(pid)
    assert clean_global_registry.get_lifecycle_state(pid) is PluginLifecycleState.UNLOADED
    assert clean_global_registry.is_manually_stopped(pid) is True
    rec_after_unreg = clean_global_registry.get_record(pid)
    assert rec_after_unreg is not None
    assert rec_after_unreg.stop_generation > stop_gen_before

    # Registry refresh discovers the restored builtin copy; auto-wake MUST stay blocked.
    clean_global_registry.register_plugin_meta(pid, {"id": pid, "runtime_activation": "on_demand"})
    assert clean_global_registry.is_manually_stopped(pid) is True
    with pytest.raises(LifecycleGenerationConflictError):
        clean_global_registry.begin_start(pid, expected_stop_generation=rec_after_unreg.stop_generation)

    # Explicit reset_manual_stop=True clears the manual-stop flag when desired.
    clean_global_registry.unregister_plugin(pid, reset_manual_stop=True)
    assert clean_global_registry.is_manually_stopped(pid) is False
    assert clean_global_registry.check_state_consistency() == []


@pytest.mark.asyncio
async def test_start_plugin_failure_records_failed_state_and_last_error(
    clean_global_registry: PluginRuntimeRegistry,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Startup timeout or post-registration failure must leave FAILED with non-empty last_error (not STOPPED)."""
    PluginHostContract = lifecycle_service_module.PluginHostContract

    class _FailStartHost:
        def __init__(self, plugin_id: str, *, fail_on_start: bool) -> None:
            self.plugin_id = plugin_id
            self.isolation_mode = "isolated"
            self.pool_id = None
            self.config_path = tmp_path / plugin_id / "plugin.toml"
            self.process = SimpleNamespace(pid=7777, is_alive=lambda: True, exitcode=None)
            self._fail_on_start = fail_on_start
            self.shutdown_calls = 0

        def is_alive(self) -> bool:
            return True

        async def start(self, **_kw: Any) -> dict[str, Any]:
            if self._fail_on_start:
                raise TimeoutError("handshake timed out")
            return {"success": True}

        async def shutdown(self, timeout: float = 1.0) -> None:
            _ = timeout
            self.shutdown_calls += 1

        async def trigger(self, entry_id: str, args: dict[str, Any], timeout: float | None = None) -> Any:
            _ = (entry_id, args, timeout)
            return None

        async def trigger_custom_event(
            self, event_type: str, event_id: str, args: dict[str, Any], timeout: float = 5.0
        ) -> Any:
            _ = (event_type, event_id, args, timeout)
            return None

    for pid in ("timeout_start_p", "post_reg_fail_p"):
        pdir = tmp_path / pid
        pdir.mkdir(parents=True, exist_ok=True)
        (pdir / "plugin.toml").write_text(
            f'[plugin]\nid = "{pid}"\nname = "{pid}"\nversion = "1.0.0"\n'
            f'entry = "plugins.{pid}:DemoPlugin"\n\n'
            '[plugin_runtime]\nenabled = true\nauto_start = true\n',
            encoding="utf-8",
        )
        clean_global_registry.register_plugin_meta(
            pid,
            {"id": pid, "name": pid, "config_path": str(pdir / "plugin.toml")},
        )

    assert isinstance(_FailStartHost("timeout_start_p", fail_on_start=True), PluginHostContract)

    created_hosts: dict[str, _FailStartHost] = {}

    def _fake_create_host(plugin_id: str, **_kw: Any) -> _FailStartHost:
        h = _FailStartHost(plugin_id, fail_on_start=(plugin_id == "timeout_start_p"))
        created_hosts[plugin_id] = h
        return h

    fake_isolated = SimpleNamespace(entries_preview=[], entries=[], handlers={})
    monkeypatch.setattr(lifecycle_service_module, "create_plugin_host", _fake_create_host)
    monkeypatch.setattr(lifecycle_service_module, "_read_packaged_isolated_metadata", lambda *_a, **_kw: fake_isolated)
    monkeypatch.setattr(lifecycle_service_module, "install_isolated_plugin_metadata", lambda *_a, **_kw: None)
    monkeypatch.setattr(lifecycle_service_module, "_configure_plugin_host_before_start", lambda *_a, **_kw: asyncio.sleep(0))
    monkeypatch.setattr(lifecycle_service_module, "reconcile_permission_source", lambda _pid: None)
    monkeypatch.setattr(
        lifecycle_service_module,
        "resolve_plugin_config_from_path",
        lambda *_a, base_config=None, **_kw: {"warnings": [], "effective_config": base_config or {}},
    )
    monkeypatch.setattr(lifecycle_service_module, "get_runtime_override", lambda _k: None)
    monkeypatch.setattr(lifecycle_service_module, "get_runtime_auto_start_override", lambda _k: None)
    monkeypatch.setattr(lifecycle_service_module, "_project_source_dir_sync", lambda _pid: None)
    monkeypatch.setattr(lifecycle_service_module, "permission_push_service", SimpleNamespace(push_soon=lambda _pid: False))

    async def _failing_push_permissions(_pid: str, _host: Any) -> None:
        raise RuntimeError("permission push boom")

    monkeypatch.setattr(lifecycle_service_module, "push_permissions", _failing_push_permissions)

    svc = lifecycle_service_module.PluginLifecycleService()

    # Subcase 1: handshake TimeoutError during start() -> FAILED with error message.
    with pytest.raises(ServerDomainError) as exc1:
        await svc.start_plugin("timeout_start_p")
    assert exc1.value.code == "PLUGIN_START_FAILED"
    rec1 = clean_global_registry.get_record("timeout_start_p")
    assert rec1 is not None
    assert rec1.state is PluginLifecycleState.FAILED
    assert "handshake timed out" in str(rec1.last_error or "")
    assert created_hosts["timeout_start_p"].shutdown_calls == 1

    # Subcase 2: post-registration failure (push_permissions raises after attach_host) -> FAILED with error message.
    with pytest.raises(ServerDomainError) as exc2:
        await svc.start_plugin("post_reg_fail_p")
    assert exc2.value.code == "PLUGIN_START_FAILED"
    rec2 = clean_global_registry.get_record("post_reg_fail_p")
    assert rec2 is not None
    assert rec2.state is PluginLifecycleState.FAILED
    assert "permission push boom" in str(rec2.last_error or "")
    assert created_hosts["post_reg_fail_p"].shutdown_calls == 1
    assert clean_global_registry.check_state_consistency() == []


@pytest.mark.asyncio
async def test_shared_host_unload_tenant_finalizes_stopping_to_stopped_or_failed(
    clean_global_registry: PluginRuntimeRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """SharedWorkerPool._unload_tenant_impl must never leave a hostless tenant stuck in STOPPING."""
    from plugin.core import shared_host as shared_host_mod

    pid = "shared_unload_finalize_p"
    clean_global_registry.register_plugin_meta(pid, {"id": pid})
    pool = shared_host_mod.SharedWorkerPool("pool_finalize", manager=shared_host_mod.get_shared_host_manager())

    host = SimpleNamespace(
        plugin_id=pid,
        plugin_version="1.0.0",
        install_channel="user",
        _worker_gen=1,
        _loaded_worker_gen=1,
        _remote_unload_proc=SimpleNamespace(is_alive=lambda: False),
    )
    pool._worker_gen = 1
    pool._process = host._remote_unload_proc
    pool._tenants[pid] = host  # type: ignore[assignment]
    pool._bind_tenant_execution_handle(pid, host, pool_id=pool.pool_id, target_state=PluginLifecycleState.STARTING)
    assert clean_global_registry.get_lifecycle_state(pid) is PluginLifecycleState.STARTING

    # Simulate LOAD_PLUGIN failure where host was never attached to plugin_hosts, then unload_tenant runs.
    res = await pool._unload_tenant_impl(host)  # type: ignore[arg-type]
    assert res is not None and res["success"] is True
    assert clean_global_registry.get_lifecycle_state(pid) is PluginLifecycleState.STOPPED
    rec = clean_global_registry.get_record(pid)
    assert rec is not None and rec.execution_handle is None

    # Subsequent detach_host(expected_host=host) is a safe no-op and state stays STOPPED (not STOPPING).
    clean_global_registry.detach_host(pid, expected_host=host)
    assert clean_global_registry.get_lifecycle_state(pid) is PluginLifecycleState.STOPPED

    # Also test active-worker UNLOAD_PLUGIN path (non-mismatch) finalizing cleanly to STOPPED.
    live_proc = SimpleNamespace(is_alive=lambda: True)
    host2 = SimpleNamespace(
        plugin_id=pid,
        plugin_version="1.0.0",
        install_channel="user",
        _worker_gen=2,
        _loaded_worker_gen=2,
        _remote_unload_proc=live_proc,
    )
    pool._worker_gen = 2
    pool._process = live_proc
    pool._control_transport = object()  # type: ignore[assignment]
    pool._tenants[pid] = host2  # type: ignore[assignment]
    pool._bind_tenant_execution_handle(pid, host2, pool_id=pool.pool_id, target_state=PluginLifecycleState.STARTING)

    async def _fake_send_ctrl(cmd: str, payload: dict[str, Any], timeout: float = 5.0) -> dict[str, Any]:
        _ = (cmd, payload, timeout)
        return {"success": True, "data": {"unloaded": True, "clean": True, "lingering_threads": [], "unclean_tasks_count": 0}}

    async def _noop_stop_worker(*_a: Any, **_kw: Any) -> None:
        return None

    monkeypatch.setattr(pool, "_send_control_request", _fake_send_ctrl)
    monkeypatch.setattr(pool, "_stop_worker_locked", _noop_stop_worker)

    res2 = await pool._unload_tenant_impl(host2)  # type: ignore[arg-type]
    assert res2 is not None and res2["success"] is True
    assert clean_global_registry.get_lifecycle_state(pid) is PluginLifecycleState.STOPPED
    assert clean_global_registry.check_state_consistency() == []


def test_crashed_or_failed_plugin_survives_unrelated_metadata_updates(
    clean_global_registry: PluginRuntimeRegistry,
) -> None:
    """Unrelated metadata updates must not erase crash/start FAILED state; fixing a load failure still promotes."""
    # Subcase 1: crashed dedicated host (mark_host_exited) survives unrelated update_plugin_meta & register_plugin_meta.
    crash_pid = "crashed_meta_update_p"
    clean_global_registry.register_plugin_meta(crash_pid, {"id": crash_pid, "runtime_auto_start": True})
    crashed_host = _WeakHost(crash_pid)
    clean_global_registry.attach_host(crash_pid, crashed_host)
    crashed_host.alive = False
    clean_global_registry.mark_host_exited(crash_pid, expected_host=crashed_host, exitcode=-9)
    assert clean_global_registry.get_lifecycle_state(crash_pid) is PluginLifecycleState.FAILED

    clean_global_registry.update_plugin_meta(
        crash_pid,
        lambda m: {**(m or {}), "runtime_auto_start": False},
    )
    rec = clean_global_registry.get_record(crash_pid)
    assert rec is not None
    assert rec.state is PluginLifecycleState.FAILED
    assert "-9" in str(rec.last_error or "")
    assert clean_global_registry.check_state_consistency() == []

    # Batch metadata refresh also preserves crash FAILED state & consistency.
    clean_global_registry.update_plugins_batch(
        lambda plugins: (
            plugins.__setitem__(crash_pid, {**plugins[crash_pid], "version": "1.0.1"}) or [crash_pid],
            [],
        )
    )
    assert clean_global_registry.get_lifecycle_state(crash_pid) is PluginLifecycleState.FAILED
    assert clean_global_registry.check_state_consistency() == []

    # Subcase 2: startup failure (hostless FAILED without runtime_load_state='failed') also survives unrelated metadata update.
    start_fail_pid = "start_fail_meta_update_p"
    clean_global_registry.register_plugin_meta(start_fail_pid, {"id": start_fail_pid})
    clean_global_registry.begin_start(start_fail_pid)
    clean_global_registry.mark_failed(start_fail_pid, error="startup boom")
    clean_global_registry.update_plugin_meta(
        start_fail_pid,
        lambda m: {**(m or {}), "runtime_auto_start": False},
    )
    rec_sf = clean_global_registry.get_record(start_fail_pid)
    assert rec_sf is not None
    assert rec_sf.state is PluginLifecycleState.FAILED
    assert rec_sf.last_error == "startup boom"

    # Subcase 3: clearing an actual metadata load failure (prev runtime_load_state='failed' -> ok, no host) promotes FAILED -> REGISTERED.
    load_fail_pid = "load_fail_recovered_p"
    clean_global_registry.register_plugin_meta(
        load_fail_pid,
        {"id": load_fail_pid, "runtime_load_state": "failed", "runtime_load_error_message": "bad toml"},
    )
    assert clean_global_registry.get_lifecycle_state(load_fail_pid) is PluginLifecycleState.FAILED
    clean_global_registry.register_plugin_meta(
        load_fail_pid,
        {"id": load_fail_pid, "runtime_load_state": "ok"},
    )
    rec_lf = clean_global_registry.get_record(load_fail_pid)
    assert rec_lf is not None
    assert rec_lf.state is PluginLifecycleState.REGISTERED
    assert rec_lf.last_error is None
    assert clean_global_registry.check_state_consistency() == []


def test_registry_attach_host_transition_error_shuts_down_spawned_host(
    clean_global_registry: PluginRuntimeRegistry,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """If attach_host raises InvalidLifecycleTransitionError in registry loader, spawned host must be shut down."""
    pid = "stuck_adapter_p"
    pdir = tmp_path / pid
    pdir.mkdir(parents=True, exist_ok=True)
    toml_path = pdir / "plugin.toml"
    toml_path.write_text(
        f'[plugin]\nid = "{pid}"\nname = "{pid}"\nversion = "1.0.0"\n'
        'type = "adapter"\nentry = "plugins.demo:Adapter"\n',
        encoding="utf-8",
    )

    # Pre-seed record stuck in STOPPING so attach_host raises InvalidLifecycleTransitionError.
    clean_global_registry.register_plugin_meta(pid, {"id": pid})
    clean_global_registry.begin_stop(pid, manual=False, has_active_host=True)
    assert clean_global_registry.get_lifecycle_state(pid) is PluginLifecycleState.STOPPING

    spawned_host = _WeakHost(pid)
    shutdown_calls: list[tuple[Any, str]] = []
    monkeypatch.setattr(
        registry_module,
        "_shutdown_host_safely",
        lambda host, _logger, plugin_id: shutdown_calls.append((host, plugin_id)),
    )
    monkeypatch.setattr(registry_module, "_register_failed_plugin", lambda *_a, **_kw: None)

    ctx = SimpleNamespace(
        toml_path=toml_path,
        conf={"plugin": {"id": pid, "name": pid, "version": "1.0.0", "entry": "plugins.demo:Adapter"}},
        pdata={"id": pid, "name": pid, "version": "1.0.0", "entry": "plugins.demo:Adapter"},
        pid=pid,
        original_pid=pid,
        entry="plugins.demo:Adapter",
        sdk_supported_str="",
        sdk_recommended_str="",
        sdk_untested_str="",
        sdk_conflicts_list=[],
        dependencies=[],
    )
    res = registry_module._load_adapter_plugin(
        ctx=ctx,
        logger=lifecycle_service_module.logger,
        process_host_factory=lambda _pid, _entry, _toml: spawned_host,
    )
    assert res is None
    assert shutdown_calls == [(spawned_host, pid)]


def test_abort_freeze_and_abort_stop_mark_failed_when_host_died_mid_operation() -> None:
    """Rolling back FREEZING/STOPPING after the host process exited must record FAILED, not RUNNING."""
    reg = PluginRuntimeRegistry()

    # Subcase 1: host dies during FREEZING -> abort_freeze marks FAILED (not RUNNING).
    reg.register_plugin_meta("dead_freeze_p", {"id": "dead_freeze_p"})
    h_freeze = _WeakHost("dead_freeze_p")
    reg.attach_host("dead_freeze_p", h_freeze)
    reg.begin_freeze("dead_freeze_p")
    h_freeze.alive = False
    h_freeze.process.exitcode = -9
    reverted_f = reg.abort_freeze("dead_freeze_p")
    assert reverted_f.state is PluginLifecycleState.FAILED
    assert reverted_f.execution_handle is None
    assert "-9" in str(reverted_f.last_error or "")
    assert reg.get_lifecycle_state_nowait("dead_freeze_p") is PluginLifecycleState.FAILED
    assert reg.check_state_consistency() == []

    # Subcase 2: host dies during STOPPING -> abort_stop marks FAILED (not RUNNING).
    reg.register_plugin_meta("dead_stop_p", {"id": "dead_stop_p"})
    h_stop = _WeakHost("dead_stop_p")
    reg.attach_host("dead_stop_p", h_stop)
    reg.begin_stop("dead_stop_p", manual=True, has_active_host=True)
    h_stop.alive = False
    h_stop.process.exitcode = 137
    reverted_s = reg.abort_stop("dead_stop_p", restore_manual_stop=False)
    assert reverted_s.state is PluginLifecycleState.FAILED
    assert reverted_s.execution_handle is None
    assert "137" in str(reverted_s.last_error or "")
    assert reverted_s.manually_stopped is False
    assert reg.check_state_consistency() == []


@pytest.mark.asyncio
async def test_idle_freeze_returns_false_without_event_when_commit_freeze_skips_state_change(
    clean_global_registry: PluginRuntimeRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If the record changed away from FREEZING mid-freeze, _freeze_idle_plugin must not emit plugin_idle_frozen."""
    from plugin.server.application.runtime import lazy_activation_service as lazy_mod

    pid = "mid_freeze_crash_p"
    clean_global_registry.register_plugin_meta(
        pid,
        {
            "id": pid,
            "runtime_enabled": True,
            "runtime_auto_start": True,
            "runtime_activation": "on_demand",
            "runtime_idle_freeze_seconds": 60,
            "entries_preview": [{"id": "ping", "name": "Ping", "input_schema": {"type": "object", "properties": {}}}],
        },
    )

    class _CrashingFreezeHost(_WeakHost):
        in_flight_count = 0

        def idle_seconds(self, _now: float | None = None) -> float:
            return 999.0

        def try_begin_freeze(self) -> bool:
            return True

        def abort_freeze(self) -> None:
            return None

        async def freeze(self, timeout: float = 5.0) -> dict[str, Any]:
            _ = timeout
            # Simulate shared tenant crashing mid-freeze: host detached and record flipped to FAILED.
            clean_global_registry.detach_host(pid, target_state=PluginLifecycleState.FAILED, error="tenant crashed")
            return {"success": True}

    host = _CrashingFreezeHost(pid)
    clean_global_registry.attach_host(pid, host)

    emitted: list[str] = []
    monkeypatch.setattr(
        lifecycle_service_module,
        "_emit_lifecycle_event",
        lambda *, event_type, **_kw: emitted.append(event_type),
    )

    async def _noop_clear_llm_tools(_pid: str, timeout: float = 2.0) -> dict[str, Any]:
        _ = timeout
        cleanup_calls.append("llm_tools")
        return {"ok": True}

    cleanup_calls: list[str] = []
    monkeypatch.setattr(
        lifecycle_service_module,
        "_remove_event_handlers_sync",
        lambda _pid: cleanup_calls.append("handlers"),
    )
    monkeypatch.setattr(lifecycle_service_module, "clear_plugin_llm_tools", _noop_clear_llm_tools)
    monkeypatch.setattr(lazy_mod, "is_lazy_standby_eligible", lambda *_a, **_kw: True)
    monkeypatch.setattr(lazy_mod, "resolve_activation_config", lambda *_a, **_kw: ("on_demand", 60))
    monkeypatch.setattr(lazy_mod, "_has_registered_llm_tools_sync", lambda _pid: False)
    monkeypatch.setattr(lazy_mod, "_has_active_runs_for_plugin", lambda _pid: False)

    svc = LazyActivationService(runtime_registry=clean_global_registry)
    did_freeze = await svc._freeze_idle_plugin(
        pid,
        expected_host=host,
        idle_threshold=60.0,
        now_monotonic=2000.0,
        decision=lazy_mod.CanFreezeDecision(allow=True),
    )
    assert did_freeze is False
    assert "plugin_idle_frozen" not in emitted
    assert cleanup_calls == []
    assert clean_global_registry.get_lifecycle_state(pid) is PluginLifecycleState.FAILED


@pytest.mark.asyncio
async def test_idle_freeze_rolls_back_when_commit_freeze_times_out(
    clean_global_registry: PluginRuntimeRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """TimeoutError inside commit_freeze must roll back FREEZING via abort_freeze and return False."""
    from plugin.server.application.runtime import lazy_activation_service as lazy_mod

    pid = "commit_freeze_timeout_p"
    clean_global_registry.register_plugin_meta(
        pid,
        {
            "id": pid,
            "runtime_enabled": True,
            "runtime_auto_start": True,
            "runtime_activation": "on_demand",
            "runtime_idle_freeze_seconds": 60,
            "entries_preview": [{"id": "ping", "name": "Ping", "input_schema": {"type": "object", "properties": {}}}],
        },
    )

    class _OkFreezeHost(_WeakHost):
        in_flight_count = 0

        def idle_seconds(self, _now: float | None = None) -> float:
            return 999.0

        def try_begin_freeze(self) -> bool:
            return True

        def abort_freeze(self) -> None:
            return None

        async def freeze(self, timeout: float = 5.0) -> dict[str, Any]:
            _ = timeout
            return {"success": True}

    host = _OkFreezeHost(pid)
    clean_global_registry.attach_host(pid, host)
    monkeypatch.setattr(
        clean_global_registry,
        "commit_freeze",
        lambda *_a, **_kw: (_ for _ in ()).throw(TimeoutError("hosts write lock busy")),
    )
    monkeypatch.setattr(lazy_mod, "is_lazy_standby_eligible", lambda *_a, **_kw: True)
    monkeypatch.setattr(lazy_mod, "resolve_activation_config", lambda *_a, **_kw: ("on_demand", 60))
    monkeypatch.setattr(lazy_mod, "_has_registered_llm_tools_sync", lambda _pid: False)
    monkeypatch.setattr(lazy_mod, "_has_active_runs_for_plugin", lambda _pid: False)

    svc = LazyActivationService(runtime_registry=clean_global_registry)
    did_freeze = await svc._freeze_idle_plugin(
        pid,
        expected_host=host,
        idle_threshold=60.0,
        now_monotonic=2000.0,
        decision=lazy_mod.CanFreezeDecision(allow=True),
    )
    assert did_freeze is False
    # Host is still alive & attached, so abort_freeze reverts FREEZING -> RUNNING (not stuck in FREEZING).
    assert clean_global_registry.get_lifecycle_state(pid) is PluginLifecycleState.RUNNING
    assert clean_global_registry.check_state_consistency() == []


def test_migrate_plugin_id_full_rename_preserves_manual_stop_and_scheduled_wake() -> None:
    """Full rename into a pre-existing target record preserves manually_stopped and scheduled_wake."""
    reg = PluginRuntimeRegistry()
    reg.register_plugin_meta("old_p", {"id": "old_p"})
    reg.register_plugin_meta("new_p", {"id": "new_p"})
    wake = ScheduledWakeRecord(wake_at_epoch=1234.0, wake_at_iso="2026-12-16T00:00:00+00:00", reason="alarm")
    reg.mark_manually_stopped("old_p")
    # Seed scheduled_wake on old_p to verify both fields transfer cleanly when hostless.
    with reg._lifecycle_lock:
        reg._records["old_p"].scheduled_wake = wake
    # Remove old_p metadata to exercise the full-rename branch (old_has_meta=False) with pre-existing new_p record.
    with reg.acquire_plugins_write_lock():
        reg._plugins.pop("old_p", None)

    reg.migrate_plugin_id("old_p", "new_p")
    rec_new = reg.get_record("new_p")
    assert rec_new is not None
    assert rec_new.manually_stopped is True
    assert rec_new.scheduled_wake == wake
    assert reg.check_state_consistency() == []


def _write_packaged_plugin(
    pdir: Path,
    pid: str,
    *,
    activation: str,
    auto_start: bool = True,
    source: str = "class Demo:\n    pass\n",
) -> None:
    """Write a plugin as a package ships it, with one entry known from its metadata."""
    import json
    from plugin.server.infrastructure import packaged_metadata

    pdir.mkdir(parents=True, exist_ok=True)
    (pdir / "__init__.py").write_text("", encoding="utf-8")
    (pdir / "plugin_entry.py").write_text(source, encoding="utf-8")
    lines = [
        "[plugin]",
        f'id = "{pid}"',
        f'name = "{pid}"',
        'version = "1.0.0"',
        f'entry = "plugins.{pid}.plugin_entry:Demo"',
        "",
        "[plugin_runtime]",
        "enabled = true",
        f"auto_start = {str(auto_start).lower()}",
        f'activation = "{activation}"',
    ]
    if activation == "on_demand":
        lines.append("idle_freeze_seconds = 300")
    lines.append("")
    (pdir / "plugin.toml").write_text("\n".join(lines), encoding="utf-8")
    (pdir / "plugin.meta.json").write_text(
        json.dumps(
            {
                "schema_version": packaged_metadata.PACKAGED_METADATA_SCHEMA_VERSION,
                "sdk_version": packaged_metadata.SDK_VERSION,
                "source_sha256": packaged_metadata.compute_source_sha256(pdir),
                "source_files": packaged_metadata.source_file_names(pdir)[0],
                "source_bytes": packaged_metadata.source_stat_summary(pdir).total_bytes,
                "entries": [
                    {
                        "id": "ping",
                        "name": "Ping",
                        "description": "Ping entry",
                        "input_schema": {"type": "object", "properties": {}},
                    }
                ],
                "handlers": {},
                "entry_methods": {},
                "entries_config_sha256": packaged_metadata.entries_config_digest({}, {}),
            }
        ),
        encoding="utf-8",
    )


@pytest.mark.asyncio
async def test_refresh_and_policy_override_reconcile_standby_both_directions(
    clean_global_registry: PluginRuntimeRegistry,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Manifest refresh and runtime PluginAssignmentOverride updates reconcile STANDBY <-> REGISTERED.

    Losing standby eligibility alone does not end standby: the sweep starts the plugin.
    Losing the right to start by itself does.
    """
    from plugin.core.tenant_policy_types import PluginAssignmentOverride, TenantPolicySnapshot
    from plugin.server.application.plugins import registry_service as registry_service_module
    from plugin.server.application.runtime import lazy_activation_service as lazy_mod

    plugins_root = tmp_path / "plugins"
    pid = "reconcile_standby_p"
    pdir = plugins_root / pid

    def _write_manifest(activation: str, *, auto_start: bool = True) -> None:
        _write_packaged_plugin(pdir, pid, activation=activation, auto_start=auto_start)

    class _FakePolicyStore:
        def __init__(self) -> None:
            self.overrides: dict[str, PluginAssignmentOverride] = {}

        def policy_snapshot(self) -> TenantPolicySnapshot:
            return TenantPolicySnapshot(user_overrides=dict(self.overrides))

    fake_policy = _FakePolicyStore()
    lazy_service = LazyActivationService(
        policy_store=fake_policy,  # type: ignore[arg-type]
        runtime_registry=clean_global_registry,
    )
    monkeypatch.setattr(registry_service_module, "PLUGIN_CONFIG_ROOTS", (plugins_root,))
    monkeypatch.setattr(registry_service_module, "is_autostart_approved", lambda _p: True)
    monkeypatch.setattr(lazy_mod, "is_autostart_approved", lambda _p: True)
    monkeypatch.setattr(lazy_mod, "get_autostart_pending_snapshot_status", lambda: (frozenset(), True))
    monkeypatch.setattr(lazy_mod, "_get_denied_plugin_ids", lambda _ps: frozenset())
    monkeypatch.setattr(lazy_mod, "get_lazy_activation_service", lambda: lazy_service)

    reg_service = registry_service_module.PluginRegistryService()
    lifecycle_svc = lifecycle_service_module.PluginLifecycleService()

    # 1. Start with manifest on_demand -> refresh_registry marks STANDBY.
    _write_manifest("on_demand")
    await reg_service.refresh_registry()
    assert clean_global_registry.get_lifecycle_state(pid) is PluginLifecycleState.STANDBY
    assert lazy_service.is_standby_sync(pid) is True

    assert lazy_service._outgrown_standby_ids_sync() == []

    # 2. Manifest changes on_demand -> always + refresh_plugin -> still asleep, due to be started.
    _write_manifest("always")
    await reg_service.refresh_plugin(pid)
    assert clean_global_registry.get_lifecycle_state(pid) is PluginLifecycleState.STANDBY
    assert lazy_service.is_standby_sync(pid) is True
    assert lazy_service._outgrown_standby_ids_sync() == [pid]

    # 3. Manifest changes always -> on_demand before the sweep -> plain standby again.
    _write_manifest("on_demand")
    await reg_service.refresh_plugin(pid)
    assert clean_global_registry.get_lifecycle_state(pid) is PluginLifecycleState.STANDBY
    assert lazy_service.is_standby_sync(pid) is True
    assert lazy_service._outgrown_standby_ids_sync() == []

    # 4. User override flips on_demand -> always -> reload_plugin(only_if_running=True) leaves it due to start;
    #    turning auto-start off then demotes it to REGISTERED.
    fake_policy.overrides[pid] = PluginAssignmentOverride(plugin_id=pid, activation_mode="always")
    skip_res = await lifecycle_svc.reload_plugin(pid, only_if_running=True)
    assert skip_res["skipped"] is True
    assert clean_global_registry.get_lifecycle_state(pid) is PluginLifecycleState.STANDBY
    assert lazy_service._outgrown_standby_ids_sync() == [pid]
    _write_manifest("on_demand", auto_start=False)
    await reg_service.refresh_plugin(pid)
    assert clean_global_registry.get_lifecycle_state(pid) is PluginLifecycleState.REGISTERED
    assert lazy_service.is_standby_sync(pid) is False
    assert lazy_service._outgrown_standby_ids_sync() == []

    # 5. User override flips always -> on_demand (manifest changed to always) -> reload_plugin promotes to STANDBY.
    _write_manifest("always")
    await reg_service.refresh_plugin(pid)
    fake_policy.overrides[pid] = PluginAssignmentOverride(plugin_id=pid, activation_mode="on_demand")
    skip_res2 = await lifecycle_svc.reload_plugin(pid, only_if_running=True)
    assert skip_res2["skipped"] is True
    assert clean_global_registry.get_lifecycle_state(pid) is PluginLifecycleState.STANDBY
    assert lazy_service.is_standby_sync(pid) is True
    assert clean_global_registry.check_state_consistency() == []


@pytest.mark.parametrize("asleep_by", ["startup_deferral", "idle_freeze"])
def test_awaits_wake_covers_both_ways_to_sleep_and_ends_with_autostart(asleep_by: str) -> None:
    def _asleep() -> PluginRuntimeRegistry:
        reg = PluginRuntimeRegistry()
        reg.register_plugin_meta("p", {"id": "p", "runtime_auto_start": True})
        assert reg.awaits_wake("p") is False
        if asleep_by == "startup_deferral":
            reg.mark_standby_plugins(("p",))
        else:
            host = _WeakHost("p")
            reg.attach_host("p", host)
            reg.begin_freeze("p")
            reg.commit_freeze("p", expected_host=host)
        assert reg.awaits_wake("p") is True
        return reg

    reg = _asleep()
    reg.mark_standby_plugins((), demote_ids=("p",))
    assert reg.get_lifecycle_state("p") is PluginLifecycleState.REGISTERED
    assert reg.awaits_wake("p") is False

    reg = _asleep()
    reg.update_plugin_meta("p", lambda meta: {**(meta or {}), "runtime_auto_start": False})
    assert reg.get_lifecycle_state("p") is PluginLifecycleState.REGISTERED
    assert reg.awaits_wake("p") is False

    # The user's own freeze is not a nap: only the user ends it.
    reg = _asleep()
    reg.mark_plugin_frozen("p")
    assert reg.awaits_wake("p") is False
    assert reg.awaits_wake("unknown") is False


@pytest.mark.asyncio
async def test_upgrade_that_ends_standby_starts_the_new_version(
    clean_global_registry: PluginRuntimeRegistry,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """The install transaction restarts only running plugins, so a sleeping one is the sweep's to start."""
    from plugin.server.application.plugins import registry_service as registry_service_module
    from plugin.server.application.plugins.code_catalog import PluginCodeCatalog
    from plugin.server.application.runtime import lazy_activation_service as lazy_mod

    pid = "sleeping_upgrade_p"
    plugins_root = tmp_path / "plugins"
    plugins_root.mkdir()
    monkeypatch.setattr(registry_service_module, "PLUGIN_CONFIG_ROOTS", (plugins_root,))
    monkeypatch.setattr(lazy_mod, "_get_denied_plugin_ids", lambda _ps: frozenset())
    lazy_service = LazyActivationService(runtime_registry=clean_global_registry)
    monkeypatch.setattr(lazy_mod, "get_lazy_activation_service", lambda: lazy_service)
    started_from: list[Path] = []

    async def _start(_self: Any, plugin_id: str, *_args: Any, **kwargs: Any) -> dict[str, object]:
        assert kwargs["autostart"] is True
        started_from.append(Path(global_state.plugins[plugin_id]["config_path"]).parent)
        clean_global_registry.attach_host(plugin_id, _WeakHost(plugin_id))
        return {"success": True, "plugin_id": plugin_id}

    monkeypatch.setattr(
        lifecycle_service_module.PluginLifecycleService, "_start_plugin_under_lock", _start
    )

    async def _install(source: str) -> Any:
        async def _prepare(new_dir: Path) -> dict[str, Any]:
            _write_packaged_plugin(new_dir, pid, activation="on_demand", source=source)
            return {}

        return await transaction_module.PluginInstallationTransaction(
            catalog=PluginCodeCatalog(user_exec_root=plugins_root, builtin_root=tmp_path / "builtin"),
            dependencies_pending_fn=lambda *_a, **_kw: False,
            check_root_separation=False,
        ).install_or_replace(
            transaction_module.InstallTransactionRequest(
                plugin_id=pid, channel="market", migrate_profiles=False, autostart_approved=True
            ),
            prepare_payload=_prepare,
        )

    await _install("class Demo:\n    pass\n")
    assert clean_global_registry.get_lifecycle_state(pid) is PluginLifecycleState.STANDBY
    assert (await lazy_service.run_sweep_once())["woken"] == []

    upgraded = await _install(
        "class Demo:\n    @llm_tool(name='search')\n    async def search(self): pass\n"
    )
    assert upgraded.restarted is False
    assert started_from == []

    assert (await lazy_service.run_sweep_once())["woken"] == [pid]
    assert started_from == [upgraded.plugin_dir]
    assert clean_global_registry.get_lifecycle_state(pid) is PluginLifecycleState.RUNNING


# ── Post-merge #4936 & #4929 cleanup regression tests ───────────────────────


def test_snapshot_and_restore_global_state_preserves_frozen_states_and_lock_bearing_hosts(
    clean_global_registry: PluginRuntimeRegistry,
) -> None:
    """clean_global_registry snapshot/restore preserves _frozen_states and lock-bearing hosts without deepcopy errors."""
    class _LockBearingHost(_WeakHost):
        def __init__(self, plugin_id: str) -> None:
            super().__init__(plugin_id)
            self._internal_lock = threading.Lock()

    pid = "lock_host_p"
    frozen_pid = "frozen_bytes_p"
    host = _LockBearingHost(pid)

    clean_global_registry.register_plugin_meta(pid, {"id": pid, "name": "Lock Host"})
    clean_global_registry.attach_host(pid, host)
    # Warm hosts snapshot cache so _snapshot_cache["hosts"]["data"] also holds the lock-bearing host.
    assert global_state.get_plugin_hosts_snapshot_cached(timeout=1.0)[pid] is host

    clean_global_registry.register_plugin_meta(frozen_pid, {"id": frozen_pid})
    clean_global_registry.mark_plugin_frozen(frozen_pid)
    global_state.save_frozen_state_memory(frozen_pid, b"saved-bytes")

    saved = _snapshot_global_state()
    try:
        clean_global_registry.clear_all(clear_lazy_state=True)
        assert global_state.get_frozen_state_memory(frozen_pid) is None
        assert global_state.plugin_hosts == {}
    finally:
        _restore_global_state(saved)

    assert global_state.plugin_hosts[pid] is host
    rec = clean_global_registry.get_record(pid)
    assert rec is not None and rec.execution_handle is host
    assert global_state._snapshot_cache["hosts"]["data"][pid] is host
    assert global_state.get_frozen_state_memory(frozen_pid) == b"saved-bytes"
    assert clean_global_registry.check_state_consistency() == []


@pytest.mark.parametrize(
    "removal_path",
    (
        "update_plugin_meta_remove",
        "pop_plugin_meta_locked",
        "update_plugins_batch",
        "unregister_meta_only",
    ),
)
def test_exited_attached_host_meta_removal_preserves_failed_state_and_consistency(
    removal_path: str,
) -> None:
    """Removing stale metadata for an exited-but-attached host must keep FAILED and never write UNLOADED."""
    reg = PluginRuntimeRegistry()
    pid = f"exited_{removal_path}"
    host = _WeakHost(pid)
    reg.register_plugin_meta(pid, {"id": pid, "name": pid})
    reg.attach_host(pid, host)
    host.alive = False
    exited_rec = reg.mark_host_exited(pid, expected_host=host, exitcode=137)
    assert exited_rec is not None
    assert exited_rec.state is PluginLifecycleState.FAILED
    assert exited_rec.execution_handle is None
    assert pid in reg.plugin_hosts
    expected_error = exited_rec.last_error

    # Also verify a hostless FAILED plugin removed on the same path still transitions to UNLOADED.
    hostless_pid = f"hostless_{removal_path}"
    reg.register_plugin_meta(
        hostless_pid,
        {"id": hostless_pid, "runtime_load_state": "failed", "runtime_load_error_message": "bad import"},
    )
    assert reg.get_lifecycle_state(hostless_pid) is PluginLifecycleState.FAILED
    assert hostless_pid not in reg.plugin_hosts

    def _remove_meta(target_pid: str) -> None:
        if removal_path == "update_plugin_meta_remove":
            changed, _snap = reg.update_plugin_meta(target_pid, lambda _m: None, remove_if_none=True)
            assert changed is True
        elif removal_path == "pop_plugin_meta_locked":
            with reg.acquire_plugins_write_lock():
                popped = reg.pop_plugin_meta_locked(target_pid)
            assert popped is not None
        elif removal_path == "update_plugins_batch":
            def _prune(plugins_map: dict[str, dict[str, Any]]) -> tuple[list[str], list[str]]:
                plugins_map.pop(target_pid, None)
                return [], [target_pid]

            _upd, removed = reg.update_plugins_batch(_prune)
            assert removed == [target_pid]
        else:
            res = reg.unregister_plugin(
                target_pid,
                remove_meta=True,
                remove_host=False,
                remove_handlers=False,
            )
            assert res["removed_meta"] is True

    _remove_meta(pid)
    _remove_meta(hostless_pid)

    assert pid not in reg.plugins
    assert pid in reg.plugin_hosts
    rec_after = reg.get_record(pid)
    assert rec_after is not None
    assert rec_after.state is PluginLifecycleState.FAILED
    assert rec_after.last_error == expected_error
    assert reg.get_lifecycle_state(hostless_pid) is PluginLifecycleState.UNLOADED
    assert reg.check_state_consistency() == []

    # Subsequent host cleanup keeps registry consistent.
    assert reg.detach_host(pid, expected_host=host) is host
    assert reg.check_state_consistency() == []


@pytest.mark.asyncio
async def test_refresh_registry_stale_meta_with_exited_host_preserves_failed_consistency(
    clean_global_registry: PluginRuntimeRegistry,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Registry refresh removes stale metadata for an exited host without clobbering FAILED -> UNLOADED."""
    from plugin.server.application.plugins import registry_service as registry_service_module

    empty_root = tmp_path / "plugins"
    empty_root.mkdir(parents=True, exist_ok=True)
    missing_toml = empty_root / "crashed_gone" / "plugin.toml"
    pid = "crashed_gone"
    exited_host = _WeakHost(pid)

    clean_global_registry.register_plugin_meta(
        pid,
        {"id": pid, "name": "Crashed Gone", "config_path": str(missing_toml.resolve())},
    )
    clean_global_registry.attach_host(pid, exited_host)
    exited_host.alive = False
    exited_rec = clean_global_registry.mark_host_exited(pid, expected_host=exited_host, exitcode=1)
    assert exited_rec is not None and exited_rec.state is PluginLifecycleState.FAILED

    monkeypatch.setattr(registry_service_module, "PLUGIN_CONFIG_ROOTS", (empty_root,))
    service = registry_service_module.PluginRegistryService()
    result = await service.refresh_registry()

    assert result["removed"] == [pid]
    assert result["removed_running"] == []
    assert pid not in global_state.plugins
    assert pid in global_state.plugin_hosts
    assert clean_global_registry.get_lifecycle_state(pid) is PluginLifecycleState.FAILED
    assert clean_global_registry.check_state_consistency() == []


def test_load_failed_recovery_does_not_overwrite_failed_when_exited_host_attached() -> None:
    """Clearing runtime_load_state='failed' must not turn FAILED -> REGISTERED while an exited host stays attached."""
    reg = PluginRuntimeRegistry()
    pid = "failed_with_dead_host"
    host = _WeakHost(pid)

    reg.register_plugin_meta(pid, {"id": pid, "runtime_load_state": "failed"})
    reg.attach_host(pid, host)
    host.alive = False
    reg.mark_host_exited(pid, expected_host=host, exitcode=9)
    assert reg.get_lifecycle_state(pid) is PluginLifecycleState.FAILED
    assert pid in reg.plugin_hosts

    # 1. register_plugin_meta clears runtime_load_state="failed" -> must remain FAILED.
    reg.register_plugin_meta(pid, {"id": pid, "name": "Recovered"})
    assert reg.get_lifecycle_state(pid) is PluginLifecycleState.FAILED
    assert reg.check_state_consistency() == []

    # 2. update_plugin_meta clears runtime_load_state="failed" -> must remain FAILED.
    reg.register_plugin_meta(pid, {"id": pid, "runtime_load_state": "failed"})
    reg.update_plugin_meta(pid, lambda _m: {"id": pid, "name": "Recovered2"})
    assert reg.get_lifecycle_state(pid) is PluginLifecycleState.FAILED
    assert reg.check_state_consistency() == []

    # 3. update_plugins_batch clears runtime_load_state="failed" -> must remain FAILED.
    reg.register_plugin_meta(pid, {"id": pid, "runtime_load_state": "failed"})

    def _recover_batch(plugins_map: dict[str, dict[str, Any]]) -> tuple[list[str], list[str]]:
        plugins_map[pid] = {"id": pid, "name": "Recovered3"}
        return [pid], []

    reg.update_plugins_batch(_recover_batch)
    assert reg.get_lifecycle_state(pid) is PluginLifecycleState.FAILED
    assert reg.check_state_consistency() == []


def test_registry_post_attach_exception_detaches_and_shuts_down_host(
    clean_global_registry: PluginRuntimeRegistry,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A post-attach_host failure inside registry loader must detach the host, shut it down, and keep state consistent."""
    # Subcase 1: _load_adapter_plugin raises after attach_host succeeds.
    adapter_pid = "adapter_post_attach_fail"
    adapter_dir = tmp_path / adapter_pid
    adapter_dir.mkdir(parents=True, exist_ok=True)
    adapter_toml = adapter_dir / "plugin.toml"
    adapter_toml.write_text(
        f'[plugin]\nid = "{adapter_pid}"\nname = "{adapter_pid}"\nversion = "1.0.0"\n'
        'type = "adapter"\nentry = "plugins.demo:Adapter"\n',
        encoding="utf-8",
    )
    adapter_host = _WeakHost(adapter_pid)
    shutdown_calls: list[tuple[Any, str]] = []
    failed_calls: list[str] = []

    monkeypatch.setattr(
        registry_module,
        "_shutdown_host_safely",
        lambda host, _logger, plugin_id: shutdown_calls.append((host, plugin_id)),
    )
    monkeypatch.setattr(
        registry_module,
        "notify_plugin_status_available",
        lambda: (_ for _ in ()).throw(RuntimeError("notify failed after attach")),
    )
    monkeypatch.setattr(
        registry_module,
        "_register_failed_plugin",
        lambda _ctx, _logger, *, plugin_id, **_kw: failed_calls.append(plugin_id),
    )

    ctx = SimpleNamespace(
        toml_path=adapter_toml,
        conf={"plugin": {"id": adapter_pid, "name": adapter_pid, "version": "1.0.0", "entry": "plugins.demo:Adapter"}},
        pdata={"id": adapter_pid, "name": adapter_pid, "version": "1.0.0", "entry": "plugins.demo:Adapter"},
        pid=adapter_pid,
        original_pid=adapter_pid,
        entry="plugins.demo:Adapter",
        sdk_supported_str="",
        sdk_recommended_str="",
        sdk_untested_str="",
        sdk_conflicts_list=[],
        dependencies=[],
    )
    res = registry_module._load_adapter_plugin(
        ctx=ctx,
        logger=lifecycle_service_module.logger,
        process_host_factory=lambda _pid, _entry, _toml: adapter_host,
    )
    assert res is None
    assert adapter_pid not in global_state.plugin_hosts
    assert shutdown_calls == [(adapter_host, adapter_pid)]
    assert failed_calls == [adapter_pid]
    assert clean_global_registry.get_lifecycle_state(adapter_pid) is PluginLifecycleState.FAILED
    assert clean_global_registry.check_state_consistency() == []

    # Subcase 2: load_plugins_from_dir regular plugin raises after attach_host succeeds.
    reg_pid = "regular_post_attach_fail"
    plugins_root = tmp_path / "plugins_root"
    reg_dir = plugins_root / reg_pid
    reg_dir.mkdir(parents=True, exist_ok=True)
    (reg_dir / "__init__.py").write_text("", encoding="utf-8")
    (reg_dir / "mod.py").write_text("class DummyPlugin:\n    pass\n", encoding="utf-8")
    (reg_dir / "plugin.toml").write_text(
        f'[plugin]\nid = "{reg_pid}"\nname = "{reg_pid}"\nversion = "1.0.0"\n'
        f'entry = "mod:DummyPlugin"\n\n[plugin_runtime]\nenabled = true\nauto_start = true\n',
        encoding="utf-8",
    )
    reg_host = _WeakHost(reg_pid)
    shutdown_calls.clear()
    failed_calls.clear()

    class _DummyPluginClass:
        input_schema: dict[str, Any] = {"type": "object", "properties": {}}

    monkeypatch.setattr(
        registry_module,
        "_import_plugin_entry_module",
        lambda _mod, _toml, _logger: SimpleNamespace(DummyPlugin=_DummyPluginClass),
    )
    monkeypatch.setattr(registry_module, "scan_static_metadata", lambda *_a, **_kw: None)

    registry_module.load_plugins_from_toml(
        plugins_root,
        lifecycle_service_module.logger,
        process_host_factory=lambda _pid, _entry, _toml: reg_host,
    )
    assert reg_pid not in global_state.plugin_hosts
    assert shutdown_calls == [(reg_host, reg_pid)]
    assert failed_calls == [reg_pid]
    assert clean_global_registry.get_lifecycle_state(reg_pid) is PluginLifecycleState.FAILED
    assert clean_global_registry.check_state_consistency() == []


def test_update_plugins_batch_and_meta_hosts_lock_timeout_leaves_state_unchanged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Hosts read-lock timeout must reject batch/meta writes before mutating self._plugins."""
    reg = PluginRuntimeRegistry()
    pid_batch = "batch_timeout_p"
    pid_meta = "meta_timeout_p"
    reg.register_plugin_meta(pid_batch, {"id": pid_batch, "name": pid_batch})
    reg.register_plugin_meta(
        pid_meta,
        {"id": pid_meta, "name": pid_meta, "runtime_load_state": "failed"},
        target_state=PluginLifecycleState.FAILED,
        error="load failed",
    )
    assert reg.get_plugins_snapshot_cached(timeout=1.0)
    plugins_cache_ts = reg._snapshot_cache["plugins"]["timestamp"]
    assert plugins_cache_ts > 0.0
    assert reg.check_state_consistency() == []

    import sys

    state_mod = sys.modules["plugin.core.state"]
    monkeypatch.setattr(state_mod, "DEFAULT_LOCK_TIMEOUT", 0.02)

    acquired = threading.Event()
    release = threading.Event()

    def _hold_hosts_write() -> None:
        assert reg._plugin_hosts_rwlock.acquire_write(timeout=2.0)
        try:
            acquired.set()
            release.wait(timeout=5.0)
        finally:
            reg._plugin_hosts_rwlock.release_write()

    holder = threading.Thread(target=_hold_hosts_write, daemon=True)
    holder.start()
    assert acquired.wait(timeout=2.0)
    try:
        batch_mutator_called = False

        def _prune(plugins_map: dict[str, dict[str, Any]]) -> tuple[list[str], list[str]]:
            nonlocal batch_mutator_called
            batch_mutator_called = True
            plugins_map.pop(pid_batch, None)
            return [], [pid_batch]

        with pytest.raises(TimeoutError):
            reg.update_plugins_batch(_prune)

        assert batch_mutator_called is False
        assert pid_batch in reg.plugins
        assert reg.get_lifecycle_state(pid_batch) is PluginLifecycleState.REGISTERED
        assert reg._snapshot_cache["plugins"]["timestamp"] == plugins_cache_ts

        meta_updater_called = False

        def _in_place_recover(raw_meta: dict[str, Any] | None) -> dict[str, Any] | None:
            nonlocal meta_updater_called
            meta_updater_called = True
            assert isinstance(raw_meta, dict)
            raw_meta.pop("runtime_load_state", None)
            return raw_meta

        with pytest.raises(TimeoutError):
            reg.update_plugin_meta(pid_meta, _in_place_recover)

        assert meta_updater_called is False
        assert reg.plugins[pid_meta].get("runtime_load_state") == "failed"
        assert reg.get_lifecycle_state(pid_meta) is PluginLifecycleState.FAILED
        assert reg._snapshot_cache["plugins"]["timestamp"] == plugins_cache_ts
    finally:
        release.set()
        holder.join(timeout=2.0)

    # Once the hosts write lock is released, consistency still holds and both writes succeed.
    monkeypatch.setattr(state_mod, "DEFAULT_LOCK_TIMEOUT", 2.0)
    assert reg.check_state_consistency() == []
    _upd, removed = reg.update_plugins_batch(lambda pm: ([], [pid_batch] if pm.pop(pid_batch, None) else []))
    assert removed == [pid_batch]
    assert reg.get_lifecycle_state(pid_batch) is PluginLifecycleState.UNLOADED
    changed, _snap = reg.update_plugin_meta(
        pid_meta,
        lambda m: {k: v for k, v in (m or {}).items() if k != "runtime_load_state"},
    )
    assert changed is True
    assert reg.get_lifecycle_state(pid_meta) is PluginLifecycleState.REGISTERED
    assert reg.check_state_consistency() == []


def test_deferred_load_failure_recovery_completes_when_last_host_or_handle_detaches() -> None:
    """Deferred load-failure recovery must complete once the last host and handle detach."""
    class _DummyHost:
        def __init__(self, alive: bool = False) -> None:
            self._alive = alive

        def is_alive(self) -> bool:
            return self._alive

    reg = PluginRuntimeRegistry()

    # Subcase 1: metadata refresh clears runtime_load_state="failed" while exited host is attached,
    # then detach_host() without target_state completes recovery and enables standby transition.
    pid1 = "deferred_recover_detach"
    host1 = _DummyHost(alive=False)
    reg.register_plugin_meta(pid1, {"id": pid1, "name": pid1})
    reg.attach_host(pid1, host1)
    reg.mark_host_exited(pid1, expected_host=host1, exitcode=1, error="stale host error")
    reg.register_plugin_meta(
        pid1,
        {
            "id": pid1,
            "name": pid1,
            "runtime_load_state": "failed",
            "runtime_load_error_message": "syntax error",
        },
    )
    assert reg.get_lifecycle_state(pid1) is PluginLifecycleState.FAILED
    assert reg.get_record(pid1).last_error == "syntax error"

    reg.register_plugin_meta(pid1, {"id": pid1, "name": pid1})
    rec1 = reg.get_record(pid1)
    assert rec1 is not None
    assert rec1.state is PluginLifecycleState.FAILED
    assert rec1.last_error == "syntax error"
    assert rec1.pending_load_recovery is True
    assert reg.check_state_consistency() == []

    # Second refresh while still attached preserves pending_load_recovery.
    reg.register_plugin_meta(pid1, {"id": pid1, "name": f"{pid1}_v2"})
    rec1 = reg.get_record(pid1)
    assert rec1 is not None
    assert rec1.state is PluginLifecycleState.FAILED
    assert rec1.pending_load_recovery is True

    # Detaching the host without target_state completes recovery and clears last_error.
    assert reg.detach_host(pid1) is host1
    rec1 = reg.get_record(pid1)
    assert rec1 is not None
    assert rec1.state is PluginLifecycleState.REGISTERED
    assert rec1.last_error is None
    assert rec1.pending_load_recovery is False
    assert reg.mark_standby_plugins([pid1]) == [pid1]
    assert reg.get_lifecycle_state(pid1) is PluginLifecycleState.STANDBY
    assert reg.check_state_consistency() == []

    # Subcase 2: both plugin_hosts entry and execution_handle exist; unbinding handle first
    # must stay FAILED until the remaining host detaches.
    pid2 = "deferred_recover_both"
    host2 = _DummyHost(alive=False)
    reg.register_plugin_meta(pid2, {"id": pid2, "name": pid2})
    reg.attach_host(pid2, host2)
    reg.mark_failed(pid2, error="load failed")
    reg.register_plugin_meta(
        pid2,
        {
            "id": pid2,
            "name": pid2,
            "runtime_load_state": "failed",
            "runtime_load_error_message": "broken manifest",
        },
    )
    reg.update_plugin_meta(pid2, lambda _m: {"id": pid2, "name": pid2})
    rec2 = reg.get_record(pid2)
    assert rec2 is not None
    assert rec2.state is PluginLifecycleState.FAILED
    assert rec2.execution_handle is host2
    assert rec2.pending_load_recovery is True

    snap_after_unbind = reg.bind_execution_handle(pid2, None)
    assert snap_after_unbind.state is PluginLifecycleState.FAILED
    assert snap_after_unbind.last_error == "broken manifest"
    assert snap_after_unbind.pending_load_recovery is True

    assert reg.detach_host(pid2) is host2
    rec2 = reg.get_record(pid2)
    assert rec2 is not None
    assert rec2.state is PluginLifecycleState.REGISTERED
    assert rec2.last_error is None
    assert rec2.pending_load_recovery is False
    assert reg.check_state_consistency() == []

    # Subcase 3: only execution_handle is bound (absent from plugin_hosts); unbinding it
    # completes deferred recovery directly.
    pid3 = "deferred_recover_handle_only"
    handle3 = object()
    reg.register_plugin_meta(pid3, {"id": pid3, "name": pid3})
    reg.bind_execution_handle(pid3, handle3, mode="shared", pool_id="p1")
    reg.mark_failed(pid3, error="tenant error")
    reg.register_plugin_meta(
        pid3,
        {
            "id": pid3,
            "name": pid3,
            "runtime_load_state": "failed",
            "runtime_load_error_message": "import error",
        },
    )
    reg.update_plugins_batch(lambda pm: ([pid3], []) if pm.update({pid3: {"id": pid3, "name": pid3}}) is None else ([], []))
    rec3 = reg.get_record(pid3)
    assert rec3 is not None
    assert rec3.state is PluginLifecycleState.FAILED
    assert rec3.pending_load_recovery is True

    snap3 = reg.bind_execution_handle(pid3, None, expected_handle=handle3)
    assert snap3.state is PluginLifecycleState.REGISTERED
    assert snap3.last_error is None
    assert snap3.pending_load_recovery is False
    assert reg.check_state_consistency() == []

    # Subcase 4: detach first, then refresh still recovers immediately.
    pid4 = "direct_recover_after_detach"
    host4 = _DummyHost(alive=False)
    reg.register_plugin_meta(pid4, {"id": pid4, "name": pid4})
    reg.attach_host(pid4, host4)
    reg.mark_host_exited(pid4, expected_host=host4, exitcode=1)
    reg.register_plugin_meta(
        pid4,
        {
            "id": pid4,
            "name": pid4,
            "runtime_load_state": "failed",
            "runtime_load_error_message": "bad config",
        },
    )
    assert reg.detach_host(pid4) is host4
    assert reg.get_lifecycle_state(pid4) is PluginLifecycleState.FAILED
    reg.register_plugin_meta(pid4, {"id": pid4, "name": pid4})
    rec4 = reg.get_record(pid4)
    assert rec4 is not None
    assert rec4.state is PluginLifecycleState.REGISTERED
    assert rec4.last_error is None
    assert rec4.pending_load_recovery is False

    # Subcase 5: arming pending_load_recovery via a healthy refresh and then receiving
    # runtime_load_state="failed" again must disarm pending_load_recovery (_apply_meta_state_locked)
    # so subsequent detach stays FAILED.
    pid5 = "still_failed_after_detach"
    host5 = _DummyHost(alive=False)
    reg.register_plugin_meta(pid5, {"id": pid5, "name": pid5})
    reg.attach_host(pid5, host5)
    reg.mark_host_exited(pid5, expected_host=host5, exitcode=1)
    reg.register_plugin_meta(
        pid5,
        {
            "id": pid5,
            "name": pid5,
            "runtime_load_state": "failed",
            "runtime_load_error_message": "initial broken",
        },
    )
    reg.register_plugin_meta(pid5, {"id": pid5, "name": pid5})
    rec5_armed = reg.get_record(pid5)
    assert rec5_armed is not None
    assert rec5_armed.state is PluginLifecycleState.FAILED
    assert rec5_armed.pending_load_recovery is True
    reg.register_plugin_meta(
        pid5,
        {
            "id": pid5,
            "name": pid5,
            "runtime_load_state": "failed",
            "runtime_load_error_message": "still broken",
        },
    )
    rec5_re_failed = reg.get_record(pid5)
    assert rec5_re_failed is not None
    assert rec5_re_failed.state is PluginLifecycleState.FAILED
    assert rec5_re_failed.pending_load_recovery is False
    assert reg.detach_host(pid5) is host5
    rec5 = reg.get_record(pid5)
    assert rec5 is not None
    assert rec5.state is PluginLifecycleState.FAILED
    assert rec5.last_error == "still broken"
    assert rec5.pending_load_recovery is False

    # Subcase 6: removing metadata while host is attached disarms pending_load_recovery so
    # subsequent detach does not promote a metadata-less plugin to REGISTERED.
    pid6 = "removed_meta_cancels_deferred_recovery"
    host6 = _DummyHost(alive=False)
    reg.register_plugin_meta(pid6, {"id": pid6, "name": pid6})
    reg.attach_host(pid6, host6)
    reg.mark_host_exited(pid6, expected_host=host6, exitcode=1)
    reg.register_plugin_meta(
        pid6,
        {
            "id": pid6,
            "name": pid6,
            "runtime_load_state": "failed",
            "runtime_load_error_message": "err6",
        },
    )
    reg.register_plugin_meta(pid6, {"id": pid6, "name": pid6})
    assert reg.get_record(pid6).pending_load_recovery is True
    reg.update_plugin_meta(pid6, lambda _m: None, remove_if_none=True)
    assert reg.get_record(pid6).pending_load_recovery is False
    assert reg.detach_host(pid6) is host6
    assert reg.get_lifecycle_state(pid6) is PluginLifecycleState.FAILED
    assert reg.check_state_consistency() == []

    # Subcase 7: explicit target_state / manual / error transitions remain unchanged and
    # clear pending_load_recovery.
    pid7 = "explicit_target_overrides_deferred"
    host7 = _DummyHost(alive=False)
    reg.register_plugin_meta(pid7, {"id": pid7, "name": pid7})
    reg.attach_host(pid7, host7)
    reg.mark_host_exited(pid7, expected_host=host7, exitcode=1)
    reg.register_plugin_meta(
        pid7,
        {
            "id": pid7,
            "name": pid7,
            "runtime_load_state": "failed",
            "runtime_load_error_message": "err7",
        },
    )
    reg.register_plugin_meta(pid7, {"id": pid7, "name": pid7})
    assert reg.get_record(pid7).pending_load_recovery is True
    assert reg.detach_host(pid7, target_state=PluginLifecycleState.STOPPED) is host7
    rec7 = reg.get_record(pid7)
    assert rec7 is not None
    assert rec7.state is PluginLifecycleState.STOPPED
    assert rec7.pending_load_recovery is False

    # Subcase 8: unregister_plugin(remove_meta=False, remove_host=True) also completes recovery.
    pid8 = "unregister_host_completes_deferred"
    host8 = _DummyHost(alive=False)
    reg.register_plugin_meta(pid8, {"id": pid8, "name": pid8})
    reg.attach_host(pid8, host8)
    reg.mark_host_exited(pid8, expected_host=host8, exitcode=1)
    reg.register_plugin_meta(
        pid8,
        {
            "id": pid8,
            "name": pid8,
            "runtime_load_state": "failed",
            "runtime_load_error_message": "err8",
        },
    )
    reg.register_plugin_meta(pid8, {"id": pid8, "name": pid8})
    assert reg.get_record(pid8).pending_load_recovery is True
    res8 = reg.unregister_plugin(pid8, remove_meta=False, remove_host=True, remove_handlers=False)
    assert res8["removed_host"] is host8
    rec8 = reg.get_record(pid8)
    assert rec8 is not None
    assert rec8.state is PluginLifecycleState.REGISTERED
    assert rec8.last_error is None
    assert rec8.pending_load_recovery is False
    assert reg.check_state_consistency() == []


def test_bind_execution_handle_none_deferred_recovery_is_nonblocking_under_hosts_write_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Unbinding an execution handle under hosts write-lock contention must probe with timeout=0.

    Verifies:
    1. ``bind_execution_handle(pid, None)`` returns immediately (<< 0.2s) instead of
       blocking on ``DEFAULT_LOCK_TIMEOUT``, emits no error log, keeps ``FAILED`` +
       ``pending_load_recovery=True``, and unbinds ``execution_handle``.
    2. Once the hosts write lock releases:
       - Subsequent production-style ``detach_host(pid, expected_host=handle)``
         (as called by ``SharedPluginHost._pop_host_table_entry_sync`` after
         ``pool.detach_tenant``) self-heals via the ``expected_host`` mismatch
         branch (``existing is None and rec.execution_handle is None``), honoring
         manual-freeze -> ``FROZEN`` as well as normal -> ``REGISTERED``;
       - Unconditional ``detach_host(pid)`` and subsequent metadata refresh also
         self-heal the record to ``REGISTERED``;
       - Negative controls: ``detach_host(pid, expected_host=stale)`` with
         ``target_state`` / ``manual=True`` / ``error`` or when a newer host or
         handle is already attached MUST NOT prematurely recover or clobber state.
    3. ``RWLock.acquire_read(timeout=0)`` and ``acquire_write(timeout=0)`` stay
       strictly non-blocking even if wall-clock ``time.time()`` steps backwards.
    """
    import sys

    reg = PluginRuntimeRegistry()
    state_mod = sys.modules["plugin.core.state"]

    # Keep DEFAULT_LOCK_TIMEOUT large enough that any accidental blocking wait fails elapsed < 0.2s.
    monkeypatch.setattr(state_mod, "DEFAULT_LOCK_TIMEOUT", 1.0)
    error_logs: list[str] = []
    debug_logs: list[str] = []
    monkeypatch.setattr(
        state_mod,
        "logger",
        SimpleNamespace(
            error=lambda msg, *a, **kw: error_logs.append(str(msg)),
            debug=lambda msg, *a, **kw: debug_logs.append(str(msg)),
            warning=lambda *_a, **_kw: None,
        ),
    )

    def _arm_handle_only_pending(pid: str) -> object:
        handle = object()
        reg.register_plugin_meta(pid, {"id": pid, "name": pid})
        reg.bind_execution_handle(pid, handle, mode="shared", pool_id="pool-nb")
        reg.mark_failed(pid, error="tenant error")
        reg.register_plugin_meta(
            pid,
            {
                "id": pid,
                "name": pid,
                "runtime_load_state": "failed",
                "runtime_load_error_message": "manifest load error",
            },
        )
        reg.register_plugin_meta(pid, {"id": pid, "name": pid})
        rec = reg.get_record(pid)
        assert rec is not None
        assert rec.state is PluginLifecycleState.FAILED
        assert rec.pending_load_recovery is True
        return handle

    pid_detach_expected = "nonblock_recover_via_expected_detach"
    pid_detach_frozen = "nonblock_recover_via_expected_detach_frozen"
    pid_detach_uncond = "nonblock_recover_via_uncond_detach"
    pid_refresh = "nonblock_recover_via_refresh"
    pid_guard = "nonblock_recover_mismatch_guard"
    handle_expected = _arm_handle_only_pending(pid_detach_expected)
    handle_frozen = _arm_handle_only_pending(pid_detach_frozen)
    with reg._frozen_plugins_lock:
        reg._frozen_plugins.add(pid_detach_frozen)
    assert reg.is_plugin_frozen(pid_detach_frozen) is True

    handle_uncond = _arm_handle_only_pending(pid_detach_uncond)
    handle_refresh = _arm_handle_only_pending(pid_refresh)
    handle_guard = _arm_handle_only_pending(pid_guard)

    acquired = threading.Event()
    release = threading.Event()

    def _hold_hosts_write() -> None:
        assert reg._plugin_hosts_rwlock.acquire_write(timeout=2.0)
        try:
            acquired.set()
            release.wait(timeout=5.0)
        finally:
            reg._plugin_hosts_rwlock.release_write()

    holder = threading.Thread(target=_hold_hosts_write, daemon=True)
    holder.start()
    assert acquired.wait(timeout=2.0)
    try:
        t0 = time.monotonic()
        snap_expected = reg.bind_execution_handle(
            pid_detach_expected, None, expected_handle=handle_expected
        )
        snap_frozen = reg.bind_execution_handle(
            pid_detach_frozen, None, expected_handle=handle_frozen
        )
        snap_uncond = reg.bind_execution_handle(
            pid_detach_uncond, None, expected_handle=handle_uncond
        )
        snap_refresh = reg.bind_execution_handle(
            pid_refresh, None, expected_handle=handle_refresh
        )
        snap_guard = reg.bind_execution_handle(
            pid_guard, None, expected_handle=handle_guard
        )
        elapsed = time.monotonic() - t0

        assert elapsed < 0.2, (
            f"bind_execution_handle(None) blocked under hosts write lock ({elapsed:.3f}s)"
        )
        for snap in (snap_expected, snap_frozen, snap_uncond, snap_refresh, snap_guard):
            assert snap.execution_handle is None
            assert snap.state is PluginLifecycleState.FAILED
            assert snap.last_error == "manifest load error"
            assert snap.pending_load_recovery is True
        assert error_logs == []
        assert len(debug_logs) == 5

        # Verify RWLock timeout=0 probes never block even under a backward wall-clock jump.
        clock_ticks = iter([100.0, 90.0])
        monkeypatch.setattr(
            state_mod,
            "time",
            SimpleNamespace(time=lambda: next(clock_ticks, 90.0)),
        )
        t_probe = time.monotonic()
        assert reg._plugin_hosts_rwlock.acquire_read(timeout=0) is False
        assert reg._plugin_hosts_rwlock.acquire_write(timeout=0) is False
        assert (time.monotonic() - t_probe) < 0.1
    finally:
        release.set()
        holder.join(timeout=2.0)

    monkeypatch.setattr(state_mod, "time", time)

    # Path A1 (production SharedPluginHost._pop_host_table_entry_sync):
    # detach_host with expected_host=handle after handle was already unbound under contention.
    gen_before_expected = reg.get_record(pid_detach_expected).lifecycle_generation
    assert reg.detach_host(pid_detach_expected, expected_host=handle_expected) is None
    rec_e = reg.get_record(pid_detach_expected)
    assert rec_e is not None
    assert rec_e.state is PluginLifecycleState.REGISTERED
    assert rec_e.last_error is None
    assert rec_e.pending_load_recovery is False
    assert rec_e.lifecycle_generation == gen_before_expected + 1

    # Path A1-frozen: manually frozen plugin recovers to FROZEN and preserves last_error.
    assert reg.detach_host(pid_detach_frozen, expected_host=handle_frozen) is None
    rec_f = reg.get_record(pid_detach_frozen)
    assert rec_f is not None
    assert rec_f.state is PluginLifecycleState.FROZEN
    assert rec_f.last_error == "manifest load error"
    assert rec_f.pending_load_recovery is False

    # Path A2 (unconditional detach_host without expected_host).
    assert reg.detach_host(pid_detach_uncond) is None
    rec_u = reg.get_record(pid_detach_uncond)
    assert rec_u is not None
    assert rec_u.state is PluginLifecycleState.REGISTERED
    assert rec_u.last_error is None
    assert rec_u.pending_load_recovery is False

    # Negative controls on mismatch branch when existing is None and execution_handle is None:
    # non-clean detach calls (target_state / manual / error) must stay no-op and keep recovery armed.
    assert reg.detach_host(
        pid_guard, expected_host=handle_guard, target_state=PluginLifecycleState.STOPPED
    ) is None
    assert reg.detach_host(pid_guard, expected_host=handle_guard, manual=True) is None
    assert reg.detach_host(pid_guard, expected_host=handle_guard, error="stale err") is None
    rec_g = reg.get_record(pid_guard)
    assert rec_g is not None
    assert rec_g.state is PluginLifecycleState.FAILED
    assert rec_g.last_error == "manifest load error"
    assert rec_g.pending_load_recovery is True
    assert rec_g.manually_stopped is False

    # Negative control: if a newer execution_handle is already bound, stale expected_host must NOT recover.
    new_handle = object()
    reg.bind_execution_handle(
        pid_guard,
        new_handle,
        mode="shared",
        pool_id="pool-nb",
        target_state=PluginLifecycleState.FAILED,
    )
    # Re-arm pending_load_recovery while new_handle is bound.
    reg.register_plugin_meta(
        pid_guard,
        {
            "id": pid_guard,
            "name": pid_guard,
            "runtime_load_state": "failed",
            "runtime_load_error_message": "manifest load error 2",
        },
    )
    reg.register_plugin_meta(pid_guard, {"id": pid_guard, "name": pid_guard})
    assert reg.get_record(pid_guard).pending_load_recovery is True
    assert reg.detach_host(pid_guard, expected_host=handle_guard) is None
    rec_g2 = reg.get_record(pid_guard)
    assert rec_g2 is not None
    assert rec_g2.execution_handle is new_handle
    assert rec_g2.state is PluginLifecycleState.FAILED
    assert rec_g2.pending_load_recovery is True

    # Negative control: if a newer host is attached in plugin_hosts, stale expected_host must NOT recover.
    new_host = object()
    reg.attach_host(pid_guard, new_host, mode="isolated")
    reg.mark_failed(pid_guard, error="runtime err")
    reg.register_plugin_meta(
        pid_guard,
        {
            "id": pid_guard,
            "name": pid_guard,
            "runtime_load_state": "failed",
            "runtime_load_error_message": "manifest load error 3",
        },
    )
    reg.register_plugin_meta(pid_guard, {"id": pid_guard, "name": pid_guard})
    assert reg.get_record(pid_guard).pending_load_recovery is True
    assert reg.detach_host(pid_guard, expected_host=handle_guard) is None
    rec_g3 = reg.get_record(pid_guard)
    assert rec_g3 is not None
    assert rec_g3.state is PluginLifecycleState.FAILED
    assert rec_g3.pending_load_recovery is True
    assert reg.detach_host(pid_guard, expected_host=new_host) is new_host
    assert reg.get_record(pid_guard).state is PluginLifecycleState.REGISTERED

    # Path B: self-heal via subsequent metadata refresh.
    reg.register_plugin_meta(pid_refresh, {"id": pid_refresh, "name": pid_refresh})
    rec_r = reg.get_record(pid_refresh)
    assert rec_r is not None
    assert rec_r.state is PluginLifecycleState.REGISTERED
    assert rec_r.last_error is None
    assert rec_r.pending_load_recovery is False

    assert reg.check_state_consistency() == []
