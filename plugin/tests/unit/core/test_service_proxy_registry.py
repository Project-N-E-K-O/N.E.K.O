from __future__ import annotations

import asyncio

import pytest

from plugin.core.service_proxy_registry import (
    MAX_STREAMS_PER_PLUGIN,
    PluginServiceRegistry,
)

pytestmark = pytest.mark.plugin_unit


@pytest.mark.asyncio
async def test_registry_issue_bind_resolve_and_stale_token() -> None:
    reg = PluginServiceRegistry()
    alive = True

    tok1 = reg.issue("demo", lambda: alive, websocket_enabled=True)
    assert tok1
    assert reg.resolve("demo") is None  # no port bound yet

    # Invalid ports and mismatched tokens are rejected.
    assert reg.bind_port("demo", tok1, 0) is False
    assert reg.bind_port("demo", tok1, True) is False  # type: ignore[arg-type]
    assert reg.bind_port("demo", "wrong-token", 9001) is False
    assert reg.bind_port("demo", tok1, 9001) is True

    grant = reg.resolve("demo")
    assert grant is not None
    assert grant.port == 9001
    assert grant.websocket_enabled is True
    assert reg.active_plugin_ids() == ("demo",)

    # Issuing a new token replaces and invalidates the older token.
    tok2 = reg.issue("demo", lambda: alive, websocket_enabled=False)
    assert tok2 != tok1
    assert reg.bind_port("demo", tok1, 9002) is False
    assert reg.bind_port("demo", tok2, 9003) is True
    assert reg.resolve("demo").port == 9003

    # Reserved host ports (main/plugin server ports) are rejected.
    from config import MAIN_SERVER_PORT, USER_PLUGIN_SERVER_PORT

    assert reg.bind_port("demo", tok2, MAIN_SERVER_PORT) is False
    assert reg.bind_port("demo", tok2, USER_PLUGIN_SERVER_PORT) is False
    assert reg.resolve("demo").port == 9003

    # unbind_port clears the bound port while keeping the instance token alive.
    assert reg.unbind_port("demo", tok2) is True
    assert reg.resolve("demo") is None
    assert reg.bind_port("demo", tok2, 9004) is True
    assert reg.resolve("demo").port == 9004

    # Dead process auto-revokes on resolve.
    alive = False
    assert reg.resolve("demo") is None
    assert reg.active_plugin_ids() == ()
    await reg.close_all()


@pytest.mark.asyncio
async def test_registry_stream_slot_cap_and_cancellation() -> None:
    reg = PluginServiceRegistry()
    tok = reg.issue("stream_demo", lambda: True)
    reg.bind_port("stream_demo", tok, 9123)
    grant = reg.resolve("stream_demo")
    assert grant is not None

    tasks: list[asyncio.Task] = []
    try:
        for idx in range(MAX_STREAMS_PER_PLUGIN):
            task = asyncio.create_task(asyncio.sleep(60), name=f"stream-{idx}")
            tasks.append(task)
            assert reg.acquire_stream_slot(grant, task) is True

        overflow = asyncio.create_task(asyncio.sleep(60), name="overflow")
        tasks.append(overflow)
        assert reg.acquire_stream_slot(grant, overflow) is False
        assert reg.acquire_stream_slot_status(grant, overflow) == "limit"

        # Releasing one slot frees capacity.
        reg.release_stream_slot(grant, tasks[0])
        assert reg.acquire_stream_slot(grant, overflow) is True

        # cancel_active_streams cancels tasks without revoking the grant.
        reg.cancel_active_streams("stream_demo")
        await asyncio.gather(overflow, return_exceptions=True)
        assert overflow.cancelled()
        assert reg.resolve("stream_demo") is grant

        # Unbound or revoked grants report 'inactive' rather than 'limit'.
        probe = asyncio.create_task(asyncio.sleep(60), name="probe")
        tasks.append(probe)
        reg.unbind_port("stream_demo", tok)
        assert reg.acquire_stream_slot_status(grant, probe) == "inactive"
        reg.bind_port("stream_demo", tok, 9123)

        # Acquire client then revoke tears down the pool.
        client = reg.get_http_client(grant)
        assert not client.is_closed
        reg.revoke(tok)
        for _ in range(10):
            if client.is_closed:
                break
            await asyncio.sleep(0.01)
        assert client.is_closed
        assert reg.resolve("stream_demo") is None

        # Getting a client on a revoked grant rejects cleanly instead of reviving a leaked pool.
        with pytest.raises(RuntimeError):
            reg.get_http_client(grant)

        # Unbinding port while is_alive is checked still returns None from resolve().
        tok_race = reg.issue("race_unbind", lambda: reg.unbind_port("race_unbind", tok_race) or True)
        assert reg.bind_port("race_unbind", tok_race, 9124) is True
        assert reg.resolve("race_unbind") is None

        # Fork reset clears lock/grants/tokens cleanly.
        reg.issue("after_fork", lambda: True)
        reg._reset_after_fork()
        assert reg.active_plugin_ids() == ()

        # _CLOSING_TASKS from revoke() are awaited before close_all() returns.
        tok_close = reg.issue("close_wait", lambda: True)
        reg.bind_port("close_wait", tok_close, 9125)
        g_close = reg.resolve("close_wait")
        assert g_close is not None
        client_close = reg.get_http_client(g_close)
        reg.revoke(tok_close)
        await reg.close_all()
        assert client_close.is_closed
    finally:
        for t in tasks:
            if not t.done():
                t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await reg.close_all()


@pytest.mark.asyncio
async def test_communication_service_port_update_requires_valid_token() -> None:
    from types import SimpleNamespace
    from plugin.core.communication import PluginCommunicationResourceManager
    from plugin.core.service_proxy_registry import plugin_service_registry

    tok = plugin_service_registry.issue("comm_svc", lambda: True)
    try:
        sent_msgs: list[dict] = []

        class _MockTransport:
            async def send_command(self, msg: dict) -> None:
                sent_msgs.append(msg)

        mgr = PluginCommunicationResourceManager(plugin_id="comm_svc", transport=_MockTransport())
        await mgr._push_permissions_local({"revision": 3, "states": {}, "checks_disabled": True})
        assert sent_msgs[-1]["checks_disabled"] is True

        await mgr._handle_service_port_update({"type": "SERVICE_PORT_UPDATE", "port": 19101})
        assert plugin_service_registry.resolve("comm_svc") is None

        await mgr._handle_service_port_update({"type": "SERVICE_PORT_UPDATE", "port": 19101, "token": "wrong"})
        assert plugin_service_registry.resolve("comm_svc") is None
        assert mgr.has_service_port_update(tok) is False

        await mgr._handle_service_port_update({"type": "SERVICE_PORT_UPDATE", "port": 19101, "token": tok})
        assert mgr.has_service_port_update(tok) is True
        grant = plugin_service_registry.resolve("comm_svc")
        assert grant is not None and grant.port == 19101

        # Rejected bind_port onto a reserved host port clears the previously bound port.
        from config import MAIN_SERVER_PORT

        await mgr._handle_service_port_update({"type": "SERVICE_PORT_UPDATE", "port": MAIN_SERVER_PORT, "token": tok})
        assert plugin_service_registry.resolve("comm_svc") is None

        await mgr._handle_service_port_update({"type": "SERVICE_PORT_UPDATE", "port": 19102, "token": tok})
        assert plugin_service_registry.resolve("comm_svc") is not None
        await mgr._handle_service_port_update({"type": "SERVICE_PORT_UPDATE", "port": None, "token": tok})
        assert plugin_service_registry.resolve("comm_svc") is None
    finally:
        plugin_service_registry.revoke(tok)


def test_plugin_process_runner_import_crash_does_not_raise_unbound_local_and_registry_preserves_service(
    tmp_path,
) -> None:
    from plugin.core.host import _plugin_process_runner
    from plugin.core.registry import _build_plugin_meta, _extract_plugin_service_config
    import plugin.server.application.plugins.registry_service as reg_svc

    plugin_dir = tmp_path / "crash_svc"
    plugin_dir.mkdir()
    toml_path = plugin_dir / "plugin.toml"
    toml_path.write_text(
        '[plugin]\nid = "crash_svc"\nversion = "0.1.0"\n'
        '[plugin.service]\nenabled = true\nwebsocket = true\n',
        encoding="utf-8",
    )

    # Trigger an immediate crash inside _plugin_process_runner before ctx is assigned
    # (e.g. non-existent plugin entry point or transport setup failure) and assert no UnboundLocalError.
    with pytest.raises(Exception) as exc_info:
        _plugin_process_runner(
            plugin_id="crash_svc",
            entry_point="nonexistent_module_for_crash_test:CrashPlugin",
            config_path=toml_path,
            downlink_endpoint="inproc://test-downlink",
            uplink_endpoint="inproc://test-uplink",
            uplink_token="tok-crash",
            message_uplink_endpoint="inproc://test-msg-uplink",
        )
    assert not isinstance(exc_info.value, UnboundLocalError)

    # _build_plugin_meta + registry_service _MANAGED_META_KEYS preserve service metadata cleanly.
    assert "service" in reg_svc._MANAGED_META_KEYS
    conf = {
        "plugin": {
            "id": "crash_svc",
            "version": "0.1.0",
            "entry": "plugin:CrashPlugin",
            "service": {"enabled": True, "websocket": True},
        }
    }
    meta = _build_plugin_meta(
        "crash_svc",
        conf["plugin"],
        service_config=_extract_plugin_service_config(conf, conf["plugin"]),
    )
    assert getattr(meta, "service", None) == {"enabled": True, "websocket": True}


@pytest.mark.asyncio
async def test_close_all_awaits_cross_loop_closing_tasks() -> None:
    import asyncio
    import threading
    from plugin.core.service_proxy_registry import PluginServiceRegistry

    reg = PluginServiceRegistry()
    tok = reg.issue("cross_loop_svc", lambda: True)
    other_loop_ready = threading.Event()
    other_loop_holder: list[asyncio.AbstractEventLoop] = []

    def _run_loop() -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        other_loop_holder.append(loop)
        other_loop_ready.set()
        loop.run_forever()
        loop.close()

    thread = threading.Thread(target=_run_loop, daemon=True)
    thread.start()
    assert other_loop_ready.wait(timeout=3.0)
    other_loop = other_loop_holder[0]
    try:
        grant = reg._grants[tok]

        async def _create_on_other_loop():
            return reg.get_http_client(grant)

        client = asyncio.run_coroutine_threadsafe(_create_on_other_loop(), other_loop).result(timeout=3.0)
        assert not client.is_closed
        # Revoke schedules closure onto other_loop and puts task in _CLOSING_TASKS.
        reg.revoke(tok)
        await reg.close_all()
        assert client.is_closed
    finally:
        other_loop.call_soon_threadsafe(other_loop.stop)
        thread.join(timeout=3.0)
