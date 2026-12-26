# -*- coding: utf-8 -*-
"""Comprehensive unit and integration tests for the v5.2 self-settings core engine."""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
from pathlib import Path
import threading
from types import SimpleNamespace
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from config import AUTOSTART_CSRF_TOKEN
from config.prompts import prompts_self_settings as pss
from main_logic.self_settings import (
    ConflictChecker,
    ExtractedIntent,
    PROACTIVE_WRITABLE_FIELDS,
    RiskTier,
    SELF_SETTINGS_EXTRACTOR_INPUT_MAX_TOKENS,
    SELF_SETTINGS_EXTRACTOR_OUTPUT_MAX_TOKENS,
    SELF_SETTINGS_EXTRACTOR_TIMEOUT_SECONDS,
    SETTING_SPECS,
    SelfSettingsLedger,
    WRITABLE_CONVERSATION_SETTING_KEYS,
    build_tool_definition,
    cards,
    configure_host,
    execute_tool_call,
    extract_fast_path,
    extract_intent_with_llm,
    extract_self_settings_intent,
    extractor,
    ledger as ledger_mod,
    parse_strict_seconds,
    resolve_exact_canonical_key,
    resolve_setting_spec,
    rollback_change,
    service,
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
    ConflictSeverity,
)
from main_logic.self_settings.registry import validate_and_coerce_value, value_matches
from main_routers import proactive_router
from main_routers import self_settings_router
from utils.tokenize import count_tokens

pytestmark = pytest.mark.unit

LANGUAGES = ("zh", "zh-TW", "en", "ja", "ko", "ru", "es", "pt")
REPO_ROOT = Path(__file__).resolve().parents[2]


class _FakeWebSocket:
    """In-memory WebSocket double capturing JSON frames."""

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    async def send_json(self, payload: dict[str, Any]) -> None:
        self.sent.append(copy.deepcopy(payload))


class _FakeManager:
    """Minimal session manager double for service and card tests."""

    def __init__(self, character_name: str = "Lanlan", *, lang: str = "zh-CN") -> None:
        self.lanlan_name = character_name
        self.user_language = lang
        self.websocket = _FakeWebSocket()
        self.is_active = False
        self.is_starting = False
        self.session: Any = None
        self.callbacks: list[dict[str, Any]] = []
        self.ended_calls: list[dict[str, Any]] = []
        self._reload_pending = False

    def submit_proactive_callback(self, payload: dict[str, Any]) -> None:
        self.callbacks.append(copy.deepcopy(payload))

    async def end_session(self, **kwargs: Any) -> None:
        self.ended_calls.append(kwargs)
        self.is_active = False
        self.session = None

    def set_user_language(self, lang: str) -> None:
        self.user_language = lang


class _FakeConfigManager:
    """Isolated in-memory ConfigManager stub backed by a temporary directory."""

    def __init__(self, root: Path) -> None:
        self.app_docs_dir = root
        self.memory_dir = root / "memory"
        self.memory_dir.mkdir(parents=True, exist_ok=True)
        self.characters: dict[str, Any] = {
            "\u4e3b\u4eba": {"\u6863\u6848\u540d": "XiaoMing", "\u7231\u597d": "cats"},
            "\u5f53\u524d\u732b\u5a18": "Lanlan",
            "\u732b\u5a18": {
                "Lanlan": {
                    "\u6863\u6848\u540d": "Lanlan",
                    "_reserved": {"voice_id": "voice-default"},
                }
            },
        }
        self.valid_voices: set[str] = {"voice-default", "voice-warm", "voice-gentle"}
        self.voices_catalog: dict[str, dict[str, Any]] = {
            "voice-default": {"name": "Default Voice"},
            "voice-warm": {"name": "Warm Voice"},
            "voice-gentle": {"name": "Gentle Voice"},
        }
        self.recognition_cfg: dict[str, Any] = {
            "model": "test-rec-model",
            "base_url": "https://example.invalid/v1",
            "api_key": "sk-test",
            "provider_type": "openai",
        }

    async def aload_characters(self, *, require_authoritative=False, allow_missing_default=True) -> dict[str, Any]:
        return copy.deepcopy(self.characters)

    async def asave_characters(self, data: dict[str, Any]) -> None:
        self.characters = copy.deepcopy(data)

    def get_voices_for_current_api(self, *, for_listing: bool = False) -> dict[str, dict[str, Any]]:
        del for_listing
        return copy.deepcopy(self.voices_catalog)

    def validate_voice_id(self, voice_id: str) -> bool:
        return voice_id in self.valid_voices

    def voice_id_to_storage_value(self, voice_id: str) -> str:
        return voice_id

    async def aget_core_config(self) -> dict[str, Any]:
        return {"CORE_API_TYPE": "openai"}

    async def aget_model_api_config(self, tier: str) -> dict[str, Any]:
        assert tier == "recognition"
        return dict(self.recognition_cfg)


class _FakePrefsState:
    """In-memory versioned conversation settings and UI language store."""

    def __init__(self) -> None:
        self.revision = 1
        self.settings: dict[str, Any] = {
            "proactiveChatEnabled": True,
            "proactiveVisionEnabled": True,
            "proactiveVisionChatEnabled": True,
            "proactiveChatInterval": 15,
            "proactiveVisionInterval": 10,
            "subtitleEnabled": False,
            "focusModeEnabled": False,
            "noiseReductionEnabled": True,
            "independentAsrEnabled": False,
            "independentAsrProviderPreference": "auto",
            "autoMemoryRecallEnabled": True,
        }
        self.audit_origins: list[str] = []
        self.ui_language: str | None = None
        self.screenshot_local_save = False

    def snapshot(self) -> SimpleNamespace:
        return SimpleNamespace(revision=self.revision, settings=dict(self.settings))

    def save_versioned(
        self,
        fields: dict[str, Any],
        *,
        expected_revision: int | None = None,
        audit_origin: str = "user",
    ) -> SimpleNamespace:
        if expected_revision is not None and expected_revision != self.revision:
            return SimpleNamespace(
                success=False,
                conflict=True,
                previous=self.snapshot(),
                snapshot=self.snapshot(),
            )
        prev = self.snapshot()
        self.settings.update(fields)
        self.revision += 1
        self.audit_origins.append(audit_origin)
        return SimpleNamespace(
            success=True,
            conflict=False,
            previous=prev,
            snapshot=self.snapshot(),
        )


@pytest.fixture
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Provide an isolated self-settings runtime with fake prefs, ledger, manager, and hooks."""
    cards.reset_for_tests()
    service.reset_host_for_tests()
    cm = _FakeConfigManager(tmp_path)
    prefs = _FakePrefsState()
    mgr = _FakeManager("Lanlan")
    sm = {"Lanlan": mgr}
    test_ledger = SelfSettingsLedger(tmp_path / "self_settings_ledger.db")
    ledger_mod.set_default_ledger(test_ledger)

    broadcasts: list[dict[str, Any]] = []
    noise_calls: list[bool] = []
    char_langs: dict[str, str] = {"Lanlan": "zh-CN"}
    init_calls: list[tuple[str, dict[str, Any]]] = []
    reload_data_calls: list[bool] = []
    voice_refresh_calls: list[dict[str, Any]] = []
    ui_lang_lock = asyncio.Lock()

    async def _fake_aload_snap():
        return prefs.snapshot()

    async def _fake_aload_ui_lang():
        return prefs.ui_language

    async def _fake_asave_ui_lang(lang: str | None) -> bool:
        prefs.ui_language = lang
        return True

    async def _fake_broadcast(
        revision: int,
        changed_keys: list[str],
        ui_language: str | None = None,
        ui_language_revision: int | None = None,
    ) -> None:
        broadcasts.append({
            "revision": revision,
            "changed_keys": list(changed_keys),
            "ui_language": ui_language,
            "ui_language_revision": ui_language_revision,
        })

    async def _fake_apply_nr(enabled: bool) -> None:
        noise_calls.append(enabled)

    async def _fake_apply_char_lang(name: str, language: str) -> dict[str, Any]:
        prev = char_langs.get(name, "zh-CN")
        char_langs[name] = language
        return {"success": True, "language": language, "previous_language": prev}

    async def _fake_read_char_lang(name: str) -> str | None:
        return char_langs.get(name)

    async def _fake_persist_ui_lang(normalized: str) -> dict[str, Any]:
        prefs.ui_language = normalized
        char_langs["Lanlan"] = normalized
        return {"success": True, "language": normalized}

    async def _fake_init_one(name: str, **kwargs: Any) -> None:
        init_calls.append((name, dict(kwargs)))
        new_mgr = _FakeManager(name)
        if kwargs.get("reload_pending"):
            new_mgr._reload_pending = True
            new_mgr.websocket = None
        sm[name] = new_mgr

    async def _fake_init_char_data() -> None:
        reload_data_calls.append(True)

    async def _fake_refresh_voice(
        name: str,
        session_manager: dict[str, Any],
        is_current: bool,
        old_voice: str,
        new_voice: str,
        *,
        cleared: bool = False,
    ) -> dict[str, Any]:
        del session_manager
        voice_refresh_calls.append({
            "name": name,
            "is_current": is_current,
            "old_voice": old_voice,
            "new_voice": new_voice,
            "cleared": cleared,
        })
        return {"success": True}

    monkeypatch.setattr(service, "aload_global_conversation_settings_snapshot", _fake_aload_snap)
    monkeypatch.setattr(service, "save_global_conversation_settings_versioned", prefs.save_versioned)
    monkeypatch.setattr(service, "aload_ui_language_override", _fake_aload_ui_lang)
    monkeypatch.setattr(service, "asave_ui_language_override", _fake_asave_ui_lang)
    monkeypatch.setattr(service, "is_local_save_enabled", lambda: prefs.screenshot_local_save)
    monkeypatch.setattr(
        service,
        "set_local_save_enabled",
        lambda val: setattr(prefs, "screenshot_local_save", bool(val)),
    )
    monkeypatch.setattr(service, "is_remote_backend_deployment", lambda: False)
    monkeypatch.setattr(service, "get_global_language_full", lambda: "zh-CN")

    from utils import chat_avatar_connections

    monkeypatch.setattr(
        chat_avatar_connections,
        "notify_conversation_settings_changed",
        _fake_broadcast,
        raising=False,
    )

    configure_host(
        get_config_manager=lambda: cm,
        get_session_manager=lambda: sm,
        get_init_one_catgirl=lambda: _fake_init_one,
        get_initialize_character_data=lambda: _fake_init_char_data,
        apply_noise_reduction_if_current=_fake_apply_nr,
        ui_language_sync_lock=lambda: ui_lang_lock,
        persist_ui_language_and_sync=_fake_persist_ui_lang,
        apply_character_language_preference=_fake_apply_char_lang,
        read_character_language_preference=_fake_read_char_lang,
        refresh_character_voice=_fake_refresh_voice,
        is_voice_session_starting=lambda _n, _c, _sm: False,
    )

    yield {
        "cm": cm,
        "prefs": prefs,
        "mgr": mgr,
        "sm": sm,
        "ledger": test_ledger,
        "broadcasts": broadcasts,
        "noise_calls": noise_calls,
        "char_langs": char_langs,
        "init_calls": init_calls,
        "reload_data_calls": reload_data_calls,
        "voice_refresh_calls": voice_refresh_calls,
        "ui_lang_lock": ui_lang_lock,
    }

    cards.reset_for_tests()
    service.reset_host_for_tests()
    ledger_mod.set_default_ledger(None)


async def _reconcile_as_next_process(env: dict[str, Any], **kwargs: Any) -> dict[str, int]:
    """Run startup reconciliation as if a later process owned the ledger (settles rows left by this one)."""
    from main_logic.self_settings.reconcile import reconcile_self_settings_ledger

    async def _memory_ready(**_kw: Any) -> bool:
        return True

    return await reconcile_self_settings_ledger(
        config_manager=env["cm"],
        ledger=env["ledger"],
        current_owner_id="next-proc",
        session_manager=env["sm"],
        wait_for_memory_ready=_memory_ready,
        **kwargs,
    )


def _mock_extractor(monkeypatch: pytest.MonkeyPatch, intent: ExtractedIntent | None) -> list[dict[str, Any]]:
    """Patch extract_intent_with_llm so service tests stay deterministic while still testing fast paths."""
    calls: list[dict[str, Any]] = []

    async def _fake_llm(**kwargs: Any) -> ExtractedIntent | None:
        calls.append(dict(kwargs))
        return intent

    monkeypatch.setattr(extractor, "extract_intent_with_llm", _fake_llm)
    return calls


# ---------------------------------------------------------------------------
# 1. Architecture, prompts, and 2-param tool definition contracts
# ---------------------------------------------------------------------------


def test_v5_2_architecture_has_no_regex_parser_no_sidecar_and_no_proactive_controller():
    """PR 2 must NOT ship parser.py, sidecar.py, or plugin/plugins/proactive_controller."""
    pkg_dir = REPO_ROOT / "main_logic" / "self_settings"
    assert not (pkg_dir / "parser.py").exists()
    assert not (pkg_dir / "sidecar.py").exists()
    assert (pkg_dir / "extractor.py").exists()
    assert not (REPO_ROOT / "plugin" / "plugins" / "proactive_controller").exists()
    assert not (REPO_ROOT / "plugin" / "tests" / "unit" / "plugins" / "test_proactive_controller.py").exists()


def test_tool_definition_two_params_exact_budgets_and_no_forbidden_words():
    """Compact 2-param tool schema stays <= 115 tokens in all 8 languages with zero forbidden terms."""
    expected_ceilings = {
        "en": 93,
        "pt": 99,
        "es": 100,
        "ru": 103,
        "zh": 106,
        "ja": 108,
        "ko": 110,
        "zh-TW": 112,
    }
    for lang in LANGUAGES:
        td = build_tool_definition(lang)
        payload = td.to_openai_chat()
        params = payload["function"]["parameters"]
        assert set(params["properties"]) == {"action", "request"}
        assert params["properties"]["action"]["enum"] == ["list", "get", "set", "undo"]
        assert params["required"] == ["action"]
        compact = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        assert "master" not in compact.lower(), (lang, compact)
        toks = count_tokens(compact)
        assert toks <= expected_ceilings[lang] <= 115, (lang, toks)


def test_prompts_self_settings_eight_languages_no_forbidden_terms_and_visit_label():
    """All localized prompt tables must cover all 8 languages cleanly without forbidden terms."""
    prompt_source = Path(pss.__file__).read_text(encoding="utf-8")
    assert "master" not in prompt_source.lower()
    assert "SELF_SETTINGS_SIDECAR" not in prompt_source
    assert "SELF_SETTINGS_TOOL_KEY_DESCRIPTION" not in prompt_source
    for removed_ui_table in (
        "CARD_TITLE_TEXT",
        "CARD_WARNING_SESSION_ENDS",
        "CARD_WARNING_CLEARS_HISTORY",
        "CARD_WARNING_CLEARS_HISTORY_AND_RELOAD",
        "RELOAD_PERSONA_NOTICE",
    ):
        assert not hasattr(pss, removed_ui_table), removed_ui_table
        assert removed_ui_table not in prompt_source, removed_ui_table

    tables = [
        pss.SELF_SETTINGS_TOOL_DESCRIPTION,
        pss.SELF_SETTINGS_TOOL_REQUEST_DESCRIPTION,
        pss.SELF_SETTINGS_SOURCE_NAME,
        pss.CONFLICT_PRIVACY_BLOCKS_VISION,
        pss.CONFLICT_PROACTIVE_MAIN_SWITCH_OFF,
        pss.CONFLICT_CUSTOM_PROMPT_WITH_PRESET,
        pss.CONFLICT_VOICE_INCOMPATIBLE,
        pss.CONFLICT_VOICE_STARTING,
        pss.CONFLICT_INDEPENDENT_ASR_OFF,
        pss.CONFLICT_DRIFT,
        pss.RESULT_GUIDED,
        pss.RESULT_DENIED,
        pss.RESULT_REMOTE_ONLY_LOCAL,
        pss.RESULT_APPLIED,
        pss.RESULT_CARD_ASKED,
        pss.RESULT_CARD_WAITING,
        pss.RESULT_CARD_UNAVAILABLE,
        pss.RESULT_INVALID_REQUEST,
        pss.RESULT_NOTHING_TO_UNDO,
        pss.RESULT_ROLLED_BACK,
        pss.RESULT_UNDO_HISTORY_NOTE,
        pss.RESULT_LIST_HEADER,
        pss.RESULT_GET_VALUE,
        pss.BOOL_ON_LABEL,
        pss.BOOL_OFF_LABEL,
        pss.DEFAULT_VALUE_LABEL,
        pss.CARD_REPORT_ACCEPTED,
        pss.CARD_REPORT_DECLINED,
        pss.CARD_REPORT_WORDS,
        pss.CARD_REPORT_EXPIRED,
        pss.CARD_REPORT_FAILED,
        pss.CARD_REPORT_NOTE,
        pss.SETTING_FALLBACK_LABEL,
    ]
    for table in tables:
        assert set(table.keys()) == set(LANGUAGES)
        assert all(isinstance(v, str) and v.strip() for v in table.values())

    for loc_id, table in pss.UI_LOCATION_LABELS.items():
        assert set(table.keys()) == set(LANGUAGES), loc_id
    for key, table in pss.SETTING_HUMAN_LABELS.items():
        assert set(table.keys()) == set(LANGUAGES), key
    assert "\u4e32\u95e8" in pss.UI_LOCATION_LABELS["visit"]["zh"]


# ---------------------------------------------------------------------------
# 2. Registry & strict validation (len > 12 int guard + unit rejection)
# ---------------------------------------------------------------------------


def test_registry_whitelist_counts_disjointness_and_proactive_parity():
    """Registry covers 30 writable + 27 guided/denied keys and stays disjoint from user-owned fields."""
    writable = [s for s in SETTING_SPECS.values() if s.is_writable]
    low = [s for s in writable if s.risk == RiskTier.LOW]
    medium = [s for s in writable if s.risk == RiskTier.MEDIUM]
    persona = [s for s in writable if s.risk == RiskTier.PERSONA]
    protected = [s for s in SETTING_SPECS.values() if not s.is_writable]

    assert len(low) == 21
    assert len(medium) == 6
    assert len(persona) == 3
    assert len(writable) == 30
    assert len(protected) == 27
    assert WRITABLE_CONVERSATION_SETTING_KEYS.isdisjoint(proactive_router._USER_OWNED_FIELDS)
    assert PROACTIVE_WRITABLE_FIELDS == proactive_router._PROACTIVE_WRITABLE_FIELDS
    assert "captureSelfUiMaskEnabled" not in WRITABLE_CONVERSATION_SETTING_KEYS


def test_registry_strict_int_validation_oversized_guard_and_unit_rejection():
    """Oversized digit strings (len > 12 and > 4300) and unsupported units must never parse as seconds."""
    spec = SETTING_SPECS["proactiveChatInterval"]

    # Oversized integer strings (both >12 and >4300 CPython limit, including leading zeros).
    for oversized in ("9" * 13, "9" * 5000, "0" * 5000 + "5", "1234567890123"):
        ok, val, err = validate_and_coerce_value(spec, oversized)
        assert ok is False and val is None and err == "int_out_of_range", (oversized[:20], ok, val, err)

    # Unsupported time units must NEVER backtrack or silently parse as seconds.
    for bad_unit in (
        "10\u5206\u949f",
        "10\u5206\u9418",
        "5 minutes",
        "5 min",
        "2\u5c0f\u65f6",
        "2 hours",
        "500ms",
        "15m",
        "30 \u043c\u0438\u043d",
        "2 horas",
        "30foo",
        "10\u5206",
    ):
        parsed, unit_err = parse_strict_seconds(bad_unit)
        assert parsed is None and unit_err == "unsupported_unit", (bad_unit, parsed, unit_err)
        ok, val, err = validate_and_coerce_value(spec, bad_unit)
        assert ok is False and val is None, (bad_unit, ok, val, err)

    # Bare integers and explicit seconds units parse cleanly.
    for good_val, expected in (
        (30, 30),
        ("30", 30),
        ("30s", 30),
        ("30 sec", 30),
        ("30 seconds", 30),
        ("45\u79d2", 45),
        ("60\u79d2\u949f", 60),
        ("120\ucd08", 120),
        ("90 \u0441\u0435\u043a", 90),
    ):
        ok, val, err = validate_and_coerce_value(spec, good_val)
        assert ok is True and val == expected and err == "", (good_val, ok, val, err)

    # Booleans and floats are rejected for int settings.
    assert validate_and_coerce_value(spec, True)[0] is False
    assert validate_and_coerce_value(spec, 30.5)[0] is False
    assert validate_and_coerce_value(spec, 0) == (False, None, "int_out_of_range")
    assert validate_and_coerce_value(spec, 3601) == (False, None, "int_out_of_range")

    # Strict type equality avoids Python's True == 1 / False == 0 trap.
    assert value_matches(True, 1) is False
    assert value_matches(False, 0) is False
    assert value_matches(True, True) is True


def test_registry_other_types_and_forbidden_profile_fields():
    """Validate bool, enum, locale, user.rename, persona_preset, and user.profile constraints."""
    assert validate_and_coerce_value(SETTING_SPECS["subtitleEnabled"], True) == (True, True, "")
    assert validate_and_coerce_value(SETTING_SPECS["subtitleEnabled"], "off") == (True, False, "")
    assert validate_and_coerce_value(SETTING_SPECS["subtitleEnabled"], "maybe")[0] is False
    assert validate_and_coerce_value(SETTING_SPECS["proactive.mode"], "quiet") == (True, "off", "")
    assert validate_and_coerce_value(SETTING_SPECS["ui.language"], "japanese") == (True, "ja", "")
    assert validate_and_coerce_value(SETTING_SPECS["character.persona_preset"], "default") == (True, None, "")
    assert validate_and_coerce_value(SETTING_SPECS["user.profile"], {"hobby": "tea"}) == (True, {"hobby": "tea"}, "")
    assert validate_and_coerce_value(SETTING_SPECS["user.profile"], {"\u6863\u6848\u540d": "x"})[0] is False
    assert validate_and_coerce_value(SETTING_SPECS["user.profile"], {"_reserved": "x"})[0] is False
    assert resolve_exact_canonical_key("subtitleEnabled") is SETTING_SPECS["subtitleEnabled"]
    assert resolve_exact_canonical_key("subtitles") is None
    assert resolve_setting_spec("my_api_key") is SETTING_SPECS["api_keys"]
    assert resolve_setting_spec("agent_flags") is SETTING_SPECS["permissions"]


# ---------------------------------------------------------------------------
# 3. Extractor: 0-LLM fast path, 4.0s timeout, truncation, hard code locks
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_extractor_zero_llm_fast_path_strict_boundaries(monkeypatch: pytest.MonkeyPatch):
    """0-LLM fast path fires ONLY for list, empty-target undo, and exact canonical key get."""
    llm_calls: list[dict[str, Any]] = []
    hints_calls = 0

    async def _spy_llm(**kwargs: Any) -> ExtractedIntent | None:
        llm_calls.append(dict(kwargs))
        return ExtractedIntent(
            action=kwargs["action"],
            key="subtitleEnabled",
            value=True if kwargs["action"] == "set" else None,
            user_requested_this_change=True,
            used_llm=True,
        )

    async def _spy_hints() -> tuple[str, str]:
        nonlocal hints_calls
        hints_calls += 1
        return "v1(Voice1)", "p1(Preset1)"

    monkeypatch.setattr(extractor, "extract_intent_with_llm", _spy_llm)

    # 1. action="list" -> 0-LLM, no hints.
    r_list = await extract_self_settings_intent(
        action="list",
        request="",
        raw_user_text="list settings",
        hints_provider=_spy_hints,
    )
    assert r_list is not None and r_list.action == "list" and r_list.used_llm is False

    # 2. empty-target action="undo" -> 0-LLM, no hints, user_requested_this_change=False.
    r_undo_empty = await extract_self_settings_intent(
        action="undo",
        request="   ",
        raw_user_text="undo last change",
        hints_provider=_spy_hints,
    )
    assert r_undo_empty is not None
    assert r_undo_empty.action == "undo"
    assert r_undo_empty.key is None
    assert r_undo_empty.used_llm is False
    assert r_undo_empty.user_requested_this_change is False

    # 3. exact canonical key action="get" -> 0-LLM, no hints.
    r_get_exact = await extract_self_settings_intent(
        action="get",
        request="subtitleEnabled",
        raw_user_text="is subtitle on?",
        hints_provider=_spy_hints,
    )
    assert r_get_exact is not None
    assert r_get_exact.action == "get"
    assert r_get_exact.key == "subtitleEnabled"
    assert r_get_exact.used_llm is False
    assert llm_calls == []
    assert hints_calls == 0

    # 4. Natural-language / alias get MUST invoke LLM (not fast path).
    r_get_nl = await extract_self_settings_intent(
        action="get",
        request="subtitles",
        raw_user_text="are subtitles on?",
        hints_provider=_spy_hints,
    )
    assert r_get_nl is not None and r_get_nl.used_llm is True
    assert len(llm_calls) == 1
    assert hints_calls == 1

    # 5. ALL set requests (even canonical key names) MUST invoke LLM.
    r_set = await extract_self_settings_intent(
        action="set",
        request="subtitleEnabled true",
        raw_user_text="turn on subtitles",
        hints_provider=_spy_hints,
    )
    assert r_set is not None and r_set.used_llm is True
    assert len(llm_calls) == 2

    # 6. Targeted undo (non-empty request) MUST invoke LLM.
    r_undo_named = await extract_self_settings_intent(
        action="undo",
        request="subtitleEnabled",
        raw_user_text="undo subtitle change",
        hints_provider=_spy_hints,
    )
    assert r_undo_named is not None and r_undo_named.used_llm is True
    assert len(llm_calls) == 3
    assert extract_fast_path(action="invalid", request="x") is None


@pytest.mark.asyncio
async def test_extractor_llm_parameters_truncation_timeout_and_hard_locks(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    """Verify recognition tier, 180 max tokens, 4.0s timeout, zero temperature, 128-tok truncation, and hard locks."""
    cm = _FakeConfigManager(tmp_path)
    captured_factory_kwargs: list[dict[str, Any]] = []
    captured_messages: list[list[Any]] = []
    queued_responses: list[Any] = []

    class _FakeLLM:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return False

        async def ainvoke(self, messages: list[Any]):
            captured_messages.append(messages)
            nxt = queued_responses.pop(0)
            if callable(nxt):
                return await nxt()
            return SimpleNamespace(content=nxt)

    async def _fake_create_chat_llm_async(model, base_url, api_key, **kwargs):
        captured_factory_kwargs.append({"model": model, "base_url": base_url, "api_key": api_key, **kwargs})
        return _FakeLLM()

    import utils.llm_client as llm_client

    monkeypatch.setattr(llm_client, "create_chat_llm_async", _fake_create_chat_llm_async)

    # Case 1: Normal set with long request + long raw_user_text verifies truncation, timeout=4.0, no temperature,
    # and fail-closed user_requested_this_change=False when raw_user_text is truncated.
    queued_responses.append(
        '```json\n{"action":"set","key":"subtitleEnabled","value":true,"user_requested_this_change":true,"confidence":0.95}\n```'
    )
    long_req = " ".join(f"reqword{i}" for i in range(300))
    long_user = " ".join(f"userword{i}" for i in range(300))
    res = await extract_intent_with_llm(
        action="set",
        request=long_req,
        raw_user_text=long_user,
        config_manager=cm,
    )
    assert res is not None
    assert res.action == "set" and res.key == "subtitleEnabled" and res.value is True
    assert res.user_requested_this_change is False
    assert captured_factory_kwargs[-1]["max_completion_tokens"] == SELF_SETTINGS_EXTRACTOR_OUTPUT_MAX_TOKENS == 180
    assert captured_factory_kwargs[-1]["timeout"] == SELF_SETTINGS_EXTRACTOR_TIMEOUT_SECONDS == 4.0
    assert "temperature" not in captured_factory_kwargs[-1]
    human_content = captured_messages[-1][1].content
    req_line = [ln for ln in human_content.splitlines() if ln.startswith("Request: ")][0][len("Request: "):]
    user_line = [ln for ln in human_content.splitlines() if ln.startswith("User utterance: ")][0][len("User utterance: "):]
    assert count_tokens(req_line) <= SELF_SETTINGS_EXTRACTOR_INPUT_MAX_TOKENS == 128
    assert count_tokens(user_line) <= SELF_SETTINGS_EXTRACTOR_INPUT_MAX_TOKENS == 128

    # Case 1b: Untruncated raw_user_text with explicit boolean true preserves user_requested_this_change=True.
    queued_responses.append(
        '{"action":"set","key":"subtitleEnabled","value":true,"user_requested_this_change":true,"confidence":0.95}'
    )
    res_untruncated = await extract_intent_with_llm(
        action="set",
        request="turn on subtitles",
        raw_user_text="please turn on subtitles",
        config_manager=cm,
    )
    assert res_untruncated is not None and res_untruncated.user_requested_this_change is True

    # Case 2: Hard lock on action="get" — model trying to rewrite to "set" is forced back to "get" with value=None.
    queued_responses.append(
        '{"action":"set","key":"subtitleEnabled","value":false,"user_requested_this_change":true,"confidence":0.99}'
    )
    res_get = await extract_intent_with_llm(
        action="get",
        request="check subtitles",
        raw_user_text="are subtitles on",
        config_manager=cm,
    )
    assert res_get is not None
    assert res_get.action == "get"
    assert res_get.key == "subtitleEnabled"
    assert res_get.value is None
    assert res_get.user_requested_this_change is False

    # Case 3: Hard lock on action="undo" with unrecognized target -> returns None (NEVER key=None latest rollback).
    queued_responses.append(
        '{"action":"undo","key":null,"value":null,"user_requested_this_change":true,"confidence":0.2}'
    )
    res_undo_bad = await extract_intent_with_llm(
        action="undo",
        request="nonexistent setting xyz",
        raw_user_text="undo nonexistent setting xyz",
        config_manager=cm,
    )
    assert res_undo_bad is None

    # Case 4: Strict user_requested_this_change — non-bool string "true" or empty raw_user_text forces False.
    queued_responses.append(
        '{"action":"set","key":"subtitleEnabled","value":true,"user_requested_this_change":"true","confidence":0.9}'
    )
    res_str_bool = await extract_intent_with_llm(
        action="set",
        request="enable subtitles",
        raw_user_text="enable subtitles",
        config_manager=cm,
    )
    assert res_str_bool is not None and res_str_bool.user_requested_this_change is False

    queued_responses.append(
        '{"action":"set","key":"subtitleEnabled","value":true,"user_requested_this_change":true,"confidence":0.9}'
    )
    res_empty_user = await extract_intent_with_llm(
        action="set",
        request="enable subtitles",
        raw_user_text="   ",
        config_manager=cm,
    )
    assert res_empty_user is not None and res_empty_user.user_requested_this_change is False

    # Case 5: Enforces 4.0s timeout cleanly via asyncio.wait_for (returning a valid intent
    # after sleep so removing asyncio.wait_for would fail this assertion).
    monkeypatch.setattr(extractor, "SELF_SETTINGS_EXTRACTOR_TIMEOUT_SECONDS", 0.05)
    hang_cancelled = False

    async def _hang():
        nonlocal hang_cancelled
        try:
            await asyncio.sleep(0.3)
        except asyncio.CancelledError:
            hang_cancelled = True
            raise
        return SimpleNamespace(
            content=json.dumps(
                {
                    "action": "set",
                    "key": "subtitleEnabled",
                    "value": True,
                    "user_requested_this_change": True,
                    "confidence": 0.99,
                }
            )
        )

    queued_responses.append(_hang)
    res_timeout = await extract_intent_with_llm(
        action="set",
        request="enable subtitles",
        raw_user_text="enable subtitles",
        config_manager=cm,
    )
    assert res_timeout is None
    assert hang_cancelled is True


# ---------------------------------------------------------------------------
# 4. Conflict checker C1-C8
# ---------------------------------------------------------------------------


def test_conflict_checker_c1_through_c8():
    """Verify every conflict rule C1-C8 severity and behavior."""
    checker = ConflictChecker()

    # C1: Privacy mode blocks vision proactive chat -> NOTICE only.
    r1 = checker.check(
        SETTING_SPECS["proactiveVisionChatEnabled"],
        True,
        lang="zh",
        conversation_settings={"proactiveVisionEnabled": False, "proactiveChatEnabled": True},
    )
    assert not r1.has_block and len(r1.notices) == 1
    assert r1.notices[0].code == CONFLICT_PRIVACY_MODE_BLOCKS_VISION

    # C2: Proactive main switch off -> NOTICE only.
    r2 = checker.check(
        SETTING_SPECS["proactiveNewsChatEnabled"],
        True,
        lang="zh",
        conversation_settings={"proactiveChatEnabled": False},
    )
    assert not r2.has_block and r2.notices[0].code == CONFLICT_PROACTIVE_SWITCH_OFF

    # C3: Custom system prompt + persona preset -> CONFIRM_CARD.
    r3 = checker.check(
        SETTING_SPECS["character.persona_preset"],
        "gentle",
        lang="zh",
        character_payload={"_reserved": {"system_prompt": "Custom unique character prompt."}},
    )
    assert r3.requires_confirm_card
    assert r3.confirm_warnings[0].code == CONFLICT_CUSTOM_PROMPT_PRESET

    # C4: Incompatible voice or voice session starting -> BLOCK.
    r4a = checker.check(SETTING_SPECS["character.voice_id"], "bad", lang="en", voice_valid=False)
    assert r4a.has_block and r4a.blocks[0].code == CONFLICT_VOICE_INCOMPATIBLE_OR_STARTING
    r4b = checker.check(SETTING_SPECS["character.voice_id"], "voice-warm", lang="en", voice_session_starting=True)
    assert r4b.has_block and r4b.blocks[0].code == CONFLICT_VOICE_INCOMPATIBLE_OR_STARTING

    # C5: Independent ASR off + provider preference -> NOTICE.
    r5 = checker.check(
        SETTING_SPECS["independentAsrProviderPreference"],
        "faster_whisper",
        lang="en",
        conversation_settings={"independentAsrEnabled": False},
    )
    assert not r5.has_block and r5.notices[0].code == CONFLICT_INDEPENDENT_ASR_DISABLED

    # C6/C7: GUIDED & DENIED -> BLOCK.
    r6 = checker.check(SETTING_SPECS["visitEnabled"], True, lang="zh")
    assert r6.has_block and r6.blocks[0].code == CONFLICT_DENIED
    r7 = checker.check(SETTING_SPECS["character.persona_text"], "x", lang="zh")
    assert r7.has_block and r7.blocks[0].code == CONFLICT_GUIDED

    # C8: Drift check.
    drift = checker.check_drift(expected_value=True, current_value=False, check_value=True, lang="en")
    assert drift is not None and drift.severity == ConflictSeverity.BLOCK and drift.code == CONFLICT_CONCURRENT_DRIFT
    assert checker.check_drift(expected_value=True, current_value=True, check_value=True) is None


# ---------------------------------------------------------------------------
# 5. Service flows: user_requested_this_change gating, cards, PR 2 summaries
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_low_tier_auto_applies_only_when_user_requested_this_change(isolated_env, monkeypatch):
    """LOW setting auto-applies ONLY when user_requested_this_change is True; otherwise downgrades to card."""
    prefs = isolated_env["prefs"]
    mgr = isolated_env["mgr"]
    sm = isolated_env["sm"]
    broadcasts = isolated_env["broadcasts"]
    ledger = isolated_env["ledger"]

    # (a) User said "I am tired today" -> assistant tries to turn off proactive chat on her own.
    # Extractor sets user_requested_this_change=False -> MUST downgrade to confirmation card (not mutate!).
    _mock_extractor(
        monkeypatch,
        ExtractedIntent(
            action="set",
            key="proactive.mode",
            value="off",
            user_requested_this_change=False,
            used_llm=True,
        ),
    )
    text_card, acted_card = await execute_tool_call(
        character_name="Lanlan",
        lang="zh",
        arguments={"action": "set", "request": "turn off proactive chat"},
        raw_user_text="I am tired today",
        websocket=mgr.websocket,
        session_manager=sm,
    )
    assert acted_card is True
    assert prefs.settings["proactiveChatEnabled"] is True
    assert len(mgr.websocket.sent) == 1
    frame = mgr.websocket.sent[0]
    assert frame["type"] == "nekopower_question"
    assert frame["question"]["kind"] == "permission"
    assert frame["question"]["options"] == ["once", "deny"]
    assert "always" not in frame["question"]["options"]
    assert text_card

    cards.reset_for_tests()
    mgr.websocket.sent.clear()

    # (b) User explicitly requested turning on subtitles -> user_requested_this_change=True -> auto-applies!
    _mock_extractor(
        monkeypatch,
        ExtractedIntent(
            action="set",
            key="subtitleEnabled",
            value=True,
            user_requested_this_change=True,
            used_llm=True,
        ),
    )
    text_ok, acted_ok = await execute_tool_call(
        character_name="Lanlan",
        lang="zh",
        arguments={"action": "set", "request": "turn on subtitles"},
        raw_user_text="please turn on subtitles",
        websocket=mgr.websocket,
        session_manager=sm,
    )
    assert acted_ok is True
    assert prefs.settings["subtitleEnabled"] is True
    assert prefs.audit_origins[-1] == "system"
    assert broadcasts[-1]["changed_keys"] == ["subtitleEnabled"]
    assert mgr.websocket.sent == []
    rows = await ledger.list_changes(limit=5)
    assert len(rows) == 1 and rows[0]["setting_key"] == "subtitleEnabled"
    assert text_ok


@pytest.mark.asyncio
async def test_pr2_confirmation_card_payloads_carry_structured_diffs_flags_and_english_fallback(isolated_env, monkeypatch):
    """Confirmation cards carry structured raw-typed diffs, warning flags/codes, and English fallback lines."""
    from utils.persona_presets import list_persona_presets

    mgr = isolated_env["mgr"]
    sm = isolated_env["sm"]
    cm = isolated_env["cm"]
    preset_id = list_persona_presets()[0]["preset_id"]

    # 1. user.profile multi-field diff emits structured diffs and concise English fallback line.
    _mock_extractor(
        monkeypatch,
        ExtractedIntent(
            action="set",
            key="user.profile",
            value={"hobby": "music", "city": "Tokyo"},
            user_requested_this_change=True,
            used_llm=True,
        ),
    )
    res_prof = await service.handle_self_settings_action(
        character_name="Lanlan",
        lang="en",
        action="set",
        request="update hobby and city",
        raw_user_text="update my hobby to music and city to Tokyo",
        websocket=mgr.websocket,
        session_manager=sm,
    )
    assert res_prof["status"] == "card_sent"
    q_prof = res_prof["card"].question
    assert q_prof["kind"] == "permission"
    assert q_prof["options"] == ["once", "deny"]
    assert q_prof["category"] == "self_persona"
    assert q_prof["title_key"] == cards.CARD_TITLE_KEY
    sc_prof = q_prof["detail"]["setting_change"]
    assert sc_prof["diffs"] == [
        {"field": "hobby", "before": "", "after": "music"},
        {"field": "city", "before": "", "after": "Tokyo"},
    ]
    assert "hobby: (empty) -> music" in q_prof["line"]
    assert "city: (empty) -> Tokyo" in q_prof["line"]
    assert q_prof["question"] == q_prof["line"]

    # 2. user.rename emits raw old -> new diff and English fallback even when character lang is zh.
    _mock_extractor(
        monkeypatch,
        ExtractedIntent(
            action="set",
            key="user.rename",
            value="AMing",
            user_requested_this_change=True,
            used_llm=True,
        ),
    )
    res_rename = await service.handle_self_settings_action(
        character_name="Lanlan",
        lang="zh",
        action="set",
        request="call me AMing",
        raw_user_text="call me AMing",
        websocket=mgr.websocket,
        session_manager=sm,
    )
    assert res_rename["status"] == "card_sent"
    q_rename = res_rename["card"].question
    assert q_rename["detail"]["setting_change"]["diffs"] == [
        {"field": "user.rename", "before": "XiaoMing", "after": "AMing"},
    ]
    assert q_rename["line"] == "Change user.rename: XiaoMing -> AMing"
    assert q_rename["options"] == ["once", "deny"]

    # 3. character.persona_preset with C3 custom prompt emits raw None -> preset_id diff + structured flags/conflict codes (no prose warnings in line).
    cm.characters["\u732b\u5a18"]["Lanlan"]["_reserved"]["system_prompt"] = "Handwritten custom persona prompt."
    _mock_extractor(
        monkeypatch,
        ExtractedIntent(
            action="set",
            key="character.persona_preset",
            value=preset_id,
            user_requested_this_change=True,
            used_llm=True,
        ),
    )
    res_preset = await service.handle_self_settings_action(
        character_name="Lanlan",
        lang="en",
        action="set",
        request=f"switch preset to {preset_id}",
        raw_user_text=f"switch persona preset to {preset_id}",
        websocket=mgr.websocket,
        session_manager=sm,
    )
    assert res_preset["status"] == "card_sent"
    q_preset = res_preset["card"].question
    sc_preset = q_preset["detail"]["setting_change"]
    assert sc_preset["diffs"] == [
        {"field": "character.persona_preset", "before": None, "after": preset_id},
    ]
    assert sc_preset["restarts_session"] is True
    assert sc_preset["clears_recent_history"] is True
    assert sc_preset["conflict_warnings"] == [
        {"code": CONFLICT_CUSTOM_PROMPT_PRESET, "ui_location_id": "character_editor"},
    ]
    assert q_preset["line"] == f"Change character.persona_preset: default -> {preset_id}"
    assert "clear recent conversation history" not in q_preset["line"]
    assert "custom written settings" not in q_preset["line"]

    # 4. character.language_preference -> structured flags + raw locale diff, no backend Chinese warnings in line.
    _mock_extractor(
        monkeypatch,
        ExtractedIntent(
            action="set",
            key="character.language_preference",
            value="ja",
            user_requested_this_change=True,
            used_llm=True,
        ),
    )
    res_clang = await service.handle_self_settings_action(
        character_name="Lanlan",
        lang="zh",
        action="set",
        request="switch character language to ja",
        raw_user_text="speak Japanese",
        websocket=mgr.websocket,
        session_manager=sm,
    )
    assert res_clang["status"] == "card_sent"
    q_clang = res_clang["card"].question
    sc_clang = q_clang["detail"]["setting_change"]
    assert sc_clang["restarts_session"] is True
    assert sc_clang["clears_recent_history"] is True
    assert sc_clang["diffs"] == [
        {"field": "character.language_preference", "before": "zh-CN", "after": "ja"},
    ]
    assert q_clang["line"] == "Change character.language_preference: zh-CN -> ja"
    assert "\u6e05\u7a7a\u8fd1\u671f\u5bf9\u8bdd" not in q_clang["line"]

    # 5. ui.language -> structured flags + before_inherited raw diff, no backend warning prose in line.
    _mock_extractor(
        monkeypatch,
        ExtractedIntent(
            action="set",
            key="ui.language",
            value="en",
            user_requested_this_change=True,
            used_llm=True,
        ),
    )
    res_uilang = await service.handle_self_settings_action(
        character_name="Lanlan",
        lang="en",
        action="set",
        request="switch UI language to English",
        raw_user_text="switch UI language to English",
        websocket=mgr.websocket,
        session_manager=sm,
    )
    assert res_uilang["status"] == "card_sent"
    q_uilang = res_uilang["card"].question
    sc_uilang = q_uilang["detail"]["setting_change"]
    assert sc_uilang["restarts_session"] is True
    assert sc_uilang["clears_recent_history"] is True
    assert sc_uilang["diffs"] == [
        {"field": "ui.language", "before": "zh-CN", "before_inherited": True, "after": "en"},
    ]
    assert q_uilang["line"] == "Change ui.language: default (zh-CN) -> en"
    assert "clear recent conversation history" not in q_uilang["line"]

    # 6. character.voice_id -> structured restarts_session flag, no backend warning prose in line.
    _mock_extractor(
        monkeypatch,
        ExtractedIntent(
            action="set",
            key="character.voice_id",
            value="voice-warm",
            user_requested_this_change=True,
            used_llm=True,
        ),
    )
    res_voice = await service.handle_self_settings_action(
        character_name="Lanlan",
        lang="en",
        action="set",
        request="switch voice to warm",
        raw_user_text="switch voice to warm",
        websocket=mgr.websocket,
        session_manager=sm,
    )
    assert res_voice["status"] == "card_sent"
    q_voice = res_voice["card"].question
    sc_voice = q_voice["detail"]["setting_change"]
    assert sc_voice["restarts_session"] is True
    assert sc_voice["clears_recent_history"] is False
    assert sc_voice["diffs"] == [
        {"field": "character.voice_id", "before": "voice-default", "after": "voice-warm"},
    ]
    assert q_voice["line"] == "Change character.voice_id: voice-default -> voice-warm"
    assert "end the current voice session" not in q_voice["line"]
    assert q_voice["options"] == ["once", "deny"]

    # Always choice must NEVER be accepted by answer_card.
    always_res = await cards.answer_card(
        res_voice["card"].task_id,
        question_id=res_voice["card"].question_id,
        choice="always",
        session_manager=sm,
    )
    assert always_res["success"] is False and always_res["status_code"] == 409


@pytest.mark.asyncio
async def test_action_get_never_mutates_and_unrecognized_undo_never_degrades(isolated_env, monkeypatch):
    """Hard code locks: get never mutates/opens cards; unrecognized targeted undo never reverts latest."""
    prefs = isolated_env["prefs"]
    mgr = isolated_env["mgr"]
    sm = isolated_env["sm"]
    ledger = isolated_env["ledger"]

    # Seed one applied change in ledger.
    prefs.settings["subtitleEnabled"] = True
    await ledger.record_change(
        character_name="Lanlan",
        setting_key="subtitleEnabled",
        target_scope="global",
        risk="low",
        via="tool",
        old_value=False,
        new_value=True,
    )

    # Exact-key get runs 0-LLM, returns current value, does not mutate or emit cards.
    get_res = await service.handle_self_settings_action(
        character_name="Lanlan",
        lang="en",
        action="get",
        request="subtitleEnabled",
        raw_user_text="is subtitle on?",
        websocket=mgr.websocket,
        session_manager=sm,
    )
    assert get_res["status"] == "got" and get_res["value"] is True and get_res["acted"] is False
    assert mgr.websocket.sent == []

    # Targeted undo with unrecognized target key returns invalid and leaves ledger untouched!
    _mock_extractor(monkeypatch, None)
    bad_undo = await service.handle_self_settings_action(
        character_name="Lanlan",
        lang="en",
        action="undo",
        request="some nonexistent knob",
        raw_user_text="undo some nonexistent knob",
        websocket=mgr.websocket,
        session_manager=sm,
    )
    assert bad_undo["status"] == "invalid" and bad_undo["acted"] is False
    assert prefs.settings["subtitleEnabled"] is True
    assert (await ledger.list_changes(limit=5))[0]["status"] == "applied"

    # Empty-target undo takes 0-LLM fast path and opens a confirmation card (not silent auto-apply).
    empty_undo = await service.handle_self_settings_action(
        character_name="Lanlan",
        lang="en",
        action="undo",
        request="",
        raw_user_text="undo my last setting",
        websocket=mgr.websocket,
        session_manager=sm,
    )
    assert empty_undo["status"] == "card_sent" and empty_undo["acted"] is True
    assert prefs.settings["subtitleEnabled"] is True
    assert empty_undo["card"].rollback_change_id is not None

    # Approving that rollback card reverts subtitleEnabled and marks original reverted atomically!
    ans = await cards.answer_card(
        empty_undo["card"].task_id,
        question_id=empty_undo["card"].question_id,
        choice="once",
        session_manager=sm,
    )
    assert ans["success"] is True and ans["outcome"] == cards.ACCEPTED
    assert prefs.settings["subtitleEnabled"] is False


@pytest.mark.asyncio
async def test_targeted_low_undo_with_user_requested_true_auto_reverts(isolated_env, monkeypatch):
    """Named LOW-tier undo with verified user_requested_this_change=True reverts directly."""
    prefs = isolated_env["prefs"]
    sm = isolated_env["sm"]
    ledger = isolated_env["ledger"]

    # Apply two changes: subtitleEnabled then focusModeEnabled.
    prefs.settings["subtitleEnabled"] = True
    c_sub = await ledger.record_change(
        character_name="Lanlan",
        setting_key="subtitleEnabled",
        target_scope="global",
        risk="low",
        via="tool",
        old_value=False,
        new_value=True,
    )
    prefs.settings["focusModeEnabled"] = True
    c_focus = await ledger.record_change(
        character_name="Lanlan",
        setting_key="focusModeEnabled",
        target_scope="global",
        risk="low",
        via="tool",
        old_value=False,
        new_value=True,
    )

    _mock_extractor(
        monkeypatch,
        ExtractedIntent(
            action="undo",
            key="subtitleEnabled",
            value=None,
            user_requested_this_change=True,
            used_llm=True,
        ),
    )
    rb = await service.handle_self_settings_action(
        character_name="Lanlan",
        lang="en",
        action="undo",
        request="undo subtitles",
        raw_user_text="please undo subtitles",
        session_manager=sm,
    )
    assert rb["status"] == "rolled_back" and rb["acted"] is True
    assert prefs.settings["subtitleEnabled"] is False
    assert prefs.settings["focusModeEnabled"] is True
    assert (await ledger.get_change(c_sub["change_id"]))["status"] == "reverted"
    assert (await ledger.get_change(c_focus["change_id"]))["status"] == "applied"


@pytest.mark.asyncio
async def test_role_settings_undo_retry_depends_on_config_write(isolated_env, monkeypatch):
    """A retry may reselect the latest change only if the first attempt never wrote."""
    from main_logic.role_runtime import actions, composition
    from main_logic.role_runtime.execution import capture_tool_action, tool_action
    from utils.config_manager.reserved_schema import set_reserved

    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    monkeypatch.setattr(composition, "install", lambda owner: None)
    mgr, prefs, ledger = isolated_env["mgr"], isolated_env["prefs"], isolated_env["ledger"]
    profile = {}
    set_reserved(profile, "character_uid", "a" * 32)
    mgr.character_basic_config = {"Lanlan": profile}
    mgr.session = object()
    outcomes = []
    finish = actions.Ticket.finish

    def record(ticket, outcome):
        if ticket.capability == "self_settings.undo":
            outcomes.append(outcome)
        finish(ticket, outcome)

    monkeypatch.setattr(actions.Ticket, "finish", record)

    async def invoke(action, call_id):
        _mock_extractor(monkeypatch, ExtractedIntent(
            action=action, key="subtitleEnabled", value=True if action == "set" else None,
            user_requested_this_change=True,
        ))
        ticket = capture_tool_action(mgr, SimpleNamespace(call_id=call_id), f"self_settings.{action}")
        token = tool_action.set(ticket)
        try:
            return await service.execute_tool_call(
                character_name="Lanlan", lang="en", arguments={"action": action, "request": "subtitles"},
                raw_user_text="subtitles", session_manager=isolated_env["sm"], return_result=True,
            )
        finally:
            tool_action.reset(token)

    async def fail(*args, **kwargs):
        raise RuntimeError("synthetic ledger failure")

    first = await invoke("set", "enable-1")
    assert first["status"] == "applied"
    with monkeypatch.context() as patch:
        patch.setattr(ledger, "begin_change", fail)
        before = await invoke("undo", "undo-1")
    assert before["status"] == "failed" and not before["acted"]
    assert prefs.settings["subtitleEnabled"] is True
    assert not await ledger.has_pending_reconciliation()

    with monkeypatch.context() as patch:
        patch.setattr(ledger, "finalize_change", fail)
        after = await invoke("undo", "undo-1")
    assert after["status"] == "failed" and not after["acted"]
    assert prefs.settings["subtitleEnabled"] is False
    pending, = await ledger.list_pending_reconciliation(exclude_owner_id="next-proc")
    assert pending["reverts_change_id"] == first["change"]["change_id"]

    later = await invoke("set", "enable-2")
    assert later["status"] == "applied"
    replay = await invoke("undo", "undo-1")
    assert replay["status"] == "stale" and not replay["acted"]
    assert prefs.settings["subtitleEnabled"] is True
    assert (await ledger.get_change(later["change"]["change_id"]))["status"] == "applied"
    assert (await invoke("undo", "undo-2"))["status"] == "rolled_back"
    assert prefs.settings["subtitleEnabled"] is False
    assert outcomes == ["failed", "unknown", "done"]


# ---------------------------------------------------------------------------
# 6. §4 Hard Invariants (cancellation shielding, lock order, settlement, CAS)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_invariant_1_cancellation_shielded_persist_and_ledger_unit(isolated_env, monkeypatch):
    """Cancelling a task mid-write must still finish BOTH disk persistence AND SQLite ledger write."""
    prefs = isolated_env["prefs"]
    sm = isolated_env["sm"]
    ledger = isolated_env["ledger"]
    prefs.settings["subtitleEnabled"] = False

    persist_entered = asyncio.Event()
    loop = asyncio.get_running_loop()
    release_persist = threading.Event()
    orig_save = prefs.save_versioned

    def _slow_save(fields, *, expected_revision=None, audit_origin="system"):
        loop.call_soon_threadsafe(persist_entered.set)
        release_persist.wait(timeout=2.0)
        return orig_save(fields, expected_revision=expected_revision, audit_origin=audit_origin)

    monkeypatch.setattr(service, "save_global_conversation_settings_versioned", _slow_save)
    spec = resolve_setting_spec("subtitleEnabled")
    assert spec is not None

    task = asyncio.create_task(
        service._apply_setting_mutation(
            spec,
            True,
            character_name="Lanlan",
            lang="zh",
            via="tool",
            session_manager=sm,
            ledger=ledger,
        )
    )
    await asyncio.wait_for(persist_entered.wait(), timeout=2.0)
    task.cancel()
    await asyncio.sleep(0)
    release_persist.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=3.0)

    assert prefs.settings["subtitleEnabled"] is True
    rows = await ledger.list_changes(limit=10)
    assert any(r["setting_key"] == "subtitleEnabled" and r["new_value"] is True for r in rows)


@pytest.mark.asyncio
async def test_invariant_1_broadcast_and_nr_hook_run_strictly_after_lock_release_and_ledger(
    isolated_env,
    monkeypatch,
):
    """WS broadcast and noise-reduction hook must execute AFTER lock release and SQLite ledger commit."""
    sm = isolated_env["sm"]
    ledger = isolated_env["ledger"]
    observations: list[tuple[str, bool, int]] = []

    async def _spy_nr(enabled: bool) -> None:
        del enabled
        rows = await ledger.list_changes(limit=20)
        observations.append(("nr_hook", service._GLOBAL_CONVERSATION_SETTINGS_LOCK.locked(), len(rows)))

    async def _spy_notify(
        revision: int,
        changed_keys: list[str],
        *,
        ui_language: str | None = None,
        ui_language_revision: int | None = None,
    ) -> None:
        del revision, ui_language, ui_language_revision
        rows = await ledger.list_changes(limit=20)
        observations.append((
            f"broadcast:{changed_keys[0]}",
            service._GLOBAL_CONVERSATION_SETTINGS_LOCK.locked(),
            len(rows),
        ))

    configure_host(apply_noise_reduction_if_current=_spy_nr)
    monkeypatch.setattr(service, "_notify_settings_changed", _spy_notify)

    res = await service._apply_setting_mutation(
        SETTING_SPECS["noiseReductionEnabled"],
        False,
        character_name="Lanlan",
        lang="zh",
        via="tool",
        session_manager=sm,
        ledger=ledger,
    )
    assert res["success"] is True
    assert observations == [
        ("nr_hook", False, 1),
        ("broadcast:noiseReductionEnabled", False, 1),
    ]


@pytest.mark.asyncio
async def test_invariant_1_ledger_atomic_reverts_change_id_and_real_config_manager(tmp_path, monkeypatch):
    """Atomic single-transaction rollback rejects duplicates, and real ConfigManager resolves app_docs_dir."""
    from utils.config_manager import ConfigManager

    # Part A: Atomic single-transaction reverts_change_id.
    lgr = SelfSettingsLedger(tmp_path / "atomic.db")
    orig = await lgr.record_change(
        character_name="Lanlan",
        setting_key="subtitleEnabled",
        target_scope="global",
        risk="low",
        via="tool",
        old_value=False,
        new_value=True,
    )
    rb = await lgr.record_change(
        character_name="Lanlan",
        setting_key="subtitleEnabled",
        target_scope="global",
        risk="low",
        via="rollback",
        old_value=True,
        new_value=False,
        reverts_change_id=orig["change_id"],
    )
    assert (await lgr.get_change(orig["change_id"]))["status"] == "reverted"
    assert (await lgr.get_change(orig["change_id"]))["reverted_by_change_id"] == rb["change_id"]

    with pytest.raises(RuntimeError, match="revert_target_not_applied"):
        await lgr.record_change(
            character_name="Lanlan",
            setting_key="subtitleEnabled",
            target_scope="global",
            risk="low",
            via="rollback",
            old_value=True,
            new_value=False,
            reverts_change_id=orig["change_id"],
        )
    # Duplicate rollback must not leave an orphan row.
    assert len(await lgr.list_changes(limit=20)) == 2

    # Part B: Real ConfigManager integration test (genuine app_docs_dir attribute, no stub).
    real_docs = tmp_path / "real_cm_docs"
    real_docs.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(ConfigManager, "_get_documents_directory", lambda self: real_docs)
    real_cm = ConfigManager("TestAppSelfSettings")
    monkeypatch.setattr(ledger_mod, "get_config_manager", lambda: real_cm)

    real_ledger = SelfSettingsLedger()
    expected_db = Path(real_cm.app_docs_dir) / ledger_mod.LEDGER_FILENAME
    assert real_ledger.resolve_db_path() == expected_db
    saved = await real_ledger.record_change(
        character_name="Lanlan",
        setting_key="subtitleEnabled",
        target_scope="global",
        risk="low",
        via="tool",
        old_value=False,
        new_value=True,
    )
    assert expected_db.exists()
    assert (await real_ledger.get_change(saved["change_id"]))["new_value"] is True


@pytest.mark.asyncio
async def test_persona_backup_failure_settles_clear_and_warns(isolated_env, monkeypatch):
    from utils import recent_file
    from utils.persona_presets import list_persona_presets

    mgr = isolated_env["mgr"]
    sm = isolated_env["sm"]
    ledger = isolated_env["ledger"]
    path = isolated_env["cm"].memory_dir / "Lanlan" / "recent.json"
    recent_file.write_recent_payload(path, [{"role": "user", "content": "old"}])
    with recent_file.recent_file_access(path) as locked:
        recent_file.set_recent_pending_unlocked(locked, [{"role": "user", "content": "pending"}])

    async def settle_idle(callback):
        await callback()

    mgr.settle_session_memory_if_idle = settle_idle
    configure_host(get_init_one_catgirl=None)
    attempts = []

    def busy(directory, scope):
        attempts.append(directory)
        raise PermissionError("backup in use")

    monkeypatch.setattr(recent_file, "_clear_recovery_backups_unlocked", busy)
    preset_id = list_persona_presets()[0]["preset_id"]
    _, card = cards.create_card(
        character_name="Lanlan", lang="en", setting_key="character.persona_preset",
        risk="persona", via="tool", target_name="Lanlan",
        target_value=preset_id, old_value=None,
        restarts_session=True, clears_recent_history=True, conflict_warnings=[],
        diffs=[{"field": "character.persona_preset", "before": None, "after": preset_id}],
        short_summary="Change persona", ledger=ledger,
    )
    result = await cards.answer_card(
        card.task_id, question_id=card.question_id, choice="once", session_manager=sm,
    )
    assert result["success"] and result["outcome"] == cards.ACCEPTED
    assert json.loads(path.read_text(encoding="utf-8")) == []
    assert not recent_file.get_recent_pending(path)
    assert len(attempts) == 1  # The idle fallback must not clear again.
    assert not await ledger.list_pending_reconciliation(exclude_owner_id="next-proc")
    assert result["partial_success"] and result["recovery_backup_cleanup_failed"]
    assert result["recovery_backup_cleanup_pending"]  # Empty scan still owes a directory sync.
    assert not result.get("runtime_sync_failed")
    summary = mgr.callbacks[-1]["summary"]
    assert pss.CARD_REPORT_BACKUP_CLEANUP_WARNING["en"] in summary
    assert pss.CARD_REPORT_RUNTIME_SYNC_WARNING["en"] not in summary

    rollback = await rollback_change(result["change"]["change_id"], session_manager=sm, ledger=ledger)
    assert rollback["success"] and rollback["partial_success"]
    assert rollback["recovery_backup_cleanup_failed"] and not rollback.get("runtime_sync_failed")
    assert rollback["recovery_backup_cleanup_pending"]
    assert len(attempts) == 2
    assert not await ledger.list_pending_reconciliation(exclude_owner_id="next-proc")

    app = FastAPI()
    app.include_router(self_settings_router.router)
    client = TestClient(app, headers={"X-CSRF-Token": AUTOSTART_CSRF_TOKEN})
    # The rollback supersedes the original change's retry, even with the same UID.
    prefix = "/api/self-settings/changes"
    assert client.post(f"{prefix}/{result['change']['change_id']}/retry-backup-cleanup", json={}).status_code == 409
    isolated_env["cm"].load_root_state = lambda: {}
    monkeypatch.setattr(recent_file, "_clear_recovery_backups_unlocked", lambda _, scope: attempts.append(scope))
    assert client.post(f"{prefix}/{rollback['change']['change_id']}/retry-backup-cleanup", json={}).status_code == 200
    assert attempts[2:] == [{}]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["idle", "active", "twice", "clean"])
async def test_persona_timeout_isolates_old_lane_after_backup_failure(isolated_env, monkeypatch, mode):
    """A timed-out connector can finish old writes after the committed history reset."""
    from unittest.mock import AsyncMock

    from app.main_server.character_runtime import _SyncMessageQueue
    from main_logic import cross_server
    from main_logic.core.lifecycle import LifecycleMixin
    from main_routers.characters_router import crud
    from tests.unit.test_settle_summary_preemption import _read_recent
    from tests.unit.test_sync_connector_memory_lane import _flush_memory, _memory_routes, _turn
    from utils import recent_file
    from utils.cloudsave_runtime import fence
    from utils.llm_client import HumanMessage, messages_to_dict
    from utils.persona_presets import list_persona_presets

    cm = isolated_env["cm"]
    characters = cm.characters["\u732b\u5a18"]
    characters["Lan"] = characters.pop("Lanlan")
    cm.characters["\u5f53\u524d\u732b\u5a18"] = "Lan"
    mgr = isolated_env["mgr"]
    mgr.lanlan_name = "Lan"
    configure_host(get_init_one_catgirl=None)
    if mode == "active":
        configure_host(clear_character_recent_history=crud._clear_character_recent_history)
        mgr.is_active = True
        mgr.session = object()
    directory = cm.memory_dir / "Lan"
    directory.mkdir()
    path = directory / "recent.json"
    started, release = asyncio.Event(), asyncio.Event()
    queue = _SyncMessageQueue()
    barriers, replies = [], []

    async def delay_cache(request):
        if request.url.path == "/cache/Lan":
            started.set()
            await release.wait()

    async def capture(response):
        await response.aread()
        replies.append((response.request.url.path, response.status_code, response.json()))

    async def settle_idle(callback):
        done = LifecycleMixin._queue_session_end_memory_barrier(mgr, callback)
        barriers.append(done)
        await LifecycleMixin._wait_for_session_end_memory_barrier(
            mgr, done, callback, timeout_seconds=0.1,
        )
        return True

    async def end_session(*, after_memory_settlement, **kwargs):
        mgr.is_active = False
        mgr.session = None
        await settle_idle(after_memory_settlement)

    def busy(directory, scope):
        raise PermissionError("backup in use")

    mgr.sync_message_queue = queue
    mgr._session_end_message = lambda: {"type": "system", "data": "session end"}
    mgr.settle_session_memory_if_idle = settle_idle
    mgr.end_session = end_session
    monkeypatch.setattr(fence, "get_root_mode", lambda _: fence.ROOT_MODE_NORMAL)
    monkeypatch.setattr(cross_server, "_publish_turn_check_with_fallback", AsyncMock(return_value=True))
    async with _memory_routes(directory, monkeypatch, request=[delay_cache], response=[capture]) as manager:
        task = asyncio.create_task(cross_server.run_sync_connector(queue, "Lan", config={"bullet": False}))
        try:
            for item in _turn("old", "reply") + _turn("older", "reply"):
                queue.put_nowait(item)
            await asyncio.wait_for(started.wait(), 3)
            targets = [list_persona_presets()[0]["preset_id"]]
            if mode == "twice":
                targets.append(None)
            for target in targets:
                if target is None:
                    for item in _turn("intermediate", "reply"):
                        queue.put_nowait(item)
                with monkeypatch.context() as patch:
                    if mode != "clean":
                        patch.setattr(recent_file, "_clear_recovery_backups_unlocked", busy)
                    result = await service._apply_setting_mutation(
                        SETTING_SPECS["character.persona_preset"], target,
                        character_name="Lan", lang="en", via="tool", session_manager={"Lan": mgr},
                    )
                assert result["success"]
                assert result.get("recovery_backup_cleanup_failed", False) is (mode != "clean")
                assert not barriers[-1].done() and json.loads(path.read_bytes()) == []
                # The main loop already consumed the barrier. A replacement
                # connector must start after it even if the blocked lane dies.
                assert queue.empty()
                with recent_file.recent_file_access(path) as locked:
                    assert not recent_file.is_retired_recent_context_unlocked(
                        locked, recent_file.queue_recent_context(queue),
                    )
            backup = directory / f"recent.json.corrupt.{hashlib.sha256(b'new').hexdigest()[:16]}.bak"
            backup.write_bytes(b"new")
            recent_file.write_recent_payload(path, messages_to_dict([HumanMessage(content="new")]))
            with recent_file.recent_file_access(path) as locked:
                recent_file.set_recent_pending_unlocked(locked, [HumanMessage(content="queued")])
            release.set()
            await asyncio.wait_for(asyncio.gather(*barriers), 5)
            assert sum(url == "/cache/Lan" for url, _, _ in replies) == 1 + len(targets)
            assert all(code == 200 and body.get("status") != "error" for _, code, body in replies)
            visible = _read_recent(manager, "Lan") + recent_file.get_recent_pending(path)
            assert [m.content for m in visible] == ["new", "queued"]
            assert backup.read_bytes() == b"new"
            # Identical text on the same connector after the barrier is legitimate.
            for item in _turn("old", "reply"):
                queue.put_nowait(item)
            assert await _flush_memory(queue)
            history = _read_recent(manager, "Lan")
            assert len(history) == 4 and "old" in str(history[-2].content)
        finally:
            release.set()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            with recent_file.recent_file_access(path) as locked:
                recent_file.set_recent_pending_unlocked(locked, [])


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["retry", "uid", "generation", "redirect", "no_snapshot"])
async def test_persona_cleanup_retries_only_original_backups(isolated_env, monkeypatch, case):
    from utils import cloudsave_runtime
    from utils import recent_file
    from utils.persona_presets import list_persona_presets

    cm = isolated_env["cm"]
    cm.load_root_state = lambda: {}
    mgr = isolated_env["mgr"]
    mgr.is_active = True
    mgr.session = object()
    cm.characters["\u732b\u5a18"]["Lanlan"]["_reserved"]["character_uid"] = "original"
    path = cm.memory_dir / "Lanlan" / "recent.json"
    recent_file.write_recent_payload(path, [{"role": "user", "content": "old"}])

    def backup(data):
        target = path.with_name(f"recent.json.corrupt.{hashlib.sha256(data).hexdigest()[:16]}.bak")
        target.write_bytes(data)
        return target

    old = backup(b"old")
    reused = backup(b"same")

    def busy(directory, scope):
        raise PermissionError("backup in use")

    def unavailable(*args, **kwargs):
        raise recent_file.RecentBackupCleanupError("scan failed")

    with monkeypatch.context() as patch:
        if case == "no_snapshot":
            patch.setattr(recent_file, "clear_recovery_backups_unlocked", unavailable)
        else:
            patch.setattr(recent_file, "_clear_recovery_backups_unlocked", busy)
        result = await service._apply_setting_mutation(
            SETTING_SPECS["character.persona_preset"], list_persona_presets()[0]["preset_id"],
            character_name="Lanlan", lang="en", via="tool", session_manager=isolated_env["sm"],
        )
    assert result["success"] and result["recovery_backup_cleanup_failed"]
    assert json.loads(path.read_bytes()) == [] and old.exists()
    assert not await isolated_env["ledger"].list_pending_reconciliation(exclude_owner_id="next-proc")
    cid = result["change"]["change_id"]
    prefix = "/api/self-settings/changes"
    url = f"{prefix}/{cid}/retry-backup-cleanup"
    app = FastAPI()
    app.include_router(self_settings_router.router)
    client = TestClient(app, headers={"X-CSRF-Token": AUTOSTART_CSRF_TOKEN})

    def pending():
        change = next(c for c in client.get(prefix).json()["changes"] if c["change_id"] == cid)
        return change.get("recovery_backup_cleanup_pending", False)

    assert pending() is (case != "no_snapshot")
    history = [{"role": "user", "content": "new"}]
    recent_file.write_recent_payload(path, history)
    new = backup(b"new")
    replacement = path.with_name("replacement")
    replacement.write_bytes(b"same")
    replacement.replace(reused)
    # A delayed settlement after the failed cleanup must not clear new history.
    await mgr.ended_calls[0]["after_memory_settlement"]()
    assert json.loads(path.read_bytes()) == history and old.exists()
    if case == "uid":
        cm.characters["\u732b\u5a18"]["Lanlan"]["_reserved"]["character_uid"] = "other"
    elif case == "generation":
        recent_file.activate_recent_paths([path])
    elif case == "redirect":
        recent_file.redirect_recent_paths([path], cm.memory_dir / "Other" / "recent.json")
    try:
        if case == "retry":
            with recent_file.recent_file_access(path) as locked:
                recent_file.set_recent_pending_unlocked(locked, history)
            assert client.post(url, json={}, headers={"Origin": "https://external.example"}).status_code == 403
            assert client.post(url, content="{}").status_code == 415
            assert client.post(url, json={"scope": [new.name]}).status_code == 400
            with monkeypatch.context() as patch:
                def fenced(*args, **kwargs):
                    raise cloudsave_runtime.MaintenanceModeError("maintenance_readonly")

                patch.setattr(service, "assert_cloudsave_writable", fenced)
                assert client.post(url, json={}).status_code == 503
                assert pending() and old.exists()
            with monkeypatch.context() as patch:
                patch.setattr(recent_file, "_clear_recovery_backups_unlocked", busy)
                assert client.post(url, json={}).status_code == 503
            assert pending() and old.exists()
            assert client.post(url, json={}).json()["success"]
            assert not old.exists()
            assert recent_file.get_recent_pending(path) == history
        else:
            assert old.exists()
        assert client.post(url, json={}).status_code == 409
        assert not pending()
        assert old.exists() is (case != "retry")
        assert new.read_bytes() == b"new" and reused.read_bytes() == b"same"
        assert json.loads(path.read_bytes()) == history
    finally:
        recent_file.clear_recent_redirects([path])
        with recent_file.recent_file_access(path) as locked:
            recent_file.set_recent_pending_unlocked(locked, [])


@pytest.mark.asyncio
async def test_invariant_2_persona_preset_memory_settlement_active_idle_and_init_one_failure(isolated_env):
    """Persona preset settles queued memory writes with expected_generation and preserves recent.json on init_one failure."""
    from utils.persona_presets import list_persona_presets

    valid_preset_id = list_persona_presets()[0]["preset_id"]
    spec = resolve_setting_spec("character.persona_preset")
    assert spec is not None
    cm = isolated_env["cm"]
    sm = isolated_env["sm"]

    # (a) Active session: passes after_memory_settlement, clears with expected_generation, late callback re-clears.
    clear_events: list[tuple[str, Any]] = []
    captured_callbacks: list[Any] = []

    class _ActiveMgr:
        is_active = True
        is_starting = False
        session = object()
        websocket = _FakeWebSocket()
        _reload_pending = False

        async def end_session(self, *, by_server=False, expected_session=None, after_memory_settlement=None):
            del by_server, expected_session
            captured_callbacks.append(after_memory_settlement)

    async def _ok_init_one(_name, **_kwargs):
        return None

    async def _spy_clear(_cm, name, *, expected_generation=None):
        clear_events.append((name, expected_generation))

    sm["Lanlan"] = _ActiveMgr()
    configure_host(
        get_config_manager=lambda: cm,
        get_session_manager=lambda: sm,
        get_init_one_catgirl=lambda: _ok_init_one,
        clear_character_recent_history=_spy_clear,
    )
    res_active = await service._apply_setting_mutation(
        spec,
        valid_preset_id,
        character_name="Lanlan",
        lang="zh",
        via="tool",
        session_manager=sm,
    )
    assert res_active["success"] is True
    assert len(captured_callbacks) == 1 and callable(captured_callbacks[0])
    assert len(clear_events) == 1
    assert clear_events[0][0] == "Lanlan"
    assert isinstance(clear_events[0][1], tuple)
    await captured_callbacks[0]()
    assert len(clear_events) == 2

    # (b) Idle manager: calls settle_session_memory_if_idle and clears once inside barrier.
    clear_events.clear()
    idle_settle_calls: list[bool] = []

    class _IdleMgr:
        is_active = False
        is_starting = False
        session = None
        websocket = _FakeWebSocket()

        async def settle_session_memory_if_idle(self, callback):
            idle_settle_calls.append(True)
            await callback()

    sm["Lanlan"] = _IdleMgr()
    res_idle = await service._apply_setting_mutation(
        spec,
        None,
        character_name="Lanlan",
        lang="zh",
        via="tool",
        session_manager=sm,
    )
    assert res_idle["success"] is True
    assert idle_settle_calls == [True]
    assert len(clear_events) == 1

    # (c) init_one failure: even if end_session already ran after_memory_settlement, recent.json is NEVER cleared.
    clear_events.clear()

    class _FastSettleActiveMgr:
        is_active = True
        is_starting = False
        session = object()
        websocket = _FakeWebSocket()
        _reload_pending = False

        async def end_session(self, *, by_server=False, expected_session=None, after_memory_settlement=None):
            del by_server, expected_session
            if callable(after_memory_settlement):
                await after_memory_settlement()

    async def _boom_init_one(_name, **_kwargs):
        raise RuntimeError("init_one failed")

    sm["Lanlan"] = _FastSettleActiveMgr()
    configure_host(
        get_config_manager=lambda: cm,
        get_session_manager=lambda: sm,
        get_init_one_catgirl=lambda: _boom_init_one,
        clear_character_recent_history=_spy_clear,
    )
    res_fail = await service._apply_setting_mutation(
        spec,
        valid_preset_id,
        character_name="Lanlan",
        lang="zh",
        via="tool",
        session_manager=sm,
    )
    assert res_fail["success"] is False
    assert res_fail["error"] == "persona_preset_apply_failed"
    assert clear_events == []


@pytest.mark.asyncio
async def test_invariant_3_ui_language_lock_order_compensation_raw_override_and_monotonic_revision(
    isolated_env,
):
    """ui.language enforces lock order, compensates on rollback sync failure, checks raw_override, and bumps revision."""
    prefs = isolated_env["prefs"]
    sm = isolated_env["sm"]
    ledger = isolated_env["ledger"]
    broadcasts = isolated_env["broadcasts"]
    ui_lang_lock = isolated_env["ui_lang_lock"]
    spec = SETTING_SPECS["ui.language"]

    lock_order_observed: list[bool] = []

    async def _spy_persist_ui(normalized: str) -> dict[str, Any]:
        # Outer _UI_LANGUAGE_SYNC_LOCK MUST already be held before inner character lock is taken.
        lock_order_observed.append(ui_lang_lock.locked())
        prefs.ui_language = normalized
        return {"success": True, "language": normalized}

    configure_host(persist_ui_language_and_sync=_spy_persist_ui)

    r1 = await service._apply_setting_mutation(
        spec,
        "ja",
        character_name="Lanlan",
        lang="zh",
        via="tool",
        session_manager=sm,
    )
    r2 = await service._apply_setting_mutation(
        spec,
        "es",
        character_name="Lanlan",
        lang="zh",
        via="tool",
        session_manager=sm,
    )
    assert r1["success"] is True and r2["success"] is True
    assert lock_order_observed == [True, True]

    ui_bcasts = [b for b in broadcasts if "ui.language" in b["changed_keys"]]
    assert len(ui_bcasts) >= 2
    assert ui_bcasts[-1]["revision"] == ui_bcasts[-2]["revision"]
    assert ui_bcasts[-1]["ui_language_revision"] > ui_bcasts[-2]["ui_language_revision"]

    # Compensation restore when rolling back ui.language to None and character sync fails.
    prefs.ui_language = "ja"
    isolated_env["char_langs"]["Lanlan"] = "ja"
    rec = await ledger.record_change(
        character_name="Lanlan",
        setting_key="ui.language",
        target_scope="global",
        risk="medium",
        via="tool",
        old_value=None,
        new_value="ja",
        metadata={
            "synced_character_name": "Lanlan",
            "synced_character_language_from": None,
            "synced_character_language_to": "ja",
        },
    )

    fail_sync_calls: list[tuple[str, str]] = []

    async def _failing_char_sync(_name: str, _lang: str) -> dict[str, Any]:
        assert ui_lang_lock.locked()
        fail_sync_calls.append((_name, _lang))
        return {"success": False, "error": "char_sync_boom"}

    configure_host(apply_character_language_preference=_failing_char_sync)
    rb_fail = await rollback_change(rec["change_id"], force=False, lang="zh", session_manager=sm, ledger=ledger)
    assert rb_fail["success"] is False
    assert rb_fail["status_code"] == 500
    assert rb_fail["code"] == "char_sync_boom"
    assert len(fail_sync_calls) == 1
    # Previous override MUST be restored and ledger entry remains 'applied'!
    assert prefs.ui_language == "ja"
    assert (await ledger.get_change(rec["change_id"]))["status"] == "applied"

    # Drift check for ui.language unconditionally compares raw_override (None != "zh-CN").
    prefs.ui_language = None
    rec_zh = await ledger.record_change(
        character_name="Lanlan",
        setting_key="ui.language",
        target_scope="global",
        risk="medium",
        via="tool",
        old_value=None,
        new_value="zh-CN",
    )
    rb_drift = await rollback_change(rec_zh["change_id"], force=False, lang="zh", session_manager=sm, ledger=ledger)
    assert rb_drift["success"] is False
    assert rb_drift["status_code"] == 409
    assert rb_drift["code"] == "setting_drifted"
    assert rb_drift["current_value"] is None
    assert rb_drift["expected_value"] == "zh-CN"


@pytest.mark.asyncio
async def test_invariant_4_card_reuse_keys_and_cas_409_rereads_fresh_value(isolated_env, monkeypatch):
    """Card reuse checks all 4 CAS/rollback keys; CAS 409 on rollback re-reads fresh current_value."""
    prefs = isolated_env["prefs"]
    sm = isolated_env["sm"]
    ledger = isolated_env["ledger"]
    cards.reset_for_tests()

    # Card reuse requires matching (target_value, cas_revision, cas_hash, rollback_change_id).
    base_kwargs = dict(
        character_name="Lanlan",
        lang="en",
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
        short_summary="summary",
        cas_revision=1,
        cas_hash="h1",
        rollback_change_id="sc-1",
    )
    o1, c1 = cards.create_card(**base_kwargs)
    assert o1 == cards.ASKED
    o2, c2 = cards.create_card(**base_kwargs)
    assert o2 == cards.WAITING and c2.question_id == c1.question_id

    for diff_field, diff_val in (
        ("target_value", True),
        ("cas_revision", 2),
        ("cas_hash", "h2"),
        ("rollback_change_id", "sc-2"),
    ):
        prev_qid = c2.question_id
        o_next, c_next = cards.create_card(**{**base_kwargs, diff_field: diff_val})
        assert o_next == cards.ASKED, diff_field
        assert prev_qid in c_next.superseded_question_ids
        c2 = c_next

    # CAS 409 during rollback re-reads fresh current_value instead of returning stale initial read.
    prefs.settings["subtitleEnabled"] = True
    rec = await ledger.record_change(
        character_name="Lanlan",
        setting_key="subtitleEnabled",
        target_scope="global",
        risk="low",
        via="tool",
        old_value=False,
        new_value=True,
    )
    orig_save = prefs.save_versioned

    def _raced_save(fields, *, expected_revision=None, audit_origin="system"):
        # Simulate concurrent writer changing subtitleEnabled -> False and advancing revision before CAS commit.
        prefs.settings["subtitleEnabled"] = False
        prefs.revision += 1
        return orig_save(fields, expected_revision=expected_revision, audit_origin=audit_origin)

    monkeypatch.setattr(service, "save_global_conversation_settings_versioned", _raced_save)
    rb = await rollback_change(rec["change_id"], force=False, lang="en", session_manager=sm, ledger=ledger)
    assert rb["success"] is False
    assert rb["status_code"] == 409
    assert rb["code"] == "setting_drifted"
    assert rb["current_value"] is False
    assert rb["expected_value"] is True


@pytest.mark.asyncio
async def test_proactive_mode_custom_interval_rollback_and_screenshot_remote_guard(isolated_env, monkeypatch):
    """Switching proactive.mode preserves custom intervals for rollback; screenshot is blocked in remote mode."""
    prefs = isolated_env["prefs"]
    sm = isolated_env["sm"]
    ledger = isolated_env["ledger"]

    # Custom intervals before switching to off -> normal.
    prefs.settings["proactiveChatInterval"] = 42
    prefs.settings["proactiveVisionInterval"] = 27

    r_normal = await service._apply_setting_mutation(
        SETTING_SPECS["proactive.mode"],
        "normal",
        character_name="Lanlan",
        lang="zh",
        via="tool",
        session_manager=sm,
        ledger=ledger,
    )
    assert r_normal["success"] is True
    assert prefs.settings["proactiveChatInterval"] == 15
    assert prefs.settings["proactiveVisionInterval"] == 10

    rb = await rollback_change(r_normal["change"]["change_id"], force=False, lang="zh", session_manager=sm, ledger=ledger)
    assert rb["success"] is True
    assert prefs.settings["proactiveChatInterval"] == 42
    assert prefs.settings["proactiveVisionInterval"] == 27

    # Remote backend blocks screenshot.local_save_enabled.
    monkeypatch.setattr(service, "is_remote_backend_deployment", lambda: True)
    _mock_extractor(
        monkeypatch,
        ExtractedIntent(
            action="set",
            key="screenshot.local_save_enabled",
            value=True,
            user_requested_this_change=True,
            used_llm=True,
        ),
    )
    r_remote = await service.handle_self_settings_action(
        character_name="Lanlan",
        lang="en",
        action="set",
        request="enable local screenshot saving",
        raw_user_text="enable local screenshot saving",
        session_manager=sm,
    )
    assert r_remote["status"] == "guided"
    assert r_remote["code"] == "remote_backend_unsupported"
    assert prefs.screenshot_local_save is False


@pytest.mark.asyncio
async def test_persona_user_profile_read_merge_cas_and_user_rename_with_rest_router(isolated_env):
    """user.profile preserves untouched fields with CAS; REST router lists changes and handles 409 drift + force."""
    cm = isolated_env["cm"]
    sm = isolated_env["sm"]
    prefs = isolated_env["prefs"]
    ledger = isolated_env["ledger"]

    # Apply user.profile patch and verify untouched keys survive.
    state = await service._read_current_setting_state(SETTING_SPECS["user.profile"], "Lanlan", session_manager=sm)
    res_prof = await service._apply_setting_mutation(
        SETTING_SPECS["user.profile"],
        {"city": "Kyoto"},
        character_name="Lanlan",
        lang="en",
        via="tool",
        cas_hash=state["cas_hash"],
        session_manager=sm,
        ledger=ledger,
    )
    assert res_prof["success"] is True
    assert cm.characters["\u4e3b\u4eba"]["\u7231\u597d"] == "cats"
    assert cm.characters["\u4e3b\u4eba"]["city"] == "Kyoto"

    # Stale CAS hash detects concurrent drift.
    res_stale = await service._apply_setting_mutation(
        SETTING_SPECS["user.profile"],
        {"city": "Osaka"},
        character_name="Lanlan",
        lang="en",
        via="tool",
        cas_hash=state["cas_hash"],
        session_manager=sm,
        ledger=ledger,
    )
    assert res_stale["drifted"] is True

    # Apply user.rename and verify rename event is recorded.
    res_rename = await service._apply_setting_mutation(
        SETTING_SPECS["user.rename"],
        "AMing",
        character_name="Lanlan",
        lang="en",
        via="tool",
        session_manager=sm,
        ledger=ledger,
    )
    assert res_rename["success"] is True
    assert cm.characters["\u4e3b\u4eba"]["\u6863\u6848\u540d"] == "AMing"
    events = cm.characters["\u4e3b\u4eba"]["_reserved"]["ai_context"]["rename_events"]
    assert events[-1]["old_name"] == "XiaoMing" and events[-1]["new_name"] == "AMing"

    # Test REST router endpoints (no trailing slashes, 409 drift, force=True).
    app = FastAPI()
    app.include_router(self_settings_router.router)
    client = TestClient(app, headers={"X-CSRF-Token": AUTOSTART_CSRF_TOKEN})

    res_sub = await service._apply_setting_mutation(
        SETTING_SPECS["subtitleEnabled"],
        True,
        character_name="Lanlan",
        lang="en",
        via="tool",
        session_manager=sm,
        ledger=ledger,
    )
    cid = res_sub["change"]["change_id"]

    r_list = client.get("/api/self-settings/changes?limit=10")
    assert r_list.status_code == 200
    assert any(c["change_id"] == cid for c in r_list.json()["changes"])

    # Drift subtitleEnabled externally -> rollback returns 409 unless force=True.
    prefs.settings["subtitleEnabled"] = False
    r_409 = client.post(f"/api/self-settings/changes/{cid}/rollback", json={"force": False})
    assert r_409.status_code == 409
    assert r_409.json()["code"] == "setting_drifted"

    r_force = client.post(f"/api/self-settings/changes/{cid}/rollback", json={"force": True})
    assert r_force.status_code == 200
    assert r_force.json()["reverted_change"]["status"] == "reverted"


def test_a_change_through_the_rest_routes_needs_the_token_of_this_launch(monkeypatch):
    """A program on this computer reads the ledger without it, and neither rolls back nor cleans up."""
    asked: list[str] = []

    async def noted(change_id: str, *_args: Any, **_more: Any) -> dict[str, Any]:
        asked.append(change_id)
        return {"success": True, "change": {}, "reverted_change": {}}

    monkeypatch.setattr(self_settings_router, "rollback_change", noted)
    monkeypatch.setattr(self_settings_router, "retry_persona_backup_cleanup", noted)
    app = FastAPI()
    app.include_router(self_settings_router.router)
    client = TestClient(app)
    for action in ("rollback", "retry-backup-cleanup"):
        url = f"/api/self-settings/changes/{action}-1/{action}"
        for headers in ({}, {"X-CSRF-Token": "another"}, {"Origin": "http://testserver"}):
            refused = client.post(url, json={}, headers=headers)
            assert refused.status_code == 403 and refused.json()["code"] == "csrf_validation_failed"
        assert client.post(url, json={}, headers={"X-CSRF-Token": AUTOSTART_CSRF_TOKEN}).status_code == 200
    assert asked == ["rollback-1", "retry-backup-cleanup-1"]


@pytest.mark.asyncio
async def test_cards_persona_forbids_empty_diffs_and_answer_catches_unexpected_errors(isolated_env, monkeypatch):
    """Persona cards require non-empty diffs, and unexpected apply exceptions return FAILED + callback."""
    mgr = isolated_env["mgr"]
    sm = isolated_env["sm"]
    cards.reset_for_tests()

    with pytest.raises(ValueError, match="non-empty diffs"):
        cards.create_card(
            character_name="Lanlan",
            lang="en",
            setting_key="user.profile",
            risk="persona",
            via="tool",
            target_name="",
            target_value={"hobby": "cats"},
            old_value={"hobby": "cats"},
            restarts_session=False,
            clears_recent_history=False,
            conflict_warnings=[],
            diffs=[],
            short_summary="empty diff",
        )

    _, card = cards.create_card(
        character_name="Lanlan",
        lang="en",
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
        short_summary="automatic memory recall: on -> off",
    )

    async def _explode(*_a, **_kw):
        raise RuntimeError("disk exploded")

    monkeypatch.setattr(service, "apply_approved_card", _explode)
    res = await cards.answer_card(
        card.task_id,
        question_id=card.question_id,
        choice="once",
        session_manager=sm,
    )
    assert res["success"] is True and res["outcome"] == cards.FAILED and res["error"] == "RuntimeError"
    assert len(mgr.callbacks) == 1
    assert "RuntimeError" in mgr.callbacks[0]["summary"]
    cards.reset_for_tests()


@pytest.mark.asyncio
async def test_persona_preset_sends_reload_page_persona_code_for_non_chinese_locales(isolated_env):
    """Persona preset passes explicit RELOAD_PAGE_PERSONA code for all 6 non-Chinese locales and tolerates 2-arg stubs."""
    from utils.persona_presets import list_persona_presets

    presets = list_persona_presets()
    p1 = presets[0]["preset_id"]
    p2 = presets[1]["preset_id"] if len(presets) > 1 else None
    spec = resolve_setting_spec("character.persona_preset")
    assert spec is not None
    cm = isolated_env["cm"]
    sm = isolated_env["sm"]

    recorded_notices: list[tuple[str, str, str | None]] = []

    async def _spy_reload_3arg(_mgr, message: str, message_code: str | None = None) -> bool:
        recorded_notices.append((message, type(message).__name__, message_code))
        return True

    async def _ok_init_one(_name, **_kwargs):
        return None

    async def _noop_clear(_cm, _name, *, expected_generation=None):
        del expected_generation

    class _ActiveMgr:
        def __init__(self) -> None:
            self.is_active = True
            self.is_starting = False
            self.session = object()
            self.websocket = _FakeWebSocket()
            self.websocket_lock = asyncio.Lock()
            self._reload_pending = False

        async def end_session(self, **_kwargs):
            return None

    configure_host(
        get_config_manager=lambda: cm,
        get_session_manager=lambda: sm,
        get_init_one_catgirl=lambda: _ok_init_one,
        clear_character_recent_history=_noop_clear,
        send_reload_page_notice=_spy_reload_3arg,
    )

    for idx, locale in enumerate(("en", "ja", "ko", "ru", "es", "pt")):
        sm["Lanlan"] = _ActiveMgr()
        target = p1 if idx % 2 == 0 else p2
        res = await service._apply_setting_mutation(
            spec,
            target,
            character_name="Lanlan",
            lang=locale,
            via="tool",
            session_manager=sm,
        )
        assert res["success"] is True

    assert len(recorded_notices) == 6
    assert all(code == "RELOAD_PAGE_PERSONA" for _msg, _t, code in recorded_notices)

    # 2-arg legacy stub hook continues working without TypeError.
    stub_calls: list[str] = []

    async def _stub_2arg(_mgr, message: str) -> bool:
        stub_calls.append(message)
        return True

    sm["Lanlan"] = _ActiveMgr()
    configure_host(send_reload_page_notice=_stub_2arg)
    res_stub = await service._apply_setting_mutation(
        spec,
        None,
        character_name="Lanlan",
        lang="en",
        via="tool",
        session_manager=sm,
    )
    assert res_stub["success"] is True
    assert len(stub_calls) == 1

    # Fallback direct send_json without hook also encodes RELOAD_PAGE_PERSONA.
    old_ws = _FakeWebSocket()
    fallback_mgr = _ActiveMgr()
    fallback_mgr.websocket = old_ws
    sm["Lanlan"] = fallback_mgr
    configure_host(send_reload_page_notice=None)
    res_fb = await service._apply_setting_mutation(
        spec,
        p1,
        character_name="Lanlan",
        lang="ja",
        via="tool",
        session_manager=sm,
    )
    assert res_fb["success"] is True
    assert len(old_ws.sent) == 1
    assert old_ws.sent[0]["type"] == "reload_page"
    assert json.loads(old_ws.sent[0]["message"])["code"] == "RELOAD_PAGE_PERSONA"


@pytest.mark.asyncio
async def test_persona_preset_websocket_lock_and_fast_reconnect_preserved(isolated_env):
    """persona_preset guards websocket/_reload_pending under websocket_lock and never wipes a fast reconnect."""
    from utils.persona_presets import list_persona_presets

    presets = list_persona_presets()
    p1 = presets[0]["preset_id"]
    p2 = presets[1]["preset_id"] if len(presets) > 1 else None
    spec = resolve_setting_spec("character.persona_preset")
    assert spec is not None
    cm = isolated_env["cm"]
    sm = isolated_env["sm"]

    class _SpyLock:
        def __init__(self) -> None:
            self._lock = asyncio.Lock()
            self.enter_count = 0

        async def __aenter__(self) -> None:
            await self._lock.acquire()
            self.enter_count += 1

        async def __aexit__(self, exc_type, exc, tb) -> None:
            self._lock.release()

    async def _noop_clear(_cm, _name, *, expected_generation=None):
        del expected_generation

    async def _ok_reload(_mgr, _msg, message_code=None) -> bool:
        del message_code
        return True

    # Case A: fast WS reconnect during end_session + in-place manager reuse.
    old_ws_a = _FakeWebSocket()
    new_ws_a = _FakeWebSocket()
    lock_a = _SpyLock()
    init_kwargs_a: list[dict[str, Any]] = []

    class _MgrReconnectInEndSession:
        def __init__(self) -> None:
            self.is_active = True
            self.is_starting = False
            self.session = object()
            self.websocket = old_ws_a
            self.websocket_lock = lock_a
            self._reload_pending = False

        async def end_session(self, **_kwargs):
            # Simulate a fast client reload reconnecting on /ws before end_session returns.
            async with self.websocket_lock:
                self.websocket = new_ws_a
                self._reload_pending = False

    mgr_a = _MgrReconnectInEndSession()
    sm["Lanlan"] = mgr_a

    async def _init_inplace_a(_name, **kwargs):
        init_kwargs_a.append(dict(kwargs))
        # In-place reuse: sm["Lanlan"] remains mgr_a.

    configure_host(
        get_config_manager=lambda: cm,
        get_session_manager=lambda: sm,
        get_init_one_catgirl=lambda: _init_inplace_a,
        clear_character_recent_history=_noop_clear,
        send_reload_page_notice=_ok_reload,
    )
    res_a = await service._apply_setting_mutation(
        spec,
        p1,
        character_name="Lanlan",
        lang="en",
        via="tool",
        session_manager=sm,
    )
    assert res_a["success"] is True
    assert init_kwargs_a == [{"is_new": False}]
    assert mgr_a.websocket is new_ws_a
    assert mgr_a._reload_pending is False
    assert lock_a.enter_count >= 3

    # Case B: fast WS reconnect DURING init_one with in-place manager reuse.
    old_ws_b = _FakeWebSocket()
    new_ws_b = _FakeWebSocket()
    lock_b = _SpyLock()
    init_kwargs_b: list[dict[str, Any]] = []

    class _MgrReconnectInInitOne:
        def __init__(self) -> None:
            self.is_active = True
            self.is_starting = False
            self.session = object()
            self.websocket = old_ws_b
            self.websocket_lock = lock_b
            self._reload_pending = False

        async def end_session(self, **_kwargs):
            return None

    mgr_b = _MgrReconnectInInitOne()
    sm["Lanlan"] = mgr_b

    async def _init_inplace_b(_name, **kwargs):
        init_kwargs_b.append(dict(kwargs))
        # Fresh WS reconnects during init_one on the reused manager.
        async with mgr_b.websocket_lock:
            mgr_b.websocket = new_ws_b
            mgr_b._reload_pending = False

    configure_host(get_init_one_catgirl=lambda: _init_inplace_b)
    res_b = await service._apply_setting_mutation(
        spec,
        p2,
        character_name="Lanlan",
        lang="en",
        via="tool",
        session_manager=sm,
    )
    assert res_b["success"] is True
    assert init_kwargs_b == [{"is_new": False, "reload_pending": True}]
    assert mgr_b.websocket is new_ws_b
    assert mgr_b._reload_pending is False
    assert lock_b.enter_count >= 4

    # Case C: no reconnect occurred; stale old_ws still attached after init_one IS detached under lock.
    old_ws_c = _FakeWebSocket()
    lock_c = _SpyLock()

    mgr_c = _MgrReconnectInInitOne()
    mgr_c.websocket = old_ws_c
    mgr_c.websocket_lock = lock_c
    sm["Lanlan"] = mgr_c

    async def _init_inplace_c(_name, **_kwargs):
        return None

    configure_host(get_init_one_catgirl=lambda: _init_inplace_c)
    res_c = await service._apply_setting_mutation(
        spec,
        p1,
        character_name="Lanlan",
        lang="en",
        via="tool",
        session_manager=sm,
    )
    assert res_c["success"] is True
    assert mgr_c.websocket is None
    assert mgr_c._reload_pending is True
    assert lock_c.enter_count >= 4


@pytest.mark.asyncio
async def test_persona_preset_late_settlement_ownership_surgical_rollback_and_cancellation(isolated_env):
    """Late settlement is skipped after newer preset commits, failure rollback is surgical, and cancellation is shielded."""
    from utils.config_manager import get_reserved, set_reserved
    from utils.persona_presets import list_persona_presets

    presets = list_persona_presets()
    p1 = presets[0]["preset_id"]
    p2 = presets[1]["preset_id"] if len(presets) > 1 else None
    spec = resolve_setting_spec("character.persona_preset")
    assert spec is not None
    cm = isolated_env["cm"]
    sm = isolated_env["sm"]
    ledger = isolated_env["ledger"]

    # (i) Late-settlement ownership: Change A captures cb_a, Change B commits, delayed cb_a must NOT wipe B's recent.json.
    clear_events: list[str] = []
    callbacks: list[Any] = []

    class _ActiveMgr:
        def __init__(self) -> None:
            self.is_active = True
            self.is_starting = False
            self.session = object()
            self.websocket = _FakeWebSocket()
            self.websocket_lock = asyncio.Lock()
            self._reload_pending = False

        async def end_session(self, *, by_server=False, expected_session=None, after_memory_settlement=None):
            del by_server, expected_session
            callbacks.append(after_memory_settlement)

    async def _ok_init_one(_name, **_kwargs):
        return None

    async def _spy_clear(_cm, name, *, expected_generation=None):
        del expected_generation
        clear_events.append(name)

    configure_host(
        get_config_manager=lambda: cm,
        get_session_manager=lambda: sm,
        get_init_one_catgirl=lambda: _ok_init_one,
        clear_character_recent_history=_spy_clear,
    )

    sm["Lanlan"] = _ActiveMgr()
    res_a = await service._apply_setting_mutation(
        spec,
        p1,
        character_name="Lanlan",
        lang="en",
        via="tool",
        session_manager=sm,
        ledger=ledger,
    )
    assert res_a["success"] is True
    assert len(callbacks) == 1 and len(clear_events) == 1
    cb_a = callbacks[0]

    # Commit Preset Change B (different preset).
    sm["Lanlan"] = _ActiveMgr()
    res_b = await service._apply_setting_mutation(
        spec,
        p2,
        character_name="Lanlan",
        lang="en",
        via="tool",
        session_manager=sm,
        ledger=ledger,
    )
    assert res_b["success"] is True
    assert len(callbacks) == 2 and len(clear_events) == 2
    cb_b = callbacks[1]

    # Delayed callback from Change A MUST be ignored because Change B now owns the persona.
    await cb_a()
    assert len(clear_events) == 2

    # External disk edit to persona_override (outside self_settings) also revokes cb_b's ownership.
    set_reserved(
        cm.characters["\u732b\u5a18"]["Lanlan"],
        "persona_override",
        {"preset_id": "external_override", "selected_at": "2099-01-01T00:00:00Z"},
    )
    await cb_b()
    assert len(clear_events) == 2

    # (ii) Surgical failure rollback preserves concurrent edits to unrelated character/user fields.
    clear_events.clear()
    before_override = copy.deepcopy(get_reserved(cm.characters["\u732b\u5a18"]["Lanlan"], "persona_override"))

    async def _concurrent_edit_then_fail_init_one(_name, **_kwargs):
        # Concurrent writer edits user profile while persona_preset is unlocked during init_one.
        cm.characters["\u4e3b\u4eba"]["hobby"] = "astronomy"
        raise RuntimeError("init_one boom")

    sm["Lanlan"] = _ActiveMgr()
    configure_host(get_init_one_catgirl=lambda: _concurrent_edit_then_fail_init_one)
    res_fail = await service._apply_setting_mutation(
        spec,
        p1,
        character_name="Lanlan",
        lang="en",
        via="tool",
        session_manager=sm,
        ledger=ledger,
    )
    assert res_fail["success"] is False
    assert res_fail["error"] == "persona_preset_apply_failed"
    assert get_reserved(cm.characters["\u732b\u5a18"]["Lanlan"], "persona_override") == before_override
    assert cm.characters["\u4e3b\u4eba"]["hobby"] == "astronomy"
    assert clear_events == []

    # (iii) Cancellation mid-persona_preset (after disk save) is shielded: completes init_one + clear + ledger.
    clear_events.clear()
    entered_init = asyncio.Event()
    release_init = asyncio.Event()

    async def _gated_init_one(_name, **_kwargs):
        entered_init.set()
        await release_init.wait()

    sm["Lanlan"] = _ActiveMgr()
    configure_host(get_init_one_catgirl=lambda: _gated_init_one)
    before_changes = await ledger.list_changes(limit=50)
    task = asyncio.create_task(
        service._apply_setting_mutation(
            spec,
            p1,
            character_name="Lanlan",
            lang="en",
            via="tool",
            session_manager=sm,
            ledger=ledger,
        )
    )
    try:
        await asyncio.wait_for(entered_init.wait(), timeout=5.0)
        task.cancel()
        await asyncio.sleep(0)
        release_init.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=5.0)
    finally:
        release_init.set()
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    after_changes = await ledger.list_changes(limit=50)
    assert len(after_changes) == len(before_changes) + 1
    assert after_changes[0]["setting_key"] == "character.persona_preset"
    assert after_changes[0]["new_value"] == p1
    assert get_reserved(cm.characters["\u732b\u5a18"]["Lanlan"], "persona_override")["preset_id"] == p1
    assert len(clear_events) == 1


@pytest.mark.asyncio
async def test_concurrent_force_rollback_does_not_mutate_disk_or_hooks_for_loser(isolated_env, monkeypatch):
    """Racing force=True rollbacks serialize under lock and return 409 already_reverted without mutating disk."""
    from utils.persona_presets import list_persona_presets

    prefs = isolated_env["prefs"]
    cm = isolated_env["cm"]
    sm = isolated_env["sm"]
    ledger = isolated_env["ledger"]
    broadcasts = isolated_env["broadcasts"]
    orig_get_change = ledger.get_change

    # (a) Conversation setting: racing force=True rollbacks write disk & broadcast exactly once.
    res_conv = await service._apply_setting_mutation(
        SETTING_SPECS["subtitleEnabled"],
        True,
        character_name="Lanlan",
        lang="en",
        via="tool",
        session_manager=sm,
        ledger=ledger,
    )
    cid_conv = res_conv["change"]["change_id"]
    broadcasts.clear()

    write_calls = 0
    orig_save_conv = prefs.save_versioned
    orig_finalize = ledger.finalize_change
    entered_first_record = asyncio.Event()
    second_conv_read_applied = asyncio.Event()
    release_first_record = asyncio.Event()

    def _counting_save_conv(fields, expected_revision=None, audit_origin="user"):
        nonlocal write_calls
        write_calls += 1
        return orig_save_conv(fields, expected_revision=expected_revision, audit_origin=audit_origin)

    async def _gated_finalize(change_id, **kwargs):
        row = await orig_get_change(change_id)
        if row and row.get("via") == "rollback" and not entered_first_record.is_set():
            entered_first_record.set()
            await release_first_record.wait()
        return await orig_finalize(change_id, **kwargs)

    async def _watch_conv_get(cid: str):
        rec = await orig_get_change(cid)
        if cid == cid_conv and entered_first_record.is_set() and rec and rec.get("status") == "applied":
            second_conv_read_applied.set()
        return rec

    monkeypatch.setattr(service, "save_global_conversation_settings_versioned", _counting_save_conv)
    monkeypatch.setattr(ledger, "finalize_change", _gated_finalize)
    monkeypatch.setattr(ledger, "get_change", _watch_conv_get)

    t1 = asyncio.create_task(service.rollback_change(cid_conv, force=True, session_manager=sm, ledger=ledger))
    t2: asyncio.Task[Any] | None = None
    try:
        await asyncio.wait_for(entered_first_record.wait(), timeout=5.0)
        t2 = asyncio.create_task(service.rollback_change(cid_conv, force=True, session_manager=sm, ledger=ledger))
        await asyncio.wait_for(second_conv_read_applied.wait(), timeout=5.0)
        release_first_record.set()
        r1, r2 = await asyncio.wait_for(asyncio.gather(t1, t2), timeout=5.0)
    finally:
        release_first_record.set()
        for pending in (t1, t2):
            if pending is not None and not pending.done():
                pending.cancel()
        await asyncio.gather(*(p for p in (t1, t2) if p is not None), return_exceptions=True)

    statuses = sorted([r1["status_code"], r2["status_code"]])
    assert statuses == [200, 409]
    loser = r1 if r1["status_code"] == 409 else r2
    assert loser["code"] == "already_reverted"
    assert write_calls == 1
    assert len(broadcasts) == 1

    # (b) character_language: racing force=True rollbacks invoke apply hook exactly once.
    monkeypatch.setattr(ledger, "finalize_change", orig_finalize)
    monkeypatch.setattr(ledger, "get_change", orig_get_change)
    lang_apply_calls = 0
    current_char_lang = {"value": "zh-CN"}
    entered_lang_apply = asyncio.Event()
    second_lang_read_applied = asyncio.Event()
    release_lang_apply = asyncio.Event()

    async def _read_char_lang(_name: str) -> str:
        return current_char_lang["value"]

    async def _apply_char_lang(_name: str, target_lang: str) -> dict[str, Any]:
        nonlocal lang_apply_calls
        lang_apply_calls += 1
        if lang_apply_calls == 2:
            # First rollback call holds _CHARACTER_LANGUAGE_SETTING_LOCK while second queues behind it.
            entered_lang_apply.set()
            await release_lang_apply.wait()
        prev = current_char_lang["value"]
        current_char_lang["value"] = target_lang
        return {"success": True, "language": target_lang, "previous_language": prev}

    configure_host(
        read_character_language_preference=_read_char_lang,
        apply_character_language_preference=_apply_char_lang,
    )
    res_lang = await service._apply_setting_mutation(
        SETTING_SPECS["character.language_preference"],
        "ja-JP",
        character_name="Lanlan",
        lang="en",
        via="tool",
        session_manager=sm,
        ledger=ledger,
    )
    cid_lang = res_lang["change"]["change_id"]
    assert lang_apply_calls == 1

    async def _watch_lang_get(cid: str):
        rec = await orig_get_change(cid)
        if cid == cid_lang and entered_lang_apply.is_set() and rec and rec.get("status") == "applied":
            second_lang_read_applied.set()
        return rec

    monkeypatch.setattr(ledger, "get_change", _watch_lang_get)

    lt1 = asyncio.create_task(service.rollback_change(cid_lang, force=True, session_manager=sm, ledger=ledger))
    lt2: asyncio.Task[Any] | None = None
    try:
        await asyncio.wait_for(entered_lang_apply.wait(), timeout=5.0)
        lt2 = asyncio.create_task(service.rollback_change(cid_lang, force=True, session_manager=sm, ledger=ledger))
        await asyncio.wait_for(second_lang_read_applied.wait(), timeout=5.0)
        release_lang_apply.set()
        lr1, lr2 = await asyncio.wait_for(asyncio.gather(lt1, lt2), timeout=5.0)
    finally:
        release_lang_apply.set()
        for pending in (lt1, lt2):
            if pending is not None and not pending.done():
                pending.cancel()
        await asyncio.gather(*(p for p in (lt1, lt2) if p is not None), return_exceptions=True)

    assert sorted([lr1["status_code"], lr2["status_code"]]) == [200, 409]
    assert (lr1 if lr1["status_code"] == 409 else lr2)["code"] == "already_reverted"
    assert lang_apply_calls == 2  # 1 forward apply + 1 winning rollback (0 for loser!)

    # (c) persona_preset: racing force=True rollbacks invoke asave_characters & init_one once for winner, 0 for loser.
    monkeypatch.setattr(ledger, "get_change", orig_get_change)
    p1 = list_persona_presets()[0]["preset_id"]
    init_calls = 0
    save_calls = 0
    orig_asave = cm.asave_characters
    entered_persona_init = asyncio.Event()
    second_persona_read_applied = asyncio.Event()
    release_persona_init = asyncio.Event()

    async def _counting_asave(data):
        nonlocal save_calls
        save_calls += 1
        return await orig_asave(data)

    async def _gated_persona_init(_name, **_kwargs):
        nonlocal init_calls
        init_calls += 1
        if init_calls == 2:
            entered_persona_init.set()
            await release_persona_init.wait()

    async def _noop_clear(_cm, _name, *, expected_generation=None):
        del expected_generation

    monkeypatch.setattr(cm, "asave_characters", _counting_asave)
    configure_host(
        get_init_one_catgirl=lambda: _gated_persona_init,
        clear_character_recent_history=_noop_clear,
    )
    res_p = await service._apply_setting_mutation(
        SETTING_SPECS["character.persona_preset"],
        p1,
        character_name="Lanlan",
        lang="en",
        via="tool",
        session_manager=sm,
        ledger=ledger,
    )
    cid_p = res_p["change"]["change_id"]
    assert save_calls == 1 and init_calls == 1

    async def _watch_persona_get(cid: str):
        rec = await orig_get_change(cid)
        if cid == cid_p and entered_persona_init.is_set() and rec and rec.get("status") == "applied":
            second_persona_read_applied.set()
        return rec

    monkeypatch.setattr(ledger, "get_change", _watch_persona_get)

    pt1 = asyncio.create_task(service.rollback_change(cid_p, force=True, session_manager=sm, ledger=ledger))
    pt2: asyncio.Task[Any] | None = None
    try:
        await asyncio.wait_for(entered_persona_init.wait(), timeout=5.0)
        pt2 = asyncio.create_task(service.rollback_change(cid_p, force=True, session_manager=sm, ledger=ledger))
        await asyncio.wait_for(second_persona_read_applied.wait(), timeout=5.0)
        release_persona_init.set()
        pr1, pr2 = await asyncio.wait_for(asyncio.gather(pt1, pt2), timeout=5.0)
    finally:
        release_persona_init.set()
        for pending in (pt1, pt2):
            if pending is not None and not pending.done():
                pending.cancel()
        await asyncio.gather(*(p for p in (pt1, pt2) if p is not None), return_exceptions=True)

    assert sorted([pr1["status_code"], pr2["status_code"]]) == [200, 409]
    assert (pr1 if pr1["status_code"] == 409 else pr2)["code"] == "already_reverted"
    assert save_calls == 2 and init_calls == 2  # 1 forward + 1 winning rollback (0 for loser!)


@pytest.mark.asyncio
async def test_codex_p2_1_cancellation_completes_post_lock_noise_reduction_and_broadcast(
    isolated_env,
    monkeypatch: pytest.MonkeyPatch,
):
    """Mid-commit cancellation still completes post-lock nr_hook and WS broadcast before propagating CancelledError."""
    prefs = isolated_env["prefs"]
    sm = isolated_env["sm"]
    ledger = isolated_env["ledger"]
    broadcasts = isolated_env["broadcasts"]
    broadcasts.clear()

    entered_ledger = asyncio.Event()
    release_ledger = asyncio.Event()
    orig_finalize = ledger.finalize_change

    async def _gated_finalize(*args, **kwargs):
        entered_ledger.set()
        await release_ledger.wait()
        return await orig_finalize(*args, **kwargs)

    nr_events: list[tuple[bool, bool]] = []
    broadcast_lock_states: list[bool] = []

    async def _spy_nr(enabled: bool) -> None:
        nr_events.append((enabled, service._GLOBAL_CONVERSATION_SETTINGS_LOCK.locked()))

    import inspect
    from utils import chat_avatar_connections

    orig_notify = getattr(chat_avatar_connections, "notify_conversation_settings_changed", None)

    async def _spy_notify(revision: int, changed_keys: list[str], **kwargs: Any) -> None:
        broadcast_lock_states.append(service._GLOBAL_CONVERSATION_SETTINGS_LOCK.locked())
        if callable(orig_notify):
            res = orig_notify(revision, changed_keys, **kwargs)
            if inspect.isawaitable(res):
                await res

    monkeypatch.setattr(chat_avatar_connections, "notify_conversation_settings_changed", _spy_notify, raising=False)
    monkeypatch.setattr(ledger, "finalize_change", _gated_finalize)
    configure_host(apply_noise_reduction_if_current=_spy_nr)

    task = asyncio.create_task(
        service._apply_setting_mutation(
            SETTING_SPECS["noiseReductionEnabled"],
            True,
            character_name="Lanlan",
            lang="en",
            via="tool",
            session_manager=sm,
            ledger=ledger,
        )
    )
    try:
        await asyncio.wait_for(entered_ledger.wait(), timeout=5.0)
        task.cancel()
        await asyncio.sleep(0)
        release_ledger.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=5.0)
    finally:
        release_ledger.set()
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    assert prefs.settings["noiseReductionEnabled"] is True
    rows = await ledger.list_changes(limit=10)
    assert len(rows) == 1 and rows[0]["setting_key"] == "noiseReductionEnabled" and rows[0]["new_value"] is True
    assert nr_events == [(True, False)]
    assert broadcast_lock_states == [False]
    assert len(broadcasts) == 1
    assert broadcasts[0]["changed_keys"] == ["noiseReductionEnabled"]


@pytest.mark.asyncio
async def test_codex_p2_2_character_language_atomic_cas_against_racing_endpoint_put(
    isolated_env,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    """character.language_preference CAS verifies durable locale atomically inside character_config_mutation_lock."""
    from main_routers.characters_router import language_preference as lang_pref

    sm = isolated_env["sm"]
    ledger = isolated_env["ledger"]
    spec = SETTING_SPECS["character.language_preference"]

    durable_state: dict[str, Any] = {"language": "zh-CN", "order": 1}
    put_calls: list[str] = []
    clear_calls: list[str] = []

    fake_cm = SimpleNamespace(memory_dir=tmp_path)
    (tmp_path / "Lanlan").mkdir(parents=True, exist_ok=True)
    (tmp_path / "Lanlan" / "recent.json").write_text("[]", encoding="utf-8")

    async def _fake_load_existing(name: str):
        return fake_cm, {"\u732b\u5a18": {name: {}}}

    async def _fake_memory_locale(method: str, _name: str, *, language: str | None = None) -> dict[str, Any]:
        if method == "GET":
            return {
                "success": True,
                "language": durable_state["language"],
                "order": durable_state["order"],
            }
        prev = durable_state["language"]
        durable_state["order"] += 1
        durable_state["language"] = language
        put_calls.append(str(language))
        return {
            "success": True,
            "language": language,
            "previous_language": prev,
            "changed": prev != language,
            "order": durable_state["order"],
        }

    async def _spy_clear(_cm, name: str, *, expected_generation=None):
        del expected_generation
        clear_calls.append(name)

    monkeypatch.setattr(lang_pref, "_load_existing_character", _fake_load_existing)
    monkeypatch.setattr(lang_pref, "_request_memory_prompt_locale", _fake_memory_locale)
    monkeypatch.setattr(lang_pref, "_clear_character_recent_history", _spy_clear)
    monkeypatch.setattr(lang_pref, "get_session_manager", lambda: {})

    async def _read_durable(name: str) -> str | None:
        lang_val, _order = await lang_pref._read_durable_locale(name)
        return lang_val

    # Inject a racing REST endpoint PUT strictly between self_settings' pre-lock read and apply_character_language_preference.
    raced = {"done": False}

    async def _apply_with_race(name: str, language: str, *, expected_language: object = lang_pref._UNSET_EXPECTED_LANGUAGE):
        if not raced["done"]:
            raced["done"] = True
            # Racing REST PUT commits "ko-KR" under character_config_mutation_lock right before self_settings enters.
            rest_res = await lang_pref.apply_character_language_preference(name, "ko-KR")
            assert rest_res["success"] is True
        return await lang_pref.apply_character_language_preference(
            name,
            language,
            expected_language=expected_language,
        )

    configure_host(
        read_character_language_preference=_read_durable,
        apply_character_language_preference=_apply_with_race,
    )

    state_before = await service._read_current_setting_state(spec, "Lanlan", session_manager=sm)
    assert state_before["value"] == "zh-CN"

    # (a) CAS mutation with stale expected "zh-CN" detects the racing REST PUT to "ko-KR" atomically under lock.
    res_drifted = await service._apply_setting_mutation(
        spec,
        "ja-JP",
        character_name="Lanlan",
        lang="en",
        via="tool",
        cas_hash=state_before["cas_hash"],
        session_manager=sm,
        ledger=ledger,
    )
    assert res_drifted["success"] is False
    assert res_drifted["drifted"] is True
    assert res_drifted["current_value"] == "ko"
    assert durable_state["language"] == "ko"
    assert put_calls == ["ko"]  # self_settings did NOT overwrite "ko" with "ja"
    assert await ledger.list_changes(limit=10) == []

    # (b) Non-CAS apply (force / direct) records authoritative previous_language read inside the lock ("ko").
    res_force = await service._apply_setting_mutation(
        spec,
        "ja",
        character_name="Lanlan",
        lang="en",
        via="tool",
        cas_hash=None,
        session_manager=sm,
        ledger=ledger,
    )
    assert res_force["success"] is True
    assert res_force["old_value"] == "ko"
    assert res_force["change"]["old_value"] == "ko"
    assert res_force["change"]["new_value"] == "ja"
    assert durable_state["language"] == "ja"


@pytest.mark.asyncio
async def test_codex_p2_3_persona_preset_rejects_when_session_is_starting(isolated_env, monkeypatch: pytest.MonkeyPatch):
    """persona_preset rejects cleanly with retryable session_starting when mgr.is_starting is True (zero disk/history mutation)."""
    from utils.config_manager import get_reserved
    from utils.persona_presets import list_persona_presets

    presets = list_persona_presets()
    p1 = presets[0]["preset_id"]
    spec = resolve_setting_spec("character.persona_preset")
    assert spec is not None
    cm = isolated_env["cm"]
    sm = isolated_env["sm"]
    ledger = isolated_env["ledger"]
    cards.reset_for_tests()

    save_calls = 0
    init_calls = 0
    clear_calls = 0
    orig_asave = cm.asave_characters

    async def _counting_asave(data):
        nonlocal save_calls
        save_calls += 1
        return await orig_asave(data)

    async def _counting_init(_name, **_kwargs):
        nonlocal init_calls
        init_calls += 1

    async def _counting_clear(_cm, _name, *, expected_generation=None):
        nonlocal clear_calls
        del expected_generation
        clear_calls += 1

    monkeypatch.setattr(cm, "asave_characters", _counting_asave)
    configure_host(
        get_config_manager=lambda: cm,
        get_session_manager=lambda: sm,
        get_init_one_catgirl=lambda: _counting_init,
        clear_character_recent_history=_counting_clear,
    )

    class _StartingMgr:
        def __init__(self, *, starting: bool) -> None:
            self.is_active = False
            self.is_starting = starting
            self.session = None
            self.websocket = _FakeWebSocket()
            self.websocket_lock = asyncio.Lock()
            self.callbacks: list[dict[str, Any]] = []

        def submit_proactive_callback(self, payload: dict[str, Any]) -> None:
            self.callbacks.append(copy.deepcopy(payload))

    # (a) Direct apply while is_starting=True: rejected before disk save, init_one, clear, or ledger write.
    sm["Lanlan"] = _StartingMgr(starting=True)
    res_busy = await service._apply_setting_mutation(
        spec,
        p1,
        character_name="Lanlan",
        lang="en",
        via="tool",
        session_manager=sm,
        ledger=ledger,
    )
    assert res_busy == {"success": False, "error": "session_starting"}
    assert save_calls == 0 and init_calls == 0 and clear_calls == 0
    assert get_reserved(cm.characters["\u732b\u5a18"]["Lanlan"], "persona_override", default=None) is None
    assert await ledger.list_changes(limit=10) == []

    # (b) Card approval while is_starting=True cleanly reports FAILED/session_starting and delivers callback.
    _, card = cards.create_card(
        character_name="Lanlan",
        lang="en",
        setting_key="character.persona_preset",
        risk="persona",
        via="tool",
        target_name="Lanlan",
        target_value=p1,
        old_value=None,
        restarts_session=True,
        clears_recent_history=True,
        conflict_warnings=[],
        diffs=[{"field": "character.persona_preset", "before": "default", "after": p1}],
        short_summary=f"persona preset: default -> {p1}",
    )
    ans = await cards.answer_card(
        card.task_id,
        question_id=card.question_id,
        choice="once",
        session_manager=sm,
    )
    assert ans["success"] is True and ans["outcome"] == cards.FAILED and ans["error"] == "session_starting"
    assert len(sm["Lanlan"].callbacks) == 1
    assert "session_starting" in sm["Lanlan"].callbacks[0]["summary"]
    assert save_calls == 0 and init_calls == 0 and clear_calls == 0

    # (c) Commit while idle, then attempt rollback while is_starting=True -> 409 session_starting, ledger stays applied.
    sm["Lanlan"] = _StartingMgr(starting=False)
    res_ok = await service._apply_setting_mutation(
        spec,
        p1,
        character_name="Lanlan",
        lang="en",
        via="tool",
        session_manager=sm,
        ledger=ledger,
    )
    assert res_ok["success"] is True
    cid = res_ok["change"]["change_id"]
    assert save_calls == 1 and init_calls == 1 and clear_calls == 1

    sm["Lanlan"] = _StartingMgr(starting=True)
    rb_busy = await service.rollback_change(cid, force=False, lang="en", session_manager=sm, ledger=ledger)
    assert rb_busy == {"success": False, "status_code": 409, "code": "session_starting"}
    assert save_calls == 1 and init_calls == 1 and clear_calls == 1
    assert (await ledger.get_change(cid))["status"] == "applied"
    assert get_reserved(cm.characters["\u732b\u5a18"]["Lanlan"], "persona_override")["preset_id"] == p1
    cards.reset_for_tests()


@pytest.mark.asyncio
async def test_coderabbit_extractor_truncation_forces_card_and_missing_value_vs_null(
    isolated_env,
    monkeypatch: pytest.MonkeyPatch,
):
    """Truncated raw_user_text forces confirmation card; action=set rejects missing value while preserving explicit null."""
    from utils import llm_client as llm_client_mod

    cm = isolated_env["cm"]
    sm = isolated_env["sm"]
    mgr = isolated_env["mgr"]
    prefs = isolated_env["prefs"]
    cards.reset_for_tests()

    queued: list[dict[str, Any]] = []

    class _FakeLLM:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return False

        async def ainvoke(self, _messages):
            return SimpleNamespace(content=json.dumps(queued.pop(0)))

    async def _fake_create_llm(*_a, **_kw):
        return _FakeLLM()

    monkeypatch.setattr(llm_client_mod, "create_chat_llm_async", _fake_create_llm)

    # Item #2: >128-token raw_user_text is truncated -> still extracts intent, but forces user_requested_this_change=False.
    long_user_text = " ".join(["Please keep chatting about music and movies and games"] * 25) + " actually do not turn on subtitles"
    assert count_tokens(long_user_text) > SELF_SETTINGS_EXTRACTOR_INPUT_MAX_TOKENS
    queued.append(
        {
            "action": "set",
            "key": "subtitleEnabled",
            "value": True,
            "user_requested_this_change": True,
            "confidence": 0.95,
        }
    )
    intent = await extract_intent_with_llm(
        action="set",
        request="turn on subtitles",
        raw_user_text=long_user_text,
        config_manager=cm,
    )
    assert intent is not None
    assert intent.key == "subtitleEnabled" and intent.value is True
    assert intent.user_requested_this_change is False

    # End-to-end through handle_self_settings_action: truncated utterance downgrades LOW to confirmation card.
    queued.append(
        {
            "action": "set",
            "key": "subtitleEnabled",
            "value": True,
            "user_requested_this_change": True,
            "confidence": 0.95,
        }
    )
    res_card = await service.handle_self_settings_action(
        character_name="Lanlan",
        lang="en",
        action="set",
        request="turn on subtitles",
        raw_user_text=long_user_text,
        websocket=mgr.websocket,
        session_manager=sm,
    )
    assert res_card["status"] == "card_sent"
    assert prefs.settings["subtitleEnabled"] is False
    cards.reset_for_tests()

    # Item #3: action=set distinguishes omitted "value" key (rejected) vs explicit JSON null (reset-to-default).
    queued.append(
        {
            "action": "set",
            "key": "character.persona_preset",
            "user_requested_this_change": True,
            "confidence": 0.9,
        }
    )
    res_missing = await extract_intent_with_llm(
        action="set",
        request="change persona preset",
        raw_user_text="change persona preset",
        config_manager=cm,
    )
    assert res_missing is None

    queued.append(
        {
            "action": "set",
            "key": "character.persona_preset",
            "value": None,
            "user_requested_this_change": True,
            "confidence": 0.95,
        }
    )
    res_null = await extract_intent_with_llm(
        action="set",
        request="reset persona preset to default",
        raw_user_text="reset persona preset to default",
        config_manager=cm,
    )
    assert res_null is not None
    assert res_null.key == "character.persona_preset" and res_null.value is None

    # Item #9: zh / zh-TW proactive_main_switch_off copy must not claim "已记录"/"已記錄" pre-approval.
    assert "\u5df2\u8bb0\u5f55" not in pss.CONFLICT_PROACTIVE_MAIN_SWITCH_OFF["zh"]
    assert "\u5df2\u8a18\u9304" not in pss.CONFLICT_PROACTIVE_MAIN_SWITCH_OFF["zh-TW"]


@pytest.mark.asyncio
async def test_coderabbit_persona_preset_surgical_rollback_preserves_concurrent_system_prompt_edit(isolated_env):
    """persona_preset failure rollback restores system_prompt only if untouched since strip; preserves concurrent edits."""
    from utils.config_manager import get_reserved, set_reserved
    from utils.persona_presets import list_persona_presets

    p1 = list_persona_presets()[0]["preset_id"]
    spec = resolve_setting_spec("character.persona_preset")
    assert spec is not None
    cm = isolated_env["cm"]
    sm = isolated_env["sm"]
    ledger = isolated_env["ledger"]

    original_prompt = "Base custom prompt\n<NEKO_PERSONA_SELECTION>old generated block</NEKO_PERSONA_SELECTION>"
    set_reserved(cm.characters["\u732b\u5a18"]["Lanlan"], "system_prompt", original_prompt)

    # (a) No concurrent system_prompt edit: init_one failure restores both persona_override and original system_prompt.
    async def _fail_init_only(_name, **_kwargs):
        raise RuntimeError("init_one boom")

    configure_host(get_init_one_catgirl=lambda: _fail_init_only)
    res_a = await service._apply_setting_mutation(
        spec,
        p1,
        character_name="Lanlan",
        lang="en",
        via="tool",
        session_manager=sm,
        ledger=ledger,
    )
    assert res_a["success"] is False and res_a["error"] == "persona_preset_apply_failed"
    assert get_reserved(cm.characters["\u732b\u5a18"]["Lanlan"], "persona_override", default=None) is None
    assert get_reserved(cm.characters["\u732b\u5a18"]["Lanlan"], "system_prompt") == original_prompt

    # (b) Concurrent user edit to system_prompt during init_one: failure rolls back persona_override ONLY.
    async def _concurrent_prompt_edit_then_fail(_name, **_kwargs):
        set_reserved(cm.characters["\u732b\u5a18"]["Lanlan"], "system_prompt", "User fresh custom prompt")
        raise RuntimeError("init_one boom 2")

    configure_host(get_init_one_catgirl=lambda: _concurrent_prompt_edit_then_fail)
    res_b = await service._apply_setting_mutation(
        spec,
        p1,
        character_name="Lanlan",
        lang="en",
        via="tool",
        session_manager=sm,
        ledger=ledger,
    )
    assert res_b["success"] is False and res_b["error"] == "persona_preset_apply_failed"
    assert get_reserved(cm.characters["\u732b\u5a18"]["Lanlan"], "persona_override", default=None) is None
    assert get_reserved(cm.characters["\u732b\u5a18"]["Lanlan"], "system_prompt") == "User fresh custom prompt"


@pytest.mark.asyncio
async def test_coderabbit_emit_card_withdraws_on_supersede_close_cancellation(isolated_env):
    """Cancellation during superseded card close-frame send withdraws the new replacement card cleanly."""
    sm = isolated_env["sm"]
    mgr = isolated_env["mgr"]
    spec = SETTING_SPECS["autoMemoryRecallEnabled"]
    cards.reset_for_tests()

    # Create first pending card (target=False).
    state1 = await service._read_current_setting_state(spec, "Lanlan", session_manager=sm)
    _txt1, emitted1, card1 = await service._emit_confirmation_card(
        spec=spec,
        character_name="Lanlan",
        lang="en",
        via="tool",
        target_value=False,
        state=state1,
        conflict_warnings=[],
        websocket=mgr.websocket,
        session_manager=sm,
    )
    assert emitted1 is True and card1 is not None

    # Replacement card (target=True) cancels while sending card1's superseded closed_frame.
    entered_close = asyncio.Event()
    release_close = asyncio.Event()

    class _CancelOnCloseWs:
        async def send_json(self, payload: dict[str, Any]) -> None:
            if payload.get("question") is None and payload.get("question_id") == card1.question_id:
                entered_close.set()
                await release_close.wait()

    task = asyncio.create_task(
        service._emit_confirmation_card(
            spec=spec,
            character_name="Lanlan",
            lang="en",
            via="tool",
            target_value=True,
            state=state1,
            conflict_warnings=[],
            websocket=_CancelOnCloseWs(),
            session_manager=sm,
        )
    )
    try:
        await asyncio.wait_for(entered_close.wait(), timeout=5.0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=5.0)
    finally:
        release_close.set()
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    # Replacement card MUST have been withdrawn by finally (no orphan card without expiry).
    assert cards.waiting_rows() == []
    cards.reset_for_tests()


@pytest.mark.asyncio
async def test_coderabbit_answer_card_decouples_closed_frame_from_claimed_approval(isolated_env):
    """Cancelling or failing during closed-frame WS send never drops a claimed approval; deny never mutates."""
    prefs = isolated_env["prefs"]
    sm = isolated_env["sm"]
    mgr = isolated_env["mgr"]
    cards.reset_for_tests()

    # (a) Cancel answer_card while closed_frame send is in-flight -> approval still applies once.
    close_started = asyncio.Event()
    release_close = asyncio.Event()
    sent_frames: list[dict[str, Any]] = []

    class _SlowCloseWs:
        async def send_json(self, payload: dict[str, Any]) -> None:
            if payload.get("question") is None:
                close_started.set()
                await release_close.wait()
            sent_frames.append(copy.deepcopy(payload))

    mgr.websocket = _SlowCloseWs()
    _, card_a = cards.create_card(
        character_name="Lanlan",
        lang="en",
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
        short_summary="automatic memory recall: on -> off",
        cas_revision=prefs.revision,
    )

    task = asyncio.create_task(
        cards.answer_card(
            card_a.task_id,
            question_id=card_a.question_id,
            choice="once",
            session_manager=sm,
        )
    )
    try:
        await asyncio.wait_for(close_started.wait(), timeout=5.0)
        task.cancel()
        await asyncio.sleep(0)
        release_close.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=5.0)
    finally:
        release_close.set()
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    assert prefs.settings["autoMemoryRecallEnabled"] is False
    assert any(f.get("question") is None and f.get("question_id") == card_a.question_id for f in sent_frames)

    # (b) Broken WS closed-frame send during approval still applies setting and returns ACCEPTED.
    class _BrokenWs:
        async def send_json(self, _payload: dict[str, Any]) -> None:
            raise RuntimeError("socket closed")

    mgr.websocket = _BrokenWs()
    _, card_b = cards.create_card(
        character_name="Lanlan",
        lang="en",
        setting_key="autoMemoryRecallEnabled",
        risk="medium",
        via="tool",
        target_name="",
        target_value=True,
        old_value=False,
        restarts_session=False,
        clears_recent_history=False,
        conflict_warnings=[],
        diffs=[{"field": "autoMemoryRecallEnabled", "before": "off", "after": "on"}],
        short_summary="automatic memory recall: off -> on",
        cas_revision=prefs.revision,
    )
    ans_b = await cards.answer_card(
        card_b.task_id,
        question_id=card_b.question_id,
        choice="once",
        session_manager=sm,
    )
    assert ans_b["success"] is True and ans_b["outcome"] == cards.ACCEPTED
    assert prefs.settings["autoMemoryRecallEnabled"] is True

    # (c) Deny never mutates even when WS closed-frame send fails.
    _, card_c = cards.create_card(
        character_name="Lanlan",
        lang="en",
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
        short_summary="automatic memory recall: on -> off",
        cas_revision=prefs.revision,
    )
    ans_c = await cards.answer_card(
        card_c.task_id,
        question_id=card_c.question_id,
        choice="deny",
        session_manager=sm,
    )
    assert ans_c["success"] is True and ans_c["outcome"] == cards.DECLINED
    assert prefs.settings["autoMemoryRecallEnabled"] is True
    cards.reset_for_tests()


@pytest.mark.asyncio
async def test_coderabbit_ledger_failure_compensates_persisted_mutation_safely(
    isolated_env,
    monkeypatch: pytest.MonkeyPatch,
):
    """Two-phase ledger: a failed begin leaves disk untouched; a failed finalize keeps the write and is settled at startup."""
    prefs = isolated_env["prefs"]
    cm = isolated_env["cm"]
    sm = isolated_env["sm"]
    ledger = isolated_env["ledger"]
    broadcasts = isolated_env["broadcasts"]
    broadcasts.clear()
    orig_begin = ledger.begin_change
    orig_finalize = ledger.finalize_change

    # (a) begin_change raises before anything is written: disk untouched, save never called, no broadcast.
    seen_revisions: list[int | None] = []
    orig_save = prefs.save_versioned

    def _spy_save(fields, expected_revision=None, audit_origin="user"):
        seen_revisions.append(expected_revision)
        return orig_save(fields, expected_revision=expected_revision, audit_origin=audit_origin)

    async def _boom_ledger(*_a, **_kw):
        raise RuntimeError("sqlite disk full")

    monkeypatch.setattr(service, "save_global_conversation_settings_versioned", _spy_save)
    monkeypatch.setattr(ledger, "begin_change", _boom_ledger)

    res_conv = await service._apply_setting_mutation(
        SETTING_SPECS["subtitleEnabled"],
        True,
        character_name="Lanlan",
        lang="en",
        via="tool",
        session_manager=sm,
        ledger=ledger,
    )
    assert res_conv == {"success": False, "error": "ledger_write_failed"}
    assert prefs.settings["subtitleEnabled"] is False
    assert seen_revisions == []
    assert broadcasts == []
    assert await ledger.list_changes(include_internal=True) == []

    # (b) finalize_change raises after the write: the write stays (no rollback), no broadcast,
    # the in_progress row is hidden and startup reconciliation promotes it to applied.
    monkeypatch.setattr(ledger, "begin_change", orig_begin)
    monkeypatch.setattr(ledger, "finalize_change", _boom_ledger)
    res_fin = await service._apply_setting_mutation(
        SETTING_SPECS["subtitleEnabled"],
        True,
        character_name="Lanlan",
        lang="en",
        via="tool",
        session_manager=sm,
        ledger=ledger,
    )
    assert res_fin == {"success": False, "error": "ledger_write_failed"}
    assert prefs.settings["subtitleEnabled"] is True
    assert len(seen_revisions) == 1
    assert broadcasts == []
    assert await ledger.list_changes() == []
    pending = await ledger.list_pending_reconciliation(exclude_owner_id="next-proc")
    assert len(pending) == 1 and pending[0]["setting_key"] == "subtitleEnabled"

    monkeypatch.setattr(ledger, "finalize_change", orig_finalize)
    summary = await _reconcile_as_next_process(isolated_env)
    assert summary["applied"] == 1
    rows = await ledger.list_changes()
    assert len(rows) == 1
    assert rows[0]["setting_key"] == "subtitleEnabled" and rows[0]["status"] == "applied"
    assert rows[0]["new_value"] is True

    # (c) user_profile: begin_change failure leaves the profile untouched.
    monkeypatch.setattr(ledger, "begin_change", _boom_ledger)
    res_prof = await service._apply_setting_mutation(
        SETTING_SPECS["user.profile"],
        {"hobby": "sailing"},
        character_name="Lanlan",
        lang="en",
        via="tool",
        session_manager=sm,
        ledger=ledger,
    )
    assert res_prof == {"success": False, "error": "ledger_write_failed"}
    assert "hobby" not in cm.characters["\u4e3b\u4eba"]


@pytest.mark.asyncio
async def test_coderabbit_confirmation_card_binds_explicit_ledger_instance(isolated_env, tmp_path: Path):
    """Rollback confirmation cards retain the explicit ledger instance they were created against."""
    prefs = isolated_env["prefs"]
    sm = isolated_env["sm"]
    mgr = isolated_env["mgr"]
    default_ledger = isolated_env["ledger"]
    custom_ledger = SelfSettingsLedger(tmp_path / "custom_bound_ledger.db")
    cards.reset_for_tests()

    # Apply a change recorded in custom_ledger (NOT default_ledger).
    res_apply = await service._apply_setting_mutation(
        SETTING_SPECS["subtitleEnabled"],
        True,
        character_name="Lanlan",
        lang="en",
        via="tool",
        session_manager=sm,
        ledger=custom_ledger,
    )
    assert res_apply["success"] is True
    orig_cid = res_apply["change"]["change_id"]
    assert await default_ledger.list_changes(limit=10) == []

    # Empty-target undo creates a confirmation card bound to custom_ledger.
    res_undo = await service.handle_self_settings_action(
        character_name="Lanlan",
        lang="en",
        action="undo",
        request="",
        raw_user_text="undo",
        websocket=mgr.websocket,
        session_manager=sm,
        ledger=custom_ledger,
    )
    assert res_undo["status"] == "card_sent"
    card = res_undo["card"]
    assert card is not None and card.ledger is custom_ledger

    # Approve via cards.answer_card (no ledger arg passed!) -> must settle against custom_ledger.
    ans = await cards.answer_card(
        card.task_id,
        question_id=card.question_id,
        choice="once",
        session_manager=sm,
    )
    assert ans["success"] is True and ans["outcome"] == cards.ACCEPTED
    assert prefs.settings["subtitleEnabled"] is False
    assert (await custom_ledger.get_change(orig_cid))["status"] == "reverted"
    assert await default_ledger.list_changes(limit=10) == []
    cards.reset_for_tests()


@pytest.mark.asyncio
async def test_coderabbit_ui_language_metadata_restores_distinct_character_language_on_rollback(isolated_env):
    """ui.language records synced character language metadata and restores prior distinct character language on rollback."""
    prefs = isolated_env["prefs"]
    sm = isolated_env["sm"]
    ledger = isolated_env["ledger"]
    spec = SETTING_SPECS["ui.language"]

    # Initial state: UI override is "zh-CN", while Lanlan has a distinct character language "en".
    prefs.ui_language = "zh-CN"
    char_lang_state = {"Lanlan": "en"}
    char_apply_calls: list[tuple[str, str]] = []

    async def _read_char_lang(name: str) -> str | None:
        return char_lang_state.get(name)

    async def _apply_char_lang(name: str, language: str) -> dict[str, Any]:
        prev = char_lang_state.get(name)
        char_lang_state[name] = language
        char_apply_calls.append((name, language))
        return {"success": True, "language": language, "previous_language": prev}

    async def _persist_ui_and_sync(normalized: str) -> dict[str, Any]:
        prefs.ui_language = normalized
        conv_sync = await _apply_char_lang("Lanlan", normalized)
        return {
            "success": True,
            "language": normalized,
            "character_name": "Lanlan",
            "conversation_sync": conv_sync,
        }

    configure_host(
        read_character_language_preference=_read_char_lang,
        apply_character_language_preference=_apply_char_lang,
        persist_ui_language_and_sync=_persist_ui_and_sync,
    )

    # Forward apply: ui.language zh-CN -> ja (syncs Lanlan en -> ja).
    res_fwd = await service._apply_setting_mutation(
        spec,
        "ja",
        character_name="Lanlan",
        lang="en",
        via="tool",
        session_manager=sm,
        ledger=ledger,
    )
    assert res_fwd["success"] is True
    assert prefs.ui_language == "ja"
    assert char_lang_state["Lanlan"] == "ja"
    cid = res_fwd["change"]["change_id"]
    stored = await ledger.get_change(cid)
    assert stored is not None
    assert stored["metadata"] == {
        "synced_character_name": "Lanlan",
        "synced_character_language_from": "en",
        "synced_character_language_to": "ja",
    }

    # Rollback: UI restores to "zh-CN", while Lanlan restores to her distinct prior language "en" (NOT "zh-CN"!).
    char_apply_calls.clear()
    rb = await service.rollback_change(cid, force=False, lang="en", session_manager=sm, ledger=ledger)
    assert rb["success"] is True and rb["status_code"] == 200
    assert prefs.ui_language == "zh-CN"
    assert char_lang_state["Lanlan"] == "en"
    assert char_apply_calls == [("Lanlan", "en")]


@pytest.mark.asyncio
async def test_round2_ui_language_rollback_restores_recorded_char_even_after_character_switch(isolated_env):
    """ui.language rollback always restores the recorded synced character even when current character switched."""
    prefs = isolated_env["prefs"]
    cm = isolated_env["cm"]
    sm = isolated_env["sm"]
    ledger = isolated_env["ledger"]
    spec = SETTING_SPECS["ui.language"]

    # Two characters: A (initially active, en) and B (zh-CN); UI starts at en (same as A!).
    cm.characters["\u732b\u5a18"]["CharA"] = {"_reserved": {}}
    cm.characters["\u732b\u5a18"]["CharB"] = {"_reserved": {}}
    cm.characters["\u5f53\u524d\u732b\u5a18"] = "CharA"
    prefs.ui_language = "en"

    char_lang_state = {"CharA": "en", "CharB": "zh-CN"}
    apply_calls: list[tuple[str, str]] = []
    persist_calls: list[str] = []

    async def _read_char_lang(name: str) -> str | None:
        return char_lang_state.get(name)

    async def _apply_char_lang(name: str, language: str) -> dict[str, Any]:
        prev = char_lang_state.get(name)
        char_lang_state[name] = language
        apply_calls.append((name, language))
        return {"success": True, "language": language, "previous_language": prev}

    async def _persist_ui_and_sync(normalized: str) -> dict[str, Any]:
        persist_calls.append(normalized)
        prefs.ui_language = normalized
        cur = cm.characters["\u5f53\u524d\u732b\u5a18"]
        conv_sync = await _apply_char_lang(cur, normalized)
        return {
            "success": True,
            "language": normalized,
            "character_name": cur,
            "conversation_sync": conv_sync,
        }

    configure_host(
        read_character_language_preference=_read_char_lang,
        apply_character_language_preference=_apply_char_lang,
        persist_ui_language_and_sync=_persist_ui_and_sync,
    )

    # Forward apply: UI en -> ja syncs CharA en -> ja.
    res_fwd = await service._apply_setting_mutation(
        spec,
        "ja",
        character_name="CharA",
        lang="en",
        via="tool",
        session_manager=sm,
        ledger=ledger,
    )
    assert res_fwd["success"] is True
    assert char_lang_state == {"CharA": "ja", "CharB": "zh-CN"}
    cid = res_fwd["change"]["change_id"]

    # User switches active character to CharB (zh-CN), then rolls back ui.language to en.
    cm.characters["\u5f53\u524d\u732b\u5a18"] = "CharB"
    apply_calls.clear()
    persist_calls.clear()

    rb = await service.rollback_change(cid, force=False, lang="en", session_manager=sm, ledger=ledger)
    assert rb["success"] is True and rb["status_code"] == 200
    assert prefs.ui_language == "en"
    assert persist_calls == []  # MUST NOT invoke persist_ui_language_and_sync on CharB
    assert apply_calls == [("CharA", "en")]
    assert char_lang_state == {"CharA": "en", "CharB": "zh-CN"}


@pytest.mark.asyncio
async def test_round2_persona_preset_ledger_failure_restores_disk_and_resyncs_init_one(
    isolated_env,
    monkeypatch: pytest.MonkeyPatch,
):
    """persona_preset: begin failure writes nothing; finalize failure keeps the write and is settled at startup."""
    from utils.config_manager import get_reserved
    from utils.persona_presets import list_persona_presets

    p1 = list_persona_presets()[0]["preset_id"]
    spec = resolve_setting_spec("character.persona_preset")
    assert spec is not None
    cm = isolated_env["cm"]
    sm = isolated_env["sm"]
    ledger = isolated_env["ledger"]

    init_calls: list[tuple[str, dict[str, Any]]] = []

    async def _spy_init_one(name: str, **kwargs: Any):
        init_calls.append((name, dict(kwargs)))

    async def _noop_clear(_cm, _name, *, expected_generation=None):
        del expected_generation

    async def _boom_ledger(*_a, **_kw):
        raise RuntimeError("sqlite ledger failed")

    orig_begin = ledger.begin_change
    orig_finalize = ledger.finalize_change
    monkeypatch.setattr(ledger, "begin_change", _boom_ledger)
    configure_host(
        get_init_one_catgirl=lambda: _spy_init_one,
        clear_character_recent_history=_noop_clear,
    )

    # (a) begin_change fails before anything is written: no disk change, no init_one.
    res = await service._apply_setting_mutation(
        spec,
        p1,
        character_name="Lanlan",
        lang="en",
        via="tool",
        session_manager=sm,
        ledger=ledger,
    )
    assert res == {"success": False, "error": "ledger_write_failed"}
    assert get_reserved(cm.characters["\u732b\u5a18"]["Lanlan"], "persona_override", default=None) is None
    assert init_calls == []

    # (b) finalize_change fails after the write: the preset stays, the in_progress row owes a recent clear.
    monkeypatch.setattr(ledger, "begin_change", orig_begin)
    monkeypatch.setattr(ledger, "finalize_change", _boom_ledger)
    res = await service._apply_setting_mutation(
        spec,
        p1,
        character_name="Lanlan",
        lang="en",
        via="tool",
        session_manager=sm,
        ledger=ledger,
    )
    assert res == {"success": False, "error": "ledger_write_failed"}
    override = get_reserved(cm.characters["\u732b\u5a18"]["Lanlan"], "persona_override", default=None)
    assert isinstance(override, dict) and override.get("preset_id") == p1
    assert len(init_calls) == 1 and init_calls[0][0] == "Lanlan"  # no second manual resync
    assert await ledger.list_changes() == []
    pending = await ledger.list_pending_reconciliation(exclude_owner_id="next-proc")
    assert len(pending) == 1 and pending[0]["pending_recent_clear"] is True

    # (c) startup reconciliation promotes the row to applied (recent-history recovery
    # is covered end-to-end in test_self_settings_reconcile.py).
    monkeypatch.setattr(ledger, "finalize_change", orig_finalize)
    summary = await _reconcile_as_next_process(isolated_env)
    assert summary["applied"] == 1
    rows = await ledger.list_changes()
    assert len(rows) == 1 and rows[0]["setting_key"] == "character.persona_preset"
    assert rows[0]["status"] == "applied"


@pytest.mark.asyncio
async def test_round2_user_rename_dual_lock_serializes_with_profile_and_avoids_alias_deadlock(
    isolated_env,
    monkeypatch: pytest.MonkeyPatch,
):
    """user.rename locks character_config_mutation_lock -> ugc_sync_lock without overwriting profile or self-deadlocking."""
    from utils.character_memory import character_config_mutation_lock

    cm = isolated_env["cm"]
    sm = isolated_env["sm"]
    ledger = isolated_env["ledger"]

    # (a) Independent mock ugc_sync_lock: concurrent user.rename and user.profile serialize and preserve both edits.
    separate_ugc_lock = asyncio.Lock()
    configure_host(ugc_sync_lock=lambda: separate_ugc_lock)

    entered_first_save = asyncio.Event()
    release_first_save = asyncio.Event()
    orig_asave = cm.asave_characters
    save_idx = 0

    async def _gated_asave(data):
        nonlocal save_idx
        save_idx += 1
        if save_idx == 1:
            entered_first_save.set()
            await release_first_save.wait()
        return await orig_asave(data)

    monkeypatch.setattr(cm, "asave_characters", _gated_asave)

    t_rename = asyncio.create_task(
        service._apply_setting_mutation(
            SETTING_SPECS["user.rename"],
            "NewName",
            character_name="Lanlan",
            lang="en",
            via="tool",
            session_manager=sm,
            ledger=ledger,
        )
    )
    t_profile: asyncio.Task[Any] | None = None
    try:
        await asyncio.wait_for(entered_first_save.wait(), timeout=5.0)
        t_profile = asyncio.create_task(
            service._apply_setting_mutation(
                SETTING_SPECS["user.profile"],
                {"hobby": "stargazing"},
                character_name="Lanlan",
                lang="en",
                via="tool",
                session_manager=sm,
                ledger=ledger,
            )
        )
        await asyncio.sleep(0)
        release_first_save.set()
        r_ren, r_prof = await asyncio.wait_for(asyncio.gather(t_rename, t_profile), timeout=5.0)
    finally:
        release_first_save.set()
        for pending in (t_rename, t_profile):
            if pending is not None and not pending.done():
                pending.cancel()
        await asyncio.gather(*(p for p in (t_rename, t_profile) if p is not None), return_exceptions=True)

    assert r_ren["success"] is True and r_prof["success"] is True
    assert cm.characters["\u4e3b\u4eba"]["\u6863\u6848\u540d"] == "NewName"
    assert cm.characters["\u4e3b\u4eba"]["hobby"] == "stargazing"

    # (b) Production alias ugc_sync_lock is character_config_mutation_lock -> fail-fast spy verifies single entry.
    class _NonReentrantSpyLock:
        def __init__(self) -> None:
            self.held = False
            self.enter_count = 0

        async def __aenter__(self) -> "_NonReentrantSpyLock":
            if self.held:
                raise AssertionError("Re-entered aliased character_config_mutation_lock!")
            self.held = True
            self.enter_count += 1
            return self

        async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
            self.held = False
            return False

    spy_lock = _NonReentrantSpyLock()
    monkeypatch.setattr(cm, "asave_characters", orig_asave)
    monkeypatch.setattr(service, "character_config_mutation_lock", spy_lock)
    configure_host(ugc_sync_lock=lambda: spy_lock)
    r_alias = await service._apply_setting_mutation(
        SETTING_SPECS["user.rename"],
        "AliasSafeName",
        character_name="Lanlan",
        lang="en",
        via="tool",
        session_manager=sm,
        ledger=ledger,
    )
    assert r_alias["success"] is True
    assert spy_lock.enter_count == 1
    assert spy_lock.held is False
    assert cm.characters["\u4e3b\u4eba"]["\u6863\u6848\u540d"] == "AliasSafeName"


@pytest.mark.asyncio
async def test_round2_noop_set_short_circuits_for_persona_rename_and_low_settings(
    isolated_env,
    monkeypatch: pytest.MonkeyPatch,
):
    """Equal target values produce empty diffs and short-circuit with zero card/disk/restart/history/ledger side effects."""
    from utils.config_manager import set_reserved
    from utils.persona_presets import build_persona_override_payload, list_persona_presets

    p1 = list_persona_presets()[0]["preset_id"]
    cm = isolated_env["cm"]
    sm = isolated_env["sm"]
    mgr = isolated_env["mgr"]
    ledger = isolated_env["ledger"]
    cards.reset_for_tests()

    # _build_diffs returns [] on equal values for non-user.profile specs.
    assert service._build_diffs(SETTING_SPECS["character.persona_preset"], p1, p1) == []
    assert service._build_diffs(SETTING_SPECS["user.rename"], "XiaoMing", "XiaoMing") == []
    assert service._build_diffs(SETTING_SPECS["subtitleEnabled"], False, False) == []

    # Pre-set character.persona_preset to p1.
    set_reserved(
        cm.characters["\u732b\u5a18"]["Lanlan"],
        "persona_override",
        build_persona_override_payload(p1, source="self_settings", selected_at="2026-01-01T00:00:00Z", lang="en"),
    )

    init_calls: list[str] = []
    clear_calls: list[str] = []

    async def _spy_init(name: str, **_kwargs):
        init_calls.append(name)

    async def _spy_clear(_cm, name: str, *, expected_generation=None):
        del expected_generation
        clear_calls.append(name)

    configure_host(
        get_init_one_catgirl=lambda: _spy_init,
        clear_character_recent_history=_spy_clear,
    )

    async def _stub_extract(intent: ExtractedIntent):
        async def _fn(**_kwargs):
            return intent

        return _fn

    # 1. character.persona_preset X -> X: no card, no restart, no recent clear, no ledger row.
    monkeypatch.setattr(
        service,
        "extract_self_settings_intent",
        await _stub_extract(
            ExtractedIntent(
                action="set",
                key="character.persona_preset",
                value=p1,
                user_requested_this_change=True,
                used_llm=True,
            )
        ),
    )
    res_p = await service.handle_self_settings_action(
        character_name="Lanlan",
        lang="en",
        action="set",
        request=f"set persona to {p1}",
        raw_user_text=f"set persona to {p1}",
        websocket=mgr.websocket,
        session_manager=sm,
        ledger=ledger,
    )
    assert res_p["status"] == "unchanged" and res_p["acted"] is False
    assert cards.waiting_rows() == [] and init_calls == [] and clear_calls == []
    assert await ledger.list_changes(limit=10) == []

    # 2. user.rename same name -> unchanged, no card, no ledger row.
    monkeypatch.setattr(
        service,
        "extract_self_settings_intent",
        await _stub_extract(
            ExtractedIntent(
                action="set",
                key="user.rename",
                value="XiaoMing",
                user_requested_this_change=True,
                used_llm=True,
            )
        ),
    )
    res_ren = await service.handle_self_settings_action(
        character_name="Lanlan",
        lang="en",
        action="set",
        request="call me XiaoMing",
        raw_user_text="call me XiaoMing",
        websocket=mgr.websocket,
        session_manager=sm,
        ledger=ledger,
    )
    assert res_ren["status"] == "unchanged" and res_ren["acted"] is False
    assert cards.waiting_rows() == [] and await ledger.list_changes(limit=10) == []

    # 3. LOW risk subtitleEnabled False -> False -> unchanged, no disk write, no ledger row.
    monkeypatch.setattr(
        service,
        "extract_self_settings_intent",
        await _stub_extract(
            ExtractedIntent(
                action="set",
                key="subtitleEnabled",
                value=False,
                user_requested_this_change=True,
                used_llm=True,
            )
        ),
    )
    res_low = await service.handle_self_settings_action(
        character_name="Lanlan",
        lang="en",
        action="set",
        request="turn off subtitles",
        raw_user_text="turn off subtitles",
        websocket=mgr.websocket,
        session_manager=sm,
        ledger=ledger,
    )
    assert res_low["status"] == "unchanged" and res_low["acted"] is False
    assert await ledger.list_changes(limit=10) == []
    cards.reset_for_tests()


@pytest.mark.asyncio
async def test_round2_post_commit_runtime_sync_errors_preserve_success_and_flag(isolated_env):
    """Post-commit runtime sync exceptions log warnings and return success=True + runtime_sync_failed=True."""
    cm = isolated_env["cm"]
    sm = isolated_env["sm"]
    ledger = isolated_env["ledger"]
    cards.reset_for_tests()

    async def _boom_voice_refresh(*_a, **_kw):
        raise RuntimeError("voice refresh exploded")

    async def _boom_reloader():
        raise RuntimeError("character reload exploded")

    configure_host(
        refresh_character_voice=_boom_voice_refresh,
        get_initialize_character_data=lambda: _boom_reloader,
    )

    # 1. character.voice_id via approved card: refresh failure still reports ACCEPTED and keeps applied ledger row.
    state_v = await service._read_current_setting_state(SETTING_SPECS["character.voice_id"], "Lanlan", session_manager=sm)
    _, card_v = cards.create_card(
        character_name="Lanlan",
        lang="en",
        setting_key="character.voice_id",
        risk="medium",
        via="tool",
        target_name="Lanlan",
        target_value="voice-warm",
        old_value=state_v["value"],
        restarts_session=True,
        clears_recent_history=False,
        conflict_warnings=[],
        diffs=[{"field": "character.voice_id", "before": state_v["value"], "after": "voice-warm"}],
        short_summary="voice: voice-default -> voice-warm",
        cas_hash=state_v["cas_hash"],
        ledger=ledger,
    )
    ans_v = await cards.answer_card(
        card_v.task_id,
        question_id=card_v.question_id,
        choice="once",
        session_manager=sm,
    )
    assert ans_v["success"] is True and ans_v["outcome"] == cards.ACCEPTED
    assert ans_v["change"]["status"] == "applied"

    res_v_direct = await service._apply_setting_mutation(
        SETTING_SPECS["character.voice_id"],
        "voice-gentle",
        character_name="Lanlan",
        lang="en",
        via="tool",
        session_manager=sm,
        ledger=ledger,
    )
    assert res_v_direct["success"] is True and res_v_direct["runtime_sync_failed"] is True
    assert res_v_direct["change"]["status"] == "applied"

    # 2. user.profile reloader failure still returns success=True + runtime_sync_failed=True + applied ledger row.
    res_prof = await service._apply_setting_mutation(
        SETTING_SPECS["user.profile"],
        {"hobby": "origami"},
        character_name="Lanlan",
        lang="en",
        via="tool",
        session_manager=sm,
        ledger=ledger,
    )
    assert res_prof["success"] is True and res_prof["runtime_sync_failed"] is True
    assert res_prof["change"]["status"] == "applied"
    assert cm.characters["\u4e3b\u4eba"]["hobby"] == "origami"

    # 3. user.rename reloader failure still returns success=True + runtime_sync_failed=True + applied ledger row.
    res_ren = await service._apply_setting_mutation(
        SETTING_SPECS["user.rename"],
        "RenamedUser",
        character_name="Lanlan",
        lang="en",
        via="tool",
        session_manager=sm,
        ledger=ledger,
    )
    assert res_ren["success"] is True and res_ren["runtime_sync_failed"] is True
    assert res_ren["change"]["status"] == "applied"
    assert cm.characters["\u4e3b\u4eba"]["\u6863\u6848\u540d"] == "RenamedUser"
    cards.reset_for_tests()


@pytest.mark.asyncio
async def test_round2_ledger_corrupt_metadata_and_concurrent_alter_table_tolerance(tmp_path: Path, monkeypatch):
    """Ledger recovers cleanly from corrupt metadata_json and ignores concurrent duplicate-column ALTER TABLE."""
    import sqlite3

    db_path = tmp_path / "tolerant_ledger.db"
    lgr = SelfSettingsLedger(db_path)
    rec = await lgr.record_change(
        character_name="Lanlan",
        setting_key="ui.language",
        target_scope="global",
        risk="medium",
        via="tool",
        old_value="en",
        new_value="ja",
        metadata={"synced_character_name": "Lanlan"},
    )
    cid = rec["change_id"]

    # Corrupt metadata_json directly on disk -> reads fall back to {} without raising.
    with sqlite3.connect(str(db_path)) as conn:
        conn.execute("UPDATE setting_changes SET metadata_json = ? WHERE change_id = ?", ("{corrupt-json", cid))
        conn.commit()
    fetched = await lgr.get_change(cid)
    assert fetched is not None and fetched["metadata"] == {}
    listed = await lgr.list_changes(limit=5)
    assert listed[0]["metadata"] == {}

    # Concurrent migration duplicate-column OperationalError is swallowed cleanly.
    db_path_mig = tmp_path / "mig_race_ledger.db"
    with sqlite3.connect(str(db_path_mig)) as conn:
        conn.execute(
            """
            CREATE TABLE setting_changes (
                change_id TEXT PRIMARY KEY,
                lanlan_name TEXT NOT NULL,
                setting_key TEXT NOT NULL,
                target_scope TEXT NOT NULL,
                risk TEXT NOT NULL,
                via TEXT NOT NULL,
                old_value_json TEXT NOT NULL,
                new_value_json TEXT NOT NULL,
                restarts_session INTEGER NOT NULL DEFAULT 0,
                clears_recent_history INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'applied',
                reverted_by_change_id TEXT,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.commit()

    real_connect = sqlite3.connect

    class _RaceConnProxy:
        def __init__(self, inner: sqlite3.Connection) -> None:
            object.__setattr__(self, "_inner", inner)

        def execute(self, sql: str, *args: Any, **kwargs: Any):
            if "ALTER TABLE setting_changes ADD COLUMN metadata_json" in sql:
                # Simulate another process already adding the column right before our ALTER TABLE.
                self._inner.execute(sql)
                raise sqlite3.OperationalError("duplicate column name: metadata_json")
            return self._inner.execute(sql, *args, **kwargs)

        def __getattr__(self, name: str) -> Any:
            return getattr(self._inner, name)

        def __setattr__(self, name: str, value: Any) -> None:
            setattr(self._inner, name, value)

    monkeypatch.setattr(
        ledger_mod.sqlite3,
        "connect",
        lambda *a, **kw: _RaceConnProxy(real_connect(*a, **kw)),
    )
    mig_ledger = SelfSettingsLedger(db_path_mig)
    saved = await mig_ledger.record_change(
        character_name="Lanlan",
        setting_key="subtitleEnabled",
        target_scope="global",
        risk="low",
        via="tool",
        old_value=False,
        new_value=True,
    )
    assert saved["setting_key"] == "subtitleEnabled"


@pytest.mark.asyncio
async def test_round2_character_language_unset_compensation_and_slow_close_frame_window(
    isolated_env,
    monkeypatch: pytest.MonkeyPatch,
):
    """Unset character_language skips synthetic fallback write on ledger fail; slow WS close frame completes in background."""
    prefs = isolated_env["prefs"]
    sm = isolated_env["sm"]
    mgr = isolated_env["mgr"]
    ledger = isolated_env["ledger"]
    cards.reset_for_tests()

    # (a) character_language had NO prior explicit override (previous_language=None):
    # ledger write failure must NOT fabricate an explicit fallback override via apply_hook.
    apply_calls: list[tuple[str, str]] = []

    async def _read_none(_name: str) -> None:
        return None

    async def _apply_char_lang(name: str, language: str, **_kwargs) -> dict[str, Any]:
        apply_calls.append((name, language))
        return {"success": True, "language": language, "previous_language": None}

    async def _boom_ledger(*_a, **_kw):
        raise RuntimeError("ledger unavailable")

    configure_host(
        read_character_language_preference=_read_none,
        apply_character_language_preference=_apply_char_lang,
    )
    orig_begin = ledger.begin_change
    orig_finalize = ledger.finalize_change
    monkeypatch.setattr(ledger, "begin_change", _boom_ledger)
    res_unset = await service._apply_setting_mutation(
        SETTING_SPECS["character.language_preference"],
        "ja",
        character_name="Lanlan",
        lang="en",
        via="tool",
        session_manager=sm,
        ledger=ledger,
    )
    assert res_unset == {"success": False, "error": "ledger_write_failed"}
    assert apply_calls == []  # begin failed before anything was written

    # A finalize failure keeps the write (no compensating apply_hook call) and leaves an in_progress row.
    monkeypatch.setattr(ledger, "begin_change", orig_begin)
    monkeypatch.setattr(ledger, "finalize_change", _boom_ledger)
    res_unset = await service._apply_setting_mutation(
        SETTING_SPECS["character.language_preference"],
        "ja",
        character_name="Lanlan",
        lang="en",
        via="tool",
        session_manager=sm,
        ledger=ledger,
    )
    assert res_unset == {"success": False, "error": "ledger_write_failed"}
    assert apply_calls == [("Lanlan", "ja")]  # No second synthetic global-fallback apply_hook write!
    leftovers = await ledger.list_changes(include_internal=True, status="in_progress")
    assert len(leftovers) == 1 and leftovers[0]["setting_key"] == "character.language_preference"
    assert await ledger.list_changes() == []

    # (b) Slow WS closed-frame send (> inline grace, < 5.0s ceiling) does not block approval and still finishes.
    monkeypatch.setattr(ledger, "finalize_change", orig_finalize)
    assert await ledger.abort_in_progress_change(leftovers[0]["change_id"]) is True
    close_started = asyncio.Event()
    release_close = asyncio.Event()
    close_delivered = asyncio.Event()

    class _SlowValidWs:
        async def send_json(self, payload: dict[str, Any]) -> None:
            if payload.get("question") is None:
                close_started.set()
                await release_close.wait()
                close_delivered.set()

    try:
        mgr.websocket = _SlowValidWs()
        _, card_slow = cards.create_card(
            character_name="Lanlan",
            lang="en",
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
            short_summary="automatic memory recall: on -> off",
            cas_revision=prefs.revision,
            ledger=ledger,
        )
        ans_slow = await cards.answer_card(
            card_slow.task_id,
            question_id=card_slow.question_id,
            choice="once",
            session_manager=sm,
        )
        assert ans_slow["success"] is True and ans_slow["outcome"] == cards.ACCEPTED
        assert prefs.settings["autoMemoryRecallEnabled"] is False
        # Approval MUST return BEFORE slow WS closed-frame finishes sending.
        assert close_started.is_set()
        assert not close_delivered.is_set()
        # Releasing the WS gate lets the tracked background close task complete cleanly.
        release_close.set()
        await asyncio.wait_for(close_delivered.wait(), timeout=2.0)
    finally:
        release_close.set()
        cards.reset_for_tests()


@pytest.mark.asyncio
async def test_round3_ui_language_rollback_checks_synced_character_drift_and_allows_force(
    isolated_env,
):
    """Non-forced ui.language rollback detects synced-character drift (pre-check & atomic race) while force overrides."""
    prefs = isolated_env["prefs"]
    cm = isolated_env["cm"]
    sm = isolated_env["sm"]
    ledger = isolated_env["ledger"]
    spec = SETTING_SPECS["ui.language"]

    cm.characters["\u732b\u5a18"]["CharA"] = {"_reserved": {}}
    cm.characters["\u5f53\u524d\u732b\u5a18"] = "CharA"
    prefs.ui_language = "en"

    char_lang_state = {"CharA": "en"}
    apply_calls: list[tuple[str, str, Any]] = []
    history_cleared = 0
    _unset = object()

    async def _read_char_lang(name: str) -> str | None:
        return char_lang_state.get(name)

    async def _apply_char_lang(
        name: str,
        language: str,
        *,
        expected_language: Any = _unset,
    ) -> dict[str, Any]:
        nonlocal history_cleared
        apply_calls.append((name, language, expected_language))
        cur = char_lang_state.get(name)
        if expected_language is not _unset and cur != expected_language:
            return {
                "success": False,
                "conflict": True,
                "drifted": True,
                "current_value": cur,
                "previous_language": cur,
            }
        char_lang_state[name] = language
        history_cleared += 1
        return {"success": True, "language": language, "previous_language": cur}

    async def _persist_ui_and_sync(normalized: str) -> dict[str, Any]:
        prefs.ui_language = normalized
        conv_sync = await _apply_char_lang("CharA", normalized)
        return {
            "success": True,
            "language": normalized,
            "character_name": "CharA",
            "conversation_sync": conv_sync,
        }

    configure_host(
        read_character_language_preference=_read_char_lang,
        apply_character_language_preference=_apply_char_lang,
        persist_ui_language_and_sync=_persist_ui_and_sync,
    )

    # (a) Forward apply: UI en -> ja syncs CharA en -> ja.
    res_fwd = await service._apply_setting_mutation(
        spec,
        "ja",
        character_name="CharA",
        lang="en",
        via="tool",
        session_manager=sm,
        ledger=ledger,
    )
    assert res_fwd["success"] is True
    assert prefs.ui_language == "ja"
    assert char_lang_state["CharA"] == "ja"
    cid = res_fwd["change"]["change_id"]

    # User independently changes CharA to "ko".
    char_lang_state["CharA"] = "ko"
    apply_calls.clear()
    history_before = history_cleared

    # Non-forced rollback MUST detect character drift, preserve UI="ja" & CharA="ko", and not clear history.
    rb_drifted = await service.rollback_change(cid, force=False, lang="en", session_manager=sm, ledger=ledger)
    assert rb_drifted["success"] is False
    assert rb_drifted["status_code"] == 409
    assert rb_drifted["code"] == "setting_drifted"
    assert rb_drifted["current_value"] == "ko"
    assert rb_drifted["expected_value"] == "ja"
    assert rb_drifted["drifted_character"] == "CharA"
    assert prefs.ui_language == "ja"
    assert char_lang_state["CharA"] == "ko"
    assert apply_calls == []
    assert history_cleared == history_before
    row_still_applied = await ledger.get_change(cid)
    assert row_still_applied is not None and row_still_applied["status"] == "applied"

    # Tool-side undo also detects synced-character drift before emitting a doomed card.
    undo_res = await service.handle_self_settings_action(
        character_name="CharA",
        lang="en",
        action="undo",
        request="",
        raw_user_text="undo last change",
        session_manager=sm,
        ledger=ledger,
    )
    assert undo_res["status"] == "drifted"
    assert undo_res["acted"] is False

    # Forced rollback still restores both UI="en" and CharA="en".
    rb_forced = await service.rollback_change(cid, force=True, lang="en", session_manager=sm, ledger=ledger)
    assert rb_forced["success"] is True and rb_forced["status_code"] == 200
    assert prefs.ui_language == "en"
    assert char_lang_state["CharA"] == "en"
    assert apply_calls == [("CharA", "en", _unset)]

    # (b) Concurrent race: pre-read sees "ja", then CharA changes to "ko" before apply_hook runs.
    res_fwd2 = await service._apply_setting_mutation(
        spec,
        "ja",
        character_name="CharA",
        lang="en",
        via="tool",
        session_manager=sm,
        ledger=ledger,
    )
    assert res_fwd2["success"] is True
    cid2 = res_fwd2["change"]["change_id"]
    apply_calls.clear()
    history_before_race = history_cleared

    async def _racing_read(name: str) -> str | None:
        # Stale pre-read returns "ja", then a concurrent writer flips CharA to "ko" right before apply_hook.
        char_lang_state[name] = "ko"
        return "ja"

    configure_host(read_character_language_preference=_racing_read)
    rb_race = await service.rollback_change(cid2, force=False, lang="en", session_manager=sm, ledger=ledger)
    assert rb_race["success"] is False
    assert rb_race["status_code"] == 409
    assert rb_race["code"] == "setting_drifted"
    assert rb_race["current_value"] == "ko"
    assert rb_race["expected_value"] == "ja"
    # apply_hook received expected_language="ja", refused overwrite, and UI override was compensated back to "ja".
    assert apply_calls == [("CharA", "en", "ja")]
    assert prefs.ui_language == "ja"
    assert char_lang_state["CharA"] == "ko"
    assert history_cleared == history_before_race
    row2 = await ledger.get_change(cid2)
    assert row2 is not None and row2["status"] == "applied"


@pytest.mark.asyncio
async def test_round3_persona_preset_preserves_recent_history_when_ledger_commit_fails(
    isolated_env,
    monkeypatch: pytest.MonkeyPatch,
):
    """persona_preset MUST NOT clear recent.json (immediately or via settlement) if ledger commit fails."""
    from utils.persona_presets import list_persona_presets

    p1 = list_persona_presets()[0]["preset_id"]
    spec = resolve_setting_spec("character.persona_preset")
    assert spec is not None
    cm = isolated_env["cm"]
    sm = isolated_env["sm"]
    mgr = isolated_env["mgr"]
    ledger = isolated_env["ledger"]

    clear_calls: list[str] = []
    init_calls: list[str] = []
    late_settlement_cbs: list[Any] = []

    async def _fake_clear(_cm: Any, name: str, **_kw: Any) -> None:
        clear_calls.append(name)

    async def _fake_init_one(name: str, **_kw: Any) -> None:
        init_calls.append(name)

    async def _fake_end_session(**kwargs: Any) -> None:
        cb = kwargs.get("after_memory_settlement")
        if callable(cb):
            late_settlement_cbs.append(cb)
            # Invoke early BEFORE ledger commit to verify pre-commit guard!
            await cb()

    mgr.is_active = True
    mgr.session = object()
    mgr.end_session = _fake_end_session

    async def _boom_finalize(*_a: Any, **_kw: Any) -> dict[str, Any]:
        raise RuntimeError("disk full on ledger")

    configure_host(
        clear_character_recent_history=_fake_clear,
        get_init_one_catgirl=lambda: _fake_init_one,
    )
    monkeypatch.setattr(ledger, "finalize_change", _boom_finalize)

    res = await service._apply_setting_mutation(
        spec,
        p1,
        character_name="Lanlan",
        lang="en",
        via="tool",
        session_manager=sm,
        ledger=ledger,
    )
    assert res == {"success": False, "error": "ledger_write_failed"}
    # The write stays (no rollback, no second manual init_one) and recent history was NEVER cleared!
    assert init_calls == ["Lanlan"]
    assert clear_calls == []
    # Even a late connector settlement callback firing after failure MUST NOT clear recent history
    # (ledger_committed was never set).
    assert len(late_settlement_cbs) == 1
    await late_settlement_cbs[0]()
    assert clear_calls == []
    # The in_progress row still owes the clear, which startup reconciliation makes good.
    pending = await ledger.list_pending_reconciliation(exclude_owner_id="next-proc")
    assert len(pending) == 1 and pending[0]["pending_recent_clear"] is True


@pytest.mark.asyncio
async def test_round3_card_runtime_sync_failed_and_words_cancellation_safety(
    isolated_env,
):
    """Approved cards propagate runtime_sync_failed in reply & callback; WORDS delivers text before WS close."""
    from config.prompts.prompts_self_settings import CARD_REPORT_RUNTIME_SYNC_WARNING, loc_self_settings

    sm = isolated_env["sm"]
    mgr = isolated_env["mgr"]
    ledger = isolated_env["ledger"]
    cards.reset_for_tests()

    async def _boom_voice_refresh(*_a: Any, **_kw: Any) -> dict[str, Any]:
        raise RuntimeError("voice runtime refresh failed")

    configure_host(refresh_character_voice=_boom_voice_refresh)

    # (a) runtime_sync_failed=True surfaced in HTTP reply + callback notice while preserving ACCEPTED.
    mgr.callbacks.clear()
    state_v = await service._read_current_setting_state(
        SETTING_SPECS["character.voice_id"], "Lanlan", session_manager=sm
    )
    _, card_v = cards.create_card(
        character_name="Lanlan",
        lang="en",
        setting_key="character.voice_id",
        risk="medium",
        via="tool",
        target_name="Lanlan",
        target_value="voice-warm",
        old_value=state_v["value"],
        restarts_session=True,
        clears_recent_history=False,
        conflict_warnings=[],
        diffs=[{"field": "character.voice_id", "before": state_v["value"], "after": "voice-warm"}],
        short_summary="voice: voice-default -> voice-warm",
        cas_hash=state_v["cas_hash"],
        ledger=ledger,
    )
    ans_fail_sync = await cards.answer_card(
        card_v.task_id,
        question_id=card_v.question_id,
        choice="once",
        session_manager=sm,
    )
    assert ans_fail_sync["success"] is True and ans_fail_sync["outcome"] == cards.ACCEPTED
    assert ans_fail_sync["runtime_sync_failed"] is True
    assert ans_fail_sync["change"]["status"] == "applied"
    assert loc_self_settings(CARD_REPORT_RUNTIME_SYNC_WARNING, "en") in mgr.callbacks[-1]["summary"]

    # Clean runtime sync omits runtime_sync_failed and uses normal callback wording.
    async def _ok_voice_refresh(*_a: Any, **_kw: Any) -> dict[str, Any]:
        return {"success": True}

    configure_host(refresh_character_voice=_ok_voice_refresh)
    mgr.callbacks.clear()
    state_v2 = await service._read_current_setting_state(
        SETTING_SPECS["character.voice_id"], "Lanlan", session_manager=sm
    )
    _, card_v2 = cards.create_card(
        character_name="Lanlan",
        lang="en",
        setting_key="character.voice_id",
        risk="medium",
        via="tool",
        target_name="Lanlan",
        target_value="voice-gentle",
        old_value=state_v2["value"],
        restarts_session=True,
        clears_recent_history=False,
        conflict_warnings=[],
        diffs=[{"field": "character.voice_id", "before": state_v2["value"], "after": "voice-gentle"}],
        short_summary="voice: voice-warm -> voice-gentle",
        cas_hash=state_v2["cas_hash"],
        ledger=ledger,
    )
    ans_ok_sync = await cards.answer_card(
        card_v2.task_id,
        question_id=card_v2.question_id,
        choice="once",
        session_manager=sm,
    )
    assert ans_ok_sync["success"] is True and ans_ok_sync["outcome"] == cards.ACCEPTED
    assert "runtime_sync_failed" not in ans_ok_sync
    assert loc_self_settings(CARD_REPORT_RUNTIME_SYNC_WARNING, "en") not in mgr.callbacks[-1]["summary"]

    # (b) Free-text (WORDS) reply delivers user text BEFORE awaiting slow WS closed frame;
    # cancelling during WS wait MUST NOT lose the callback or mutate the setting.
    close_started = asyncio.Event()
    release_close = asyncio.Event()

    class _BlockingCloseWs:
        async def send_json(self, payload: dict[str, Any]) -> None:
            if payload.get("question") is None:
                close_started.set()
                await release_close.wait()

    try:
        mgr.websocket = _BlockingCloseWs()
        mgr.callbacks.clear()
        _, card_w = cards.create_card(
            character_name="Lanlan",
            lang="en",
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
            short_summary="automatic memory recall: on -> off",
            ledger=ledger,
        )
        words_task = asyncio.create_task(
            cards.answer_card(
                card_w.task_id,
                question_id=card_w.question_id,
                text="wait, keep it on for now",
                session_manager=sm,
            )
        )
        await asyncio.wait_for(close_started.wait(), timeout=2.0)
        words_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await words_task
        # User text was already delivered before WS close wait, and setting was NOT mutated.
        assert len(mgr.callbacks) == 1
        assert "wait, keep it on for now" in mgr.callbacks[0]["summary"]
        assert isolated_env["prefs"].settings["autoMemoryRecallEnabled"] is True
    finally:
        release_close.set()
        cards.reset_for_tests()


@pytest.mark.asyncio
async def test_round3_extractor_confidence_overflow_and_ledger_connect_close_on_alter_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """Huge integer confidence falls back to 0.5 without crashing; _connect_sync closes conn on init error."""
    import sqlite3
    from types import SimpleNamespace

    # (a) 310-digit JSON integer confidence triggers float() OverflowError -> caught -> 0.5, intent intact.
    huge_int = "1" + ("0" * 310)
    raw_json = (
        '{"action":"set","key":"subtitleEnabled","value":true,'
        f'"user_requested_this_change":true,"confidence":{huge_int}'
        "}"
    )

    class _FakeLlm:
        async def __aenter__(self) -> "_FakeLlm":
            return self

        async def __aexit__(self, *_a: Any) -> bool:
            return False

        async def ainvoke(self, *_a: Any, **_kw: Any) -> Any:
            return SimpleNamespace(content=raw_json)

    class _FakeCm:
        async def aget_model_api_config(self, _tier: str) -> dict[str, str]:
            return {"model": "fake-small", "api_key": "k", "base_url": "http://127.0.0.1:9"}

    async def _fake_create_llm(*_a: Any, **_kw: Any) -> _FakeLlm:
        return _FakeLlm()

    monkeypatch.setattr("utils.config_manager.get_config_manager", lambda: _FakeCm())
    monkeypatch.setattr("utils.llm_client.create_chat_llm_async", _fake_create_llm)

    intent = await extractor.extract_intent_with_llm(
        action="set",
        request="turn on subtitles",
        raw_user_text="please turn on subtitles",
    )
    assert intent is not None
    assert intent.key == "subtitleEnabled" and intent.value is True
    assert intent.user_requested_this_change is True
    assert intent.confidence == 0.5

    # (b) _connect_sync closes SQLite connection when ALTER TABLE raises a non-duplicate OperationalError.
    db_path = tmp_path / "fail_alter_close.db"
    # Pre-create legacy table without metadata_json.
    raw_conn = sqlite3.connect(str(db_path))
    raw_conn.execute(
        """
        CREATE TABLE setting_changes (
            change_id TEXT PRIMARY KEY,
            lanlan_name TEXT NOT NULL,
            setting_key TEXT NOT NULL,
            target_scope TEXT NOT NULL,
            risk TEXT NOT NULL,
            via TEXT NOT NULL,
            old_value_json TEXT NOT NULL,
            new_value_json TEXT NOT NULL,
            restarts_session INTEGER NOT NULL DEFAULT 0,
            clears_recent_history INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'applied',
            reverted_by_change_id TEXT,
            created_at TEXT NOT NULL
        )
        """
    )
    raw_conn.commit()
    raw_conn.close()

    closed_flags: list[bool] = []
    real_connect = sqlite3.connect

    class _FailAlterProxy:
        def __init__(self, inner: sqlite3.Connection) -> None:
            object.__setattr__(self, "_inner", inner)

        def execute(self, sql: str, *args: Any, **kwargs: Any) -> Any:
            if "ALTER TABLE setting_changes ADD COLUMN metadata_json" in sql:
                raise sqlite3.OperationalError("database or disk is full")
            return object.__getattribute__(self, "_inner").execute(sql, *args, **kwargs)

        def close(self) -> None:
            closed_flags.append(True)
            object.__getattribute__(self, "_inner").close()

        def __getattr__(self, name: str) -> Any:
            return getattr(object.__getattribute__(self, "_inner"), name)

        def __setattr__(self, name: str, value: Any) -> None:
            setattr(object.__getattribute__(self, "_inner"), name, value)

    monkeypatch.setattr(
        ledger_mod.sqlite3,
        "connect",
        lambda *a, **kw: _FailAlterProxy(real_connect(*a, **kw)),
    )
    fresh_ledger = SelfSettingsLedger(db_path)
    with pytest.raises(sqlite3.OperationalError, match="disk is full"):
        fresh_ledger._connect_sync()
    assert closed_flags == [True]


@pytest.mark.asyncio
async def test_round3_ui_language_missing_metadata_rollback_and_raw_override_noop(
    isolated_env,
    monkeypatch: pytest.MonkeyPatch,
):
    """Missing sync metadata rolls back UI only; ui.language no-op compares raw_override not fallback."""
    prefs = isolated_env["prefs"]
    cm = isolated_env["cm"]
    sm = isolated_env["sm"]
    mgr = isolated_env["mgr"]
    ledger = isolated_env["ledger"]
    cards.reset_for_tests()

    # (a) Legacy ui.language record without synced_character_name metadata must NOT touch active CharB.
    cm.characters["\u732b\u5a18"]["CharB"] = {"_reserved": {}}
    cm.characters["\u5f53\u524d\u732b\u5a18"] = "CharB"
    prefs.ui_language = "ja"

    persist_calls: list[str] = []
    char_apply_calls: list[tuple[str, str]] = []

    async def _spy_persist(lang_code: str) -> dict[str, Any]:
        persist_calls.append(lang_code)
        return {"success": True, "language": lang_code}

    async def _spy_char_apply(name: str, lang_code: str) -> dict[str, Any]:
        char_apply_calls.append((name, lang_code))
        return {"success": True, "language": lang_code}

    configure_host(
        persist_ui_language_and_sync=_spy_persist,
        apply_character_language_preference=_spy_char_apply,
    )
    legacy_rec = await ledger.record_change(
        character_name="Lanlan",
        setting_key="ui.language",
        target_scope="global",
        risk="medium",
        via="tool",
        old_value="en",
        new_value="ja",
    )
    rb = await service.rollback_change(
        legacy_rec["change_id"], force=False, lang="en", session_manager=sm, ledger=ledger
    )
    assert rb["success"] is True and rb["status_code"] == 200
    assert prefs.ui_language == "en"
    assert persist_calls == []
    assert char_apply_calls == []

    # (b) ui.language SET no-op compares normalized raw_override, not fallback default.
    prefs.ui_language = None  # System fallback is "zh-CN"
    monkeypatch.setattr(service, "get_global_language_full", lambda: "zh-CN")

    async def _extract_ui(*, action: str, request: str, **_kw: Any) -> ExtractedIntent:
        del action
        val = None if request == "auto" else request
        return ExtractedIntent(
            action="set",
            key="ui.language",
            value=val,
            user_requested_this_change=True,
            used_llm=True,
        )

    monkeypatch.setattr(service, "extract_self_settings_intent", _extract_ui)

    # Pinning explicit "zh-CN" when raw_override is None MUST proceed (emit confirmation card), not unchanged!
    res_pin = await service.handle_self_settings_action(
        character_name="Lanlan",
        lang="en",
        action="set",
        request="zh-CN",
        raw_user_text="set ui language to zh-CN",
        websocket=mgr.websocket,
        session_manager=sm,
        ledger=ledger,
    )
    assert res_pin["status"] == "card_sent"
    cards.reset_for_tests()

    # Setting "zh-CN" when raw_override is already "zh-CN" (or alias "zh") IS a no-op.
    for existing_override in ("zh-CN", "zh"):
        prefs.ui_language = existing_override
        res_same_noop = await service.handle_self_settings_action(
            character_name="Lanlan",
            lang="en",
            action="set",
            request="zh-CN",
            raw_user_text="set ui language to zh-CN",
            websocket=mgr.websocket,
            session_manager=sm,
            ledger=ledger,
        )
        assert res_same_noop["status"] == "unchanged" and res_same_noop["acted"] is False


@pytest.mark.asyncio
async def test_round3_superseded_card_does_not_send_stale_frame_over_successor(
    isolated_env,
):
    """If card B is superseded by card C while B awaits closing card A, B MUST NOT push its stale card frame."""
    prefs = isolated_env["prefs"]
    sm = isolated_env["sm"]
    ledger = isolated_env["ledger"]
    spec = SETTING_SPECS["autoMemoryRecallEnabled"]
    cards.reset_for_tests()

    # Seed initial Card A.
    _, card_a = cards.create_card(
        character_name="Lanlan",
        lang="en",
        setting_key=spec.key,
        risk="medium",
        via="tool",
        target_name="",
        target_value=False,
        old_value=True,
        restarts_session=False,
        clears_recent_history=False,
        conflict_warnings=[],
        diffs=[{"field": spec.key, "before": "on", "after": "off"}],
        short_summary="A",
        cas_revision=prefs.revision,
        ledger=ledger,
    )

    closing_a_entered = asyncio.Event()
    release_close_a = asyncio.Event()
    sent_frames: list[dict[str, Any]] = []

    class _CoordinatedWs:
        async def send_json(self, payload: dict[str, Any]) -> None:
            if payload.get("question") is None and payload.get("question_id") == card_a.question_id:
                closing_a_entered.set()
                await release_close_a.wait()
            sent_frames.append(payload)

    ws = _CoordinatedWs()
    # Different cas_revision forces B to supersede A and C to supersede B (instead of reusing A).
    state_b = {"value": True, "cas_revision": prefs.revision + 1, "cas_hash": None, "target_name": ""}
    state_c = {"value": True, "cas_revision": prefs.revision + 2, "cas_hash": None, "target_name": ""}

    def _current_pending_card() -> cards.PendingSettingCard | None:
        for row in cards.waiting_rows():
            found = cards.get_card(row["task_id"])
            if found is not None and found.lanlan_name == "Lanlan" and found.setting_key == spec.key:
                return found
        return None

    task_b = asyncio.create_task(
        service._emit_confirmation_card(
            spec=spec,
            character_name="Lanlan",
            lang="en",
            via="tool",
            target_value=False,
            state=state_b,
            conflict_warnings=[],
            websocket=ws,
            session_manager=sm,
            ledger=ledger,
        )
    )
    try:
        await asyncio.wait_for(closing_a_entered.wait(), timeout=2.0)
        card_b = _current_pending_card()
        assert card_b is not None and card_b.question_id != card_a.question_id

        # Card C arrives while B is still awaiting closed_frame(A) and supersedes B in card store.
        task_c = asyncio.create_task(
            service._emit_confirmation_card(
                spec=spec,
                character_name="Lanlan",
                lang="en",
                via="tool",
                target_value=False,
                state=state_c,
                conflict_warnings=[],
                websocket=ws,
                session_manager=sm,
                ledger=ledger,
            )
        )
        await asyncio.sleep(0)
        card_c = _current_pending_card()
        assert card_c is not None and card_c.question_id != card_b.question_id

        # Release B's close frame; B sees C replaced it and skips sending card_frame(B).
        release_close_a.set()
        res_b, res_c = await asyncio.wait_for(asyncio.gather(task_b, task_c), timeout=2.0)
        assert res_b[1] is False  # B was superseded, NOT emitted
        assert res_c[1] is True and res_c[2].question_id == card_c.question_id

        # Verify card_frame(B) was NEVER sent and the final open card frame is C!
        opened_qids = [f["question_id"] for f in sent_frames if f.get("question") is not None]
        assert card_b.question_id not in opened_qids
        assert opened_qids == [card_c.question_id]
        assert _current_pending_card().question_id == card_c.question_id
    finally:
        release_close_a.set()
        cards.reset_for_tests()


@pytest.mark.asyncio
async def test_round4_rollback_forwards_runtime_sync_failed_and_honors_abort_if_stale(
    isolated_env,
    monkeypatch: pytest.MonkeyPatch,
):
    """rollback_change forwards runtime_sync_failed (omitting on clean sync) and honors abort_if_stale in LOW undo."""
    prefs = isolated_env["prefs"]
    sm = isolated_env["sm"]
    ledger = isolated_env["ledger"]
    spec = SETTING_SPECS["noiseReductionEnabled"]

    # Seed an applied change: noiseReductionEnabled True -> False.
    fwd = await service._apply_setting_mutation(
        spec,
        False,
        character_name="Lanlan",
        lang="en",
        via="tool",
        session_manager=sm,
        ledger=ledger,
    )
    assert fwd["success"] is True
    cid1 = fwd["change"]["change_id"]

    # (a) When post-commit nr_hook raises during rollback, rollback_change returns 200 + runtime_sync_failed=True.
    async def _boom_nr(_enabled: bool) -> None:
        raise RuntimeError("audio pipeline offline")

    configure_host(apply_noise_reduction_if_current=_boom_nr)
    rb_warn = await service.rollback_change(cid1, force=False, lang="en", session_manager=sm, ledger=ledger)
    assert rb_warn["success"] is True and rb_warn["status_code"] == 200
    assert rb_warn["runtime_sync_failed"] is True
    assert rb_warn["reverted_change"]["status"] == "reverted"
    assert prefs.settings["noiseReductionEnabled"] is True

    # Clean rollback omits runtime_sync_failed.
    async def _ok_nr(_enabled: bool) -> None:
        return None

    configure_host(apply_noise_reduction_if_current=_ok_nr)
    fwd2 = await service._apply_setting_mutation(
        spec,
        False,
        character_name="Lanlan",
        lang="en",
        via="tool",
        session_manager=sm,
        ledger=ledger,
    )
    cid2 = fwd2["change"]["change_id"]
    rb_clean = await service.rollback_change(cid2, force=False, lang="en", session_manager=sm, ledger=ledger)
    assert rb_clean["success"] is True and rb_clean["status_code"] == 200
    assert "runtime_sync_failed" not in rb_clean

    # (b) LOW-risk undo in handle_self_settings_action forwards abort_if_stale into rollback_change
    # and aborts cleanly if staleness flips while rollback_change reads ledger/state!
    fwd3 = await service._apply_setting_mutation(
        spec,
        False,
        character_name="Lanlan",
        lang="en",
        via="tool",
        session_manager=sm,
        ledger=ledger,
    )
    cid3 = fwd3["change"]["change_id"]
    is_stale = False
    orig_get_change = ledger.get_change

    async def _get_change_and_turn_stale(change_id: str) -> dict[str, Any] | None:
        nonlocal is_stale
        row = await orig_get_change(change_id)
        is_stale = True
        return row

    async def _extract_undo(**_kw: Any) -> ExtractedIntent:
        return ExtractedIntent(
            action="undo",
            key="noiseReductionEnabled",
            value=None,
            user_requested_this_change=True,
            used_llm=True,
        )

    monkeypatch.setattr(service, "extract_self_settings_intent", _extract_undo)
    monkeypatch.setattr(ledger, "get_change", _get_change_and_turn_stale)

    undo_res = await service.handle_self_settings_action(
        character_name="Lanlan",
        lang="en",
        action="undo",
        request="undo noise reduction",
        raw_user_text="undo noise reduction change",
        session_manager=sm,
        ledger=ledger,
        abort_if_stale=lambda: is_stale,
    )
    assert undo_res["status"] == "stale"
    assert undo_res["acted"] is False
    assert prefs.settings["noiseReductionEnabled"] is False
    monkeypatch.setattr(ledger, "get_change", orig_get_change)
    assert (await ledger.get_change(cid3))["status"] == "applied"


@pytest.mark.asyncio
async def test_round4_persona_recent_clear_read_error_vs_ownership_loss_and_card_send_timeout(
    isolated_env,
    monkeypatch: pytest.MonkeyPatch,
):
    """Persona recent-clear read failure flags runtime_sync_failed while ownership loss stays clean; hung card WS times out and unlocks."""
    from utils.persona_presets import list_persona_presets

    p1 = list_persona_presets()[0]["preset_id"]
    p2 = list_persona_presets()[1]["preset_id"]
    spec_p = resolve_setting_spec("character.persona_preset")
    assert spec_p is not None
    cm = isolated_env["cm"]
    sm = isolated_env["sm"]
    ledger = isolated_env["ledger"]
    prefs = isolated_env["prefs"]

    # (a) cm.aload_characters() failing inside _do_clear_recent preserves committed persona and flags runtime_sync_failed=True.
    orig_aload = cm.aload_characters
    load_count = 0

    async def _fail_on_clear_read() -> dict[str, Any]:
        nonlocal load_count
        load_count += 1
        # Call 1 is inside character_config_mutation_lock save; call 2 is inside _do_clear_recent!
        if load_count >= 2:
            raise OSError("transient disk read error during recent clear")
        return await orig_aload()

    async def _noop_init_one(_name: str, **_kw: Any) -> None:
        return None

    configure_host(get_init_one_catgirl=lambda: _noop_init_one)
    monkeypatch.setattr(cm, "aload_characters", _fail_on_clear_read)
    res_read_err = await service._apply_setting_mutation(
        spec_p,
        p1,
        character_name="Lanlan",
        lang="en",
        via="tool",
        session_manager=sm,
        ledger=ledger,
    )
    assert res_read_err["success"] is True
    assert res_read_err["runtime_sync_failed"] is True
    assert res_read_err["change"]["status"] == "applied"

    # (b) Losing ownership before _do_clear_recent skips silently WITHOUT clearing or flagging runtime_sync_failed!
    monkeypatch.setattr(cm, "aload_characters", orig_aload)
    lost_own_clear_calls: list[str] = []

    async def _spy_clear_on_lost_ownership(_cm: Any, name: str, **_kw: Any) -> None:
        lost_own_clear_calls.append(name)

    async def _bump_ownership_during_init(_name: str, **_kw: Any) -> None:
        service._PERSONA_PRESET_OWNERSHIP_SEQ["Lanlan"] = (
            service._PERSONA_PRESET_OWNERSHIP_SEQ.get("Lanlan", 0) + 1
        )

    configure_host(
        get_init_one_catgirl=lambda: _bump_ownership_during_init,
        clear_character_recent_history=_spy_clear_on_lost_ownership,
    )
    res_lost_own = await service._apply_setting_mutation(
        spec_p,
        p2,
        character_name="Lanlan",
        lang="en",
        via="tool",
        session_manager=sm,
        ledger=ledger,
    )
    assert res_lost_own["success"] is True
    assert "runtime_sync_failed" not in res_lost_own
    assert lost_own_clear_calls == []

    # (c) Hung WS in _emit_confirmation_card times out cleanly, withdraws unsent card, releases slot lock for successor.
    cards.reset_for_tests()
    monkeypatch.setattr(service, "_CARD_FRAME_SEND_TIMEOUT_SECONDS", 0.05)
    spec_m = SETTING_SPECS["autoMemoryRecallEnabled"]
    never_finish = asyncio.Event()

    class _HungWs:
        async def send_json(self, _payload: dict[str, Any]) -> None:
            await never_finish.wait()

    class _HealthyWs:
        def __init__(self) -> None:
            self.frames: list[dict[str, Any]] = []

        async def send_json(self, payload: dict[str, Any]) -> None:
            self.frames.append(payload)

    try:
        state_m = {"value": True, "cas_revision": prefs.revision, "cas_hash": None, "target_name": ""}
        _txt, emitted_hung, card_hung = await asyncio.wait_for(
            service._emit_confirmation_card(
                spec=spec_m,
                character_name="Lanlan",
                lang="en",
                via="tool",
                target_value=False,
                state=state_m,
                conflict_warnings=[],
                websocket=_HungWs(),
                session_manager=sm,
                ledger=ledger,
            ),
            timeout=1.0,
        )
        assert emitted_hung is False and card_hung is None
        assert cards.waiting_rows() == []

        # Slot lock was released; successor card over a healthy WS emits immediately.
        healthy_ws = _HealthyWs()
        _txt2, emitted_ok, card_ok = await asyncio.wait_for(
            service._emit_confirmation_card(
                spec=spec_m,
                character_name="Lanlan",
                lang="en",
                via="tool",
                target_value=False,
                state=state_m,
                conflict_warnings=[],
                websocket=healthy_ws,
                session_manager=sm,
                ledger=ledger,
            ),
            timeout=1.0,
        )
        assert emitted_ok is True and card_ok is not None
        assert len(healthy_ws.frames) == 1
    finally:
        never_finish.set()
        cards.reset_for_tests()


@pytest.mark.asyncio
async def test_round4_ui_language_drift_compensation_failure_returns_error_not_clean_drift(
    isolated_env,
    monkeypatch: pytest.MonkeyPatch,
):
    """When ui.language rollback hits racing character drift AND UI override compensation also fails, return 500 error (not 409 clean drift)."""
    prefs = isolated_env["prefs"]
    cm = isolated_env["cm"]
    sm = isolated_env["sm"]
    ledger = isolated_env["ledger"]
    spec = SETTING_SPECS["ui.language"]

    cm.characters["\u732b\u5a18"]["CharA"] = {"_reserved": {}}
    cm.characters["\u5f53\u524d\u732b\u5a18"] = "CharA"
    prefs.ui_language = "en"
    char_lang_state = {"CharA": "en"}
    _unset = object()

    async def _apply_char_lang(
        name: str,
        language: str,
        *,
        expected_language: Any = _unset,
    ) -> dict[str, Any]:
        cur = char_lang_state.get(name)
        if expected_language is not _unset and cur != expected_language:
            return {
                "success": False,
                "conflict": True,
                "drifted": True,
                "current_value": cur,
                "previous_language": cur,
            }
        char_lang_state[name] = language
        return {"success": True, "language": language, "previous_language": cur}

    async def _persist_ui_and_sync(normalized: str) -> dict[str, Any]:
        prefs.ui_language = normalized
        conv_sync = await _apply_char_lang("CharA", normalized)
        return {
            "success": True,
            "language": normalized,
            "character_name": "CharA",
            "conversation_sync": conv_sync,
        }

    async def _racing_read(name: str) -> str | None:
        # Stale pre-read sees "ja", then concurrent writer flips CharA to "ko".
        char_lang_state[name] = "ko"
        return "ja"

    configure_host(
        read_character_language_preference=_racing_read,
        apply_character_language_preference=_apply_char_lang,
        persist_ui_language_and_sync=_persist_ui_and_sync,
    )

    fwd = await service._apply_setting_mutation(
        spec,
        "ja",
        character_name="CharA",
        lang="en",
        via="tool",
        session_manager=sm,
        ledger=ledger,
    )
    assert fwd["success"] is True
    cid = fwd["change"]["change_id"]

    # Force compensation write back to "ja" to fail (returns False) after rollback saved "en".
    orig_asave_ui = service.asave_ui_language_override
    ui_writes: list[str | None] = []

    async def _fail_on_compensation(val: str | None) -> bool:
        ui_writes.append(val)
        if val == "ja":
            return False
        return await orig_asave_ui(val)

    monkeypatch.setattr(service, "asave_ui_language_override", _fail_on_compensation)

    rb = await service.rollback_change(cid, force=False, lang="en", session_manager=sm, ledger=ledger)
    assert rb["success"] is False
    assert rb["status_code"] == 500
    assert rb["code"] == "ui_language_compensation_failed"
    assert ui_writes == ["en", "ja"]
    assert prefs.ui_language == "en"
    assert char_lang_state["CharA"] == "ko"
    assert (await ledger.get_change(cid))["status"] == "applied"

    # (b) Ordinary non-drift character sync error + failed UI compensation ALSO returns ui_language_compensation_failed (500).
    prefs.ui_language = "ja"
    char_lang_state["CharA"] = "ja"
    ui_writes.clear()

    async def _read_ja(_name: str) -> str | None:
        return "ja"

    async def _boom_char_sync(_name: str, _lang: str, **_kw: Any) -> dict[str, Any]:
        return {"success": False, "error": "char_sync_boom"}

    configure_host(
        read_character_language_preference=_read_ja,
        apply_character_language_preference=_boom_char_sync,
    )
    rb_err_comp = await service.rollback_change(cid, force=False, lang="en", session_manager=sm, ledger=ledger)
    assert rb_err_comp["success"] is False
    assert rb_err_comp["status_code"] == 500
    assert rb_err_comp["code"] == "ui_language_compensation_failed"
    assert ui_writes == ["en", "ja"]
    assert prefs.ui_language == "en"


@pytest.mark.asyncio
async def test_round5_persona_preset_lossless_rollback_preserves_chat_sync_override(
    isolated_env,
):
    """Rolling back character.persona_preset restores the full prior persona_override dict (including chat_sync prompt_guidance)."""
    from utils.config_manager import get_reserved, set_reserved
    from utils.persona_presets import list_persona_presets

    presets = list_persona_presets()
    p1 = presets[0]["preset_id"]
    p2 = presets[1]["preset_id"]
    spec = resolve_setting_spec("character.persona_preset")
    assert spec is not None

    cm = isolated_env["cm"]
    sm = isolated_env["sm"]
    ledger = isolated_env["ledger"]

    original_override = {
        "preset_id": p1,
        "source": "chat_sync",
        "prompt_guidance": "Always reply with calm warmth and dry humor.",
        "selected_at": "2026-01-15T12:00:00Z",
    }
    set_reserved(cm.characters["\u732b\u5a18"]["Lanlan"], "persona_override", copy.deepcopy(original_override))

    async def _noop_init(_name: str, **_kw: Any) -> None:
        return None

    configure_host(get_init_one_catgirl=lambda: _noop_init)

    # Forward apply switches to local preset p2.
    res_fwd = await service._apply_setting_mutation(
        spec,
        p2,
        character_name="Lanlan",
        lang="en",
        via="tool",
        session_manager=sm,
        ledger=ledger,
    )
    assert res_fwd["success"] is True
    cid = res_fwd["change"]["change_id"]
    stored_after_fwd = get_reserved(cm.characters["\u732b\u5a18"]["Lanlan"], "persona_override", default=None)
    assert stored_after_fwd["preset_id"] == p2
    assert stored_after_fwd["source"] == "self_settings"

    row = await ledger.get_change(cid)
    assert row is not None
    assert row["metadata"]["previous_persona_override"] == original_override

    # Rollback MUST restore the exact original chat_sync dict verbatim (not rebuild source="self_settings").
    rb = await service.rollback_change(cid, force=False, lang="en", session_manager=sm, ledger=ledger)
    assert rb["success"] is True and rb["status_code"] == 200
    restored = get_reserved(cm.characters["\u732b\u5a18"]["Lanlan"], "persona_override", default=None)
    assert restored == original_override
    assert restored["source"] == "chat_sync"
    assert restored["prompt_guidance"] == "Always reply with calm warmth and dry humor."


@pytest.mark.asyncio
async def test_round5_low_write_waiting_on_lock_aborts_cleanly_when_turn_turns_stale(
    isolated_env,
    monkeypatch: pytest.MonkeyPatch,
):
    """A LOW-risk tool write queued on _GLOBAL_CONVERSATION_SETTINGS_LOCK aborts with zero write if turn goes stale before lock release."""
    prefs = isolated_env["prefs"]
    sm = isolated_env["sm"]
    ledger = isolated_env["ledger"]
    prefs.settings["subtitleEnabled"] = False

    async def _extract_sub(**_kw: Any) -> ExtractedIntent:
        return ExtractedIntent(
            action="set",
            key="subtitleEnabled",
            value=True,
            user_requested_this_change=True,
            used_llm=True,
        )

    monkeypatch.setattr(service, "extract_self_settings_intent", _extract_sub)

    is_stale = False
    base_lock = asyncio.Lock()
    acquire_entered = asyncio.Event()
    await base_lock.acquire()

    class _ObservedLock:
        async def acquire(self) -> bool:
            acquire_entered.set()
            return await base_lock.acquire()

        def release(self) -> None:
            base_lock.release()

        def locked(self) -> bool:
            return base_lock.locked()

    monkeypatch.setattr(service, "_GLOBAL_CONVERSATION_SETTINGS_LOCK", _ObservedLock())

    write_task: asyncio.Task[Any] | None = None
    try:
        write_task = asyncio.create_task(
            service.handle_self_settings_action(
                character_name="Lanlan",
                lang="en",
                action="set",
                request="turn on subtitles",
                raw_user_text="turn on subtitles",
                session_manager=sm,
                ledger=ledger,
                abort_if_stale=lambda: is_stale,
            )
        )
        # Deterministically wait until write_task has entered acquire() and blocked on base_lock.
        await asyncio.wait_for(acquire_entered.wait(), timeout=1.0)
        assert not write_task.done()

        # Newer turn arrives while write_task is blocked waiting for the lock!
        is_stale = True
    finally:
        base_lock.release()

    assert write_task is not None
    res = await asyncio.wait_for(write_task, timeout=2.0)
    assert res["status"] == "stale"
    assert res["acted"] is False
    assert prefs.settings["subtitleEnabled"] is False
    assert await ledger.list_changes(limit=10) == []
    assert not base_lock.locked()


@pytest.mark.asyncio
async def test_round5_character_uid_identity_guards_cards_and_rollback(
    isolated_env,
):
    """Deleting and recreating a same-named character with a new character_uid causes card approval and non-forced rollback to reject as setting_drifted."""
    from utils.config_manager import get_reserved, set_reserved
    from utils.persona_presets import list_persona_presets

    p1 = list_persona_presets()[0]["preset_id"]
    spec_p = resolve_setting_spec("character.persona_preset")
    spec_v = resolve_setting_spec("character.voice_id")
    assert spec_p is not None and spec_v is not None

    cm = isolated_env["cm"]
    sm = isolated_env["sm"]
    mgr = isolated_env["mgr"]
    ledger = isolated_env["ledger"]
    cards.reset_for_tests()

    # (a) Persona confirmation card for CharA (uid-1, persona_override=None) -> deleted & recreated as uid-2 (persona_override=None).
    set_reserved(cm.characters["\u732b\u5a18"]["Lanlan"], "character_uid", "uid-1")
    init_calls: list[str] = []
    clear_calls: list[str] = []

    async def _spy_init(name: str, **_kw: Any) -> None:
        init_calls.append(name)

    async def _spy_clear(_cm: Any, name: str, **_kw: Any) -> None:
        clear_calls.append(name)

    configure_host(
        get_init_one_catgirl=lambda: _spy_init,
        clear_character_recent_history=_spy_clear,
    )

    state_p = await service._read_current_setting_state(spec_p, "Lanlan", session_manager=sm)
    assert state_p["character_uid"] == "uid-1"
    _txt, emitted, card = await service._emit_confirmation_card(
        spec=spec_p,
        character_name="Lanlan",
        lang="en",
        via="tool",
        target_value=p1,
        state=state_p,
        conflict_warnings=[],
        websocket=mgr.websocket,
        session_manager=sm,
        ledger=ledger,
    )
    assert emitted is True and card is not None and card.character_uid == "uid-1"

    # Another window deletes Lanlan (uid-1) and creates a brand-new Lanlan (uid-2), also with persona_override=None.
    cm.characters["\u732b\u5a18"]["Lanlan"] = {"_reserved": {"character_uid": "uid-2"}}

    ans = await cards.answer_card(
        card.task_id,
        question_id=card.question_id,
        choice="once",
        session_manager=sm,
    )
    assert ans["success"] is False
    assert ans["status_code"] == 409
    assert ans["outcome"] == cards.DRIFTED
    assert ans["detail"]["code"] == "setting_drifted"
    assert get_reserved(cm.characters["\u732b\u5a18"]["Lanlan"], "persona_override", default=None) is None
    assert init_calls == []
    assert clear_calls == []
    assert await ledger.list_changes(limit=10) == []

    # (b) Non-forced rollback on character.voice_id also rejects uid mismatch even when voice value happens to match!
    cm.characters["\u732b\u5a18"]["Lanlan"] = {
        "_reserved": {"character_uid": "uid-1", "voice_id": "voice-default"}
    }
    res_v = await service._apply_setting_mutation(
        spec_v,
        "voice-warm",
        character_name="Lanlan",
        lang="en",
        via="tool",
        session_manager=sm,
        ledger=ledger,
    )
    assert res_v["success"] is True
    cid_v = res_v["change"]["change_id"]
    stored_v = await ledger.get_change(cid_v)
    assert stored_v["metadata"]["character_uid"] == "uid-1"

    # Replace Lanlan with uid-2 carrying the same voice_id="voice-warm".
    cm.characters["\u732b\u5a18"]["Lanlan"] = {
        "_reserved": {"character_uid": "uid-2", "voice_id": "voice-warm"}
    }
    rb_v = await service.rollback_change(cid_v, force=False, lang="en", session_manager=sm, ledger=ledger)
    assert rb_v["success"] is False
    assert rb_v["status_code"] == 409
    assert rb_v["code"] == "setting_drifted"
    assert get_reserved(cm.characters["\u732b\u5a18"]["Lanlan"], "voice_id") == "voice-warm"
    cards.reset_for_tests()


@pytest.mark.asyncio
@pytest.mark.parametrize("key", ["character.language_preference", "ui.language"])
@pytest.mark.parametrize("other_failure", [None, "session_sync_failed", "freshness_unverified"])
@pytest.mark.parametrize("approval_pending", [False, True])
@pytest.mark.parametrize("rollback_pending", [False, True])
async def test_language_backup_warning_on_confirmation_and_rollback(
    isolated_env, key, other_failure, approval_pending, rollback_pending,
):
    sm, mgr = isolated_env["sm"], isolated_env["mgr"]
    ledger = isolated_env["ledger"]
    languages = isolated_env["char_langs"]
    cleanup_pending = iter((approval_pending, rollback_pending))

    async def apply_language(name, language, **kwargs):
        previous, languages[name] = languages[name], language
        return {
            "success": False, "partial_success": True, "language": language,
            "previous_language": previous, "recent_history_cleared": True,
            "recovery_backup_cleanup_failed": True,
            "recovery_backup_cleanup_pending": next(cleanup_pending),
            **({other_failure: True} if other_failure else {}),
        }

    async def persist_ui(language):
        isolated_env["prefs"].ui_language = language
        return {
            "success": True, "partial_success": True, "character_name": "Lanlan",
            "conversation_sync": await apply_language("Lanlan", language),
        }

    configure_host(
        apply_character_language_preference=apply_language,
        persist_ui_language_and_sync=persist_ui,
    )
    spec = SETTING_SPECS[key]
    _, emitted, card = await service._emit_confirmation_card(
        spec=spec, character_name="Lanlan", lang="en", via="tool", target_value="ja",
        state=await service._read_current_setting_state(spec, "Lanlan", session_manager=sm),
        conflict_warnings=[], websocket=mgr.websocket, session_manager=sm, ledger=ledger,
    )
    assert emitted and card is not None
    accepted = await cards.answer_card(
        card.task_id, question_id=card.question_id, choice="once", session_manager=sm,
    )
    assert accepted["outcome"] == cards.ACCEPTED and languages["Lanlan"] == "ja"
    rollback = await rollback_change(accepted["change"]["change_id"], session_manager=sm, ledger=ledger)
    assert languages["Lanlan"] == "zh-CN"
    for result in (accepted, rollback):
        assert result["success"] and result.get("partial_success")
        assert result["recovery_backup_cleanup_failed"]
        assert bool(result.get("runtime_sync_failed")) is bool(other_failure)
    assert bool(accepted.get("recovery_backup_cleanup_pending")) is approval_pending
    assert bool(rollback.get("recovery_backup_cleanup_pending")) is rollback_pending
    summary = mgr.callbacks[-1]["summary"]
    assert pss.CARD_REPORT_BACKUP_CLEANUP_WARNING["en"] in summary
    assert (pss.CARD_REPORT_RUNTIME_SYNC_WARNING["en"] in summary) is bool(other_failure)


@pytest.mark.asyncio
async def test_round5_char_language_partial_success_and_low_tool_undo_runtime_sync_warning(
    isolated_env,
    monkeypatch: pytest.MonkeyPatch,
):
    """character_language partial_success sets runtime_sync_failed on card & rollback; LOW tool undo surfaces runtime_sync_failed & warning."""
    from config.prompts.prompts_self_settings import CARD_REPORT_RUNTIME_SYNC_WARNING, loc_self_settings

    sm = isolated_env["sm"]
    mgr = isolated_env["mgr"]
    ledger = isolated_env["ledger"]
    cards.reset_for_tests()

    # (a) apply_character_language_preference returns success=False, partial_success=True.
    durable_lang = {"Lanlan": "zh-CN"}

    async def _read_lang(name: str) -> str | None:
        return durable_lang.get(name)

    async def _partial_apply(name: str, language: str, **_kw: Any) -> dict[str, Any]:
        prev = durable_lang.get(name)
        durable_lang[name] = language
        return {
            "success": False,
            "partial_success": True,
            "language": language,
            "previous_language": prev,
            "error": "clear_failed",
        }

    configure_host(
        read_character_language_preference=_read_lang,
        apply_character_language_preference=_partial_apply,
    )
    spec_cl = SETTING_SPECS["character.language_preference"]
    state_cl = await service._read_current_setting_state(spec_cl, "Lanlan", session_manager=sm)
    mgr.callbacks.clear()
    _txt, emitted, card = await service._emit_confirmation_card(
        spec=spec_cl,
        character_name="Lanlan",
        lang="en",
        via="tool",
        target_value="ja",
        state=state_cl,
        conflict_warnings=[],
        websocket=mgr.websocket,
        session_manager=sm,
        ledger=ledger,
    )
    assert emitted is True and card is not None
    ans = await cards.answer_card(
        card.task_id,
        question_id=card.question_id,
        choice="once",
        session_manager=sm,
    )
    assert ans["success"] is True and ans["outcome"] == cards.ACCEPTED
    assert ans["runtime_sync_failed"] is True
    assert ans["change"]["status"] == "applied"
    assert loc_self_settings(CARD_REPORT_RUNTIME_SYNC_WARNING, "en") in mgr.callbacks[-1]["summary"]

    # REST rollback seeing partial_success=True also forwards runtime_sync_failed=True.
    rb_cl = await service.rollback_change(
        ans["change"]["change_id"],
        force=False,
        lang="en",
        session_manager=sm,
        ledger=ledger,
    )
    assert rb_cl["success"] is True and rb_cl["status_code"] == 200
    assert rb_cl["runtime_sync_failed"] is True

    # (b) LOW-risk tool direct undo surfaces runtime_sync_failed=True and warning text when nr_hook raises.
    spec_nr = SETTING_SPECS["noiseReductionEnabled"]
    fwd_nr = await service._apply_setting_mutation(
        spec_nr,
        False,
        character_name="Lanlan",
        lang="en",
        via="tool",
        session_manager=sm,
        ledger=ledger,
    )
    assert fwd_nr["success"] is True

    async def _boom_nr(_enabled: bool) -> None:
        raise RuntimeError("audio pipeline crashed")

    async def _extract_undo_nr(**_kw: Any) -> ExtractedIntent:
        return ExtractedIntent(
            action="undo",
            key="noiseReductionEnabled",
            value=None,
            user_requested_this_change=True,
            used_llm=True,
        )

    configure_host(apply_noise_reduction_if_current=_boom_nr)
    monkeypatch.setattr(service, "extract_self_settings_intent", _extract_undo_nr)

    undo_warn = await service.handle_self_settings_action(
        character_name="Lanlan",
        lang="en",
        action="undo",
        request="undo noise reduction",
        raw_user_text="undo noise reduction",
        session_manager=sm,
        ledger=ledger,
    )
    assert undo_warn["status"] == "rolled_back"
    assert undo_warn["acted"] is True
    assert undo_warn["runtime_sync_failed"] is True
    assert loc_self_settings(CARD_REPORT_RUNTIME_SYNC_WARNING, "en") in undo_warn["text"]

    # Clean LOW-risk tool direct undo omits runtime_sync_failed and warning text.
    async def _ok_nr(_enabled: bool) -> None:
        return None

    configure_host(apply_noise_reduction_if_current=_ok_nr)
    fwd_nr2 = await service._apply_setting_mutation(
        spec_nr,
        False,
        character_name="Lanlan",
        lang="en",
        via="tool",
        session_manager=sm,
        ledger=ledger,
    )
    assert fwd_nr2["success"] is True
    undo_ok = await service.handle_self_settings_action(
        character_name="Lanlan",
        lang="en",
        action="undo",
        request="undo noise reduction",
        raw_user_text="undo noise reduction",
        session_manager=sm,
        ledger=ledger,
    )
    assert undo_ok["status"] == "rolled_back"
    assert undo_ok["acted"] is True
    assert "runtime_sync_failed" not in undo_ok
    assert loc_self_settings(CARD_REPORT_RUNTIME_SYNC_WARNING, "en") not in undo_ok["text"]
    cards.reset_for_tests()


# ---------------------------------------------------------------------------
# 16. Round 6 regressions (Codex P2s + CodeRabbit R5)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_round6_ui_language_partial_sync_propagates_runtime_sync_failed_forward_and_rollback(
    isolated_env,
):
    """ui.language partial character sync sets runtime_sync_failed=True on both forward card approval and rollback."""
    from config.prompts.prompts_self_settings import CARD_REPORT_RUNTIME_SYNC_WARNING, loc_self_settings

    prefs = isolated_env["prefs"]
    sm = isolated_env["sm"]
    mgr = isolated_env["mgr"]
    ledger = isolated_env["ledger"]
    cards.reset_for_tests()
    prefs.ui_language = "zh-CN"

    char_lang = {"Lanlan": "en"}
    sync_mode = {"partial": True}

    async def _read_char_lang(name: str) -> str | None:
        return char_lang.get(name)

    async def _apply_char_lang(
        name: str,
        language: str,
        *,
        expected_language: object = service._UNSET_EXPECTED,
        expected_character_uid: str | None = None,
    ) -> dict[str, Any]:
        del expected_language, expected_character_uid
        prev = char_lang.get(name)
        char_lang[name] = language
        if sync_mode["partial"]:
            return {
                "success": False,
                "partial_success": True,
                "language": language,
                "previous_language": prev,
                "error": "session reset incomplete",
            }
        return {"success": True, "language": language, "previous_language": prev}

    async def _persist_ui_and_sync(normalized: str) -> dict[str, Any]:
        prefs.ui_language = normalized
        conv_sync = await _apply_char_lang("Lanlan", normalized)
        return {
            "success": True,
            "language": normalized,
            "character_name": "Lanlan",
            "partial_success": bool(conv_sync.get("partial_success")),
            "conversation_sync": conv_sync,
        }

    configure_host(
        read_character_language_preference=_read_char_lang,
        apply_character_language_preference=_apply_char_lang,
        persist_ui_language_and_sync=_persist_ui_and_sync,
    )

    # 1. Forward apply via confirmation card with partial character sync warning -> runtime_sync_failed=True.
    spec_ui = resolve_setting_spec("ui.language")
    assert spec_ui is not None
    state = await service._read_current_setting_state(spec_ui, "Lanlan", session_manager=sm)
    _txt, emitted, card = await service._emit_confirmation_card(
        spec=spec_ui,
        character_name="Lanlan",
        lang="en",
        via="tool",
        target_value="ja",
        state=state,
        conflict_warnings=[],
        websocket=mgr.websocket,
        session_manager=sm,
        ledger=ledger,
    )
    assert emitted is True and card is not None

    ans = await cards.answer_card(
        card.task_id,
        question_id=card.question_id,
        choice="once",
        session_manager=sm,
    )
    assert ans["success"] is True and ans["outcome"] == cards.ACCEPTED
    assert ans["runtime_sync_failed"] is True
    assert loc_self_settings(CARD_REPORT_RUNTIME_SYNC_WARNING, "en") in mgr.callbacks[-1]["summary"]
    fwd_cid = ans["change"]["change_id"]
    assert (await ledger.get_change(fwd_cid))["status"] == "applied"

    # 2. Rollback with partial character sync warning -> runtime_sync_failed=True while ledger commits cleanly.
    rb_partial = await service.rollback_change(fwd_cid, force=False, lang="en", session_manager=sm, ledger=ledger)
    assert rb_partial["success"] is True and rb_partial["status_code"] == 200
    assert rb_partial["runtime_sync_failed"] is True
    assert (await ledger.get_change(fwd_cid))["status"] == "reverted"
    assert prefs.ui_language == "zh-CN"
    assert char_lang["Lanlan"] == "en"

    # 3. Clean sync omits runtime_sync_failed on both forward and rollback.
    sync_mode["partial"] = False
    fwd_clean = await service._apply_setting_mutation(
        spec_ui,
        "ko",
        character_name="Lanlan",
        lang="en",
        via="tool",
        session_manager=sm,
        ledger=ledger,
    )
    assert fwd_clean["success"] is True
    assert "runtime_sync_failed" not in fwd_clean
    rb_clean = await service.rollback_change(
        fwd_clean["change"]["change_id"],
        force=False,
        lang="en",
        session_manager=sm,
        ledger=ledger,
    )
    assert rb_clean["success"] is True
    assert "runtime_sync_failed" not in rb_clean
    cards.reset_for_tests()


@pytest.mark.asyncio
async def test_round6_persona_preset_rollback_detects_full_override_payload_drift_under_same_preset_id(
    isolated_env,
    monkeypatch: pytest.MonkeyPatch,
):
    """Non-forced persona_preset rollback detects chat_sync edits to prompt_guidance/source under the same preset_id."""
    from utils.config_manager import get_reserved, set_reserved
    from utils.persona_presets import list_persona_presets

    presets = list_persona_presets()
    p1 = presets[0]["preset_id"]
    spec_p = resolve_setting_spec("character.persona_preset")
    assert spec_p is not None

    cm = isolated_env["cm"]
    sm = isolated_env["sm"]
    mgr = isolated_env["mgr"]
    ledger = isolated_env["ledger"]
    cards.reset_for_tests()

    set_reserved(cm.characters["\u732b\u5a18"]["Lanlan"], "character_uid", "uid-p1")
    initial_override = {
        "preset_id": p1,
        "source": "chat_sync",
        "prompt_guidance": "Original user-tuned guidance",
    }
    set_reserved(cm.characters["\u732b\u5a18"]["Lanlan"], "persona_override", copy.deepcopy(initial_override))

    init_calls: list[str] = []
    clear_calls: list[str] = []

    async def _spy_init(name: str, **_kw: Any) -> None:
        init_calls.append(name)

    async def _spy_clear(_cm: Any, name: str, **_kw: Any) -> None:
        clear_calls.append(name)

    configure_host(
        get_init_one_catgirl=lambda: _spy_init,
        clear_character_recent_history=_spy_clear,
    )

    fwd = await service._apply_setting_mutation(
        spec_p,
        p1,
        character_name="Lanlan",
        lang="en",
        via="tool",
        session_manager=sm,
        ledger=ledger,
    )
    assert fwd["success"] is True
    cid = fwd["change"]["change_id"]
    row = await ledger.get_change(cid)
    assert row is not None
    committed_override = get_reserved(cm.characters["\u732b\u5a18"]["Lanlan"], "persona_override", default=None)
    assert row["metadata"]["committed_persona_override"] == committed_override
    assert row["metadata"]["previous_persona_override"] == initial_override

    # Simulate an out-of-band chat_sync edit that keeps preset_id == p1 but alters source & prompt_guidance.
    drifted_override = copy.deepcopy(committed_override)
    drifted_override["source"] = "chat_sync"
    drifted_override["prompt_guidance"] = "Updated guidance from chat_sync"
    set_reserved(cm.characters["\u732b\u5a18"]["Lanlan"], "persona_override", copy.deepcopy(drifted_override))

    init_calls.clear()
    clear_calls.clear()

    # 1. Non-forced REST rollback MUST reject 409 setting_drifted without overwriting or clearing recent history.
    rb_drifted = await service.rollback_change(cid, force=False, lang="en", session_manager=sm, ledger=ledger)
    assert rb_drifted["success"] is False
    assert rb_drifted["status_code"] == 409
    assert rb_drifted["code"] == "setting_drifted"
    assert get_reserved(cm.characters["\u732b\u5a18"]["Lanlan"], "persona_override", default=None) == drifted_override
    assert init_calls == [] and clear_calls == []

    # 2. Tool-initiated undo MUST also reject as drifted before emitting a confirmation card.
    async def _extract_undo_p(**_kw: Any) -> ExtractedIntent:
        return ExtractedIntent(
            action="undo",
            key="character.persona_preset",
            value=None,
            user_requested_this_change=True,
            used_llm=True,
            value_provided=False,
        )

    monkeypatch.setattr(service, "extract_self_settings_intent", _extract_undo_p)
    undo_res = await service.handle_self_settings_action(
        character_name="Lanlan",
        lang="en",
        action="undo",
        request="undo persona preset",
        raw_user_text="undo persona preset",
        websocket=mgr.websocket,
        session_manager=sm,
        ledger=ledger,
    )
    assert undo_res["status"] == "drifted"
    assert undo_res["acted"] is False
    assert cards.waiting_rows() == []

    # 3. Direct non-forced rollback even without explicit cas_hash still verifies committed_persona_override under lock.
    direct_drifted = await service._apply_setting_mutation(
        spec_p,
        p1,
        character_name="Lanlan",
        lang="en",
        via="rollback",
        cas_hash=None,
        rollback_change_id=cid,
        force=False,
        session_manager=sm,
        ledger=ledger,
    )
    assert direct_drifted["success"] is False and direct_drifted.get("drifted") is True
    assert init_calls == [] and clear_calls == []

    # 4. force=True overrides payload drift and restores original previous_persona_override verbatim.
    rb_forced = await service.rollback_change(cid, force=True, lang="en", session_manager=sm, ledger=ledger)
    assert rb_forced["success"] is True and rb_forced["status_code"] == 200
    assert get_reserved(cm.characters["\u732b\u5a18"]["Lanlan"], "persona_override", default=None) == initial_override
    assert init_calls == ["Lanlan"] and clear_calls == ["Lanlan"]
    cards.reset_for_tests()


@pytest.mark.asyncio
async def test_round6_explicit_json_null_resets_writable_bool_settings_to_default_while_omitted_value_rejected(
    isolated_env,
    monkeypatch: pytest.MonkeyPatch,
):
    """Explicit JSON null resets writable bool settings to default, while omitted value or int null stays rejected."""
    from utils import llm_client as llm_client_mod

    prefs = isolated_env["prefs"]
    sm = isolated_env["sm"]
    mgr = isolated_env["mgr"]
    ledger = isolated_env["ledger"]
    cards.reset_for_tests()

    queued: list[dict[str, Any]] = []

    class _FakeLLM:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return False

        async def ainvoke(self, _messages):
            return SimpleNamespace(content=json.dumps(queued.pop(0)))

    async def _fake_create_llm(*_a, **_kw):
        return _FakeLLM()

    monkeypatch.setattr(llm_client_mod, "create_chat_llm_async", _fake_create_llm)

    # 1. Omitted "value" key for writable bool -> rejected (never silently resets).
    prefs.settings["subtitleEnabled"] = True
    queued.append(
        {
            "action": "set",
            "key": "subtitleEnabled",
            "user_requested_this_change": True,
            "confidence": 0.9,
        }
    )
    res_missing = await service.handle_self_settings_action(
        character_name="Lanlan",
        lang="en",
        action="set",
        request="change subtitles",
        raw_user_text="change subtitles",
        websocket=mgr.websocket,
        session_manager=sm,
        ledger=ledger,
    )
    assert res_missing["status"] == "invalid"
    assert res_missing["acted"] is False
    assert prefs.settings["subtitleEnabled"] is True

    # 2. Explicit JSON null for LOW bool subtitleEnabled (default=False) resets True -> False.
    queued.append(
        {
            "action": "set",
            "key": "subtitleEnabled",
            "value": None,
            "user_requested_this_change": True,
            "confidence": 0.95,
        }
    )
    res_reset_sub = await service.handle_self_settings_action(
        character_name="Lanlan",
        lang="en",
        action="set",
        request="reset subtitles to default",
        raw_user_text="reset subtitles to default",
        websocket=mgr.websocket,
        session_manager=sm,
        ledger=ledger,
    )
    assert res_reset_sub["status"] == "applied"
    assert res_reset_sub["acted"] is True
    assert prefs.settings["subtitleEnabled"] is False

    # 3. Explicit JSON null when already at default -> universal no-op ("unchanged").
    queued.append(
        {
            "action": "set",
            "key": "subtitleEnabled",
            "value": None,
            "user_requested_this_change": True,
            "confidence": 0.95,
        }
    )
    res_noop_sub = await service.handle_self_settings_action(
        character_name="Lanlan",
        lang="en",
        action="set",
        request="reset subtitles to default",
        raw_user_text="reset subtitles to default",
        websocket=mgr.websocket,
        session_manager=sm,
        ledger=ledger,
    )
    assert res_noop_sub["status"] == "unchanged"
    assert res_noop_sub["acted"] is False

    # 4. Explicit JSON null for MEDIUM bool autoMemoryRecallEnabled (default=True) emits confirmation card targeting True.
    prefs.settings["autoMemoryRecallEnabled"] = False
    queued.append(
        {
            "action": "set",
            "key": "autoMemoryRecallEnabled",
            "value": None,
            "user_requested_this_change": True,
            "confidence": 0.95,
        }
    )
    res_med_card = await service.handle_self_settings_action(
        character_name="Lanlan",
        lang="en",
        action="set",
        request="reset memory recall to default",
        raw_user_text="reset memory recall to default",
        websocket=mgr.websocket,
        session_manager=sm,
        ledger=ledger,
    )
    assert res_med_card["status"] == "card_sent"
    assert res_med_card["card"].target_value is True
    assert prefs.settings["autoMemoryRecallEnabled"] is False

    # 5. Explicit JSON null for screenshot.local_save_enabled (default=False) resets True -> False.
    prefs.screenshot_local_save = True
    queued.append(
        {
            "action": "set",
            "key": "screenshot.local_save_enabled",
            "value": None,
            "user_requested_this_change": True,
            "confidence": 0.95,
        }
    )
    res_shot = await service.handle_self_settings_action(
        character_name="Lanlan",
        lang="en",
        action="set",
        request="reset screenshot local save to default",
        raw_user_text="reset screenshot local save to default",
        websocket=mgr.websocket,
        session_manager=sm,
        ledger=ledger,
    )
    assert res_shot["status"] == "applied"
    assert res_shot["acted"] is True
    assert prefs.screenshot_local_save is False

    # 6. Explicit JSON null for int setting proactiveChatInterval MUST stay rejected (invalid-unit guard).
    prefs.settings["proactiveChatInterval"] = 60
    queued.append(
        {
            "action": "set",
            "key": "proactiveChatInterval",
            "value": None,
            "user_requested_this_change": True,
            "confidence": 0.9,
        }
    )
    res_int_null = await service.handle_self_settings_action(
        character_name="Lanlan",
        lang="en",
        action="set",
        request="set proactive interval to 5 lightyears",
        raw_user_text="set proactive interval to 5 lightyears",
        websocket=mgr.websocket,
        session_manager=sm,
        ledger=ledger,
    )
    assert res_int_null["status"] == "invalid"
    assert res_int_null["acted"] is False
    assert prefs.settings["proactiveChatInterval"] == 60
    cards.reset_for_tests()


@pytest.mark.asyncio
async def test_round6_stale_turn_rechecked_inside_shielded_commit_units_before_disk_write(
    isolated_env,
    monkeypatch: pytest.MonkeyPatch,
):
    """Turning stale during the shielded create_task handoff aborts conversation, screenshot, and character_language writes."""
    prefs = isolated_env["prefs"]
    sm = isolated_env["sm"]
    ledger = isolated_env["ledger"]

    # Helper flips is_stale=True when _check_rollback_target_still_applied runs inside the shielded unit.
    stale_box = {"stale": False}
    orig_check_rb = service._check_rollback_target_still_applied

    async def _flip_stale_after_lock(*args: Any, **kwargs: Any) -> str | None:
        stale_box["stale"] = True
        return await orig_check_rb(*args, **kwargs)

    monkeypatch.setattr(service, "_check_rollback_target_still_applied", _flip_stale_after_lock)

    # 1. Conversation setting unit aborts with zero disk write and releases lock.
    prefs.settings["subtitleEnabled"] = False
    stale_box["stale"] = False
    spec_sub = resolve_setting_spec("subtitleEnabled")
    assert spec_sub is not None
    res_conv = await service._apply_setting_mutation(
        spec_sub,
        True,
        character_name="Lanlan",
        lang="en",
        via="tool",
        session_manager=sm,
        ledger=ledger,
        abort_if_stale=lambda: stale_box["stale"],
    )
    assert res_conv["success"] is False and res_conv.get("stale") is True
    assert prefs.settings["subtitleEnabled"] is False
    assert not service._GLOBAL_CONVERSATION_SETTINGS_LOCK.locked()

    # 2. Screenshot unit aborts with zero disk write and releases lock.
    prefs.screenshot_local_save = False
    stale_box["stale"] = False
    spec_shot = resolve_setting_spec("screenshot.local_save_enabled")
    assert spec_shot is not None
    res_shot = await service._apply_setting_mutation(
        spec_shot,
        True,
        character_name="Lanlan",
        lang="en",
        via="tool",
        session_manager=sm,
        ledger=ledger,
        abort_if_stale=lambda: stale_box["stale"],
    )
    assert res_shot["success"] is False and res_shot.get("stale") is True
    assert prefs.screenshot_local_save is False
    assert not service._SCREENSHOT_SETTING_LOCK.locked()

    # 3. Character language unit aborts with zero apply_hook call and releases lock.
    apply_calls: list[tuple[str, str]] = []

    async def _spy_apply(name: str, language: str, **_kw: Any) -> dict[str, Any]:
        apply_calls.append((name, language))
        return {"success": True, "language": language}

    configure_host(apply_character_language_preference=_spy_apply)
    stale_box["stale"] = False
    spec_lang = resolve_setting_spec("character.language_preference")
    assert spec_lang is not None
    res_lang = await service._apply_setting_mutation(
        spec_lang,
        "ja",
        character_name="Lanlan",
        lang="en",
        via="tool",
        session_manager=sm,
        ledger=ledger,
        abort_if_stale=lambda: stale_box["stale"],
    )
    assert res_lang["success"] is False and res_lang.get("stale") is True
    assert apply_calls == []
    assert not service._CHARACTER_LANGUAGE_SETTING_LOCK.locked()
    assert await ledger.list_changes(limit=10) == []


@pytest.mark.asyncio
async def test_round6_expected_character_uid_forwarded_on_char_lang_write_compensation_and_ui_lang_rollback(
    isolated_env,
    monkeypatch: pytest.MonkeyPatch,
):
    """expected_character_uid guards character.language_preference writes/compensation and ui.language rollbacks."""
    from utils.config_manager import set_reserved

    cm = isolated_env["cm"]
    prefs = isolated_env["prefs"]
    sm = isolated_env["sm"]
    mgr = isolated_env["mgr"]
    ledger = isolated_env["ledger"]
    cards.reset_for_tests()

    set_reserved(cm.characters["\u732b\u5a18"]["Lanlan"], "character_uid", "uid-1")
    prefs.ui_language = "zh-CN"
    char_lang = {"Lanlan": "en"}
    apply_invocations: list[dict[str, Any]] = []
    race_uid_mismatch = {"enabled": False}

    async def _read_char_lang(name: str) -> str | None:
        return char_lang.get(name)

    async def _apply_char_lang(
        name: str,
        language: str,
        *,
        expected_language: object = service._UNSET_EXPECTED,
        expected_character_uid: str | None = None,
    ) -> dict[str, Any]:
        live_uid = service._read_character_uid(cm.characters["\u732b\u5a18"].get(name))
        apply_invocations.append(
            {
                "name": name,
                "language": language,
                "expected_language": expected_language,
                "expected_character_uid": expected_character_uid,
                "live_uid": live_uid,
            }
        )
        if race_uid_mismatch["enabled"]:
            return {
                "success": False,
                "conflict": True,
                "drifted": True,
                "current_value": char_lang.get(name),
                "previous_language": char_lang.get(name),
                "character_uid": "uid-raced",
            }
        if expected_character_uid is not None and live_uid != expected_character_uid:
            return {
                "success": False,
                "conflict": True,
                "drifted": True,
                "current_value": char_lang.get(name),
                "previous_language": char_lang.get(name),
                "character_uid": live_uid,
            }
        prev = char_lang.get(name)
        char_lang[name] = language
        return {
            "success": True,
            "language": language,
            "previous_language": prev,
            "character_uid": live_uid,
        }

    async def _persist_ui_and_sync(normalized: str) -> dict[str, Any]:
        prefs.ui_language = normalized
        conv_sync = await _apply_char_lang("Lanlan", normalized)
        return {
            "success": True,
            "language": normalized,
            "character_name": "Lanlan",
            "conversation_sync": conv_sync,
        }

    configure_host(
        read_character_language_preference=_read_char_lang,
        apply_character_language_preference=_apply_char_lang,
        persist_ui_language_and_sync=_persist_ui_and_sync,
    )

    # 1. character.language_preference write forwards expected_character_uid="uid-1"; a ledger finalize
    #    failure keeps the write (no compensating apply) and leaves an in_progress row carrying the uid.
    spec_lang = resolve_setting_spec("character.language_preference")
    assert spec_lang is not None
    orig_finalize = ledger.finalize_change

    async def _fail_finalize(*_a: Any, **_kw: Any):
        raise RuntimeError("sqlite disk full")

    monkeypatch.setattr(ledger, "finalize_change", _fail_finalize)
    fail_res = await service._apply_setting_mutation(
        spec_lang,
        "ja",
        character_name="Lanlan",
        lang="en",
        via="tool",
        session_manager=sm,
        ledger=ledger,
    )
    assert fail_res["success"] is False and fail_res["error"] == "ledger_write_failed"
    assert len(apply_invocations) == 1
    assert apply_invocations[0]["language"] == "ja"
    assert apply_invocations[0]["expected_character_uid"] == "uid-1"
    assert char_lang["Lanlan"] == "ja"  # the write is kept, not rolled back
    pending_rows = await ledger.list_pending_reconciliation(exclude_owner_id="next-proc")
    assert len(pending_rows) == 1
    assert pending_rows[0]["metadata"]["character_uid"] == "uid-1"
    assert "previous_explicit_durable" in pending_rows[0]["metadata"]
    assert pending_rows[0]["metadata"]["previous_explicit_durable"] == "en"
    # Restore the ledger and the pre-test state so parts 2-4 run unchanged.
    monkeypatch.setattr(ledger, "finalize_change", orig_finalize)
    assert await ledger.abort_in_progress_change(pending_rows[0]["change_id"]) is True
    char_lang["Lanlan"] = "en"

    # 2. ui.language forward apply records synced_character_uid="uid-1".
    spec_ui = resolve_setting_spec("ui.language")
    assert spec_ui is not None
    apply_invocations.clear()
    ui_fwd = await service._apply_setting_mutation(
        spec_ui,
        "ja",
        character_name="Lanlan",
        lang="en",
        via="tool",
        session_manager=sm,
        ledger=ledger,
    )
    assert ui_fwd["success"] is True
    ui_cid = ui_fwd["change"]["change_id"]
    ui_row = await ledger.get_change(ui_cid)
    assert ui_row is not None
    assert ui_row["metadata"]["synced_character_uid"] == "uid-1"
    assert prefs.ui_language == "ja" and char_lang["Lanlan"] == "ja"

    # 3. Racing UID drift inside apply_character_language_preference during ui.language rollback:
    #    apply_hook receives expected_character_uid="uid-1", rejects drift, UI override is compensated back to "ja".
    apply_invocations.clear()
    race_uid_mismatch["enabled"] = True
    rb_raced = await service.rollback_change(ui_cid, force=False, lang="en", session_manager=sm, ledger=ledger)
    race_uid_mismatch["enabled"] = False
    assert rb_raced["success"] is False
    assert rb_raced["status_code"] == 409 and rb_raced["code"] == "setting_drifted"
    assert apply_invocations[-1]["expected_character_uid"] == "uid-1"
    assert prefs.ui_language == "ja"
    assert char_lang["Lanlan"] == "ja"

    # 4. Pre-sync UID drift: Lanlan deleted and recreated with uid-2 -> both REST rollback & tool undo reject drifted.
    set_reserved(cm.characters["\u732b\u5a18"]["Lanlan"], "character_uid", "uid-2")
    apply_invocations.clear()
    rb_pre = await service.rollback_change(ui_cid, force=False, lang="en", session_manager=sm, ledger=ledger)
    assert rb_pre["success"] is False
    assert rb_pre["status_code"] == 409 and rb_pre["code"] == "setting_drifted"
    assert apply_invocations == []
    assert prefs.ui_language == "ja" and char_lang["Lanlan"] == "ja"

    async def _extract_undo_ui(**_kw: Any) -> ExtractedIntent:
        return ExtractedIntent(
            action="undo",
            key="ui.language",
            value=None,
            user_requested_this_change=True,
            used_llm=True,
            value_provided=False,
        )

    monkeypatch.setattr(service, "extract_self_settings_intent", _extract_undo_ui)
    undo_ui = await service.handle_self_settings_action(
        character_name="Lanlan",
        lang="en",
        action="undo",
        request="undo ui language",
        raw_user_text="undo ui language",
        websocket=mgr.websocket,
        session_manager=sm,
        ledger=ledger,
    )
    assert undo_ui["status"] == "drifted" and undo_ui["acted"] is False
    assert cards.waiting_rows() == []

    # 5. force=True overrides UID drift and proceeds without expected_character_uid.
    rb_forced = await service.rollback_change(ui_cid, force=True, lang="en", session_manager=sm, ledger=ledger)
    assert rb_forced["success"] is True and rb_forced["status_code"] == 200
    assert apply_invocations[-1]["expected_character_uid"] is None
    assert prefs.ui_language == "zh-CN" and char_lang["Lanlan"] == "en"
    cards.reset_for_tests()


# ---------------------------------------------------------------------------
# 17. Round 7 regressions (Claude Code Round 2)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_round7_low_direct_apply_surfaces_runtime_sync_failed_and_warning_text(
    isolated_env,
    monkeypatch: pytest.MonkeyPatch,
):
    """LOW direct apply propagates runtime_sync_failed=True and appends warning text when post-commit runtime sync raises."""
    from config.prompts.prompts_self_settings import CARD_REPORT_RUNTIME_SYNC_WARNING, loc_self_settings

    prefs = isolated_env["prefs"]
    sm = isolated_env["sm"]
    ledger = isolated_env["ledger"]
    prefs.settings["noiseReductionEnabled"] = True

    async def _boom_nr(_enabled: bool) -> None:
        raise RuntimeError("audio pipeline crashed")

    async def _extract_nr_off(**_kw: Any) -> ExtractedIntent:
        return ExtractedIntent(
            action="set",
            key="noiseReductionEnabled",
            value=False,
            user_requested_this_change=True,
            used_llm=True,
        )

    configure_host(apply_noise_reduction_if_current=_boom_nr)
    monkeypatch.setattr(service, "extract_self_settings_intent", _extract_nr_off)

    res_warn = await service.handle_self_settings_action(
        character_name="Lanlan",
        lang="en",
        action="set",
        request="turn off noise reduction",
        raw_user_text="turn off noise reduction",
        session_manager=sm,
        ledger=ledger,
    )
    assert res_warn["status"] == "applied"
    assert res_warn["acted"] is True
    assert res_warn["runtime_sync_failed"] is True
    assert loc_self_settings(CARD_REPORT_RUNTIME_SYNC_WARNING, "en") in res_warn["text"]
    assert prefs.settings["noiseReductionEnabled"] is False
    rows = await ledger.list_changes(limit=5)
    assert len(rows) == 1 and rows[0]["setting_key"] == "noiseReductionEnabled" and rows[0]["new_value"] is False

    # Clean LOW direct apply omits runtime_sync_failed and warning text.
    async def _ok_nr(_enabled: bool) -> None:
        return None

    async def _extract_nr_on(**_kw: Any) -> ExtractedIntent:
        return ExtractedIntent(
            action="set",
            key="noiseReductionEnabled",
            value=True,
            user_requested_this_change=True,
            used_llm=True,
        )

    configure_host(apply_noise_reduction_if_current=_ok_nr)
    monkeypatch.setattr(service, "extract_self_settings_intent", _extract_nr_on)

    res_ok = await service.handle_self_settings_action(
        character_name="Lanlan",
        lang="en",
        action="set",
        request="turn on noise reduction",
        raw_user_text="turn on noise reduction",
        session_manager=sm,
        ledger=ledger,
    )
    assert res_ok["status"] == "applied"
    assert res_ok["acted"] is True
    assert "runtime_sync_failed" not in res_ok
    assert loc_self_settings(CARD_REPORT_RUNTIME_SYNC_WARNING, "en") not in res_ok["text"]
    assert prefs.settings["noiseReductionEnabled"] is True


@pytest.mark.asyncio
async def test_round7_character_language_pin_when_inherited_opens_card_with_diff_and_persists_then_noop(
    isolated_env,
    monkeypatch: pytest.MonkeyPatch,
):
    """Pinning inherited character language (durable_value=None, effective=zh-CN) emits card with non-empty diff, then no-ops once pinned."""
    sm = isolated_env["sm"]
    mgr = isolated_env["mgr"]
    ledger = isolated_env["ledger"]
    cards.reset_for_tests()
    mgr.user_language = "zh-CN"

    durable: dict[str, str | None] = {"Lanlan": None}
    apply_calls: list[dict[str, Any]] = []

    async def _read_durable(name: str) -> str | None:
        return durable.get(name)

    async def _apply_durable(
        name: str,
        language: str,
        *,
        expected_language: object = service._UNSET_EXPECTED,
        expected_character_uid: str | None = None,
    ) -> dict[str, Any]:
        del expected_character_uid
        prev = durable.get(name)
        apply_calls.append({"name": name, "language": language, "expected_language": expected_language})
        if expected_language is not service._UNSET_EXPECTED and prev != expected_language:
            return {"success": False, "conflict": True, "drifted": True, "current_value": prev}
        durable[name] = language
        return {"success": True, "language": language, "previous_language": prev}

    configure_host(
        read_character_language_preference=_read_durable,
        apply_character_language_preference=_apply_durable,
    )

    async def _extract_pin_zh(**_kw: Any) -> ExtractedIntent:
        return ExtractedIntent(
            action="set",
            key="character.language_preference",
            value="zh-CN",
            user_requested_this_change=True,
            used_llm=True,
        )

    monkeypatch.setattr(service, "extract_self_settings_intent", _extract_pin_zh)

    # 1. durable_value=None while effective=zh-CN -> NOT unchanged; emits confirmation card with non-empty diff.
    res_card = await service.handle_self_settings_action(
        character_name="Lanlan",
        lang="en",
        action="set",
        request="pin character language to zh-CN",
        raw_user_text="keep speaking Chinese with me",
        websocket=mgr.websocket,
        session_manager=sm,
        ledger=ledger,
    )
    assert res_card["status"] == "card_sent"
    assert res_card["acted"] is True
    card = res_card["card"]
    assert card is not None
    assert card.diffs == [
        {
            "field": "character.language_preference",
            "before": "zh-CN",
            "before_inherited": True,
            "after": "zh-CN",
        }
    ]
    assert "default (zh-CN) -> zh-CN" in card.question["line"]

    # 2. Approving card persists explicit zh-CN with expected_language=None.
    ans = await cards.answer_card(
        card.task_id,
        question_id=card.question_id,
        choice="once",
        session_manager=sm,
    )
    assert ans["success"] is True and ans["outcome"] == cards.ACCEPTED
    assert durable["Lanlan"] == "zh-CN"
    assert apply_calls == [{"name": "Lanlan", "language": "zh-CN", "expected_language": None}]

    # 3. Requesting zh-CN again now that durable_value == "zh-CN" -> unchanged no-op.
    res_noop = await service.handle_self_settings_action(
        character_name="Lanlan",
        lang="en",
        action="set",
        request="pin character language to zh-CN",
        raw_user_text="keep speaking Chinese with me",
        websocket=mgr.websocket,
        session_manager=sm,
        ledger=ledger,
    )
    assert res_noop["status"] == "unchanged"
    assert res_noop["acted"] is False
    assert cards.waiting_rows() == []
    cards.reset_for_tests()


@pytest.mark.asyncio
async def test_round7_noop_set_withdraws_stale_pending_card_for_same_slot_unless_turn_stale(
    isolated_env,
    monkeypatch: pytest.MonkeyPatch,
):
    """Unchanged/no-op set withdraws any pending confirmation card for the same slot and emits closed_frame."""
    prefs = isolated_env["prefs"]
    sm = isolated_env["sm"]
    mgr = isolated_env["mgr"]
    ledger = isolated_env["ledger"]
    cards.reset_for_tests()
    prefs.settings["subtitleEnabled"] = True

    # 1. Unverified turn opens a pending confirmation card proposing subtitleEnabled=False.
    async def _extract_sub_off_unverified(**_kw: Any) -> ExtractedIntent:
        return ExtractedIntent(
            action="set",
            key="subtitleEnabled",
            value=False,
            user_requested_this_change=False,
            used_llm=True,
        )

    monkeypatch.setattr(service, "extract_self_settings_intent", _extract_sub_off_unverified)
    res_open = await service.handle_self_settings_action(
        character_name="Lanlan",
        lang="en",
        action="set",
        request="turn off subtitles",
        raw_user_text="",
        websocket=mgr.websocket,
        session_manager=sm,
        ledger=ledger,
    )
    assert res_open["status"] == "card_sent"
    pending_card = res_open["card"]
    assert pending_card is not None
    assert len(cards.waiting_rows()) == 1

    # 2. A stale turn hitting no-op must NOT withdraw the newer turn's pending card.
    async def _extract_sub_on(**_kw: Any) -> ExtractedIntent:
        return ExtractedIntent(
            action="set",
            key="subtitleEnabled",
            value=True,
            user_requested_this_change=True,
            used_llm=True,
        )

    monkeypatch.setattr(service, "extract_self_settings_intent", _extract_sub_on)
    res_stale_noop = await service.handle_self_settings_action(
        character_name="Lanlan",
        lang="en",
        action="set",
        request="keep subtitles on",
        raw_user_text="keep subtitles on",
        websocket=mgr.websocket,
        session_manager=sm,
        ledger=ledger,
        abort_if_stale=lambda: True,
    )
    assert res_stale_noop["status"] == "unchanged"
    assert len(cards.waiting_rows()) == 1

    # 3. An active turn hitting no-op withdraws the pending card and emits a closed frame.
    sent_before = len(mgr.websocket.sent)
    res_noop = await service.handle_self_settings_action(
        character_name="Lanlan",
        lang="en",
        action="set",
        request="keep subtitles on",
        raw_user_text="keep subtitles on",
        websocket=mgr.websocket,
        session_manager=sm,
        ledger=ledger,
        abort_if_stale=lambda: False,
    )
    assert res_noop["status"] == "unchanged"
    assert res_noop["acted"] is False
    assert cards.waiting_rows() == []
    closed_frames = [
        f for f in mgr.websocket.sent[sent_before:]
        if f.get("question") is None and f.get("question_id") == pending_card.question_id
    ]
    assert len(closed_frames) == 1

    # Withdrawn card is no longer clickable.
    stale_ans = await cards.answer_card(
        pending_card.task_id,
        question_id=pending_card.question_id,
        choice="once",
        session_manager=sm,
    )
    assert stale_ans["success"] is False and stale_ans["status_code"] == 409
    assert prefs.settings["subtitleEnabled"] is True
    cards.reset_for_tests()


@pytest.mark.asyncio
async def test_round7_ui_language_rollback_fails_closed_when_read_hook_raises_and_apply_lacks_expected_language(
    isolated_env,
    monkeypatch: pytest.MonkeyPatch,
):
    """Non-forced ui.language rollback fails closed if read_char_hook raises and apply_hook lacks expected_language."""
    prefs = isolated_env["prefs"]
    sm = isolated_env["sm"]
    mgr = isolated_env["mgr"]
    ledger = isolated_env["ledger"]
    cards.reset_for_tests()
    prefs.ui_language = "zh-CN"

    char_lang = {"Lanlan": "en"}
    read_broken = {"flag": False}
    legacy_apply_calls: list[tuple[str, str]] = []

    async def _read_char_lang(name: str) -> str | None:
        if read_broken["flag"]:
            raise RuntimeError("memory server unreachable")
        return char_lang.get(name)

    async def _legacy_apply_char_lang(name: str, language: str) -> dict[str, Any]:
        # Intentionally 2-arg hook without expected_language.
        legacy_apply_calls.append((name, language))
        prev = char_lang.get(name)
        char_lang[name] = language
        return {"success": True, "language": language, "previous_language": prev}

    async def _persist_ui_and_sync(normalized: str) -> dict[str, Any]:
        prefs.ui_language = normalized
        conv_sync = await _legacy_apply_char_lang("Lanlan", normalized)
        return {
            "success": True,
            "language": normalized,
            "character_name": "Lanlan",
            "conversation_sync": conv_sync,
        }

    configure_host(
        read_character_language_preference=_read_char_lang,
        apply_character_language_preference=_legacy_apply_char_lang,
        persist_ui_language_and_sync=_persist_ui_and_sync,
    )

    spec_ui = resolve_setting_spec("ui.language")
    assert spec_ui is not None
    fwd = await service._apply_setting_mutation(
        spec_ui,
        "ja",
        character_name="Lanlan",
        lang="en",
        via="tool",
        session_manager=sm,
        ledger=ledger,
    )
    assert fwd["success"] is True
    cid = fwd["change"]["change_id"]
    legacy_apply_calls.clear()

    # Break read_char_hook -> non-forced REST rollback and tool undo BOTH fail closed with zero mutations.
    read_broken["flag"] = True
    rb_fail = await service.rollback_change(cid, force=False, lang="en", session_manager=sm, ledger=ledger)
    assert rb_fail["success"] is False
    assert rb_fail["code"] == "character_language_read_failed"
    assert prefs.ui_language == "ja"
    assert char_lang["Lanlan"] == "ja"
    assert legacy_apply_calls == []

    async def _extract_undo_ui(**_kw: Any) -> ExtractedIntent:
        return ExtractedIntent(
            action="undo",
            key="ui.language",
            value=None,
            user_requested_this_change=True,
            used_llm=True,
            value_provided=False,
        )

    monkeypatch.setattr(service, "extract_self_settings_intent", _extract_undo_ui)
    undo_fail = await service.handle_self_settings_action(
        character_name="Lanlan",
        lang="en",
        action="undo",
        request="undo ui language",
        raw_user_text="undo ui language",
        websocket=mgr.websocket,
        session_manager=sm,
        ledger=ledger,
    )
    assert undo_fail["status"] == "failed" and undo_fail["acted"] is False
    assert cards.waiting_rows() == []

    # force=True bypasses drift verification and still succeeds cleanly.
    rb_forced = await service.rollback_change(cid, force=True, lang="en", session_manager=sm, ledger=ledger)
    assert rb_forced["success"] is True and rb_forced["status_code"] == 200
    assert prefs.ui_language == "zh-CN" and char_lang["Lanlan"] == "en"
    cards.reset_for_tests()


@pytest.mark.asyncio
async def test_card_frames_are_locale_invariant_and_preserve_raw_diff_types_across_character_languages(
    isolated_env,
    monkeypatch: pytest.MonkeyPatch,
):
    """Guardrail: self-settings card frames never leak character language, prose warnings, or stringified bools/nulls."""
    from utils.persona_presets import list_persona_presets

    mgr = isolated_env["mgr"]
    sm = isolated_env["sm"]
    cm = isolated_env["cm"]
    preset = list_persona_presets()[0]
    preset_id = preset["preset_id"]
    preset_zh_display = str(preset.get("display_name") or "")

    cm.characters["\u732b\u5a18"]["Lanlan"]["_reserved"]["system_prompt"] = "Custom handwritten persona."

    durable_char_lang: dict[str, str | None] = {"Lanlan": None}

    async def _read_inherited_lang(name: str) -> str | None:
        return durable_char_lang.get(name)

    configure_host(read_character_language_preference=_read_inherited_lang)

    def _strip_ephemeral(frame: dict[str, Any]) -> dict[str, Any]:
        cleaned = copy.deepcopy(frame)
        cleaned.pop("task_id", None)
        cleaned.pop("question_id", None)
        if isinstance(cleaned.get("question"), dict):
            cleaned["question"].pop("id", None)
        return cleaned

    scenarios = [
        (
            "bool_medium",
            ExtractedIntent(
                action="set",
                key="autoMemoryRecallEnabled",
                value=False,
                user_requested_this_change=True,
                used_llm=True,
            ),
            "turn off auto recall",
        ),
        (
            "persona_preset_c3",
            ExtractedIntent(
                action="set",
                key="character.persona_preset",
                value=preset_id,
                user_requested_this_change=True,
                used_llm=True,
            ),
            f"switch preset to {preset_id}",
        ),
        (
            "inherited_char_lang",
            ExtractedIntent(
                action="set",
                key="character.language_preference",
                value="zh-CN",
                user_requested_this_change=True,
                used_llm=True,
            ),
            "keep speaking zh-CN",
        ),
        (
            "unverified_int_low",
            ExtractedIntent(
                action="set",
                key="proactiveChatInterval",
                value=45,
                user_requested_this_change=False,
                used_llm=True,
            ),
            "",
        ),
    ]

    check_langs = ("zh", "ja", "ko", "ru", "en")
    for name, intent, user_utterance in scenarios:
        _mock_extractor(monkeypatch, intent)
        ws_snapshots: dict[str, dict[str, Any]] = {}
        row_snapshots: dict[str, dict[str, Any]] = {}
        llm_texts: dict[str, str] = {}

        for char_lang in check_langs:
            cards.reset_for_tests()
            mgr.websocket.sent.clear()
            res = await service.handle_self_settings_action(
                character_name="Lanlan",
                lang=char_lang,
                action="set",
                request="test change",
                raw_user_text=user_utterance,
                websocket=mgr.websocket,
                session_manager=sm,
            )
            assert res["status"] == "card_sent", (name, char_lang, res)
            llm_texts[char_lang] = res["text"]
            assert len(mgr.websocket.sent) == 1
            ws_frame = mgr.websocket.sent[0]
            rows = cards.waiting_rows()
            assert len(rows) == 1
            row = rows[0]

            assert ws_frame["title"] == cards.CARD_TITLE_FALLBACK
            assert ws_frame["title_key"] == cards.CARD_TITLE_KEY
            assert row["title"] == cards.CARD_TITLE_FALLBACK
            assert row["title_key"] == cards.CARD_TITLE_KEY
            assert ws_frame["question"]["title_key"] == cards.CARD_TITLE_KEY

            ws_snapshots[char_lang] = _strip_ephemeral(ws_frame)
            row_snapshots[char_lang] = _strip_ephemeral(row)

            sc = ws_frame["question"]["detail"]["setting_change"]
            diffs = sc["diffs"]
            assert len(diffs) == 1
            diff = diffs[0]
            if name == "bool_medium":
                assert diff["before"] is True and diff["after"] is False
            elif name == "persona_preset_c3":
                assert diff["before"] is None and diff["after"] == preset_id
                if preset_zh_display:
                    assert preset_zh_display not in json.dumps(ws_frame, ensure_ascii=False)
            elif name == "inherited_char_lang":
                assert diff == {
                    "field": "character.language_preference",
                    "before": "zh-CN",
                    "before_inherited": True,
                    "after": "zh-CN",
                }
            elif name == "unverified_int_low":
                assert type(diff["before"]) is int and diff["before"] == 15
                assert type(diff["after"]) is int and diff["after"] == 45

            # Never embed backend-localized prose labels, bool translations, or conflict prose in card line.
            card_line = ws_frame["question"]["line"]
            for forbidden_dict in (
                pss.BOOL_ON_LABEL,
                pss.BOOL_OFF_LABEL,
                pss.DEFAULT_VALUE_LABEL,
            ):
                for non_en_lang in ("zh", "zh-TW", "ja", "ko", "ru", "es", "pt"):
                    assert forbidden_dict[non_en_lang] not in card_line, (name, char_lang, non_en_lang, card_line)
            for non_en_lang in ("zh", "zh-TW", "ja", "ko", "ru", "es", "pt"):
                assert pss.SETTING_HUMAN_LABELS[intent.key][non_en_lang] not in card_line

        # Card payloads sent to browser UI must be identical regardless of character language.
        baseline_ws = ws_snapshots["en"]
        baseline_row = row_snapshots["en"]
        for char_lang in check_langs:
            assert ws_snapshots[char_lang] == baseline_ws, (name, char_lang)
            assert row_snapshots[char_lang] == baseline_row, (name, char_lang)
        # LLM-facing tool result text still respects character language.
        assert len({llm_texts["zh"], llm_texts["ja"], llm_texts["en"]}) == 3, (name, llm_texts)

    cards.reset_for_tests()


@pytest.mark.asyncio
async def test_persona_reload_notice_uses_message_code_and_single_language_fallback(
    isolated_env,
    monkeypatch: pytest.MonkeyPatch,
):
    """Guardrail: persona preset reload pushes RELOAD_PAGE_PERSONA with single-language fallback regardless of char lang."""
    from utils.persona_presets import list_persona_presets

    sm = isolated_env["sm"]
    ledger = isolated_env["ledger"]
    presets = list_persona_presets()
    p1 = presets[0]["preset_id"]
    p2 = presets[1]["preset_id"] if len(presets) > 1 else None

    hook_calls: list[dict[str, Any]] = []

    async def _capture_reload_hook(session: Any, message: str, message_code: str | None = None) -> bool:
        del session
        hook_calls.append({"message": message, "message_code": message_code})
        return True

    configure_host(send_reload_page_notice=_capture_reload_hook)

    # Apply under zh and ja via host hook -> identical English fallback + RELOAD_PAGE_PERSONA code.
    for char_lang, target_preset in (("zh", p1), ("ja", p2)):
        live_mgr = sm["Lanlan"]
        live_mgr.is_active = True
        live_mgr.session = object()
        res = await service._apply_setting_mutation(
            SETTING_SPECS["character.persona_preset"],
            target_preset,
            character_name="Lanlan",
            lang=char_lang,
            via="tool",
            session_manager=sm,
            ledger=ledger,
        )
        assert res["success"] is True

    assert hook_calls == [
        {"message": service._RELOAD_PERSONA_FALLBACK, "message_code": "RELOAD_PAGE_PERSONA"},
        {"message": service._RELOAD_PERSONA_FALLBACK, "message_code": "RELOAD_PAGE_PERSONA"},
    ]

    # Also verify direct WS fallback path when no send_reload_page_notice hook is registered.
    configure_host(send_reload_page_notice=None)
    live_mgr = sm["Lanlan"]
    live_mgr.is_active = True
    live_mgr.session = object()
    ws_fallback = _FakeWebSocket()
    live_mgr.websocket = ws_fallback
    res_ws = await service._apply_setting_mutation(
        SETTING_SPECS["character.persona_preset"],
        p1,
        character_name="Lanlan",
        lang="ko",
        via="tool",
        session_manager=sm,
        ledger=ledger,
    )
    assert res_ws["success"] is True
    reload_frames = [f for f in ws_fallback.sent if f.get("type") == "reload_page"]
    assert len(reload_frames) == 1
    inner = json.loads(reload_frames[0]["message"])
    assert inner == {
        "code": "RELOAD_PAGE_PERSONA",
        "details": {"message": service._RELOAD_PERSONA_FALLBACK},
    }
    cards.reset_for_tests()


@pytest.mark.asyncio
async def test_persona_preset_v2_custom_prompt_guard_and_joint_version_rollback(isolated_env):
    """self_settings rejects v2-only presets on v1 custom-prompt cards and skips entire rollback on concurrent version change."""
    from utils.config_manager import delete_reserved, get_reserved, set_reserved
    from utils.persona_presets import build_persona_override_payload

    spec = resolve_setting_spec("character.persona_preset")
    assert spec is not None
    cm = isolated_env["cm"]
    sm = isolated_env["sm"]
    ledger = isolated_env["ledger"]
    char_payload = cm.characters["\u732b\u5a18"]["Lanlan"]

    # (a) Hand-written custom system_prompt card at v1 rejects v2-only preset 'natural_chat'.
    set_reserved(char_payload, "system_prompt", "Hand-written custom prompt for Clara.")
    set_reserved(char_payload, "persona_prompt_version", "v1")
    delete_reserved(char_payload, "persona_override")
    res_reject = await service._apply_setting_mutation(
        spec,
        "natural_chat",
        character_name="Lanlan",
        lang="zh-CN",
        via="tool",
        session_manager=sm,
        ledger=ledger,
    )
    assert res_reject["success"] is False
    assert res_reject["error"] == "custom_system_prompt_unsupported"
    assert get_reserved(char_payload, "persona_override", default=None) is None
    assert get_reserved(char_payload, "persona_prompt_version") == "v1"

    # (b) Clearing classic_genki/v1 saves empty override + base v1; if concurrent writer toggles base to v2
    # before init_one fails, surgical rollback skips the ENTIRE persona rollback (does not restore v1 override).
    delete_reserved(char_payload, "system_prompt")
    delete_reserved(char_payload, "persona_prompt_version")
    v1_override = build_persona_override_payload(
        "classic_genki",
        source="user_selection",
        selected_at="2026-12-07T00:00:00Z",
        lang="zh-CN",
        prompt_version="v1",
    )
    assert v1_override is not None
    set_reserved(char_payload, "persona_override", v1_override)

    async def _concurrent_v2_toggle_then_fail(_name, **_kwargs):
        set_reserved(cm.characters["\u732b\u5a18"]["Lanlan"], "persona_prompt_version", "v2")
        raise RuntimeError("init_one boom after concurrent v2 toggle")

    configure_host(get_init_one_catgirl=lambda: _concurrent_v2_toggle_then_fail)
    res_clear = await service._apply_setting_mutation(
        spec,
        None,
        character_name="Lanlan",
        lang="zh-CN",
        via="tool",
        session_manager=sm,
        ledger=ledger,
    )
    assert res_clear["success"] is False and res_clear["error"] == "persona_preset_apply_failed"
    assert get_reserved(cm.characters["\u732b\u5a18"]["Lanlan"], "persona_prompt_version") == "v2"
    assert get_reserved(cm.characters["\u732b\u5a18"]["Lanlan"], "persona_override", default=None) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "has_init,replacement_generation",
    [(False, None), (True, None), (True, 19), (True, 2)],
    ids=["no-init", "same", "newer", "older"],
)
async def test_persona_reload_expires_old_opening_if_end_session_fails(
    isolated_env, monkeypatch, has_init, replacement_generation,
):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from main_logic.proactive_chat.attention import Opportunity
    from main_logic.role_runtime import composition, runtime
    from utils.persona_presets import list_persona_presets

    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    monkeypatch.setattr(composition, "install", lambda owner: None)
    sm = isolated_env["sm"]
    mgr = sm["Lanlan"]
    peer = sm["B"] = _FakeManager("B")
    for role, key in ((mgr, "a"), (peer, "b")):
        role.character_basic_config = {role.lanlan_name: {"_reserved": {"character_uid": key * 32}}}
        role._reload_generation = 4
    mgr.is_active = True
    session = mgr.session = object()
    observed_at_end = []
    init_calls = []

    async def fail_end_session(**kwargs):
        observed_at_end.append((mgr._reload_generation, mgr._reload_pending))
        raise RuntimeError("synthetic session end failure")

    mgr.end_session = AsyncMock(side_effect=fail_end_session)

    async def init_one(name, **kwargs):
        init_calls.append(name)
        assert kwargs["reload_pending"]
        if replacement_generation is not None:
            sm[name] = SimpleNamespace(
                lanlan_name=name, character_basic_config=mgr.character_basic_config,
                _reload_pending=kwargs["reload_pending"], _reload_generation=replacement_generation,
            )

    configure_host(
        send_reload_page_notice=AsyncMock(return_value=True),
        get_init_one_catgirl=lambda: init_one if has_init else None,
        clear_character_recent_history=AsyncMock(),
    )
    before, other = Opportunity.capture(mgr), Opportunity.capture(peer)
    try:
        assert before.allowed() and other.allowed()
        result = await service._apply_setting_mutation(
            SETTING_SPECS["character.persona_preset"], list_persona_presets()[0]["preset_id"],
            character_name="Lanlan", lang="en", via="tool", session_manager=sm, ledger=isolated_env["ledger"],
        )
        assert result["success"]
        mgr.end_session.assert_awaited_once()
        assert observed_at_end == [(5, True)]
        assert init_calls == (["Lanlan"] if has_init else [])
        assert mgr.is_active and mgr.session is session
        active = sm["Lanlan"]
        if replacement_generation is None:
            assert active is mgr
        else:
            assert active is not mgr and active._reload_pending
            assert active._reload_generation == max(5, replacement_generation)
        assert mgr._reload_pending
        # No poll of this manager while pending. The generation must survive the flag.
        mgr._reload_pending = False
        assert not before.current() and not before.allowed()
        assert mgr._reload_generation == 5
        active._reload_pending = False
        fresh = Opportunity.capture(active)
        assert fresh.allowed()
        if active is mgr:
            assert fresh.owner is before.owner
        assert sm["B"] is peer and runtime.get_runtime(peer) is other.owner
        assert other.current() and other.allowed()
        assert peer._reload_generation == 4 and not peer._reload_pending
    finally:
        await runtime.close_all([mgr, peer] if sm["Lanlan"] is mgr else [mgr, sm["Lanlan"], peer])


@pytest.mark.asyncio
@pytest.mark.parametrize(("key", "value"), [
    ("user.profile", {"hobby": "music"}),
    ("user.rename", "NewName"),
    ("ui.language", "ja"),
])
async def test_role_settings_card_invalidated_during_ledger_begin(isolated_env, monkeypatch, key, value):
    from main_logic.role_runtime import composition
    from utils.config_manager.reserved_schema import set_reserved

    env = isolated_env
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    monkeypatch.setattr(composition, "install", lambda owner: None)
    mgr = env["mgr"]
    profile = {}
    set_reserved(profile, "character_uid", "a" * 32)
    mgr.character_basic_config = {"Lanlan": profile}
    mgr.session = object()
    original = copy.deepcopy(env["cm"].characters)
    original_lang = env["prefs"].ui_language
    _mock_extractor(monkeypatch, ExtractedIntent(action="set", key=key, value=value, user_requested_this_change=True))
    result = await service.execute_tool_call(
        character_name="Lanlan", lang="en", arguments={"action": "set", "request": "change"},
        raw_user_text="change", session_manager=env["sm"], return_result=True,
    )
    assert result["status"] == "card_sent"
    ledger = env["ledger"]
    begin = ledger.begin_change

    async def switch_during_begin(**kwargs):
        row = await begin(**kwargs)
        mgr.session = object()
        return row

    monkeypatch.setattr(ledger, "begin_change", switch_during_begin)
    answer = await cards.answer_card(result["card"].task_id, choice="once", session_manager=env["sm"])
    assert answer["outcome"] == cards.STALE and not answer["success"]
    assert env["cm"].characters == original and env["prefs"].ui_language == original_lang
    assert not mgr.callbacks
    assert not await ledger.list_changes()
    assert not await ledger.has_pending_reconciliation()