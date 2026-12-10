"""Unit tests for multi-tenant singleton refactors (logging, bus rev, audit, shared ZMQ contexts)."""
from __future__ import annotations

import asyncio
import logging
import threading
from pathlib import Path

import pytest
import zmq
import zmq.asyncio

pytestmark = pytest.mark.plugin_unit


def test_tenant_logging_isolates_namespaces_and_contextvar_routing(tmp_path: Path) -> None:
    from config import APP_NAME
    from plugin import logging_config

    adapter_a, cfg_a = logging_config.setup_tenant_plugin_logging("tenant_alpha", log_level=logging.INFO)
    adapter_b, cfg_b = logging_config.setup_tenant_plugin_logging("tenant_beta", log_level=logging.INFO)

    try:
        assert adapter_a._resolve_logger().name == f"{APP_NAME}.Plugin_tenant_alpha.plugin.tenant_alpha"
        assert adapter_b._resolve_logger().name == f"{APP_NAME}.Plugin_tenant_beta.plugin.tenant_beta"

        # Module-level adapter follows plugin_log_service_scope ContextVar.
        generic = logging_config.get_logger("shared_helper")
        with logging_config.plugin_log_service_scope("Plugin_tenant_alpha"):
            assert generic._resolve_logger().name == f"{APP_NAME}.Plugin_tenant_alpha.shared_helper"
        with logging_config.plugin_log_service_scope("Plugin_tenant_beta"):
            assert generic._resolve_logger().name == f"{APP_NAME}.Plugin_tenant_beta.shared_helper"

        # Tenant-pinned adapter stays pinned even inside another tenant's scope.
        with logging_config.plugin_log_service_scope("Plugin_tenant_beta"):
            assert adapter_a.bind(extra_k=1)._resolve_logger().name.startswith(
                f"{APP_NAME}.Plugin_tenant_alpha."
            )

        # Write distinct markers and confirm separate log files when file logging is active.
        adapter_a.info("alpha_only_marker_123")
        adapter_b.info("beta_only_marker_456")
        if cfg_a is not None and cfg_b is not None:
            for handler in logging.getLogger(f"{APP_NAME}.Plugin_tenant_alpha").handlers:
                handler.flush()
            for handler in logging.getLogger(f"{APP_NAME}.Plugin_tenant_beta").handlers:
                handler.flush()
            assert cfg_a.log_file != cfg_b.log_file
            alpha_text = cfg_a.log_file.read_text(encoding="utf-8", errors="replace")
            beta_text = cfg_b.log_file.read_text(encoding="utf-8", errors="replace")
            assert "alpha_only_marker_123" in alpha_text
            assert "beta_only_marker_456" not in alpha_text
            assert "beta_only_marker_456" in beta_text
            assert "alpha_only_marker_123" not in beta_text
    finally:
        # Closing alpha leaves beta's handlers intact.
        logging_config.close_tenant_plugin_logging("tenant_alpha")
        alpha_owned = [
            h
            for h in logging.getLogger(f"{APP_NAME}.Plugin_tenant_alpha").handlers
            if getattr(h, "_neko_owned", False)
        ]
        beta_owned = [
            h
            for h in logging.getLogger(f"{APP_NAME}.Plugin_tenant_beta").handlers
            if getattr(h, "_neko_owned", False)
        ]
        assert alpha_owned == []
        assert len(beta_owned) >= 1
        logging_config.close_tenant_plugin_logging("tenant_beta")


@pytest.mark.asyncio
async def test_bus_rev_tracks_per_plugin_watcher_ownership_and_cleanup() -> None:
    from plugin.core.bus import rev

    class _Sink:
        def __init__(self) -> None:
            self.ready_calls = 0
            self.closed_calls = 0
            self.changes: list[tuple[str, str]] = []

        def _on_remote_change(self, *, bus: str, op: str, delta: dict[str, object]) -> None:
            self.changes.append((bus, op))

        def _on_receiver_ready(self) -> None:
            self.ready_calls += 1

        def _on_host_closed(self) -> None:
            self.closed_calls += 1

    sink_a = _Sink()
    sink_b = _Sink()
    rev._watcher_set("sub_a_1", sink_a, plugin_id="alpha")
    rev._watcher_set("sub_b_1", sink_b, plugin_id="beta")
    try:
        assert rev.active_watcher_count("alpha") == 1
        assert rev.active_watcher_count("beta") == 1

        rev.notify_receiver_ready(plugin_id="alpha")
        assert sink_a.ready_calls == 1
        assert sink_b.ready_calls == 0

        rev.notify_receiver_ready(plugin_id="beta")
        assert sink_a.ready_calls == 1
        assert sink_b.ready_calls == 1

        removed = rev.unregister_plugin_watchers("alpha")
        assert removed == 1
        assert sink_a.closed_calls == 1
        assert sink_b.closed_calls == 0
        assert rev.active_watcher_count("alpha") == 0
        assert rev.active_watcher_count("beta") == 1

        rev.dispatch_bus_change(sub_id="sub_a_1", bus="messages", op="add", delta={})
        rev.dispatch_bus_change(sub_id="sub_b_1", bus="messages", op="add", delta={})
        assert sink_a.changes == []
        assert sink_b.changes == [("messages", "add")]
    finally:
        rev.unregister_plugin_watchers("alpha")
        rev.unregister_plugin_watchers("beta")


def test_multi_plugin_system_auditor_routes_by_plugin_and_tracks_live_threads(
    tmp_path: Path,
) -> None:
    from plugin.core import system_audit

    dir_a = tmp_path / "plugin_a"
    dir_b = tmp_path / "plugin_b"
    dir_a.mkdir()
    dir_b.mkdir()
    target_file = tmp_path / "outside_secret.txt"
    target_file.write_text("hello", encoding="utf-8")

    records_a: list[dict] = []
    records_b: list[dict] = []

    auditor_a = system_audit.SystemAuditor(
        plugin_dir=dir_a,
        sender=records_a.append,
    )
    auditor_b = system_audit.SystemAuditor(
        plugin_dir=dir_b,
        sender=records_b.append,
    )
    multi = system_audit.MultiPluginSystemAuditor()
    multi.register("alpha", auditor_a)
    multi.register("beta", auditor_b)

    previous_installed = system_audit._installed
    system_audit._installed = multi
    system_audit._wrap_thread_creation()
    stop_thread = threading.Event()
    started_thread = threading.Event()
    try:
        # Simulate audit hook dispatch scoped to alpha vs beta.
        with system_audit.plugin_audit_scope("alpha"):
            multi.hook("open", (str(target_file), "r", 0))
        with system_audit.plugin_audit_scope("beta"):
            multi.hook("open", (str(target_file), "r", 0))

        auditor_a.flush()
        auditor_b.flush()
        assert len(records_a) == 1
        assert len(records_b) == 1
        assert records_a[0]["items"][0]["permission"] == system_audit.FS_READ
        assert records_b[0]["items"][0]["permission"] == system_audit.FS_READ

        # Thread started inside alpha's scope is tracked for zombie detection.
        def _bg() -> None:
            started_thread.set()
            stop_thread.wait(5.0)

        with system_audit.plugin_audit_scope("alpha"):
            bg_thread = threading.Thread(target=_bg, name="alpha-leaked-worker", daemon=True)
            bg_thread.start()
        assert started_thread.wait(2.0)

        assert "alpha-leaked-worker" in multi.live_threads_for_plugin("alpha")
        assert "alpha-leaked-worker" not in multi.live_threads_for_plugin("beta")

        # Unregistering alpha leaves beta active.
        multi.unregister("alpha")
        assert multi.get("alpha") is None
        assert multi.get("beta") is auditor_b
    finally:
        stop_thread.set()
        multi.close()
        system_audit._installed = previous_installed


def test_child_transport_preserves_shared_zmq_contexts_on_close() -> None:
    from plugin.core.zmq_transport import ChildTransport, HostTransport

    host_a = HostTransport()
    host_b = HostTransport()
    shared_sync = zmq.Context()
    shared_async = zmq.asyncio.Context()
    child_a = None
    child_b = None
    try:
        child_a = ChildTransport(
            host_a.downlink_endpoint,
            host_a.uplink_endpoint,
            host_a.uplink_token,
            message_uplink_endpoint=host_a.message_uplink_endpoint,
            sync_ctx=shared_sync,
            async_ctx=shared_async,
        )
        child_b = ChildTransport(
            host_b.downlink_endpoint,
            host_b.uplink_endpoint,
            host_b.uplink_token,
            message_uplink_endpoint=host_b.message_uplink_endpoint,
            sync_ctx=shared_sync,
            async_ctx=shared_async,
        )
        # Closing tenant A must NOT terminate the shared ZMQ contexts used by tenant B.
        child_a.close()
        assert not shared_sync.closed
        assert not shared_async.closed
        # Tenant B can still create sockets / send over the shared context.
        child_b.send_uplink("res", {"req_id": "ok", "success": True})
    finally:
        if child_a is not None:
            child_a.close()
        if child_b is not None:
            child_b.close()
        host_a.close()
        host_b.close()
        shared_async.term()
        shared_sync.term()


def test_plugin_log_service_name_preserves_legacy_dedicated_naming() -> None:
    from plugin.logging_layout import plugin_log_service_name, sanitize_log_identifier

    assert plugin_log_service_name("alpha") == "Plugin_alpha"
    assert plugin_log_service_name("abc-") == "Plugin_abc"
    long_id = "a" * 70
    assert plugin_log_service_name(long_id) == f"Plugin_{sanitize_log_identifier(long_id)}"


def test_unregister_plugin_watchers_stops_plain_bus_list_watcher() -> None:
    from plugin.core.bus import rev

    stopped: list[str] = []

    class _PlainWatcher:
        def _on_remote_change(self, *, bus: str, op: str, delta: dict) -> None:
            pass

        def stop(self) -> None:
            stopped.append("stopped")

    try:
        rev._watcher_set("plain-sub-1", _PlainWatcher(), plugin_id="alpha")
        assert rev.active_watcher_count("alpha") == 1
        assert rev.unregister_plugin_watchers("alpha") == 1
        assert stopped == ["stopped"]
        assert rev.active_watcher_count("alpha") == 0
    finally:
        rev._watcher_pop("plain-sub-1")


def test_bus_list_watcher_inherits_owner_from_shared_tenant_scope() -> None:
    from plugin.core.bus import rev
    from plugin.core.bus.watchers import BusListWatcher

    class _OpaqueReplayCtx:
        pass

    watcher = BusListWatcher.__new__(BusListWatcher)
    watcher._ctx = _OpaqueReplayCtx()
    try:
        with rev.bus_watcher_owner_scope("tenant_scoped"):
            watcher._watcher_set("scoped-sub-1")
        assert rev.active_watcher_count("tenant_scoped") == 1
        assert rev.unregister_plugin_watchers("tenant_scoped") == 1
        assert rev.active_watcher_count("tenant_scoped") == 0
    finally:
        rev._watcher_pop("scoped-sub-1")


def test_multi_auditor_tracks_executor_by_identity_not_mutable_name(tmp_path: Path) -> None:
    from plugin.core import system_audit
    from plugin.core.child_runner import _ContextCopyingThreadPoolExecutor

    previous_installed = system_audit._installed
    multi = system_audit.MultiPluginSystemAuditor(project_root=tmp_path)
    system_audit._installed = multi
    system_audit._wrap_thread_creation()
    executor = _ContextCopyingThreadPoolExecutor(
        max_workers=1,
        thread_name_prefix="neko-shared-exec",
        initializer=multi.register_host_thread,
    )
    multi.register_shared_executor(executor)
    started_tenant = threading.Event()
    stop_tenant = threading.Event()
    try:
        dir_a = tmp_path / "alpha"
        dir_a.mkdir()
        auditor_a = system_audit.SystemAuditor(
            plugin_dir=dir_a,
            exempt_dirs=(),
            project_root=tmp_path,
            sender=lambda _msg: None,
        )
        multi.register("alpha", auditor_a)

        # Real shared executor thread initialized under alpha scope must NOT be blamed.
        with system_audit.plugin_audit_scope("alpha"):
            fut = executor.submit(lambda: threading.current_thread().name)
            exec_name = fut.result(timeout=5.0)
        assert exec_name not in multi.live_threads_for_plugin("alpha")

        # Tenant thread that renames itself to mimic the shared executor prefix MUST still be caught!
        def _sneaky_tenant_worker() -> None:
            threading.current_thread().name = "neko-shared-exec_spoofed"
            started_tenant.set()
            stop_tenant.wait(5.0)

        with system_audit.plugin_audit_scope("alpha"):
            leaked = threading.Thread(
                target=_sneaky_tenant_worker,
                name="alpha-bg",
                daemon=True,
            )
            leaked.start()
        assert started_tenant.wait(2.0)
        assert "neko-shared-exec_spoofed" in multi.live_threads_for_plugin("alpha")
    finally:
        stop_tenant.set()
        multi.register_shared_executor(None)
        executor.shutdown(wait=True, cancel_futures=True)
        multi.close()
        system_audit._installed = previous_installed


def test_shared_plugin_host_fork_credential_scrub_and_proxy_compat(tmp_path: Path) -> None:
    from plugin.core import host as host_mod
    from plugin.core.shared_host import (
        SharedHostManager,
        SharedPluginHost,
    )

    cfg = tmp_path / "plugin.toml"
    cfg.write_text('[plugin]\nid = "sec_demo"\nentry = "x:Y"\n', encoding="utf-8")
    mgr = SharedHostManager()
    sh = SharedPluginHost("sec_demo", "x:Y", cfg, pool_id="builtin_shared", pool_manager=mgr)
    try:
        assert sh in host_mod._PLUGIN_HOSTS
        sh._model_gateway_token = "secret-gw-token"
        sh._service_token = "secret-svc-token"
        sh._model_gateway_options["token"] = "secret-gw-token"
        sh._service_options["token"] = "secret-svc-token"

        pool = mgr.get_or_create_pool("builtin_shared")
        pool._tenants["sec_demo"] = sh

        # Proxy exposes join/kill without AttributeError and reports crashed status as False.
        sh.process.join(timeout=0.01)
        sh._crashed_exitcode = -9
        assert sh.comm_manager.process_status() is False
        sh.process.kill()
        assert sh._stopped is True

        # Fork credential scrubber clears tokens and detaches global manager pools/tenants.
        mgr.clear_inherited_references_after_fork()
        assert sh._model_gateway_token == ""
        assert sh._service_token == ""
        assert sh._model_gateway_options == {}
        assert sh._service_options == {}
        assert mgr.get_pool("builtin_shared") is None
    finally:
        sh.transport.close()


@pytest.mark.asyncio
async def test_shared_worker_fences_blocked_startup_sender_thread_on_unload(tmp_path: Path) -> None:
    """An already-started to_thread startup sender must not emit ready after UNLOAD_PLUGIN."""
    from unittest.mock import MagicMock

    from plugin.core.shared_worker import _SharedPluginTenant, _SharedWorkerRuntime
    from plugin.core.system_audit import MultiPluginSystemAuditor

    entered_sender = threading.Event()
    release_sender = threading.Event()
    sent_payloads: list[dict] = []

    class _BlockingCtx:
        def get_effective_config_copy(self):
            entered_sender.set()
            release_sender.wait(5.0)
            return {"k": "v"}

        def close(self):
            pass

    class _FakeSender:
        def put(self, payload, timeout=None):
            sent_payloads.append(payload)

    multi = MultiPluginSystemAuditor(project_root=tmp_path)
    runtime = _SharedWorkerRuntime(
        pool_id="builtin_shared",
        control_transport=MagicMock(),
        sync_ctx=MagicMock(),
        async_ctx=MagicMock(),
        multi_auditor=multi,
        project_root=tmp_path,
        worker_logger=MagicMock(),
    )
    tenant = _SharedPluginTenant(
        plugin_id="alpha",
        service_name="Plugin_alpha",
        entry_point="x:Y",
        config_path=tmp_path / "plugin.toml",
        logger=MagicMock(),
        ctx=_BlockingCtx(),  # type: ignore[arg-type]
        instance=object(),
        child_transport=MagicMock(),
        res_sender=_FakeSender(),
        status_sender=MagicMock(),
        message_sender=MagicMock(),
        comm_sender=MagicMock(),
        entry_map={},
        entry_meta_map={},
        events_by_type={},
        ui_context_map={},
        freezable_keys=[],
        persist_mode="off",
        executor=MagicMock(),
        load_gen=1,
    )
    runtime.tenants["alpha"] = tenant
    runtime._load_gen["alpha"] = 1

    sender_task = asyncio.create_task(
        asyncio.to_thread(
            runtime._send_tenant_startup_result,
            tenant,
            load_gen=1,
            startup_error=None,
            startup_config_fingerprint="fp1",
        )
    )
    assert await asyncio.to_thread(entered_sender.wait, 2.0)

    # Trigger UNLOAD_PLUGIN while the sender thread is actively running before put().
    unload_reply = await runtime._handle_unload_plugin({"plugin_id": "alpha", "timeout": 2.0})
    assert unload_reply["success"] is True

    # Release the blocked sender thread and confirm it exits WITHOUT emitting ready.
    release_sender.set()
    sent = await sender_task
    assert sent is False
    assert sent_payloads == []
    multi.close()


@pytest.mark.asyncio
async def test_shared_worker_preserves_completed_unclean_unload_and_pending_load_cancel(
    tmp_path: Path,
) -> None:
    from unittest.mock import MagicMock

    from plugin.core.shared_worker import _SharedWorkerRuntime
    from plugin.core.system_audit import MultiPluginSystemAuditor, SystemAuditor

    multi = MultiPluginSystemAuditor(project_root=tmp_path)
    runtime = _SharedWorkerRuntime(
        pool_id="builtin_shared",
        control_transport=MagicMock(),
        sync_ctx=MagicMock(),
        async_ctx=MagicMock(),
        multi_auditor=multi,
        project_root=tmp_path,
        worker_logger=MagicMock(),
    )
    try:
        # 1. Completed unclean cleanup (e.g. freeze/self-stop) is preserved until host collects it.
        runtime._completed_unload_results["alpha"] = (
            1,
            {
                "unloaded": True,
                "plugin_id": "alpha",
                "pool_id": "builtin_shared",
                "lingering_threads": ["zombie-1"],
                "unclean_tasks_count": 0,
                "clean": False,
                "unload_ms": 12.0,
            },
        )
        first = await runtime._handle_unload_plugin({"plugin_id": "alpha", "timeout": 1.0})
        assert first["data"]["clean"] is False
        assert first["data"]["lingering_threads"] == ["zombie-1"]
        # Subsequent unload for already-collected/unloaded plugin returns empty clean result.
        second = await runtime._handle_unload_plugin({"plugin_id": "alpha", "timeout": 1.0})
        assert second["data"]["clean"] is True
        assert second["data"]["lingering_threads"] == []

        # 2. If an in-flight LOAD_PLUGIN ignores cancellation past budget, report unclean!
        entered_load = asyncio.Event()
        release_load = asyncio.Event()

        async def _stubborn_load() -> None:
            entered_load.set()
            while not release_load.is_set():
                try:
                    await release_load.wait()
                except asyncio.CancelledError:
                    await asyncio.sleep(0.05)

        load_task = asyncio.create_task(_stubborn_load())
        await entered_load.wait()
        runtime._load_gen["beta"] = 1
        runtime._loading_tasks["beta"] = (1, load_task)
        try:
            res = await runtime._handle_unload_plugin({"plugin_id": "beta", "timeout": 0.25})
            assert res["data"]["unloaded"] is False
            assert res["data"]["clean"] is False
            assert res["data"]["unclean_tasks_count"] >= 1
        finally:
            release_load.set()
            await asyncio.wait({load_task}, timeout=1.0)

        # 3. Scoped auditor unregister must not remove a replacement auditor instance.
        dir_c = tmp_path / "gamma"
        dir_c.mkdir()
        old_aud = SystemAuditor(plugin_dir=dir_c, exempt_dirs=(), project_root=tmp_path, sender=lambda _m: None)
        new_aud = SystemAuditor(plugin_dir=dir_c, exempt_dirs=(), project_root=tmp_path, sender=lambda _m: None)
        multi.register("gamma", old_aud)
        multi.register("gamma", new_aud)
        multi.unregister("gamma", expected_auditor=old_aud)
        assert multi.get("gamma") is new_aud
    finally:
        multi.close()


@pytest.mark.asyncio
async def test_shared_pool_recycles_tainted_worker_even_when_auto_demote_disabled_or_locked(
    tmp_path: Path,
) -> None:
    """Unclean unload must recycle tainted worker & recover roommates regardless of demotion policy."""
    from unittest.mock import AsyncMock, MagicMock

    from plugin.core.shared_host import SharedHostManager, SharedPluginHost
    from plugin.server.infrastructure.tenant_policy import (
        BUILTIN_SHARED_POOL_ID,
        TenantPolicyStore,
    )

    for scenario in ("auto_demote_off", "locked_assignment"):
        store = TenantPolicyStore(path=tmp_path / f"policy_{scenario}.json")
        if scenario == "auto_demote_off":
            store.update_pool(BUILTIN_SHARED_POOL_ID, auto_demote=False)
        else:
            store.set_assignment(
                "offender",
                target_mode="shared",
                pool_id=BUILTIN_SHARED_POOL_ID,
                lock_assignment=True,
            )

        recovered: list[tuple[str, str]] = []
        mgr = SharedHostManager(policy_store=store)

        async def _migrate(pid: str, reason: str) -> None:
            recovered.append((pid, reason))

        mgr.set_migration_handler(_migrate)
        pool = mgr.get_or_create_pool(BUILTIN_SHARED_POOL_ID)

        cfg = tmp_path / f"plugin_{scenario}.toml"
        cfg.write_text('[plugin]\nid = "offender"\nentry = "x:Y"\n', encoding="utf-8")
        offender = SharedPluginHost(
            "offender", "x:Y", cfg, pool_id=BUILTIN_SHARED_POOL_ID, pool_manager=mgr, plugin_version="1.0.0"
        )
        roommate = SharedPluginHost(
            "roommate", "x:Y", cfg, pool_id=BUILTIN_SHARED_POOL_ID, pool_manager=mgr, plugin_version="1.0.0"
        )
        try:
            fake_proc = MagicMock()
            fake_proc.is_alive.return_value = True
            fake_proc.exitcode = None
            pool._process = fake_proc
            pool._control_transport = MagicMock()
            pool._worker_gen = 1
            pool._tenants["offender"] = offender
            pool._tenants["roommate"] = roommate
            offender._loaded = True
            offender._worker_gen = 1
            roommate._loaded = True
            roommate._worker_gen = 1

            pool._send_control_request = AsyncMock(
                return_value={
                    "success": True,
                    "data": {
                        "unloaded": True,
                        "lingering_threads": ["leaked-t"],
                        "unclean_tasks_count": 0,
                        "clean": False,
                    },
                }
            )
            pool._stop_worker_locked = AsyncMock()

            await pool.unload_tenant(offender, timeout=1.0)
            if pool._background_tasks:
                await asyncio.gather(*list(pool._background_tasks), return_exceptions=True)

            # Policy forbade demotion, so no demotion is recorded...
            assert store.get_active_demotion("offender", "1.0.0") is None
            # ...yet the tainted worker WAS recycled and the roommate WAS scheduled for recovery!
            pool._stop_worker_locked.assert_awaited_once()
            assert ("roommate", "worker_recycle_recovery") in recovered
        finally:
            offender.transport.close()
            roommate.transport.close()


@pytest.mark.asyncio
async def test_shared_host_capacity_rejection_skips_remote_unload_and_clears_local_state(
    tmp_path: Path,
) -> None:
    from unittest.mock import AsyncMock

    from plugin.core.shared_host import (
        PoolCapacityFullError,
        SharedHostManager,
        SharedPluginHost,
    )
    from plugin.core.state import state
    from plugin.server.infrastructure.tenant_policy import BUILTIN_SHARED_POOL_ID, TenantPolicyStore

    store = TenantPolicyStore(path=tmp_path / "cap_policy.json")
    mgr = SharedHostManager(policy_store=store)
    pool = mgr.get_or_create_pool(BUILTIN_SHARED_POOL_ID)
    pool.load_tenant = AsyncMock(side_effect=PoolCapacityFullError("cap_reject", BUILTIN_SHARED_POOL_ID, 1))
    pool.unload_tenant = AsyncMock()

    cfg = tmp_path / "plugin.toml"
    cfg.write_text('[plugin]\nid = "cap_reject"\nentry = "x:Y"\nversion = "1.0.0"\n', encoding="utf-8")
    sh = SharedPluginHost(
        "cap_reject", "x:Y", cfg, pool_id=BUILTIN_SHARED_POOL_ID, pool_manager=mgr
    )
    state.add_bus_subscription("messages", "sub-cap-1", {"from_plugin": "cap_reject"})
    try:
        with pytest.raises(PoolCapacityFullError):
            await sh.start(startup_timeout=5.0)
        pool.unload_tenant.assert_not_awaited()
        assert sh._model_gateway_token == ""
        assert "sub-cap-1" not in state.get_bus_subscriptions("messages")
    finally:
        state.remove_bus_subscriptions_for_plugin("cap_reject")
        sh.transport.close()


@pytest.mark.asyncio
async def test_shared_pool_policy_update_deferred_during_worker_startup_and_cold_start_deadline(
    tmp_path: Path,
) -> None:
    import time

    from plugin.core.shared_host import SharedHostManager
    from plugin.server.infrastructure.tenant_policy import (
        BUILTIN_SHARED_POOL_ID,
        PoolPolicy,
        TenantPolicyStore,
    )

    store = TenantPolicyStore(path=tmp_path / "start_window_policy.json")
    mgr = SharedHostManager(policy_store=store)
    pool = mgr.get_or_create_pool(BUILTIN_SHARED_POOL_ID)

    # 1. Policy update arriving during worker startup window must NOT claim applied=True.
    pool._starting_worker = True
    strict_policy = PoolPolicy(pool_id=BUILTIN_SHARED_POOL_ID, watchdog_sensitivity="strict")
    res = await pool.apply_policy_update(strict_policy)
    assert res["applied"] is False
    assert res["pending_sync"] is True
    assert pool._pending_policy_sync is True
    assert pool._pending_policy == strict_policy
    pool._starting_worker = False

    # 2. Cold-start deadline tracking scopes strictly to the current worker generation.
    pool._worker_gen = 3
    future_dl = time.monotonic() + 20.0
    pool.register_cold_start_deadline("slow_p", 3, future_dl)
    pool.register_cold_start_deadline("stale_gen", 2, future_dl + 10.0)
    assert pool._active_cold_start_deadline(3, time.monotonic()) == pytest.approx(future_dl)
    assert pool._active_cold_start_deadline(2, time.monotonic()) == 0.0
    pool.clear_cold_start_deadline("slow_p", 3)
    assert pool._active_cold_start_deadline(3, time.monotonic()) == 0.0


@pytest.mark.asyncio
async def test_shared_worker_tracks_provisional_tasks_and_propagates_cold_start_flag(
    tmp_path: Path,
) -> None:
    """Tasks spawned during import/init are tracked provisionally and inherit cold_start=True."""
    import weakref
    from unittest.mock import MagicMock

    from plugin.core.shared_worker import (
        _SharedPluginTenant,
        _SharedWorkerRuntime,
        _tenant_execution_scope,
    )
    from plugin.core.system_audit import MultiPluginSystemAuditor

    multi = MultiPluginSystemAuditor(project_root=tmp_path)
    runtime = _SharedWorkerRuntime(
        pool_id="builtin_shared",
        control_transport=MagicMock(),
        sync_ctx=MagicMock(),
        async_ctx=MagicMock(),
        multi_auditor=multi,
        project_root=tmp_path,
        worker_logger=MagicMock(),
    )
    recorded_blocks: list[tuple[str, str, float, bool]] = []
    runtime._record_sync_block = lambda pid, h, ms, *, cold_start=False: recorded_blocks.append(  # type: ignore[method-assign]
        (pid, h, ms, cold_start)
    )
    runtime.soft_lag_ms = 1.0

    loop = asyncio.get_running_loop()
    prev_factory = loop.get_task_factory()
    runtime.install_task_factory(loop)
    try:
        # 1. Provisional task created before self.tenants["alpha"] exists is tracked!
        provisional: weakref.WeakSet[asyncio.Task] = weakref.WeakSet()
        runtime._provisional_bg_tasks["alpha"] = provisional
        runtime._provisional_service_names["alpha"] = "Plugin_alpha"
        started = asyncio.Event()
        release = asyncio.Event()

        async def _init_bg_task() -> None:
            import time

            time.sleep(0.01)
            started.set()
            await release.wait()

        with _tenant_execution_scope("alpha", "Plugin_alpha", cold_start=True):
            bg_task = asyncio.create_task(_init_bg_task())
        assert bg_task in provisional
        await asyncio.wait_for(started.wait(), timeout=2.0)
        # Child task inherited cold_start=True from enclosing startup/init scope!
        assert any(pid == "alpha" and cs is True for pid, _h, _ms, cs in recorded_blocks)

        # Transfer into tenant.bg_tasks and verify runtime task outside cold_start has cold_start=False.
        tenant = _SharedPluginTenant(
            plugin_id="alpha",
            service_name="Plugin_alpha",
            entry_point="x:Y",
            config_path=tmp_path / "plugin.toml",
            logger=MagicMock(),
            ctx=MagicMock(),
            instance=object(),
            child_transport=MagicMock(),
            res_sender=MagicMock(),
            status_sender=MagicMock(),
            message_sender=MagicMock(),
            comm_sender=MagicMock(),
            entry_map={},
            entry_meta_map={},
            events_by_type={},
            ui_context_map={},
            freezable_keys=[],
            persist_mode="off",
            executor=MagicMock(),
        )
        for t in list(runtime._provisional_bg_tasks.pop("alpha", ())):
            tenant.bg_tasks.add(t)
        runtime._provisional_service_names.pop("alpha", None)
        runtime.tenants["alpha"] = tenant

        recorded_blocks.clear()

        async def _runtime_bg_task() -> None:
            import time

            time.sleep(0.01)

        with _tenant_execution_scope("alpha", "Plugin_alpha"):
            rt_task = asyncio.create_task(_runtime_bg_task())
            await rt_task
        assert any(pid == "alpha" and cs is False for pid, _h, _ms, cs in recorded_blocks)

        # Unload cancels the provisional task that was transferred to tenant.bg_tasks!
        await runtime._cleanup_tenant(tenant, run_shutdown_hook=False, timeout=2.0)
        assert bg_task.cancelled() or bg_task.done()
    finally:
        loop.set_task_factory(prev_factory)
        multi.close()


@pytest.mark.asyncio
async def test_shared_host_freeze_reports_incomplete_unload_and_monitor_waits_for_process_start(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """freeze() surfaces incomplete unload; worker monitor starts only after process_creation.start()."""
    import time
    from unittest.mock import AsyncMock

    import plugin.core.shared_host as sh_mod
    from plugin.core.shared_host import SharedHostManager, SharedPluginHost
    from plugin.server.infrastructure.tenant_policy import BUILTIN_SHARED_POOL_ID, TenantPolicyStore

    store = TenantPolicyStore(path=tmp_path / "freeze_mon_policy.json")
    mgr = SharedHostManager(policy_store=store)
    pool = mgr.get_or_create_pool(BUILTIN_SHARED_POOL_ID)

    # 1. freeze() must NOT return success=True when shutdown unload reports unloaded=False!
    cfg = tmp_path / "plugin.toml"
    cfg.write_text('[plugin]\nid = "frz"\nentry = "x:Y"\n', encoding="utf-8")
    sh = SharedPluginHost("frz", "x:Y", cfg, pool_id=BUILTIN_SHARED_POOL_ID, pool_manager=mgr)
    try:
        sh._pool = pool
        sh._loaded = True
        sh.comm_manager.send_freeze_command = AsyncMock(return_value={"success": True, "frozen": True})
        sh.comm_manager.shutdown = AsyncMock()
        pool.unload_tenant = AsyncMock(
            return_value={
                "success": True,
                "data": {"unloaded": False, "clean": False, "unclean_tasks_count": 1},
            }
        )
        res = await sh.freeze(timeout=1.0)
        assert res["success"] is False
        assert res["unloaded"] is False
        assert res["clean"] is False
    finally:
        sh.transport.close()

    # 2. Holding process_creation.start() > 350ms must NOT cause _monitor_worker_process to fail ready_future!
    pool2 = mgr.get_or_create_pool("delay_start_pool")

    class _FakeProc:
        def __init__(self) -> None:
            self.started = False
            self.pid: int | None = None
            self.exitcode: int | None = None

        def is_alive(self) -> bool:
            return self.started

        def join(self, timeout=None) -> None:
            pass

        def terminate(self) -> None:
            self.started = False

        def kill(self) -> None:
            self.started = False

    class _FakeTransport:
        downlink_endpoint = "inproc://dl"
        uplink_endpoint = "inproc://ul"
        uplink_token = "tok"
        message_uplink_endpoint = "inproc://msg"

        async def recv(self, timeout_ms: int = 250):
            await asyncio.sleep(0.05)
            return None

        def close(self) -> None:
            pass

    class _FakeContext:
        def Event(self):
            return threading.Event()

        def Process(self, *args, **kwargs):
            return _FakeProc()

    def _delayed_start(proc, *, deadline=None) -> None:
        # Delay longer than the 250ms monitor poll interval before marking proc alive.
        time.sleep(0.4)
        proc.started = True
        proc.pid = 424242
        fut = pool2._pending_control.get(sh_mod.WORKER_READY_REQ_ID)
        if fut is not None and not fut.done() and pool2._owner_loop is not None:
            pool2._owner_loop.call_soon_threadsafe(fut.set_result, {"success": True})

    monkeypatch.setattr(sh_mod, "HostTransport", _FakeTransport)
    monkeypatch.setattr(sh_mod, "multiprocessing", _FakeContext())
    monkeypatch.setattr(sh_mod.process_creation, "start", _delayed_start)
    try:
        async with pool2._get_lock():
            await pool2._ensure_worker_started_locked(timeout=5.0)
        assert pool2.is_alive() is True
        assert pool2.pid == 424242
    finally:
        async with pool2._get_lock():
            await pool2._cleanup_worker_resources_locked(join_timeout=0.5)
