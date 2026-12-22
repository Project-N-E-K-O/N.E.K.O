"""Contract tests for splitting ``plugin.core.state.GlobalState``.

Guards the non-negotiable invariants of the ``1C2-PR1`` split:
1. Sub-modules (``runtime_registry``, ``bus_store``, ``user_context_cache``)
   never import ``plugin.core.state`` at module top level (avoiding circular
   imports with ``plugin/core/__init__.py`` eager re-exports), and ``state.py``
   declares its constants and ``logger`` before importing the sub-modules.
2. Every state/container attribute on ``GlobalState`` exposes a read/write
   ``@property`` + ``@x.setter`` delegating to the owning sub-service so direct
   rebindings and ``monkeypatch.setattr`` work transparently and undo cleanly.
3. All module globals on ``plugin.core.state`` (``logger``, ``time``, queue
   caps, tombstone limits, subscription caps, ``DEFAULT_LOCK_TIMEOUT``) are
   resolved late-bound at call time by the three sub-modules.
4. Facade method spies/patches (``invalidate_snapshot_cache``,
   ``_message_plane_rpc_get_recent_messages``) remain observable.
5. Fork-safe ``clear_inherited_plugin_references`` never acquires inherited
   locks, and ``GlobalState`` forms no reference cycle with its sub-services.
"""

from __future__ import annotations

import ast
import asyncio
import gc
import importlib
import os
import subprocess
import sys
import threading
import weakref
from pathlib import Path
from types import SimpleNamespace

import pytest

import plugin.core as plugin_core_pkg
from plugin.core.bus_store import BusChangeHub, BusMemoryStore
from plugin.core.runtime_registry import PluginRuntimeRegistry, RWLock, timed_lock
from plugin.core.state import GlobalState
from plugin.core.user_context_cache import (
    UserContextCache,
    register_user_utterance_context_sink,
)
from tests.fake_clock import patch_module_clock
from tests.process_isolation import child_process_env

pytestmark = pytest.mark.plugin_unit

state_module = importlib.import_module("plugin.core.state")

_REPO_ROOT = Path(__file__).resolve().parents[4]
_PLUGIN_CORE_DIR = _REPO_ROOT / "plugin" / "core"

_RUNTIME_REGISTRY_ATTRS = (
    "plugins",
    "plugin_instances",
    "event_handlers",
    "plugin_status",
    "plugin_hosts",
    "plugin_status_lock",
    "_plugins_rwlock",
    "_plugin_hosts_rwlock",
    "_event_handlers_rwlock",
    "_frozen_states",
    "_frozen_states_lock",
    "_frozen_plugins",
    "_frozen_plugins_lock",
    "_snapshot_cache_lock",
    "_snapshot_cache",
    "_snapshot_cache_ttl",
    "_snapshot_cache_gen",
)

_BUS_STORE_ATTRS = (
    "_lock",
    "_next_id",
    "_subs",
    "_event_queue",
    "_lifecycle_queue",
    "_plugin_comm_queue",
    "_plugin_comm_lock",
    "plugin_control_ingress",
    "_plugin_downlink_senders",
    "_plugin_downlink_senders_lock",
    "_bus_store_lock",
    "_message_store",
    "_event_store",
    "_lifecycle_store",
    "_deleted_message_ids",
    "_deleted_event_ids",
    "_deleted_lifecycle_ids",
    "_deleted_message_ids_order",
    "_deleted_event_ids_order",
    "_deleted_lifecycle_ids_order",
    "_pending_event_deletes",
    "_pending_lifecycle_deletes",
    "_unpublished_event_counts",
    "_unpublished_lifecycle_counts",
    "_published_event_ids",
    "_published_lifecycle_ids",
    "_dropped_pending_delete_counts",
    "_pending_delete_retry_after",
    "_plane_bridge_hook_lock",
    "_plane_bridge_flush_hook_registered",
    "_bus_rev_lock",
    "_bus_rev",
    "bus_change_hub",
    "_bus_subscriptions_lock",
    "_bus_subscriptions",
    "_message_plane_rpc_lock",
    "_message_plane_rpc",
    "_messages_cache_last_sync_ts",
    "_messages_cache_limit",
    "_messages_cache_sync_lock",
)

_USER_CONTEXT_ATTRS = (
    "_user_context_lock",
    "_user_context_store",
    "_user_context_default_maxlen",
    "_user_context_ttl_seconds",
)

_ALL_PROXIED_ATTRS = [
    *((attr, "runtime_registry") for attr in _RUNTIME_REGISTRY_ATTRS),
    *((attr, "bus_store") for attr in _BUS_STORE_ATTRS),
    *((attr, "user_context") for attr in _USER_CONTEXT_ATTRS),
]


def _iter_module_scope_stmts(body: list[ast.stmt]):
    for stmt in body:
        yield stmt
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            continue
        if isinstance(stmt, ast.If):
            yield from _iter_module_scope_stmts(stmt.body)
            yield from _iter_module_scope_stmts(stmt.orelse)
        elif isinstance(stmt, ast.Try):
            yield from _iter_module_scope_stmts(stmt.body)
            for handler in stmt.handlers:
                yield from _iter_module_scope_stmts(handler.body)
            yield from _iter_module_scope_stmts(stmt.orelse)
            yield from _iter_module_scope_stmts(stmt.finalbody)


@pytest.mark.parametrize(
    "filename",
    ("runtime_registry.py", "bus_store.py", "user_context_cache.py"),
)
def test_submodules_have_no_top_level_import_of_state_facade(filename: str) -> None:
    """Sub-modules must never import ``plugin.core.state`` at module top level."""
    path = _PLUGIN_CORE_DIR / filename
    tree = ast.parse(path.read_bytes(), filename=str(path))
    violations: list[str] = []

    for stmt in _iter_module_scope_stmts(tree.body):
        if isinstance(stmt, ast.Import):
            for alias in stmt.names:
                if alias.name == "plugin.core.state" or alias.name.startswith("plugin.core.state."):
                    violations.append(f"line {stmt.lineno}: import {alias.name}")
        elif isinstance(stmt, ast.ImportFrom):
            mod = stmt.module or ""
            names = {alias.name for alias in stmt.names}
            if mod == "plugin.core.state" or mod.startswith("plugin.core.state."):
                violations.append(f"line {stmt.lineno}: from {mod} import ...")
            if mod == "plugin.core" and "state" in names:
                violations.append(f"line {stmt.lineno}: from plugin.core import state")
            if stmt.level >= 1 and (mod == "state" or (mod == "" and "state" in names)):
                violations.append(f"line {stmt.lineno}: relative import of state")
        elif isinstance(stmt, ast.Assign):
            for node in ast.walk(stmt):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "import_module"
                    and node.args
                    and isinstance(node.args[0], ast.Constant)
                    and node.args[0].value == "plugin.core.state"
                ):
                    violations.append(f"line {stmt.lineno}: top-level import_module('plugin.core.state')")

    assert violations == [], f"Circular top-level import detected in {filename}: {violations}"


def test_state_module_defines_constants_and_logger_before_submodule_imports() -> None:
    """``state.py`` must bind constants and ``logger`` before importing the 3 sub-modules."""
    path = _PLUGIN_CORE_DIR / "state.py"
    tree = ast.parse(path.read_bytes(), filename=str(path))

    first_submodule_import_line: int | None = None
    bound_lines: dict[str, int] = {}
    required_globals = (
        "EVENT_QUEUE_MAX",
        "LIFECYCLE_QUEUE_MAX",
        "MESSAGE_PLANE_STORE_MAXLEN",
        "MESSAGE_QUEUE_MAX",
        "MAX_DELETED_BUS_IDS",
        "MAX_PUBLISHED_BUS_IDS",
        "MAX_CONVERSATION_SUBSCRIPTIONS",
        "MAX_PLUGIN_CONVERSATION_SUBSCRIPTIONS",
        "_PENDING_DELETE_RETRY_BACKOFF_SECONDS",
        "_PENDING_DELETE_FLUSH_BATCH_SIZE",
        "DEFAULT_LOCK_TIMEOUT",
        "logger",
    )

    for stmt in tree.body:
        if isinstance(stmt, ast.ImportFrom) and stmt.module in {
            "plugin.core.runtime_registry",
            "plugin.core.bus_store",
            "plugin.core.user_context_cache",
        }:
            if first_submodule_import_line is None:
                first_submodule_import_line = stmt.lineno
        elif isinstance(stmt, ast.Assign):
            for target in stmt.targets:
                if isinstance(target, ast.Name) and target.id in required_globals:
                    bound_lines.setdefault(target.id, stmt.lineno)

    assert first_submodule_import_line is not None
    for name in required_globals:
        assert name in bound_lines, f"{name} missing from plugin/core/state.py"
        assert bound_lines[name] < first_submodule_import_line, (
            f"{name} (line {bound_lines[name]}) must be bound before submodule imports "
            f"(line {first_submodule_import_line})"
        )


@pytest.mark.parametrize(
    "import_stmt",
    (
        "import plugin.core.runtime_registry",
        "import plugin.core.bus_store",
        "import plugin.core.user_context_cache",
        "from plugin.core import state, GlobalState, PluginRuntimeRegistry, BusMemoryStore, UserContextCache",
    ),
)
def test_clean_subprocess_import_orders_have_no_circular_import(
    tmp_path: Path, import_stmt: str
) -> None:
    """Every sub-module and lazy package export imports cleanly from a fresh interpreter."""
    env = child_process_env(tmp_path)
    env["PYTHONPATH"] = os.pathsep.join(
        filter(None, (str(_REPO_ROOT), env.get("PYTHONPATH")))
    )
    script = (
        f"{import_stmt}\n"
        "from plugin.core import state, GlobalState\n"
        "assert isinstance(state, GlobalState)\n"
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


def test_plugin_core_package_lazy_exports_match_submodule_identities() -> None:
    assert plugin_core_pkg.PluginRuntimeRegistry is PluginRuntimeRegistry
    assert plugin_core_pkg.RWLock is RWLock
    assert plugin_core_pkg.timed_lock is timed_lock
    assert plugin_core_pkg.BusMemoryStore is BusMemoryStore
    assert plugin_core_pkg.BusChangeHub is BusChangeHub
    assert plugin_core_pkg.UserContextCache is UserContextCache


@pytest.mark.parametrize("attr,service_attr", _ALL_PROXIED_ATTRS)
def test_global_state_property_getter_setter_and_monkeypatch_roundtrip(
    monkeypatch: pytest.MonkeyPatch, attr: str, service_attr: str
) -> None:
    """Every proxied attribute has both getter and setter wired to its owning sub-service."""
    descriptor = getattr(GlobalState, attr)
    assert isinstance(descriptor, property), f"GlobalState.{attr} must be a @property"
    assert descriptor.fget is not None, f"GlobalState.{attr} must define a getter"
    assert descriptor.fset is not None, f"GlobalState.{attr} must define a setter"

    gs = GlobalState()
    service = getattr(gs, service_attr)
    original = getattr(gs, attr)
    assert getattr(service, attr) is original

    sentinel = object()
    setattr(gs, attr, sentinel)
    assert getattr(gs, attr) is sentinel
    assert getattr(service, attr) is sentinel

    # Restore original and verify monkeypatch.setattr + undo roundtrip.
    setattr(gs, attr, original)
    mp = pytest.MonkeyPatch()
    mp_sentinel = object()
    mp.setattr(gs, attr, mp_sentinel)
    assert getattr(gs, attr) is mp_sentinel
    assert getattr(service, attr) is mp_sentinel
    mp.undo()
    assert getattr(gs, attr) is original
    assert getattr(service, attr) is original


def test_global_state_lazy_queue_properties_read_patched_max_sizes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(state_module, "EVENT_QUEUE_MAX", 7)
    monkeypatch.setattr(state_module, "LIFECYCLE_QUEUE_MAX", 9)
    monkeypatch.setattr(state_module, "MESSAGE_QUEUE_MAX", 11)

    gs = GlobalState()
    assert gs._event_store.maxlen == 7
    assert gs._lifecycle_store.maxlen == 9
    assert gs._message_store.maxlen == 11

    async def _check() -> None:
        assert gs.event_queue.maxsize == 7
        assert gs.lifecycle_queue.maxsize == 9
        assert gs.plugin_comm_queue.maxsize == 11
        assert gs.event_queue is gs.bus_store.event_queue
        assert gs.lifecycle_queue is gs.bus_store.lifecycle_queue
        assert gs.plugin_comm_queue is gs.bus_store.plugin_comm_queue

    asyncio.run(_check())


def test_runtime_registry_late_binds_logger_time_and_default_lock_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    warnings: list[str] = []
    errors: list[str] = []
    fake_logger = SimpleNamespace(
        warning=lambda msg, *args, **kw: warnings.append(str(msg)),
        error=lambda msg, *args, **kw: errors.append(str(msg)),
    )
    monkeypatch.setattr(state_module, "logger", fake_logger)
    monkeypatch.setattr(state_module, "DEFAULT_LOCK_TIMEOUT", 0.02)
    patch_module_clock(monkeypatch, state_module, time=lambda: 54321.5)

    gs = GlobalState()
    gs.plugins["p1"] = {"id": "p1"}
    snap = gs.get_plugins_snapshot_cached(timeout=1.0)
    assert snap == {"p1": {"id": "p1"}}
    assert gs._snapshot_cache["plugins"]["timestamp"] == 54321.5

    # Verify late-bound DEFAULT_LOCK_TIMEOUT & logger on RWLock and timed_lock.
    lock = threading.Lock()
    lock.acquire()
    try:
        with pytest.raises(TimeoutError, match="0.02s"):
            with timed_lock(lock, name="test_lock"):
                pass
    finally:
        lock.release()
    assert any("Failed to acquire lock" in msg for msg in errors)

    # Restore real time for RWLock Condition wait deadline while keeping patched logger/timeout.
    monkeypatch.undo()
    monkeypatch.setattr(state_module, "logger", fake_logger)
    monkeypatch.setattr(state_module, "DEFAULT_LOCK_TIMEOUT", 0.02)
    assert gs._plugins_rwlock.acquire_write(timeout=1.0)
    try:
        with pytest.raises(TimeoutError, match="0.02s"):
            with gs.acquire_plugins_read_lock():
                pass
        assert gs.get_plugins_snapshot(timeout=0.01) == {}
    finally:
        gs._plugins_rwlock.release_write()

    assert any("Failed to acquire read lock" in msg for msg in errors)
    assert any("returning empty snapshot" in msg for msg in warnings)


def test_bus_store_and_user_context_late_bind_facade_globals(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    debug_msgs: list[str] = []
    warn_msgs: list[str] = []
    fake_logger = SimpleNamespace(
        bind=lambda **_kw: SimpleNamespace(
            debug=lambda msg, *a, **kw: debug_msgs.append(str(msg))
        ),
        warning=lambda msg, *a, **kw: warn_msgs.append(str(msg)),
    )
    monkeypatch.setattr(state_module, "logger", fake_logger)
    monkeypatch.setattr(state_module, "MAX_DELETED_BUS_IDS", 2)
    monkeypatch.setattr(state_module, "MAX_CONVERSATION_SUBSCRIPTIONS", 1)
    monkeypatch.setattr(state_module, "MAX_PLUGIN_CONVERSATION_SUBSCRIPTIONS", 1)
    patch_module_clock(monkeypatch, state_module, time=lambda: 2000.0)

    gs = GlobalState()
    # BusChangeHub callback failure logs through state_module.logger.
    gs.bus_change_hub.subscribe("events", lambda _op, _p: (_ for _ in ()).throw(RuntimeError("boom")))
    gs.bus_change_hub.emit("events", "add", {"k": "v"})
    assert any("BusChangeHub callback failed" in msg for msg in debug_msgs)

    # delete_message respects late-bound MAX_DELETED_BUS_IDS.
    for idx in range(3):
        gs.append_message_record({"message_id": f"m{idx}"})
        gs.delete_message(f"m{idx}")
    assert len(gs._deleted_message_ids) == 2
    assert "m0" not in gs._deleted_message_ids

    # add_bus_subscription respects late-bound conversation limits.
    gs.add_bus_subscription("conversations", "s1", {"from_plugin": "p1"})
    with pytest.raises(OverflowError):
        gs.add_bus_subscription("conversations", "s2", {"from_plugin": "p2"})

    # UserContextCache respects late-bound state_module.time.
    gs.add_user_context_event("bucket", {"event_id": "u1", "content": "hi"})
    records = gs.get_user_context("bucket")
    assert len(records) == 1
    assert records[0]["_ts"] == 2000.0


def test_invalidate_snapshot_cache_spy_and_write_lock_separation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """register/unregister_event_handler hit facade ``invalidate_snapshot_cache`` spy."""
    gs = GlobalState()
    calls: list[str | None] = []
    orig_invalidate = gs.invalidate_snapshot_cache

    def _spy(cache_type: str | None = None) -> None:
        calls.append(cache_type)
        orig_invalidate(cache_type)

    monkeypatch.setattr(gs, "invalidate_snapshot_cache", _spy)

    # Write lock invalidates cache internally without firing explicit invalidate_snapshot_cache spy.
    gs.plugins["p1"] = {"id": "p1"}
    assert gs.get_plugins_snapshot_cached(timeout=1.0) == {"p1": {"id": "p1"}}
    with gs.acquire_plugins_write_lock():
        gs.plugins["p2"] = {"id": "p2"}
    assert gs._snapshot_cache["plugins"]["timestamp"] == 0.0
    assert calls == []

    # register/unregister_event_handler MUST invoke the facade spy.
    handler = SimpleNamespace(meta=SimpleNamespace(id="ping", event_type="plugin_entry"))
    gs.register_event_handler("demo", handler)  # type: ignore[arg-type]
    assert calls == ["handlers"]
    gs.unregister_event_handler("demo", "ping")
    assert calls == ["handlers", "handlers"]


def test_message_plane_rpc_method_patch_on_facade_is_observed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gs = GlobalState()
    seen_limits: list[int] = []

    def _fake_rpc(*, limit: int, timeout: float):
        del timeout
        seen_limits.append(limit)
        return [{"message_id": f"m-{limit}", "content": "ok"}]

    monkeypatch.setattr(gs, "_message_plane_rpc_get_recent_messages", _fake_rpc)
    count = gs.refresh_messages_cache_from_message_plane(
        limit=12, timeout=1.0, ttl_seconds=0.0, force=True
    )
    assert count == 1
    assert seen_limits == [12]
    assert gs.sync_message_plane_messages() == 1
    assert seen_limits == [12, 500]


def test_clear_inherited_plugin_references_is_lock_free_after_fork() -> None:
    """Any attempt to acquire an inherited lock during fork scrub must fail immediately."""
    class _ForbiddenLock:
        def acquire(self, *args: object, **kwargs: object) -> bool:
            raise AssertionError("clear_inherited_plugin_references must not acquire inherited locks")

        def release(self) -> None:
            raise AssertionError("clear_inherited_plugin_references must not release inherited locks")

        def __enter__(self) -> "_ForbiddenLock":
            raise AssertionError("clear_inherited_plugin_references must not enter inherited locks")

        def __exit__(self, *args: object) -> None:
            return None

    class _ForbiddenRWLock(_ForbiddenLock):
        def acquire_read(self, *args: object, **kwargs: object) -> bool:
            raise AssertionError("clear_inherited_plugin_references must not acquire inherited RWLock")

        def acquire_write(self, *args: object, **kwargs: object) -> bool:
            raise AssertionError("clear_inherited_plugin_references must not acquire inherited RWLock")

        def read_lock(self, *args: object, **kwargs: object):
            raise AssertionError("clear_inherited_plugin_references must not acquire inherited RWLock")

        def write_lock(self, *args: object, **kwargs: object):
            raise AssertionError("clear_inherited_plugin_references must not acquire inherited RWLock")

    gs = GlobalState()
    gs.plugin_hosts["p1"] = object()
    gs.register_downlink_sender("p1", object())
    gs.plugin_control_ingress = object()
    gs._plugin_comm_queue = object()  # type: ignore[assignment]

    forbidden_comm_lock = _ForbiddenLock()
    forbidden_downlink_lock = _ForbiddenLock()
    forbidden_hosts_rwlock = _ForbiddenRWLock()
    gs._plugin_comm_lock = forbidden_comm_lock  # type: ignore[assignment]
    gs._plugin_downlink_senders_lock = forbidden_downlink_lock  # type: ignore[assignment]
    gs._plugin_hosts_rwlock = forbidden_hosts_rwlock  # type: ignore[assignment]

    gs.clear_inherited_plugin_references()

    assert gs.plugin_hosts == {}
    assert gs._plugin_downlink_senders == {}
    assert gs.plugin_control_ingress is None
    assert gs._plugin_comm_queue is None
    assert gs._plugin_comm_lock is not forbidden_comm_lock
    assert gs._plugin_downlink_senders_lock is not forbidden_downlink_lock
    assert gs._plugin_comm_lock.acquire(blocking=False)
    gs._plugin_comm_lock.release()
    assert gs._plugin_downlink_senders_lock.acquire(blocking=False)
    gs._plugin_downlink_senders_lock.release()

    # Also support unbound calls against minimal duck-typed stubs (e.g. test_control_ingress.py).
    stub = SimpleNamespace(
        plugin_control_ingress=object(),
        _plugin_comm_queue=object(),
        _plugin_comm_lock=_ForbiddenLock(),
        plugin_hosts={"p1": object()},
        _plugin_downlink_senders={"p1": object()},
    )
    GlobalState.clear_inherited_plugin_references(stub)  # type: ignore[arg-type]
    assert stub.plugin_control_ingress is None
    assert stub._plugin_comm_queue is None
    assert stub.plugin_hosts == {}
    assert stub._plugin_downlink_senders == {}


def test_detached_subservices_keep_working_after_facade_is_reclaimed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If a caller retains ``gs.bus_store`` or ``gs.runtime_registry`` after ``gs`` dies,
    weakref hooks must fall back to the live sub-service instead of returning fake empty data
    or silently skipping flushes/invalidations.
    """
    gc_was_enabled = gc.isenabled()
    gc.disable()
    try:
        gs = GlobalState()
        gs_ref = weakref.ref(gs)
        store = gs.bus_store
        registry = gs.runtime_registry
        del gs
        assert gs_ref() is None
    finally:
        if gc_was_enabled:
            gc.enable()

    # 1. RPC refresh hook falls back to store._message_plane_rpc_get_recent_messages (not fake []).
    rpc_calls: list[int] = []

    def _store_rpc(*, limit: int, timeout: float):
        del timeout
        rpc_calls.append(limit)
        return [{"message_id": "m-live", "content": "from-store"}]

    monkeypatch.setattr(store, "_message_plane_rpc_get_recent_messages", _store_rpc)
    assert store.refresh_messages_cache_from_message_plane(
        limit=10, timeout=1.0, ttl_seconds=0.0, force=True
    ) == 1
    assert rpc_calls == [10]
    assert [m["message_id"] for m in store.list_message_records()] == ["m-live"]

    # 2. Flush hook falls back to store.flush_pending_message_plane_deletes().
    flushed: list[str] = []
    monkeypatch.setattr(store, "flush_pending_message_plane_deletes", lambda: flushed.append("ok"))
    assert store._flush_pending_deletes_hook is not None
    store._flush_pending_deletes_hook()
    assert flushed == ["ok"]

    # 3. RuntimeRegistry invalidation hook falls back to registry.invalidate_snapshot_cache().
    registry.event_handlers["p1.old"] = SimpleNamespace(meta=SimpleNamespace(id="old"))  # type: ignore[assignment]
    assert "p1.old" in registry.get_event_handlers_snapshot_cached(timeout=1.0)
    assert registry._snapshot_cache["handlers"]["timestamp"] > 0.0
    handler = SimpleNamespace(meta=SimpleNamespace(id="new_entry", event_type="plugin_entry"))
    registry.register_event_handler("p1", handler)  # type: ignore[arg-type]
    assert registry._snapshot_cache["handlers"]["timestamp"] == 0.0

    # 4. If both facade and store are reclaimed, invoking the bare RPC hook raises instead of returning [].
    rpc_hook = store._rpc_get_recent_messages_hook
    assert rpc_hook is not None
    monkeypatch.undo()
    del store
    with pytest.raises(RuntimeError, match="no longer alive"):
        rpc_hook(limit=5, timeout=1.0)


def test_global_state_has_no_reference_cycle_with_subservices() -> None:
    """Sub-services must be reclaimed by refcount immediately without needing cyclic GC."""
    gc_was_enabled = gc.isenabled()
    gc.disable()
    try:
        gs = GlobalState()
        gs_ref = weakref.ref(gs)
        reg_ref = weakref.ref(gs.runtime_registry)
        bus_ref = weakref.ref(gs.bus_store)
        ctx_ref = weakref.ref(gs.user_context)
        del gs
        # Assert immediate refcount reclamation BEFORE any cyclic gc.collect() runs.
        assert gs_ref() is None
        assert reg_ref() is None
        assert bus_ref() is None
        assert ctx_ref() is None
    finally:
        if gc_was_enabled:
            gc.enable()
        gc.collect()


def test_submodules_work_standalone_even_if_state_absent_from_sys_modules(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delitem(sys.modules, "plugin.core.state", raising=False)

    reg = PluginRuntimeRegistry()
    with reg.acquire_plugins_write_lock():
        reg.plugins["p1"] = {"id": "p1"}
    assert reg.get_plugins_snapshot_cached() == {"p1": {"id": "p1"}}

    bus = BusMemoryStore()
    bus.append_message_record({"message_id": "m1", "content": "hello"})
    assert bus.message_store_len() == 1
    assert bus.delete_message("m1") is True

    ctx = UserContextCache(default_maxlen=5, ttl_seconds=60.0)
    ctx.add_user_context_event("b1", {"event_id": "e1", "content": "hi"})
    assert len(ctx.get_user_context("b1")) == 1

    # Missing main_logic should return False silently rather than raising.
    monkeypatch.setitem(sys.modules, "main_logic.agent_event_bus", None)
    assert register_user_utterance_context_sink(ctx.add_user_context_event) is False
