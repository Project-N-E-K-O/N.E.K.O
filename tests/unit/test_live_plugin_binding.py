"""The confirmed callback must never fall back to ordinary name-only dispatch."""

from collections import defaultdict
from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastapi import FastAPI
import pytest

from main_logic import live_plugin
from main_logic.tool_calling import ToolCall
from main_routers import tool_router
from plugin.core.state import state
from plugin.server.messaging import llm_tool_registry as registry
from plugin.server.routes import llm_tools
from tests.unit.test_tool_observability import _asgi_client, _Session
from utils import tool_registration_credential


@pytest.mark.asyncio
@pytest.mark.parametrize("case", [
    "ok", "host_restart", "registration", "plugin_restart", "old_service", "normal_replay",
    "wrong_card", "legacy_registration",
])
async def test_live_confirmed_dispatch_checks_both_ends(monkeypatch, case):
    main, service = FastAPI(), FastAPI()
    main.include_router(tool_router.router)
    if case == "old_service":
        # This service understands only the original name-based callback.
        service.post("/api/llm-tools/callback/{plugin_id}/{tool_name}")(llm_tools.llm_tool_callback)
    else:
        service.include_router(llm_tools.router)
    manager = _Session()
    manager.session = SimpleNamespace(_is_openai_live=True, supports_live_plugin_proposals=True)
    monkeypatch.setattr(tool_router, "get_session_manager", lambda: {"Demo": manager})
    monkeypatch.setattr(tool_router, "_remote_tool_ledger", {})
    monkeypatch.setattr(tool_registration_credential, "_token", "test-token")
    monkeypatch.setattr(registry, "_tool_host_instance", registry._ToolHostInstance("host-A", 123, 1.0))
    monkeypatch.setattr(registry, "_plugin_tools", defaultdict(dict))
    monkeypatch.setattr(registry, "_resolve_tool_permission_summary", lambda *_: ([], "safe"))
    original = SimpleNamespace(trigger=AsyncMock(return_value="ok"))
    replacement = SimpleNamespace(trigger=AsyncMock(return_value="wrong"))
    monkeypatch.setattr(state, "plugin_hosts", {"demo": original})
    async with _asgi_client(main) as central, _asgi_client(service) as plugin:
        monkeypatch.setattr(registry, "_get_http_client", lambda: central)
        monkeypatch.setattr(tool_router, "_get_http_client", lambda: plugin)
        await registry.register_remote_tool(
            plugin_id="demo", name="save", description="test", parameters={},
            timeout_seconds=1, registration_id="original",
        )
        registered = manager.tool_registry.get("save")
        assert live_plugin._eligible(registered)
        call = ToolCall(name="save", call_id="one", arguments={"title": "blue"})
        if case == "normal_replay":
            rebuilt = _Session()
            assert tool_router.replay_remote_tools(rebuilt, "Demo") == ["save"]
            result = await rebuilt.tool_registry.execute(call)
        else:
            call.provider_meta["live_confirmation"] = ("host-A", "original")
            if case == "registration":
                registry._plugin_tools["demo"]["save"]["registration_id"] = "different"
            elif case == "host_restart":
                registry._tool_host_instance.instance_id = "host-B"
            elif case == "plugin_restart":
                state.plugin_hosts["demo"] = replacement
            elif case == "wrong_card":
                call.provider_meta["live_confirmation"] = ("host-A", "previous")
            elif case == "legacy_registration":
                registered.metadata.pop("live_confirmation", None)
                assert not live_plugin._eligible(registered)
            result = await manager.tool_registry.execute(call)
        if case in ("ok", "normal_replay"):
            assert not result.is_error
            original.trigger.assert_awaited_once()
            assert original.trigger.await_args.args[1] == {"title": "blue"}
        else:
            assert result.is_error
            original.trigger.assert_not_called()
        replacement.trigger.assert_not_called()
