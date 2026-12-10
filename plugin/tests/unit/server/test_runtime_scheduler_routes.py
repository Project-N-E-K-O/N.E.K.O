"""Unit and pre-body CSRF/Origin security tests for /plugin/runtime/* routes."""
from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI

from plugin.core.shared_host import SharedHostManager
from plugin.core.state import state
from plugin.server.application.runtime.scheduler_service import RuntimeSchedulerService
from plugin.server.application.runtime.tenant_planner import TenantPlanner
from plugin.server.infrastructure import mutation_auth
from plugin.server.infrastructure.exceptions import register_exception_handlers
from plugin.server.infrastructure.tenant_policy import TenantPolicyStore
from plugin.server.routes import runtime_scheduler as routes_mod

pytestmark = pytest.mark.plugin_unit


def _make_plugin(root: Path, plugin_id: str, *, code: str = "class Demo:\n    pass\n") -> Path:
    pdir = root / plugin_id
    pdir.mkdir(parents=True, exist_ok=True)
    toml_path = pdir / "plugin.toml"
    toml_path.write_text(
        f'[plugin]\nid = "{plugin_id}"\nname = "{plugin_id}"\nversion = "1.0.0"\n'
        f'entry = "plugins.{plugin_id}:Demo"\n',
        encoding="utf-8",
    )
    (pdir / "__init__.py").write_text(code, encoding="utf-8")
    return toml_path


def _effective_routes(router):
    from tests.fastapi_routes import iter_routes

    return [getattr(item, "route", item) for item in iter_routes(router.routes)]


def test_all_runtime_mutation_routes_use_pre_body_guard_and_no_trailing_slash() -> None:
    routes = _effective_routes(routes_mod.router)
    mutation_routes = [
        (method, route.path, route)
        for route in routes
        for method in sorted(route.methods or ())
        if method in {"POST", "PUT", "PATCH", "DELETE"}
    ]
    assert mutation_routes
    for method, path, route in mutation_routes:
        assert isinstance(
            route, mutation_auth.PluginMutationGuardedRoute
        ), f"{method} {path} must use PluginMutationGuardedRoute"
        assert not path.endswith("/"), f"{method} {path} must not have a trailing slash"
    for route in routes:
        assert not route.path.endswith("/"), f"{route.path} must not have a trailing slash"


@pytest.fixture
def runtime_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    store = TenantPolicyStore(path=tmp_path / "policy.json")
    planner = TenantPlanner(policy_store=store)
    mgr = SharedHostManager(policy_store=store)
    fake_lifecycle = AsyncMock()
    fake_lifecycle.reload_plugin = AsyncMock(return_value={"success": True, "skipped": False})
    fake_metrics = AsyncMock()
    fake_metrics.get_all_plugin_metrics = AsyncMock(
        return_value={
            "global": {
                "total_cpu_percent": 0.0,
                "total_memory_mb": 0.0,
                "total_memory_uss_mb": 0.0,
                "total_memory_percent": 0.0,
                "total_threads": 0,
                "active_plugins": 0,
                "process_count": 0,
                "shared_process_count": 0,
            },
            "plugins": {},
            "processes": [],
        }
    )
    service = RuntimeSchedulerService(
        policy_store=store,
        planner=planner,
        shared_manager=mgr,
        metrics_service=fake_metrics,
        lifecycle_service=fake_lifecycle,
    )
    monkeypatch.setattr(routes_mod, "runtime_scheduler_service", service)

    clean_cfg = _make_plugin(tmp_path, "clean_manual")
    blocked_cfg = _make_plugin(tmp_path, "ctypes_blocked", code="import ctypes\nclass Demo: pass\n")

    old_plugins = dict(state.plugins)
    with state.acquire_plugins_write_lock():
        state.plugins["clean_manual"] = {
            "id": "clean_manual",
            "name": "Clean Manual",
            "version": "1.0.0",
            "config_path": str(clean_cfg),
        }
        state.plugins["ctypes_blocked"] = {
            "id": "ctypes_blocked",
            "name": "Blocked Plugin",
            "version": "1.0.0",
            "config_path": str(blocked_cfg),
        }

    app = FastAPI()
    register_exception_handlers(app)
    app.body_reads = 0  # type: ignore[attr-defined]

    async def _count_body(request, call_next):
        orig_receive = request._receive

        async def _wrapped_receive():
            message = await orig_receive()
            if message.get("type") == "http.request" and message.get("body"):
                app.body_reads += 1  # type: ignore[attr-defined]
            return message

        request._receive = _wrapped_receive
        return await call_next(request)

    app.middleware("http")(_count_body)
    app.include_router(routes_mod.router)
    try:
        yield app, store, fake_lifecycle
    finally:
        with state.acquire_plugins_write_lock():
            state.plugins.clear()
            state.plugins.update(old_plugins)


def _trusted_headers() -> dict[str, str]:
    return {
        "Origin": f"http://127.0.0.1:{mutation_auth.MAIN_SERVER_PORT}",
        "X-CSRF-Token": mutation_auth.AUTOSTART_CSRF_TOKEN,
    }


@pytest.mark.asyncio
async def test_runtime_routes_pool_crud_assignments_and_1b_rejection(runtime_app) -> None:
    app, store, fake_lifecycle = runtime_app
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:48912") as client:
        # Overview & pools read without CSRF headers.
        overview = await client.get("/plugin/runtime/overview")
        assert overview.status_code == 200
        body = overview.json()
        assert body["shared_host_enabled"] is True
        assert {p["pool_id"] for p in body["pools"]} >= {"builtin_shared", "market_shared"}

        # Create custom pool.
        created = await client.post(
            "/plugin/runtime/pools",
            json={"pool_id": "bridges", "max_plugins": 4, "watchdog_sensitivity": "strict"},
            headers=_trusted_headers(),
        )
        assert created.status_code == 200
        assert created.json()["pool"]["pool_id"] == "bridges"

        # Update custom pool.
        updated = await client.put(
            "/plugin/runtime/pools/bridges",
            json={"max_plugins": 8, "auto_demote": False},
            headers=_trusted_headers(),
        )
        assert updated.status_code == 200
        assert updated.json()["pool"]["max_plugins"] == 8
        assert updated.json()["pool"]["auto_demote"] is False

        # Eligible manual plugin can be assigned to custom shared pool with apply_now.
        assigned = await client.put(
            "/plugin/runtime/assignments/clean_manual",
            json={"target_mode": "shared", "pool_id": "bridges", "lock_assignment": True, "apply_now": True},
            headers=_trusted_headers(),
        )
        assert assigned.status_code == 200
        assert assigned.json()["override"]["pool_id"] == "bridges"
        assert assigned.json()["migrated"] is True
        fake_lifecycle.reload_plugin.assert_awaited_once_with("clean_manual", only_if_running=True)

        # Hard-blocked 1B plugin is rejected from shared pool with structured reason codes.
        rejected = await client.put(
            "/plugin/runtime/assignments/ctypes_blocked",
            json={"target_mode": "shared", "pool_id": "bridges"},
            headers=_trusted_headers(),
        )
        assert rejected.status_code == 400
        assert rejected.headers.get("X-Error-Code") == "PLUGIN_SHARED_HOST_INELIGIBLE"

        # Clear demotion.
        store.record_demotion(
            "clean_manual",
            plugin_version="1.0.0",
            reason_code="crash_suspect",
            pool_id="bridges",
        )
        cleared = await client.post(
            "/plugin/runtime/demotions/clean_manual/clear",
            json={"apply_now": False},
            headers=_trusted_headers(),
        )
        assert cleared.status_code == 200
        assert cleared.json()["cleared"] is True

        # Fault reporting toggle & fault events inspection.
        toggled = await client.put(
            "/plugin/runtime/fault-reporting",
            json={"enabled": True},
            headers=_trusted_headers(),
        )
        assert toggled.status_code == 200
        assert toggled.json()["marketplace_fault_reporting_enabled"] is True
        faults = await client.get("/plugin/runtime/fault-events")
        assert faults.status_code == 200
        assert faults.json()["marketplace_fault_reporting_enabled"] is True

        # Built-in pool delete rejected; custom pool delete succeeds.
        del_builtin = await client.delete(
            "/plugin/runtime/pools/builtin_shared",
            headers=_trusted_headers(),
        )
        assert del_builtin.status_code == 400
        del_custom = await client.delete(
            "/plugin/runtime/pools/bridges",
            headers=_trusted_headers(),
        )
        assert del_custom.status_code == 200
        assert del_custom.json()["affected_plugins"] == ["clean_manual"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "method,path,payload",
    [
        ("POST", "/plugin/runtime/pools", {"pool_id": "evil_pool"}),
        ("PUT", "/plugin/runtime/pools/builtin_shared", {"max_plugins": 4}),
        ("DELETE", "/plugin/runtime/pools/builtin_shared", None),
        ("PUT", "/plugin/runtime/assignments/clean_manual", {"target_mode": "dedicated"}),
        ("POST", "/plugin/runtime/demotions/clean_manual/clear", {"apply_now": False}),
        ("PUT", "/plugin/runtime/fault-reporting", {"enabled": True}),
        ("PUT", "/plugin/runtime/settings", {"shared_host_enabled": False}),
    ],
)
async def test_runtime_mutation_routes_reject_cross_site_and_missing_token_before_body_read(
    runtime_app,
    method: str,
    path: str,
    payload: dict | None,
) -> None:
    app, store, _ = runtime_app
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:48912") as client:
        # 1. Cross-site Origin rejected with 403 before reading body.
        app.body_reads = 0
        resp_evil = await client.request(
            method,
            path,
            json=payload,
            headers={
                "Origin": "https://evil.example",
                "X-CSRF-Token": mutation_auth.AUTOSTART_CSRF_TOKEN,
            },
        )
        assert resp_evil.status_code == 403
        assert resp_evil.headers.get("X-CSRF-Failure") == "origin"
        assert app.body_reads == 0

        # 2. Trusted Origin with missing token rejected with 403 token failure before body read.
        app.body_reads = 0
        resp_no_tok = await client.request(
            method,
            path,
            json=payload,
            headers={"Origin": f"http://127.0.0.1:{mutation_auth.MAIN_SERVER_PORT}"},
        )
        assert resp_no_tok.status_code == 403
        assert resp_no_tok.headers.get("X-CSRF-Failure") == "token"
        assert app.body_reads == 0

        # 3. Trusted Origin with wrong token rejected with 403 token failure before body read.
        app.body_reads = 0
        resp_bad_tok = await client.request(
            method,
            path,
            json=payload,
            headers={
                "Origin": f"http://127.0.0.1:{mutation_auth.MAIN_SERVER_PORT}",
                "X-CSRF-Token": "wrong-token",
            },
        )
        assert resp_bad_tok.status_code == 403
        assert resp_bad_tok.headers.get("X-CSRF-Failure") == "token"
        assert app.body_reads == 0

    assert store.get_pool("evil_pool") is None
    assert store.snapshot().marketplace_fault_reporting_enabled is False
    assert store.snapshot().shared_host_enabled is True


@pytest.mark.asyncio
async def test_delete_pool_preserves_worker_on_failed_migration_and_allows_retry(
    tmp_path: Path,
) -> None:
    from unittest.mock import AsyncMock, MagicMock

    from plugin.server.application.runtime.scheduler_service import RuntimeSchedulerService
    from plugin.server.application.runtime.tenant_planner import TenantPlanner
    from plugin.server.infrastructure.tenant_policy import TenantPolicyStore

    store = TenantPolicyStore(path=tmp_path / "policy.json")
    store.create_pool(pool_id="custom_a", max_plugins=4)
    store.set_assignment("alpha", target_mode="shared", pool_id="custom_a")

    live_members = ["alpha"]
    fake_pool = MagicMock()
    fake_pool.member_plugin_ids.side_effect = lambda: list(live_members)

    shared_mgr = MagicMock()
    shared_mgr.get_pool.side_effect = lambda pid: fake_pool if pid == "custom_a" and live_members else None
    shared_mgr.shutdown_pool = AsyncMock()

    reload_attempts = {"n": 0}

    async def _reload(pid: str, *, only_if_running: bool = False):
        reload_attempts["n"] += 1
        if reload_attempts["n"] == 1:
            raise RuntimeError("operation busy")
        live_members.clear()
        return {"success": True, "skipped": False}

    lifecycle_svc = MagicMock()
    lifecycle_svc.reload_plugin = AsyncMock(side_effect=_reload)

    svc = RuntimeSchedulerService(
        policy_store=store,
        planner=TenantPlanner(policy_store=store),
        shared_manager=shared_mgr,
        lifecycle_service=lifecycle_svc,
    )

    first = await svc.delete_pool("custom_a", apply_now=True)
    assert first["success"] is False
    assert first["pending_drain"] is True
    assert first["pool_shutdown"] is False
    assert len(first["failed_migrations"]) == 1
    shared_mgr.shutdown_pool.assert_not_awaited()

    # Retrying delete_pool must NOT 404 while live members remain, and shuts down once drained.
    second = await svc.delete_pool("custom_a", apply_now=True)
    assert second["success"] is True
    assert second["already_deleted"] is True
    assert second["pending_drain"] is False
    assert second["pool_shutdown"] is True
    shared_mgr.shutdown_pool.assert_awaited_once_with("custom_a")


@pytest.mark.asyncio
async def test_delete_pool_retry_recovers_stopped_tenant_after_failed_restart(
    tmp_path: Path,
) -> None:
    """When reload stops alpha (removing it from pool members) then fails start, retry still recovers alpha."""
    from unittest.mock import AsyncMock, MagicMock

    from plugin.server.application.runtime.scheduler_service import RuntimeSchedulerService
    from plugin.server.application.runtime.tenant_planner import TenantPlanner
    from plugin.server.infrastructure.tenant_policy import TenantPolicyStore

    store = TenantPolicyStore(path=tmp_path / "policy_stopped.json")
    store.create_pool(pool_id="custom_b", max_plugins=4)
    store.set_assignment("alpha", target_mode="shared", pool_id="custom_b")

    live_members = ["alpha"]
    fake_pool = MagicMock()
    fake_pool.member_plugin_ids.side_effect = lambda: list(live_members)

    shared_mgr = MagicMock()
    shared_mgr.get_pool.side_effect = lambda pid: fake_pool if pid == "custom_b" and live_members else None
    shared_mgr.shutdown_pool = AsyncMock()

    reloaded_ids: list[str] = []

    async def _reload(pid: str, *, only_if_running: bool = False):
        reloaded_ids.append(pid)
        if len(reloaded_ids) == 1:
            # Stop half succeeded (alpha removed from live_members), then start half failed!
            live_members.clear()
            raise RuntimeError("startup failed after stop")
        return {"success": True, "skipped": False}

    lifecycle_svc = MagicMock()
    lifecycle_svc.reload_plugin = AsyncMock(side_effect=_reload)

    svc = RuntimeSchedulerService(
        policy_store=store,
        planner=TenantPlanner(policy_store=store),
        shared_manager=shared_mgr,
        lifecycle_service=lifecycle_svc,
    )

    # First delete with trailing space must normalize pool_id when recording pending drain.
    first = await svc.delete_pool("custom_b ", apply_now=True)
    assert first["success"] is False
    assert first["pool_id"] == "custom_b"
    assert first["pending_drain"] is True
    assert "alpha" in first["remaining_plugins"]

    # Recreating same-named pool while pending drains remain must be rejected with 409!
    from plugin.server.domain.errors import ServerDomainError

    with pytest.raises(ServerDomainError) as exc_info:
        await svc.create_pool(pool_id="custom_b", max_plugins=4)
    assert exc_info.value.code == "POOL_DRAIN_PENDING"
    assert exc_info.value.status_code == 409

    # On retry with normalized pool_id (no trailing space), live_members is already empty,
    # yet delete_pool must NOT 404 and MUST recover alpha!
    second = await svc.delete_pool("custom_b", apply_now=True)
    assert second["success"] is True
    assert second["already_deleted"] is True
    assert second["pending_drain"] is False
    assert second["migrated_plugins"] == ["alpha"]
    assert reloaded_ids == ["alpha", "alpha"]


@pytest.mark.asyncio
async def test_clear_demotion_retry_recovers_failed_reload_and_avoids_capacity_one_self_count(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock

    import plugin.server.application.runtime.scheduler_service as sched_mod
    from plugin.server.application.runtime.scheduler_service import RuntimeSchedulerService
    from plugin.server.application.runtime.tenant_planner import TenantPlanner
    from plugin.server.infrastructure.tenant_policy import (
        BUILTIN_SHARED_POOL_ID,
        TenantPolicyStore,
    )

    store = TenantPolicyStore(path=tmp_path / "policy_clear.json")
    store.update_pool(BUILTIN_SHARED_POOL_ID, max_plugins=1)
    pdir = tmp_path / "alpha"
    pdir.mkdir()
    cfg = pdir / "plugin.toml"
    cfg.write_text('[plugin]\nid = "alpha"\nversion = "1.0.0"\nentry = "a:B"\n', encoding="utf-8")
    (pdir / "__init__.py").write_text("x = 1\n", encoding="utf-8")

    fake_pool = MagicMock()
    fake_pool.member_plugin_ids.return_value = ["alpha"]
    shared_mgr = MagicMock()
    shared_mgr.pool_member_counts.return_value = {BUILTIN_SHARED_POOL_ID: 1}
    shared_mgr.get_pool.side_effect = lambda pid: fake_pool if pid == BUILTIN_SHARED_POOL_ID else None

    lifecycle_svc = MagicMock()
    lifecycle_svc.reload_plugin = AsyncMock(return_value={"success": True, "skipped": False})

    planner = TenantPlanner(policy_store=store)
    svc = RuntimeSchedulerService(
        policy_store=store,
        planner=planner,
        shared_manager=shared_mgr,
        lifecycle_service=lifecycle_svc,
    )
    monkeypatch.setattr(sched_mod, "_get_cached_capability_report_sync", lambda *a, **k: None)

    # 1. Capacity-1 pool holding only alpha (already in builtin_shared, no demotion): must NOT reload!
    host_alpha = SimpleNamespace(isolation_mode="shared", pool_id=BUILTIN_SHARED_POOL_ID)
    meta_alpha = {"config_path": str(cfg), "name": "alpha", "version": "1.0.0"}
    monkeypatch.setattr(
        sched_mod,
        "_snapshot_plugins_and_hosts_sync",
        lambda: ({"alpha": meta_alpha}, {"alpha": host_alpha}),
    )
    real_eval = planner.resolve_placement
    monkeypatch.setattr(
        planner,
        "resolve_placement",
        lambda pid, path, **kw: real_eval(pid, path, install_channel="builtin", **kw),
    )
    res_same = await svc.clear_demotion("alpha", apply_now=True)
    assert res_same["migrated"] is False
    lifecycle_svc.reload_plugin.assert_not_awaited()

    # 2. Host is None because previous reload stopped alpha then failed startup -> recover!
    monkeypatch.setattr(
        sched_mod,
        "_snapshot_plugins_and_hosts_sync",
        lambda: ({"alpha": meta_alpha}, {}),
    )
    monkeypatch.setattr(sched_mod, "plugin_needs_hot_reload_recovery", lambda pid: pid == "alpha")
    res_recover = await svc.clear_demotion("alpha", apply_now=True)
    assert res_recover["migrated"] is True
    lifecycle_svc.reload_plugin.assert_awaited_once_with("alpha", only_if_running=True)

    # 3. Explicitly stopped plugin (no pending hot-reload recovery): must stay stopped.
    lifecycle_svc.reload_plugin.reset_mock()
    monkeypatch.setattr(sched_mod, "plugin_needs_hot_reload_recovery", lambda _pid: False)
    res_stopped = await svc.clear_demotion("alpha", apply_now=True)
    assert res_stopped["migrated"] is False
    lifecycle_svc.reload_plugin.assert_not_awaited()


@pytest.mark.asyncio
async def test_update_pool_surfaces_unacknowledged_live_watchdog_sync(tmp_path: Path) -> None:
    from unittest.mock import AsyncMock, MagicMock

    from plugin.server.application.runtime.scheduler_service import RuntimeSchedulerService
    from plugin.server.application.runtime.tenant_planner import TenantPlanner
    from plugin.server.infrastructure.tenant_policy import BUILTIN_SHARED_POOL_ID, TenantPolicyStore

    store = TenantPolicyStore(path=tmp_path / "policy.json")
    shared_mgr = MagicMock()
    shared_mgr.sync_pool_policy = AsyncMock(
        return_value={
            "applied": False,
            "live_worker": True,
            "pending_sync": True,
            "error": "worker timeout",
        }
    )
    svc = RuntimeSchedulerService(
        policy_store=store,
        planner=TenantPlanner(policy_store=store),
        shared_manager=shared_mgr,
    )
    res = await svc.update_pool(BUILTIN_SHARED_POOL_ID, watchdog_sensitivity="strict")
    assert res["persisted"] is True
    assert res["live_sync_applied"] is False
    assert res["pending_policy_sync"] is True
    assert res["success"] is False
    assert res["sync_error"] == "worker timeout"


@pytest.mark.asyncio
async def test_concurrent_create_pool_blocked_during_delete_drain_and_allowed_after_completion(
    tmp_path: Path,
) -> None:
    """POST /pools must reject same-name creation while DELETE drain is awaiting tenant reload."""
    import asyncio
    from unittest.mock import AsyncMock, MagicMock

    from plugin.server.application.runtime.scheduler_service import RuntimeSchedulerService
    from plugin.server.application.runtime.tenant_planner import TenantPlanner
    from plugin.server.domain.errors import ServerDomainError
    from plugin.server.infrastructure.tenant_policy import TenantPolicyStore

    store = TenantPolicyStore(path=tmp_path / "drain_race_policy.json")
    store.create_pool(pool_id="custom_drain", max_plugins=4)
    store.set_assignment("plug_x", target_mode="shared", pool_id="custom_drain")

    reload_entered = asyncio.Event()
    reload_release = asyncio.Event()
    fail_reload = True

    class _FakeLifecycle:
        async def reload_plugin(self, plugin_id: str, *, only_if_running: bool = True) -> dict:
            reload_entered.set()
            await reload_release.wait()
            if fail_reload:
                raise RuntimeError("transient reload failure")
            return {"skipped": False}

    shared_mgr = MagicMock()
    shared_mgr.get_pool.return_value = None
    shared_mgr.shutdown_pool = AsyncMock()
    svc = RuntimeSchedulerService(
        policy_store=store,
        planner=TenantPlanner(policy_store=store),
        shared_manager=shared_mgr,
        lifecycle_service=_FakeLifecycle(),  # type: ignore[arg-type]
    )

    delete_task = asyncio.create_task(svc.delete_pool("custom_drain", apply_now=True))
    await asyncio.wait_for(reload_entered.wait(), timeout=2.0)

    # While DELETE is mid-reload, concurrent create_pool MUST fail with 409 POOL_DRAIN_PENDING!
    with pytest.raises(ServerDomainError) as exc_info:
        await svc.create_pool(pool_id="custom_drain", max_plugins=4)
    assert exc_info.value.code == "POOL_DRAIN_PENDING"
    assert exc_info.value.status_code == 409

    # Even after DELETE finishes with a failed migration, create_pool stays blocked.
    reload_release.set()
    del_res = await delete_task
    assert del_res["success"] is False
    assert del_res["pending_drain"] is True
    with pytest.raises(ServerDomainError) as exc_info2:
        await svc.create_pool(pool_id="custom_drain", max_plugins=4)
    assert exc_info2.value.code == "POOL_DRAIN_PENDING"

    # Retrying delete_pool cleanly clears drain state and allows recreation.
    fail_reload = False
    retry_res = await svc.delete_pool("custom_drain", apply_now=True)
    assert retry_res["success"] is True
    assert retry_res["pending_drain"] is False
    created = await svc.create_pool(pool_id="custom_drain", max_plugins=4)
    assert created["success"] is True
    assert created["pool"]["pool_id"] == "custom_drain"

    # Cancellation during in-flight adelete_pool() MUST wait for delete to settle,
    # record pending drains, and keep blocking same-name create_pool until retry finishes!
    store.set_assignment("plug_cancel", target_mode="shared", pool_id="custom_drain")
    del_entered = asyncio.Event()
    del_release = asyncio.Event()
    real_adelete = store.adelete_pool

    async def _slow_adelete(pid: str) -> list[str]:
        del_entered.set()
        await del_release.wait()
        return await real_adelete(pid)

    store.adelete_pool = _slow_adelete  # type: ignore[method-assign]
    cancel_task = asyncio.create_task(svc.delete_pool("custom_drain", apply_now=True))
    await asyncio.wait_for(del_entered.wait(), timeout=2.0)
    cancel_task.cancel()
    await asyncio.sleep(0.05)
    assert not cancel_task.done()  # Shielded until background adelete_pool completes!
    del_release.set()
    with pytest.raises(asyncio.CancelledError):
        await cancel_task

    assert "plug_cancel" in svc._pending_pool_drains.get("custom_drain", set())
    with pytest.raises(ServerDomainError) as exc_info3:
        await svc.create_pool(pool_id="custom_drain", max_plugins=4)
    assert exc_info3.value.code == "POOL_DRAIN_PENDING"

    store.adelete_pool = real_adelete  # type: ignore[method-assign]
    retry_after_cancel = await svc.delete_pool("custom_drain", apply_now=True)
    assert retry_after_cancel["success"] is True
    recreated = await svc.create_pool(pool_id="custom_drain", max_plugins=4)
    assert recreated["success"] is True

    # delete_pool(apply_now=False) leaving live members in the deleted pool MUST also block
    # same-name create_pool until those live members drain, then allow recreation.
    live_members = ["plug_still_running"]
    fake_live_pool = MagicMock()
    fake_live_pool.member_plugin_ids.side_effect = lambda: list(live_members)
    shared_mgr.get_pool.side_effect = lambda pid: fake_live_pool if pid == "custom_drain" and live_members else None

    del_deferred = await svc.delete_pool("custom_drain", apply_now=False)
    assert del_deferred["success"] is True
    assert del_deferred["pending_drain"] is True
    assert del_deferred["remaining_plugins"] == ["plug_still_running"]

    with pytest.raises(ServerDomainError) as exc_info4:
        await svc.create_pool(pool_id="custom_drain", max_plugins=4)
    assert exc_info4.value.code == "POOL_DRAIN_PENDING"
    assert exc_info4.value.status_code == 409

    live_members.clear()
    recreated_after_drain = await svc.create_pool(pool_id="custom_drain", max_plugins=4)
    assert recreated_after_drain["success"] is True


def test_bus_subscription_separates_host_table_lock_from_downlink_sender_lookup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Host-table read-lock failure must still tag shared subscriptions via bound sender or fail 503."""
    from contextlib import contextmanager

    from plugin.core.state import state
    from plugin.server.application.bus.subscription_service import BusSubscriptionService
    from plugin.server.domain.errors import ServerDomainError

    svc = BusSubscriptionService()
    plugin_id = "sub_lock_fallback_shared"

    @contextmanager
    def _failing_read_lock(*_a, **_k):
        raise TimeoutError("plugin_hosts lock busy")
        yield  # pragma: no cover

    class _FakeSharedComm:
        _host_instance_id = "shared-inst-xyz"

        def send_plugin_response(self, *_a, **_k) -> None:
            pass

    monkeypatch.setattr(state, "acquire_plugin_hosts_read_lock", _failing_read_lock)

    # 1. Bound shared downlink sender still tags host_instance_id despite host-table lock failure!
    fake_comm = _FakeSharedComm()
    state.register_downlink_sender(plugin_id, fake_comm.send_plugin_response)
    try:
        res = svc.subscribe(
            from_plugin=plugin_id,
            bus="messages",
            rules=["add"],
            deliver="delta",
            debounce_ms=0,
            timeout=5.0,
        )
        sub_id = str(res["sub_id"])
        subs = state.get_bus_subscriptions("messages")
        assert subs[sub_id]["host_instance_id"] == "shared-inst-xyz"
        removed = state.remove_bus_subscriptions_for_plugin(plugin_id, host_instance_id="shared-inst-xyz")
        assert removed == 1
    finally:
        state.remove_downlink_sender(plugin_id)
        state.remove_bus_subscriptions_for_plugin(plugin_id)

    # 2. If host-table lock fails AND no bound sender exists, reject with 503 BUSY (never save untagged)!
    with pytest.raises(ServerDomainError) as exc_info:
        svc.subscribe(
            from_plugin=plugin_id,
            bus="messages",
            rules=["add"],
            deliver="delta",
            debounce_ms=0,
            timeout=5.0,
        )
    assert exc_info.value.code == "BUSY"
    assert exc_info.value.status_code == 503
