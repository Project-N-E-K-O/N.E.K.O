# -*- coding: utf-8 -*-
# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Comprehensive unit tests for the main-server self-settings engine."""

from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path
import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from config.prompts import prompts_self_settings as pss
from main_logic.self_settings import (
    ConflictChecker,
    ConflictSeverity,
    PROACTIVE_PRESETS,
    PROACTIVE_WRITABLE_FIELDS,
    RiskTier,
    SETTING_SPECS,
    SelfSettingsLedger,
    TASK_ID_PREFIX,
    TOOL_NAME,
    UI_LOCATIONS,
    USER_OWNED_FIELDS,
    WRITABLE_CONVERSATION_SETTING_KEYS,
    answer_card,
    build_tool_definition,
    cards,
    check_turn_sidecar,
    configure_host,
    execute_tool_call,
    looks_like_self_settings_turn,
    parser,
    resolve_setting_spec,
    rollback_change,
    service,
    set_default_ledger,
    sidecar,
)
from main_logic.self_settings.conflicts import (
    CONFLICT_CONCURRENT_DRIFT,
    CONFLICT_CUSTOM_PROMPT_PRESET,
    CONFLICT_DENIED,
    CONFLICT_GUIDED,
    CONFLICT_INDEPENDENT_ASR_DISABLED,
    CONFLICT_PRIVACY_MODE_BLOCKS_VISION,
    CONFLICT_PROACTIVE_SWITCH_OFF,
    CONFLICT_VOICE_INCOMPATIBLE_OR_STARTING,
)
from main_logic.self_settings.registry import validate_and_coerce_value
from main_routers import proactive_router
from main_routers import self_settings_router
from utils.tokenize import count_tokens

pytestmark = pytest.mark.unit

LANGUAGES = ("zh", "zh-TW", "en", "ja", "ko", "ru", "es", "pt")


class _FakeWebSocket:
    def __init__(self) -> None:
        self.frames: list[dict[str, Any]] = []

    async def send_json(self, data: dict[str, Any]) -> None:
        self.frames.append(data)


class _FakeManager:
    def __init__(self, lanlan_name: str = "Lanlan", *, active: bool = False) -> None:
        self.lanlan_name = lanlan_name
        self.websocket = _FakeWebSocket()
        self.is_active = active
        self.is_starting = False
        self.session = object() if active else None
        self.input_mode = "text"
        self.user_language = "zh-CN"
        self.callbacks: list[dict[str, Any]] = []
        self.ended_calls: list[dict[str, Any]] = []
        self.session_ended_notified = 0
        self._reload_pending = False

    def submit_proactive_callback(self, payload: dict[str, Any]) -> None:
        self.callbacks.append(payload)

    async def send_session_ended_by_server(self) -> None:
        self.session_ended_notified += 1

    async def end_session(self, *, by_server: bool = True, expected_session: Any = None) -> None:
        self.ended_calls.append({"by_server": by_server, "expected_session": expected_session})
        self.is_active = False
        self.session = None

    def set_user_language(self, lang: str) -> None:
        self.user_language = lang


class _FakeConfigManager:
    def __init__(self, tmp_path: Path, characters: dict[str, Any]) -> None:
        self._tmp_path = tmp_path
        self.app_docs_dir = tmp_path
        self.memory_dir = tmp_path / "memory"
        self.memory_dir.mkdir(parents=True, exist_ok=True)
        self._characters = copy.deepcopy(characters)
        self._voices: dict[str, dict[str, Any]] = {
            "yui": {"name": "Yui", "display_name": "温柔女声"},
            "voice_warm": {"name": "WarmVoice", "display_name": "温暖声音"},
        }
        self._valid_voices = {"yui", "voice_warm"}

    async def aload_characters(self) -> dict[str, Any]:
        return copy.deepcopy(self._characters)

    async def asave_characters(self, data: dict[str, Any]) -> None:
        self._characters = copy.deepcopy(data)

    def get_voices_for_current_api(self, for_listing: bool = False) -> dict[str, Any]:
        del for_listing
        return copy.deepcopy(self._voices)

    def validate_voice_id(self, voice_id: str) -> bool:
        return voice_id == "" or voice_id in self._valid_voices

    def voice_id_to_storage_value(self, voice_id: str) -> str:
        return voice_id

    async def aget_core_config(self) -> dict[str, Any]:
        return {}

    async def aget_model_api_config(self, tier: str) -> dict[str, Any]:
        assert tier == "recognition"
        return {
            "model": "test-recognition-model",
            "base_url": "http://127.0.0.1:9999/v1",
            "api_key": "test-key",
            "provider_type": "openai",
        }


class _FakePrefsStore:
    def __init__(self, initial: dict[str, Any] | None = None) -> None:
        self.settings: dict[str, Any] = dict(initial or {"subtitleEnabled": False, "proactiveChatEnabled": True, "proactiveVisionEnabled": True})
        self.revision = 1
        self.audit_origins: list[str] = []
        self.ui_language: str | None = "zh-CN"

    def snapshot(self):
        return MagicMock(settings=dict(self.settings), revision=self.revision, asr_decision=None, reset=False)

    def save_versioned(
        self,
        payload: dict[str, Any],
        *,
        expected_revision: int | None = None,
        asr_decision: Any = None,
        full_snapshot: bool = False,
        audit_origin: str = "user",
    ):
        del asr_decision, full_snapshot
        self.audit_origins.append(audit_origin)
        prev = self.snapshot()
        if expected_revision is not None and expected_revision != self.revision:
            return MagicMock(success=False, conflict=True, snapshot=prev, previous=prev)
        self.settings.update(payload)
        self.revision += 1
        return MagicMock(success=True, conflict=False, snapshot=self.snapshot(), previous=prev)


@pytest.fixture
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolate ledger, preferences, config manager, screenshot store, and cards per test."""
    saved_host_hooks = dict(service._HOST_HOOKS)
    cards.reset_for_tests()
    service.reset_host_for_tests()

    ledger = SelfSettingsLedger(tmp_path / "self_settings_ledger.db")
    set_default_ledger(ledger)

    characters = {
        "当前猫娘": "Lanlan",
        "主人": {
            "档案名": "XiaoMing",
            "爱好": "摄影",
            "_reserved": {"marker": "keep-me"},
        },
        "猫娘": {
            "Lanlan": {
                "档案名": "Lanlan",
                "_reserved": {"voice_id": "yui"},
            }
        },
    }
    cm = _FakeConfigManager(tmp_path, characters)
    prefs = _FakePrefsStore()
    mgr = _FakeManager("Lanlan", active=True)
    sm: dict[str, Any] = {"Lanlan": mgr}
    broadcasts: list[dict[str, Any]] = []
    screenshot_state = {"enabled": False}
    noise_calls: list[bool] = []
    reload_notices: list[str] = []
    init_calls: list[dict[str, Any]] = []
    reload_char_calls: list[int] = []
    char_lang_calls: list[tuple[str, str]] = []
    ui_lang_calls: list[str] = []
    cleared_recent: list[str] = []

    async def _aload_snap(*, strict: bool = False):
        del strict
        return prefs.snapshot()

    async def _aload_ui_lang():
        return prefs.ui_language

    async def _asave_ui_lang(lang: str | None) -> bool:
        prefs.ui_language = lang
        return True

    async def _fake_broadcast(revision: int, changed_keys: list[str], ui_language: str | None = None) -> None:
        broadcasts.append({"revision": revision, "changed_keys": list(changed_keys), "ui_language": ui_language})

    async def _fake_apply_nr(enabled: bool) -> None:
        noise_calls.append(enabled)

    async def _fake_persist_ui_lang(normalized: str) -> dict[str, Any]:
        ui_lang_calls.append(normalized)
        prefs.ui_language = normalized
        return {"success": True, "language": normalized}

    async def _fake_apply_char_lang(name: str, language: str) -> dict[str, Any]:
        char_lang_calls.append((name, language))
        old = mgr.user_language
        mgr.user_language = language
        return {"success": True, "language": language, "previous_language": old, "changed": True}

    async def _fake_read_char_lang(name: str) -> str | None:
        del name
        return mgr.user_language

    async def _fake_send_reload(m: Any, message: str) -> None:
        del m
        reload_notices.append(message)

    async def _fake_init_one(name: str, is_new: bool = False, reload_pending: bool = False) -> None:
        init_calls.append({"name": name, "is_new": is_new, "reload_pending": reload_pending})
        new_mgr = _FakeManager(name, active=False)
        new_mgr._reload_pending = reload_pending
        if reload_pending:
            new_mgr.websocket = None
        sm[name] = new_mgr

    async def _fake_reload_chars() -> None:
        reload_char_calls.append(1)

    async def _fake_clear_recent(cfg_mgr: Any, name: str) -> None:
        del cfg_mgr
        cleared_recent.append(name)

    monkeypatch.setattr(service, "aload_global_conversation_settings_snapshot", _aload_snap)
    monkeypatch.setattr(service, "save_global_conversation_settings_versioned", prefs.save_versioned)
    monkeypatch.setattr(service, "aload_ui_language_override", _aload_ui_lang)
    monkeypatch.setattr(service, "asave_ui_language_override", _asave_ui_lang)
    monkeypatch.setattr(service, "is_local_save_enabled", lambda: screenshot_state["enabled"])
    monkeypatch.setattr(service, "set_local_save_enabled", lambda v: screenshot_state.__setitem__("enabled", bool(v)))
    monkeypatch.setattr(service, "is_remote_backend_deployment", lambda: False)
    monkeypatch.setattr(service, "_notify_settings_changed", _fake_broadcast)

    configure_host(
        get_config_manager=lambda: cm,
        get_session_manager=lambda: sm,
        get_init_one_catgirl=lambda: _fake_init_one,
        get_initialize_character_data=lambda: _fake_reload_chars,
        apply_noise_reduction_if_current=_fake_apply_nr,
        ui_language_sync_lock=lambda: asyncio.Lock(),
        persist_ui_language_and_sync=_fake_persist_ui_lang,
        apply_character_language_preference=_fake_apply_char_lang,
        read_character_language_preference=_fake_read_char_lang,
        send_reload_page_notice=_fake_send_reload,
        clear_character_recent_history=_fake_clear_recent,
    )

    yield {
        "tmp_path": tmp_path,
        "ledger": ledger,
        "cm": cm,
        "prefs": prefs,
        "mgr": mgr,
        "sm": sm,
        "broadcasts": broadcasts,
        "screenshot": screenshot_state,
        "noise_calls": noise_calls,
        "reload_notices": reload_notices,
        "init_calls": init_calls,
        "reload_char_calls": reload_char_calls,
        "char_lang_calls": char_lang_calls,
        "ui_lang_calls": ui_lang_calls,
        "cleared_recent": cleared_recent,
    }

    cards.reset_for_tests()
    service.reset_host_for_tests()
    service._HOST_HOOKS.update(saved_host_hooks)
    set_default_ledger(None)


# ---------------------------------------------------------------------------
# 1. Prompts, 8-language parity, forbidden words, and tool token budget
# ---------------------------------------------------------------------------


def test_tool_definition_token_budget_and_no_forbidden_words():
    counts: dict[str, int] = {}
    for lang in LANGUAGES:
        tool = build_tool_definition(lang)
        assert tool.name == TOOL_NAME
        assert tool.metadata.get("source") == "builtin"
        payload = tool.to_openai_chat()
        compact = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        lower = compact.lower()
        assert "master" not in lower
        assert "familiar" not in lower
        assert "skill" not in lower
        assert "deepseek" not in lower
        tok = count_tokens(compact)
        counts[lang] = tok
        assert tok <= 155, (lang, tok, compact)

    assert counts["en"] <= 145, counts
    assert counts["zh"] <= 145, counts


def test_prompts_self_settings_eight_languages_and_no_forbidden_terms():
    prompt_source = Path(pss.__file__).read_text(encoding="utf-8")
    assert "master" not in prompt_source.lower()
    for banned in ("主人", "ご主人", "주인", "хозяин"):
        assert banned not in prompt_source

    distinct_tables = [
        pss.SELF_SETTINGS_TOOL_DESCRIPTION,
        pss.SELF_SETTINGS_TOOL_REQUEST_DESCRIPTION,
        pss.SELF_SETTINGS_TOOL_KEY_DESCRIPTION,
        pss.SELF_SETTINGS_TOOL_VALUE_DESCRIPTION,
        pss.CONFLICT_PRIVACY_BLOCKS_VISION,
        pss.CONFLICT_PROACTIVE_MAIN_SWITCH_OFF,
        pss.CONFLICT_CUSTOM_PROMPT_WITH_PRESET,
        pss.CONFLICT_VOICE_INCOMPATIBLE,
        pss.CONFLICT_VOICE_STARTING,
        pss.CONFLICT_INDEPENDENT_ASR_OFF,
        pss.CONFLICT_DRIFT,
        pss.RESULT_GUIDED,
        pss.RESULT_DENIED,
        pss.RESULT_APPLIED,
        pss.RESULT_CARD_ASKED,
        pss.CARD_REPORT_ACCEPTED,
        pss.CARD_REPORT_DECLINED,
        pss.CARD_REPORT_EXPIRED,
    ]
    for table in distinct_tables:
        assert set(table.keys()) == set(LANGUAGES)
        assert all(isinstance(v, str) and v.strip() for v in table.values())
        assert len(set(table.values())) == len(LANGUAGES)

    assert set(pss.UI_LOCATION_LABELS.keys()) == set(UI_LOCATIONS)
    for loc_id, table in pss.UI_LOCATION_LABELS.items():
        assert set(table.keys()) == set(LANGUAGES), loc_id


# ---------------------------------------------------------------------------
# 2. Registry, risk tiers, and proactive_router parity
# ---------------------------------------------------------------------------


def test_registry_strict_disjointness_and_proactive_parity():
    assert WRITABLE_CONVERSATION_SETTING_KEYS.isdisjoint(proactive_router._USER_OWNED_FIELDS)
    assert WRITABLE_CONVERSATION_SETTING_KEYS.isdisjoint(USER_OWNED_FIELDS)
    assert "captureSelfUiMaskEnabled" not in WRITABLE_CONVERSATION_SETTING_KEYS
    assert PROACTIVE_WRITABLE_FIELDS == proactive_router._PROACTIVE_WRITABLE_FIELDS
    assert PROACTIVE_PRESETS == proactive_router.PROACTIVE_PRESETS

    for denied_key in (
        "permissions",
        "agent_flags",
        "api_keys",
        "cookies",
        "oauth",
        "proactiveVisionEnabled",
        "visitEnabled",
        "visitMemoryEnabled",
        "captureSelfUiMaskEnabled",
        "remote_access",
        "storage_migration",
        "destructive.delete_character",
        "current_catgirl",
        "custom_secret_api_key",
    ):
        spec = resolve_setting_spec(denied_key)
        assert spec is not None and spec.risk == RiskTier.DENIED, denied_key
        assert spec.ui_location_id in UI_LOCATIONS

    for guided_key in (
        "character.persona_text",
        "口癖",
        "system_prompt",
        "memory.directive",
        "core_api",
        "usage_limit",
        "landing_settings",
        "widget_mode",
        "desktop_settings",
        "avatar_model",
        "avatar.lighting",
        "avatar.touch_set",
        "memory.review_config",
        "memory.powerful_memory_config",
        "nekopower.role_models",
    ):
        spec = resolve_setting_spec(guided_key)
        assert spec is not None and spec.risk == RiskTier.GUIDED, guided_key
        assert spec.ui_location_id in UI_LOCATIONS


def test_registry_value_validation():
    ok, val, _ = validate_and_coerce_value(SETTING_SPECS["subtitleEnabled"], "true")
    assert ok and val is True
    ok, _, _ = validate_and_coerce_value(SETTING_SPECS["subtitleEnabled"], 2)
    assert not ok

    ok, val, _ = validate_and_coerce_value(SETTING_SPECS["proactiveChatInterval"], "30秒")
    assert ok and val == 30
    ok, _, _ = validate_and_coerce_value(SETTING_SPECS["proactiveChatInterval"], True)
    assert not ok
    ok, _, _ = validate_and_coerce_value(SETTING_SPECS["proactiveChatInterval"], 0)
    assert not ok

    ok, val, _ = validate_and_coerce_value(SETTING_SPECS["ui.language"], "日语")
    assert ok and val == "ja"

    ok, val, _ = validate_and_coerce_value(SETTING_SPECS["user.profile"], '{"爱好": "画画"}')
    assert ok and val == {"爱好": "画画"}
    ok, _, err = validate_and_coerce_value(SETTING_SPECS["user.profile"], {"档案名": "Hack"})
    assert not ok and err == "forbidden_profile_field"
    ok, _, err = validate_and_coerce_value(SETTING_SPECS["user.profile"], {"_reserved": "x"})
    assert not ok and err == "forbidden_profile_field"

    ok, val, _ = validate_and_coerce_value(SETTING_SPECS["character.persona_preset"], "default")
    assert ok and val is None


# ---------------------------------------------------------------------------
# 3. ConflictChecker C1-C8
# ---------------------------------------------------------------------------


def test_conflict_checker_c1_through_c8():
    checker = ConflictChecker()

    # C1: privacy mode blocks vision proactive chat -> NOTICE, never block.
    r1 = checker.check(
        SETTING_SPECS["proactiveVisionChatEnabled"],
        True,
        lang="zh",
        conversation_settings={"proactiveVisionEnabled": False, "proactiveChatEnabled": True},
    )
    assert not r1.has_block
    assert [i.code for i in r1.notices] == [CONFLICT_PRIVACY_MODE_BLOCKS_VISION]
    assert r1.notices[0].ui_location_id == "privacy"

    r1_mode = checker.check(
        SETTING_SPECS["proactive.mode"],
        "frequent",
        lang="en",
        conversation_settings={"proactiveVisionEnabled": False, "proactiveChatEnabled": True},
    )
    assert [i.code for i in r1_mode.notices] == [CONFLICT_PRIVACY_MODE_BLOCKS_VISION]

    # C2: proactive main switch off -> NOTICE, never auto-enable.
    r2 = checker.check(
        SETTING_SPECS["proactiveNewsChatEnabled"],
        True,
        lang="en",
        conversation_settings={"proactiveChatEnabled": False, "proactiveVisionEnabled": True},
    )
    assert not r2.has_block
    assert [i.code for i in r2.notices] == [CONFLICT_PROACTIVE_SWITCH_OFF]
    assert "master" not in r2.notices[0].summary_for_character.lower()
    assert "proactiveChatEnabled" not in r2.notices[0].summary_for_character

    # C3: custom prompt conflicts with persona preset -> CONFIRM_CARD.
    r3_custom = checker.check(
        SETTING_SPECS["character.persona_preset"],
        "frail_younger_sister",
        lang="zh",
        character_payload={"_reserved": {"system_prompt": "My custom non-default system prompt."}},
    )
    assert not r3_custom.has_block
    assert r3_custom.requires_confirm_card
    assert [w["code"] for w in r3_custom.card_warnings()] == [CONFLICT_CUSTOM_PROMPT_PRESET]

    r3_clean = checker.check(
        SETTING_SPECS["character.persona_preset"],
        "frail_younger_sister",
        lang="zh",
        character_payload={"_reserved": {}},
    )
    assert not r3_clean.requires_confirm_card

    # C4: voice incompatible or starting -> BLOCK.
    r4_incompat = checker.check(
        SETTING_SPECS["character.voice_id"],
        "bad_voice",
        lang="en",
        voice_valid=False,
    )
    assert r4_incompat.has_block
    assert r4_incompat.blocks[0].code == CONFLICT_VOICE_INCOMPATIBLE_OR_STARTING
    assert r4_incompat.blocks[0].ui_location_id == "api_settings"

    r4_starting = checker.check(
        SETTING_SPECS["character.voice_id"],
        "yui",
        lang="zh",
        voice_valid=True,
        voice_session_starting=True,
    )
    assert r4_starting.has_block
    assert r4_starting.blocks[0].code == CONFLICT_VOICE_INCOMPATIBLE_OR_STARTING

    # C5: independent ASR disabled -> NOTICE for confirm card.
    r5 = checker.check(
        SETTING_SPECS["independentAsrProviderPreference"],
        "faster_whisper",
        lang="en",
        conversation_settings={"independentAsrEnabled": False},
    )
    assert not r5.has_block
    assert [w["code"] for w in r5.card_warnings()] == [CONFLICT_INDEPENDENT_ASR_DISABLED]

    # C6 / C7: guided & denied -> BLOCK with real UI location and zero internal keys.
    r6 = checker.check(SETTING_SPECS["visitEnabled"], True, lang="zh")
    assert r6.has_block and r6.blocks[0].code == CONFLICT_DENIED and r6.blocks[0].ui_location_id == "visit"
    assert "visitEnabled" not in r6.blocks[0].summary_for_character

    r7 = checker.check(SETTING_SPECS["character.persona_text"], "傲娇", lang="zh")
    assert r7.has_block and r7.blocks[0].code == CONFLICT_GUIDED and r7.blocks[0].ui_location_id == "character_editor"

    # C8: concurrent drift (including bool vs int type safety).
    drift = checker.check_drift(expected_value=True, current_value=1, check_value=True, lang="en")
    assert drift is not None and drift.severity == ConflictSeverity.BLOCK and drift.code == CONFLICT_CONCURRENT_DRIFT
    assert checker.check_drift(expected_revision=3, current_revision=4, lang="en") is not None
    assert checker.check_drift(expected_hash="aaa", current_hash="bbb", lang="en") is not None
    assert checker.check_drift(expected_value=True, current_value=True, check_value=True, lang="en") is None


# ---------------------------------------------------------------------------
# 4. Main tool execution: LOW direct apply vs card degradation vs GET/LIST
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_low_risk_direct_apply_and_audit_origin_and_ws_broadcast(isolated_env):
    prefs = isolated_env["prefs"]
    broadcasts = isolated_env["broadcasts"]
    ledger = isolated_env["ledger"]
    noise_calls = isolated_env["noise_calls"]

    # Pure list/get MUST return acted=False.
    text_list, acted_list = await execute_tool_call(
        lanlan_name="Lanlan",
        lang="zh",
        arguments={"action": "list"},
        raw_user_text="你开了哪些功能？",
        session_manager=isolated_env["sm"],
    )
    assert acted_list is False
    assert "subtitleEnabled" not in text_list
    assert "master" not in text_list.lower()

    text_get, acted_get = await execute_tool_call(
        lanlan_name="Lanlan",
        lang="zh",
        arguments={"action": "get", "key": "subtitleEnabled"},
        raw_user_text="字幕开了吗",
        session_manager=isolated_env["sm"],
    )
    assert acted_get is False
    assert "subtitleEnabled" not in text_get

    # Direct apply with user utterance -> audit_origin="system" + WS broadcast + ledger + acted=True.
    text_set, acted_set = await execute_tool_call(
        lanlan_name="Lanlan",
        lang="zh",
        arguments={"action": "set", "key": "subtitleEnabled", "value": "true"},
        raw_user_text="把字幕打开",
        session_manager=isolated_env["sm"],
    )
    assert acted_set is True
    assert prefs.settings["subtitleEnabled"] is True
    assert prefs.audit_origins[-1] == "system"
    assert len(broadcasts) == 1
    assert broadcasts[0]["changed_keys"] == ["subtitleEnabled"]
    assert "subtitleEnabled" not in text_set

    rows = await ledger.list_changes()
    assert len(rows) == 1
    assert rows[0]["setting_key"] == "subtitleEnabled"
    assert rows[0]["old_value"] is False
    assert rows[0]["new_value"] is True
    assert rows[0]["via"] == "tool"

    # noiseReductionEnabled triggers runtime hook.
    _, acted_nr = await execute_tool_call(
        lanlan_name="Lanlan",
        lang="zh",
        arguments={"action": "set", "key": "noiseReductionEnabled", "value": "true"},
        raw_user_text="开一下降噪",
        session_manager=isolated_env["sm"],
    )
    assert acted_nr is True
    assert noise_calls == [True]


@pytest.mark.asyncio
async def test_low_risk_without_user_utterance_degrades_to_card(isolated_env):
    prefs = isolated_env["prefs"]
    mgr = isolated_env["mgr"]

    text, acted = await execute_tool_call(
        lanlan_name="Lanlan",
        lang="zh",
        arguments={"action": "set", "key": "subtitleEnabled", "value": "true"},
        raw_user_text="",
        websocket=mgr.websocket,
        session_manager=isolated_env["sm"],
    )
    assert acted is True
    assert prefs.settings["subtitleEnabled"] is False
    assert len(mgr.websocket.frames) == 1
    frame = mgr.websocket.frames[0]
    assert frame["type"] == "nekopower_question"
    assert frame["task_id"].startswith(TASK_ID_PREFIX)
    assert frame["question"]["options"] == ["once", "deny"]
    assert frame["question"]["choices"] == ["once", "deny"]
    assert frame["question"]["line"] == frame["question"]["question"]
    assert "subtitleEnabled" not in text


@pytest.mark.asyncio
async def test_proactive_c1_c2_and_screenshot_remote_guard(isolated_env, monkeypatch: pytest.MonkeyPatch):
    prefs = isolated_env["prefs"]
    prefs.settings["proactiveVisionEnabled"] = False
    prefs.settings["proactiveChatEnabled"] = False

    text, acted = await execute_tool_call(
        lanlan_name="Lanlan",
        lang="zh",
        arguments={"action": "set", "key": "proactiveVisionChatEnabled", "value": "true"},
        raw_user_text="打开看屏幕主动搭话",
        session_manager=isolated_env["sm"],
    )
    assert acted is True
    assert prefs.settings["proactiveVisionChatEnabled"] is True
    # Must NEVER auto-flip privacy mode or proactive main switch!
    assert prefs.settings["proactiveVisionEnabled"] is False
    assert prefs.settings["proactiveChatEnabled"] is False
    assert "隐私模式" in text
    assert "总开关" in text

    # Remote backend blocks local screenshot save.
    monkeypatch.setattr(service, "is_remote_backend_deployment", lambda: True)
    text_remote, acted_remote = await execute_tool_call(
        lanlan_name="Lanlan",
        lang="zh",
        arguments={"action": "set", "key": "screenshot.local_save_enabled", "value": "true"},
        raw_user_text="开启截屏本地保存",
        session_manager=isolated_env["sm"],
    )
    assert acted_remote is False
    assert isolated_env["screenshot"]["enabled"] is False
    assert "本机部署" in text_remote


# ---------------------------------------------------------------------------
# 5. Medium & Persona cards, CAS drift, reload_pending, and answer_card
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_persona_user_profile_read_merge_cas_and_drift(isolated_env):
    cm = isolated_env["cm"]
    mgr = isolated_env["mgr"]

    _, acted = await execute_tool_call(
        lanlan_name="Lanlan",
        lang="zh",
        arguments={"action": "set", "key": "user.profile", "value": '{"职业": "程序员"}'},
        raw_user_text="在我的档案里加上职业是程序员",
        websocket=mgr.websocket,
        session_manager=isolated_env["sm"],
    )
    assert acted is True
    assert len(cards.waiting_rows()) == 1
    row = cards.waiting_rows()[0]
    q = row["question"]
    assert q["category"] == "self_persona"
    assert q["options"] == ["once", "deny"]
    assert q["choices"] == ["once", "deny"]
    assert q["detail"]["setting_change"]["diffs"] == [{"field": "职业", "before": "", "after": "程序员"}]

    # "always" must NEVER be accepted.
    always_res = await answer_card(
        row["task_id"],
        question_id=q["id"],
        choice="always",
        session_manager=isolated_env["sm"],
    )
    assert always_res["success"] is False and always_res["status_code"] == 409

    # Approve with "once": untouched fields and _reserved MUST be preserved!
    ok_res = await answer_card(
        row["task_id"],
        question_id=q["id"],
        choice="once",
        session_manager=isolated_env["sm"],
    )
    assert ok_res["success"] is True and ok_res["outcome"] == cards.ACCEPTED
    chars = await cm.aload_characters()
    assert chars["主人"]["职业"] == "程序员"
    assert chars["主人"]["爱好"] == "摄影"
    assert chars["主人"]["档案名"] == "XiaoMing"
    assert chars["主人"]["_reserved"] == {"marker": "keep-me"}
    assert len(mgr.callbacks) == 1
    assert mgr.callbacks[0]["channel"] == "self_settings"
    assert mgr.callbacks[0]["delivery_mode"] == "proactive"

    # Concurrent edit while card waits triggers CAS 409 drift.
    _, acted2 = await execute_tool_call(
        lanlan_name="Lanlan",
        lang="zh",
        arguments={"action": "set", "key": "user.profile", "value": '{"爱好": "登山"}'},
        raw_user_text="把我档案里的爱好改成登山",
        websocket=mgr.websocket,
        session_manager=isolated_env["sm"],
    )
    assert acted2 is True
    row2 = cards.waiting_rows()[0]
    chars_ext = await cm.aload_characters()
    chars_ext["主人"]["爱好"] = "游泳"
    await cm.asave_characters(chars_ext)

    drift_res = await answer_card(
        row2["task_id"],
        question_id=row2["question"]["id"],
        choice="once",
        session_manager=isolated_env["sm"],
    )
    assert drift_res["success"] is False
    assert drift_res["status_code"] == 409
    assert drift_res["outcome"] == cards.DRIFTED
    assert (await cm.aload_characters())["主人"]["爱好"] == "游泳"


@pytest.mark.asyncio
async def test_user_rename_and_persona_preset_reload_pending(isolated_env):
    cm = isolated_env["cm"]
    mgr = isolated_env["mgr"]
    sm = isolated_env["sm"]

    # 1. user.rename appends rename event and preserves other profile fields.
    _, acted = await execute_tool_call(
        lanlan_name="Lanlan",
        lang="zh",
        arguments={"action": "set", "request": "以后叫我阿明"},
        raw_user_text="以后叫我阿明",
        websocket=mgr.websocket,
        session_manager=sm,
    )
    assert acted is True
    row = cards.waiting_rows()[0]
    assert row["question"]["detail"]["setting_change"]["setting_key"] == "user.rename"
    ans = await answer_card(row["task_id"], question_id=row["question"]["id"], choice="once", session_manager=sm)
    assert ans["success"] is True
    chars = await cm.aload_characters()
    assert chars["主人"]["档案名"] == "阿明"
    rename_events = chars["主人"]["_reserved"]["ai_context"]["rename_events"]
    assert rename_events[-1]["old_name"] == "XiaoMing"
    assert rename_events[-1]["new_name"] == "阿明"

    # 2. character.persona_preset with C3 warning, reload_pending=True, callback delivered to NEW manager!
    chars["猫娘"]["Lanlan"]["_reserved"]["system_prompt"] = "Custom handwritten prompt."
    await cm.asave_characters(chars)
    _, acted_p = await execute_tool_call(
        lanlan_name="Lanlan",
        lang="zh",
        arguments={"action": "set", "key": "character.persona_preset", "value": "frail_younger_sister"},
        raw_user_text="换成病弱妹妹人设预设",
        websocket=mgr.websocket,
        session_manager=sm,
    )
    assert acted_p is True
    prow = cards.waiting_rows()[0]
    sc = prow["question"]["detail"]["setting_change"]
    assert sc["restarts_session"] is True
    assert sc["clears_recent_history"] is True
    assert any(w["code"] == CONFLICT_CUSTOM_PROMPT_PRESET for w in sc["conflict_warnings"])

    old_mgr = sm["Lanlan"]
    ans_p = await answer_card(prow["task_id"], question_id=prow["question"]["id"], choice="once", session_manager=sm)
    assert ans_p["success"] is True
    assert isolated_env["cleared_recent"] == ["Lanlan"]
    assert len(isolated_env["reload_notices"]) == 1
    assert isolated_env["init_calls"][-1]["reload_pending"] is True
    new_mgr = sm["Lanlan"]
    assert new_mgr is not old_mgr
    assert new_mgr._reload_pending is True
    # Proactive callback MUST land on new_mgr so it replays after page reload!
    assert len(new_mgr.callbacks) == 1
    assert new_mgr.callbacks[0]["channel"] == "self_settings"

    # 3. Rollback persona preset restores default (None) and clears persona_override.
    rb_preset = await rollback_change(ans_p["change"]["change_id"], lang="zh", session_manager=sm)
    assert rb_preset["success"] is True
    chars_after_rb = await cm.aload_characters()
    assert "persona_override" not in (chars_after_rb["猫娘"]["Lanlan"].get("_reserved") or {})

    # 4. Rollback user.rename reverses the rename and appends reverse rename event.
    rb_rename = await rollback_change(ans["change"]["change_id"], lang="zh", session_manager=sm)
    assert rb_rename["success"] is True
    chars_after_rename_rb = await cm.aload_characters()
    assert chars_after_rename_rb["主人"]["档案名"] == "XiaoMing"
    ev_after = chars_after_rename_rb["主人"]["_reserved"]["ai_context"]["rename_events"][-1]
    assert ev_after["old_name"] == "阿明" and ev_after["new_name"] == "XiaoMing"


@pytest.mark.asyncio
async def test_ui_language_and_character_language_and_voice_cards(isolated_env):
    mgr = isolated_env["mgr"]
    sm = isolated_env["sm"]

    # ui.language
    _, acted = await execute_tool_call(
        lanlan_name="Lanlan",
        lang="zh",
        arguments={"action": "set", "key": "ui.language", "value": "en"},
        raw_user_text="把界面语言改成英文",
        websocket=mgr.websocket,
        session_manager=sm,
    )
    assert acted is True
    row = cards.waiting_rows()[0]
    sc = row["question"]["detail"]["setting_change"]
    assert sc["restarts_session"] is True and sc["clears_recent_history"] is True
    res = await answer_card(row["task_id"], question_id=row["question"]["id"], choice="once", session_manager=sm)
    assert res["success"] is True
    assert isolated_env["ui_lang_calls"] == ["en"]
    assert isolated_env["broadcasts"][-1]["ui_language"] == "en"

    # character.language_preference
    _, acted2 = await execute_tool_call(
        lanlan_name="Lanlan",
        lang="zh",
        arguments={"action": "set", "key": "character.language_preference", "value": "ja"},
        raw_user_text="以后用日语跟我聊",
        websocket=mgr.websocket,
        session_manager=sm,
    )
    assert acted2 is True
    row2 = cards.waiting_rows()[0]
    res2 = await answer_card(row2["task_id"], question_id=row2["question"]["id"], choice="once", session_manager=sm)
    assert res2["success"] is True
    assert isolated_env["char_lang_calls"] == [("Lanlan", "ja")]

    # character.voice_id by display name + decline path
    _, acted3 = await execute_tool_call(
        lanlan_name="Lanlan",
        lang="zh",
        arguments={"action": "set", "key": "character.voice_id", "value": "温暖声音"},
        raw_user_text="换成温暖声音",
        websocket=mgr.websocket,
        session_manager=sm,
    )
    assert acted3 is True
    row3 = cards.waiting_rows()[0]
    assert row3["question"]["detail"]["setting_change"]["restarts_session"] is True
    assert row3["question"]["detail"]["setting_change"]["clears_recent_history"] is False
    declined = await answer_card(row3["task_id"], question_id=row3["question"]["id"], choice="deny", session_manager=sm)
    assert declined["success"] is True and declined["outcome"] == cards.DECLINED
    assert cards.waiting_rows() == []

    # Expiry check
    _, card = cards.create_card(
        lanlan_name="Lanlan",
        lang="zh",
        setting_key="autoMemoryRecallEnabled",
        risk="medium",
        via="tool",
        target_name="",
        target_value=False,
        old_value=True,
        restarts_session=False,
        clears_recent_history=False,
        conflict_warnings=[],
        diffs=[{"field": "记忆自动召回", "before": "开启", "after": "关闭"}],
        short_summary="记忆自动召回: 开启 -> 关闭",
        now=1000.0,
    )
    assert len(cards.card_frames_for("Lanlan", now=1050.0)) == 1
    expired = cards.withdraw_expired(now=1200.0)
    assert len(expired) == 1 and expired[0].question_id == card.question_id
    assert cards.card_frames_for("Lanlan", now=1200.0) == []


def test_persona_card_forbids_empty_diffs():
    cards.reset_for_tests()
    with pytest.raises(ValueError):
        cards.create_card(
            lanlan_name="Lanlan",
            lang="zh",
            setting_key="user.profile",
            risk="persona",
            via="tool",
            target_name="",
            target_value={"爱好": "读书"},
            old_value={},
            restarts_session=False,
            clears_recent_history=False,
            conflict_warnings=[],
            diffs=[],
            short_summary="我的档案",
        )


# ---------------------------------------------------------------------------
# 6. Sidecar prefilter & recognition fallback
# ---------------------------------------------------------------------------


def test_sidecar_prefilter_precision_and_speed():
    positives = [
        ("把字幕打开", "好呀"),
        ("安静点，先别主动找我聊", "知道了"),
        ("换一个温柔一点的音色", "好的我帮你换"),
        ("以后叫我阿明", "好的阿明"),
        ("Turn on subtitles please", "Sure!"),
        ("プライバシーモードをオフにして", "了解"),
        ("자막 켜 줘", "알겠어"),
        ("Включи субтитры", "Хорошо"),
        ("Activa los subtítulos", "Vale"),
        ("Ativa as legendas", "Claro"),
    ]
    negatives = [
        ("今天北京天气怎么样？", "今天晴天，气温15度。"),
        ("帮我写一个 Python 快速排序", "好的，这是快速排序实现。"),
        ("帮我查一下明天的航班", "我帮你查一下。"),
        ("午饭吃什么好呢", "要不要试试番茄炒蛋？"),
        ("帮我总结一下桌面上的 PDF", "好的我看看。"),
        ("What is the capital of France?", "Paris."),
        ("Run pytest on tests/unit/test_foo.py", "Running tests now."),
    ]
    t0 = time.perf_counter()
    for u, r in positives:
        assert looks_like_self_settings_turn(u, r) is True, (u, r)
    for u, r in negatives:
        assert looks_like_self_settings_turn(u, r) is False, (u, r)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert elapsed_ms < 50.0


@pytest.mark.asyncio
async def test_sidecar_fallback_none_promised_and_guided(isolated_env, monkeypatch: pytest.MonkeyPatch):
    prefs = isolated_env["prefs"]
    mgr = isolated_env["mgr"]
    sm = isolated_env["sm"]

    # 1. Ordinary chat -> prefilter misses, 0 LLM calls, returns False.
    llm_mock = AsyncMock()
    monkeypatch.setattr(sidecar, "_evaluate_turn_with_recognition_llm", llm_mock)
    handled_chat = await check_turn_sidecar(
        lanlan_name="Lanlan",
        lang="zh",
        user_text="今天天气真好",
        reply_text="是呀，出去散步吧！",
        session_manager=sm,
    )
    assert handled_chat is False
    llm_mock.assert_not_awaited()

    # 2. Prefilter hits, LLM says "none" -> returns False so TaskBrain can still run.
    llm_mock.return_value = {"verdict": "none"}
    handled_none = await check_turn_sidecar(
        lanlan_name="Lanlan",
        lang="zh",
        user_text="帮我下载那个电影字幕文件",
        reply_text="我帮你找一下",
        session_manager=sm,
    )
    assert handled_none is False

    # 3. LLM says "promised" for LOW setting -> silently applied with via="sidecar", returns True.
    llm_mock.return_value = {
        "verdict": "promised",
        "action": "set",
        "key": "subtitleEnabled",
        "value": True,
        "request": "打开字幕",
    }
    handled_low = await check_turn_sidecar(
        lanlan_name="Lanlan",
        lang="zh",
        user_text="把字幕打开",
        reply_text="好呀，帮你把字幕打开啦",
        session_manager=sm,
    )
    assert handled_low is True
    assert prefs.settings["subtitleEnabled"] is True
    rows = await isolated_env["ledger"].list_changes()
    assert rows[0]["via"] == "sidecar"

    # 4. LLM says "promised" for DENIED privacy mode -> callback correction, disk untouched.
    llm_mock.return_value = {
        "verdict": "promised",
        "action": "set",
        "key": "proactiveVisionEnabled",
        "value": True,
        "request": "关闭隐私模式",
    }
    handled_denied = await check_turn_sidecar(
        lanlan_name="Lanlan",
        lang="zh",
        user_text="关掉隐私模式看看我屏幕",
        reply_text="好的我帮你关隐私模式",
        session_manager=sm,
    )
    assert handled_denied is True
    assert len(mgr.callbacks) == 1
    assert "隐私模式" in mgr.callbacks[-1]["summary"]
    assert "proactiveVisionEnabled" not in mgr.callbacks[-1]["summary"]

    # 5. LLM says "promised" for MEDIUM setting -> emits confirmation card via sidecar.
    llm_mock.return_value = {
        "verdict": "promised",
        "action": "set",
        "key": "character.voice_id",
        "value": "voice_warm",
        "request": "换成温暖声音",
    }
    handled_med = await check_turn_sidecar(
        lanlan_name="Lanlan",
        lang="zh",
        user_text="帮我换成温暖声音",
        reply_text="好呀我帮你换声音",
        session_manager=sm,
    )
    assert handled_med is True
    assert len(cards.waiting_rows()) == 1
    assert cards.waiting_rows()[0]["question"]["detail"]["setting_change"]["via"] == "sidecar"

    # Answering with words instead of clicking returns WORDS and delivers callback.
    med_row = cards.waiting_rows()[0]
    words_res = await answer_card(
        med_row["task_id"],
        question_id=med_row["question"]["id"],
        choice="",
        text="先别换了",
        session_manager=sm,
    )
    assert words_res["success"] is True and words_res["outcome"] == cards.WORDS
    # Second answer on the same card returns 409 STALE.
    stale_res = await answer_card(
        med_row["task_id"],
        question_id=med_row["question"]["id"],
        choice="once",
        session_manager=sm,
    )
    assert stale_res["success"] is False and stale_res["status_code"] == 409 and stale_res["outcome"] == cards.STALE

    # 6. false_refusal & false_done deliver correction callbacks and return True.
    cb_before = len(mgr.callbacks)
    llm_mock.return_value = {
        "verdict": "false_refusal",
        "action": "set",
        "key": "subtitleEnabled",
        "value": True,
        "request": "打开字幕",
    }
    assert await check_turn_sidecar(
        lanlan_name="Lanlan",
        lang="zh",
        user_text="把字幕打开",
        reply_text="抱歉我改不了字幕设置",
        session_manager=sm,
    ) is True
    assert len(mgr.callbacks) == cb_before + 1

    llm_mock.return_value = {
        "verdict": "false_done",
        "action": "set",
        "key": "focusModeEnabled",
        "value": True,
        "request": "开启专注模式",
    }
    assert await check_turn_sidecar(
        lanlan_name="Lanlan",
        lang="zh",
        user_text="开一下专注模式",
        reply_text="已经帮你开好专注模式了",
        session_manager=sm,
    ) is True
    assert len(mgr.callbacks) == cb_before + 2


@pytest.mark.asyncio
async def test_parser_llm_fallback_uses_recognition_tier_without_temperature(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    captured_kwargs: dict[str, Any] = {}

    class _FakeLLM:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def ainvoke(self, messages):
            del messages
            return MagicMock(
                content='```json\n{"action": "set", "key": "focusCognitionEnabled", "value": true, "confidence": 0.95}\n```'
            )

    async def _fake_create_chat_llm_async(model, base_url, api_key, **kwargs):
        captured_kwargs.update({"model": model, "base_url": base_url, "api_key": api_key, **kwargs})
        return _FakeLLM()

    monkeypatch.setattr("utils.llm_client.create_chat_llm_async", _fake_create_chat_llm_async)
    cm = _FakeConfigManager(tmp_path, {})

    intent = await parser.extract_intent_with_llm(
        action="set",
        request="帮我多动动脑子认真思考",
        key=None,
        value=None,
        raw_user_text="认真思考模式开起来",
        config_manager=cm,
    )
    assert intent is not None
    assert intent.used_llm is True
    assert intent.key == "focusCognitionEnabled"
    assert intent.value is True
    assert "temperature" not in captured_kwargs
    assert captured_kwargs["max_completion_tokens"] > 0
    assert captured_kwargs["timeout"] > 0


# ---------------------------------------------------------------------------
# 7. Ledger, conversational undo, and REST router endpoints
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_conversational_undo_and_rest_router_rollback_and_drift(isolated_env):
    prefs = isolated_env["prefs"]

    # Apply a LOW change first.
    _, acted = await execute_tool_call(
        lanlan_name="Lanlan",
        lang="zh",
        arguments={"action": "set", "key": "subtitleEnabled", "value": "true"},
        raw_user_text="打开字幕",
        session_manager=isolated_env["sm"],
    )
    assert acted is True
    assert prefs.settings["subtitleEnabled"] is True

    # Conversational undo restores False directly.
    undo_text, undo_acted = await execute_tool_call(
        lanlan_name="Lanlan",
        lang="zh",
        arguments={"action": "undo", "request": "改回去"},
        raw_user_text="刚才那个改回去",
        session_manager=isolated_env["sm"],
    )
    assert undo_acted is True
    assert prefs.settings["subtitleEnabled"] is False
    assert "subtitleEnabled" not in undo_text

    # Apply a 3-value setting change to test REST router list + 409 drift + force rollback.
    prefs.settings["proactiveChatInterval"] = 15
    await execute_tool_call(
        lanlan_name="Lanlan",
        lang="zh",
        arguments={"action": "set", "key": "proactiveChatInterval", "value": "30"},
        raw_user_text="把主动搭话间隔改成30秒",
        session_manager=isolated_env["sm"],
    )
    assert prefs.settings["proactiveChatInterval"] == 30

    app = FastAPI()
    app.include_router(self_settings_router.router)
    # Re-apply isolated test host hooks after router import installed L3 defaults.
    configure_host(
        get_config_manager=lambda: isolated_env["cm"],
        get_session_manager=lambda: isolated_env["sm"],
    )
    client = TestClient(app)

    resp_list = client.get("/api/self-settings/changes?limit=10")
    assert resp_list.status_code == 200
    body = resp_list.json()
    assert body["success"] is True
    assert len(body["changes"]) >= 3
    interval_change = body["changes"][0]
    assert interval_change["setting_key"] == "proactiveChatInterval"
    assert interval_change["old_value"] == 15
    assert interval_change["new_value"] == 30
    assert interval_change["status"] == "applied"

    # Simulate external drift to a 3rd value (45) before rollback -> 409 setting_drifted and stays 45.
    prefs.settings["proactiveChatInterval"] = 45
    resp_drift = client.post(
        f"/api/self-settings/changes/{interval_change['change_id']}/rollback",
        json={"force": False},
    )
    assert resp_drift.status_code == 409
    drift_body = resp_drift.json()
    assert drift_body["success"] is False
    assert drift_body["code"] == "setting_drifted"
    assert drift_body["current_value"] == 45
    assert drift_body["expected_value"] == 30
    assert prefs.settings["proactiveChatInterval"] == 45

    # Force rollback -> 200, restores original value (15), and marks original record reverted.
    resp_force = client.post(
        f"/api/self-settings/changes/{interval_change['change_id']}/rollback",
        json={"force": True},
    )
    assert resp_force.status_code == 200
    rb_body = resp_force.json()
    assert rb_body["success"] is True
    assert rb_body["change"]["via"] == "rollback"
    assert rb_body["reverted_change"]["status"] == "reverted"
    assert prefs.settings["proactiveChatInterval"] == 15

    # Cross-origin browser request must be rejected with 403.
    resp_xorigin = client.get(
        "/api/self-settings/changes",
        headers={"Origin": "https://evil.example"},
    )
    assert resp_xorigin.status_code == 403

    # Waiting questions route returns 200.
    resp_q = client.get("/api/self-settings/questions")
    assert resp_q.status_code == 200
    assert resp_q.json() == {"success": True, "questions": []}


# ---------------------------------------------------------------------------
# Verifier regression tests (findings #1-#6)
# ---------------------------------------------------------------------------


def test_parser_deterministic_multi_setting_subitems_and_persona_preset_regressions():
    """Verify scoped request parsing, proactive sub-item precedence, and persona preset exclusion."""
    # 1. Multi-setting utterances: scoped `request` must not be hijacked by sibling clauses in `raw_user_text`.
    intent_sub = parser.parse_deterministic(
        action="set",
        request="把字幕打开",
        key=None,
        value=None,
        raw_user_text="把字幕打开，顺便把主动搭话调成专注模式",
    )
    assert intent_sub is not None and intent_sub.key == "subtitleEnabled" and intent_sub.value is True

    intent_mode = parser.parse_deterministic(
        action="set",
        request="把主动搭话调成专注模式",
        key=None,
        value=None,
        raw_user_text="把字幕打开，顺便把主动搭话调成专注模式",
    )
    assert intent_mode is not None and intent_mode.key == "proactive.mode" and intent_mode.value == "focus"

    intent_not_denied = parser.parse_deterministic(
        action="set",
        request="打开字幕",
        key=None,
        value=None,
        raw_user_text="打开字幕，别碰隐私模式",
    )
    assert intent_not_denied is not None and intent_not_denied.key == "subtitleEnabled" and intent_not_denied.value is True

    intent_not_rename = parser.parse_deterministic(
        action="set",
        request="把字幕打开",
        key=None,
        value=None,
        raw_user_text="以后叫我阿明，顺便把字幕打开",
    )
    assert intent_not_rename is not None and intent_not_rename.key == "subtitleEnabled" and intent_not_rename.value is True

    intent_not_cancelled = parser.parse_deterministic(
        action="set",
        request="把字幕打开",
        key=None,
        value=None,
        raw_user_text="关掉降噪，把字幕打开",
    )
    assert intent_not_cancelled is not None and intent_not_cancelled.key == "subtitleEnabled" and intent_not_cancelled.value is True

    # 2. Proactive sub-item toggles must not be hijacked into proactive.mode="off".
    intent_vis = parser.parse_deterministic(
        action="set",
        request="关掉看屏幕主动搭话",
        key=None,
        value=None,
    )
    assert intent_vis is not None and intent_vis.key == "proactiveVisionChatEnabled" and intent_vis.value is False

    intent_news = parser.parse_deterministic(
        action="set",
        request="关闭新闻主动搭话",
        key=None,
        value=None,
    )
    assert intent_news is not None and intent_news.key == "proactiveNewsChatEnabled" and intent_news.value is False

    intent_all_off = parser.parse_deterministic(
        action="set",
        request="把主动搭话关掉",
        key=None,
        value=None,
    )
    assert intent_all_off is not None and intent_all_off.key == "proactive.mode" and intent_all_off.value == "off"

    # 3. Persona preset phrasing must not be misclassified as GUIDED character.persona_text.
    intent_preset = parser.parse_deterministic(
        action="set",
        request="帮我修改性格预设",
        key=None,
        value=None,
    )
    assert intent_preset is None

    intent_freetext = parser.parse_deterministic(
        action="set",
        request="帮我把性格改成高冷",
        key=None,
        value=None,
    )
    assert intent_freetext is not None and intent_freetext.key == "character.persona_text"


@pytest.mark.asyncio
async def test_parser_hints_loaded_lazily_with_voices_only_on_llm_fallback(isolated_env, monkeypatch):
    """Ensure deterministic hits skip voice/preset lookups and LLM fallback receives voices_hint."""
    voice_lookups = 0
    preset_lookups = 0
    captured_hints: list[tuple[str, str]] = []

    orig_collect = service._collect_available_voices
    orig_presets = service.list_persona_presets

    async def _spy_collect(cm):
        nonlocal voice_lookups
        voice_lookups += 1
        return await orig_collect(cm)

    def _spy_presets(*args, **kwargs):
        nonlocal preset_lookups
        preset_lookups += 1
        return orig_presets(*args, **kwargs)

    async def _fake_extract(**kwargs):
        captured_hints.append((kwargs.get("voices_hint", ""), kwargs.get("presets_hint", "")))
        return parser.ParsedIntent(action="set", key="character.voice_id", value="yui", used_llm=True)

    monkeypatch.setattr(service, "_collect_available_voices", _spy_collect)
    monkeypatch.setattr(service, "list_persona_presets", _spy_presets)
    monkeypatch.setattr(parser, "extract_intent_with_llm", _fake_extract)

    # Deterministic hit: zero voice or preset lookups.
    await execute_tool_call(
        lanlan_name="Lanlan",
        lang="zh",
        arguments={"action": "set", "request": "把字幕打开"},
        raw_user_text="把字幕打开",
        session_manager=isolated_env["sm"],
    )
    assert voice_lookups == 0
    assert preset_lookups == 0
    assert captured_hints == []

    # Ambiguous free-text voice request: LLM fallback gets populated voices_hint + presets_hint.
    await execute_tool_call(
        lanlan_name="Lanlan",
        lang="zh",
        arguments={"action": "set", "request": "换一个温柔一点的声音"},
        raw_user_text="换一个温柔一点的声音",
        websocket=isolated_env["mgr"].websocket,
        session_manager=isolated_env["sm"],
    )
    assert voice_lookups == 1
    assert preset_lookups == 1
    assert len(captured_hints) == 1
    voices_hint, presets_hint = captured_hints[0]
    assert "yui" in voices_hint and "温柔女声" in voices_hint
    assert presets_hint


@pytest.mark.asyncio
async def test_sidecar_blocked_and_remote_preserve_reason_and_false_refusal_fallback(isolated_env, monkeypatch):
    """Verify sidecar preserves C4/remote reasons and falls back cleanly on false_refusal."""
    mgr = isolated_env["mgr"]
    sm = isolated_env["sm"]

    # 1. C4 voice_session_starting (blocked, ui_location_id=None): must NOT say Desktop Tray -> Settings.
    configure_host(is_voice_session_starting=lambda _n, _c, _s: True)
    monkeypatch.setattr(
        sidecar,
        "_evaluate_turn_with_recognition_llm",
        AsyncMock(return_value={
            "verdict": "promised",
            "action": "set",
            "key": "character.voice_id",
            "value": "voice_warm",
            "request": "换个声音",
        }),
    )
    handled = await check_turn_sidecar(
        lanlan_name="Lanlan",
        lang="zh",
        user_text="帮我换个音色",
        reply_text="好的，马上换",
        session_manager=sm,
    )
    assert handled is True
    assert len(mgr.callbacks) == 1
    assert "语音会话正在启动中" in mgr.callbacks[-1]["summary"]
    assert "系统托盘" not in mgr.callbacks[-1]["summary"]

    # 2. Remote backend screenshot.local_save_enabled: must report remote-only reason, not Desktop Tray.
    mgr.callbacks.clear()
    monkeypatch.setattr(service, "is_remote_backend_deployment", lambda: True)
    monkeypatch.setattr(
        sidecar,
        "_evaluate_turn_with_recognition_llm",
        AsyncMock(return_value={
            "verdict": "promised",
            "action": "set",
            "key": "screenshot.local_save_enabled",
            "value": True,
            "request": "打开截屏本地保存",
        }),
    )
    handled_remote = await check_turn_sidecar(
        lanlan_name="Lanlan",
        lang="zh",
        user_text="帮我打开截屏本地保存",
        reply_text="好的，这就打开",
        session_manager=sm,
    )
    assert handled_remote is True
    assert len(mgr.callbacks) == 1
    assert "远程后台" in mgr.callbacks[-1]["summary"]
    assert "系统托盘" not in mgr.callbacks[-1]["summary"]

    # 3. false_refusal with missing key resolves via deterministic fallback and delivers reminder.
    mgr.callbacks.clear()
    monkeypatch.setattr(
        sidecar,
        "_evaluate_turn_with_recognition_llm",
        AsyncMock(return_value={
            "verdict": "false_refusal",
            "action": "set",
            "key": None,
            "value": None,
            "request": "字幕",
        }),
    )
    handled_fr = await check_turn_sidecar(
        lanlan_name="Lanlan",
        lang="zh",
        user_text="帮我把字幕打开",
        reply_text="抱歉我改不了这个设置",
        session_manager=sm,
    )
    assert handled_fr is True
    assert len(mgr.callbacks) == 1
    assert "字幕" in mgr.callbacks[-1]["summary"]

    # 4. false_refusal with completely unresolvable key/request returns False (does not suppress TaskBrain).
    mgr.callbacks.clear()
    monkeypatch.setattr(
        sidecar,
        "_evaluate_turn_with_recognition_llm",
        AsyncMock(return_value={
            "verdict": "false_refusal",
            "action": "set",
            "key": None,
            "value": None,
            "request": "某个未知项",
        }),
    )
    handled_unknown = await check_turn_sidecar(
        lanlan_name="Lanlan",
        lang="zh",
        user_text="帮我改一下这个设置",
        reply_text="抱歉我改不了这个设置",
        session_manager=sm,
    )
    assert handled_unknown is False
    assert mgr.callbacks == []


@pytest.mark.asyncio
async def test_diff_field_uses_canonical_setting_key_except_user_profile(isolated_env):
    """Verify non-profile diffs emit canonical spec.key so frontends localize in UI locale."""
    mgr = isolated_env["mgr"]
    sm = isolated_env["sm"]

    await execute_tool_call(
        lanlan_name="Lanlan",
        lang="zh",
        arguments={"action": "set", "key": "ui.language", "value": "en"},
        raw_user_text="把界面语言改成英文",
        websocket=mgr.websocket,
        session_manager=sm,
    )
    row = cards.waiting_rows()[0]
    assert row["question"]["detail"]["setting_change"]["diffs"][0]["field"] == "ui.language"


@pytest.mark.asyncio
async def test_card_expiry_uses_live_host_manager_and_persona_failure_rolls_back(isolated_env):
    """Verify expiry routes to reconnected host manager and persona_preset apply errors return structured failure."""
    old_mgr = isolated_env["mgr"]
    sm = isolated_env["sm"]
    cm = isolated_env["cm"]

    # 1. Card expiry prefers live host manager/websocket over stale captured ones.
    _, card = cards.create_card(
        lanlan_name="Lanlan",
        lang="zh",
        setting_key="autoMemoryRecallEnabled",
        risk="medium",
        via="tool",
        target_name="",
        target_value=False,
        old_value=True,
        restarts_session=False,
        clears_recent_history=False,
        conflict_warnings=[],
        diffs=[{"field": "autoMemoryRecallEnabled", "before": "开启", "after": "关闭"}],
        short_summary="记忆自动召回: 开启 -> 关闭",
        now=time.time() - cards.CARD_SECONDS + 0.02,
    )
    fresh_mgr = _FakeManager("Lanlan", active=True)
    sm["Lanlan"] = fresh_mgr
    task = cards.schedule_expiry(card, session_manager={"Lanlan": old_mgr}, websocket=old_mgr.websocket)
    assert task is not None
    await task
    assert fresh_mgr.websocket.frames and fresh_mgr.websocket.frames[-1]["question"] is None
    assert len(fresh_mgr.callbacks) == 1
    assert old_mgr.callbacks == []

    # 2. Persona preset failure restores characters.json and returns structured failure (no unhandled raise).
    async def _boom(_cm, _name):
        raise RuntimeError("disk locked")

    configure_host(clear_character_recent_history=_boom)
    _, acted = await execute_tool_call(
        lanlan_name="Lanlan",
        lang="zh",
        arguments={"action": "set", "key": "character.persona_preset", "value": "frail_younger_sister"},
        raw_user_text="换成病弱妹妹人设预设",
        websocket=fresh_mgr.websocket,
        session_manager=sm,
    )
    assert acted is True
    prow = cards.waiting_rows()[0]
    ans = await answer_card(prow["task_id"], question_id=prow["question"]["id"], choice="once", session_manager=sm)
    assert ans["success"] is True
    assert ans["outcome"] == cards.FAILED
    assert ans["error"] == "persona_preset_apply_failed"
    chars = await cm.aload_characters()
    assert "persona_override" not in (chars["猫娘"]["Lanlan"].get("_reserved") or {})


@pytest.mark.asyncio
async def test_proactive_mode_off_preserves_custom_intervals_on_rollback(isolated_env):
    """Switching off -> normal must snapshot custom intervals so undo/rollback restores them."""
    prefs = isolated_env["prefs"]
    mgr = isolated_env["mgr"]
    sm = isolated_env["sm"]
    ledger = isolated_env["ledger"]

    # Baseline: proactive.mode == "off" (all 10 bools False) with custom intervals 42 / 27.
    prefs.settings.clear()
    prefs.settings.update(PROACTIVE_PRESETS["off"])
    prefs.settings["proactiveChatInterval"] = 42
    prefs.settings["proactiveVisionInterval"] = 27
    prefs.settings["proactiveVisionEnabled"] = True

    _, acted = await execute_tool_call(
        lanlan_name="Lanlan",
        lang="zh",
        arguments={"action": "set", "key": "proactive.mode", "value": "normal"},
        raw_user_text="主动搭话切回正常模式",
        websocket=mgr.websocket,
        session_manager=sm,
    )
    assert acted is True
    assert prefs.settings["proactiveChatInterval"] == 15
    assert prefs.settings["proactiveVisionInterval"] == 10

    rows = await ledger.list_changes(limit=5)
    assert len(rows) == 1
    assert isinstance(rows[0]["old_value"], dict)
    assert rows[0]["old_value"]["proactiveChatInterval"] == 42
    assert rows[0]["old_value"]["proactiveVisionInterval"] == 27

    rb = await rollback_change(rows[0]["change_id"], lang="zh", session_manager=sm)
    assert rb["success"] is True
    assert prefs.settings["proactiveChatEnabled"] is False
    assert prefs.settings["proactiveChatInterval"] == 42
    assert prefs.settings["proactiveVisionInterval"] == 27

    # Also normal -> off only records the 10 touched bools so intervals edited while off stay intact.
    prefs.settings.clear()
    prefs.settings.update(PROACTIVE_PRESETS["normal"])
    prefs.settings["proactiveVisionEnabled"] = True
    _, acted2 = await execute_tool_call(
        lanlan_name="Lanlan",
        lang="zh",
        arguments={"action": "set", "key": "proactive.mode", "value": "off"},
        raw_user_text="关闭主动搭话",
        websocket=mgr.websocket,
        session_manager=sm,
    )
    assert acted2 is True
    latest = (await ledger.list_changes(limit=1))[0]
    assert isinstance(latest["old_value"], dict)
    assert "proactiveChatInterval" not in latest["old_value"]
    assert "proactiveVisionInterval" not in latest["old_value"]
    prefs.settings["proactiveChatInterval"] = 33
    rb2 = await rollback_change(latest["change_id"], lang="zh", session_manager=sm)
    assert rb2["success"] is True
    assert prefs.settings["proactiveChatEnabled"] is True
    assert prefs.settings["proactiveChatInterval"] == 33


@pytest.mark.asyncio
async def test_unset_conversation_settings_record_effective_defaults_and_rollback(isolated_env):
    """Never-saved conversation settings must record concrete runtime defaults instead of None."""
    prefs = isolated_env["prefs"]
    mgr = isolated_env["mgr"]
    sm = isolated_env["sm"]
    ledger = isolated_env["ledger"]

    # Empty persisted store: neither subtitleEnabled (default False) nor slopFilterEnabled (default True) exists yet.
    prefs.settings.clear()

    _, acted1 = await execute_tool_call(
        lanlan_name="Lanlan",
        lang="zh",
        arguments={"action": "set", "key": "subtitleEnabled", "value": True},
        raw_user_text="打开字幕",
        websocket=mgr.websocket,
        session_manager=sm,
    )
    assert acted1 is True
    sub_row = (await ledger.list_changes(limit=1))[0]
    assert sub_row["old_value"] is False
    assert sub_row["new_value"] is True

    rb1 = await rollback_change(sub_row["change_id"], lang="zh", session_manager=sm)
    assert rb1["success"] is True
    assert prefs.settings["subtitleEnabled"] is False

    _, acted2 = await execute_tool_call(
        lanlan_name="Lanlan",
        lang="zh",
        arguments={"action": "set", "key": "slopFilterEnabled", "value": False},
        raw_user_text="关闭反套话",
        websocket=mgr.websocket,
        session_manager=sm,
    )
    assert acted2 is True
    slop_row = (await ledger.list_changes(limit=1))[0]
    assert slop_row["old_value"] is True
    assert slop_row["new_value"] is False

    rb2 = await rollback_change(slop_row["change_id"], lang="zh", session_manager=sm)
    assert rb2["success"] is True
    assert prefs.settings["slopFilterEnabled"] is True

    # Defensive fallback: even a legacy ledger entry with old_value=None restores the concrete default.
    legacy = await ledger.record_change(
        lanlan_name="Lanlan",
        setting_key="mergeMessagesEnabled",
        target_scope="global",
        risk="low",
        via="tool",
        old_value=None,
        new_value=True,
    )
    prefs.settings["mergeMessagesEnabled"] = True
    rb_legacy = await rollback_change(legacy["change_id"], lang="zh", session_manager=sm)
    assert rb_legacy["success"] is True
    assert prefs.settings["mergeMessagesEnabled"] is False


@pytest.mark.asyncio
async def test_sidecar_returns_false_when_not_acted_or_callback_undelivered(isolated_env, monkeypatch):
    """Sidecar must NOT suppress TaskBrain when promised fails/invalid/unavailable or callback cannot be delivered."""
    sm = isolated_env["sm"]
    mgr = isolated_env["mgr"]

    # 1. Promised verdict with invalid/unresolvable action -> returns False.
    monkeypatch.setattr(
        sidecar,
        "_evaluate_turn_with_recognition_llm",
        AsyncMock(return_value={
            "verdict": "promised",
            "action": "set",
            "key": "nonexistent_setting_xyz",
            "value": True,
            "request": "改一个不存在的设置",
        }),
    )
    monkeypatch.setattr(parser, "extract_intent_with_llm", AsyncMock(return_value=None))
    handled_invalid = await check_turn_sidecar(
        lanlan_name="Lanlan",
        lang="zh",
        user_text="帮我改一下这个设置",
        reply_text="好的我帮你改一下设置",
        session_manager=sm,
    )
    assert handled_invalid is False

    # 2. Promised MEDIUM setting when websocket is unavailable -> card cannot be emitted -> returns False.
    mgr.websocket = None
    monkeypatch.setattr(
        sidecar,
        "_evaluate_turn_with_recognition_llm",
        AsyncMock(return_value={
            "verdict": "promised",
            "action": "set",
            "key": "autoMemoryRecallEnabled",
            "value": False,
            "request": "关闭记忆自动召回",
        }),
    )
    handled_unavail = await check_turn_sidecar(
        lanlan_name="Lanlan",
        lang="zh",
        user_text="关掉记忆自动召回",
        reply_text="好的我马上关掉记忆自动召回",
        session_manager=sm,
    )
    assert handled_unavail is False

    # 3. Denied / false_done / false_refusal with missing session manager (callback undelivered) -> returns False.
    monkeypatch.setattr(
        sidecar,
        "_evaluate_turn_with_recognition_llm",
        AsyncMock(return_value={
            "verdict": "promised",
            "action": "set",
            "key": "proactiveVisionEnabled",
            "value": False,
            "request": "关闭隐私模式",
        }),
    )
    handled_no_mgr = await check_turn_sidecar(
        lanlan_name="Lanlan",
        lang="zh",
        user_text="关掉隐私模式看看我屏幕",
        reply_text="好的我帮你关隐私模式",
        session_manager={},
    )
    assert handled_no_mgr is False

    monkeypatch.setattr(
        sidecar,
        "_evaluate_turn_with_recognition_llm",
        AsyncMock(return_value={
            "verdict": "false_done",
            "action": "set",
            "key": "subtitleEnabled",
            "request": "打开字幕",
        }),
    )
    assert await check_turn_sidecar(
        lanlan_name="Lanlan",
        lang="zh",
        user_text="把字幕打开",
        reply_text="已经打开字幕了",
        session_manager={},
    ) is False


@pytest.mark.asyncio
async def test_superseding_waiting_card_when_target_value_changes(isolated_env):
    """Requesting a different target value for the same setting replaces the waiting card and closes the old one."""
    mgr = isolated_env["mgr"]
    sm = isolated_env["sm"]

    # 1. Request voice A ("yui" -> "voice_warm").
    _, acted1 = await execute_tool_call(
        lanlan_name="Lanlan",
        lang="zh",
        arguments={"action": "set", "key": "character.voice_id", "value": "voice_warm"},
        raw_user_text="换成温暖声音",
        websocket=mgr.websocket,
        session_manager=sm,
    )
    assert acted1 is True
    row_a = cards.waiting_rows()[0]
    qid_a = row_a["question"]["id"]

    # 2. Repeat exact same target value -> deduplicates (WAITING, same card).
    _, acted_dup = await execute_tool_call(
        lanlan_name="Lanlan",
        lang="zh",
        arguments={"action": "set", "key": "character.voice_id", "value": "voice_warm"},
        raw_user_text="换成温暖声音",
        websocket=mgr.websocket,
        session_manager=sm,
    )
    assert acted_dup is True
    assert len(cards.waiting_rows()) == 1
    assert cards.waiting_rows()[0]["question"]["id"] == qid_a

    # 3. Request different target value ("yui") -> supersedes card A, closes A on WS, opens card B.
    _, acted_b = await execute_tool_call(
        lanlan_name="Lanlan",
        lang="zh",
        arguments={"action": "set", "key": "character.voice_id", "value": "yui"},
        raw_user_text="还是换成温柔女声吧",
        websocket=mgr.websocket,
        session_manager=sm,
    )
    assert acted_b is True
    assert len(cards.waiting_rows()) == 1
    row_b = cards.waiting_rows()[0]
    qid_b = row_b["question"]["id"]
    assert qid_b != qid_a
    # Old card must have received a closed frame over WS and be stale if answered.
    closed_frames = [f for f in mgr.websocket.frames if f.get("question") is None and f.get("question_id") == qid_a]
    assert len(closed_frames) == 1
    stale_a = await answer_card(row_a["task_id"], question_id=qid_a, choice="once", session_manager=sm)
    assert stale_a["success"] is False and stale_a["outcome"] == cards.STALE

    # Approving card B applies the new target value ("yui").
    ok_b = await answer_card(row_b["task_id"], question_id=qid_b, choice="once", session_manager=sm)
    assert ok_b["success"] is True and ok_b["outcome"] == cards.ACCEPTED


def test_parser_guards_undo_and_rename_on_get_and_interrogatives():
    """action='get' and interrogative questions must never be hijacked into undo or user.rename writes."""
    # action="get" asking how the user is called resolves to get user.rename, never set.
    r1 = parser.parse_deterministic(action="get", request="你平时叫我什么名字", key=None, value=None)
    assert r1 is not None and r1.action == "get" and r1.key == "user.rename"

    # action="get" mentioning undo must NOT become action="undo".
    r2 = parser.parse_deterministic(action="get", request="上次撤销了什么", key=None, value=None)
    assert r2 is None or r2.action != "undo"

    # Interrogative phrasing even under action="set" must NOT capture "什么名字" or "阿明吗" as rename value.
    assert parser.parse_deterministic(action="set", request="你平时叫我什么名字？", key=None, value=None) is None
    assert parser.parse_deterministic(action="set", request="what do you call me?", key=None, value=None) is None
    assert parser.parse_deterministic(action="set", request="以后可以叫我阿明吗？", key=None, value=None) is None

    # Legitimate rename & undo commands still parse deterministically.
    ok_rename = parser.parse_deterministic(action="set", request="以后叫我阿明", key=None, value=None)
    assert ok_rename is not None and ok_rename.action == "set" and ok_rename.key == "user.rename" and ok_rename.value == "阿明"
    ok_en = parser.parse_deterministic(action="set", request="call me Alice", key=None, value=None)
    assert ok_en is not None and ok_en.action == "set" and ok_en.key == "user.rename" and ok_en.value == "Alice"
    ok_undo = parser.parse_deterministic(action="set", request="把刚才改的改回去", key=None, value=None)
    assert ok_undo is not None and ok_undo.action == "undo"


@pytest.mark.asyncio
async def test_answer_card_catches_unexpected_apply_exception(isolated_env, monkeypatch):
    """Unexpected exceptions inside apply_approved_card must return FAILED + deliver callback instead of 500."""
    mgr = isolated_env["mgr"]
    sm = isolated_env["sm"]

    _, acted = await execute_tool_call(
        lanlan_name="Lanlan",
        lang="zh",
        arguments={"action": "set", "key": "autoMemoryRecallEnabled", "value": False},
        raw_user_text="关闭记忆自动召回",
        websocket=mgr.websocket,
        session_manager=sm,
    )
    assert acted is True
    row = cards.waiting_rows()[0]

    async def _raise_boom(*_args, **_kwargs):
        raise RuntimeError("unexpected storage crash")

    monkeypatch.setattr(service, "apply_approved_card", _raise_boom)
    res = await answer_card(row["task_id"], question_id=row["question"]["id"], choice="once", session_manager=sm)
    assert res["success"] is True
    assert res["status_code"] == 200
    assert res["outcome"] == cards.FAILED
    assert res["error"] == "RuntimeError"
    assert len(mgr.callbacks) == 1


@pytest.mark.asyncio
async def test_withdraw_expired_preserves_active_expiry_task_while_hiding_expired_card(isolated_env):
    """withdraw_expired() must not cancel an active expiry task so WS close + expired callback still fire."""
    mgr = isolated_env["mgr"]
    sm = isolated_env["sm"]

    # Create a card that is already past expires_at with an active expiry task scheduled.
    _, card = cards.create_card(
        lanlan_name="Lanlan",
        lang="zh",
        setting_key="autoMemoryRecallEnabled",
        risk="medium",
        via="tool",
        target_name="",
        target_value=False,
        old_value=True,
        restarts_session=False,
        clears_recent_history=False,
        conflict_warnings=[],
        diffs=[{"field": "autoMemoryRecallEnabled", "before": "开启", "after": "关闭"}],
        short_summary="记忆自动召回: 开启 -> 关闭",
        now=time.time() - cards.CARD_SECONDS + 0.05,
    )
    task = cards.schedule_expiry(card, session_manager=sm, websocket=mgr.websocket)
    assert task is not None
    # Simulate clock having reached expires_at right before _expire() wakes up.
    card.expires_at = time.time() - 0.01

    # withdraw_expired() with no explicit clock must NOT pop/cancel the card owned by the active task.
    assert cards.withdraw_expired() == []
    assert not task.cancelled()
    # Yet waiting_rows / card_frames_for / answer_card must NOT serve or accept the expired card.
    assert cards.waiting_rows() == []
    assert cards.card_frames_for("Lanlan") == []
    stale = await answer_card(card.task_id, question_id=card.question_id, choice="once", session_manager=sm)
    assert stale["success"] is False and stale["outcome"] == cards.STALE

    # Letting the active task finish delivers both the WS close frame and the expired callback.
    await task
    assert any(f.get("question") is None and f.get("question_id") == card.question_id for f in mgr.websocket.frames)
    assert len(mgr.callbacks) == 1


@pytest.mark.asyncio
async def test_ui_language_rollback_clears_override_when_previously_unset(isolated_env):
    """Rolling back ui.language when no manual override existed before must clear override back to None."""
    prefs = isolated_env["prefs"]
    mgr = isolated_env["mgr"]
    sm = isolated_env["sm"]
    ledger = isolated_env["ledger"]

    prefs.ui_language = None
    _, acted = await execute_tool_call(
        lanlan_name="Lanlan",
        lang="zh",
        arguments={"action": "set", "key": "ui.language", "value": "en"},
        raw_user_text="把界面语言改成英文",
        websocket=mgr.websocket,
        session_manager=sm,
    )
    assert acted is True
    row = cards.waiting_rows()[0]
    ans = await answer_card(row["task_id"], question_id=row["question"]["id"], choice="once", session_manager=sm)
    assert ans["success"] is True
    assert prefs.ui_language == "en"

    changes = await ledger.list_changes(limit=1)
    assert changes[0]["old_value"] is None
    assert changes[0]["new_value"] == "en"

    rb = await rollback_change(changes[0]["change_id"], lang="zh", session_manager=sm)
    assert rb["success"] is True
    assert prefs.ui_language is None
    assert isolated_env["broadcasts"][-1]["changed_keys"] == ["ui.language"]
    assert isinstance(isolated_env["broadcasts"][-1]["ui_language"], str)
    assert isolated_env["broadcasts"][-1]["ui_language"] != ""


@pytest.mark.asyncio
async def test_default_ledger_path_uses_real_config_manager_app_docs_dir(tmp_path, monkeypatch):
    """Default SelfSettingsLedger path must work against a real ConfigManager instance (app_docs_dir)."""
    from main_logic.self_settings import ledger as ledger_mod
    from utils.config_manager import ConfigManager

    monkeypatch.setenv("NEKO_STORAGE_SELECTED_ROOT", str(tmp_path))
    monkeypatch.setenv("NEKO_STORAGE_ANCHOR_ROOT", str(tmp_path))
    real_cm = ConfigManager()
    assert not hasattr(real_cm, "get_data_directory")
    assert Path(real_cm.app_docs_dir).resolve() == tmp_path.resolve()

    resolved = ledger_mod.default_ledger_path(real_cm)
    assert resolved == Path(real_cm.app_docs_dir) / ledger_mod.LEDGER_FILENAME

    monkeypatch.setattr(ledger_mod, "get_config_manager", lambda: real_cm)
    default_ledger = SelfSettingsLedger()
    assert default_ledger.resolve_db_path() == resolved
    rec = await default_ledger.record_change(
        lanlan_name="Lanlan",
        setting_key="subtitleEnabled",
        target_scope="global",
        risk="low",
        via="tool",
        old_value=False,
        new_value=True,
    )
    assert resolved.exists()
    loaded = await default_ledger.get_change(rec["change_id"])
    assert loaded is not None and loaded["setting_key"] == "subtitleEnabled"


@pytest.mark.asyncio
async def test_ui_language_rollback_compensates_on_character_sync_failure(isolated_env):
    """If character sync fails during ui.language rollback to None, restore previous override and keep ledger applied."""
    prefs = isolated_env["prefs"]
    mgr = isolated_env["mgr"]
    sm = isolated_env["sm"]
    ledger = isolated_env["ledger"]

    prefs.ui_language = None
    _, acted = await execute_tool_call(
        lanlan_name="Lanlan",
        lang="zh",
        arguments={"action": "set", "key": "ui.language", "value": "en"},
        raw_user_text="把界面语言改成英文",
        websocket=mgr.websocket,
        session_manager=sm,
    )
    assert acted is True
    row = cards.waiting_rows()[0]
    ans = await answer_card(row["task_id"], question_id=row["question"]["id"], choice="once", session_manager=sm)
    assert ans["success"] is True
    assert prefs.ui_language == "en"
    change_id = (await ledger.list_changes(limit=1))[0]["change_id"]

    # Case 1: apply_character_language_preference raises -> compensate override back to "en" & keep status="applied".
    async def _raise_sync(_name: str, _lang: str):
        raise RuntimeError("memory_server unreachable")

    configure_host(apply_character_language_preference=_raise_sync)
    rb_exc = await rollback_change(change_id, lang="zh", session_manager=sm)
    assert rb_exc["success"] is False
    assert rb_exc["status_code"] == 500
    assert prefs.ui_language == "en"
    rec1 = await ledger.get_change(change_id)
    assert rec1 is not None and rec1["status"] == "applied"

    # Case 2: apply_character_language_preference returns failure dict -> compensate override back to "en".
    async def _fail_sync(_name: str, _lang: str):
        return {"success": False, "error": "sync_rejected"}

    configure_host(apply_character_language_preference=_fail_sync)
    rb_fail = await rollback_change(change_id, lang="zh", session_manager=sm)
    assert rb_fail["success"] is False
    assert rb_fail["code"] == "sync_rejected"
    assert prefs.ui_language == "en"
    rec2 = await ledger.get_change(change_id)
    assert rec2 is not None and rec2["status"] == "applied"


@pytest.mark.asyncio
async def test_targeted_undo_resolves_named_setting_instead_of_reverting_unrelated_latest(isolated_env):
    """Named undo requests must target the named key rather than reverting a newer unrelated key."""
    prefs = isolated_env["prefs"]
    mgr = isolated_env["mgr"]
    sm = isolated_env["sm"]

    # Deterministic parser unit checks for targeted vs generic vs ambiguous undo phrases.
    p_zh = parser.parse_deterministic(action="undo", request="把字幕改回去", key=None, value=None)
    assert p_zh is not None and p_zh.action == "undo" and p_zh.key == "subtitleEnabled"
    p_en = parser.parse_deterministic(action="undo", request="undo the subtitle change", key=None, value=None)
    assert p_en is not None and p_en.action == "undo" and p_en.key == "subtitleEnabled"
    p_set_undo = parser.parse_deterministic(action="set", request="把字幕改回去", key=None, value=None)
    assert p_set_undo is not None and p_set_undo.action == "undo" and p_set_undo.key == "subtitleEnabled"
    p_voice = parser.parse_deterministic(action="undo", request="把音色改回去", key=None, value=None)
    assert p_voice is not None and p_voice.action == "undo" and p_voice.key == "character.voice_id"
    p_generic_zh = parser.parse_deterministic(action="undo", request="把刚才那个改回去", key=None, value=None)
    assert p_generic_zh is not None and p_generic_zh.action == "undo" and p_generic_zh.key is None
    p_generic_en = parser.parse_deterministic(action="undo", request="undo that", key=None, value=None)
    assert p_generic_en is not None and p_generic_en.action == "undo" and p_generic_en.key is None
    # Unrecognized named setting must return None so LLM parser resolves it rather than undoing unrelated latest.
    assert parser.parse_deterministic(action="undo", request="undo the mysterious theme tweak", key=None, value=None) is None
    assert parser.parse_deterministic(action="undo", request="undo unknown", key="unknown_key", value=None) is None

    # End-to-end: change subtitleEnabled first, then focusModeEnabled second; targeted undo reverts ONLY subtitleEnabled.
    prefs.settings["subtitleEnabled"] = False
    prefs.settings["focusModeEnabled"] = False
    _, acted1 = await execute_tool_call(
        lanlan_name="Lanlan",
        lang="zh",
        arguments={"action": "set", "key": "subtitleEnabled", "value": True},
        raw_user_text="打开字幕",
        websocket=mgr.websocket,
        session_manager=sm,
    )
    assert acted1 is True
    _, acted2 = await execute_tool_call(
        lanlan_name="Lanlan",
        lang="zh",
        arguments={"action": "set", "key": "focusModeEnabled", "value": True},
        raw_user_text="开启专注模式",
        websocket=mgr.websocket,
        session_manager=sm,
    )
    assert acted2 is True
    assert prefs.settings["subtitleEnabled"] is True
    assert prefs.settings["focusModeEnabled"] is True

    _, undo_acted = await execute_tool_call(
        lanlan_name="Lanlan",
        lang="zh",
        arguments={"action": "undo", "request": "把字幕改回去"},
        raw_user_text="把字幕改回去",
        websocket=mgr.websocket,
        session_manager=sm,
    )
    assert undo_acted is True
    assert prefs.settings["subtitleEnabled"] is False
    assert prefs.settings["focusModeEnabled"] is True


@pytest.mark.asyncio
async def test_sidecar_discards_stale_write_after_newer_tool_write(isolated_env, monkeypatch):
    """A slow sidecar from turn 1 must discard its write when turn 2 modifies settings via tool."""
    prefs = isolated_env["prefs"]
    mgr = isolated_env["mgr"]
    sm = isolated_env["sm"]
    ledger = isolated_env["ledger"]

    prefs.settings["subtitleEnabled"] = False
    eval_started = asyncio.Event()
    eval_release = asyncio.Event()

    async def _slow_eval(*, user_text: str, reply_text: str, config_manager=None):
        del user_text, reply_text, config_manager
        eval_started.set()
        await eval_release.wait()
        return {
            "verdict": "promised",
            "action": "set",
            "key": "subtitleEnabled",
            "value": True,
            "request": "打开字幕",
        }

    monkeypatch.setattr(sidecar, "_evaluate_turn_with_recognition_llm", _slow_eval)

    # Start slow turn-1 sidecar aiming to set subtitleEnabled=True.
    sidecar_task = asyncio.create_task(
        check_turn_sidecar(
            lanlan_name="Lanlan",
            lang="zh",
            user_text="帮我把字幕打开",
            reply_text="好的，马上打开字幕",
            session_manager=sm,
        )
    )
    await asyncio.wait_for(eval_started.wait(), timeout=2.0)

    # Turn 2 changes settings via tool (e.g. explicitly keeping subtitleEnabled=False / changing focusModeEnabled).
    _, acted = await execute_tool_call(
        lanlan_name="Lanlan",
        lang="zh",
        arguments={"action": "set", "key": "focusModeEnabled", "value": True},
        raw_user_text="打开专注模式",
        websocket=mgr.websocket,
        session_manager=sm,
    )
    assert acted is True

    # Now turn-1 sidecar finishes: it MUST detect staleness and discard without overwriting subtitleEnabled.
    eval_release.set()
    handled = await sidecar_task
    assert handled is False
    assert prefs.settings["subtitleEnabled"] is False
    changes = await ledger.list_changes(limit=10)
    assert all(c["via"] != "sidecar" for c in changes)


# ---------------------------------------------------------------------------
# CodeRabbit review regression tests (Major + Minor batch)
# ---------------------------------------------------------------------------


def test_registry_int_large_digit_string_returns_out_of_range():
    """Oversized integer strings (>4300 digits) must return int_out_of_range without raising ValueError."""
    spec = resolve_setting_spec("proactiveChatInterval")
    assert spec is not None
    ok, val, err = validate_and_coerce_value(spec, "9" * 4301)
    assert ok is False
    assert val is None
    assert err == "int_out_of_range"
    ok_zero, val_zero, err_zero = validate_and_coerce_value(spec, "0" * 5000)
    assert ok_zero is False
    assert val_zero is None
    assert err_zero == "int_out_of_range"
    ok_padded, val_padded, err_padded = validate_and_coerce_value(spec, "000000000000030s")
    assert ok_padded is True
    assert val_padded == 30
    assert err_padded == ""


def test_parser_word_boundaries_negation_interval_precedence_and_explicit_key():
    """Verify ES/PT word boundaries, negated enables, interval precedence, and explicit key scoping."""
    # Spanish / Portuguese enable vs disable word boundaries.
    p_es_on = parser.parse_deterministic(action="set", request="Activa los subtítulos", key=None, value=None)
    assert p_es_on is not None and p_es_on.key == "subtitleEnabled" and p_es_on.value is True
    p_es_off = parser.parse_deterministic(action="set", request="Desactiva los subtítulos", key=None, value=None)
    assert p_es_off is not None and p_es_off.key == "subtitleEnabled" and p_es_off.value is False
    p_pt_on = parser.parse_deterministic(action="set", request="Ativa as legendas", key=None, value=None)
    assert p_pt_on is not None and p_pt_on.key == "subtitleEnabled" and p_pt_on.value is True
    p_pt_off = parser.parse_deterministic(action="set", request="Desativa as legendas", key=None, value=None)
    assert p_pt_off is not None and p_pt_off.key == "subtitleEnabled" and p_pt_off.value is False

    # Negated enable phrases must never resolve to subtitleEnabled=True.
    for negated in ("不要打开字幕", "别打开字幕", "don't turn on subtitles", "do not enable subtitles"):
        res = parser.parse_deterministic(action="set", request=negated, key=None, value=None)
        assert res is None or res.value is not True, f"Negated phrase wrongly enabled: {negated!r} -> {res}"
    p_pos = parser.parse_deterministic(action="set", request="打开字幕", key=None, value=None)
    assert p_pos is not None and p_pos.key == "subtitleEnabled" and p_pos.value is True

    # Interval patterns match BEFORE boolean patterns for undo, get, and set.
    p_undo_interval = parser.parse_deterministic(action="undo", request="撤销视觉搭话间隔", key=None, value=None)
    assert p_undo_interval is not None and p_undo_interval.action == "undo" and p_undo_interval.key == "proactiveVisionInterval"
    p_get_interval = parser.parse_deterministic(action="get", request="视觉搭话间隔", key=None, value=None)
    assert p_get_interval is not None and p_get_interval.action == "get" and p_get_interval.key == "proactiveVisionInterval"
    p_set_interval = parser.parse_deterministic(action="set", request="把视觉搭话间隔设为30秒", key=None, value=None)
    assert p_set_interval is not None and p_set_interval.key == "proactiveVisionInterval" and p_set_interval.value == "30"
    # Phrase mentioning vision interval without number must NOT fall through to boolean toggle.
    p_no_num = parser.parse_deterministic(action="set", request="打开视觉搭话间隔", key=None, value=None)
    assert p_no_num is None
    # Vision proactive chat toggle without interval still hits proactiveVisionChatEnabled.
    p_vision_off = parser.parse_deterministic(action="set", request="关掉视觉搭话", key=None, value=None)
    assert p_vision_off is not None and p_vision_off.key == "proactiveVisionChatEnabled" and p_vision_off.value is False

    # Structured writable key without value must NEVER hijack another setting key mentioned in text.
    p_scoped = parser.parse_deterministic(
        action="set",
        request="保持字幕不变，把降噪关闭",
        key="noiseReductionEnabled",
        value=None,
    )
    assert p_scoped is not None
    assert p_scoped.key == "noiseReductionEnabled"
    assert p_scoped.value is False


@pytest.mark.asyncio
async def test_parser_llm_guards_get_action_explicit_key_and_unrecognized_undo(monkeypatch):
    """LLM fallback must preserve caller action='get', enforce explicit writable keys, and reject undo(key=None)."""
    import utils.llm_client as llm_client_mod

    llm_outputs: list[str] = []

    class _FakeLLM:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def ainvoke(self, _messages):
            return SimpleNamespace(content=llm_outputs.pop(0))

    async def _fake_create_llm(*_args, **_kwargs):
        return _FakeLLM()

    class _FakeCM:
        async def aget_model_api_config(self, _tier):
            return {"model": "fake-mini", "api_key": "k", "base_url": "http://example.invalid"}

    monkeypatch.setattr(llm_client_mod, "create_chat_llm_async", _fake_create_llm)
    cm = _FakeCM()

    # 1. Caller action='get' must stay 'get' with value=None even if model tries to emit 'set'.
    llm_outputs.append('{"action": "set", "key": "subtitleEnabled", "value": true, "confidence": 0.95}')
    res_get = await parser.extract_intent_with_llm(
        action="get",
        request="字幕开了吗",
        key=None,
        value=None,
        config_manager=cm,
    )
    assert res_get is not None
    assert res_get.action == "get"
    assert res_get.key == "subtitleEnabled"
    assert res_get.value is None

    # 2. Unrecognized target for undo must return None (never undo(key=None)).
    llm_outputs.append('{"action": "undo", "key": "nonexistent_setting", "value": null, "confidence": 0.9}')
    res_undo = await parser.extract_intent_with_llm(
        action="undo",
        request="undo the mystery tweak",
        key=None,
        value=None,
        config_manager=cm,
    )
    assert res_undo is None

    # 3. Caller passed valid writable key: reject mismatched key returned by LLM.
    llm_outputs.append('{"action": "set", "key": "subtitleEnabled", "value": false, "confidence": 0.9}')
    res_mismatch = await parser.extract_intent_with_llm(
        action="set",
        request="保持字幕不变，把降噪关闭",
        key="noiseReductionEnabled",
        value=None,
        config_manager=cm,
    )
    assert res_mismatch is None


@pytest.mark.asyncio
async def test_ledger_atomic_record_change_with_reverts_change_id(tmp_path):
    """Recording a rollback with reverts_change_id must atomically insert and mark reverted, rejecting duplicates."""
    db_path = tmp_path / "atomic_ledger.db"
    led = SelfSettingsLedger(db_path=db_path)

    orig = await led.record_change(
        lanlan_name="Lanlan",
        setting_key="subtitleEnabled",
        target_scope="global",
        risk="low",
        via="tool",
        old_value=False,
        new_value=True,
    )
    rb = await led.record_change(
        lanlan_name="Lanlan",
        setting_key="subtitleEnabled",
        target_scope="global",
        risk="low",
        via="rollback",
        old_value=True,
        new_value=False,
        reverts_change_id=orig["change_id"],
    )
    refreshed_orig = await led.get_change(orig["change_id"])
    assert refreshed_orig is not None
    assert refreshed_orig["status"] == "reverted"
    assert refreshed_orig["reverted_by_change_id"] == rb["change_id"]

    # Second rollback referencing the already-reverted target must fail and insert NO orphan row.
    with pytest.raises(RuntimeError, match="revert_target_not_applied"):
        await led.record_change(
            lanlan_name="Lanlan",
            setting_key="subtitleEnabled",
            target_scope="global",
            risk="low",
            via="rollback",
            old_value=True,
            new_value=False,
            reverts_change_id=orig["change_id"],
        )
    all_rows = await led.list_changes(limit=20)
    assert len(all_rows) == 2


@pytest.mark.asyncio
async def test_persona_preset_init_one_failure_preserves_recent_history(isolated_env):
    """If init_one raises during persona_preset apply, characters roll back and recent.json is never cleared."""
    cm = isolated_env["cm"]
    sm = isolated_env["sm"]
    clear_calls: list[str] = []

    async def _failing_init_one(_name, **_kwargs):
        raise RuntimeError("init_one boom")

    async def _spy_clear(_cm, name):
        clear_calls.append(name)

    configure_host(
        get_config_manager=lambda: cm,
        get_session_manager=lambda: sm,
        get_init_one_catgirl=lambda: _failing_init_one,
        clear_character_recent_history=_spy_clear,
    )
    from utils.persona_presets import list_persona_presets

    valid_preset_id = list_persona_presets()[0]["preset_id"]
    spec = resolve_setting_spec("character.persona_preset")
    assert spec is not None
    res = await service._apply_setting_mutation(
        spec,
        valid_preset_id,
        lanlan_name="Lanlan",
        lang="zh",
        via="tool",
        session_manager=sm,
    )
    assert res["success"] is False
    assert res["error"] == "persona_preset_apply_failed"
    assert clear_calls == []
    # Characters must have been restored without persona_override.
    saved_chars = await cm.aload_characters()
    assert "_reserved" not in saved_chars["猫娘"]["Lanlan"] or "persona_override" not in saved_chars["猫娘"]["Lanlan"].get("_reserved", {})


@pytest.mark.asyncio
async def test_conversation_and_ui_language_record_ledger_before_slow_broadcast(isolated_env, monkeypatch):
    """Ledger entries must be committed inside the lock before slow WS broadcast runs."""
    ledger = isolated_env["ledger"]
    sm = isolated_env["sm"]
    broadcast_order: list[tuple[str, int]] = []

    async def _spy_notify(revision: int, changed_keys: list[str], *, ui_language: str | None = None):
        del revision, ui_language
        rows = await ledger.list_changes(limit=20)
        broadcast_order.append((changed_keys[0], len(rows)))

    monkeypatch.setattr(service, "_notify_settings_changed", _spy_notify)

    spec_sub = resolve_setting_spec("subtitleEnabled")
    assert spec_sub is not None
    res_sub = await service._apply_setting_mutation(
        spec_sub,
        True,
        lanlan_name="Lanlan",
        lang="zh",
        via="tool",
        session_manager=sm,
        ledger=ledger,
    )
    assert res_sub["success"] is True
    assert broadcast_order[-1] == ("subtitleEnabled", 1)

    spec_ui = resolve_setting_spec("ui.language")
    assert spec_ui is not None
    res_ui = await service._apply_setting_mutation(
        spec_ui,
        "ja",
        lanlan_name="Lanlan",
        lang="zh",
        via="tool",
        session_manager=sm,
        ledger=ledger,
    )
    assert res_ui["success"] is True
    assert broadcast_order[-1] == ("ui.language", 2)


@pytest.mark.asyncio
async def test_rollback_conflict_rereads_fresh_value_and_ui_language_compares_raw_override(isolated_env, monkeypatch):
    """CAS conflict in rollback_change must return fresh current_value, and ui.language must compare raw_override."""
    prefs = isolated_env["prefs"]
    ledger = isolated_env["ledger"]
    sm = isolated_env["sm"]

    # 1. ui.language _extract_comparable_current_value always returns raw_override (even when expected_value != None).
    ui_spec = resolve_setting_spec("ui.language")
    assert ui_spec is not None
    assert service._extract_comparable_current_value(
        ui_spec,
        {"value": "ja", "raw_override": None},
        "ja",
    ) is None

    # 2. Simulate concurrent CAS drift between initial read and write inside rollback_change.
    prefs.settings["proactiveChatInterval"] = 15
    rec = await ledger.record_change(
        lanlan_name="Lanlan",
        setting_key="proactiveChatInterval",
        target_scope="global",
        risk="low",
        via="tool",
        old_value=15,
        new_value=30,
    )
    prefs.settings["proactiveChatInterval"] = 30

    orig_apply = service._apply_setting_mutation

    async def _drifting_apply(*args, **kwargs):
        del args, kwargs
        prefs.settings["proactiveChatInterval"] = 77
        return {"success": False, "drifted": True}

    monkeypatch.setattr(service, "_apply_setting_mutation", _drifting_apply)
    rb = await service.rollback_change(rec["change_id"], force=False, session_manager=sm, ledger=ledger)
    monkeypatch.setattr(service, "_apply_setting_mutation", orig_apply)
    assert rb["success"] is False
    assert rb["status_code"] == 409
    assert rb["code"] == "setting_drifted"
    assert rb["current_value"] == 77
    assert rb["expected_value"] == 30


def test_cards_create_card_supersedes_on_cas_or_rollback_change_id_mismatch():
    """Pending card reuse requires matching target_value, cas_revision, cas_hash, and rollback_change_id."""
    cards.reset_for_tests()
    try:
        outcome1, c1 = cards.create_card(
            lanlan_name="Lanlan",
            lang="zh",
            setting_key="autoMemoryRecallEnabled",
            risk="medium",
            via="tool",
            target_name="",
            target_value=False,
            old_value=True,
            restarts_session=False,
            clears_recent_history=False,
            conflict_warnings=[],
            diffs=[{"field": "autoMemoryRecallEnabled", "before": "on", "after": "off"}],
            short_summary="s1",
            cas_revision=1,
            cas_hash=None,
            rollback_change_id=None,
        )
        assert outcome1 == cards.ASKED

        # Identical baseline -> WAITING reuse.
        outcome2, c2 = cards.create_card(
            lanlan_name="Lanlan",
            lang="zh",
            setting_key="autoMemoryRecallEnabled",
            risk="medium",
            via="tool",
            target_name="",
            target_value=False,
            old_value=True,
            restarts_session=False,
            clears_recent_history=False,
            conflict_warnings=[],
            diffs=[{"field": "autoMemoryRecallEnabled", "before": "on", "after": "off"}],
            short_summary="s1",
            cas_revision=1,
            cas_hash=None,
            rollback_change_id=None,
        )
        assert outcome2 == cards.WAITING
        assert c2.question_id == c1.question_id

        # Changed cas_revision -> supersede and issue fresh card.
        outcome3, c3 = cards.create_card(
            lanlan_name="Lanlan",
            lang="zh",
            setting_key="autoMemoryRecallEnabled",
            risk="medium",
            via="tool",
            target_name="",
            target_value=False,
            old_value=True,
            restarts_session=False,
            clears_recent_history=False,
            conflict_warnings=[],
            diffs=[{"field": "autoMemoryRecallEnabled", "before": "on", "after": "off"}],
            short_summary="s2",
            cas_revision=2,
            cas_hash=None,
            rollback_change_id=None,
        )
        assert outcome3 == cards.ASKED
        assert c3.question_id != c1.question_id
        assert c1.question_id in c3.superseded_question_ids

        # Changed rollback_change_id -> supersede and issue fresh card.
        outcome4, c4 = cards.create_card(
            lanlan_name="Lanlan",
            lang="zh",
            setting_key="autoMemoryRecallEnabled",
            risk="medium",
            via="rollback",
            target_name="",
            target_value=False,
            old_value=True,
            restarts_session=False,
            clears_recent_history=False,
            conflict_warnings=[],
            diffs=[{"field": "autoMemoryRecallEnabled", "before": "on", "after": "off"}],
            short_summary="s3",
            cas_revision=2,
            cas_hash=None,
            rollback_change_id="sc-1234",
        )
        assert outcome4 == cards.ASKED
        assert c4.question_id != c3.question_id
        assert c3.question_id in c4.superseded_question_ids
    finally:
        cards.reset_for_tests()


@pytest.mark.asyncio
async def test_sidecar_false_refusal_non_writable_and_interface_language_prefilter(isolated_env, monkeypatch):
    """Sidecar must not mark non-writable false_refusal handled, must drop unused imports, and match app interface."""
    assert not hasattr(sidecar, "bump_turn_generation")
    assert not hasattr(sidecar, "current_turn_generation")

    assert sidecar.looks_like_self_settings_turn("Switch the app interface to Spanish", "Sure") is True
    assert sidecar.looks_like_self_settings_turn("Change the TypeScript interface to add a field", "Done") is False

    async def _eval_non_writable(*, user_text: str, reply_text: str, config_manager=None):
        del user_text, reply_text, config_manager
        return {"verdict": "false_refusal", "action": "set", "key": "api_keys", "value": None}

    monkeypatch.setattr(sidecar, "_evaluate_turn_with_recognition_llm", _eval_non_writable)
    handled = await check_turn_sidecar(
        lanlan_name="Lanlan",
        lang="en",
        user_text="Change my API key setting",
        reply_text="I cannot change that",
        session_manager=isolated_env["sm"],
    )
    assert handled is False


def test_visit_ui_location_label_points_to_visits_section():
    """UI_LOCATION_LABELS['visit'] must point to the Visits section broadly rather than only Allow Visits."""
    from config.prompts.prompts_self_settings import UI_LOCATION_LABELS

    visit_labels = UI_LOCATION_LABELS["visit"]
    assert set(visit_labels.keys()) == {"zh", "zh-TW", "en", "ja", "ko", "ru", "es", "pt"}
    assert "允许串门" not in visit_labels["zh"]
    assert "Allow Visits" not in visit_labels["en"]
    assert "Visits" in visit_labels["en"]
    assert "串门" in visit_labels["zh"]



