from __future__ import annotations

from typing import Any

import pytest

from plugin.server.domain.errors import ServerDomainError
from plugin.server.messaging.handlers import events as events_module
from plugin.server.messaging.handlers import export as export_module
from plugin.server.messaging.handlers import lifecycle as lifecycle_module
from plugin.server.messaging.handlers import memory as memory_module
from plugin.server.messaging.handlers import plugin_query as plugin_query_module
from plugin.server.messaging.handlers import plugin_to_plugin as p2p_module
from plugin.server.messaging.handlers import registry as registry_module
from plugin.server.messaging.handlers import run_update as run_update_module
from plugin.server.messaging.handlers import system_config as system_config_module
from plugin.server.messaging.handlers import user_context as user_context_module
from tests.plugin_handler_rpc import invoke_handler as _invoke


class _Recorder:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, Any, Any, float]] = []

    def __call__(
        self,
        to_plugin: str,
        request_id: str,
        result: Any,
        error: Any,
        timeout: float = 10.0,
    ) -> None:
        self.calls.append((to_plugin, request_id, result, error, timeout))


@pytest.mark.plugin_unit
@pytest.mark.asyncio
async def test_export_and_run_update_handlers(monkeypatch: pytest.MonkeyPatch) -> None:
    send = _Recorder()

    monkeypatch.setattr(export_module.run_ipc_service, "push_export", lambda **kwargs: {"ok": True})
    await _invoke(export_module.handle_export_push, {'from_plugin': 'p', 'request_id': '1', 'timeout': 3}, send)
    assert send.calls[-1][2] == {"ok": True}

    def _raise_domain(**kwargs):
        raise ServerDomainError(code="E", message="bad", status_code=400, details={"x": 1})

    monkeypatch.setattr(export_module.run_ipc_service, "push_export", _raise_domain)
    await _invoke(export_module.handle_export_push, {'from_plugin': 'p', 'request_id': '2'}, send)
    assert isinstance(send.calls[-1][3], dict)

    monkeypatch.setattr(run_update_module.run_ipc_service, "update_run", lambda **kwargs: {"updated": True})
    await _invoke(run_update_module.handle_run_update, {'from_plugin': 'p', 'request_id': '3'}, send)
    assert send.calls[-1][2] == {"updated": True}


@pytest.mark.plugin_unit
@pytest.mark.asyncio
async def test_system_config_and_memory_handlers(monkeypatch: pytest.MonkeyPatch) -> None:
    send = _Recorder()

    async def _get_config() -> dict[str, object]:
        return {"config": {"A": 1}}

    monkeypatch.setattr(system_config_module.admin_query_service, "get_system_config", _get_config)
    await _invoke(system_config_module.handle_plugin_system_config_get, {'from_plugin': 'p', 'request_id': '1'}, send)
    assert send.calls[-1][2] == {"config": {"A": 1}}

    async def _fail_config() -> dict[str, object]:
        raise ServerDomainError(code="E", message="config failed", status_code=500, details={})

    monkeypatch.setattr(system_config_module.admin_query_service, "get_system_config", _fail_config)
    await _invoke(system_config_module.handle_plugin_system_config_get, {'from_plugin': 'p', 'request_id': '2'}, send)
    assert send.calls[-1][3]["message"] == "config failed"

    async def _query_memory(**kwargs) -> dict[str, object]:
        return {"result": "ok"}

    monkeypatch.setattr(memory_module.memory_query_service, "query_memory", _query_memory)
    await _invoke(memory_module.handle_memory_query, {'from_plugin': 'p', 'request_id': '3'}, send)
    assert send.calls[-1][2] == {"result": "ok"}

    async def _fail_memory(**kwargs) -> dict[str, object]:
        raise KeyError("boom")

    monkeypatch.setattr(memory_module.memory_query_service, "query_memory", _fail_memory)
    await _invoke(memory_module.handle_memory_query, {'from_plugin': 'p', 'request_id': '4'}, send)
    assert send.calls[-1][3]["message"] == "Internal plugin request error"


@pytest.mark.plugin_unit
@pytest.mark.asyncio
async def test_user_context_and_plugin_query_handlers(monkeypatch: pytest.MonkeyPatch) -> None:
    send = _Recorder()

    async def _get_context(**kwargs) -> dict[str, object]:
        return {"history": []}

    monkeypatch.setattr(user_context_module.user_context_query_service, "get_user_context", _get_context)
    await _invoke(user_context_module.handle_user_context_get, {'from_plugin': 'p', 'request_id': '1', 'bucket_id': 'b1', 'limit': 5}, send)
    assert send.calls[-1][2] == {"history": []}

    await _invoke(user_context_module.handle_user_context_get, {'from_plugin': 'p', 'request_id': '2'}, send)
    assert send.calls[-1][3]["code"] == "INVALID_ARGUMENT"
    assert send.calls[-1][3]["message"] == "Invalid bucket_id"

    async def _query_plugins(**kwargs) -> list[dict[str, object]]:
        return [{"plugin_id": "a"}]

    monkeypatch.setattr(plugin_query_module.plugin_router_query_service, "query_plugins", _query_plugins)
    await _invoke(plugin_query_module.handle_plugin_query, {'from_plugin': 'p', 'request_id': '3', 'filters': {'k': 1}}, send)
    assert send.calls[-1][2] == {"plugins": [{"plugin_id": "a"}]}


@pytest.mark.plugin_unit
@pytest.mark.asyncio
async def test_plugin_to_plugin_and_bus_get_handlers(monkeypatch: pytest.MonkeyPatch) -> None:
    send = _Recorder()

    async def _trigger_custom_event(**kwargs) -> dict[str, object]:
        return {"ok": True}

    monkeypatch.setattr(p2p_module.plugin_dispatch_service, "trigger_custom_event", _trigger_custom_event)
    await _invoke(p2p_module.handle_plugin_to_plugin, {'from_plugin': 'p', 'request_id': '1', 'to_plugin': 'q', 'event_type': 'custom', 'event_id': 'run', 'args': {'x': 1}}, send)
    assert send.calls[-1][2] == {"ok": True}

    await _invoke(p2p_module.handle_plugin_to_plugin, {'from_plugin': 'p', 'request_id': '2', 'event_type': 'custom', 'event_id': 'run'}, send)
    assert send.calls[-1][3]["message"] == "to_plugin is required"

    async def _events(**kwargs) -> list[dict[str, object]]:
        return [{"id": "e1"}]

    async def _lifecycle(**kwargs) -> list[dict[str, object]]:
        return [{"id": "l1"}]

    monkeypatch.setattr(events_module.bus_query_service, "get_events", _events)
    monkeypatch.setattr(lifecycle_module.bus_query_service, "get_lifecycle", _lifecycle)

    await _invoke(events_module.handle_event_get, {'from_plugin': 'p', 'request_id': '3', 'strict': 'false', 'plugin_id': '*'}, send)
    assert send.calls[-1][2] == {"plugin_id": "*", "events": [{"id": "e1"}]}

    await _invoke(lifecycle_module.handle_lifecycle_get, {'from_plugin': 'p', 'request_id': '4', 'plugin_id': '*', 'filter': {'x': 1}}, send)
    assert send.calls[-1][2] == {"plugin_id": "*", "events": [{"id": "l1"}]}


@pytest.mark.plugin_unit
def test_registry_build_request_handlers_and_messages_module() -> None:
    handlers = registry_module.build_request_handlers()
    required = {
        "PLUGIN_TO_PLUGIN",
        "PLUGIN_QUERY",
        "PLUGIN_CONFIG_GET",
        "PLUGIN_CONFIG_PROFILE_UPSERT",
        "PLUGIN_CONFIG_PROFILE_DELETE",
        "PLUGIN_CONFIG_PROFILE_ACTIVATE",
        "PLUGIN_CONFIG_REPLACE",
        "PLUGIN_SYSTEM_CONFIG_GET",
        "MEMORY_QUERY",
        "USER_CONTEXT_GET",
        "EXPORT_PUSH",
        "RUN_UPDATE",
        "EVENT_GET",
        "LIFECYCLE_GET",
        "BUS_SUBSCRIBE",
        "BUS_UNSUBSCRIBE",
    }
    assert required.issubset(set(handlers.keys()))

    import plugin.server.messaging.handlers.messages as messages_module

    assert messages_module is not None


@pytest.mark.plugin_unit
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "raw_args",
    [
        {"amap_key": "secret"},
        {"amap_key": "secret", "_ctx": {"channel": "ui", "host_reply": {"token": "x"}, "run_id": "r1"}},
        {"amap_key": "secret", "_ctx": None},
        {"amap_key": "secret", "_ctx": "ui"},
    ],
)
async def test_plugin_to_plugin_tags_channel_and_blocks_lifekit_secret_keys(
    monkeypatch: pytest.MonkeyPatch,
    raw_args: dict[str, object],
) -> None:
    from pathlib import Path
    from plugin.plugins.lifekit import LifeKitPlugin
    from plugin.plugins.lifekit._i18n import I18n
    from plugin.plugins.lifekit._write_confirmation import WriteConfirmationGate
    from plugin.sdk.plugin import Err

    captured_calls: list[dict[str, object]] = []
    caller_args_snapshot = dict(raw_args)

    async def _trigger_custom_event(**kwargs) -> dict[str, object]:
        captured_calls.append(kwargs)
        plugin = object.__new__(LifeKitPlugin)
        plugin._i18n = I18n(Path(LifeKitPlugin.__module__.replace(".", "/")).parent / "locales")
        plugin._write_confirmations = WriteConfirmationGate()
        plugin._resolve_locale = lambda: None
        res = await plugin.update_config_entry(**kwargs["args"])
        assert isinstance(res, Err)
        return {"ok": False, "error": str(res.error)}

    monkeypatch.setattr(p2p_module.plugin_dispatch_service, "trigger_custom_event", _trigger_custom_event)
    send = _Recorder()
    await _invoke(
        p2p_module.handle_plugin_to_plugin,
        {
            "from_plugin": "peer_plugin",
            "request_id": "req-p2p",
            "to_plugin": "lifekit",
            "event_type": "plugin_entry",
            "event_id": "update_config",
            "args": raw_args,
        },
        send,
    )

    assert raw_args == caller_args_snapshot
    assert len(captured_calls) == 1
    dispatched_ctx = captured_calls[0]["args"]["_ctx"]
    assert dispatched_ctx["channel"] == "plugin_to_plugin"
    assert "host_reply" not in dispatched_ctx
    assert send.calls[-1][2]["ok"] is False


@pytest.mark.plugin_unit
@pytest.mark.parametrize("internal_type", ["lifecycle", "timer", "message"])
@pytest.mark.asyncio
async def test_plugin_to_plugin_rejects_internal_event_types(
    monkeypatch: pytest.MonkeyPatch,
    internal_type: str,
) -> None:
    send = _Recorder()
    called = False

    async def _should_not_call(**kwargs) -> dict[str, object]:
        nonlocal called
        called = True
        return {"ok": True}

    monkeypatch.setattr(p2p_module.plugin_dispatch_service, "trigger_custom_event", _should_not_call)
    await _invoke(
        p2p_module.handle_plugin_to_plugin,
        {
            "from_plugin": "p",
            "request_id": "1",
            "to_plugin": "q",
            "event_type": internal_type,
            "event_id": "startup",
        },
        send,
    )
    assert called is False
    assert send.calls[-1][2] is None
    assert send.calls[-1][3]["code"] == "INVALID_ARGUMENT"
