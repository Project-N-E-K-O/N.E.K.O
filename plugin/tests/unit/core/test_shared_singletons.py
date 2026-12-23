"""Unit tests for multi-tenant singleton refactors (logging, bus rev, audit, shared ZMQ contexts)."""
from __future__ import annotations

import asyncio
import contextvars
import logging
import os
import subprocess
import sys
import threading
import types
from pathlib import Path
from unittest.mock import MagicMock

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

        generic = logging_config.get_logger("shared_helper")
        with logging_config.plugin_log_service_scope("Plugin_tenant_alpha"):
            assert generic._resolve_logger().name == f"{APP_NAME}.Plugin_tenant_alpha.shared_helper"
        with logging_config.plugin_log_service_scope("Plugin_tenant_beta"):
            assert generic._resolve_logger().name == f"{APP_NAME}.Plugin_tenant_beta.shared_helper"

        with logging_config.plugin_log_service_scope("Plugin_tenant_beta"):
            assert adapter_a.bind(extra_k=1)._resolve_logger().name.startswith(
                f"{APP_NAME}.Plugin_tenant_alpha."
            )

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
            del delta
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

    auditor_a = system_audit.SystemAuditor(plugin_dir=dir_a, sender=records_a.append)
    auditor_b = system_audit.SystemAuditor(plugin_dir=dir_b, sender=records_b.append)
    multi = system_audit.MultiPluginSystemAuditor()
    multi.register("alpha", auditor_a)
    multi.register("beta", auditor_b)

    previous_installed = system_audit._installed
    system_audit._installed = multi
    system_audit._wrap_thread_creation()
    stop_thread = threading.Event()
    started_thread = threading.Event()
    try:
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

        def _bg() -> None:
            started_thread.set()
            stop_thread.wait(5.0)

        with system_audit.plugin_audit_scope("alpha"):
            bg_thread = threading.Thread(target=_bg, name="alpha-leaked-worker", daemon=True)
            bg_thread.start()
        assert started_thread.wait(2.0)

        assert "alpha-leaked-worker" in multi.live_threads_for_plugin("alpha")
        assert "alpha-leaked-worker" not in multi.live_threads_for_plugin("beta")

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
        child_a.close()
        assert not shared_sync.closed
        assert not shared_async.closed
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

        with system_audit.plugin_audit_scope("alpha"):
            fut = executor.submit(lambda: threading.current_thread().name)
            exec_name = fut.result(timeout=5.0)
        assert exec_name not in multi.live_threads_for_plugin("alpha")

        def _sneaky_tenant_worker() -> None:
            threading.current_thread().name = "neko-shared-exec_spoofed"
            started_tenant.set()
            stop_tenant.wait(5.0)

        with system_audit.plugin_audit_scope("alpha"):
            leaked = threading.Thread(target=_sneaky_tenant_worker, name="alpha-bg", daemon=True)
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
    from plugin.core.shared_host import SharedHostManager, SharedPluginHost, _HostState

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

        sh.process.join(timeout=0.01)
        sh._crashed_exitcode = -9
        assert sh.comm_manager.process_status() is False
        sh.process.kill()
        assert sh._state is _HostState.STOPPED

        mgr.clear_inherited_references_after_fork()
        assert sh._model_gateway_token == ""
        assert sh._service_token == ""
        assert sh._model_gateway_options == {}
        assert sh._service_options == {}
        assert mgr.get_pool("builtin_shared") is None
    finally:
        sh.transport.close()


def test_multi_auditor_does_not_classify_shared_helper_module_as_host(tmp_path: Path) -> None:
    """Frames in plugin.plugins._shared.* unwind to the calling tenant instead of bypassing as _HOST."""
    from plugin.core import system_audit as sa_mod
    from plugin.core.system_audit import MultiPluginSystemAuditor, SystemAuditor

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

        fake_frame = types.SimpleNamespace(
            f_code=types.SimpleNamespace(
                co_name="run",
                co_filename=str(tmp_path / "plugin" / "plugins" / "_shared" / "rapidocr.py"),
            ),
            f_globals={"__name__": "plugin.plugins._shared.rapidocr"},
        )
        assert multi._match_frame(fake_frame) == (sa_mod._OTHER, None)
        assert alpha_auditor is multi.get("alpha")
    finally:
        multi.close()


def test_plugin_spawned_thread_logging_routes_to_tenant_sink_not_shared_worker(
    tmp_path: Path,
) -> None:
    """Logger calls from a plugin-spawned thread must land in Plugin_<id>.log, not SharedWorker_<pool>.log."""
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
    env["PYTHONPATH"] = str(repo_root) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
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
    """Explicit clean context passed to loop.create_task must not receive tenant attribution."""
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
    clean_task: asyncio.Task[str] | None = None
    inherited_task: asyncio.Task[str] | None = None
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
        for task in (clean_task, inherited_task):
            if task is not None and not task.done():
                task.cancel()
        pending = [t for t in (clean_task, inherited_task) if t is not None and not t.done()]
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        loop.set_task_factory(prev_factory)
        multi.close()


@pytest.mark.asyncio
async def test_task_factory_tracks_pre_registration_and_shutdown_tasks_and_retains_unload_report(
    tmp_path: Path,
) -> None:
    """Task tracking works via _tenant_bg_sinks before registration and during shutdown; unload reports are retained."""
    import weakref

    from plugin.core.shared_worker import (
        _SharedPluginTenant,
        _SharedWorkerRuntime,
        _tenant_execution_scope,
    )
    from plugin.core.system_audit import MultiPluginSystemAuditor

    loop = asyncio.get_running_loop()
    prev_factory = loop.get_task_factory()
    multi = MultiPluginSystemAuditor(project_root=tmp_path)
    runtime = _SharedWorkerRuntime(
        pool_id="sink_pool",
        control_transport=MagicMock(),
        sync_ctx=MagicMock(),
        async_ctx=MagicMock(),
        multi_auditor=multi,
        project_root=tmp_path,
        worker_logger=MagicMock(),
    )
    runtime.install_task_factory(loop)
    try:
        # 1. Pre-registration sink (e.g. task created inside plugin __init__ before self.tenants[pid] = tenant).
        load_sink: weakref.WeakSet[asyncio.Task[object]] = weakref.WeakSet()
        runtime._tenant_bg_sinks["init_plug"] = ("Plugin_init_plug", 7, load_sink)
        init_cancelled = False

        # Bus watcher notifications arriving during the pre-activation load window must execute in tenant scope,
        # whereas notifications after loading finishes (not in _loading_tasks or tenants) must be dropped.
        watcher_calls: list[tuple[str | None, bool]] = []
        from plugin.core.shared_worker import _ACTIVE_COLD_START, _ACTIVE_TENANT_ID

        def _on_watcher() -> None:
            watcher_calls.append((_ACTIVE_TENANT_ID.get(), bool(_ACTIVE_COLD_START.get())))

        cur_task = asyncio.current_task()
        assert cur_task is not None
        runtime._loading_tasks["init_plug"] = (1, cur_task)
        runtime._run_tenant_watcher_callback("init_plug", _on_watcher)
        assert watcher_calls == [("init_plug", True)]
        runtime._loading_tasks.pop("init_plug", None)
        runtime._run_tenant_watcher_callback("init_plug", _on_watcher)
        assert watcher_calls == [("init_plug", True)]

        async def _init_bg() -> None:
            nonlocal init_cancelled
            try:
                await asyncio.sleep(60.0)
            except asyncio.CancelledError:
                init_cancelled = True
                raise

        with _tenant_execution_scope("init_plug", "Plugin_init_plug"):
            t_init = loop.create_task(_init_bg())
        assert t_init in load_sink
        await asyncio.sleep(0)
        unclean = await runtime._cancel_and_drain_tasks([], tracked_set=load_sink, deadline=loop.time() + 1.0)
        assert unclean == 0
        assert init_cancelled is True
        runtime._tenant_bg_sinks.pop("init_plug", None)

        # 2. Cleanup tracks tasks spawned inside lifecycle.shutdown and retains the report for UNLOAD_PLUGIN.
        cfg = tmp_path / "plugin.toml"
        cfg.write_text('[plugin]\nid = "sd_plug"\nversion = "1.0.0"\nentry = "x:Y"\n', encoding="utf-8")
        sd_child_cancelled = False

        async def _sd_child() -> None:
            nonlocal sd_child_cancelled
            try:
                await asyncio.sleep(60.0)
            except asyncio.CancelledError:
                sd_child_cancelled = True
                raise

        async def _shutdown_hook() -> None:
            asyncio.create_task(_sd_child())
            await asyncio.sleep(0)

        tenant = _SharedPluginTenant(
            plugin_id="sd_plug",
            service_name="Plugin_sd_plug",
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
            events_by_type={"lifecycle": {"shutdown": _shutdown_hook}},
            ui_context_map={},
            freezable_keys=[],
            persist_mode="none",
            executor=MagicMock(),
            load_gen=1,
        )
        runtime.tenants["sd_plug"] = tenant

        # Simulate worker-initiated cleanup with a lingering thread so clean=False.
        multi.live_threads_for_plugin = lambda pid: ["leaked-thread"] if pid == "sd_plug" else []  # type: ignore[method-assign]
        cleanup_res = await runtime._cleanup_tenant(tenant, run_shutdown_hook=True, timeout=2.0)
        assert sd_child_cancelled is True
        assert cleanup_res["clean"] is False
        assert cleanup_res["lingering_threads"] == ["leaked-thread"]
        assert "sd_plug" not in runtime.tenants

        # Subsequent host UNLOAD_PLUGIN must receive the retained unclean report rather than clean=True.
        unload_reply = await runtime._handle_unload_plugin({"plugin_id": "sd_plug", "timeout": 2.0})
        assert unload_reply["success"] is True
        assert unload_reply["data"]["clean"] is False
        assert unload_reply["data"]["lingering_threads"] == ["leaked-thread"]

        # Once consumed, a redundant UNLOAD_PLUGIN falls back to idempotent clean=True.
        second_reply = await runtime._handle_unload_plugin({"plugin_id": "sd_plug", "timeout": 2.0})
        assert second_reply["data"]["clean"] is True
    finally:
        loop.set_task_factory(prev_factory)
        multi.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["startup", "unfreeze"])
async def test_shared_worker_rejects_sync_startup_and_unfreeze_before_execution(
    tmp_path: Path,
    phase: str,
) -> None:
    """Shared worker must reject sync startup/unfreeze before calling them, matching dedicated mode."""
    import contextlib
    from types import SimpleNamespace

    from plugin.core.child_settings import STARTUP_RESULT_REQ_ID
    from plugin.core.shared_worker import _SharedPluginTenant, _SharedWorkerRuntime
    from plugin.core.system_audit import MultiPluginSystemAuditor
    from plugin.core.zmq_transport import CH_CMD

    multi = MultiPluginSystemAuditor(project_root=tmp_path)
    runtime = _SharedWorkerRuntime(
        pool_id="sync_lc_pool",
        control_transport=MagicMock(),
        sync_ctx=MagicMock(),
        async_ctx=MagicMock(),
        multi_auditor=multi,
        project_root=tmp_path,
        worker_logger=MagicMock(),
    )

    cfg = tmp_path / "plugin.toml"
    cfg.write_text('[plugin]\nid = "sync_plug"\nversion = "1.0.0"\nentry = "x:Y"\n', encoding="utf-8")

    side_effects: list[str] = []
    sent_payloads: list[dict[str, object]] = []
    logged_exceptions: list[str] = []

    if phase == "startup":
        def _startup() -> None:
            side_effects.append("startup")

        async def _unfreeze() -> None:
            side_effects.append("unfreeze")
    else:
        async def _startup() -> None:
            side_effects.append("startup")

        def _unfreeze() -> None:
            side_effects.append("unfreeze")

    class _RecordingLogger:
        def info(self, *_args: object, **_kwargs: object) -> None:
            pass

        def debug(self, *_args: object, **_kwargs: object) -> None:
            pass

        def warning(self, *_args: object, **_kwargs: object) -> None:
            pass

        def error(self, *_args: object, **_kwargs: object) -> None:
            pass

        def exception(self, msg: object, *args: object, **_kwargs: object) -> None:
            rendered = str(msg)
            if args:
                try:
                    rendered = rendered.format(*args)
                except Exception:
                    rendered = f"{rendered} {args!r}"
            logged_exceptions.append(rendered)

    class _Sender:
        def put(self, payload: dict[str, object], timeout: float | None = None) -> None:
            del timeout
            sent_payloads.append(payload)

    class _Transport:
        async def recv_downlink(self, timeout_ms: int = 1000):
            del timeout_ms
            return (CH_CMD, {"type": "STOP"})

        def close(self) -> None:
            pass

    ctx = SimpleNamespace(
        _handler_scope=lambda _name: contextlib.nullcontext(),
        _downlink_ready=MagicMock(),
        _effective_config={},
        _config_rev=1,
        _service_enabled=False,
        _restored_from_freeze=(phase == "unfreeze"),
        _dispatch_rpc_response=lambda _msg: True,
        close=lambda: None,
    )
    tenant = _SharedPluginTenant(
        plugin_id="sync_plug",
        service_name="Plugin_sync_plug",
        entry_point="x:Y",
        config_path=cfg,
        logger=_RecordingLogger(),
        ctx=ctx,
        instance=SimpleNamespace(),
        child_transport=_Transport(),
        res_sender=_Sender(),
        status_sender=MagicMock(),
        message_sender=MagicMock(),
        comm_sender=MagicMock(),
        entry_map={},
        entry_meta_map={},
        events_by_type={"lifecycle": {"startup": _startup, "unfreeze": _unfreeze}},
        ui_context_map={},
        freezable_keys=[],
        persist_mode="off",
        executor=MagicMock(),
        load_gen=1,
    )
    runtime.tenants["sync_plug"] = tenant

    try:
        await runtime._run_tenant_startup_and_loops(
            tenant,
            load_gen=1,
            startup_failure_policy="fail",
            startup_config_fingerprint="fp-sync-test",
        )
        startup_payload = next(p for p in sent_payloads if p.get("req_id") == STARTUP_RESULT_REQ_ID)
        if phase == "startup":
            assert side_effects == []
            assert startup_payload["success"] is False
            assert "Lifecycle handler 'startup' must be 'async def'" in str(startup_payload["error"])
            assert "sync_plug" not in runtime.tenants
        else:
            assert side_effects == ["startup"]
            assert startup_payload["success"] is True
            assert any(
                "Error in lifecycle.unfreeze" in msg
                and "Lifecycle handler 'unfreeze' must be 'async def'" in msg
                for msg in logged_exceptions
            )
            if tenant.command_loop_task is not None:
                await asyncio.wait_for(tenant.command_loop_task, timeout=2.0)
    finally:
        if "sync_plug" in runtime.tenants:
            await runtime._cleanup_tenant(tenant, run_shutdown_hook=False, timeout=1.0)
        multi.close()
