"""Synthetic topic runs through the application's default familiar binding."""

from unittest.mock import AsyncMock

import pytest

from main_logic.topic.pipeline import TopicHookPool
from tests.unit.test_topic_research_prepared import _candidate, application as application

pytestmark = pytest.mark.asyncio


async def test_ordinary_host_picks_memory_only_for_enabled_roles(application, monkeypatch):
    managers, path, derive, enrich = application
    model = AsyncMock(return_value=None)
    monkeypatch.setattr("nekopower.host.role_models.PluginModelSlots.host_tier", model)
    pool = TopicHookPool(signal_store_path=path)
    manager = managers["A"]
    manager.agent_flags = {"agent_enabled": True, "user_plugin_enabled": True}
    status = await pool._deepen_material("A", _candidate(), "en")
    model.assert_awaited_once_with("memory")
    assert status == "fallback"
    derive.assert_awaited_once()
    enrich.assert_awaited_once()
    for agent, plugin in ((True, False), (False, True), (False, False)):
        manager.agent_flags.update(agent_enabled=agent, user_plugin_enabled=plugin)
        await pool._deepen_material("A", _candidate(), "en")
    assert model.await_count == 1
    assert derive.await_count == enrich.await_count == 4
