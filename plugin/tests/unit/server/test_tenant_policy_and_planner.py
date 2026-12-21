"""Unit tests for TenantPolicyStore, 1B + marketplace reputation eligibility, and TenantPlanner."""
from __future__ import annotations

from pathlib import Path

import pytest

from plugin.config.schema import PluginRuntimeSchema
from plugin.server.application.runtime import tenant_planner as planner_mod
from plugin.server.infrastructure import host_state_store as hss_mod
from plugin.server.infrastructure import tenant_policy as tp_mod
from plugin.server.domain.errors import ServerDomainError

TenantPlanner = planner_mod.TenantPlanner
evaluate_shared_host_eligibility = planner_mod.evaluate_shared_host_eligibility
BUILTIN_SHARED_POOL_ID = tp_mod.BUILTIN_SHARED_POOL_ID
MARKET_SHARED_POOL_ID = tp_mod.MARKET_SHARED_POOL_ID
ENV_SHARED_HOST_ENABLED = tp_mod.ENV_SHARED_HOST_ENABLED
MarketReputationRecord = tp_mod.MarketReputationRecord
MarketplaceFaultEvent = tp_mod.MarketplaceFaultEvent
TenantPolicyStore = tp_mod.TenantPolicyStore

pytestmark = pytest.mark.plugin_unit


@pytest.fixture(autouse=True)
def _clear_shared_host_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep placement tests independent of a developer's shell override."""
    monkeypatch.delenv(ENV_SHARED_HOST_ENABLED, raising=False)


def _make_plugin(
    root: Path,
    plugin_id: str,
    *,
    version: str = "1.0.0",
    extra_toml: str = "",
    code: str = "class Demo:\n    pass\n",
) -> Path:
    pdir = root / plugin_id
    pdir.mkdir(parents=True, exist_ok=True)
    toml_path = pdir / "plugin.toml"
    toml_path.write_text(
        f'[plugin]\nid = "{plugin_id}"\nname = "{plugin_id}"\nversion = "{version}"\n'
        f'entry = "plugins.{plugin_id}:Demo"\n{extra_toml}\n',
        encoding="utf-8",
    )
    (pdir / "__init__.py").write_text(code, encoding="utf-8")
    return toml_path


def test_plugin_runtime_schema_accepts_isolation_and_defaults_to_auto() -> None:
    assert PluginRuntimeSchema().isolation == "auto"
    assert PluginRuntimeSchema(isolation="shared").isolation == "shared"
    assert PluginRuntimeSchema(isolation="DEDICATED").isolation == "dedicated"
    with pytest.raises(ValueError):
        PluginRuntimeSchema(isolation="invalid_mode")


def test_policy_store_pool_crud_and_persistence(tmp_path: Path) -> None:
    policy_file = tmp_path / "policy.json"
    store = TenantPolicyStore(path=policy_file)

    pools = {p.pool_id: p for p in store.list_pools()}
    assert BUILTIN_SHARED_POOL_ID in pools
    assert MARKET_SHARED_POOL_ID in pools
    assert pools[BUILTIN_SHARED_POOL_ID].builtin is True

    # Built-in pools cannot be deleted.
    with pytest.raises(ValueError):
        store.delete_pool(BUILTIN_SHARED_POOL_ID)

    # Reserved names rejected.
    with pytest.raises(ValueError):
        store.create_pool(pool_id="dedicated")

    created = store.create_pool(
        pool_id="im_bridges",
        max_plugins=6,
        watchdog_sensitivity="strict",
        auto_demote=True,
        description="Chat bridges",
    )
    assert created.pool_id == "im_bridges"
    assert created.builtin is False

    # Re-loading from disk preserves custom pool.
    reloaded = TenantPolicyStore(path=policy_file)
    assert reloaded.get_pool("im_bridges") == created

    updated = reloaded.update_pool("im_bridges", max_plugins=8, auto_demote=False)
    assert updated.max_plugins == 8
    assert updated.auto_demote is False

    # Assign plugin to custom pool, then delete pool -> assignment cleared.
    reloaded.set_assignment("qq_bridge", target_mode="shared", pool_id="im_bridges")
    affected = reloaded.delete_pool("im_bridges")
    assert affected == ["qq_bridge"]
    assert reloaded.get_pool("im_bridges") is None
    assert "qq_bridge" not in reloaded.snapshot().user_overrides


def test_1b_hard_technical_blockers_force_dedicated_even_with_user_override(
    tmp_path: Path,
) -> None:
    store = TenantPolicyStore(path=tmp_path / "policy.json")
    planner = TenantPlanner(policy_store=store)

    cases: list[tuple[str, dict]] = [
        ("dev_plugin", {"source_only": True, "expected": "dev_source_only"}),
        ("manifest_ded", {"extra_toml": '[plugin_runtime]\nisolation = "dedicated"', "expected": "manifest_dedicated"}),
        ("svc_plugin", {"extra_toml": "[plugin.service]\nenabled = true", "expected": "managed_service"}),
        ("ctypes_plugin", {"code": "import ctypes\nclass Demo: pass\n", "expected": "native_loader"}),
        ("env_mut_plugin", {"code": "import os\nos.environ['FOO'] = 'bar'\nclass Demo: pass\n", "expected": "global_state_mutation"}),
        ("syspath_plugin", {"code": "import sys\nsys.path.insert(0, '/tmp')\nclass Demo: pass\n", "expected": "global_state_mutation"}),
        ("eval_plugin", {"code": "def f(x): return eval(x)\nclass Demo: pass\n", "expected": "dynamic_blind_spot"}),
    ]

    for pid, spec in cases:
        cfg = _make_plugin(
            tmp_path,
            pid,
            extra_toml=spec.get("extra_toml", ""),
            code=spec.get("code", "class Demo:\n    pass\n"),
        )
        store.set_assignment(pid, target_mode="shared", pool_id=BUILTIN_SHARED_POOL_ID, lock_assignment=True)
        decision = planner.resolve_placement(
            pid,
            cfg,
            source_only=bool(spec.get("source_only", False)),
            install_channel="builtin",
        )
        assert decision.isolation_mode == "dedicated", f"{pid} should be forced dedicated"
        assert spec["expected"] in decision.eligibility.hard_blocked_reasons

    # Bundled vendor/ and native .pyd binary checks.
    vendor_cfg = _make_plugin(tmp_path, "vendor_plugin")
    (vendor_cfg.parent / "vendor").mkdir()
    (vendor_cfg.parent / "vendor" / "dep.py").write_text("x = 1\n", encoding="utf-8")
    vendor_dec = planner.resolve_placement("vendor_plugin", vendor_cfg, install_channel="builtin")
    assert "private_vendor" in vendor_dec.eligibility.hard_blocked_reasons
    assert vendor_dec.isolation_mode == "dedicated"

    native_cfg = _make_plugin(tmp_path, "native_plugin")
    (native_cfg.parent / "ext.pyd").write_bytes(b"MZ")
    native_dec = planner.resolve_placement("native_plugin", native_cfg, install_channel="builtin")
    assert "native_extension" in native_dec.eligibility.hard_blocked_reasons
    assert native_dec.isolation_mode == "dedicated"


def test_1b_plus_market_channel_and_reputation_admission(tmp_path: Path) -> None:
    store = TenantPolicyStore(path=tmp_path / "policy.json")
    planner = TenantPlanner(policy_store=store)
    cfg = _make_plugin(tmp_path, "clean_plugin", version="1.2.0")

    # Builtin -> builtin_shared.
    dec_builtin = planner.resolve_placement("clean_plugin", cfg, install_channel="builtin")
    assert dec_builtin.isolation_mode == "shared"
    assert dec_builtin.pool_id == BUILTIN_SHARED_POOL_ID

    # Market without reputation metadata yet (#4698 compatible) -> market_shared.
    dec_market_default = planner.resolve_placement("clean_plugin", cfg, install_channel="market")
    assert dec_market_default.isolation_mode == "shared"
    assert dec_market_default.pool_id == MARKET_SHARED_POOL_ID

    # Market with low reputation score -> dedicated.
    store.set_market_reputation("clean_plugin", version="1.2.0", reputation_score=45.0, reputation_tier="standard")
    dec_low_score = planner.resolve_placement("clean_plugin", cfg, install_channel="market")
    assert dec_low_score.isolation_mode == "dedicated"
    assert "market_reputation_restricted" in dec_low_score.eligibility.trust_blocked_reasons

    # Market with restricted tier or explicit shared_host_eligible=False -> dedicated.
    store.set_market_reputation(
        "clean_plugin",
        version="1.2.0",
        reputation_score=95.0,
        reputation_tier="verified",
        shared_host_eligible=False,
    )
    dec_explicit_block = planner.resolve_placement("clean_plugin", cfg, install_channel="market")
    assert dec_explicit_block.isolation_mode == "dedicated"

    # Market with high score via pluggable provider (#4698 hook) -> market_shared.
    store.register_market_reputation_provider(
        lambda pid, ver, sha: MarketReputationRecord(
            plugin_id=pid,
            version=ver or "",
            reputation_score=88.0,
            reputation_tier="trusted",
            shared_host_eligible=True,
        )
    )
    dec_trusted = planner.resolve_placement("clean_plugin", cfg, install_channel="market")
    assert dec_trusted.isolation_mode == "shared"
    assert dec_trusted.pool_id == MARKET_SHARED_POOL_ID

    # Manual / imported defaults to dedicated, but eligible manual plugin can be overridden by user.
    dec_manual = planner.resolve_placement("clean_plugin", cfg, install_channel="manual")
    assert dec_manual.isolation_mode == "dedicated"
    assert "untrusted_install_channel" in dec_manual.eligibility.trust_blocked_reasons

    store.create_pool(pool_id="custom_pool")
    store.set_assignment("clean_plugin", target_mode="shared", pool_id="custom_pool")
    dec_override = planner.resolve_placement("clean_plugin", cfg, install_channel="manual")
    assert dec_override.isolation_mode == "shared"
    assert dec_override.pool_id == "custom_pool"
    assert dec_override.reason_code == "user_override_shared"


def test_watchdog_demotion_is_version_bound_and_respects_lock_and_env_toggle(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = TenantPolicyStore(path=tmp_path / "policy.json")
    planner = TenantPlanner(policy_store=store)
    cfg_v1 = _make_plugin(tmp_path, "flaky", version="1.0.0")

    store.record_demotion(
        "flaky",
        plugin_version="1.0.0",
        reason_code="event_loop_blocking_demotion",
        pool_id=BUILTIN_SHARED_POOL_ID,
        evidence={"duration_ms": 420.5},
    )
    dec_v1 = planner.resolve_placement("flaky", cfg_v1, install_channel="builtin")
    assert dec_v1.isolation_mode == "dedicated"
    assert dec_v1.reason_code == "watchdog_demoted:event_loop_blocking_demotion"

    # Upgrading to 1.0.1 automatically resets the version-bound demotion.
    cfg_v2 = _make_plugin(tmp_path, "flaky", version="1.0.1")
    dec_v2 = planner.resolve_placement("flaky", cfg_v2, install_channel="builtin")
    assert dec_v2.isolation_mode == "shared"
    assert dec_v2.pool_id == BUILTIN_SHARED_POOL_ID
    assert store.get_active_demotion("flaky", "1.0.1") is None

    # Env kill-switch forces dedicated globally.
    monkeypatch.setenv(ENV_SHARED_HOST_ENABLED, "0")
    dec_disabled = planner.resolve_placement("flaky", cfg_v2, install_channel="builtin")
    assert dec_disabled.isolation_mode == "dedicated"
    assert dec_disabled.reason_code == "shared_host_disabled"


def test_fault_events_are_strictly_desensitized_deduplicated_and_opt_in(tmp_path: Path) -> None:
    dispatched: list[MarketplaceFaultEvent] = []
    store = TenantPolicyStore(path=tmp_path / "policy.json", fault_dedup_seconds=3600.0)
    store.register_marketplace_fault_reporter(dispatched.append)

    # Default opt-in switch is False: recorded locally, never dispatched externally.
    ev1 = store.record_fault_event(
        plugin_id="market_demo",
        plugin_version="0.2.0",
        event_code="event_loop_blocking_demotion",
        metrics_summary={
            "duration_ms": 312.4567,
            "severe_count": 3,
            "secret_path": "C:/Users/alice/secret.txt",
            "host_url": "https://internal.corp:8080/api",
            "bad key with spaces": "nope",
            "enum_tag": "blocking_loop",
        },
    )
    assert ev1 is not None
    assert ev1.dispatched is False
    assert dispatched == []
    # Path/URL/unsafe keys must be stripped completely.
    assert ev1.metrics_summary == {
        "duration_ms": 312.457,
        "severe_count": 3,
        "enum_tag": "blocking_loop",
    }

    # Same (plugin_id, version, event_code) within dedup window is dropped.
    dup = store.record_fault_event(
        plugin_id="market_demo",
        plugin_version="0.2.0",
        event_code="event_loop_blocking_demotion",
        metrics_summary={"duration_ms": 500.0},
    )
    assert dup is None

    # Enabling opt-in switch dispatches new fault codes to registered reporter.
    store.set_fault_reporting_enabled(True)
    ev2 = store.record_fault_event(
        plugin_id="market_demo",
        plugin_version="0.2.0",
        event_code="crash_suspect",
        metrics_summary={"exitcode": 139, "strikes": 2},
    )
    assert ev2 is not None
    assert ev2.dispatched is True
    assert len(dispatched) == 1
    assert dispatched[0].event_code == "crash_suspect"


def test_repo_builtin_plugins_1b_eligibility_matches_isolation_policy(tmp_path: Path) -> None:
    from plugin.core.child_settings import get_builtin_plugin_config_root

    store = TenantPolicyStore(path=tmp_path / "policy.json")
    builtin_root = get_builtin_plugin_config_root()
    for plugin_id in ("memo_reminder", "web_search", "lifekit"):
        toml_path = builtin_root / plugin_id / "plugin.toml"
        assert toml_path.is_file(), f"missing built-in plugin manifest: {toml_path}"
        elig = evaluate_shared_host_eligibility(plugin_id, toml_path, policy_store=store)
        assert elig.install_channel == "builtin"
        assert elig.technically_eligible is True, f"{plugin_id} failed 1B: {elig.hard_blocked_reasons} {elig.findings}"
        assert elig.auto_shared_eligible is True
        assert elig.default_pool_id == BUILTIN_SHARED_POOL_ID
        assert elig.hard_blocked_reasons == ()
        assert elig.findings == ()

    mcp_toml = builtin_root / "mcp_adapter" / "plugin.toml"
    assert mcp_toml.is_file(), f"missing built-in plugin manifest: {mcp_toml}"
    mcp_elig = evaluate_shared_host_eligibility("mcp_adapter", mcp_toml, policy_store=store)
    assert mcp_elig.install_channel == "builtin"
    assert mcp_elig.manifest_isolation == "dedicated"
    assert mcp_elig.technically_eligible is False
    assert mcp_elig.auto_shared_eligible is False
    assert mcp_elig.hard_blocked_reasons == ("manifest_dedicated", "asyncio_subprocess")
    assert {(item["code"], item["file"]) for item in mcp_elig.findings} == {
        ("asyncio_subprocess", "__init__.py")
    }


@pytest.mark.parametrize(
    "code",
    [
        "import asyncio\nasync def f():\n    await asyncio.create_subprocess_exec('ls')\n",
        "import asyncio\nasync def f():\n    await asyncio.create_subprocess_shell('ls')\n",
        "import asyncio as aio\nasync def f():\n    await aio.create_subprocess_exec('ls')\n",
        "from asyncio import create_subprocess_exec\nasync def f():\n    await create_subprocess_exec('ls')\n",
        "from asyncio import create_subprocess_shell as spawn\nasync def f():\n    await spawn('ls')\n",
        "import asyncio.subprocess\nasync def f():\n    await asyncio.subprocess.create_subprocess_exec('ls')\n",
        "from asyncio import subprocess as sp\nasync def f():\n    await sp.create_subprocess_exec('ls')\n",
        "from asyncio.subprocess import create_subprocess_exec as spawn\nasync def f():\n    await spawn('ls')\n",
        "from asyncio import *\nasync def f():\n    await create_subprocess_exec('ls')\n",
        "import asyncio\nclass Runner:\n    spawn = staticmethod(asyncio.create_subprocess_exec)\n",
        "import asyncio\nasync def f(p):\n    await asyncio.get_running_loop().subprocess_exec(p, 'ls')\n",
        "async def f(loop, p):\n    await loop.subprocess_shell(p, 'ls')\n",
    ],
)
def test_asyncio_subprocess_forces_dedicated_process(tmp_path: Path, code: str) -> None:
    """A shared worker's selector loop cannot start child processes on Windows."""
    store = TenantPolicyStore(path=tmp_path / "policy.json")
    cfg = _make_plugin(tmp_path, "spawner", code=code)
    store.set_assignment("spawner", target_mode="shared", pool_id=BUILTIN_SHARED_POOL_ID, lock_assignment=True)

    decision = TenantPlanner(policy_store=store).resolve_placement("spawner", cfg, install_channel="market")

    assert decision.isolation_mode == "dedicated"
    assert decision.eligibility.hard_blocked_reasons == ("asyncio_subprocess",)
    assert [item["file"] for item in decision.eligibility.findings] == ["__init__.py"]


@pytest.mark.parametrize("func", ["create_subprocess_exec", "create_subprocess_shell"])
@pytest.mark.parametrize("module", ["asyncio", "asyncio.subprocess"])
@pytest.mark.parametrize("star", [False, True])
def test_reexported_asyncio_subprocess_forces_dedicated_process(
    tmp_path: Path, func: str, module: str, star: bool
) -> None:
    store = TenantPolicyStore(path=tmp_path / "policy.json")
    cfg = _make_plugin(
        tmp_path, "spawner", code=f"from .processes import {func}\nasync def f():\n    await {func}('ls')\n"
    )
    (cfg.parent / "processes.py").write_text(
        f"from {module} import {'*' if star else func}\n", encoding="utf-8"
    )
    elig = evaluate_shared_host_eligibility("spawner", cfg, install_channel="market", policy_store=store)
    assert elig.hard_blocked_reasons == ("asyncio_subprocess",)
    assert [item["file"] for item in elig.findings] == ["processes.py"]


@pytest.mark.parametrize(
    "code",
    [
        # Works on any event loop.
        "import asyncio, subprocess\nasync def f():\n    await asyncio.to_thread(subprocess.run, ['ls'])\n",
        # Same name, different function.
        "from .asyncio import create_subprocess_exec\nasync def f():\n    await create_subprocess_exec('ls')\n",
        "from .asyncio import *\nasync def f():\n    await create_subprocess_exec('ls')\n",
        "from .pool import pool\nasync def f():\n    await pool.create_subprocess_exec('ls')\n",
    ],
)
def test_other_subprocess_use_keeps_shared_eligibility(tmp_path: Path, code: str) -> None:
    store = TenantPolicyStore(path=tmp_path / "policy.json")
    cfg = _make_plugin(tmp_path, "worker", code=code)
    elig = evaluate_shared_host_eligibility("worker", cfg, install_channel="market", policy_store=store)
    assert elig.hard_blocked_reasons == ()
    assert elig.auto_shared_eligible is True


def test_policy_store_preserves_empty_builtin_description_and_guards_unreadable_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    policy_file = tmp_path / "policy.json"
    store = TenantPolicyStore(path=policy_file)
    store.set_shared_host_enabled(False)
    store.update_pool(BUILTIN_SHARED_POOL_ID, description="")

    reloaded = TenantPolicyStore(path=policy_file)
    assert reloaded.get_pool(BUILTIN_SHARED_POOL_ID).description == ""
    assert reloaded.snapshot().shared_host_enabled is False

    # Simulate transient read failure on an existing host state file: must retain last
    # good snapshot without caching corrupt_locked under file_sig, and refuse mutations.
    store.reset_cache()
    # Warm last_good_snapshot first, then force read error on a fresh sig check.
    assert store.snapshot().shared_host_enabled is False
    store.host_state_store._file_sig = None

    def _boom(_path: Path):
        raise OSError("transient disk lock")

    monkeypatch.setattr(hss_mod, "read_json_tolerating_replace", _boom)
    assert store.snapshot().shared_host_enabled is False
    assert store.host_state_store.corrupt_locked is True
    assert store.host_state_store._file_sig is None
    with pytest.raises(ServerDomainError) as exc_info:
        store.update_pool(BUILTIN_SHARED_POOL_ID, max_plugins=8)
    assert exc_info.value.code == hss_mod.HOST_STATE_READ_FAILED


def test_1b_eligibility_catches_dynamic_native_import_empty_vendor_incomplete_scan_and_real_report(
    tmp_path: Path,
) -> None:
    store = TenantPolicyStore(path=tmp_path / "policy.json")

    # 1. Literal importlib.import_module("ctypes") triggers native_loader.
    dyn_native = _make_plugin(
        tmp_path,
        "dyn_native",
        code='import importlib\nmod = importlib.import_module("ctypes")\n',
    )
    elig_dyn = evaluate_shared_host_eligibility(
        "dyn_native", dyn_native, install_channel="builtin", policy_store=store
    )
    assert elig_dyn.technically_eligible is False
    assert "native_loader" in elig_dyn.hard_blocked_reasons

    # 2. Empty vendor/ directory triggers private_vendor (matches shared_worker guard).
    empty_vendor = _make_plugin(tmp_path, "empty_vendor")
    (empty_vendor.parent / "vendor").mkdir()
    elig_vendor = evaluate_shared_host_eligibility(
        "empty_vendor", empty_vendor, install_channel="builtin", policy_store=store
    )
    assert elig_vendor.technically_eligible is False
    assert "private_vendor" in elig_vendor.hard_blocked_reasons

    # 3. Incomplete scan (unparseable syntax) fails closed to dedicated.
    broken_py = _make_plugin(tmp_path, "broken_py", code="def broken(:\n")
    elig_broken = evaluate_shared_host_eligibility(
        "broken_py", broken_py, install_channel="builtin", policy_store=store
    )
    assert elig_broken.technically_eligible is False
    assert "incomplete_static_scan" in elig_broken.hard_blocked_reasons

    # 4. Real capability_analysis report schema (high_risk + type) triggers dynamic_blind_spot.
    clean = _make_plugin(tmp_path, "report_flagged")
    real_report = {
        "status": "ready",
        "blind_spots": [
            {"type": "dynamic_import", "file": "__init__.py", "line": 4, "high_risk": True}
        ],
    }
    elig_rep = evaluate_shared_host_eligibility(
        "report_flagged",
        clean,
        install_channel="builtin",
        capability_report=real_report,
        policy_store=store,
    )
    assert elig_rep.technically_eligible is False
    assert "dynamic_blind_spot" in elig_rep.hard_blocked_reasons
    assert any(f.get("symbol") == "dynamic_import" for f in elig_rep.findings)


def test_install_provenance_uses_real_snapshot_and_matches_directory_primary_key(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.server.application.install_source import manager as is_mgr_mod
    from plugin.server.application import install_source as is_pkg
    from plugin.server.application.install_source.models import (
        LockEntry,
        LockFile,
        SourceDetailMarket,
    )

    builtin_root = tmp_path / "builtin_root"
    user_root = tmp_path / "user_root"
    builtin_toml = _make_plugin(builtin_root, "shared_id")
    override_toml = _make_plugin(user_root, "shared_id")
    market_toml = _make_plugin(user_root, "market_app")

    now = "2026-12-10T00:00:00Z"
    entries = (
        LockEntry(
            root_id="builtin",
            directory_name="shared_id",
            plugin_id="shared_id",
            channel="builtin",
            reason="builtin_root",
            installed_at=now,
            updated_at=now,
            last_seen_at=now,
        ),
        LockEntry(
            root_id="user",
            directory_name="shared_id",
            plugin_id="shared_id",
            channel="manual",
            reason="user_manual",
            installed_at=now,
            updated_at=now,
            last_seen_at=now,
        ),
        LockEntry(
            root_id="user",
            directory_name="market_app",
            plugin_id="market_app",
            channel="market",
            reason="market_install",
            installed_at=now,
            updated_at=now,
            last_seen_at=now,
            source_detail=SourceDetailMarket(
                plugin_market_id="market_app",
                version="1.0.0",
                package_url="https://market.example/market_app-1.0.0.neko",
                package_sha256="a" * 64,
                payload_hash=None,
                channel="stable",
                published_at=now,
            ),
        ),
    )

    class _RealisticInstallSourceManager:
        """Matches real InstallSourceManager's snapshot() + entry_for_directory() API (no get_snapshot)."""

        def __init__(self) -> None:
            self.builtin_root = builtin_root
            self.user_root = user_root
            self._lock_file = LockFile(schema_version=2, entries=entries, updated_at=now)

        def snapshot(self) -> LockFile:
            return self._lock_file

        def entry_for_directory(
            self,
            directory_path: Path,
            *,
            include_removed: bool = False,
            path_resolved: bool = False,
        ) -> LockEntry | None:
            target = directory_path if path_resolved else directory_path.resolve(strict=False)
            for entry in self._lock_file.entries:
                if not include_removed and entry.removed:
                    continue
                base = self.builtin_root if entry.root_id == "builtin" else self.user_root
                if (base / entry.directory_name).resolve(strict=False) == target:
                    return entry
            return None

    fake_mgr = _RealisticInstallSourceManager()
    monkeypatch.setattr(is_pkg, "get_install_source_manager", lambda: fake_mgr)
    monkeypatch.setattr(is_mgr_mod, "get_install_source_manager", lambda: fake_mgr, raising=False)

    store = TenantPolicyStore(path=tmp_path / "policy.json")
    planner = TenantPlanner(policy_store=store)

    # Market plugin discovered via real snapshot/entry_for_directory lands in market_shared.
    market_decision = planner.resolve_placement("market_app", market_toml)
    assert market_decision.eligibility.install_channel == "market"
    assert market_decision.isolation_mode == "shared"
    assert market_decision.pool_id == MARKET_SHARED_POOL_ID

    # Verify package_sha256 from install provenance actually reaches market reputation lookup.
    seen_shas: list[str | None] = []

    def _sha_reputation_provider(
        pid: str,
        version: str | None = None,
        package_sha256: str | None = None,
    ) -> MarketReputationRecord | None:
        if pid == "market_app":
            seen_shas.append(package_sha256)
            if package_sha256 == "a" * 64:
                return MarketReputationRecord(
                    plugin_id=pid,
                    reputation_tier="restricted",
                    shared_host_eligible=False,
                )
        return None

    store.register_market_reputation_provider(_sha_reputation_provider)
    try:
        restricted_decision = planner.resolve_placement("market_app", market_toml)
        assert seen_shas == ["a" * 64]
        assert restricted_decision.eligibility.install_channel == "market"
        assert restricted_decision.isolation_mode == "dedicated"
        assert "market_reputation_restricted" in restricted_decision.eligibility.trust_blocked_reasons
    finally:
        store.register_market_reputation_provider(None)

    # Manual user override sharing plugin_id with a builtin MUST NOT inherit builtin channel!
    override_decision = planner.resolve_placement("shared_id", override_toml)
    assert override_decision.eligibility.install_channel == "manual"
    assert override_decision.isolation_mode == "dedicated"

    # Real builtin directory still resolves to builtin_shared.
    builtin_decision = planner.resolve_placement("shared_id", builtin_toml)
    assert builtin_decision.eligibility.install_channel == "builtin"
    assert builtin_decision.isolation_mode == "shared"
    assert builtin_decision.pool_id == BUILTIN_SHARED_POOL_ID


def test_policy_store_cold_start_unreadable_file_fails_closed_and_retries(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    policy_path = tmp_path / "policy.json"
    writer = TenantPolicyStore(path=policy_path)
    writer.set_shared_host_enabled(True)

    # Cold-start reader encounters an existing file that is temporarily unreadable.
    reader = TenantPolicyStore(path=policy_path)
    real_read = hss_mod.read_json_tolerating_replace
    should_fail = {"on": True}

    def _flaky_read(path):
        if should_fail["on"]:
            raise PermissionError("temporary lock")
        return real_read(path)

    monkeypatch.setattr(hss_mod, "read_json_tolerating_replace", _flaky_read)
    cold_snap = reader.snapshot()
    assert cold_snap.shared_host_enabled is False
    assert reader.host_state_store.corrupt_locked is True

    # Restore readability WITHOUT modifying the file (unchanged signature) to prove
    # the retryable read failure was NOT cached under file_sig.
    should_fail["on"] = False
    assert reader.snapshot().shared_host_enabled is True
    assert reader.host_state_store.corrupt_locked is False


def test_static_scan_unreadable_subdir_file_cap_and_lossy_plugin_id(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = TenantPolicyStore(path=tmp_path / "scan_policy.json")
    planner = TenantPlanner(policy_store=store)

    # 1. Directory enumeration OSError fails closed to dedicated with incomplete_static_scan.
    toml_unreadable = _make_plugin(tmp_path, "unreadable_dir", code="x = 1\n")

    def _boom_iter(_root: Path):
        raise PermissionError("unreadable subdir")
        yield  # pragma: no cover

    monkeypatch.setattr(planner_mod, "iter_plugin_python_files", _boom_iter)
    dec = planner.resolve_placement(
        "unreadable_dir",
        toml_unreadable,
        install_channel="builtin",
    )
    assert dec.isolation_mode == "dedicated"
    assert "incomplete_static_scan" in dec.eligibility.hard_blocked_reasons
    monkeypatch.undo()

    # 2. Invalid/unparseable files count toward _MAX_AST_FILES so the 201st is not parsed.
    toml_cap = _make_plugin(tmp_path, "many_broken", code="x = 1\n")
    cap_dir = toml_cap.parent
    for idx in range(205):
        (cap_dir / f"bad_{idx:03d}.py").write_text("def broken(:\n", encoding="utf-8")
    parse_calls = {"n": 0}
    real_parse = planner_mod.ast.parse

    def _counting_parse(*args, **kwargs):
        parse_calls["n"] += 1
        return real_parse(*args, **kwargs)

    monkeypatch.setattr(planner_mod.ast, "parse", _counting_parse)
    cap_dec = planner.resolve_placement(
        "many_broken",
        toml_cap,
        install_channel="builtin",
    )
    assert cap_dec.isolation_mode == "dedicated"
    assert "incomplete_static_scan" in cap_dec.eligibility.hard_blocked_reasons
    assert parse_calls["n"] <= planner_mod._MAX_AST_FILES
    monkeypatch.undo()

    # 3. Lossy plugin IDs (e.g. abc-, _alpha) stay dedicated so dedicated log naming stays intact.
    toml_lossy = _make_plugin(tmp_path, "abc-", code="x = 1\n")
    lossy_dec = planner.resolve_placement(
        "abc-",
        toml_lossy,
        install_channel="builtin",
    )
    assert lossy_dec.isolation_mode == "dedicated"
    assert "lossy_log_identifier" in lossy_dec.eligibility.hard_blocked_reasons


def test_policy_store_stat_oserror_refuses_write_and_fails_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    policy_path = tmp_path / "stat_err.json"
    writer = TenantPolicyStore(path=policy_path)
    writer.set_shared_host_enabled(False)

    reader = TenantPolicyStore(path=policy_path)
    real_stat = Path.stat
    target_str = str(reader.path)

    def _boom_stat(self: Path, *args, **kwargs):
        if str(self) == target_str:
            raise PermissionError("transient stat error")
        return real_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", _boom_stat)
    # Cold-start Path.stat PermissionError must fail closed (not treat as FileNotFoundError) AND refuse mutations!
    assert reader.snapshot().shared_host_enabled is False
    with pytest.raises(OSError):
        reader.set_shared_host_enabled(True)
    monkeypatch.undo()
    # Original persisted file must remain completely untouched.
    assert TenantPolicyStore(path=policy_path).snapshot().shared_host_enabled is False


def test_create_plugin_host_honors_effective_runtime_isolation_override(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """User runtime config can tighten auto->dedicated, never loosen manifest dedicated, and fails closed on error."""
    from plugin.server.application.plugins import lifecycle_service as lc_mod
    from plugin.core.host import PluginProcessHost

    toml_path = _make_plugin(tmp_path, "eff_demo")
    store = TenantPolicyStore(path=tmp_path / "eff_policy.json")
    planner = TenantPlanner(policy_store=store)

    # 1. Runtime override tightening auto -> dedicated forces PluginProcessHost.
    effective_override = {
        "plugin": {"id": "eff_demo", "version": "1.0.0", "entry": "plugins.eff_demo:Demo"},
        "plugin_runtime": {"isolation": "dedicated"},
    }
    monkeypatch.setattr(planner_mod, "resolve_effective_plugin_config_sync", lambda _pid, _p: effective_override)
    monkeypatch.setattr(planner_mod, "get_cached_capability_report_sync", lambda *a, **k: None)
    monkeypatch.setattr(planner_mod, "get_tenant_planner", lambda: planner)
    monkeypatch.setattr(lc_mod, "_resolve_bound_vendor_key_sync", lambda _pid, _p: None)
    monkeypatch.setattr(
        planner_mod,
        "_resolve_install_provenance",
        lambda _pid, _p: ("builtin", None),
    )

    host = lc_mod.create_plugin_host(
        plugin_id="eff_demo",
        entry_point="plugins.eff_demo:Demo",
        config_path=toml_path,
    )
    try:
        assert isinstance(host, PluginProcessHost)
    finally:
        host.transport.close()

    # 2. Manifest [plugin_runtime].isolation = "dedicated" CANNOT be weakened to "auto" by effective config!
    ded_toml = _make_plugin(
        tmp_path,
        "manifest_ded",
        extra_toml='\n[plugin_runtime]\nisolation = "dedicated"\n',
    )
    effective_auto = {
        "plugin": {"id": "manifest_ded", "version": "1.0.0", "entry": "plugins.manifest_ded:Demo"},
        "plugin_runtime": {"isolation": "auto"},
    }
    dec_ded = planner.resolve_placement(
        "manifest_ded",
        ded_toml,
        conf=effective_auto,
        install_channel="builtin",
    )
    assert dec_ded.isolation_mode == "dedicated"
    assert "manifest_dedicated" in dec_ded.eligibility.hard_blocked_reasons

    # 3. Effective config resolution failure fails closed to dedicated!
    monkeypatch.setattr(
        planner_mod,
        "resolve_effective_plugin_config_sync",
        lambda _pid, _p: (_ for _ in ()).throw(PermissionError("unreadable runtime config")),
    )
    host_err = lc_mod.create_plugin_host(
        plugin_id="eff_demo",
        entry_point="plugins.eff_demo:Demo",
        config_path=toml_path,
    )
    try:
        assert isinstance(host_err, PluginProcessHost)
    finally:
        host_err.transport.close()


def test_manifest_reread_failure_and_active_profile_read_failure_fail_closed_real_resolver(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Manifest re-read PermissionError and active profile read PermissionError both fail closed via real resolver."""
    from pathlib import Path as _Path

    from plugin.server.application.plugins import lifecycle_service as lc_mod
    from plugin.core.host import PluginProcessHost
    from plugin.core.shared_host import SharedPluginHost

    resolve_effective_plugin_config_sync = planner_mod.resolve_effective_plugin_config_sync

    store = TenantPolicyStore(path=tmp_path / "strict_profile_policy.json")
    planner = TenantPlanner(policy_store=store)

    # 1. Manifest says dedicated, effective config says auto, re-reading manifest raises PermissionError -> hard blocked!
    ded_toml = _make_plugin(
        tmp_path,
        "reread_ded",
        extra_toml='\n[plugin_runtime]\nisolation = "dedicated"\n',
    )
    orig_open = _Path.open

    def _deny_manifest_open(self: _Path, *args, **kwargs):
        if str(self) == str(ded_toml.resolve(strict=False)):
            raise PermissionError("transient manifest lock")
        return orig_open(self, *args, **kwargs)

    monkeypatch.setattr(_Path, "open", _deny_manifest_open)
    elig_reread = evaluate_shared_host_eligibility(
        "reread_ded",
        ded_toml,
        conf={
            "plugin": {"id": "reread_ded", "version": "1.0.0", "entry": "plugins.reread_ded:Demo"},
            "plugin_runtime": {"isolation": "auto"},
        },
        install_channel="builtin",
        policy_store=store,
    )
    monkeypatch.setattr(_Path, "open", orig_open)
    assert elig_reread.technically_eligible is False
    assert "manifest_unreadable" in elig_reread.hard_blocked_reasons

    # 2. Real config_resolver + config_profiles path: active profile sets dedicated, reading it raises PermissionError.
    prof_toml = _make_plugin(
        tmp_path,
        "prof_strict",
        extra_toml=(
            '\n[plugin_runtime]\nisolation = "auto"\n'
            '\n[plugin.config_profiles]\nactive = "isolated"\n'
            '\n[plugin.config_profiles.files]\nisolated = "isolated.toml"\n'
        ),
    )
    isolated_profile = prof_toml.parent / "isolated.toml"
    isolated_profile.write_text('[plugin_runtime]\nisolation = "dedicated"\n', encoding="utf-8")

    # Point plugin storage layout into tmp_path so real resolve_plugin_config_from_path stays isolated.
    monkeypatch.setenv("NEKO_DATA_DIR", str(tmp_path / "data_root"))

    # First verify readable profile tightens placement to dedicated.
    resolved_ok = resolve_effective_plugin_config_sync("prof_strict", prof_toml)
    assert isinstance(resolved_ok, dict)
    assert resolved_ok["plugin_runtime"]["isolation"] == "dedicated"

    # Now fail reads of isolated.toml with PermissionError -> real resolver MUST propagate error (not silently fall back!).
    def _deny_profile_open(self: _Path, *args, **kwargs):
        if self.name == "isolated.toml":
            raise PermissionError("profile locked")
        return orig_open(self, *args, **kwargs)

    monkeypatch.setattr(_Path, "open", _deny_profile_open)
    monkeypatch.setattr(planner_mod, "get_cached_capability_report_sync", lambda *a, **k: None)
    monkeypatch.setattr(planner_mod, "get_tenant_planner", lambda: planner)
    monkeypatch.setattr(lc_mod, "_resolve_bound_vendor_key_sync", lambda _pid, _p: None)
    monkeypatch.setattr(planner_mod, "_resolve_install_provenance", lambda _pid, _p: ("builtin", None))
    with pytest.raises(PermissionError):
        resolve_effective_plugin_config_sync("prof_strict", prof_toml)

    host_failed_profile = lc_mod.create_plugin_host(
        plugin_id="prof_strict",
        entry_point="plugins.prof_strict:Demo",
        config_path=prof_toml,
    )
    monkeypatch.setattr(_Path, "open", orig_open)
    try:
        assert isinstance(host_failed_profile, PluginProcessHost)
    finally:
        host_failed_profile.transport.close()

    # 3. Missing active profile file also fails closed in strict mode (never silently treats base config as complete).
    isolated_profile.unlink()
    with pytest.raises(FileNotFoundError):
        resolve_effective_plugin_config_sync("prof_strict", prof_toml)
    host_missing_profile = lc_mod.create_plugin_host(
        plugin_id="prof_strict",
        entry_point="plugins.prof_strict:Demo",
        config_path=prof_toml,
    )
    try:
        assert isinstance(host_missing_profile, PluginProcessHost)
    finally:
        host_missing_profile.transport.close()

    # 4. No active profile continues to succeed normally and resolves to SharedPluginHost!
    plain_toml = _make_plugin(tmp_path, "no_profile_ok")
    host_ok = lc_mod.create_plugin_host(
        plugin_id="no_profile_ok",
        entry_point="plugins.no_profile_ok:Demo",
        config_path=plain_toml,
    )
    try:
        assert isinstance(host_ok, SharedPluginHost)
    finally:
        host_ok.transport.close()

    # 5. Strict profile read propagates active profile path resolution failure (resolve_profile_path -> None)
    #    instead of silently falling back to base auto config!
    import plugin.server.infrastructure.config_profiles as cp_mod

    bad_path_toml = _make_plugin(
        tmp_path,
        "bad_prof_path",
        extra_toml=(
            '\n[plugin_runtime]\nisolation = "auto"\n'
            '\n[plugin.config_profiles]\nactive = "bad_link"\n'
            '\n[plugin.config_profiles.files]\nbad_link = "bad_link.toml"\n'
        ),
    )
    monkeypatch.setattr(cp_mod, "resolve_profile_path", lambda *a, **k: None)
    with pytest.raises(ValueError, match="could not be resolved"):
        resolve_effective_plugin_config_sync("bad_prof_path", bad_path_toml)
    host_bad_path = lc_mod.create_plugin_host(
        plugin_id="bad_prof_path",
        entry_point="plugins.bad_prof_path:Demo",
        config_path=bad_path_toml,
    )
    try:
        assert isinstance(host_bad_path, PluginProcessHost)
    finally:
        host_bad_path.transport.close()
    monkeypatch.undo()

    # 6. Strict registry read uses [config_profiles]/[config_profiles.files], verifies state-dir
    #    precedence before deletion, propagates FileNotFoundError even across strict retries when a
    #    discovered state-dir profiles.toml disappears (never falling back to install-dir), and still
    #    falls back to install-dir when state-dir profiles.toml was absent from the first lookup.
    state_dir = tmp_path / "state_prof_dir"
    state_dir.mkdir()
    install_dir = tmp_path / "install_prof_dir"
    install_dir.mkdir()
    install_manifest = install_dir / "plugin.toml"
    install_manifest.write_text(
        '[plugin]\nid = "prof_vanish"\nname = "Prof Vanish"\nversion = "1.0.0"\n'
        'entry = "plugins.prof_vanish:Demo"\nisolation = "auto"\n',
        encoding="utf-8",
    )
    (state_dir / "isolated.toml").write_text('[plugin_runtime]\nisolation = "dedicated"\n', encoding="utf-8")
    (install_dir / "base.toml").write_text('[plugin_runtime]\nisolation = "auto"\n', encoding="utf-8")
    state_profiles = state_dir / "profiles.toml"
    state_profiles.write_text(
        '[config_profiles]\nactive = "isolated"\n\n[config_profiles.files]\nisolated = "isolated.toml"\n',
        encoding="utf-8",
    )
    (install_dir / "profiles.toml").write_text(
        '[config_profiles]\nactive = "base"\n\n[config_profiles.files]\nbase = "base.toml"\n',
        encoding="utf-8",
    )

    # Verify state-dir registry takes precedence before injecting disappearance.
    cfg_before, base_before, _path_before, _exists_before = cp_mod._resolve_profiles_source(
        plugin_id="prof_vanish",
        config_path=install_manifest,
        base_config={},
        state_config_dir=state_dir,
        strict_profile_read=True,
    )
    assert base_before == state_dir
    assert cfg_before is not None and cfg_before.get("active") == "isolated"

    # Simulate disappearance right after initial existence check discovers state_profiles.
    real_load_from_dir = cp_mod._load_profiles_cfg_from_dir

    def _unlink_then_load(
        plugin_id: str,
        base_dir: _Path,
        *,
        strict: bool = False,
        require_exists: bool = False,
    ):
        if base_dir == state_dir and state_profiles.exists():
            state_profiles.unlink()
        return real_load_from_dir(
            plugin_id,
            base_dir,
            strict=strict,
            require_exists=require_exists,
        )

    monkeypatch.setattr(cp_mod, "_load_profiles_cfg_from_dir", _unlink_then_load)
    with pytest.raises(FileNotFoundError):
        cp_mod._resolve_profiles_source(
            plugin_id="prof_vanish",
            config_path=install_manifest,
            base_config={},
            state_config_dir=state_dir,
            strict_profile_read=True,
        )

    # Recreate state_profiles and verify resolve_effective_plugin_config_sync's retry pins the
    # discovered state_dir instead of silently falling back to install_dir/profiles.toml!
    state_profiles.write_text(
        '[config_profiles]\nactive = "isolated"\n\n[config_profiles.files]\nisolated = "isolated.toml"\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "plugin.server.infrastructure.config_resolver.ensure_plugin_runtime_config",
        lambda pid, *, manifest_path: state_dir / "plugin.toml",
    )
    (state_dir / "plugin.toml").write_text("", encoding="utf-8")
    with pytest.raises(FileNotFoundError):
        resolve_effective_plugin_config_sync("prof_vanish", install_manifest)

    # Also verify transient PermissionError on first open followed by disappearance on retry still
    # pins state_dir instead of falling back to install_dir/profiles.toml!
    state_profiles.write_text(
        '[config_profiles]\nactive = "isolated"\n\n[config_profiles.files]\nisolated = "isolated.toml"\n',
        encoding="utf-8",
    )
    perm_calls = [0]

    def _perm_then_unlink(
        plugin_id: str,
        base_dir: _Path,
        *,
        strict: bool = False,
        require_exists: bool = False,
    ):
        if base_dir == state_dir and perm_calls[0] == 0:
            perm_calls[0] += 1
            if state_profiles.exists():
                state_profiles.unlink()
            raise PermissionError("transient lock on state profiles.toml")
        return real_load_from_dir(
            plugin_id,
            base_dir,
            strict=strict,
            require_exists=require_exists,
        )

    monkeypatch.setattr(cp_mod, "_load_profiles_cfg_from_dir", _perm_then_unlink)
    with pytest.raises(FileNotFoundError):
        resolve_effective_plugin_config_sync("prof_vanish", install_manifest)

    # Also verify pinned-dir retry rejects invalid/non-table config_profiles instead of returning auto!
    state_profiles.write_text('config_profiles = "invalid"\n', encoding="utf-8")
    monkeypatch.setattr(cp_mod, "_load_profiles_cfg_from_dir", real_load_from_dir)
    with pytest.raises(ValueError, match="config_profiles"):
        cp_mod._resolve_profiles_source(
            plugin_id="prof_vanish",
            config_path=install_manifest,
            base_config={},
            state_config_dir=state_dir,
            strict_profile_read=True,
            required_profiles_dir=state_dir,
        )
    # Valid [config_profiles] table with no active profile still resolves cleanly to base config.
    state_profiles.write_text("[config_profiles]\n", encoding="utf-8")
    cfg_empty_active, base_ea, _p_ea, _e_ea = cp_mod._resolve_profiles_source(
        plugin_id="prof_vanish",
        config_path=install_manifest,
        base_config={},
        state_config_dir=state_dir,
        strict_profile_read=True,
        required_profiles_dir=state_dir,
    )
    assert base_ea == state_dir and cfg_empty_active == {}
    state_profiles.unlink()
    monkeypatch.undo()

    # Control: when state-dir profiles.toml is absent from the start, install-dir registry is selected.
    assert not state_profiles.exists()
    cfg_ctrl, base_ctrl, _path_ctrl, _exists_ctrl = cp_mod._resolve_profiles_source(
        plugin_id="prof_vanish",
        config_path=install_manifest,
        base_config={},
        state_config_dir=state_dir,
        strict_profile_read=True,
    )
    assert base_ctrl == install_dir
    assert cfg_ctrl is not None and cfg_ctrl.get("active") == "base"

    # 7. Pool generation / instance id: deleting and recreating a same-named custom pool invalidates
    #    stale placements BOTH before start() AND when recreated between start()'s initial check and
    #    atomic admission under TenantPolicyStore._lock (zero slot occupied, zero LOAD_PLUGIN sent)!
    import asyncio
    from plugin.core.shared_host import PoolUnavailableError, SharedHostManager, SharedPluginHost

    gen_store = TenantPolicyStore(path=tmp_path / "gen_policy.json")
    gen_old = gen_store.create_pool(pool_id="recreated_pool", max_plugins=4)
    gen_store.set_assignment("manual_plug", target_mode="shared", pool_id="recreated_pool")
    gen_mgr = SharedHostManager(policy_store=gen_store)
    gen_toml = _make_plugin(tmp_path, "manual_plug")
    gen_planner = TenantPlanner(policy_store=gen_store)
    dec_old = gen_planner.resolve_placement(
        "manual_plug",
        gen_toml,
        install_channel="manual",
    )
    assert dec_old.isolation_mode == "shared"
    assert dec_old.pool_id == "recreated_pool"
    assert dec_old.pool_instance_id == gen_old.pool_instance_id and dec_old.pool_instance_id

    # 7a. Recreate pool AFTER start()'s initial get_pool() check passes and BEFORE _admit_tenant_locked!
    recreated_in_flight = [False]
    load_plugin_sent: list[str] = []
    stale_mid = SharedPluginHost(
        "manual_plug",
        "plugins.manual_plug:Demo",
        gen_toml,
        pool_id="recreated_pool",
        pool_instance_id=dec_old.pool_instance_id,
        pool_manager=gen_mgr,
    )
    pool_mid = gen_mgr.get_or_create_pool("recreated_pool")

    def _recreate_mid_start():
        if not recreated_in_flight[0]:
            recreated_in_flight[0] = True
            gen_store.delete_pool("recreated_pool")
            gen_new_mid = gen_store.create_pool(pool_id="recreated_pool", max_plugins=4)
            assert gen_new_mid.pool_instance_id != gen_old.pool_instance_id
        return ({"plugin_runtime": {}}, 1, "fp-mid")

    monkeypatch.setattr(stale_mid, "_prepare_startup_config_snapshot", _recreate_mid_start)
    monkeypatch.setattr(
        pool_mid,
        "_send_control_request",
        lambda cmd, *a, **k: load_plugin_sent.append(cmd),
    )
    try:
        with pytest.raises(PoolUnavailableError) as gen_mid_exc:
            asyncio.run(stale_mid.start(startup_timeout=2.0))
        assert gen_mid_exc.value.unavailable_reason == "pool_generation_changed"
        assert recreated_in_flight[0] is True
        assert pool_mid.member_plugin_ids() == []
        assert load_plugin_sent == []
    finally:
        stale_mid.transport.close()

    # 7b. Stale placement also fails fast at start()'s pre-check when already recreated beforehand.
    stale_host = SharedPluginHost(
        "manual_plug",
        "plugins.manual_plug:Demo",
        gen_toml,
        pool_id="recreated_pool",
        pool_instance_id=dec_old.pool_instance_id,
        pool_manager=gen_mgr,
    )
    try:
        with pytest.raises(PoolUnavailableError) as gen_exc:
            asyncio.run(stale_host.start(startup_timeout=2.0))
        assert gen_exc.value.unavailable_reason == "pool_generation_changed"
    finally:
        stale_host.transport.close()


def test_unaliased_dotted_import_preserves_top_level_binding_for_global_mutation_scan(
    tmp_path: Path,
) -> None:
    """`import os.path` binds `os` (not `os.path`), so `os.environ[...]=` must still be caught."""
    dotted_toml = _make_plugin(
        tmp_path,
        "dotted_env_mut",
        code=(
            "import os.path\n"
            "import importlib.util\n"
            "def f(name):\n"
            "    os.environ['MUT'] = '1'\n"
            "    return importlib.import_module(name)\n"
        ),
    )
    store = TenantPolicyStore(path=tmp_path / "dotted_policy.json")
    elig = evaluate_shared_host_eligibility(
        "dotted_env_mut",
        dotted_toml,
        install_channel="builtin",
        policy_store=store,
    )
    assert elig.technically_eligible is False
    assert "global_state_mutation" in elig.hard_blocked_reasons
    assert "dynamic_blind_spot" in elig.hard_blocked_reasons

    # Explicit alias `import os.path as p` still maps `p` to `os.path` (not `os`).
    aliased_toml = _make_plugin(
        tmp_path,
        "aliased_path_ok",
        code=(
            "import os.path as p\n"
            "def f():\n"
            "    return p.join('a', 'b')\n"
        ),
    )
    elig_ok = evaluate_shared_host_eligibility(
        "aliased_path_ok",
        aliased_toml,
        install_channel="builtin",
        policy_store=store,
    )
    assert elig_ok.technically_eligible is True


def test_plugin_section_isolation_dedicated_is_schema_validated_and_unified_with_shared_host(
    tmp_path: Path,
) -> None:
    """[plugin].isolation = 'dedicated' is validated by schema and enforced identically by planner and SharedPluginHost."""
    from pydantic import ValidationError

    from plugin.config.schema import (
        PluginSectionSchema,
        extract_isolation_preference,
        validate_plugin_config,
    )
    from plugin.core.shared_host import _startup_snapshot_requires_dedicated

    # Schema validates [plugin].isolation (auto/shared/dedicated) and rejects invalid values.
    sec = PluginSectionSchema(
        id="iso_plug",
        name="Iso Plug",
        entry="plugins.iso_plug:Demo",
        isolation="DEDICATED",
    )
    assert sec.isolation == "dedicated"
    with pytest.raises(ValidationError):
        PluginSectionSchema(
            id="iso_plug",
            name="Iso Plug",
            entry="plugins.iso_plug:Demo",
            isolation="bogus",
        )

    # Dedicated in [plugin] takes precedence even when [plugin_runtime].isolation is 'shared' or 'auto'.
    cfg_conflict = {
        "plugin": {
            "id": "iso_plug",
            "name": "Iso Plug",
            "version": "1.0.0",
            "entry": "plugins.iso_plug:Demo",
            "isolation": "dedicated",
        },
        "plugin_runtime": {"isolation": "shared"},
    }
    validated = validate_plugin_config(cfg_conflict)
    assert validated.plugin.isolation == "dedicated"
    assert extract_isolation_preference(cfg_conflict) == "dedicated"
    assert _startup_snapshot_requires_dedicated(cfg_conflict) is True

    # Planner treats [plugin].isolation = 'dedicated' as a hard dedicated requirement even with
    # [plugin_runtime].isolation = 'shared', matching SharedPluginHost.start()'s startup check.
    pdir = tmp_path / "plugin_sec_ded"
    pdir.mkdir(parents=True, exist_ok=True)
    toml_path = pdir / "plugin.toml"
    toml_path.write_text(
        '[plugin]\nid = "plugin_sec_ded"\nname = "Plugin Sec Ded"\nversion = "1.0.0"\n'
        'entry = "plugins.plugin_sec_ded:Demo"\nisolation = "dedicated"\n\n'
        '[plugin_runtime]\nisolation = "shared"\n',
        encoding="utf-8",
    )
    (pdir / "__init__.py").write_text("class Demo:\n    pass\n", encoding="utf-8")

    store = TenantPolicyStore(path=tmp_path / "iso_unified_policy.json")
    planner = TenantPlanner(policy_store=store)
    elig = evaluate_shared_host_eligibility(
        "plugin_sec_ded",
        toml_path,
        install_channel="builtin",
        policy_store=store,
    )
    assert elig.technically_eligible is False
    assert "manifest_dedicated" in elig.hard_blocked_reasons
    dec = planner.resolve_placement(
        "plugin_sec_ded",
        toml_path,
        install_channel="builtin",
    )
    assert dec.isolation_mode == "dedicated"


@pytest.mark.asyncio
async def test_host_state_consolidation_schema_guard_uninstall_cleanup_and_fault_split(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify #4510 HostStateStore consolidation, schema_version>1 fail-closed, cloudsave fence,
    atomic uninstall cleanup, and regenerable <STATE_ROOT>/runtime_fault_events.json split."""
    import json

    from plugin.server.application.plugins.code_catalog import PluginCodeCatalog
    from plugin.server.application.plugins.installation_transactions import (
        PluginInstallationTransaction,
    )
    from utils.plugin_host_state import (
        HOST_STATE_FILENAME,
        make_empty_host_state,
        make_install_key,
    )

    data_root = tmp_path / "data_root"
    state_root = data_root / "state"
    exec_root = tmp_path / "exec_root"
    state_root.mkdir(parents=True, exist_ok=True)
    exec_root.mkdir(parents=True, exist_ok=True)

    host_state_file = data_root / HOST_STATE_FILENAME
    fault_file = state_root / tp_mod.FAULT_EVENTS_FILENAME
    host_store = hss_mod.HostStateStore(path=host_state_file)
    policy_store = TenantPolicyStore(host_state_store=host_store, fault_events_path=fault_file)

    # 1. Control-plane mutations write into plugin_host_state.json["runtime_policy"] (NOT config/).
    policy_store.create_pool(pool_id="custom_hs", max_plugins=6)
    policy_store.set_assignment(
        "demo_uninstall",
        target_mode="shared",
        pool_id="custom_hs",
        lock_assignment=True,
    )
    policy_store.record_demotion(
        "demo_uninstall",
        plugin_version="1.0.0",
        reason_code="crash_suspect",
        pool_id="custom_hs",
    )
    policy_store.set_market_reputation(
        "demo_uninstall",
        reputation_score=0.4,
    )
    assert host_state_file.is_file()
    assert not (data_root / "config").exists()
    raw_host_doc = json.loads(host_state_file.read_text(encoding="utf-8"))
    assert "runtime_policy" in raw_host_doc
    assert "fault_events" not in raw_host_doc["runtime_policy"]
    assert "demo_uninstall" in raw_host_doc["runtime_policy"]["user_overrides"]
    assert "demo_uninstall" in raw_host_doc["runtime_policy"]["watchdog_demotions"]
    assert "demo_uninstall" in raw_host_doc["runtime_policy"]["market_reputations"]

    # 2. High-frequency fault_events write ONLY to <STATE_ROOT>/runtime_fault_events.json and
    #    corrupt fault telemetry is silently discarded & rebuilt without affecting control-plane state.
    ev = policy_store.record_fault_event(
        plugin_id="demo_uninstall",
        plugin_version="1.0.0",
        event_code="crash_suspect",
        metrics_summary={"exitcode": 1},
    )
    assert ev is not None
    assert fault_file.is_file()
    raw_host_doc2 = json.loads(host_state_file.read_text(encoding="utf-8"))
    assert "fault_events" not in raw_host_doc2["runtime_policy"]
    fault_file.write_text("{not-valid-json", encoding="utf-8")
    assert policy_store.list_fault_events() == []
    assert policy_store.get_pool("custom_hs") is not None
    ev2 = policy_store.record_fault_event(
        plugin_id="demo_uninstall",
        plugin_version="1.0.0",
        event_code="unclean_stop_threads",
        metrics_summary={"lingering_thread_count": 1},
    )
    assert ev2 is not None
    assert len(policy_store.list_fault_events()) == 1

    # 3. PluginInstallationTransaction.uninstall() atomically clears runtime_policy entries so
    #    reinstalling the same plugin_id does NOT resurrect stale locks/demotions/reputations.
    gen_dir = exec_root / ".g" / "abcd1234" / "demo_uninstall"
    gen_dir.mkdir(parents=True, exist_ok=True)
    toml_path = gen_dir / "plugin.toml"
    toml_path.write_text(
        '[plugin]\nid = "demo_uninstall"\nname = "Demo"\nversion = "1.0.0"\nentry = "a:B"\n',
        encoding="utf-8",
    )
    (gen_dir / "__init__.py").write_text("class B: pass\n", encoding="utf-8")

    def _register_install(draft: dict) -> None:
        inst_key = make_install_key("user", ".g/abcd1234/demo_uninstall")
        draft["installs"][inst_key] = {
            "root_id": "user",
            "rel_code_path": ".g/abcd1234/demo_uninstall",
            "plugin_id": "demo_uninstall",
            "channel": "market",
            "reason": "user_requested",
            "removed": False,
            "installed_at": "2026-12-10T00:00:00Z",
            "updated_at": "2026-12-10T00:00:00Z",
            "last_seen_at": "2026-12-10T00:00:00Z",
        }

    host_store.mutate(_register_install)
    catalog = PluginCodeCatalog(
        user_exec_root=exec_root,
        builtin_root=tmp_path / "builtin_empty",
        host_state_store=host_store,
    )
    tx = PluginInstallationTransaction(
        host_state_store=host_store,
        catalog=catalog,
        stop_plugin=lambda _pid: _async_noop(),
        start_plugin=lambda _pid: _async_noop(),
        is_running=lambda _pid: _async_false(),
        refresh_registry=None,
        forget_consent=lambda _pid: None,
        forget_capability_analysis=lambda _pid: None,
        check_root_separation=False,
    )
    monkeypatch.setenv("NEKO_PLUGIN_OPERATION_LOCK_PATH", str(tmp_path / ".op.lock"))
    uninstall_res = await tx.uninstall(
        "demo_uninstall",
        plugin_dir=gen_dir,
        config_path=toml_path,
        verify_ownership=True,
    )
    assert uninstall_res.plugin_id == "demo_uninstall"
    snap_after = policy_store.snapshot()
    assert "demo_uninstall" not in snap_after.user_overrides
    assert "demo_uninstall" not in snap_after.watchdog_demotions
    assert "demo_uninstall" not in snap_after.market_reputations
    # Custom pool itself remains intact.
    assert "custom_hs" in snap_after.pools

    # 4. schema_version > 1 inside runtime_policy triggers HostStateStore corrupt_locked fail-closed
    #    and refuses any write without overwriting the future-version file!
    future_file = tmp_path / "future_host_state.json"
    future_doc = make_empty_host_state()
    future_doc["runtime_policy"] = {
        "schema_version": 99,
        "shared_host_enabled": True,
        "pools": {},
        "user_overrides": {},
        "watchdog_demotions": {},
        "market_reputations": {},
    }
    future_text = json.dumps(future_doc, indent=2)
    future_file.write_text(future_text, encoding="utf-8")
    future_store = TenantPolicyStore(path=future_file)
    assert future_store.snapshot().shared_host_enabled is False
    assert future_store.host_state_store.corrupt_locked is True
    with pytest.raises(ServerDomainError) as fut_exc:
        future_store.set_shared_host_enabled(True)
    assert fut_exc.value.code == hss_mod.HOST_STATE_UNSUPPORTED_VERSION
    assert future_file.read_text(encoding="utf-8") == future_text

    # 5. assert_cloudsave_writable fence on HostStateStore blocks policy writes when read-only.
    fence_file = tmp_path / "fence_host_state.json"

    class _ReadOnlyCloudSaveManager:
        def assert_json_config_writable(self, target_name: str) -> None:
            raise PermissionError(f"cloudsave read-only fence: {target_name}")

    fenced_host_store = hss_mod.HostStateStore(
        path=fence_file,
        config_manager=_ReadOnlyCloudSaveManager(),
    )
    fenced_policy_store = TenantPolicyStore(host_state_store=fenced_host_store)
    with pytest.raises(PermissionError, match="cloudsave read-only fence"):
        fenced_policy_store.set_shared_host_enabled(False)


async def _async_noop() -> None:
    return None


async def _async_false() -> bool:
    return False


def _iter_imported_module_targets(
    source: str,
    *,
    current_module: str,
    filename: str = "<string>",
) -> set[str]:
    """Return every dotted module/symbol target referenced by Import/ImportFrom statements."""
    import ast

    tree = ast.parse(source, filename=filename)
    package_parts = current_module.split(".")[:-1]
    targets: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                targets.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            level = getattr(node, "level", 0) or 0
            mod = node.module or ""
            if level > 0:
                if level == 1:
                    base_parts = list(package_parts)
                elif level - 1 <= len(package_parts):
                    base_parts = list(package_parts[: -(level - 1)])
                else:
                    base_parts = []
                if mod:
                    base_parts.extend(mod.split("."))
                base_mod = ".".join(p for p in base_parts if p)
            else:
                base_mod = mod
            if base_mod:
                targets.add(base_mod)
            for alias in node.names:
                if alias.name == "*":
                    continue
                full = f"{base_mod}.{alias.name}" if base_mod else alias.name
                targets.add(full)
    return targets


def _matches_forbidden_prefix(targets: set[str], prefix: str) -> list[str]:
    return sorted(t for t in targets if t == prefix or t.startswith(prefix + "."))


def test_plugin_core_layering_and_slim_tenant_kernel_imports() -> None:
    """AST guard: plugin/core/ shared-host modules never import plugin.server.*, and
    tenant_kernel.py preserves #4700 slim child imports."""
    # Self-test the shared import resolver on tricky ImportFrom & relative forms.
    assert _matches_forbidden_prefix(
        _iter_imported_module_targets("from plugin import server\n", current_module="plugin.core.shared_host"),
        "plugin.server",
    ) == ["plugin.server"]
    assert _matches_forbidden_prefix(
        _iter_imported_module_targets("from .. import server\n", current_module="plugin.core.shared_host"),
        "plugin.server",
    ) == ["plugin.server"]
    assert _matches_forbidden_prefix(
        _iter_imported_module_targets("from plugin.core import host\n", current_module="plugin.core.tenant_kernel"),
        "plugin.core.host",
    ) == ["plugin.core.host"]
    assert _matches_forbidden_prefix(
        _iter_imported_module_targets("from . import host\n", current_module="plugin.core.tenant_kernel"),
        "plugin.core.host",
    ) == ["plugin.core.host"]
    assert _matches_forbidden_prefix(
        _iter_imported_module_targets("from plugin.core import rpc\n", current_module="plugin.core.tenant_kernel"),
        "plugin.core.host",
    ) == []

    repo_root = Path(__file__).resolve().parents[4]
    no_server_files = (
        (repo_root / "plugin" / "core" / "shared_host.py", "plugin.core.shared_host"),
        (repo_root / "plugin" / "core" / "shared_worker.py", "plugin.core.shared_worker"),
        (repo_root / "plugin" / "core" / "tenant_policy_types.py", "plugin.core.tenant_policy_types"),
        (repo_root / "plugin" / "core" / "tenant_kernel.py", "plugin.core.tenant_kernel"),
    )
    for file_path, mod_name in no_server_files:
        targets = _iter_imported_module_targets(
            file_path.read_text(encoding="utf-8"),
            current_module=mod_name,
            filename=str(file_path),
        )
        bad_server = _matches_forbidden_prefix(targets, "plugin.server")
        assert not bad_server, f"{file_path.name} must not import {bad_server}"

    # Infrastructure must never reverse-import plugin.server.application.
    policy_path = repo_root / "plugin" / "server" / "infrastructure" / "tenant_policy.py"
    policy_targets = _iter_imported_module_targets(
        policy_path.read_text(encoding="utf-8"),
        current_module="plugin.server.infrastructure.tenant_policy",
        filename=str(policy_path),
    )
    bad_app = _matches_forbidden_prefix(policy_targets, "plugin.server.application")
    assert not bad_app, f"tenant_policy.py must not reverse-import {bad_app}"

    kernel_path = repo_root / "plugin" / "core" / "tenant_kernel.py"
    kernel_targets = _iter_imported_module_targets(
        kernel_path.read_text(encoding="utf-8"),
        current_module="plugin.core.tenant_kernel",
        filename=str(kernel_path),
    )
    forbidden_child_imports = (
        "plugin.settings",
        "plugin.core.host",
        "plugin.core.communication",
        "utils.config_manager",
    )
    for bad in forbidden_child_imports:
        hits = _matches_forbidden_prefix(kernel_targets, bad)
        assert not hits, f"tenant_kernel.py must keep slim child imports; found {hits}"


def test_1b_static_scanner_covers_tests_dir_hidden_native_ext_and_local_alias_shadowing(
    tmp_path: Path,
) -> None:
    """1B scan must inspect tests/ & .hidden/ subdirs and resist local alias shadowing."""
    store = TenantPolicyStore(path=tmp_path / "scan_hardening.json")

    # 1. tests/ and test/ subpackages are NOT skipped (runtime imports from .tests are legal).
    in_tests = _make_plugin(tmp_path, "in_tests_pkg", code="from .tests import helper\n")
    tests_dir = in_tests.parent / "tests"
    tests_dir.mkdir()
    (tests_dir / "helper.py").write_text("import ctypes\n", encoding="utf-8")
    elig_tests = evaluate_shared_host_eligibility(
        "in_tests_pkg", in_tests, install_channel="builtin", policy_store=store
    )
    assert elig_tests.technically_eligible is False
    assert "native_loader" in elig_tests.hard_blocked_reasons

    # 2. Hidden subdirectories containing native extensions (.hidden/*.pyd / .secret/*.so) are caught.
    hidden_ext = _make_plugin(tmp_path, "hidden_native_pkg", code="class Demo: pass\n")
    hidden_dir = hidden_ext.parent / ".hidden_bin"
    hidden_dir.mkdir()
    (hidden_dir / "accel.pyd").write_bytes(b"MZ")
    elig_hidden = evaluate_shared_host_eligibility(
        "hidden_native_pkg", hidden_ext, install_channel="builtin", policy_store=store
    )
    assert elig_hidden.technically_eligible is False
    assert "native_extension" in elig_hidden.hard_blocked_reasons

    # 3. Local alias `from .helper import foo as os` or `from pkg import foo as os`
    #    MUST NOT mask top-level `import os; os.environ[...] = ...` or `os.chdir(...)`!
    shadowed_os = _make_plugin(
        tmp_path,
        "shadowed_os_pkg",
        code=(
            "import os\n"
            "def mutate():\n"
            "    os.environ['POISON'] = '1'\n"
            "def decoy_rel():\n"
            "    from .helper import foo as os\n"
            "    return os\n"
            "def decoy_abs():\n"
            "    from safe_pkg import helper as os\n"
            "    return os\n"
        ),
    )
    elig_shadow_os = evaluate_shared_host_eligibility(
        "shadowed_os_pkg", shadowed_os, install_channel="builtin", policy_store=store
    )
    assert elig_shadow_os.technically_eligible is False
    assert "global_state_mutation" in elig_shadow_os.hard_blocked_reasons

    # 4. Local alias shadowing bare `exec` MUST NOT mask top-level `exec(...)`.
    shadowed_exec = _make_plugin(
        tmp_path,
        "shadowed_exec_pkg",
        code=(
            "def run(code):\n"
            "    return exec(code)\n"
            "def decoy():\n"
            "    from safe_pkg import harmless as exec\n"
            "    return exec\n"
        ),
    )
    elig_shadow_exec = evaluate_shared_host_eligibility(
        "shadowed_exec_pkg", shadowed_exec, install_channel="builtin", policy_store=store
    )
    assert elig_shadow_exec.technically_eligible is False
    assert "dynamic_blind_spot" in elig_shadow_exec.hard_blocked_reasons


@pytest.mark.asyncio
async def test_coderabbit_round8_host_state_policy_and_scanner_hardening(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cover CodeRabbit Review 6281972725 fixes in host_state, tenant_policy, and tenant_planner."""
    import json
    import os

    from plugin.server.application.plugins.installation_transactions.transaction import (
        PluginInstallationTransaction,
    )
    from plugin.server.application.runtime import tenant_planner as tp_mod
    from plugin.server.infrastructure import host_state_store as hss_mod
    from utils.plugin_host_state import (
        InvalidHostStateSchemaError,
        load_host_state_readonly,
        make_empty_host_state,
        make_install_key,
        validate_host_state_document,
    )

    # 1. Missing schema_version inside an existing runtime_policy section is rejected,
    #    while legacy docs omitting runtime_policy altogether remain valid.
    legacy_doc = make_empty_host_state(exec_root_scope="default")
    assert validate_host_state_document(legacy_doc)["schema_version"] == 1
    no_ver_doc = make_empty_host_state(exec_root_scope="default")
    no_ver_doc["runtime_policy"] = {"shared_host_enabled": True}
    with pytest.raises(InvalidHostStateSchemaError, match="schema_version is required"):
        validate_host_state_document(no_ver_doc)

    # 2. Oversized int in min_market_reputation_score (10**309) fails validation cleanly
    #    without OverflowError in both read-only lookup and HostStateStore loading.
    huge_score_file = tmp_path / "huge_score_state.json"
    huge_doc = make_empty_host_state(exec_root_scope="default")
    huge_doc["runtime_policy"] = {
        "schema_version": 1,
        "min_market_reputation_score": 10**309,
    }
    huge_score_file.write_text(json.dumps(huge_doc), encoding="utf-8")
    ro = load_host_state_readonly(huge_score_file)
    assert ro.status == "corrupt_or_unsupported"
    huge_store = hss_mod.HostStateStore(path=huge_score_file)
    huge_store.refresh_if_changed()
    assert huge_store.corrupt_locked is True

    # Valid boundary scores (0 and 100) still pass.
    for boundary in (0, 100, 0.0, 100.0):
        ok_doc = make_empty_host_state(exec_root_scope="default")
        ok_doc["runtime_policy"] = {
            "schema_version": 1,
            "min_market_reputation_score": boundary,
        }
        validate_host_state_document(ok_doc)

    # 3. NEKO_PLUGIN_RUNTIME_POLICY_PATH is resolved uniformly by HostStateStore,
    #    TenantPolicyStore, PluginCodeCatalog, and PluginInstallationTransaction.uninstall().
    from plugin.server.application.plugins.code_catalog import PluginCodeCatalog

    override_state_file = tmp_path / "shared_override_policy_state.json"
    monkeypatch.delenv("NEKO_PLUGIN_HOST_STATE_PATH", raising=False)
    monkeypatch.delenv("NEKO_PLUGIN_INSTALL_LOCK_PATH", raising=False)
    monkeypatch.setenv("NEKO_PLUGIN_RUNTIME_POLICY_PATH", str(override_state_file))
    monkeypatch.setenv("NEKO_PLUGIN_OPERATION_LOCK_PATH", str(tmp_path / ".env_op.lock"))
    shared_hs = hss_mod.get_host_state_store()
    shared_hs.reset_cache()
    try:
        assert shared_hs.path == override_state_file.resolve()
        env_policy_store = TenantPolicyStore()
        assert env_policy_store.path == override_state_file.resolve()
        env_policy_store.set_assignment("env_uninst", target_mode="dedicated", lock_assignment=True)
        env_policy_store.record_demotion(
            "env_uninst",
            plugin_version="1.0.0",
            reason_code="unclean_stop_threads",
            pool_id="builtin_shared",
        )
        env_policy_store.set_market_reputation("env_uninst", version="1.0.0", reputation_score=88.0)

        user_root = tmp_path / "env_user_plugins"
        gen_dir = user_root / ".g" / "1234abcd" / "env_uninst"
        gen_dir.mkdir(parents=True)
        env_toml = gen_dir / "plugin.toml"
        env_toml.write_text(
            '[plugin]\nid = "env_uninst"\nversion = "1.0.0"\nentry = "main:Demo"\n',
            encoding="utf-8",
        )
        (gen_dir / "__init__.py").write_text("class Demo: pass\n", encoding="utf-8")

        def _seed_env_install(draft: dict) -> None:
            draft["installs"][make_install_key("user", ".g/1234abcd/env_uninst")] = {
                "root_id": "user",
                "rel_code_path": ".g/1234abcd/env_uninst",
                "plugin_id": "env_uninst",
                "channel": "market",
                "reason": "user_requested",
                "removed": False,
                "installed_at": "2026-12-10T00:00:00Z",
                "updated_at": "2026-12-10T00:00:00Z",
                "last_seen_at": "2026-12-10T00:00:00Z",
            }

        shared_hs.mutate(_seed_env_install)

        env_builtin = tmp_path / "env_builtin"
        env_builtin.mkdir(exist_ok=True)
        catalog = PluginCodeCatalog(
            user_exec_root=user_root,
            builtin_root=env_builtin,
        )
        tx = PluginInstallationTransaction(
            catalog=catalog,
            stop_plugin=lambda _pid: _async_noop(),
            start_plugin=lambda _pid: _async_noop(),
            is_running=lambda _pid: _async_false(),
            refresh_registry=None,
            forget_consent=lambda _pid: None,
            forget_capability_analysis=lambda _pid: None,
            check_root_separation=False,
        )
        await tx.uninstall(
            "env_uninst",
            plugin_dir=gen_dir,
            config_path=env_toml,
            verify_ownership=True,
        )
        snap_after_uninst = env_policy_store.policy_snapshot()
        assert "env_uninst" not in snap_after_uninst.user_overrides
        assert "env_uninst" not in snap_after_uninst.watchdog_demotions
        assert "env_uninst" not in snap_after_uninst.market_reputations
    finally:
        monkeypatch.delenv("NEKO_PLUGIN_RUNTIME_POLICY_PATH", raising=False)
        shared_hs.reset_cache()

    # 4. get_active_demotion is read-only on version mismatch: v2 ignores v1's demotion,
    #    but rolling back to v1 still enforces v1's demotion!
    dem_store = TenantPolicyStore(path=tmp_path / "demotion_ro.json")
    dem_store.record_demotion(
        "rollback_plug",
        plugin_version="1.0.0",
        reason_code="event_loop_blocking_demotion",
        pool_id="market_shared",
    )
    assert dem_store.get_active_demotion("rollback_plug", current_version="2.0.0") is None
    rec_v1 = dem_store.get_active_demotion("rollback_plug", current_version="1.0.0")
    assert rec_v1 is not None
    assert rec_v1.plugin_version == "1.0.0"

    # 5. Placement queries use policy_snapshot() and do NOT touch runtime_fault_events.json.
    perf_store = TenantPolicyStore(path=tmp_path / "perf_policy.json")
    perf_store.record_fault_event(
        plugin_id="perf_plug",
        plugin_version="1.0.0",
        event_code="unclean_stop_threads",
    )
    fault_reads: list[int] = []
    orig_read_faults = perf_store._read_fault_events_locked

    def _spy_read_faults():
        fault_reads.append(1)
        return orig_read_faults()

    monkeypatch.setattr(perf_store, "_read_fault_events_locked", _spy_read_faults)
    perf_cfg = _make_plugin(tmp_path, "perf_plug", code="class Demo: pass\n")
    planner = TenantPlanner(policy_store=perf_store)
    decision = planner.resolve_placement("perf_plug", perf_cfg, install_channel="builtin")
    assert decision.isolation_mode == "shared"
    assert fault_reads == [], "Placement evaluation must not read fault telemetry file"
    assert len(perf_store.list_fault_events(plugin_id="perf_plug")) == 1
    assert len(fault_reads) == 1

    # 6. Native-extension walk PermissionError (with Python AST walk succeeding) fails closed via
    #    incomplete_static_scan; avoids mutating global os.walk.
    perm_cfg = _make_plugin(tmp_path, "perm_walk_plug", code="class Demo: pass\n")
    real_native_walk = tp_mod._walk_native_dir

    def _failing_native_walk(top, *args, onerror=None, **kwargs):
        if onerror is not None:
            onerror(PermissionError("simulated unreadable subdir"))
        yield from real_native_walk(top, *args, onerror=onerror, **kwargs)

    monkeypatch.setattr(tp_mod, "_walk_native_dir", _failing_native_walk)
    elig_walk_err = evaluate_shared_host_eligibility(
        "perm_walk_plug",
        perm_cfg,
        install_channel="builtin",
        policy_store=perf_store,
    )
    assert elig_walk_err.technically_eligible is False
    assert "incomplete_static_scan" in elig_walk_err.hard_blocked_reasons
    assert any(
        f.get("code") == "incomplete_static_scan" and f.get("symbol") == "PermissionError"
        for f in elig_walk_err.findings
    )
    monkeypatch.setattr(tp_mod, "_walk_native_dir", real_native_walk)
    elig_walk_ok = evaluate_shared_host_eligibility(
        "perm_walk_plug",
        perm_cfg,
        install_channel="builtin",
        policy_store=perf_store,
    )
    assert elig_walk_ok.technically_eligible is True

    # 7. Adversarial alias fan-out (600 unrelated aliases + 600 calls + 1 dangerous alias) stays fast
    #    and still catches the dangerous call; exceeding _MAX_ALIAS_EXPANSIONS_PER_FILE fails closed.
    fanout_lines = [f"from harmless_mod_{i} import fn as fan_x" for i in range(600)]
    fanout_lines.append("from os import chdir as fan_x")
    fanout_lines.extend("fan_x('/tmp')" for _ in range(600))
    fanout_cfg = _make_plugin(tmp_path, "fanout_plug", code="\n".join(fanout_lines) + "\n")
    elig_fanout = evaluate_shared_host_eligibility(
        "fanout_plug",
        fanout_cfg,
        install_channel="builtin",
        policy_store=perf_store,
    )
    assert elig_fanout.technically_eligible is False
    assert "global_state_mutation" in elig_fanout.hard_blocked_reasons

    # When expansion budget is capped low, scanner fails closed with incomplete_static_scan.
    monkeypatch.setattr(tp_mod, "_MAX_ALIAS_EXPANSIONS_PER_FILE", 5)
    many_calls_cfg = _make_plugin(
        tmp_path,
        "cap_plug",
        code="\n".join(f"noop_{i}()" for i in range(20)) + "\n",
    )
    elig_capped = evaluate_shared_host_eligibility(
        "cap_plug",
        many_calls_cfg,
        install_channel="builtin",
        policy_store=perf_store,
    )
    assert elig_capped.technically_eligible is False
    assert "incomplete_static_scan" in elig_capped.hard_blocked_reasons


def test_coderabbit_round9_recursion_error_post_scan_snapshot_and_fault_stat_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify CodeRabbit Review 6283381205 planner & telemetry fixes:
    1) ast.parse() RecursionError on deeply nested code turns into incomplete_static_scan;
    2) resolve_placement uses a fresh policy snapshot AFTER scanning so concurrent dedicated
       override written mid-scan is honored;
    3) transient os.stat PermissionError on fault telemetry preserves existing events on append,
       and persistent unreadable telemetry does not overwrite history with [new_event].
    """
    from plugin.server.application.runtime import tenant_planner as tp_mod
    from plugin.server.infrastructure import tenant_policy as tpol_mod
    import os

    store = TenantPolicyStore(path=tmp_path / "r9_planner_state.json")
    planner = TenantPlanner(policy_store=store)

    # 1. Deeply nested AST triggering RecursionError -> fail-closed incomplete_static_scan.
    deep_code = "x = " + " + ".join(["1"] * 4000) + "\n"
    deep_cfg = _make_plugin(tmp_path, "deep_ast_plug", code=deep_code)
    elig_deep = evaluate_shared_host_eligibility(
        "deep_ast_plug",
        deep_cfg,
        install_channel="builtin",
        policy_store=store,
    )
    assert elig_deep.technically_eligible is False
    assert "incomplete_static_scan" in elig_deep.hard_blocked_reasons
    assert any(f.get("symbol") == "RecursionError" for f in elig_deep.findings)

    # Normal plugin remains eligible alongside deeply nested plugin.
    normal_cfg = _make_plugin(tmp_path, "normal_r9_plug", code="class Demo: pass\n")
    elig_normal = evaluate_shared_host_eligibility(
        "normal_r9_plug",
        normal_cfg,
        install_channel="builtin",
        policy_store=store,
    )
    assert elig_normal.technically_eligible is True

    # 2. User saves dedicated override with apply_now=False DURING scan -> post-scan snapshot wins.
    race_cfg = _make_plugin(tmp_path, "mid_scan_override_plug", code="class Demo: pass\n")
    real_eval = tp_mod.evaluate_shared_host_eligibility

    def _eval_with_concurrent_override(plugin_id: str, *args, **kwargs):
        res = real_eval(plugin_id, *args, **kwargs)
        if plugin_id == "mid_scan_override_plug":
            store.set_assignment(plugin_id, target_mode="dedicated", lock_assignment=True)
        return res

    monkeypatch.setattr(tp_mod, "evaluate_shared_host_eligibility", _eval_with_concurrent_override)
    dec_race = planner.resolve_placement(
        "mid_scan_override_plug",
        race_cfg,
        install_channel="builtin",
    )
    assert dec_race.isolation_mode == "dedicated"
    assert dec_race.reason_code == "user_override_dedicated"
    monkeypatch.setattr(tp_mod, "evaluate_shared_host_eligibility", real_eval)

    # 3. Transient stat() PermissionError on runtime_fault_events.json must NOT wipe event A.
    store.record_fault_event(
        plugin_id="fault_a",
        plugin_version="1.0.0",
        event_code="event_loop_blocking_demotion",
        metrics_summary={"max_blocking_ms": 300.0},
    )
    assert [ev.plugin_id for ev in store.list_fault_events()] == ["fault_a"]

    fault_path = store.fault_events_path
    real_stat = os.stat
    stat_fail_once = {"remaining": 1}

    def _flaky_stat(path, *args, **kwargs):
        if Path(path) == fault_path and stat_fail_once["remaining"] > 0:
            stat_fail_once["remaining"] -= 1
            raise PermissionError("transient stat failure")
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(tpol_mod.os, "stat", _flaky_stat)
    store.record_fault_event(
        plugin_id="fault_b",
        plugin_version="1.0.0",
        event_code="event_loop_blocking_demotion",
        metrics_summary={"max_blocking_ms": 350.0},
    )
    monkeypatch.setattr(tpol_mod.os, "stat", real_stat)
    assert [ev.plugin_id for ev in store.list_fault_events()] == ["fault_a", "fault_b"]

    # Persistent read PermissionError refuses to overwrite existing history with [fault_c].
    def _always_fail_stat(path, *args, **kwargs):
        if Path(path) == fault_path:
            raise PermissionError("stat blocked")
        return real_stat(path, *args, **kwargs)

    real_read_json = tpol_mod.read_json_tolerating_replace

    def _fail_read_json(path, *args, **kwargs):
        if Path(path) == fault_path:
            raise PermissionError("read blocked")
        return real_read_json(path, *args, **kwargs)

    monkeypatch.setattr(tpol_mod.os, "stat", _always_fail_stat)
    monkeypatch.setattr(tpol_mod, "read_json_tolerating_replace", _fail_read_json)
    with pytest.raises(PermissionError, match="read blocked"):
        store.record_fault_event(
            plugin_id="fault_c",
            plugin_version="1.0.0",
            event_code="event_loop_blocking_demotion",
            metrics_summary={"max_blocking_ms": 400.0},
        )
    monkeypatch.setattr(tpol_mod.os, "stat", real_stat)
    monkeypatch.setattr(tpol_mod, "read_json_tolerating_replace", real_read_json)
    assert [ev.plugin_id for ev in store.list_fault_events()] == ["fault_a", "fault_b"]


def test_builtin_mcp_adapter_is_dedicated_and_memo_reminder_autostarts_shared(
    tmp_path: Path,
) -> None:
    """Built-in mcp_adapter stays isolated in a dedicated non-autostart process; memo_reminder autostart stays shared."""
    import json
    import tomllib

    plugins_root = Path(__file__).resolve().parents[3] / "plugins"
    mcp_toml = plugins_root / "mcp_adapter" / "plugin.toml"
    memo_toml = plugins_root / "memo_reminder" / "plugin.toml"
    memo_schema_path = plugins_root / "memo_reminder" / "config.schema.json"

    mcp_manifest = tomllib.loads(mcp_toml.read_text(encoding="utf-8"))
    assert mcp_manifest["plugin"]["isolation"] == "dedicated"
    assert mcp_manifest["plugin_runtime"]["auto_start"] is False

    memo_manifest = tomllib.loads(memo_toml.read_text(encoding="utf-8"))
    assert memo_manifest["plugin_runtime"]["auto_start"] is True
    assert memo_manifest["plugin_runtime"].get("activation") in (None, "always")
    memo_schema = json.loads(memo_schema_path.read_text(encoding="utf-8"))
    assert memo_schema["properties"]["plugin_runtime"]["properties"]["auto_start"]["default"] is True

    store = TenantPolicyStore(path=tmp_path / "builtin_policy.json")
    store.set_shared_host_enabled(True)
    planner = TenantPlanner(policy_store=store)

    mcp_decision = planner.resolve_placement(
        "mcp_adapter",
        mcp_toml,
        install_channel="builtin",
    )
    assert mcp_decision.isolation_mode == "dedicated"
    assert mcp_decision.pool_id is None
    assert mcp_decision.reason_code == "hard_blocked:manifest_dedicated"
    assert mcp_decision.eligibility.technically_eligible is False
    assert "manifest_dedicated" in mcp_decision.eligibility.hard_blocked_reasons

    # User override cannot force a manifest-dedicated built-in plugin into a shared pool.
    store.set_assignment(
        "mcp_adapter",
        target_mode="shared",
        pool_id=BUILTIN_SHARED_POOL_ID,
        lock_assignment=True,
    )
    mcp_overridden = planner.resolve_placement(
        "mcp_adapter",
        mcp_toml,
        install_channel="builtin",
    )
    assert mcp_overridden.isolation_mode == "dedicated"
    assert mcp_overridden.pool_id is None
    assert mcp_overridden.reason_code == "hard_blocked:manifest_dedicated"

    memo_decision = planner.resolve_placement(
        "memo_reminder",
        memo_toml,
        install_channel="builtin",
    )
    assert memo_decision.isolation_mode == "shared"
    assert memo_decision.pool_id == BUILTIN_SHARED_POOL_ID
    assert memo_decision.eligibility.auto_shared_eligible is True

