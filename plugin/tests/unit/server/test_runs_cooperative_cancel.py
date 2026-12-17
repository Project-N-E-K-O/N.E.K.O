from __future__ import annotations

import asyncio
import gc
import importlib
import threading
import time
from types import SimpleNamespace
from typing import Any

import pytest

from plugin._types.exceptions import HostFreezingError
from plugin.core.responses import fail, ok
from plugin.core.state import GlobalState
from plugin.runs import manager as runs_manager
from plugin.runs import trigger_service

state_module = importlib.import_module("plugin.core.state")

pytestmark = pytest.mark.plugin_unit


@pytest.fixture(autouse=True)
def _isolated_run_store(monkeypatch: pytest.MonkeyPatch) -> None:
    store = runs_manager.InMemoryRunStore()
    exports = runs_manager.InMemoryExportStore()
    monkeypatch.setattr(runs_manager, "_run_store", store)
    monkeypatch.setattr(runs_manager, "_export_store", exports)
    monkeypatch.setattr(runs_manager, "_active_run_tasks", {})
    monkeypatch.setattr(runs_manager, "_pending_cancel_tasks", set())
    runs_manager.clear_run_execution_hosts()
    monkeypatch.setattr(runs_manager, "_emit_runs", lambda *_a, **_kw: None)
    monkeypatch.setattr(runs_manager, "_emit_export", lambda *_a, **_kw: None)
    yield
    runs_manager.clear_run_execution_hosts()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "remote_code",
    ["CANCELLED", "CANCELED", "CANCELLED_BY_USER"],
)
async def test_cooperative_cancel_commits_canceled_status(
    monkeypatch: pytest.MonkeyPatch,
    remote_code: str,
) -> None:
    run_id = "run-coop-cancel"
    runs_manager._run_store.create(
        runs_manager.RunRecord(
            run_id=run_id,
            plugin_id="demo_plugin",
            entry_id="work",
            status="queued",
            created_at=1.0,
            updated_at=1.0,
        )
    )
    entered = asyncio.Event()
    release = asyncio.Event()

    async def _fake_trigger_plugin(**_kwargs):
        entered.set()
        await release.wait()
        return SimpleNamespace(
            plugin_response={
                "success": False,
                "error": {"code": remote_code, "message": "Execution cancelled"},
            }
        )

    monkeypatch.setattr(runs_manager, "trigger_plugin", _fake_trigger_plugin)
    monkeypatch.setattr(runs_manager, "_propagate_cancel_to_plugin", lambda *_a: None)

    exec_task = asyncio.create_task(
        runs_manager._execute_run(
            run_id,
            plugin_id="demo_plugin",
            entry_id="work",
            args={},
            task_id=None,
            client_host=None,
        )
    )
    await entered.wait()

    mid = runs_manager.cancel_run(run_id, reason="user stopped")
    assert mid is not None
    assert mid.status == "cancel_requested"
    assert mid.cancel_requested is True

    release.set()
    await exec_task

    final = runs_manager._run_store.get(run_id)
    assert final is not None
    assert final.status == "canceled"
    assert final.error is not None
    assert final.error.code == "CANCELED"
    assert final.finished_at is not None


@pytest.mark.asyncio
async def test_cancel_requested_with_generic_failure_or_exception_commits_canceled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for idx, raise_exc in enumerate((False, True)):
        run_id = f"run-coop-exc-{idx}"
        runs_manager._run_store.create(
            runs_manager.RunRecord(
                run_id=run_id,
                plugin_id="demo_plugin",
                entry_id="work",
                status="queued",
                created_at=1.0,
                updated_at=1.0,
            )
        )
        entered = asyncio.Event()
        release = asyncio.Event()

        async def _fake_trigger_plugin(**_kwargs):
            entered.set()
            await release.wait()
            if raise_exc:
                raise RuntimeError("interrupted mid-flight")
            return SimpleNamespace(
                plugin_response={
                    "success": False,
                    "error": {"code": "INTERNAL", "message": "failed after cancel"},
                }
            )

        monkeypatch.setattr(runs_manager, "trigger_plugin", _fake_trigger_plugin)
        monkeypatch.setattr(runs_manager, "_propagate_cancel_to_plugin", lambda *_a: None)

        exec_task = asyncio.create_task(
            runs_manager._execute_run(
                run_id,
                plugin_id="demo_plugin",
                entry_id="work",
                args={},
                task_id=None,
                client_host=None,
            )
        )
        await entered.wait()
        runs_manager.cancel_run(run_id, reason="stop now")
        release.set()
        await exec_task

        final = runs_manager._run_store.get(run_id)
        assert final is not None
        assert final.status == "canceled"
        assert final.error is not None
        assert final.error.code == "CANCELED"


@pytest.mark.asyncio
async def test_cancel_requested_but_plugin_succeeds_commits_succeeded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run_id = "run-coop-succeeds"
    runs_manager._run_store.create(
        runs_manager.RunRecord(
            run_id=run_id,
            plugin_id="demo_plugin",
            entry_id="work",
            status="queued",
            created_at=1.0,
            updated_at=1.0,
        )
    )
    entered = asyncio.Event()
    release = asyncio.Event()

    async def _fake_trigger_plugin(**_kwargs):
        entered.set()
        await release.wait()
        return SimpleNamespace(plugin_response={"success": True, "data": {"ok": True}})

    monkeypatch.setattr(runs_manager, "trigger_plugin", _fake_trigger_plugin)
    monkeypatch.setattr(runs_manager, "_propagate_cancel_to_plugin", lambda *_a: None)

    exec_task = asyncio.create_task(
        runs_manager._execute_run(
            run_id,
            plugin_id="demo_plugin",
            entry_id="work",
            args={},
            task_id=None,
            client_host=None,
        )
    )
    await entered.wait()
    runs_manager.cancel_run(run_id, reason="too late")
    release.set()
    await exec_task

    final = runs_manager._run_store.get(run_id)
    assert final is not None
    assert final.status == "succeeded"
    assert final.error is None


class _ExecutableCancelHost:
    """Minimal TriggerHostContract test double with async cancel_run tracking."""

    def __init__(
        self,
        *,
        entered: asyncio.Event | None = None,
        release: asyncio.Event | None = None,
        raise_exc: BaseException | None = None,
        response: dict[str, Any] | None = None,
        is_freezing: bool = False,
    ) -> None:
        self._entered = entered
        self._release = release
        self._raise_exc = raise_exc
        self._response = response or fail("CANCELLED", "Execution cancelled")
        self.is_freezing = is_freezing
        self.cancelled_runs: list[str] = []
        self.triggered_runs: list[str] = []

    def is_alive(self) -> bool:
        return True

    def health_check(self) -> SimpleNamespace:
        return SimpleNamespace(alive=True, status="running", pid=1234, exitcode=None)

    async def trigger(
        self, entry_id: str, args: dict[str, object], timeout: float | None
    ) -> object:
        del entry_id, timeout
        ctx = args.get("_ctx")
        run_id = ctx.get("run_id") if isinstance(ctx, dict) else None
        self.triggered_runs.append(str(run_id or ""))
        if self._entered is not None:
            self._entered.set()
        if self._raise_exc is not None:
            raise self._raise_exc
        if self._release is not None:
            await self._release.wait()
        return self._response

    async def cancel_run(self, run_id: str) -> None:
        self.cancelled_runs.append(run_id)


def _hold_hosts_write_lock(gs: GlobalState) -> tuple[threading.Thread, threading.Event]:
    acquired = threading.Event()
    release = threading.Event()

    def _worker() -> None:
        assert gs._plugin_hosts_rwlock.acquire_write(timeout=2.0)
        try:
            acquired.set()
            release.wait(timeout=5.0)
        finally:
            gs._plugin_hosts_rwlock.release_write()

    thread = threading.Thread(target=_worker, daemon=True)
    thread.start()
    assert acquired.wait(timeout=2.0), "writer thread failed to acquire plugin_hosts write lock"
    return thread, release


@pytest.mark.asyncio
async def test_cancel_run_delivers_to_bound_execution_host_even_when_global_hosts_replaced_or_locked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Bound execution host receives cancel directly even after host swap or write-lock invalidation."""
    gs = GlobalState()
    entered_a = asyncio.Event()
    release_a = asyncio.Event()
    host_a = _ExecutableCancelHost(entered=entered_a, release=release_a)
    host_b = _ExecutableCancelHost()

    with gs.acquire_plugins_write_lock():
        gs.plugins["demo_plugin"] = {"id": "demo_plugin", "name": "demo_plugin"}
    with gs.acquire_plugin_hosts_write_lock():
        gs.plugin_hosts["demo_plugin"] = host_a

    monkeypatch.setattr(state_module, "state", gs)
    monkeypatch.setattr(runs_manager, "state", gs)
    monkeypatch.setattr(trigger_service, "state", gs)

    run_id = "run-bound-direct-cancel"
    runs_manager._run_store.create(
        runs_manager.RunRecord(
            run_id=run_id,
            plugin_id="demo_plugin",
            entry_id="work",
            status="queued",
            created_at=1.0,
            updated_at=1.0,
        )
    )

    exec_task = asyncio.create_task(
        runs_manager._execute_run(
            run_id,
            plugin_id="demo_plugin",
            entry_id="work",
            args={},
            task_id=None,
            client_host=None,
        )
    )
    await entered_a.wait()
    assert runs_manager._get_bound_run_execution_host(run_id) is host_a

    # Swap global plugin_hosts to a replacement generation.
    with gs.acquire_plugin_hosts_write_lock():
        gs.plugin_hosts["demo_plugin"] = host_b

    # Case A: Even with a FRESH global snapshot pointing at host_b, cancel_run
    # must take the direct bound-host fast path to host_a and never touch host_b.
    warmed_snap, is_fresh = gs.get_plugin_hosts_snapshot_cached_with_freshness()
    assert is_fresh is True
    assert warmed_snap.get("demo_plugin") is host_b
    mid_fresh = runs_manager.cancel_run(run_id, reason="stop generation A (fresh snap)")
    assert mid_fresh is not None
    assert mid_fresh.status == "cancel_requested"
    pending_fresh = list(runs_manager._pending_cancel_tasks)
    assert len(pending_fresh) == 1
    assert pending_fresh[0].get_name() == f"cancel_run:{run_id}"
    await asyncio.gather(*pending_fresh)
    assert host_a.cancelled_runs == [run_id]
    assert host_b.cancelled_runs == []

    # Case B: Even with an invalidated snapshot AND an active hosts write lock,
    # cancel_run must still take the direct bound-host fast path immediately
    # without spawning deferred_cancel_run or blocking on the write lock.
    gs.invalidate_snapshot_cache("hosts")
    holder, release_lock = _hold_hosts_write_lock(gs)
    try:
        t0 = time.monotonic()
        mid = runs_manager.cancel_run(run_id, reason="stop generation A (write locked)")
        elapsed = time.monotonic() - t0
        assert elapsed < 0.2
        assert mid is not None
        assert mid.status == "cancel_requested"

        pending = list(runs_manager._pending_cancel_tasks)
        assert len(pending) == 1
        assert pending[0].get_name() == f"cancel_run:{run_id}"
        await asyncio.gather(*pending)
    finally:
        release_lock.set()
        await asyncio.to_thread(holder.join, 2.0)

    assert host_a.cancelled_runs == [run_id, run_id]
    assert host_b.cancelled_runs == []

    release_a.set()
    await exec_task

    final = runs_manager._run_store.get(run_id)
    assert final is not None
    assert final.status == "canceled"
    assert runs_manager._get_bound_run_execution_host(run_id) is None
    assert run_id not in runs_manager._RUN_EXECUTION_HOSTS


@pytest.mark.asyncio
async def test_cancel_run_rebinds_execution_host_after_host_freezing_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When HostFreezingError triggers a wake retry, cancel targets woken_host rather than old or newer hosts."""
    gs = GlobalState()
    entered_b = asyncio.Event()
    release_b = asyncio.Event()
    host_a = _ExecutableCancelHost(raise_exc=HostFreezingError("freezing"))
    host_b = _ExecutableCancelHost(entered=entered_b, release=release_b)
    host_c = _ExecutableCancelHost()

    with gs.acquire_plugins_write_lock():
        gs.plugins["demo_plugin"] = {"id": "demo_plugin", "name": "demo_plugin"}
    with gs.acquire_plugin_hosts_write_lock():
        gs.plugin_hosts["demo_plugin"] = host_a

    monkeypatch.setattr(state_module, "state", gs)
    monkeypatch.setattr(runs_manager, "state", gs)
    monkeypatch.setattr(trigger_service, "state", gs)

    class _FakeLazyActivation:
        def is_standby_sync(self, plugin_id: str, *, allow_freezing_host: bool = False) -> bool:
            del plugin_id, allow_freezing_host
            return True

        async def ensure_awake(self, plugin_id: str, *, reason: str = "trigger") -> None:
            del reason
            with gs.acquire_plugin_hosts_write_lock():
                gs.plugin_hosts[plugin_id] = host_b

    from plugin.server.application.runtime import lazy_activation_service

    monkeypatch.setattr(
        lazy_activation_service,
        "get_lazy_activation_service",
        lambda: _FakeLazyActivation(),
    )

    run_id = "run-rebind-after-freeze"
    runs_manager._run_store.create(
        runs_manager.RunRecord(
            run_id=run_id,
            plugin_id="demo_plugin",
            entry_id="work",
            status="queued",
            created_at=1.0,
            updated_at=1.0,
        )
    )

    exec_task = asyncio.create_task(
        runs_manager._execute_run(
            run_id,
            plugin_id="demo_plugin",
            entry_id="work",
            args={},
            task_id=None,
            client_host=None,
        )
    )
    await entered_b.wait()
    assert runs_manager._get_bound_run_execution_host(run_id) is host_b

    # Replace global plugin_hosts again with host_c while host_b is executing.
    with gs.acquire_plugin_hosts_write_lock():
        gs.plugin_hosts["demo_plugin"] = host_c

    runs_manager.cancel_run(run_id, reason="cancel woken host")
    pending = list(runs_manager._pending_cancel_tasks)
    if pending:
        await asyncio.gather(*pending)

    assert host_a.cancelled_runs == []
    assert host_b.cancelled_runs == [run_id]
    assert host_c.cancelled_runs == []

    release_b.set()
    await exec_task
    assert run_id not in runs_manager._RUN_EXECUTION_HOSTS


@pytest.mark.asyncio
async def test_cancel_run_bound_host_gc_cleanup_and_unbound_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify weakref GC safety, non-weakref cleanup, guard timeout cancel, and unbound fallback."""
    gs = GlobalState()
    host_replacement = _ExecutableCancelHost()
    with gs.acquire_plugin_hosts_write_lock():
        gs.plugin_hosts["demo_plugin"] = host_replacement
    monkeypatch.setattr(state_module, "state", gs)
    monkeypatch.setattr(runs_manager, "state", gs)
    monkeypatch.setattr(trigger_service, "state", gs)

    # 1. Bound weakrefable host that gets garbage-collected must NOT fall back and mis-cancel host_replacement.
    run_gc = "run-bound-gc"
    runs_manager._run_store.create(
        runs_manager.RunRecord(
            run_id=run_gc,
            plugin_id="demo_plugin",
            entry_id="work",
            status="running",
            created_at=1.0,
            updated_at=1.0,
        )
    )
    ephemeral_host: Any = _ExecutableCancelHost()
    runs_manager.bind_run_execution_host(run_gc, ephemeral_host)
    assert runs_manager._get_bound_run_execution_host(run_gc) is ephemeral_host
    del ephemeral_host
    gc.collect()

    runs_manager.cancel_run(run_gc, reason="host already gone")
    pending = list(runs_manager._pending_cancel_tasks)
    if pending:
        await asyncio.gather(*pending)
    assert host_replacement.cancelled_runs == []
    # Repeated idempotent cancel_run calls while still cancel_requested must also
    # observe the expired tombstone and never fall back to host_replacement.
    runs_manager.cancel_run(run_gc, reason="host already gone retry")
    pending_retry = list(runs_manager._pending_cancel_tasks)
    if pending_retry:
        await asyncio.gather(*pending_retry)
    assert host_replacement.cancelled_runs == []
    runs_manager._run_store.commit_terminal(
        run_gc, status="canceled", error=None, result_refs=[]
    )
    assert run_gc not in runs_manager._RUN_EXECUTION_HOSTS

    # 2. Non-weakrefable test stub is cleaned on commit_terminal, shutdown_runs, and set_run_store.
    class _SlottedStubHost:
        __slots__ = ("cancelled_runs",)

        def __init__(self) -> None:
            self.cancelled_runs: list[str] = []

        async def cancel_run(self, run_id: str) -> None:
            self.cancelled_runs.append(run_id)

    slotted_host = _SlottedStubHost()
    run_slotted = "run-slotted-stub"
    runs_manager._run_store.create(
        runs_manager.RunRecord(
            run_id=run_slotted,
            plugin_id="demo_plugin",
            entry_id="work",
            status="running",
            created_at=1.0,
            updated_at=1.0,
        )
    )
    runs_manager.bind_run_execution_host(run_slotted, slotted_host)
    runs_manager.cancel_run(run_slotted, reason="cancel slotted")
    pending_s = list(runs_manager._pending_cancel_tasks)
    if pending_s:
        await asyncio.gather(*pending_s)
    assert slotted_host.cancelled_runs == [run_slotted]
    assert host_replacement.cancelled_runs == []

    runs_manager._run_store.commit_terminal(
        run_slotted, status="canceled", error=None, result_refs=[]
    )
    assert run_slotted not in runs_manager._RUN_EXECUTION_HOSTS

    runs_manager.bind_run_execution_host("run-shutdown-cleanup", slotted_host)
    await runs_manager.shutdown_runs()
    assert "run-shutdown-cleanup" not in runs_manager._RUN_EXECUTION_HOSTS

    runs_manager.bind_run_execution_host("run-set-store-cleanup", slotted_host)
    runs_manager.set_run_store(runs_manager.InMemoryRunStore())
    assert "run-set-store-cleanup" not in runs_manager._RUN_EXECUTION_HOSTS

    # 3. Unbound run retains existing snapshot-freshness + _deferred_cancel fallback.
    run_unbound = "run-unbound-fallback"
    runs_manager._run_store.create(
        runs_manager.RunRecord(
            run_id=run_unbound,
            plugin_id="demo_plugin",
            entry_id="work",
            status="running",
            created_at=1.0,
            updated_at=1.0,
        )
    )
    assert runs_manager._get_bound_run_execution_host(run_unbound) is None
    gs.invalidate_snapshot_cache("hosts")
    holder, release_lock = _hold_hosts_write_lock(gs)
    try:
        runs_manager.cancel_run(run_unbound, reason="unbound deferred cancel")
        assert len(runs_manager._pending_cancel_tasks) == 1
    finally:
        release_lock.set()
        await asyncio.to_thread(holder.join, 2.0)
    pending_u = list(runs_manager._pending_cancel_tasks)
    if pending_u:
        await asyncio.gather(*pending_u)
    assert host_replacement.cancelled_runs == [run_unbound]

    # 4. Guard timeout in _execute_run_guarded cancels the bound execution host BEFORE unbinding.
    entered_guard = asyncio.Event()
    never_release = asyncio.Event()
    host_guard_old = _ExecutableCancelHost(entered=entered_guard, release=never_release)
    host_guard_new = _ExecutableCancelHost()
    with gs.acquire_plugins_write_lock():
        gs.plugins["guard_plugin"] = {"id": "guard_plugin", "name": "guard_plugin"}
    with gs.acquire_plugin_hosts_write_lock():
        gs.plugin_hosts["guard_plugin"] = host_guard_old

    monkeypatch.setattr(runs_manager, "_RUN_GUARD_TIMEOUT_GRACE_SECONDS", 0.01)
    monkeypatch.setattr(runs_manager, "_resolve_run_guard_budget", lambda *_a, **_kw: (0.04, 0.0))

    run_guard = "run-guard-timeout-bound"
    runs_manager._run_store.create(
        runs_manager.RunRecord(
            run_id=run_guard,
            plugin_id="guard_plugin",
            entry_id="slow",
            status="queued",
            created_at=1.0,
            updated_at=1.0,
        )
    )
    guard_task = asyncio.create_task(
        runs_manager._execute_run_guarded(
            run_guard,
            plugin_id="guard_plugin",
            entry_id="slow",
            args={},
            task_id=None,
            client_host=None,
        )
    )
    await entered_guard.wait()
    with gs.acquire_plugin_hosts_write_lock():
        gs.plugin_hosts["guard_plugin"] = host_guard_new

    await guard_task
    pending_g = list(runs_manager._pending_cancel_tasks)
    if pending_g:
        await asyncio.gather(*pending_g)

    done_guard = runs_manager._run_store.get(run_guard)
    assert done_guard is not None
    assert done_guard.status == "timeout"
    assert host_guard_old.cancelled_runs == [run_guard]
    assert host_guard_new.cancelled_runs == []
    assert run_guard not in runs_manager._RUN_EXECUTION_HOSTS

    # 5. Late binding during _deferred_cancel retry delivers to the newly bound host
    #    without waiting for the plugin_hosts write lock or hitting host_replacement.
    run_late_bind = "run-deferred-late-bind"
    late_host = _ExecutableCancelHost()
    runs_manager._run_store.create(
        runs_manager.RunRecord(
            run_id=run_late_bind,
            plugin_id="demo_plugin",
            entry_id="work",
            status="running",
            created_at=1.0,
            updated_at=1.0,
        )
    )
    gs.invalidate_snapshot_cache("hosts")
    holder_late, release_late = _hold_hosts_write_lock(gs)
    try:
        runs_manager.cancel_run(run_late_bind, reason="cancel before bind")
        assert len(runs_manager._pending_cancel_tasks) == 1
        runs_manager.bind_run_execution_host(run_late_bind, late_host)
        pending_late = list(runs_manager._pending_cancel_tasks)
        if pending_late:
            await asyncio.wait_for(asyncio.gather(*pending_late), timeout=2.0)
    finally:
        release_late.set()
        await asyncio.to_thread(holder_late.join, 2.0)
    assert late_host.cancelled_runs == [run_late_bind]
    assert run_late_bind not in host_replacement.cancelled_runs
    runs_manager._run_store.commit_terminal(
        run_late_bind, status="canceled", error=None, result_refs=[]
    )
    assert run_late_bind not in runs_manager._RUN_EXECUTION_HOSTS

    # 6. Eviction (max_completed=1) and fork-reset hook clear side-table entries.
    tiny_store = runs_manager.InMemoryRunStore(max_completed=1)
    runs_manager.set_run_store(tiny_store)
    for rid in ("run-evict-1", "run-evict-2"):
        tiny_store.create(
            runs_manager.RunRecord(
                run_id=rid,
                plugin_id="demo_plugin",
                entry_id="work",
                status="running",
                created_at=1.0,
                updated_at=1.0,
            )
        )
    tiny_store.commit_terminal("run-evict-1", status="succeeded", error=None, result_refs=[])
    runs_manager.bind_run_execution_host("run-evict-1", slotted_host)
    tiny_store.commit_terminal("run-evict-2", status="succeeded", error=None, result_refs=[])
    assert "run-evict-1" not in runs_manager._RUN_EXECUTION_HOSTS

    runs_manager.bind_run_execution_host("run-fork-scrub", slotted_host)
    runs_manager._reset_run_execution_hosts_after_fork()
    assert "run-fork-scrub" not in runs_manager._RUN_EXECUTION_HOSTS


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scenario",
    [
        "freeze_wake_after_detach_host",
        "freeze_wake_with_old_host_attached",
        "initial_standby_wake",
    ],
)
@pytest.mark.parametrize(
    "order",
    [
        "drain_cancel_then_wake",
        "wake_then_release_deferred_refresh",
    ],
)
async def test_cancel_run_during_wake_windows_aborts_before_dispatch(
    monkeypatch: pytest.MonkeyPatch,
    scenario: str,
    order: str,
) -> None:
    """Canceling while waiting on standby wake or HostFreezingError recovery must abort before dispatch."""
    from plugin.server.application.runtime import lazy_activation_service

    gs = GlobalState()
    plugin_id = f"wake_cancel_{scenario}_{order}"
    gs.runtime_registry.register_plugin_meta(plugin_id, {"id": plugin_id, "name": plugin_id})

    woken_host = _ExecutableCancelHost(response=ok(data={"ran": True}))
    old_host: _ExecutableCancelHost | None = None
    if scenario != "initial_standby_wake":
        old_host = _ExecutableCancelHost(raise_exc=HostFreezingError("freezing"))
        gs.runtime_registry.attach_host(plugin_id, old_host)

    release_refresh = threading.Event()
    orig_cached_with_freshness = gs.get_plugin_hosts_snapshot_cached_with_freshness

    if order == "wake_then_release_deferred_refresh":
        def _gated_cached_with_freshness(
            *, timeout: float = 0.5, force: bool = False
        ) -> tuple[dict[str, Any], bool]:
            release_refresh.wait(timeout=2.0)
            return orig_cached_with_freshness(timeout=timeout, force=force)

        monkeypatch.setattr(
            gs,
            "get_plugin_hosts_snapshot_cached_with_freshness",
            _gated_cached_with_freshness,
        )

    monkeypatch.setattr(state_module, "state", gs)
    monkeypatch.setattr(runs_manager, "state", gs)
    monkeypatch.setattr(trigger_service, "state", gs)

    wake_started = asyncio.Event()
    release_wake = asyncio.Event()

    class _ControlledLazyActivation:
        def is_standby_sync(self, pid: str, *, allow_freezing_host: bool = False) -> bool:
            del pid, allow_freezing_host
            return True

        async def ensure_awake(self, pid: str, *, reason: str = "trigger") -> None:
            del reason
            if scenario == "freeze_wake_after_detach_host":
                # Real runtime_registry.detach_host() invalidates hosts snapshot cache so
                # any snapshot-fallback cancel would otherwise observe a stale/empty cache.
                gs.runtime_registry.detach_host(pid, expected_host=old_host)
            wake_started.set()
            await release_wake.wait()
            gs.runtime_registry.attach_host(pid, woken_host)

    monkeypatch.setattr(
        lazy_activation_service,
        "get_lazy_activation_service",
        lambda: _ControlledLazyActivation(),
    )

    run_id = f"run-cancel-{scenario}-{order}"
    reason = f"canceled during {scenario}"
    runs_manager._run_store.create(
        runs_manager.RunRecord(
            run_id=run_id,
            plugin_id=plugin_id,
            entry_id="work",
            status="queued",
            created_at=1.0,
            updated_at=1.0,
        )
    )

    exec_task = asyncio.create_task(
        runs_manager._execute_run(
            run_id,
            plugin_id=plugin_id,
            entry_id="work",
            args={},
            task_id=None,
            client_host=None,
        )
    )
    await asyncio.wait_for(wake_started.wait(), timeout=2.0)

    # Cancel arrives while trigger_plugin is awaiting ensure_awake() in dispatch-pending state.
    if order == "wake_then_release_deferred_refresh":
        # Hold the real plugin_hosts write lock across cancel_run with an invalidated cache so
        # any regression that fell through to snapshot lookup would spawn _deferred_cancel and
        # pause behind release_refresh until after wake completes and attaches woken_host.
        gs.invalidate_snapshot_cache("hosts")
        holder_w, release_w = _hold_hosts_write_lock(gs)
        try:
            mid = runs_manager.cancel_run(run_id, reason=reason)
        finally:
            release_w.set()
            await asyncio.to_thread(holder_w.join, 2.0)
    else:
        mid = runs_manager.cancel_run(run_id, reason=reason)
    assert mid is not None
    assert mid.status == "cancel_requested"
    # Host-callback-managed runs awaiting dispatch must not spawn snapshot-fallback cancel tasks.
    assert runs_manager._pending_cancel_tasks == set()

    if order == "drain_cancel_then_wake":
        pending = list(runs_manager._pending_cancel_tasks)
        if pending:
            await asyncio.wait_for(asyncio.gather(*pending), timeout=2.0)
        release_wake.set()
        await asyncio.wait_for(exec_task, timeout=2.0)
    else:
        # Release wake first and verify terminal canceled before unblocking any deferred refresh.
        release_wake.set()
        await asyncio.wait_for(exec_task, timeout=2.0)
        final_before_refresh = runs_manager._run_store.get(run_id)
        assert final_before_refresh is not None
        assert final_before_refresh.status == "canceled"
        release_refresh.set()
        pending = list(runs_manager._pending_cancel_tasks)
        if pending:
            await asyncio.wait_for(asyncio.gather(*pending), timeout=2.0)

    final = runs_manager._run_store.get(run_id)
    assert final is not None
    assert final.status == "canceled"
    assert final.error is not None
    assert final.error.code == "CANCELED"
    assert final.error.message == reason
    assert woken_host.triggered_runs == []
    assert woken_host.cancelled_runs == []
    if old_host is not None:
        assert old_host.cancelled_runs == []
    assert run_id not in runs_manager._RUN_EXECUTION_HOSTS


@pytest.mark.asyncio
async def test_deferred_cancel_skips_snapshot_fallback_when_run_enters_dispatch_pending(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """In-flight _deferred_cancel must not deliver CANCEL_RUN to a new host once dispatch-pending is set."""
    gs = GlobalState()
    plugin_id = "deferred_pending_plugin"
    woken_host = _ExecutableCancelHost()
    gs.runtime_registry.register_plugin_meta(plugin_id, {"id": plugin_id, "name": plugin_id})
    # Invalidate hosts snapshot cache so holding the write lock forces _deferred_cancel.
    gs.invalidate_snapshot_cache("hosts")

    loop = asyncio.get_running_loop()
    refresh_entered = asyncio.Event()
    release_refresh = threading.Event()
    orig_cached_with_freshness = gs.get_plugin_hosts_snapshot_cached_with_freshness

    def _gated_cached_with_freshness(
        *, timeout: float = 0.5, force: bool = False
    ) -> tuple[dict[str, Any], bool]:
        loop.call_soon_threadsafe(refresh_entered.set)
        assert release_refresh.wait(timeout=2.0)
        return orig_cached_with_freshness(timeout=timeout, force=force)

    monkeypatch.setattr(
        gs,
        "get_plugin_hosts_snapshot_cached_with_freshness",
        _gated_cached_with_freshness,
    )
    monkeypatch.setattr(state_module, "state", gs)
    monkeypatch.setattr(runs_manager, "state", gs)

    run_id = "run-deferred-becomes-pending"
    runs_manager._run_store.create(
        runs_manager.RunRecord(
            run_id=run_id,
            plugin_id=plugin_id,
            entry_id="work",
            status="running",
            created_at=1.0,
            updated_at=1.0,
        )
    )

    holder, release_lock = _hold_hosts_write_lock(gs)
    try:
        runs_manager.cancel_run(run_id, reason="cancel while refresh paused")
        assert len(runs_manager._pending_cancel_tasks) == 1
        await asyncio.wait_for(refresh_entered.wait(), timeout=2.0)
    finally:
        release_lock.set()
        await asyncio.to_thread(holder.join, 2.0)

    # While snapshot refresh is paused, attach a fresh host and transition the run to dispatch-pending.
    gs.runtime_registry.attach_host(plugin_id, woken_host)
    runs_manager._mark_run_dispatch_pending(run_id)
    release_refresh.set()

    pending = list(runs_manager._pending_cancel_tasks)
    if pending:
        await asyncio.wait_for(asyncio.gather(*pending), timeout=2.0)

    assert woken_host.cancelled_runs == []
    runs_manager._run_store.commit_terminal(
        run_id, status="canceled", error=None, result_refs=[]
    )
    assert run_id not in runs_manager._RUN_EXECUTION_HOSTS
