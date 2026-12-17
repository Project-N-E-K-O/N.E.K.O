"""Behavior-focused unit tests for SharedPluginHost, SharedWorkerPool, and SharedHostManager."""
from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from plugin.core.shared_host import (
    PoolCapacityFullError,
    PoolUnavailableError,
    SharedHostManager,
    SharedPluginHost,
    _HostState,
)
from plugin.server.infrastructure.tenant_policy import TenantPolicyStore

pytestmark = pytest.mark.plugin_unit


class _FakeProc:
    def __init__(self, pid: int = 4242, alive: bool = True, exitcode: int | None = None) -> None:
        self.pid = pid
        self._alive = alive
        self.exitcode = exitcode
        self.terminated = False
        self.killed = False

    def is_alive(self) -> bool:
        return self._alive

    def join(self, timeout: float | None = None) -> None:
        del timeout

    def terminate(self) -> None:
        self.terminated = True
        self._alive = False
        self.exitcode = -15

    def kill(self) -> None:
        self.killed = True
        self._alive = False
        self.exitcode = -9


def _make_store_and_manager(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    pool_id: str = "test_pool",
    max_plugins: int = 4,
    sensitivity: str = "standard",
    auto_demote: bool = True,
) -> tuple[TenantPolicyStore, SharedHostManager]:
    monkeypatch.delenv("NEKO_PLUGIN_SHARED_HOST_ENABLED", raising=False)
    store = TenantPolicyStore(path=tmp_path / "policy.json", fault_dedup_seconds=0.0)
    store.set_shared_host_enabled(True)
    store.create_pool(
        pool_id=pool_id,
        max_plugins=max_plugins,
        watchdog_sensitivity=sensitivity,  # type: ignore[arg-type]
        auto_demote=auto_demote,
    )
    return store, SharedHostManager(policy_store=store)


def _make_host(
    tmp_path: Path,
    manager: SharedHostManager,
    plugin_id: str,
    *,
    pool_id: str = "test_pool",
    version: str = "1.0.0",
    channel: str = "market",
    pool_instance_id: str | None = None,
    planned_reason_code: str | None = None,
) -> SharedPluginHost:
    pdir = tmp_path / plugin_id
    pdir.mkdir(parents=True, exist_ok=True)
    cfg = pdir / "plugin.toml"
    cfg.write_text(
        f'[plugin]\nid = "{plugin_id}"\nname = "{plugin_id}"\nversion = "{version}"\n'
        f'entry = "plugins.{plugin_id}:Demo"\n',
        encoding="utf-8",
    )
    return SharedPluginHost(
        plugin_id,
        f"plugins.{plugin_id}:Demo",
        cfg,
        pool_id=pool_id,
        pool_instance_id=pool_instance_id,
        pool_manager=manager,
        plugin_version=version,
        install_channel=channel,
        planned_reason_code=planned_reason_code,
    )


@pytest.mark.asyncio
async def test_capacity_and_policy_rejection_cleans_local_resources_without_remote_unload(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, manager = _make_store_and_manager(tmp_path, monkeypatch, max_plugins=1)
    pool = manager.get_or_create_pool("test_pool")
    existing = _make_host(tmp_path, manager, "tenant_a")
    incoming = _make_host(tmp_path, manager, "tenant_b")
    pool._tenants["tenant_a"] = existing
    unload_spy = AsyncMock()
    monkeypatch.setattr(pool, "unload_tenant", unload_spy)

    try:
        with pytest.raises(PoolCapacityFullError) as exc_info:
            await incoming.start(startup_timeout=5.0)
        assert exc_info.value.pool_id == "test_pool"
        assert incoming._state is _HostState.STOPPED
        assert incoming._local_resources_cleaned is True
        unload_spy.assert_not_awaited()

        # Pool policy deleted -> PoolUnavailableError with reason pool_policy_deleted.
        store.delete_pool("test_pool")
        incoming_deleted = _make_host(tmp_path, manager, "tenant_c")
        with pytest.raises(PoolUnavailableError) as unavail:
            await incoming_deleted.start(startup_timeout=5.0)
        assert unavail.value.unavailable_reason == "pool_policy_deleted"
        assert incoming_deleted._local_resources_cleaned is True
    finally:
        existing.transport.close()
        await manager.shutdown_all(timeout=2.0)


@pytest.mark.asyncio
async def test_admission_rejects_dedicated_override_disabled_and_demoted_plugins(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, manager = _make_store_and_manager(tmp_path, monkeypatch)
    pool = manager.get_or_create_pool("test_pool")
    host = _make_host(tmp_path, manager, "alpha")
    try:
        # 1. Watchdog demotion blocks admission unless lock_assignment=True.
        store.record_demotion("alpha", plugin_version="1.0.0", reason_code="crash_suspect")
        with pytest.raises(PoolUnavailableError) as e1:
            pool._validate_admission_policy(host, store.policy_snapshot())
        assert e1.value.unavailable_reason == "watchdog_demoted"

        # 2. Dedicated override blocks admission.
        store.clear_demotion("alpha")
        store.set_assignment("alpha", target_mode="dedicated")
        with pytest.raises(PoolUnavailableError) as e2:
            pool._validate_admission_policy(host, store.policy_snapshot())
        assert e2.value.unavailable_reason == "assignment_changed_to_dedicated"

        # 3. Global shared_host_enabled=False blocks admission.
        store.set_assignment("alpha", target_mode="auto")
        store.set_shared_host_enabled(False)
        with pytest.raises(PoolUnavailableError) as e3:
            pool._validate_admission_policy(host, store.policy_snapshot())
        assert e3.value.unavailable_reason == "shared_host_disabled"
    finally:
        host.transport.close()


@pytest.mark.asyncio
async def test_unclean_unload_always_recycles_worker_and_recovers_roommates(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """5% fallback: unclean unload recycles the whole worker even with auto_demote=False."""
    store, manager = _make_store_and_manager(tmp_path, monkeypatch, auto_demote=False)
    pool = manager.get_or_create_pool("test_pool")
    bad_host = _make_host(tmp_path, manager, "bad_plug")
    good_host = _make_host(tmp_path, manager, "good_plug")

    proc = _FakeProc(pid=9001, alive=True)
    pool._worker_gen = 1
    pool._process = proc
    pool._control_transport = MagicMock()
    for h in (bad_host, good_host):
        h._pool = pool
        h._state = _HostState.RUNNING
        h._worker_gen = 1
        h._loaded_worker_gen = 1
        h._remote_unload_proc = proc
        pool._tenants[h.plugin_id] = h

    migrations: list[tuple[str, str, str | None]] = []

    async def _on_migrate(plugin_id: str, reason: str, *, host_instance_id: str | None = None) -> None:
        migrations.append((plugin_id, reason, host_instance_id))

    manager.set_migration_handler(_on_migrate)
    monkeypatch.setattr(
        pool,
        "_send_control_request",
        AsyncMock(
            return_value={
                "success": True,
                "data": {
                    "unloaded": True,
                    "clean": False,
                    "lingering_threads": ["zombie-1"],
                    "unclean_tasks_count": 0,
                },
            }
        ),
    )

    try:
        res = await pool.unload_tenant(bad_host, timeout=2.0)
        assert res is not None and res["success"] is True
        # Worker process must be torn down even though auto_demote is False.
        assert pool.is_alive() is False
        assert proc.terminated or proc.killed or not proc.is_alive()
        # auto_demote=False -> no persisted demotion record, yet innocent roommate is recovered.
        assert store.get_active_demotion("bad_plug", "1.0.0") is None
        await asyncio.sleep(0.05)
        assert migrations == [("good_plug", "worker_recycle_recovery", good_host._host_instance_id)]
        assert good_host._state is _HostState.STOPPED
    finally:
        bad_host.transport.close()
        good_host.transport.close()
        await manager.shutdown_all(timeout=2.0)


@pytest.mark.asyncio
async def test_watchdog_tiered_events_stale_instance_filter_and_version_reset(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, manager = _make_store_and_manager(tmp_path, monkeypatch, sensitivity="strict")
    pool = manager.get_or_create_pool("test_pool")
    host = _make_host(tmp_path, manager, "wd_plug", version="1.0.0", channel="market")
    pool._worker_gen = 1
    pool._tenants["wd_plug"] = host
    host._state = _HostState.RUNNING
    host._worker_gen = 1

    migrations: list[tuple[str, str]] = []
    migrated_ev = asyncio.Event()

    async def _on_migrate(plugin_id: str, reason: str, *, host_instance_id: str | None = None) -> None:
        del host_instance_id
        migrations.append((plugin_id, reason))
        migrated_ev.set()

    manager.set_migration_handler(_on_migrate)
    try:
        # 1. Stale host_instance_id frame must be ignored.
        pool._handle_watchdog_event(
            {
                "kind": "severe_blocking",
                "plugin_id": "wd_plug",
                "host_instance_id": "stale-instance-id",
                "duration_ms": 900.0,
                "catastrophic": True,
            }
        )
        await asyncio.sleep(0.05)
        assert store.get_active_demotion("wd_plug", "1.0.0") is None
        assert manager.get_tenant_profile("wd_plug") is None

        # 2. Soft lag records telemetry only (no demotion).
        pool._handle_watchdog_event(
            {
                "kind": "soft_lag",
                "plugin_id": "wd_plug",
                "host_instance_id": host._host_instance_id,
                "duration_ms": 95.0,
                "handler": "entry.tick",
                "p95_lag_ms": 15.0,
            }
        )
        prof = manager.get_tenant_profile("wd_plug")
        assert prof is not None and prof["soft_warnings_count"] == 1
        assert store.get_active_demotion("wd_plug", "1.0.0") is None

        # 3. Catastrophic severe_blocking triggers immediate demotion + market fault event + migration.
        pool._handle_watchdog_event(
            {
                "kind": "severe_blocking",
                "plugin_id": "wd_plug",
                "host_instance_id": host._host_instance_id,
                "duration_ms": 750.0,
                "catastrophic": True,
                "handler": "entry.block",
            }
        )
        await asyncio.wait_for(migrated_ev.wait(), timeout=2.0)
        dem = store.get_active_demotion("wd_plug", "1.0.0")
        assert dem is not None and dem.reason_code == "event_loop_blocking_demotion"
        assert ("wd_plug", "event_loop_blocking_demotion") in migrations
        assert {e.event_code for e in store.list_fault_events(plugin_id="wd_plug")} == {
            "event_loop_blocking_demotion"
        }

        # 4. Version upgrade resets version-scoped profile counters.
        pool._profile_for("wd_plug").sync_version("2.0.0", install_channel="market")
        prof_v2 = manager.get_tenant_profile("wd_plug")
        assert prof_v2 is not None and prof_v2["blocking_events_count"] == 0
    finally:
        host.transport.close()
        await manager.shutdown_all(timeout=2.0)


@pytest.mark.asyncio
async def test_crash_handoff_sole_vs_colocated_roommate_attribution(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, manager = _make_store_and_manager(tmp_path, monkeypatch, sensitivity="strict")
    pool = manager.get_or_create_pool("test_pool")
    suspect = _make_host(tmp_path, manager, "suspect_plug")
    innocent = _make_host(tmp_path, manager, "innocent_plug")
    suspect._in_flight_count = 1
    innocent._loaded_at = time.monotonic() - 120.0  # Old idle roommate -> not suspect.

    migrations: list[tuple[str, str]] = []

    async def _on_migrate(plugin_id: str, reason: str, *, host_instance_id: str | None = None) -> None:
        del host_instance_id
        migrations.append((plugin_id, reason))

    manager.set_migration_handler(_on_migrate)
    try:
        # Co-located crash #1: strict crash_suspect_threshold=2 -> strike=1, no demotion yet.
        await pool._finalize_worker_crash_handoff([suspect, innocent], exitcode=-11)
        await asyncio.sleep(0.05)
        assert store.get_active_demotion("suspect_plug", "1.0.0") is None
        assert store.get_active_demotion("innocent_plug", "1.0.0") is None
        assert ("innocent_plug", "worker_crash_recovery") in migrations

        # Co-located crash #2: suspect reaches threshold=2 -> demoted; innocent still clean!
        migrations.clear()
        await pool._finalize_worker_crash_handoff([suspect, innocent], exitcode=-11)
        await asyncio.sleep(0.05)
        assert store.get_active_demotion("suspect_plug", "1.0.0") is not None
        assert store.get_active_demotion("innocent_plug", "1.0.0") is None
        assert ("suspect_plug", "crash_suspect") in migrations
        assert ("innocent_plug", "worker_crash_recovery") in migrations
    finally:
        suspect.transport.close()
        innocent.transport.close()
        await manager.shutdown_all(timeout=2.0)


@pytest.mark.asyncio
async def test_freeze_fails_when_remote_unload_unconfirmed_and_manager_evicts_instantly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, manager = _make_store_and_manager(tmp_path, monkeypatch)
    pool = manager.get_or_create_pool("test_pool")
    host = _make_host(tmp_path, manager, "freeze_plug")
    host._pool = pool
    host._state = _HostState.RUNNING
    monkeypatch.setattr(
        host.comm_manager,
        "send_freeze_command",
        AsyncMock(return_value={"success": True, "frozen": True}),
    )
    monkeypatch.setattr(
        host,
        "_shutdown_with_result",
        AsyncMock(return_value={"success": False, "data": {"unloaded": False}}),
    )

    try:
        res = await host.freeze(timeout=2.0)
        assert res["success"] is False
        assert res["unloaded"] is False
        assert res["clean"] is False

        # Manager shutdown_pool evicts pool immediately so get_or_create_pool yields a fresh instance.
        assert manager.get_pool("test_pool") is pool
        exited = await manager.shutdown_pool("test_pool", timeout=2.0)
        assert exited is True
        assert pool._retired is True
        assert manager.get_pool("test_pool") is None

        fresh_pool = manager.get_or_create_pool("test_pool")
        assert fresh_pool is not pool

        # shutdown_all + reopen lifecycle works cleanly.
        assert await manager.shutdown_all(timeout=2.0) is True
        assert manager.is_shutting_down() is True
        with pytest.raises(RuntimeError):
            manager.get_or_create_pool("test_pool")
        manager.reopen()
        assert manager.is_shutting_down() is False
        assert manager.get_or_create_pool("test_pool") is not None
    finally:
        host.transport.close()
        await manager.shutdown_all(timeout=2.0)


@pytest.mark.asyncio
async def test_cross_loop_pool_shutdown_forwards_to_owner_loop(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Embedded dual-loop mode: shutdown from another event loop must cleanly cancel owner-loop tasks."""
    import threading

    _store, manager = _make_store_and_manager(tmp_path, monkeypatch)
    pool = manager.get_or_create_pool("test_pool")

    owner_loop = asyncio.new_event_loop()
    ready = threading.Event()

    def _run_owner() -> None:
        asyncio.set_event_loop(owner_loop)
        ready.set()
        owner_loop.run_forever()

    thread = threading.Thread(target=_run_owner, daemon=True)
    thread.start()
    assert ready.wait(timeout=2.0)

    cancelled: list[str] = []

    async def _setup_owner_resources() -> None:
        pool._get_lock()
        pool._worker_gen = 1
        pool._process = _FakeProc(pid=8811, alive=True)
        pool._control_transport = MagicMock()

        async def _loop_task(name: str) -> None:
            try:
                await asyncio.sleep(60.0)
            except asyncio.CancelledError:
                cancelled.append(name)
                raise

        pool._monitor_task = asyncio.create_task(_loop_task("monitor"))
        pool._uplink_task = asyncio.create_task(_loop_task("uplink"))
        manager.spawn_recovery_task(_loop_task("recovery"), name="cross-loop-recovery")

    try:
        asyncio.run_coroutine_threadsafe(_setup_owner_resources(), owner_loop).result(timeout=2.0)
        # Call shutdown_all from the test's separate event loop (simulating embedded plugin-server thread).
        exited = await manager.shutdown_all(timeout=2.0)
        assert exited is True
        assert pool.is_alive() is False
        # Wait briefly for cross-loop cancellation callback to run on owner_loop.
        asyncio.run_coroutine_threadsafe(asyncio.sleep(0.05), owner_loop).result(timeout=2.0)
        assert set(cancelled) == {"monitor", "uplink", "recovery"}
    finally:
        owner_loop.call_soon_threadsafe(owner_loop.stop)
        thread.join(timeout=2.0)
        owner_loop.close()


@pytest.mark.asyncio
async def test_pending_policy_update_retries_on_refresh_telemetry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A transiently failed SET_WATCHDOG_CONFIG must be retained and retried on refresh_telemetry."""
    store, manager = _make_store_and_manager(tmp_path, monkeypatch, sensitivity="standard")
    pool = manager.get_or_create_pool("test_pool")
    pool._worker_gen = 1
    pool._process = _FakeProc(pid=8822, alive=True)
    pool._control_transport = MagicMock()

    calls: list[str] = []
    fail_first_set = True

    async def _fake_send(cmd: str, _payload: dict[str, Any], *, timeout: float = 15.0) -> dict[str, Any]:
        nonlocal fail_first_set
        del timeout
        calls.append(cmd)
        if cmd == "SET_WATCHDOG_CONFIG":
            if fail_first_set:
                fail_first_set = False
                raise TimeoutError("transient worker timeout")
            # Simulate concurrent policy read replacing cached snapshot object identity mid-RPC.
            pool._last_known_policy = store.get_pool("test_pool")
            return {"success": True, "data": {}}
        if cmd == "GET_TELEMETRY":
            return {"success": True, "data": {"worker_pid": 8822, "tenants": {}}}
        return {"success": True, "data": {}}

    monkeypatch.setattr(pool, "_send_control_request", _fake_send)
    try:
        strict_policy = store.update_pool("test_pool", watchdog_sensitivity="strict")
        first = await pool.apply_policy_update(strict_policy)
        assert first["applied"] is False
        assert first["pending_sync"] is True
        assert pool._pending_policy_update is strict_policy
        assert pool._effective_sensitivity == "standard"

        await pool.refresh_telemetry(timeout=2.0)
        assert calls == ["SET_WATCHDOG_CONFIG", "SET_WATCHDOG_CONFIG", "GET_TELEMETRY"]
        assert pool._pending_policy_update is None
        assert pool._effective_sensitivity == "strict"
    finally:
        await manager.shutdown_all(timeout=2.0)
