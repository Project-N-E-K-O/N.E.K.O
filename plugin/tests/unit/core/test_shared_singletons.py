"""Unit tests for multi-tenant singleton refactors (logging, bus rev, audit, shared ZMQ contexts)."""
from __future__ import annotations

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


def test_plugin_log_service_name_avoids_lossy_normalization_collisions() -> None:
    from plugin.logging_layout import plugin_log_service_name, sanitize_log_identifier

    assert plugin_log_service_name("alpha") == "Plugin_alpha"
    assert plugin_log_service_name("_alpha") != plugin_log_service_name("alpha")
    assert plugin_log_service_name("alpha_") != plugin_log_service_name("_alpha")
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

    rev._watcher_set("plain-sub-1", _PlainWatcher(), plugin_id="alpha")
    assert rev.active_watcher_count("alpha") == 1
    assert rev.unregister_plugin_watchers("alpha") == 1
    assert stopped == ["stopped"]
    assert rev.active_watcher_count("alpha") == 0


def test_multi_auditor_excludes_shared_executor_threads_from_tenant_zombies(tmp_path: Path) -> None:
    from plugin.core import system_audit

    previous_installed = system_audit._installed
    multi = system_audit.MultiPluginSystemAuditor(project_root=tmp_path)
    system_audit._installed = multi
    system_audit._wrap_thread_creation()
    started_exec = threading.Event()
    stop_exec = threading.Event()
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

        def _worker() -> None:
            started_exec.set()
            stop_exec.wait(5.0)

        with system_audit.plugin_audit_scope("alpha"):
            exec_thread = threading.Thread(
                target=_worker,
                name="neko-shared-exec_0",
                daemon=True,
            )
            exec_thread.start()
        assert started_exec.wait(2.0)
        assert "neko-shared-exec_0" not in multi.live_threads_for_plugin("alpha")
    finally:
        stop_exec.set()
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
