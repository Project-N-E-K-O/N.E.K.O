from __future__ import annotations

import threading
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from plugin.core import host as host_module
from plugin.sdk.shared.core.events import EventHandler, EventMeta
from utils import storage_layout as storage_layout_module


class _FakeCommManager:
    def send_plugin_response(self, *args, **kwargs) -> None:
        self.response = (args, kwargs)

    async def start(self) -> None:
        return None

    async def shutdown(self, timeout: float) -> None:
        self.shutdown_timeout = timeout

    async def send_stop_command(self) -> None:
        self.stop_sent = True


class _StartupErrorCommManager(_FakeCommManager):
    async def prepare_startup_wait(self) -> None:
        self.startup_wait_prepared = True

    async def wait_for_startup(self, timeout: float, allow_startup_error: bool = False) -> dict[str, object]:
        self.startup_timeout = timeout
        self.allow_startup_error = allow_startup_error
        if allow_startup_error:
            return {"status": "failed", "startup_error": "lifecycle.startup failed"}
        raise RuntimeError("lifecycle.startup failed")


class _FakeProcess:
    pid = 1234
    exitcode = None

    def __init__(self) -> None:
        self.started = False

    def is_alive(self) -> bool:
        return self.started

    def start(self) -> None:
        self.started = True


def _patch_host_thread(monkeypatch: pytest.MonkeyPatch, thread_cls: type) -> None:
    """Replace ``threading.Thread`` as seen by the host module only.

    Patching the attribute on the real ``threading`` module would also catch
    the threads asyncio itself starts (e.g. when ``asyncio.run`` shuts down
    the loop's default executor).
    """
    patched = SimpleNamespace(**vars(threading))
    patched.Thread = thread_cls
    monkeypatch.setattr(host_module, "threading", patched)


@pytest.mark.plugin_unit
def test_plugin_host_uses_default_process_context_without_shared_response_proxies(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    accessed_response_proxies: list[str] = []
    default_event = object()
    default_process = _FakeProcess()

    class _FakeTransport:
        downlink_endpoint = "ipc://down"
        uplink_endpoint = "ipc://up"
        message_uplink_endpoint = "ipc://msg"

    def _reject_explicit_context(method: str) -> object:
        raise AssertionError(
            f"PluginHost must use the default start method, not {method!r}"
        )

    monkeypatch.setattr(host_module, "HostTransport", _FakeTransport)
    monkeypatch.setattr(host_module, "PluginCommunicationResourceManager", lambda **_kwargs: _FakeCommManager())
    monkeypatch.setattr(host_module.multiprocessing, "Manager", lambda: accessed_response_proxies.append("manager"))
    monkeypatch.setattr(host_module.multiprocessing, "get_start_method", lambda: "spawn")
    monkeypatch.setattr(host_module.multiprocessing, "get_context", _reject_explicit_context)
    monkeypatch.setattr(host_module.multiprocessing, "Event", lambda: default_event)
    monkeypatch.setattr(host_module.multiprocessing, "Process", lambda **_kwargs: default_process)

    plugin_host = host_module.PluginHost(
        plugin_id="demo",
        entry_point="plugins.demo:DemoPlugin",
        config_path=tmp_path / "demo" / "plugin.toml",
    )

    assert accessed_response_proxies == []
    assert plugin_host._process_stop_event is default_event
    assert plugin_host.process is default_process


class _FakeLogger:
    def info(self, *_args, **_kwargs) -> None:
        pass

    def error(self, *_args, **_kwargs) -> None:
        pass

    def debug(self, *_args, **_kwargs) -> None:
        pass

    def warning(self, *_args, **_kwargs) -> None:
        pass

    def exception(self, *_args, **_kwargs) -> None:
        pass


class _FakeResponseSender:
    def __init__(self) -> None:
        self.payloads: list[dict[str, object]] = []

    def put(self, payload: dict[str, object], timeout: float) -> None:
        self.payloads.append(payload)
        self.timeout = timeout


@pytest.mark.plugin_unit
def test_plugin_process_runner_rejects_missing_uplink_token(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    config_path = tmp_path / "demo" / "plugin.toml"
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text("[plugin]\nid='demo'\ntype='plugin'\n", encoding="utf-8")
    monkeypatch.setattr(
        host_module,
        "_setup_plugin_logger",
        lambda *args, **kwargs: _FakeLogger(),
    )

    with pytest.raises(ValueError, match="uplink token"):
        host_module._plugin_process_runner(
            plugin_id="demo",
            entry_point="tests.fake:DemoPlugin",
            config_path=config_path,
            downlink_endpoint="ipc://down",
            uplink_endpoint="ipc://up",
            message_uplink_endpoint="ipc://msg",
        )


@pytest.mark.plugin_unit
def test_plugin_router_entry_closes_context_and_transport_before_returning(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    closed: list[str] = []
    payloads: list[dict[str, object]] = []
    contexts: list[dict[str, object]] = []
    config_path = tmp_path / "demo" / "plugin.toml"
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text("[plugin]\nid='demo'\ntype='plugin'\n", encoding="utf-8")

    class _Router(host_module.PluginRouter):
        pass

    class _Sender:
        def put_nowait(self, payload: dict[str, object]) -> None:
            payloads.append(payload)

    class _ChildTransport:
        def __init__(
            self,
            downlink_endpoint: str,
            uplink_endpoint: str,
            uplink_token: str,
            *,
            message_uplink_endpoint: str,
        ) -> None:
            del downlink_endpoint, uplink_endpoint, uplink_token, message_uplink_endpoint

        def channel_sender(self, channel: str) -> _Sender:
            del channel
            return _Sender()

        def close(self) -> None:
            closed.append("transport")

    class _Context:
        def __init__(self, **kwargs: object) -> None:
            self.__dict__.update(kwargs)
            contexts.append(kwargs)

        def close(self) -> None:
            closed.append("context")

    monkeypatch.setattr(host_module, "_setup_plugin_logger", lambda *args, **kwargs: _FakeLogger())
    monkeypatch.setattr(host_module, "_prepare_child_plugin_import_roots", lambda *args, **kwargs: None)
    monkeypatch.setattr(host_module, "_prepare_child_current_plugin_import_root", lambda *args, **kwargs: None)
    monkeypatch.setattr(host_module, "_prepare_child_plugin_vendor_path", lambda *args, **kwargs: None)
    monkeypatch.setattr(host_module, "_import_plugin_module", lambda *args, **kwargs: SimpleNamespace(DemoRouter=_Router))
    monkeypatch.setattr(host_module, "ChildTransport", _ChildTransport)
    monkeypatch.setattr(host_module, "PluginContext", _Context)

    model_gateway_options = {
        "base_url": "http://127.0.0.1:49001/api/models/v1",
        "token": "this-instance-token",
    }
    host_module._plugin_process_runner(
        plugin_id="demo",
        entry_point="tests.fake:DemoRouter",
        config_path=config_path,
        downlink_endpoint="ipc://down",
        uplink_endpoint="ipc://up",
        uplink_token="test-uplink-token",
        message_uplink_endpoint="ipc://msg",
        model_gateway_options=model_gateway_options,
    )

    assert closed == ["context", "transport"]
    assert payloads[-1]["status"] == "error"
    assert contexts[0]["_model_gateway_base_url"] == "http://127.0.0.1:49001/api/models/v1"
    assert contexts[0]["_model_gateway_token"] == "this-instance-token"
    assert model_gateway_options == {}


@pytest.mark.plugin_unit
@pytest.mark.parametrize("startup_warning", [False, True])
def test_plugin_process_runner_sends_startup_ready_before_auto_custom_events(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    startup_warning: bool,
) -> None:
    from plugin.server.infrastructure import config_resolver
    from plugin.server.infrastructure.config_fingerprint import fingerprint_config

    order: list[str] = []
    payloads: list[dict[str, object]] = []
    effective_configs: list[tuple[int, dict[str, object] | None]] = []
    config_path = tmp_path / "demo" / "plugin.toml"
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text("[plugin]\nid='demo'\ntype='adapter'\n", encoding="utf-8")

    initial_cfg: dict[str, object] = {
        "plugin": {"id": "demo", "type": "adapter"},
        "plugin_state": {"persist_mode": "manual"},
    }
    initial_fp = fingerprint_config(initial_cfg)

    startup_meta = EventMeta(event_type="lifecycle", id="startup")
    auto_meta = EventMeta(
        event_type="custom_demo",
        id="boot",
        auto_start=True,
        extra={"trigger_method": "auto"},
    )

    async def _startup() -> None:
        order.append("startup")
        if startup_warning:
            raise RuntimeError("startup warning")

    async def _auto_custom() -> None:
        order.append("auto_custom")

    setattr(_startup, host_module.EVENT_META_ATTR, startup_meta)
    setattr(_auto_custom, host_module.EVENT_META_ATTR, auto_meta)

    class _Plugin:
        def __init__(self, ctx) -> None:
            self.ctx = ctx
            effective_configs.append((ctx._config_rev, ctx._effective_config))

        def collect_entries(self, wrap_with_hooks: bool = True) -> dict[str, EventHandler]:
            return {
                "startup": EventHandler(meta=startup_meta, handler=_startup),
                "boot": EventHandler(meta=auto_meta, handler=_auto_custom),
            }

        async def _on_command_loop_start(self) -> None:
            order.append(self.ctx.handler_ctx)

    class _Sender:
        def __init__(self, channel: str) -> None:
            self.channel = channel

        def put(self, payload: dict[str, object], *, timeout: float | None = None) -> None:
            payloads.append(payload)
            if (
                self.channel == host_module.CH_RES
                and payload.get("req_id") == host_module.STARTUP_RESULT_REQ_ID
            ):
                order.append("ready")

        def put_nowait(self, payload: dict[str, object]) -> None:
            self.put(payload)

    class _ChildTransport:
        def __init__(
            self,
            downlink_endpoint: str,
            uplink_endpoint: str,
            uplink_token: str,
            *,
            message_uplink_endpoint: str,
        ) -> None:
            del downlink_endpoint, uplink_endpoint, uplink_token, message_uplink_endpoint
            self.stopped = False

        def channel_sender(self, channel: str) -> _Sender:
            return _Sender(channel)

        async def recv_downlink(self, timeout_ms: int = 1000):
            if not self.stopped:
                self.stopped = True
                return (host_module.CH_CMD, {"type": "STOP"})
            return None

        def close(self) -> None:
            return

    class _ImmediateThread:
        def __init__(self, target, args=(), kwargs=None, daemon: bool | None = None) -> None:
            self.target = target
            self.args = args
            self.kwargs = kwargs or {}

        def start(self) -> None:
            self.target(*self.args, **self.kwargs)

    def _forbid_child_disk_read(*_args, **_kwargs):
        raise AssertionError("child process must not read config from disk during startup")

    monkeypatch.setattr(config_resolver, "resolve_plugin_config_from_path", _forbid_child_disk_read)
    monkeypatch.setattr(host_module, "_setup_plugin_logger", lambda *args, **kwargs: _FakeLogger())
    monkeypatch.setattr(host_module, "_prepare_child_plugin_import_roots", lambda *args, **kwargs: None)
    monkeypatch.setattr(host_module, "_prepare_child_current_plugin_import_root", lambda *args, **kwargs: None)
    monkeypatch.setattr(host_module, "_prepare_child_plugin_vendor_path", lambda *args, **kwargs: None)
    monkeypatch.setattr(host_module, "_import_plugin_module", lambda *args, **kwargs: SimpleNamespace(DemoPlugin=_Plugin))
    monkeypatch.setattr(host_module, "ChildTransport", _ChildTransport)
    _patch_host_thread(monkeypatch, _ImmediateThread)

    host_module._plugin_process_runner(
        plugin_id="demo",
        entry_point="tests.fake:DemoPlugin",
        config_path=config_path,
        downlink_endpoint="ipc://down",
        uplink_endpoint="ipc://up",
        uplink_token="test-uplink-token",
        message_uplink_endpoint="ipc://msg",
        startup_options={
            "initial_config": initial_cfg,
            "initial_config_rev": 1,
            "initial_config_fingerprint": initial_fp,
        },
    )

    assert order == [
        "startup",
        "ready",
        "auto_custom",
        "lifecycle.command_loop_start",
    ]
    startup_payload = next(payload for payload in payloads if payload.get("req_id") == host_module.STARTUP_RESULT_REQ_ID)
    assert startup_payload["success"] is (not startup_warning)
    assert startup_payload["data"]["config_fingerprint"] == initial_fp
    assert effective_configs == [(1, initial_cfg)]


@pytest.mark.plugin_unit
@pytest.mark.asyncio
async def test_plugin_host_records_applied_config_only_after_ready_handshake(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    class _ReadyCommManager(_FakeCommManager):
        async def prepare_startup_wait(self) -> None:
            return

        async def wait_for_startup(self, timeout: float, allow_startup_error: bool = False) -> dict[str, object]:
            del timeout, allow_startup_error
            return {"status": "ready", "config_fingerprint": "sha256:ready"}

    comm_manager = _ReadyCommManager()

    class _FakeTransport:
        downlink_endpoint = "ipc://down"
        uplink_endpoint = "ipc://up"
        message_uplink_endpoint = "ipc://msg"

        def close(self) -> None:
            return

    monkeypatch.setattr(host_module, "HostTransport", _FakeTransport)
    monkeypatch.setattr(host_module, "PluginCommunicationResourceManager", lambda **_kwargs: comm_manager)
    monkeypatch.setattr(host_module.multiprocessing, "Event", lambda: SimpleNamespace(set=lambda: None))
    monkeypatch.setattr(host_module.multiprocessing, "Process", lambda **_kwargs: _FakeProcess())
    monkeypatch.setattr(host_module, "_refresh_child_storage_layout_env", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(host_module.state, "register_downlink_sender", lambda *_args, **_kwargs: None)

    plugin_host = host_module.PluginProcessHost(
        plugin_id="demo",
        entry_point="plugins.demo:DemoPlugin",
        config_path=tmp_path / "demo" / "plugin.toml",
    )

    startup_result = await plugin_host.start(startup_timeout=1.0)

    assert startup_result == {"status": "ready", "config_fingerprint": "sha256:ready"}
    assert plugin_host.applied_config_fingerprint == "sha256:ready"
    assert plugin_host.applied_config_loaded_at


@pytest.mark.plugin_unit
@pytest.mark.asyncio
@pytest.mark.parametrize("policy", ["warn", "ignore"])
async def test_plugin_host_records_loaded_config_for_tolerated_startup_warning(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    policy: str,
) -> None:
    class _WarningCommManager(_StartupErrorCommManager):
        async def wait_for_startup(self, timeout: float, allow_startup_error: bool = False) -> dict[str, object]:
            del timeout, allow_startup_error
            return {
                "status": "failed",
                "startup_error": "lifecycle.startup failed",
                "config_fingerprint": "sha256:loaded",
            }

    comm_manager = _WarningCommManager()

    class _FakeTransport:
        downlink_endpoint = "ipc://down"
        uplink_endpoint = "ipc://up"
        message_uplink_endpoint = "ipc://msg"

        def close(self) -> None:
            return

    monkeypatch.setattr(host_module, "HostTransport", _FakeTransport)
    monkeypatch.setattr(host_module, "PluginCommunicationResourceManager", lambda **_kwargs: comm_manager)
    monkeypatch.setattr(host_module.multiprocessing, "Event", lambda: SimpleNamespace(set=lambda: None))
    monkeypatch.setattr(host_module.multiprocessing, "Process", lambda **_kwargs: _FakeProcess())
    monkeypatch.setattr(host_module, "_refresh_child_storage_layout_env", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(host_module.state, "register_downlink_sender", lambda *_args, **_kwargs: None)

    plugin_host = host_module.PluginProcessHost(
        plugin_id="demo",
        entry_point="plugins.demo:DemoPlugin",
        config_path=tmp_path / "demo" / "plugin.toml",
    )

    startup_result = await plugin_host.start(startup_timeout=1.0, startup_failure=policy)

    assert startup_result["startup_error"] == "lifecycle.startup failed"
    assert plugin_host.applied_config_fingerprint == "sha256:loaded"
    assert plugin_host.applied_config_loaded_at


@pytest.mark.plugin_unit
def test_plugin_process_runner_cancels_trigger_without_run_id_before_closing_models(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import asyncio

    order: list[str] = []
    config_path = tmp_path / "demo" / "plugin.toml"
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text("[plugin]\nid='demo'\ntype='plugin'\n", encoding="utf-8")

    class _Plugin:
        def __init__(self, ctx) -> None:
            self.ctx = ctx

            async def dump(timeout: float = 3.0) -> dict[str, object]:
                del timeout
                return {}

            self.config = SimpleNamespace(dump=dump)

        def collect_entries(self, wrap_with_hooks: bool = True) -> dict[str, EventHandler]:
            return {}

        async def hang(self) -> None:
            order.append("started")
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                order.append("cancelled")
                raise

    class _Sender:
        def put(self, payload: dict[str, object], *, timeout: float | None = None) -> None:
            return

        def put_nowait(self, payload: dict[str, object]) -> None:
            return

    class _ChildTransport:
        def __init__(
            self,
            downlink_endpoint: str,
            uplink_endpoint: str,
            uplink_token: str,
            *,
            message_uplink_endpoint: str,
        ) -> None:
            del downlink_endpoint, uplink_endpoint, uplink_token, message_uplink_endpoint
            self.sent_trigger = False

        def channel_sender(self, channel: str) -> _Sender:
            return _Sender()

        async def recv_downlink(self, timeout_ms: int = 1000):
            if not self.sent_trigger:
                self.sent_trigger = True
                return (host_module.CH_CMD, {"type": "TRIGGER", "entry_id": "hang", "args": {}, "req_id": "r1"})
            for _ in range(500):
                if "started" in order:
                    break
                await asyncio.sleep(0.01)
            return (host_module.CH_CMD, {"type": "STOP"})

        def close(self) -> None:
            return

    original_cleanup = host_module._run_with_model_client_cleanup

    async def _recording_cleanup(ctx, awaitable):
        try:
            return await original_cleanup(ctx, awaitable)
        finally:
            order.append("models_closed")

    monkeypatch.setattr(host_module, "_setup_plugin_logger", lambda *args, **kwargs: _FakeLogger())
    monkeypatch.setattr(host_module, "_prepare_child_plugin_import_roots", lambda *args, **kwargs: None)
    monkeypatch.setattr(host_module, "_prepare_child_current_plugin_import_root", lambda *args, **kwargs: None)
    monkeypatch.setattr(host_module, "_prepare_child_plugin_vendor_path", lambda *args, **kwargs: None)
    monkeypatch.setattr(host_module, "_import_plugin_module", lambda *args, **kwargs: SimpleNamespace(DemoPlugin=_Plugin))
    monkeypatch.setattr(host_module, "ChildTransport", _ChildTransport)
    monkeypatch.setattr(host_module, "_run_with_model_client_cleanup", _recording_cleanup)

    host_module._plugin_process_runner(
        plugin_id="demo",
        entry_point="tests.fake:DemoPlugin",
        config_path=config_path,
        downlink_endpoint="ipc://down",
        uplink_endpoint="ipc://up",
        uplink_token="test-uplink-token",
        message_uplink_endpoint="ipc://msg",
    )

    # A trigger without _ctx.run_id must still be unwound before model clients close.
    assert order[:3] == ["started", "cancelled", "models_closed"]


@pytest.mark.plugin_unit
def test_plugin_process_runner_uses_timeout_when_reporting_crash(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    payloads: list[dict[str, object]] = []
    timeouts: list[float | None] = []
    config_path = tmp_path / "demo" / "plugin.toml"
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text("[plugin]\nid='demo'\ntype='adapter'\n", encoding="utf-8")

    class _Sender:
        def __init__(self, channel: str) -> None:
            self.channel = channel

        def put(self, payload: dict[str, object], *, timeout: float | None = None) -> None:
            payloads.append(payload)
            timeouts.append(timeout)

        def put_nowait(self, payload: dict[str, object]) -> None:
            self.put(payload)

    class _ChildTransport:
        def __init__(
            self,
            downlink_endpoint: str,
            uplink_endpoint: str,
            uplink_token: str,
            *,
            message_uplink_endpoint: str,
        ) -> None:
            del downlink_endpoint, uplink_endpoint, uplink_token, message_uplink_endpoint

        def channel_sender(self, channel: str) -> _Sender:
            return _Sender(channel)

        def close(self) -> None:
            return

    monkeypatch.setattr(host_module, "_setup_plugin_logger", lambda *args, **kwargs: _FakeLogger())
    monkeypatch.setattr(host_module, "_prepare_child_plugin_import_roots", lambda *args, **kwargs: None)
    monkeypatch.setattr(host_module, "_prepare_child_current_plugin_import_root", lambda *args, **kwargs: None)
    monkeypatch.setattr(host_module, "_prepare_child_plugin_vendor_path", lambda *args, **kwargs: None)
    monkeypatch.setattr(host_module, "ChildTransport", _ChildTransport)

    def _raise_import_error(*_args, **_kwargs):
        raise RuntimeError("import exploded")

    monkeypatch.setattr(host_module, "_import_plugin_module", _raise_import_error)

    with pytest.raises(RuntimeError, match="import exploded"):
        host_module._plugin_process_runner(
            plugin_id="demo",
            entry_point="tests.fake:DemoPlugin",
            config_path=config_path,
            downlink_endpoint="ipc://down",
            uplink_endpoint="ipc://up",
            uplink_token="test-uplink-token",
            message_uplink_endpoint="ipc://msg",
        )

    result_payloads = [
        payload
        for payload in payloads
        if payload.get("req_id") in {"CRASH", host_module.STARTUP_RESULT_REQ_ID}
    ]
    assert [payload["req_id"] for payload in result_payloads] == ["CRASH", host_module.STARTUP_RESULT_REQ_ID]
    assert timeouts == [10.0, 10.0]


@pytest.mark.plugin_unit
def test_plugin_process_runner_skips_auto_work_after_failed_startup_in_fail_mode(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    started_threads: list[str] = []
    payloads: list[dict[str, object]] = []
    config_path = tmp_path / "demo" / "plugin.toml"
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text("[plugin]\nid='demo'\ntype='adapter'\n", encoding="utf-8")

    startup_meta = EventMeta(event_type="lifecycle", id="startup")
    timer_meta = EventMeta(
        event_type="timer",
        id="tick",
        auto_start=True,
        extra={"mode": "interval", "seconds": 1},
    )
    auto_meta = EventMeta(
        event_type="custom_demo",
        id="boot",
        auto_start=True,
        extra={"trigger_method": "auto"},
    )

    async def _startup() -> None:
        raise RuntimeError("startup exploded")

    async def _timer() -> None:
        raise AssertionError("timer auto-start should not run")

    async def _auto_custom() -> None:
        raise AssertionError("custom auto-start should not run")

    setattr(_startup, host_module.EVENT_META_ATTR, startup_meta)
    setattr(_timer, host_module.EVENT_META_ATTR, timer_meta)
    setattr(_auto_custom, host_module.EVENT_META_ATTR, auto_meta)

    class _Plugin:
        def __init__(self, ctx) -> None:
            self.ctx = ctx

            async def dump(timeout: float = 3.0) -> dict[str, object]:
                del timeout
                return {}

            self.config = SimpleNamespace(dump=dump)

        def collect_entries(self, wrap_with_hooks: bool = True) -> dict[str, EventHandler]:
            return {
                "startup": EventHandler(meta=startup_meta, handler=_startup),
                "tick": EventHandler(meta=timer_meta, handler=_timer),
                "boot": EventHandler(meta=auto_meta, handler=_auto_custom),
            }

    class _Sender:
        def __init__(self, channel: str) -> None:
            self.channel = channel

        def put(self, payload: dict[str, object], *, timeout: float | None = None) -> None:
            payloads.append(payload)

        def put_nowait(self, payload: dict[str, object]) -> None:
            self.put(payload)

    class _ChildTransport:
        def __init__(
            self,
            downlink_endpoint: str,
            uplink_endpoint: str,
            uplink_token: str,
            *,
            message_uplink_endpoint: str,
        ) -> None:
            del downlink_endpoint, uplink_endpoint, uplink_token, message_uplink_endpoint

        def channel_sender(self, channel: str) -> _Sender:
            return _Sender(channel)

        async def recv_downlink(self, timeout_ms: int = 1000):
            return (host_module.CH_CMD, {"type": "STOP"})

        def close(self) -> None:
            return

    class _RecordingThread:
        def __init__(self, target, args=(), kwargs=None, daemon: bool | None = None) -> None:
            self.target = target

        def start(self) -> None:
            started_threads.append(getattr(self.target, "__name__", repr(self.target)))

    monkeypatch.setattr(host_module, "_setup_plugin_logger", lambda *args, **kwargs: _FakeLogger())
    monkeypatch.setattr(host_module, "_prepare_child_plugin_import_roots", lambda *args, **kwargs: None)
    monkeypatch.setattr(host_module, "_prepare_child_current_plugin_import_root", lambda *args, **kwargs: None)
    monkeypatch.setattr(host_module, "_prepare_child_plugin_vendor_path", lambda *args, **kwargs: None)
    monkeypatch.setattr(host_module, "_import_plugin_module", lambda *args, **kwargs: SimpleNamespace(DemoPlugin=_Plugin))
    monkeypatch.setattr(host_module, "ChildTransport", _ChildTransport)
    _patch_host_thread(monkeypatch, _RecordingThread)

    host_module._plugin_process_runner(
        plugin_id="demo",
        entry_point="tests.fake:DemoPlugin",
        config_path=config_path,
        downlink_endpoint="ipc://down",
        uplink_endpoint="ipc://up",
        uplink_token="test-uplink-token",
        message_uplink_endpoint="ipc://msg",
        startup_options={"startup_failure": "fail"},
    )

    startup_payload = next(payload for payload in payloads if payload.get("req_id") == host_module.STARTUP_RESULT_REQ_ID)
    assert startup_payload["success"] is False
    assert "startup exploded" in str(startup_payload["error"])
    assert started_threads == []


@pytest.mark.plugin_unit
def test_plugin_host_keeps_active_layout_when_default_policy_differs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    from utils import config_manager
    from utils.storage_policy import save_storage_policy

    selected_root = tmp_path / "isolated" / "data"
    anchor_root = tmp_path / "isolated" / "anchor"
    default_parent = tmp_path / "default"
    manager = SimpleNamespace(
        app_name="N.E.K.O",
        app_docs_dir=selected_root,
        anchor_root=anchor_root,
        _get_standard_data_directory_candidates=lambda: [default_parent],
    )
    save_storage_policy(manager, selected_root=default_parent / manager.app_name, selection_source="default")
    monkeypatch.setattr(config_manager, "get_config_manager", lambda **_kwargs: manager)

    layout = host_module._resolve_current_storage_layout()

    assert layout["selected_root"] == str(selected_root)
    assert layout["anchor_root"] == str(anchor_root)
    assert layout["cloudsave_root"] == str(anchor_root / "cloudsave")
    env = storage_layout_module.export_storage_layout_to_env(layout, environ={})
    assert env["NEKO_STORAGE_ANCHOR_ROOT"] == str(default_parent / manager.app_name)
    assert env["NEKO_STORAGE_SELECTED_ROOT"] == str(selected_root)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    assert storage_layout_module.get_runtime_anchor_override() == str(anchor_root)


@pytest.mark.plugin_unit
@pytest.mark.asyncio
async def test_plugin_process_start_refreshes_storage_layout_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    selected_root = tmp_path / "selected-root"
    calls: list[dict[str, object]] = []

    monkeypatch.delenv("NEKO_STORAGE_SELECTED_ROOT", raising=False)
    monkeypatch.setattr(host_module.state, "register_downlink_sender", lambda *_args, **_kwargs: None)

    class _FakeTransport:
        downlink_endpoint = "ipc://down"
        uplink_endpoint = "ipc://up"
        message_uplink_endpoint = "ipc://msg"

        def close(self) -> None:
            self.closed = True

    monkeypatch.setattr(host_module, "HostTransport", _FakeTransport)
    monkeypatch.setattr(host_module, "PluginCommunicationResourceManager", lambda **_kwargs: _FakeCommManager())
    monkeypatch.setattr(host_module.multiprocessing, "Event", lambda: object())
    monkeypatch.setattr(host_module.multiprocessing, "Process", lambda **_kwargs: _FakeProcess())

    monkeypatch.setattr(
        host_module,
        "_resolve_current_storage_layout",
        lambda: {"selected_root": str(selected_root), "anchor_root": str(tmp_path / "anchor")},
    )

    def _export(layout: dict[str, object]) -> None:
        calls.append(layout)
        host_module.os.environ["NEKO_STORAGE_SELECTED_ROOT"] = str(layout["selected_root"])

    monkeypatch.setattr(storage_layout_module, "export_storage_layout_to_env", _export)

    plugin_host = host_module.PluginProcessHost(
        plugin_id="demo",
        entry_point="plugins.demo:DemoPlugin",
        config_path=tmp_path / "demo" / "plugin.toml",
    )

    await plugin_host.start()

    assert calls == [{"selected_root": str(selected_root), "anchor_root": str(tmp_path / "anchor")}]
    assert host_module.os.environ["NEKO_STORAGE_SELECTED_ROOT"] == str(selected_root)


@pytest.mark.plugin_unit
@pytest.mark.asyncio
async def test_plugin_process_start_removes_downlink_sender_when_spawn_fails(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    registered: list[str] = []
    removed: list[str] = []

    class _FakeTransport:
        downlink_endpoint = "ipc://down"
        uplink_endpoint = "ipc://up"
        message_uplink_endpoint = "ipc://msg"

        def close(self) -> None:
            self.closed = True

    class _FailingProcess:
        pid = None
        exitcode = None

        def is_alive(self) -> bool:
            return False

        def start(self) -> None:
            raise RuntimeError("spawn boom")

    comm_manager = _FakeCommManager()
    monkeypatch.setattr(host_module, "HostTransport", _FakeTransport)
    monkeypatch.setattr(host_module, "PluginCommunicationResourceManager", lambda **_kwargs: comm_manager)
    monkeypatch.setattr(host_module.multiprocessing, "Event", lambda: SimpleNamespace(set=lambda: None))
    monkeypatch.setattr(host_module.multiprocessing, "Process", lambda **_kwargs: _FailingProcess())
    monkeypatch.setattr(host_module, "_refresh_child_storage_layout_env", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(host_module.state, "register_downlink_sender", lambda plugin_id, _sender: registered.append(plugin_id))
    monkeypatch.setattr(host_module.state, "remove_downlink_sender", lambda plugin_id: removed.append(plugin_id))

    plugin_host = host_module.PluginProcessHost(
        plugin_id="demo",
        entry_point="plugins.demo:DemoPlugin",
        config_path=tmp_path / "demo" / "plugin.toml",
    )

    with pytest.raises(RuntimeError, match="spawn boom"):
        await plugin_host.start()

    assert registered == ["demo"]
    assert removed == ["demo"]
    assert getattr(plugin_host.transport, "closed", False) is True
    assert comm_manager.shutdown_timeout == host_module.PLUGIN_SHUTDOWN_TIMEOUT


@pytest.mark.plugin_unit
@pytest.mark.asyncio
async def test_abort_startup_after_failure_removes_downlink_sender(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    removed: list[str] = []

    class _FakeTransport:
        downlink_endpoint = "ipc://down"
        uplink_endpoint = "ipc://up"
        message_uplink_endpoint = "ipc://msg"

        def close(self) -> None:
            self.closed = True

    comm_manager = _FakeCommManager()
    monkeypatch.setattr(host_module, "HostTransport", _FakeTransport)
    monkeypatch.setattr(host_module, "PluginCommunicationResourceManager", lambda **_kwargs: comm_manager)
    monkeypatch.setattr(host_module.multiprocessing, "Event", lambda: SimpleNamespace(set=lambda: None))
    monkeypatch.setattr(host_module.multiprocessing, "Process", lambda **_kwargs: _FakeProcess())
    monkeypatch.setattr(host_module.state, "remove_downlink_sender", lambda plugin_id: removed.append(plugin_id))

    plugin_host = host_module.PluginProcessHost(
        plugin_id="demo",
        entry_point="plugins.demo:DemoPlugin",
        config_path=tmp_path / "demo" / "plugin.toml",
    )

    await plugin_host._abort_startup_after_failure(timeout=0.01)

    assert removed == ["demo"]
    assert comm_manager.stop_sent is True
    assert comm_manager.shutdown_timeout == 0.01
    assert getattr(plugin_host.transport, "closed", False) is True


@pytest.mark.plugin_unit
@pytest.mark.asyncio
async def test_plugin_process_start_keeps_running_on_startup_error_by_default(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    removed: list[str] = []

    class _FakeTransport:
        downlink_endpoint = "ipc://down"
        uplink_endpoint = "ipc://up"
        message_uplink_endpoint = "ipc://msg"

        def close(self) -> None:
            self.closed = True

    comm_manager = _StartupErrorCommManager()
    monkeypatch.setattr(host_module, "HostTransport", _FakeTransport)
    monkeypatch.setattr(host_module, "PluginCommunicationResourceManager", lambda **_kwargs: comm_manager)
    monkeypatch.setattr(host_module.multiprocessing, "Event", lambda: SimpleNamespace(set=lambda: None))
    monkeypatch.setattr(host_module.multiprocessing, "Process", lambda **_kwargs: _FakeProcess())
    monkeypatch.setattr(host_module, "_refresh_child_storage_layout_env", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(host_module.state, "register_downlink_sender", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(host_module.state, "remove_downlink_sender", lambda plugin_id: removed.append(plugin_id))

    plugin_host = host_module.PluginProcessHost(
        plugin_id="demo",
        entry_point="plugins.demo:DemoPlugin",
        config_path=tmp_path / "demo" / "plugin.toml",
    )

    startup_result = await plugin_host.start(startup_timeout=1.0)

    assert startup_result == {"status": "failed", "startup_error": "lifecycle.startup failed"}
    assert comm_manager.allow_startup_error is True
    assert getattr(comm_manager, "stop_sent", False) is False
    assert getattr(comm_manager, "shutdown_timeout", None) is None
    assert getattr(plugin_host.transport, "closed", False) is False
    assert removed == []
    assert plugin_host.applied_config_fingerprint is None
    assert plugin_host.applied_config_loaded_at is None


@pytest.mark.plugin_unit
@pytest.mark.asyncio
async def test_plugin_process_start_aborts_on_startup_error_in_fail_mode(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    removed: list[str] = []

    class _FakeTransport:
        downlink_endpoint = "ipc://down"
        uplink_endpoint = "ipc://up"
        message_uplink_endpoint = "ipc://msg"

        def close(self) -> None:
            self.closed = True

    comm_manager = _StartupErrorCommManager()
    monkeypatch.setattr(host_module, "HostTransport", _FakeTransport)
    monkeypatch.setattr(host_module, "PluginCommunicationResourceManager", lambda **_kwargs: comm_manager)
    monkeypatch.setattr(host_module.multiprocessing, "Event", lambda: SimpleNamespace(set=lambda: None))
    monkeypatch.setattr(host_module.multiprocessing, "Process", lambda **_kwargs: _FakeProcess())
    monkeypatch.setattr(host_module, "_refresh_child_storage_layout_env", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(host_module.state, "register_downlink_sender", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(host_module.state, "remove_downlink_sender", lambda plugin_id: removed.append(plugin_id))

    plugin_host = host_module.PluginProcessHost(
        plugin_id="demo",
        entry_point="plugins.demo:DemoPlugin",
        config_path=tmp_path / "demo" / "plugin.toml",
    )

    with pytest.raises(host_module.PluginLifecycleError, match="lifecycle\\.startup failed"):
        await plugin_host.start(startup_timeout=1.0, startup_failure="fail")

    assert comm_manager.allow_startup_error is False
    assert comm_manager.stop_sent is True
    assert comm_manager.shutdown_timeout == host_module.PLUGIN_SHUTDOWN_TIMEOUT
    assert getattr(plugin_host.transport, "closed", False) is True
    assert removed == ["demo"]


@pytest.mark.plugin_unit
@pytest.mark.asyncio
async def test_plugin_process_start_passes_startup_failure_policy_to_child(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    captured_startup_options: list[dict[str, object]] = []

    class _FakeTransport:
        downlink_endpoint = "ipc://down"
        uplink_endpoint = "ipc://up"
        message_uplink_endpoint = "ipc://msg"

        def close(self) -> None:
            self.closed = True

    class _CapturingProcess(_FakeProcess):
        def __init__(self, **kwargs) -> None:
            super().__init__()
            self.args = kwargs["args"]

        def start(self) -> None:
            # startup_options is the eighth positional argument of
            # _plugin_process_runner; the endpoints after it travel as kwargs.
            startup_options = self.args[7]
            captured_startup_options.append(
                dict(startup_options)
                if isinstance(startup_options, dict)
                else startup_options
            )
            super().start()

    comm_manager = _StartupErrorCommManager()
    monkeypatch.setattr(host_module, "HostTransport", _FakeTransport)
    monkeypatch.setattr(host_module, "PluginCommunicationResourceManager", lambda **_kwargs: comm_manager)
    monkeypatch.setattr(host_module.multiprocessing, "Event", lambda: SimpleNamespace(set=lambda: None))
    monkeypatch.setattr(host_module.multiprocessing, "Process", lambda **kwargs: _CapturingProcess(**kwargs))
    monkeypatch.setattr(host_module, "_refresh_child_storage_layout_env", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(host_module.state, "register_downlink_sender", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(host_module.state, "remove_downlink_sender", lambda _plugin_id: None)

    plugin_host = host_module.PluginProcessHost(
        plugin_id="demo",
        entry_point="plugins.demo:DemoPlugin",
        config_path=tmp_path / "demo" / "plugin.toml",
    )

    with pytest.raises(host_module.PluginLifecycleError, match="lifecycle\\.startup failed"):
        await plugin_host.start(startup_timeout=1.0, startup_failure="fail")

    assert captured_startup_options == [{"startup_failure": "fail"}]



@pytest.mark.plugin_unit
@pytest.mark.asyncio
async def test_plugin_host_start_precomputes_startup_config_snapshot_and_cleans_options(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    captured_startup_options: list[dict[str, object]] = []
    lock_events: list[str] = []

    class _TrackingLock:
        def __enter__(self) -> "_TrackingLock":
            lock_events.append("enter")
            return self

        def __exit__(self, *_args: object) -> None:
            lock_events.append("exit")

    class _FakeTransport:
        downlink_endpoint = "ipc://down"
        uplink_endpoint = "ipc://up"
        message_uplink_endpoint = "ipc://msg"

        def close(self) -> None:
            self.closed = True

    class _ReadyCommManager(_FakeCommManager):
        async def prepare_startup_wait(self) -> None:
            self.prepared = True

        async def wait_for_startup(
            self, timeout: float, allow_startup_error: bool = False
        ) -> dict[str, object]:
            return {"status": "ready", "config_fingerprint": "fp-startup-1"}

    class _CapturingProcess(_FakeProcess):
        def __init__(self, **kwargs) -> None:
            super().__init__()
            self.args = kwargs["args"]

        def start(self) -> None:
            startup_options = self.args[7]
            captured_startup_options.append(
                dict(startup_options)
                if isinstance(startup_options, dict)
                else startup_options
            )
            super().start()

    from plugin.core import config_locking as config_locking_module
    from plugin.server.infrastructure import config_resolver as config_resolver_module

    expected_cfg = {"plugin": {"id": "demo", "entry": "demo:Plugin"}, "feature": {"enabled": True}}

    def _fake_resolve_from_path(
        plugin_id: str,
        *,
        config_path: Path,
        include_effective_config: bool = True,
        **_kwargs: object,
    ) -> dict[str, object]:
        assert plugin_id == "demo"
        assert lock_events == ["enter"]
        assert include_effective_config is True
        return {
            "effective_config": dict(expected_cfg),
            "config_fingerprint": "fp-startup-1",
        }

    comm_manager = _ReadyCommManager()
    monkeypatch.setattr(host_module, "HostTransport", _FakeTransport)
    monkeypatch.setattr(host_module, "PluginCommunicationResourceManager", lambda **_kwargs: comm_manager)
    monkeypatch.setattr(host_module.multiprocessing, "Event", lambda: SimpleNamespace(set=lambda: None))
    monkeypatch.setattr(host_module.multiprocessing, "Process", lambda **kwargs: _CapturingProcess(**kwargs))
    monkeypatch.setattr(host_module, "_refresh_child_storage_layout_env", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(host_module.state, "register_downlink_sender", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(host_module.state, "remove_downlink_sender", lambda _plugin_id: None)
    monkeypatch.setattr(config_locking_module, "get_plugin_update_lock", lambda _pid: _TrackingLock())
    monkeypatch.setattr(config_resolver_module, "resolve_plugin_config_from_path", _fake_resolve_from_path)

    manifest_path = tmp_path / "demo" / "plugin.toml"
    manifest_path.parent.mkdir(parents=True)
    manifest_path.write_text('[plugin]\nid = "demo"\n', encoding="utf-8")

    plugin_host = host_module.PluginProcessHost(
        plugin_id="demo",
        entry_point="plugins.demo:DemoPlugin",
        config_path=manifest_path,
    )

    await plugin_host.start(startup_timeout=2.0, startup_failure="warn")

    assert lock_events == ["enter", "exit", "enter", "exit"]
    assert len(captured_startup_options) == 1
    assert captured_startup_options[0]["initial_config"] == expected_cfg
    assert captured_startup_options[0]["initial_config_rev"] == 1
    assert captured_startup_options[0]["initial_config_fingerprint"] == "fp-startup-1"
    # Startup config keys must be scrubbed from host._startup_options after spawn.
    assert "initial_config" not in plugin_host._startup_options
    assert "initial_config_rev" not in plugin_host._startup_options
    assert "initial_config_fingerprint" not in plugin_host._startup_options
    assert plugin_host._config_rev == 1
    assert plugin_host._live_config is None
    assert plugin_host.applied_config_fingerprint == "fp-startup-1"


@pytest.mark.plugin_unit
@pytest.mark.asyncio
async def test_config_update_command_monotonic_rev_and_full_snapshot_replace(tmp_path: Path) -> None:
    from plugin.core.context import PluginContext

    ctx = PluginContext(
        plugin_id="demo",
        logger=_FakeLogger(),
        config_path=tmp_path / "plugin.toml",
        status_queue=None,
        _effective_config={"plugin": {"id": "demo"}, "feature": {"keep": 1, "drop": 2}},
        _config_rev=1,
    )
    refreshed: list[dict[str, object]] = []
    ctx._refresh_instance_runtime_config = lambda cfg: refreshed.append(host_module.copy.deepcopy(cfg))  # type: ignore[method-assign]

    seen_calls: list[tuple[dict[str, object], dict[str, object], str]] = []

    def _on_config_change(*, old_config: dict[str, object], new_config: dict[str, object], mode: str) -> None:
        seen_calls.append((old_config, new_config, mode))

    # 1. Monotonic rev=2 with mode="permanent" replaces entire snapshot (removing "drop").
    sender = _FakeResponseSender()
    await host_module._handle_config_update_command(
        msg={
            "req_id": "req-perm-2",
            "config": {"plugin": {"id": "demo"}, "feature": {"keep": 10}},
            "mode": "permanent",
            "replace": True,
            "config_rev": 2,
        },
        ctx=ctx,
        events_by_type={"lifecycle": {"config_change": _on_config_change}},
        plugin_id="demo",
        res_sender=sender,
        logger=_FakeLogger(),
    )

    assert sender.payloads[-1]["success"] is True
    assert sender.payloads[-1]["data"] == {
        "mode": "permanent",
        "config_applied": True,
        "handler_called": True,
    }
    assert ctx._config_rev == 2
    assert ctx._effective_config == {"plugin": {"id": "demo"}, "feature": {"keep": 10}}
    assert refreshed == [{"plugin": {"id": "demo"}, "feature": {"keep": 10}}]
    assert seen_calls == [
        (
            {"plugin": {"id": "demo"}, "feature": {"keep": 1, "drop": 2}},
            {"plugin": {"id": "demo"}, "feature": {"keep": 10}},
            "permanent",
        )
    ]

    # 2. Stale rev (<= current rev) is ignored cleanly without calling handler or mutating cache.
    sender_stale = _FakeResponseSender()
    await host_module._handle_config_update_command(
        msg={
            "req_id": "req-stale-2",
            "config": {"plugin": {"id": "demo"}, "feature": {"keep": 999}},
            "mode": "temporary",
            "replace": True,
            "config_rev": 2,
        },
        ctx=ctx,
        events_by_type={"lifecycle": {"config_change": _on_config_change}},
        plugin_id="demo",
        res_sender=sender_stale,
        logger=_FakeLogger(),
    )

    assert sender_stale.payloads[-1]["success"] is True
    assert sender_stale.payloads[-1]["data"] == {
        "mode": "temporary",
        "config_applied": False,
        "stale": True,
        "handler_called": False,
    }
    assert ctx._config_rev == 2
    assert ctx._effective_config == {"plugin": {"id": "demo"}, "feature": {"keep": 10}}
    assert len(seen_calls) == 1


@pytest.mark.plugin_unit
@pytest.mark.asyncio
async def test_config_update_error_handling_temporary_rolls_back_permanent_and_sync_keep_snapshot(
    tmp_path: Path,
) -> None:
    from plugin.core.context import PluginContext

    def _failing_handler(**_kwargs: object) -> None:
        raise RuntimeError("handler boom")

    # 1. mode="temporary": child rolls back old snapshot and refreshes runtime helpers.
    ctx_temp = PluginContext(
        plugin_id="demo",
        logger=_FakeLogger(),
        config_path=tmp_path / "plugin.toml",
        status_queue=None,
        _effective_config={"plugin": {"store": {"enabled": False}}},
        _config_rev=1,
    )
    refreshed_temp: list[dict[str, object]] = []
    ctx_temp._refresh_instance_runtime_config = lambda cfg: refreshed_temp.append(host_module.copy.deepcopy(cfg))  # type: ignore[method-assign]

    sender_temp = _FakeResponseSender()
    await host_module._handle_config_update_command(
        msg={
            "req_id": "req-temp-fail",
            "config": {"plugin": {"store": {"enabled": True}}},
            "mode": "temporary",
            "replace": True,
            "config_rev": 2,
        },
        ctx=ctx_temp,
        events_by_type={"lifecycle": {"config_change": _failing_handler}},
        plugin_id="demo",
        res_sender=sender_temp,
        logger=_FakeLogger(),
    )

    assert sender_temp.payloads[-1]["success"] is False
    assert "config_change handler failed" in str(sender_temp.payloads[-1]["error"])
    assert ctx_temp._effective_config == {"plugin": {"store": {"enabled": False}}}
    assert refreshed_temp == [
        {"plugin": {"store": {"enabled": True}}},
        {"plugin": {"store": {"enabled": False}}},
    ]

    # 2. mode="permanent": disk is already committed -> child keeps new snapshot (no rollback).
    ctx_perm = PluginContext(
        plugin_id="demo",
        logger=_FakeLogger(),
        config_path=tmp_path / "plugin.toml",
        status_queue=None,
        _effective_config={"plugin": {"store": {"enabled": False}}},
        _config_rev=1,
    )
    refreshed_perm: list[dict[str, object]] = []
    ctx_perm._refresh_instance_runtime_config = lambda cfg: refreshed_perm.append(host_module.copy.deepcopy(cfg))  # type: ignore[method-assign]

    sender_perm = _FakeResponseSender()
    await host_module._handle_config_update_command(
        msg={
            "req_id": "req-perm-fail",
            "config": {"plugin": {"store": {"enabled": True}}},
            "mode": "permanent",
            "replace": True,
            "config_rev": 2,
        },
        ctx=ctx_perm,
        events_by_type={"lifecycle": {"config_change": _failing_handler}},
        plugin_id="demo",
        res_sender=sender_perm,
        logger=_FakeLogger(),
    )

    assert sender_perm.payloads[-1]["success"] is False
    assert "config_change handler failed" in str(sender_perm.payloads[-1]["error"])
    assert ctx_perm._config_rev == 2
    assert ctx_perm._effective_config == {"plugin": {"store": {"enabled": True}}}
    assert refreshed_perm == [{"plugin": {"store": {"enabled": True}}}]

    # 3. mode="sync": disk is already committed -> child keeps synced snapshot (no rollback).
    ctx_sync = PluginContext(
        plugin_id="demo",
        logger=_FakeLogger(),
        config_path=tmp_path / "plugin.toml",
        status_queue=None,
        _effective_config={"plugin": {"store": {"enabled": False}}, "stale": 1},
        _config_rev=2,
    )
    sender_sync = _FakeResponseSender()
    await host_module._handle_config_update_command(
        msg={
            "req_id": "req-sync-fail",
            "config": {"plugin": {"store": {"enabled": True}}},
            "mode": "sync",
            "replace": True,
            "config_rev": 3,
        },
        ctx=ctx_sync,
        events_by_type={"lifecycle": {"config_change": _failing_handler}},
        plugin_id="demo",
        res_sender=sender_sync,
        logger=_FakeLogger(),
    )

    assert sender_sync.payloads[-1]["success"] is False
    assert ctx_sync._config_rev == 3
    assert ctx_sync._effective_config == {"plugin": {"store": {"enabled": True}}}


@pytest.mark.plugin_unit
@pytest.mark.asyncio
async def test_hot_update_mode_sync_pushes_persisted_config_clears_live_overlay_and_updates_fingerprint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.server.application.config import hot_update_service
    from plugin.server.domain.errors import ServerDomainError
    from plugin.server.infrastructure.config_fingerprint import fingerprint_config

    persisted_cfg = {
        "plugin": {"id": "demo", "entry": "demo:Plugin"},
        "feature": {"enabled": True, "threshold": 7},
    }
    persisted_fp = fingerprint_config(persisted_cfg)

    sent_calls: list[dict[str, object]] = []

    class _FakeHost:
        def __init__(self) -> None:
            self._config_rev = 1
            self._live_config: dict[str, object] | None = None
            self.applied_config_fingerprint: str | None = persisted_fp
            self.applied_config_loaded_at: str | None = None

        async def send_config_update(
            self,
            config: dict[str, object],
            mode: str = "temporary",
            profile: str | None = None,
            timeout: float = 10.0,
            replace: bool = True,
            config_rev: int | None = None,
        ) -> dict[str, object]:
            sent_calls.append(
                {
                    "config": host_module.copy.deepcopy(config),
                    "mode": mode,
                    "profile": profile,
                    "replace": replace,
                    "config_rev": config_rev,
                }
            )
            return {"mode": mode, "config_applied": True, "handler_called": True}

    fake_host = _FakeHost()
    monkeypatch.setattr(hot_update_service, "_get_host_sync", lambda _pid: fake_host)
    monkeypatch.setattr(
        hot_update_service,
        "resolve_plugin_config",
        lambda _pid, **_kwargs: {
            "effective_config": host_module.copy.deepcopy(persisted_cfg),
            "config_fingerprint": persisted_fp,
        },
    )

    # First apply a temporary overlay -> populates _live_config and bumps rev to 2.
    temp_result = await hot_update_service.hot_update_plugin_config(
        plugin_id="demo",
        updates={"feature": {"threshold": 99}, "plugin": {"id": "spoofed"}},
        mode="temporary",
    )
    assert temp_result["hot_reloaded"] is True
    assert fake_host._config_rev == 2
    assert fake_host._live_config is not None
    # Manifest [plugin] must remain intact despite spoofed update.
    assert fake_host._live_config["plugin"] == {"id": "demo", "entry": "demo:Plugin"}
    assert fake_host._live_config["feature"] == {"enabled": True, "threshold": 99}
    assert fake_host.applied_config_fingerprint == fingerprint_config(fake_host._live_config)

    # Now run mode="sync" with updates=None -> pushes full persisted config, clears _live_config, rev=3.
    sync_result = await hot_update_service.hot_update_plugin_config(
        plugin_id="demo",
        updates=None,
        mode="sync",
    )
    assert sync_result["success"] is True
    assert sync_result["mode"] == "sync"
    assert sync_result["hot_reloaded"] is True
    assert sync_result["requires_reload"] is False
    assert fake_host._config_rev == 3
    assert fake_host._live_config is None
    assert fake_host.applied_config_fingerprint == persisted_fp
    assert sent_calls[-1] == {
        "config": persisted_cfg,
        "mode": "sync",
        "profile": None,
        "replace": True,
        "config_rev": 3,
    }

    # mode="sync" rejects with 400 PLUGIN_NOT_RUNNING when plugin is not running.
    monkeypatch.setattr(hot_update_service, "_get_host_sync", lambda _pid: None)
    with pytest.raises(ServerDomainError) as exc_info:
        await hot_update_service.hot_update_plugin_config(
            plugin_id="demo",
            updates={},
            mode="sync",
        )
    assert exc_info.value.status_code == 400
    assert exc_info.value.code == "PLUGIN_NOT_RUNNING"


@pytest.mark.plugin_unit
@pytest.mark.asyncio
async def test_hot_update_releases_plugin_lock_before_zmq_send_allowing_reentrant_config_dump_and_rpc(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import asyncio
    from plugin.core.context import PluginContext
    from plugin.server.application.config import hot_update_service
    from plugin.server.infrastructure.config_fingerprint import fingerprint_config
    from plugin.server.infrastructure.config_locking import get_plugin_update_lock

    plugin_id = "demo_reentrant_lock_test"
    initial_cfg = {"plugin": {"id": plugin_id}, "feature": {"count": 1}}
    next_cfg = {"plugin": {"id": plugin_id}, "feature": {"count": 2}}

    ctx = PluginContext(
        plugin_id=plugin_id,
        logger=_FakeLogger(),
        config_path=tmp_path / "plugin.toml",
        status_queue=None,
        _effective_config=initial_cfg,
        _config_rev=1,
    )

    reentrant_observations: dict[str, object] = {}

    async def _reentrant_config_change(**_kwargs: object) -> None:
        # 1. Child calls self.config.dump() / ctx.get_own_config() inside config_change.
        own_payload = await ctx.get_own_config()
        reentrant_observations["child_dump"] = own_payload["config"]
        # 2. Simulate a host-side RPC acquiring get_plugin_update_lock from another worker thread.
        # If hot_update_plugin_config held get_plugin_update_lock across send_config_update,
        # acquiring it from a separate thread would deadlock!
        def _acquire_from_other_thread() -> bool:
            lock = get_plugin_update_lock(plugin_id)
            acquired = lock.acquire(timeout=2.0)
            if acquired:
                lock.release()
            return acquired

        reentrant_observations["other_thread_acquired_lock"] = await asyncio.to_thread(
            _acquire_from_other_thread
        )

    class _LoopbackHost:
        def __init__(self) -> None:
            self._config_rev = 1
            self._live_config: dict[str, object] | None = None
            self.applied_config_fingerprint: str | None = fingerprint_config(initial_cfg)
            self.applied_config_loaded_at: str | None = None

        async def send_config_update(
            self,
            config: dict[str, object],
            mode: str = "temporary",
            profile: str | None = None,
            timeout: float = 10.0,
            replace: bool = True,
            config_rev: int | None = None,
        ) -> dict[str, object]:
            sender = _FakeResponseSender()
            await host_module._handle_config_update_command(
                msg={
                    "req_id": "req-reentrant",
                    "config": config,
                    "mode": mode,
                    "profile": profile,
                    "replace": replace,
                    "config_rev": config_rev,
                },
                ctx=ctx,
                events_by_type={"lifecycle": {"config_change": _reentrant_config_change}},
                plugin_id=plugin_id,
                res_sender=sender,
                logger=_FakeLogger(),
            )
            payload = sender.payloads[-1]
            assert payload["success"] is True, payload
            return dict(payload["data"])

    loopback_host = _LoopbackHost()
    monkeypatch.setattr(hot_update_service, "_get_host_sync", lambda _pid: loopback_host)
    monkeypatch.setattr(hot_update_service, "update_plugin_config", lambda _pid, _u: {"success": True})
    monkeypatch.setattr(
        hot_update_service,
        "resolve_plugin_config",
        lambda _pid, **_kwargs: {
            "effective_config": host_module.copy.deepcopy(next_cfg),
            "config_fingerprint": fingerprint_config(next_cfg),
        },
    )

    result = await hot_update_service.hot_update_plugin_config(
        plugin_id=plugin_id,
        updates={"feature": {"count": 2}},
        mode="permanent",
    )

    assert result["hot_reloaded"] is True
    assert reentrant_observations["child_dump"] == next_cfg
    assert reentrant_observations["other_thread_acquired_lock"] is True
    assert loopback_host._config_rev == 2
    assert loopback_host.applied_config_fingerprint == fingerprint_config(next_cfg)


@pytest.mark.plugin_unit
@pytest.mark.asyncio
async def test_hot_update_error_and_timeout_fingerprint_and_live_config_semantics(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin._types.exceptions import PluginExecutionError
    from plugin.server.application.config import hot_update_service
    from plugin.server.domain.errors import ServerDomainError
    from plugin.server.infrastructure.config_fingerprint import fingerprint_config

    persisted_cfg = {"plugin": {"id": "demo"}, "feature": {"v": 1}}
    next_persisted_cfg = {"plugin": {"id": "demo"}, "feature": {"v": 2}}
    initial_fp = fingerprint_config(persisted_cfg)

    class _FailingHost:
        def __init__(self, exc: BaseException) -> None:
            self._exc = exc
            self._config_rev = 1
            self._live_config: dict[str, object] | None = {"plugin": {"id": "demo"}, "feature": {"v": 10}}
            self.applied_config_fingerprint: str | None = initial_fp
            self.applied_config_loaded_at: str | None = None

        async def send_config_update(self, **_kwargs: object) -> dict[str, object]:
            raise self._exc

    # 1. Temporary failure restores _live_config, keeps applied_config_fingerprint unchanged, and raises domain error.
    temp_host = _FailingHost(PluginExecutionError("demo", "config_change", "config_change handler failed: boom"))
    monkeypatch.setattr(hot_update_service, "_get_host_sync", lambda _pid: temp_host)
    monkeypatch.setattr(
        hot_update_service,
        "resolve_plugin_config",
        lambda _pid, **_kwargs: {
            "effective_config": host_module.copy.deepcopy(persisted_cfg),
            "config_fingerprint": initial_fp,
        },
    )
    with pytest.raises(ServerDomainError) as temp_exc:
        await hot_update_service.hot_update_plugin_config(
            plugin_id="demo",
            updates={"feature": {"v": 99}},
            mode="temporary",
        )
    assert temp_exc.value.code == "PLUGIN_CONFIG_HOT_UPDATE_FAILED"
    assert temp_host._live_config == {"plugin": {"id": "demo"}, "feature": {"v": 10}}
    assert temp_host.applied_config_fingerprint == initial_fp

    # 2. Permanent handler failure clears _live_config, leaves applied_config_fingerprint un-updated (pending), and raises.
    perm_err_host = _FailingHost(PluginExecutionError("demo", "config_change", "config_change handler failed: boom"))
    monkeypatch.setattr(hot_update_service, "_get_host_sync", lambda _pid: perm_err_host)
    monkeypatch.setattr(hot_update_service, "update_plugin_config", lambda _pid, _u: {"success": True})
    monkeypatch.setattr(
        hot_update_service,
        "resolve_plugin_config",
        lambda _pid, **_kwargs: {
            "effective_config": host_module.copy.deepcopy(next_persisted_cfg),
            "config_fingerprint": fingerprint_config(next_persisted_cfg),
        },
    )
    with pytest.raises(ServerDomainError) as perm_exc:
        await hot_update_service.hot_update_plugin_config(
            plugin_id="demo",
            updates={"feature": {"v": 2}},
            mode="permanent",
        )
    assert perm_exc.value.code == "PLUGIN_CONFIG_HOT_UPDATE_FAILED"
    assert perm_err_host._live_config is None
    assert perm_err_host.applied_config_fingerprint == initial_fp

    # 3. Permanent timeout leaves applied_config_fingerprint un-updated (pending) and _live_config cleared.
    perm_timeout_host = _FailingHost(TimeoutError("timed out"))
    monkeypatch.setattr(hot_update_service, "_get_host_sync", lambda _pid: perm_timeout_host)
    perm_resp = await hot_update_service.hot_update_plugin_config(
        plugin_id="demo",
        updates={"feature": {"v": 2}},
        mode="permanent",
    )
    assert perm_resp["success"] is True
    assert "timeout" in str(perm_resp["message"]).lower()
    assert perm_timeout_host._live_config is None
    assert perm_timeout_host.applied_config_fingerprint == initial_fp


@pytest.mark.plugin_unit
@pytest.mark.asyncio
async def test_plugin_config_rpc_handlers_bump_rev_fingerprint_and_serve_temporary_live_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import time
    from plugin.core.rpc import RpcContext, RpcRemoteError
    from plugin.server.infrastructure.config_fingerprint import fingerprint_config
    from plugin.server.messaging.handlers import plugin_config as rpc_handlers

    fake_host = SimpleNamespace(
        _config_rev=2,
        _live_config={"plugin": {"id": "demo"}, "feature": {"temp": True}},
        applied_config_fingerprint="old-fp",
        applied_config_loaded_at=None,
    )
    monkeypatch.setattr(rpc_handlers, "_get_live_host_sync", lambda _pid: fake_host)

    rpc_ctx = RpcContext(
        request_id="req-1",
        from_plugin="demo",
        deadline=time.monotonic() + 10.0,
        trace_id="trace-1",
        depth=0,
    )

    # 1. handle_plugin_config_get serves host._live_config and host._config_rev when temporary overlay is active.
    got = await rpc_handlers.handle_plugin_config_get(rpc_ctx, {})
    assert got["config"] == {"plugin": {"id": "demo"}, "feature": {"temp": True}}
    assert got["config_rev"] == 2
    assert got["config_fingerprint"] == fingerprint_config(fake_host._live_config)

    # 2. handle_plugin_config_update commits -> bumps _config_rev, clears _live_config, updates fingerprint, returns rev+full_config.
    from plugin.server.application.config import command_service as command_service_mod

    updated_cfg = {"plugin": {"id": "demo"}, "feature": {"temp": False, "saved": 42}}

    def _fake_update_plugin_config(plugin_id: str, updates: dict[str, object], *, commit_guard: object = None) -> dict[str, object]:
        del updates, commit_guard
        return {"success": True, "plugin_id": plugin_id, "config": host_module.copy.deepcopy(updated_cfg)}

    monkeypatch.setattr(command_service_mod, "infrastructure_update_plugin_config", _fake_update_plugin_config)
    monkeypatch.setattr(
        rpc_handlers,
        "resolve_plugin_config",
        lambda _plugin_id, **_kwargs: {
            "effective_config": host_module.copy.deepcopy(updated_cfg),
        },
    )

    updated = await rpc_handlers.handle_plugin_config_update(rpc_ctx, {"updates": {"feature": {"saved": 42}}})
    assert updated["config_rev"] == 3
    assert updated["full_config"] == updated_cfg
    assert updated["config"] == updated_cfg
    assert updated["config_fingerprint"] == fingerprint_config(updated_cfg)
    assert updated["fingerprint"] == fingerprint_config(updated_cfg)
    assert fake_host._config_rev == 3
    assert fake_host._live_config is None
    assert fake_host.applied_config_fingerprint == fingerprint_config(updated_cfg)

    # 3. Persistence timeout raises RpcRemoteError(code="PERSISTENCE_TIMEOUT") instead of persisted=False fallback.
    async def _fake_timeout(**_kwargs: object) -> None:
        return None

    monkeypatch.setattr(rpc_handlers, "_persist_before_request_deadline", _fake_timeout)
    with pytest.raises(RpcRemoteError) as exc_info:
        await rpc_handlers.handle_plugin_config_update(rpc_ctx, {"updates": {"feature": {"saved": 99}}})
    assert exc_info.value.code == "PERSISTENCE_TIMEOUT"
    assert fake_host._config_rev == 3


@pytest.mark.plugin_unit
@pytest.mark.asyncio
async def test_routes_parse_and_render_toml_bypass_serialized_plugin_operation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.server.routes import config as config_routes

    serialized_calls: list[str] = []

    async def _fail_if_serialized(*_args: object, **_kwargs: object) -> object:
        serialized_calls.append("called")
        raise AssertionError("Read-only parse/render TOML route must not enter _dispatch_config_write")

    async def _fake_parse_toml(*, plugin_id: str, toml: str) -> dict[str, object]:
        return {"plugin_id": plugin_id, "config": {"feature": {"enabled": True}}}

    async def _fake_render_toml(*, plugin_id: str, config: dict[str, object]) -> dict[str, object]:
        return {"plugin_id": plugin_id, "toml": "[feature]\nenabled = true\n"}

    async def _fake_dispatch_access(_request: object, action: object, *, plugin_id: str, **kwargs: object) -> object:
        return await action(plugin_id=plugin_id, **kwargs)  # type: ignore[operator]

    monkeypatch.setattr(config_routes, "_dispatch_config_write", _fail_if_serialized)
    monkeypatch.setattr(config_routes, "_dispatch_config_access", _fake_dispatch_access)
    monkeypatch.setattr(config_routes.config_query_service, "parse_toml_to_config", _fake_parse_toml)
    monkeypatch.setattr(config_routes.config_query_service, "render_config_to_toml", _fake_render_toml)

    fake_request = SimpleNamespace(method="POST")
    parsed = await config_routes.parse_toml_to_config_endpoint(
        plugin_id="demo",
        payload=config_routes.ConfigTomlParseRequest(toml="[feature]\nenabled = true\n"),
        request=fake_request,  # type: ignore[arg-type]
    )
    rendered = await config_routes.render_config_to_toml_endpoint(
        plugin_id="demo",
        payload=config_routes.ConfigTomlRenderRequest(config={"feature": {"enabled": True}}),
        request=fake_request,  # type: ignore[arg-type]
    )

    assert serialized_calls == []
    assert parsed["config"] == {"feature": {"enabled": True}}
    assert "[feature]" in str(rendered["toml"])


@pytest.mark.plugin_unit
def test_plugin_process_runner_forwards_startup_vendor_key_to_audit_and_vendor_path(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    config_path = tmp_path / "demo" / "plugin.toml"
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text("[plugin]\nid='demo'\ntype='plugin'\n", encoding="utf-8")

    audit_calls: list[dict[str, object]] = []
    vendor_calls: list[dict[str, object]] = []

    class _Sender:
        def put(self, *_args: object, **_kwargs: object) -> None:
            return None

        def put_nowait(self, *_args: object, **_kwargs: object) -> None:
            return None

    class _ChildTransport:
        def __init__(self, *args: object, **kwargs: object) -> None:
            del args, kwargs

        def channel_sender(self, _channel: str) -> _Sender:
            return _Sender()

        def close(self) -> None:
            return None

    monkeypatch.setattr(host_module, "_setup_plugin_logger", lambda *args, **kwargs: _FakeLogger())
    monkeypatch.setattr(host_module, "_prepare_child_plugin_import_roots", lambda *args, **kwargs: None)
    monkeypatch.setattr(host_module, "_prepare_child_current_plugin_import_root", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        host_module,
        "_install_system_audit",
        lambda *args, **kwargs: audit_calls.append({"args": args, "kwargs": kwargs}) or None,
    )
    monkeypatch.setattr(
        host_module,
        "_prepare_child_plugin_vendor_path",
        lambda *args, **kwargs: vendor_calls.append({"args": args, "kwargs": kwargs}),
    )
    monkeypatch.setattr(
        host_module,
        "_import_plugin_module",
        lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("stop after vendor wiring")),
    )
    monkeypatch.setattr(host_module, "ChildTransport", _ChildTransport)

    vendor_key = "a" * 32
    with pytest.raises(RuntimeError, match="stop after vendor wiring"):
        host_module._plugin_process_runner(
            plugin_id="demo",
            entry_point="tests.fake:DemoPlugin",
            config_path=config_path,
            downlink_endpoint="ipc://down",
            uplink_endpoint="ipc://up",
            uplink_token="test-uplink-token",
            startup_options={"vendor_key": vendor_key},
            message_uplink_endpoint="ipc://msg",
        )

    assert audit_calls and audit_calls[0]["kwargs"]["vendor_key"] == vendor_key
    assert vendor_calls and vendor_calls[0]["kwargs"] == {
        "plugin_id": "demo",
        "vendor_key": vendor_key,
    }


@pytest.mark.plugin_unit
def test_install_system_audit_forwards_vendor_key_to_read_exempt_dirs(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from plugin.core import system_audit
    from plugin.sdk.shared.permissions.runtime import PluginPermissions

    config_path = tmp_path / "demo" / "plugin.toml"
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text("[plugin]\nid='demo'\n", encoding="utf-8")
    ext_vendor_dir = tmp_path / ".v" / ("b" * 32)
    ext_vendor_dir.mkdir(parents=True)

    seen_resolve: list[dict[str, object]] = []
    installed_auditors: list[object] = []

    monkeypatch.setattr(
        host_module,
        "resolve_child_plugin_external_vendor_dir",
        lambda cfg, *, plugin_id=None, vendor_key=None: (
            seen_resolve.append({"cfg": cfg, "plugin_id": plugin_id, "vendor_key": vendor_key})
            or ext_vendor_dir
        ),
    )
    monkeypatch.setattr(
        system_audit,
        "install",
        lambda auditor: installed_auditors.append(auditor) or auditor,
    )

    class _NoopSender:
        def put_nowait(self, _item: object) -> None:
            return None

    auditor = host_module._install_system_audit(
        "demo",
        config_path,
        tmp_path,
        PluginPermissions(_FakeLogger()),
        _NoopSender(),
        _FakeLogger(),
        vendor_key="b" * 32,
    )

    assert auditor is not None
    assert seen_resolve == [
        {"cfg": config_path, "plugin_id": "demo", "vendor_key": "b" * 32}
    ]
    assert installed_auditors == [auditor]


@pytest.mark.plugin_unit
def test_static_ui_dir_resolution_allows_plugin_data_dir_and_rejects_escapes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from plugin.core import communication as comm_mod
    from plugin.core.plugin_layout import resolve_plugin_layout
    from plugin.server.application.plugins import ui_query_service as ui_query_mod

    storage_root = tmp_path / "storage"
    monkeypatch.setenv("NEKO_STORAGE_SELECTED_ROOT", str(storage_root))

    plugin_dir = tmp_path / "plugins" / "xiyin_pavilion"
    plugin_dir.mkdir(parents=True)
    config_path = plugin_dir / "plugin.toml"
    config_path.write_text("[plugin]\nid='xiyin_pavilion'\n", encoding="utf-8")

    data_dir = resolve_plugin_layout("xiyin_pavilion", plugin_dir).data_dir
    dist_dir = data_dir / "ui" / "dist"
    dist_dir.mkdir(parents=True)
    (dist_dir / "index.html").write_text("<html>ok</html>", encoding="utf-8")

    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    (outside_dir / "index.html").write_text("<html>secret</html>", encoding="utf-8")

    # 1. Data-dir static UI directory is accepted by both communication and ui_query_service.
    resolved_comm = comm_mod._resolve_contained_static_dir(
        str(dist_dir), config_path, plugin_id="xiyin_pavilion"
    )
    assert resolved_comm == dist_dir.resolve()

    plugin_meta = {"id": "xiyin_pavilion", "config_path": str(config_path)}
    resolved_ui = ui_query_mod._resolve_static_dir(
        {"enabled": True, "directory": str(dist_dir)},
        plugin_meta,
    )
    assert resolved_ui == dist_dir.resolve()

    # 2. Traversal escaping data_dir / plugin_dir is rejected.
    escaped_from_data = data_dir / ".." / ".." / ".." / "outside"
    assert (
        comm_mod._resolve_contained_static_dir(
            str(escaped_from_data), config_path, plugin_id="xiyin_pavilion"
        )
        is None
    )
    assert (
        ui_query_mod._resolve_static_dir(
            {"enabled": True, "directory": str(escaped_from_data)},
            plugin_meta,
        )
        is None
    )

    # 3. Symlink/junction check rejects a linked directory inside data_dir.
    linked_dist = data_dir / "linked_dist"
    linked_dist.mkdir()
    monkeypatch.setattr(
        comm_mod,
        "is_symlink_or_junction",
        lambda p: Path(p) == linked_dist,
    )
    assert (
        comm_mod._resolve_contained_static_dir(
            str(linked_dist), config_path, plugin_id="xiyin_pavilion"
        )
        is None
    )
    monkeypatch.setattr(
        ui_query_mod,
        "is_symlink_or_junction",
        lambda p: Path(p) == linked_dist,
    )
    assert (
        ui_query_mod._resolve_static_dir(
            {"enabled": True, "directory": str(linked_dist)},
            plugin_meta,
        )
        is None
    )


@pytest.mark.plugin_unit
@pytest.mark.parametrize("phase", ["startup", "unfreeze"])
def test_plugin_process_runner_rejects_sync_startup_and_unfreeze_before_execution(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    phase: str,
) -> None:
    """Sync startup/unfreeze hooks must fail cleanly without running side effects."""
    side_effects: list[str] = []
    logged_exceptions: list[str] = []
    payloads: list[dict[str, object]] = []
    started_threads: list[str] = []
    config_path = tmp_path / "demo" / "plugin.toml"
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text("[plugin]\nid='demo'\ntype='adapter'\n", encoding="utf-8")

    class _RecordingLogger(_FakeLogger):
        def exception(self, msg: object, *args: object, **_kwargs: object) -> None:
            rendered = str(msg)
            if args:
                try:
                    rendered = rendered.format(*args)
                except Exception:
                    rendered = f"{rendered} {args!r}"
            logged_exceptions.append(rendered)

    class _FakeStatePersistence:
        async def has_saved_state(self) -> bool:
            return phase == "unfreeze"

        async def load(self, _instance: object) -> bool:
            return True

        async def clear(self) -> bool:
            return True

    startup_meta = EventMeta(event_type="lifecycle", id="startup")
    unfreeze_meta = EventMeta(event_type="lifecycle", id="unfreeze")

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

    setattr(_startup, host_module.EVENT_META_ATTR, startup_meta)
    setattr(_unfreeze, host_module.EVENT_META_ATTR, unfreeze_meta)

    class _Plugin:
        __freezable__ = ["counter"]

        def __init__(self, ctx) -> None:
            self.ctx = ctx
            self.counter = 0
            self._state_persistence = _FakeStatePersistence()

        def collect_entries(self, wrap_with_hooks: bool = True) -> dict[str, EventHandler]:
            del wrap_with_hooks
            return {
                "startup": EventHandler(meta=startup_meta, handler=_startup),
                "unfreeze": EventHandler(meta=unfreeze_meta, handler=_unfreeze),
            }

    class _Sender:
        def __init__(self, channel: str) -> None:
            self.channel = channel

        def put(self, payload: dict[str, object], *, timeout: float | None = None) -> None:
            del timeout
            payloads.append(payload)

        def put_nowait(self, payload: dict[str, object]) -> None:
            self.put(payload)

    class _ChildTransport:
        def __init__(
            self,
            downlink_endpoint: str,
            uplink_endpoint: str,
            uplink_token: str,
            *,
            message_uplink_endpoint: str,
        ) -> None:
            del downlink_endpoint, uplink_endpoint, uplink_token, message_uplink_endpoint

        def channel_sender(self, channel: str) -> _Sender:
            return _Sender(channel)

        async def recv_downlink(self, timeout_ms: int = 1000):
            del timeout_ms
            return (host_module.CH_CMD, {"type": "STOP"})

        def close(self) -> None:
            return

    class _RecordingThread:
        def __init__(self, target, args=(), kwargs=None, daemon: bool | None = None) -> None:
            del args, kwargs, daemon
            self.target = target

        def start(self) -> None:
            started_threads.append(getattr(self.target, "__name__", repr(self.target)))

    monkeypatch.setattr(host_module, "_setup_plugin_logger", lambda *args, **kwargs: _RecordingLogger())
    monkeypatch.setattr(host_module, "_prepare_child_plugin_import_roots", lambda *args, **kwargs: None)
    monkeypatch.setattr(host_module, "_prepare_child_current_plugin_import_root", lambda *args, **kwargs: None)
    monkeypatch.setattr(host_module, "_prepare_child_plugin_vendor_path", lambda *args, **kwargs: None)
    monkeypatch.setattr(host_module, "_import_plugin_module", lambda *args, **kwargs: SimpleNamespace(DemoPlugin=_Plugin))
    monkeypatch.setattr(host_module, "ChildTransport", _ChildTransport)
    _patch_host_thread(monkeypatch, _RecordingThread)

    host_module._plugin_process_runner(
        plugin_id="demo",
        entry_point="tests.fake:DemoPlugin",
        config_path=config_path,
        downlink_endpoint="ipc://down",
        uplink_endpoint="ipc://up",
        uplink_token="test-uplink-token",
        message_uplink_endpoint="ipc://msg",
        startup_options={"startup_failure": "fail"},
    )

    startup_payload = next(
        payload for payload in payloads if payload.get("req_id") == host_module.STARTUP_RESULT_REQ_ID
    )
    if phase == "startup":
        assert side_effects == []
        assert startup_payload["success"] is False
        assert "Lifecycle handler 'startup' must be 'async def'" in str(startup_payload["error"])
        assert started_threads == []
    else:
        assert side_effects == ["startup"]
        assert startup_payload["success"] is True
        assert any(
            "Error in lifecycle.unfreeze" in msg
            and "Lifecycle handler 'unfreeze' must be 'async def'" in msg
            for msg in logged_exceptions
        )
