"""Tests for the pre-warmed standby shell pool and real-subprocess can_freeze/freeze round-trips."""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from plugin.core.child_runner import _await_within_budget
from plugin.core.host import PluginHost
from plugin.core.standby_pool import (
    ENV_STANDBY_POOL_ENABLED,
    StandbyShellPool,
    get_standby_shell_pool,
)
from plugin.core.tenant_kernel import TenantCommandKernel
from plugin.core.zmq_transport import CH_CMD

pytestmark = pytest.mark.plugin_unit


def _write_freezable_test_plugin(tmp_path: Path, plugin_id: str = "standby_demo") -> tuple[Path, str]:
    pdir = tmp_path / plugin_id
    pdir.mkdir(parents=True, exist_ok=True)
    cfg = pdir / "plugin.toml"
    cfg.write_text(
        f"""[plugin]
id = "{plugin_id}"
name = "Standby Demo"
description = "Demo plugin for standby shell and can_freeze tests"
version = "1.0.0"
entry = "plugins.{plugin_id}:StandbyDemoPlugin"

[plugin_runtime]
enabled = true
auto_start = true
activation = "on_demand"
idle_freeze_seconds = 60

[plugin_state]
backend = "file"
""",
        encoding="utf-8",
    )
    (pdir / "__init__.py").write_text(
        """from __future__ import annotations

from plugin.sdk.plugin import NekoPluginBase, lifecycle, plugin_entry


class StandbyDemoPlugin(NekoPluginBase):
    __freezable__ = ["counter"]

    def __init__(self, ctx):
        super().__init__(ctx)
        self.counter = 0
        self.veto = True
        self.unfrozen = False

    @lifecycle(id="unfreeze")
    def on_unfreeze(self):
        self.unfrozen = True

    @lifecycle(id="can_freeze")
    def on_can_freeze(self):
        if self.veto:
            return {"allow": False, "reason": "busy_job"}
        return {"allow": True, "wake_at": "2026-12-11T12:00:00Z"}

    @plugin_entry(id="bump", name="Bump", description="Increment counter")
    async def bump(self, delta: int = 1, **_kwargs):
        self.counter += int(delta)
        return {"counter": self.counter, "unfrozen": self.unfrozen}

    @plugin_entry(id="set_veto", name="Set Veto", description="Toggle can_freeze veto")
    async def set_veto(self, veto: bool = False, **_kwargs):
        self.veto = bool(veto)
        return {"veto": self.veto}
""",
        encoding="utf-8",
    )
    return cfg, f"plugins.{plugin_id}:StandbyDemoPlugin"


@pytest.mark.asyncio
async def test_standby_pool_defaults_to_zero_and_respects_env_disable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pool = StandbyShellPool(max_size=1)
    assert pool.has_ready_shell() is False
    snap = pool.snapshot()
    assert snap["ready_count"] == 0
    assert snap["spawned_total"] == 0

    monkeypatch.setenv(ENV_STANDBY_POOL_ENABLED, "0")
    assert await pool.ensure_warm(target_size=1) == 0
    assert pool.has_ready_shell() is False
    await pool.shutdown()


@pytest.mark.asyncio
async def test_standby_shell_claim_can_freeze_veto_and_freeze_restore_e2e(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(ENV_STANDBY_POOL_ENABLED, raising=False)
    monkeypatch.setenv("NEKO_PLUGIN_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("NEKO_PLUGIN_STATE_ROOT", str(tmp_path / "state"))

    cfg_path, entry_point = _write_freezable_test_plugin(tmp_path, "standby_demo")

    pool = get_standby_shell_pool()
    pool.reopen_for_tests()
    host1: PluginHost | None = None
    host2: PluginHost | None = None
    try:
        warm_count = await pool.ensure_warm(target_size=1)
        assert warm_count == 1
        snap_before = pool.snapshot()
        assert snap_before["ready_count"] == 1
        shell_pid = snap_before["ready_pids"][0]

        host1 = PluginHost("standby_demo", entry_point, cfg_path)
        await host1.start(startup_timeout=20.0)
        assert host1.process.pid == shell_pid
        assert pool.snapshot()["claimed_total"] >= 1

        # Trigger entry and verify real subprocess execution + activity tracking.
        res1 = await host1.trigger("bump", {"delta": 5}, timeout=10.0)
        assert res1["counter"] == 5
        assert res1["unfrozen"] is False
        assert host1.in_flight_count == 0

        # Real subprocess can_freeze veto -> allow=False.
        probe1 = await host1.can_freeze(timeout=5.0)
        assert probe1["allow"] is False
        assert probe1["reason"] == "busy_job"

        # Disable veto and re-probe -> allow=True with wake_at.
        await host1.trigger("set_veto", {"veto": False}, timeout=10.0)
        probe2 = await host1.can_freeze(timeout=5.0)
        assert probe2["allow"] is True
        assert probe2["wake_at"] == "2026-12-11T12:00:00Z"

        # Freeze saves __freezable__ state and shuts down subprocess.
        freeze_res = await host1.freeze(timeout=10.0)
        assert freeze_res["success"] is True
        assert not host1.is_alive()

        # Re-wake in a fresh host (without pre-warmed shell -> standard spawn fallback)
        # and verify __freezable__ counter + @lifecycle("unfreeze") restored.
        host2 = PluginHost("standby_demo", entry_point, cfg_path)
        await host2.start(startup_timeout=20.0)
        res2 = await host2.trigger("bump", {"delta": 2}, timeout=10.0)
        assert res2["counter"] == 7
        assert res2["unfrozen"] is True
    finally:
        for h in (host1, host2):
            if h is not None and h.is_alive():
                await h.shutdown(timeout=5.0)
        await pool.shutdown(timeout=2.0)
        pool.reopen_for_tests()


@pytest.mark.asyncio
async def test_standby_pool_falls_back_cleanly_on_dead_shell(tmp_path: Path) -> None:
    pool = StandbyShellPool(max_size=1)
    try:
        warm_count = await pool.ensure_warm(target_size=1)
        assert warm_count == 1
        # Simulate a dead shell by terminating it directly before claim.
        with pool._lock:
            shell = pool._shells[0]
        shell.process.terminate()
        shell.process.join(timeout=2.0)

        claimed = await pool.try_claim(
            plugin_id="demo",
            entry_point="plugins.demo:Demo",
            config_path=tmp_path / "plugin.toml",
            downlink_endpoint="tcp://127.0.0.1:1",
            uplink_endpoint="tcp://127.0.0.1:2",
            uplink_token="tok",
            startup_options={},
            message_uplink_endpoint="tcp://127.0.0.1:3",
        )
        assert claimed is None
        assert pool.snapshot()["ready_count"] == 0
    finally:
        await pool.shutdown(timeout=2.0)


class _DummyCtx:
    def _handler_scope(self, _name: str):
        class _CM:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        return _CM()


@pytest.mark.asyncio
async def test_tenant_kernel_can_freeze_handles_missing_async_and_errors() -> None:
    replies: list[dict[str, Any]] = []

    class _DummySender:
        def put(self, payload: dict[str, Any], timeout: float | None = None) -> None:
            del timeout
            replies.append(payload)

    def _make_kernel(hook: Any | None) -> TenantCommandKernel:
        events = {"lifecycle": {"can_freeze": hook}} if hook is not None else {}
        return TenantCommandKernel(
            plugin_id="ktest",
            instance=object(),
            ctx=_DummyCtx(),
            logger=type("L", (), {"info": lambda *a: None, "warning": lambda *a: None, "debug": lambda *a: None, "exception": lambda *a: None})(),
            res_sender=_DummySender(),
            events_by_type=events,
            entry_map={},
            entry_meta_map={},
            freezable_keys=[],
            ui_context_map={},
            persist_mode="off",
            executor=object(),  # type: ignore[arg-type]
            run_tasks={},
            iter_methods=lambda _inst: (),
            ui_context_budget_fn=lambda _val: 5.0,
            await_within_budget_fn=_await_within_budget,
            resolve_cancel_run_id_fn=lambda _msg: None,
            resolve_trigger_task_key_fn=lambda _msg: "t",
            persist_state_fn=lambda *_a: asyncio.sleep(0),
            run_with_downlink_fn=lambda aw, _label: aw,
            handle_config_update_fn=lambda _msg: asyncio.sleep(0),
            send_control_response_via_thread=False,
        )

    # Missing hook -> allow=True.
    k_none = _make_kernel(None)
    assert await k_none.dispatch_message(CH_CMD, {"type": "CAN_FREEZE", "req_id": "r1"}) is True
    assert replies[-1]["success"] is True
    assert replies[-1]["data"]["allow"] is True

    # Async hook returning dict with wake_at.
    async def _async_allow() -> dict[str, Any]:
        return {"allow": True, "wake_at": "2026-12-11T15:00:00Z"}

    k_async = _make_kernel(_async_allow)
    assert await k_async.dispatch_message(CH_CMD, {"type": "CAN_FREEZE", "req_id": "r2"}) is True
    assert replies[-1]["success"] is True
    assert replies[-1]["data"]["allow"] is True
    assert replies[-1]["data"]["wake_at"] == "2026-12-11T15:00:00Z"

    # Raising hook -> fail-safe allow=False.
    def _boom() -> bool:
        raise RuntimeError("hook_failed")

    k_err = _make_kernel(_boom)
    assert await k_err.dispatch_message(CH_CMD, {"type": "CAN_FREEZE", "req_id": "r3"}) is True
    assert replies[-1]["success"] is True
    assert replies[-1]["data"]["allow"] is False
    assert "hook_failed" in str(replies[-1]["data"]["reason"])

    # Hook awaiting a cancelled future converts to veto without killing loop.
    async def _inner_cancel() -> bool:
        fut: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
        fut.cancel()
        return await fut

    k_cancel = _make_kernel(_inner_cancel)
    assert await k_cancel.dispatch_message(CH_CMD, {"type": "CAN_FREEZE", "req_id": "r4"}) is True
    assert replies[-1]["success"] is True
    assert replies[-1]["data"]["allow"] is False

    # Uncooperative hook swallowing CancelledError must still respect probe budget.
    release_stubborn = asyncio.Event()

    async def _stubborn() -> bool:
        while not release_stubborn.is_set():
            try:
                await asyncio.sleep(5.0)
            except asyncio.CancelledError:
                await release_stubborn.wait()
        return True

    k_slow = _make_kernel(_stubborn)
    assert await k_slow.dispatch_message(
        CH_CMD, {"type": "CAN_FREEZE", "req_id": "r5", "timeout": 0.2}
    ) is True
    assert replies[-1]["success"] is True
    assert replies[-1]["data"]["allow"] is False
    release_stubborn.set()


def test_standby_pool_fork_cleanup_reinitializes_held_lock() -> None:
    pool = StandbyShellPool(max_size=1)
    assert pool._lock.acquire(blocking=False) is True
    # Must not deadlock even when parent lock was held across fork().
    pool.clear_inherited_references_after_fork()
    assert pool._lock.acquire(blocking=False) is True
    pool._lock.release()
    assert pool.has_ready_shell() is False

