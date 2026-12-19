from __future__ import annotations

from types import SimpleNamespace

import pytest

from plugin.sdk.plugin import runtime as sdk_runtime
from plugin.server.application.plugins import router_query_service as module


@pytest.mark.plugin_unit
def test_query_plugins_reports_load_failed_status(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        module.state,
        "get_plugins_snapshot_cached",
        lambda timeout=1.0: {
            "broken_plugin": {
                "name": "Broken Plugin",
                "description": "broken",
                "version": "0.1.0",
                "sdk_version": "test",
                "runtime_load_state": "failed",
            }
        },
    )
    monkeypatch.setattr(module.state, "get_event_handlers_snapshot_cached", lambda timeout=1.0: {})
    monkeypatch.setattr(module.status_manager, "get_plugin_status", lambda: {})

    results = module._query_plugins_sync({"status_in": ["load_failed"]})

    assert results == [
        {
            "plugin_id": "broken_plugin",
            "name": "Broken Plugin",
            "description": "broken",
            "version": "0.1.0",
            "sdk_version": "test",
            "status": "load_failed",
            "enabled": True,
        }
    ]


@pytest.mark.plugin_unit
@pytest.mark.asyncio
async def test_sdk_enabled_filters_follow_the_hosts_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    """``enabled`` reads like the plugin manager page: off only when ``runtime_enabled`` is False."""
    monkeypatch.setattr(
        module.state,
        "get_plugins_snapshot_cached",
        lambda timeout=1.0: {
            "in_use": {"name": "In use", "runtime_enabled": True},
            "turned_off": {"name": "Turned off", "runtime_enabled": False},
            "never_switched": {"name": "Never switched"},
        },
    )
    monkeypatch.setattr(module.state, "get_event_handlers_snapshot_cached", lambda timeout=1.0: {})
    monkeypatch.setattr(module.status_manager, "get_plugin_status", lambda: {})

    async def _query_plugins(filters: dict[str, object], timeout: float = 5.0) -> dict[str, object]:
        return {"plugins": module._query_plugins_sync(filters)}

    plugins = sdk_runtime.Plugins(SimpleNamespace(plugin_id="caller", query_plugins=_query_plugins))

    assert (await plugins.list_ids(enabled=True)).unwrap() == ["in_use", "never_switched"]
    assert (await plugins.list_ids(enabled=False)).unwrap() == ["turned_off"]
    assert [item["plugin_id"] for item in (await plugins.list(enabled=False)).unwrap()] == ["turned_off"]
    assert (await plugins.require_enabled("in_use")).unwrap()["plugin_id"] == "in_use"
    refused = await plugins.require_enabled("turned_off")
    assert refused.is_err() and "disabled" in str(refused.error)
