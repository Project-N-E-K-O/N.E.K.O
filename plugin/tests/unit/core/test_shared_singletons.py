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
    from plugin.core.system_audit import MultiPluginSystemAuditor, SystemAuditor, SystemAuditor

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
    # Tag own subscription with this host instance, plus a newer host's subscription that MUST survive!
    state.add_bus_subscription(
        "messages",
        "sub-cap-1",
        {"from_plugin": "cap_reject", "host_instance_id": sh._host_instance_id},
    )
    state.add_bus_subscription(
        "messages",
        "sub-cap-newer-host",
        {"from_plugin": "cap_reject", "host_instance_id": "newer-host-instance"},
    )
    try:
        with pytest.raises(PoolCapacityFullError):
            await sh.start(startup_timeout=5.0)
        pool.unload_tenant.assert_not_awaited()
        assert sh._model_gateway_token == ""
        subs = state.get_bus_subscriptions("messages")
        assert "sub-cap-1" not in subs
        assert "sub-cap-newer-host" in subs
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
    assert pool._pending_policy == (pool._policy_sync_version, strict_policy)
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
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Real _handle_load_plugin transfers init tasks to tenant.bg_tasks and drops cold_start after startup."""
    import sys
    import time
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    from plugin._types.events import EVENT_META_ATTR
    import plugin.core.shared_worker as sw_mod
    from plugin.core.shared_worker import _SharedWorkerRuntime
    from plugin.core.system_audit import MultiPluginSystemAuditor

    def _sync_block_10ms() -> None:
        time.sleep(0.01)

    pdir = tmp_path / "prov_demo"
    pdir.mkdir()
    toml_path = pdir / "plugin.toml"
    toml_path.write_text(
        '[plugin]\nid = "prov_demo"\nversion = "1.0.0"\nentry = "prov_demo_mod:DemoPlugin"\n',
        encoding="utf-8",
    )

    spawned_tasks: list[asyncio.Task] = []
    step1_done = asyncio.Event()
    step_gate = asyncio.Event()
    step_done = asyncio.Event()
    shutdown_spawned: list[asyncio.Task] = []
    startup_hook_ran = False

    class _DemoPlugin:
        def __init__(self, ctx) -> None:
            self.ctx = ctx

            async def _long_lived_init_task() -> None:
                # Step 1 runs during cold-start phase.
                _sync_block_10ms()
                step1_done.set()
                await step_gate.wait()
                # Step 2 runs AFTER startup completed -> must use runtime cold_start=False!
                _sync_block_10ms()
                step_done.set()
                await asyncio.sleep(60.0)

            spawned_tasks.append(asyncio.create_task(_long_lived_init_task()))

        async def _wait_init_step1(self) -> None:
            nonlocal startup_hook_ran
            await asyncio.wait_for(step1_done.wait(), timeout=2.0)
            startup_hook_ran = True

        setattr(_wait_init_step1, EVENT_META_ATTR, SimpleNamespace(event_type="lifecycle", id="startup"))

    class _FakeMod:
        DemoPlugin = _DemoPlugin

    class _FakeSender:
        def put(self, *_a, **_k) -> None:
            pass

        def put_nowait(self, *_a, **_k) -> None:
            pass

    class _FakeTransport:
        def channel_sender(self, _ch: str):
            return _FakeSender()

        async def recv_downlink(self, timeout_ms: int = 50):
            await asyncio.sleep(0.05)
            return None

        def close(self) -> None:
            pass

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

    monkeypatch.setattr(sw_mod, "ChildTransport", lambda *a, **k: _FakeTransport())
    monkeypatch.setattr(sw_mod, "_import_plugin_module", lambda *a, **k: _FakeMod)
    monkeypatch.setattr(sw_mod, "_prepare_child_current_plugin_import_root", lambda *a, **k: None)
    monkeypatch.setattr(sw_mod, "normalize_plugin_entry_point", lambda ep, **k: ep)
    monkeypatch.setattr(sw_mod, "setup_tenant_plugin_logging", lambda pid: (MagicMock(), None))
    monkeypatch.setattr(sw_mod, "close_tenant_plugin_logging", lambda pid: None)
    monkeypatch.setattr(sw_mod, "evict_cached_plugin_modules", lambda pid: None)

    loop = asyncio.get_running_loop()
    prev_factory = loop.get_task_factory()
    runtime.install_task_factory(loop)
    try:
        # 1. Exercise real _handle_load_plugin activation path!
        res = await runtime._handle_load_plugin(
            {
                "plugin_id": "prov_demo",
                "entry_point": "prov_demo_mod:DemoPlugin",
                "config_path": str(toml_path),
                "downlink_endpoint": "inproc://dl",
                "uplink_endpoint": "inproc://ul",
                "uplink_token": "tok",
                "message_uplink_endpoint": "inproc://msg",
                "startup_options": {"initial_config": {}, "initial_config_rev": 1},
            }
        )
        assert res["success"] is True
        tenant = runtime.tenants["prov_demo"]
        assert len(spawned_tasks) == 1
        init_task = spawned_tasks[0]
        # Production load code transferred init_task into tenant.bg_tasks automatically!
        assert init_task in tenant.bg_tasks

        # Wait for startup task to complete (clearing _cold_start_gens["prov_demo"]).
        assert tenant.startup_task is not None
        await asyncio.wait_for(tenant.startup_task, timeout=5.0)
        assert "prov_demo" not in runtime._cold_start_gens

        # Step 1 of _long_lived_init_task completed BEFORE startup finished (cold_start=True).
        assert startup_hook_ran is True
        assert step1_done.is_set()
        assert any(
            pid == "prov_demo" and "_long_lived_init_task" in h and cs is True
            for pid, h, _ms, cs in recorded_blocks
        )
        recorded_blocks.clear()
        step_gate.set()
        await asyncio.wait_for(step_done.wait(), timeout=2.0)
        # Step 2 of the SAME long-lived task switched dynamically to cold_start=False!
        assert any(
            pid == "prov_demo" and "_long_lived_init_task" in h and cs is False
            for pid, h, _ms, cs in recorded_blocks
        )

        # Attach a shutdown hook that spawns a background task and verify unload cancels it too!
        async def _shutdown_hook() -> None:
            async def _hook_bg() -> None:
                await asyncio.sleep(60.0)

            shutdown_spawned.append(asyncio.create_task(_hook_bg()))

        tenant.events_by_type.setdefault("lifecycle", {})["shutdown"] = _shutdown_hook

        unload_res = await runtime._handle_unload_plugin({"plugin_id": "prov_demo", "timeout": 2.0})
        assert unload_res["data"]["clean"] is True
        assert init_task.cancelled() or init_task.done()
        assert len(shutdown_spawned) == 1
        assert shutdown_spawned[0].cancelled() or shutdown_spawned[0].done()
    finally:
        sys.modules.pop("prov_demo_mod", None)
        loop.set_task_factory(prev_factory)
        multi.close()


@pytest.mark.asyncio
async def test_shared_host_freeze_reports_incomplete_unload_and_monitor_waits_for_process_start(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """freeze() surfaces incomplete/unconfirmed unload; monitor waits for process_creation.start()."""
    import time
    from unittest.mock import AsyncMock

    import plugin.core.shared_host as sh_mod
    from plugin.core.shared_host import SharedHostManager, SharedPluginHost
    from plugin.server.infrastructure.tenant_policy import BUILTIN_SHARED_POOL_ID, TenantPolicyStore

    store = TenantPolicyStore(path=tmp_path / "freeze_mon_policy.json")
    mgr = SharedHostManager(policy_store=store)
    pool = mgr.get_or_create_pool(BUILTIN_SHARED_POOL_ID)

    # 1. freeze() must NOT return success=True when unload reports unloaded=False OR returns None!
    cfg = tmp_path / "plugin.toml"
    cfg.write_text('[plugin]\nid = "frz"\nentry = "x:Y"\n', encoding="utf-8")
    for unload_ret in (
        {"success": True, "data": {"unloaded": False, "clean": False, "unclean_tasks_count": 1}},
        None,
    ):
        sh = SharedPluginHost("frz", "x:Y", cfg, pool_id=BUILTIN_SHARED_POOL_ID, pool_manager=mgr)
        try:
            sh._pool = pool
            sh._loaded = True
            sh.comm_manager.send_freeze_command = AsyncMock(return_value={"success": True, "frozen": True})
            sh.comm_manager.shutdown = AsyncMock()
            pool.unload_tenant = AsyncMock(return_value=unload_ret)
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
        def get_start_method(self) -> str:
            return "spawn"

        def get_context(self, _method: str):
            return self

        def Event(self):
            return threading.Event()

        def Process(self, *args, **kwargs):
            return _FakeProc()

    def _delayed_start(proc, *, deadline=None, cancel_event=None) -> None:
        del cancel_event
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


@pytest.mark.asyncio
async def test_startup_cancel_before_ready_cross_loop_and_deadline_enforcement(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cancel before WORKER_READY releases slot/worker; cross-loop cancel settles; original deadline blocks LOAD_PLUGIN."""
    import time
    from unittest.mock import AsyncMock

    import plugin.core.shared_host as sh_mod
    from plugin.core.shared_host import SharedHostManager, SharedPluginHost
    from plugin.server.infrastructure.tenant_policy import TenantPolicyStore

    store = TenantPolicyStore(path=tmp_path / "cancel_policy.json")
    store.create_pool(pool_id="cap1_pool", max_plugins=1)
    mgr = SharedHostManager(policy_store=store)
    pool = mgr.get_or_create_pool("cap1_pool")

    cfg = tmp_path / "plugin.toml"
    cfg.write_text('[plugin]\nid = "c1"\nentry = "x:Y"\n', encoding="utf-8")

    # 1. Cancel while worker started and waiting for WORKER_READY -> slot revoked & unready worker stopped without UNLOAD_PLUGIN.
    ready_entered = asyncio.Event()
    stopped_workers: list[bool] = []
    sent_commands: list[str] = []

    async def _slow_ensure_worker(*, timeout: float, incoming_plugin_id: str | None = None) -> None:
        pool._worker_gen += 1
        ready_entered.set()
        await asyncio.sleep(30.0)

    async def _fake_stop(*, timeout: float) -> bool:
        stopped_workers.append(True)
        return True

    async def _fake_send(cmd_type: str, payload: dict, *, timeout: float = 5.0) -> dict:
        sent_commands.append(cmd_type)
        return {"success": True}

    monkeypatch.setattr(pool, "_ensure_worker_started_locked", _slow_ensure_worker)
    monkeypatch.setattr(pool, "_stop_worker_locked", _fake_stop)
    monkeypatch.setattr(pool, "_send_control_request", _fake_send)

    host1 = SharedPluginHost("c1", "x:Y", cfg, pool_id="cap1_pool", pool_manager=mgr)
    host1.comm_manager.start = AsyncMock()
    host1.comm_manager.prepare_startup_wait = AsyncMock()
    host1.comm_manager.shutdown = AsyncMock()
    monkeypatch.setattr(host1, "_prepare_startup_config_snapshot", lambda: ({}, 1, "fp"))

    task = asyncio.create_task(host1.start(startup_timeout=5.0))
    await asyncio.wait_for(ready_entered.wait(), timeout=2.0)
    assert "c1" in pool._pending_admissions
    assert "c1" in pool.member_plugin_ids()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert "c1" not in pool._pending_admissions
    assert "c1" not in pool._tenants
    assert stopped_workers  # Empty unready worker was stopped.
    assert "UNLOAD_PLUGIN" not in sent_commands
    assert "LOAD_PLUGIN" not in sent_commands

    # 2. Original startup_deadline respected: worker takes 0.25s when only 0.12s left -> TimeoutError BEFORE LOAD_PLUGIN.
    from plugin._types.exceptions import PluginLifecycleError

    sent_commands.clear()
    ensure_called = False

    async def _exceed_deadline_ensure(*, timeout: float, incoming_plugin_id: str | None = None) -> None:
        nonlocal ensure_called
        ensure_called = True
        pool._worker_gen += 1
        await asyncio.sleep(0.25)

    monkeypatch.setattr(pool, "_ensure_worker_started_locked", _exceed_deadline_ensure)
    host2 = SharedPluginHost("c2", "x:Y", cfg, pool_id="cap1_pool", pool_manager=mgr)
    host2.comm_manager.start = AsyncMock()
    host2.comm_manager.prepare_startup_wait = AsyncMock()
    host2.comm_manager.shutdown = AsyncMock()
    monkeypatch.setattr(host2, "_prepare_startup_config_snapshot", lambda: ({}, 1, "fp"))
    try:
        with pytest.raises(PluginLifecycleError) as exc_info:
            await host2.start(startup_timeout=0.12)
        assert ensure_called is True
        assert isinstance(exc_info.value.__cause__, TimeoutError)
        assert "startup timed out after" in str(exc_info.value)
        assert "startup deadline expired" in str(exc_info.value.__cause__)
        assert "LOAD_PLUGIN" not in sent_commands
        assert host2._remote_load_dispatched is False
        assert "c2" not in pool._tenants
    finally:
        host2.transport.close()

    # 3. Cross-loop cancellation waits for owner-loop coroutine to settle before returning.
    owner_loop = asyncio.new_event_loop()
    owner_ready = threading.Event()
    owner_settled = threading.Event()

    def _sync_owner_settle_delay() -> None:
        time.sleep(0.05)

    def _run_owner() -> None:
        asyncio.set_event_loop(owner_loop)
        owner_ready.set()
        owner_loop.run_forever()

    owner_thread = threading.Thread(target=_run_owner, daemon=True)
    owner_thread.start()
    owner_ready.wait(timeout=2.0)
    try:
        pool_xl = mgr.get_or_create_pool("xloop_pool")
        pool_xl._owner_loop = owner_loop
        coro_started = threading.Event()

        async def _owner_coro() -> None:
            coro_started.set()
            try:
                await asyncio.sleep(30.0)
            finally:
                # Delay slightly inside owner finally so caller MUST wait for settlement.
                _sync_owner_settle_delay()
                owner_settled.set()

        caller_task = asyncio.create_task(pool_xl._run_on_owner_loop(_owner_coro))
        assert await asyncio.to_thread(coro_started.wait, 2.0)
        caller_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await caller_task
        # Owner coroutine already finished its cleanup before caller resumed!
        assert owner_settled.is_set()
    finally:
        owner_loop.call_soon_threadsafe(owner_loop.stop)
        owner_thread.join(timeout=2.0)
        owner_loop.close()

    # 4. Real _ensure_worker_started_locked cancellation during process_creation.start():
    #    (a) queued creation cancelled via cancel_event before proc.start();
    #    (b) in-flight proc.start() waited on shielded and then reaped so no worker leaks!
    class _TrackedProc:
        def __init__(self, *, enter_ev: threading.Event, release_ev: threading.Event | None = None) -> None:
            self._enter_ev = enter_ev
            self._release_ev = release_ev
            self.started = False
            self.terminated = False
            self.pid: int | None = None
            self.exitcode: int | None = None

        def start(self) -> None:
            self._enter_ev.set()
            if self._release_ev is not None:
                self._release_ev.wait(timeout=5.0)
            self.started = True
            self.pid = 77777

        def is_alive(self) -> bool:
            return self.started and not self.terminated

        def join(self, timeout=None) -> None:
            pass

        def terminate(self) -> None:
            self.terminated = True
            self.exitcode = -15

        def kill(self) -> None:
            self.terminated = True
            self.exitcode = -9

    class _MinTransport:
        downlink_endpoint = "inproc://dl"
        uplink_endpoint = "inproc://ul"
        uplink_token = "tok"
        message_uplink_endpoint = "inproc://msg"

        async def recv(self, timeout_ms: int = 250):
            await asyncio.sleep(0.05)
            return None

        def close(self) -> None:
            pass

    def _make_ctx(proc_obj: _TrackedProc):
        class _Ctx:
            def get_start_method(self) -> str:
                return "spawn"

            def get_context(self, _m: str):
                return self

            def Event(self):
                return threading.Event()

            def Process(self, *args, **kwargs):
                return proc_obj

        return _Ctx()

    monkeypatch.setattr(sh_mod, "HostTransport", _MinTransport)

    # 4a: Hold real process_creation._creation_lock so worker launch queues, then cancel -> never launches!
    pool_q = mgr.get_or_create_pool("queued_cancel_pool")
    q_enter = threading.Event()
    q_proc = _TrackedProc(enter_ev=q_enter)
    monkeypatch.setattr(sh_mod, "multiprocessing", _make_ctx(q_proc))
    lock_held = threading.Event()
    lock_release = threading.Event()

    def _occupy_creation_lock() -> None:
        with sh_mod.process_creation._creation_lock:
            lock_held.set()
            lock_release.wait(timeout=5.0)

    holder = threading.Thread(target=_occupy_creation_lock, daemon=True)
    holder.start()
    assert await asyncio.to_thread(lock_held.wait, 2.0)
    try:
        async def _boot_queued() -> None:
            async with pool_q._get_lock():
                await pool_q._ensure_worker_started_locked(timeout=5.0)

        t_q = asyncio.create_task(_boot_queued())
        await asyncio.sleep(0.08)
        t_q.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t_q
        assert q_proc.started is False
        assert pool_q._process is None
    finally:
        lock_release.set()
        holder.join(timeout=2.0)

    # 4b: Cancellation arrives AFTER proc.start() begins -> waits shielded for proc.start() and reaps proc!
    pool_inf = mgr.get_or_create_pool("inflight_cancel_pool")
    inf_enter = threading.Event()
    inf_release = threading.Event()
    inf_proc = _TrackedProc(enter_ev=inf_enter, release_ev=inf_release)
    monkeypatch.setattr(sh_mod, "multiprocessing", _make_ctx(inf_proc))

    async def _boot_inflight() -> None:
        async with pool_inf._get_lock():
            await pool_inf._ensure_worker_started_locked(timeout=5.0)

    t_inf = asyncio.create_task(_boot_inflight())
    assert await asyncio.to_thread(inf_enter.wait, 2.0)
    t_inf.cancel()
    await asyncio.sleep(0.05)
    # Still waiting shielded for proc.start() to complete before cleanup can drop handle!
    assert not t_inf.done()
    inf_release.set()
    with pytest.raises(asyncio.CancelledError):
        await t_inf
    assert inf_proc.started is True
    assert inf_proc.terminated is True
    assert inf_proc.is_alive() is False
    assert pool_inf._process is None


@pytest.mark.asyncio
async def test_stale_policy_sync_failure_and_stubborn_worker_freeze_and_version_strikes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Stale policy failure cannot revert confirmed newer policy; stubborn worker fails freeze; strikes scope to version."""
    from unittest.mock import AsyncMock, MagicMock

    from plugin.core.shared_host import SharedHostManager, SharedPluginHost
    from plugin.server.infrastructure.tenant_policy import (
        BUILTIN_SHARED_POOL_ID,
        WATCHDOG_THRESHOLDS,
        PoolPolicy,
        TenantPolicyStore,
    )

    store = TenantPolicyStore(path=tmp_path / "policy_edge.json")
    mgr = SharedHostManager(policy_store=store)
    pool = mgr.get_or_create_pool(BUILTIN_SHARED_POOL_ID)

    # 1. Stale Policy A failure must NOT overwrite confirmed Policy B.
    class _AliveProc:
        exitcode = None
        pid = 111

        def is_alive(self) -> bool:
            return True

    pool._process = _AliveProc()
    pool._control_transport = MagicMock()
    a_entered = asyncio.Event()
    a_release = asyncio.Event()
    strict_severe = float(WATCHDOG_THRESHOLDS["strict"]["severe_block_ms"])

    async def _send_policy(cmd_type: str, payload: dict, *, timeout: float = 3.0) -> dict:
        assert cmd_type == "SET_WATCHDOG_CONFIG"
        if payload["severe_block_ms"] == strict_severe:  # strict (Policy A)
            a_entered.set()
            await a_release.wait()
            raise asyncio.TimeoutError("stale A timed out")
        return {"success": True}  # relaxed (Policy B) succeeds immediately

    monkeypatch.setattr(pool, "_send_control_request", _send_policy)
    pol_a = PoolPolicy(pool_id=BUILTIN_SHARED_POOL_ID, watchdog_sensitivity="strict")
    pol_b = PoolPolicy(pool_id=BUILTIN_SHARED_POOL_ID, watchdog_sensitivity="relaxed")

    task_a = asyncio.create_task(pool._apply_policy_update_on_owner_loop(pol_a))
    await asyncio.wait_for(a_entered.wait(), timeout=2.0)
    res_b = await pool._apply_policy_update_on_owner_loop(pol_b)
    assert res_b["applied"] is True
    assert pool._effective_sensitivity == "relaxed"
    assert pool._pending_policy_sync is False

    a_release.set()
    res_a = await task_a
    assert res_a["applied"] is False
    # Policy B MUST remain confirmed and NOT overwritten by stale A!
    assert pool._pending_policy_sync is False
    assert pool._pending_policy is None
    assert pool._effective_sensitivity == "relaxed"

    # 2. Stubborn worker whose terminate/kill fails -> handle retained & freeze() returns success=False.
    pool_stub = mgr.get_or_create_pool("stubborn_pool")

    class _StubbornProc:
        exitcode = None
        pid = 222

        def is_alive(self) -> bool:
            return True

        def join(self, timeout=None) -> None:
            pass

        def terminate(self) -> None:
            raise PermissionError("access denied")

        def kill(self) -> None:
            raise PermissionError("access denied")

    stub_proc = _StubbornProc()
    pool_stub._process = stub_proc
    pool_stub._control_transport = MagicMock()
    pool_stub._worker_gen = 1

    async def _fail_unload(cmd_type: str, payload: dict, *, timeout: float = 3.0) -> dict:
        raise asyncio.TimeoutError("unload timed out")

    monkeypatch.setattr(pool_stub, "_send_control_request", _fail_unload)
    cfg = tmp_path / "plugin.toml"
    cfg.write_text('[plugin]\nid = "st"\nentry = "x:Y"\n', encoding="utf-8")
    sh = SharedPluginHost("st", "x:Y", cfg, pool_id="stubborn_pool", pool_manager=mgr)
    try:
        sh._pool = pool_stub
        sh._loaded = True
        sh._worker_gen = 1
        pool_stub._tenants["st"] = sh
        sh.comm_manager.send_freeze_command = AsyncMock(return_value={"success": True, "frozen": True})
        sh.comm_manager.shutdown = AsyncMock()
        freeze_res = await sh.freeze(timeout=0.3)
        assert freeze_res["success"] is False
        assert freeze_res["unloaded"] is False
        # Handle is retained on the pool for subsequent reclamation!
        assert pool_stub._process is stub_proc
    finally:
        pool_stub._process = None
        sh.transport.close()

    # 3. Crash-suspect strikes are scoped to plugin_version (upgrading resets strikes).
    pool_v = mgr.get_or_create_pool("ver_strike_pool")
    h1_v1 = SharedPluginHost("plug_u", "x:Y", cfg, pool_id="ver_strike_pool", pool_manager=mgr, plugin_version="1.0.0")
    h_roommate = SharedPluginHost("roommate", "x:Y", cfg, pool_id="ver_strike_pool", pool_manager=mgr, plugin_version="1.0.0")
    h1_v2 = SharedPluginHost("plug_u", "x:Y", cfg, pool_id="ver_strike_pool", pool_manager=mgr, plugin_version="2.0.0")
    try:
        h1_v1._in_flight_count = 1
        h1_v2._in_flight_count = 1
        await pool_v._finalize_worker_crash_handoff([h1_v1, h_roommate], exitcode=-11)
        assert pool_v._crash_strikes.get(("plug_u", "1.0.0")) == 1
        assert store.get_active_demotion("plug_u", current_version="1.0.0") is None

        # Upgraded to 2.0.0: first crash on 2.0.0 must be strike 1 (NOT 2 -> no demotion yet!).
        await pool_v._finalize_worker_crash_handoff([h1_v2, h_roommate], exitcode=-11)
        assert pool_v._crash_strikes.get(("plug_u", "2.0.0")) == 1
        assert store.get_active_demotion("plug_u", current_version="2.0.0") is None
    finally:
        for h in (h1_v1, h_roommate, h1_v2):
            h.transport.close()


@pytest.mark.asyncio
async def test_worker_cleanup_child_tasks_late_watcher_executor_jobs_and_blocked_put(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify child-task draining, late watcher fencing, executor job tracking, and blocked put() fence."""
    import sys
    from unittest.mock import AsyncMock, MagicMock

    import plugin.core.bus.rev as rev
    import plugin.core.shared_worker as sw_mod
    from plugin.core.bus.watchers import BusListWatcher
    from plugin.core.shared_host import SharedHostManager, SharedPluginHost
    from plugin.core.shared_worker import _SharedWorkerRuntime
    from plugin.core.system_audit import MultiPluginSystemAuditor
    from plugin.server.infrastructure.tenant_policy import BUILTIN_SHARED_POOL_ID, TenantPolicyStore

    pdir = tmp_path / "edge_worker"
    pdir.mkdir()
    toml_path = pdir / "plugin.toml"
    toml_path.write_text('[plugin]\nid = "ew"\nversion = "1.0.0"\nentry = "ew_mod:P"\n', encoding="utf-8")

    class _FakeSender:
        def put(self, *_a, **_k) -> None:
            pass

        def put_nowait(self, *_a, **_k) -> None:
            pass

    class _FakeTransport:
        def channel_sender(self, _ch: str):
            return _FakeSender()

        async def recv_downlink(self, timeout_ms: int = 50):
            await asyncio.sleep(0.05)
            return None

        def close(self) -> None:
            pass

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
    monkeypatch.setattr(sw_mod, "ChildTransport", lambda *a, **k: _FakeTransport())
    monkeypatch.setattr(sw_mod, "_prepare_child_current_plugin_import_root", lambda *a, **k: None)
    monkeypatch.setattr(sw_mod, "normalize_plugin_entry_point", lambda ep, **k: ep)
    monkeypatch.setattr(sw_mod, "setup_tenant_plugin_logging", lambda pid: (MagicMock(), None))
    monkeypatch.setattr(sw_mod, "close_tenant_plugin_logging", lambda pid: None)
    monkeypatch.setattr(sw_mod, "evict_cached_plugin_modules", lambda pid: None)

    loop = asyncio.get_running_loop()
    prev_factory = loop.get_task_factory()
    runtime.install_task_factory(loop)
    executor = runtime.install_shared_executor(loop)
    release_stubborn = asyncio.Event()
    release_phase1_child = asyncio.Event()
    release_hook_child = asyncio.Event()
    exec_started = threading.Event()
    exec_release = threading.Event()

    try:
        # 1. Failed load: Task A spawned in __init__ enters try:, then load fails and cancels A;
        # A's finally spawns stubborn child Task B -> drain catches B and flags unclean rollback!
        child_tasks: list[asyncio.Task] = []
        task_a_running = asyncio.Event()

        class _FailingPlugin:
            __freezable__ = ["x"]

            def __init__(self, ctx) -> None:
                self.ctx = ctx

                async def _task_a() -> None:
                    task_a_running.set()
                    try:
                        await asyncio.sleep(60.0)
                    finally:
                        async def _stubborn_b() -> None:
                            while not release_stubborn.is_set():
                                try:
                                    await asyncio.sleep(5.0)
                                except asyncio.CancelledError:
                                    if release_stubborn.is_set():
                                        raise

                        child_tasks.append(asyncio.create_task(_stubborn_b()))

                asyncio.create_task(_task_a())

                class _FailPersist:
                    async def has_saved_state(self) -> bool:
                        await asyncio.wait_for(task_a_running.wait(), timeout=2.0)
                        return True

                    async def load(self, _inst) -> bool:
                        return False

                self._state_persistence = _FailPersist()

            @property
            def _components_generation(self):
                raise RuntimeError("post-init boom")

        class _FailMod:
            P = _FailingPlugin

        monkeypatch.setattr(sw_mod, "_import_plugin_module", lambda *a, **k: _FailMod)
        load_fail = await runtime._handle_load_plugin(
            {
                "plugin_id": "ew_fail",
                "entry_point": "ew_mod:P",
                "config_path": str(toml_path),
                "downlink_endpoint": "inproc://dl",
                "uplink_endpoint": "inproc://ul",
                "uplink_token": "tok",
                "message_uplink_endpoint": "inproc://msg",
                "startup_options": {"initial_config": {}, "initial_config_rev": 1},
            }
        )
        assert load_fail["success"] is False
        assert len(child_tasks) == 1
        unload_fail_res = await runtime._handle_unload_plugin({"plugin_id": "ew_fail", "timeout": 0.5})
        assert unload_fail_res["data"]["clean"] is False
        assert unload_fail_res["data"]["unclean_tasks_count"] >= 1
        release_stubborn.set()
        await asyncio.gather(*child_tasks, return_exceptions=True)

        # 2. Active tenant: Phase-1 cancel child task + shutdown-hook cancel child task + late watcher + executor job!
        phase1_children: list[asyncio.Task] = []
        hook_children: list[asyncio.Task] = []
        watcher_subscribed = threading.Event()
        watcher_resume_register = threading.Event()
        watcher_thread_done = threading.Event()

        class _LivePlugin:
            def __init__(self, ctx) -> None:
                self.ctx = ctx

                async def _bg() -> None:
                    try:
                        await asyncio.sleep(60.0)
                    finally:
                        async def _p1_child() -> None:
                            await release_phase1_child.wait()

                        phase1_children.append(asyncio.create_task(_p1_child()))

                asyncio.create_task(_bg())

                async def _exec_holder() -> None:
                    def _blocking_job() -> None:
                        exec_started.set()
                        exec_release.wait(timeout=5.0)

                    await asyncio.to_thread(_blocking_job)

                asyncio.create_task(_exec_holder())

        class _LiveMod:
            P = _LivePlugin

        monkeypatch.setattr(sw_mod, "_import_plugin_module", lambda *a, **k: _LiveMod)
        load_ok = await runtime._handle_load_plugin(
            {
                "plugin_id": "ew_live",
                "entry_point": "ew_live_mod:P",
                "config_path": str(toml_path),
                "downlink_endpoint": "inproc://dl",
                "uplink_endpoint": "inproc://ul",
                "uplink_token": "tok",
                "message_uplink_endpoint": "inproc://msg",
                "startup_options": {"initial_config": {}, "initial_config_rev": 1},
            }
        )
        assert load_ok["success"] is True
        tenant = runtime.tenants["ew_live"]
        assert await asyncio.to_thread(exec_started.wait, 2.0)

        # Attach shutdown hook that spawns (a) Task A spawning Task B in finally, AND
        # (b) a paused asyncio.to_thread watcher.start() that tries to register AFTER unload timeout.
        watcher_dummy = object.__new__(BusListWatcher)
        watcher_dummy._ctx = tenant.ctx
        watcher_dummy._stopped = False
        watcher_dummy._sub_id = None
        watcher_dummy._unsub = None
        watcher_dummy._lock = None
        watcher_dummy._debounce_timer = None
        watcher_dummy._refresh_task = None
        watcher_dummy._refresh_generation = 0
        watcher_dummy._pending_async_refresh = None
        watcher_stopped_flag: list[bool] = []
        watcher_dummy.stop = lambda: watcher_stopped_flag.append(True)  # type: ignore[method-assign]

        async def _shutdown_hook() -> None:
            async def _hk_a() -> None:
                try:
                    await asyncio.sleep(60.0)
                finally:
                    async def _hk_b() -> None:
                        await release_hook_child.wait()

                    hook_children.append(asyncio.create_task(_hk_b()))

            asyncio.create_task(_hk_a())

            def _delayed_watcher_start() -> None:
                watcher_subscribed.set()
                watcher_resume_register.wait(timeout=5.0)
                try:
                    watcher_dummy._watcher_set("late-sub-999")
                except RuntimeError:
                    # Expected once teardown fence rejects late registration.
                    pass
                watcher_thread_done.set()

            await asyncio.to_thread(_delayed_watcher_start)

        tenant.events_by_type.setdefault("lifecycle", {})["shutdown"] = _shutdown_hook
        unload_live = await runtime._handle_unload_plugin({"plugin_id": "ew_live", "timeout": 0.4})

        # Phase-1 child & shutdown-hook child were BOTH caught and cancelled cleanly!
        assert len(phase1_children) == 1 and (phase1_children[0].cancelled() or phase1_children[0].done())
        assert len(hook_children) == 1 and (hook_children[0].cancelled() or hook_children[0].done())
        # Running executor job was detected -> clean=False and listed in lingering_threads!
        assert unload_live["data"]["clean"] is False
        assert any(name.startswith("shared-executor:") for name in unload_live["data"]["lingering_threads"])

        # Release the delayed watcher thread AFTER unload finished -> registration MUST be fenced!
        assert watcher_subscribed.is_set()
        watcher_resume_register.set()
        assert await asyncio.to_thread(watcher_thread_done.wait, 2.0)
        assert rev.active_watcher_count("ew_live") == 0
        assert watcher_stopped_flag  # Late watcher was immediately stopped!

        exec_release.set()

        # 3. Deterministic blocked put() inside _send_tenant_startup_result -> fence timeout + late ready rejected + worker recycled.
        put_entered = threading.Event()
        put_release = threading.Event()

        class _BlockingPutSender:
            def __init__(self, target_comm) -> None:
                self._comm = target_comm

            def put(self, payload: dict, timeout: float = 10.0) -> None:
                put_entered.set()
                put_release.wait(timeout=5.0)
                # Even if late ready arrives on host comm_manager after abort, it MUST be dropped!
                self._comm._dispatch_result(payload)

            def put_nowait(self, *_a, **_k) -> None:
                pass

        store = TenantPolicyStore(path=tmp_path / "put_fence_policy.json")
        mgr = SharedHostManager(policy_store=store)
        pool = mgr.get_or_create_pool(BUILTIN_SHARED_POOL_ID)
        host_b = SharedPluginHost("ew_put", "ew_put_mod:P", toml_path, pool_id=BUILTIN_SHARED_POOL_ID, pool_manager=mgr)
        host_rm = SharedPluginHost("ew_rm", "ew_rm_mod:P", toml_path, pool_id=BUILTIN_SHARED_POOL_ID, pool_manager=mgr)
        try:
            await host_b.comm_manager.prepare_startup_wait()
            load_put = await runtime._handle_load_plugin(
                {
                    "plugin_id": "ew_put",
                    "entry_point": "ew_put_mod:P",
                    "config_path": str(toml_path),
                    "downlink_endpoint": "inproc://dl",
                    "uplink_endpoint": "inproc://ul",
                    "uplink_token": "tok",
                    "message_uplink_endpoint": "inproc://msg",
                    "startup_options": {"initial_config": {}, "initial_config_rev": 1},
                }
            )
            assert load_put["success"] is True
            t_put = runtime.tenants["ew_put"]
            t_put.res_sender = _BlockingPutSender(host_b.comm_manager)
            send_fut = asyncio.create_task(
                asyncio.to_thread(
                    runtime._send_tenant_startup_result,
                    t_put,
                    load_gen=t_put.load_gen,
                    startup_error=None,
                    startup_config_fingerprint="fp",
                )
            )
            assert await asyncio.to_thread(put_entered.wait, 2.0)

            # Wire host pool unload to the real worker unload so unclean_tasks_count triggers recycle!
            recycled_called: list[bool] = []
            pool._worker_gen = 1
            pool._process = MagicMock(is_alive=lambda: True, exitcode=None)
            pool._control_transport = MagicMock()
            pool._tenants["ew_put"] = host_b
            pool._tenants["ew_rm"] = host_rm
            host_b._pool = pool
            host_b._loaded = True
            host_b._worker_gen = 1
            host_rm._pool = pool
            host_rm._loaded = True
            host_rm._worker_gen = 1

            async def _dispatch_unload(cmd_type: str, payload: dict, *, timeout: float = 5.0) -> dict:
                assert cmd_type == "UNLOAD_PLUGIN"
                return await runtime._handle_unload_plugin({"plugin_id": "ew_put", "timeout": 0.25})

            async def _track_stop(*, timeout: float) -> bool:
                recycled_called.append(True)
                pool._process = None
                pool._control_transport = None
                return True

            monkeypatch.setattr(pool, "_send_control_request", _dispatch_unload)
            monkeypatch.setattr(pool, "_stop_worker_locked", _track_stop)
            host_b.comm_manager.shutdown = AsyncMock()

            unload_report = await host_b._shutdown_with_result(timeout=0.3)
            assert unload_report is not None
            assert unload_report["data"]["unclean_tasks_count"] >= 1
            assert recycled_called  # Tainted worker was recycled!

            # Unblock put() so it emits the late ready frame -> host comm_manager MUST reject it!
            put_release.set()
            await send_fut
            assert host_b.comm_manager._startup_result is None
        finally:
            put_release.set()
            host_b.transport.close()
            host_rm.transport.close()
    finally:
        exec_release.set()
        release_stubborn.set()
        release_phase1_child.set()
        release_hook_child.set()
        sys.modules.pop("ew_mod", None)
        loop.set_task_factory(prev_factory)
        executor.shutdown(wait=False, cancel_futures=True)
        multi.close()


@pytest.mark.asyncio
async def test_round5_watcher_fence_deadlock_policy_version_control_budget_and_pool_retire(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify Round-5 fixes: watcher rejection without _runtime_lock deadlock, BusListWatcher error,
    owner-loop pre-step cancel wakeup, paired pending policy version, exact control request budget,
    stubborn shutdown_pool retention, retired/deleted pool rejection, and executor-free startup fence.
    """
    import concurrent.futures
    import time
    from unittest.mock import AsyncMock, MagicMock

    import plugin.core.bus.rev as rev
    from plugin.core.bus.watchers import BusListWatcher
    from plugin.core.context import PluginContext
    from plugin.core.shared_host import (
        PoolUnavailableError,
        SharedHostManager,
        SharedPluginHost,
    )
    from plugin.core.shared_worker import _SharedPluginTenant, _SharedWorkerRuntime
    from plugin.core.system_audit import MultiPluginSystemAuditor
    from plugin.server.infrastructure.tenant_policy import (
        BUILTIN_SHARED_POOL_ID,
        PoolPolicy,
        TenantPolicyStore,
    )

    # 1. Conversation watcher rejection releases _runtime_lock BEFORE calling _on_host_closed
    #    (which re-enters _unregister_conversation_watcher) and raises RuntimeError so SDK rolls back.
    ctx = PluginContext(
        plugin_id="conv_fence",
        config_path=tmp_path / "plugin.toml",
        logger=MagicMock(),
        status_queue=MagicMock(),
    )
    gen_before = rev.allocate_watcher_generation()
    ctx._shared_watcher_gen = gen_before  # type: ignore[attr-defined]
    rev.unregister_plugin_watchers("conv_fence", generation=gen_before)

    closed_and_unregistered = False

    class _FakeConvWatcher:
        def _on_host_closed(self) -> None:
            nonlocal closed_and_unregistered
            # Re-acquiring non-reentrant _runtime_lock would deadlock if held during callback!
            ctx._unregister_conversation_watcher("sub-conv-1")
            closed_and_unregistered = True

    with pytest.raises(RuntimeError, match="fenced during teardown"):
        ctx._register_conversation_watcher("sub-conv-1", _FakeConvWatcher())
    assert closed_and_unregistered is True
    assert "sub-conv-1" not in ctx._conversation_watchers

    # 2. BusListWatcher.start() raises RuntimeError when _watcher_set rejects stale generation.
    bus_ctx = PluginContext(
        plugin_id="bus_fence",
        config_path=tmp_path / "plugin.toml",
        logger=MagicMock(),
        status_queue=MagicMock(),
        _plugin_comm_queue=object(),
    )
    bus_gen = rev.allocate_watcher_generation()
    bus_ctx._shared_watcher_gen = bus_gen  # type: ignore[attr-defined]
    unsubscribed: list[str] = []

    def _fake_send_req(**kwargs) -> dict:
        req_type = kwargs.get("request_type")
        if req_type == "BUS_SUBSCRIBE":
            # Teardown fence advances after BUS_SUBSCRIBE returns sub_id, before _watcher_set!
            rev.unregister_plugin_watchers("bus_fence", generation=bus_gen)
            return {"sub_id": "sub-bus-late"}
        if req_type == "BUS_UNSUBSCRIBE":
            req_data = kwargs.get("request_data") or {}
            unsubscribed.append(str(req_data.get("sub_id") or ""))
            return {"ok": True}
        return {}

    bus_ctx._send_request_and_wait = _fake_send_req  # type: ignore[method-assign]
    watcher = object.__new__(BusListWatcher)
    watcher._bus = "messages"
    watcher._ctx = bus_ctx
    watcher._stopped = False
    watcher._sub_id = None
    watcher._unsub = None
    watcher._lock = threading.Lock()
    watcher._debounce_timer = None
    watcher._refresh_task = None
    watcher._refresh_generation = 0
    watcher._pending_async_refresh = None
    with pytest.raises(RuntimeError, match="fenced during teardown"):
        watcher.start()
    assert watcher._stopped is True
    assert watcher._sub_id is None
    assert "sub-bus-late" in unsubscribed

    # 3. _run_on_owner_loop: pre-first-step cancellation wakes caller immediately via _on_done.
    store = TenantPolicyStore(path=tmp_path / "r5_policy.json")
    mgr = SharedHostManager(policy_store=store)
    pool_xl = mgr.get_or_create_pool(BUILTIN_SHARED_POOL_ID)
    owner_loop = asyncio.new_event_loop()
    owner_ready = threading.Event()
    owner_hold = threading.Event()
    owner_unblock = threading.Event()

    def _block_owner_briefly() -> None:
        owner_hold.set()
        owner_unblock.wait(timeout=2.0)

    def _run_owner() -> None:
        asyncio.set_event_loop(owner_loop)
        owner_ready.set()
        owner_loop.run_forever()

    owner_thread = threading.Thread(target=_run_owner, daemon=True)
    owner_thread.start()
    assert owner_ready.wait(timeout=2.0)
    try:
        pool_xl._owner_loop = owner_loop
        # Control (pre-create cancel): hold owner loop before _start_on_owner creates the task.
        owner_loop.call_soon_threadsafe(_block_owner_briefly)
        assert await asyncio.to_thread(owner_hold.wait, 2.0)

        async def _never_started() -> str:
            return "ok"

        t_xl = asyncio.create_task(pool_xl._run_on_owner_loop(_never_started))
        await asyncio.sleep(0.02)
        t_xl.cancel()
        owner_unblock.set()
        t0 = time.monotonic()
        with pytest.raises(asyncio.CancelledError):
            await t_xl
        elapsed = time.monotonic() - t0
        # Must wake immediately (nowhere near the 2.0s fallback wait!).
        assert elapsed < 0.8

        # Post-create / pre-first-step cancel: sync point confirms owner.create_task() returned
        # before blocking the first step and cancelling caller.
        created_sync = threading.Event()
        post_create_release = threading.Event()
        real_create_task = owner_loop.create_task
        first_step_ran = False

        def _intercept_create_task(coro, *args, **kwargs):
            task = real_create_task(coro, *args, **kwargs)
            created_sync.set()
            post_create_release.wait(timeout=2.0)
            return task

        owner_loop.create_task = _intercept_create_task  # type: ignore[method-assign]
        try:
            async def _blocked_first_step() -> str:
                nonlocal first_step_ran
                first_step_ran = True
                return "should_not_run"

            t_xl2 = asyncio.create_task(pool_xl._run_on_owner_loop(_blocked_first_step))
            assert await asyncio.to_thread(created_sync.wait, 2.0)
            t_xl2.cancel()
            await asyncio.sleep(0.02)
            post_create_release.set()
            t1 = time.monotonic()
            with pytest.raises(asyncio.CancelledError):
                await t_xl2
            assert (time.monotonic() - t1) < 0.8
            assert first_step_ran is False
        finally:
            post_create_release.set()
            owner_loop.create_task = real_create_task  # type: ignore[method-assign]
    finally:
        owner_unblock.set()
        pool_xl._owner_loop = None
        owner_loop.call_soon_threadsafe(owner_loop.stop)
        owner_thread.join(timeout=2.0)
        owner_loop.close()

    # 4. _send_control_request obeys short positive timeout without bumping to 50ms.
    pool_budget = mgr.get_or_create_pool(BUILTIN_SHARED_POOL_ID)

    class _SlowTransport:
        def __init__(self) -> None:
            self.sent = False

        async def send_command(self, _wire: dict) -> None:
            await asyncio.sleep(0.03)
            self.sent = True

    slow_tr = _SlowTransport()
    pool_budget._process = MagicMock(is_alive=lambda: True, exitcode=None)
    pool_budget._control_transport = slow_tr  # type: ignore[assignment]
    try:
        with pytest.raises(asyncio.TimeoutError):
            await pool_budget._send_control_request("LOAD_PLUGIN", {}, timeout=0.005)
        assert slow_tr.sent is False
    finally:
        pool_budget._process = None
        pool_budget._control_transport = None

    # 5. Paired _pending_policy (version, policy) prevents /overview refresh from retrying stale
    #    'strict' under newer 'relaxed' version while 'relaxed' is in flight.
    pool_pol = mgr.get_or_create_pool(BUILTIN_SHARED_POOL_ID)
    pool_pol._process = MagicMock(is_alive=lambda: True, exitcode=None)
    pool_pol._control_transport = MagicMock()
    pol_strict = PoolPolicy(pool_id=BUILTIN_SHARED_POOL_ID, watchdog_sensitivity="strict")
    pol_relaxed = PoolPolicy(pool_id=BUILTIN_SHARED_POOL_ID, watchdog_sensitivity="relaxed")
    sent_sensitivities: list[float] = []
    relaxed_entered = asyncio.Event()
    relaxed_release = asyncio.Event()

    async def _send_pol(cmd_type: str, payload: dict, *, timeout: float = 3.0) -> dict:
        del timeout
        if cmd_type == "GET_TELEMETRY":
            return {"success": True, "data": {}}
        sent_sensitivities.append(float(payload["soft_lag_ms"]))
        if float(payload["soft_lag_ms"]) == 80.0:  # strict
            return {"success": False, "error": "temporary failure"}
        if not relaxed_entered.is_set():
            relaxed_entered.set()
            await relaxed_release.wait()
        return {"success": True}

    monkeypatch.setattr(pool_pol, "_send_control_request", _send_pol)
    try:
        r_fail = await pool_pol._apply_policy_update_on_owner_loop(pol_strict)
        assert r_fail["applied"] is False
        assert pool_pol._pending_policy == (1, pol_strict)

        t_rel = asyncio.create_task(pool_pol._apply_policy_update_on_owner_loop(pol_relaxed))
        await asyncio.wait_for(relaxed_entered.wait(), timeout=2.0)
        # During in-flight relaxed update, /overview refresh MUST NOT send strict (80.0ms) again!
        await pool_pol._refresh_telemetry_on_owner_loop(timeout=1.0)
        relaxed_release.set()
        r_ok = await t_rel
        assert r_ok["applied"] is True
        assert pool_pol._effective_sensitivity == "relaxed"
        assert sent_sensitivities.count(80.0) == 1
    finally:
        pool_pol._process = None
        pool_pol._control_transport = None

    # 6. Stubborn shutdown_pool retains pool handle & returns False; load_tenant rejects retired/deleted pool.
    store.create_pool(pool_id="retire_pool", max_plugins=4)
    pool_ret = mgr.get_or_create_pool("retire_pool")

    class _StubbornProc2:
        exitcode = None
        pid = 999

        def is_alive(self) -> bool:
            return True

        def join(self, timeout=None) -> None:
            pass

        def terminate(self) -> None:
            raise PermissionError("denied")

        def kill(self) -> None:
            raise PermissionError("denied")

    pool_ret._process = _StubbornProc2()
    exited = await mgr.shutdown_pool("retire_pool", timeout=0.2)
    assert exited is False
    assert mgr.get_pool("retire_pool") is pool_ret

    # Once process actually exits, shutdown_pool pops & retires it.
    pool_ret._process = None
    exited2 = await mgr.shutdown_pool("retire_pool", timeout=0.2)
    assert exited2 is True
    assert mgr.get_pool("retire_pool") is None

    # Stale pool object A must reject load_tenant with PoolUnavailableError (pool_retired)
    # even after a same-named pool B is recreated!
    cfg_r = tmp_path / "r5_plugin.toml"
    cfg_r.write_text('[plugin]\nid = "stale_start"\nentry = "x:Y"\n', encoding="utf-8")
    host_stale = SharedPluginHost("stale_start", "x:Y", cfg_r, pool_id="retire_pool", pool_manager=mgr)
    try:
        with pytest.raises(PoolUnavailableError) as retired_exc:
            await pool_ret.load_tenant(host_stale, {"plugin_id": "stale_start"}, timeout=1.0)
        assert retired_exc.value.unavailable_reason == "pool_retired"

        # Deleted policy must also reject SharedPluginHost.start() BEFORE get_or_create_pool()!
        store.delete_pool("retire_pool")
        host_del = SharedPluginHost("del_start", "x:Y", cfg_r, pool_id="retire_pool", pool_manager=mgr)
        try:
            host_del.comm_manager.start = AsyncMock()
            host_del.comm_manager.prepare_startup_wait = AsyncMock()
            host_del.comm_manager.shutdown = AsyncMock()
            with pytest.raises(PoolUnavailableError) as del_exc:
                await host_del.start(startup_timeout=2.0)
            assert del_exc.value.unavailable_reason == "pool_policy_deleted"
            assert mgr.get_pool("retire_pool") is None
        finally:
            host_del.transport.close()
    finally:
        host_stale.transport.close()

    # 7. Unload with NO in-flight startup send succeeds cleanly (unclean_tasks_count == 0)
    #    even when the event loop's default executor is completely saturated by a roommate!
    sat_exec = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    sat_entered = threading.Event()
    sat_release = threading.Event()

    def _hog_executor() -> None:
        sat_entered.set()
        sat_release.wait(timeout=5.0)

    hog_fut = sat_exec.submit(_hog_executor)
    assert await asyncio.to_thread(sat_entered.wait, 2.0)
    cur_loop = asyncio.get_running_loop()
    prev_default_exec = getattr(cur_loop, "_default_executor", None)
    cur_loop.set_default_executor(sat_exec)
    multi2 = MultiPluginSystemAuditor(project_root=tmp_path)
    runtime2 = _SharedWorkerRuntime(
        pool_id="builtin_shared",
        control_transport=MagicMock(),
        sync_ctx=MagicMock(),
        async_ctx=MagicMock(),
        multi_auditor=multi2,
        project_root=tmp_path,
        worker_logger=MagicMock(),
    )
    runtime2._loop = cur_loop
    runtime2.executor = sat_exec  # type: ignore[assignment]
    try:
        tenant_clean = _SharedPluginTenant(
            plugin_id="clean_under_sat",
            service_name="plugin.clean_under_sat",
            entry_point="x:Y",
            config_path=cfg_r,
            logger=MagicMock(),
            ctx=MagicMock(),
            instance=MagicMock(),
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
            persist_mode="none",
            executor=MagicMock(),
            load_gen=1,
        )
        runtime2.tenants["clean_under_sat"] = tenant_clean
        unload_clean = await runtime2._handle_unload_plugin({"plugin_id": "clean_under_sat", "timeout": 0.3})
        assert unload_clean["success"] is True
        assert unload_clean["data"]["unclean_tasks_count"] == 0
        assert unload_clean["data"]["clean"] is True
    finally:
        cur_loop.set_default_executor(prev_default_exec)  # type: ignore[arg-type]
        sat_release.set()
        hog_fut.result(timeout=2.0)
        sat_exec.shutdown(wait=False, cancel_futures=True)
        multi2.close()

    # 8. Upgrading a plugin resets severe_timestamps so 2 severe blocks on v1 + 1 on v2 never demotes v2.
    pool_ver = mgr.get_or_create_pool(BUILTIN_SHARED_POOL_ID)
    demoted_calls: list[str] = []
    monkeypatch.setattr(
        pool_ver,
        "_trigger_auto_demotion",
        lambda pid, **kwargs: demoted_calls.append(pid),
    )
    host_v1 = SharedPluginHost(
        "ver_block",
        "x:Y",
        cfg_r,
        pool_id=BUILTIN_SHARED_POOL_ID,
        pool_manager=mgr,
        plugin_version="1.0.0",
    )
    host_v2 = SharedPluginHost(
        "ver_block",
        "x:Y",
        cfg_r,
        pool_id=BUILTIN_SHARED_POOL_ID,
        pool_manager=mgr,
        plugin_version="2.0.0",
    )
    try:
        pool_ver._tenants["ver_block"] = host_v1
        pool_ver._profile_for("ver_block").sync_version("1.0.0")
        for _ in range(2):
            pool_ver._handle_watchdog_event(
                {
                    "kind": "severe_blocking",
                    "plugin_id": "ver_block",
                    "duration_ms": 260.0,
                    "p95_lag_ms": 20.0,
                    "catastrophic": False,
                }
            )
        assert len(pool_ver._profile_for("ver_block").severe_timestamps) == 2
        assert demoted_calls == []

        # Simulate upgrade to 2.0.0: sync_version resets severe_timestamps before v2's first block.
        pool_ver._tenants["ver_block"] = host_v2
        pool_ver._handle_watchdog_event(
            {
                "kind": "severe_blocking",
                "plugin_id": "ver_block",
                "duration_ms": 260.0,
                "p95_lag_ms": 20.0,
                "catastrophic": False,
            }
        )
        assert len(pool_ver._profile_for("ver_block").severe_timestamps) == 1
        assert demoted_calls == []
    finally:
        pool_ver._tenants.pop("ver_block", None)
        host_v1.transport.close()
        host_v2.transport.close()

    # 9. Concurrent delete_pool vs load_tenant admission is serialized by TenantPolicyStore._lock:
    #    once delete_pool commits while load_tenant is waiting for the lock, load_tenant observes
    #    policy=None atomically, refuses admission without touching _tenants, and raises PoolUnavailableError.
    store.create_pool(pool_id="race_del_pool", max_plugins=4)
    pool_race = mgr.get_or_create_pool("race_del_pool")
    host_race = SharedPluginHost("race_plug", "x:Y", cfg_r, pool_id="race_del_pool", pool_manager=mgr)
    real_run_with_lock = store.run_with_pool_lock
    admit_arrived = threading.Event()
    delete_committed = threading.Event()

    def _delayed_run_with_pool_lock(pid: str, fn):
        if pid == "race_del_pool":
            admit_arrived.set()
            assert delete_committed.wait(timeout=3.0)
        return real_run_with_lock(pid, fn)

    monkeypatch.setattr(store, "run_with_pool_lock", _delayed_run_with_pool_lock)
    try:
        load_race_task = asyncio.create_task(
            pool_race.load_tenant(host_race, {"plugin_id": "race_plug"}, timeout=3.0)
        )
        assert await asyncio.to_thread(admit_arrived.wait, 2.0)
        await store.adelete_pool("race_del_pool")
        delete_committed.set()
        with pytest.raises(PoolUnavailableError) as race_exc:
            await asyncio.wait_for(load_race_task, timeout=3.0)
        assert race_exc.value.unavailable_reason == "pool_policy_deleted"
        assert pool_race.member_plugin_ids() == []
        assert mgr.get_pool("race_del_pool") is None
    finally:
        delete_committed.set()
        host_race.transport.close()

    # 10. Cancelled unload_tenant while UNLOAD_PLUGIN is in flight with a roommate still shields
    #     unload through completion, records demotion, and recycles the tainted worker before re-raising.
    store.create_pool(pool_id="cancel_unload_pool", max_plugins=4)
    pool_cu = mgr.get_or_create_pool("cancel_unload_pool")
    host_cu = SharedPluginHost(
        "cu_offender",
        "x:Y",
        cfg_r,
        pool_id="cancel_unload_pool",
        pool_manager=mgr,
        plugin_version="1.2.0",
        install_channel="market",
    )
    host_cu_rm = SharedPluginHost(
        "cu_roommate",
        "x:Y",
        cfg_r,
        pool_id="cancel_unload_pool",
        pool_manager=mgr,
        plugin_version="1.0.0",
    )
    unload_entered = asyncio.Event()
    unload_release = asyncio.Event()
    recycled_cu: list[bool] = []
    pool_cu._worker_gen = 5
    pool_cu._process = MagicMock(is_alive=lambda: True, exitcode=None)
    pool_cu._control_transport = MagicMock()
    pool_cu._tenants["cu_offender"] = host_cu
    pool_cu._tenants["cu_roommate"] = host_cu_rm
    host_cu._pool = pool_cu
    host_cu._loaded = True
    host_cu._worker_gen = 5
    host_cu_rm._pool = pool_cu
    host_cu_rm._loaded = True
    host_cu_rm._worker_gen = 5

    async def _slow_unclean_unload(cmd_type: str, payload: dict, *, timeout: float = 5.0) -> dict:
        del payload, timeout
        assert cmd_type == "UNLOAD_PLUGIN"
        unload_entered.set()
        await unload_release.wait()
        return {
            "success": True,
            "data": {"unloaded": True, "unclean_tasks_count": 1, "lingering_threads": [], "clean": False},
        }

    async def _stop_cu(*, timeout: float) -> bool:
        del timeout
        recycled_cu.append(True)
        pool_cu._process = None
        pool_cu._control_transport = None
        return True

    monkeypatch.setattr(pool_cu, "_send_control_request", _slow_unclean_unload)
    monkeypatch.setattr(pool_cu, "_stop_worker_locked", _stop_cu)
    try:
        t_cu = asyncio.create_task(pool_cu.unload_tenant(host_cu, timeout=1.0))
        await asyncio.wait_for(unload_entered.wait(), timeout=2.0)

        # 11. Shutdown-hook catastrophic watchdog event arriving AFTER host_cu was detached from
        #     _tenants must preserve plugin_version='1.2.0' and install_channel='market'!
        pool_cu._handle_watchdog_event(
            {
                "kind": "severe_blocking",
                "plugin_id": "cu_offender",
                "duration_ms": 2000.0,
                "p95_lag_ms": 50.0,
                "catastrophic": True,
            }
        )
        # Cancel caller mid-unload -> must stay shielded until unload + recycle complete!
        t_cu.cancel()
        await asyncio.sleep(0.03)
        assert not t_cu.done()
        unload_release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(t_cu, timeout=2.0)
        if pool_cu._background_tasks:
            await asyncio.gather(*list(pool_cu._background_tasks), return_exceptions=True)
        assert recycled_cu  # Tainted worker was recycled despite caller cancel!
        dem_cu = store.get_active_demotion("cu_offender", current_version="1.2.0")
        assert dem_cu is not None
        assert dem_cu.plugin_version == "1.2.0"
        # Upgrading to 1.3.0 resets the versioned demotion (would NOT reset if version were empty)!
        assert store.get_active_demotion("cu_offender", current_version="1.3.0") is None
        fault_events_cu = store.list_fault_events(plugin_id="cu_offender")
        assert any(ev.plugin_version == "1.2.0" for ev in fault_events_cu)
    finally:
        unload_release.set()
        host_cu.transport.close()
        host_cu_rm.transport.close()

    # 12. Evicting a shared tenant whose plugin_id ('demo-plugin') differs from its Python package
    #     name ('plugins.demo_plugin') evicts the actual loaded package & submodules from sys.modules!
    import sys
    import types
    from plugin.core.shared_worker import _evict_tenant_modules

    pkg_mod = types.ModuleType("plugins.demo_plugin")
    sub_mod = types.ModuleType("plugins.demo_plugin.helper")
    alt_mod = types.ModuleType("plugin.plugins.demo_plugin")
    sys.modules["plugins.demo_plugin"] = pkg_mod
    sys.modules["plugins.demo_plugin.helper"] = sub_mod
    sys.modules["plugin.plugins.demo_plugin"] = alt_mod
    try:
        _evict_tenant_modules(
            "demo-plugin",
            entry_point="plugins.demo_plugin.helper:DemoPlugin",
            config_path=cfg_r,
        )
        assert "plugins.demo_plugin" not in sys.modules
        assert "plugins.demo_plugin.helper" not in sys.modules
        assert "plugin.plugins.demo_plugin" not in sys.modules
    finally:
        for mod_name in (
            "plugins.demo_plugin",
            "plugins.demo_plugin.helper",
            "plugin.plugins.demo_plugin",
        ):
            sys.modules.pop(mod_name, None)

    # 13. Synchronous UI context provider sets _active_sync_owner BEFORE invoking provider() so
    #     the stall monitor attributes hangs to the offending plugin before provider() returns.
    multi3 = MultiPluginSystemAuditor(project_root=tmp_path)
    runtime3 = _SharedWorkerRuntime(
        pool_id="builtin_shared",
        control_transport=MagicMock(),
        sync_ctx=MagicMock(),
        async_ctx=MagicMock(),
        multi_auditor=multi3,
        project_root=tmp_path,
        worker_logger=MagicMock(),
    )
    observed_owners: list[tuple[str, str, float, bool] | None] = []
    sent_ui_replies: list[dict] = []

    def _sync_ui_provider() -> dict:
        observed_owners.append(runtime3._active_sync_owner)
        return {"ok": True}

    res_sender3 = MagicMock()
    res_sender3.put.side_effect = lambda item, **_kw: sent_ui_replies.append(item)
    tenant_ui = _SharedPluginTenant(
        plugin_id="ui_sync_owner",
        service_name="plugin.ui_sync_owner",
        entry_point="x:Y",
        config_path=cfg_r,
        logger=MagicMock(),
        ctx=MagicMock(),
        instance=MagicMock(),
        child_transport=MagicMock(),
        res_sender=res_sender3,
        status_sender=MagicMock(),
        message_sender=MagicMock(),
        comm_sender=MagicMock(),
        entry_map={},
        entry_meta_map={},
        events_by_type={},
        ui_context_map={"main": _sync_ui_provider},
        freezable_keys=[],
        persist_mode="none",
        executor=MagicMock(),
        load_gen=1,
    )
    try:
        assert runtime3._active_sync_owner is None
        await runtime3._handle_tenant_ui_context(
            tenant_ui,
            {"req_id": "ui-1", "context_id": "main"},
        )
        assert len(observed_owners) == 1
        owner_during_call = observed_owners[0]
        assert owner_during_call is not None
        assert owner_during_call[0] == "ui_sync_owner"
        assert owner_during_call[1] == "ui_context.main"
        assert owner_during_call[3] is False
        assert runtime3._active_sync_owner is None
        assert sent_ui_replies and sent_ui_replies[0]["success"] is True
    finally:
        multi3.close()

    # 14. Cross-tenant notify_conversation_read_capacity() restores Tenant B's ownership context
    #     when triggered from Tenant A, so B's refresh task is tracked in B (NOT A) and survives A's unload.
    from plugin.core.shared_worker import _ACTIVE_TENANT_ID, _tenant_execution_scope

    multi4 = MultiPluginSystemAuditor(project_root=tmp_path)
    runtime4 = _SharedWorkerRuntime(
        pool_id="builtin_shared",
        control_transport=MagicMock(),
        sync_ctx=MagicMock(),
        async_ctx=MagicMock(),
        multi_auditor=multi4,
        project_root=tmp_path,
        worker_logger=MagicMock(),
    )
    loop4 = asyncio.get_running_loop()
    prev_factory4 = loop4.get_task_factory()
    runtime4.install_task_factory(loop4)
    rev.set_tenant_callback_executor(runtime4._run_tenant_watcher_callback)
    rev.notify_receiver_ready()

    def _mk_tenant(pid: str) -> _SharedPluginTenant:
        return _SharedPluginTenant(
            plugin_id=pid,
            service_name=f"plugin.{pid}",
            entry_point="x:Y",
            config_path=cfg_r,
            logger=MagicMock(),
            ctx=MagicMock(),
            instance=MagicMock(),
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
            persist_mode="none",
            executor=MagicMock(),
            load_gen=1,
            watcher_gen=rev.allocate_watcher_generation(),
        )

    tenant_a = _mk_tenant("cap_tenant_a")
    tenant_b = _mk_tenant("cap_tenant_b")
    runtime4.tenants["cap_tenant_a"] = tenant_a
    runtime4.tenants["cap_tenant_b"] = tenant_b

    b_callback_owner: list[str | None] = []
    b_refresh_started = asyncio.Event()
    b_refresh_release = asyncio.Event()
    b_refresh_tasks: list[asyncio.Task] = []

    class _TenantBWatcher:
        def _on_remote_change(self, *, bus: str, op: str, delta: dict) -> None:
            del bus, op, delta

        def _on_read_capacity_available(self) -> None:
            b_callback_owner.append(_ACTIVE_TENANT_ID.get())

            async def _b_refresh() -> None:
                b_refresh_started.set()
                await b_refresh_release.wait()

            b_refresh_tasks.append(asyncio.create_task(_b_refresh()))

    try:
        with _tenant_execution_scope(
            tenant_b.plugin_id,
            tenant_b.service_name,
            watcher_gen=tenant_b.watcher_gen,
        ):
            assert rev._watcher_set(
                "sub-cap-b",
                _TenantBWatcher(),
                plugin_id=tenant_b.plugin_id,
                generation=tenant_b.watcher_gen,
            )

        # Trigger capacity notification from inside Tenant A's execution scope!
        with _tenant_execution_scope(
            tenant_a.plugin_id,
            tenant_a.service_name,
            watcher_gen=tenant_a.watcher_gen,
        ):
            rev.notify_conversation_read_capacity()

        await asyncio.wait_for(b_refresh_started.wait(), timeout=2.0)
        assert b_callback_owner == ["cap_tenant_b"]
        assert len(b_refresh_tasks) == 1
        b_task = b_refresh_tasks[0]
        assert b_task in tenant_b.bg_tasks
        assert b_task not in tenant_a.bg_tasks

        # Unloading Tenant A must NOT cancel Tenant B's refresh task!
        await runtime4._handle_unload_plugin({"plugin_id": "cap_tenant_a", "timeout": 1.0})
        assert not b_task.cancelled()
        assert not b_task.done()

        # 15. Async shutdown hook blocking once emits EXACTLY ONE _record_sync_block (not 2!)
        #     on Python 3.11 because _create_internal_task excludes shared-shutdown-hook from
        #     task-factory double wrapping while still tracking child tasks spawned inside it.
        sd_blocks: list[tuple[str, str]] = []
        runtime4.soft_lag_ms = 5.0
        runtime4._record_sync_block = lambda pid, h, ms, *, cold_start=False: sd_blocks.append((pid, h))  # type: ignore[method-assign]
        sd_child_tasks: list[asyncio.Task] = []

        def _sync_sleep_15ms() -> None:
            time.sleep(0.015)

        async def _blocking_shutdown_hook() -> None:
            async def _child_from_sd() -> None:
                await asyncio.sleep(60.0)

            sd_child_tasks.append(asyncio.create_task(_child_from_sd()))
            _sync_sleep_15ms()

        tenant_b.events_by_type.setdefault("lifecycle", {})["shutdown"] = _blocking_shutdown_hook
        b_refresh_release.set()
        await asyncio.gather(*b_refresh_tasks, return_exceptions=True)
        await runtime4._handle_unload_plugin({"plugin_id": "cap_tenant_b", "timeout": 2.0})
        assert sd_blocks == [("cap_tenant_b", "lifecycle.shutdown")]
        assert len(sd_child_tasks) == 1
        assert sd_child_tasks[0].cancelled() or sd_child_tasks[0].done()

        # 16. Background recovery tasks spawned via _spawn_background_task() do NOT inherit
        #     the HTTP route's bounded_operation_wait budget.
        from plugin.server.application.plugins.operation_lock import (
            _wait_deadline,
            bounded_operation_wait,
        )

        observed_deadlines: list[float | None] = []
        bg_done = asyncio.Event()

        async def _probe_budget() -> None:
            observed_deadlines.append(_wait_deadline())
            bg_done.set()

        with bounded_operation_wait(1.0):
            assert _wait_deadline() is not None
            pool_cu._spawn_background_task(_probe_budget(), name="shared-probe-budget")
        await asyncio.wait_for(bg_done.wait(), timeout=2.0)
        assert observed_deadlines == [None]

        # 17. Rejected UNLOAD_PLUGIN reply (success=False) routes through unclean-unload recovery,
        #     recycles the tainted shared worker while a roommate is still alive, and synthesizes
        #     worker_exited=True (preserving unload_error) when the old worker exits so freeze()
        #     succeeds — or worker_exited=False when the old worker refuses to exit.
        store.create_pool(pool_id="rej_unload_pool", max_plugins=4)
        pool_ru = mgr.get_or_create_pool("rej_unload_pool")
        host_ru = SharedPluginHost("ru_off", "x:Y", cfg_r, pool_id="rej_unload_pool", pool_manager=mgr)
        host_ru_rm = SharedPluginHost("ru_rm", "x:Y", cfg_r, pool_id="rej_unload_pool", pool_manager=mgr)
        ru_recycled: list[bool] = []
        ru_proc_alive = [True]
        ru_proc = MagicMock()
        ru_proc.is_alive.side_effect = lambda: ru_proc_alive[0]
        type(ru_proc).exitcode = property(lambda self: None if ru_proc_alive[0] else 0)
        pool_ru._worker_gen = 7
        pool_ru._process = ru_proc
        pool_ru._control_transport = MagicMock()
        pool_ru._tenants["ru_off"] = host_ru
        pool_ru._tenants["ru_rm"] = host_ru_rm

        async def _reject_unload(cmd_type: str, payload: dict, *, timeout: float = 5.0) -> dict:
            del cmd_type, payload, timeout
            return {"success": False, "data": None, "error": "cleanup boom"}

        async def _stop_ru(*, timeout: float) -> bool:
            del timeout
            ru_recycled.append(True)
            ru_proc_alive[0] = False
            pool_ru._process = None
            pool_ru._control_transport = None
            return True

        monkeypatch.setattr(pool_ru, "_send_control_request", _reject_unload)
        monkeypatch.setattr(pool_ru, "_stop_worker_locked", _stop_ru)
        try:
            ru_res = await pool_ru.unload_tenant(host_ru, timeout=1.0)
            assert ru_recycled  # Worker recycled despite success=False having no lingering_threads field!
            assert ru_res is not None
            assert ru_res["success"] is True
            assert ru_res["data"]["worker_exited"] is True
            assert ru_res["data"]["unload_error"] == "cleanup boom"

            # When old worker fails to exit after recycling, report unconfirmed unload (worker_exited=False).
            host_ru2 = SharedPluginHost("ru_off2", "x:Y", cfg_r, pool_id="rej_unload_pool", pool_manager=mgr)
            host_ru2_rm = SharedPluginHost("ru_rm2", "x:Y", cfg_r, pool_id="rej_unload_pool", pool_manager=mgr)
            stuck_proc = MagicMock(is_alive=lambda: True, exitcode=None)
            pool_ru._worker_gen = 8
            pool_ru._process = stuck_proc
            pool_ru._control_transport = MagicMock()
            pool_ru._tenants["ru_off2"] = host_ru2
            pool_ru._tenants["ru_rm2"] = host_ru2_rm

            async def _stop_ru_stuck(*, timeout: float) -> bool:
                del timeout
                return False

            monkeypatch.setattr(pool_ru, "_stop_worker_locked", _stop_ru_stuck)
            try:
                ru_res2 = await pool_ru.unload_tenant(host_ru2, timeout=1.0)
                assert ru_res2 is not None
                assert ru_res2["success"] is False
                assert ru_res2["data"]["unloaded"] is False
                assert ru_res2["data"]["worker_exited"] is False
            finally:
                host_ru2.transport.close()
                host_ru2_rm.transport.close()
        finally:
            host_ru.transport.close()
            host_ru_rm.transport.close()

        # 18. Entry-package collision (e.g. demo-plugin vs demo_plugin both using plugins.demo_plugin)
        #     is rejected BEFORE import without evicting the active roommate's loaded package, and
        #     an unclean tenant unload retains _reserved_package_keys until the tainted worker exits!
        import plugin.core.shared_worker as sw_mod

        imported_paths: list[str] = []
        monkeypatch.setattr(
            sw_mod,
            "_import_plugin_module",
            lambda mod_path, *a, **k: (imported_paths.append(mod_path), MagicMock())[1],
        )
        runtime4._reserved_package_keys["plugins.demo_plugin"] = "demo-plugin"
        runtime4._reserved_package_keys["plugin.plugins.demo_plugin"] = "demo-plugin"
        sys.modules["plugins.demo_plugin"] = types.ModuleType("plugins.demo_plugin")
        try:
            coll_msg = {
                "req_id": "req-coll-1",
                "type": "LOAD_PLUGIN",
                "plugin_id": "demo_plugin",
                "entry_point": "plugins.demo_plugin:Plugin",
                "config_path": str(cfg_r),
                "downlink_endpoint": "inproc://dl",
                "uplink_endpoint": "inproc://ul",
                "uplink_token": "tok",
                "message_uplink_endpoint": "inproc://msg",
                "startup_options": {"initial_config": {}, "initial_config_rev": 1},
            }
            coll_res = await runtime4._handle_load_plugin(coll_msg)
            assert coll_res["success"] is False
            assert coll_res.get("error_code") == "package_namespace_collision"
            assert imported_paths == []  # Never imported!
            assert "plugins.demo_plugin" in sys.modules  # Active roommate's module untouched!
            wire_replies: list[dict] = []
            monkeypatch.setattr(
                runtime4.control_res_sender,
                "put",
                lambda item, **_kw: wire_replies.append(item),
            )
            await runtime4._dispatch_control_command(coll_msg)
            assert len(wire_replies) == 1
            assert wire_replies[0]["success"] is False
            assert wire_replies[0]["error_code"] == "package_namespace_collision"

            # Unclean unload (lingering thread present) keeps _reserved_package_keys intact!
            unclean_tenant = _SharedPluginTenant(
                plugin_id="demo-plugin",
                service_name="plugin.demo_plugin",
                entry_point="plugins.demo_plugin:Plugin",
                config_path=cfg_r,
                logger=MagicMock(),
                ctx=MagicMock(),
                instance=MagicMock(),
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
                persist_mode="none",
                executor=MagicMock(),
                load_gen=1,
            )
            monkeypatch.setattr(
                runtime4.multi_auditor,
                "live_threads_for_plugin",
                lambda pid: ["zombie-thread-1"] if pid == "demo-plugin" else [],
            )
            monkeypatch.setattr(sw_mod, "_LINGERING_THREAD_GRACE_SECONDS", 0.01)
            unclean_res = await runtime4._cleanup_tenant_impl(
                unclean_tenant,
                run_shutdown_hook=False,
                timeout=0.5,
            )
            assert unclean_res["clean"] is False
            assert runtime4._reserved_package_keys.get("plugins.demo_plugin") == "demo-plugin"
            assert "plugins.demo_plugin" in sys.modules
            # Colliding tenant still gets rejected with package_namespace_collision!
            coll_after = await runtime4._handle_load_plugin(coll_msg)
            assert coll_after["success"] is False
            assert coll_after.get("error_code") == "package_namespace_collision"
        finally:
            runtime4._reserved_package_keys.pop("plugins.demo_plugin", None)
            runtime4._reserved_package_keys.pop("plugin.plugins.demo_plugin", None)
            sys.modules.pop("plugins.demo_plugin", None)

        # 19. Deferred startup policy sync in-flight is NOT duplicated by /overview refresh (directly
        #     exercising _inflight_policy_version while _pending_policy is still populated), and a
        #     late failure after an already-acked same version never re-arms pending_policy_sync.
        store.create_pool(pool_id="inflight_pol_pool", max_plugins=4)
        pool_ip = mgr.get_or_create_pool("inflight_pol_pool")
        pool_ip._process = MagicMock(is_alive=lambda: True, exitcode=None)
        pool_ip._control_transport = MagicMock()
        set_wd_calls: list[dict] = []
        first_wd_entered = asyncio.Event()
        first_wd_release = asyncio.Event()

        async def _fake_ctrl_ip(cmd_type: str, payload: dict, *, timeout: float = 5.0) -> dict:
            del timeout
            if cmd_type == "SET_WATCHDOG_CONFIG":
                set_wd_calls.append(dict(payload))
                if len(set_wd_calls) == 1:
                    first_wd_entered.set()
                    await first_wd_release.wait()
                    raise asyncio.TimeoutError("late timeout")
                return {"success": True, "data": {"updated": True}}
            return {"success": True, "data": {"event_loop_lag_ms_p95": 1.0, "tenants": {}}}

        monkeypatch.setattr(pool_ip, "_send_control_request", _fake_ctrl_ip)
        relaxed_pol = PoolPolicy(pool_id="inflight_pol_pool", watchdog_sensitivity="relaxed")
        # Step A: register pending policy while worker is starting so _pending_policy_sync stays True.
        pool_ip._starting_worker = True
        defer_res = await pool_ip.apply_policy_update(relaxed_pol)
        assert defer_res["applied"] is False
        assert defer_res["pending_sync"] is True
        assert pool_ip._pending_policy is not None
        pending_ver, pending_pol = pool_ip._pending_policy
        # Step B: worker becomes ready and starts background sync for pending_ver (leaving _pending_policy set).
        pool_ip._starting_worker = False
        t_pol_push = asyncio.create_task(
            pool_ip._apply_policy_update_on_owner_loop(pending_pol, sync_version=pending_ver)
        )
        await asyncio.wait_for(first_wd_entered.wait(), timeout=2.0)
        assert pool_ip._pending_policy_sync is True
        # Telemetry refresh while deferred sync is in-flight must NOT send a duplicate SET_WATCHDOG_CONFIG!
        await pool_ip.refresh_telemetry(timeout=1.0)
        assert len(set_wd_calls) == 1
        # Simulate that this version was already confirmed before the late timeout lands.
        pool_ip._applied_policy_version = pool_ip._policy_sync_version
        pool_ip._pending_policy_sync = False
        pool_ip._pending_policy = None
        first_wd_release.set()
        late_res = await asyncio.wait_for(t_pol_push, timeout=2.0)
        assert late_res["applied"] is True
        assert late_res["pending_sync"] is False
        assert pool_ip._pending_policy_sync is False

        # 20. Cancelled / timed-out admission while TenantPolicyStore._lock is held releases the
        #     caller immediately without holding self._get_lock() or leaking self._tenants!
        store.create_pool(pool_id="admit_lock_pool", max_plugins=4)
        pool_al = mgr.get_or_create_pool("admit_lock_pool")
        host_al = SharedPluginHost("al_plug", "x:Y", cfg_r, pool_id="admit_lock_pool", pool_manager=mgr)
        lock_entered = threading.Event()
        lock_release = threading.Event()

        def _hold_policy_lock() -> None:
            with store._lock:
                lock_entered.set()
                lock_release.wait(timeout=3.0)

        holder = threading.Thread(target=_hold_policy_lock, daemon=True)
        holder.start()
        assert await asyncio.to_thread(lock_entered.wait, 2.0)
        try:
            t_admit = asyncio.create_task(
                pool_al.load_tenant(host_al, {"plugin_id": "al_plug"}, timeout=0.08)
            )
            t_start = time.monotonic()
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(t_admit, timeout=1.0)
            assert (time.monotonic() - t_start) < 0.6
            # Pool lifecycle lock must be immediately acquirable even while policy lock is still held!
            await asyncio.wait_for(pool_al._get_lock().acquire(), timeout=0.5)
            pool_al._get_lock().release()
        finally:
            lock_release.set()
            await asyncio.to_thread(holder.join, 2.0)
            # Wait briefly for background admit_task thread to notice abort & exit without inserting slot.
            await asyncio.sleep(0.05)
            assert "al_plug" not in pool_al._tenants
            host_al.transport.close()

        # 21. Startup send fence TimeoutError re-checks startup_send_lock non-blockingly so a
        #     released lock does NOT falsely increment unclean_tasks_count.
        fence_tenant = _SharedPluginTenant(
            plugin_id="fence_ok_plug",
            service_name="plugin.fence_ok_plug",
            entry_point="x:Y",
            config_path=cfg_r,
            logger=MagicMock(),
            ctx=MagicMock(),
            instance=MagicMock(),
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
            persist_mode="none",
            executor=MagicMock(),
            load_gen=1,
        )
        # Hold startup_send_lock so cleanup enters the wait_for branch, then release it without
        # setting fence_ev so wait_for raises TimeoutError while the lock is actually free!
        assert fence_tenant.startup_send_lock.acquire(blocking=False)
        real_wait_for = asyncio.wait_for

        async def _release_lock_and_timeout(aw, timeout=None):
            fence_tenant.startup_send_lock.release()
            aw.close()
            raise TimeoutError("simulated late wakeup")

        monkeypatch.setattr(sw_mod.asyncio, "wait_for", _release_lock_and_timeout)
        monkeypatch.setattr(runtime4.multi_auditor, "live_threads_for_plugin", lambda pid: [])
        try:
            fence_res = await runtime4._cleanup_tenant_impl(
                fence_tenant,
                run_shutdown_hook=False,
                timeout=0.5,
            )
            assert fence_res["unclean_tasks_count"] == 0
            assert fence_res["clean"] is True
        finally:
            monkeypatch.setattr(sw_mod.asyncio, "wait_for", real_wait_for)

        # 22. SharedPluginHost.start() rejects startup config snapshots requiring dedicated isolation
        #     with PoolUnavailableError BEFORE calling pool.load_tenant.
        store.create_pool(pool_id="ded_snap_pool", max_plugins=4)
        host_ded = SharedPluginHost("ded_snap_plug", "x:Y", cfg_r, pool_id="ded_snap_pool", pool_manager=mgr)
        monkeypatch.setattr(
            host_ded,
            "_prepare_startup_config_snapshot",
            lambda: ({"plugin_runtime": {"isolation": "dedicated"}}, 1, "fp-ded"),
        )
        try:
            with pytest.raises(PoolUnavailableError) as ded_exc:
                await host_ded.start(startup_timeout=2.0)
            assert ded_exc.value.unavailable_reason == "runtime_config_requires_dedicated"
        finally:
            host_ded.transport.close()

        # 23. wait_for_active_unloads() stays False/blocked until post-reply demotion & report complete,
        #     not merely when the remote UNLOAD_PLUGIN RPC finishes.
        store.create_pool(pool_id="unload_op_pool", max_plugins=4)
        pool_uo = mgr.get_or_create_pool("unload_op_pool")
        host_uo = SharedPluginHost("uo_plug", "x:Y", cfg_r, pool_id="unload_op_pool", pool_manager=mgr)
        demote_entered = asyncio.Event()
        demote_release = asyncio.Event()
        pool_uo._worker_gen = 3
        pool_uo._process = MagicMock(is_alive=lambda: True, exitcode=None)
        pool_uo._control_transport = MagicMock()
        pool_uo._tenants["uo_plug"] = host_uo

        async def _unclean_reply(cmd_type: str, payload: dict, *, timeout: float = 5.0) -> dict:
            del cmd_type, payload, timeout
            return {"success": True, "data": {"unloaded": True, "clean": False, "lingering_threads": ["t1"]}}

        async def _slow_demote(*args, **kwargs):
            del args, kwargs
            demote_entered.set()
            await demote_release.wait()

        monkeypatch.setattr(pool_uo, "_send_control_request", _unclean_reply)
        monkeypatch.setattr(pool_uo, "_stop_worker_locked", AsyncMock(return_value=True))
        monkeypatch.setattr(pool_uo._policy_store, "arecord_demotion", _slow_demote)
        try:
            t_uo = asyncio.create_task(pool_uo.unload_tenant(host_uo, timeout=1.0))
            await asyncio.wait_for(demote_entered.wait(), timeout=2.0)
            # Remote RPC finished (_active_unloads == 0), but unload op is still in demotion!
            assert pool_uo._active_unloads == 0
            assert pool_uo.active_unload_count() == 1
            assert await pool_uo.wait_for_active_unloads(timeout=0.05) is False
            demote_release.set()
            await asyncio.wait_for(t_uo, timeout=2.0)
            assert pool_uo.active_unload_count() == 0
            assert await pool_uo.wait_for_active_unloads(timeout=0.5) is True
        finally:
            demote_release.set()
            host_uo.transport.close()

        # 24. When B times out during admission while A holds pool._get_lock(), B's start() does NOT
        #     block on release_reserved_slot() / pool._get_lock()!
        store.create_pool(pool_id="admit_noblock_pool", max_plugins=4)
        pool_nb = mgr.get_or_create_pool("admit_noblock_pool")
        host_nb = SharedPluginHost("nb_plug", "x:Y", cfg_r, pool_id="admit_noblock_pool", pool_manager=mgr)
        release_slot_called: list[bool] = []
        orig_release_slot = pool_nb.release_reserved_slot

        async def _spy_release_slot(*args, **kwargs):
            release_slot_called.append(True)
            return await orig_release_slot(*args, **kwargs)

        monkeypatch.setattr(pool_nb, "release_reserved_slot", _spy_release_slot)
        admit_entered = threading.Event()
        orig_run_with_pool_lock = store.run_with_pool_lock

        def _spy_run_with_pool_lock(pool_id: str, fn):
            if pool_id == "admit_noblock_pool":
                admit_entered.set()
            return orig_run_with_pool_lock(pool_id, fn)

        monkeypatch.setattr(store, "run_with_pool_lock", _spy_run_with_pool_lock)
        nb_lock_entered = threading.Event()
        nb_lock_release = threading.Event()

        def _hold_store_lock_nb() -> None:
            with store._lock:
                nb_lock_entered.set()
                nb_lock_release.wait(timeout=3.0)

        from plugin._types.exceptions import PluginLifecycleError

        nb_holder = threading.Thread(target=_hold_store_lock_nb, daemon=True)

        def _prep_and_lock_store() -> tuple[dict, int, str]:
            # Start holding TenantPolicyStore._lock AFTER start()'s initial get_pool() check
            # so start() enters pool.load_tenant() and times out specifically inside admission!
            nb_holder.start()
            assert nb_lock_entered.wait(timeout=2.0)
            return ({"plugin_runtime": {}}, 1, "fp")

        monkeypatch.setattr(host_nb, "_prepare_startup_config_snapshot", _prep_and_lock_store)
        await pool_nb._get_lock().acquire()
        try:
            t_nb0 = time.monotonic()
            with pytest.raises(PluginLifecycleError) as nb_exc:
                await asyncio.wait_for(host_nb.start(startup_timeout=0.18), timeout=1.5)
            assert admit_entered.wait(timeout=0.5)
            assert isinstance(nb_exc.value.__cause__, TimeoutError)
            assert "startup deadline expired during admission" in str(nb_exc.value.__cause__)
            assert (time.monotonic() - t_nb0) < 0.8
            assert release_slot_called == []  # Never waited on pool._get_lock()!
        finally:
            monkeypatch.setattr(store, "run_with_pool_lock", orig_run_with_pool_lock)
            pool_nb._get_lock().release()
            nb_lock_release.set()
            if nb_holder.is_alive():
                await asyncio.to_thread(nb_holder.join, 2.0)
            await asyncio.sleep(0.05)
            host_nb.transport.close()

        # 25. Crash handoff for an older dead worker detaches only bound old-gen tenants and NEVER
        #     detaches an unbound pending admission reservation waiting on _get_lock().
        store.create_pool(pool_id="pending_safe_pool", max_plugins=4)
        pool_ps = mgr.get_or_create_pool("pending_safe_pool")
        host_old_bound = SharedPluginHost("old_bound", "x:Y", cfg_r, pool_id="pending_safe_pool", pool_manager=mgr)
        host_old_bound._worker_gen = 5
        host_pending_b = SharedPluginHost("pending_b", "x:Y", cfg_r, pool_id="pending_safe_pool", pool_manager=mgr)
        pool_ps._worker_gen = 5
        pool_ps._tenants["old_bound"] = host_old_bound
        pool_ps._pending_admissions["pending_b"] = host_pending_b
        try:
            detached = pool_ps._detach_dead_tenants_locked(exitcode=-1, only_worker_gen=5)
            assert [h.plugin_id for h in detached] == ["old_bound"]
            assert pool_ps._pending_admissions.get("pending_b") is host_pending_b
            assert host_pending_b._crashed_exitcode is None
        finally:
            pool_ps._pending_admissions.pop("pending_b", None)
            host_old_bound.transport.close()
            host_pending_b.transport.close()

        # 26. Synchronous auto-start custom event hooks record blocking time via _sync_owner_scope()
        #     so repeated synchronous stalls trigger watchdog demotion tracking.
        recorded_custom_blocks: list[tuple[str, str, float, bool]] = []
        orig_rec_block = runtime4._record_sync_block
        runtime4.soft_lag_ms = 5.0
        monkeypatch.setattr(
            runtime4,
            "_record_sync_block",
            lambda pid, handler, ms, *, cold_start=False: recorded_custom_blocks.append(
                (pid, handler, ms, cold_start)
            ),
        )
        custom_tenant = _SharedPluginTenant(
            plugin_id="sync_custom_plug",
            service_name="plugin.sync_custom_plug",
            entry_point="x:Y",
            config_path=cfg_r,
            logger=MagicMock(),
            ctx=MagicMock(),
            instance=MagicMock(),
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
            persist_mode="none",
            executor=MagicMock(),
            load_gen=1,
        )

        def _slow_sync_custom() -> None:
            t_end = time.perf_counter() + 0.02
            while time.perf_counter() < t_end:
                pass

        try:
            await runtime4._run_tenant_custom_auto(custom_tenant, _slow_sync_custom, "on_boot", "custom_evt")
            assert len(recorded_custom_blocks) == 1
            assert recorded_custom_blocks[0][0] == "sync_custom_plug"
            assert recorded_custom_blocks[0][1] == "custom_evt.on_boot"
            assert recorded_custom_blocks[0][2] >= 5.0
            assert recorded_custom_blocks[0][3] is False
        finally:
            monkeypatch.setattr(runtime4, "_record_sync_block", orig_rec_block)

        # 27. Real two-loop cross-loop deadline expiry:
        #     (a) Post-admission control: pool lock held -> expires waiting for shared pool lock;
        #     (b) Pre-admission control: policy lock held via sync signal -> expires BEFORE/DURING
        #         admission (never reaching pool lock), keeping _admission_rolled_back=True so
        #         start() never blocks on release_reserved_slot().
        store.create_pool(pool_id="xloop_preadmit_pool", max_plugins=4)
        pool_xlp = mgr.get_or_create_pool("xloop_preadmit_pool")
        host_xlp = SharedPluginHost("xlp_plug", "x:Y", cfg_r, pool_id="xloop_preadmit_pool", pool_manager=mgr)
        xlp_release_called: list[bool] = []
        orig_xlp_release = pool_xlp.release_reserved_slot

        async def _spy_xlp_release(*args, **kwargs):
            xlp_release_called.append(True)
            return await orig_xlp_release(*args, **kwargs)

        monkeypatch.setattr(pool_xlp, "release_reserved_slot", _spy_xlp_release)
        monkeypatch.setattr(host_xlp, "_prepare_startup_config_snapshot", lambda: ({"plugin_runtime": {}}, 1, "fp"))

        xlp_owner_loop = asyncio.new_event_loop()
        xlp_owner_ready = threading.Event()
        xlp_lock_held = threading.Event()
        xlp_submitted = threading.Event()
        xlp_release_lock = threading.Event()
        xlp_observed_loops: list[asyncio.AbstractEventLoop] = []

        def _run_xlp_owner_loop() -> None:
            asyncio.set_event_loop(xlp_owner_loop)
            xlp_owner_ready.set()
            xlp_owner_loop.run_forever()

        xlp_thread = threading.Thread(target=_run_xlp_owner_loop, daemon=True)
        xlp_thread.start()
        assert xlp_owner_ready.wait(timeout=2.0)

        async def _hold_xlp_pool_lock() -> None:
            pool_xlp._owner_loop = xlp_owner_loop
            await pool_xlp._get_lock().acquire()
            xlp_lock_held.set()
            try:
                while not xlp_release_lock.is_set():
                    await asyncio.sleep(0.01)
            finally:
                pool_xlp._get_lock().release()

        orig_load_on_owner = pool_xlp._load_tenant_on_owner_loop
        pre_admit_entered = threading.Event()
        pre_admit_release = threading.Event()

        async def _spy_load_on_owner(host_arg, load_payload, **kwargs):
            xlp_observed_loops.append(asyncio.get_running_loop())
            xlp_submitted.set()
            if host_arg.plugin_id == "xlp_pre_plug":
                pre_admit_entered.set()
                await asyncio.to_thread(pre_admit_release.wait, 2.0)
            return await orig_load_on_owner(host_arg, load_payload, **kwargs)

        monkeypatch.setattr(pool_xlp, "_load_tenant_on_owner_loop", _spy_load_on_owner)
        xlp_lock_fut = asyncio.run_coroutine_threadsafe(_hold_xlp_pool_lock(), xlp_owner_loop)
        assert xlp_lock_held.wait(timeout=2.0)
        try:
            # (a) Post-admission control: pool lock held -> expires waiting for shared pool lock.
            with pytest.raises(PluginLifecycleError) as post_exc:
                await asyncio.wait_for(host_xlp.start(startup_timeout=0.08), timeout=2.0)
            assert xlp_submitted.wait(timeout=1.0)
            assert xlp_observed_loops and xlp_observed_loops[0] is xlp_owner_loop
            assert "waiting for shared pool lock" in str(post_exc.value.__cause__ or post_exc.value)
            assert xlp_release_called == []
            assert host_xlp._admission_rolled_back is True

            # (b) Pre-admission control: gate _load_tenant_on_owner_loop with a sync signal
            #     so the request enters the real owner-loop admission path only after the
            #     startup budget is already exhausted — proving timeout happens BEFORE admission
            #     (not waiting on pool._get_lock()) while pool lock is still held!
            host_xlp_pre = SharedPluginHost(
                "xlp_pre_plug", "x:Y", cfg_r, pool_id="xloop_preadmit_pool", pool_manager=mgr
            )
            monkeypatch.setattr(
                host_xlp_pre,
                "_prepare_startup_config_snapshot",
                lambda: ({"plugin_runtime": {}}, 1, "fp"),
            )

            async def _release_after_budget() -> None:
                await asyncio.to_thread(pre_admit_entered.wait, 2.0)
                await asyncio.sleep(0.12)
                pre_admit_release.set()

            gate_task = asyncio.create_task(_release_after_budget())
            try:
                with pytest.raises(PluginLifecycleError) as pre_exc:
                    await asyncio.wait_for(host_xlp_pre.start(startup_timeout=0.06), timeout=2.0)
                await asyncio.wait_for(gate_task, timeout=2.0)
                cause_text = str(pre_exc.value.__cause__ or pre_exc.value)
                assert "startup deadline expired before loading" in cause_text
                assert "waiting for shared pool lock" not in cause_text
                assert xlp_release_called == []
                assert host_xlp_pre._admission_rolled_back is True
            finally:
                pre_admit_release.set()
                if not gate_task.done():
                    gate_task.cancel()
                    await asyncio.gather(gate_task, return_exceptions=True)
                host_xlp_pre.transport.close()
        finally:
            xlp_release_lock.set()
            xlp_lock_fut.result(timeout=2.0)
            xlp_owner_loop.call_soon_threadsafe(xlp_owner_loop.stop)
            xlp_thread.join(timeout=2.0)
            xlp_owner_loop.close()
            host_xlp.transport.close()

        # 28. wait_for_active_unloads loops within remaining budget instead of returning False
        #     prematurely when a second unload starts between wakeup and waiter resumption.
        store.create_pool(pool_id="drain_loop_pool", max_plugins=4)
        pool_dl = mgr.get_or_create_pool("drain_loop_pool")
        pool_dl._mark_unload_op_started()
        wait_dl_task = asyncio.create_task(pool_dl.wait_for_active_unloads(timeout=1.0))
        await asyncio.sleep(0.02)
        # Complete first op and immediately start a second op before wait_dl_task resumes!
        pool_dl._mark_unload_op_finished()
        pool_dl._mark_unload_op_started()
        await asyncio.sleep(0.04)
        assert not wait_dl_task.done()  # Must keep waiting within remaining budget!
        pool_dl._mark_unload_op_finished()
        assert await asyncio.wait_for(wait_dl_task, timeout=1.0) is True

        # 29. Post-admission pool lock wait honors startup deadline, rolls back reservation by identity,
        #     schedules background idle worker cleanup (without blocking caller), and never leaks lock.
        store.create_pool(pool_id="lock_deadline_pool", max_plugins=4)
        pool_ld = mgr.get_or_create_pool("lock_deadline_pool")
        host_ld = SharedPluginHost("ld_plug", "x:Y", cfg_r, pool_id="lock_deadline_pool", pool_manager=mgr)
        ld_stop_called: list[bool] = []
        ld_fake_proc = MagicMock()
        ld_fake_proc.is_alive.return_value = True
        pool_ld._process = ld_fake_proc
        pool_ld._control_transport = MagicMock()

        async def _spy_ld_stop(*, timeout: float) -> bool:
            del timeout
            ld_stop_called.append(True)
            pool_ld._process = None
            pool_ld._control_transport = None
            return True

        monkeypatch.setattr(pool_ld, "_stop_worker_locked", _spy_ld_stop)
        await pool_ld._get_lock().acquire()
        try:
            t_ld0 = time.monotonic()
            with pytest.raises(TimeoutError) as ld_exc:
                await asyncio.wait_for(
                    pool_ld.load_tenant(host_ld, {"plugin_id": "ld_plug"}, timeout=0.08),
                    timeout=1.0,
                )
            assert "waiting for shared pool lock" in str(ld_exc.value)
            assert (time.monotonic() - t_ld0) < 0.5
            assert "ld_plug" not in pool_ld._pending_admissions
            assert "ld_plug" not in pool_ld._tenants
            assert host_ld._admission_rolled_back is True
            assert ld_stop_called == []  # Cleanup waits in background, never blocks timed-out caller!
        finally:
            pool_ld._get_lock().release()
        # Once lock is released, background idle cleanup stops the orphaned worker!
        await asyncio.sleep(0.05)
        assert ld_stop_called == [True]
        assert not pool_ld._get_lock().locked()
        host_ld.transport.close()

        # 30. Pre-dispatch rejection removes B from _tenants by identity while preserving roommates.
        store.create_pool(pool_id="predispatch_pop_pool", max_plugins=4)
        pool_pd = mgr.get_or_create_pool("predispatch_pop_pool")
        host_pd_rm = SharedPluginHost("pd_roommate", "x:Y", cfg_r, pool_id="predispatch_pop_pool", pool_manager=mgr)
        host_pd_b = SharedPluginHost("pd_b", "x:Y", cfg_r, pool_id="predispatch_pop_pool", pool_manager=mgr)
        pd_alive = [True]
        pd_proc = MagicMock()
        pd_proc.is_alive.side_effect = lambda: pd_alive[0]
        pool_pd._process = pd_proc
        pool_pd._control_transport = MagicMock()
        pool_pd._worker_gen = 3
        host_pd_rm._worker_gen = 3
        pool_pd._tenants["pd_roommate"] = host_pd_rm

        async def _die_right_after_ensure(*, timeout: float, incoming_plugin_id: str | None = None) -> None:
            del timeout, incoming_plugin_id
            # Worker dies right before pre-dispatch check!
            pd_alive[0] = False

        monkeypatch.setattr(pool_pd, "_ensure_worker_started_locked", _die_right_after_ensure)
        try:
            with pytest.raises(PoolUnavailableError):
                await pool_pd.load_tenant(host_pd_b, {"plugin_id": "pd_b"}, timeout=2.0)
            assert "pd_b" not in pool_pd._tenants
            assert "pd_b" not in pool_pd._pending_admissions
            assert host_pd_b._worker_gen is None
            assert host_pd_b._admission_rolled_back is True
            assert pool_pd._tenants.get("pd_roommate") is host_pd_rm
        finally:
            pool_pd._tenants.clear()
            pool_pd._process = None
            pool_pd._control_transport = None
            host_pd_rm.transport.close()
            host_pd_b.transport.close()

        # 31. Pending tenant B NEVER reuses an unclean worker (even when _tenants is empty),
        #     while clean unload still allows pending tenant B to reuse the worker.
        store.create_pool(pool_id="unclean_pending_pool", max_plugins=4)
        pool_up = mgr.get_or_create_pool("unclean_pending_pool")
        host_up_a = SharedPluginHost("up_a", "x:Y", cfg_r, pool_id="unclean_pending_pool", pool_manager=mgr)
        host_up_b = SharedPluginHost("up_b", "x:Y", cfg_r, pool_id="unclean_pending_pool", pool_manager=mgr)
        up_alive = [True]
        up_proc = MagicMock()
        up_proc.is_alive.side_effect = lambda: up_alive[0]
        up_proc.exitcode = None
        pool_up._process = up_proc
        pool_up._control_transport = MagicMock()
        pool_up._worker_gen = 10
        host_up_a._worker_gen = 10
        pool_up._tenants["up_a"] = host_up_a
        up_unload_entered = asyncio.Event()
        up_unload_release = asyncio.Event()
        up_stopped_gens: list[int] = []
        up_started_gens: list[int] = []

        async def _fake_up_ctrl(cmd: str, payload: dict, *, timeout: float) -> dict:
            del payload, timeout
            if cmd == "UNLOAD_PLUGIN":
                up_unload_entered.set()
                await up_unload_release.wait()
                return {
                    "success": True,
                    "data": {
                        "unloaded": True,
                        "clean": False,
                        "lingering_threads": ["stray-thread"],
                        "unclean_tasks_count": 0,
                    },
                }
            if cmd == "LOAD_PLUGIN":
                return {"success": True, "data": {"loaded": True}}
            return {"success": True}

        async def _fake_up_stop(*, timeout: float) -> bool:
            del timeout
            up_stopped_gens.append(pool_up._worker_gen)
            up_alive[0] = False
            up_proc.exitcode = 0
            pool_up._process = None
            pool_up._control_transport = None
            return True

        async def _fake_up_ensure(*, timeout: float, incoming_plugin_id: str | None = None) -> None:
            del timeout, incoming_plugin_id
            if (
                pool_up.is_alive()
                and pool_up._control_transport is not None
                and pool_up._tainted_worker_gen != pool_up._worker_gen
            ):
                return
            pool_up._worker_gen += 1
            pool_up._tainted_worker_gen = None
            new_p = MagicMock()
            new_p.is_alive.return_value = True
            new_p.exitcode = None
            pool_up._process = new_p
            pool_up._control_transport = MagicMock()
            up_started_gens.append(pool_up._worker_gen)

        monkeypatch.setattr(pool_up, "_send_control_request", _fake_up_ctrl)
        monkeypatch.setattr(pool_up, "_stop_worker_locked", _fake_up_stop)
        monkeypatch.setattr(pool_up, "_ensure_worker_started_locked", _fake_up_ensure)
        # Keep policy demotion check non-blocking and free of disk I/O during failure cleanup.
        monkeypatch.setattr(pool_up, "_can_auto_demote", lambda _pid: False)

        async def _reap_up_tasks(tasks: list[asyncio.Task[Any] | None]) -> None:
            pending = {t for t in tasks if t is not None and not t.done()}
            if not pending:
                return
            done, pending = await asyncio.wait(pending, timeout=2.0)
            for t in done:
                if not t.cancelled():
                    t.exception()
            if pending:
                for t in pending:
                    t.cancel()
                done2, _ = await asyncio.wait(pending, timeout=0.5)
                for t in done2:
                    if not t.cancelled():
                        t.exception()

        t_up_a: asyncio.Task[Any] | None = None
        t_up_b: asyncio.Task[Any] | None = None
        try:
            t_up_a = asyncio.create_task(pool_up.unload_tenant(host_up_a, timeout=2.0))
            await asyncio.wait_for(up_unload_entered.wait(), timeout=2.0)
            # B starts while A's UNLOAD_PLUGIN is in flight and _tenants is already empty!
            t_up_b = asyncio.create_task(
                pool_up.load_tenant(host_up_b, {"plugin_id": "up_b"}, timeout=2.0)
            )
            for _ in range(200):
                if "up_b" in pool_up._pending_admissions:
                    break
                await asyncio.sleep(0.01)
            assert "up_b" in pool_up._pending_admissions
            assert "up_b" not in pool_up._tenants
            assert not t_up_b.done()  # B waits for A's unload cleanliness outcome!
            up_unload_release.set()
            await asyncio.wait_for(t_up_a, timeout=2.0)
            res_up_b = await asyncio.wait_for(t_up_b, timeout=2.0)
            assert res_up_b["success"] is True
            assert up_stopped_gens == [10]  # Tainted gen 10 was stopped even though _tenants was empty!
            assert up_started_gens == [11]  # B spawned fresh gen 11 instead of reusing tainted gen 10!
            assert host_up_b._worker_gen == 11

            # Clean unload still allows a pending tenant C to reuse the existing gen 11 worker!
            host_up_c = SharedPluginHost("up_c", "x:Y", cfg_r, pool_id="unclean_pending_pool", pool_manager=mgr)
            up_clean_entered = asyncio.Event()
            up_clean_release = asyncio.Event()
            clean_load_plugins: list[str] = []

            async def _fake_up_ctrl_clean(cmd: str, payload: dict, *, timeout: float) -> dict:
                del timeout
                if cmd == "UNLOAD_PLUGIN":
                    up_clean_entered.set()
                    await up_clean_release.wait()
                    return {
                        "success": True,
                        "data": {
                            "unloaded": True,
                            "clean": True,
                            "lingering_threads": [],
                            "unclean_tasks_count": 0,
                        },
                    }
                if cmd == "LOAD_PLUGIN":
                    clean_load_plugins.append(str(payload.get("plugin_id") or ""))
                    return {"success": True, "data": {"loaded": True}}
                return {"success": True}

            monkeypatch.setattr(pool_up, "_send_control_request", _fake_up_ctrl_clean)
            t_up_b_unld: asyncio.Task[Any] | None = None
            t_up_c: asyncio.Task[Any] | None = None
            try:
                t_up_b_unld = asyncio.create_task(pool_up.unload_tenant(host_up_b, timeout=2.0))
                await asyncio.wait_for(up_clean_entered.wait(), timeout=2.0)
                t_up_c = asyncio.create_task(
                    pool_up.load_tenant(host_up_c, {"plugin_id": "up_c"}, timeout=2.0)
                )
                for _ in range(200):
                    if "up_c" in pool_up._pending_admissions:
                        break
                    await asyncio.sleep(0.01)
                assert "up_c" in pool_up._pending_admissions
                assert "up_c" not in pool_up._tenants
                assert "up_c" not in clean_load_plugins
                assert not t_up_c.done()
                up_clean_release.set()
                await asyncio.wait_for(t_up_b_unld, timeout=2.0)
                res_up_c = await asyncio.wait_for(t_up_c, timeout=2.0)
                assert res_up_c["success"] is True
                assert clean_load_plugins == ["up_c"]
                assert up_stopped_gens == [10]  # Gen 11 was NOT stopped on clean unload!
                assert up_started_gens == [11]  # Gen 11 was reused!
                assert host_up_c._worker_gen == 11
            finally:
                up_clean_release.set()
                await _reap_up_tasks([t_up_b_unld, t_up_c])
                host_up_c.transport.close()
        finally:
            up_unload_release.set()
            await _reap_up_tasks([t_up_a, t_up_b])
            pool_up._tenants.clear()
            pool_up._pending_admissions.clear()
            pool_up._process = None
            pool_up._control_transport = None
            host_up_a.transport.close()
            host_up_b.transport.close()

        # 32. Retiring an empty pool via shutdown_pool does NOT cancel in-flight watchdog
        #     sustained_blocking recovery handoff (owned by SharedHostManager._recovery_tasks).
        store.create_pool(pool_id="retire_recover_pool", max_plugins=4)
        pool_rr = mgr.get_or_create_pool("retire_recover_pool")
        host_rr = SharedPluginHost("rr_plug", "x:Y", cfg_r, pool_id="retire_recover_pool", pool_manager=mgr)
        rr_proc = MagicMock()
        rr_proc.is_alive.return_value = True
        rr_proc.exitcode = None
        pool_rr._process = rr_proc
        pool_rr._control_transport = MagicMock()
        pool_rr._worker_gen = 2
        host_rr._worker_gen = 2
        pool_rr._tenants["rr_plug"] = host_rr
        demote_rr_entered = asyncio.Event()
        demote_rr_release = asyncio.Event()
        recovered_rr: list[tuple[str, str]] = []
        orig_mgr_handler = mgr.get_migration_handler()

        async def _rr_handler(pid: str, reason: str) -> None:
            recovered_rr.append((pid, reason))

        async def _slow_rr_demote(*args, **kwargs):
            del args, kwargs
            demote_rr_entered.set()
            await demote_rr_release.wait()
            return MagicMock()

        async def _fake_rr_stop(*, timeout: float) -> bool:
            del timeout
            rr_proc.is_alive.return_value = False
            rr_proc.exitcode = 0
            pool_rr._process = None
            pool_rr._control_transport = None
            return True

        mgr.set_migration_handler(_rr_handler)
        monkeypatch.setattr(pool_rr, "_stop_worker_locked", _fake_rr_stop)
        monkeypatch.setattr(store, "arecord_demotion", _slow_rr_demote)
        try:
            pool_rr._handle_watchdog_event(
                {
                    "kind": "sustained_blocking",
                    "plugin_id": "rr_plug",
                    "attributed": True,
                    "duration_ms": 2500.0,
                    "p95_lag_ms": 900.0,
                }
            )
            await asyncio.wait_for(demote_rr_entered.wait(), timeout=2.0)
            # Pool is now empty while watchdog recovery awaits policy persistence.
            assert pool_rr.member_plugin_ids() == []
            # Default DELETE retires the empty pool immediately...
            assert await mgr.shutdown_pool("retire_recover_pool", timeout=2.0) is True
            assert mgr.get_pool("retire_recover_pool") is None
            # ...without cancelling the manager-owned recovery handoff!
            demote_rr_release.set()
            for _ in range(40):
                if recovered_rr:
                    break
                await asyncio.sleep(0.02)
            assert recovered_rr == [("rr_plug", "event_loop_blocking_demotion")]
        finally:
            demote_rr_release.set()
            mgr.set_migration_handler(orig_mgr_handler)
            host_rr.transport.close()
    finally:
        b_refresh_release.set()
        if b_refresh_tasks:
            await asyncio.gather(*b_refresh_tasks, return_exceptions=True)
        rev._watcher_pop("sub-cap-b")
        rev.set_tenant_callback_executor(None)
        loop4.set_task_factory(prev_factory4)
        multi4.close()


def test_multi_auditor_does_not_classify_shared_helper_module_as_host(tmp_path: Path) -> None:
    """Bug #4: frames in plugin.plugins._shared.* unwind to the calling tenant instead of bypassing as _HOST."""
    import types

    from plugin.core import system_audit as sa_mod
    from plugin.core.system_audit import MultiPluginSystemAuditor, SystemAuditor, SystemAuditor

    alpha_dir = tmp_path / "alpha"
    alpha_dir.mkdir()
    multi = MultiPluginSystemAuditor(project_root=tmp_path)
    alpha_auditor = SystemAuditor(
        plugin_dir=alpha_dir,
        sender=lambda _payload: None,
        project_root=tmp_path,
    )
    multi.register("alpha", alpha_auditor)
    try:
        # Execute a helper function whose __name__ is plugin.plugins._shared.rapidocr
        # invoked from a tenant frame in plugin.plugins.alpha.entry.
        shared_ns: dict[str, object] = {"__name__": "plugin.plugins._shared.rapidocr"}
        exec(
            "def call_resolve(multi_auditor):\n"
            "    return multi_auditor._resolve_attribution()\n",
            shared_ns,
        )
        tenant_ns: dict[str, object] = {
            "__name__": "plugin.plugins.alpha.entry",
            "call_resolve": shared_ns["call_resolve"],
        }
        exec(
            "def invoke_via_shared(multi_auditor):\n"
            "    return call_resolve(multi_auditor)\n",
            tenant_ns,
        )
        kind, pid, _origin = tenant_ns["invoke_via_shared"](multi)  # type: ignore[operator]
        assert kind == sa_mod._PLUGIN
        assert pid == "alpha"

        # Verify _match_frame directly returns _OTHER (never _HOST) for plugin.plugins._shared.*
        fake_frame = types.SimpleNamespace(
            f_code=types.SimpleNamespace(co_name="run", co_filename=str(tmp_path / "plugin" / "plugins" / "_shared" / "rapidocr.py")),
            f_globals={"__name__": "plugin.plugins._shared.rapidocr"},
        )
        assert multi._match_frame(fake_frame) == (sa_mod._OTHER, None)
        assert alpha_auditor is multi.get("alpha")
    finally:
        multi.close()


def test_plugin_spawned_thread_logging_routes_to_tenant_sink_not_shared_worker(
    tmp_path: Path,
) -> None:
    """Bug #5: get_plugin_logger / PluginFileLogger / get_logger('plugin.<id>.*') called from
    a plugin-spawned threading.Thread must land in Plugin_<id>.log, NOT SharedWorker_<pool>.log.

    Runs in an isolated child process so own_root=True never mutates pytest's process-wide
    root/project logger handlers.
    """
    import os
    import subprocess
    import sys

    repo_root = Path(__file__).resolve().parents[4]
    script = f"""
import logging
import threading
from pathlib import Path
from utils import logger_config
from plugin import logging_config
from plugin.core.plugin_logger import PluginFileLogger
from plugin.sdk.shared.logging import get_plugin_logger

tmp = Path({str(tmp_path)!r})
logger_config._get_development_log_directory = lambda: tmp / "application" / "logs"
logger_config._get_writable_application_directory = lambda: tmp / "application"

worker_logger, worker_cfg = logging_config.setup_plugin_logging("SharedWorker_pool_t5", own_root=True)
assert worker_cfg is not None and worker_cfg.log_file is not None
worker_logger.info("worker-own-log-marker")
_adapter, cfg = logging_config.setup_tenant_plugin_logging("thread_plug", log_level=logging.INFO)
assert cfg is not None

errors = []
def _bg():
    try:
        assert logging_config._PLUGIN_LOG_SERVICE.get() is None
        get_plugin_logger("thread_plug", "worker").info("bg-get-plugin-logger-marker")
        PluginFileLogger("thread_plug", tmp).setup().info("bg-file-logger-marker")
        logging_config.get_logger("plugin.thread_plug.raw").info("bg-raw-logger-marker")
    except BaseException as exc:
        errors.append(exc)

try:
    t = threading.Thread(target=_bg)
    t.start()
    t.join(timeout=5.0)
    assert not t.is_alive()
    assert not errors, errors

    plugin_log_text = cfg.log_file.read_text(encoding="utf-8")
    assert "bg-get-plugin-logger-marker" in plugin_log_text
    assert "bg-file-logger-marker" in plugin_log_text
    assert "bg-raw-logger-marker" in plugin_log_text

    worker_text = worker_cfg.log_file.read_text(encoding="utf-8")
    assert "worker-own-log-marker" in worker_text
    assert "bg-get-plugin-logger-marker" not in worker_text
    assert "bg-file-logger-marker" not in worker_text
    assert "bg-raw-logger-marker" not in worker_text
finally:
    logging_config.close_tenant_plugin_logging("thread_plug")
"""
    env = dict(os.environ)
    env["NEKO_STORAGE_SELECTED_ROOT"] = str(tmp_path)
    env.pop("NEKO_PLUGIN_SERVICE_NAME", None)
    env["PYTHONPATH"] = str(repo_root) + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else ""
    )
    proc = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(repo_root),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"


@pytest.mark.asyncio
async def test_install_task_factory_honors_explicit_clean_context_argument(tmp_path: Path) -> None:
    """Bug #6: loop.create_task(coro, context=contextvars.Context()) inside a tenant scope must NOT
    be wrapped with tenant attribution or registered in tenant.bg_tasks."""
    import contextvars
    from unittest.mock import MagicMock

    from plugin.core import shared_worker as sw_mod
    from plugin.core.shared_worker import (
        _ACTIVE_TENANT_ID,
        _SharedPluginTenant,
        _SharedWorkerRuntime,
        _tenant_execution_scope,
    )
    from plugin.core.system_audit import MultiPluginSystemAuditor

    loop = asyncio.get_running_loop()
    prev_factory = loop.get_task_factory()
    multi = MultiPluginSystemAuditor(project_root=tmp_path)
    runtime = _SharedWorkerRuntime(
        pool_id="ctx_factory_pool",
        control_transport=MagicMock(),
        sync_ctx=MagicMock(),
        async_ctx=MagicMock(),
        multi_auditor=multi,
        project_root=tmp_path,
        worker_logger=MagicMock(),
    )
    cfg = tmp_path / "plugin.toml"
    cfg.write_text('[plugin]\nid = "ctx_plug"\nversion = "1.0.0"\nentry = "x:Y"\n', encoding="utf-8")
    tenant = _SharedPluginTenant(
        plugin_id="ctx_plug",
        service_name="Plugin_ctx_plug",
        entry_point="x:Y",
        config_path=cfg,
        logger=MagicMock(),
        ctx=MagicMock(),
        instance=MagicMock(),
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
        persist_mode="none",
        executor=MagicMock(),
        load_gen=1,
    )
    runtime.tenants["ctx_plug"] = tenant
    runtime.install_task_factory(loop)
    try:
        seen_clean_tenant: list[str | None] = []
        seen_inherited_tenant: list[str | None] = []
        clean_release = asyncio.Event()

        async def _clean_bg() -> str:
            seen_clean_tenant.append(_ACTIVE_TENANT_ID.get())
            await clean_release.wait()
            return "clean-ok"

        async def _inherited_bg() -> str:
            seen_inherited_tenant.append(_ACTIVE_TENANT_ID.get())
            return "inherited-ok"

        with _tenant_execution_scope("ctx_plug", "Plugin_ctx_plug"):
            clean_task = loop.create_task(_clean_bg(), context=contextvars.Context())
            inherited_task = loop.create_task(_inherited_bg())
            assert clean_task not in tenant.bg_tasks
            assert inherited_task in tenant.bg_tasks

        assert await asyncio.wait_for(inherited_task, timeout=2.0) == "inherited-ok"
        assert seen_inherited_tenant == ["ctx_plug"]
        assert not clean_task.done()
        clean_release.set()
        assert await asyncio.wait_for(clean_task, timeout=2.0) == "clean-ok"
        assert seen_clean_tenant == [None]
        assert sw_mod._ACTIVE_TENANT_ID.get() is None
    finally:
        loop.set_task_factory(prev_factory)
        multi.close()


@pytest.mark.asyncio
async def test_shared_host_coderabbit_round7_policy_cache_stale_gen_recycle_and_cross_loop_shutdown(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify CodeRabbit Review 6281119392 fixes:
    1) apply_policy_update syncs _last_known_policy so deleting the pool keeps auto_demote=False;
    2) stale expected_worker_gen passed to _recycle_worker_and_recover leaves replacement worker intact;
    3) worker recycle during roommate UNLOAD_PLUGIN resolves via _WorkerStoppedError (not CancelledError),
       confirms old process exit, returns unloaded=True, and does NOT falsely demote the roommate;
    4) shutdown_all() cancels and awaits foreign-loop recovery tasks on their owning loop without ValueError.
    """
    from unittest.mock import MagicMock

    from plugin.core.shared_host import SharedHostManager, SharedPluginHost
    from plugin.server.infrastructure.tenant_policy import TenantPolicyStore

    store = TenantPolicyStore(path=tmp_path / "cr7_policy.json")
    mgr = SharedHostManager(policy_store=store)
    cfg = tmp_path / "plugin.toml"
    cfg.write_text('[plugin]\nid = "cr7_a"\nversion = "1.0.0"\nentry = "x:Y"\n', encoding="utf-8")

    # 1. PUT auto_demote=False updates _last_known_policy so subsequent delete_pool cannot revert it.
    store.create_pool(pool_id="cr7_cache_pool", max_plugins=4, auto_demote=True)
    pool_c = mgr.get_or_create_pool("cr7_cache_pool")
    assert pool_c._can_auto_demote("cr7_a") is True
    updated_pol = store.update_pool("cr7_cache_pool", auto_demote=False)
    await pool_c.apply_policy_update(updated_pol)
    store.delete_pool("cr7_cache_pool")
    assert pool_c._can_auto_demote("cr7_a") is False

    # 2. Stale expected_worker_gen in _recycle_worker_and_recover does NOT touch replacement gen.
    store.create_pool(pool_id="cr7_gen_pool", max_plugins=4)
    pool_g = mgr.get_or_create_pool("cr7_gen_pool")
    pool_g._worker_gen = 2
    replacement_proc = MagicMock()
    replacement_proc.is_alive.return_value = True
    replacement_proc.exitcode = None
    pool_g._process = replacement_proc
    host_g = SharedPluginHost("cr7_g", "x:Y", cfg, pool_id="cr7_gen_pool", pool_manager=mgr)
    host_g._worker_gen = 2
    pool_g._tenants["cr7_g"] = host_g
    stop_called_g: list[bool] = []

    async def _spy_stop_g(*, timeout: float) -> bool:
        del timeout
        stop_called_g.append(True)
        return True

    monkeypatch.setattr(pool_g, "_stop_worker_locked", _spy_stop_g)
    try:
        await pool_g._recycle_worker_and_recover(
            reason="worker_stall_recovery",
            blamed_plugin_id=None,
            blamed_reason=None,
            blamed_evidence=None,
            expected_worker_gen=1,
        )
        assert stop_called_g == []
        assert "cr7_g" in pool_g._tenants
        assert pool_g._process is replacement_proc
    finally:
        pool_g._tenants.clear()
        pool_g._process = None
        host_g.transport.close()

    # 3. Concurrent roommate unload interrupted by worker recycle returns unloaded=True (not CancelledError)
    #    and does NOT record a false watchdog demotion against the innocent roommate.
    store.create_pool(pool_id="cr7_unload_pool", max_plugins=4)
    pool_u = mgr.get_or_create_pool("cr7_unload_pool")
    pool_u._worker_gen = 1
    proc_u = MagicMock()
    proc_alive = [True]
    proc_u.is_alive.side_effect = lambda: proc_alive[0]
    proc_u.exitcode = None
    pool_u._process = proc_u
    pool_u._control_transport = MagicMock()
    host_b = SharedPluginHost("cr7_b", "x:Y", cfg, pool_id="cr7_unload_pool", pool_manager=mgr)
    host_b._worker_gen = 1
    pool_u._tenants["cr7_b"] = host_b

    b_rpc_entered = asyncio.Event()

    async def _send_control_b(cmd: str, payload: dict, *, timeout: float = 15.0):
        del payload, timeout
        assert cmd == "UNLOAD_PLUGIN"
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        pool_u._pending_control["req-b"] = fut
        b_rpc_entered.set()
        return await fut

    def _term_u(proc: object, timeout: float) -> bool:
        del proc, timeout
        proc_alive[0] = False
        proc_u.exitcode = 0
        return True

    monkeypatch.setattr(pool_u, "_send_control_request", _send_control_b)
    monkeypatch.setattr(pool_u, "_terminate_process_sync", _term_u)
    try:
        unload_b_task = asyncio.create_task(pool_u.unload_tenant(host_b, timeout=2.0))
        await asyncio.wait_for(b_rpc_entered.wait(), timeout=2.0)
        # Simulate tenant A's unclean unload recycling the shared worker under the pool lock!
        async with pool_u._get_lock():
            await pool_u._cleanup_worker_resources_locked(join_timeout=1.0)
        res_b = await asyncio.wait_for(unload_b_task, timeout=2.0)
        assert isinstance(res_b, dict)
        assert res_b["success"] is True
        assert res_b["data"]["unloaded"] is True
        assert res_b["data"]["worker_exited"] is True
        assert res_b["data"]["clean"] is True
        assert store.snapshot().watchdog_demotions.get("cr7_b") is None
    finally:
        host_b.transport.close()

    # 4. shutdown_all() cancels and awaits foreign-loop recovery tasks on their owning loop cleanly.
    foreign_loop = asyncio.new_event_loop()
    foreign_ready = threading.Event()
    foreign_task_started = threading.Event()
    foreign_task_cancelled = threading.Event()

    def _run_foreign() -> None:
        asyncio.set_event_loop(foreign_loop)
        foreign_ready.set()
        foreign_loop.run_forever()

    foreign_thread = threading.Thread(target=_run_foreign, daemon=True)
    foreign_thread.start()
    assert foreign_ready.wait(timeout=2.0)

    async def _foreign_recovery() -> None:
        foreign_task_started.set()
        try:
            await asyncio.sleep(60.0)
        except asyncio.CancelledError:
            foreign_task_cancelled.set()
            raise

    async def _spawn_on_foreign() -> asyncio.Task:
        return mgr.spawn_recovery_task(_foreign_recovery(), name="foreign-recovery-test")

    try:
        spawn_fut = asyncio.run_coroutine_threadsafe(_spawn_on_foreign(), foreign_loop)
        foreign_task = spawn_fut.result(timeout=2.0)
        assert foreign_task_started.wait(timeout=2.0)
        await asyncio.wait_for(mgr.shutdown_all(timeout=2.0), timeout=3.0)
        assert foreign_task_cancelled.wait(timeout=2.0)
        assert foreign_task.done()
        assert foreign_task not in mgr._recovery_tasks
    finally:
        foreign_loop.call_soon_threadsafe(foreign_loop.stop)
        foreign_thread.join(timeout=2.0)
        foreign_loop.close()


@pytest.mark.asyncio
async def test_coderabbit_round8_core_worker_and_host_hardening(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cover CodeRabbit Review 6281972725 core runtime fixes:
    1) Dedicated FREEZE reply bypasses a saturated default threadpool executor;
    2) restore_frozen_plugin_state sets _restored_from_freeze=True even if clear() fails;
    3) handle_ui_context preserves the 1ms remaining-budget floor (20ms -> ~10ms, not 0.0);
    4) install_task_factory tracks direct plugin-frame create_task(..., context=Context())
       in tenant.bg_tasks while preserving clean execution context and excluding host tasks;
    5) unsent UNLOAD_PLUGIN hitting closed transport during worker recycle converts to
       _WorkerStoppedError, consumes fut.exception(), and does not demote roommate;
    6) _admit_tenant_locked rejects stale shared placement after global disable with
       PoolUnavailableError(..., 'shared_host_disabled');
    7) shutdown_all() keeps unsettled foreign-loop recovery tasks in _recovery_tasks and
       returns False until their done callback cleans them up;
    8) SharedPluginHost._prepare_startup_config_snapshot_core(fail_closed=True) passes
       strict_profile_read=True to resolve_plugin_config_from_path.
    """
    import concurrent.futures
    import contextvars
    import importlib.util
    import sys
    import time
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock

    from plugin.core import child_runner as cr_mod
    from plugin.core.shared_host import (
        PoolUnavailableError,
        SharedHostManager,
        SharedPluginHost,
    )
    from plugin.core.shared_worker import (
        _ACTIVE_TENANT_ID,
        _SharedPluginTenant,
        _SharedWorkerRuntime,
        _tenant_execution_scope,
    )
    from plugin.core.system_audit import MultiPluginSystemAuditor, SystemAuditor
    from plugin.core.tenant_kernel import TenantCommandKernel, restore_frozen_plugin_state
    from plugin.core.zmq_transport import CH_CMD
    from plugin.server.infrastructure.tenant_policy import TenantPolicyStore

    # 1. Dedicated FREEZE reply bypasses saturated default executor (send_control_response_via_thread=False).
    loop = asyncio.get_running_loop()
    tiny_exec = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    exec_busy = threading.Event()
    exec_release = threading.Event()

    def _hog_executor() -> None:
        exec_busy.set()
        exec_release.wait(timeout=5.0)

    hog_fut = tiny_exec.submit(_hog_executor)
    assert exec_busy.wait(timeout=2.0)
    prev_default_exec = loop._default_executor  # type: ignore[attr-defined]
    loop.set_default_executor(tiny_exec)
    sent_replies: list[dict] = []

    class _RecordingSender:
        def put(self, payload: dict, timeout: float | None = None) -> None:
            assert timeout == 10.0
            sent_replies.append(payload)

    try:
        ctx_frz = SimpleNamespace(_image_uploads_blocked=False)
        kernel_frz = TenantCommandKernel(
            plugin_id="frz_plug",
            ctx=ctx_frz,
            instance=object(),
            logger=MagicMock(),
            res_sender=_RecordingSender(),
            entry_map={},
            entry_meta_map={},
            events_by_type={},
            ui_context_map={},
            freezable_keys=[],
            persist_mode="off",
            executor=MagicMock(),
            run_tasks={},
            iter_methods=lambda _inst: [],
            ui_context_budget_fn=cr_mod._ui_context_provider_budget,
            await_within_budget_fn=cr_mod._await_within_budget,
            resolve_cancel_run_id_fn=lambda _m: None,
            resolve_trigger_task_key_fn=lambda m: str(m.get("req_id") or "k"),
            persist_state_fn=AsyncMock(),
            run_with_downlink_fn=AsyncMock(),
            handle_config_update_fn=AsyncMock(),
            send_response_via_thread=True,
            send_control_response_via_thread=False,
        )
        keep_running = await asyncio.wait_for(
            kernel_frz.dispatch_message(CH_CMD, {"type": "FREEZE", "req_id": "frz-1"}),
            timeout=1.0,
        )
        assert keep_running is False
        assert len(sent_replies) == 1
        assert sent_replies[0]["success"] is True
        assert sent_replies[0]["data"]["frozen"] is True
    finally:
        exec_release.set()
        hog_fut.result(timeout=2.0)
        loop._default_executor = prev_default_exec  # type: ignore[attr-defined]
        tiny_exec.shutdown(wait=True)

    # 2. restore_frozen_plugin_state keeps _restored_from_freeze=True even when clear() fails.
    class _FailClearPersistence:
        async def has_saved_state(self):
            return SimpleNamespace(is_ok=lambda: True, value=True)

        async def load(self, inst):
            inst.counter = 42
            return SimpleNamespace(is_ok=lambda: True, value=True)

        async def clear(self):
            return SimpleNamespace(is_ok=lambda: False, error="EACCES")

    inst_rst = SimpleNamespace(_state_persistence=_FailClearPersistence(), counter=0)
    ctx_rst = SimpleNamespace(_restored_from_freeze=False)
    warn_log = MagicMock()
    restored = await restore_frozen_plugin_state(
        inst_rst,
        ctx_rst,
        ["counter"],
        logger=warn_log,
        log_prefix="[Test]",
    )
    assert restored is True
    assert inst_rst.counter == 42
    assert ctx_rst._restored_from_freeze is True
    assert warn_log.warning.called

    # 3. handle_ui_context preserves the 1ms floor when 20ms remains (budget ~10ms, NOT 0.0).
    ui_replies: list[dict] = []
    seen_budgets: list[float] = []

    async def _capture_budget(awaitable, budget: float):
        seen_budgets.append(budget)
        return await cr_mod._await_within_budget(awaitable, budget)

    async def _fast_provider():
        return {"ok": True}

    class _UiSender:
        def put(self, payload: dict, timeout: float | None = None) -> None:
            del timeout
            ui_replies.append(payload)

    kernel_ui = TenantCommandKernel(
        plugin_id="ui_plug",
        ctx=SimpleNamespace(),
        instance=object(),
        logger=MagicMock(),
        res_sender=_UiSender(),
        entry_map={},
        entry_meta_map={},
        events_by_type={},
        ui_context_map={"main": _fast_provider},
        freezable_keys=[],
        persist_mode="off",
        executor=MagicMock(),
        run_tasks={},
        iter_methods=lambda _inst: [],
        ui_context_budget_fn=cr_mod._ui_context_provider_budget,
        await_within_budget_fn=_capture_budget,
        resolve_cancel_run_id_fn=lambda _m: None,
        resolve_trigger_task_key_fn=lambda m: str(m.get("req_id") or "k"),
        persist_state_fn=AsyncMock(),
        run_with_downlink_fn=AsyncMock(),
        handle_config_update_fn=AsyncMock(),
        send_response_via_thread=False,
    )
    await kernel_ui.handle_ui_context(
        {
            "req_id": "ui-40ms",
            "context_id": "main",
            "timeout": 5.0,
            "_request_deadline_monotonic": time.monotonic() + 0.04,
        }
    )
    assert len(seen_budgets) == 1
    assert 0.0 < seen_budgets[0] <= 0.04
    assert ui_replies[-1]["success"] is True
    assert ui_replies[-1]["data"]["state"] == {"ok": True}
    assert ui_replies[-1]["data"]["context_error"] is None

    # Expired deadline skips invoking provider completely and degrades cleanly.
    slow_called = False

    async def _slow_provider():
        nonlocal slow_called
        slow_called = True
        await asyncio.sleep(1.0)
        return {"ok": False}

    kernel_ui.ui_context_map["slow"] = _slow_provider
    await kernel_ui.handle_ui_context(
        {
            "req_id": "ui-expired",
            "context_id": "slow",
            "timeout": 5.0,
            "_request_deadline_monotonic": time.monotonic() - 0.01,
        }
    )
    assert slow_called is False
    assert len(seen_budgets) == 1
    assert ui_replies[-1]["success"] is True
    assert ui_replies[-1]["data"]["context_error"] is not None

    # 4. install_task_factory tracks direct plugin-frame create_task(..., context=Context())
    #    in tenant.bg_tasks while keeping clean execution context, and excludes host/non-plugin tasks.
    plug_dir = tmp_path / "clean_ctx_plugin"
    plug_dir.mkdir()
    plug_mod_file = plug_dir / "spawner_mod.py"
    plug_mod_file.write_text(
        "import asyncio\n"
        "import contextvars\n"
        "def spawn_empty_ctx(coro):\n"
        "    return asyncio.create_task(coro, context=contextvars.Context())\n"
        "def spawn_ctx_run(coro):\n"
        "    return contextvars.Context().run(asyncio.create_task, coro)\n",
        encoding="utf-8",
    )
    spec = importlib.util.spec_from_file_location("spawner_mod_r8", plug_mod_file)
    assert spec is not None and spec.loader is not None
    spawner_mod = importlib.util.module_from_spec(spec)
    sys.modules["spawner_mod_r8"] = spawner_mod
    spec.loader.exec_module(spawner_mod)

    multi_r8 = MultiPluginSystemAuditor(project_root=tmp_path)
    multi_r8.register(
        "ctx_owner_p",
        SystemAuditor(
            plugin_dir=plug_dir,
            sender=lambda _payload: None,
            project_root=tmp_path,
        ),
    )
    runtime_r8 = _SharedWorkerRuntime(
        pool_id="ctx_r8_pool",
        control_transport=MagicMock(),
        sync_ctx=MagicMock(),
        async_ctx=MagicMock(),
        multi_auditor=multi_r8,
        project_root=tmp_path,
        worker_logger=MagicMock(),
    )
    cfg_r8 = plug_dir / "plugin.toml"
    cfg_r8.write_text('[plugin]\nid = "ctx_owner_p"\nversion = "1.0.0"\nentry = "x:Y"\n', encoding="utf-8")
    tenant_r8 = _SharedPluginTenant(
        plugin_id="ctx_owner_p",
        service_name="Plugin_ctx_owner_p",
        entry_point="x:Y",
        config_path=cfg_r8,
        logger=MagicMock(),
        ctx=MagicMock(),
        instance=MagicMock(),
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
        persist_mode="none",
        executor=MagicMock(),
        load_gen=1,
    )
    runtime_r8.tenants["ctx_owner_p"] = tenant_r8
    prev_factory_r8 = loop.get_task_factory()
    runtime_r8.install_task_factory(loop)
    try:
        seen_plug_ctx: list[str | None] = []
        seen_run_ctx: list[str | None] = []
        gate = asyncio.Event()

        async def _plug_bg(bucket: list[str | None]) -> None:
            bucket.append(_ACTIVE_TENANT_ID.get())
            await gate.wait()

        with _tenant_execution_scope("ctx_owner_p", "Plugin_ctx_owner_p"):
            t_plugin_empty = spawner_mod.spawn_empty_ctx(_plug_bg(seen_plug_ctx))
            t_plugin_run = spawner_mod.spawn_ctx_run(_plug_bg(seen_run_ctx))
            t_host_clean = loop.create_task(_plug_bg([]), context=contextvars.Context())
            t_internal = runtime_r8._create_internal_task(_plug_bg([]), name="worker-internal-r8")

        assert t_plugin_empty in tenant_r8.bg_tasks
        assert t_plugin_run in tenant_r8.bg_tasks
        assert t_host_clean not in tenant_r8.bg_tasks
        assert t_internal not in tenant_r8.bg_tasks

        await asyncio.sleep(0.02)
        assert seen_plug_ctx == [None]
        assert seen_run_ctx == [None]

        # Draining tenant bg_tasks cancels both plugin-spawned tasks while leaving host/internal intact.
        unclean = await runtime_r8._cancel_and_drain_tasks(
            list(tenant_r8.bg_tasks),
            tracked_set=tenant_r8.bg_tasks,
            deadline=time.monotonic() + 1.0,
        )
        assert unclean == 0
        assert t_plugin_empty.cancelled()
        assert t_plugin_run.cancelled()
        assert not t_host_clean.done()
        assert not t_internal.done()
        gate.set()
        await asyncio.gather(t_host_clean, t_internal)
    finally:
        loop.set_task_factory(prev_factory_r8)
        multi_r8.close()
        sys.modules.pop("spawner_mod_r8", None)

    # 5. Unsent UNLOAD_PLUGIN whose send_command fails on transport close during recycle
    #    converts to _WorkerStoppedError, consumes fut.exception(), and never demotes roommate.
    store_r8 = TenantPolicyStore(path=tmp_path / "r8_policy.json")
    mgr_r8 = SharedHostManager(policy_store=store_r8)
    store_r8.create_pool(pool_id="r8_unsent_pool", max_plugins=4, auto_demote=True)
    pool_u = mgr_r8.get_or_create_pool("r8_unsent_pool")
    host_u = SharedPluginHost("r8_roommate", "x:Y", cfg_r8, pool_id="r8_unsent_pool", pool_manager=mgr_r8)
    send_entered = asyncio.Event()
    send_release = asyncio.Event()
    fake_proc_u = MagicMock()
    fake_proc_u.is_alive.return_value = True
    fake_proc_u.exitcode = None

    class _ClosingTransport:
        def __init__(self) -> None:
            self.closed = False

        async def send_command(self, _wire: dict) -> None:
            send_entered.set()
            await send_release.wait()
            raise RuntimeError("Downlink is closed")

        def close(self) -> None:
            self.closed = True
            send_release.set()

    fake_transport_u = _ClosingTransport()
    pool_u._process = fake_proc_u
    pool_u._control_transport = fake_transport_u  # type: ignore[assignment]
    pool_u._worker_gen = 9
    pool_u._owner_loop = loop
    pool_u._tenants["r8_roommate"] = host_u
    host_u._worker_gen = 9
    host_u._in_pool = True

    def _term_u(proc, _t: float) -> bool:
        proc.is_alive.return_value = False
        proc.exitcode = 0
        return True

    monkeypatch.setattr(pool_u, "_terminate_process_sync", _term_u)
    try:
        unload_u_task = asyncio.create_task(pool_u.unload_tenant(host_u, timeout=2.0))
        await asyncio.wait_for(send_entered.wait(), timeout=2.0)
        # Recycle tears down worker while UNLOAD_PLUGIN is still awaiting send_command()!
        await pool_u._cleanup_worker_resources_locked(join_timeout=1.0)
        res_u = await asyncio.wait_for(unload_u_task, timeout=2.0)
        assert res_u["success"] is True
        assert res_u["data"]["unloaded"] is True
        assert res_u["data"]["clean"] is True
        assert res_u["data"]["worker_exited"] is True
        assert store_r8.policy_snapshot().watchdog_demotions.get("r8_roommate") is None
    finally:
        host_u.transport.close()

    # 6. _admit_tenant_locked rejects stale shared placement right after global disable.
    monkeypatch.delenv("NEKO_PLUGIN_SHARED_HOST_ENABLED", raising=False)
    store_r8.create_pool(pool_id="r8_disable_pool", max_plugins=4)
    pool_dis = mgr_r8.get_or_create_pool("r8_disable_pool")
    store_r8.set_shared_host_enabled(False)
    host_dis = SharedPluginHost("r8_dis_plug", "x:Y", cfg_r8, pool_id="r8_disable_pool", pool_manager=mgr_r8)
    try:
        with pytest.raises(PoolUnavailableError) as dis_exc:
            await pool_dis.load_tenant(host_dis, {"plugin_id": "r8_dis_plug"}, timeout=2.0)
        assert "shared_host_disabled" in dis_exc.value.reason
        assert pool_dis.member_plugin_ids() == []
    finally:
        host_dis.transport.close()

    # 7. shutdown_all() retains unsettled foreign-loop recovery tasks in _recovery_tasks and
    #    returns False until they finish and their done callback discards them.
    foreign_loop_u = asyncio.new_event_loop()
    foreign_ready_u = threading.Event()
    stubborn_started = threading.Event()
    stubborn_release = threading.Event()

    def _run_foreign_u() -> None:
        asyncio.set_event_loop(foreign_loop_u)
        foreign_ready_u.set()
        foreign_loop_u.run_forever()

    foreign_thread_u = threading.Thread(target=_run_foreign_u, daemon=True)
    foreign_thread_u.start()
    assert foreign_ready_u.wait(timeout=2.0)

    async def _stubborn_recovery() -> None:
        stubborn_started.set()
        while not stubborn_release.is_set():
            try:
                await asyncio.sleep(0.02)
            except asyncio.CancelledError:
                # Simulate shielded inner stop/operation lock that ignores outer cancel briefly.
                continue

    async def _spawn_stubborn() -> asyncio.Task:
        return mgr_r8.spawn_recovery_task(_stubborn_recovery(), name="stubborn-foreign-recovery")

    try:
        stubborn_task = asyncio.run_coroutine_threadsafe(_spawn_stubborn(), foreign_loop_u).result(timeout=2.0)
        assert stubborn_started.wait(timeout=2.0)
        settled_first = await asyncio.wait_for(mgr_r8.shutdown_all(timeout=0.05), timeout=3.0)
        assert settled_first is False
        assert not stubborn_task.done()
        assert stubborn_task in mgr_r8._recovery_tasks

        # Once the inner operation settles, a second shutdown_all() (or done callback) completes cleanly.
        stubborn_release.set()
        settled_second = await asyncio.wait_for(mgr_r8.shutdown_all(timeout=2.0), timeout=3.0)
        assert settled_second is True
        assert stubborn_task.done()
        assert stubborn_task not in mgr_r8._recovery_tasks
    finally:
        stubborn_release.set()
        foreign_loop_u.call_soon_threadsafe(foreign_loop_u.stop)
        foreign_thread_u.join(timeout=2.0)
        foreign_loop_u.close()

    # 8. _prepare_startup_config_snapshot_core passes strict_profile_read=fail_closed.
    from plugin.server.infrastructure import config_resolver as cr_cfg_mod

    observed_strict: list[bool] = []

    def _spy_resolve_cfg(*args, strict_profile_read: bool = False, **kwargs):
        del args, kwargs
        observed_strict.append(strict_profile_read)
        if strict_profile_read:
            raise OSError("unreadable active profile")
        return {"effective_config": {"plugin": {}}, "config_fingerprint": "fp-ok"}

    monkeypatch.setattr(cr_cfg_mod, "resolve_plugin_config_from_path", _spy_resolve_cfg)
    host_strict = SharedPluginHost("r8_strict", "x:Y", cfg_r8, pool_id="r8_disable_pool", pool_manager=mgr_r8)
    try:
        with pytest.raises(OSError, match="unreadable active profile"):
            host_strict._prepare_startup_config_snapshot_core(fail_closed=True)
        res_non_strict = host_strict._prepare_startup_config_snapshot_core(fail_closed=False)
        assert res_non_strict is not None
        assert observed_strict == [True, False]
    finally:
        host_strict.transport.close()


@pytest.mark.asyncio
async def test_shared_runtime_coderabbit_round9_fixes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify CodeRabbit Review 6283381205 core & lifecycle fixes:
    1) _send_control_request timeout while worker is stopping converts to _WorkerStoppedError;
    2) load_tenant admission reads policy + effective switch in one run_with_policy_lock pass
       and rejects stale assignment switched to dedicated after planning;
    3) shutdown_all() bounds stubborn same-loop recovery tasks and returns False;
    4) deferred plugin task via loop.call_soon(..., context=Context()) keeps unload cleanup
       ownership via plugin coroutine attribution while preserving explicit clean context;
    5) shared FREEZE reply bypasses saturated tenant default executor via control_reply_executor;
    6) expired UI_CONTEXT deadline skips invoking sync provider and preserves actions;
    7) FREEZE reply delivery failure keeps command loop alive, reopens image uploads, and
       clears any persisted freeze checkpoint;
    8) PluginServerLifecycle shutdown propagates shared shutdown_all() == False into had_host_errors.
    """
    import concurrent.futures
    import contextvars
    import importlib.util
    import queue
    import time
    from unittest.mock import AsyncMock, MagicMock

    from plugin.core.shared_host import (
        PoolUnavailableError,
        SharedHostManager,
        SharedPluginHost,
        SharedWorkerPool,
        _WorkerStoppedError,
    )
    from plugin.core.shared_worker import (
        _SharedPluginTenant,
        _SharedWorkerRuntime,
    )
    from plugin.core.system_audit import MultiPluginSystemAuditor, SystemAuditor
    from plugin.core.tenant_kernel import TenantCommandKernel
    from plugin.core.zmq_transport import CH_CMD
    from plugin.server.infrastructure.tenant_policy import TenantPolicyStore

    store = TenantPolicyStore(path=tmp_path / "r9_host_state.json")
    store.create_pool(pool_id="r9_pool", max_plugins=4)
    mgr = SharedHostManager(policy_store=store)
    pool = SharedWorkerPool("r9_pool", manager=mgr, policy_store=store)
    mgr._pools["r9_pool"] = pool

    # 1. _send_control_request timeout while _stopping_worker=True -> _WorkerStoppedError.
    class _SlowTransport:
        async def send_command(self, _wire: dict) -> None:
            await asyncio.sleep(5.0)

    pool._control_transport = _SlowTransport()  # type: ignore[assignment]
    pool.is_alive = lambda: True  # type: ignore[method-assign]
    pool._stopping_worker = True
    with pytest.raises(_WorkerStoppedError):
        await pool._send_control_request("UNLOAD_PLUGIN", {"plugin_id": "rm1"}, timeout=0.03)
    pool._stopping_worker = False
    pool._control_transport = None

    # 2. Admission reads policy + effective switch in one run_with_policy_lock pass (no nested
    #    effective_shared_host_enabled call) and rejects post-plan dedicated override.
    eff_calls = 0
    orig_eff = store.effective_shared_host_enabled

    def _spy_eff(*args, **kwargs):
        nonlocal eff_calls
        eff_calls += 1
        return orig_eff(*args, **kwargs)

    monkeypatch.setattr(store, "effective_shared_host_enabled", _spy_eff)
    store.set_assignment("r9_ded_plug", target_mode="dedicated", lock_assignment=True)
    cfg = tmp_path / "r9_plug" / "plugin.toml"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text('[plugin]\nid = "r9_ded_plug"\nversion = "1.0.0"\nentry = "main:Demo"\n', encoding="utf-8")
    host_ded = SharedPluginHost(
        "r9_ded_plug",
        "main:Demo",
        cfg,
        pool_id="r9_pool",
        pool_manager=mgr,
        plugin_version="1.0.0",
    )
    try:
        with pytest.raises(PoolUnavailableError) as exc_info:
            await pool.load_tenant(host_ded, {"plugin_id": "r9_ded_plug"}, timeout=2.0)
        assert exc_info.value.unavailable_reason == "assignment_changed_to_dedicated"
        assert eff_calls == 0, "run_with_policy_lock admission must not call effective_shared_host_enabled()"
    finally:
        host_ded.transport.close()

    # 3. Same-loop stubborn recovery task is bounded by shutdown_all() and returns False.
    stubborn_started = asyncio.Event()
    stubborn_release = asyncio.Event()
    prompt_done = asyncio.Event()

    async def _same_loop_stubborn() -> None:
        stubborn_started.set()
        while not stubborn_release.is_set():
            try:
                await stubborn_release.wait()
            except asyncio.CancelledError:
                pass

    async def _same_loop_prompt() -> None:
        try:
            await asyncio.sleep(60.0)
        finally:
            prompt_done.set()

    t_stubborn = mgr.spawn_recovery_task(_same_loop_stubborn(), name="same-loop-stubborn")
    t_prompt = mgr.spawn_recovery_task(_same_loop_prompt(), name="same-loop-prompt")
    await asyncio.wait_for(stubborn_started.wait(), timeout=2.0)
    shutdown_task = asyncio.create_task(mgr.shutdown_all(timeout=0.05))
    try:
        t0 = time.monotonic()
        done_sd, _pending_sd = await asyncio.wait({shutdown_task}, timeout=0.6)
        elapsed_sd = time.monotonic() - t0
        assert shutdown_task in done_sd, "shutdown_all(timeout=0.05) did not settle within 0.6s"
        assert elapsed_sd < 0.6, f"expected 0.05s budget (not bumped to 1.0s), took {elapsed_sd:.3f}s"
        settled = shutdown_task.result()
        assert settled is False
        assert prompt_done.is_set()
        assert t_prompt.done()
        assert t_prompt not in mgr._recovery_tasks
        assert not t_stubborn.done()
        assert t_stubborn in mgr._recovery_tasks
    finally:
        stubborn_release.set()
        if not shutdown_task.done():
            shutdown_task.cancel()
            await asyncio.gather(shutdown_task, return_exceptions=True)
        await asyncio.wait_for(t_stubborn, timeout=2.0)
        assert await asyncio.wait_for(mgr.shutdown_all(timeout=1.0), timeout=3.0) is True

    # 4. Deferred plugin task scheduled via loop.call_soon(..., context=Context()) keeps
    #    cleanup ownership in tenant.bg_tasks while preserving explicit clean context.
    plug_dir = tmp_path / "deferred_plug"
    plug_dir.mkdir()
    plug_mod_path = plug_dir / "deferred_mod.py"
    plug_mod_path.write_text(
        "import asyncio\n"
        "from plugin.core.shared_worker import _ACTIVE_TENANT_ID\n"
        "seen_ctx = []\n"
        "async def bg(ev):\n"
        "    seen_ctx.append(_ACTIVE_TENANT_ID.get())\n"
        "    await ev.wait()\n",
        encoding="utf-8",
    )
    spec = importlib.util.spec_from_file_location("deferred_mod_r9", plug_mod_path)
    assert spec is not None and spec.loader is not None
    deferred_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(deferred_mod)

    loop = asyncio.get_running_loop()
    prev_factory = loop.get_task_factory()
    multi = MultiPluginSystemAuditor(project_root=tmp_path)
    auditor = SystemAuditor(
        plugin_dir=plug_dir,
        exempt_dirs=(),
        read_exempt_dirs=(),
        project_root=tmp_path,
        permissions=MagicMock(),
        sender=lambda _msg: None,
    )
    multi.register("deferred_plug", auditor)
    runtime = _SharedWorkerRuntime(
        pool_id="r9_deferred_pool",
        control_transport=MagicMock(),
        sync_ctx=MagicMock(),
        async_ctx=MagicMock(),
        multi_auditor=multi,
        project_root=tmp_path,
        worker_logger=MagicMock(),
    )
    tenant = _SharedPluginTenant(
        plugin_id="deferred_plug",
        service_name="Plugin_deferred_plug",
        entry_point="deferred_mod:X",
        config_path=plug_dir / "plugin.toml",
        logger=MagicMock(),
        ctx=MagicMock(),
        instance=MagicMock(),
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
        persist_mode="none",
        executor=MagicMock(),
        load_gen=1,
    )
    runtime.tenants["deferred_plug"] = tenant
    runtime.install_task_factory(loop)
    ev_bg = asyncio.Event()
    created_tasks: list[asyncio.Task] = []
    try:
        def _schedule_bg() -> None:
            created_tasks.append(asyncio.create_task(deferred_mod.bg(ev_bg)))

        # Simulate loop.call_soon(asyncio.create_task, bg(), context=contextvars.Context())
        loop.call_soon(
            lambda: created_tasks.append(asyncio.create_task(deferred_mod.bg(ev_bg))),
            context=contextvars.Context(),
        )
        await asyncio.sleep(0.05)
        assert len(created_tasks) == 1
        deferred_task = created_tasks[0]
        assert deferred_task in tenant.bg_tasks, "deferred plugin task must be tracked for unload cleanup"
        assert deferred_mod.seen_ctx == [None], "explicit empty context must be preserved"
        ev_bg.set()
        await asyncio.wait_for(deferred_task, timeout=2.0)
    finally:
        ev_bg.set()
        loop.set_task_factory(prev_factory)
        if runtime._control_reply_executor is not None:
            runtime._control_reply_executor.shutdown(wait=False, cancel_futures=True)
        multi.close()

    # 5. Shared FREEZE reply uses dedicated control_reply_executor even when default executor is full.
    prev_default_exec = getattr(loop, "_default_executor", None)
    tiny_default = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    ctrl_exec = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    blocker_started = threading.Event()
    blocker_release = threading.Event()

    def _hog_default() -> None:
        blocker_started.set()
        blocker_release.wait(timeout=5.0)

    loop.set_default_executor(tiny_default)
    hog_fut = loop.run_in_executor(None, _hog_default)
    assert blocker_started.wait(timeout=2.0)
    replies_5: list[dict] = []
    res_sender_5 = MagicMock()
    res_sender_5.put.side_effect = lambda payload, timeout=10.0: replies_5.append(payload)
    ctx_5 = MagicMock()
    ctx_5._handler_scope.return_value = MagicMock(__enter__=lambda s: None, __exit__=lambda s, *a: None)
    kernel_5 = TenantCommandKernel(
        plugin_id="freeze_ctrl_plug",
        ctx=ctx_5,
        instance=MagicMock(),
        logger=MagicMock(),
        res_sender=res_sender_5,
        entry_map={},
        entry_meta_map={},
        events_by_type={},
        ui_context_map={},
        freezable_keys=[],
        persist_mode="none",
        executor=MagicMock(),
        run_tasks={},
        iter_methods=lambda _i: (),
        ui_context_budget_fn=lambda _t: 1.0,
        await_within_budget_fn=lambda _a, _b: asyncio.sleep(0, result=(True, None)),
        resolve_cancel_run_id_fn=lambda _m: None,
        resolve_trigger_task_key_fn=lambda _m: "k",
        persist_state_fn=lambda _i, _k, _r: asyncio.sleep(0),
        run_with_downlink_fn=lambda _a, _h: asyncio.sleep(0),
        handle_config_update_fn=lambda _m: asyncio.sleep(0),
        send_response_via_thread=True,
        control_reply_executor=ctrl_exec,
    )
    try:
        keep_running = await asyncio.wait_for(
            kernel_5.dispatch_message(CH_CMD, {"type": "FREEZE", "req_id": "frz-ctrl-1"}),
            timeout=1.5,
        )
        assert keep_running is False
        assert len(replies_5) == 1 and replies_5[0]["success"] is True
    finally:
        blocker_release.set()
        await hog_fut
        loop._default_executor = prev_default_exec  # type: ignore[attr-defined]
        tiny_default.shutdown(wait=True)
        ctrl_exec.shutdown(wait=True)

    # 6. Expired UI_CONTEXT deadline skips invoking sync provider and preserves actions.
    from types import SimpleNamespace

    from plugin.sdk.plugin.ui import UI_ACTION_META_ATTR

    provider_called = False

    def _sync_provider() -> dict:
        nonlocal provider_called
        provider_called = True
        return {"state": {"x": 1}}

    def _ui_act1() -> None:
        return None

    setattr(_ui_act1, UI_ACTION_META_ATTR, {"id": "act1", "label": "Act 1"})
    ui_replies: list[dict] = []
    ui_sender = MagicMock()
    ui_sender.put.side_effect = lambda payload, timeout=10.0: ui_replies.append(payload)
    kernel_ui = TenantCommandKernel(
        plugin_id="ui_exp_plug",
        ctx=MagicMock(),
        instance=MagicMock(),
        logger=MagicMock(),
        res_sender=ui_sender,
        entry_map={"act1": _ui_act1},
        entry_meta_map={
            "act1": SimpleNamespace(
                event_type="plugin_entry",
                name="Act 1",
                description="d",
                input_schema={},
            )
        },
        events_by_type={},
        ui_context_map={"main": _sync_provider},
        freezable_keys=[],
        persist_mode="none",
        executor=MagicMock(),
        run_tasks={},
        iter_methods=lambda _i: (),
        ui_context_budget_fn=lambda t: float(t) if isinstance(t, (int, float)) else 1.0,
        await_within_budget_fn=lambda _a, _b: asyncio.sleep(0, result=(True, None)),
        resolve_cancel_run_id_fn=lambda _m: None,
        resolve_trigger_task_key_fn=lambda _m: "k",
        persist_state_fn=lambda _i, _k, _r: asyncio.sleep(0),
        run_with_downlink_fn=lambda _a, _h: asyncio.sleep(0),
        handle_config_update_fn=lambda _m: asyncio.sleep(0),
        send_response_via_thread=False,
    )
    await kernel_ui.handle_ui_context(
        {
            "type": "UI_CONTEXT",
            "req_id": "ui-exp-1",
            "context_id": "main",
            "timeout": 2.0,
            "_request_deadline_monotonic": time.monotonic() - 1.0,
        }
    )
    assert provider_called is False
    assert len(ui_replies) == 1
    assert ui_replies[0]["success"] is True
    assert ui_replies[0]["data"]["context_error"] == "UI context 'main' timed out before execution"
    assert len(ui_replies[0]["data"]["actions"]) == 1

    # 7. FREEZE reply failure (queue.Full) keeps loop alive, restores uploads, clears checkpoint.
    cleared_calls = 0

    class _FakePersist:
        async def clear(self) -> bool:
            nonlocal cleared_calls
            cleared_calls += 1
            return True

    inst_fail = MagicMock()
    inst_fail._state_persistence = _FakePersist()
    ctx_fail = MagicMock()
    ctx_fail._image_uploads_blocked = False
    full_sender = MagicMock()
    full_sender.put.side_effect = queue.Full("backpressure")
    kernel_fail = TenantCommandKernel(
        plugin_id="freeze_fail_reply_plug",
        ctx=ctx_fail,
        instance=inst_fail,
        logger=MagicMock(),
        res_sender=full_sender,
        entry_map={},
        entry_meta_map={},
        events_by_type={},
        ui_context_map={},
        freezable_keys=["counter"],
        persist_mode="auto",
        executor=MagicMock(),
        run_tasks={},
        iter_methods=lambda _i: (),
        ui_context_budget_fn=lambda _t: 1.0,
        await_within_budget_fn=lambda _a, _b: asyncio.sleep(0, result=(True, None)),
        resolve_cancel_run_id_fn=lambda _m: None,
        resolve_trigger_task_key_fn=lambda _m: "k",
        persist_state_fn=AsyncMock(return_value=None),
        run_with_downlink_fn=lambda _a, _h: asyncio.sleep(0),
        handle_config_update_fn=lambda _m: asyncio.sleep(0),
        send_response_via_thread=False,
    )
    keep_alive_after_fail = await kernel_fail.dispatch_message(
        CH_CMD, {"type": "FREEZE", "req_id": "frz-full-1"}
    )
    assert keep_alive_after_fail is True
    assert ctx_fail._image_uploads_blocked is False
    assert cleared_calls == 1

    # 8. Server lifecycle shutdown merges shared_mgr.shutdown_all() == False into had_host_errors,
    #    and preserves clean shutdown when all pools confirm exit.
    from plugin.server import lifecycle as srv_lc_mod
    from plugin.server.application.plugins import lifecycle_service as srv_lc_ops_mod

    prev_ops_shutting_down = srv_lc_ops_mod._operations_shutting_down
    fake_mgr = MagicMock()
    fake_mgr.shutdown_all = AsyncMock(return_value=False)
    monkeypatch.setattr("plugin.core.shared_host.get_shared_host_manager", lambda: fake_mgr)
    srv_lc = srv_lc_mod.ServerLifecycleService()
    srv_lc._shutdown_hosts = AsyncMock(return_value=False)  # type: ignore[method-assign]
    srv_lc._close_conversation_service = MagicMock()  # type: ignore[method-assign]
    monkeypatch.setattr(srv_lc_mod, "emit_lifecycle_event", lambda *_a, **_k: None)
    monkeypatch.setattr(srv_lc_mod, "stop_proactive_bridge", lambda: None)
    monkeypatch.setattr(srv_lc_mod, "stop_bridge", lambda: None)
    monkeypatch.setattr(srv_lc_mod.state, "close_plugin_resources", lambda: None)
    monkeypatch.setattr(srv_lc_mod.metrics_collector, "stop", AsyncMock())
    monkeypatch.setattr(srv_lc_mod.status_manager, "shutdown_status_consumer", AsyncMock())
    monkeypatch.setattr(srv_lc_mod.bus_subscription_manager, "stop", AsyncMock())
    monkeypatch.setattr(srv_lc_mod.plugin_router, "stop", AsyncMock())
    monkeypatch.setattr("plugin.server.application.plugins.permission_push.permission_push_service.stop", AsyncMock())
    monkeypatch.setattr("plugin.server.application.plugins.call_audit.close", lambda *_a, **_k: True)
    monkeypatch.setattr("plugin.server.application.plugins.call_audit.generation", lambda: 0)
    monkeypatch.setattr("plugin.server.application.plugins.permission_usage.stop_summary_saver", lambda: None)
    try:
        res_unsettled = await srv_lc._shutdown_internal()
        assert res_unsettled.had_errors is True
        assert fake_mgr.shutdown_all.await_count == 1
        assert srv_lc_mod.plugin_router.stop.await_count == 1

        fake_mgr.shutdown_all = AsyncMock(return_value=True)
        res_clean = await srv_lc._shutdown_internal()
        assert res_clean.had_errors is False
        assert fake_mgr.shutdown_all.await_count == 1
        assert srv_lc_mod.plugin_router.stop.await_count == 2
    finally:
        srv_lc_ops_mod._operations_shutting_down = prev_ops_shutting_down


@pytest.mark.asyncio
async def test_shared_runtime_coderabbit_round10_fixes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify CodeRabbit Review 6284086295 fixes:
    1) locked target_mode='auto' override clears a prior user_override_shared plan at admission;
    2) FREEZE -> UNLOAD_PLUGIN control replies both bypass a saturated tenant default executor;
    3) FREEZE reply failure rolls back checkpoint via control_reply_executor (not default executor),
       and exits (returns False) instead of resuming if clear() returns Err;
    4) reload_plugin(..., expected_host_instance_id=...) skips when host was already replaced
       (even within the same shared pool) while reloading when the faulting host is still active.
    """
    import concurrent.futures
    import queue
    import time
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock

    from plugin.core.shared_host import (
        PoolUnavailableError,
        SharedHostManager,
        SharedPluginHost,
        SharedWorkerPool,
    )
    from plugin.core.shared_worker import _SharedPluginTenant, _SharedWorkerRuntime
    from plugin.core.state import state
    from plugin.core.system_audit import MultiPluginSystemAuditor
    from plugin.core.tenant_kernel import TenantCommandKernel
    from plugin.core.zmq_transport import CH_CMD
    from plugin.server.application.plugins.lifecycle_service import PluginLifecycleService
    from plugin.server.infrastructure.tenant_policy import TenantPolicyStore

    # 1. Locked target_mode='auto' rejects stale user_override_shared plan with assignment_override_cleared.
    store = TenantPolicyStore(path=tmp_path / "r10_state.json")
    store.create_pool(pool_id="r10_custom", max_plugins=4)
    store.set_assignment("auto_locked_plug", target_mode="auto", lock_assignment=True)
    mgr = SharedHostManager(policy_store=store)
    pool = SharedWorkerPool("r10_custom", manager=mgr, policy_store=store)
    mgr._pools["r10_custom"] = pool
    cfg = tmp_path / "auto_locked_plug" / "plugin.toml"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text('[plugin]\nid = "auto_locked_plug"\nversion = "1.0.0"\nentry = "main:Demo"\n', encoding="utf-8")
    host_auto = SharedPluginHost(
        "auto_locked_plug",
        "main:Demo",
        cfg,
        pool_id="r10_custom",
        pool_manager=mgr,
        plugin_version="1.0.0",
        planned_reason_code="user_override_shared",
    )
    try:
        with pytest.raises(PoolUnavailableError) as exc_auto:
            await pool.load_tenant(host_auto, {"plugin_id": "auto_locked_plug"}, timeout=2.0)
        assert exc_auto.value.unavailable_reason == "assignment_override_cleared"
    finally:
        host_auto.transport.close()

    # 2. Full FREEZE -> UNLOAD_PLUGIN control reply path completes promptly under saturated default executor.
    loop = asyncio.get_running_loop()
    prev_default_exec = getattr(loop, "_default_executor", None)
    tiny_default = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    hog_started = threading.Event()
    hog_release = threading.Event()

    def _hog_default() -> None:
        hog_started.set()
        hog_release.wait(timeout=5.0)

    loop.set_default_executor(tiny_default)
    hog_fut = loop.run_in_executor(None, _hog_default)
    assert hog_started.wait(timeout=2.0)

    multi = MultiPluginSystemAuditor(project_root=tmp_path)
    ctrl_replies: list[dict] = []
    ctrl_sender = MagicMock()
    ctrl_sender.put.side_effect = lambda payload, timeout=10.0: ctrl_replies.append(payload)
    ctrl_transport = MagicMock()
    ctrl_transport.channel_sender.return_value = ctrl_sender
    runtime = _SharedWorkerRuntime(
        pool_id="r10_sat_pool",
        control_transport=ctrl_transport,
        sync_ctx=MagicMock(),
        async_ctx=MagicMock(),
        multi_auditor=multi,
        project_root=tmp_path,
        worker_logger=MagicMock(),
    )
    tenant_replies: list[dict] = []
    tenant_res_sender = MagicMock()
    tenant_res_sender.put.side_effect = lambda payload, timeout=10.0: tenant_replies.append(payload)
    tenant_ctx = MagicMock()
    tenant_ctx._handler_scope.return_value = MagicMock(__enter__=lambda s: None, __exit__=lambda s, *a: None)
    tenant = _SharedPluginTenant(
        plugin_id="frz_unload_plug",
        service_name="Plugin_frz_unload_plug",
        entry_point="main:Demo",
        config_path=cfg,
        logger=MagicMock(),
        ctx=tenant_ctx,
        instance=MagicMock(),
        child_transport=MagicMock(),
        res_sender=tenant_res_sender,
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
    runtime.tenants["frz_unload_plug"] = tenant
    try:
        kernel = runtime._build_tenant_command_kernel(tenant)
        keep_running = await asyncio.wait_for(
            kernel.dispatch_message(CH_CMD, {"type": "FREEZE", "req_id": "frz-sat-1"}),
            timeout=1.5,
        )
        assert keep_running is False
        assert len(tenant_replies) == 1 and tenant_replies[0]["success"] is True

        await asyncio.wait_for(
            runtime._dispatch_control_command(
                {
                    "type": "UNLOAD_PLUGIN",
                    "req_id": "unload-sat-1",
                    "plugin_id": "frz_unload_plug",
                    "timeout": 1.0,
                }
            ),
            timeout=1.5,
        )
        assert len(ctrl_replies) == 1
        assert ctrl_replies[0]["req_id"] == "unload-sat-1"
        assert ctrl_replies[0]["success"] is True
        assert ctrl_replies[0]["data"]["unloaded"] is True

        # 3a. FREEZE reply queue.Full rolls back via _clear_state on control_reply_executor
        #     WITHOUT touching saturated default executor, keeping loop alive.
        sync_cleared = {"n": 0}

        class _SdkLikePersistence:
            def _clear_state(self) -> bool:
                sync_cleared["n"] += 1
                return True

            async def clear(self):
                raise AssertionError("should use _clear_state on control_reply_executor")

        inst_rb = SimpleNamespace(_state_persistence=_SdkLikePersistence())
        ctx_rb = SimpleNamespace(_image_uploads_blocked=False)
        full_sender = MagicMock()
        full_sender.put.side_effect = queue.Full("backpressure")
        kernel_rb = TenantCommandKernel(
            plugin_id="rb_ok_plug",
            ctx=ctx_rb,
            instance=inst_rb,
            logger=MagicMock(),
            res_sender=full_sender,
            entry_map={},
            entry_meta_map={},
            events_by_type={},
            ui_context_map={},
            freezable_keys=["x"],
            persist_mode="auto",
            executor=MagicMock(),
            run_tasks={},
            iter_methods=lambda _i: (),
            ui_context_budget_fn=lambda _t: 1.0,
            await_within_budget_fn=lambda _a, _b: asyncio.sleep(0, result=(True, None)),
            resolve_cancel_run_id_fn=lambda _m: None,
            resolve_trigger_task_key_fn=lambda _m: "k",
            persist_state_fn=AsyncMock(return_value=None),
            run_with_downlink_fn=lambda _a, _h: asyncio.sleep(0),
            handle_config_update_fn=lambda _m: asyncio.sleep(0),
            send_response_via_thread=True,
            control_reply_executor=runtime._get_control_reply_executor(),
        )
        keep_rb = await asyncio.wait_for(
            kernel_rb.dispatch_message(CH_CMD, {"type": "FREEZE", "req_id": "frz-rb-ok"}),
            timeout=1.5,
        )
        assert keep_rb is True
        assert sync_cleared["n"] == 1
        assert ctx_rb._image_uploads_blocked is False

        # 3b. When clear() returns Err (is_ok() == False), kernel exits (returns False)
        #     instead of resuming with an undeleted checkpoint on disk.
        clear_err_mock = AsyncMock(return_value=SimpleNamespace(is_ok=lambda: False, error="EACCES"))
        inst_err = SimpleNamespace(_state_persistence=SimpleNamespace(clear=clear_err_mock))
        ctx_err = SimpleNamespace(_image_uploads_blocked=False)
        kernel_err = TenantCommandKernel(
            plugin_id="rb_err_plug",
            ctx=ctx_err,
            instance=inst_err,
            logger=MagicMock(),
            res_sender=full_sender,
            entry_map={},
            entry_meta_map={},
            events_by_type={},
            ui_context_map={},
            freezable_keys=["x"],
            persist_mode="off",
            executor=MagicMock(),
            run_tasks={},
            iter_methods=lambda _i: (),
            ui_context_budget_fn=lambda _t: 1.0,
            await_within_budget_fn=lambda _a, _b: asyncio.sleep(0, result=(True, None)),
            resolve_cancel_run_id_fn=lambda _m: None,
            resolve_trigger_task_key_fn=lambda _m: "k",
            persist_state_fn=AsyncMock(return_value=None),
            run_with_downlink_fn=lambda _a, _h: asyncio.sleep(0),
            handle_config_update_fn=lambda _m: asyncio.sleep(0),
            send_response_via_thread=False,
        )
        keep_err = await asyncio.wait_for(
            kernel_err.dispatch_message(CH_CMD, {"type": "FREEZE", "req_id": "frz-rb-err"}),
            timeout=1.5,
        )
        assert keep_err is False
        assert clear_err_mock.await_count == 1
        assert kernel_err.unreported_exit_reason == "freeze_rollback_failed"
    finally:
        hog_release.set()
        await hog_fut
        loop._default_executor = prev_default_exec  # type: ignore[attr-defined]
        tiny_default.shutdown(wait=True)
        if runtime._control_reply_executor is not None:
            runtime._control_reply_executor.shutdown(wait=False, cancel_futures=True)
        multi.close()

    # 4. reload_plugin(..., expected_host_instance_id=...) skips replaced host in same pool,
    #    and reloads when faulting host instance is still current.
    monkeypatch.setenv("NEKO_PLUGIN_OPERATION_LOCK_PATH", str(tmp_path / ".op_r10.lock"))
    monkeypatch.setattr(
        "plugin.server.application.plugin_project_commands.require_plugin_project_available",
        lambda _pid: None,
    )
    monkeypatch.setattr(
        "plugin.server.application.plugins.lifecycle_service._preflight_project_source",
        AsyncMock(return_value=None),
    )
    lc = PluginLifecycleService()
    stop_mock = AsyncMock(return_value={"success": True})
    start_mock = AsyncMock(return_value={"success": True, "skipped": False})
    monkeypatch.setattr(lc, "stop_plugin", stop_mock)
    monkeypatch.setattr(lc, "start_plugin", start_mock)

    old_host = MagicMock(isolation_mode="shared", pool_id="r10_custom", _host_instance_id="host-old-1")
    new_host = MagicMock(isolation_mode="shared", pool_id="r10_custom", _host_instance_id="host-new-2")
    with state.acquire_plugin_hosts_write_lock():
        state.plugin_hosts["r10_recover_plug"] = new_host
    try:
        res_skip = await lc.reload_plugin(
            "r10_recover_plug",
            only_if_running=True,
            expected_host_instance_id="host-old-1",
        )
        assert res_skip["skipped"] is True
        assert res_skip["reason"] == "host_replaced"
        assert stop_mock.await_count == 0
        assert start_mock.await_count == 0

        with state.acquire_plugin_hosts_write_lock():
            state.plugin_hosts["r10_recover_plug"] = old_host
        res_run = await lc.reload_plugin(
            "r10_recover_plug",
            only_if_running=True,
            expected_host_instance_id="host-old-1",
        )
        assert res_run.get("skipped") is not True
        assert stop_mock.await_count == 1
        assert start_mock.await_count == 1
    finally:
        with state.acquire_plugin_hosts_write_lock():
            state.plugin_hosts.pop("r10_recover_plug", None)


@pytest.mark.asyncio
async def test_round11_review_6284489430_regressions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify CodeRabbit Review 6284489430 fixes:
    1) Unreported FREEZE rollback failure emits TENANT_EXITED and host detaches/marks stopped;
    2) _trigger_auto_demotion resolves host_instance_id from _unloading_tenants and skips
       migration when no faulting host instance is tracked;
    3) STOP_WORKER reply and run() stall-monitor teardown succeed under a saturated default executor;
    4) reload_plugin(..., expected_host_instance_id=...) skips when offline even if _hot_reload_failed is set;
    5) PoolUnavailableError(..., 'pool_generation_changed') triggers a single re-plan in start_plugin.
    """
    import concurrent.futures
    import queue
    import time
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock

    from plugin.core.shared_host import (
        PoolUnavailableError,
        SharedHostManager,
        SharedPluginHost,
    )
    from plugin.core.shared_worker import (
        TENANT_EXITED_TYPE,
        _SharedPluginTenant,
        _SharedWorkerRuntime,
    )
    from plugin.core.state import state
    from plugin.core.system_audit import MultiPluginSystemAuditor
    from plugin.core.zmq_transport import CH_CMD, CH_RES, CH_STS
    from plugin.server.application.plugins import lifecycle_service as lc_mod
    from plugin.server.application.plugins.lifecycle_service import PluginLifecycleService
    from plugin.server.infrastructure.tenant_policy import TenantPolicyStore

    # 1. Worker emits TENANT_EXITED on unreported FREEZE rollback failure; host detaches matching proxy.
    store = TenantPolicyStore(path=tmp_path / "r11_state.json")
    store.create_pool(pool_id="r11_pool", max_plugins=4)
    mgr = SharedHostManager(policy_store=store)
    pool = mgr.get_or_create_pool("r11_pool")
    cfg = tmp_path / "r11_plugin.toml"
    cfg.write_text('[plugin]\nid = "exit_plug"\nentry = "x:Y"\n', encoding="utf-8")

    host_a = SharedPluginHost("exit_plug", "x:Y", cfg, pool_id="r11_pool", pool_manager=mgr)
    host_a._pool = pool
    host_a._loaded = True
    host_a._worker_gen = 1
    pool._worker_gen = 1
    pool._process = MagicMock(is_alive=lambda: True, exitcode=None)
    pool._control_transport = MagicMock()
    pool._tenants["exit_plug"] = host_a
    with state.acquire_plugin_hosts_write_lock():
        state.plugin_hosts["exit_plug"] = host_a

    # Mismatched host_instance_id must be ignored.
    pool._handle_tenant_exited_event(
        {
            "type": TENANT_EXITED_TYPE,
            "plugin_id": "exit_plug",
            "host_instance_id": "other-host-id",
            "reason": "freeze_rollback_failed",
        }
    )
    assert host_a.is_alive() is True
    assert "exit_plug" in pool._tenants

    # Matching host_instance_id delivered through real _consume_control_uplink revokes liveness
    # immediately, runs UNLOAD_PLUGIN before closing comm_manager, cleans state.plugin_hosts,
    # and schedules idle cleanup.
    unload_entered = asyncio.Event()
    unload_release = asyncio.Event()
    comm_shutdown_before_unload = {"flag": False}
    orig_comm_shutdown = host_a.comm_manager.shutdown

    async def _spy_comm_shutdown(timeout: float = 5.0):
        if not unload_release.is_set():
            comm_shutdown_before_unload["flag"] = True
        return await orig_comm_shutdown(timeout=timeout)

    monkeypatch.setattr(host_a.comm_manager, "shutdown", _spy_comm_shutdown)

    async def _fake_unload_req(cmd_type: str, payload: dict, *, timeout: float = 5.0) -> dict:
        del timeout
        assert cmd_type == "UNLOAD_PLUGIN"
        assert payload["plugin_id"] == "exit_plug"
        unload_entered.set()
        await unload_release.wait()
        return {
            "success": True,
            "data": {
                "unloaded": True,
                "plugin_id": "exit_plug",
                "lingering_threads": [],
                "unclean_tasks_count": 0,
                "clean": True,
            },
        }

    monkeypatch.setattr(pool, "_send_control_request", _fake_unload_req)
    idle_scheduled = {"n": 0}
    monkeypatch.setattr(
        pool,
        "_schedule_idle_worker_cleanup",
        lambda: idle_scheduled.__setitem__("n", idle_scheduled["n"] + 1),
    )

    # Worker-side _tenant_command_loop hits queue.Full on put_nowait, offloads fallback to a
    # worker-owned control task while REAL _start_cleanup_task runs and cancels command_loop_task,
    # and feeds the delivered frame straight into host's real _consume_control_uplink loop!
    uplink_queue: asyncio.Queue[tuple[str, dict]] = asyncio.Queue()
    loop_ref = asyncio.get_running_loop()
    fallback_release = threading.Event()
    fallback_started = threading.Event()
    cleanup_ran = asyncio.Event()

    class _QueueFullThenBlockingStatusSender:
        def put_nowait(self, payload):
            del payload
            raise queue.Full("busy status uplink")

        def put(self, payload, timeout=None):
            del timeout
            fallback_started.set()
            assert fallback_release.wait(timeout=3.0)
            loop_ref.call_soon_threadsafe(uplink_queue.put_nowait, (CH_STS, payload))

    class _FakeResSender:
        def put(self, payload, timeout=None):
            del payload, timeout

    class _FullResSender:
        def put_nowait(self, payload):
            del payload
            raise queue.Full("full")

        def put(self, payload, timeout=None):
            del payload, timeout
            raise queue.Full("full")

    ctrl_transport = MagicMock()
    ctrl_transport.channel_sender.side_effect = (
        lambda ch: _QueueFullThenBlockingStatusSender() if ch == CH_STS else _FakeResSender()
    )
    multi = MultiPluginSystemAuditor()
    worker_rt = _SharedWorkerRuntime(
        pool_id="r11_pool",
        control_transport=ctrl_transport,
        sync_ctx=MagicMock(),
        async_ctx=MagicMock(),
        multi_auditor=multi,
        project_root=tmp_path,
        worker_logger=MagicMock(),
    )
    t_transport = MagicMock()
    t_transport.recv_downlink = AsyncMock(
        side_effect=[(CH_CMD, {"type": "FREEZE", "req_id": "frz-exit-1"}), None]
    )
    t_transport.close = MagicMock()

    async def _shutdown_hook() -> None:
        cleanup_ran.set()

    clear_err = AsyncMock(return_value=SimpleNamespace(is_ok=lambda: False, error="EACCES"))
    t_ctx = MagicMock()
    t_ctx._image_uploads_blocked = False
    t_ctx._handler_scope.return_value.__enter__ = lambda _s: None
    t_ctx._handler_scope.return_value.__exit__ = lambda _s, *a: None
    t_ctx._models = None
    t_obj = _SharedPluginTenant(
        plugin_id="exit_plug",
        service_name="exit_plug",
        entry_point="x:Y",
        config_path=cfg,
        logger=MagicMock(),
        ctx=t_ctx,
        instance=SimpleNamespace(_state_persistence=SimpleNamespace(clear=clear_err)),
        child_transport=t_transport,
        res_sender=_FullResSender(),
        status_sender=MagicMock(),
        message_sender=MagicMock(),
        comm_sender=MagicMock(),
        entry_map={},
        entry_meta_map={},
        events_by_type={"lifecycle": {"shutdown": _shutdown_hook}},
        ui_context_map={},
        freezable_keys=["k"],
        persist_mode="off",
        executor=MagicMock(),
        load_gen=7,
        host_instance_id=host_a._host_instance_id,
    )
    worker_rt.tenants["exit_plug"] = t_obj
    monkeypatch.setattr("plugin.core.shared_worker._persist_plugin_state", AsyncMock(return_value=None))

    host_uplink_transport = MagicMock()

    async def _host_recv(*, timeout_ms: int = 250):
        try:
            return await asyncio.wait_for(uplink_queue.get(), timeout=timeout_ms / 1000.0)
        except TimeoutError:
            return None

    host_uplink_transport.recv = _host_recv
    pool._control_transport = host_uplink_transport
    uplink_task = asyncio.create_task(pool._consume_control_uplink(host_uplink_transport))
    try:
        cmd_task = asyncio.create_task(worker_rt._tenant_command_loop(t_obj))
        t_obj.command_loop_task = cmd_task
        await asyncio.wait_for(cmd_task, timeout=2.0)
        # Real _start_cleanup_task runs and cancels command_loop_task while fallback send is queued.
        await asyncio.wait_for(cleanup_ran.wait(), timeout=2.0)
        for _ in range(100):
            if fallback_started.is_set():
                break
            await asyncio.sleep(0.01)
        assert fallback_started.is_set()
        fallback_release.set()

        # Host receives TENANT_EXITED via _consume_control_uplink, immediately marks dead,
        # and keeps comm_manager open while UNLOAD_PLUGIN is in flight!
        await asyncio.wait_for(unload_entered.wait(), timeout=2.0)
        assert host_a.is_alive() is False
        assert comm_shutdown_before_unload["flag"] is False
        unload_release.set()

        for _ in range(100):
            if idle_scheduled["n"] >= 1 and "exit_plug" not in pool._tenants:
                break
            await asyncio.sleep(0.02)
        assert host_a.is_alive() is False
        assert "exit_plug" not in pool._tenants
        with state.acquire_plugin_hosts_read_lock():
            assert "exit_plug" not in state.plugin_hosts
        assert idle_scheduled["n"] >= 1
    finally:
        fallback_release.set()
        unload_release.set()
        pool._control_transport = None
        uplink_task.cancel()
        try:
            await uplink_task
        except asyncio.CancelledError:
            pass
        if worker_rt._control_tasks:
            await asyncio.gather(*list(worker_rt._control_tasks), return_exceptions=True)
        if worker_rt._unloading_tasks:
            await asyncio.gather(*list(worker_rt._unloading_tasks.values()), return_exceptions=True)
        if worker_rt._control_reply_executor is not None:
            worker_rt._control_reply_executor.shutdown(wait=False, cancel_futures=True)
        multi.close()
        host_a.transport.close()

    # 2. _trigger_auto_demotion binds unloading tenant's host_instance_id and skips unbound migration.
    migrated: list[tuple[str, str, str | None]] = []

    async def _track_migrate(pid: str, reason: str, *, host_instance_id: str | None = None) -> None:
        migrated.append((pid, reason, host_instance_id))

    mgr.set_migration_handler(_track_migrate)
    host_unloading = SharedPluginHost("unload_plug", "x:Y", cfg, pool_id="r11_pool", pool_manager=mgr)
    pool._unloading_tenants["unload_plug"] = host_unloading
    try:
        pool._trigger_auto_demotion(
            "unload_plug",
            reason_code="event_loop_blocking_demotion",
            evidence={"duration_ms": 1500.0},
            migrate_now=True,
        )
        for _ in range(40):
            if migrated:
                break
            await asyncio.sleep(0.02)
        assert migrated == [
            ("unload_plug", "event_loop_blocking_demotion", host_unloading._host_instance_id)
        ]

        # When neither _tenants nor _unloading_tenants has the plugin, demotion still persists
        # while migration handler is NOT invoked without a faulting host_instance_id.
        migrated.clear()
        pool._trigger_auto_demotion(
            "gone_plug",
            reason_code="event_loop_blocking_demotion",
            evidence={"duration_ms": 1500.0},
            migrate_now=True,
        )
        for _ in range(40):
            if "gone_plug" in store.snapshot().watchdog_demotions:
                break
            await asyncio.sleep(0.02)
        await asyncio.sleep(0.03)
        assert "gone_plug" in store.snapshot().watchdog_demotions
        assert migrated == []
    finally:
        pool._unloading_tenants.pop("unload_plug", None)
        host_unloading.transport.close()

    # 3. STOP_WORKER reply and run() stall-monitor teardown succeed while default executor is saturated.
    loop = asyncio.get_running_loop()
    prev_default_exec = getattr(loop, "_default_executor", None)
    tiny_default = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="r11-hog")
    hog_started = threading.Event()
    hog_release = threading.Event()

    def _hog() -> None:
        hog_started.set()
        hog_release.wait(timeout=5.0)

    stop_replies: list[dict] = []

    class _RecordingResSender:
        def put(self, payload, timeout=None):
            del timeout
            stop_replies.append(payload)

    run_ctrl_transport = MagicMock()
    run_ctrl_transport.channel_sender.side_effect = (
        lambda ch: _RecordingResSender() if ch == CH_RES else MagicMock()
    )
    run_ctrl_transport.recv_downlink = AsyncMock(
        side_effect=[(CH_CMD, {"type": "STOP_WORKER", "req_id": "stop-sat-1", "timeout": 1.0})]
    )
    multi2 = MultiPluginSystemAuditor()
    worker_run = _SharedWorkerRuntime(
        pool_id="r11_stop_pool",
        control_transport=run_ctrl_transport,
        sync_ctx=MagicMock(),
        async_ctx=MagicMock(),
        multi_auditor=multi2,
        project_root=tmp_path,
        worker_logger=MagicMock(),
    )
    monkeypatch.setattr(worker_run, "install_shared_executor", lambda _lp: None)
    monkeypatch.setattr(worker_run, "install_task_factory", lambda _lp: None)
    hog_fut = None
    try:
        orig_recv = run_ctrl_transport.recv_downlink

        async def _recv_after_hog(*, timeout_ms: int = 200):
            nonlocal hog_fut
            del timeout_ms
            if hog_fut is None:
                loop._default_executor = tiny_default  # type: ignore[attr-defined]
                hog_fut = loop.run_in_executor(None, _hog)
                for _ in range(100):
                    if hog_started.is_set():
                        break
                    await asyncio.sleep(0.01)
                assert hog_started.is_set()
            return await orig_recv()

        run_ctrl_transport.recv_downlink = _recv_after_hog
        await asyncio.wait_for(worker_run.run(), timeout=2.0)
        assert any(
            rep.get("req_id") == "stop-sat-1" and rep.get("success") is True
            for rep in stop_replies
        )
    finally:
        hog_release.set()
        if hog_fut is not None:
            await hog_fut
        loop._default_executor = prev_default_exec  # type: ignore[attr-defined]
        tiny_default.shutdown(wait=True)
        if worker_run._control_reply_executor is not None:
            worker_run._control_reply_executor.shutdown(wait=False, cancel_futures=True)
        multi2.close()

    # 4. Offline reload_plugin with expected_host_instance_id skips even if _hot_reload_failed is set.
    monkeypatch.setenv("NEKO_PLUGIN_OPERATION_LOCK_PATH", str(tmp_path / ".op_r11.lock"))
    monkeypatch.setattr(
        "plugin.server.application.plugin_project_commands.require_plugin_project_available",
        lambda _pid: None,
    )
    monkeypatch.setattr(
        "plugin.server.application.plugins.lifecycle_service._preflight_project_source",
        AsyncMock(return_value=None),
    )
    lc = PluginLifecycleService()
    start_mock = AsyncMock(return_value={"success": True, "skipped": False})
    monkeypatch.setattr(lc, "start_plugin", start_mock)
    lc_mod._hot_reload_failed.add("r11_offline_plug")
    try:
        res_offline = await lc.reload_plugin(
            "r11_offline_plug",
            only_if_running=True,
            expected_host_instance_id="host-stale-A",
        )
        assert res_offline["skipped"] is True
        assert res_offline["reason"] == "host_replaced"
        assert start_mock.await_count == 0
        assert "r11_offline_plug" in lc_mod._hot_reload_failed
    finally:
        lc_mod._hot_reload_failed.discard("r11_offline_plug")

    # 5. PoolUnavailableError(..., 'pool_generation_changed') triggers re-plan in start_plugin.
    plan_calls = {"n": 0}
    replan_host = MagicMock()
    replan_host.start = AsyncMock(return_value={"startup_error": None})
    replan_host.is_alive = MagicMock(return_value=True)
    replan_host.isolation_mode = "shared"
    replan_host.pool_id = "r11_pool"
    replan_host.process = SimpleNamespace(pid=12345, is_alive=lambda: True)
    replan_host.comm_manager = MagicMock()
    replan_host.comm_manager.wait_for_startup = AsyncMock(return_value=None)

    first_host = MagicMock()
    first_host.start = AsyncMock(
        side_effect=PoolUnavailableError("r11_gen_plug", "r11_pool", "pool_generation_changed")
    )

    def _fake_create_host(**kwargs):
        del kwargs
        plan_calls["n"] += 1
        return first_host if plan_calls["n"] == 1 else replan_host

    gen_cfg = tmp_path / "r11_gen" / "plugin.toml"
    gen_cfg.parent.mkdir(parents=True, exist_ok=True)
    gen_cfg.write_text(
        '[plugin]\nid = "r11_gen_plug"\nname = "R11 Gen"\nentry = "x:Y"\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(lc_mod, "create_plugin_host", _fake_create_host)
    monkeypatch.setattr(lc_mod, "_configure_plugin_host_before_start", AsyncMock(return_value=None))
    monkeypatch.setattr(lc_mod, "_get_plugin_meta_sync", lambda _pid: None)
    monkeypatch.setattr(lc_mod, "_get_plugin_config_path", lambda _pid: gen_cfg)
    monkeypatch.setattr(
        lc_mod,
        "resolve_plugin_config_from_path",
        lambda *args, **kwargs: {"effective_config": kwargs["base_config"], "warnings": []},
    )
    monkeypatch.setattr(lc_mod, "_resolve_plugin_id_conflict", lambda pid, *_a, **_kw: pid)
    monkeypatch.setattr(lc_mod, "_find_missing_python_requirements", lambda *_a, **_kw: [])
    monkeypatch.setattr(lc_mod, "reconcile_permission_source", lambda _pid: None)
    monkeypatch.setattr(lc_mod, "install_isolated_plugin_metadata", lambda _pid, _meta: None)
    monkeypatch.setattr(
        lc_mod,
        "scan_plugin_metadata_isolated",
        lambda *a, **kw: SimpleNamespace(
            entries_preview=[],
            plugin_metadata={},
            plugin_description="",
            plugin_version="1.0.0",
            plugin_name="R11 Gen",
            plugin_author="",
            ui_schema=None,
            event_handlers={},
        ),
    )
    monkeypatch.setattr(lc_mod, "_project_source_dir_sync", lambda _pid: None)
    monkeypatch.setattr(lc_mod, "_resolve_bound_vendor_key_sync", lambda _pid, _p: None)
    monkeypatch.setattr(lc_mod, "_set_plugin_runtime_metadata_sync", lambda *a, **kw: None)
    monkeypatch.setattr(lc_mod, "emit_lifecycle_event", lambda _ev: None)
    try:
        res_replan = await PluginLifecycleService().start_plugin(
            "r11_gen_plug",
            refresh_registry=False,
            persist_user_intent=False,
        )
        assert res_replan["success"] is True
        assert plan_calls["n"] == 2
        assert replan_host.start.await_count == 1
    finally:
        with state.acquire_plugin_hosts_write_lock():
            state.plugin_hosts.pop("r11_gen_plug", None)
        with state.acquire_plugins_write_lock():
            state.plugins.pop("r11_gen_plug", None)


@pytest.mark.asyncio
async def test_round12_review_6284777978_regressions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify CodeRabbit Review 6284777978 fixes:
    1) TENANT_EXITED collects actual UNLOAD_PLUGIN cleanliness: recycles tainted worker on
       clean=False (preserving roommate recovery) and keeps roommate alive on clean=True;
    2) WORKER_HEARTBEAT unreported_exits reconciles exited tenants if direct TENANT_EXITED was lost;
    3) Old host teardown never removes a replacement host's downlink sender;
    4) WATCHDOG_EVENT carries source host_instance_id (including during shutdown hook) and never
       blames or migrates a replacement host B already present in _tenants;
    5) Timed-out FREEZE rollback cancels queued _clear_state or drains running _clear_state in
       _cleanup_tenant_impl before unload completes.
    """
    import concurrent.futures
    import queue
    import time
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock

    from plugin.core.shared_host import SharedHostManager, SharedPluginHost
    from plugin.core.shared_worker import (
        TENANT_EXITED_TYPE,
        WATCHDOG_EVENT_TYPE,
        WORKER_HEARTBEAT_TYPE,
        _SharedPluginTenant,
        _SharedWorkerRuntime,
    )
    from plugin.core.state import state
    from plugin.core.system_audit import MultiPluginSystemAuditor
    from plugin.core.tenant_kernel import TenantCommandKernel
    from plugin.core.zmq_transport import CH_CMD, CH_STS
    from plugin.server.infrastructure.tenant_policy import TenantPolicyStore

    store = TenantPolicyStore(path=tmp_path / "r12_state.json")
    store.create_pool(pool_id="r12_pool", max_plugins=4)
    mgr = SharedHostManager(policy_store=store)
    cfg = tmp_path / "r12_plugin.toml"
    cfg.write_text('[plugin]\nid = "p"\nentry = "x:Y"\n', encoding="utf-8")

    # 1a. Unclean TENANT_EXITED with roommate recycles tainted worker for that worker_gen.
    pool_unclean = mgr.get_or_create_pool("r12_pool")
    host_a = SharedPluginHost("offender_a", "x:Y", cfg, pool_id="r12_pool", pool_manager=mgr)
    host_b = SharedPluginHost("roommate_b", "x:Y", cfg, pool_id="r12_pool", pool_manager=mgr)
    host_a._pool = pool_unclean
    host_a._loaded = True
    host_a._worker_gen = 3
    host_b._pool = pool_unclean
    host_b._loaded = True
    host_b._worker_gen = 3
    pool_unclean._worker_gen = 3
    pool_unclean._process = MagicMock(is_alive=lambda: True, exitcode=None)
    pool_unclean._control_transport = MagicMock()
    pool_unclean._tenants["offender_a"] = host_a
    pool_unclean._tenants["roommate_b"] = host_b
    stopped_workers = {"n": 0}

    async def _fake_stop_worker(*, timeout: float) -> bool:
        del timeout
        stopped_workers["n"] += 1
        pool_unclean._process = None
        pool_unclean._control_transport = None
        return True

    monkeypatch.setattr(pool_unclean, "_stop_worker_locked", _fake_stop_worker)
    monkeypatch.setattr(
        pool_unclean,
        "_send_control_request",
        AsyncMock(
            return_value={
                "success": True,
                "data": {
                    "unloaded": True,
                    "lingering_threads": ["leaked-t"],
                    "unclean_tasks_count": 0,
                    "clean": False,
                },
            }
        ),
    )
    try:
        pool_unclean._handle_tenant_exited_event(
            {
                "type": TENANT_EXITED_TYPE,
                "plugin_id": "offender_a",
                "host_instance_id": host_a._host_instance_id,
                "reason": "freeze_rollback_failed",
            }
        )
        assert host_a.is_alive() is False
        for _ in range(100):
            if stopped_workers["n"] >= 1 and pool_unclean._active_unloads == 0:
                break
            await asyncio.sleep(0.02)
        assert stopped_workers["n"] == 1
        assert pool_unclean._tainted_worker_gen == 3
        assert host_b.is_alive() is False
    finally:
        host_a.transport.close()
        host_b.transport.close()

    # 1b. Clean TENANT_EXITED with roommate keeps roommate alive and does NOT recycle worker.
    store.create_pool(pool_id="r12_clean_pool", max_plugins=4)
    pool_clean = mgr.get_or_create_pool("r12_clean_pool")
    host_c1 = SharedPluginHost("clean_a", "x:Y", cfg, pool_id="r12_clean_pool", pool_manager=mgr)
    host_c2 = SharedPluginHost("clean_b", "x:Y", cfg, pool_id="r12_clean_pool", pool_manager=mgr)
    host_c1._pool = pool_clean
    host_c1._loaded = True
    host_c1._worker_gen = 2
    host_c2._pool = pool_clean
    host_c2._loaded = True
    host_c2._worker_gen = 2
    pool_clean._worker_gen = 2
    pool_clean._process = MagicMock(is_alive=lambda: True, exitcode=None)
    pool_clean._control_transport = MagicMock()
    pool_clean._tenants["clean_a"] = host_c1
    pool_clean._tenants["clean_b"] = host_c2
    clean_stopped = {"n": 0}

    async def _never_stop_worker(*, timeout: float) -> bool:
        del timeout
        clean_stopped["n"] += 1
        return True

    monkeypatch.setattr(pool_clean, "_stop_worker_locked", _never_stop_worker)
    monkeypatch.setattr(
        pool_clean,
        "_send_control_request",
        AsyncMock(
            return_value={
                "success": True,
                "data": {
                    "unloaded": True,
                    "lingering_threads": [],
                    "unclean_tasks_count": 0,
                    "clean": True,
                },
            }
        ),
    )
    # 2. End-to-end heartbeat reconciliation (Nitpick 5548 + 4876688002 + 4876688012):
    #    Both direct TENANT_EXITED sends (put_nowait and put) fail, then the worker's REAL
    #    _watchdog_loop() emits a WORKER_HEARTBEAT carrying unreported_exits straight into
    #    pool_clean._consume_control_uplink(); while unloading, host_c1.is_alive() is False and
    #    trigger() rejects new calls, yet comm_manager._process_status() stays True so shutdown
    #    hooks can finish base_dump() RPCs, and _active_unload_ops stays > 0 until comm_manager.shutdown().
    hb_queue: asyncio.Queue[tuple[str, dict]] = asyncio.Queue()
    loop_hb = asyncio.get_running_loop()
    hb_unload_entered = asyncio.Event()
    hb_unload_release = asyncio.Event()
    hb_comm_entered = asyncio.Event()
    hb_comm_release = asyncio.Event()
    orig_c1_comm_sd = host_c1.comm_manager.shutdown

    async def _gated_c1_comm_sd(timeout: float = 5.0):
        hb_comm_entered.set()
        await hb_comm_release.wait()
        return await orig_c1_comm_sd(timeout=timeout)

    monkeypatch.setattr(host_c1.comm_manager, "shutdown", _gated_c1_comm_sd)

    async def _gated_clean_unload(cmd_type: str, payload: dict, *, timeout: float = 5.0) -> dict:
        del cmd_type, payload, timeout
        hb_unload_entered.set()
        await hb_unload_release.wait()
        return {
            "success": True,
            "data": {
                "unloaded": True,
                "lingering_threads": [],
                "unclean_tasks_count": 0,
                "clean": True,
            },
        }

    monkeypatch.setattr(pool_clean, "_send_control_request", _gated_clean_unload)

    class _DropDirectAcceptHeartbeatSender:
        def put_nowait(self, payload):
            if payload.get("type") == TENANT_EXITED_TYPE:
                raise queue.Full("direct put_nowait full")
            if payload.get("type") == WORKER_HEARTBEAT_TYPE:
                loop_hb.call_soon_threadsafe(hb_queue.put_nowait, (CH_STS, payload))

        def put(self, payload, timeout=None):
            del payload, timeout
            raise queue.Full("direct put fallback also full")

    class _HbFullResSender:
        def put_nowait(self, payload):
            del payload
            raise queue.Full("full")

        def put(self, payload, timeout=None):
            del payload, timeout
            raise queue.Full("full")

    hb_worker_ctrl = MagicMock()
    hb_worker_ctrl.channel_sender.side_effect = (
        lambda ch: _DropDirectAcceptHeartbeatSender() if ch == CH_STS else MagicMock()
    )
    multi_hb = MultiPluginSystemAuditor()
    rt_hb = _SharedWorkerRuntime(
        pool_id="r12_clean_pool",
        control_transport=hb_worker_ctrl,
        sync_ctx=MagicMock(),
        async_ctx=MagicMock(),
        multi_auditor=multi_hb,
        project_root=tmp_path,
        worker_logger=MagicMock(),
    )
    t_hb_transport = MagicMock()
    t_hb_transport.recv_downlink = AsyncMock(
        side_effect=[(CH_CMD, {"type": "FREEZE", "req_id": "frz-hb-1"}), None]
    )
    t_hb_ctx = MagicMock()
    t_hb_ctx._image_uploads_blocked = False
    t_hb_ctx._models = None
    t_hb_clear = AsyncMock(return_value=SimpleNamespace(is_ok=lambda: False, error="EACCES"))
    t_hb = _SharedPluginTenant(
        plugin_id="clean_a",
        service_name="clean_a",
        entry_point="x:Y",
        config_path=cfg,
        logger=MagicMock(),
        ctx=t_hb_ctx,
        instance=SimpleNamespace(_state_persistence=SimpleNamespace(clear=t_hb_clear)),
        child_transport=t_hb_transport,
        res_sender=_HbFullResSender(),
        status_sender=MagicMock(),
        message_sender=MagicMock(),
        comm_sender=MagicMock(),
        entry_map={},
        entry_meta_map={},
        events_by_type={},
        ui_context_map={},
        freezable_keys=["k"],
        persist_mode="off",
        executor=MagicMock(),
        load_gen=1,
        host_instance_id=host_c1._host_instance_id,
    )
    rt_hb.tenants["clean_a"] = t_hb
    monkeypatch.setattr("plugin.core.shared_worker._persist_plugin_state", AsyncMock(return_value=None))

    hb_transport = MagicMock()

    async def _hb_recv(*, timeout_ms: int = 250):
        try:
            return await asyncio.wait_for(hb_queue.get(), timeout=timeout_ms / 1000.0)
        except TimeoutError:
            return None

    hb_transport.recv = _hb_recv
    pool_clean._control_transport = hb_transport
    hb_task = asyncio.create_task(pool_clean._consume_control_uplink(hb_transport))
    wd_task: asyncio.Task[Any] | None = None
    try:
        # Both direct put_nowait and fallback put fail; _unreported_exits retains the record.
        await asyncio.wait_for(rt_hb._tenant_command_loop(t_hb), timeout=2.0)
        if rt_hb._control_tasks:
            await asyncio.gather(*list(rt_hb._control_tasks), return_exceptions=True)
        assert "clean_a" in rt_hb._unreported_exits

        # Real _watchdog_loop() emits heartbeat carrying unreported_exits (speed up probe interval).
        with monkeypatch.context() as mp_wd:
            mp_wd.setattr("plugin.core.shared_worker._WATCHDOG_PROBE_INTERVAL_SECONDS", 0.01)
            wd_task = asyncio.create_task(rt_hb._watchdog_loop())
            await asyncio.wait_for(hb_unload_entered.wait(), timeout=2.0)

        # During UNLOAD_PLUGIN: liveness is False, new triggers are rejected, yet comm_manager
        # process_status stays True so shutdown hook RPCs (base_dump()) are not prematurely closed!
        assert host_c1.is_alive() is False
        assert host_c1.comm_manager.process_status is not None
        assert host_c1.comm_manager.process_status() is True
        with pytest.raises(RuntimeError, match="shutting down"):
            await host_c1.trigger("e1", {})
        assert pool_clean._active_unload_ops >= 1

        hb_unload_release.set()
        await asyncio.wait_for(hb_comm_entered.wait(), timeout=2.0)
        # DELETE wait_for_active_unloads still observes _active_unload_ops > 0 until comm_manager.shutdown finishes!
        assert pool_clean._active_unload_ops >= 1
        assert host_c1.comm_manager.process_status() is False
        hb_comm_release.set()

        for _ in range(100):
            if "clean_a" not in pool_clean._tenants and pool_clean._active_unload_ops == 0:
                break
            await asyncio.sleep(0.02)
        assert host_c1.is_alive() is False
        assert host_c2.is_alive() is True
        assert "clean_b" in pool_clean._tenants
        assert clean_stopped["n"] == 0
    finally:
        hb_unload_release.set()
        hb_comm_release.set()
        rt_hb._shutdown_requested = True
        if wd_task is not None:
            wd_task.cancel()
            try:
                await wd_task
            except asyncio.CancelledError:
                pass
        if rt_hb._unloading_tasks:
            await asyncio.gather(*list(rt_hb._unloading_tasks.values()), return_exceptions=True)
        if rt_hb._control_reply_executor is not None:
            rt_hb._control_reply_executor.shutdown(wait=False, cancel_futures=True)
        multi_hb.close()
        pool_clean._control_transport = None
        hb_task.cancel()
        try:
            await hb_task
        except asyncio.CancelledError:
            pass
        host_c1.transport.close()
        host_c2.transport.close()

    # 3. Old host teardown never removes replacement host B's downlink sender.
    host_old = SharedPluginHost("swap_plug", "x:Y", cfg, pool_id="r12_clean_pool", pool_manager=mgr)
    host_new = SharedPluginHost("swap_plug", "x:Y", cfg, pool_id="r12_clean_pool", pool_manager=mgr)
    try:
        state.register_downlink_sender("swap_plug", host_old.comm_manager.send_plugin_response)
        # Replacement host registers before old host finishes teardown.
        state.register_downlink_sender("swap_plug", host_new.comm_manager.send_plugin_response)
        with state.acquire_plugin_hosts_write_lock():
            state.plugin_hosts["swap_plug"] = host_new
        await host_old._shutdown_with_result(timeout=1.0)
        assert state.get_downlink_sender("swap_plug") == host_new.comm_manager.send_plugin_response
        with state.acquire_plugin_hosts_read_lock():
            assert state.plugin_hosts.get("swap_plug") is host_new
    finally:
        state.remove_downlink_sender("swap_plug")
        with state.acquire_plugin_hosts_write_lock():
            state.plugin_hosts.pop("swap_plug", None)
        host_old.transport.close()
        host_new.transport.close()

    # 4. Watchdog event stamped with old host A's instance ID is rejected before updating
    #    replacement host B's profile or persisting a wrong-version demotion against B.
    store.create_pool(pool_id="r12_wd_pool", max_plugins=4)
    pool_wd = mgr.get_or_create_pool("r12_wd_pool")
    host_wd_b = SharedPluginHost(
        "wd_swap_plug", "x:Y", cfg, pool_id="r12_wd_pool", pool_manager=mgr, plugin_version="2.0.0"
    )
    pool_wd._tenants["wd_swap_plug"] = host_wd_b
    wd_migrated: list[tuple[str, str, str | None]] = []

    async def _wd_migrate(pid: str, reason: str, *, host_instance_id: str | None = None) -> None:
        wd_migrated.append((pid, reason, host_instance_id))

    mgr.set_migration_handler(_wd_migrate)
    try:
        pool_wd._handle_watchdog_event(
            {
                "type": WATCHDOG_EVENT_TYPE,
                "kind": "severe_blocking",
                "plugin_id": "wd_swap_plug",
                "host_instance_id": "stale-host-A-id",
                "duration_ms": 2000.0,
                "p95_lag_ms": 20.0,
                "catastrophic": True,
            }
        )
        await asyncio.sleep(0.05)
        assert "wd_swap_plug" not in store.snapshot().watchdog_demotions
        assert "wd_swap_plug" not in pool_wd._profiles
        assert wd_migrated == [], "watchdog event from host A must never migrate replacement host B"
    finally:
        pool_wd._tenants.pop("wd_swap_plug", None)
        host_wd_b.transport.close()

    # 5a. Queued FREEZE rollback _clear_state is cancelled on timeout (never executes afterward).
    tiny_ctrl_exec = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="r12-rb")
    blocker_started = threading.Event()
    blocker_release = threading.Event()
    queued_clear_called = {"n": 0}

    def _block_ctrl() -> None:
        blocker_started.set()
        blocker_release.wait(timeout=5.0)

    def _queued_clear():
        queued_clear_called["n"] += 1
        return SimpleNamespace(is_ok=lambda: True)

    class _FullSender:
        def put(self, payload, timeout=None):
            del payload, timeout
            raise queue.Full("full")

        def put_nowait(self, payload):
            del payload
            raise queue.Full("full")

    loop = asyncio.get_running_loop()
    orig_wait_for = asyncio.wait_for

    async def _fast_wait_for(aw, timeout=None):
        if timeout == 2.0:
            return await orig_wait_for(aw, timeout=0.05)
        return await orig_wait_for(aw, timeout=timeout)

    blocker_fut = loop.run_in_executor(tiny_ctrl_exec, _block_ctrl)
    try:
        for _ in range(100):
            if blocker_started.is_set():
                break
            await asyncio.sleep(0.01)
        assert blocker_started.is_set()
        kernel_q = TenantCommandKernel(
            plugin_id="rb_q_plug",
            ctx=SimpleNamespace(_image_uploads_blocked=False),
            instance=SimpleNamespace(_state_persistence=SimpleNamespace(_clear_state=_queued_clear)),
            logger=MagicMock(),
            res_sender=_FullSender(),
            entry_map={},
            entry_meta_map={},
            events_by_type={},
            ui_context_map={},
            freezable_keys=["x"],
            persist_mode="off",
            executor=MagicMock(),
            run_tasks={},
            iter_methods=lambda _i: (),
            ui_context_budget_fn=lambda _t: 1.0,
            await_within_budget_fn=lambda _a, _b: asyncio.sleep(0, result=(True, None)),
            resolve_cancel_run_id_fn=lambda _m: None,
            resolve_trigger_task_key_fn=lambda _m: "k",
            persist_state_fn=AsyncMock(return_value=None),
            run_with_downlink_fn=lambda _a, _h: asyncio.sleep(0),
            handle_config_update_fn=lambda _m: asyncio.sleep(0),
            send_response_via_thread=False,
            control_reply_executor=tiny_ctrl_exec,
        )
        with monkeypatch.context() as mp_to:
            mp_to.setattr("plugin.core.tenant_kernel.asyncio.wait_for", _fast_wait_for)
            keep_q = await kernel_q.dispatch_message(CH_CMD, {"type": "FREEZE", "req_id": "frz-q"})
        assert keep_q is False
        assert kernel_q.unreported_exit_reason == "freeze_rollback_failed"
        assert kernel_q.pending_rollback_future is None
        blocker_release.set()
        await blocker_fut
        await asyncio.sleep(0.03)
        assert queued_clear_called["n"] == 0, "cancelled queued rollback must never run after timeout"
    finally:
        blocker_release.set()
        if not blocker_fut.done():
            await blocker_fut
        tiny_ctrl_exec.shutdown(wait=True)

    # 5b. Already-running FREEZE rollback _clear_state is stored on pending_rollback_future
    #     and drained inside _cleanup_tenant_impl before unload finishes!
    run_ctrl_exec = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="r12-rb2")
    rb_running = threading.Event()
    rb_release = threading.Event()
    rb_finished = threading.Event()

    def _running_clear():
        rb_running.set()
        rb_release.wait(timeout=5.0)
        rb_finished.set()
        return SimpleNamespace(is_ok=lambda: True)

    multi_rb = MultiPluginSystemAuditor()
    rt_rb = _SharedWorkerRuntime(
        pool_id="r12_rb_pool",
        control_transport=MagicMock(),
        sync_ctx=MagicMock(),
        async_ctx=MagicMock(),
        multi_auditor=multi_rb,
        project_root=tmp_path,
        worker_logger=MagicMock(),
    )
    try:
        kernel_run = TenantCommandKernel(
            plugin_id="rb_run_plug",
            ctx=SimpleNamespace(_image_uploads_blocked=False),
            instance=SimpleNamespace(_state_persistence=SimpleNamespace(_clear_state=_running_clear)),
            logger=MagicMock(),
            res_sender=_FullSender(),
            entry_map={},
            entry_meta_map={},
            events_by_type={},
            ui_context_map={},
            freezable_keys=["x"],
            persist_mode="off",
            executor=MagicMock(),
            run_tasks={},
            iter_methods=lambda _i: (),
            ui_context_budget_fn=lambda _t: 1.0,
            await_within_budget_fn=lambda _a, _b: asyncio.sleep(0, result=(True, None)),
            resolve_cancel_run_id_fn=lambda _m: None,
            resolve_trigger_task_key_fn=lambda _m: "k",
            persist_state_fn=AsyncMock(return_value=None),
            run_with_downlink_fn=lambda _a, _h: asyncio.sleep(0),
            handle_config_update_fn=lambda _m: asyncio.sleep(0),
            send_response_via_thread=False,
            control_reply_executor=run_ctrl_exec,
        )
        with monkeypatch.context() as mp_to2:
            mp_to2.setattr("plugin.core.tenant_kernel.asyncio.wait_for", _fast_wait_for)
            keep_run = await kernel_run.dispatch_message(CH_CMD, {"type": "FREEZE", "req_id": "frz-run"})
        assert keep_run is False
        assert rb_running.is_set()
        assert kernel_run.pending_rollback_future is not None
        assert not kernel_run.pending_rollback_future.done()

        rb_ctx = MagicMock()
        rb_ctx._models = None
        rb_tenant = _SharedPluginTenant(
            plugin_id="rb_run_plug",
            service_name="rb_run_plug",
            entry_point="x:Y",
            config_path=cfg,
            logger=MagicMock(),
            ctx=rb_ctx,
            instance=MagicMock(),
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
            pending_rollback_future=kernel_run.pending_rollback_future,
        )
        cleanup_task = asyncio.create_task(
            rt_rb._cleanup_tenant_impl(rb_tenant, run_shutdown_hook=False, timeout=2.0)
        )
        await asyncio.sleep(0.05)
        assert not cleanup_task.done(), "unload must wait for running rollback before finishing"
        rb_release.set()
        cleanup_res = await asyncio.wait_for(cleanup_task, timeout=2.0)
        assert rb_finished.is_set()
        assert cleanup_res["clean"] is True
    finally:
        rb_release.set()
        run_ctrl_exec.shutdown(wait=True)
        multi_rb.close()

    # 6. Codex P2 (4876662642): BusListWatcher with debounce_ms > 0 preserves owning tenant
    #    context across threading.Timer so blocking refresh callbacks trigger tenant timing!
    from plugin.core.bus.watchers import BusListWatcher
    from plugin.core.shared_worker import _ACTIVE_TENANT_ID, _tenant_execution_scope

    multi_deb = MultiPluginSystemAuditor()
    rt_deb = _SharedWorkerRuntime(
        pool_id="r12_deb_pool",
        control_transport=MagicMock(),
        sync_ctx=MagicMock(),
        async_ctx=MagicMock(),
        multi_auditor=multi_deb,
        project_root=tmp_path,
        worker_logger=MagicMock(),
    )
    rt_deb.soft_lag_ms = 5.0
    deb_blocks: list[tuple[str, str]] = []
    rt_deb._record_sync_block = (  # type: ignore[method-assign]
        lambda pid, h, ms, *, cold_start=False, host_instance_id=None: deb_blocks.append((pid, h))
    )
    deb_tenant = _SharedPluginTenant(
        plugin_id="deb_plug",
        service_name="deb_plug",
        entry_point="x:Y",
        config_path=cfg,
        logger=MagicMock(),
        ctx=MagicMock(),
        instance=MagicMock(),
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
        host_instance_id="host-deb-1",
    )
    rt_deb.tenants["deb_plug"] = deb_tenant
    prev_factory = loop.get_task_factory()
    rt_deb.install_task_factory(loop)
    deb_seen_tenant: list[str | None] = []
    deb_cb_done = asyncio.Event()

    class _FakeBusList:
        def __init__(self) -> None:
            self._items: list[dict] = []
            self._plan = SimpleNamespace(op="get", bus="messages", children=())

        def dump_records(self) -> list[dict]:
            return list(self._items)

        def _dedupe_key(self, item: dict) -> str:
            return str(item["id"])

        async def reload_with_async(self, _ctx: Any) -> "_FakeBusList":
            return self

        def reload(self, _ctx: Any) -> "_FakeBusList":
            return self

    fake_list = _FakeBusList()
    watcher: BusListWatcher[Any] | None = None
    try:
        from plugin.core.context import _CURRENT_LANLAN
        from plugin.core.bus.rev import _WATCHER_OWNER_CTX, _WATCHER_OWNER_GEN_CTX
        from plugin.core.system_audit import _ACTIVE_PLUGIN_AUDIT
        from plugin.logging_config import _PLUGIN_LOG_SERVICE
        from plugin.sdk.shared.core.context import SdkContext

        deb_seen_lanlan: list[str | None] = []
        deb_seen_log_svc: list[str | None] = []
        deb_seen_audit: list[str | None] = []
        deb_seen_wowner: list[str | None] = []
        deb_seen_view_targets: list[tuple[str | None, str | None]] = []

        class _HostCtxViewStub:
            @property
            def current_lanlan(self) -> str | None:
                return _CURRENT_LANLAN.get()

        sdk_view_stub = SdkContext(_HostCtxViewStub())  # type: ignore[arg-type]

        with _tenant_execution_scope("deb_plug", "deb_plug", watcher_gen=7):
            lanlan_tok = _CURRENT_LANLAN.set("lanlan_A")
            try:
                watcher = BusListWatcher(
                    fake_list,  # type: ignore[arg-type]
                    MagicMock(),  # type: ignore[arg-type]
                    bus="messages",
                    debounce_ms=20,
                )
            finally:
                _CURRENT_LANLAN.reset(lanlan_tok)

            def _on_deb_change(_delta: Any) -> None:
                deb_seen_tenant.append(_ACTIVE_TENANT_ID.get())
                deb_seen_lanlan.append(_CURRENT_LANLAN.get())
                deb_seen_log_svc.append(_PLUGIN_LOG_SERVICE.get())
                deb_seen_audit.append(_ACTIVE_PLUGIN_AUDIT.get())
                deb_seen_wowner.append(_WATCHER_OWNER_CTX.get())
                assert _WATCHER_OWNER_GEN_CTX.get() == ("deb_plug", 7)
                v_default = sdk_view_stub.get_view("v1")
                v_explicit = sdk_view_stub.get_view("v1", target_lanlan="lanlan_B")
                deb_seen_view_targets.append((v_default._target_lanlan, v_explicit._target_lanlan))
                time.sleep(0.02)
                deb_cb_done.set()

            watcher._callbacks.append((_on_deb_change, ("add",)))
            watcher._stopped = False
            watcher._owner_loop = loop

        fake_list._items.append({"id": "m1"})
        # Trigger debounced tick from outside tenant scope (as a timer/bus callback would).
        watcher._schedule_debounced_tick("add", None)
        await asyncio.wait_for(deb_cb_done.wait(), timeout=2.0)
        if watcher._refresh_task is not None:
            await asyncio.wait_for(watcher._refresh_task, timeout=2.0)
        assert deb_seen_tenant == ["deb_plug"]
        assert deb_seen_lanlan == [None]
        assert deb_seen_log_svc == ["deb_plug"]
        assert deb_seen_audit == ["deb_plug"]
        assert deb_seen_wowner == ["deb_plug"]
        assert deb_seen_view_targets == [(None, "lanlan_B")]
        assert any(pid == "deb_plug" for pid, _h in deb_blocks)
    finally:
        if watcher is not None:
            watcher.stop()
        loop.set_task_factory(prev_factory)
        multi_deb.close()

    # 7. Codex P2 (4876662658): SharedHostManager.get_tenant_profile prefers active pool B
    #    over historical pool A even when A was created earlier and still hosts a roommate.
    store.create_pool(pool_id="r12_pool_a", max_plugins=4)
    store.create_pool(pool_id="r12_pool_b", max_plugins=4)
    pool_a = mgr.get_or_create_pool("r12_pool_a")
    pool_b = mgr.get_or_create_pool("r12_pool_b")
    prof_a = pool_a._profile_for("moved_plug")
    prof_a.blocking_events_count = 99
    prof_a.last_event_at = 1000.0
    host_moved = SharedPluginHost("moved_plug", "x:Y", cfg, pool_id="r12_pool_b", pool_manager=mgr)
    pool_b._tenants["moved_plug"] = host_moved
    try:
        # Before pool B records any profile, active pool B must not leak stale pool A profile.
        assert mgr.get_tenant_profile("moved_plug") is None
        prof_b = pool_b._profile_for("moved_plug")
        prof_b.blocking_events_count = 2
        prof_b.last_event_at = 500.0
        active_prof = mgr.get_tenant_profile("moved_plug")
        assert active_prof is not None
        assert active_prof["pool_id"] == "r12_pool_b"
        assert active_prof["blocking_events_count"] == 2
        # Once unloaded from pool B, fallback returns most recent historical profile (pool A).
        pool_b._tenants.pop("moved_plug", None)
        hist_prof = mgr.get_tenant_profile("moved_plug")
        assert hist_prof is not None
        assert hist_prof["pool_id"] == "r12_pool_a"
    finally:
        pool_b._tenants.pop("moved_plug", None)
        host_moved.transport.close()

    # 8. Review 6285239211 (4876688052 + 4876687993 + 4876688057 + 4876687951):
    # 8a. remove_downlink_sender with host_instance_id preserves untagged subscriptions from dedicated B.
    with state._bus_subscriptions_lock:
        state._bus_subscriptions.setdefault("conversations", {})["sub-old"] = {
            "from_plugin": "sub_plug",
            "host_instance_id": "host-old-id",
        }
        state._bus_subscriptions["conversations"]["sub-ded-untagged"] = {
            "from_plugin": "sub_plug",
        }
    try:
        state.remove_downlink_sender("sub_plug", host_instance_id="host-old-id")
        with state._bus_subscriptions_lock:
            subs = state._bus_subscriptions.get("conversations", {})
            assert "sub-old" not in subs
            assert "sub-ded-untagged" in subs
    finally:
        with state._bus_subscriptions_lock:
            state._bus_subscriptions.get("conversations", {}).pop("sub-old", None)
            state._bus_subscriptions.get("conversations", {}).pop("sub-ded-untagged", None)

    # 8b. acquire_plugin_hosts_write_lock TimeoutError still runs remove_downlink_sender + transport.close().
    host_lock_to = SharedPluginHost("lock_to_plug", "x:Y", cfg, pool_id="r12_pool_b", pool_manager=mgr)
    state.register_downlink_sender("lock_to_plug", host_lock_to.comm_manager.send_plugin_response)
    transport_closed = {"n": 0}
    orig_tr_close = host_lock_to.transport.close

    def _spy_tr_close():
        transport_closed["n"] += 1
        return orig_tr_close()

    monkeypatch.setattr(host_lock_to.transport, "close", _spy_tr_close)

    class _TimeoutLockCtx:
        def __enter__(self):
            raise TimeoutError("hosts lock busy")

        def __exit__(self, *a):
            return False

    with monkeypatch.context() as mp_lk:
        mp_lk.setattr(state, "acquire_plugin_hosts_write_lock", lambda *a, **kw: _TimeoutLockCtx())
        with pytest.raises(TimeoutError, match="hosts lock busy"):
            await host_lock_to._shutdown_with_result(timeout=1.0)
    assert state.get_downlink_sender("lock_to_plug") is None
    assert transport_closed["n"] == 1

    # 8c. Cancelling FREEZE dispatch while _clear_state is running still hands cf_fut to pending_rollback_future.
    cancel_exec = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="r12-cancel-rb")
    crb_running = threading.Event()
    crb_release = threading.Event()

    def _cancel_clear():
        crb_running.set()
        crb_release.wait(timeout=5.0)
        return SimpleNamespace(is_ok=lambda: True)

    kernel_cancel = TenantCommandKernel(
        plugin_id="rb_cancel_plug",
        ctx=SimpleNamespace(_image_uploads_blocked=False),
        instance=SimpleNamespace(_state_persistence=SimpleNamespace(_clear_state=_cancel_clear)),
        logger=MagicMock(),
        res_sender=_FullSender(),
        entry_map={},
        entry_meta_map={},
        events_by_type={},
        ui_context_map={},
        freezable_keys=["x"],
        persist_mode="off",
        executor=MagicMock(),
        run_tasks={},
        iter_methods=lambda _i: (),
        ui_context_budget_fn=lambda _t: 1.0,
        await_within_budget_fn=lambda _a, _b: asyncio.sleep(0, result=(True, None)),
        resolve_cancel_run_id_fn=lambda _m: None,
        resolve_trigger_task_key_fn=lambda _m: "k",
        persist_state_fn=AsyncMock(return_value=None),
        run_with_downlink_fn=lambda _a, _h: asyncio.sleep(0),
        handle_config_update_fn=lambda _m: asyncio.sleep(0),
        send_response_via_thread=False,
        control_reply_executor=cancel_exec,
    )
    try:
        disp_task = asyncio.create_task(
            kernel_cancel.dispatch_message(CH_CMD, {"type": "FREEZE", "req_id": "frz-cancel"})
        )
        for _ in range(100):
            if crb_running.is_set():
                break
            await asyncio.sleep(0.01)
        assert crb_running.is_set()
        disp_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await disp_task
        assert kernel_cancel.pending_rollback_future is not None
        assert not kernel_cancel.pending_rollback_future.done()
    finally:
        crb_release.set()
        cancel_exec.shutdown(wait=True)

    # 8d. Cross-loop host.shutdown() awaits in_flight_exit on its owning loop deterministically.
    host_xloop = SharedPluginHost("xloop_plug", "x:Y", cfg, pool_id="r12_pool_b", pool_manager=mgr)
    xloop_release = asyncio.Event()
    bridge_waiting = asyncio.Event()
    owner_loop = asyncio.get_running_loop()

    async def _owner_exit_coro() -> dict:
        await xloop_release.wait()
        return {"success": True, "data": {"clean": True}}

    owner_task = asyncio.create_task(_owner_exit_coro())
    orig_add_done_cb = owner_task.add_done_callback

    def _observed_add_done_cb(cb: Any, *args: Any, **kwargs: Any) -> None:
        assert asyncio.get_running_loop() is owner_loop
        bridge_waiting.set()
        orig_add_done_cb(cb, *args, **kwargs)

    host_xloop._unreported_exit_unload_task = owner_task
    xloop_res: list[Any] = []
    xloop_err: list[BaseException] = []

    def _other_loop_thread() -> None:
        other_loop = asyncio.new_event_loop()
        try:
            xloop_res.append(other_loop.run_until_complete(host_xloop._shutdown_with_result(timeout=2.0)))
        except BaseException as exc:
            xloop_err.append(exc)
        finally:
            other_loop.close()

    t_other = threading.Thread(target=_other_loop_thread, daemon=True)
    try:
        with monkeypatch.context() as mp:
            mp.setattr(owner_task, "add_done_callback", _observed_add_done_cb)
            t_other.start()
            await asyncio.wait_for(bridge_waiting.wait(), timeout=2.0)
            xloop_release.set()
            await asyncio.to_thread(t_other.join, 2.0)
        assert not t_other.is_alive()
        assert xloop_err == []
        assert xloop_res == [{"success": True, "data": {"clean": True}}]
    finally:
        xloop_release.set()
        if t_other.is_alive():
            await asyncio.to_thread(t_other.join, 2.0)
        if not owner_task.done():
            owner_task.cancel()
            await asyncio.gather(owner_task, return_exceptions=True)
        host_xloop.transport.close()


@pytest.mark.asyncio
async def test_round14_reviews_6285563248_6285588979_regressions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regression coverage for Codex 6285563248 + CodeRabbit 6285588979 findings."""
    import contextvars
    import threading
    from unittest.mock import AsyncMock, MagicMock

    from plugin.core.communication import PluginCommunicationResourceManager
    from plugin.core.rpc import RpcClosedError
    from plugin.core.shared_host import SharedHostManager, SharedPluginHost
    from plugin.core.shared_worker import (
        _ACTIVE_TENANT_ID,
        _SharedPluginTenant,
        _SharedWorkerRuntime,
        _tenant_execution_scope,
    )
    from plugin.core.state import state
    from plugin.core.system_audit import MultiPluginSystemAuditor
    from plugin.server.infrastructure.tenant_policy import TenantPolicyStore
    from plugin.server.messaging.request_router import PluginRouter

    monkeypatch.delenv("NEKO_PLUGIN_SHARED_HOST_ENABLED", raising=False)
    cfg = tmp_path / "plugin.toml"
    cfg.write_text('[plugin]\nid = "r14"\nname = "r14"\nentry = "x:Y"\n', encoding="utf-8")
    store = TenantPolicyStore(path=tmp_path / "r14_policy.json")
    store.set_shared_host_enabled(True)
    store.create_pool(pool_id="r14_pool_a", max_plugins=4)
    store.create_pool(pool_id="r14_pool_b", max_plugins=4)
    mgr = SharedHostManager(policy_store=store)

    # 1. Ordinary host._shutdown_with_result() keeps _draining_shutdown_rpc=True during
    #    pool.unload_tenant() so comm_manager.process_status() stays True while is_alive() is False.
    pool_a = mgr.get_or_create_pool("r14_pool_a")
    host_ord = SharedPluginHost("ord_plug", "x:Y", cfg, pool_id="r14_pool_a", pool_manager=mgr)
    host_ord._pool = pool_a
    host_ord._loaded = True
    host_ord._stopped = False
    observed_during_unload: dict[str, Any] = {}

    async def _fake_unload_ord(h: SharedPluginHost, timeout: float = 5.0) -> dict[str, Any]:
        observed_during_unload["is_alive"] = h.is_alive()
        observed_during_unload["draining"] = h._draining_shutdown_rpc
        observed_during_unload["process_status"] = h.comm_manager.process_status()
        try:
            await h.trigger("ping", {}, timeout=1.0)
            observed_during_unload["trigger_rejected"] = False
        except RuntimeError:
            observed_during_unload["trigger_rejected"] = True
        return {"success": True, "data": {"clean": True}}

    with monkeypatch.context() as mp:
        mp.setattr(pool_a, "unload_tenant", _fake_unload_ord)
        mp.setattr(host_ord.comm_manager, "shutdown", AsyncMock())
        res = await host_ord._shutdown_with_result(timeout=2.0)
    assert res == {"success": True, "data": {"clean": True}}
    assert observed_during_unload == {
        "is_alive": False,
        "draining": True,
        "process_status": True,
        "trigger_rejected": True,
    }
    assert host_ord._draining_shutdown_rpc is False
    assert host_ord.comm_manager.process_status() is False

    # 2. Connection-bound RPC replies in PluginRouter + PluginCommunicationResourceManager:
    #    draining connection A still receives its own replies even after replacement B registers.
    replies_a: list[dict[str, Any]] = []
    replies_b: list[dict[str, Any]] = []
    a_entered = asyncio.Event()
    a_release = asyncio.Event()

    class _DummyTransport:
        uplink_token = "secret-token-never-in-repr"

        async def send_response(self, msg: dict[str, Any], **_kw: Any) -> None:
            raise AssertionError("should be intercepted by stub send_plugin_response")

    comm_a = PluginCommunicationResourceManager(
        plugin_id="conn_plug",
        transport=_DummyTransport(),  # type: ignore[arg-type]
        logger=MagicMock(),
    )
    comm_b = PluginCommunicationResourceManager(
        plugin_id="conn_plug",
        transport=_DummyTransport(),  # type: ignore[arg-type]
        logger=MagicMock(),
    )

    async def _send_a(msg: dict[str, Any]) -> None:
        replies_a.append(dict(msg))

    async def _send_b(msg: dict[str, Any]) -> None:
        replies_b.append(dict(msg))

    comm_a.send_plugin_response = _send_a  # type: ignore[method-assign]
    comm_b.send_plugin_response = _send_b  # type: ignore[method-assign]

    router = PluginRouter()
    seen_handler_keys: list[set[str]] = []

    async def _slow_handler(_ctx: Any, req: dict[str, Any]) -> dict[str, Any]:
        seen_handler_keys.append(set(req.keys()))
        if req.get("request_id") == "req-a":
            a_entered.set()
            await a_release.wait()
            return {"owner": "A"}
        return {"owner": "B"}

    router._handlers["TEST_CONN_ECHO"] = _slow_handler
    q: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    with monkeypatch.context() as mp:
        mp.setattr(state, "_plugin_comm_queue", q)
        state.register_downlink_sender("conn_plug", comm_a.send_plugin_response)
        await router.start()
        try:
            await comm_a._route_comm({"type": "TEST_CONN_ECHO", "request_id": "req-a"})
            await asyncio.wait_for(a_entered.wait(), timeout=2.0)

            # Replacement B starts and takes over state's per-plugin downlink sender!
            state.register_downlink_sender("conn_plug", comm_b.send_plugin_response)
            await comm_b._route_comm({"type": "TEST_CONN_ECHO", "request_id": "req-b"})
            a_release.set()

            for _ in range(100):
                if replies_a and replies_b:
                    break
                await asyncio.sleep(0.01)

            assert len(replies_a) == 1
            assert replies_a[0]["request_id"] == "req-a"
            assert replies_a[0]["result"] == {"owner": "A"}
            assert len(replies_b) == 1
            assert replies_b[0]["request_id"] == "req-b"
            assert replies_b[0]["result"] == {"owner": "B"}
            # Internal reply sender must never leak into handler requests.
            assert all("_rpc_reply_sender" not in ks for ks in seen_handler_keys)

            # Capture a reply sender while connection A is still open; once A closes,
            # invoking that pre-bound sender must raise RpcClosedError without appending to A or B.
            prebound_sender_a = comm_a._make_reply_sender()
            comm_a._closed = True
            with pytest.raises(RpcClosedError):
                await prebound_sender_a({"to_plugin": "conn_plug", "request_id": "req-late"})
            assert len(replies_a) == 1
            assert len(replies_b) == 1
        finally:
            a_release.set()
            await router.stop()
            state.remove_downlink_sender("conn_plug")

    # 3. Clean-context executor jobs preserve cleanup ownership without leaking _ACTIVE_TENANT_ID.
    loop = asyncio.get_running_loop()
    prev_factory = loop.get_task_factory()
    prev_executor = getattr(loop, "_default_executor", None)
    multi_ex = MultiPluginSystemAuditor()
    rt_ex = _SharedWorkerRuntime(
        pool_id="r14_exec_pool",
        control_transport=MagicMock(),
        sync_ctx=MagicMock(),
        async_ctx=MagicMock(),
        multi_auditor=multi_ex,
        project_root=tmp_path,
        worker_logger=MagicMock(),
    )
    tenant_ex = _SharedPluginTenant(
        plugin_id="clean_exec_plug",
        service_name="clean_exec_plug",
        entry_point="plugins.clean_exec_plug:P",
        config_path=cfg,
        logger=MagicMock(),
        ctx=MagicMock(),
        instance=MagicMock(),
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
        host_instance_id="hid-clean-exec",
    )
    rt_ex.tenants["clean_exec_plug"] = tenant_ex
    rt_ex.install_task_factory(loop)
    shared_exec = rt_ex.install_shared_executor(loop)
    job_started = threading.Event()
    job_release = threading.Event()
    job_seen_tenant: list[str | None] = []

    def _clean_blocking_job() -> str:
        job_seen_tenant.append(_ACTIVE_TENANT_ID.get())
        job_started.set()
        job_release.wait(timeout=3.0)
        return "done"

    clean_task: asyncio.Task[Any] | None = None
    try:
        # Simulate plugin spawning a task with an explicit empty Context() that calls asyncio.to_thread().
        # Match plugin ownership via match_plugin_coroutine so the task is tracked as clean-context owned.
        with monkeypatch.context() as mp:
            mp.setattr(multi_ex, "match_plugin_coroutine", lambda _c: "clean_exec_plug")

            async def _clean_ctx_runner() -> str:
                return await asyncio.to_thread(_clean_blocking_job)

            with _tenant_execution_scope("clean_exec_plug", "clean_exec_plug"):
                clean_task = asyncio.create_task(_clean_ctx_runner(), context=contextvars.Context())

        for _ in range(100):
            if job_started.is_set():
                break
            await asyncio.sleep(0.01)
        assert job_started.is_set()
        # Execution context inside the thread remained completely clean (None).
        assert job_seen_tenant == [None]
        # Yet cleanup ownership tracked the running executor job under clean_exec_plug!
        lingering = await shared_exec.wait_and_list_lingering_jobs("clean_exec_plug", timeout=0.05)
        assert len(lingering) == 1
        assert lingering[0].startswith("shared-executor:")
        job_release.set()
        assert await asyncio.wait_for(clean_task, timeout=2.0) == "done"
        assert await shared_exec.wait_and_list_lingering_jobs("clean_exec_plug", timeout=0.2) == []
    finally:
        job_release.set()
        if clean_task is not None and not clean_task.done():
            clean_task.cancel()
            await asyncio.gather(clean_task, return_exceptions=True)
        loop.set_task_factory(prev_factory)
        if prev_executor is not None:
            loop.set_default_executor(prev_executor)
        else:
            loop._default_executor = None  # type: ignore[attr-defined]
        shared_exec.shutdown(wait=True)
        multi_ex.close()

    # 4. SharedHostManager.get_tenant_profile prefers running host in pool B over unloading host in pool A.
    pool_b = mgr.get_or_create_pool("r14_pool_b")
    prof_a = pool_a._profile_for("dual_plug")
    prof_a.blocking_events_count = 77
    prof_a.last_event_at = 2000.0
    host_a_unloading = SharedPluginHost("dual_plug", "x:Y", cfg, pool_id="r14_pool_a", pool_manager=mgr)
    host_a_unloading._stopped = True
    host_b_running = SharedPluginHost("dual_plug", "x:Y", cfg, pool_id="r14_pool_b", pool_manager=mgr)
    pool_a._unloading_tenants["dual_plug"] = host_a_unloading
    pool_b._tenants["dual_plug"] = host_b_running
    try:
        # Pool A is registered first and unloading with a profile, Pool B is running with no profile yet.
        assert mgr.get_tenant_profile("dual_plug") is None
        assert mgr.get_tenant_profile("dual_plug", preferred_pool_id="r14_pool_b") is None
        # Even if host_a_unloading is still in pool_a._tenants with _stopped=True, running pool B wins.
        pool_a._unloading_tenants.pop("dual_plug", None)
        pool_a._tenants["dual_plug"] = host_a_unloading
        assert mgr.get_tenant_profile("dual_plug") is None
        prof_b = pool_b._profile_for("dual_plug")
        prof_b.blocking_events_count = 3
        prof_b.last_event_at = 500.0
        res_prof = mgr.get_tenant_profile("dual_plug")
        assert res_prof is not None and res_prof["pool_id"] == "r14_pool_b"
        assert res_prof["blocking_events_count"] == 3
    finally:
        pool_a._unloading_tenants.pop("dual_plug", None)
        pool_a._tenants.pop("dual_plug", None)
        pool_b._tenants.pop("dual_plug", None)
        host_a_unloading.transport.close()
        host_b_running.transport.close()

    # 5. Codex P2 (4877228051): SharedPluginHost.shutdown_sync() runs worker-side UNLOAD_PLUGIN
    #    on the pool's owner loop from both a worker thread and the owner loop itself.
    unload_calls_sync: list[str] = []
    pool_sync = mgr.get_or_create_pool("r14_pool_b")
    pool_sync._owner_loop = asyncio.get_running_loop()

    # 5a. Cross-thread shutdown_sync() blocks until owner loop completes pool.unload_tenant(),
    #     distinguishing "scheduled" from "completed".
    xthread_entered = asyncio.Event()
    xthread_release = asyncio.Event()
    xthread_returned = threading.Event()
    host_st_xthread = SharedPluginHost(
        "sync_xthread_plug", "x:Y", cfg, pool_id="r14_pool_b", pool_manager=mgr
    )
    host_st_xthread._pool = pool_sync
    host_st_xthread._loaded = True
    host_st_xthread._stopped = False
    pool_sync._tenants["sync_xthread_plug"] = host_st_xthread

    async def _fake_unload_sync(h: SharedPluginHost, timeout: float = 5.0) -> dict[str, Any]:
        xthread_entered.set()
        await xthread_release.wait()
        unload_calls_sync.append(h.plugin_id)
        pool_sync._tenants.pop(h.plugin_id, None)
        return {"success": True, "data": {"clean": True}}

    def _call_shutdown_sync_worker() -> None:
        host_st_xthread.shutdown_sync(timeout=2.0)
        xthread_returned.set()

    with monkeypatch.context() as mp:
        mp.setattr(pool_sync, "unload_tenant", _fake_unload_sync)
        mp.setattr(host_st_xthread.comm_manager, "shutdown", AsyncMock())
        worker_fut = asyncio.create_task(asyncio.to_thread(_call_shutdown_sync_worker))
        try:
            await asyncio.wait_for(xthread_entered.wait(), timeout=2.0)
            await asyncio.sleep(0.02)
            # Must still be waiting (not returned prematurely after merely scheduling).
            assert not xthread_returned.is_set()
            assert not worker_fut.done()
            xthread_release.set()
            await asyncio.wait_for(worker_fut, timeout=2.0)
        finally:
            xthread_release.set()
            if not worker_fut.done():
                await asyncio.wait_for(worker_fut, timeout=2.0)

    assert xthread_returned.is_set()
    assert unload_calls_sync == ["sync_xthread_plug"]
    assert host_st_xthread.is_alive() is False
    assert "sync_xthread_plug" not in pool_sync._tenants

    # 5b. Same-loop shutdown_sync() revokes liveness, holds unload fences synchronously,
    #     schedules remote UNLOAD_PLUGIN, is idempotent, and ignores racing TENANT_EXITED.
    same_loop_started = asyncio.Event()
    same_loop_release = asyncio.Event()
    host_st_same = SharedPluginHost(
        "sync_sameloop_plug", "x:Y", cfg, pool_id="r14_pool_b", pool_manager=mgr
    )
    host_st_same._pool = pool_sync
    host_st_same._loaded = True
    host_st_same._stopped = False
    pool_sync._tenants["sync_sameloop_plug"] = host_st_same

    async def _fake_unload_same_loop(h: SharedPluginHost, timeout: float = 5.0) -> dict[str, Any]:
        same_loop_started.set()
        await same_loop_release.wait()
        assert h._draining_shutdown_rpc is True
        unload_calls_sync.append(h.plugin_id)
        pool_sync._tenants.pop(h.plugin_id, None)
        return {"success": True, "data": {"clean": True}}

    try:
        with monkeypatch.context() as mp:
            mp.setattr(pool_sync, "unload_tenant", _fake_unload_same_loop)
            mp.setattr(host_st_same.comm_manager, "shutdown", AsyncMock())
            scheduled_task: asyncio.Task[Any] | None = None
            try:
                host_st_same.shutdown_sync(timeout=2.0)
                scheduled_task = host_st_same._unreported_exit_unload_task
                assert scheduled_task is not None
                assert host_st_same.is_alive() is False
                assert pool_sync._active_unloads >= 1
                assert pool_sync._active_unload_ops >= 1
                # Repeat call and racing TENANT_EXITED must neither replace task nor leak fences.
                prev_unloads = pool_sync._active_unloads
                host_st_same.shutdown_sync(timeout=2.0)
                pool_sync._handle_tenant_exited_event(
                    {
                        "plugin_id": "sync_sameloop_plug",
                        "host_instance_id": host_st_same._host_instance_id,
                        "reason": "late_exit",
                    }
                )
                assert host_st_same._unreported_exit_unload_task is scheduled_task
                assert pool_sync._active_unloads == prev_unloads
                await asyncio.wait_for(same_loop_started.wait(), timeout=2.0)
                same_loop_release.set()
                await asyncio.wait_for(scheduled_task, timeout=2.0)
            finally:
                same_loop_release.set()
                if scheduled_task is not None and not scheduled_task.done():
                    await asyncio.wait_for(scheduled_task, timeout=2.0)
        assert unload_calls_sync == ["sync_xthread_plug", "sync_sameloop_plug"]
        assert pool_sync._active_unloads == 0
        assert pool_sync._active_unload_ops == 0
    finally:
        same_loop_release.set()
        pool_sync._tenants.pop("sync_sameloop_plug", None)
        host_st_same.transport.close()

    # 5c. Different-running-loop shutdown_sync() schedules on owner loop without blocking loop Y,
    #     and registers the outer task on pool._background_tasks so pool.shutdown() settles it.
    other_loop_entered = asyncio.Event()
    other_loop_release = asyncio.Event()
    other_loop_returned = threading.Event()
    host_st_other_loop = SharedPluginHost(
        "sync_otherloop_plug", "x:Y", cfg, pool_id="r14_pool_b", pool_manager=mgr
    )
    host_st_other_loop._pool = pool_sync
    host_st_other_loop._loaded = True
    host_st_other_loop._stopped = False
    pool_sync._tenants["sync_otherloop_plug"] = host_st_other_loop

    async def _fake_unload_other_loop(h: SharedPluginHost, timeout: float = 5.0) -> dict[str, Any]:
        other_loop_entered.set()
        await other_loop_release.wait()
        unload_calls_sync.append(h.plugin_id)
        pool_sync._tenants.pop(h.plugin_id, None)
        return {"success": True, "data": {"clean": True}}

    def _run_on_loop_y() -> None:
        loop_y = asyncio.new_event_loop()
        try:
            async def _invoke() -> None:
                host_st_other_loop.shutdown_sync(timeout=2.0)
                other_loop_returned.set()

            loop_y.run_until_complete(_invoke())
        finally:
            loop_y.close()

    with monkeypatch.context() as mp:
        mp.setattr(pool_sync, "unload_tenant", _fake_unload_other_loop)
        mp.setattr(host_st_other_loop.comm_manager, "shutdown", AsyncMock())
        t_y = threading.Thread(target=_run_on_loop_y, daemon=True)
        try:
            t_y.start()
            await asyncio.to_thread(t_y.join, 2.0)
            # Loop Y must have returned immediately without waiting for other_loop_release!
            assert not t_y.is_alive()
            assert other_loop_returned.is_set()
            await asyncio.wait_for(other_loop_entered.wait(), timeout=2.0)
            outer_task = host_st_other_loop._unreported_exit_unload_task
            assert outer_task is not None
            assert outer_task in pool_sync._background_tasks
            assert outer_task in pool_sync._host_teardown_tasks
            other_loop_release.set()
            await asyncio.wait_for(outer_task, timeout=2.0)
        finally:
            other_loop_release.set()
            if t_y.is_alive():
                await asyncio.to_thread(t_y.join, 2.0)
            outer_left = host_st_other_loop._unreported_exit_unload_task
            if outer_left is not None and not outer_left.done():
                await asyncio.wait_for(outer_left, timeout=2.0)
            pool_sync._tenants.pop("sync_otherloop_plug", None)
            host_st_other_loop.transport.close()
    assert unload_calls_sync == ["sync_xthread_plug", "sync_sameloop_plug", "sync_otherloop_plug"]

    # 5d. CodeRabbit follow-up (4877639702): When an outer host teardown task is still waiting
    #     inside comm_manager.shutdown(), pool.shutdown() must NOT cancel it or falsely report
    #     settled/evict the pool; once comm_manager.shutdown() finishes, retry succeeds cleanly.
    store.create_pool(pool_id="r14_settle_pool", max_plugins=4)
    pool_settle = mgr.get_or_create_pool("r14_settle_pool")
    pool_settle._owner_loop = asyncio.get_running_loop()
    comm_entered = asyncio.Event()
    comm_release = asyncio.Event()
    comm_cancelled = False
    comm_completed = False
    host_settle = SharedPluginHost(
        "settle_plug", "x:Y", cfg, pool_id="r14_settle_pool", pool_manager=mgr
    )
    host_settle._pool = pool_settle
    host_settle._loaded = True
    host_settle._stopped = False
    pool_settle._tenants["settle_plug"] = host_settle

    async def _fast_unload_settle(h: SharedPluginHost, timeout: float = 5.0) -> dict[str, Any]:
        pool_settle._tenants.pop(h.plugin_id, None)
        return {"success": True, "data": {"clean": True}}

    async def _slow_comm_shutdown(timeout: float = 5.0) -> None:
        nonlocal comm_cancelled, comm_completed
        comm_entered.set()
        try:
            await comm_release.wait()
            comm_completed = True
        except asyncio.CancelledError:
            comm_cancelled = True
            raise

    with monkeypatch.context() as mp:
        mp.setattr(pool_settle, "unload_tenant", _fast_unload_settle)
        mp.setattr(host_settle.comm_manager, "shutdown", _slow_comm_shutdown)
        teardown_task: asyncio.Task[Any] | None = None
        shutdown_pool_task: asyncio.Task[bool] | None = None
        try:
            host_settle.shutdown_sync(timeout=2.0)
            teardown_task = host_settle._unreported_exit_unload_task
            assert teardown_task is not None
            await asyncio.wait_for(comm_entered.wait(), timeout=2.0)
            # First pool shutdown times out while comm_manager.shutdown() is still running:
            # must NOT cancel comm_manager.shutdown(), must return False, and must NOT evict pool.
            # Bound the wait independently so a regression to unbounded waiting fails fast.
            shutdown_pool_task = asyncio.create_task(
                mgr.shutdown_pool("r14_settle_pool", timeout=0.2)
            )
            done_sd, _ = await asyncio.wait({shutdown_pool_task}, timeout=2.0)
            assert shutdown_pool_task in done_sd, "shutdown_pool must honor timeout instead of blocking indefinitely"
            settled_first = shutdown_pool_task.result()
            assert settled_first is False
            assert comm_cancelled is False
            assert comm_completed is False
            assert not teardown_task.done()
            assert mgr.get_pool("r14_settle_pool") is pool_settle
            assert pool_settle._retired is False
            # Release comm_manager.shutdown(); it completes cleanly and retry settles & evicts pool.
            comm_release.set()
            await asyncio.wait_for(teardown_task, timeout=2.0)
            assert comm_completed is True
            assert comm_cancelled is False
            settled_retry = await mgr.shutdown_pool("r14_settle_pool", timeout=2.0)
            assert settled_retry is True
            assert pool_settle._retired is True
            assert mgr.get_pool("r14_settle_pool") is None
        finally:
            comm_release.set()
            if shutdown_pool_task is not None and not shutdown_pool_task.done():
                await asyncio.wait_for(shutdown_pool_task, timeout=2.0)
            if teardown_task is not None and not teardown_task.done():
                await asyncio.wait_for(teardown_task, timeout=2.0)
            pool_settle._tenants.pop("settle_plug", None)
            host_settle.transport.close()

    # 6. Review 6286026444 (4877342997 + 4877342989 + 4877343008 + 4877343025):
    # 6a. Concurrent host.shutdown() callers join the same host-owned shutdown task;
    #     cancelling waiter 1 neither cancels UNLOAD_PLUGIN nor prematurely closes comm_manager.
    conc_started = asyncio.Event()
    conc_release = asyncio.Event()
    conc_unload_calls = 0
    conc_comm_shutdowns = 0
    host_conc = SharedPluginHost("conc_sd_plug", "x:Y", cfg, pool_id="r14_pool_b", pool_manager=mgr)
    host_conc._pool = pool_sync
    host_conc._loaded = True
    host_conc._stopped = False

    async def _fake_unload_conc(h: SharedPluginHost, timeout: float = 5.0) -> dict[str, Any]:
        nonlocal conc_unload_calls
        conc_unload_calls += 1
        conc_started.set()
        await conc_release.wait()
        assert h._draining_shutdown_rpc is True
        assert h.comm_manager.process_status() is True
        return {"success": True, "data": {"clean": True, "who": "shared"}}

    async def _fake_comm_shutdown_conc(timeout: float = 5.0) -> None:
        nonlocal conc_comm_shutdowns
        conc_comm_shutdowns += 1

    try:
        with monkeypatch.context() as mp:
            mp.setattr(pool_sync, "unload_tenant", _fake_unload_conc)
            mp.setattr(host_conc.comm_manager, "shutdown", _fake_comm_shutdown_conc)
            w1: asyncio.Task[Any] | None = None
            w2: asyncio.Task[Any] | None = None
            try:
                w1 = asyncio.create_task(host_conc._shutdown_with_result(timeout=2.0))
                await asyncio.wait_for(conc_started.wait(), timeout=2.0)
                w2 = asyncio.create_task(host_conc._shutdown_with_result(timeout=2.0))
                await asyncio.sleep(0)
                # Second concurrent shutdown must NOT have cleared draining or closed comm_manager.
                assert host_conc._draining_shutdown_rpc is True
                assert conc_comm_shutdowns == 0
                # Cancelling waiter 1 must NOT abort the shared unload task awaited by waiter 2.
                w1.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await w1
                assert host_conc._draining_shutdown_rpc is True
                assert conc_comm_shutdowns == 0
                conc_release.set()
                res2 = await asyncio.wait_for(w2, timeout=2.0)
                assert res2 == {"success": True, "data": {"clean": True, "who": "shared"}}
                assert conc_unload_calls == 1
                assert conc_comm_shutdowns == 1
                assert host_conc._draining_shutdown_rpc is False
                # Subsequent shutdown after completion is an idempotent no-op.
                assert await host_conc._shutdown_with_result(timeout=2.0) is None
                assert conc_unload_calls == 1
            finally:
                conc_release.set()
                for pending_t in (w1, w2, host_conc._shutdown_task):
                    if pending_t is not None and not pending_t.done():
                        try:
                            await asyncio.wait_for(pending_t, timeout=2.0)
                        except (asyncio.CancelledError, Exception):
                            pass
    finally:
        conc_release.set()
        host_conc.transport.close()

    # 6b. _abort_startup_after_failure enables RPC draining ONLY when unload_remote=True.
    abort_obs: dict[str, bool] = {}
    host_ab_rem = SharedPluginHost("ab_rem_plug", "x:Y", cfg, pool_id="r14_pool_b", pool_manager=mgr)
    host_ab_rem._pool = pool_sync
    host_ab_rem._loaded = False

    async def _fake_abort_unload(h: SharedPluginHost, timeout: float = 5.0) -> dict[str, Any]:
        abort_obs["draining"] = h._draining_shutdown_rpc
        abort_obs["process_status"] = bool(h.comm_manager.process_status())
        return {"success": True, "data": {"clean": True}}

    with monkeypatch.context() as mp:
        mp.setattr(pool_sync, "unload_tenant", _fake_abort_unload)
        mp.setattr(host_ab_rem.comm_manager, "shutdown", AsyncMock())
        await host_ab_rem._abort_startup_after_failure(timeout=2.0, unload_remote=True)
    assert abort_obs == {"draining": True, "process_status": True}
    assert host_ab_rem._draining_shutdown_rpc is False

    abort_local_obs: dict[str, bool] = {}
    host_ab_loc = SharedPluginHost("ab_loc_plug", "x:Y", cfg, pool_id="r14_pool_b", pool_manager=mgr)
    host_ab_loc._pool = pool_sync

    async def _fake_release_slot(h: SharedPluginHost, timeout: float = 2.0) -> None:
        abort_local_obs["draining"] = h._draining_shutdown_rpc

    with monkeypatch.context() as mp:
        mp.setattr(pool_sync, "release_reserved_slot", _fake_release_slot)
        mp.setattr(host_ab_loc.comm_manager, "shutdown", AsyncMock())
        await host_ab_loc._abort_startup_after_failure(timeout=2.0, unload_remote=False, release_slot=True)
    assert abort_local_obs == {"draining": False}

    # 6c. MultiPluginSystemAuditor.match_plugin_callable handles non-partial callables with
    #     .func/.args attrs and prioritizes plugin @functools.wraps wrappers over __wrapped__.
    import functools
    import importlib.util
    import time

    plug_callable_dir = tmp_path / "plug_callable_mod"
    plug_callable_dir.mkdir(parents=True, exist_ok=True)
    plug_callable_file = plug_callable_dir / "mod.py"
    plug_callable_file.write_text(
        "import functools\n"
        "import time\n"
        "\n"
        "class CallableWithFuncAttr:\n"
        "    def __init__(self):\n"
        "        self.func = time.sleep\n"
        "        self.args = (0,)\n"
        "    def __call__(self):\n"
        "        return 'plugin'\n"
        "\n"
        "@functools.wraps(time.sleep)\n"
        "def plugin_wrapping_stdlib(*args, **kwargs):\n"
        "    return None\n"
        "\n"
        "def plain_plugin_fn():\n"
        "    return 1\n"
        "\n"
        "def plugin_cls_fn(cls, *args, **kwargs):\n"
        "    return 'plugin_cls'\n"
        "\n"
        "class PartialSubclassOverride(functools.partial):\n"
        "    def __call__(self, *args, **kwargs):\n"
        "        return 'plugin_partial'\n"
        "\n"
        "class _PluginInstanceOnlyDesc:\n"
        "    def __get__(self, inst, owner=None):\n"
        "        if inst is None:\n"
        "            raise RuntimeError('instance only')\n"
        "        return lambda *a, **kw: 'plugin_desc'\n"
        "\n"
        "class PartialPluginDescCall(functools.partial):\n"
        "    __call__ = _PluginInstanceOnlyDesc()\n"
        "\n"
        "class _PluginStaticDescSub(staticmethod):\n"
        "    def __get__(self, inst, owner=None):\n"
        "        return lambda *a, **kw: 'plugin_static_desc'\n"
        "\n"
        "class PartialPluginStaticDescSub(functools.partial):\n"
        "    __call__ = _PluginStaticDescSub(len)\n"
        "\n"
        "class PartialPluginStaticBuiltin(functools.partial):\n"
        "    __call__ = staticmethod(plain_plugin_fn)\n",
        encoding="utf-8",
    )
    spec = importlib.util.spec_from_file_location("r14_plug_callable_mod", plug_callable_file)
    assert spec is not None and spec.loader is not None
    plug_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(plug_mod)

    class _HostInstanceOnlyDesc:
        def __get__(self, inst: Any, owner: Any = None) -> Any:
            if inst is None:
                raise RuntimeError("instance only")
            return lambda *a, **kw: inst.func(*inst.args, *a, **kw)

    class _HostPartialDescCall(functools.partial):
        __call__ = _HostInstanceOnlyDesc()

    class _HostThrowingCodePropDesc:
        @property
        def __code__(self) -> Any:
            raise RuntimeError("descriptor __code__ getter must not be invoked")

        def __get__(self, inst: Any, owner: Any = None) -> Any:
            return lambda *a, **kw: "ok"

    class _HostPartialThrowingCodeProp(functools.partial):
        __call__ = _HostThrowingCodePropDesc()

    class _HostThrowingFuncStaticSub(staticmethod):
        @property
        def __func__(self) -> Any:
            raise RuntimeError("staticmethod subclass __func__ getter must not be invoked")

    class _HostPartialThrowingStaticFunc(functools.partial):
        __call__ = _HostThrowingFuncStaticSub(len)

    class _HostPartialThrowingStaticPluginFunc(functools.partial):
        __call__ = _HostThrowingFuncStaticSub(plug_mod.plain_plugin_fn)

    class _HostNonDelegatingStaticSub(staticmethod):
        def __get__(self, inst: Any, owner: Any = None) -> Any:
            return lambda *a, **kw: "host_lib"

    class _HostPartialNonDelegatingStatic(functools.partial):
        __call__ = _HostNonDelegatingStaticSub(plug_mod.plain_plugin_fn)

    class _HostThrowingFuncClassSub(classmethod):
        @property
        def __func__(self) -> Any:
            raise RuntimeError("classmethod subclass __func__ getter must not be invoked")

    class _HostPartialClassSubPlugin(functools.partial):
        __call__ = _HostThrowingFuncClassSub(plug_mod.plugin_cls_fn)

    @functools.wraps(plug_mod.plain_plugin_fn)
    def _host_wrapping_plugin() -> Any:
        return plug_mod.plain_plugin_fn()

    def _wrap_host_layers(fn: Any, layers: int) -> Any:
        cur = fn
        for _ in range(layers):
            prev = cur

            @functools.wraps(prev)
            def _wrapped(*args: Any, _prev: Any = prev, **kwargs: Any) -> Any:
                return _prev(*args, **kwargs)

            cur = _wrapped
        return cur

    from plugin.core.system_audit import SystemAuditor

    aud_call = MultiPluginSystemAuditor()
    try:
        aud_call.register(
            "plug_call_owner",
            SystemAuditor(plugin_dir=plug_callable_dir, sender=MagicMock()),
        )
        assert aud_call.match_plugin_callable(plug_mod.CallableWithFuncAttr()) == "plug_call_owner"
        assert aud_call.match_plugin_callable(plug_mod.plugin_wrapping_stdlib) == "plug_call_owner"
        assert aud_call.match_plugin_callable(_host_wrapping_plugin) == "plug_call_owner"
        assert aud_call.match_plugin_callable(functools.partial(plug_mod.plain_plugin_fn)) == "plug_call_owner"
        ctx_empty = contextvars.Context()
        assert (
            aud_call.match_plugin_callable(functools.partial(ctx_empty.run, plug_mod.plain_plugin_fn))
            == "plug_call_owner"
        )
        # Review 6286830174 (4878018180): partial subclass overriding __call__ in plugin code.
        assert aud_call.match_plugin_callable(plug_mod.PartialSubclassOverride(time.sleep, 0)) == "plug_call_owner"
        # Review 6287269555 (4878377133) + 6287688158 (4878730847): instance-only __call__
        # descriptor and throwing __code__ property on raw descriptor must NOT raise on audit.
        assert aud_call.match_plugin_callable(_HostPartialDescCall(time.sleep, 0)) is None
        assert aud_call.match_plugin_callable(_HostPartialDescCall(plug_mod.plain_plugin_fn)) == "plug_call_owner"
        assert aud_call.match_plugin_callable(_HostPartialThrowingCodeProp(time.sleep, 0)) is None
        assert aud_call.match_plugin_callable(plug_mod.PartialPluginDescCall(time.sleep, 0)) == "plug_call_owner"
        # Review 6287977429 (4878969084): only exact built-in staticmethod/classmethod uses __func__
        # fast path; custom subclasses inspect __get__ (or C slot) without triggering overridden __func__.
        assert aud_call.match_plugin_callable(plug_mod.PartialPluginStaticDescSub(time.sleep, 0)) == "plug_call_owner"
        assert aud_call.match_plugin_callable(plug_mod.PartialPluginStaticBuiltin(time.sleep, 0)) == "plug_call_owner"
        assert aud_call.match_plugin_callable(_HostPartialThrowingStaticFunc(time.sleep, 0)) is None
        assert (
            aud_call.match_plugin_callable(_HostPartialThrowingStaticPluginFunc(time.sleep, 0))
            == "plug_call_owner"
        )
        # Review 6288684884 (4879564169 + Nitpick): only unoverridden staticmethod/classmethod
        # __get__ falls through to C-slot __func__; non-delegating host __get__ returning a host
        # callable must NOT falsely blame the wrapped plugin function, and classmethod sample is
        # actually invoked with cls to confirm execution matches attribution.
        non_deleg_call = _HostPartialNonDelegatingStatic(time.sleep, 0)
        assert non_deleg_call() == "host_lib"
        assert aud_call.match_plugin_callable(non_deleg_call) is None
        cls_sub_call = _HostPartialClassSubPlugin(time.sleep, 0)
        assert cls_sub_call() == "plugin_cls"
        assert aud_call.match_plugin_callable(cls_sub_call) == "plug_call_owner"
        # Review 6286830174 (4878018213): 8 layers of host @functools.wraps still check final target.
        assert aud_call.match_plugin_callable(_wrap_host_layers(plug_mod.plain_plugin_fn, 8)) == "plug_call_owner"
        assert aud_call.match_plugin_callable(_wrap_host_layers(plug_mod.plain_plugin_fn, 9)) is None
    finally:
        aud_call.close()

    # 7. Review 6286830174 (4878018123 + 4878018137 + 4878018152 + 4878018164):
    # 7a. Failed-startup rollback registers its full lifecycle (through comm_manager.shutdown)
    #     as a host teardown task so pool.shutdown() waits / stays retryable without cancelling it.
    store.create_pool(pool_id="r14_abort_settle_pool", max_plugins=4)
    pool_abort = mgr.get_or_create_pool("r14_abort_settle_pool")
    pool_abort._owner_loop = asyncio.get_running_loop()
    abort_comm_entered = asyncio.Event()
    abort_comm_release = asyncio.Event()
    abort_comm_cancelled = False
    abort_comm_done = False
    host_abort = SharedPluginHost(
        "abort_settle_plug", "x:Y", cfg, pool_id="r14_abort_settle_pool", pool_manager=mgr
    )
    host_abort._pool = pool_abort
    host_abort._loaded = False
    pool_abort._tenants["abort_settle_plug"] = host_abort

    async def _fast_abort_unload(h: SharedPluginHost, timeout: float = 5.0) -> dict[str, Any]:
        pool_abort._tenants.pop(h.plugin_id, None)
        return {"success": True, "data": {"clean": True}}

    async def _slow_abort_comm_shutdown(timeout: float = 5.0) -> None:
        nonlocal abort_comm_cancelled, abort_comm_done
        abort_comm_entered.set()
        try:
            await abort_comm_release.wait()
            abort_comm_done = True
        except asyncio.CancelledError:
            abort_comm_cancelled = True
            raise

    with monkeypatch.context() as mp:
        mp.setattr(pool_abort, "unload_tenant", _fast_abort_unload)
        mp.setattr(host_abort.comm_manager, "shutdown", _slow_abort_comm_shutdown)
        abort_caller: asyncio.Task[None] | None = None
        sd_abort_task: asyncio.Task[bool] | None = None
        try:
            abort_caller = asyncio.create_task(
                host_abort._abort_startup_after_failure(timeout=2.0, unload_remote=True)
            )
            await asyncio.wait_for(abort_comm_entered.wait(), timeout=2.0)
            sd_abort_task = asyncio.create_task(
                mgr.shutdown_pool("r14_abort_settle_pool", timeout=0.2)
            )
            done_ab, _ = await asyncio.wait({sd_abort_task}, timeout=2.0)
            assert sd_abort_task in done_ab
            assert sd_abort_task.result() is False
            assert abort_comm_cancelled is False
            assert abort_comm_done is False
            assert mgr.get_pool("r14_abort_settle_pool") is pool_abort
            assert pool_abort._retired is False
            abort_comm_release.set()
            await asyncio.wait_for(abort_caller, timeout=2.0)
            assert abort_comm_done is True
            assert abort_comm_cancelled is False
            assert await mgr.shutdown_pool("r14_abort_settle_pool", timeout=2.0) is True
            assert pool_abort._retired is True
            assert mgr.get_pool("r14_abort_settle_pool") is None
        finally:
            abort_comm_release.set()
            for pending_t in (sd_abort_task, abort_caller, host_abort._shutdown_task):
                if pending_t is not None and not pending_t.done():
                    try:
                        await asyncio.wait_for(pending_t, timeout=2.0)
                    except Exception:
                        pass
            pool_abort._tenants.pop("abort_settle_plug", None)
            host_abort.transport.close()

    # 7b. Host-table write-lock timeout during shutdown still closes transport and allows
    #     instance-checked retry without re-unloading remote tenant or re-closing comm.
    import contextlib
    from plugin.core.state import state as _plugin_state

    host_retry = SharedPluginHost(
        "host_table_retry_plug", "x:Y", cfg, pool_id="r14_pool_b", pool_manager=mgr
    )
    host_retry._pool = pool_sync
    host_retry._loaded = True
    host_retry._stopped = False
    retry_unload_calls = 0
    retry_comm_calls = 0
    retry_transport_closes = 0
    orig_retry_close = host_retry.transport.close

    def _counting_close() -> None:
        nonlocal retry_transport_closes
        retry_transport_closes += 1
        orig_retry_close()

    async def _counting_unload(h: SharedPluginHost, timeout: float = 5.0) -> dict[str, Any]:
        nonlocal retry_unload_calls
        retry_unload_calls += 1
        return {"success": True, "data": {"clean": True}}

    async def _counting_comm(timeout: float = 5.0) -> None:
        nonlocal retry_comm_calls
        retry_comm_calls += 1

    fail_lock_once = True
    orig_write_lock = _plugin_state.acquire_plugin_hosts_write_lock

    @contextlib.contextmanager
    def _flaky_write_lock(*args: Any, **kwargs: Any):
        nonlocal fail_lock_once
        if fail_lock_once:
            fail_lock_once = False
            raise TimeoutError("simulated plugin_hosts write lock timeout")
        with orig_write_lock(*args, **kwargs):
            yield

    with _plugin_state.acquire_plugin_hosts_write_lock():
        _plugin_state.plugin_hosts["host_table_retry_plug"] = host_retry
    try:
        with monkeypatch.context() as mp:
            mp.setattr(pool_sync, "unload_tenant", _counting_unload)
            mp.setattr(host_retry.comm_manager, "shutdown", _counting_comm)
            mp.setattr(host_retry.transport, "close", _counting_close)
            mp.setattr(_plugin_state, "acquire_plugin_hosts_write_lock", _flaky_write_lock)
            with pytest.raises(TimeoutError, match="write lock timeout"):
                await host_retry.shutdown(timeout=2.0)
            assert retry_unload_calls == 1
            assert retry_comm_calls == 1
            assert retry_transport_closes == 1
            assert host_retry._local_resources_cleaned is True
            assert host_retry._host_table_cleaned is False
            assert host_retry._shutdown_completed is False
            assert _plugin_state.plugin_hosts.get("host_table_retry_plug") is host_retry
            # Retry on same instance removes only this host without re-unloading remote tenant.
            await host_retry.shutdown(timeout=2.0)
            assert retry_unload_calls == 1
            assert retry_comm_calls == 1
            assert retry_transport_closes == 1
            assert host_retry._host_table_cleaned is True
            assert host_retry._shutdown_completed is True
            assert "host_table_retry_plug" not in _plugin_state.plugin_hosts
            # Subsequent shutdown is a complete no-op.
            await host_retry.shutdown(timeout=2.0)
            assert retry_unload_calls == 1
    finally:
        with _plugin_state.acquire_plugin_hosts_write_lock():
            if _plugin_state.plugin_hosts.get("host_table_retry_plug") is host_retry:
                _plugin_state.plugin_hosts.pop("host_table_retry_plug", None)
        orig_retry_close()

    # 7c. Cross-thread/cross-loop concurrent host._shutdown_with_result() atomically claims
    #     shutdown BEFORE publishing _shutdown_task so a second loop racing in the pre-publish
    #     window (after _loaded=False, before _shutdown_task is set) cannot close comm prematurely.
    pre_publish_reached = threading.Event()
    pre_publish_release = threading.Event()
    second_contending = threading.Event()
    xloop_release = threading.Event()
    xloop_unload_calls = 0
    xloop_comm_calls = 0
    xloop_lock = threading.Lock()
    host_xconc = SharedPluginHost(
        "xloop_conc_sd_plug", "x:Y", cfg, pool_id="r14_pool_b", pool_manager=mgr
    )
    host_xconc._pool = pool_sync
    host_xconc._loaded = True
    host_xconc._stopped = False

    class _SpyStateLock:
        def __init__(self) -> None:
            self._inner = threading.Lock()
            self._enter_count = 0
            self._count_lock = threading.Lock()

        def __enter__(self) -> "_SpyStateLock":
            with self._count_lock:
                self._enter_count += 1
                attempt = self._enter_count
            if attempt == 2:
                # Signal right before blocking on the inner lock so the test proves thread 2
                # attempted to claim _state_lock while thread 1 still holds the pre-publish window.
                second_contending.set()
            self._inner.acquire()
            return self

        def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
            self._inner.release()

    host_xconc._state_lock = _SpyStateLock()  # type: ignore[assignment]

    async def _xloop_unload(h: SharedPluginHost, timeout: float = 5.0) -> dict[str, Any]:
        nonlocal xloop_unload_calls
        with xloop_lock:
            xloop_unload_calls += 1
        await asyncio.to_thread(xloop_release.wait, 2.0)
        assert h._draining_shutdown_rpc is True
        assert xloop_comm_calls == 0
        return {"success": True, "data": {"clean": True, "who": "xloop"}}

    async def _xloop_comm(timeout: float = 5.0) -> None:
        nonlocal xloop_comm_calls
        with xloop_lock:
            xloop_comm_calls += 1

    loop_other_sd = asyncio.new_event_loop()
    loop_second_sd = asyncio.new_event_loop()
    other_sd_result: dict[str, Any] = {}
    second_sd_result: dict[str, Any] = {}
    orig_create_task_other = loop_other_sd.create_task
    paused_once = False

    def _pausing_create_task(coro: Any, *args: Any, **kwargs: Any) -> asyncio.Task[Any]:
        nonlocal paused_once
        qualname = str(getattr(coro, "__qualname__", "") or "")
        if not paused_once and "_run_shutdown_body" in qualname:
            paused_once = True
            # At this exact point _loaded has already been cleared to False, while
            # _shutdown_task has NOT been published yet. Hold until thread 2 attempts
            # to acquire _state_lock in _shutdown_with_result().
            assert host_xconc._loaded is False
            assert host_xconc._shutdown_task is None
            pre_publish_reached.set()
            pre_publish_release.wait(2.0)
        return orig_create_task_other(coro, *args, **kwargs)

    loop_other_sd.create_task = _pausing_create_task  # type: ignore[method-assign]

    def _run_other_loop_shutdown() -> None:
        try:
            async def _go() -> Any:
                return await host_xconc._shutdown_with_result(timeout=2.0)

            other_sd_result["value"] = loop_other_sd.run_until_complete(_go())
        except BaseException as exc:
            other_sd_result["error"] = exc

    def _run_second_loop_shutdown() -> None:
        try:
            async def _go2() -> Any:
                return await host_xconc._shutdown_with_result(timeout=2.0)

            second_sd_result["value"] = loop_second_sd.run_until_complete(_go2())
        except BaseException as exc:
            second_sd_result["error"] = exc

    try:
        with monkeypatch.context() as mp:
            mp.setattr(pool_sync, "unload_tenant", _xloop_unload)
            mp.setattr(host_xconc.comm_manager, "shutdown", _xloop_comm)
            t_other_sd = threading.Thread(target=_run_other_loop_shutdown, daemon=True)
            t_second_sd = threading.Thread(target=_run_second_loop_shutdown, daemon=True)
            try:
                t_other_sd.start()
                assert await asyncio.to_thread(pre_publish_reached.wait, 2.0)
                t_second_sd.start()
                # Wait deterministically until thread 2 actually contends on _state_lock
                # while thread 1 still holds the pre-publish window.
                assert await asyncio.to_thread(second_contending.wait, 2.0)
                assert xloop_comm_calls == 0
                assert host_xconc._draining_shutdown_rpc is True
                pre_publish_release.set()
                await asyncio.sleep(0.05)
                assert xloop_comm_calls == 0
                xloop_release.set()
                await asyncio.to_thread(t_other_sd.join, 2.0)
                await asyncio.to_thread(t_second_sd.join, 2.0)
                assert "error" not in other_sd_result
                assert "error" not in second_sd_result
                assert other_sd_result["value"] == {"success": True, "data": {"clean": True, "who": "xloop"}}
                assert second_sd_result["value"] == other_sd_result["value"]
                assert xloop_unload_calls == 1
                assert xloop_comm_calls == 1
            finally:
                pre_publish_release.set()
                xloop_release.set()
                if t_other_sd.is_alive():
                    await asyncio.to_thread(t_other_sd.join, 2.0)
                if t_second_sd.is_alive():
                    await asyncio.to_thread(t_second_sd.join, 2.0)
    finally:
        pre_publish_release.set()
        xloop_release.set()
        loop_other_sd.close()
        loop_second_sd.close()
        host_xconc.transport.close()

    # 7d. Cross-loop foreign teardown tasks observed safely under debug mode without direct
    #     asyncio.wait() across loops: timeout detaches callback without cancelling foreign task;
    #     retry wakes strictly via the completion bridge well before the pool's grace timeout.
    store.create_pool(pool_id="r14_foreign_td_pool", max_plugins=4)
    pool_foreign = mgr.get_or_create_pool("r14_foreign_td_pool")
    main_loop = asyncio.get_running_loop()
    pool_foreign._owner_loop = main_loop
    prev_debug = main_loop.get_debug()
    main_loop.set_debug(True)
    foreign_loop = asyncio.new_event_loop()
    foreign_loop.set_debug(True)
    foreign_ready = threading.Event()
    foreign_release = threading.Event()
    foreign_cancelled = False
    foreign_done = False
    foreign_task_box: dict[str, asyncio.Task[Any]] = {}

    def _run_foreign_loop() -> None:
        asyncio.set_event_loop(foreign_loop)
        foreign_loop.run_forever()

    async def _flush_foreign_loop() -> int:
        async def _count_cbs() -> int:
            ft_cur = foreign_task_box.get("task")
            return len(getattr(ft_cur, "_callbacks", ()) or ()) if ft_cur is not None else 0

        cf = asyncio.run_coroutine_threadsafe(_count_cbs(), foreign_loop)
        return int(await asyncio.to_thread(cf.result, 2.0))

    t_floop = threading.Thread(target=_run_foreign_loop, daemon=True)
    t_floop.start()
    sd_foreign_task: asyncio.Task[bool] | None = None
    sd_foreign_retry: asyncio.Task[bool] | None = None
    try:
        async def _spawn_foreign_teardown() -> None:
            async def _slow_foreign_td() -> None:
                nonlocal foreign_cancelled, foreign_done
                foreign_ready.set()
                try:
                    await asyncio.to_thread(foreign_release.wait)
                    foreign_done = True
                except asyncio.CancelledError:
                    foreign_cancelled = True
                    raise

            ft = asyncio.create_task(_slow_foreign_td(), name="shared-host-shutdown:foreign_plug")
            foreign_task_box["task"] = ft
            pool_foreign._register_host_teardown_task(ft)

        cf_spawn = asyncio.run_coroutine_threadsafe(_spawn_foreign_teardown(), foreign_loop)
        await asyncio.to_thread(cf_spawn.result, 2.0)
        assert await asyncio.to_thread(foreign_ready.wait, 2.0)
        baseline_cbs = await _flush_foreign_loop()

        # Slow foreign teardown exceeds 0.2s budget: returns False promptly without cancelling
        # AND detaches its done callback from the foreign task (no callback leak on retries).
        sd_foreign_task = asyncio.create_task(
            mgr.shutdown_pool("r14_foreign_td_pool", timeout=0.2)
        )
        done_f1, _ = await asyncio.wait({sd_foreign_task}, timeout=2.0)
        assert sd_foreign_task in done_f1
        assert sd_foreign_task.result() is False
        assert foreign_cancelled is False
        assert foreign_done is False
        assert mgr.get_pool("r14_foreign_td_pool") is pool_foreign
        assert pool_foreign._retired is False
        assert await _flush_foreign_loop() == baseline_cbs

        # Install observer on retry with a 1.5s grace, verify callback is registered on foreign_loop,
        # THEN release foreign_release and assert shutdown wakes well before the 1.5s grace!
        observe_invoked = asyncio.Event()
        orig_observe_fn = pool_foreign._observe_foreign_task_done

        def _spy_observe(
            task: asyncio.Task[Any],
            target_loop: asyncio.AbstractEventLoop,
        ) -> tuple[asyncio.Future[None], Any]:
            res = orig_observe_fn(task, target_loop)
            observe_invoked.set()
            return res

        with monkeypatch.context() as mp_obs:
            mp_obs.setattr(pool_foreign, "_observe_foreign_task_done", _spy_observe)
            sd_foreign_retry = asyncio.create_task(
                mgr.shutdown_pool("r14_foreign_td_pool", timeout=1.5)
            )
            await asyncio.wait_for(observe_invoked.wait(), timeout=1.0)
            # Flush foreign_loop to prove _hook_on_task_loop() installed _signal_done.
            assert await _flush_foreign_loop() == baseline_cbs + 1
            t_wakeup_start = time.monotonic()
            foreign_release.set()
            done_f2, _ = await asyncio.wait({sd_foreign_retry}, timeout=0.8)
            wakeup_elapsed = time.monotonic() - t_wakeup_start
        assert sd_foreign_retry in done_f2, "foreign completion bridge failed to wake shutdown_pool before grace expired"
        assert wakeup_elapsed < 0.8
        assert sd_foreign_retry.result() is True
        assert foreign_done is True
        assert foreign_cancelled is False
        assert pool_foreign._retired is True
        assert mgr.get_pool("r14_foreign_td_pool") is None
    finally:
        foreign_release.set()
        for pending_sd in (sd_foreign_task, sd_foreign_retry):
            if pending_sd is not None and not pending_sd.done():
                try:
                    await asyncio.wait_for(pending_sd, timeout=2.0)
                except Exception:
                    pass
        ft_left = foreign_task_box.get("task")
        if ft_left is not None and not ft_left.done():
            async def _drain_ft() -> None:
                await asyncio.wait_for(ft_left, timeout=2.0)

            try:
                cf_drain = asyncio.run_coroutine_threadsafe(_drain_ft(), foreign_loop)
                await asyncio.to_thread(cf_drain.result, 2.0)
            except Exception:
                pass
        foreign_loop.call_soon_threadsafe(foreign_loop.stop)
        await asyncio.to_thread(t_floop.join, 2.0)
        foreign_loop.close()
        main_loop.set_debug(prev_debug)

    # 7e. Review 6287269555 (4878377031): shutdown_sync() local fallback marks transport closed
    #     WITHOUT marking comm_manager cleaned; subsequent async shutdown() still runs
    #     comm_manager.shutdown() and host-table cleanup without repeating remote unload.
    host_fb = SharedPluginHost("sync_fb_comm_plug", "x:Y", cfg, pool_id="r14_pool_b", pool_manager=mgr)
    host_fb._pool = pool_sync
    host_fb._loaded = False
    fb_unload_calls = 0
    fb_comm_calls = 0
    fb_transport_closes = 0
    orig_fb_close = host_fb.transport.close

    def _fb_close() -> None:
        nonlocal fb_transport_closes
        fb_transport_closes += 1
        orig_fb_close()

    async def _fb_unload(h: SharedPluginHost, timeout: float = 5.0) -> dict[str, Any]:
        nonlocal fb_unload_calls
        fb_unload_calls += 1
        return {"success": True, "data": {"clean": True}}

    async def _fb_comm(timeout: float = 5.0) -> None:
        nonlocal fb_comm_calls
        fb_comm_calls += 1

    with _plugin_state.acquire_plugin_hosts_write_lock():
        _plugin_state.plugin_hosts["sync_fb_comm_plug"] = host_fb
    try:
        with monkeypatch.context() as mp:
            mp.setattr(pool_sync, "unload_tenant", _fb_unload)
            mp.setattr(host_fb.comm_manager, "shutdown", _fb_comm)
            mp.setattr(host_fb.transport, "close", _fb_close)
            host_fb.shutdown_sync(timeout=2.0)
            assert fb_transport_closes == 1
            assert fb_comm_calls == 0
            assert host_fb._transport_closed is True
            assert host_fb._comm_cleaned is False
            assert host_fb._shutdown_completed is False
            # Subsequent async shutdown() must execute comm_manager.shutdown() + host-table pop,
            # without repeating remote unload or transport.close().
            await host_fb.shutdown(timeout=2.0)
            assert fb_unload_calls == 0
            assert fb_comm_calls == 1
            assert fb_transport_closes == 1
            assert host_fb._comm_cleaned is True
            assert host_fb._host_table_cleaned is True
            assert host_fb._shutdown_completed is True
            assert "sync_fb_comm_plug" not in _plugin_state.plugin_hosts
    finally:
        with _plugin_state.acquire_plugin_hosts_write_lock():
            if _plugin_state.plugin_hosts.get("sync_fb_comm_plug") is host_fb:
                _plugin_state.plugin_hosts.pop("sync_fb_comm_plug", None)
        orig_fb_close()

    # 7f. Review 6287269555 (4878377061): policy-deleted admission rejection must NOT retire or
    #     evict the old pool while a registered host teardown task (e.g. startup-abort comm
    #     cleanup) is still pending on that pool.
    from plugin.core.shared_host import PoolUnavailableError

    store.create_pool(pool_id="r14_policy_del_pool", max_plugins=4)
    pool_pdel = mgr.get_or_create_pool("r14_policy_del_pool")
    pool_pdel._owner_loop = asyncio.get_running_loop()
    pdel_release = asyncio.Event()
    pdel_td_task = asyncio.create_task(pdel_release.wait(), name="shared-startup-abort:plug_a")
    pool_pdel._register_host_teardown_task(pdel_td_task)
    store.delete_pool("r14_policy_del_pool")
    host_b_del = SharedPluginHost(
        "plug_b_stale_plan", "x:Y", cfg, pool_id="r14_policy_del_pool", pool_manager=mgr
    )
    try:
        with pytest.raises(PoolUnavailableError) as exc_pdel:
            await pool_pdel.load_tenant(host_b_del, {"plugin_id": "plug_b_stale_plan"}, timeout=2.0)
        assert exc_pdel.value.unavailable_reason == "pool_policy_deleted"
        # Pool must remain registered & unretired while plug_a's teardown task is still pending.
        assert pool_pdel._retired is False
        assert mgr.get_pool("r14_policy_del_pool") is pool_pdel
        pdel_release.set()
        await asyncio.wait_for(pdel_td_task, timeout=2.0)
        assert await mgr.shutdown_pool("r14_policy_del_pool", timeout=2.0) is True
        assert pool_pdel._retired is True
        assert mgr.get_pool("r14_policy_del_pool") is None
    finally:
        pdel_release.set()
        if not pdel_td_task.done():
            await asyncio.wait_for(pdel_td_task, timeout=2.0)
        host_b_del.transport.close()

    # 7g. Review 6287269555 (4878377085): Once pool.shutdown(retire=True) begins waiting on
    #     pending teardown tasks (after releasing pool._get_lock()), incoming admissions must
    #     be rejected as pool_retired and never spawn a new worker process.
    store.create_pool(pool_id="r14_retire_race_pool", max_plugins=4)
    pool_rr = mgr.get_or_create_pool("r14_retire_race_pool")
    pool_rr._owner_loop = asyncio.get_running_loop()
    rr_release = asyncio.Event()
    rr_td_task = asyncio.create_task(rr_release.wait(), name="shared-host-shutdown:plug_old")
    pool_rr._register_host_teardown_task(rr_td_task)
    worker_start_calls = 0

    async def _forbid_worker_start(*args: Any, **kwargs: Any) -> None:
        nonlocal worker_start_calls
        worker_start_calls += 1
        raise AssertionError("worker must never be started while pool is shutting down/retiring")

    host_rr_in = SharedPluginHost(
        "plug_rr_incoming", "x:Y", cfg, pool_id="r14_retire_race_pool", pool_manager=mgr
    )
    sd_rr_task: asyncio.Task[bool] | None = None
    try:
        with monkeypatch.context() as mp:
            mp.setattr(pool_rr, "_ensure_worker_started_locked", _forbid_worker_start)
            sd_rr_task = asyncio.create_task(mgr.shutdown_pool("r14_retire_race_pool", timeout=1.0))
            # Let shutdown_pool acquire & release pool._get_lock() and enter the bg wait window.
            await asyncio.sleep(0.05)
            assert pool_rr._retiring is True
            assert pool_rr._shutdown_in_progress >= 1
            with pytest.raises(PoolUnavailableError) as exc_rr:
                await pool_rr.load_tenant(host_rr_in, {"plugin_id": "plug_rr_incoming"}, timeout=2.0)
            assert exc_rr.value.unavailable_reason == "pool_retired"
            assert worker_start_calls == 0
            rr_release.set()
            assert await asyncio.wait_for(sd_rr_task, timeout=2.0) is True
            assert pool_rr._retired is True
            assert mgr.get_pool("r14_retire_race_pool") is None
            assert worker_start_calls == 0
    finally:
        rr_release.set()
        if sd_rr_task is not None and not sd_rr_task.done():
            try:
                await asyncio.wait_for(sd_rr_task, timeout=2.0)
            except Exception:
                pass
        if not rr_td_task.done():
            await asyncio.wait_for(rr_td_task, timeout=2.0)
        host_rr_in.transport.close()

    # 8. Review 6287688158 (4878730784 + 4878730811 + 4878730830):
    # 8a. If comm_manager.shutdown() raises on first shutdown, _comm_cleaned stays False so
    #     retrying host.shutdown() re-executes comm_manager.shutdown() without repeating unload.
    host_cf = SharedPluginHost("comm_fail_retry_plug", "x:Y", cfg, pool_id="r14_pool_b", pool_manager=mgr)
    host_cf._pool = pool_sync
    host_cf._loaded = True
    host_cf._stopped = False
    cf_unload_calls = 0
    cf_comm_calls = 0

    async def _cf_unload(h: SharedPluginHost, timeout: float = 5.0) -> dict[str, Any]:
        nonlocal cf_unload_calls
        cf_unload_calls += 1
        return {"success": True, "data": {"clean": True}}

    async def _cf_flaky_comm(timeout: float = 5.0) -> None:
        nonlocal cf_comm_calls
        cf_comm_calls += 1
        if cf_comm_calls == 1:
            raise TimeoutError("simulated cross-loop comm_manager.shutdown timeout")

    try:
        with monkeypatch.context() as mp:
            mp.setattr(pool_sync, "unload_tenant", _cf_unload)
            mp.setattr(host_cf.comm_manager, "shutdown", _cf_flaky_comm)
            with pytest.raises(TimeoutError, match="comm_manager.shutdown timeout"):
                await host_cf.shutdown(timeout=2.0)
            assert cf_unload_calls == 1
            assert cf_comm_calls == 1
            assert host_cf._comm_cleaned is False
            assert host_cf._transport_closed is True
            assert host_cf._local_resources_cleaned is False
            assert host_cf._shutdown_completed is False
            await host_cf.shutdown(timeout=2.0)
            assert cf_unload_calls == 1
            assert cf_comm_calls == 2
            assert host_cf._comm_cleaned is True
            assert host_cf._local_resources_cleaned is True
            assert host_cf._shutdown_completed is True
    finally:
        host_cf.transport.close()

    # 8b. Retiring pool still returns replannable assignment_override_cleared when a host planned
    #     with user_override_shared had its explicit override revoked before admission.
    store.create_pool(pool_id="r14_replan_retire_pool", max_plugins=4)
    pool_replan = mgr.get_or_create_pool("r14_replan_retire_pool")
    pool_replan._owner_loop = asyncio.get_running_loop()
    pool_replan._retiring = True
    host_replan = SharedPluginHost(
        "plug_override_cleared",
        "x:Y",
        cfg,
        pool_id="r14_replan_retire_pool",
        pool_manager=mgr,
        planned_reason_code="user_override_shared",
    )
    try:
        with pytest.raises(PoolUnavailableError) as exc_rep:
            await pool_replan.load_tenant(host_replan, {"plugin_id": "plug_override_cleared"}, timeout=2.0)
        assert exc_rep.value.unavailable_reason == "assignment_override_cleared"
    finally:
        host_replan.transport.close()
        await mgr.shutdown_pool("r14_replan_retire_pool", timeout=1.0)

    # 8c. Late host teardown task registered while _shutdown_on_owner_loop() is waiting on an
    #     earlier teardown task is still observed before settling/retiring the pool.
    store.create_pool(pool_id="r14_late_td_pool", max_plugins=4)
    pool_late = mgr.get_or_create_pool("r14_late_td_pool")
    pool_late._owner_loop = asyncio.get_running_loop()
    td1_release = asyncio.Event()
    td2_release = asyncio.Event()
    td2_task_holder: dict[str, asyncio.Task[Any]] = {}

    async def _td1_body() -> None:
        await td1_release.wait()
        # Register a second teardown task just before td1 finishes (simulating a late rollback).
        td2 = asyncio.create_task(td2_release.wait(), name="shared-startup-abort:late_plug")
        td2_task_holder["task"] = td2
        pool_late._register_host_teardown_task(td2)

    td1 = asyncio.create_task(_td1_body(), name="shared-host-shutdown:first_plug")
    pool_late._register_host_teardown_task(td1)
    sd_late_1: asyncio.Task[bool] | None = None
    try:
        sd_late_1 = asyncio.create_task(mgr.shutdown_pool("r14_late_td_pool", timeout=0.25))
        await asyncio.sleep(0.03)
        td1_release.set()
        done_l1, _ = await asyncio.wait({sd_late_1}, timeout=2.0)
        assert sd_late_1 in done_l1
        assert sd_late_1.result() is False
        assert "task" in td2_task_holder and not td2_task_holder["task"].done()
        assert pool_late._retired is False
        assert mgr.get_pool("r14_late_td_pool") is pool_late
        td2_release.set()
        await asyncio.wait_for(td2_task_holder["task"], timeout=2.0)
        assert await mgr.shutdown_pool("r14_late_td_pool", timeout=1.0) is True
        assert pool_late._retired is True
        assert mgr.get_pool("r14_late_td_pool") is None
    finally:
        td1_release.set()
        td2_release.set()
        if sd_late_1 is not None and not sd_late_1.done():
            try:
                await asyncio.wait_for(sd_late_1, timeout=2.0)
            except Exception:
                pass
        for t_left in (td1, td2_task_holder.get("task")):
            if t_left is not None and not t_left.done():
                await asyncio.wait_for(t_left, timeout=2.0)

    # 8c (ii) Review 6287977429 Nitpick: event-controlled counterpart where late td2 is registered
    # after first shutdown_pool() enters its wait window and released within the SAME budget,
    # proving the first shutdown_pool() loops to observe td2 and returns True + evicts the pool.
    store.create_pool(pool_id="r14_late_td_same_budget_pool", max_plugins=4)
    pool_late_sb = mgr.get_or_create_pool("r14_late_td_same_budget_pool")
    pool_late_sb._owner_loop = asyncio.get_running_loop()
    sb_td1_release = asyncio.Event()
    sb_td2_registered = asyncio.Event()
    sb_td2_release = asyncio.Event()
    sb_td2_holder: dict[str, asyncio.Task[Any]] = {}

    async def _sb_td1_body() -> None:
        await sb_td1_release.wait()
        td2_sb = asyncio.create_task(sb_td2_release.wait(), name="shared-startup-abort:late_sb_plug")
        sb_td2_holder["task"] = td2_sb
        pool_late_sb._register_host_teardown_task(td2_sb)
        sb_td2_registered.set()

    sb_td1 = asyncio.create_task(_sb_td1_body(), name="shared-host-shutdown:first_sb_plug")
    pool_late_sb._register_host_teardown_task(sb_td1)
    sd_same_budget: asyncio.Task[bool] | None = None
    try:
        sd_same_budget = asyncio.create_task(
            mgr.shutdown_pool("r14_late_td_same_budget_pool", timeout=1.5)
        )
        await asyncio.sleep(0.03)
        sb_td1_release.set()
        await asyncio.wait_for(sb_td2_registered.wait(), timeout=2.0)
        # While td2 is still pending, first shutdown_pool() must NOT have settled yet.
        await asyncio.sleep(0.03)
        assert not sd_same_budget.done()
        sb_td2_release.set()
        assert await asyncio.wait_for(sd_same_budget, timeout=2.0) is True
        assert sb_td2_holder["task"].done()
        assert pool_late_sb._retired is True
        assert mgr.get_pool("r14_late_td_same_budget_pool") is None
    finally:
        sb_td1_release.set()
        sb_td2_release.set()
        if sd_same_budget is not None and not sd_same_budget.done():
            try:
                await asyncio.wait_for(sd_same_budget, timeout=2.0)
            except Exception:
                pass
        for t_left in (sb_td1, sb_td2_holder.get("task")):
            if t_left is not None and not t_left.done():
                await asyncio.wait_for(t_left, timeout=2.0)

    # 9. Review 6287977429 (4878969035 + 4878969054 + 4878969069):
    # 9a. HostTransport.close() closes sockets/ctx even if owner.call_soon_threadsafe() raises
    #     RuntimeError, and separates send-rejection (_closed) from physical cleanup
    #     (_resources_closed) so a failed close is retried rather than becoming a no-op.
    from plugin.core.zmq_transport import HostTransport

    tr_race = HostTransport()
    try:
        class _StoppedAfterCheckLoop:
            def is_running(self) -> bool:
                return True

            def call_soon_threadsafe(self, _cb: Any, *_a: Any) -> None:
                raise RuntimeError("Event loop is closed")

        tr_race._downlink_owner_loop = _StoppedAfterCheckLoop()  # type: ignore[assignment]
        tr_race.close()
        assert tr_race._closed is True
        assert tr_race._resources_closed is True
        assert tr_race._dl_sock.closed is True
        assert tr_race._ul_sock.closed is True
        assert tr_race._msg_sock.closed is True
        assert tr_race._img_sock.closed is True
        assert tr_race._ctx.closed is True
    finally:
        tr_race.close()

    store.create_pool(pool_id="r14_tr_retry_pool", max_plugins=4)
    pool_tr_retry = mgr.get_or_create_pool("r14_tr_retry_pool")
    pool_tr_retry._owner_loop = asyncio.get_running_loop()
    host_tr_retry = SharedPluginHost(
        "tr_retry_plug", "x:Y", cfg, pool_id="r14_tr_retry_pool", pool_manager=mgr
    )
    host_tr_retry._pool = pool_tr_retry
    host_tr_retry._loaded = False
    orig_dl_close = host_tr_retry.transport._dl_sock.close
    dl_close_attempts = 0

    def _flaky_dl_close(linger: int | None = None) -> None:
        nonlocal dl_close_attempts
        dl_close_attempts += 1
        if dl_close_attempts == 1:
            raise RuntimeError("simulated transient socket close failure")
        orig_dl_close(linger=linger)

    with _plugin_state.acquire_plugin_hosts_write_lock():
        _plugin_state.plugin_hosts["tr_retry_plug"] = host_tr_retry
    try:
        with monkeypatch.context() as mp:
            mp.setattr(host_tr_retry.transport._dl_sock, "close", _flaky_dl_close)
            with pytest.raises(RuntimeError, match="Failed to close transport resources"):
                await host_tr_retry.shutdown(timeout=2.0)
            assert dl_close_attempts == 1
            assert host_tr_retry.transport._closed is True
            assert host_tr_retry.transport._resources_closed is False
            assert host_tr_retry._transport_closed is False
            assert host_tr_retry._shutdown_completed is False
            assert _plugin_state.plugin_hosts.get("tr_retry_plug") is host_tr_retry
            # Retry must NOT no-op on _closed==True; it closes remaining sockets and finishes cleanup.
            await host_tr_retry.shutdown(timeout=2.0)
            assert dl_close_attempts == 2
            assert host_tr_retry.transport._resources_closed is True
            assert host_tr_retry._transport_closed is True
            assert host_tr_retry._shutdown_completed is True
            assert "tr_retry_plug" not in _plugin_state.plugin_hosts
    finally:
        with _plugin_state.acquire_plugin_hosts_write_lock():
            if _plugin_state.plugin_hosts.get("tr_retry_plug") is host_tr_retry:
                _plugin_state.plugin_hosts.pop("tr_retry_plug", None)
        host_tr_retry.transport.close()
        await mgr.shutdown_pool("r14_tr_retry_pool", timeout=1.0)

    # 9b. No lock-order inversion in pool_member_counts() (releases mgr._lock before acquiring
    #     pool._tenants_lock) and non-blocking _abort_admission() when admission worker is slow.
    store.create_pool(pool_id="r14_lock_order_pool", max_plugins=4)
    pool_lo = mgr.get_or_create_pool("r14_lock_order_pool")
    pool_lo._owner_loop = asyncio.get_running_loop()
    orig_member_count = pool_lo.member_count
    mgr_lock_free_during_member_count = False

    def _spy_member_count() -> int:
        nonlocal mgr_lock_free_during_member_count
        # Probe from a second thread because mgr._lock is an RLock (same thread could re-enter).
        probe_res: list[bool] = []

        def _probe() -> None:
            acquired = mgr._lock.acquire(blocking=False)
            if acquired:
                mgr._lock.release()
            probe_res.append(acquired)

        t = threading.Thread(target=_probe)
        t.start()
        t.join(timeout=2.0)
        mgr_lock_free_during_member_count = bool(probe_res and probe_res[0])
        return orig_member_count()

    with monkeypatch.context() as mp:
        mp.setattr(pool_lo, "member_count", _spy_member_count)
        counts = mgr.pool_member_counts()
        assert "r14_lock_order_pool" in counts
        assert mgr_lock_free_during_member_count is True

    # Non-blocking _abort_admission(): even while worker thread holds policy callback blocked,
    # admission timeout returns on the event loop immediately without blocking on worker release,
    # and late worker completion still leaves _pending_admissions cleanly rolled back.
    admit_entered_ev = threading.Event()
    admit_release_ev = threading.Event()
    admit_finished_ev = threading.Event()
    orig_run_policy = store.run_with_policy_lock

    def _blocking_policy_lock(fn: Any) -> Any:
        def _wrapped(snap: Any) -> Any:
            admit_entered_ev.set()
            admit_release_ev.wait(timeout=5.0)
            try:
                return fn(snap)
            finally:
                admit_finished_ev.set()

        return orig_run_policy(_wrapped)

    host_nb = SharedPluginHost(
        "nb_abort_plug", "x:Y", cfg, pool_id="r14_lock_order_pool", pool_manager=mgr
    )
    try:
        with monkeypatch.context() as mp:
            mp.setattr(store, "run_with_policy_lock", _blocking_policy_lock)
            t0 = time.monotonic()
            with pytest.raises(TimeoutError, match="startup deadline expired during admission"):
                await pool_lo.load_tenant(host_nb, {"plugin_id": "nb_abort_plug"}, timeout=0.12)
            elapsed = time.monotonic() - t0
            assert admit_entered_ev.is_set()
            # Event loop returned promptly while worker thread is still blocked on admit_release_ev!
            assert elapsed < 1.0
            admit_release_ev.set()
            # Review 6288367425 (4879300312): wait deterministically for both worker callback
            # completion AND background admit task settlement (fail on timeout!).
            assert await asyncio.to_thread(admit_finished_ev.wait, 2.0) is True
            pending_bg = list(pool_lo._background_tasks)
            if pending_bg:
                await asyncio.wait_for(
                    asyncio.gather(*pending_bg, return_exceptions=True),
                    timeout=2.0,
                )
            assert not pool_lo._background_tasks
            assert pool_lo.member_plugin_ids() == []
            assert host_nb._admission_rolled_back is True
    finally:
        admit_release_ev.set()
        host_nb.transport.close()
        await mgr.shutdown_pool("r14_lock_order_pool", timeout=1.0)

    # 9c. Review 6287977429 (4878969069): failed comm_manager.shutdown() keeps host registered in
    #     state.plugin_hosts AND tracked on the pool so pool.shutdown() retries comm cleanup
    #     without repeating remote unload and only evicts host & pool once comm cleanup succeeds.
    store.create_pool(pool_id="r14_comm_retry_pool", max_plugins=4)
    pool_cr = mgr.get_or_create_pool("r14_comm_retry_pool")
    pool_cr._owner_loop = asyncio.get_running_loop()
    host_cr = SharedPluginHost(
        "comm_retry_pool_plug", "x:Y", cfg, pool_id="r14_comm_retry_pool", pool_manager=mgr
    )
    host_cr._pool = pool_cr
    host_cr._loaded = True
    host_cr._stopped = False
    cr_unload_calls = 0
    cr_comm_calls = 0
    cr_allow_comm = False

    async def _cr_unload(h: SharedPluginHost, timeout: float = 5.0) -> dict[str, Any]:
        nonlocal cr_unload_calls
        cr_unload_calls += 1
        return {"success": True, "data": {"clean": True}}

    async def _cr_comm(timeout: float = 5.0) -> None:
        nonlocal cr_comm_calls
        cr_comm_calls += 1
        if not cr_allow_comm:
            raise TimeoutError("simulated cross-loop consumer cancel timeout")

    with _plugin_state.acquire_plugin_hosts_write_lock():
        _plugin_state.plugin_hosts["comm_retry_pool_plug"] = host_cr
    try:
        with monkeypatch.context() as mp:
            mp.setattr(pool_cr, "unload_tenant", _cr_unload)
            mp.setattr(host_cr.comm_manager, "shutdown", _cr_comm)
            with pytest.raises(TimeoutError, match="consumer cancel timeout"):
                await host_cr.shutdown(timeout=1.0)
            assert cr_unload_calls == 1
            assert cr_comm_calls == 1
            assert host_cr._comm_cleaned is False
            assert host_cr._host_table_cleaned is False
            assert host_cr._shutdown_completed is False
            # Host remains discoverable in plugin_hosts and tracked on the pool.
            assert _plugin_state.plugin_hosts.get("comm_retry_pool_plug") is host_cr
            assert host_cr in pool_cr._pending_cleanup_hosts
            # Pool shutdown retries comm cleanup without repeating unload; still failing -> not evicted.
            assert await mgr.shutdown_pool("r14_comm_retry_pool", timeout=0.4) is False
            assert cr_unload_calls == 1
            assert cr_comm_calls == 2
            assert pool_cr._retired is False
            assert mgr.get_pool("r14_comm_retry_pool") is pool_cr
            assert _plugin_state.plugin_hosts.get("comm_retry_pool_plug") is host_cr
            # Once comm cleanup succeeds, pool shutdown finishes cleanup and evicts both host & pool.
            cr_allow_comm = True
            assert await mgr.shutdown_pool("r14_comm_retry_pool", timeout=1.0) is True
            assert cr_unload_calls == 1
            assert cr_comm_calls == 3
            assert host_cr._comm_cleaned is True
            assert host_cr._host_table_cleaned is True
            assert host_cr._shutdown_completed is True
            assert "comm_retry_pool_plug" not in _plugin_state.plugin_hosts
            assert host_cr not in pool_cr._pending_cleanup_hosts
            assert pool_cr._retired is True
            assert mgr.get_pool("r14_comm_retry_pool") is None
    finally:
        cr_allow_comm = True
        with _plugin_state.acquire_plugin_hosts_write_lock():
            if _plugin_state.plugin_hosts.get("comm_retry_pool_plug") is host_cr:
                _plugin_state.plugin_hosts.pop("comm_retry_pool_plug", None)
        host_cr.transport.close()
        await mgr.shutdown_pool("r14_comm_retry_pool", timeout=1.0)

    # 10. Review 6288367425 (4879300232 + 4879300247 + 4879300263 + 4879300281 + 4879300303):
    # 10a. Unconfirmed remote unload (unloaded=False, worker_exited=False) causes host.shutdown()
    #      to raise PluginLifecycleError, keeps host in state.plugin_hosts and pool pending
    #      cleanup, and completes cleanly on retry once the old worker exits.
    from plugin._types.exceptions import PluginLifecycleError

    store.create_pool(pool_id="r14_unconf_unload_pool", max_plugins=4)
    pool_uu = mgr.get_or_create_pool("r14_unconf_unload_pool")
    pool_uu._owner_loop = asyncio.get_running_loop()

    class _StickyWorkerProc:
        def __init__(self) -> None:
            self.alive = True
            self.exitcode: int | None = None

        def is_alive(self) -> bool:
            return self.alive

    sticky_proc = _StickyWorkerProc()
    pool_uu._process = sticky_proc
    host_uu = SharedPluginHost(
        "unconf_unload_plug", "x:Y", cfg, pool_id="r14_unconf_unload_pool", pool_manager=mgr
    )
    host_uu._pool = pool_uu
    host_uu._loaded = True
    host_uu._stopped = False
    uu_unload_calls = 0

    async def _uu_unload(h: SharedPluginHost, timeout: float = 5.0) -> dict[str, Any]:
        nonlocal uu_unload_calls
        uu_unload_calls += 1
        return {
            "success": False,
            "error": "UNLOAD_PLUGIN timed out and worker alive",
            "data": {"unloaded": False, "worker_exited": False, "clean": False},
        }

    with _plugin_state.acquire_plugin_hosts_write_lock():
        _plugin_state.plugin_hosts["unconf_unload_plug"] = host_uu
    try:
        with monkeypatch.context() as mp:
            mp.setattr(pool_uu, "unload_tenant", _uu_unload)
            mp.setattr(host_uu.comm_manager, "shutdown", AsyncMock())
            with pytest.raises(PluginLifecycleError, match="worker alive"):
                await host_uu.shutdown(timeout=1.0)
            assert uu_unload_calls == 1
            assert host_uu._remote_unload_pending is True
            assert host_uu._host_table_cleaned is False
            assert host_uu._shutdown_completed is False
            assert _plugin_state.plugin_hosts.get("unconf_unload_plug") is host_uu
            assert host_uu in pool_uu._pending_cleanup_hosts
            # Once the old worker actually exits, retry confirms exit without re-sending unload
            # and removes the host from plugin_hosts + pool pending cleanup.
            sticky_proc.alive = False
            sticky_proc.exitcode = 0
            await host_uu.shutdown(timeout=1.0)
            assert uu_unload_calls == 1
            assert host_uu._remote_unload_pending is False
            assert host_uu._host_table_cleaned is True
            assert host_uu._shutdown_completed is True
            assert "unconf_unload_plug" not in _plugin_state.plugin_hosts
            assert host_uu not in pool_uu._pending_cleanup_hosts
    finally:
        sticky_proc.alive = False
        sticky_proc.exitcode = 0
        pool_uu._process = None
        with _plugin_state.acquire_plugin_hosts_write_lock():
            if _plugin_state.plugin_hosts.get("unconf_unload_plug") is host_uu:
                _plugin_state.plugin_hosts.pop("unconf_unload_plug", None)
        host_uu.transport.close()
        await mgr.shutdown_pool("r14_unconf_unload_pool", timeout=1.0)

    # 10b. Unattached failed startup (pool_policy_deleted before self._pool is set) whose socket
    #      close fails is tracked on SharedHostManager and cleaned on retry_pending_host_cleanups().
    host_unatt = SharedPluginHost(
        "unattached_fail_plug", "x:Y", cfg, pool_id="deleted_before_attach_pool", pool_manager=mgr
    )
    orig_unatt_dl_close = host_unatt.transport._dl_sock.close
    unatt_close_calls = 0

    def _flaky_unatt_dl_close(linger: int | None = None) -> None:
        nonlocal unatt_close_calls
        unatt_close_calls += 1
        if unatt_close_calls == 1:
            raise RuntimeError("transient unattached socket close failure")
        orig_unatt_dl_close(linger=linger)

    try:
        with monkeypatch.context() as mp:
            mp.setattr(host_unatt.transport._dl_sock, "close", _flaky_unatt_dl_close)
            with pytest.raises(PoolUnavailableError) as exc_unatt:
                await host_unatt.start(startup_timeout=2.0)
            assert exc_unatt.value.unavailable_reason == "pool_policy_deleted"
            assert host_unatt._pool is None
            assert host_unatt._local_resources_cleaned is False
            assert host_unatt in mgr._pending_cleanup_hosts
            assert await mgr.retry_pending_host_cleanups(timeout=1.0) is True
            assert unatt_close_calls == 2
            assert host_unatt._transport_closed is True
            assert host_unatt._local_resources_cleaned is True
            assert host_unatt not in mgr._pending_cleanup_hosts
    finally:
        host_unatt.transport.close()
        mgr._clear_pending_host_cleanup(host_unatt)

    # 10c. Pool retry of host-table cleanup runs off the event loop and honors remaining budget
    #      when plugin_hosts write lock is held by another thread.
    store.create_pool(pool_id="r14_lock_budget_pool", max_plugins=4)
    pool_lb = mgr.get_or_create_pool("r14_lock_budget_pool")
    pool_lb._owner_loop = asyncio.get_running_loop()
    host_lb = SharedPluginHost(
        "lock_budget_plug", "x:Y", cfg, pool_id="r14_lock_budget_pool", pool_manager=mgr
    )
    host_lb._pool = pool_lb
    host_lb._comm_cleaned = True
    host_lb._transport_closed = True
    host_lb._local_resources_cleaned = True
    host_lb._host_table_cleaned = False
    host_lb._shutdown_completed = False
    host_lb.transport.close()
    pool_lb._track_pending_host_cleanup(host_lb)
    with _plugin_state.acquire_plugin_hosts_write_lock():
        _plugin_state.plugin_hosts["lock_budget_plug"] = host_lb

    lock_held_ev = threading.Event()
    lock_release_ev = threading.Event()

    def _hold_hosts_write_lock() -> None:
        with _plugin_state.acquire_plugin_hosts_write_lock():
            lock_held_ev.set()
            lock_release_ev.wait(timeout=5.0)

    holder_thread = threading.Thread(target=_hold_hosts_write_lock, daemon=True)
    holder_thread.start()
    try:
        assert await asyncio.to_thread(lock_held_ev.wait, 2.0) is True
        t_lb0 = time.monotonic()
        settled_lb = await mgr.shutdown_pool("r14_lock_budget_pool", timeout=0.2)
        lb_elapsed = time.monotonic() - t_lb0
        assert settled_lb is False
        # Must NOT block for DEFAULT_LOCK_TIMEOUT (10s) and must keep retry state intact.
        assert lb_elapsed < 1.2
        assert host_lb in pool_lb._pending_cleanup_hosts
        assert _plugin_state.plugin_hosts.get("lock_budget_plug") is host_lb
        lock_release_ev.set()
        await asyncio.to_thread(holder_thread.join, 2.0)
        assert await mgr.shutdown_pool("r14_lock_budget_pool", timeout=1.0) is True
        assert "lock_budget_plug" not in _plugin_state.plugin_hosts
        assert pool_lb._retired is True
        assert mgr.get_pool("r14_lock_budget_pool") is None
    finally:
        lock_release_ev.set()
        if holder_thread.is_alive():
            await asyncio.to_thread(holder_thread.join, 2.0)
        with _plugin_state.acquire_plugin_hosts_write_lock():
            if _plugin_state.plugin_hosts.get("lock_budget_plug") is host_lb:
                _plugin_state.plugin_hosts.pop("lock_budget_plug", None)

    # 10d. Unclosed pool _control_transport is retained (not dropped) when close fails partially
    #      and retried on subsequent shutdown_pool() before retiring/evicting the pool.
    store.create_pool(pool_id="r14_ctrl_tr_pool", max_plugins=4)
    pool_ct = mgr.get_or_create_pool("r14_ctrl_tr_pool")
    pool_ct._owner_loop = asyncio.get_running_loop()
    ctrl_tr = HostTransport()
    pool_ct._control_transport = ctrl_tr
    orig_ct_dl_close = ctrl_tr._dl_sock.close
    ct_close_calls = 0

    def _flaky_ct_dl_close(linger: int | None = None) -> None:
        nonlocal ct_close_calls
        ct_close_calls += 1
        if ct_close_calls == 1:
            raise RuntimeError("transient control transport socket failure")
        orig_ct_dl_close(linger=linger)

    try:
        with monkeypatch.context() as mp:
            mp.setattr(ctrl_tr._dl_sock, "close", _flaky_ct_dl_close)
            assert await mgr.shutdown_pool("r14_ctrl_tr_pool", timeout=0.5) is False
            assert ct_close_calls == 1
            assert ctrl_tr._resources_closed is False
            assert pool_ct._control_transport is ctrl_tr
            assert pool_ct._retired is False
            assert mgr.get_pool("r14_ctrl_tr_pool") is pool_ct
            assert await mgr.shutdown_pool("r14_ctrl_tr_pool", timeout=1.0) is True
            assert ct_close_calls == 2
            assert ctrl_tr._resources_closed is True
            assert pool_ct._control_transport is None
            assert pool_ct._retired is True
            assert mgr.get_pool("r14_ctrl_tr_pool") is None
    finally:
        ctrl_tr.close()
        await mgr.shutdown_pool("r14_ctrl_tr_pool", timeout=1.0)

    # 10e. Review 6288367425 (4879300303): if owner loop stops before scheduled close_pending()
    #      runs, _resources_closed stays False until subsequent close() runs close_pending(),
    #      releasing bounded downlink global credits and settling pending futures.
    import plugin.core.zmq_transport as zmq_tr_mod

    tr_cred = HostTransport()
    baseline_g_bytes = zmq_tr_mod._downlink_global_bytes
    baseline_g_items = zmq_tr_mod._downlink_global_items
    try:
        owner_loop = asyncio.new_event_loop()
        pend_fut = owner_loop.create_future()
        fake_frame = b"x" * 128
        fake_item = {
            "frame": fake_frame,
            "future": pend_fut,
            "bounded": True,
            "observation": False,
            "released": False,
            "sending": False,
        }
        with zmq_tr_mod._downlink_credit_lock:
            tr_cred._downlink_bytes += len(fake_frame)
            tr_cred._downlink_items += 1
            zmq_tr_mod._downlink_global_bytes += len(fake_frame)
            zmq_tr_mod._downlink_global_items += 1
        tr_cred._downlink_bulk.append(fake_item)

        class _StoppingOwnerLoop:
            def __init__(self) -> None:
                self.running = True
                self.scheduled: list[Any] = []

            def is_running(self) -> bool:
                return self.running

            def call_soon_threadsafe(self, cb: Any, *_a: Any) -> None:
                # Accept callback then simulate loop exiting before executing it.
                self.scheduled.append(cb)

        stub_owner = _StoppingOwnerLoop()
        tr_cred._downlink_owner_loop = stub_owner  # type: ignore[assignment]
        tr_cred.close()
        # Callback was queued but never executed while stub_owner still reports running ->
        # sockets closed, but _pending_closed / _resources_closed MUST remain False!
        assert tr_cred._sockets_closed is True
        assert tr_cred._pending_closed is False
        assert tr_cred._resources_closed is False
        assert len(stub_owner.scheduled) == 1
        assert not pend_fut.done()
        # Now owner loop stops without having executed the queued callback; retry close()
        # must NOT early-return and MUST release global credits + settle pending future!
        stub_owner.running = False
        tr_cred.close()
        assert tr_cred._pending_closed is True
        assert tr_cred._resources_closed is True
        assert pend_fut.done()
        with pytest.raises(RuntimeError, match="Downlink is closed"):
            pend_fut.result()
        assert zmq_tr_mod._downlink_global_bytes == baseline_g_bytes
        assert zmq_tr_mod._downlink_global_items == baseline_g_items
        owner_loop.close()
    finally:
        tr_cred.close()

    # 10e (ii) CodeRabbit follow-up (4879639422): pausing inside _release_downlink during
    # close_pending() must keep _pending_closed/_resources_closed False even if a second thread
    # calls close() concurrently while queues are already cleared.
    tr_pause = HostTransport()
    pause_g_bytes = zmq_tr_mod._downlink_global_bytes
    pause_g_items = zmq_tr_mod._downlink_global_items
    pause_entered = threading.Event()
    pause_release = threading.Event()
    orig_pause_release = tr_pause._release_downlink

    def _paused_release(item: Any) -> None:
        pause_entered.set()
        assert pause_release.wait(timeout=5.0)
        orig_pause_release(item)

    pause_loop = asyncio.new_event_loop()
    t_close1: threading.Thread | None = None
    try:
        pause_fut = pause_loop.create_future()
        pause_frame = b"y" * 64
        pause_item = {
            "frame": pause_frame,
            "future": pause_fut,
            "bounded": True,
            "observation": False,
            "released": False,
            "sending": False,
        }
        with zmq_tr_mod._downlink_credit_lock:
            tr_pause._downlink_bytes += len(pause_frame)
            tr_pause._downlink_items += 1
            zmq_tr_mod._downlink_global_bytes += len(pause_frame)
            zmq_tr_mod._downlink_global_items += 1
        tr_pause._downlink_bulk.append(pause_item)
        with monkeypatch.context() as mp:
            mp.setattr(tr_pause, "_release_downlink", _paused_release)
            t_close1 = threading.Thread(target=tr_pause.close, daemon=True)
            t_close1.start()
            assert await asyncio.to_thread(pause_entered.wait, 2.0) is True
            # Queues are already popped, yet credit release & future settlement have NOT finished:
            # a concurrent close() must NOT observe or flip _pending_closed/_resources_closed True!
            assert tr_pause._pending_closing is True
            assert tr_pause._pending_closed is False
            assert tr_pause._resources_closed is False
            await asyncio.to_thread(tr_pause.close)
            assert tr_pause._sockets_closed is True
            assert tr_pause._pending_closed is False
            assert tr_pause._resources_closed is False
            assert not pause_fut.done()
            # Release _release_downlink and confirm completion flips _pending_closed & frees credits.
            pause_release.set()
            await asyncio.to_thread(t_close1.join, 2.0)
            assert not t_close1.is_alive()
            assert tr_pause._pending_closing is False
            assert tr_pause._pending_closed is True
            assert tr_pause._resources_closed is True
            assert pause_fut.done()
            with pytest.raises(RuntimeError, match="Downlink is closed"):
                pause_fut.result()
            assert zmq_tr_mod._downlink_global_bytes == pause_g_bytes
            assert zmq_tr_mod._downlink_global_items == pause_g_items
    finally:
        pause_release.set()
        if t_close1 is not None and t_close1.is_alive():
            await asyncio.to_thread(t_close1.join, 2.0)
        try:
            tr_pause.close()
        finally:
            if t_close1 is None or not t_close1.is_alive():
                pause_loop.close()
        assert t_close1 is None or not t_close1.is_alive()

    # 10f. Review 6288684884 (4879564132): when a dead worker's roommates are detached in
    #      _ensure_worker_started_locked() and closing the old _control_transport fails,
    #      _finalize_worker_crash_handoff() is STILL scheduled before raising RuntimeError.
    store.create_pool(pool_id="r14_crash_tr_fail_pool", max_plugins=4)
    pool_ctf = mgr.get_or_create_pool("r14_crash_tr_fail_pool")
    pool_ctf._owner_loop = asyncio.get_running_loop()

    class _DeadWorkerProc:
        exitcode = -9

        def is_alive(self) -> bool:
            return False

    dead_roommate = SharedPluginHost(
        "ctf_roommate_plug", "x:Y", cfg, pool_id="r14_crash_tr_fail_pool", pool_manager=mgr
    )
    dead_roommate._pool = pool_ctf
    dead_roommate._loaded = True
    dead_roommate._worker_gen = 1
    pool_ctf._worker_gen = 1
    pool_ctf._process = _DeadWorkerProc()
    pool_ctf._tenants["ctf_roommate_plug"] = dead_roommate
    ctf_tr = HostTransport()
    pool_ctf._control_transport = ctf_tr
    orig_ctf_dl_close = ctf_tr._dl_sock.close
    ctf_dl_calls = 0

    def _flaky_ctf_dl_close(linger: int | None = None) -> None:
        nonlocal ctf_dl_calls
        ctf_dl_calls += 1
        if ctf_dl_calls == 1:
            raise RuntimeError("transient dead-worker control socket close failure")
        orig_ctf_dl_close(linger=linger)

    handoff_called = asyncio.Event()
    handoff_hosts: list[str] = []

    async def _spy_handoff(affected: list[SharedPluginHost], exitcode: int | None) -> None:
        handoff_hosts.extend(h.plugin_id for h in affected)
        handoff_called.set()

    try:
        with monkeypatch.context() as mp:
            mp.setattr(ctf_tr._dl_sock, "close", _flaky_ctf_dl_close)
            mp.setattr(pool_ctf, "_finalize_worker_crash_handoff", _spy_handoff)
            async with pool_ctf._get_lock():
                with pytest.raises(RuntimeError, match="failed to exit"):
                    await pool_ctf._ensure_worker_started_locked(
                        timeout=1.0,
                        incoming_plugin_id="ctf_incoming_plug",
                    )
            assert ctf_dl_calls == 1
            # Old control transport is retained for retry, and detached roommate still got handed off!
            assert pool_ctf._control_transport is ctf_tr
            assert "ctf_roommate_plug" not in pool_ctf._tenants
            await asyncio.wait_for(handoff_called.wait(), timeout=2.0)
            assert handoff_hosts == ["ctf_roommate_plug"]
            # Subsequent pool shutdown closes the retained control transport cleanly.
            assert await mgr.shutdown_pool("r14_crash_tr_fail_pool", timeout=1.0) is True
            assert ctf_dl_calls == 2
            assert pool_ctf._control_transport is None
    finally:
        dead_roommate.transport.close()
        ctf_tr.close()
        await mgr.shutdown_pool("r14_crash_tr_fail_pool", timeout=1.0)

    # 10g. (i) HostTransport constructed via __new__ without __init__ lazily materializes
    #          _downlink_state_lock and supports send_command/close cleanly.
    #      (ii) SharedPluginHost._await_unload_task() does not hang when owner_loop stops
    #           right after call_soon_threadsafe (returning task.result() if done, else None).
    from collections import deque as _deque

    class _MinSock:
        def __init__(self) -> None:
            self.sent: list[bytes] = []

        async def send(self, data: bytes, flags: int = 0) -> None:
            self.sent.append(data)

        def close(self, **kwargs: Any) -> None:
            pass

    class _MinCtx:
        def term(self) -> None:
            pass

    bare_tr = HostTransport.__new__(HostTransport)
    bare_tr._closed = False
    bare_tr._dl_sock = _MinSock()
    bare_tr._ul_sock = bare_tr._msg_sock = bare_tr._img_sock = _MinSock()
    bare_tr._ctx = _MinCtx()
    bare_tr._downlink_priority = _deque()
    bare_tr._downlink_bulk = _deque()
    bare_tr._downlink_bytes = bare_tr._downlink_items = 0
    bare_tr._downlink_drain_task = None
    bare_tr._downlink_owner_loop = None
    try:
        await bare_tr.send_command({"type": "STOP"})
        assert len(bare_tr._dl_sock.sent) == 1
        assert bare_tr._resources_closed is False
    finally:
        bare_tr.close()
    assert bare_tr._resources_closed is True

    class _StoppingForeignLoop:
        def __init__(self) -> None:
            self._running = True
            self._closed = False
            self.dropped_callbacks: list[Any] = []

        def is_closed(self) -> bool:
            return self._closed

        def is_running(self) -> bool:
            return self._running

        def call_soon_threadsafe(self, cb: Any, *args: Any) -> None:
            # Simulate owner_loop exiting run_until_complete right after enqueueing
            # the callback, so the queued callback never executes.
            self.dropped_callbacks.append((cb, args))
            self._running = False

    class _FakeForeignTask:
        def __init__(self, loop: Any, *, done_after_attach: bool, value: Any = None) -> None:
            self._loop = loop
            self._done_after_attach = done_after_attach
            self._value = value

        def get_loop(self) -> Any:
            return self._loop

        def done(self) -> bool:
            return self._done_after_attach and not self._loop.is_running()

        def cancelled(self) -> bool:
            return False

        def exception(self) -> BaseException | None:
            return None

        def result(self) -> Any:
            return self._value

        def add_done_callback(self, cb: Any) -> None:
            pass

        def remove_done_callback(self, cb: Any) -> int:
            return 0

    host_await_race = SharedPluginHost(
        "await_race_plug", "x:Y", cfg, pool_id="r14_pool_b", pool_manager=mgr
    )
    try:
        done_loop = _StoppingForeignLoop()
        done_task = _FakeForeignTask(
            done_loop,
            done_after_attach=True,
            value={"success": True, "data": {"clean": True, "from": "stopped_owner"}},
        )
        got_done = await asyncio.wait_for(
            host_await_race._await_unload_task(done_task),  # type: ignore[arg-type]
            timeout=1.0,
        )
        assert got_done == {"success": True, "data": {"clean": True, "from": "stopped_owner"}}
        assert len(done_loop.dropped_callbacks) == 1

        pending_loop = _StoppingForeignLoop()
        pending_task = _FakeForeignTask(pending_loop, done_after_attach=False)
        with pytest.raises(RuntimeError, match="owner loop stopped"):
            await asyncio.wait_for(
                host_await_race._await_unload_task(pending_task),  # type: ignore[arg-type]
                timeout=1.0,
            )
        assert len(pending_loop.dropped_callbacks) == 1

        # Joining an incomplete foreign shutdown task via host.shutdown() when
        # _remote_unload_pending is False must also raise a retryable error rather
        # than silently succeeding with None.
        pending_loop_sd = _StoppingForeignLoop()
        pending_task_sd = _FakeForeignTask(pending_loop_sd, done_after_attach=False)
        host_await_race._remote_unload_pending = False
        host_await_race._shutdown_task = pending_task_sd  # type: ignore[assignment]
        with pytest.raises(RuntimeError, match="owner loop stopped"):
            await asyncio.wait_for(host_await_race.shutdown(timeout=1.0), timeout=1.0)
        host_await_race._shutdown_task = None
    finally:
        host_await_race.transport.close()

    # 10h. Failed-startup rollback preserves unconfirmed remote unload state and original
    #      worker handle (and pool pending tracking) while still cleaning local resources;
    #      subsequent shutdown retries / observes worker exit, while pre-dispatch rollback
    #      (unload_remote=False) skips remote unload.
    store.create_pool(pool_id="r14_abort_rb_pool", max_plugins=4)
    pool_arb = mgr.get_or_create_pool("r14_abort_rb_pool")
    arb_alive = [True]

    class _ArbProc:
        @property
        def exitcode(self) -> int | None:
            return None if arb_alive[0] else 0

        def is_alive(self) -> bool:
            return arb_alive[0]

    arb_proc = _ArbProc()
    pool_arb._process = arb_proc
    host_arb = SharedPluginHost(
        "abort_rb_plug", "x:Y", cfg, pool_id="r14_abort_rb_pool", pool_manager=mgr
    )
    host_arb._pool = pool_arb
    host_arb._loaded = True
    arb_unload_calls = 0

    async def _arb_unconfirmed_unload(h: SharedPluginHost, timeout: float = 5.0) -> dict[str, Any]:
        nonlocal arb_unload_calls
        del h, timeout
        arb_unload_calls += 1
        return {
            "success": False,
            "error": "worker busy during startup rollback",
            "data": {"unloaded": False},
        }

    host_pre = SharedPluginHost(
        "abort_pre_plug", "x:Y", cfg, pool_id="r14_abort_rb_pool", pool_manager=mgr
    )
    host_pre._pool = pool_arb
    pre_release_calls = 0

    async def _arb_release_slot(h: SharedPluginHost, timeout: float = 2.0) -> None:
        nonlocal pre_release_calls
        del h, timeout
        pre_release_calls += 1

    try:
        with monkeypatch.context() as mp:
            mp.setattr(pool_arb, "unload_tenant", _arb_unconfirmed_unload)
            mp.setattr(pool_arb, "release_reserved_slot", _arb_release_slot)
            mp.setattr(host_arb.comm_manager, "shutdown", AsyncMock())
            mp.setattr(host_pre.comm_manager, "shutdown", AsyncMock())

            # Post-dispatch startup rollback: remote unload unconfirmed while worker alive.
            await host_arb._abort_startup_after_failure(timeout=1.0, unload_remote=True)
            assert arb_unload_calls == 1
            assert host_arb._local_resources_cleaned is True
            assert host_arb._remote_unload_pending is True
            assert host_arb._remote_unload_proc is arb_proc
            assert host_arb in pool_arb._pending_cleanup_hosts

            # Caller retry via shutdown() while worker still alive retries remote unload and raises.
            with pytest.raises(PluginLifecycleError):
                await host_arb.shutdown(timeout=1.0)
            assert arb_unload_calls == 2
            assert host_arb._remote_unload_pending is True
            assert host_arb in pool_arb._pending_cleanup_hosts

            # Once the original worker exits, shutdown() confirms without extra remote RPC
            # and clears pending tracking.
            arb_alive[0] = False
            await host_arb.shutdown(timeout=1.0)
            assert arb_unload_calls == 2
            assert host_arb._remote_unload_pending is False
            assert host_arb._shutdown_completed is True
            assert host_arb not in pool_arb._pending_cleanup_hosts

            # Pre-dispatch rollback (unload_remote=False) skips remote unload and releases slot.
            await host_pre._abort_startup_after_failure(
                timeout=1.0, unload_remote=False, release_slot=True
            )
            assert arb_unload_calls == 2
            assert pre_release_calls == 1
            assert host_pre._remote_unload_pending is False
            assert host_pre._local_resources_cleaned is True
            assert host_pre not in pool_arb._pending_cleanup_hosts
    finally:
        pool_arb._process = None
        pool_arb._pending_cleanup_hosts.discard(host_arb)
        pool_arb._pending_cleanup_hosts.discard(host_pre)
        host_arb.transport.close()
        host_pre.transport.close()

    # 10i. Startup rollback and unload_tenant target the exact worker generation/process
    #      that received LOAD_PLUGIN: if gen 1 exits and roommate B starts on replacement
    #      gen 2, rolling back A must confirm A exited without sending UNLOAD_PLUGIN to or
    #      recycling gen 2; if gen 1 is stubbornly alive after replacement, do not touch gen 2
    #      and do not falsely confirm unload.
    store.create_pool(pool_id="r14_gen_pin_pool", max_plugins=4)
    pool_gp = mgr.get_or_create_pool("r14_gen_pin_pool")

    class _GenProc:
        def __init__(self, alive: bool = True) -> None:
            self.alive = alive

        @property
        def exitcode(self) -> int | None:
            return None if self.alive else -9

        def is_alive(self) -> bool:
            return self.alive

    proc_gen1 = _GenProc(alive=True)
    proc_gen2 = _GenProc(alive=True)
    pool_gp._worker_gen = 1
    pool_gp._process = proc_gen1
    pool_gp._control_transport = MagicMock()

    host_gp_a = SharedPluginHost("gp_a", "x:Y", cfg, pool_id="r14_gen_pin_pool", pool_manager=mgr)
    host_gp_a._pool = pool_gp
    host_gp_b = SharedPluginHost("gp_b", "x:Y", cfg, pool_id="r14_gen_pin_pool", pool_manager=mgr)
    host_gp_b._pool = pool_gp
    host_gp_stubborn = SharedPluginHost(
        "gp_stubborn", "x:Y", cfg, pool_id="r14_gen_pin_pool", pool_manager=mgr
    )
    host_gp_stubborn._pool = pool_gp

    gp_ctrl_calls: list[tuple[str, int, str]] = []
    gp_stopped_gens: list[int] = []

    async def _gp_ensure(*, timeout: float, incoming_plugin_id: str | None = None) -> None:
        del timeout, incoming_plugin_id
        return None

    async def _gp_ctrl(cmd: str, payload: dict[str, Any], *, timeout: float) -> dict[str, Any]:
        del timeout
        gp_ctrl_calls.append((cmd, pool_gp._worker_gen, str(payload.get("plugin_id") or "")))
        if cmd == "LOAD_PLUGIN":
            return {"success": True, "data": {"loaded": True}}
        raise asyncio.TimeoutError("simulated blocked replacement worker")

    async def _gp_stop(*, timeout: float) -> bool:
        del timeout
        gp_stopped_gens.append(pool_gp._worker_gen)
        return True

    try:
        with monkeypatch.context() as mp:
            mp.setattr(pool_gp, "_ensure_worker_started_locked", _gp_ensure)
            mp.setattr(pool_gp, "_send_control_request", _gp_ctrl)
            mp.setattr(pool_gp, "_stop_worker_locked", _gp_stop)
            mp.setattr(host_gp_a.comm_manager, "shutdown", AsyncMock())

            # A dispatches LOAD_PLUGIN on worker gen 1 (proc_gen1).
            res_a = await pool_gp.load_tenant(host_gp_a, {"plugin_id": "gp_a"}, timeout=2.0)
            assert res_a["success"] is True
            assert host_gp_a._loaded_worker_gen == 1
            assert host_gp_a._remote_unload_proc is proc_gen1

            # Gen 1 exits and roommate B starts on replacement gen 2 (proc_gen2).
            proc_gen1.alive = False
            pool_gp._tenants.pop("gp_a", None)
            host_gp_a._worker_gen = None
            pool_gp._worker_gen = 2
            pool_gp._process = proc_gen2
            pool_gp._tenants["gp_b"] = host_gp_b
            host_gp_b._worker_gen = 2
            host_gp_b._loaded_worker_gen = 2
            host_gp_b._remote_unload_proc = proc_gen2

            # Direct pool.unload_tenant(host_gp_a) confirms gen 1 exited without sending
            # UNLOAD_PLUGIN to gen 2 or stopping gen 2.
            direct_res = await pool_gp.unload_tenant(host_gp_a, timeout=1.0)
            assert direct_res is not None
            assert direct_res["success"] is True
            assert direct_res["data"]["worker_exited"] is True
            assert [c for c in gp_ctrl_calls if c[0] == "UNLOAD_PLUGIN"] == []
            assert gp_stopped_gens == []
            assert pool_gp._tenants.get("gp_b") is host_gp_b

            # Startup rollback on A also keeps proc_gen1 (never captures proc_gen2) and settles cleanly.
            await host_gp_a._abort_startup_after_failure(timeout=1.0, unload_remote=True)
            assert host_gp_a._remote_unload_proc is proc_gen1
            assert host_gp_a._remote_unload_pending is False
            assert host_gp_a not in pool_gp._pending_cleanup_hosts
            assert [c for c in gp_ctrl_calls if c[0] == "UNLOAD_PLUGIN"] == []
            assert gp_stopped_gens == []
            assert pool_gp._tenants.get("gp_b") is host_gp_b

            # Same plugin_id, different host object: rolling back old host on exited gen 1
            # must NOT detach replacement host for the same plugin_id on gen 2 or send unload.
            host_gp_same_old = SharedPluginHost(
                "gp_same", "x:Y", cfg, pool_id="r14_gen_pin_pool", pool_manager=mgr
            )
            host_gp_same_new = SharedPluginHost(
                "gp_same", "x:Y", cfg, pool_id="r14_gen_pin_pool", pool_manager=mgr
            )
            host_gp_same_old._pool = pool_gp
            host_gp_same_old._loaded_worker_gen = 1
            host_gp_same_old._remote_unload_proc = proc_gen1
            host_gp_same_new._pool = pool_gp
            host_gp_same_new._worker_gen = 2
            host_gp_same_new._loaded_worker_gen = 2
            host_gp_same_new._remote_unload_proc = proc_gen2
            pool_gp._tenants["gp_same"] = host_gp_same_new
            mp.setattr(host_gp_same_old.comm_manager, "shutdown", AsyncMock())
            try:
                await host_gp_same_old._abort_startup_after_failure(timeout=1.0, unload_remote=True)
                assert pool_gp._tenants.get("gp_same") is host_gp_same_new
                assert [c for c in gp_ctrl_calls if c[0] == "UNLOAD_PLUGIN"] == []
                assert gp_stopped_gens == []
            finally:
                pool_gp._tenants.pop("gp_same", None)
                host_gp_same_old.transport.close()
                host_gp_same_new.transport.close()

            # Stubborn gen 1 still alive while pool is on gen 2: must not send UNLOAD_PLUGIN
            # to gen 2 and must not falsely confirm worker_exited=True.
            proc_stubborn = _GenProc(alive=True)
            host_gp_stubborn._loaded_worker_gen = 1
            host_gp_stubborn._remote_unload_proc = proc_stubborn
            stub_res = await pool_gp.unload_tenant(host_gp_stubborn, timeout=1.0)
            assert stub_res is not None
            assert stub_res["success"] is False
            assert stub_res["data"]["unloaded"] is False
            assert stub_res["data"]["worker_exited"] is False
            assert [c for c in gp_ctrl_calls if c[0] == "UNLOAD_PLUGIN"] == []
            assert gp_stopped_gens == []

        # Last tenant shutting down after its saved worker exited (still the pool's current
        # worker) must return immediately without blocking on pool lock, then pool background
        # cleanup closes the control transport (with bounded retry on transient close failure).
        store.create_pool(pool_id="r14_last_exit_pool", max_plugins=4)
        pool_le = mgr.get_or_create_pool("r14_last_exit_pool")
        proc_le = _GenProc(alive=False)
        ctrl_le = HostTransport()
        orig_le_dl_close = ctrl_le._dl_sock.close
        le_dl_close_calls = 0

        def _flaky_le_dl_close(linger: int | None = None) -> None:
            nonlocal le_dl_close_calls
            le_dl_close_calls += 1
            if le_dl_close_calls == 1:
                raise RuntimeError("transient control socket close error on exited pool")
            orig_le_dl_close(linger=linger)

        host_le = SharedPluginHost(
            "gp_last_exit", "x:Y", cfg, pool_id="r14_last_exit_pool", pool_manager=mgr
        )
        host_le._pool = pool_le
        host_le._loaded = True
        host_le._worker_gen = 1
        host_le._loaded_worker_gen = 1
        host_le._remote_unload_proc = proc_le
        pool_le._worker_gen = 1
        pool_le._process = proc_le
        pool_le._control_transport = ctrl_le
        pool_le._tenants["gp_last_exit"] = host_le
        le_unloads: list[str] = []

        async def _le_ctrl(cmd: str, payload: dict[str, Any], *, timeout: float) -> dict[str, Any]:
            del payload, timeout
            le_unloads.append(cmd)
            return {"success": True, "data": {"unloaded": True}}

        async def _reap_pool_bg(target_pool: Any) -> None:
            pending = [t for t in list(target_pool._background_tasks) if not t.done()]
            if not pending:
                return
            for t in pending:
                t.cancel()
            done_r, _ = await asyncio.wait(pending, timeout=0.5)
            for t in done_r:
                if not t.cancelled():
                    t.exception()

        try:
            with monkeypatch.context() as mp:
                mp.setattr(pool_le, "_send_control_request", _le_ctrl)
                mp.setattr(ctrl_le._dl_sock, "close", _flaky_le_dl_close)
                mp.setattr(host_le.comm_manager, "shutdown", AsyncMock())
                # Prove exited-process cleanup never submits _terminate_process_sync to the
                # default executor while holding the pool lock.
                mp.setattr(
                    pool_le,
                    "_terminate_process_sync",
                    MagicMock(side_effect=AssertionError("must not submit exited proc to executor")),
                )
                try:
                    # Hold pool lock across host_le.shutdown(): tenant exit confirmation must NOT
                    # block on pool-level idle transport cleanup.
                    async with pool_le._get_lock():
                        await asyncio.wait_for(host_le.shutdown(timeout=1.0), timeout=0.5)
                        assert le_unloads == []
                        assert pool_le._tenants == {}
                        assert pool_le._background_tasks  # Pool-tracked background cleanup scheduled
                    # After lock releases, attempt 1 fails transiently and bounded retry closes transport.
                    bg_tasks = list(pool_le._background_tasks)
                    if bg_tasks:
                        done_bg, pending_bg = await asyncio.wait(bg_tasks, timeout=2.0)
                        assert not pending_bg
                        for t in done_bg:
                            assert not t.cancelled()
                            assert t.exception() is None
                    assert le_dl_close_calls == 2
                    assert pool_le._process is None
                    assert pool_le._control_transport is None
                    assert ctrl_le._resources_closed is True
                finally:
                    await _reap_pool_bg(pool_le)
        finally:
            pool_le._tenants.clear()
            pool_le._process = None
            pool_le._control_transport = None
            ctrl_le.close()
            host_le.transport.close()

        # Direct pool.unload_tenant() on sole exited tenant with matching generation must also
        # return worker_exited=True without control RPCs and close the empty pool's control transport.
        store.create_pool(pool_id="r14_direct_unload_exit_pool", max_plugins=4)
        pool_du = mgr.get_or_create_pool("r14_direct_unload_exit_pool")
        proc_du = _GenProc(alive=False)
        ctrl_du = HostTransport()
        host_du = SharedPluginHost(
            "gp_direct_exit", "x:Y", cfg, pool_id="r14_direct_unload_exit_pool", pool_manager=mgr
        )
        host_du._pool = pool_du
        host_du._loaded = True
        host_du._worker_gen = 1
        host_du._loaded_worker_gen = 1
        host_du._remote_unload_proc = proc_du
        pool_du._worker_gen = 1
        pool_du._process = proc_du
        pool_du._control_transport = ctrl_du
        pool_du._tenants["gp_direct_exit"] = host_du
        du_unloads: list[str] = []

        async def _du_ctrl(cmd: str, payload: dict[str, Any], *, timeout: float) -> dict[str, Any]:
            del payload, timeout
            du_unloads.append(cmd)
            return {"success": True, "data": {"unloaded": True}}

        try:
            with monkeypatch.context() as mp:
                mp.setattr(pool_du, "_send_control_request", _du_ctrl)
                mp.setattr(
                    pool_du,
                    "_terminate_process_sync",
                    MagicMock(side_effect=AssertionError("must not submit exited proc to executor")),
                )
                try:
                    du_res = await pool_du.unload_tenant(host_du, timeout=1.0)
                    assert du_res is not None
                    assert du_res["success"] is True
                    assert du_res["data"]["worker_exited"] is True
                    assert du_unloads == []
                    bg_du = list(pool_du._background_tasks)
                    if bg_du:
                        done_du, pending_du = await asyncio.wait(bg_du, timeout=2.0)
                        assert not pending_du
                        for t in done_du:
                            assert not t.cancelled()
                            assert t.exception() is None
                    assert pool_du._tenants == {}
                    assert pool_du._process is None
                    assert pool_du._control_transport is None
                    assert ctrl_du._resources_closed is True
                finally:
                    await _reap_pool_bg(pool_du)
        finally:
            pool_du._tenants.clear()
            pool_du._process = None
            pool_du._control_transport = None
            ctrl_du.close()
            host_du.transport.close()

        # Pool shutdown() reports settled=True when its own initial transport close fails
        # transiently (exited=False) but the in-flight background retry closes the transport
        # during drain; if transport still cannot close, shutdown() continues returning False.
        store.create_pool(pool_id="r14_shutdown_retry_pool", max_plugins=4)
        pool_sr = mgr.get_or_create_pool("r14_shutdown_retry_pool")
        proc_sr = _GenProc(alive=False)
        ctrl_sr = HostTransport()
        orig_sr_dl_close = ctrl_sr._dl_sock.close
        orig_sr_sleep = asyncio.sleep
        sr_close_calls = 0
        sr_first_failed = asyncio.Event()
        sr_explicit_failed = asyncio.Event()
        sr_close_callers: list[str] = []
        sr_bg_task_name = f"shared-exited-cleanup:{pool_sr.pool_id}"

        async def _sync_sr_sleep(delay: float, result: Any = None) -> Any:
            cur = asyncio.current_task()
            if cur is not None and cur.get_name() == sr_bg_task_name and delay > 0.0:
                await asyncio.wait_for(sr_explicit_failed.wait(), timeout=2.0)
                return result
            return await orig_sr_sleep(delay, result=result)

        def _flaky_sr_dl_close(linger: int | None = None) -> None:
            nonlocal sr_close_calls
            sr_close_calls += 1
            cur = asyncio.current_task()
            sr_close_callers.append(cur.get_name() if cur is not None else "")
            if sr_close_calls == 1:
                # Call 1: background retry attempt 1 fails -> pauses on sr_explicit_failed.
                sr_first_failed.set()
                raise RuntimeError("transient close error before explicit shutdown")
            if sr_close_calls == 2:
                # Call 2: explicit pool.shutdown() initial _stop_worker_locked() fails ->
                # releases background retry attempt 2 to succeed during shutdown drain.
                sr_explicit_failed.set()
                raise RuntimeError("transient close error before retry succeeds")
            orig_sr_dl_close(linger=linger)

        pool_sr._worker_gen = 1
        pool_sr._process = proc_sr
        pool_sr._control_transport = ctrl_sr
        try:
            with monkeypatch.context() as mp:
                mp.setattr(asyncio, "sleep", _sync_sr_sleep)
                mp.setattr(ctrl_sr._dl_sock, "close", _flaky_sr_dl_close)
                try:
                    pool_sr.schedule_exited_worker_cleanup(expected_proc=proc_sr, expected_gen=1)
                    await asyncio.wait_for(sr_first_failed.wait(), timeout=2.0)
                    settled_sr = await pool_sr.shutdown(timeout=1.0, retire=True)
                    assert settled_sr is True
                    assert sr_close_calls == 3
                    assert sr_close_callers[0] == sr_bg_task_name
                    assert sr_close_callers[1] != sr_bg_task_name
                    assert sr_close_callers[2] == sr_bg_task_name
                    assert pool_sr._retired is True
                    assert pool_sr._process is None
                    assert pool_sr._control_transport is None
                    assert ctrl_sr._resources_closed is True
                finally:
                    sr_explicit_failed.set()
                    await _reap_pool_bg(pool_sr)
        finally:
            pool_sr._process = None
            pool_sr._control_transport = None
            ctrl_sr.close()

        store.create_pool(pool_id="r14_shutdown_unclosed_pool", max_plugins=4)
        pool_su = mgr.get_or_create_pool("r14_shutdown_unclosed_pool")
        proc_su = _GenProc(alive=False)
        ctrl_su = HostTransport()
        orig_su_dl_close = ctrl_su._dl_sock.close
        pool_su._worker_gen = 1
        pool_su._process = proc_su
        pool_su._control_transport = ctrl_su
        try:
            with monkeypatch.context() as mp:
                mp.setattr(
                    ctrl_su._dl_sock,
                    "close",
                    MagicMock(side_effect=RuntimeError("persistent socket close failure")),
                )
                try:
                    settled_su = await pool_su.shutdown(timeout=0.3, retire=True)
                    assert settled_su is False
                    assert pool_su._retired is False
                    assert pool_su._control_transport is ctrl_su
                finally:
                    await _reap_pool_bg(pool_su)
        finally:
            ctrl_su._dl_sock.close = orig_su_dl_close
            pool_su._process = None
            pool_su._control_transport = None
            ctrl_su.close()

        # 10j. Final shutdown settlement re-checks retained worker exit status, computes
        #      bg_settled from post-cancel-grace task state (without cancelling protected
        #      teardown tasks), and commits pool._retired atomically with cross-loop
        #      teardown/pending-cleanup registration (handing off to SharedHostManager
        #      once retired so work is never orphaned on an evicted pool).
        store.create_pool(pool_id="r14_retained_exit_pool", max_plugins=4)
        pool_re = mgr.get_or_create_pool("r14_retained_exit_pool")
        proc_re = _GenProc(alive=True)
        pool_re._worker_gen = 1
        pool_re._process = proc_re
        re_stop_returned = asyncio.Event()

        def _re_stop_timeout(_proc: Any, _timeout: float) -> bool:
            # Simulate join/terminate timeout leaving proc_re alive during _stop_worker_locked().
            return False

        async def _re_exit_during_drain() -> None:
            await asyncio.wait_for(re_stop_returned.wait(), timeout=2.0)
            proc_re.alive = False

        orig_re_stop_worker = pool_re._stop_worker_locked

        async def _wrapped_re_stop_worker(*, timeout: float) -> bool:
            res = await orig_re_stop_worker(timeout=timeout)
            re_stop_returned.set()
            return res

        try:
            with monkeypatch.context() as mp:
                mp.setattr(pool_re, "_terminate_process_sync", _re_stop_timeout)
                mp.setattr(pool_re, "_stop_worker_locked", _wrapped_re_stop_worker)
                try:
                    pool_re._spawn_background_task(
                        _re_exit_during_drain(),
                        name="r14-re-exit-during-drain",
                    )
                    settled_re = await pool_re.shutdown(timeout=1.0, retire=True)
                    assert settled_re is True
                    assert pool_re._process is None
                    assert pool_re._control_transport is None
                    assert pool_re._retired is True
                finally:
                    re_stop_returned.set()
                    await _reap_pool_bg(pool_re)
        finally:
            pool_re._process = None
            pool_re._control_transport = None

        # A retained worker that remains alive past drain must stay retained and unsettled.
        store.create_pool(pool_id="r14_retained_alive_pool", max_plugins=4)
        pool_ra = mgr.get_or_create_pool("r14_retained_alive_pool")
        proc_ra = _GenProc(alive=True)
        pool_ra._worker_gen = 1
        pool_ra._process = proc_ra
        try:
            with monkeypatch.context() as mp:
                mp.setattr(pool_ra, "_terminate_process_sync", lambda _p, _t: False)
                settled_ra = await pool_ra.shutdown(timeout=0.25, retire=True)
                assert settled_ra is False
                assert pool_ra._process is proc_ra
                assert pool_ra._retired is False
        finally:
            pool_ra._process = None
            pool_ra._control_transport = None

        # Protected teardown finishing during cancellable task's cancel_grace still settles
        # the pool (without ever cancelling the protected teardown task).
        store.create_pool(pool_id="r14_bg_teardown_grace_pool", max_plugins=4)
        pool_bg = mgr.get_or_create_pool("r14_bg_teardown_grace_pool")
        bg_td_entered = asyncio.Event()
        bg_helper_entered = asyncio.Event()
        bg_release_td = asyncio.Event()
        bg_td_cancelled = False
        bg_td_finished = asyncio.Event()

        async def _protected_td_body() -> None:
            nonlocal bg_td_cancelled
            bg_td_entered.set()
            try:
                await bg_release_td.wait()
                bg_td_finished.set()
            except asyncio.CancelledError:
                bg_td_cancelled = True
                raise

        async def _cancellable_triggers_td() -> None:
            bg_helper_entered.set()
            try:
                await asyncio.sleep(60.0)
            except asyncio.CancelledError:
                # Release protected teardown during cancel_grace and wait until it completes
                # before exiting this cancelled background task.
                bg_release_td.set()
                await asyncio.wait_for(bg_td_finished.wait(), timeout=1.0)
                return

        bg_td_task = asyncio.create_task(_protected_td_body(), name="r14-bg-protected-td")
        bg_helper_task: asyncio.Task[Any] | None = None
        bg_sd_task: asyncio.Task[bool] | None = None
        try:
            pool_bg._register_host_teardown_task(bg_td_task)
            bg_helper_task = pool_bg._spawn_background_task(
                _cancellable_triggers_td(),
                name="r14-bg-cancellable-helper",
            )
            await asyncio.wait_for(bg_td_entered.wait(), timeout=2.0)
            await asyncio.wait_for(bg_helper_entered.wait(), timeout=2.0)
            bg_sd_task = asyncio.create_task(
                pool_bg.shutdown(timeout=0.25, retire=True),
                name="r14-bg-shutdown-driver",
            )
            done_bg, _pending_bg = await asyncio.wait({bg_sd_task}, timeout=3.0)
            if bg_sd_task not in done_bg:
                bg_release_td.set()
                if bg_helper_task is not None and not bg_helper_task.done():
                    bg_helper_task.cancel()
                done_rec, _ = await asyncio.wait({bg_sd_task}, timeout=2.0)
                if bg_sd_task not in done_rec:
                    bg_sd_task.cancel()
                    await asyncio.gather(bg_sd_task, return_exceptions=True)
                pytest.fail("pool_bg.shutdown(timeout=0.25, retire=True) exceeded 3.0s test bound")
            settled_bg = bg_sd_task.result()
            assert bg_td_cancelled is False
            assert bg_td_finished.is_set() is True
            assert bg_td_task.done() is True
            assert bg_td_task.cancelled() is False
            assert bg_td_task.exception() is None
            assert settled_bg is True
            assert pool_bg._retired is True
        finally:
            bg_release_td.set()
            if bg_helper_task is not None and not bg_helper_task.done():
                bg_helper_task.cancel()
            if bg_sd_task is not None and not bg_sd_task.done():
                done_fin, _ = await asyncio.wait({bg_sd_task}, timeout=1.0)
                if bg_sd_task not in done_fin:
                    bg_sd_task.cancel()
                    await asyncio.gather(bg_sd_task, return_exceptions=True)
            if not bg_td_task.done():
                bg_td_task.cancel()
            await asyncio.gather(bg_td_task, return_exceptions=True)
            await _reap_pool_bg(pool_bg)

        # Cross-loop teardown/pending registration racing with pool retirement:
        # (a) registering before retirement commits keeps the pool unretired & un-evicted;
        # (b) registering after retirement hands off to SharedHostManager so shutdown_all()
        #     tracks and drains the foreign-loop teardown + pending host without orphaning;
        # (c) contending cross-thread registration while shutdown holds the final commit
        #     lock blocks until _retired=True commits and then hands off to SharedHostManager.
        mgr_ho = SharedHostManager(policy_store=store)
        store.create_pool(pool_id="r14_retire_handoff_pool", max_plugins=4)
        pool_pre = mgr_ho.get_or_create_pool("r14_retire_handoff_pool")
        mgr_race = SharedHostManager(policy_store=store)
        store.create_pool(pool_id="r14_retire_commit_race_pool", max_plugins=4)
        pool_race = mgr_race.get_or_create_pool("r14_retire_commit_race_pool")
        pre_td_release = asyncio.Event()
        pre_td_cancelled = False

        async def _pre_retire_td() -> None:
            nonlocal pre_td_cancelled
            try:
                await pre_td_release.wait()
            except asyncio.CancelledError:
                pre_td_cancelled = True
                raise

        async def _make_foreign_teardown(
            task_name: str,
        ) -> tuple[asyncio.Event, asyncio.Task[Any], list[bool]]:
            ev = asyncio.Event()
            cancelled_flag = [False]

            async def _body() -> None:
                try:
                    await ev.wait()
                except asyncio.CancelledError:
                    cancelled_flag[0] = True
                    raise

            t = asyncio.create_task(_body(), name=task_name)
            return ev, t, cancelled_flag

        late_host = SharedPluginHost(
            "r14_late_handoff_plug",
            "x:Y",
            cfg,
            pool_id="r14_retire_handoff_pool",
            pool_manager=mgr_ho,
        )
        late_host._pool = pool_pre
        race_host = SharedPluginHost(
            "r14_race_handoff_plug",
            "x:Y",
            cfg,
            pool_id="r14_retire_commit_race_pool",
            pool_manager=mgr_race,
        )
        race_host._pool = pool_race

        pre_td_task: asyncio.Task[Any] | None = None
        foreign_loop: asyncio.AbstractEventLoop | None = None
        foreign_thread: threading.Thread | None = None
        foreign_thread_started = False
        foreign_ev: asyncio.Event | None = None
        foreign_td_task: asyncio.Task[Any] | None = None
        race_td_ev: asyncio.Event | None = None
        race_td_task: asyncio.Task[Any] | None = None
        race_release_commit = threading.Event()
        reg_thread: threading.Thread | None = None
        reg_thread_started = False
        sd_race_cf: concurrent.futures.Future[bool] | None = None
        foreign_thread_timeout_err: str | None = None
        try:
            try:
                pre_td_task = asyncio.create_task(_pre_retire_td(), name="r14-pre-retire-td")
                foreign_loop = asyncio.new_event_loop()
                foreign_started = threading.Event()
                foreign_thread = threading.Thread(
                    target=lambda: (foreign_started.set(), foreign_loop.run_forever()),
                    daemon=True,
                )
                foreign_thread.start()
                foreign_thread_started = True
                assert foreign_started.wait(timeout=2.0)
                asyncio.run_coroutine_threadsafe(
                    asyncio.sleep(0, result=None),
                    foreign_loop,
                ).result(timeout=2.0)

                foreign_ev, foreign_td_task, foreign_td_cancelled = (
                    asyncio.run_coroutine_threadsafe(
                        _make_foreign_teardown("r14-foreign-late-teardown"),
                        foreign_loop,
                    ).result(timeout=2.0)
                )

                # (a) Before retirement commits: teardown on pool_pre blocks retirement & eviction.
                pool_pre._register_host_teardown_task(pre_td_task)
                assert await mgr_ho.shutdown_all(timeout=0.25) is False
                assert pre_td_cancelled is False
                assert pool_pre._retired is False
                assert mgr_ho.get_pool("r14_retire_handoff_pool") is pool_pre

                pre_td_release.set()
                await asyncio.wait_for(pre_td_task, timeout=1.0)
                assert await mgr_ho.shutdown_all(timeout=0.5) is True
                assert pool_pre._retired is True
                assert mgr_ho.get_pool("r14_retire_handoff_pool") is None

                # (b) After retirement commits: late cross-loop teardown + pending cleanup hand
                #     off directly to mgr_ho instead of being orphaned on evicted pool_pre.
                pool_pre._register_host_teardown_task(foreign_td_task)
                pool_pre._track_pending_host_cleanup(late_host)
                assert pool_pre._background_tasks == set()
                assert pool_pre._host_teardown_tasks == set()
                assert pool_pre._pending_cleanup_hosts == set()
                assert foreign_td_task in mgr_ho._host_teardown_tasks
                assert late_host in mgr_ho._pending_cleanup_hosts

                with monkeypatch.context() as mp:
                    mp.setattr(late_host.comm_manager, "shutdown", AsyncMock())
                    # While foreign-loop teardown is still in flight, shutdown_all() returns False
                    # and does not cancel the protected teardown task.
                    assert await mgr_ho.shutdown_all(timeout=0.25) is False
                    assert foreign_td_cancelled[0] is False
                    assert not foreign_td_task.done()

                    # Release foreign teardown: next shutdown_all() drains it and settles cleanly.
                    foreign_loop.call_soon_threadsafe(foreign_ev.set)
                    assert await mgr_ho.shutdown_all(timeout=1.0) is True
                    assert foreign_td_cancelled[0] is False
                    assert foreign_td_task.done() is True
                    assert late_host._shutdown_completed is True
                    assert mgr_ho._host_teardown_tasks == set()
                    assert mgr_ho._pending_cleanup_hosts == set()

                # (c) Real cross-thread contention on _background_tasks_lock between final
                #     settlement check and writing _retired = True.
                race_td_ev, race_td_task, _race_td_cancelled = (
                    asyncio.run_coroutine_threadsafe(
                        _make_foreign_teardown("r14-foreign-race-teardown"),
                        foreign_loop,
                    ).result(timeout=2.0)
                )
                race_entered_commit = threading.Event()
                race_reg_done = threading.Event()

                class _ContentionTrackingLock:
                    def __init__(self) -> None:
                        self._inner = threading.Lock()
                        self.contended = threading.Event()
                        self.contender_tid: int | None = None

                    def __enter__(self) -> bool:
                        if threading.get_ident() == self.contender_tid:
                            if not self._inner.acquire(blocking=False):
                                self.contended.set()
                                self._inner.acquire()
                            return True
                        self._inner.acquire()
                        return True

                    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
                        self._inner.release()

                class _CommitPauseSet(set):
                    def __bool__(self) -> bool:
                        if not race_entered_commit.is_set():
                            race_entered_commit.set()
                            race_release_commit.wait(timeout=2.0)
                        return len(self) > 0

                track_lock = _ContentionTrackingLock()
                pool_race._background_tasks_lock = track_lock  # type: ignore[assignment]
                pool_race._pending_cleanup_hosts = _CommitPauseSet()
                handed_off_hosts: list[SharedPluginHost] = []
                orig_mgr_race_track = mgr_race._track_pending_host_cleanup

                def _spy_mgr_race_track(h: SharedPluginHost) -> None:
                    handed_off_hosts.append(h)
                    orig_mgr_race_track(h)

                with monkeypatch.context() as mp:
                    mp.setattr(race_host.comm_manager, "shutdown", AsyncMock())
                    mp.setattr(mgr_race, "_track_pending_host_cleanup", _spy_mgr_race_track)
                    sd_race_cf = asyncio.run_coroutine_threadsafe(
                        mgr_race.shutdown_all(timeout=0.5),
                        foreign_loop,
                    )
                    assert await asyncio.to_thread(race_entered_commit.wait, 2.0)

                    def _contend_register() -> None:
                        track_lock.contender_tid = threading.get_ident()
                        assert race_td_task is not None
                        pool_race._register_host_teardown_task(race_td_task)
                        pool_race._track_pending_host_cleanup(race_host)
                        race_reg_done.set()

                    reg_thread = threading.Thread(target=_contend_register, daemon=True)
                    reg_thread.start()
                    reg_thread_started = True
                    # Only release retirement commit AFTER reg_thread fails a non-blocking acquire
                    # on _background_tasks_lock (deterministic proof of live lock contention).
                    assert await asyncio.to_thread(track_lock.contended.wait, 2.0)
                    assert not race_reg_done.is_set()

                    race_release_commit.set()
                    assert await asyncio.to_thread(race_reg_done.wait, 2.0)
                    reg_thread.join(timeout=2.0)
                    assert not reg_thread.is_alive()
                    # Wait for shutdown_all() to finish; registration must have waited for commit
                    # and handed off to mgr_race without stranding anything on evicted pool_race.
                    # Observe manager handoff directly rather than assuming race_host stayed
                    # uncleaned if retry_pending_host_cleanups ran after reg_thread handed off.
                    sd_race_res = await asyncio.to_thread(sd_race_cf.result, 3.0)
                    assert isinstance(sd_race_res, bool)
                    assert pool_race._retired is True
                    assert mgr_race.get_pool("r14_retire_commit_race_pool") is None
                    assert pool_race._background_tasks == set()
                    assert pool_race._host_teardown_tasks == set()
                    assert len(pool_race._pending_cleanup_hosts) == 0
                    assert race_td_task in mgr_race._host_teardown_tasks
                    assert race_host in handed_off_hosts

                    assert await mgr_race.shutdown_all(timeout=0.05) is False
                    foreign_loop.call_soon_threadsafe(race_td_ev.set)
                    assert await mgr_race.shutdown_all(timeout=1.0) is True
                    assert race_td_task.done() is True
                    assert race_host._shutdown_completed is True
                    assert mgr_race._host_teardown_tasks == set()
                    assert mgr_race._pending_cleanup_hosts == set()
            finally:
                race_release_commit.set()
                pre_td_release.set()
                if pre_td_task is not None:
                    if not pre_td_task.done():
                        pre_td_task.cancel()
                    await asyncio.gather(pre_td_task, return_exceptions=True)
                if reg_thread_started and reg_thread is not None and reg_thread.is_alive():
                    reg_thread.join(timeout=2.0)
                if foreign_thread_started:
                    if foreign_loop is not None and not foreign_loop.is_closed():
                        if foreign_ev is not None:
                            try:
                                foreign_loop.call_soon_threadsafe(foreign_ev.set)
                            except RuntimeError:
                                pass
                        if race_td_ev is not None:
                            try:
                                foreign_loop.call_soon_threadsafe(race_td_ev.set)
                            except RuntimeError:
                                pass
                        if sd_race_cf is not None and not sd_race_cf.done():
                            try:
                                sd_race_cf.result(timeout=2.0)
                            except Exception:
                                pass
                        for f_task in (foreign_td_task, race_td_task):
                            if f_task is not None and not f_task.done():
                                try:
                                    asyncio.run_coroutine_threadsafe(
                                        asyncio.wait_for(asyncio.shield(f_task), timeout=1.0),
                                        foreign_loop,
                                    ).result(timeout=2.0)
                                except Exception:
                                    pass
                        try:
                            foreign_loop.call_soon_threadsafe(foreign_loop.stop)
                        except RuntimeError:
                            pass
                    if foreign_thread is not None:
                        foreign_thread.join(timeout=2.0)
                        if foreign_thread.is_alive():
                            foreign_thread_timeout_err = (
                                "foreign_loop thread did not exit within 2.0s during teardown"
                            )
                        elif foreign_loop is not None and not foreign_loop.is_closed():
                            foreign_loop.close()
                elif foreign_loop is not None and not foreign_loop.is_closed():
                    foreign_loop.close()
        finally:
            late_host.transport.close()
            race_host.transport.close()
            await _reap_pool_bg(pool_pre)
            await _reap_pool_bg(pool_race)
        if foreign_thread_timeout_err is not None:
            pytest.fail(foreign_thread_timeout_err)

        # 10k. SharedHostManager.shutdown_all() honors positive small timeouts without bumping
        #      to 200ms, shares one deadline across teardown drain and pending host retries
        #      (so teardowns registered mid-retry still get remaining budget), and gates/tracks
        #      in-flight SharedPluginHost.start() calls before comm_manager.start().
        mgr_small = SharedHostManager(policy_store=store)
        small_td_release = asyncio.Event()
        small_td_entered = asyncio.Event()

        async def _small_budget_td() -> None:
            small_td_entered.set()
            await small_td_release.wait()

        small_td_task = asyncio.create_task(_small_budget_td(), name="r14-small-budget-td")
        small_sd_task: asyncio.Task[bool] | None = None
        try:
            await asyncio.wait_for(small_td_entered.wait(), timeout=2.0)
            mgr_small._register_host_teardown_task(small_td_task)
            t0_small = time.monotonic()
            small_sd_task = asyncio.create_task(
                mgr_small.shutdown_all(timeout=0.05),
                name="r14-small-budget-shutdown",
            )
            done_small, _pending_small = await asyncio.wait({small_sd_task}, timeout=2.0)
            elapsed_small = time.monotonic() - t0_small
            if small_sd_task not in done_small:
                small_td_release.set()
                done_small_rec, _ = await asyncio.wait({small_sd_task}, timeout=2.0)
                if small_sd_task not in done_small_rec:
                    small_sd_task.cancel()
                    await asyncio.gather(small_sd_task, return_exceptions=True)
                pytest.fail("mgr_small.shutdown_all(timeout=0.05) exceeded 2.0s test bound")
            settled_small = small_sd_task.result()
            assert settled_small is False
            assert elapsed_small < 0.18, (
                f"expected 50ms manager drain budget (not 200ms floor), took {elapsed_small:.3f}s"
            )
            assert not small_td_task.done()
            assert not small_td_task.cancelled()
            small_td_release.set()
            assert await mgr_small.shutdown_all(timeout=0.5) is True
            assert small_td_task.done() is True
        finally:
            small_td_release.set()
            if small_sd_task is not None and not small_sd_task.done():
                done_small_fin, _ = await asyncio.wait({small_sd_task}, timeout=1.0)
                if small_sd_task not in done_small_fin:
                    small_sd_task.cancel()
                    await asyncio.gather(small_sd_task, return_exceptions=True)
            if not small_td_task.done():
                small_td_task.cancel()
            await asyncio.gather(small_td_task, return_exceptions=True)

        mgr_mid = SharedHostManager(policy_store=store)
        host_mid_a = SharedPluginHost(
            "r14_mid_a",
            "x:Y",
            cfg,
            pool_id="r14_gen_pin_pool",
            pool_manager=mgr_mid,
        )
        mid_td_done = asyncio.Event()
        mid_td_task: asyncio.Task[Any] | None = None

        async def _mid_b_teardown() -> None:
            await asyncio.sleep(0.02)
            mid_td_done.set()

        orig_mid_a_shutdown = host_mid_a._shutdown_with_result

        async def _mid_a_spawns_b(*, timeout: float = 5.0) -> dict[str, Any] | None:
            nonlocal mid_td_task
            mid_td_task = asyncio.create_task(_mid_b_teardown(), name="r14-mid-b-teardown")
            mgr_mid._register_host_teardown_task(mid_td_task)
            return await orig_mid_a_shutdown(timeout=timeout)

        try:
            mgr_mid._track_pending_host_cleanup(host_mid_a)
            with monkeypatch.context() as mp:
                mp.setattr(host_mid_a.comm_manager, "shutdown", AsyncMock())
                mp.setattr(host_mid_a, "_shutdown_with_result", _mid_a_spawns_b)
                settled_mid = await mgr_mid.shutdown_all(timeout=1.0)
                assert settled_mid is True
                assert host_mid_a._shutdown_completed is True
                assert mid_td_task is not None and mid_td_task.done() is True
                assert mid_td_done.is_set() is True
                assert mgr_mid._host_teardown_tasks == set()
                assert mgr_mid._pending_cleanup_hosts == set()
        finally:
            if mid_td_task is not None and not mid_td_task.done():
                mid_td_task.cancel()
                await asyncio.gather(mid_td_task, return_exceptions=True)
            host_mid_a.transport.close()

        mgr_gate = SharedHostManager(policy_store=store)
        store.create_pool(pool_id="r14_shutdown_gate_pool", max_plugins=4)
        host_inflight = SharedPluginHost(
            "r14_inflight_gate_plug",
            "x:Y",
            cfg,
            pool_id="r14_shutdown_gate_pool",
            pool_manager=mgr_gate,
        )
        host_post_gate = SharedPluginHost(
            "r14_post_gate_plug",
            "x:Y",
            cfg,
            pool_id="r14_shutdown_gate_pool",
            pool_manager=mgr_gate,
        )
        gate_policy_entered = threading.Event()
        gate_policy_release = threading.Event()
        orig_gate_get_pool = store.get_pool

        def _paused_gate_get_pool(pid: str):
            if pid == "r14_shutdown_gate_pool":
                gate_policy_entered.set()
                gate_policy_release.wait(timeout=3.0)
            return orig_gate_get_pool(pid)

        post_comm_started = False

        async def _fail_if_post_comm_starts() -> None:
            nonlocal post_comm_started
            post_comm_started = True

        inflight_start_task: asyncio.Task[Any] | None = None
        try:
            with monkeypatch.context() as mp:
                mp.setattr(store, "get_pool", _paused_gate_get_pool)
                mp.setattr(host_inflight.comm_manager, "start", AsyncMock())
                mp.setattr(host_inflight.comm_manager, "prepare_startup_wait", AsyncMock())
                mp.setattr(host_inflight.comm_manager, "shutdown", AsyncMock())
                mp.setattr(host_post_gate.comm_manager, "start", _fail_if_post_comm_starts)

                inflight_start_task = asyncio.create_task(
                    host_inflight.start(startup_timeout=5.0),
                    name="r14-inflight-gate-start",
                )
                assert await asyncio.to_thread(gate_policy_entered.wait, 2.0)

                # While host_inflight.start() is paused pre-pool after comm_manager.start(),
                # shutdown_all() must NOT report settled=True.
                assert await mgr_gate.shutdown_all(timeout=0.05) is False
                assert mgr_gate.is_shutting_down() is True

                # New startups arriving after shutdown_all() began must be rejected BEFORE
                # opening comm_manager.
                with pytest.raises(PluginLifecycleError, match="shutting down"):
                    await host_post_gate.start(startup_timeout=5.0)
                assert post_comm_started is False

                # Once policy precheck returns, in-flight startup aborts cleanly without
                # creating a pool or spawning a worker, and retry shutdown_all() settles.
                gate_policy_release.set()
                with pytest.raises(PluginLifecycleError, match="shutting down"):
                    await asyncio.wait_for(inflight_start_task, timeout=2.0)
                assert mgr_gate.list_pools() == []
                assert host_inflight._local_resources_cleaned is True
                assert await mgr_gate.shutdown_all(timeout=1.0) is True
                assert mgr_gate._active_startups == set()
                assert mgr_gate._host_teardown_tasks == set()

                # In-process server restart calls settle_retiring_pools() before reopen()
                # so already-drained retiring pools are evicted while still-busy pools stay retained.
                mgr_gate.reopen()
                assert mgr_gate.is_shutting_down() is False
                reopened_pool = mgr_gate.get_or_create_pool("r14_shutdown_gate_pool")
                assert reopened_pool.pool_id == "r14_shutdown_gate_pool"
        finally:
            gate_policy_release.set()
            if inflight_start_task is not None and not inflight_start_task.done():
                inflight_start_task.cancel()
                await asyncio.gather(inflight_start_task, return_exceptions=True)
            host_inflight.transport.close()
            host_post_gate.transport.close()

        # 10l. (a) Startup config fingerprint recording respects startup deadline (fencing
        #          late commits), re-checks shutdown abort, and rejects if tenant exited;
        #      (b) pool shutdown cancelling admit_task raises PluginLifecycleError (not
        #          CancelledError), while real caller cancel propagates CancelledError;
        #      (c) settle_retiring_pools() is non-blocking before reopen(), and pools that
        #          finish draining after reopen() are automatically retired & replaced on
        #          subsequent get_or_create_pool().
        from plugin.core.config_locking import get_plugin_update_lock

        mgr_fp = SharedHostManager(policy_store=store)
        store.create_pool(pool_id="r14_fp_abort_pool", max_plugins=4)
        host_fp = SharedPluginHost(
            "r14_fp_abort_plug",
            "x:Y",
            cfg,
            pool_id="r14_fp_abort_pool",
            pool_manager=mgr_fp,
        )
        fp_entered = threading.Event()
        fp_release = threading.Event()

        def _paused_record_fp(_fp: str, *_args: Any, **_kwargs: Any) -> bool:
            fp_entered.set()
            fp_release.wait(timeout=3.0)
            return True

        fp_start_task: asyncio.Task[Any] | None = None
        try:
            pool_fp = mgr_fp.get_or_create_pool("r14_fp_abort_pool")
            with monkeypatch.context() as mp:
                mp.setattr(host_fp.comm_manager, "start", AsyncMock())
                mp.setattr(host_fp.comm_manager, "prepare_startup_wait", AsyncMock())
                mp.setattr(host_fp.comm_manager, "shutdown", AsyncMock())
                mp.setattr(
                    host_fp.comm_manager,
                    "wait_for_startup",
                    AsyncMock(return_value={"status": "ready", "config_fingerprint": "fp-123"}),
                )
                mp.setattr(host_fp, "_prepare_startup_config_snapshot", lambda: ({}, 1, "fp-123"))
                mp.setattr(host_fp, "_record_startup_config_fingerprint_sync", _paused_record_fp)
                mp.setattr(host_fp, "_tenant_is_alive", lambda: not host_fp._stopped)
                mp.setattr(
                    pool_fp,
                    "load_tenant",
                    AsyncMock(return_value={"success": True}),
                )

                fp_start_task = asyncio.create_task(
                    host_fp.start(startup_timeout=5.0),
                    name="r14-fp-abort-start",
                )
                assert await asyncio.to_thread(fp_entered.wait, 2.0)
                assert await mgr_fp.shutdown_all(timeout=0.05) is False
                fp_release.set()
                with pytest.raises(PluginLifecycleError, match="shutting down"):
                    await asyncio.wait_for(fp_start_task, timeout=2.0)
                assert host_fp.last_startup_ms is None
                assert await mgr_fp.shutdown_all(timeout=1.0) is True
        finally:
            fp_release.set()
            if fp_start_task is not None and not fp_start_task.done():
                fp_start_task.cancel()
                await asyncio.gather(fp_start_task, return_exceptions=True)
            host_fp.transport.close()

        # (a2) Fingerprint wait exceeding startup deadline times out and fences late lock commit;
        #      synchronize deterministically on the real recorder thread enter/exit.
        mgr_fp_to = SharedHostManager(policy_store=store)
        host_fp_to = SharedPluginHost(
            "r14_fp_timeout_plug",
            "x:Y",
            cfg,
            pool_id="r14_fp_abort_pool",
            pool_manager=mgr_fp_to,
        )
        fp_lock_held = threading.Event()
        fp_lock_release = threading.Event()
        fp_rec_entered = threading.Event()
        fp_rec_exited = threading.Event()
        orig_fp_rec = host_fp_to._record_startup_config_fingerprint_sync

        def _hold_fp_update_lock() -> None:
            with get_plugin_update_lock("r14_fp_timeout_plug"):
                fp_lock_held.set()
                fp_lock_release.wait(timeout=3.0)

        def _wrapped_fp_rec(fp_val: str, **kwargs: Any) -> bool:
            fp_rec_entered.set()
            try:
                return orig_fp_rec(fp_val, **kwargs)
            finally:
                fp_rec_exited.set()

        fp_lock_thread = threading.Thread(target=_hold_fp_update_lock, daemon=True)
        fp_lock_thread_started = False
        fp_to_start_task: asyncio.Task[Any] | None = None
        try:
            fp_lock_thread.start()
            fp_lock_thread_started = True
            assert await asyncio.to_thread(fp_lock_held.wait, 2.0)
            pool_fp_to = mgr_fp_to.get_or_create_pool("r14_fp_abort_pool")
            with monkeypatch.context() as mp:
                mp.setattr(host_fp_to.comm_manager, "start", AsyncMock())
                mp.setattr(host_fp_to.comm_manager, "prepare_startup_wait", AsyncMock())
                mp.setattr(host_fp_to.comm_manager, "shutdown", AsyncMock())
                mp.setattr(
                    host_fp_to.comm_manager,
                    "wait_for_startup",
                    AsyncMock(return_value={"status": "ready", "config_fingerprint": "fp-stale"}),
                )
                mp.setattr(host_fp_to, "_prepare_startup_config_snapshot", lambda: ({}, 1, "fp-stale"))
                mp.setattr(host_fp_to, "_tenant_is_alive", lambda: not host_fp_to._stopped)
                mp.setattr(host_fp_to, "_record_startup_config_fingerprint_sync", _wrapped_fp_rec)
                mp.setattr(pool_fp_to, "load_tenant", AsyncMock(return_value={"success": True}))
                fp_to_start_task = asyncio.create_task(
                    host_fp_to.start(startup_timeout=0.15),
                    name="r14-fp-timeout-start",
                )
                assert await asyncio.to_thread(fp_rec_entered.wait, 2.0)
                with pytest.raises(PluginLifecycleError, match="timed out"):
                    await asyncio.wait_for(fp_to_start_task, timeout=2.0)
            fp_lock_release.set()
            await asyncio.to_thread(fp_lock_thread.join, 2.0)
            assert not fp_lock_thread.is_alive()
            assert await asyncio.to_thread(fp_rec_exited.wait, 2.0)
            assert host_fp_to.applied_config_fingerprint is None
            assert host_fp_to.last_startup_ms is None
        finally:
            fp_lock_release.set()
            if fp_to_start_task is not None and not fp_to_start_task.done():
                fp_to_start_task.cancel()
                await asyncio.gather(fp_to_start_task, return_exceptions=True)
            if fp_lock_thread_started and fp_lock_thread.is_alive():
                fp_lock_thread.join(timeout=2.0)
            host_fp_to.transport.close()

        # (a2b) Fence check & fingerprint write are serialized under _startup_fingerprint_lock:
        #       even if a late abort fences right as the worker commits inside the lock, the
        #       aborted host ends with applied_config_fingerprint is None.
        host_fp_race = SharedPluginHost(
            "r14_fp_race_plug",
            "x:Y",
            cfg,
            pool_id="r14_fp_abort_pool",
            pool_manager=mgr_fp_to,
        )
        try:
            race_fence = threading.Event()
            race_entered_lock = threading.Event()
            race_release_lock = threading.Event()
            race_abort_started = threading.Event()
            race_abort_done = threading.Event()
            orig_fp_lock = host_fp_race._startup_fingerprint_lock

            class _PausingFpLock:
                def __enter__(self) -> None:
                    orig_fp_lock.acquire()
                    if not race_entered_lock.is_set():
                        race_entered_lock.set()
                        race_release_lock.wait(timeout=2.0)

                def __exit__(self, *_exc: Any) -> None:
                    orig_fp_lock.release()

            host_fp_race._config_rev = 1
            host_fp_race._arm_startup_fingerprint_fence(
                race_fence,
                deadline=time.monotonic() + 5.0,
            )
            host_fp_race._startup_fingerprint_lock = _PausingFpLock()  # type: ignore[assignment]

            def _run_abort_fence() -> None:
                race_abort_started.set()
                host_fp_race._abort_startup_fingerprint_fence(race_fence, mark_aborted=True)
                race_abort_done.set()

            fp_worker_fut = asyncio.to_thread(
                host_fp_race._record_startup_config_fingerprint_sync,
                "fp-raced",
                fence=race_fence,
                deadline=time.monotonic() + 5.0,
            )
            fp_worker_task = asyncio.create_task(fp_worker_fut, name="r14-fp-lock-race-worker")
            assert await asyncio.to_thread(race_entered_lock.wait, 2.0)
            abort_thread = threading.Thread(target=_run_abort_fence, daemon=True)
            abort_thread.start()
            assert await asyncio.to_thread(race_abort_started.wait, 2.0)
            # While worker holds _startup_fingerprint_lock, abort blocks (mutual exclusion).
            assert not race_abort_done.wait(timeout=0.05)
            race_release_lock.set()
            await asyncio.wait_for(fp_worker_task, timeout=2.0)
            await asyncio.to_thread(abort_thread.join, 2.0)
            assert race_abort_done.is_set()
            assert host_fp_race.applied_config_fingerprint is None
            assert host_fp_race.applied_config_loaded_at is None
        finally:
            race_release_lock.set()
            host_fp_race.transport.close()

        # (a3a) Tenant exiting BEFORE the first _tenant_is_alive() check (after emitting ready)
        #       must still raise PluginLifecycleError and trigger rollback instead of returning ready.
        mgr_fp_dead0 = SharedHostManager(policy_store=store)
        host_fp_dead0 = SharedPluginHost(
            "r14_fp_dead0_plug",
            "x:Y",
            cfg,
            pool_id="r14_fp_abort_pool",
            pool_manager=mgr_fp_dead0,
        )
        try:
            pool_fp_dead0 = mgr_fp_dead0.get_or_create_pool("r14_fp_abort_pool")
            with monkeypatch.context() as mp:
                mp.setattr(host_fp_dead0.comm_manager, "start", AsyncMock())
                mp.setattr(host_fp_dead0.comm_manager, "prepare_startup_wait", AsyncMock())
                mp.setattr(host_fp_dead0.comm_manager, "shutdown", AsyncMock())
                mp.setattr(
                    host_fp_dead0.comm_manager,
                    "wait_for_startup",
                    AsyncMock(return_value={"status": "ready", "config_fingerprint": "fp-dead0"}),
                )
                mp.setattr(host_fp_dead0, "_prepare_startup_config_snapshot", lambda: ({}, 1, "fp-dead0"))
                mp.setattr(host_fp_dead0, "_tenant_is_alive", lambda: False)
                mp.setattr(pool_fp_dead0, "load_tenant", AsyncMock(return_value={"success": True}))
                with pytest.raises(PluginLifecycleError, match="exited before startup completed"):
                    await asyncio.wait_for(host_fp_dead0.start(startup_timeout=2.0), timeout=2.0)
                assert host_fp_dead0.applied_config_fingerprint is None
                assert host_fp_dead0.last_startup_ms is None
                assert host_fp_dead0._local_resources_cleaned is True
        finally:
            host_fp_dead0.transport.close()

        # (a3) Tenant exiting during fingerprint recording (without manager shutdown) aborts
        #      instead of returning stale ready.
        mgr_fp_dead = SharedHostManager(policy_store=store)
        host_fp_dead = SharedPluginHost(
            "r14_fp_dead_plug",
            "x:Y",
            cfg,
            pool_id="r14_fp_abort_pool",
            pool_manager=mgr_fp_dead,
        )
        fp_dead_alive = [True]

        def _kill_tenant_during_fp(_fp: str, *_args: Any, **_kwargs: Any) -> bool:
            fp_dead_alive[0] = False
            return True

        try:
            pool_fp_dead = mgr_fp_dead.get_or_create_pool("r14_fp_abort_pool")
            with monkeypatch.context() as mp:
                mp.setattr(host_fp_dead.comm_manager, "start", AsyncMock())
                mp.setattr(host_fp_dead.comm_manager, "prepare_startup_wait", AsyncMock())
                mp.setattr(host_fp_dead.comm_manager, "shutdown", AsyncMock())
                mp.setattr(
                    host_fp_dead.comm_manager,
                    "wait_for_startup",
                    AsyncMock(return_value={"status": "ready", "config_fingerprint": "fp-dead"}),
                )
                mp.setattr(host_fp_dead, "_prepare_startup_config_snapshot", lambda: ({}, 1, "fp-dead"))
                mp.setattr(
                    host_fp_dead,
                    "_record_startup_config_fingerprint_sync",
                    _kill_tenant_during_fp,
                )
                mp.setattr(host_fp_dead, "_tenant_is_alive", lambda: fp_dead_alive[0])
                mp.setattr(pool_fp_dead, "load_tenant", AsyncMock(return_value={"success": True}))
                with pytest.raises(PluginLifecycleError, match="exited before startup completed"):
                    await asyncio.wait_for(host_fp_dead.start(startup_timeout=2.0), timeout=2.0)
                assert host_fp_dead.last_startup_ms is None
                assert host_fp_dead._local_resources_cleaned is True
        finally:
            host_fp_dead.transport.close()

        # (a4) Caller cancel racing with fingerprint thread completion is never swallowed into
        #      ready (synchronizing on the actual inner Future completion point); late
        #      fingerprint completion past absolute deadline returns False without writing
        #      (verified before outer rollback clears it); in-budget completion keeps
        #      fingerprint and cleans up global sender state.
        mgr_fp_can = SharedHostManager(policy_store=store)
        host_fp_can = SharedPluginHost(
            "r14_fp_cancel_plug",
            "x:Y",
            cfg,
            pool_id="r14_fp_abort_pool",
            pool_manager=mgr_fp_can,
        )
        can_entered = threading.Event()
        can_release = threading.Event()
        orig_can_fp = host_fp_can._record_startup_config_fingerprint_sync

        def _paused_can_fp(fp_val: str, **kwargs: Any) -> bool:
            can_entered.set()
            can_release.wait(timeout=3.0)
            return orig_can_fp(fp_val, **kwargs)

        inner_fp_futs: list[asyncio.Future[Any]] = []
        cancel_results: list[tuple[bool, bool, bool]] = []
        orig_to_thread_can = asyncio.to_thread
        can_start_task: asyncio.Task[Any] | None = None

        def _cancel_after_inner_done(done_fut: asyncio.Future[Any]) -> None:
            assert can_start_task is not None
            inner_was_done = done_fut.done() and not done_fut.cancelled()
            outer_not_done = not can_start_task.done()
            cancelled_ok = can_start_task.cancel()
            cancel_results.append((inner_was_done, outer_not_done, cancelled_ok))

        def _spy_to_thread_can(fn: Any, /, *args: Any, **kwargs: Any) -> Any:
            coro = orig_to_thread_can(fn, *args, **kwargs)
            if fn == _paused_can_fp:
                fut = asyncio.ensure_future(coro)
                # Register BEFORE start() awaits fut so cancel runs after fut is
                # already done and before can_start_task.__wakeup resumes start().
                fut.add_done_callback(_cancel_after_inner_done)
                inner_fp_futs.append(fut)
                return fut
            return coro

        try:
            pool_fp_can = mgr_fp_can.get_or_create_pool("r14_fp_abort_pool")
            with monkeypatch.context() as mp:
                mp.setattr(asyncio, "to_thread", _spy_to_thread_can)
                mp.setattr(host_fp_can.comm_manager, "start", AsyncMock())
                mp.setattr(host_fp_can.comm_manager, "prepare_startup_wait", AsyncMock())
                mp.setattr(host_fp_can.comm_manager, "shutdown", AsyncMock())
                mp.setattr(
                    host_fp_can.comm_manager,
                    "wait_for_startup",
                    AsyncMock(return_value={"status": "ready", "config_fingerprint": "fp-can"}),
                )
                mp.setattr(host_fp_can, "_prepare_startup_config_snapshot", lambda: ({}, 1, "fp-can"))
                mp.setattr(host_fp_can, "_tenant_is_alive", lambda: not host_fp_can._stopped)
                mp.setattr(host_fp_can, "_record_startup_config_fingerprint_sync", _paused_can_fp)
                mp.setattr(pool_fp_can, "load_tenant", AsyncMock(return_value={"success": True}))
                can_start_task = asyncio.create_task(
                    host_fp_can.start(startup_timeout=5.0),
                    name="r14-fp-cancel-race",
                )
                assert await orig_to_thread_can(can_entered.wait, 2.0)
                assert len(inner_fp_futs) == 1
                can_release.set()
                with pytest.raises(asyncio.CancelledError):
                    await asyncio.wait_for(can_start_task, timeout=2.0)
                assert cancel_results == [(True, True, True)]
                assert host_fp_can.applied_config_fingerprint is None
                assert host_fp_can.last_startup_ms is None
                assert host_fp_can._local_resources_cleaned is True
        finally:
            can_release.set()
            if can_start_task is not None and not can_start_task.done():
                can_start_task.cancel()
                await asyncio.gather(can_start_task, return_exceptions=True)
            host_fp_can.transport.close()

        # (a4b) Startup handshake wait_for_startup() racing with caller cancel when
        #       _startup_ready completes on the same turn still propagates CancelledError
        #       and executes startup rollback instead of returning ready.
        host_hs_can = SharedPluginHost(
            "r14_hs_cancel_plug",
            "x:Y",
            cfg,
            pool_id="r14_fp_abort_pool",
            pool_manager=mgr_fp_can,
        )
        host_hs_ok = SharedPluginHost(
            "r14_hs_ok_plug",
            "x:Y",
            cfg,
            pool_id="r14_fp_abort_pool",
            pool_manager=mgr_fp_can,
        )
        hs_can_task: asyncio.Task[Any] | None = None
        hs_ok_task: asyncio.Task[Any] | None = None
        try:
            pool_hs = mgr_fp_can.get_or_create_pool("r14_fp_abort_pool")
            with monkeypatch.context() as mp:
                mp.setattr(host_hs_can.comm_manager, "start", AsyncMock())
                mp.setattr(host_hs_can.comm_manager, "shutdown", AsyncMock())
                mp.setattr(host_hs_can, "_prepare_startup_config_snapshot", lambda: ({}, 1, "fp-hs"))
                mp.setattr(host_hs_can, "_tenant_is_alive", lambda: not host_hs_can._stopped)
                mp.setattr(pool_hs, "load_tenant", AsyncMock(return_value={"success": True}))
                hs_can_task = asyncio.create_task(
                    host_hs_can.start(startup_timeout=5.0),
                    name="r14-hs-cancel-race",
                )
                for _ in range(50):
                    ev_hs = host_hs_can.comm_manager._startup_ready
                    if ev_hs is not None and getattr(ev_hs, "_waiters", None):
                        break
                    await asyncio.sleep(0.01)
                ev_hs = host_hs_can.comm_manager._startup_ready
                assert ev_hs is not None and getattr(ev_hs, "_waiters", None)
                hs_waiter = next(iter(ev_hs._waiters))
                host_hs_can.comm_manager._startup_result = {
                    "success": True,
                    "data": {"status": "ready"},
                }
                # Resolve _startup_ready synchronously, verify the inner waiter Future is
                # already done while hs_can_task has not resumed yet, then cancel in the
                # same event-loop turn before hs_can_task.__wakeup runs.
                ev_hs.set()
                assert hs_waiter.done() and not hs_waiter.cancelled()
                assert not hs_can_task.done()
                assert hs_can_task.cancel() is True
                with pytest.raises(asyncio.CancelledError):
                    await asyncio.wait_for(hs_can_task, timeout=2.0)
                assert host_hs_can.last_startup_ms is None
                assert host_hs_can._local_resources_cleaned is True

            # Non-cancelled handshake still returns ready normally.
            with monkeypatch.context() as mp:
                mp.setattr(host_hs_ok.comm_manager, "start", AsyncMock())
                mp.setattr(host_hs_ok.comm_manager, "shutdown", AsyncMock())
                mp.setattr(host_hs_ok, "_prepare_startup_config_snapshot", lambda: ({}, 1, "fp-hs-ok"))
                mp.setattr(host_hs_ok, "_tenant_is_alive", lambda: not host_hs_ok._stopped)
                mp.setattr(pool_hs, "load_tenant", AsyncMock(return_value={"success": True}))
                hs_ok_task = asyncio.create_task(
                    host_hs_ok.start(startup_timeout=5.0),
                    name="r14-hs-ok",
                )
                for _ in range(50):
                    ev_ok = host_hs_ok.comm_manager._startup_ready
                    if ev_ok is not None and getattr(ev_ok, "_waiters", None):
                        break
                    await asyncio.sleep(0.01)
                ev_ok = host_hs_ok.comm_manager._startup_ready
                assert ev_ok is not None
                host_hs_ok.comm_manager._startup_result = {
                    "success": True,
                    "data": {"status": "ready"},
                }
                ev_ok.set()
                res_hs_ok = await asyncio.wait_for(hs_ok_task, timeout=2.0)
                assert isinstance(res_hs_ok, dict) and res_hs_ok.get("status") == "ready"
                assert host_hs_ok.last_startup_ms is not None
        finally:
            for t_hs in (hs_can_task, hs_ok_task):
                if t_hs is not None and not t_hs.done():
                    t_hs.cancel()
                    await asyncio.gather(t_hs, return_exceptions=True)
            for h_hs in (host_hs_can, host_hs_ok):
                _plugin_state.remove_downlink_sender(
                    h_hs.plugin_id,
                    expected_sender=h_hs.comm_manager.send_plugin_response,
                    host_instance_id=h_hs._host_instance_id,
                )
            host_hs_can.transport.close()
            host_hs_ok.transport.close()

        # (a4c) Startup config snapshot read respects startup_timeout deadline without
        #       blocking on a held plugin config lock, reports lifecycle-recognized startup
        #       timeout (504) while preserving stage detail in __cause__, does not mutate
        #       host state or initialize runtime config files on disk when finishing late,
        #       keeps ordinary config parse errors as non-timeout startup failures, and
        #       still succeeds in-budget when no runtime config exists on disk yet.
        from plugin.core.plugin_layout import resolve_plugin_layout
        from plugin.server.application.plugins.lifecycle_service import _is_startup_timeout_error

        snap_dir = tmp_path / "r14_snap_fresh_plug"
        snap_dir.mkdir(parents=True, exist_ok=True)
        snap_manifest = snap_dir / "plugin.toml"
        snap_manifest.write_text(
            '[plugin]\nid = "r14_snap_timeout_plug"\nname = "r14_snap"\nentry = "x:Y"\n',
            encoding="utf-8",
        )
        snap_layout = resolve_plugin_layout("r14_snap_timeout_plug", snap_dir)
        assert not snap_layout.config_path.exists()

        host_snap_to = SharedPluginHost(
            "r14_snap_timeout_plug",
            "x:Y",
            snap_manifest,
            pool_id="r14_fp_abort_pool",
            pool_manager=mgr_fp_can,
        )
        snap_lock_held = threading.Event()
        snap_lock_release = threading.Event()
        snap_entered = threading.Event()
        snap_exited = threading.Event()
        snap_results: list[tuple[bool, Any]] = []
        orig_snap_fn = host_snap_to._prepare_startup_config_snapshot

        def _hold_snap_update_lock() -> None:
            with get_plugin_update_lock("r14_snap_timeout_plug"):
                snap_lock_held.set()
                snap_lock_release.wait(timeout=3.0)

        def _wrapped_snap_fn() -> tuple[dict[str, Any], int, str | None]:
            snap_entered.set()
            try:
                res = orig_snap_fn()
                snap_results.append((True, res))
                return res
            except BaseException as exc:
                snap_results.append((False, exc))
                raise
            finally:
                snap_exited.set()

        snap_lock_thread = threading.Thread(target=_hold_snap_update_lock, daemon=True)
        snap_lock_started = False
        snap_start_task: asyncio.Task[Any] | None = None
        host_snap_err = SharedPluginHost(
            "r14_snap_parse_err_plug",
            "x:Y",
            snap_manifest,
            pool_id="r14_fp_abort_pool",
            pool_manager=mgr_fp_can,
        )
        host_snap_ok = SharedPluginHost(
            "r14_snap_ok_plug",
            "x:Y",
            snap_manifest,
            pool_id="r14_fp_abort_pool",
            pool_manager=mgr_fp_can,
        )
        try:
            snap_lock_thread.start()
            snap_lock_started = True
            assert await asyncio.to_thread(snap_lock_held.wait, 2.0)
            with monkeypatch.context() as mp:
                mp.setattr(host_snap_to.comm_manager, "start", AsyncMock())
                mp.setattr(host_snap_to.comm_manager, "prepare_startup_wait", AsyncMock())
                mp.setattr(host_snap_to.comm_manager, "shutdown", AsyncMock())
                mp.setattr(host_snap_to, "_prepare_startup_config_snapshot", _wrapped_snap_fn)
                snap_start_task = asyncio.create_task(
                    host_snap_to.start(startup_timeout=0.15),
                    name="r14-snap-timeout-start",
                )
                assert await asyncio.to_thread(snap_entered.wait, 2.0)
                t_snap0 = time.monotonic()
                with pytest.raises(PluginLifecycleError) as snap_exc:
                    await asyncio.wait_for(snap_start_task, timeout=2.0)
                assert (time.monotonic() - t_snap0) < 1.5
                assert _is_startup_timeout_error(snap_exc.value) is True
                assert isinstance(snap_exc.value.__cause__, TimeoutError)
                assert "reading startup config snapshot" in str(snap_exc.value.__cause__)
                assert host_snap_to._local_resources_cleaned is True
                assert not snap_layout.config_path.exists()
            snap_lock_release.set()
            await asyncio.to_thread(snap_lock_thread.join, 2.0)
            assert await asyncio.to_thread(snap_exited.wait, 2.0)
            # Confirm the late snapshot thread actually succeeded (did not fail before assignment),
            # left host._config_rev untouched, and did not create a runtime config file on disk.
            assert len(snap_results) == 1 and snap_results[0][0] is True
            assert host_snap_to._config_rev == 0
            assert not snap_layout.config_path.exists()

            # Ordinary config parse failure remains non-timeout PLUGIN_START_FAILED (not 504).
            with monkeypatch.context() as mp:
                mp.setattr(host_snap_err.comm_manager, "start", AsyncMock())
                mp.setattr(host_snap_err.comm_manager, "prepare_startup_wait", AsyncMock())
                mp.setattr(host_snap_err.comm_manager, "shutdown", AsyncMock())
                mp.setattr(
                    host_snap_err,
                    "_prepare_startup_config_snapshot",
                    MagicMock(side_effect=ValueError("invalid plugin config syntax")),
                )
                with pytest.raises(PluginLifecycleError, match="invalid plugin config syntax") as parse_exc:
                    await asyncio.wait_for(host_snap_err.start(startup_timeout=2.0), timeout=2.0)
                assert _is_startup_timeout_error(parse_exc.value) is False

            # In-budget startup still succeeds cleanly when no runtime config exists on disk yet.
            pool_snap_ok = mgr_fp_can.get_or_create_pool("r14_fp_abort_pool")
            with monkeypatch.context() as mp:
                mp.setattr(host_snap_ok.comm_manager, "start", AsyncMock())
                mp.setattr(host_snap_ok.comm_manager, "prepare_startup_wait", AsyncMock())
                mp.setattr(host_snap_ok.comm_manager, "shutdown", AsyncMock())
                mp.setattr(
                    host_snap_ok.comm_manager,
                    "wait_for_startup",
                    AsyncMock(return_value={"status": "ready"}),
                )
                mp.setattr(host_snap_ok, "_tenant_is_alive", lambda: not host_snap_ok._stopped)
                mp.setattr(pool_snap_ok, "load_tenant", AsyncMock(return_value={"success": True}))
                res_snap_ok = await asyncio.wait_for(
                    host_snap_ok.start(startup_timeout=2.0),
                    timeout=2.0,
                )
                assert isinstance(res_snap_ok, dict) and res_snap_ok.get("status") == "ready"
                assert host_snap_ok._config_rev == 1
        finally:
            snap_lock_release.set()
            if snap_start_task is not None and not snap_start_task.done():
                snap_start_task.cancel()
                await asyncio.gather(snap_start_task, return_exceptions=True)
            if snap_lock_started and snap_lock_thread.is_alive():
                snap_lock_thread.join(timeout=2.0)
            for h_sn in (host_snap_to, host_snap_err, host_snap_ok):
                _plugin_state.remove_downlink_sender(
                    h_sn.plugin_id,
                    expected_sender=h_sn.comm_manager.send_plugin_response,
                    host_instance_id=h_sn._host_instance_id,
                )
                h_sn.transport.close()

        # (a4d) Cold-pool _pool_policy() initial read obeys tenant startup deadline and
        #       releases the pool lock on timeout; post-WORKER_READY policy reconciliation
        #       runs off the startup critical path without blocking startup or holding the
        #       pool lock, and still pushes/retains retryable policy updates when drift occurs.
        mgr_cold_pol = SharedHostManager(policy_store=store)
        store.create_pool(pool_id="r14_cold_pol_pool", max_plugins=4, watchdog_sensitivity="standard")
        pool_cp = mgr_cold_pol.get_or_create_pool("r14_cold_pol_pool")
        host_cp_to = SharedPluginHost(
            "r14_cold_pol_to_plug",
            "x:Y",
            cfg,
            pool_id="r14_cold_pol_pool",
            pool_manager=mgr_cold_pol,
        )
        cp_pol_entered = threading.Event()
        cp_pol_release = threading.Event()
        orig_cp_policy = pool_cp._pool_policy

        def _slow_cold_policy() -> Any:
            cp_pol_entered.set()
            cp_pol_release.wait(timeout=3.0)
            return orig_cp_policy()

        cp_to_task: asyncio.Task[Any] | None = None
        try:
            with monkeypatch.context() as mp:
                mp.setattr(pool_cp, "_pool_policy", _slow_cold_policy)
                mp.setattr(host_cp_to.comm_manager, "start", AsyncMock())
                mp.setattr(host_cp_to.comm_manager, "prepare_startup_wait", AsyncMock())
                mp.setattr(host_cp_to.comm_manager, "shutdown", AsyncMock())
                mp.setattr(host_cp_to, "_prepare_startup_config_snapshot", lambda: ({}, 1, "fp-cp"))
                cp_to_task = asyncio.create_task(
                    host_cp_to.start(startup_timeout=0.15),
                    name="r14-cold-pol-timeout",
                )
                assert await asyncio.to_thread(cp_pol_entered.wait, 2.0)
                t_cp0 = time.monotonic()
                with pytest.raises(PluginLifecycleError) as cp_exc:
                    await asyncio.wait_for(cp_to_task, timeout=2.0)
                assert (time.monotonic() - t_cp0) < 1.5
                assert _is_startup_timeout_error(cp_exc.value) is True
                assert isinstance(cp_exc.value.__cause__, TimeoutError)
                assert "reading pool policy" in str(cp_exc.value.__cause__)
                # Pool lock must already be released on timeout.
                assert not pool_cp._get_lock().locked()
                assert pool_cp._starting_worker is False
        finally:
            cp_pol_release.set()
            if cp_to_task is not None and not cp_to_task.done():
                cp_to_task.cancel()
                await asyncio.gather(cp_to_task, return_exceptions=True)
            _plugin_state.remove_downlink_sender(
                host_cp_to.plugin_id,
                expected_sender=host_cp_to.comm_manager.send_plugin_response,
                host_instance_id=host_cp_to._host_instance_id,
            )
            host_cp_to.transport.close()
            await _reap_pool_bg(pool_cp)

        # Post-WORKER_READY policy reconciliation runs off-critical-path and remains retryable.
        from plugin.server.infrastructure.tenant_policy import PoolPolicy as _R14PoolPolicy

        store.create_pool(pool_id="r14_reconcile_pool", max_plugins=4, watchdog_sensitivity="standard")
        pool_rec = mgr_cold_pol.get_or_create_pool("r14_reconcile_pool")
        rec_pol_calls = 0
        rec_second_entered = threading.Event()
        rec_second_release = threading.Event()
        rec_push_seen: list[str] = []

        def _pol_drift_on_second() -> Any:
            nonlocal rec_pol_calls
            rec_pol_calls += 1
            if rec_pol_calls == 1:
                return _R14PoolPolicy(pool_id="r14_reconcile_pool", watchdog_sensitivity="standard")
            rec_second_entered.set()
            rec_second_release.wait(timeout=3.0)
            return _R14PoolPolicy(pool_id="r14_reconcile_pool", watchdog_sensitivity="strict")

        class _FakeReadyProc:
            pid = 424242
            exitcode = None

            def is_alive(self) -> bool:
                return True

        fake_ready_proc = _FakeReadyProc()

        class _FakeCtx:
            @staticmethod
            def Event() -> threading.Event:
                return threading.Event()

            @staticmethod
            def Process(*_a: Any, **_kw: Any) -> _FakeReadyProc:
                return fake_ready_proc

        import plugin.core.shared_host as sh_mod

        def _instant_proc_start(_proc: Any, **_kw: Any) -> None:
            fut = pool_rec._pending_control.get(sh_mod.WORKER_READY_REQ_ID)
            if fut is not None and not fut.done():
                pool_rec._owner_loop.call_soon_threadsafe(fut.set_result, {"success": True})

        async def _fake_send_rec(cmd_type: str, payload: dict[str, Any], *, timeout: float = 3.0) -> dict[str, Any]:
            del timeout
            if cmd_type == "SET_WATCHDOG_CONFIG":
                rec_push_seen.append(str(payload.get("severe_block_ms")))
                raise RuntimeError("simulated transient push error")
            return {"success": True}

        try:
            with monkeypatch.context() as mp:
                mp.setattr(pool_rec, "_pool_policy", _pol_drift_on_second)
                mp.setattr(pool_rec, "_consume_control_uplink", AsyncMock())
                mp.setattr(pool_rec, "_monitor_worker_process", AsyncMock())
                mp.setattr(pool_rec, "_send_control_request", _fake_send_rec)
                mp.setattr(sh_mod, "multiprocessing", _FakeCtx)
                mp.setattr(sh_mod.process_creation, "start", _instant_proc_start)
                # _ensure_worker_started_locked must complete immediately without waiting for
                # the blocked second _pool_policy() call.
                t_rec0 = time.monotonic()
                async with pool_rec._get_lock():
                    await asyncio.wait_for(
                        pool_rec._ensure_worker_started_locked(timeout=0.5),
                        timeout=2.0,
                    )
                assert (time.monotonic() - t_rec0) < 1.0
                assert not pool_rec._get_lock().locked()
                assert await asyncio.to_thread(rec_second_entered.wait, 2.0)
                rec_second_release.set()
                # Wait for background reconcile task to finish and verify retryable pending sync.
                reconcile_tasks = [
                    t for t in list(pool_rec._background_tasks)
                    if "shared-policy-reconcile" in t.get_name()
                ]
                if reconcile_tasks:
                    await asyncio.wait_for(asyncio.gather(*reconcile_tasks), timeout=2.0)
                assert len(rec_push_seen) == 1
                assert pool_rec._pending_policy_sync is True
                assert pool_rec._pending_policy is not None
                assert pool_rec._pending_policy[1].watchdog_sensitivity == "strict"
        finally:
            rec_second_release.set()
            pool_rec._process = None
            if pool_rec._control_transport is not None:
                pool_rec._control_transport.close()
                pool_rec._control_transport = None
            await _reap_pool_bg(pool_rec)

        # Late completion past absolute deadline (even if loop timer has not fired yet)
        # vs in-budget completion.
        host_fp_late = SharedPluginHost(
            "r14_fp_late_plug",
            "x:Y",
            cfg,
            pool_id="r14_fp_abort_pool",
            pool_manager=mgr_fp_can,
        )
        host_fp_ok = SharedPluginHost(
            "r14_fp_ok_plug",
            "x:Y",
            cfg,
            pool_id="r14_fp_abort_pool",
            pool_manager=mgr_fp_can,
        )
        orig_late_fp = host_fp_late._record_startup_config_fingerprint_sync
        late_rec_results: list[tuple[bool, str | None]] = []

        def _late_past_deadline_fp(fp_val: str, **kwargs: Any) -> bool:
            dl = kwargs.get("deadline")
            if isinstance(dl, (int, float)):
                while time.monotonic() < dl + 0.015:
                    time.sleep(0.005)
            committed = orig_late_fp(fp_val, **kwargs)
            late_rec_results.append((committed, host_fp_late.applied_config_fingerprint))
            return committed

        try:
            pool_fp_late = mgr_fp_can.get_or_create_pool("r14_fp_abort_pool")
            with monkeypatch.context() as mp:
                mp.setattr(host_fp_late.comm_manager, "start", AsyncMock())
                mp.setattr(host_fp_late.comm_manager, "prepare_startup_wait", AsyncMock())
                mp.setattr(host_fp_late.comm_manager, "shutdown", AsyncMock())
                mp.setattr(
                    host_fp_late.comm_manager,
                    "wait_for_startup",
                    AsyncMock(return_value={"status": "ready", "config_fingerprint": "fp-late"}),
                )
                mp.setattr(host_fp_late, "_prepare_startup_config_snapshot", lambda: ({}, 1, "fp-late"))
                mp.setattr(host_fp_late, "_tenant_is_alive", lambda: not host_fp_late._stopped)
                mp.setattr(host_fp_late, "_record_startup_config_fingerprint_sync", _late_past_deadline_fp)
                mp.setattr(pool_fp_late, "load_tenant", AsyncMock(return_value={"success": True}))
                # Simulate event-loop timer firing slightly late by pushing timeout_at out while
                # absolute deadline remains 0.08s: both worker commit check and post-await check reject.
                orig_timeout_at = asyncio.timeout_at
                mp.setattr(asyncio, "timeout_at", lambda when: orig_timeout_at(when + 2.0))
                with pytest.raises(PluginLifecycleError, match="timed out"):
                    await asyncio.wait_for(host_fp_late.start(startup_timeout=0.08), timeout=2.0)
                # Verify BEFORE outer rollback that the real recorder itself rejected the late write.
                assert late_rec_results == [(False, None)]
                assert host_fp_late.applied_config_fingerprint is None
                assert host_fp_late.last_startup_ms is None
                assert host_fp_late._local_resources_cleaned is True

            with monkeypatch.context() as mp:
                mp.setattr(host_fp_ok.comm_manager, "start", AsyncMock())
                mp.setattr(host_fp_ok.comm_manager, "prepare_startup_wait", AsyncMock())
                mp.setattr(host_fp_ok.comm_manager, "shutdown", AsyncMock())
                mp.setattr(
                    host_fp_ok.comm_manager,
                    "wait_for_startup",
                    AsyncMock(return_value={"status": "ready", "config_fingerprint": "fp-ok"}),
                )
                mp.setattr(host_fp_ok, "_prepare_startup_config_snapshot", lambda: ({}, 1, "fp-ok"))
                mp.setattr(host_fp_ok, "_tenant_is_alive", lambda: not host_fp_ok._stopped)
                mp.setattr(pool_fp_late, "load_tenant", AsyncMock(return_value={"success": True}))
                res_ok = await asyncio.wait_for(host_fp_ok.start(startup_timeout=2.0), timeout=2.0)
                assert isinstance(res_ok, dict) and res_ok.get("status") == "ready"
                assert host_fp_ok.applied_config_fingerprint == "fp-ok"
                assert host_fp_ok.last_startup_ms is not None
                assert host_fp_ok._config_rev == 1
        finally:
            _plugin_state.remove_downlink_sender(
                host_fp_ok.plugin_id,
                expected_sender=host_fp_ok.comm_manager.send_plugin_response,
                host_instance_id=host_fp_ok._host_instance_id,
            )
            host_fp_late.transport.close()
            host_fp_ok.transport.close()

        # (b) Pool shutdown cancelling admit_task -> PluginLifecycleError (while policy read
        #     remains blocked); real caller cancel -> CancelledError.
        mgr_adm = SharedHostManager(policy_store=store)
        store.create_pool(pool_id="r14_adm_abort_pool", max_plugins=4)
        host_adm_sd = SharedPluginHost(
            "r14_adm_sd_plug",
            "x:Y",
            cfg,
            pool_id="r14_adm_abort_pool",
            pool_manager=mgr_adm,
        )
        host_adm_can = SharedPluginHost(
            "r14_adm_can_plug",
            "x:Y",
            cfg,
            pool_id="r14_adm_abort_pool",
            pool_manager=mgr_adm,
        )
        adm_entered = threading.Event()
        adm_release = threading.Event()
        orig_adm_rwpl = store.run_with_pool_lock

        def _paused_adm_rwpl(pid: str, fn: Any) -> Any:
            if pid == "r14_adm_abort_pool":
                adm_entered.set()
                adm_release.wait(timeout=3.0)
            return orig_adm_rwpl(pid, fn)

        adm_sd_task: asyncio.Task[Any] | None = None
        adm_can_task: asyncio.Task[Any] | None = None
        sd_adm_fut: asyncio.Task[bool] | None = None
        try:
            with monkeypatch.context() as mp:
                mp.setattr(store, "run_with_pool_lock", _paused_adm_rwpl)
                for h_adm in (host_adm_sd, host_adm_can):
                    mp.setattr(h_adm.comm_manager, "start", AsyncMock())
                    mp.setattr(h_adm.comm_manager, "prepare_startup_wait", AsyncMock())
                    mp.setattr(h_adm.comm_manager, "shutdown", AsyncMock())
                    mp.setattr(h_adm, "_prepare_startup_config_snapshot", lambda: ({}, 1, "fp"))

                # Real caller cancellation during admission propagates CancelledError.
                adm_can_task = asyncio.create_task(
                    host_adm_can.start(startup_timeout=5.0),
                    name="r14-adm-real-cancel",
                )
                assert await asyncio.to_thread(adm_entered.wait, 2.0)
                adm_can_task.cancel()
                adm_release.set()
                with pytest.raises(asyncio.CancelledError):
                    await asyncio.wait_for(adm_can_task, timeout=2.0)

                # Keep policy read blocked until pool.shutdown() actually cancels admit_task:
                # host_adm_sd.start() must still convert pool-cancelled admission into
                # PluginLifecycleError (NOT CancelledError).
                adm_entered.clear()
                adm_release.clear()
                adm_sd_task = asyncio.create_task(
                    host_adm_sd.start(startup_timeout=5.0),
                    name="r14-adm-shutdown-abort",
                )
                assert await asyncio.to_thread(adm_entered.wait, 2.0)
                sd_adm_fut = asyncio.create_task(
                    mgr_adm.shutdown_all(timeout=0.2),
                    name="r14-adm-shutdown-all",
                )
                with pytest.raises(PluginLifecycleError):
                    await asyncio.wait_for(adm_sd_task, timeout=2.0)
                adm_release.set()
                await asyncio.wait_for(sd_adm_fut, timeout=2.0)
                assert await mgr_adm.shutdown_all(timeout=1.0) is True
        finally:
            adm_release.set()
            for t_adm in (adm_can_task, adm_sd_task, sd_adm_fut):
                if t_adm is not None and not t_adm.done():
                    t_adm.cancel()
                    await asyncio.gather(t_adm, return_exceptions=True)
            host_adm_sd.transport.close()
            host_adm_can.transport.close()

        # (c) settle_retiring_pools() is non-blocking before reopen(); pools that drain
        #     after reopen() automatically retire & replace on next get_or_create_pool().
        mgr_reopen = SharedHostManager(policy_store=store)
        store.create_pool(pool_id="r14_reopen_clean_pool", max_plugins=4)
        store.create_pool(pool_id="r14_reopen_busy_pool", max_plugins=4)
        pool_rc = mgr_reopen.get_or_create_pool("r14_reopen_clean_pool")
        pool_rb = mgr_reopen.get_or_create_pool("r14_reopen_busy_pool")
        rc_release = asyncio.Event()
        rb_release = asyncio.Event()
        rc_td = asyncio.create_task(rc_release.wait(), name="r14-reopen-clean-td")
        rb_td = asyncio.create_task(rb_release.wait(), name="r14-reopen-busy-td")
        try:
            pool_rc._register_host_teardown_task(rc_td)
            pool_rb._register_host_teardown_task(rb_td)
            assert await mgr_reopen.shutdown_all(timeout=0.2) is False
            assert mgr_reopen.get_pool("r14_reopen_clean_pool") is pool_rc
            assert mgr_reopen.get_pool("r14_reopen_busy_pool") is pool_rb
            assert pool_rc._retiring is True and pool_rc._retired is False

            # Only pool_rc finishes draining before restart; settle_retiring_pools() must
            # evict pool_rc immediately without blocking on pool_rb or cancelling rb_td.
            rc_release.set()
            await asyncio.wait_for(rc_td, timeout=1.0)
            assert mgr_reopen.settle_retiring_pools() is False
            assert pool_rc._retired is True
            assert mgr_reopen.get_pool("r14_reopen_clean_pool") is None
            assert pool_rb._retired is False
            assert not rb_td.done() and not rb_td.cancelled()
            assert mgr_reopen.get_pool("r14_reopen_busy_pool") is pool_rb

            mgr_reopen.reopen()
            fresh_rc = mgr_reopen.get_or_create_pool("r14_reopen_clean_pool")
            assert fresh_rc is not pool_rc
            assert fresh_rc._retiring is False
            # While pool_rb still has an active teardown task, get_or_create_pool() retains it.
            assert mgr_reopen.get_or_create_pool("r14_reopen_busy_pool") is pool_rb
            assert pool_rb._retired is False

            # Once rb_td completes AFTER reopen(), get_or_create_pool() settles & replaces pool_rb.
            rb_release.set()
            await asyncio.wait_for(rb_td, timeout=1.0)
            fresh_rb = mgr_reopen.get_or_create_pool("r14_reopen_busy_pool")
            assert pool_rb._retired is True
            assert fresh_rb is not pool_rb
            assert fresh_rb._retiring is False
        finally:
            rc_release.set()
            rb_release.set()
            for t_re in (rc_td, rb_td):
                if not t_re.done():
                    t_re.cancel()
            await asyncio.gather(rc_td, rb_td, return_exceptions=True)
            await _reap_pool_bg(pool_rc)
            await _reap_pool_bg(pool_rb)

        # (c2) Restart settle_retiring_pools(schedule_retry=True) stays non-blocking while
        #      scheduling a manager-tracked background retry to close a previously failed
        #      control transport; no same-name pool is created until the old transport closes.
        mgr_tr_retry = SharedHostManager(policy_store=store)
        store.create_pool(pool_id="r14_reopen_tr_pool", max_plugins=4)
        pool_tr_r = mgr_tr_retry.get_or_create_pool("r14_reopen_tr_pool")
        proc_tr_r = _GenProc(alive=False)
        ctrl_tr_r = HostTransport()
        orig_tr_dl_close = ctrl_tr_r._dl_sock.close
        tr_close_calls = 0
        retry_tr_entered = asyncio.Event()
        retry_tr_release = asyncio.Event()

        def _flaky_reopen_dl_close(linger: Any = None) -> None:
            nonlocal tr_close_calls
            tr_close_calls += 1
            if tr_close_calls == 1:
                raise RuntimeError("transient control socket close failure on shutdown")
            orig_tr_dl_close(linger=linger)

        orig_tr_shutdown = pool_tr_r._shutdown_on_owner_loop

        async def _gated_retry_shutdown(*, timeout: float = 5.0, retire: bool = False) -> bool:
            if tr_close_calls >= 1:
                retry_tr_entered.set()
                await asyncio.wait_for(retry_tr_release.wait(), timeout=2.0)
            return await orig_tr_shutdown(timeout=timeout, retire=retire)

        pool_tr_r._worker_gen = 1
        pool_tr_r._process = proc_tr_r
        pool_tr_r._control_transport = ctrl_tr_r
        try:
            with monkeypatch.context() as mp:
                mp.setattr(ctrl_tr_r._dl_sock, "close", _flaky_reopen_dl_close)
                mp.setattr(pool_tr_r, "_shutdown_on_owner_loop", _gated_retry_shutdown)
                # First shutdown_all() fails closing ctrl_tr_r and retains pool_tr_r.
                assert await mgr_tr_retry.shutdown_all(timeout=0.2) is False
                assert tr_close_calls == 1
                assert pool_tr_r._retiring is True and pool_tr_r._retired is False
                assert pool_tr_r._control_transport is ctrl_tr_r
                assert mgr_tr_retry.get_pool("r14_reopen_tr_pool") is pool_tr_r

                # Restart: settle_retiring_pools(schedule_retry=True) returns immediately (sync),
                # schedules a single tracked background retry, and reopen() lifts the gate.
                assert mgr_tr_retry.settle_retiring_pools(schedule_retry=True) is False
                retry_task = mgr_tr_retry._retiring_pool_retry_tasks.get(pool_tr_r)
                assert retry_task is not None and not retry_task.done()
                assert retry_task in mgr_tr_retry._host_teardown_tasks
                mgr_tr_retry.reopen()

                # While the background retry is still closing ctrl_tr_r, get_or_create_pool()
                # must retain pool_tr_r (never creating a same-name pool prematurely) and
                # must NOT spawn duplicate retry tasks.
                await asyncio.wait_for(retry_tr_entered.wait(), timeout=2.0)
                assert mgr_tr_retry.get_or_create_pool("r14_reopen_tr_pool") is pool_tr_r
                assert mgr_tr_retry._retiring_pool_retry_tasks.get(pool_tr_r) is retry_task

                # Release the retry: second close() succeeds, pool_tr_r retires & evicts,
                # and subsequent get_or_create_pool() creates a fresh active pool.
                retry_tr_release.set()
                assert await asyncio.wait_for(retry_task, timeout=2.0) is True
                assert tr_close_calls == 2
                assert pool_tr_r._retired is True
                assert pool_tr_r._control_transport is None
                assert ctrl_tr_r._resources_closed is True
                assert mgr_tr_retry.get_pool("r14_reopen_tr_pool") is None
                assert pool_tr_r not in mgr_tr_retry._retiring_pool_retry_tasks
                fresh_tr = mgr_tr_retry.get_or_create_pool("r14_reopen_tr_pool")
                assert fresh_tr is not pool_tr_r
                assert fresh_tr._retiring is False
        finally:
            retry_tr_release.set()
            pending_retry = mgr_tr_retry._retiring_pool_retry_tasks.get(pool_tr_r)
            if pending_retry is not None and not pending_retry.done():
                pending_retry.cancel()
                await asyncio.gather(pending_retry, return_exceptions=True)
            ctrl_tr_r._dl_sock.close = orig_tr_dl_close
            pool_tr_r._process = None
            pool_tr_r._control_transport = None
            ctrl_tr_r.close()
            await _reap_pool_bg(pool_tr_r)

        # (c3) Retiring pool whose worker and control transport are already closed, leaving
        #      only _pending_cleanup_hosts: settle_retiring_pools(schedule_retry=True) still
        #      schedules the tracked background retry, keeps the pool retained while cleanup
        #      remains unfinished, and retires & evicts it once host cleanup succeeds.
        mgr_ph_retry = SharedHostManager(policy_store=store)
        store.create_pool(pool_id="r14_reopen_ph_pool", max_plugins=4)
        pool_ph = mgr_ph_retry.get_or_create_pool("r14_reopen_ph_pool")
        host_ph = SharedPluginHost(
            "r14_reopen_ph_plug",
            "x:Y",
            cfg,
            pool_id="r14_reopen_ph_pool",
            pool_manager=mgr_ph_retry,
        )
        ph_attempts = 0

        async def _flaky_ph_shutdown(*, timeout: float = 5.0) -> bool:
            nonlocal ph_attempts
            del timeout
            ph_attempts += 1
            if ph_attempts <= 2:
                return False
            host_ph._shutdown_completed = True
            pool_ph._clear_pending_host_cleanup(host_ph)
            return True

        try:
            with monkeypatch.context() as mp:
                mp.setattr(host_ph, "_shutdown_with_result", _flaky_ph_shutdown)
                pool_ph._track_pending_host_cleanup(host_ph)
                # Attempt 1 fails during shutdown_all(): pool_ph stays retiring with no
                # worker or control transport, only _pending_cleanup_hosts.
                assert await mgr_ph_retry.shutdown_all(timeout=0.2) is False
                assert ph_attempts == 1
                assert pool_ph._process is None and pool_ph._control_transport is None
                assert host_ph in pool_ph._pending_cleanup_hosts
                assert pool_ph._retiring is True and pool_ph._retired is False

                # Restart attempt 2 still fails: retry task runs, pool_ph remains retained.
                assert mgr_ph_retry.settle_retiring_pools(schedule_retry=True) is False
                retry_ph_1 = mgr_ph_retry._retiring_pool_retry_tasks.get(pool_ph)
                assert retry_ph_1 is not None
                mgr_ph_retry.reopen()
                assert await asyncio.wait_for(retry_ph_1, timeout=2.0) is False
                assert ph_attempts == 2
                assert pool_ph._retired is False
                assert mgr_ph_retry.get_pool("r14_reopen_ph_pool") is pool_ph

                # Next get_or_create_pool() still returns pool_ph (no premature replacement)
                # and schedules attempt 3, which succeeds and evicts pool_ph.
                assert mgr_ph_retry.get_or_create_pool("r14_reopen_ph_pool") is pool_ph
                retry_ph_2 = mgr_ph_retry._retiring_pool_retry_tasks.get(pool_ph)
                assert retry_ph_2 is not None
                assert await asyncio.wait_for(retry_ph_2, timeout=2.0) is True
                assert ph_attempts == 3
                assert pool_ph._retired is True
                assert not pool_ph._pending_cleanup_hosts
                assert mgr_ph_retry.get_pool("r14_reopen_ph_pool") is None
                fresh_ph = mgr_ph_retry.get_or_create_pool("r14_reopen_ph_pool")
                assert fresh_ph is not pool_ph
                assert fresh_ph._retiring is False
        finally:
            pending_ph = mgr_ph_retry._retiring_pool_retry_tasks.get(pool_ph)
            if pending_ph is not None and not pending_ph.done():
                pending_ph.cancel()
                await asyncio.gather(pending_ph, return_exceptions=True)
            pool_ph._clear_pending_host_cleanup(host_ph)
            host_ph.transport.close()
            await _reap_pool_bg(pool_ph)
    finally:
        pool_gp._tenants.clear()
        pool_gp._pending_admissions.clear()
        pool_gp._process = None
        pool_gp._control_transport = None
        host_gp_a.transport.close()
        host_gp_b.transport.close()
        host_gp_stubborn.transport.close()
