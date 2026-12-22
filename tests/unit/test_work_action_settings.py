"""Local desk controls and saved proactive preferences have separate lifetimes."""

import pytest

from main_logic.proactive_chat.attention import Opportunity
from main_logic.role_runtime import runtime
from main_logic.self_settings import service
from main_logic.self_settings.registry import SETTING_SPECS
from tests.unit.test_installed_work import _say
from tests.unit.test_self_settings import isolated_env


@pytest.mark.asyncio
async def test_persistent_preset_and_temporary_role_pause_do_not_overwrite_each_other(isolated_env, monkeypatch):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    manager = isolated_env["mgr"]
    manager.character_basic_config = {"Lanlan": {"_reserved": {"character_uid": "a" * 32}}}
    owner = runtime.get_runtime(manager)
    prefs = isolated_env["prefs"]

    async def apply(preset):
        result = await service._apply_setting_mutation(
            SETTING_SPECS["proactive.mode"], preset, character_name="Lanlan", lang="zh",
            via="tool", session_manager=isolated_env["sm"], ledger=isolated_env["ledger"],
        )
        assert result["success"]

    try:
        _say(owner, "/neko leisure")
        _say(owner, "/neko proactive pause")
        await apply("frequent")
        assert prefs.settings["proactiveChatEnabled"] is True
        assert not Opportunity.capture(manager).allowed()
        await apply("off")
        before = prefs.snapshot()
        _say(owner, "/neko proactive resume")
        _say(owner, "/neko length brief")
        assert owner.component("work").read()["length"] == "brief"
        assert prefs.settings["proactiveChatEnabled"] is False
        assert prefs.snapshot() == before
    finally:
        await owner.aclose()
