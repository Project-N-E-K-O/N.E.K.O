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
