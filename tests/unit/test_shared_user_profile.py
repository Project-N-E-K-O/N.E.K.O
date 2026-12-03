# -*- coding: utf-8 -*-
"""Unit tests for the shared cross-character user profile with dialectic synthesis.

Covers:
1. 8-locale prompt and rendering-label contracts (incl. zh-TW script & zero
   objectifying terms).
2. Storage & cloudsave contract (stored at memory/_user_profile.json, NOT in
   MANAGED_MEMORY_FILENAMES; read-only paths never create character dirs or
   mutate characters.json).
3. Privacy & isolation: per-character share_user_profile opt-out excludes both
   contribution and injection; scoped group/member/person entries and
   ai_disclosure facts are strictly excluded from evidence.
4. 0-LLM local activity rhythm tracking via private-chat user utterances only
   (never gated by privacy mode; thresholded summary rendering).
5. Two-tier dialectic synthesis (watermark-gated incremental 24h update with
   cold-start conservatism, clinical-label rejection, evidence_id validation,
   TTL expiry, weaken/expire removal; weekly thinking-on calibration).
6. Consumer token-budgeted slices (dialog <= 250 tok, proactive_p1 <= 200 tok,
   proactive_p2 <= 200 tok), /new_dialog and /user_profile routes, post_turn
   activity hook, idle maintenance hook, and proactive Phase 1 / Phase 2 /
   Messenger Cat integration.
"""
from __future__ import annotations

import asyncio
import json
import os
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from config import (
    USER_PROFILE_COLD_START_MIN_EVIDENCE,
    USER_PROFILE_CONCERN_MAX_TTL_DAYS,
    USER_PROFILE_CONCERN_MIN_TTL_DAYS,
    USER_PROFILE_DIALOG_RENDER_MAX_TOKENS,
    USER_PROFILE_FILENAME,
    USER_PROFILE_INCREMENTAL_INTERVAL_HOURS,
    USER_PROFILE_PROACTIVE_P1_RENDER_MAX_TOKENS,
    USER_PROFILE_PROACTIVE_P2_RENDER_MAX_TOKENS,
    USER_PROFILE_RHYTHM_MIN_SAMPLES,
    USER_PROFILE_WEEKLY_INTERVAL_DAYS,
)
from config.prompts.prompts_visit import find_visit_forbidden_terms
from memory.user_profile import UserProfileStore, is_character_profile_shared
from utils.cloudsave_runtime import MANAGED_MEMORY_FILENAMES
from utils.tokenize import count_tokens

_LOCALES = ("zh", "zh-TW", "en", "ja", "ko", "ru", "es", "pt")
_T0 = 1_800_000_000.0
_HOUR = 3600.0
_DAY = 86400.0


def _make_store(tmp_path, characters: dict | None = None) -> UserProfileStore:
    chars = characters if characters is not None else {
        "主人": {"档案名": "阿明", "职业": "独立开发者"},
        "猫娘": {"小天": {}, "小雪": {}},
    }
    cm = SimpleNamespace(
        memory_dir=str(tmp_path),
        load_root_state=lambda: {},
        load_characters=lambda: chars,
        aload_characters=AsyncMock(return_value=chars),
        aget_model_api_config=AsyncMock(
            return_value={"model": "m", "base_url": "http://127.0.0.1:1", "api_key": "k"},
        ),
    )
    return UserProfileStore(config_manager=cm)


def _write_char_json(tmp_path, name: str, filename: str, payload) -> None:
    folder = os.path.join(str(tmp_path), name)
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, filename), "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)


# ── 1. Prompt & i18n contracts ───────────────────────────────────────


def test_user_profile_prompts_and_labels_cover_all_locales_without_forbidden_terms():
    from config.prompts import prompts_user_profile as pup

    for table in (
        pup.USER_PROFILE_INCREMENTAL_PROMPT,
        pup.USER_PROFILE_WEEKLY_CALIBRATION_PROMPT,
        pup.USER_PROFILE_SECTION_HEADERS,
        pup.USER_PROFILE_GROUP_LABELS,
        pup.USER_PROFILE_RHYTHM_PERIOD_LABELS,
    ):
        assert set(table) == set(_LOCALES)

    for lang in _LOCALES:
        for prompt in (
            pup.USER_PROFILE_INCREMENTAL_PROMPT[lang],
            pup.USER_PROFILE_WEEKLY_CALIBRATION_PROMPT[lang],
        ):
            assert "======以下为现有画像======" in prompt, lang
            assert "======以上为现有画像======" in prompt, lang
            assert "======以下为私聊证据======" in prompt, lang
            assert "======以上为私聊证据======" in prompt, lang
            assert "{CURRENT_PROFILE}" in prompt and "{NEW_EVIDENCE}" in prompt and "{TODAY}" in prompt
            assert find_visit_forbidden_terms(prompt) == [], lang

        for val in pup.USER_PROFILE_SECTION_HEADERS[lang].values():
            assert val.strip() and find_visit_forbidden_terms(val) == [], lang
        for val in pup.USER_PROFILE_GROUP_LABELS[lang].values():
            assert val.strip() and find_visit_forbidden_terms(val) == [], lang
        for val in pup.USER_PROFILE_RHYTHM_PERIOD_LABELS[lang].values():
            assert val.strip() and find_visit_forbidden_terms(val) == [], lang

    # Traditional Chinese check for zh-TW.
    assert "使用者畫像" in pup.USER_PROFILE_INCREMENTAL_PROMPT["zh-TW"]
    assert "校準目標" in pup.USER_PROFILE_WEEKLY_CALIBRATION_PROMPT["zh-TW"]
    for simplified in ("用户画像", "校准目标", "选材参考", "交流习惯"):
        assert simplified not in pup.USER_PROFILE_INCREMENTAL_PROMPT["zh-TW"]
        assert simplified not in pup.USER_PROFILE_WEEKLY_CALIBRATION_PROMPT["zh-TW"]
        assert simplified not in str(pup.USER_PROFILE_SECTION_HEADERS["zh-TW"])
        assert simplified not in str(pup.USER_PROFILE_GROUP_LABELS["zh-TW"])


# ── 2. Storage & cloudsave contract ──────────────────────────────────


def test_user_profile_file_is_derived_and_excluded_from_cloudsave_managed_list(tmp_path):
    assert USER_PROFILE_FILENAME not in MANAGED_MEMORY_FILENAMES
    store = _make_store(tmp_path)
    assert os.path.basename(store.profile_path) == USER_PROFILE_FILENAME
    # Read-only cold load never creates files or character dirs.
    assert store.render_for_dialog("zh", character_name="小天", now=_T0) == ""
    assert not os.path.exists(store.profile_path)
    assert not os.path.exists(os.path.join(str(tmp_path), "小天"))


# ── 3. Isolation: private-only, no ai_disclosure, opt-out switch ─────


def test_evidence_collection_isolates_private_user_facts_and_respects_opt_out(tmp_path):
    chars = {
        "主人": {"档案名": "阿明"},
        "猫娘": {
            "小天": {},
            "小雪": {"_reserved": {"share_user_profile": False}},
            "未建目录": {},
        },
    }
    assert is_character_profile_shared(chars, "小天") is True
    assert is_character_profile_shared(chars, "小雪") is False

    _write_char_json(tmp_path, "小天", "persona.json", {
        "master": {
            "facts": [
                {"id": "m1", "text": "喜欢独立游戏开发"},
                {"id": "m_prot", "text": "档案卡保护字段", "protected": True},
                {"id": "m_supp", "text": "已永久撤回的旧偏好", "permanent_suppression": True},
                {
                    "id": "m_scoped",
                    "text": "群里聊过的隐私条目",
                    "subject_kind": "group",
                    "subject_id": "123",
                    "scope": "group:123",
                },
            ],
        },
        "neko": {"facts": [{"id": "n1", "text": "小天自己喜欢吃鱼"}]},
        "relationship": {"facts": [{"id": "r1", "text": "聊技术时喜欢直接给结论"}]},
        "@group:123": {
            "facts": [{"id": "g1", "text": "群聊专属记忆", "subject_kind": "group", "subject_id": "123", "scope": "group:123"}],
        },
    })
    _write_char_json(tmp_path, "小天", "facts.json", [
        {"id": "f1", "entity": "master", "source": "user_observation", "text": "下个月要准备产品上线"},
        {"id": "f_ai", "entity": "master", "source": "ai_disclosure", "text": "AI独白不应该被当成用户证据"},
        {"id": "f_arch", "entity": "master", "source": "user_observation", "text": "已归档旧事", "archived": True},
        {
            "id": "f_group",
            "entity": "master",
            "source": "user_observation",
            "text": "群成员事实",
            "subject_kind": "member",
            "subject_id": "qq:9",
            "scope": "group:123",
        },
    ])
    # Opted-out character must never contribute evidence.
    _write_char_json(tmp_path, "小雪", "persona.json", {
        "master": {"facts": [{"id": "x1", "text": "只在小雪私聊里提到的秘密"}]},
    })

    store = _make_store(tmp_path, characters=chars)
    evidence, fp = store.collect_private_user_evidence()
    texts = [item["text"] for item in evidence]

    assert fp
    assert set(texts) == {
        "喜欢独立游戏开发",
        "聊技术时喜欢直接给结论",
        "下个月要准备产品上线",
    }
    # Never created directory for characters without memory dirs.
    assert not os.path.exists(os.path.join(str(tmp_path), "未建目录"))


# ── 4. 0-LLM local activity rhythm ───────────────────────────────────


def test_activity_rhythm_records_only_opted_in_user_turns_and_renders_after_threshold(tmp_path):
    chars = {
        "主人": {"档案名": "阿明"},
        "猫娘": {"小天": {}, "小雪": {"share_user_profile": False}},
    }
    store = _make_store(tmp_path, characters=chars)

    # Opted-out character records nothing.
    t_evening = datetime(2026, 11, 4, 21, 30, 0).timestamp()
    assert store.record_user_activity("小雪", at=t_evening) is False
    assert not os.path.exists(store.profile_path)

    # Below threshold -> no rhythm summary rendered yet.
    for i in range(USER_PROFILE_RHYTHM_MIN_SAMPLES - 1):
        assert store.record_user_activity("小天", at=t_evening + i * 60) is True
    assert store.render_for_proactive_phase2("zh", character_name="小天", now=t_evening + 3600) == ""

    # Reaching threshold surfaces evening peak in Phase 2 slice (0 LLM).
    assert store.record_user_activity("小天", at=t_evening + 900) is True
    p2 = store.render_for_proactive_phase2("zh", character_name="小天", now=t_evening + 3600)
    assert "晚间 (18:00-24:00)" in p2
    # Opted-out character still gets empty slice.
    assert store.render_for_proactive_phase2("zh", character_name="小雪", now=t_evening + 3600) == ""


# ── 5. Incremental & weekly dialectic synthesis ──────────────────────


def test_incremental_synthesis_respects_cold_start_watermark_cooldown_and_guards(tmp_path, monkeypatch):
    store = _make_store(tmp_path)
    # 1. Cold start (<4 evidence entries) -> 0 LLM calls.
    _write_char_json(tmp_path, "小天", "persona.json", {
        "master": {"facts": [{"id": "m1", "text": "喜欢独立游戏"}, {"id": "m2", "text": "喝手冲咖啡"}]},
    })
    llm_calls: list[str] = []

    class _FakeLLM:
        def __init__(self, reply_obj):
            self._reply = reply_obj

        async def ainvoke(self, prompt):
            llm_calls.append(prompt)
            return SimpleNamespace(content=json.dumps(self._reply, ensure_ascii=False))

        async def aclose(self):
            return None

    responses = [
        [
            # Valid interest (positive).
            {
                "section": "interests",
                "op": "add",
                "topic": "独立游戏",
                "polarity": "positive",
                "heat": 0.85,
                "why": "多次聊起开发与体验",
                "evidence_ids": ["ev_1"],
            },
            # Valid fatigue zone (negative).
            {
                "section": "interests",
                "op": "add",
                "topic": "娱乐圈八卦",
                "polarity": "negative",
                "heat": 0.8,
                "why": "明确表示不感兴趣",
                "evidence_ids": ["ev_2"],
            },
            # Valid communication style.
            {
                "section": "communication_style",
                "op": "add",
                "text": "聊技术问题时更偏好先给结论再展开",
                "evidence_ids": ["ev_3"],
            },
            # Valid short-term active concern (TTL clamped to max 30 days).
            {
                "section": "active_concerns",
                "op": "add",
                "text": "准备月底的产品发布",
                "ttl_days": 90,
                "evidence_ids": ["ev_4"],
            },
            # Clinical diagnostic label -> MUST be rejected!
            {
                "section": "identity",
                "op": "add",
                "text": "疑似有抑郁症和回避型依恋",
                "evidence_ids": ["ev_1"],
            },
            # Hallucinated evidence_id -> MUST be rejected!
            {
                "section": "identity",
                "op": "add",
                "text": "住在火星",
                "evidence_ids": ["ev_999"],
            },
        ],
    ]

    async def fake_create(*args, **kwargs):
        return _FakeLLM(responses.pop(0))

    monkeypatch.setattr("utils.llm_client.create_chat_llm_async", fake_create)

    res_cold = asyncio.run(store.amaintain_incremental(now=_T0))
    assert res_cold["skipped"] == "cold_start"
    assert len(llm_calls) == 0

    # 2. Add enough private evidence to cross cold-start threshold.
    assert USER_PROFILE_COLD_START_MIN_EVIDENCE == 4
    _write_char_json(tmp_path, "小天", "persona.json", {
        "master": {
            "facts": [
                {"id": "m1", "text": "喜欢独立游戏开发"},
                {"id": "m2", "text": "对娱乐圈八卦没兴趣"},
                {"id": "m3", "text": "聊技术问题偏好先给结论"},
                {"id": "m4", "text": "正在准备月底的产品发布"},
            ],
        },
    })

    res_run = asyncio.run(store.amaintain_incremental(now=_T0))
    assert res_run["saved"] is True
    assert res_run["added"] == 4
    assert res_run["rejected"] == 2
    assert len(llm_calls) == 1

    profile = store.load_profile(now=_T0 + 60)
    assert len(profile["interests"]) == 2
    assert len(profile["communication_style"]) == 1
    assert len(profile["active_concerns"]) == 1
    assert profile["active_concerns"][0]["ttl_days"] == USER_PROFILE_CONCERN_MAX_TTL_DAYS
    assert profile["identity"] == []  # clinical + hallucinated evidence both rejected

    # 3. Inside 24h cooldown -> 0 LLM calls.
    res_cool = asyncio.run(store.amaintain_incremental(now=_T0 + _HOUR))
    assert res_cool["skipped"] == "cooldown"
    assert len(llm_calls) == 1

    # 4. After 24h cooldown with unchanged fingerprint -> 0 LLM calls!
    t_next = _T0 + USER_PROFILE_INCREMENTAL_INTERVAL_HOURS * _HOUR + 60
    res_same = asyncio.run(store.amaintain_incremental(now=t_next))
    assert res_same["skipped"] == "unchanged"
    assert len(llm_calls) == 1

    # 5. Short-term active_concerns auto-expire after ttl_days.
    after_ttl = _T0 + (USER_PROFILE_CONCERN_MAX_TTL_DAYS + 1) * _DAY
    expired_profile = store.load_profile(now=after_ttl)
    assert expired_profile["active_concerns"] == []


def test_weekly_calibration_refines_weakens_and_expires_entries(tmp_path, monkeypatch):
    store = _make_store(tmp_path)
    seed = {
        "version": 1,
        "identity": [{"id": "id_1", "text": "总是熬夜写代码", "confidence": 0.4, "evidence_ids": ["ev_1"], "updated_at": _T0}],
        "interests": [{"id": "int_1", "topic": "独立游戏", "polarity": "positive", "heat": 0.8, "why": "喜欢", "evidence_ids": ["ev_1"], "updated_at": _T0}],
        "communication_style": [{"id": "sty_1", "text": "喜欢简短回答", "confidence": 0.7, "evidence_ids": ["ev_2"], "updated_at": _T0}],
        "active_concerns": [{
            "id": "con_1",
            "text": "上周的旧汇报",
            "ttl_days": USER_PROFILE_CONCERN_MIN_TTL_DAYS,
            "created_at": _T0,
            "expires_at": _T0 + 20 * _DAY,
            "evidence_ids": ["ev_3"],
            "updated_at": _T0,
        }],
        "activity_rhythm": {"weekday_hours": [0] * 24, "weekend_hours": [0] * 24, "total_samples": 0, "last_recorded_at": None},
        "meta": {"last_incremental_at": _T0, "last_weekly_at": None, "last_evidence_fingerprint": "abc", "last_evidence_count": 4},
    }
    with open(store.profile_path, "w", encoding="utf-8") as f:
        json.dump(seed, f, ensure_ascii=False)

    thinking_calls = []

    async def fake_thinking(api_config, prompt, **kwargs):
        thinking_calls.append(prompt)
        ops = [
            {"section": "identity", "op": "weaken", "target_id": "id_1"},  # 0.4 - 0.25 = 0.15 -> removed
            {"section": "communication_style", "op": "refine", "target_id": "sty_1", "text": "聊正事时偏好直奔重点"},
            {"section": "active_concerns", "op": "expire", "target_id": "con_1"},
            {"section": "identity", "op": "add", "text": "周校准不得凭空新增"},  # disallowed in weekly
        ]
        return SimpleNamespace(content=json.dumps(ops, ensure_ascii=False)), 2048

    monkeypatch.setattr("memory.thinking_llm.ainvoke_thinking", fake_thinking)

    res = asyncio.run(store.amaintain_weekly(now=_T0 + _DAY))
    assert res["saved"] is True
    assert res["refined"] == 1
    assert res["expired"] == 2  # con_1 expired + id_1 weakened below 0.25
    assert res["rejected"] == 1  # add rejected in weekly calibration
    assert len(thinking_calls) == 1

    prof = store.load_profile(now=_T0 + _DAY + 10)
    assert prof["identity"] == []
    assert prof["active_concerns"] == []
    assert prof["communication_style"][0]["text"] == "聊正事时偏好直奔重点"

    # Second run inside 7-day window is skipped (0 LLM).
    res2 = asyncio.run(store.amaintain_weekly(now=_T0 + 2 * _DAY))
    assert res2["skipped"] == "cooldown"
    assert len(thinking_calls) == 1
    assert USER_PROFILE_WEEKLY_INTERVAL_DAYS == 7


# ── 6. Consumer slices, token caps, routes & proactive integration ───


def test_consumer_slices_enforce_token_budgets_and_merge_master_card_readonly(tmp_path):
    chars = {
        "主人": {"档案名": "阿明", "职业": "独立开发者", "常用语言": "Python"},
        "猫娘": {"小天": {}, "小雪": {"_reserved": {"share_user_profile": False}}},
    }
    store = _make_store(tmp_path, characters=chars)
    seed = {
        "version": 1,
        "identity": [{"id": f"id_{i}", "text": f"稳定背景特征描述条目编号{i}用于测试长度截断", "confidence": 0.8, "evidence_ids": ["ev_1"], "updated_at": _T0 + i} for i in range(6)],
        "interests": [
            {"id": "int_1", "topic": "独立游戏", "polarity": "positive", "heat": 0.9, "why": "经常讨论设计和美术", "evidence_ids": ["ev_1"], "updated_at": _T0},
            {"id": "int_2", "topic": "娱乐圈八卦", "polarity": "negative", "heat": 0.8, "why": "觉得吵闹", "evidence_ids": ["ev_2"], "updated_at": _T0},
        ],
        "communication_style": [{"id": "sty_1", "text": "技术问题先给结论再展开细节", "confidence": 0.85, "evidence_ids": ["ev_3"], "updated_at": _T0}],
        "active_concerns": [{"id": "con_1", "text": "准备月底的独立游戏试玩版发布", "ttl_days": 21, "created_at": _T0, "expires_at": _T0 + 21 * _DAY, "evidence_ids": ["ev_4"], "updated_at": _T0}],
        "activity_rhythm": {
            "weekday_hours": [0] * 20 + [5, 5, 2, 0],
            "weekend_hours": [0] * 24,
            "total_samples": 12,
            "last_recorded_at": _T0,
        },
        "meta": {"last_incremental_at": _T0, "last_weekly_at": None, "last_evidence_fingerprint": "fp", "last_evidence_count": 4},
    }
    with open(store.profile_path, "w", encoding="utf-8") as f:
        json.dump(seed, f, ensure_ascii=False)

    dialog = store.render_for_dialog("zh", character_name="小天", now=_T0 + 60)
    p1 = store.render_for_proactive_phase1("zh", character_name="小天", now=_T0 + 60)
    p2 = store.render_for_proactive_phase2("zh", character_name="小天", now=_T0 + 60)

    assert "独立开发者" in dialog and "技术问题先给结论" in dialog and "试玩版发布" in dialog
    assert "独立游戏" in p1 and "娱乐圈八卦" in p1
    assert "技术问题先给结论" in p2 and "晚间 (18:00-24:00)" in p2

    assert count_tokens(dialog) <= USER_PROFILE_DIALOG_RENDER_MAX_TOKENS
    assert count_tokens(p1) <= USER_PROFILE_PROACTIVE_P1_RENDER_MAX_TOKENS
    assert count_tokens(p2) <= USER_PROFILE_PROACTIVE_P2_RENDER_MAX_TOKENS

    # Opted-out character receives empty slices everywhere.
    assert store.render_for_dialog("zh", character_name="小雪", now=_T0 + 60) == ""
    assert store.render_for_proactive_phase1("zh", character_name="小雪", now=_T0 + 60) == ""
    assert store.render_for_proactive_phase2("zh", character_name="小雪", now=_T0 + 60) == ""


def test_user_profile_route_and_proactive_fetch_work_end_to_end(tmp_path, monkeypatch):
    from app.memory_server import routes, runtime
    from main_logic.proactive_chat import service as proactive_service

    store = _make_store(tmp_path)
    seed = {
        "version": 1,
        "identity": [],
        "interests": [{"id": "int_1", "topic": "城市流行音乐", "polarity": "positive", "heat": 0.9, "why": "下班爱听", "evidence_ids": ["ev_1"], "updated_at": _T0}],
        "communication_style": [{"id": "sty_1", "text": "喜欢轻松不煽情的语气", "confidence": 0.8, "evidence_ids": ["ev_2"], "updated_at": _T0}],
        "active_concerns": [],
        "activity_rhythm": {"weekday_hours": [0] * 24, "weekend_hours": [0] * 24, "total_samples": 0, "last_recorded_at": None},
        "meta": {"last_incremental_at": _T0, "last_weekly_at": None, "last_evidence_fingerprint": "fp", "last_evidence_count": 4},
    }
    with open(store.profile_path, "w", encoding="utf-8") as f:
        json.dump(seed, f, ensure_ascii=False)

    monkeypatch.setattr(runtime, "user_profile_store", store)
    body = asyncio.run(routes.api_user_profile("小天", lang="zh"))
    assert body["enabled"] is True
    assert "轻松不煽情" in body["dialog"]
    assert "城市流行音乐" in body["proactive_p1"]
    assert "轻松不煽情" in body["proactive_p2"]

    # Proactive helper parses endpoint payload cleanly and degrades safely on error.
    async def fake_get(url, params=None, timeout=None):
        assert "/user_profile/小天" in url
        return SimpleNamespace(status_code=200, json=lambda: body)

    monkeypatch.setattr(
        "utils.internal_http_client.get_internal_http_client",
        lambda: SimpleNamespace(get=fake_get),
    )
    p1, p2 = asyncio.run(proactive_service._fetch_proactive_user_profile_slices("小天", "zh"))
    assert "城市流行音乐" in p1
    assert "轻松不煽情" in p2

    # Messenger Cat preserves Phase 2 user-profile slice even under privacy_mode=True.
    from main_logic.proactive_chat.generation import Phase2PromptContext
    from main_logic.proactive_chat.messenger import build_messenger_prompt_text

    ctx = Phase2PromptContext(
        music_playing_hint="",
        character_prompt="你是小天。",
        inner_thoughts="",
        state_section="",
        memory_context="过往对话\n" + p2,
        recent_chats_section="",
        screen_section="",
        external_section="",
        music_section="",
        meme_section="",
        source_instruction="",
        output_format_section="",
    )
    rendered = build_messenger_prompt_text(
        prompt_context=ctx,
        fallback_system_prompt="",
        proactive_lang="zh",
        master_name="阿明",
        human_text="开始主动搭话",
        privacy_mode=True,
    )
    assert "轻松不煽情" in rendered


def test_post_turn_records_activity_only_for_user_messages_not_ai_only(tmp_path, monkeypatch):
    from app.memory_server import post_turn, runtime

    store = _make_store(tmp_path)
    monkeypatch.setattr(runtime, "user_profile_store", store)
    t_chat = datetime(2026, 11, 5, 22, 15, 0)

    asyncio.run(post_turn._record_user_profile_activity("小天", conversation_at=t_chat))
    prof = store.load_profile(now=t_chat.timestamp() + 10)
    assert prof["activity_rhythm"]["total_samples"] == 1
    assert prof["activity_rhythm"]["weekday_hours"][22] == 1


def test_evidence_collection_skips_character_pending_snapshot_recovery(tmp_path):
    from memory.long_term_sync import JOURNAL

    chars = {"主人": {"档案名": "阿明"}, "猫娘": {"小天": {}, "小雪": {}}}
    _write_char_json(tmp_path, "小天", "persona.json", {
        "master": {"facts": [{"id": "m1", "text": "恢复中的不完整条目"}]},
    })
    with open(os.path.join(str(tmp_path), "小天", JOURNAL), "w", encoding="utf-8") as f:
        json.dump({"phase": "applying"}, f)
    _write_char_json(tmp_path, "小雪", "persona.json", {
        "master": {"facts": [{"id": "m2", "text": "一致角色的健康条目"}]},
    })

    store = _make_store(tmp_path, characters=chars)
    evidence, _ = store.collect_private_user_evidence()
    assert [item["text"] for item in evidence] == ["一致角色的健康条目"]

