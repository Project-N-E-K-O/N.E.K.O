"""Tests for the pre-warmed standby shell pool and real-subprocess can_freeze/freeze round-trips."""
from __future__ import annotations

import asyncio
import contextlib
import os
import threading
from pathlib import Path
import time
from typing import Any
from unittest.mock import MagicMock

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
    async def on_unfreeze(self):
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


def _non_reading_child_proc(child_conn: Any, _stop_event: Any) -> None:
    """Test helper subprocess that ignores both pipe reads and stop_event until killed."""
    child_conn.send({"type": "STANDBY_READY", "pid": os.getpid()})
    while True:
        time.sleep(0.5)


@pytest.mark.asyncio
async def test_standby_pool_try_claim_terminates_stalled_full_pipe_without_blocking(
    tmp_path: Path,
) -> None:
    import multiprocessing
    import threading

    from plugin.core.standby_pool import _StandbyShell

    ctx = multiprocessing.get_context("spawn")
    parent_conn, child_conn = ctx.Pipe(duplex=True)
    stop_event = ctx.Event()
    proc = ctx.Process(target=_non_reading_child_proc, args=(child_conn, stop_event), daemon=True)
    proc.start()
    child_conn.close()
    # Independent watchdog so a regression in try_claim cannot hang the test.
    watchdog = threading.Timer(10.0, lambda: proc.kill() if proc.is_alive() else None)
    watchdog.daemon = True
    watchdog.start()
    try:
        assert parent_conn.poll(10.0) is True
        ready = parent_conn.recv()
        assert ready["type"] == "STANDBY_READY"

        pool = StandbyShellPool(max_size=1, bind_timeout=0.3)
        pool._shells.append(
            _StandbyShell(
                process=proc,
                parent_conn=parent_conn,
                stop_event=stop_event,
                created_at=time.monotonic(),
                pid=proc.pid,
            )
        )
        started = time.monotonic()
        claimed = await asyncio.wait_for(
            pool.try_claim(
                plugin_id="stalled_plugin",
                entry_point="x:Y",
                config_path=tmp_path / "plugin.toml",
                downlink_endpoint="tcp://127.0.0.1:1",
                uplink_endpoint="tcp://127.0.0.1:2",
                uplink_token="tok",
                startup_options={"pad": "x" * (4 * 1024 * 1024)},
                message_uplink_endpoint="tcp://127.0.0.1:3",
                timeout=0.3,
            ),
            timeout=6.0,
        )
        elapsed = time.monotonic() - started
        assert claimed is None
        assert elapsed < 5.0
        proc.join(timeout=2.0)
        assert not proc.is_alive()
    finally:
        watchdog.cancel()
        if proc.is_alive():
            proc.kill()
            proc.join(timeout=1.0)
        try:
            parent_conn.close()
        except Exception:
            pass


@pytest.mark.asyncio
async def test_standby_pool_shutdown_reaps_late_warm_shell_without_cancelling_task(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import threading

    from plugin.core.standby_pool import _StandbyShell

    release_spawn = threading.Event()
    spawn_entered = threading.Event()
    terminated_shells: list[int] = []

    class _FakeProc:
        pid = 99999

        def is_alive(self) -> bool:
            return False

    class _FakeConn:
        def send(self, _msg: Any) -> None:
            pass

        def close(self) -> None:
            pass

    class _FakeStop:
        def set(self) -> None:
            pass

    pool = StandbyShellPool(max_size=1)

    def _slow_spawn() -> _StandbyShell:
        spawn_entered.set()
        release_spawn.wait(timeout=5.0)
        return _StandbyShell(
            process=_FakeProc(),
            parent_conn=_FakeConn(),
            stop_event=_FakeStop(),
            created_at=time.monotonic(),
            pid=99999,
        )

    reaped = threading.Event()

    def _fake_terminate(shell: _StandbyShell, **_kwargs: Any) -> None:
        terminated_shells.append(int(shell.pid or 0))
        reaped.set()

    monkeypatch.setenv(ENV_STANDBY_POOL_ENABLED, "1")
    monkeypatch.setattr(pool, "_spawn_one_shell_sync", _slow_spawn)
    monkeypatch.setattr("plugin.core.standby_pool._terminate_shell_sync", _fake_terminate)

    warm_coro = asyncio.create_task(pool.ensure_warm(target_size=1))
    assert await asyncio.to_thread(spawn_entered.wait, 2.0) is True
    # Shutdown times out before slow spawn completes — must NOT cancel spawn_task.
    await pool.shutdown(timeout=0.5)
    release_spawn.set()
    await asyncio.gather(warm_coro, return_exceptions=True)
    assert await asyncio.to_thread(reaped.wait, 2.0) is True
    assert 99999 in terminated_shells


@pytest.mark.asyncio
async def test_sync_blocking_can_freeze_hook_respects_probe_timeout_and_preserves_context() -> None:
    from plugin.core.child_runner import _await_within_budget
    from plugin.core.tenant_kernel import TenantCommandKernel
    from plugin.core.zmq_transport import CH_CMD

    replies: list[dict[str, Any]] = []
    seen_handler_ctx: list[str | None] = []
    release_sync = __import__("threading").Event()

    class _FakeSender:
        def put(self, payload: dict[str, Any], timeout: float = 10.0) -> None:
            del timeout
            replies.append(payload)

    class _FakeCtx:
        def __init__(self) -> None:
            self.current_handler: str | None = None

        @contextlib.contextmanager
        def _handler_scope(self, label: str):
            prev = self.current_handler
            self.current_handler = label
            try:
                yield
            finally:
                self.current_handler = prev

    ctx = _FakeCtx()

    downlink_calls: list[str] = []

    async def _run_with_downlink(aw: Any, label: str) -> Any:
        downlink_calls.append(label)
        return await aw

    def _make_kernel(hook: Any) -> TenantCommandKernel:
        return TenantCommandKernel(
            plugin_id="sync_probe",
            ctx=ctx,
            instance=object(),
            logger=MagicMock(),
            res_sender=_FakeSender(),
            entry_map={},
            entry_meta_map={},
            events_by_type={"lifecycle": {"can_freeze": hook}},
            ui_context_map={},
            freezable_keys=[],
            persist_mode="off",
            executor=MagicMock(),
            run_tasks={},
            iter_methods=lambda _obj: (),
            ui_context_budget_fn=lambda _raw: 1.0,
            await_within_budget_fn=_await_within_budget,
            resolve_cancel_run_id_fn=lambda _msg: None,
            resolve_trigger_task_key_fn=lambda _msg: "k",
            persist_state_fn=MagicMock(),
            run_with_downlink_fn=_run_with_downlink,
            handle_config_update_fn=MagicMock(),
            send_response_via_thread=False,
        )

    async def _async_ok() -> dict[str, Any]:
        return {"allow": True}

    k_async = _make_kernel(_async_ok)
    assert await k_async.dispatch_message(CH_CMD, {"type": "CAN_FREEZE", "req_id": "a1", "timeout": 1.0}) is True
    assert replies[-1]["data"]["allow"] is True
    assert "lifecycle.can_freeze" in downlink_calls

    def _fast_sync() -> dict[str, Any]:
        seen_handler_ctx.append(ctx.current_handler)
        return {"allow": True}

    k_fast = _make_kernel(_fast_sync)
    assert await k_fast.dispatch_message(CH_CMD, {"type": "CAN_FREEZE", "req_id": "s1", "timeout": 1.0}) is True
    assert replies[-1]["data"]["allow"] is True
    assert seen_handler_ctx == ["lifecycle.can_freeze"]

    # A probe sent right after the last one was answered is a new one, even when
    # the last one's thread is slow to finish after the hook returned.
    class _SlowClear(threading.Event):
        def clear(self) -> None:
            time.sleep(0.2)
            super().clear()

    k_again = _make_kernel(lambda: {"allow": True})
    k_again._sync_can_freeze_inflight = _SlowClear()
    for req_id in ("r1", "r2"):
        assert await k_again.dispatch_message(CH_CMD, {"type": "CAN_FREEZE", "req_id": req_id, "timeout": 2.0}) is True
        assert replies[-1]["data"]["allow"] is True, replies[-1]["data"]["reason"]

    sync_invocations = 0

    def _blocking_sync() -> bool:
        nonlocal sync_invocations
        sync_invocations += 1
        release_sync.wait(timeout=10.0)
        return True

    k_slow = _make_kernel(_blocking_sync)
    t0 = time.monotonic()
    assert await k_slow.dispatch_message(CH_CMD, {"type": "CAN_FREEZE", "req_id": "s2", "timeout": 0.2}) is True
    elapsed = time.monotonic() - t0
    assert elapsed < 1.5
    assert replies[-1]["success"] is True
    assert replies[-1]["data"]["allow"] is False
    assert "timed out" in str(replies[-1]["data"]["reason"])

    # Second probe while the first sync thread is still running must veto
    # immediately without spawning a duplicate thread.
    assert await k_slow.dispatch_message(CH_CMD, {"type": "CAN_FREEZE", "req_id": "s3", "timeout": 0.2}) is True
    assert replies[-1]["data"]["allow"] is False
    assert "still running" in str(replies[-1]["data"]["reason"])
    assert sync_invocations == 1

    # Once the stuck sync probe finishes, subsequent probes run normally again.
    release_sync.set()
    for _ in range(50):
        if not k_slow._sync_can_freeze_inflight.is_set():
            break
        await asyncio.sleep(0.02)
    assert await k_slow.dispatch_message(CH_CMD, {"type": "CAN_FREEZE", "req_id": "s4", "timeout": 1.0}) is True
    assert replies[-1]["data"]["allow"] is True
    assert sync_invocations == 2


@pytest.mark.asyncio
async def test_standby_pool_reopen_restores_warming_after_shutdown() -> None:
    pool = StandbyShellPool(max_size=1)
    await pool.shutdown(timeout=0.5)
    assert pool.snapshot()["closed"] is True
    pool.reopen()
    assert pool.snapshot()["closed"] is False


def test_standby_shell_runner_exits_when_parent_pid_changes() -> None:
    import multiprocessing

    from plugin.core.child_runner import _standby_shell_runner

    ctx = multiprocessing.get_context("spawn")
    parent_conn, child_conn = ctx.Pipe(duplex=True)
    stop_event = ctx.Event()
    # Pass an impossible parent_pid so the watchdog observes parent mismatch immediately.
    proc = ctx.Process(
        target=_standby_shell_runner,
        args=(child_conn, stop_event, 1 if os.getppid() != 1 else 99999999),
        daemon=True,
    )
    proc.start()
    child_conn.close()
    try:
        assert parent_conn.poll(10.0) is True
        ready = parent_conn.recv()
        assert ready["type"] == "STANDBY_READY"
        proc.join(timeout=3.0)
        assert not proc.is_alive()
    finally:
        if proc.is_alive():
            proc.kill()
            proc.join(timeout=1.0)
        parent_conn.close()


@pytest.mark.asyncio
async def test_tenant_kernel_can_freeze_pumps_downlink_for_sync_and_stops_pump_on_timeout() -> None:
    import threading

    replies: list[dict[str, Any]] = []
    pump_events: list[str] = []
    pump_active = threading.Event()
    pump_stopped = asyncio.Event()

    class _DummySender:
        def put(self, payload: dict[str, Any], timeout: float | None = None) -> None:
            del timeout
            replies.append(payload)

    async def _tracking_downlink(awaitable: Any, label: str) -> Any:
        assert label == "lifecycle.can_freeze"
        pump_events.append("start")
        pump_active.set()
        pump_stopped.clear()
        try:
            return await awaitable
        finally:
            pump_active.clear()
            pump_events.append("stop")
            pump_stopped.set()

    def _make_kernel(hook: Any) -> TenantCommandKernel:
        return TenantCommandKernel(
            plugin_id="kdownlink",
            instance=object(),
            ctx=_DummyCtx(),
            logger=type("L", (), {"info": lambda *a: None, "warning": lambda *a: None, "debug": lambda *a: None, "exception": lambda *a: None})(),
            res_sender=_DummySender(),
            events_by_type={"lifecycle": {"can_freeze": hook}},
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
            run_with_downlink_fn=_tracking_downlink,
            handle_config_update_fn=lambda _msg: asyncio.sleep(0),
            send_control_response_via_thread=False,
        )

    # 1. Sync can_freeze hook observes active downlink pump while running in worker thread.
    saw_pump_in_sync = False

    def _sync_rpc_hook() -> dict[str, Any]:
        nonlocal saw_pump_in_sync
        saw_pump_in_sync = pump_active.is_set()
        return {"allow": True}

    k_sync = _make_kernel(_sync_rpc_hook)
    assert await k_sync.dispatch_message(CH_CMD, {"type": "CAN_FREEZE", "req_id": "dl1", "timeout": 1.0}) is True
    assert saw_pump_in_sync is True
    assert replies[-1]["data"]["allow"] is True
    assert pump_events == ["start", "stop"]
    assert pump_stopped.is_set() is True

    # 2. Uncooperative async hook swallowing CancelledError still stops downlink pump BEFORE returning,
    #    and a follow-up probe while it is still running is vetoed without spawning a concurrent hook.
    release_stubborn = asyncio.Event()
    stubborn_calls = 0

    async def _stubborn_async() -> bool:
        nonlocal stubborn_calls
        stubborn_calls += 1
        while not release_stubborn.is_set():
            try:
                await asyncio.sleep(5.0)
            except asyncio.CancelledError:
                await release_stubborn.wait()
        return True

    pump_events.clear()
    k_stubborn = _make_kernel(_stubborn_async)
    loop = asyncio.get_running_loop()
    # Far later than any stall, so it cannot overtake the probe's own limit.
    fallback_release = loop.call_later(30.0, release_stubborn.set)
    try:
        assert await k_stubborn.dispatch_message(CH_CMD, {"type": "CAN_FREEZE", "req_id": "dl2", "timeout": 0.2}) is True
        # Returned before the independent 30s fallback timer fired.
        assert not release_stubborn.is_set()
        assert replies[-1]["data"]["allow"] is False
        assert "timed out" in str(replies[-1]["data"]["reason"])
        assert pump_events == ["start", "stop"]
        assert pump_stopped.is_set() is True

        # Follow-up probe while the abandoned async hook is still running must veto cleanly.
        assert await k_stubborn.dispatch_message(CH_CMD, {"type": "CAN_FREEZE", "req_id": "dl3", "timeout": 0.2}) is True
        assert replies[-1]["data"]["allow"] is False
        assert "still running" in str(replies[-1]["data"]["reason"])
        assert stubborn_calls == 1
    finally:
        fallback_release.cancel()
        release_stubborn.set()
        for _ in range(50):
            if not k_stubborn._async_can_freeze_inflight.is_set():
                break
            await asyncio.sleep(0.01)


@pytest.mark.asyncio
async def test_standby_pool_ensure_warm_zero_retires_idle_shells_without_closing() -> None:
    pool = StandbyShellPool(max_size=1)
    shell_proc: Any = None
    try:
        assert await pool.ensure_warm(target_size=1) == 1
        assert pool.snapshot()["ready_count"] == 1
        with pool._lock:
            shell_proc = pool._shells[0].process
        assert shell_proc.is_alive() is True
        assert await pool.ensure_warm(target_size=0) == 0
        assert shell_proc.is_alive() is False
        snap = pool.snapshot()
        assert snap["ready_count"] == 0
        assert snap["closed"] is False
    finally:
        if shell_proc is not None and shell_proc.is_alive():
            shell_proc.kill()
            shell_proc.join(timeout=1.0)
        await pool.shutdown(timeout=2.0)


@pytest.mark.asyncio
async def test_tenant_kernel_freeze_requires_async_handler() -> None:
    """Reject sync freeze handlers before execution and allow async callable objects."""
    from plugin.core.tenant_kernel import ensure_async_lifecycle_handler, is_async_lifecycle_handler

    replies: list[dict[str, Any]] = []
    downlink_calls: list[str] = []

    def _make_kernel(hook: Any) -> TenantCommandKernel:
        return TenantCommandKernel(
            plugin_id="freeze_check",
            instance=object(),
            ctx=_DummyCtx(),
            logger=MagicMock(),
            res_sender=type("S", (), {"put": lambda _self, p, timeout=None: replies.append(p)})(),
            events_by_type={"lifecycle": {"freeze": hook}},
            entry_map={},
            entry_meta_map={},
            freezable_keys=[],
            persist_mode="off",
            ui_context_map={},
            executor=MagicMock(),
            run_tasks={},
            iter_methods=lambda _inst: (),
            ui_context_budget_fn=lambda _val: 5.0,
            await_within_budget_fn=_await_within_budget,
            resolve_cancel_run_id_fn=lambda _msg: None,
            resolve_trigger_task_key_fn=lambda _msg: "t",
            persist_state_fn=lambda *_a: asyncio.sleep(0),
            run_with_downlink_fn=lambda aw, label: (downlink_calls.append(label), aw)[1],
            handle_config_update_fn=lambda _msg: asyncio.sleep(0),
            send_control_response_via_thread=False,
        )

    sync_called = False

    def _sync_freeze() -> None:
        nonlocal sync_called
        sync_called = True

    assert is_async_lifecycle_handler(_sync_freeze) is False
    with pytest.raises(TypeError, match="Lifecycle handler 'freeze' must be 'async def'"):
        ensure_async_lifecycle_handler(_sync_freeze, "freeze")

    k_sync = _make_kernel(_sync_freeze)
    keep_running = await k_sync.dispatch_message(CH_CMD, {"type": "FREEZE", "req_id": "frz-sync"})
    assert keep_running is True
    assert sync_called is False
    assert downlink_calls == []
    assert replies[-1]["success"] is False
    assert "Lifecycle handler 'freeze' must be 'async def'" in str(replies[-1]["error"])

    callable_called = False

    class _AsyncCallableFreeze:
        async def __call__(self) -> None:
            nonlocal callable_called
            callable_called = True

    async_callable = _AsyncCallableFreeze()
    assert is_async_lifecycle_handler(async_callable) is True
    k_async = _make_kernel(async_callable)
    keep_running_async = await k_async.dispatch_message(CH_CMD, {"type": "FREEZE", "req_id": "frz-async"})
    assert keep_running_async is False
    assert callable_called is True
    assert downlink_calls == ["lifecycle.freeze"]
    assert replies[-1]["success"] is True



