"""Unit tests for the bidirectional runtime advisor engine, routes, and CLI check integration."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from plugin.core.state import state
from plugin.neko_plugin_cli.commands.validate_cmd import collect_runtime_advisory_issues
from plugin.server.application.monitoring.advisor_service import (
    RuntimeAdvisorService,
    analyze_plugin_dir_runtime_advisories,
)
from plugin.server.domain.errors import ServerDomainError
from plugin.server.domain.operation_wait import PluginOperationBusy
from plugin.server.infrastructure.tenant_policy import UNSET_FIELD, TenantPolicyStore
from plugin.server.routes import runtime_scheduler as runtime_routes


@pytest.fixture(autouse=True)
def _isolate_advisor_global_state(monkeypatch: pytest.MonkeyPatch) -> None:
    """Isolate global autostart approval and consent stores from other xdist tests."""
    monkeypatch.setattr(
        "plugin.server.infrastructure.autostart_approvals.get_autostart_pending_snapshot_status",
        lambda: (frozenset(), True),
    )
    monkeypatch.setattr(
        "plugin.server.application.runtime.lazy_activation_service._get_denied_plugin_ids",
        lambda _ids: frozenset(),
    )


def _write_plugin(
    root: Path,
    plugin_id: str,
    *,
    runtime_toml: str = 'enabled = true\nauto_start = true\n',
    extra_toml: str = "",
    py_body: str = (
        "from plugin.sdk.plugin import NekoPluginBase, neko_plugin, plugin_entry\n"
        "@neko_plugin\n"
        "class DemoPlugin(NekoPluginBase):\n"
        '    @plugin_entry(id="ping")\n'
        "    async def ping(self):\n"
        '        return {"ok": True}\n'
    ),
    create_vendor: bool = False,
) -> Path:
    pdir = root / plugin_id
    pdir.mkdir(parents=True, exist_ok=True)
    (pdir / "plugin.toml").write_text(
        "[plugin]\n"
        f'id = "{plugin_id}"\n'
        f'name = "{plugin_id}"\n'
        'version = "1.0.0"\n'
        f'entry = "plugins.{plugin_id}:DemoPlugin"\n'
        "[plugin_runtime]\n"
        f"{runtime_toml}"
        f"{extra_toml}",
        encoding="utf-8",
    )
    (pdir / "__init__.py").write_text(py_body, encoding="utf-8")
    if create_vendor:
        vdir = pdir / "vendor"
        vdir.mkdir(exist_ok=True)
        (vdir / "dummy.py").write_text("x = 1\n", encoding="utf-8")
    return pdir


class _FakeScheduler:
    def __init__(self, overview: dict[str, Any], policy_store: TenantPolicyStore) -> None:
        self._overview = overview
        self.policy_store = policy_store
        self.set_assignment_calls: list[dict[str, Any]] = []
        self.clear_demotion_calls: list[dict[str, Any]] = []

    async def get_overview(self, *, refresh_telemetry: bool = True) -> dict[str, Any]:
        del refresh_telemetry
        return self._overview

    async def set_assignment(self, plugin_id: str, **kwargs: Any) -> dict[str, Any]:
        self.set_assignment_calls.append({"plugin_id": plugin_id, **kwargs})
        saved = await self.policy_store.aset_assignment(
            plugin_id,
            target_mode=kwargs.get("target_mode", UNSET_FIELD),
            pool_id=kwargs.get("pool_id", UNSET_FIELD),
            lock_assignment=kwargs.get("lock_assignment", UNSET_FIELD),
            activation_mode=kwargs.get("activation_mode", UNSET_FIELD),
            idle_freeze_seconds=kwargs.get("idle_freeze_seconds", UNSET_FIELD),
        )
        return {
            "success": True,
            "plugin_id": plugin_id,
            "target_mode": saved.target_mode if saved else "auto",
            "pool_id": saved.pool_id if saved else None,
            "apply_now": bool(kwargs.get("apply_now", False)),
        }

    async def clear_demotion(self, plugin_id: str, *, apply_now: bool = False) -> dict[str, Any]:
        self.clear_demotion_calls.append({"plugin_id": plugin_id, "apply_now": apply_now})
        return {"success": True, "plugin_id": plugin_id, "apply_now": apply_now}


class _FakeLifecycle:
    def __init__(self, *, reload_result: dict[str, Any] | None = None) -> None:
        self.reloaded: list[str] = []
        self.reload_calls: list[tuple[str, bool]] = []
        self._reload_result = reload_result

    async def reload_plugin(
        self,
        plugin_id: str,
        *,
        only_if_running: bool = False,
    ) -> dict[str, Any]:
        self.reloaded.append(plugin_id)
        self.reload_calls.append((plugin_id, only_if_running))
        if self._reload_result is not None:
            return dict(self._reload_result)
        return {"success": True, "plugin_id": plugin_id, "only_if_running": only_if_running}


def _sample_overview(plugin_dir: Path) -> dict[str, Any]:
    return {
        "shared_host_enabled": True,
        "pools": [
            {
                "pool_id": "builtin_shared",
                "builtin": True,
                "max_plugins": 16,
                "alive": True,
                "plugin_count": 2,
                "plugin_ids": ["p_a", "p_b"],
                "event_loop_lag_ms_p95": 12.0,
            },
            {
                "pool_id": "market_shared",
                "builtin": True,
                "max_plugins": 5,
                "alive": True,
                "plugin_count": 4,
                "plugin_ids": ["m1", "m2", "m3", "m4"],
                "event_loop_lag_ms_p95": 145.0,
            },
        ],
        "processes": [
            {
                "pid": 1001,
                "pool_id": None,
                "isolation_mode": "dedicated",
                "plugin_ids": ["idle_ded"],
                "plugin_count": 1,
                "memory_mb": 90.0,
                "memory_uss_mb": 70.0,
                "pending_requests": 0,
            },
            {
                "pid": 1002,
                "pool_id": None,
                "isolation_mode": "dedicated",
                "plugin_ids": ["heavy_ded"],
                "plugin_count": 1,
                "memory_mb": 340.0,
                "memory_uss_mb": 295.0,
                "pending_requests": 0,
            },
        ],
        "plugins": [
            {
                "plugin_id": "idle_ded",
                "name": "Idle Dedicated",
                "version": "1.0.0",
                "running": True,
                "running_isolation_mode": "dedicated",
                "running_pool_id": None,
                "eligibility": {
                    "technically_eligible": True,
                    "auto_shared_eligible": True,
                    "install_channel": "market",
                    "default_pool_id": "market_shared",
                    "hard_blocked_reasons": [],
                    "trust_blocked_reasons": [],
                    "findings": [],
                },
                "user_override": None,
                "watchdog_profile": {
                    "plugin_id": "idle_ded",
                    "pool_id": "",
                    "blocking_events_count": 0,
                    "severe_blocking_count": 0,
                    "soft_warnings_count": 0,
                    "max_blocking_ms": 0.0,
                    "last_handler": None,
                    "last_event_at": None,
                    "event_loop_lag_ms_p95": 0.0,
                    "active_watchers": 0,
                    "active_tasks": 0,
                    "spawned_threads": 0,
                    "crash_strikes": 0,
                    "lingering_threads_last_unload": 0,
                },
                "lazy_activation": {
                    "activation_mode": "always",
                    "idle_freeze_seconds": None,
                    "standby": False,
                    "idle_seconds": 2400.0,
                },
            },
            {
                "plugin_id": "blocked_dev",
                "name": "Blocked Dev",
                "version": "1.0.0",
                "running": True,
                "running_isolation_mode": "dedicated",
                "running_pool_id": None,
                "eligibility": {
                    "technically_eligible": False,
                    "install_channel": "manual",
                    "default_pool_id": None,
                    "hard_blocked_reasons": [
                        "bundled_vendor",
                        "native_loader_import",
                        "global_state_mutation",
                    ],
                    "findings": [
                        {
                            "code": "native_loader_import",
                            "file": "__init__.py",
                            "line": 7,
                            "symbol": "ctypes",
                        },
                        {
                            "code": "global_state_mutation",
                            "file": "__init__.py",
                            "line": 12,
                            "symbol": "os.environ",
                        },
                    ],
                },
                "user_override": None,
                "watchdog_profile": {
                    "plugin_id": "blocked_dev",
                    "pool_id": "market_shared",
                    "blocking_events_count": 4,
                    "severe_blocking_count": 2,
                    "soft_warnings_count": 2,
                    "max_blocking_ms": 230.5,
                    "last_handler": "sync_entry",
                    "last_event_at": 1700000000.0,
                    "event_loop_lag_ms_p95": 115.0,
                    "active_watchers": 0,
                    "active_tasks": 0,
                    "spawned_threads": 1,
                    "crash_strikes": 0,
                    "lingering_threads_last_unload": 2,
                },
                "lazy_activation": {
                    "activation_mode": "always",
                    "idle_freeze_seconds": None,
                    "standby": False,
                    "idle_seconds": 50.0,
                    "last_freeze_veto": {"reason": "busy"},
                },
            },
            {
                "plugin_id": "heavy_ded",
                "name": "Heavy Dedicated",
                "version": "1.0.0",
                "running": True,
                "running_isolation_mode": "dedicated",
                "running_pool_id": None,
                "eligibility": {
                    "technically_eligible": False,
                    "hard_blocked_reasons": ["managed_local_service"],
                    "findings": [],
                },
                "user_override": None,
                "watchdog_profile": {},
                "lazy_activation": {"activation_mode": "always", "idle_seconds": 10.0},
            },
        ],
        "watchdog_demotions": {
            "blocked_dev": {
                "plugin_id": "blocked_dev",
                "plugin_version": "1.0.0",
                "reason_code": "event_loop_blocking_demotion",
                "metrics_summary": {"entry_id": "sync_entry"},
            }
        },
        "_plugin_dir": str(plugin_dir),
    }


@pytest.mark.asyncio
async def test_advisor_generates_user_and_developer_rules_and_dismissal_persists(
    tmp_path: Path,
) -> None:
    pdir = _write_plugin(tmp_path, "idle_ded")
    store = TenantPolicyStore(path=tmp_path / "host_state.json")
    overview = _sample_overview(pdir)
    scheduler = _FakeScheduler(overview, store)
    lifecycle = _FakeLifecycle()
    service = RuntimeAdvisorService(
        scheduler=scheduler,  # type: ignore[arg-type]
        policy_store=store,
        lifecycle_service=lifecycle,  # type: ignore[arg-type]
    )

    with state.acquire_plugins_write_lock():
        prev_idle = state.plugins.get("idle_ded")
        state.plugins["idle_ded"] = {
            "id": "idle_ded",
            "config_path": str(pdir / "plugin.toml"),
            "entries_preview": [{"id": "ping", "input_schema": {"type": "object", "properties": {}}}],
            "runtime_enabled": True,
            "runtime_auto_start": True,
        }
    try:
        full = await service.get_advisories()
        codes = {item["code"] for item in full["advisories"]}
        assert {
            "USER_CONSOLIDATE_TO_SHARED",
            "USER_ENABLE_ON_DEMAND",
            "USER_PLUGIN_DEMOTED_LAG",
            "USER_HIGH_MEMORY_PROCESS",
            "USER_SHARED_POOL_CROWDED",
            "DEV_CANDIDATE_ON_DEMAND",
            "DEV_BLOCKED_FROM_SHARED_VENDOR",
            "DEV_BLOCKED_FROM_SHARED_NATIVE",
            "DEV_BLOCKED_FROM_SHARED_GLOBAL_MUTATION",
            "DEV_BLOCKED_FROM_SHARED_SERVICE",
            "DEV_SYNC_BLOCKING_IN_ASYNC",
            "DEV_UNCLEAN_SHUTDOWN_THREADS",
            "DEV_IDLE_WAKEUP_HINT",
        }.issubset(codes)

        native_adv = next(
            item for item in full["advisories"] if item["code"] == "DEV_BLOCKED_FROM_SHARED_NATIVE"
        )
        assert native_adv["params"]["first_file"] == "__init__.py"
        assert native_adv["params"]["first_line"] == 7
        assert native_adv["params"]["first_detail"] == "ctypes"

        sync_adv = next(
            item for item in full["advisories"] if item["code"] == "DEV_SYNC_BLOCKING_IN_ASYNC"
        )
        assert sync_adv["params"]["max_block_ms"] == 230.5
        assert sync_adv["params"]["offending_entry"] == "sync_entry"

        thread_adv = next(
            item for item in full["advisories"] if item["code"] == "DEV_UNCLEAN_SHUTDOWN_THREADS"
        )
        assert thread_adv["params"]["leaked_threads_count"] == 2

        # Estimated savings deduplicates mutually exclusive user advisories on the same plugin
        # (idle_ded USS is 70 MB: max(50.4, 70.0) == 70.0, not 120.4).
        assert full["summary"]["estimated_savings_mb"] == 70.0

        # Audience & plugin filtering.
        user_only = await service.get_advisories(audience="user")
        assert user_only["advisories"]
        assert all(item["audience"] == "user" for item in user_only["advisories"])
        dev_blocked = await service.get_advisories(audience="developer", plugin_id="blocked_dev")
        assert any(
            item["plugin_id"] == "blocked_dev" and item["code"] == "DEV_BLOCKED_FROM_SHARED_NATIVE"
            for item in dev_blocked["advisories"]
        )
        assert all(item["plugin_id"] == "blocked_dev" for item in dev_blocked["advisories"])

        # Dedicated high-memory advisory is preserved when filtering by plugin_id.
        heavy_filtered = await service.get_advisories(audience="user", plugin_id="heavy_ded")
        assert any(
            item["code"] == "USER_HIGH_MEMORY_PROCESS"
            and item["id"] == "user:USER_HIGH_MEMORY_PROCESS:plugin:heavy_ded"
            for item in heavy_filtered["advisories"]
        )

        # Dismiss persists across a fresh TenantPolicyStore instance reading the same file.
        consolidate = next(
            item for item in user_only["advisories"] if item["code"] == "USER_CONSOLIDATE_TO_SHARED"
        )
        dismiss_res = await service.dismiss_advisory(consolidate["id"])
        assert dismiss_res["dismissed"] is True

        reloaded_store = TenantPolicyStore(path=tmp_path / "host_state.json")
        assert consolidate["id"] in reloaded_store.policy_snapshot().dismissed_advisories

        after_dismiss = await service.get_advisories(audience="user")
        assert all(item["id"] != consolidate["id"] for item in after_dismiss["advisories"])
        with_dismissed = await service.get_advisories(audience="user", include_dismissed=True)
        matched = next(
            item for item in with_dismissed["advisories"] if item["id"] == consolidate["id"]
        )
        assert matched["dismissed"] is True

        undismiss_res = await service.undismiss_advisory(consolidate["id"])
        assert undismiss_res["restored"] is True
        after_restore = await service.get_advisories(audience="user")
        assert any(item["id"] == consolidate["id"] for item in after_restore["advisories"])
    finally:
        with state.acquire_plugins_write_lock():
            if prev_idle is None:
                state.plugins.pop("idle_ded", None)
            else:
                state.plugins["idle_ded"] = prev_idle


@pytest.mark.asyncio
async def test_advisor_apply_executes_verified_actions_and_preserves_overrides(
    tmp_path: Path,
) -> None:
    pdir = _write_plugin(tmp_path, "idle_ded")
    store = TenantPolicyStore(path=tmp_path / "host_state.json")
    store.set_assignment(
        "idle_ded",
        target_mode="shared",
        pool_id="market_shared",
        lock_assignment=True,
    )
    overview = _sample_overview(pdir)
    scheduler = _FakeScheduler(overview, store)
    lifecycle = _FakeLifecycle()
    service = RuntimeAdvisorService(
        scheduler=scheduler,  # type: ignore[arg-type]
        policy_store=store,
        lifecycle_service=lifecycle,  # type: ignore[arg-type]
    )

    with state.acquire_plugins_write_lock():
        prev_idle = state.plugins.get("idle_ded")
        state.plugins["idle_ded"] = {
            "id": "idle_ded",
            "config_path": str(pdir / "plugin.toml"),
            "entries_preview": [{"id": "ping", "input_schema": {"type": "object", "properties": {}}}],
            "runtime_enabled": True,
            "runtime_auto_start": True,
        }
    try:
        # 1) enable_on_demand delegates placement preservation atomically via UNSET_FIELD.
        res_on_demand = await service.apply_advisory("user:USER_ENABLE_ON_DEMAND:idle_ded")
        assert res_on_demand["action_id"] == "enable_on_demand"
        assert scheduler.set_assignment_calls[-1]["target_mode"] is UNSET_FIELD
        assert scheduler.set_assignment_calls[-1]["pool_id"] is UNSET_FIELD
        assert scheduler.set_assignment_calls[-1]["lock_assignment"] is UNSET_FIELD
        assert scheduler.set_assignment_calls[-1]["activation_mode"] == "on_demand"
        assert scheduler.set_assignment_calls[-1]["idle_freeze_seconds"] == 300
        saved_idle = store.policy_snapshot().user_overrides["idle_ded"]
        assert saved_idle.target_mode == "shared"
        assert saved_idle.pool_id == "market_shared"
        assert saved_idle.lock_assignment is True
        assert saved_idle.activation_mode == "on_demand"
        assert saved_idle.idle_freeze_seconds == 300

        # 2) assign_shared applies to target pool while preserving lock_assignment via UNSET_FIELD.
        res_shared = await service.apply_advisory("user:USER_CONSOLIDATE_TO_SHARED:idle_ded")
        assert res_shared["action_id"] == "assign_shared"
        assert scheduler.set_assignment_calls[-1]["pool_id"] == "market_shared"
        assert scheduler.set_assignment_calls[-1]["lock_assignment"] is UNSET_FIELD
        assert scheduler.set_assignment_calls[-1]["apply_now"] is True
        assert store.policy_snapshot().user_overrides["idle_ded"].lock_assignment is True

        # 3) demotion supports both clear_demotion and keep_dedicated.
        res_clear = await service.apply_advisory(
            "user:USER_PLUGIN_DEMOTED_LAG:blocked_dev",
            action_id="clear_demotion",
        )
        assert res_clear["action_id"] == "clear_demotion"
        assert scheduler.clear_demotion_calls[-1] == {
            "plugin_id": "blocked_dev",
            "apply_now": True,
        }

        res_keep = await service.apply_advisory(
            "user:USER_PLUGIN_DEMOTED_LAG:blocked_dev",
            action_id="keep_dedicated",
        )
        assert res_keep["action_id"] == "keep_dedicated"
        assert scheduler.set_assignment_calls[-1]["target_mode"] == "dedicated"
        assert scheduler.set_assignment_calls[-1]["lock_assignment"] is True
        assert "user:USER_PLUGIN_DEMOTED_LAG:blocked_dev" in store.policy_snapshot().dismissed_advisories

        # 4) restart_plugin reloads dedicated high-memory plugin with only_if_running=True.
        res_restart = await service.apply_advisory("user:USER_HIGH_MEMORY_PROCESS:plugin:heavy_ded")
        assert res_restart["action_id"] == "restart_plugin"
        assert lifecycle.reloaded == ["heavy_ded"]
        assert lifecycle.reload_calls[-1] == ("heavy_ded", True)

        # 5) unknown advisory -> 404; non-apply advisory -> 400.
        with pytest.raises(ServerDomainError) as not_found:
            await service.apply_advisory("user:USER_CONSOLIDATE_TO_SHARED:missing")
        assert not_found.value.status_code == 404

        with pytest.raises(ServerDomainError) as not_applicable:
            await service.apply_advisory("dev:DEV_CANDIDATE_ON_DEMAND:idle_ded")
        assert not_applicable.value.status_code == 400
    finally:
        with state.acquire_plugins_write_lock():
            if prev_idle is None:
                state.plugins.pop("idle_ded", None)
            else:
                state.plugins["idle_ded"] = prev_idle


def test_static_dir_advisories_and_cli_check_integration(tmp_path: Path) -> None:
    pure_dir = _write_plugin(tmp_path, "pure_tool")
    pure_advs = analyze_plugin_dir_runtime_advisories(pure_dir)
    assert [a["code"] for a in pure_advs] == ["DEV_CANDIDATE_ON_DEMAND"]
    cli_pure = collect_runtime_advisory_issues(pure_dir)
    assert any("runtime[DEV_CANDIDATE_ON_DEMAND]" in msg for sev, msg in cli_pure if sev == "runtime-hint")

    blocked_dir = _write_plugin(
        tmp_path,
        "blocked_tool",
        create_vendor=True,
        py_body=(
            "import ctypes\n"
            "import os\n"
            "import threading\n"
            "from plugin.sdk.plugin import NekoPluginBase, neko_plugin, plugin_entry\n"
            "os.environ['X'] = '1'\n"
            "@neko_plugin\n"
            "class DemoPlugin(NekoPluginBase):\n"
            "    def start_bg(self):\n"
            "        threading.Thread(target=lambda: None)\n"
            '    @plugin_entry(id="ping")\n'
            "    async def ping(self):\n"
            '        return {"ok": True}\n'
        ),
    )
    blocked_codes = {a["code"] for a in analyze_plugin_dir_runtime_advisories(blocked_dir)}
    assert {
        "DEV_BLOCKED_FROM_SHARED_VENDOR",
        "DEV_BLOCKED_FROM_SHARED_NATIVE",
        "DEV_BLOCKED_FROM_SHARED_GLOBAL_MUTATION",
        "DEV_IDLE_WAKEUP_HINT",
    }.issubset(blocked_codes)
    assert "DEV_CANDIDATE_ON_DEMAND" not in blocked_codes

    spawn_dir = _write_plugin(
        tmp_path,
        "spawn_tool",
        py_body=(
            "import asyncio\n"
            "from plugin.sdk.plugin import NekoPluginBase, neko_plugin, plugin_entry\n"
            "@neko_plugin\n"
            "class DemoPlugin(NekoPluginBase):\n"
            '    @plugin_entry(id="ping")\n'
            "    async def ping(self):\n"
            '        await asyncio.create_subprocess_exec("ls")\n'
        ),
    )
    spawn_hints = [
        msg for sev, msg in collect_runtime_advisory_issues(spawn_dir)
        if sev == "runtime-hint" and "runtime[DEV_BLOCKED_FROM_SHARED_ASYNC_SUBPROCESS]" in msg
    ]
    assert len(spawn_hints) == 1
    assert "(__init__.py:7): Starting child processes through asyncio" in spawn_hints[0]

    # Built-in web_search opted into on_demand must emit 0 spurious static runtime advisories.
    repo_web_search = Path(__file__).resolve().parents[3] / "plugins" / "web_search"
    assert analyze_plugin_dir_runtime_advisories(repo_web_search) == []


def test_runtime_advisory_routes_http_contract(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pdir = _write_plugin(tmp_path, "idle_ded")
    store = TenantPolicyStore(path=tmp_path / "host_state.json")
    scheduler = _FakeScheduler(_sample_overview(pdir), store)
    lifecycle = _FakeLifecycle()
    service = RuntimeAdvisorService(
        scheduler=scheduler,  # type: ignore[arg-type]
        policy_store=store,
        lifecycle_service=lifecycle,  # type: ignore[arg-type]
    )

    from config.network import USER_PLUGIN_SERVER_PORT
    from plugin.server.infrastructure.mutation_auth import csrf_token

    monkeypatch.setattr(runtime_routes, "runtime_advisor_service", service)
    app = FastAPI()
    app.dependency_overrides[runtime_routes.require_admin.dependency] = lambda: "admin"
    app.include_router(runtime_routes.router)

    origin = f"http://127.0.0.1:{USER_PLUGIN_SERVER_PORT}"
    headers = {"X-CSRF-Token": csrf_token(), "Origin": origin}
    client = TestClient(app, base_url=origin, client=("127.0.0.1", 50000))
    resp = client.get("/plugin/runtime/advisories", params={"audience": "user"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["summary"]["user_active"] >= 1

    aid = "user:USER_CONSOLIDATE_TO_SHARED:idle_ded"
    r_originless = client.post(
        f"/plugin/runtime/advisories/{aid}/apply",
        json={"action_id": "assign_shared"},
    )
    assert r_originless.status_code == 403
    assert r_originless.headers.get("X-Error-Code") == "csrf_validation_failed"
    assert r_originless.headers.get("X-CSRF-Failure") == "token"

    r_dismiss = client.post(f"/plugin/runtime/advisories/{aid}/dismiss", headers=headers)
    assert r_dismiss.status_code == 200
    assert r_dismiss.json()["dismissed"] is True

    r_undismiss = client.delete(f"/plugin/runtime/advisories/{aid}/dismiss", headers=headers)
    assert r_undismiss.status_code == 200
    assert r_undismiss.json()["dismissed"] is False

    r_apply = client.post(
        f"/plugin/runtime/advisories/{aid}/apply",
        json={"action_id": "assign_shared"},
        headers=headers,
    )
    assert r_apply.status_code == 200
    assert r_apply.json()["success"] is True
    assert r_apply.json()["action_id"] == "assign_shared"


@pytest.mark.asyncio
async def test_advisor_enforces_pool_capacity_trust_autostart_and_id_disambiguation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pdir_manual = _write_plugin(tmp_path, "manual_plugin")
    pdir_full = _write_plugin(tmp_path, "full_pool_plugin")
    pdir_noauto = _write_plugin(tmp_path, "no_autostart_plugin")
    store = TenantPolicyStore(path=tmp_path / "host_state.json")

    overview: dict[str, Any] = {
        "shared_host_enabled": True,
        "pools": [
            {
                "pool_id": "market_shared",
                "builtin": True,
                "max_plugins": 2,
                "alive": True,
                "plugin_count": 2,  # FULL
                "plugin_ids": ["m1", "m2"],
                "event_loop_lag_ms_p95": 10.0,
            },
        ],
        "processes": [
            {
                "pid": 2001,
                "pool_id": None,
                "isolation_mode": "dedicated",
                "plugin_ids": ["pool_market_shared"],
                "plugin_count": 1,
                "memory_mb": 320.0,
                "memory_uss_mb": 290.0,
                "pending_requests": 0,
            },
            {
                "pid": 2002,
                "pool_id": "market_shared",
                "isolation_mode": "shared",
                "plugin_ids": ["m1", "m2"],
                "plugin_count": 2,
                "memory_mb": 360.0,
                "memory_uss_mb": 310.0,
                "pending_requests": 0,
            },
        ],
        "plugins": [
            {
                "plugin_id": "manual_plugin",
                "name": "Manual Untrusted",
                "version": "1.0.0",
                "running": True,
                "running_isolation_mode": "dedicated",
                "running_pool_id": None,
                "eligibility": {
                    "technically_eligible": True,
                    "auto_shared_eligible": False,
                    "install_channel": "manual",
                    "default_pool_id": None,
                    "hard_blocked_reasons": [],
                    "trust_blocked_reasons": ["untrusted_install_channel"],
                    "findings": [],
                },
                "user_override": None,
                "watchdog_profile": {
                    "blocking_events_count": 1,
                    "max_blocking_ms": 150.0,
                    "last_handler": "slow_handler",
                    "event_loop_lag_ms_p95": 20.0,
                    "active_watchers": 0,
                    "active_tasks": 0,
                    "spawned_threads": 0,
                },
                "lazy_activation": {"activation_mode": "always", "idle_seconds": 60.0},
            },
            {
                "plugin_id": "full_pool_plugin",
                "name": "Full Pool Plugin",
                "version": "1.0.0",
                "running": True,
                "running_isolation_mode": "dedicated",
                "running_pool_id": None,
                "eligibility": {
                    "technically_eligible": True,
                    "auto_shared_eligible": True,
                    "install_channel": "market",
                    "default_pool_id": "market_shared",
                    "hard_blocked_reasons": [],
                    "trust_blocked_reasons": [],
                    "findings": [],
                },
                "user_override": None,
                "watchdog_profile": {},
                "lazy_activation": {"activation_mode": "always", "idle_seconds": 60.0},
            },
            {
                "plugin_id": "no_autostart_plugin",
                "name": "Manual Start Only",
                "version": "1.0.0",
                "running": True,
                "running_isolation_mode": "dedicated",
                "running_pool_id": None,
                "eligibility": {
                    "technically_eligible": False,
                    "auto_shared_eligible": False,
                    "hard_blocked_reasons": [],
                    "findings": [],
                },
                "user_override": None,
                "watchdog_profile": {"active_watchers": 0, "active_tasks": 0, "spawned_threads": 0},
                "lazy_activation": {"activation_mode": "always", "idle_seconds": 3600.0},
            },
        ],
        "watchdog_demotions": {},
    }

    scheduler = _FakeScheduler(overview, store)
    lifecycle = _FakeLifecycle()
    service = RuntimeAdvisorService(
        scheduler=scheduler,  # type: ignore[arg-type]
        policy_store=store,
        lifecycle_service=lifecycle,  # type: ignore[arg-type]
    )

    with state.acquire_plugins_write_lock():
        saved = {
            pid: state.plugins.get(pid)
            for pid in ("manual_plugin", "full_pool_plugin", "no_autostart_plugin")
        }
        state.plugins["manual_plugin"] = {
            "id": "manual_plugin",
            "config_path": str(pdir_manual / "plugin.toml"),
            "entries_preview": [{"id": "ping", "input_schema": {"type": "object", "properties": {}}}],
            "runtime_enabled": True,
            "runtime_auto_start": True,
        }
        state.plugins["full_pool_plugin"] = {
            "id": "full_pool_plugin",
            "config_path": str(pdir_full / "plugin.toml"),
            "entries_preview": [{"id": "ping", "input_schema": {"type": "object", "properties": {}}}],
            "runtime_enabled": True,
            "runtime_auto_start": True,
        }
        state.plugins["no_autostart_plugin"] = {
            "id": "no_autostart_plugin",
            "config_path": str(pdir_noauto / "plugin.toml"),
            "entries_preview": [{"id": "ping", "input_schema": {"type": "object", "properties": {}}}],
            "runtime_enabled": True,
            "runtime_auto_start": False,
        }
    try:
        res = await service.get_advisories()
        advs = res["advisories"]

        # Untrusted/manual plugin & full-pool plugin must NOT receive USER_CONSOLIDATE_TO_SHARED.
        assert not any(a["code"] == "USER_CONSOLIDATE_TO_SHARED" for a in advs)

        # runtime_auto_start=False plugin must NOT receive USER_ENABLE_ON_DEMAND.
        assert not any(
            a["code"] == "USER_ENABLE_ON_DEMAND" and a["plugin_id"] == "no_autostart_plugin"
            for a in advs
        )

        # last_handler preserved on DEV_SYNC_BLOCKING_IN_ASYNC even when demotion is None.
        sync_adv = next(
            a
            for a in advs
            if a["code"] == "DEV_SYNC_BLOCKING_IN_ASYNC" and a["plugin_id"] == "manual_plugin"
        )
        assert sync_adv["params"]["offending_entry"] == "slow_handler"
        assert sync_adv["params"]["max_block_ms"] == 150.0

        # Dedicated plugin `pool_market_shared` and pool `market_shared` have distinct IDs.
        high_mem_ids = {a["id"] for a in advs if a["code"] == "USER_HIGH_MEMORY_PROCESS"}
        assert "user:USER_HIGH_MEMORY_PROCESS:plugin:pool_market_shared" in high_mem_ids
        assert "user:USER_HIGH_MEMORY_PROCESS:pool:market_shared" in high_mem_ids

        # Conditional undismiss does not delete a newer concurrent dismissal.
        aid = "user:USER_HIGH_MEMORY_PROCESS:plugin:pool_market_shared"
        t1 = "2026-01-01T00:00:00+00:00"
        t2 = "2026-01-01T00:00:05+00:00"
        clock_now = t1
        monkeypatch.setattr(
            "plugin.server.infrastructure.tenant_policy._utc_now_iso",
            lambda: clock_now,
        )
        assert store.dismiss_advisory(aid) == t1
        clock_now = t2
        assert store.dismiss_advisory(aid) == t2
        assert store.undismiss_advisory(aid, expected_dismissed_at=t1) is False
        assert store.policy_snapshot().dismissed_advisories[aid] == t2
        assert store.undismiss_advisory(aid, expected_dismissed_at=t2) is True
        assert aid not in store.policy_snapshot().dismissed_advisories

        # Static analyzer respects config.example.toml activation = "on_demand"
        # and skips DEV_CANDIDATE_ON_DEMAND when source traversal raises OSError.
        ex_dir = _write_plugin(tmp_path, "example_ondemand")
        (ex_dir / "config.example.toml").write_text(
            '[plugin_runtime]\nenabled = true\nauto_start = true\nactivation = "on_demand"\n',
            encoding="utf-8",
        )
        assert analyze_plugin_dir_runtime_advisories(ex_dir) == []

        err_dir = _write_plugin(tmp_path, "scan_err_plugin")

        def _failing_iter(_root: Path):
            yield err_dir / "__init__.py"
            raise PermissionError("unreadable subdir")

        monkeypatch.setattr(
            "plugin.server.application.monitoring.advisor_service.iter_plugin_python_files",
            _failing_iter,
        )
        assert not any(
            a["code"] == "DEV_CANDIDATE_ON_DEMAND"
            for a in analyze_plugin_dir_runtime_advisories(err_dir)
        )
    finally:
        with state.acquire_plugins_write_lock():
            for pid, prev in saved.items():
                if prev is None:
                    state.plugins.pop(pid, None)
                else:
                    state.plugins[pid] = prev


@pytest.mark.asyncio
async def test_advisor_version_filtered_demotions_evidence_threads_and_apply_resilience(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pdir_upg = _write_plugin(tmp_path, "upgraded_plugin")
    pdir_leak = _write_plugin(tmp_path, "thread_leaker")
    pdir_schema = _write_plugin(tmp_path, "schema_gap")
    store = TenantPolicyStore(path=tmp_path / "host_state.json")

    overview: dict[str, Any] = {
        "shared_host_enabled": True,
        "pools": [
            {
                "pool_id": "market_shared",
                "builtin": True,
                "max_plugins": 16,
                "alive": True,
                "plugin_count": 1,
                "plugin_ids": ["p1"],
                "event_loop_lag_ms_p95": 10.0,
            }
        ],
        "processes": [
            {
                "pid": 3001,
                "pool_id": None,
                "isolation_mode": "dedicated",
                "plugin_ids": ["upgraded_plugin"],
                "plugin_count": 1,
                "memory_mb": 90.0,
                "memory_uss_mb": 70.0,
                "pending_requests": 0,
            },
            {
                "pid": 3002,
                "pool_id": None,
                "isolation_mode": "dedicated",
                "plugin_ids": ["heavy_skip"],
                "plugin_count": 1,
                "memory_mb": 340.0,
                "memory_uss_mb": 300.0,
                "pending_requests": 0,
            },
        ],
        "plugins": [
            {
                "plugin_id": "upgraded_plugin",
                "name": "Upgraded Plugin",
                "version": "2.0.0",
                "running": True,
                "running_isolation_mode": "dedicated",
                "running_pool_id": None,
                "placement": {
                    "isolation_mode": "dedicated",
                    "pool_id": None,
                    "active_demotion": None,
                },
                "eligibility": {
                    "technically_eligible": True,
                    "auto_shared_eligible": True,
                    "install_channel": "market",
                    "default_pool_id": "market_shared",
                    "hard_blocked_reasons": [],
                    "trust_blocked_reasons": [],
                    "findings": [],
                },
                "user_override": None,
                "watchdog_profile": {},
                "lazy_activation": {"activation_mode": "always", "idle_seconds": 30.0},
            },
            {
                "plugin_id": "upgraded_fallback",
                "name": "Upgraded Fallback",
                "version": "2.0.0",
                "running": True,
                "running_isolation_mode": "dedicated",
                "running_pool_id": None,
                "eligibility": {
                    "technically_eligible": True,
                    "auto_shared_eligible": True,
                    "install_channel": "market",
                    "default_pool_id": "market_shared",
                    "hard_blocked_reasons": [],
                    "trust_blocked_reasons": [],
                    "findings": [],
                },
                "user_override": None,
                "watchdog_profile": {},
                "lazy_activation": {"activation_mode": "always", "idle_seconds": 30.0},
            },
            {
                "plugin_id": "thread_leaker",
                "name": "Thread Leaker",
                "version": "1.0.0",
                "running": True,
                "running_isolation_mode": "dedicated",
                "running_pool_id": None,
                "placement": {
                    "isolation_mode": "dedicated",
                    "pool_id": None,
                    "active_demotion": {
                        "plugin_id": "thread_leaker",
                        "plugin_version": "1.0.0",
                        "reason_code": "unclean_stop_threads",
                        "evidence": {"lingering_thread_count": 3},
                    },
                },
                "eligibility": {
                    "technically_eligible": False,
                    "auto_shared_eligible": False,
                    "hard_blocked_reasons": [],
                    "findings": [],
                },
                "user_override": None,
                "watchdog_profile": {},
                "lazy_activation": {"activation_mode": "always", "idle_seconds": 10.0},
            },
            {
                "plugin_id": "schema_gap",
                "name": "Schema Gap",
                "version": "1.0.0",
                "running": True,
                "running_isolation_mode": "dedicated",
                "running_pool_id": None,
                "eligibility": {
                    "technically_eligible": False,
                    "auto_shared_eligible": False,
                    "hard_blocked_reasons": [],
                    "findings": [],
                },
                "user_override": None,
                "watchdog_profile": {"active_watchers": 0, "active_tasks": 0, "spawned_threads": 0},
                "lazy_activation": {"activation_mode": "always", "idle_seconds": 2400.0},
            },
        ],
        "watchdog_demotions": {
            "upgraded_plugin": {
                "plugin_id": "upgraded_plugin",
                "plugin_version": "1.0.0",
                "reason_code": "crash_suspect",
            },
            "upgraded_fallback": {
                "plugin_id": "upgraded_fallback",
                "plugin_version": "1.0.0",
                "reason_code": "event_loop_blocking_demotion",
            },
            "thread_leaker": {
                "plugin_id": "thread_leaker",
                "plugin_version": "1.0.0",
                "reason_code": "unclean_stop_threads",
                "evidence": {"lingering_thread_count": 3},
            },
        },
    }

    scheduler = _FakeScheduler(overview, store)
    lifecycle = _FakeLifecycle(reload_result={"success": True, "plugin_id": "heavy_skip", "skipped": True})
    service = RuntimeAdvisorService(
        scheduler=scheduler,  # type: ignore[arg-type]
        policy_store=store,
        lifecycle_service=lifecycle,  # type: ignore[arg-type]
    )

    with state.acquire_plugins_write_lock():
        saved = {
            pid: state.plugins.get(pid)
            for pid in ("upgraded_plugin", "thread_leaker", "schema_gap")
        }
        state.plugins["upgraded_plugin"] = {
            "id": "upgraded_plugin",
            "config_path": str(pdir_upg / "plugin.toml"),
            "entries_preview": [{"id": "ping", "input_schema": {"type": "object", "properties": {}}}],
            "runtime_enabled": True,
            "runtime_auto_start": True,
        }
        state.plugins["thread_leaker"] = {
            "id": "thread_leaker",
            "config_path": str(pdir_leak / "plugin.toml"),
            "entries_preview": [{"id": "ping", "input_schema": {"type": "object", "properties": {}}}],
            "runtime_enabled": True,
            "runtime_auto_start": True,
        }
        state.plugins["schema_gap"] = {
            "id": "schema_gap",
            "config_path": str(pdir_schema / "plugin.toml"),
            "entries_preview": [{"id": "ping"}],
            "runtime_enabled": True,
            "runtime_auto_start": True,
        }
    try:
        res = await service.get_advisories()
        advs = res["advisories"]

        # 1) Stale version demotions (via placement.active_demotion=None or version mismatch) are ignored.
        assert not any(
            a["plugin_id"] in {"upgraded_plugin", "upgraded_fallback"}
            and a["code"].startswith("USER_PLUGIN_DEMOTED_")
            for a in advs
        )
        assert any(
            a["plugin_id"] == "upgraded_plugin" and a["code"] == "USER_CONSOLIDATE_TO_SHARED"
            for a in advs
        )
        assert any(
            a["plugin_id"] == "upgraded_fallback" and a["code"] == "USER_CONSOLIDATE_TO_SHARED"
            for a in advs
        )

        # 2) DEV_UNCLEAN_SHUTDOWN_THREADS reads evidence.lingering_thread_count without live watchdog profile.
        leak_adv = next(
            a
            for a in advs
            if a["plugin_id"] == "thread_leaker" and a["code"] == "DEV_UNCLEAN_SHUTDOWN_THREADS"
        )
        assert leak_adv["params"]["leaked_threads_count"] == 3

        # 3) Missing input_schema (real helpers, no monkeypatch) blocks USER_ENABLE_ON_DEMAND
        #    while preserving DEV_CANDIDATE_ON_DEMAND; adding a concrete input_schema enables USER_ENABLE_ON_DEMAND.
        assert not any(
            a["plugin_id"] == "schema_gap" and a["code"] == "USER_ENABLE_ON_DEMAND"
            for a in advs
        )
        assert any(
            a["plugin_id"] == "schema_gap" and a["code"] == "DEV_CANDIDATE_ON_DEMAND"
            for a in advs
        )
        with state.acquire_plugins_write_lock():
            state.plugins["schema_gap"]["entries_preview"] = [
                {"id": "ping", "input_schema": {"type": "object", "properties": {}}}
            ]
        res_with_schema = await service.get_advisories()
        assert any(
            a["plugin_id"] == "schema_gap" and a["code"] == "USER_ENABLE_ON_DEMAND"
            for a in res_with_schema["advisories"]
        )

        # 3b) Unreadable autostart store suppresses USER_ENABLE_ON_DEMAND.
        monkeypatch.setattr(
            "plugin.server.infrastructure.autostart_approvals.get_autostart_pending_snapshot_status",
            lambda: (frozenset(), False),
        )
        res_unreadable = await service.get_advisories()
        assert not any(
            a["plugin_id"] == "schema_gap" and a["code"] == "USER_ENABLE_ON_DEMAND"
            for a in res_unreadable["advisories"]
        )
        monkeypatch.setattr(
            "plugin.server.infrastructure.autostart_approvals.get_autostart_pending_snapshot_status",
            lambda: (frozenset(), True),
        )

        # 4) restart_plugin returning skipped=True preserves existing dismissal.
        heavy_aid = "user:USER_HIGH_MEMORY_PROCESS:plugin:heavy_skip"
        store.dismiss_advisory(heavy_aid)
        skip_res = await service.apply_advisory(heavy_aid, action_id="restart_plugin")
        assert skip_res["success"] is True
        assert skip_res["result"]["skipped"] is True
        assert heavy_aid in store.policy_snapshot().dismissed_advisories

        # 5) Post-apply aundismiss_advisory PluginOperationBusy reports partial success cleanly.
        consolidate_aid = "user:USER_CONSOLIDATE_TO_SHARED:upgraded_plugin"
        store.dismiss_advisory(consolidate_aid)

        async def _busy_undismiss(*_args: Any, **_kwargs: Any) -> bool:
            raise PluginOperationBusy("policy lock busy")

        monkeypatch.setattr(store, "aundismiss_advisory", _busy_undismiss)
        partial_res = await service.apply_advisory(consolidate_aid, action_id="assign_shared")
        assert partial_res["success"] is True
        assert partial_res["undismissed"] is False
        assert partial_res["undismiss_error"] == "PLUGIN_OPERATION_BUSY"

        # 6) keep_dedicated adismiss_advisory PluginOperationBusy reports partial success cleanly.
        async def _busy_dismiss(*_args: Any, **_kwargs: Any) -> str:
            raise PluginOperationBusy("policy lock busy")

        monkeypatch.setattr(store, "adismiss_advisory", _busy_dismiss)
        keep_aid = "user:USER_PLUGIN_DEMOTED_THREADS:thread_leaker"
        keep_res = await service.apply_advisory(
            keep_aid,
            action_id="keep_dedicated",
        )
        assert keep_res["success"] is True
        assert keep_res["result"]["dismissed"] is False
        assert keep_res["result"]["dismiss_error"] == "PLUGIN_OPERATION_BUSY"
        reloaded_after_keep = TenantPolicyStore(path=tmp_path / "host_state.json").policy_snapshot()
        saved_leaker = reloaded_after_keep.user_overrides["thread_leaker"]
        assert saved_leaker.target_mode == "dedicated"
        assert saved_leaker.lock_assignment is True
        assert keep_aid not in reloaded_after_keep.dismissed_advisories
    finally:
        with state.acquire_plugins_write_lock():
            for pid, prev in saved.items():
                if prev is None:
                    state.plugins.pop(pid, None)
                else:
                    state.plugins[pid] = prev


@pytest.mark.asyncio
async def test_advisor_round3_signal_accuracy_and_status_standby_overlay(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pdir_roommate = _write_plugin(tmp_path, "innocent_roommate")
    pdir_no_wd = _write_plugin(tmp_path, "dedicated_no_watchdog")
    pdir_wake = _write_plugin(tmp_path, "scheduled_waker")
    pdir_timer = _write_plugin(
        tmp_path,
        "timer_plugin",
        py_body=(
            "from plugin.sdk.plugin import NekoPluginBase, neko_plugin, plugin_entry, timer_interval\n"
            "@neko_plugin\n"
            "class DemoPlugin(NekoPluginBase):\n"
            '    @timer_interval(id="tick", seconds=30)\n'
            "    async def tick(self):\n"
            "        return None\n"
            '    @plugin_entry(id="ping")\n'
            "    async def ping(self):\n"
            '        return {"ok": True}\n'
        ),
    )
    pdir_task = _write_plugin(
        tmp_path,
        "create_task_plugin",
        py_body=(
            "import asyncio\n"
            "from plugin.sdk.plugin import NekoPluginBase, neko_plugin, plugin_entry\n"
            "@neko_plugin\n"
            "class DemoPlugin(NekoPluginBase):\n"
            "    def start(self):\n"
            "        asyncio.create_task(self.ping())\n"
            '    @plugin_entry(id="ping")\n'
            "    async def ping(self):\n"
            '        return {"ok": True}\n'
        ),
    )
    pdir_future = _write_plugin(
        tmp_path,
        "ensure_future_plugin",
        py_body=(
            "import asyncio\n"
            "from plugin.sdk.plugin import NekoPluginBase, neko_plugin, plugin_entry\n"
            "@neko_plugin\n"
            "class DemoPlugin(NekoPluginBase):\n"
            "    def start(self):\n"
            "        asyncio.ensure_future(self.ping())\n"
            '    @plugin_entry(id="ping")\n'
            "    async def ping(self):\n"
            '        return {"ok": True}\n'
        ),
    )
    pdir_service = _write_plugin(
        tmp_path,
        "svc_plugin",
        extra_toml="[plugin.service]\nenabled = true\n",
    )
    pdir_adapter = tmp_path / "adapter_plugin"
    pdir_adapter.mkdir(parents=True, exist_ok=True)
    (pdir_adapter / "plugin.toml").write_text(
        '[plugin]\nid = "adapter_plugin"\nname = "adapter_plugin"\nversion = "1.0.0"\n'
        'type = "adapter"\nentry = "plugins.adapter_plugin:DemoPlugin"\n'
        "[plugin_runtime]\nenabled = true\nauto_start = true\n",
        encoding="utf-8",
    )
    (pdir_adapter / "__init__.py").write_text(
        "from plugin.sdk.plugin import NekoPluginBase, neko_plugin, plugin_entry\n"
        "@neko_plugin\nclass DemoPlugin(NekoPluginBase):\n"
        '    @plugin_entry(id="ping")\n    async def ping(self):\n        return {"ok": True}\n',
        encoding="utf-8",
    )

    pdir_from_import_task = _write_plugin(
        tmp_path,
        "from_asyncio_task_plugin",
        py_body=(
            "from asyncio import create_task\n"
            "from plugin.sdk.plugin import NekoPluginBase, neko_plugin, plugin_entry\n"
            "@neko_plugin\n"
            "class DemoPlugin(NekoPluginBase):\n"
            "    def start(self):\n"
            "        create_task(self.ping())\n"
            '    @plugin_entry(id="ping")\n'
            "    async def ping(self):\n"
            '        return {"ok": True}\n'
        ),
    )
    pdir_loop_task = _write_plugin(
        tmp_path,
        "loop_create_task_plugin",
        py_body=(
            "import asyncio\n"
            "from plugin.sdk.plugin import NekoPluginBase, neko_plugin, plugin_entry\n"
            "@neko_plugin\n"
            "class DemoPlugin(NekoPluginBase):\n"
            "    def start(self):\n"
            "        loop = asyncio.get_running_loop()\n"
            "        loop.create_task(self.ping())\n"
            '    @plugin_entry(id="ping")\n'
            "    async def ping(self):\n"
            '        return {"ok": True}\n'
        ),
    )
    pdir_self_loop_task = _write_plugin(
        tmp_path,
        "self_loop_task_plugin",
        py_body=(
            "import asyncio\n"
            "from plugin.sdk.plugin import NekoPluginBase, neko_plugin, plugin_entry\n"
            "@neko_plugin\n"
            "class DemoPlugin(NekoPluginBase):\n"
            "    def startup(self):\n"
            "        self.loop = asyncio.get_running_loop()\n"
            "    def trigger(self):\n"
            "        self.loop.create_task(self.ping())\n"
            '    @plugin_entry(id="ping")\n'
            "    async def ping(self):\n"
            '        return {"ok": True}\n'
        ),
    )
    pdir_shadowed_task = _write_plugin(
        tmp_path,
        "shadowed_create_task_plugin",
        py_body=(
            "from asyncio import create_task\n"
            "from plugin.sdk.plugin import NekoPluginBase, neko_plugin, plugin_entry\n"
            "@neko_plugin\n"
            "class DemoPlugin(NekoPluginBase):\n"
            '    @plugin_entry(id="ping")\n'
            "    async def ping(self):\n"
            "        def create_task(title: str) -> dict[str, str]:\n"
            '            return {"title": title}\n'
            '        return create_task("demo")\n'
        ),
    )
    pdir_local_helper = _write_plugin(
        tmp_path,
        "local_create_task_helper",
        py_body=(
            "from plugin.sdk.plugin import NekoPluginBase, neko_plugin, plugin_entry\n"
            "def create_task(title: str) -> dict[str, str]:\n"
            '    return {"title": title}\n'
            "@neko_plugin\n"
            "class DemoPlugin(NekoPluginBase):\n"
            '    @plugin_entry(id="ping")\n'
            "    async def ping(self):\n"
            '        return create_task("demo")\n'
        ),
    )

    # Static scanner detects timer_interval, asyncio/loop/self.loop create_task & ensure_future,
    # while ignoring unrelated or locally shadowed create_task helpers, and excludes service/adapter.
    for bg_dir in (
        pdir_timer,
        pdir_task,
        pdir_future,
        pdir_from_import_task,
        pdir_loop_task,
        pdir_self_loop_task,
    ):
        codes = {a["code"] for a in analyze_plugin_dir_runtime_advisories(bg_dir)}
        assert "DEV_CANDIDATE_ON_DEMAND" not in codes
        assert "DEV_IDLE_WAKEUP_HINT" in codes

    for clean_dir in (pdir_local_helper, pdir_shadowed_task):
        clean_codes = {a["code"] for a in analyze_plugin_dir_runtime_advisories(clean_dir)}
        assert "DEV_CANDIDATE_ON_DEMAND" in clean_codes
        assert "DEV_IDLE_WAKEUP_HINT" not in clean_codes

    assert "DEV_CANDIDATE_ON_DEMAND" not in {
        a["code"] for a in analyze_plugin_dir_runtime_advisories(pdir_service)
    }
    assert "DEV_CANDIDATE_ON_DEMAND" not in {
        a["code"] for a in analyze_plugin_dir_runtime_advisories(pdir_adapter)
    }

    store = TenantPolicyStore(path=tmp_path / "host_state.json")
    overview: dict[str, Any] = {
        "shared_host_enabled": True,
        "pools": [],
        "processes": [],
        "plugins": [
            {
                "plugin_id": "innocent_roommate",
                "name": "Innocent Roommate",
                "version": "1.0.0",
                "running": True,
                "running_isolation_mode": "shared",
                "running_pool_id": "market_shared",
                "eligibility": {"technically_eligible": True, "auto_shared_eligible": True, "findings": []},
                "user_override": None,
                "watchdog_profile": {
                    "blocking_events_count": 0,
                    "max_blocking_ms": 0.0,
                    "event_loop_lag_ms_p95": 180.0,
                    "active_watchers": 0,
                    "active_tasks": 0,
                    "spawned_threads": 0,
                },
                "lazy_activation": {"activation_mode": "always", "idle_seconds": 30.0},
            },
            {
                "plugin_id": "dedicated_no_watchdog",
                "name": "Dedicated No Watchdog",
                "version": "1.0.0",
                "running": True,
                "running_isolation_mode": "dedicated",
                "running_pool_id": None,
                "eligibility": {"technically_eligible": False, "auto_shared_eligible": False, "findings": []},
                "user_override": None,
                "watchdog_profile": {},
                "lazy_activation": {"activation_mode": "always", "idle_seconds": 3600.0},
            },
            {
                "plugin_id": "scheduled_waker",
                "name": "Scheduled Waker",
                "version": "1.0.0",
                "running": True,
                "running_isolation_mode": "shared",
                "running_pool_id": "market_shared",
                "eligibility": {"technically_eligible": True, "auto_shared_eligible": True, "findings": []},
                "user_override": None,
                "watchdog_profile": {"active_watchers": 0, "active_tasks": 0, "spawned_threads": 0},
                "lazy_activation": {
                    "activation_mode": "on_demand",
                    "idle_freeze_seconds": 300,
                    "idle_seconds": 60.0,
                    "next_wake_at": "2026-12-12T00:00:00+00:00",
                    "idle_freeze_count": 2,
                    "last_freeze_veto": {"reason": "busy"},
                },
            },
        ],
        "watchdog_demotions": {},
    }
    scheduler = _FakeScheduler(overview, store)
    service = RuntimeAdvisorService(
        scheduler=scheduler,  # type: ignore[arg-type]
        policy_store=store,
        lifecycle_service=_FakeLifecycle(),  # type: ignore[arg-type]
    )

    with state.acquire_plugins_write_lock():
        saved = {
            pid: state.plugins.get(pid)
            for pid in ("innocent_roommate", "dedicated_no_watchdog", "scheduled_waker")
        }
        for pid, pdir in (
            ("innocent_roommate", pdir_roommate),
            ("dedicated_no_watchdog", pdir_no_wd),
            ("scheduled_waker", pdir_wake),
        ):
            state.plugins[pid] = {
                "id": pid,
                "config_path": str(pdir / "plugin.toml"),
                "entries_preview": [{"id": "ping", "input_schema": {"type": "object", "properties": {}}}],
                "runtime_enabled": True,
                "runtime_auto_start": True,
            }
    try:
        res = await service.get_advisories()
        advs = res["advisories"]

        # Pool-wide lag p95 alone must NOT blame an innocent roommate with 0 per-plugin blocks.
        assert not any(
            a["plugin_id"] == "innocent_roommate" and a["code"] == "DEV_SYNC_BLOCKING_IN_ASYNC"
            for a in advs
        )
        # Missing watchdog telemetry must NOT emit USER_ENABLE_ON_DEMAND.
        assert not any(
            a["plugin_id"] == "dedicated_no_watchdog" and a["code"] == "USER_ENABLE_ON_DEMAND"
            for a in advs
        )
        # Real telemetry key `next_wake_at` suppresses DEV_IDLE_WAKEUP_HINT.
        assert not any(
            a["plugin_id"] == "scheduled_waker" and a["code"] == "DEV_IDLE_WAKEUP_HINT"
            for a in advs
        )

        # PluginQueryService.get_plugin_status promotes synthetic stopped -> standby for standby plugins.
        from plugin.server.application.plugins.query_service import PluginQueryService

        qs = PluginQueryService()
        monkeypatch.setattr(
            "plugin.server.application.plugins.query_service.status_manager.get_plugin_status",
            lambda pid=None: (
                {"plugin_id": pid, "status": {"status": "stopped"}, "source": "main_process_synthetic"}
                if pid
                else {
                    "scheduled_waker": {
                        "plugin_id": "scheduled_waker",
                        "status": {"status": "stopped"},
                        "source": "main_process_synthetic",
                    }
                }
            ),
        )

        class _FakeLazy:
            @staticmethod
            def is_standby_for_meta(pid: str, *_a: Any, **_kw: Any) -> bool:
                return pid == "scheduled_waker"

        monkeypatch.setattr(
            "plugin.server.application.runtime.lazy_activation_service.get_lazy_activation_service",
            lambda: _FakeLazy(),
        )
        all_status = await qs.get_plugin_status(None)
        assert all_status["plugins"]["scheduled_waker"]["status"]["status"] == "standby"
        one_status = await qs.get_plugin_status("scheduled_waker")
        assert one_status["status"]["status"] == "standby"
    finally:
        with state.acquire_plugins_write_lock():
            for pid, prev in saved.items():
                if prev is None:
                    state.plugins.pop(pid, None)
                else:
                    state.plugins[pid] = prev
