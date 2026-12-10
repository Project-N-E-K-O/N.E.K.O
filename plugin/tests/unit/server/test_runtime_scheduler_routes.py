"""Unit and pre-body CSRF/Origin security tests for /plugin/runtime/* routes."""
from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI

from plugin.core.shared_host import SharedHostManager
from plugin.core.state import state
from plugin.server.application.runtime import scheduler_service as sched_mod
from plugin.server.application.runtime.tenant_planner import TenantPlanner
from plugin.server.infrastructure import mutation_auth
from plugin.server.infrastructure.exceptions import register_exception_handlers
from plugin.server.infrastructure.tenant_policy import TenantPolicyStore
from plugin.server.routes import runtime_scheduler as routes_mod

RuntimeSchedulerService = sched_mod.RuntimeSchedulerService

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

    async def _reload(
        pid: str,
        *,
        only_if_running: bool = False,
        only_if_in_pool: str | None = None,
    ):
        del pid, only_if_running
        assert only_if_in_pool == "custom_a"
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
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Real reload_plugin: manually stopped plugin stays stopped, while failed-restart tenant recovers on retry."""
    from unittest.mock import AsyncMock, MagicMock

    from plugin.server.application.plugins.lifecycle_service import PluginLifecycleService
    from plugin.server.domain.errors import ServerDomainError

    store = TenantPolicyStore(path=tmp_path / "policy_stopped.json")
    store.create_pool(pool_id="custom_b", max_plugins=4)
    store.set_assignment("alpha", target_mode="shared", pool_id="custom_b")
    store.set_assignment("beta_stopped", target_mode="shared", pool_id="custom_b")

    live_members = ["alpha"]
    fake_pool = MagicMock()
    fake_pool.member_plugin_ids.side_effect = lambda: list(live_members)

    shared_mgr = MagicMock()
    shared_mgr.get_pool.side_effect = lambda pid: fake_pool if pid == "custom_b" and live_members else None
    shared_mgr.list_pools.side_effect = lambda: [fake_pool] if live_members else []
    shared_mgr.shutdown_pool = AsyncMock(return_value=True)

    real_lc = PluginLifecycleService()
    monkeypatch.setenv("NEKO_PLUGIN_OPERATION_LOCK_PATH", str(tmp_path / ".op.lock"))
    monkeypatch.setattr(
        "plugin.server.application.plugin_project_commands.require_plugin_project_available",
        lambda _pid: None,
    )
    monkeypatch.setattr(
        "plugin.server.application.plugins.lifecycle_service._preflight_project_source",
        AsyncMock(return_value=None),
    )
    monkeypatch.setattr(
        "plugin.server.application.plugins.lifecycle_service._clear_static_ui_config_sync",
        lambda _pid: None,
    )
    monkeypatch.setattr(
        "plugin.server.application.plugins.capability_analysis_service.schedule_analysis",
        lambda _pid: None,
    )

    running_set = {"alpha"}
    stopped_ids: list[str] = []
    started_ids: list[str] = []

    monkeypatch.setattr(
        "plugin.server.application.plugins.lifecycle_service._plugin_is_running_sync",
        lambda pid: pid in running_set,
    )

    async def _mock_stop(pid: str) -> dict:
        stopped_ids.append(pid)
        running_set.discard(pid)
        if pid in live_members:
            live_members.remove(pid)
        with state.acquire_plugin_hosts_write_lock():
            state.plugin_hosts.pop(pid, None)
        return {"success": True}

    async def _mock_start(pid: str, *, persist_user_intent: bool = True) -> dict:
        del persist_user_intent
        started_ids.append(pid)
        if pid == "alpha" and len(started_ids) == 1:
            raise RuntimeError("startup failed after stop")
        running_set.add(pid)
        return {"success": True, "skipped": False}

    monkeypatch.setattr(real_lc, "stop_plugin", AsyncMock(side_effect=_mock_stop))
    monkeypatch.setattr(real_lc, "start_plugin", AsyncMock(side_effect=_mock_start))

    svc = RuntimeSchedulerService(
        policy_store=store,
        planner=TenantPlanner(policy_store=store),
        shared_manager=shared_mgr,
        lifecycle_service=real_lc,
    )

    host_alpha = MagicMock(isolation_mode="shared", pool_id="custom_b")
    with state.acquire_plugin_hosts_write_lock():
        state.plugin_hosts["alpha"] = host_alpha
    try:
        # First delete with trailing space must normalize pool_id when recording pending drain.
        # beta_stopped is manually stopped -> real reload_plugin(only_if_running=True) skips it!
        first = await svc.delete_pool("custom_b ", apply_now=True)
        assert first["success"] is False
        assert first["pool_id"] == "custom_b"
        assert first["pending_drain"] is True
        assert "alpha" in first["remaining_plugins"]
        assert "beta_stopped" not in started_ids
        assert "beta_stopped" not in stopped_ids

        # Recreating same-named pool while pending drains remain must be rejected with 409!
        with pytest.raises(ServerDomainError) as exc_info:
            await svc.create_pool(pool_id="custom_b", max_plugins=4)
        assert exc_info.value.code == "POOL_DRAIN_PENDING"
        assert exc_info.value.status_code == 409

        # On retry with normalized pool_id, live_members is already empty, yet delete_pool must
        # NOT 404, MUST recover alpha (via hot-reload recovery), and MUST still never start beta_stopped!
        second = await svc.delete_pool("custom_b", apply_now=True)
        assert second["success"] is True
        assert second["already_deleted"] is True
        assert second["pending_drain"] is False
        assert second["migrated_plugins"] == ["alpha"]
        assert started_ids == ["alpha", "alpha"]
        assert "beta_stopped" not in started_ids
    finally:
        with state.acquire_plugin_hosts_write_lock():
            state.plugin_hosts.pop("alpha", None)


@pytest.mark.asyncio
async def test_clear_demotion_retry_recovers_failed_reload_and_avoids_capacity_one_self_count(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock

    from plugin.server.infrastructure.tenant_policy import (
        BUILTIN_SHARED_POOL_ID,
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

    from plugin.server.infrastructure.tenant_policy import BUILTIN_SHARED_POOL_ID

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

    from plugin.server.domain.errors import ServerDomainError

    store = TenantPolicyStore(path=tmp_path / "drain_race_policy.json")
    store.create_pool(pool_id="custom_drain", max_plugins=4)
    store.set_assignment("plug_x", target_mode="shared", pool_id="custom_drain")

    reload_entered = asyncio.Event()
    reload_release = asyncio.Event()
    fail_reload = True

    class _FakeLifecycle:
        async def reload_plugin(
            self,
            plugin_id: str,
            *,
            only_if_running: bool = True,
            only_if_in_pool: str | None = None,
        ) -> dict:
            del plugin_id, only_if_running
            assert only_if_in_pool == "custom_drain"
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

    # While DELETE is mid-reload, concurrent create_pool MUST fail promptly with 409 POOL_DRAIN_PENDING!
    try:
        with pytest.raises(ServerDomainError) as exc_info:
            await asyncio.wait_for(
                svc.create_pool(pool_id="custom_drain", max_plugins=4),
                timeout=2.0,
            )
        assert exc_info.value.code == "POOL_DRAIN_PENDING"
        assert exc_info.value.status_code == 409
    finally:
        reload_release.set()
        del_res = await asyncio.wait_for(delete_task, timeout=2.0)

    # Even after DELETE finishes with a failed migration, create_pool stays blocked.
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


@pytest.mark.asyncio
async def test_round5_pool_lock_reclaim_budget_shielded_put_deferred_cancel_and_stubborn_shutdown(
    tmp_path: Path,
) -> None:
    """Verify Round-5 scheduler fixes: lock entry reclamation, bounded_operation_wait on pool lock,
    shielded PUT live sync on cancel, apply_now=False cancel avoiding spurious pending drains,
    shielded shutdown_pool on cancel, and unconfirmed shutdown_pool blocking recreation.
    """
    import asyncio
    from unittest.mock import AsyncMock, MagicMock

    from plugin.server.application.plugins.operation_lock import (
        PluginOperationBusy,
        bounded_operation_wait,
    )
    from plugin.server.domain.errors import ServerDomainError

    store = TenantPolicyStore(path=tmp_path / "r5_sched.json")
    shared_mgr = MagicMock()
    shared_mgr.get_pool.return_value = None
    shared_mgr.shutdown_pool = AsyncMock(return_value=True)
    shared_mgr.sync_pool_policy = AsyncMock(return_value={"applied": True, "live_worker": True, "pending_sync": False})
    lifecycle_svc = MagicMock()
    lifecycle_svc.reload_plugin = AsyncMock(return_value={"skipped": False})

    svc = RuntimeSchedulerService(
        policy_store=store,
        planner=TenantPlanner(policy_store=store),
        shared_manager=shared_mgr,
        lifecycle_service=lifecycle_svc,
    )

    # 1. Missing-pool 404 reclaims pool lock entry immediately (zero leak).
    with pytest.raises(ServerDomainError) as nf:
        await svc.delete_pool("nonexistent_1")
    assert nf.value.code == "POOL_NOT_FOUND"
    assert "nonexistent_1" not in svc._pool_lifecycle_locks

    # 2. bounded_operation_wait bounds DELETE waiting on pool lock -> raises PluginOperationBusy.
    store.create_pool(pool_id="busy_pool", max_plugins=4)
    store.set_assignment("plug_b", target_mode="shared", pool_id="busy_pool")
    reload_entered = asyncio.Event()
    reload_release = asyncio.Event()

    async def _blocking_reload(
        pid: str,
        *,
        only_if_running: bool = True,
        only_if_in_pool: str | None = None,
    ) -> dict:
        del pid, only_if_running
        assert only_if_in_pool == "busy_pool"
        reload_entered.set()
        await reload_release.wait()
        return {"skipped": False}

    lifecycle_svc.reload_plugin = AsyncMock(side_effect=_blocking_reload)
    first_del = asyncio.create_task(svc.delete_pool("busy_pool", apply_now=True))
    await asyncio.wait_for(reload_entered.wait(), timeout=2.0)
    try:
        with bounded_operation_wait(0.05):
            with pytest.raises(PluginOperationBusy):
                await asyncio.wait_for(svc.delete_pool("busy_pool", apply_now=True), timeout=2.0)
        # Lock entry stays alive for first_del while it still holds it!
        assert "busy_pool" in svc._pool_lifecycle_locks
    finally:
        reload_release.set()
        await asyncio.wait_for(first_del, timeout=2.0)
    # After final holder exits, lock entry is reclaimed!
    assert "busy_pool" not in svc._pool_lifecycle_locks

    # 3. Cancelled PUT during aupdate_pool still finishes shielded sync_pool_policy before exiting lock.
    store.create_pool(pool_id="put_pool", max_plugins=4)
    upd_entered = asyncio.Event()
    upd_release = asyncio.Event()
    sync_started = asyncio.Event()
    sync_release = asyncio.Event()
    sync_done = False
    real_aupdate = store.aupdate_pool

    async def _slow_aupdate(pid: str, **kwargs):
        upd_entered.set()
        await upd_release.wait()
        return await real_aupdate(pid, **kwargs)

    async def _slow_sync(pol):
        nonlocal sync_done
        sync_started.set()
        await sync_release.wait()
        sync_done = True
        return {"applied": True, "live_worker": True, "pending_sync": False}

    store.aupdate_pool = _slow_aupdate  # type: ignore[method-assign]
    shared_mgr.sync_pool_policy = AsyncMock(side_effect=_slow_sync)
    put_task = asyncio.create_task(svc.update_pool("put_pool", watchdog_sensitivity="strict"))
    await asyncio.wait_for(upd_entered.wait(), timeout=2.0)
    put_task.cancel()
    await asyncio.sleep(0.03)
    assert not put_task.done()
    upd_release.set()
    await asyncio.wait_for(sync_started.wait(), timeout=2.0)
    assert not put_task.done()  # Still shielded through live sync!
    sync_release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(put_task, timeout=2.0)
    assert sync_done is True
    assert store.get_pool("put_pool").watchdog_sensitivity == "strict"
    assert "put_pool" not in svc._pool_lifecycle_locks
    store.aupdate_pool = real_aupdate  # type: ignore[method-assign]

    # 4. Cancelled DELETE(apply_now=False) during adelete_pool must NOT add running members to
    #    _pending_pool_drains; once live members stop, create_pool succeeds without another DELETE.
    store.create_pool(pool_id="def_cancel_pool", max_plugins=4)
    live_members_def = ["plug_def"]
    fake_def_pool = MagicMock()
    fake_def_pool.member_plugin_ids.side_effect = lambda: list(live_members_def)
    fake_def_pool.is_alive.side_effect = lambda: bool(live_members_def)
    shared_mgr.get_pool.side_effect = (
        lambda pid: fake_def_pool if pid == "def_cancel_pool" and live_members_def else None
    )
    del_def_entered = asyncio.Event()
    del_def_release = asyncio.Event()
    real_adelete = store.adelete_pool

    async def _slow_adelete_def(pid: str):
        del_def_entered.set()
        await del_def_release.wait()
        return await real_adelete(pid)

    store.adelete_pool = _slow_adelete_def  # type: ignore[method-assign]
    def_task = asyncio.create_task(svc.delete_pool("def_cancel_pool", apply_now=False))
    await asyncio.wait_for(del_def_entered.wait(), timeout=2.0)
    def_task.cancel()
    del_def_release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(def_task, timeout=2.0)
    store.adelete_pool = real_adelete  # type: ignore[method-assign]
    assert "def_cancel_pool" not in svc._pending_pool_drains
    # Still blocked while live_members_def is non-empty.
    with pytest.raises(ServerDomainError) as still_live:
        await svc.create_pool(pool_id="def_cancel_pool", max_plugins=4)
    assert still_live.value.code == "POOL_DRAIN_PENDING"
    # Once live member stops normally, recreation succeeds immediately!
    live_members_def.clear()
    recreated = await svc.create_pool(pool_id="def_cancel_pool", max_plugins=4)
    assert recreated["success"] is True

    # 5. Shielded shutdown_pool on DELETE cancel + stubborn shutdown_pool returning False blocks
    #    recreation and allows retry DELETE (not 404).
    store.create_pool(pool_id="stub_del_pool", max_plugins=4)
    stub_alive = [True]
    stub_pool = MagicMock()
    stub_pool.member_plugin_ids.return_value = []
    stub_pool.is_alive.side_effect = lambda: stub_alive[0]
    shared_mgr.get_pool.side_effect = (
        lambda pid: stub_pool if pid == "stub_del_pool" and stub_alive[0] else None
    )
    sh_entered = asyncio.Event()
    sh_release = asyncio.Event()
    sh_finished = False
    sh_return = [False]

    async def _slow_shutdown(pid: str) -> bool:
        nonlocal sh_finished
        del pid
        sh_entered.set()
        await sh_release.wait()
        sh_finished = True
        if sh_return[0]:
            stub_alive[0] = False
        return sh_return[0]

    shared_mgr.shutdown_pool = AsyncMock(side_effect=_slow_shutdown)
    t_sh_cancel = asyncio.create_task(svc.delete_pool("stub_del_pool", apply_now=False))
    await asyncio.wait_for(sh_entered.wait(), timeout=2.0)
    t_sh_cancel.cancel()
    await asyncio.sleep(0.03)
    assert not t_sh_cancel.done()  # Shielded until shutdown_pool completes!
    sh_release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(t_sh_cancel, timeout=2.0)
    assert sh_finished is True

    # Stubborn worker still alive -> create_pool blocked with 409 POOL_DRAIN_PENDING!
    with pytest.raises(ServerDomainError) as stub_blk:
        await svc.create_pool(pool_id="stub_del_pool", max_plugins=4)
    assert stub_blk.value.code == "POOL_DRAIN_PENDING"

    # Retry DELETE while worker still refuses to exit -> NOT 404, reports pool_shutdown=False, success=False.
    res_still_stub = await svc.delete_pool("stub_del_pool", apply_now=False)
    assert res_still_stub["already_deleted"] is True
    assert res_still_stub["pool_shutdown"] is False
    assert res_still_stub["pending_drain"] is True
    assert res_still_stub["success"] is False

    # Retry DELETE once worker finally exits -> pool_shutdown=True, recreation allowed!
    sh_return[0] = True
    res_exited = await svc.delete_pool("stub_del_pool", apply_now=False)
    assert res_exited["pool_shutdown"] is True
    assert res_exited["pending_drain"] is False
    assert res_exited["success"] is True
    rec_stub = await svc.create_pool(pool_id="stub_del_pool", max_plugins=4)
    assert rec_stub["success"] is True


@pytest.mark.asyncio
async def test_round6_scheduler_cancel_retry_migration_and_inflight_unload_fixes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify Round-6 scheduler fixes (POST cancel shield, PUT/DELETE OSError cancel, dead-pool retry,
    already-migrated skip, bounded wait on in-flight unloads, and skipped targets not re-queued)."""
    import asyncio
    from unittest.mock import AsyncMock, MagicMock

    from plugin.core.state import state as plugin_state
    from plugin.server.domain.errors import ServerDomainError

    store = TenantPolicyStore(path=tmp_path / "r6_sched_policy.json")
    shared_mgr = MagicMock()
    shared_mgr.get_pool.return_value = None
    shared_mgr.list_pools.return_value = []
    shared_mgr.pool_member_counts.return_value = {}
    shared_mgr.pool_telemetry_snapshots.return_value = {}
    shared_mgr.refresh_all_telemetry = AsyncMock(return_value={})
    shared_mgr.sync_pool_policy = AsyncMock(
        return_value={"applied": True, "live_worker": False, "pending_sync": False}
    )
    shared_mgr.shutdown_pool = AsyncMock(return_value=True)
    lifecycle_svc = MagicMock()
    lifecycle_svc.reload_plugin = AsyncMock(return_value={"skipped": False})

    svc = RuntimeSchedulerService(
        policy_store=store,
        planner=TenantPlanner(policy_store=store),
        shared_manager=shared_mgr,
        lifecycle_service=lifecycle_svc,
    )

    # 1. Cancelled POST waits for started acreate_pool write to settle before releasing per-pool lock.
    create_entered = asyncio.Event()
    create_release = asyncio.Event()
    create_committed = False
    real_acreate = store.acreate_pool

    async def _slow_acreate(**kwargs):
        nonlocal create_committed
        create_entered.set()
        await create_release.wait()
        res = await real_acreate(**kwargs)
        create_committed = True
        return res

    monkeypatch.setattr(store, "acreate_pool", _slow_acreate)
    t_post = asyncio.create_task(svc.create_pool(pool_id="post_shield_pool", max_plugins=4))
    await asyncio.wait_for(create_entered.wait(), timeout=2.0)
    t_post.cancel()
    await asyncio.sleep(0.03)
    assert not t_post.done()
    assert "post_shield_pool" in svc._pool_lifecycle_locks
    create_release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(t_post, timeout=2.0)
    assert create_committed is True
    assert store.get_pool("post_shield_pool") is not None
    monkeypatch.undo()

    # 2. Cancelled PUT and DELETE propagate CancelledError even if background write raises OSError.
    put_entered = asyncio.Event()
    put_release = asyncio.Event()

    async def _failing_aupdate(pid: str, **kwargs):
        del pid, kwargs
        put_entered.set()
        await put_release.wait()
        raise PermissionError("stat failed")

    monkeypatch.setattr(store, "aupdate_pool", _failing_aupdate)
    t_put_err = asyncio.create_task(svc.update_pool("post_shield_pool", max_plugins=8))
    await asyncio.wait_for(put_entered.wait(), timeout=2.0)
    t_put_err.cancel()
    await asyncio.sleep(0.02)
    put_release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(t_put_err, timeout=2.0)
    monkeypatch.undo()

    del_entered = asyncio.Event()
    del_release = asyncio.Event()

    async def _failing_adelete(pid: str):
        del pid
        del_entered.set()
        await del_release.wait()
        raise OSError("policy file unreadable")

    monkeypatch.setattr(store, "adelete_pool", _failing_adelete)
    t_del_err = asyncio.create_task(svc.delete_pool("post_shield_pool", apply_now=True))
    await asyncio.wait_for(del_entered.wait(), timeout=2.0)
    t_del_err.cancel()
    await asyncio.sleep(0.02)
    del_release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(t_del_err, timeout=2.0)
    assert "post_shield_pool" not in svc._pending_pool_drains
    monkeypatch.undo()

    # 3. Retry DELETE succeeds when a previously failed delete left a registered pool object whose
    #    worker exited on its own (empty members + is_alive() == False), instead of returning 404.
    dead_reg = [True]
    dead_pool_obj = MagicMock()
    dead_pool_obj.member_plugin_ids.return_value = []
    dead_pool_obj.is_alive.return_value = False
    dead_pool_obj.wait_for_active_unloads = AsyncMock(return_value=True)
    shared_mgr.get_pool.side_effect = (
        lambda pid: dead_pool_obj if pid == "exited_orphan_pool" and dead_reg[0] else None
    )

    async def _evict_dead(pid: str) -> bool:
        if pid == "exited_orphan_pool":
            dead_reg[0] = False
        return True

    shared_mgr.shutdown_pool = AsyncMock(side_effect=_evict_dead)
    res_dead_retry = await svc.delete_pool("exited_orphan_pool", apply_now=False)
    assert res_dead_retry["already_deleted"] is True
    assert res_dead_retry["pool_shutdown"] is True
    assert res_dead_retry["pending_drain"] is False
    assert dead_reg[0] is False
    # After retirement, another DELETE returns 404 POOL_NOT_FOUND.
    with pytest.raises(ServerDomainError) as nf2:
        await svc.delete_pool("exited_orphan_pool", apply_now=False)
    assert nf2.value.code == "POOL_NOT_FOUND"

    # 4. DELETE skips reloading a plugin that already migrated to pool B while reloading ones still in A.
    store.create_pool(pool_id="pool_del_a", max_plugins=4)
    store.create_pool(pool_id="pool_dest_b", max_plugins=4)
    store.set_assignment("plug_moved_b", target_mode="shared", pool_id="pool_del_a")
    store.set_assignment("plug_still_a", target_mode="shared", pool_id="pool_del_a")
    reloaded_ids: list[str] = []

    async def _rec_reload(
        pid: str,
        *,
        only_if_running: bool = True,
        only_if_in_pool: str | None = None,
    ) -> dict:
        del only_if_running
        assert only_if_in_pool == "pool_del_a"
        reloaded_ids.append(pid)
        return {"skipped": False}

    lifecycle_svc.reload_plugin = AsyncMock(side_effect=_rec_reload)
    shared_mgr.get_pool.side_effect = None
    shared_mgr.get_pool.return_value = None
    shared_mgr.shutdown_pool = AsyncMock(return_value=True)
    host_b = MagicMock(isolation_mode="shared", pool_id="pool_dest_b")
    host_a = MagicMock(isolation_mode="shared", pool_id="pool_del_a")
    with plugin_state.acquire_plugin_hosts_write_lock():
        plugin_state.plugin_hosts["plug_moved_b"] = host_b
        plugin_state.plugin_hosts["plug_still_a"] = host_a
    try:
        res_skip_b = await svc.delete_pool("pool_del_a", apply_now=True)
        assert res_skip_b["success"] is True
        assert reloaded_ids == ["plug_still_a"]
        assert "plug_moved_b" not in reloaded_ids
    finally:
        with plugin_state.acquire_plugin_hosts_write_lock():
            plugin_state.plugin_hosts.pop("plug_moved_b", None)
            plugin_state.plugin_hosts.pop("plug_still_a", None)

    # 5. Bounded wait for in-flight unloads before shutting down an empty pool during DELETE.
    store.create_pool(pool_id="unloading_pool", max_plugins=4)
    unload_wait_entered = asyncio.Event()
    unload_wait_release = asyncio.Event()
    shutdown_called_after_unload: list[bool] = []
    unloading_pool_obj = MagicMock()
    unloading_pool_obj.member_plugin_ids.return_value = []
    unloading_pool_obj.is_alive.return_value = False
    unloading_pool_obj.active_unload_count.return_value = 1

    async def _wait_unloads(*, timeout: float = 5.0) -> bool:
        del timeout
        unload_wait_entered.set()
        await unload_wait_release.wait()
        unloading_pool_obj.active_unload_count.return_value = 0
        return True

    unloading_pool_obj.wait_for_active_unloads = AsyncMock(side_effect=_wait_unloads)
    shared_mgr.get_pool.side_effect = lambda pid: unloading_pool_obj if pid == "unloading_pool" else None

    async def _shutdown_after_unload(pid: str) -> bool:
        del pid
        shutdown_called_after_unload.append(unloading_pool_obj.active_unload_count() == 0)
        shared_mgr.get_pool.side_effect = None
        shared_mgr.get_pool.return_value = None
        return True

    shared_mgr.shutdown_pool = AsyncMock(side_effect=_shutdown_after_unload)
    t_unload_del = asyncio.create_task(svc.delete_pool("unloading_pool", apply_now=False))
    await asyncio.wait_for(unload_wait_entered.wait(), timeout=2.0)
    assert shutdown_called_after_unload == []  # Waiting for in-flight unload before shutting down!
    unload_wait_release.set()
    res_unld = await asyncio.wait_for(t_unload_del, timeout=2.0)
    assert res_unld["pool_shutdown"] is True
    assert shutdown_called_after_unload == [True]

    # 6. Cancelled shutdown wait does NOT restore explicitly skipped (stopped) plugins into pending drains.
    store.create_pool(pool_id="skip_cancel_pool", max_plugins=4)
    store.set_assignment("plug_stopped", target_mode="shared", pool_id="skip_cancel_pool")
    lifecycle_svc.reload_plugin = AsyncMock(return_value={"skipped": True})
    sc_entered = asyncio.Event()
    sc_release = asyncio.Event()

    async def _slow_sc_shutdown(pid: str) -> bool:
        del pid
        sc_entered.set()
        await sc_release.wait()
        return True

    shared_mgr.get_pool.side_effect = None
    shared_mgr.get_pool.return_value = None
    shared_mgr.shutdown_pool = AsyncMock(side_effect=_slow_sc_shutdown)
    t_sc = asyncio.create_task(svc.delete_pool("skip_cancel_pool", apply_now=True))
    await asyncio.wait_for(sc_entered.wait(), timeout=2.0)
    t_sc.cancel()
    await asyncio.sleep(0.02)
    sc_release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(t_sc, timeout=2.0)
    assert "skip_cancel_pool" not in svc._pending_pool_drains
    # Immediate recreation succeeds without false 409 POOL_DRAIN_PENDING.
    rec_sc = await svc.create_pool(pool_id="skip_cancel_pool", max_plugins=4)
    assert rec_sc["success"] is True

    # 7. When wait_for_active_unloads() times out (returns False), DELETE skips shutdown_pool and
    #    preserves retryable pending_drain=True + blocks premature recreate with 409.
    store.create_pool(pool_id="drain_timeout_pool", max_plugins=4)
    stuck_unload_pool = MagicMock()
    stuck_unload_pool.member_plugin_ids.return_value = []
    stuck_unload_pool.is_alive.return_value = False
    stuck_unload_pool.active_unload_count.return_value = 1
    stuck_unload_pool.wait_for_active_unloads = AsyncMock(return_value=False)
    shared_mgr.get_pool.side_effect = (
        lambda pid: stuck_unload_pool if pid == "drain_timeout_pool" else None
    )
    shared_mgr.shutdown_pool = AsyncMock(return_value=True)
    res_dt = await svc.delete_pool("drain_timeout_pool", apply_now=False)
    assert res_dt["success"] is False
    assert res_dt["pool_shutdown"] is False
    assert res_dt["pending_drain"] is True
    shared_mgr.shutdown_pool.assert_not_awaited()
    with pytest.raises(ServerDomainError) as dt_blk:
        await svc.create_pool(pool_id="drain_timeout_pool", max_plugins=4)
    assert dt_blk.value.code == "POOL_DRAIN_PENDING"
    shared_mgr.get_pool.side_effect = None
    shared_mgr.get_pool.return_value = None

    # 8. Cancelling DELETE(apply_now=True) respects @serialized_plugin_operation boundaries:
    #    8a) Cancelling while reload is still QUEUED on plugin_operation_lock cancels immediately,
    #        does NOT stop/start the plugin, and keeps the plugin in _pending_pool_drains for retry.
    #    8b) Cancelling AFTER reload acquired plugin_operation_lock shields the in-progress reload
    #        through completion, prunes it from _pending_pool_drains, and keeps unstarted targets.
    from plugin.server.application.plugins import operation_lock as op_lock_mod
    from plugin.server.application.plugins.lifecycle_service import PluginLifecycleService
    from plugin.server.application.plugins.operation_lock import plugin_operation_lock

    real_lc = PluginLifecycleService()
    monkeypatch.setattr(
        "plugin.server.application.plugin_project_commands.require_plugin_project_available",
        lambda _pid: None,
    )
    monkeypatch.setattr(
        "plugin.server.application.plugins.lifecycle_service._preflight_project_source",
        AsyncMock(return_value=None),
    )
    monkeypatch.setattr(
        "plugin.server.application.plugins.lifecycle_service._plugin_is_running_sync",
        lambda _pid: True,
    )
    monkeypatch.setattr(
        "plugin.server.application.plugins.lifecycle_service._clear_static_ui_config_sync",
        lambda _pid: None,
    )
    monkeypatch.setattr(
        "plugin.server.application.plugins.capability_analysis_service.schedule_analysis",
        lambda _pid: None,
    )
    real_svc = RuntimeSchedulerService(
        policy_store=store,
        planner=TenantPlanner(policy_store=store),
        shared_manager=shared_mgr,
        lifecycle_service=real_lc,
    )

    # 8a: Queued reload waiting on plugin_operation_lock cancels immediately!
    store.create_pool(pool_id="queued_cancel_pool", max_plugins=4)
    store.set_assignment("plug_q", target_mode="shared", pool_id="queued_cancel_pool")
    q_stop_spy = AsyncMock()
    q_start_spy = AsyncMock(return_value={"success": True, "skipped": False})
    monkeypatch.setattr(real_lc, "stop_plugin", q_stop_spy)
    monkeypatch.setattr(real_lc, "start_plugin", q_start_spy)
    q_lock_held = asyncio.Event()
    q_lock_release = asyncio.Event()
    q_reload_waiting = asyncio.Event()

    orig_process_acquire = op_lock_mod._PROCESS_LOCK.acquire

    async def _spy_process_acquire(deadline=None):
        if q_lock_held.is_set():
            q_reload_waiting.set()
        return await orig_process_acquire(deadline)

    monkeypatch.setattr(op_lock_mod._PROCESS_LOCK, "acquire", _spy_process_acquire)

    async def _hold_op_lock_q() -> None:
        async with plugin_operation_lock.hold():
            q_lock_held.set()
            await q_lock_release.wait()

    host_q = MagicMock(isolation_mode="shared", pool_id="queued_cancel_pool")
    with plugin_state.acquire_plugin_hosts_write_lock():
        plugin_state.plugin_hosts["plug_q"] = host_q
    q_holder = asyncio.create_task(_hold_op_lock_q())
    t_q_del: asyncio.Task | None = None
    try:
        await asyncio.wait_for(q_lock_held.wait(), timeout=2.0)
        t_q_del = asyncio.create_task(real_svc.delete_pool("queued_cancel_pool", apply_now=True))
        # Wait deterministically until reload enters the real operation-lock wait path!
        await asyncio.wait_for(q_reload_waiting.wait(), timeout=2.0)
        t_q_del.cancel()
        # Use asyncio.wait (not wait_for) so timeout assertion stays independent of t_q_del exit.
        done_q, _pending_q = await asyncio.wait({t_q_del}, timeout=0.5)
        assert t_q_del in done_q, "DELETE did not cancel promptly while reload was queued on lock"
        with pytest.raises(asyncio.CancelledError):
            t_q_del.result()
        q_lock_release.set()
        await asyncio.wait_for(q_holder, timeout=2.0)
        await asyncio.sleep(0.02)
        q_stop_spy.assert_not_awaited()
        q_start_spy.assert_not_awaited()
        assert real_svc._pending_pool_drains.get("queued_cancel_pool") == {"plug_q"}
    finally:
        monkeypatch.setattr(op_lock_mod._PROCESS_LOCK, "acquire", orig_process_acquire)
        q_lock_release.set()
        if t_q_del is not None and not t_q_del.done():
            t_q_del.cancel()
            await asyncio.gather(t_q_del, return_exceptions=True)
        if not q_holder.done():
            await asyncio.gather(q_holder, return_exceptions=True)
        with plugin_state.acquire_plugin_hosts_write_lock():
            plugin_state.plugin_hosts.pop("plug_q", None)

    # 8b: Locked reload settles under @serialized_plugin_operation and prunes handled target!
    store.create_pool(pool_id="mid_rel_cancel_pool", max_plugins=4)
    store.set_assignment("plug_1", target_mode="shared", pool_id="mid_rel_cancel_pool")
    store.set_assignment("plug_2", target_mode="shared", pool_id="mid_rel_cancel_pool")
    real_svc._pending_pool_drains["mid_rel_cancel_pool"] = {"plug_1", "plug_2"}
    p1_entered = asyncio.Event()
    p1_release = asyncio.Event()
    p1_completed = False

    async def _slow_stop_p1(pid: str) -> dict:
        if pid == "plug_1":
            p1_entered.set()
            await p1_release.wait()
        return {"success": True}

    async def _finish_start_p1(pid: str, *, persist_user_intent: bool = True) -> dict:
        nonlocal p1_completed
        del persist_user_intent
        if pid == "plug_1":
            p1_completed = True
        return {"success": True, "skipped": False}

    monkeypatch.setattr(real_lc, "stop_plugin", AsyncMock(side_effect=_slow_stop_p1))
    monkeypatch.setattr(real_lc, "start_plugin", AsyncMock(side_effect=_finish_start_p1))
    host_p1 = MagicMock(isolation_mode="shared", pool_id="mid_rel_cancel_pool")
    host_p2 = MagicMock(isolation_mode="shared", pool_id="mid_rel_cancel_pool")
    with plugin_state.acquire_plugin_hosts_write_lock():
        plugin_state.plugin_hosts["plug_1"] = host_p1
        plugin_state.plugin_hosts["plug_2"] = host_p2
    t_mid_del: asyncio.Task | None = None
    try:
        t_mid_del = asyncio.create_task(real_svc.delete_pool("mid_rel_cancel_pool", apply_now=True))
        await asyncio.wait_for(p1_entered.wait(), timeout=2.0)
        t_mid_del.cancel()
        await asyncio.sleep(0.02)
        assert not t_mid_del.done()  # Shielded inside @serialized_plugin_operation while plug_1 settles!
        p1_release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(t_mid_del, timeout=2.0)
        assert p1_completed is True
        assert real_svc._pending_pool_drains.get("mid_rel_cancel_pool") == {"plug_2"}
    finally:
        p1_release.set()
        if t_mid_del is not None and not t_mid_del.done():
            t_mid_del.cancel()
            await asyncio.gather(t_mid_del, return_exceptions=True)
        with plugin_state.acquire_plugin_hosts_write_lock():
            plugin_state.plugin_hosts.pop("plug_1", None)
            plugin_state.plugin_hosts.pop("plug_2", None)

    # 9. Real DELETE -> real PluginLifecycleService.reload_plugin(only_if_in_pool="pool_a"):
    #    scheduler first observes host in pool_a, blocks waiting for plugin_operation_lock while
    #    another operation migrates the host to pool_b, then skips stop_plugin and leaves zero
    #    pending drains when the lock is released!
    store.create_pool(pool_id="pool_a", max_plugins=4)
    store.set_assignment("lock_check_plug", target_mode="shared", pool_id="pool_a")
    stop_spy = AsyncMock()
    start_spy = AsyncMock(return_value={"success": True, "skipped": False})
    monkeypatch.setattr(real_lc, "stop_plugin", stop_spy)
    monkeypatch.setattr(real_lc, "start_plugin", start_spy)

    orig_get_host = sched_mod._get_plugin_host_sync
    scheduler_saw_pool_a = asyncio.Event()
    loop_ref = asyncio.get_running_loop()

    def _spy_get_host(pid: str):
        host = orig_get_host(pid)
        if pid == "lock_check_plug" and host is not None and getattr(host, "pool_id", None) == "pool_a":
            loop_ref.call_soon_threadsafe(scheduler_saw_pool_a.set)
        return host

    monkeypatch.setattr(sched_mod, "_get_plugin_host_sync", _spy_get_host)
    mig_lock_held = asyncio.Event()
    mig_lock_release = asyncio.Event()

    async def _hold_op_lock_and_migrate() -> None:
        async with plugin_operation_lock.hold():
            mig_lock_held.set()
            await mig_lock_release.wait()

    host_in_a = MagicMock(isolation_mode="shared", pool_id="pool_a")
    migrated_host_b = MagicMock(isolation_mode="shared", pool_id="pool_b")
    with plugin_state.acquire_plugin_hosts_write_lock():
        plugin_state.plugin_hosts["lock_check_plug"] = host_in_a
    mig_holder = asyncio.create_task(_hold_op_lock_and_migrate())
    t_del_a: asyncio.Task | None = None
    try:
        await asyncio.wait_for(mig_lock_held.wait(), timeout=2.0)
        t_del_a = asyncio.create_task(real_svc.delete_pool("pool_a", apply_now=True))
        # Guarantee scheduler already read pool_a before the concurrent migration happens.
        await asyncio.wait_for(scheduler_saw_pool_a.wait(), timeout=2.0)
        await asyncio.sleep(0.03)
        assert not t_del_a.done()
        # Migrate host to pool_b BEFORE releasing plugin_operation_lock!
        with plugin_state.acquire_plugin_hosts_write_lock():
            plugin_state.plugin_hosts["lock_check_plug"] = migrated_host_b
        mig_lock_release.set()
        await asyncio.wait_for(mig_holder, timeout=2.0)
        res_del_a = await asyncio.wait_for(t_del_a, timeout=2.0)
        assert res_del_a["success"] is True
        assert res_del_a["migrated_plugins"] == []
        stop_spy.assert_not_awaited()
        start_spy.assert_not_awaited()
        assert "pool_a" not in real_svc._pending_pool_drains
    finally:
        mig_lock_release.set()
        if t_del_a is not None and not t_del_a.done():
            t_del_a.cancel()
            await asyncio.gather(t_del_a, return_exceptions=True)
        if not mig_holder.done():
            await asyncio.gather(mig_holder, return_exceptions=True)
        with plugin_state.acquire_plugin_hosts_write_lock():
            plugin_state.plugin_hosts.pop("lock_check_plug", None)


@pytest.mark.asyncio
async def test_settings_and_fault_reporting_bounded_wait_and_apply_now_pool_drain(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PUT /fault-reporting & PUT /settings enforce bounded_operation_wait under real lock
    contention (409 without mutating), and PUT /settings(shared_host_enabled=false, apply_now=true)
    drains live shared pools."""
    import contextlib
    import threading
    import time
    from unittest.mock import MagicMock

    from plugin.server.application.plugins.operation_lock import _wait_deadline

    monkeypatch.delenv("NEKO_PLUGIN_SHARED_HOST_ENABLED", raising=False)
    store = TenantPolicyStore(path=tmp_path / "settings_drain_policy.json")
    store.create_pool(pool_id="custom_drain_s", max_plugins=4)

    live_builtin = ["plug_b1"]
    live_custom = ["plug_c1"]

    pool_b = MagicMock()
    pool_b.pool_id = "builtin_shared"
    pool_b.member_plugin_ids.side_effect = lambda: list(live_builtin)
    pool_b.wait_for_active_unloads = AsyncMock(return_value=True)

    pool_c = MagicMock()
    pool_c.pool_id = "custom_drain_s"
    pool_c.member_plugin_ids.side_effect = lambda: list(live_custom)
    pool_c.wait_for_active_unloads = AsyncMock(return_value=True)

    active_pools = {"builtin_shared": pool_b, "custom_drain_s": pool_c}
    shutdown_called: list[str] = []

    shared_mgr = MagicMock()
    shared_mgr.list_pools.side_effect = lambda: list(active_pools.values())
    shared_mgr.get_pool.side_effect = lambda pid: active_pools.get(pid)

    async def _shutdown_pool(pid: str) -> bool:
        shutdown_called.append(pid)
        active_pools.pop(pid, None)
        return True

    shared_mgr.shutdown_pool = AsyncMock(side_effect=_shutdown_pool)

    reloaded_calls: list[tuple[str, str | None]] = []

    async def _drain_reload(
        pid: str,
        *,
        only_if_running: bool = False,
        only_if_in_pool: str | None = None,
    ) -> dict:
        assert only_if_running is True
        assert _wait_deadline() is not None, "PUT /settings must set bounded_operation_wait budget"
        reloaded_calls.append((pid, only_if_in_pool))
        if pid in live_builtin:
            live_builtin.remove(pid)
        if pid in live_custom:
            live_custom.remove(pid)
        with state.acquire_plugin_hosts_write_lock():
            state.plugin_hosts[pid] = MagicMock(isolation_mode="dedicated", pool_id=None)
        return {"success": True, "skipped": False}

    lifecycle_svc = MagicMock()
    lifecycle_svc.reload_plugin = AsyncMock(side_effect=_drain_reload)

    svc = RuntimeSchedulerService(
        policy_store=store,
        planner=TenantPlanner(policy_store=store),
        shared_manager=shared_mgr,
        lifecycle_service=lifecycle_svc,
    )
    monkeypatch.setattr(routes_mod, "runtime_scheduler_service", svc)

    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(routes_mod.router)

    with state.acquire_plugin_hosts_write_lock():
        state.plugin_hosts["plug_b1"] = MagicMock(isolation_mode="shared", pool_id="builtin_shared")
        state.plugin_hosts["plug_c1"] = MagicMock(isolation_mode="shared", pool_id="custom_drain_s")

    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:48912") as client:
            # 1. PUT /settings with shared_host_enabled=false + apply_now=true drains every live pool!
            resp = await client.put(
                "/plugin/runtime/settings",
                json={"shared_host_enabled": False, "apply_now": True},
                headers=_trusted_headers(),
            )
            assert resp.status_code == 200
            data = resp.json()
            assert data["success"] is True
            assert data["shared_host_enabled"] is False
            assert data["superseded"] is False
            assert sorted(data["migrated_plugins"]) == ["plug_b1", "plug_c1"]
            assert sorted(data["shutdown_pools"]) == ["builtin_shared", "custom_drain_s"]
            assert data["remaining_shared_plugins"] == []
            assert sorted(reloaded_calls) == [
                ("plug_b1", "builtin_shared"),
                ("plug_c1", "custom_drain_s"),
            ]
            assert sorted(shutdown_called) == ["builtin_shared", "custom_drain_s"]

            # 2. Real lock contention on TenantPolicyStore._lock and HostStateStore._lock:
            #    Verify at deadline-creation time that _OPERATION_WAIT_BUDGET_SECONDS (0.08s)
            #    produces the exact deadline passed to both real locks (immune to threadpool
            #    scheduling delay), while retaining real 409 and disk-unchanged assertions!
            from plugin.server.application.plugins import operation_lock as op_lock_mod
            from plugin.server.application.runtime import scheduler_service as sched_mod

            monkeypatch.setattr(routes_mod, "_OPERATION_WAIT_BUDGET_SECONDS", 0.08)

            created_deadlines: list[tuple[float, float]] = []
            orig_wait_deadline = op_lock_mod._wait_deadline

            def _spy_wait_deadline() -> float | None:
                now_ts = time.monotonic()
                dl = orig_wait_deadline()
                if dl is not None:
                    created_deadlines.append((now_ts, dl))
                return dl

            monkeypatch.setattr(op_lock_mod, "_wait_deadline", _spy_wait_deadline)
            monkeypatch.setattr(sched_mod, "_wait_deadline", _spy_wait_deadline)

            policy_lock_deadlines: list[float | None] = []
            host_lock_deadlines: list[float | None] = []
            orig_acquire_policy = store._acquire_policy_lock
            orig_acquire_rlock = store.host_state_store._acquire_rlock

            @contextlib.contextmanager
            def _spy_acquire_policy(deadline: float | None):
                policy_lock_deadlines.append(deadline)
                with orig_acquire_policy(deadline):
                    yield

            @contextlib.contextmanager
            def _spy_acquire_rlock(lock, *, deadline, timeout_error_factory):
                host_lock_deadlines.append(deadline)
                with orig_acquire_rlock(
                    lock,
                    deadline=deadline,
                    timeout_error_factory=timeout_error_factory,
                ):
                    yield

            monkeypatch.setattr(store, "_acquire_policy_lock", _spy_acquire_policy)
            monkeypatch.setattr(store.host_state_store, "_acquire_rlock", _spy_acquire_rlock)

            def _assert_created_from_80ms_budget(observed: list[float | None], label: str) -> None:
                assert created_deadlines, f"expected _wait_deadline() to be called for {label}"
                for created_at, dl in created_deadlines:
                    budget = dl - created_at
                    assert 0.06 <= budget <= 0.12, (
                        f"{label}: expected ~0.08s creation budget, got {budget:.4f}s"
                    )
                known_dls = {dl for _, dl in created_deadlines}
                assert observed and all(dl in known_dls for dl in observed), (
                    f"{label}: lock received {observed}, expected subset of {sorted(known_dls)}"
                )

            def _hold_lock_in_thread(lock_obj: threading.RLock) -> tuple[threading.Event, threading.Thread]:
                acquired = threading.Event()
                release = threading.Event()

                def _holder() -> None:
                    with lock_obj:
                        acquired.set()
                        release.wait(timeout=5.0)

                t = threading.Thread(target=_holder, daemon=True)
                t.start()
                assert acquired.wait(timeout=2.0)
                return release, t

            # 2a. Contend TenantPolicyStore._lock for PUT /fault-reporting & PUT /settings.
            rel_p, th_p = _hold_lock_in_thread(store._lock)
            try:
                created_deadlines.clear()
                policy_lock_deadlines.clear()
                resp_busy_fault = await client.put(
                    "/plugin/runtime/fault-reporting",
                    json={"enabled": True},
                    headers=_trusted_headers(),
                )
                assert resp_busy_fault.status_code == 409
                assert resp_busy_fault.headers.get("X-Error-Code") == "PLUGIN_OPERATION_BUSY"
                _assert_created_from_80ms_budget(policy_lock_deadlines, "fault-reporting/policy")

                created_deadlines.clear()
                policy_lock_deadlines.clear()
                resp_busy_settings = await client.put(
                    "/plugin/runtime/settings",
                    json={"shared_host_enabled": True, "apply_now": False},
                    headers=_trusted_headers(),
                )
                assert resp_busy_settings.status_code == 409
                assert resp_busy_settings.headers.get("X-Error-Code") == "PLUGIN_OPERATION_BUSY"
                _assert_created_from_80ms_budget(policy_lock_deadlines, "settings/policy")
            finally:
                rel_p.set()
                th_p.join(timeout=2.0)

            assert store.policy_snapshot().marketplace_fault_reporting_enabled is False
            assert store.policy_snapshot().shared_host_enabled is False

            # 2b. Contend HostStateStore._lock directly for PUT /fault-reporting & PUT /settings.
            rel_h, th_h = _hold_lock_in_thread(store.host_state_store._lock)
            try:
                created_deadlines.clear()
                host_lock_deadlines.clear()
                resp_busy_fault_hs = await client.put(
                    "/plugin/runtime/fault-reporting",
                    json={"enabled": True},
                    headers=_trusted_headers(),
                )
                assert resp_busy_fault_hs.status_code == 409
                assert resp_busy_fault_hs.headers.get("X-Error-Code") == "PLUGIN_OPERATION_BUSY"
                _assert_created_from_80ms_budget(host_lock_deadlines, "fault-reporting/host_state")

                created_deadlines.clear()
                host_lock_deadlines.clear()
                resp_busy_settings_hs = await client.put(
                    "/plugin/runtime/settings",
                    json={"shared_host_enabled": True, "apply_now": False},
                    headers=_trusted_headers(),
                )
                assert resp_busy_settings_hs.status_code == 409
                assert resp_busy_settings_hs.headers.get("X-Error-Code") == "PLUGIN_OPERATION_BUSY"
                _assert_created_from_80ms_budget(host_lock_deadlines, "settings/host_state")
            finally:
                rel_h.set()
                th_h.join(timeout=2.0)

            assert store.policy_snapshot().marketplace_fault_reporting_enabled is False
            assert store.policy_snapshot().shared_host_enabled is False

            # 2c. Codex P2: PUT /assignments/{plugin_id} (target_mode="shared") must also honor
            #     bounded_operation_wait during its pre-mutation eligibility read on BOTH
            #     TenantPolicyStore._lock and HostStateStore._lock, returning 409 without mutating!
            plug_dir_a = tmp_path / "assign_busy_plug"
            plug_dir_a.mkdir()
            assign_toml = plug_dir_a / "plugin.toml"
            assign_toml.write_text(
                '[plugin]\nid = "assign_busy_plug"\nversion = "1.0.0"\nentry = "main:Demo"\n',
                encoding="utf-8",
            )
            (plug_dir_a / "main.py").write_text("class Demo: pass\n", encoding="utf-8")
            with state.acquire_plugins_write_lock():
                state.plugins["assign_busy_plug"] = {
                    "id": "assign_busy_plug",
                    "name": "assign_busy_plug",
                    "version": "1.0.0",
                    "config_path": str(assign_toml),
                }
            try:
                for contended_lock in (store._lock, store.host_state_store._lock):
                    rel_a, th_a = _hold_lock_in_thread(contended_lock)
                    try:
                        resp_busy_assign = await client.put(
                            "/plugin/runtime/assignments/assign_busy_plug",
                            json={
                                "target_mode": "shared",
                                "pool_id": "builtin_shared",
                                "lock_assignment": True,
                                "apply_now": False,
                            },
                            headers=_trusted_headers(),
                        )
                        assert resp_busy_assign.status_code == 409
                        assert resp_busy_assign.headers.get("X-Error-Code") == "PLUGIN_OPERATION_BUSY"
                    finally:
                        rel_a.set()
                        th_a.join(timeout=2.0)
                assert "assign_busy_plug" not in store.policy_snapshot().user_overrides
            finally:
                with state.acquire_plugins_write_lock():
                    state.plugins.pop("assign_busy_plug", None)
    finally:
        with state.acquire_plugin_hosts_write_lock():
            state.plugin_hosts.pop("plug_b1", None)
            state.plugin_hosts.pop("plug_c1", None)


@pytest.mark.asyncio
async def test_global_disable_retry_recovers_offline_plugin_and_reports_inconsistent_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cover Major 4874035624 (offline retry recovery) and Minor #13 (success/superseded contract)."""
    import threading
    from unittest.mock import MagicMock

    from plugin.server.application.plugins import lifecycle_service as lc_mod

    monkeypatch.delenv("NEKO_PLUGIN_SHARED_HOST_ENABLED", raising=False)
    store = TenantPolicyStore(path=tmp_path / "retry_disable_policy.json")

    live_members = ["retry_plug"]
    pool_b = MagicMock()
    pool_b.pool_id = "builtin_shared"
    pool_b.member_plugin_ids.side_effect = lambda: list(live_members)
    pool_b.wait_for_active_unloads = AsyncMock(return_value=True)
    active_pools = {"builtin_shared": pool_b}

    shared_mgr = MagicMock()
    shared_mgr.list_pools.side_effect = lambda: list(active_pools.values())
    shared_mgr.get_pool.side_effect = lambda pid: active_pools.get(pid)
    shared_mgr.shutdown_pool = AsyncMock(return_value=True)

    attempt = {"n": 0}
    calls: list[tuple[str, bool, str | None]] = []

    async def _flaky_reload(
        pid: str,
        *,
        only_if_running: bool = False,
        only_if_in_pool: str | None = None,
    ) -> dict:
        attempt["n"] += 1
        calls.append((pid, only_if_running, only_if_in_pool))
        if attempt["n"] == 1:
            # Stopped from shared pool, then dedicated start failed -> plugin left offline
            # and flagged in _hot_reload_failed.
            if pid in live_members:
                live_members.remove(pid)
            with state.acquire_plugin_hosts_write_lock():
                state.plugin_hosts.pop(pid, None)
            lc_mod._hot_reload_failed.add(pid)
            raise RuntimeError("transient dedicated start failure")
        # Attempt 2: only_if_running=True WITHOUT only_if_in_pool recovers the offline plugin!
        assert only_if_running is True
        assert only_if_in_pool is None
        lc_mod._hot_reload_failed.discard(pid)
        with state.acquire_plugin_hosts_write_lock():
            state.plugin_hosts[pid] = MagicMock(isolation_mode="dedicated", pool_id=None)
        return {"success": True, "skipped": False}

    lifecycle_svc = MagicMock()
    lifecycle_svc.reload_plugin = AsyncMock(side_effect=_flaky_reload)

    svc = RuntimeSchedulerService(
        policy_store=store,
        planner=TenantPlanner(policy_store=store),
        shared_manager=shared_mgr,
        lifecycle_service=lifecycle_svc,
    )

    with state.acquire_plugin_hosts_write_lock():
        state.plugin_hosts["retry_plug"] = MagicMock(isolation_mode="shared", pool_id="builtin_shared")

    try:
        res1 = await svc.set_shared_host_enabled(False, apply_now=True)
        assert res1["success"] is False
        assert len(res1["failed_migrations"]) == 1
        assert res1["failed_migrations"][0]["plugin_id"] == "retry_plug"
        assert "retry_plug" in svc._pending_global_disable_drains

        # Retry: plugin is offline (not in pool, not in state.plugin_hosts), yet retry recovers it!
        res2 = await svc.set_shared_host_enabled(False, apply_now=True)
        assert res2["success"] is True
        assert res2["migrated_plugins"] == ["retry_plug"]
        assert res2["failed_migrations"] == []
        assert "retry_plug" not in svc._pending_global_disable_drains
        assert calls == [
            ("retry_plug", True, "builtin_shared"),
            ("retry_plug", True, None),
        ]

        # Superseded / remaining_shared_plugins check (Minor #13):
        # If out-of-band write re-enables shared_host_enabled during drain and a plugin stays shared,
        # success MUST be False, superseded MUST be True, and shared_host_enabled matches actual state.
        store.set_shared_host_enabled(True)
        live_members.append("sticky_plug")
        with state.acquire_plugin_hosts_write_lock():
            state.plugin_hosts["sticky_plug"] = MagicMock(isolation_mode="shared", pool_id="builtin_shared")

        async def _superseded_reload(
            pid: str,
            *,
            only_if_running: bool = False,
            only_if_in_pool: str | None = None,
        ) -> dict:
            del pid, only_if_running, only_if_in_pool
            # Out-of-band re-enable while drain is running; plugin stays in shared pool.
            store.set_shared_host_enabled(True)
            return {"success": True, "skipped": True}

        lifecycle_svc.reload_plugin = AsyncMock(side_effect=_superseded_reload)
        res_sup = await svc.set_shared_host_enabled(False, apply_now=True)
        assert res_sup["success"] is False
        assert res_sup["superseded"] is True
        assert res_sup["env_overridden"] is False
        assert res_sup["shared_host_enabled"] is True
        assert res_sup["policy_shared_host_enabled"] is True
        assert res_sup["remaining_shared_plugins"] == ["sticky_plug"]

        # Round 9 (4875178928): Re-enabling shared host with apply_now=False must preserve
        # pending recovery for an offline plugin still awaiting hot-reload recovery without
        # starting it immediately, so a later immediate disable still recovers it.
        lc_mod._hot_reload_failed.add("offline_pending_plug")
        svc._pending_global_disable_drains.add("offline_pending_plug")
        recovered_calls: list[tuple[str, bool]] = []

        async def _recover_offline(
            pid: str,
            *,
            only_if_running: bool = False,
            only_if_in_pool: str | None = None,
        ) -> dict:
            del only_if_in_pool
            recovered_calls.append((pid, only_if_running))
            if pid == "offline_pending_plug":
                lc_mod._hot_reload_failed.discard(pid)
                return {"success": True, "skipped": False}
            return {"success": True, "skipped": True}

        lifecycle_svc.reload_plugin = AsyncMock(side_effect=_recover_offline)
        live_members.clear()
        with state.acquire_plugin_hosts_write_lock():
            state.plugin_hosts.pop("sticky_plug", None)

        res_reenable = await svc.set_shared_host_enabled(True, apply_now=False)
        assert res_reenable["success"] is True
        assert recovered_calls == [], "re-enabling with apply_now=False must not start plugins"
        assert "offline_pending_plug" in svc._pending_global_disable_drains

        res_disable_again = await svc.set_shared_host_enabled(False, apply_now=True)
        assert res_disable_again["success"] is True
        assert "offline_pending_plug" in res_disable_again["migrated_plugins"]
        assert ("offline_pending_plug", True) in recovered_calls
        assert "offline_pending_plug" not in svc._pending_global_disable_drains

        # Round 9 (4875178939 + 4875178908): When NEKO_PLUGIN_SHARED_HOST_ENABLED=1 forces
        # effective shared admission on, PUT /settings(shared_host_enabled=False, apply_now=True)
        # persists policy=False, keeps effective=True, reports success=False + env_overridden=True
        # + remaining_shared_plugins, and never calls sync effective_shared_host_enabled on the loop.
        monkeypatch.setenv("NEKO_PLUGIN_SHARED_HOST_ENABLED", "1")
        live_members.append("env_stuck_plug")
        with state.acquire_plugin_hosts_write_lock():
            state.plugin_hosts["env_stuck_plug"] = MagicMock(
                isolation_mode="shared", pool_id="builtin_shared"
            )
        sync_eff_calls: list[int] = []
        orig_eff_fn = store.effective_shared_host_enabled

        def _forbid_sync_eff(*args, **kwargs):
            sync_eff_calls.append(threading.get_ident())
            return orig_eff_fn(*args, **kwargs)

        main_tid = threading.get_ident()
        with monkeypatch.context() as mp_eff:
            mp_eff.setattr(store, "effective_shared_host_enabled", _forbid_sync_eff)
            res_env_blocked = await svc.set_shared_host_enabled(False, apply_now=True)
            assert res_env_blocked["success"] is False
            assert res_env_blocked["policy_shared_host_enabled"] is False
            assert res_env_blocked["shared_host_enabled"] is True
            assert res_env_blocked["env_overridden"] is True
            assert res_env_blocked["superseded"] is False
            assert res_env_blocked["remaining_shared_plugins"] == ["env_stuck_plug"]
            assert all(tid != main_tid for tid in sync_eff_calls)

            # Round 10 (4875744124): /overview also computes shared_host_enabled from snap + env
            # without ever calling sync effective_shared_host_enabled on the HTTP event-loop thread.
            shared_mgr.get_runtime_telemetry_snapshot = MagicMock(return_value={})
            shared_mgr.pool_member_counts = MagicMock(return_value={})
            shared_mgr.get_tenant_profile = MagicMock(return_value=None)
            sync_eff_calls.clear()
            overview = await svc.get_overview(refresh_telemetry=False)
            assert overview["shared_host_enabled"] is True
            assert overview["policy_shared_host_enabled"] is False
            assert all(tid != main_tid for tid in sync_eff_calls)

        # Round 11 (4876072302 + 4876303165): /overview evaluates every plugin against the exact
        # same snap snapshot (including market_reputations), so concurrent policy or reputation
        # mutations after asnapshot() cannot produce contradictory top-level vs per-plugin decisions.
        monkeypatch.delenv("NEKO_PLUGIN_SHARED_HOST_ENABLED", raising=False)
        store.set_shared_host_enabled(True)
        store.set_market_reputation(
            "ov_mkt_plug",
            version="1.0.0",
            reputation_score=80.0,
            reputation_tier="trusted",
            shared_host_eligible=True,
        )
        plug_dir = tmp_path / "ov_snap_plug"
        plug_dir.mkdir(parents=True, exist_ok=True)
        plug_cfg = plug_dir / "plugin.toml"
        plug_cfg.write_text('[plugin]\nid = "ov_snap_plug"\nversion = "1.0.0"\nentry = "m:P"\n', encoding="utf-8")
        (plug_dir / "m.py").write_text("class P:\n    pass\n", encoding="utf-8")
        mkt_dir = tmp_path / "ov_mkt_plug"
        mkt_dir.mkdir(parents=True, exist_ok=True)
        mkt_cfg = mkt_dir / "plugin.toml"
        mkt_cfg.write_text('[plugin]\nid = "ov_mkt_plug"\nversion = "1.0.0"\nentry = "m:P"\n', encoding="utf-8")
        (mkt_dir / "m.py").write_text("class P:\n    pass\n", encoding="utf-8")
        monkeypatch.setattr(
            sched_mod,
            "_snapshot_plugins_and_hosts_sync",
            lambda: (
                {
                    "ov_snap_plug": {
                        "name": "ov_snap_plug",
                        "version": "1.0.0",
                        "config_path": str(plug_cfg),
                    },
                    "ov_mkt_plug": {
                        "name": "ov_mkt_plug",
                        "version": "1.0.0",
                        "config_path": str(mkt_cfg),
                    },
                },
                {},
            ),
        )
        orig_asnapshot = store.asnapshot

        async def _mutating_asnapshot():
            snap_before = await orig_asnapshot()
            # Simulate concurrent disable + reputation downgrade right after asnapshot() returns!
            store.set_shared_host_enabled(False)
            store.set_market_reputation(
                "ov_mkt_plug",
                version="1.0.0",
                reputation_score=20.0,
                reputation_tier="restricted",
                shared_host_eligible=False,
            )
            return snap_before

        monkeypatch.setattr(store, "asnapshot", _mutating_asnapshot)
        real_resolve_p = svc.planner.resolve_placement
        monkeypatch.setattr(
            svc.planner,
            "resolve_placement",
            lambda pid, path, **kw: real_resolve_p(
                pid,
                path,
                install_channel="market" if pid == "ov_mkt_plug" else "builtin",
                **kw,
            ),
        )
        ov_consistent = await svc.get_overview(refresh_telemetry=False)
        assert ov_consistent["shared_host_enabled"] is True
        assert ov_consistent["policy_shared_host_enabled"] is True
        ov_rows = {row["plugin_id"]: row for row in ov_consistent["plugins"]}
        assert ov_rows["ov_snap_plug"]["placement"]["isolation_mode"] == "shared"
        assert ov_rows["ov_snap_plug"]["placement"]["reason_code"] != "shared_host_disabled"
        assert ov_rows["ov_mkt_plug"]["placement"]["isolation_mode"] == "shared"
        assert ov_rows["ov_mkt_plug"]["eligibility"]["auto_shared_eligible"] is True
        mkt_rep = ov_rows["ov_mkt_plug"]["eligibility"]["market_reputation"]
        assert mkt_rep is not None
        assert mkt_rep["reputation_tier"] == "trusted"
        assert mkt_rep["reputation_score"] == 80.0
    finally:
        lc_mod._hot_reload_failed.discard("retry_plug")
        lc_mod._hot_reload_failed.discard("offline_pending_plug")
        with state.acquire_plugin_hosts_write_lock():
            state.plugin_hosts.pop("retry_plug", None)
            state.plugin_hosts.pop("sticky_plug", None)
            state.plugin_hosts.pop("env_stuck_plug", None)


@pytest.mark.asyncio
async def test_round14_overview_excludes_evaluated_tenant_capacity_and_prefers_running_pool_profile(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Overview excludes an evaluated tenant from its own pool capacity and matches running pool profile."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from plugin.core.shared_host import SharedHostManager, SharedPluginHost
    from plugin.server.application.runtime import scheduler_service as sched_mod
    from plugin.server.application.runtime.scheduler_service import RuntimeSchedulerService
    from plugin.server.infrastructure.tenant_policy import BUILTIN_SHARED_POOL_ID, TenantPolicyStore

    store = TenantPolicyStore(path=tmp_path / "ov_cap_policy.json")
    monkeypatch.delenv("NEKO_PLUGIN_SHARED_HOST_ENABLED", raising=False)
    store.set_shared_host_enabled(True)
    store.update_pool(BUILTIN_SHARED_POOL_ID, max_plugins=1)
    store.create_pool(pool_id="ov_pool_b", max_plugins=2)

    mgr = SharedHostManager(policy_store=store)
    pool_default = mgr.get_or_create_pool(BUILTIN_SHARED_POOL_ID)
    pool_b = mgr.get_or_create_pool("ov_pool_b")

    p1_dir = tmp_path / "plugins" / "cap_member_a"
    p1_dir.mkdir(parents=True, exist_ok=True)
    p1_cfg = p1_dir / "plugin.toml"
    p1_cfg.write_text('[plugin]\nid = "cap_member_a"\nversion = "1.0.0"\nentry = "m:P"\n', encoding="utf-8")
    (p1_dir / "m.py").write_text("class P:\n    pass\n", encoding="utf-8")

    p2_dir = tmp_path / "plugins" / "cap_outsider_b"
    p2_dir.mkdir(parents=True, exist_ok=True)
    p2_cfg = p2_dir / "plugin.toml"
    p2_cfg.write_text('[plugin]\nid = "cap_outsider_b"\nversion = "1.0.0"\nentry = "m:P"\n', encoding="utf-8")
    (p2_dir / "m.py").write_text("class P:\n    pass\n", encoding="utf-8")

    host_p1_unloading = SharedPluginHost(
        "cap_member_a",
        "plugins.cap_member_a:P",
        p1_cfg,
        pool_id=BUILTIN_SHARED_POOL_ID,
        pool_manager=mgr,
    )
    host_p1_unloading._stopped = True
    # Record a stale profile in the earlier-registered default pool.
    stale_prof = pool_default._profile_for("cap_member_a")
    stale_prof.blocking_events_count = 42
    stale_prof.last_event_at = 1234.0

    # Place cap_member_a as the sole occupant of capacity-1 default pool for part 1.
    host_p1_live_default = SimpleNamespace(
        plugin_id="cap_member_a",
        isolation_mode="shared",
        pool_id=BUILTIN_SHARED_POOL_ID,
        last_startup_ms=12.0,
        is_alive=lambda: True,
    )
    pool_default._tenants["cap_member_a"] = host_p1_live_default  # type: ignore[assignment]

    svc = RuntimeSchedulerService(policy_store=store, shared_manager=mgr)
    svc._metrics_service = SimpleNamespace(
        get_all_plugin_metrics=AsyncMock(return_value={"global": {}, "processes": []})
    )
    plugins_map = {
        "cap_member_a": {"name": "cap_member_a", "version": "1.0.0", "config_path": str(p1_cfg)},
        "cap_outsider_b": {"name": "cap_outsider_b", "version": "1.0.0", "config_path": str(p2_cfg)},
    }
    real_resolve = svc.planner.resolve_placement
    monkeypatch.setattr(
        svc.planner,
        "resolve_placement",
        lambda pid, path, **kw: real_resolve(pid, path, install_channel="builtin", **kw),
    )

    try:
        # Part 1 (Codex 4876955060): capacity-1 pool occupied by cap_member_a must still
        # evaluate cap_member_a as shared in that pool, while cap_outsider_b sees pool_capacity_reached.
        with monkeypatch.context() as mp:
            mp.setattr(
                sched_mod,
                "_snapshot_plugins_and_hosts_sync",
                lambda: (plugins_map, {"cap_member_a": host_p1_live_default}),
            )
            ov1 = await svc.get_overview(refresh_telemetry=False)
        rows1 = {r["plugin_id"]: r for r in ov1["plugins"]}
        assert rows1["cap_member_a"]["placement"]["isolation_mode"] == "shared"
        assert rows1["cap_member_a"]["placement"]["pool_id"] == BUILTIN_SHARED_POOL_ID
        assert rows1["cap_member_a"]["placement"]["reason_code"] != "pool_capacity_reached"
        assert rows1["cap_outsider_b"]["placement"]["isolation_mode"] == "dedicated"
        assert rows1["cap_outsider_b"]["placement"]["reason_code"] == "pool_capacity_reached"

        # Part 2 (CodeRabbit 4876977378): cap_member_a unloading in earlier default pool while
        # running in ov_pool_b (no profile yet) must report watchdog_profile=None, not default pool's.
        pool_default._tenants.pop("cap_member_a", None)
        pool_default._unloading_tenants["cap_member_a"] = host_p1_unloading
        host_p1_live_b = SimpleNamespace(
            plugin_id="cap_member_a",
            isolation_mode="shared",
            pool_id="ov_pool_b",
            last_startup_ms=9.0,
            is_alive=lambda: True,
        )
        pool_b._tenants["cap_member_a"] = host_p1_live_b  # type: ignore[assignment]
        with monkeypatch.context() as mp:
            mp.setattr(
                sched_mod,
                "_snapshot_plugins_and_hosts_sync",
                lambda: (plugins_map, {"cap_member_a": host_p1_live_b}),
            )
            ov2 = await svc.get_overview(refresh_telemetry=False)
        rows2 = {r["plugin_id"]: r for r in ov2["plugins"]}
        assert rows2["cap_member_a"]["running_pool_id"] == "ov_pool_b"
        assert rows2["cap_member_a"]["watchdog_profile"] is None
    finally:
        pool_default._tenants.pop("cap_member_a", None)
        pool_default._unloading_tenants.pop("cap_member_a", None)
        pool_b._tenants.pop("cap_member_a", None)
        host_p1_unloading.transport.close()


@pytest.mark.asyncio
async def test_create_pool_returns_409_when_old_empty_pool_cleanup_unsettled(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """create_pool() must reject recreating a deleted pool name with 409 POOL_DRAIN_PENDING
    while the prior pool object still has unsettled pending cleanup, and succeed once settled.
    """
    from plugin.server.domain.errors import ServerDomainError

    store = TenantPolicyStore(path=tmp_path / "recreate_unsettled.json")
    store.create_pool(pool_id="recreate_pool", max_plugins=4)
    mgr = SharedHostManager(policy_store=store)
    old_pool = mgr.get_or_create_pool("recreate_pool")
    # Delete policy while leaving an idle empty pool object whose shutdown_pool fails to settle.
    store.delete_pool("recreate_pool")

    svc = RuntimeSchedulerService(policy_store=store, shared_manager=mgr)
    shutdown_outcomes = [False, True]
    shutdown_calls = 0

    async def _fake_shutdown_pool(pool_id: str, timeout: float = 5.0) -> bool:
        nonlocal shutdown_calls
        del timeout
        assert pool_id == "recreate_pool"
        idx = min(shutdown_calls, len(shutdown_outcomes) - 1)
        shutdown_calls += 1
        settled = shutdown_outcomes[idx]
        if settled:
            mgr._evict_if_same(pool_id, old_pool)
        return settled

    monkeypatch.setattr(mgr, "shutdown_pool", _fake_shutdown_pool)

    with pytest.raises(ServerDomainError) as exc_info:
        await svc.create_pool(pool_id="recreate_pool", max_plugins=4)
    assert exc_info.value.code == "POOL_DRAIN_PENDING"
    assert exc_info.value.status_code == 409
    assert shutdown_calls == 1
    assert store.get_pool("recreate_pool") is None

    # Once cleanup settles on retry, create_pool() commits the fresh policy cleanly.
    created = await svc.create_pool(pool_id="recreate_pool", max_plugins=4)
    assert shutdown_calls == 2
    assert created["pool"]["pool_id"] == "recreate_pool"
    assert store.get_pool("recreate_pool") is not None
