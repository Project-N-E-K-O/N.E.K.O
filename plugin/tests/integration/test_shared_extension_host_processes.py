"""Real-subprocess integration tests for Shared Extension Host multi-tenant workers and watchdog (2A)."""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from plugin.core.rpc import RpcClosedError
from plugin.core.shared_host import SharedHostManager, SharedPluginHost
from plugin.server.application.monitoring.query_service import MetricsQueryService
from plugin.server.infrastructure.tenant_policy import BUILTIN_SHARED_POOL_ID, TenantPolicyStore
from plugin.server.monitoring import metrics as metrics_module
from plugin.server.monitoring.metrics import MetricsCollector

pytestmark = pytest.mark.plugin_integration


def _isolated_env(tmp_path: Path) -> dict[str, str]:
    env = os.environ.copy()
    env.pop("NEKO_PLUGIN_VENDOR_KEY", None)
    env.pop("PLUGIN_CONFIG_ROOT", None)
    env["NEKO_STORAGE_SELECTED_ROOT"] = str(tmp_path)
    env["NEKO_STORAGE_ANCHOR_ROOT"] = str(tmp_path)
    env["NEKO_DISABLE_TELEMETRY"] = "1"
    return env


def _write_test_plugin(root: Path, plugin_id: str, body: str, *, extra_toml: str = "") -> Path:
    pdir = root / plugin_id
    pdir.mkdir(parents=True, exist_ok=True)
    toml_path = pdir / "plugin.toml"
    toml_path.write_text(
        f'[plugin]\nid = "{plugin_id}"\nname = "{plugin_id}"\nversion = "1.0.0"\n'
        f'entry = "plugins.{plugin_id}:TestPlugin"\n{extra_toml}\n',
        encoding="utf-8",
    )
    (pdir / "__init__.py").write_text(body, encoding="utf-8")
    return toml_path


_TENANT_PLUGIN_CODE = """
import asyncio
import os
import threading
import time
from plugin.sdk.plugin import NekoPluginBase, Ok, plugin_entry, lifecycle

class TestPlugin(NekoPluginBase):
    def __init__(self, ctx):
        super().__init__(ctx)
        self.init_cfg = ctx.get_effective_config_copy()
        self.started = False
        self.stopped = False

    @lifecycle(id="startup")
    async def on_startup(self):
        self.started = True

    @lifecycle(id="shutdown")
    async def on_shutdown(self):
        self.stopped = True

    @plugin_entry(id="whoami")
    async def whoami(self, **_kwargs):
        cfg = await self.config.dump()
        return Ok({
            "plugin_id": self.ctx.plugin_id,
            "pid": os.getpid(),
            "started": self.started,
            "init_tag": (self.init_cfg or {}).get("demo", {}).get("tag"),
            "live_tag": (cfg or {}).get("demo", {}).get("tag"),
        })

    @plugin_entry(id="slow_async")
    async def slow_async(self, delay: float = 1.5, **_kwargs):
        await asyncio.sleep(float(delay))
        return Ok({"done": True})

    @plugin_entry(id="sync_block")
    async def sync_block(self, ms: int = 120, **_kwargs):
        time.sleep(max(0.01, int(ms) / 1000.0))
        return Ok({"blocked_ms": int(ms)})

    @plugin_entry(id="spawn_zombie")
    async def spawn_zombie(self, **_kwargs):
        def _spin():
            time.sleep(3.0)
        t = threading.Thread(target=_spin, name=f"zombie-{self.ctx.plugin_id}", daemon=True)
        t.start()
        return Ok({"thread": t.name})

    @plugin_entry(id="crash_now")
    async def crash_now(self, **_kwargs):
        os._exit(42)
"""


def test_shared_worker_import_excludes_host_and_disk_config_modules(tmp_path: Path) -> None:
    """Shared worker subprocess must stay slim and never pull host/disk-config stacks."""
    probe = """
import json, sys
import plugin.core.shared_worker  # noqa: F401

forbidden = (
    "fastapi",
    "starlette",
    "uvicorn",
    "utils.config_manager",
    "utils.tts",
    "plugin.core.host",
    "plugin.core.communication",
    "plugin.settings",
    "plugin.server.infrastructure.config_paths",
    "plugin.server.infrastructure.config_resolver",
)
loaded = sorted(
    name
    for name in sys.modules
    if any(name == prefix or name.startswith(prefix + ".") for prefix in forbidden)
)
print(json.dumps({"loaded": loaded}))
"""
    completed = subprocess.run(
        [sys.executable, "-c", probe],
        env=_isolated_env(tmp_path),
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    payload = json.loads(completed.stdout.strip().splitlines()[-1])
    assert payload["loaded"] == []


@pytest.mark.asyncio
async def test_shared_worker_colocates_tenants_preserves_host_ssot_and_deduplicates_metrics(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = TenantPolicyStore(path=tmp_path / "policy.json")
    monkeypatch.delenv("NEKO_PLUGIN_SHARED_HOST_ENABLED", raising=False)
    store.set_shared_host_enabled(True)
    store.create_pool(pool_id="test_shared", max_plugins=4, watchdog_sensitivity="standard")
    manager = SharedHostManager(policy_store=store)

    cfg_a = _write_test_plugin(
        tmp_path,
        "shared_alpha",
        _TENANT_PLUGIN_CODE,
        extra_toml='[demo]\ntag = "alpha_v1"\n',
    )
    cfg_b = _write_test_plugin(
        tmp_path,
        "shared_beta",
        _TENANT_PLUGIN_CODE,
        extra_toml='[demo]\ntag = "beta_v1"\n',
    )

    host_a = SharedPluginHost(
        "shared_alpha",
        "plugins.shared_alpha:TestPlugin",
        cfg_a,
        pool_id="test_shared",
        pool_manager=manager,
        plugin_version="1.0.0",
        install_channel="builtin",
    )
    host_b = SharedPluginHost(
        "shared_beta",
        "plugins.shared_beta:TestPlugin",
        cfg_b,
        pool_id="test_shared",
        pool_manager=manager,
        plugin_version="1.0.0",
        install_channel="builtin",
    )

    try:
        res_a = await host_a.start(startup_timeout=25.0)
        res_b = await host_b.start(startup_timeout=25.0)
        assert res_a["status"] == "ready"
        assert res_b["status"] == "ready"

        # Both plugins live in ONE OS worker process.
        pid_a = host_a.process.pid
        pid_b = host_b.process.pid
        assert pid_a is not None and pid_a == pid_b

        def _payload(res: object) -> dict:
            if isinstance(res, dict) and isinstance(res.get("data"), dict):
                return res["data"]
            assert isinstance(res, dict)
            return res

        info_a = _payload(await host_a.trigger("whoami", {}, timeout=10.0))
        info_b = _payload(await host_b.trigger("whoami", {}, timeout=10.0))
        assert info_a["pid"] == pid_a
        assert info_b["pid"] == pid_a
        assert info_a["init_tag"] == "alpha_v1"
        assert info_b["init_tag"] == "beta_v1"

        # Mutating plugin.toml on disk must NOT leak into the shared tenant (Host-SSoT).
        cfg_a.write_text(
            '[plugin]\nid = "shared_alpha"\nname = "shared_alpha"\nversion = "1.0.0"\n'
            'entry = "plugins.shared_alpha:TestPlugin"\n[demo]\ntag = "disk_poison"\n',
            encoding="utf-8",
        )
        # Host-SSoT hot update updates only alpha without touching beta (nor reading disk).
        upd = await host_a.send_config_update(
            {"demo": {"tag": "alpha_v2"}},
            mode="temporary",
            timeout=10.0,
        )
        assert upd.get("config_applied") is True
        after_a = _payload(await host_a.trigger("whoami", {}, timeout=10.0))
        after_b = _payload(await host_b.trigger("whoami", {}, timeout=10.0))
        assert after_a["live_tag"] == "alpha_v2"
        assert after_b["live_tag"] == "beta_v1"

        # PID-deduplicated metrics report 1 shared OS process and 2 active plugins.
        collector = MetricsCollector(interval=3600)
        round_samples: dict[int, object] = {}
        m_a = collector._collect_plugin_metrics_sync(
            "shared_alpha", host_a, round_pid_samples=round_samples
        )
        m_b = collector._collect_plugin_metrics_sync(
            "shared_beta", host_b, round_pid_samples=round_samples
        )
        assert m_a is not None and m_b is not None
        assert m_a.pid == m_b.pid == pid_a
        assert m_a.pool_id == "test_shared"
        assert m_a.isolation_mode == "shared"
        rows = [collector._metrics_to_dict(m_a), collector._metrics_to_dict(m_b)]
        monkeypatch.setattr(metrics_module.metrics_collector, "get_current_metrics", lambda: rows)
        metrics_payload = await MetricsQueryService().get_all_plugin_metrics()
        assert metrics_payload["global"]["active_plugins"] == 2
        assert metrics_payload["global"]["process_count"] == 1
        assert metrics_payload["global"]["shared_process_count"] == 1
        assert len(metrics_payload["processes"]) == 1
        assert metrics_payload["processes"][0]["pool_id"] == "test_shared"
        assert metrics_payload["processes"][0]["plugin_ids"] == ["shared_alpha", "shared_beta"]

        # Unloading alpha leaves beta alive in the exact same worker PID!
        await host_a.shutdown(timeout=10.0)
        assert host_a.is_alive() is False
        assert host_b.is_alive() is True
        assert host_b.process.pid == pid_b
        still_ok = _payload(await host_b.trigger("whoami", {}, timeout=10.0))
        assert still_ok["plugin_id"] == "shared_beta"
        assert still_ok["pid"] == pid_b

        # Unloading the last tenant (beta) shuts down the shared worker OS process automatically.
        await host_b.shutdown(timeout=10.0)
        assert host_b.is_alive() is False
        pool = manager.get_pool("test_shared")
        assert pool is not None and pool.is_alive() is False
    finally:
        for h in (host_a, host_b):
            try:
                await h.shutdown(timeout=5.0)
            except Exception:
                # Best-effort cleanup of already-stopped test hosts.
                pass
        await manager.shutdown_all(timeout=5.0)


@pytest.mark.asyncio
async def test_shared_worker_watchdog_tiered_demotion_zombie_and_crash_recovery(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("NEKO_PLUGIN_SHARED_HOST_ENABLED", raising=False)
    store = TenantPolicyStore(path=tmp_path / "policy.json", fault_dedup_seconds=0.0)
    store.set_shared_host_enabled(True)
    store.create_pool(pool_id="wd_pool", max_plugins=4, watchdog_sensitivity="strict")
    manager = SharedHostManager(policy_store=store)

    migrations: list[tuple[str, str]] = []
    migration_event = asyncio.Event()

    async def _on_migrate(
        plugin_id: str,
        reason: str,
        *,
        host_instance_id: str | None = None,
    ) -> None:
        del host_instance_id
        migrations.append((plugin_id, reason))
        migration_event.set()

    manager.set_migration_handler(_on_migrate)

    cfg_blocker = _write_test_plugin(tmp_path, "wd_blocker", _TENANT_PLUGIN_CODE)
    cfg_zombie = _write_test_plugin(tmp_path, "wd_zombie", _TENANT_PLUGIN_CODE)
    cfg_crasher = _write_test_plugin(tmp_path, "wd_crasher", _TENANT_PLUGIN_CODE)

    host_blocker = SharedPluginHost(
        "wd_blocker",
        "plugins.wd_blocker:TestPlugin",
        cfg_blocker,
        pool_id="wd_pool",
        pool_manager=manager,
        plugin_version="1.0.0",
        install_channel="market",
    )
    host_zombie = SharedPluginHost(
        "wd_zombie",
        "plugins.wd_zombie:TestPlugin",
        cfg_zombie,
        pool_id="wd_pool",
        pool_manager=manager,
        plugin_version="1.0.0",
        install_channel="market",
    )

    try:
        await host_blocker.start(startup_timeout=25.0)
        pool = manager.get_pool("wd_pool")
        assert pool is not None

        # 1. Mild blocking (~105ms, between strict soft=80ms and severe=150ms) -> soft warning ONLY, NO demotion.
        await host_blocker.trigger("sync_block", {"ms": 105}, timeout=10.0)
        await asyncio.sleep(0.3)
        prof = manager.get_tenant_profile("wd_blocker")
        assert prof is not None and prof["blocking_events_count"] >= 1
        assert store.get_active_demotion("wd_blocker", "1.0.0") is None

        # 2. Catastrophic blocking (~700ms > strict catastrophic=600ms) -> immediate auto-demotion + fault event!
        # Either the in-loop severe_blocking(catastrophic=True) fires on return or the out-of-loop
        # stall monitor recycles the hung worker mid-block (raising RpcClosedError); both must demote.
        try:
            await host_blocker.trigger("sync_block", {"ms": 700}, timeout=10.0)
        except RpcClosedError:
            pass
        await asyncio.wait_for(migration_event.wait(), timeout=5.0)
        demotion = store.get_active_demotion("wd_blocker", "1.0.0")
        assert demotion is not None
        assert demotion.reason_code == "event_loop_blocking_demotion"
        assert ("wd_blocker", "event_loop_blocking_demotion") in migrations
        fault_codes = {ev.event_code for ev in store.list_fault_events(plugin_id="wd_blocker")}
        assert "event_loop_blocking_demotion" in fault_codes

        await host_blocker.shutdown(timeout=5.0)

        # 3. Lingering zombie thread on unload -> unclean_stop_threads demotion!
        # Start host_zombie after step 2 so an out-of-loop stall recycle in step 2 cannot detach it early.
        await host_zombie.start(startup_timeout=25.0)
        await host_zombie.trigger("spawn_zombie", {}, timeout=10.0)
        await host_zombie.shutdown(timeout=5.0)
        z_demotion = store.get_active_demotion("wd_zombie", "1.0.0")
        assert z_demotion is not None
        assert z_demotion.reason_code == "unclean_stop_threads"

        # 4. Unexpected worker crash (sole tenant calls os._exit(42)) -> crash_suspect demotion & recovery hook!
        migration_event.clear()
        migrations.clear()
        host_crasher = SharedPluginHost(
            "wd_crasher",
            "plugins.wd_crasher:TestPlugin",
            cfg_crasher,
            pool_id="wd_pool",
            pool_manager=manager,
            plugin_version="1.0.0",
            install_channel="market",
        )
        await host_crasher.start(startup_timeout=25.0)
        with pytest.raises(Exception):
            await host_crasher.trigger("crash_now", {}, timeout=5.0)
        await asyncio.wait_for(migration_event.wait(), timeout=5.0)
        c_demotion = store.get_active_demotion("wd_crasher", "1.0.0")
        assert c_demotion is not None
        assert c_demotion.reason_code == "crash_suspect"
        assert ("wd_crasher", "crash_suspect") in migrations
        await host_crasher.shutdown(timeout=5.0)
    finally:
        for h in (host_blocker, host_zombie):
            try:
                await h.shutdown(timeout=5.0)
            except Exception:
                # Best-effort cleanup of already-stopped test hosts.
                pass
        await manager.shutdown_all(timeout=5.0)


@pytest.mark.asyncio
async def test_slow_startup_tenant_does_not_block_roommate_load_or_false_demote(
    tmp_path: Path,
) -> None:
    """Slow async startup in tenant A must not block tenant B in the same pool."""
    store = TenantPolicyStore(path=tmp_path / "policy.json")
    store.update_pool(BUILTIN_SHARED_POOL_ID, watchdog_sensitivity="strict")
    manager = SharedHostManager(policy_store=store)

    entered_file = tmp_path / "slow_entered.flag"
    release_file = tmp_path / "slow_release.flag"
    slow_toml = _write_test_plugin(
        tmp_path,
        "slow_boot",
        f"""
import asyncio
from pathlib import Path
from plugin.sdk.plugin import NekoPluginBase, Ok, lifecycle, plugin_entry

ENTERED = Path({str(entered_file)!r})
RELEASE = Path({str(release_file)!r})

class TestPlugin(NekoPluginBase):
    @lifecycle(id="startup")
    async def on_startup(self):
        ENTERED.write_text("entered", encoding="utf-8")
        while not RELEASE.exists():
            await asyncio.sleep(0.05)

    @plugin_entry(id="ping", name="Ping", description="Ping")
    async def ping(self):
        return Ok({{"who": "slow_boot"}})
""",
    )
    fast_toml = _write_test_plugin(
        tmp_path,
        "fast_roommate",
        """
from plugin.sdk.plugin import NekoPluginBase, Ok, plugin_entry

class TestPlugin(NekoPluginBase):
    @plugin_entry(id="ping", name="Ping", description="Ping")
    async def ping(self):
        return Ok({"who": "fast_roommate"})
""",
    )

    host_slow = SharedPluginHost(
        "slow_boot",
        "plugins.slow_boot:TestPlugin",
        slow_toml,
        pool_id=BUILTIN_SHARED_POOL_ID,
        pool_manager=manager,
        plugin_version="1.0.0",
        install_channel="builtin",
    )
    host_fast = SharedPluginHost(
        "fast_roommate",
        "plugins.fast_roommate:TestPlugin",
        fast_toml,
        pool_id=BUILTIN_SHARED_POOL_ID,
        pool_manager=manager,
        plugin_version="1.0.0",
        install_channel="builtin",
    )
    slow_task: asyncio.Task | None = None
    try:
        # Start slow_boot and wait until it deterministically signals entry into on_startup.
        slow_task = asyncio.create_task(host_slow.start(startup_timeout=25.0))
        wait_deadline = time.monotonic() + 15.0
        while not entered_file.exists() and time.monotonic() < wait_deadline:
            await asyncio.sleep(0.05)
        assert entered_file.exists(), "slow_boot never entered lifecycle.startup"

        # Load and ping fast_roommate BEFORE releasing slow_boot — serial startup cannot pass!
        await host_fast.start(startup_timeout=25.0)
        fast_raw = await host_fast.trigger("ping", {}, timeout=5.0)
        fast_res = fast_raw.get("data", fast_raw) if isinstance(fast_raw, dict) else fast_raw
        assert fast_res["who"] == "fast_roommate"
        assert not slow_task.done(), "slow_boot finished before release_file was created"

        release_file.write_text("go", encoding="utf-8")
        await slow_task
        assert host_slow.process.pid == host_fast.process.pid
        slow_raw = await host_slow.trigger("ping", {}, timeout=5.0)
        slow_res = slow_raw.get("data", slow_raw) if isinstance(slow_raw, dict) else slow_raw
        assert slow_res["who"] == "slow_boot"

        # Cold-start startup must not trigger watchdog demotion.
        assert store.get_active_demotion("slow_boot", "1.0.0") is None
    finally:
        release_file.write_text("go", encoding="utf-8")
        if slow_task is not None:
            if not slow_task.done():
                await asyncio.wait({slow_task}, timeout=3.0)
            if not slow_task.done():
                slow_task.cancel()
            await asyncio.gather(slow_task, return_exceptions=True)
        await asyncio.gather(
            host_slow.shutdown(timeout=5.0),
            host_fast.shutdown(timeout=5.0),
            return_exceptions=True,
        )
        await manager.shutdown_all(timeout=5.0)


@pytest.mark.asyncio
async def test_shared_shutdown_hook_base_dump_rpc_succeeds_on_normal_and_unexpected_exit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Real lifecycle.shutdown calling self.config.base_dump() over CH_COMM succeeds in both unload paths."""
    from plugin.core.state import state
    from plugin.server.application.config import query_service as cfg_query_mod
    from plugin.server.messaging.request_router import PluginRouter

    store = TenantPolicyStore(path=tmp_path / "policy_sd_rpc.json")
    monkeypatch.delenv("NEKO_PLUGIN_SHARED_HOST_ENABLED", raising=False)
    store.set_shared_host_enabled(True)
    store.create_pool(pool_id="sd_rpc_pool", max_plugins=4, watchdog_sensitivity="standard")
    manager = SharedHostManager(policy_store=store)

    marker_normal = tmp_path / "base_dump_normal.json"
    marker_unexpected = tmp_path / "base_dump_unexpected.json"

    def _make_sd_plugin_code(marker_path: Path) -> str:
        return f"""
import asyncio
import json
from pathlib import Path
from plugin.sdk.plugin import NekoPluginBase, Ok, lifecycle, plugin_entry

MARKER = Path({str(marker_path)!r})

class TestPlugin(NekoPluginBase):
    @lifecycle(id="shutdown")
    async def on_shutdown(self):
        # Sleep longer than PluginCommunicationResourceManager._watch_process() 50ms poll interval
        # so any premature RPC closure before UNLOAD_PLUGIN settles would break base_dump().
        await asyncio.sleep(0.18)
        base_cfg = await self.config.base_dump()
        MARKER.write_text(json.dumps(base_cfg), encoding="utf-8")

    @plugin_entry(id="ping", name="Ping", description="Ping")
    async def ping(self):
        return Ok({{"ok": True}})
"""

    toml_norm = _write_test_plugin(
        tmp_path,
        "sd_rpc_norm",
        _make_sd_plugin_code(marker_normal),
        extra_toml='[demo]\ntag = "norm_base"\n',
    )
    toml_unexp = _write_test_plugin(
        tmp_path,
        "sd_rpc_unexp",
        _make_sd_plugin_code(marker_unexpected),
        extra_toml='[demo]\ntag = "unexp_base"\n',
    )

    base_configs = {
        "sd_rpc_norm": {"plugin_id": "sd_rpc_norm", "config": {"demo": {"tag": "norm_base"}}},
        "sd_rpc_unexp": {"plugin_id": "sd_rpc_unexp", "config": {"demo": {"tag": "unexp_base"}}},
    }
    monkeypatch.setattr(state, "_plugin_comm_queue", asyncio.Queue())
    monkeypatch.setattr(
        cfg_query_mod,
        "infrastructure_load_plugin_base_config",
        lambda pid: dict(base_configs[pid]),
    )

    router = PluginRouter()
    await router.start()
    host_norm = SharedPluginHost(
        "sd_rpc_norm",
        "plugins.sd_rpc_norm:TestPlugin",
        toml_norm,
        pool_id="sd_rpc_pool",
        pool_manager=manager,
        plugin_version="1.0.0",
        install_channel="builtin",
    )
    host_unexp = SharedPluginHost(
        "sd_rpc_unexp",
        "plugins.sd_rpc_unexp:TestPlugin",
        toml_unexp,
        pool_id="sd_rpc_pool",
        pool_manager=manager,
        plugin_version="1.0.0",
        install_channel="builtin",
    )
    try:
        res_n = await host_norm.start(startup_timeout=25.0)
        res_u = await host_unexp.start(startup_timeout=25.0)
        assert res_n["status"] == "ready"
        assert res_u["status"] == "ready"

        # 1. Ordinary shutdown: base_dump() RPC after 180ms inside lifecycle.shutdown succeeds.
        await host_norm.shutdown(timeout=10.0)
        assert marker_normal.exists(), "ordinary shutdown hook failed to complete base_dump() RPC"
        norm_dumped = json.loads(marker_normal.read_text(encoding="utf-8"))
        assert norm_dumped.get("demo", {}).get("tag") == "norm_base"
        assert host_norm.is_alive() is False
        assert host_norm._draining_shutdown_rpc is False

        # 2. Unexpected exit: liveness & trigger revoke immediately, yet base_dump() RPC succeeds.
        pool = manager.get_pool("sd_rpc_pool")
        assert pool is not None
        pool._handle_tenant_exited_event(
            {
                "plugin_id": "sd_rpc_unexp",
                "host_instance_id": host_unexp._host_instance_id,
                "reason": "freeze_rollback_failed",
            }
        )
        assert host_unexp.is_alive() is False
        with pytest.raises(RuntimeError):
            await host_unexp.trigger("ping", {}, timeout=2.0)

        exit_task = host_unexp._unreported_exit_unload_task
        assert exit_task is not None
        await asyncio.wait_for(exit_task, timeout=10.0)
        assert marker_unexpected.exists(), "unexpected-exit shutdown hook failed to complete base_dump() RPC"
        unexp_dumped = json.loads(marker_unexpected.read_text(encoding="utf-8"))
        assert unexp_dumped.get("demo", {}).get("tag") == "unexp_base"
        assert host_unexp._draining_shutdown_rpc is False
    finally:
        for h in (host_norm, host_unexp):
            try:
                await h.shutdown(timeout=5.0)
            except Exception:
                pass
        await manager.shutdown_all(timeout=5.0)
        await router.stop()
