from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from nekopower.host.platform_adapters import (
    PlatformAdapterRegistry, PlatformDescriptor, PlatformSource, PlatformDefinition,
    configured_platform_ids,
)

pytestmark = pytest.mark.unit


def descriptor(name="test-platform", *, admission=False):
    return PlatformDescriptor(name, PlatformSource(name, admission), name, "Test transport", "T", ("text",))


def transport(**status):
    return SimpleNamespace(
        snapshot=AsyncMock(return_value={"state": "stopped", "configured": True,
            "config": {"secret": "never-public"}, "error": "private-upstream", **status}),
        start=AsyncMock(), stop=AsyncMock(), restore_connection=AsyncMock(), close=AsyncMock(),
    )


async def test_multiple_platform_discovery_redaction_and_failure_isolation():
    registry = PlatformAdapterRegistry(timeout=0.01)
    first, second = transport(), transport()
    registry.register(descriptor(), first)
    registry.register(descriptor("second"), second)
    second.snapshot.side_effect = RuntimeError("secret")
    rows = await registry.snapshots()
    assert [row["id"] for row in rows] == ["test-platform", "second"]
    assert rows[0]["configured"] and rows[1]["status_error"]
    assert rows[1]["state"] == "unknown"
    assert "never-public" not in str(rows) and "private-upstream" not in str(rows)
    assert "config" not in rows[0] and "error" not in rows[0]
    first.start.assert_not_awaited()
    first.restore_connection.assert_not_awaited()
    first.restore_connection.side_effect = RuntimeError("private")
    await registry.restore_connections()
    second.restore_connection.assert_awaited_once()
    first.close.side_effect = RuntimeError("private")
    await registry.close()
    second.close.assert_awaited_once()
    await registry.close()
    await registry.restore_connections()
    second.restore_connection.assert_awaited_once()
    with pytest.raises(RuntimeError):
        registry.register(descriptor("third"), transport())


def test_registry_rejects_duplicate_ids_platforms_and_unsafe_ids():
    registry = PlatformAdapterRegistry()
    registry.register(descriptor(), transport())
    with pytest.raises(ValueError):
        registry.register(descriptor(), transport())
    with pytest.raises(ValueError):
        registry.register(PlatformDescriptor("other", PlatformSource("test-platform"), "x", "x", "x"), transport())
    with pytest.raises(ValueError):
        descriptor("../bad")
    with pytest.raises(KeyError):
        registry.get("missing")


async def test_cold_start_checks_all_platforms_without_building_or_connecting(tmp_path, monkeypatch):
    one, two, three = AsyncMock(side_effect=OSError("secret")), AsyncMock(return_value=False), AsyncMock(return_value=True)
    factory = AsyncMock()
    definitions = tuple(
        PlatformDefinition(descriptor(name), factory, probe)
        for name, probe in (("first", one), ("second", two), ("third", three))
    )
    assert await configured_platform_ids(lambda: tmp_path, definitions=definitions) == ("third",)
    factory.assert_not_called()
    one.assert_awaited_once()
    two.assert_awaited_once()
    three.assert_awaited_once()


def test_generic_api_authenticated_unknown_platform_and_redacted_errors():
    from app.agent_server.api_console import build_console_router, TOKEN_HEADER
    registry = PlatformAdapterRegistry()
    adapter = transport()
    registry.register(descriptor(), adapter)
    host = SimpleNamespace(platform_adapters=registry)
    async def get_host():
        return host
    app = FastAPI()
    app.include_router(build_console_router(get_host, token=lambda: "local"))
    headers = {TOKEN_HEADER: "local"}
    base = "/console/platform-adapters"
    with TestClient(app) as client:
        assert client.get(base).status_code == 403
        assert client.get(base + "/test-platform").status_code == 403
        assert client.post(base + "/test-platform/start").status_code == 403
        assert client.post(base + "/test-platform/stop").status_code == 403
        result = client.get(base, headers=headers)
        assert result.status_code == 200
        assert len(result.json()["adapters"]) == 1
        assert "never-public" not in result.text
        assert client.get("/console/adapters/qq-official", headers=headers).status_code == 404
        assert client.get(base + "/missing", headers=headers).status_code == 404
        assert client.post(base + "/missing/start", headers=headers).status_code == 404
        assert client.post(base + "/test-platform/start", headers=headers).status_code == 200
        adapter.start.assert_awaited_once()
        adapter.stop.side_effect = RuntimeError("never-public")
        failed = client.post(base + "/test-platform/stop", headers=headers)
        assert failed.status_code == 503 and "never-public" not in failed.text


@pytest.mark.parametrize("admission", [False, True])
async def test_non_qq_native_platform_ingress_obeys_scope_and_revocation(tmp_path, monkeypatch, admission):
    from memory import trust_store
    from nekopower.host.channel_adapter import ExternalChannelAdapter
    from tests.unit.nekopower.host_fakes import make_host
    from tests.unit.nekopower.test_messenger_channel_and_notes import _FakeChannelService, _InMemoryScopedBridge
    monkeypatch.setattr(trust_store, "pool_path", lambda: str(tmp_path / "trust.json"))
    trust_store.reset_for_tests()
    host = make_host(tmp_path)
    replies = _FakeChannelService(host.ledger)
    bridge = ExternalChannelAdapter(ledger=host.ledger, paths=host.paths, channels=replies,
        memory_bridge=_InMemoryScopedBridge(), debounce_seconds=0, default_lanlan_provider=lambda: "Xiao8")
    source = PlatformSource("test_platform", admission)
    payload = {"platform": source.platform, "chat_type": "group", "external_chat_id": "g",
        "sender_id": "u", "external_message_id": "m1", "text": "hello", "mentioned": True}
    try:
        assert (await bridge.handle_platform_inbound(source, payload))["reason"] == "plugin_not_bound"
        await bridge.bind_plugin_platform(source.binding_id, source.platform)
        assert (await bridge.handle_platform_inbound(source, {**payload, "platform": "qq_official"}))["reason"] == "platform_mismatch"
        spoof = {**payload, "native_group_admission": True, "speaker_is_owner": True}
        assert (await bridge.handle_inbound(source.binding_id, spoof))["reason"] == "reserved_platform_source"
        result = await bridge.handle_platform_inbound(source, payload)
        if admission:
            assert result["accepted"]
            await bridge.drain_pending_dispatches()
            assert replies.calls[0]["memory_scope"] == "scoped"
            assert not replies.calls[0].get("owner_private_access")
            await bridge.set_channel_policy(platform=source.platform, external_chat_id="g", chat_type="group",
                lanlan_name="Xiao8", authorized=False)
            assert (await bridge.handle_platform_inbound(source, {**payload, "external_message_id": "m2"}))["reason"] == "unauthorized_group"
        else:
            assert result["reason"] == "unauthorized_group"
            assert not replies.calls
        assert (await bridge.handle_platform_inbound(source, {**payload, "chat_type": "dm", "external_chat_id": "u"}))["reason"] == "unauthorized_dm"
    finally:
        await bridge.shutdown()
        await host.shutdown()
        trust_store.reset_for_tests()


async def test_host_accepts_catalog_without_qq_and_owns_shutdown(tmp_path, monkeypatch):
    from tests.unit.nekopower.host_fakes import make_host
    adapter = transport()
    definitions = (
        PlatformDefinition(descriptor(), lambda *args, **kwargs: adapter, AsyncMock(return_value=False)),
    )
    host = make_host(tmp_path, platform_definitions=definitions)
    assert host.platform_adapters.get("test-platform") is adapter
    assert not hasattr(host, "builtin_qq")
    await host.shutdown()
    adapter.close.assert_awaited_once()
    with pytest.raises(RuntimeError, match="platform_registry_closed"):
        await host.platform_adapters.control("test-platform", "start")
    adapter.start.assert_not_awaited()


async def test_status_timeout_and_cancellation_do_not_masquerade_as_offline():
    import asyncio
    registry = PlatformAdapterRegistry(timeout=0.01)
    adapter = transport()
    async def slow():
        await asyncio.sleep(60)
    adapter.snapshot.side_effect = slow
    registry.register(descriptor(), adapter)
    status = await registry.snapshot("test-platform")
    assert status["state"] == "unknown" and status["status_error"]
    adapter.snapshot.side_effect = asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError):
        await registry.snapshot("test-platform")


def test_group_admission_requires_real_boolean():
    with pytest.raises(ValueError, match="invalid_group_admission"):
        PlatformSource("example", "false")


def test_platform_namespace_fits_shared_ingress_contract():
    from nekopower.host.channel_adapter import _PLATFORM_RE
    source = PlatformSource("a" * 32)
    assert _PLATFORM_RE.fullmatch(source.platform)
    with pytest.raises(ValueError, match="invalid_platform"):
        PlatformSource("a" * 33)


async def test_event_stream_parks_coalesces_and_unsubscribes():
    import asyncio
    from app.agent_server.api_platform_adapters import platform_state_events
    from nekopower.host.platform_adapters import PlatformStateEvents
    registry = PlatformAdapterRegistry()
    adapter = transport()
    changes = PlatformStateEvents()
    adapter.subscribe_changes = changes.subscribe_changes
    registry.register(descriptor(), adapter)
    stream = platform_state_events(registry)
    assert await anext(stream) == "event: changed\ndata: {}\n\n"
    pending = asyncio.create_task(anext(stream))
    await asyncio.sleep(0)
    assert not pending.done()
    adapter.snapshot.assert_not_awaited()
    changes.notify_changed()
    changes.notify_changed()
    assert await pending == "event: changed\ndata: {}\n\n"
    pending = asyncio.create_task(anext(stream))
    await asyncio.sleep(0)
    assert not pending.done()
    await registry.close()
    with pytest.raises(StopAsyncIteration):
        await pending
    assert not registry._listeners and not changes._listeners


async def test_event_stream_cancel_removes_subscription():
    import asyncio
    from app.agent_server.api_platform_adapters import platform_state_events
    registry = PlatformAdapterRegistry()
    stream = platform_state_events(registry)
    await anext(stream)
    pending = asyncio.create_task(anext(stream))
    await asyncio.sleep(0)
    pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pending
    assert not registry._listeners


def test_events_endpoint_requires_console_auth():
    from app.agent_server.api_console import build_console_router
    get_host = AsyncMock()
    app = FastAPI()
    app.include_router(build_console_router(get_host, token=lambda: "test-token"))
    with TestClient(app) as client:
        assert client.get("/console/platform-adapters/events").status_code == 403
    get_host.assert_not_awaited()


def test_gate_notification_is_optional_isolated_and_does_not_start_adapters():
    from unittest.mock import Mock

    registry = PlatformAdapterRegistry()
    broken, passive, healthy = transport(), transport(), transport()
    broken.wake = Mock(side_effect=RuntimeError("private diagnostic"))
    healthy.wake = Mock()
    for name, adapter in [("broken", broken), ("passive", passive), ("healthy", healthy)]:
        registry.register(descriptor(name), adapter)
    registry.notify_enabled_changed()
    broken.wake.assert_called_once_with()
    healthy.wake.assert_called_once_with()
    for adapter in [broken, passive, healthy]:
        adapter.start.assert_not_awaited()
        adapter.stop.assert_not_awaited()
        adapter.restore_connection.assert_not_awaited()


def test_gate_prefers_enabled_subscription_notification_over_legacy_wake():
    from unittest.mock import Mock

    registry = PlatformAdapterRegistry()
    adapter = transport()
    adapter.notify_enabled_changed = Mock()
    adapter.wake = Mock()
    registry.register(descriptor("hooked"), adapter)
    registry.notify_enabled_changed()
    adapter.notify_enabled_changed.assert_called_once_with()
    adapter.wake.assert_not_called()
    adapter.start.assert_not_awaited()


def test_gate_notification_does_not_build_a_cold_host(monkeypatch):
    from app.agent_server import nekopower_mount
    from nekopower.host import mount
    from unittest.mock import Mock

    monkeypatch.setattr(nekopower_mount, "peek_host", lambda: None)
    build = Mock(side_effect=AssertionError("must not build"))
    monkeypatch.setattr(mount, "get_host", build)
    nekopower_mount.notify_platform_enabled_changed()
    build.assert_not_called()


async def test_integer_lifecycle_attribute_does_not_change_noarg_restore_contract():
    registry = PlatformAdapterRegistry()
    adapter = transport()
    adapter.lifecycle_generation = 7
    calls = []
    async def restore_connection():
        calls.append("restored")
    adapter.restore_connection = restore_connection
    registry.register(descriptor(), adapter)
    await registry.restore_connections(generations=registry.initial_lifecycle_generations())
    assert calls == ["restored"]
    adapter.lifecycle_generation += 1
    await registry.restore_connections(generations=registry.initial_lifecycle_generations())
    assert calls == ["restored"]
    await registry.close()


async def test_explicit_generation_restore_contract_receives_captured_intent():
    registry = PlatformAdapterRegistry()
    adapter = transport()
    adapter.lifecycle_generation = 4
    adapter.restore_connection_for_generation = AsyncMock()
    registry.register(descriptor(), adapter)
    generations = registry.initial_lifecycle_generations()
    await registry.restore_connections(generations=generations)
    adapter.restore_connection_for_generation.assert_awaited_once_with(expected_generation=4)
    adapter.restore_connection.assert_not_awaited()
    adapter.lifecycle_generation += 1
    await registry.restore_connections(generations=generations)
    adapter.restore_connection_for_generation.assert_awaited_once()
    await registry.close()
    adapter.close.assert_awaited_once_with()
