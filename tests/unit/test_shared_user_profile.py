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
6. Consumer token-budgeted slices (dialog <= 400 tok, proactive_p1 <= 200 tok,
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

from tests.support.cut_off_work import until_cut_off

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
        {"id": "f_rel", "entity": "relationship", "source": "user_observation", "text": "用户叫小天老婆并约好每晚看她"},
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
    # Strictly master-only: character-specific relationship persona/facts must stay isolated.
    assert set(texts) == {
        "喜欢独立游戏开发",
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
    # Today's weekday rides along, so "this Friday" in the evidence can be placed.
    from config.prompts.prompts_user_profile import format_user_profile_today
    today = format_user_profile_today(datetime.fromtimestamp(_T0).date(), "zh")
    assert f"当前日期：{today}" in str(llm_calls[0])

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
    _write_char_json(tmp_path, "小天", "persona.json", {
        "master": {"facts": [{"id": "m_style", "text": "聊正事时偏好直奔重点"}]},
    })
    ev_list, _ = store.collect_private_user_evidence()
    ev_style = next(it["id"] for it in ev_list if it["text"] == "聊正事时偏好直奔重点")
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
            {
                "section": "communication_style",
                "op": "refine",
                "target_id": "sty_1",
                "text": "聊正事时偏好直奔重点",
                "evidence_ids": [ev_style],
            },
            # Weekly refine without valid evidence_ids MUST be rejected.
            {
                "section": "interests",
                "op": "refine",
                "target_id": "int_1",
                "topic": "无证据改写",
            },
            {"section": "active_concerns", "op": "expire", "target_id": "con_1"},
            {"section": "identity", "op": "add", "text": "周校准不得凭空新增", "evidence_ids": [ev_style]},  # disallowed in weekly
        ]
        return SimpleNamespace(content=json.dumps(ops, ensure_ascii=False)), 2048

    monkeypatch.setattr("memory.thinking_llm.ainvoke_thinking", fake_thinking)

    res = asyncio.run(store.amaintain_weekly(now=_T0 + _DAY))
    assert res["saved"] is True
    assert res["refined"] == 1
    assert res["expired"] == 2  # con_1 expired + id_1 weakened below 0.25
    assert res["rejected"] == 2  # add + ungrounded refine both rejected
    assert len(thinking_calls) == 1

    prof = store.load_profile(now=_T0 + _DAY + 10)
    assert prof["identity"] == []
    assert prof["active_concerns"] == []
    assert prof["communication_style"][0]["text"] == "聊正事时偏好直奔重点"
    assert prof["communication_style"][0]["source_keys"]  # bound to cited evidence
    assert prof["interests"][0]["topic"] == "独立游戏"

    # Second run inside 7-day window is skipped (0 LLM).
    res2 = asyncio.run(store.amaintain_weekly(now=_T0 + 2 * _DAY))
    assert res2["skipped"] == "cooldown"
    assert len(thinking_calls) == 1
    assert USER_PROFILE_WEEKLY_INTERVAL_DAYS == 7


def test_overlong_entry_is_cut_at_a_clause_and_the_prompt_date_carries_the_weekday(
    tmp_path, monkeypatch,
):
    # Recorded long runs stored entries over the cap as half sentences
    # ("...曾在对局中以21比17的") that went into the dialog prompt verbatim.
    from config import USER_PROFILE_ITEM_TEXT_MAX_TOKENS
    from config.prompts.prompts_user_profile import format_user_profile_today

    store = _make_store(tmp_path)
    _write_char_json(tmp_path, "小天", "persona.json", {
        "master": {"facts": [{"id": "m_trip", "text": "外出期间拜托阿宁和妹妹喂汤圆"}]},
    })
    ev_list, _ = store.collect_private_user_evidence()
    ev_trip = ev_list[0]["id"]
    seed = {
        "version": 1,
        "identity": [],
        "interests": [],
        "communication_style": [],
        "active_concerns": [{
            "id": "con_1", "text": "外出期间安排人喂汤圆", "ttl_days": 14,
            "created_at": _T0, "expires_at": _T0 + 14 * _DAY,
            "evidence_ids": ["ev_1"], "updated_at": _T0,
        }],
        "activity_rhythm": {"weekday_hours": [0] * 24, "weekend_hours": [0] * 24, "total_samples": 0, "last_recorded_at": None},
        "meta": {"last_incremental_at": _T0, "last_weekly_at": None, "last_evidence_fingerprint": "abc", "last_evidence_count": 1},
    }
    with open(store.profile_path, "w", encoding="utf-8") as f:
        json.dump(seed, f, ensure_ascii=False)
    long_text = (
        "外出两晚期间，除拜托阿宁帮忙喂养仓鼠汤圆外，也联系了在读大三的妹妹协助喂汤圆，"
        "目前正等待妹妹的回复，还打算回来以后请两个人一起吃顿饭表示感谢，"
        "顺便把下个月的出差安排也提前跟她们说清楚"
    )
    assert count_tokens(long_text) > USER_PROFILE_ITEM_TEXT_MAX_TOKENS
    prompts: list[str] = []

    async def fake_thinking(api_config, prompt, **kwargs):
        prompts.append(prompt)
        ops = [{
            "section": "active_concerns", "op": "refine", "target_id": "con_1",
            "text": long_text, "evidence_ids": [ev_trip],
        }]
        return SimpleNamespace(content=json.dumps(ops, ensure_ascii=False)), 2048

    monkeypatch.setattr("memory.thinking_llm.ainvoke_thinking", fake_thinking)

    res = asyncio.run(store.amaintain_weekly(now=_T0 + _DAY))

    assert res["refined"] == 1
    stored = store.load_profile(now=_T0 + _DAY + 10)["active_concerns"][0]["text"]
    assert count_tokens(stored) <= USER_PROFILE_ITEM_TEXT_MAX_TOKENS
    # Cut at the last clause break inside the cap, the comma dropped, marked.
    assert stored.endswith("…")
    body = stored[:-1]
    assert long_text.startswith(body) and long_text[len(body)] == "，"
    # The model sees today's weekday, so it can place "this Friday".
    [prompt] = prompts
    today = datetime.fromtimestamp(_T0 + _DAY).date()
    assert f"当前日期：{format_user_profile_today(today, 'zh')}" in prompt


def test_long_evidence_keeps_its_plain_cut_so_existing_provenance_still_matches(tmp_path):
    # Evidence text is hashed into the source_key profile entries cite; cutting
    # it differently would orphan every entry resting on a long fact.
    from utils.tokenize import truncate_to_tokens

    store = _make_store(tmp_path)
    long_fact = "，".join(["小满每周四晚上和同事老周去体育馆打羽毛球"] * 6)
    assert count_tokens(long_fact) > 60
    _write_char_json(tmp_path, "小天", "persona.json", {
        "master": {"facts": [{"id": "m_long", "text": long_fact}]},
    })
    ev_list, _ = store.collect_private_user_evidence()
    [ev] = ev_list
    assert ev["text"] == truncate_to_tokens(long_fact, 60).strip()


def test_synthesis_prompts_ask_for_short_entries_and_anchor_relative_dates():
    from datetime import date

    from config.prompts import prompts_user_profile as pup

    for lang in _LOCALES:
        for prompt in (
            pup.USER_PROFILE_INCREMENTAL_PROMPT[lang],
            pup.USER_PROFILE_WEEKLY_CALIBRATION_PROMPT[lang],
        ):
            # The relative-date rule names the evidence header fields it
            # anchors to; the old prompts never mentioned them.
            assert "recorded" in prompt and "event" in prompt, lang
    assert set(pup.USER_PROFILE_TODAY_FORMAT) == set(_LOCALES)
    assert set(pup.USER_PROFILE_WEEKDAY_NAMES) == set(_LOCALES)
    for lang in _LOCALES:
        names = pup.USER_PROFILE_WEEKDAY_NAMES[lang]
        assert len(names) == 7 and len(set(names)) == 7, lang
        rendered = pup.format_user_profile_today(date(2027, 3, 8), lang)  # a Monday
        assert rendered.startswith("2027-03-08") and names[0] in rendered, lang
    assert pup.format_user_profile_today(date(2027, 3, 12), "zh") == "2027-03-12（星期五）"
    assert pup.format_user_profile_today(date(2027, 3, 12), "zh_CN") == "2027-03-12（星期五）"


@pytest.mark.parametrize("template,min_shown", [
    # About 27 tokens each, a little over the recorded average (about 24).
    ("第{i}件事：最近常在{place}和同事老周聊起周末去哪里打羽毛球的安排", 12),
    # About 20 tokens each, what the one-short-sentence rule asks for.
    ("第{i}件事：常在{place}和老周聊周末去哪打羽毛球", 16),
])
def test_dialog_budget_fits_most_of_a_full_profile(template, min_shown):
    # Recorded long runs held 15 to 21 entries in these three groups; the old
    # 250-token budget showed only 8 to 10 of them.
    places = ["公司", "楼下", "地铁上", "健身房", "家里", "超市", "公园"]
    entries = [template.format(i=i, place=places[i % len(places)]) for i in range(19)]
    groups = [("基础背景", entries[:10]), ("交流习惯", entries[10:15]), ("近期在忙", entries[15:])]

    rendered = UserProfileStore._render_grouped_section(
        "dialog", groups, lang="zh", max_tokens=USER_PROFILE_DIALOG_RENDER_MAX_TOKENS,
    )

    assert count_tokens(rendered) <= USER_PROFILE_DIALOG_RENDER_MAX_TOKENS
    shown = sum(1 for e in entries if e in rendered)
    assert shown >= min_shown, shown


def test_render_squeezes_a_long_first_entry_at_a_boundary():
    entry = (
        "有固定的羽毛球运动习惯，常规球搭子为老周，每周四晚间会和老周打球，"
        "曾在对局中以21比17的比分战胜对方"
    )
    rendered = UserProfileStore._render_grouped_section(
        "dialog", [("背景", [entry])], lang="zh", max_tokens=40,
    )
    line = rendered.splitlines()[-1]
    assert count_tokens(rendered) <= 40
    assert line.endswith("…")
    body = line.split(": ", 1)[1][:-1]
    assert entry.startswith(body) and entry[len(body)] == "，"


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
    # Phase 2 slice carries only non-overlapping activity rhythm (style/concerns already arrive via /new_dialog).
    assert "晚间 (18:00-24:00)" in p2
    assert "技术问题先给结论" not in p2
    assert "试玩版发布" not in p2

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

    monkeypatch.setattr(runtime, "user_profile_store", store)
    body = asyncio.run(routes.api_user_profile("小天", lang="zh"))
    assert body["enabled"] is True
    assert "轻松不煽情" in body["dialog"]
    assert "城市流行音乐" in body["proactive_p1"]
    assert "晚间 (18:00-24:00)" in body["proactive_p2"]
    assert "轻松不煽情" not in body["proactive_p2"]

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
    assert "晚间 (18:00-24:00)" in p2
    assert "轻松不煽情" not in p2

    # Messenger Cat preserves Phase 2 user-profile slice even under privacy_mode=True.
    from main_logic.proactive_chat.generation import Phase2PromptContext
    from main_logic.proactive_chat.messenger import build_messenger_prompt_text

    ctx = Phase2PromptContext(
        music_playing_hint="",
        character_prompt="你是小天。",
        inner_thoughts=body["dialog"],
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
    assert "晚间 (18:00-24:00)" in rendered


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


# ── 7. Codex review regressions ──────────────────────────────────────


def test_opt_out_and_suppressed_evidence_deterministically_invalidate_derived_traits(
    tmp_path, monkeypatch,
):
    chars = {
        "主人": {"档案名": "阿明"},
        "猫娘": {"小天": {}, "小雪": {}},
    }
    _write_char_json(tmp_path, "小天", "persona.json", {
        "master": {
            "facts": [
                {"id": "a1", "text": "只在小天私聊里提过的咖啡习惯"},
                {"id": "a2", "text": "平时喜欢写 Rust 工具"},
                {"id": "a3", "text": "周末常去城东旧书店"},
                {"id": "a4", "text": "下周要交系统重构方案"},
            ],
        },
    })
    _write_char_json(tmp_path, "小雪", "persona.json", {
        "master": {"facts": [{"id": "b1", "text": "聊技术时偏好先给结论"}]},
    })

    store = _make_store(tmp_path, characters=chars)
    evidence, _ = store.collect_private_user_evidence()
    ev_by_text = {item["text"]: item["id"] for item in evidence}

    class _FakeLLM:
        async def ainvoke(self, prompt):
            ops = [
                {
                    "section": "identity",
                    "op": "add",
                    "text": "习惯手冲咖啡",
                    "evidence_ids": [ev_by_text["只在小天私聊里提过的咖啡习惯"]],
                },
                {
                    "section": "interests",
                    "op": "add",
                    "topic": "Rust 工具",
                    "polarity": "positive",
                    "heat": 0.9,
                    "why": "平时常写",
                    "evidence_ids": [ev_by_text["平时喜欢写 Rust 工具"]],
                },
                {
                    "section": "communication_style",
                    "op": "add",
                    "text": "聊技术先给结论",
                    "evidence_ids": [ev_by_text["聊技术时偏好先给结论"]],
                },
            ]
            return SimpleNamespace(content=json.dumps(ops, ensure_ascii=False))

        async def aclose(self):
            return None

    async def fake_create(*args, **kwargs):
        return _FakeLLM()

    monkeypatch.setattr("utils.llm_client.create_chat_llm_async", fake_create)
    assert asyncio.run(store.amaintain_incremental(now=_T0))["saved"] is True

    # Also record activity rhythm samples under 小天.
    t_eve = datetime(2026, 11, 4, 21, 0, 0).timestamp()
    for i in range(USER_PROFILE_RHYTHM_MIN_SAMPLES):
        store.record_user_activity("小天", at=t_eve + i * 60)

    # 1. Permanently suppress one supporting fact of 小天 -> Rust 工具 is immediately
    # invalidated on render even before the next LLM run!
    _write_char_json(tmp_path, "小天", "persona.json", {
        "master": {
            "facts": [
                {"id": "a1", "text": "只在小天私聊里提过的咖啡习惯"},
                {"id": "a2", "text": "平时喜欢写 Rust 工具", "permanent_suppression": True},
                {"id": "a3", "text": "周末常去城东旧书店"},
                {"id": "a4", "text": "下周要交系统重构方案"},
            ],
        },
    })
    assert "Rust 工具" not in store.render_for_proactive_phase1("zh", character_name="小雪", now=_T0 + 60)
    assert "习惯手冲咖啡" in store.render_for_dialog("zh", character_name="小雪", now=_T0 + 60)

    # 2. User disables share_user_profile for 小天 -> 小天's derived trait AND rhythm
    # samples disappear immediately for 小雪, even though remaining evidence (<4) hits cold_start!
    chars["猫娘"]["小天"]["_reserved"] = {"share_user_profile": False}
    dialog_b = store.render_for_dialog("zh", character_name="小雪", now=_T0 + 60)
    p2_b = store.render_for_proactive_phase2("zh", character_name="小雪", now=_T0 + 60)
    assert "习惯手冲咖啡" not in dialog_b
    assert "聊技术先给结论" in dialog_b
    assert "晚间 (18:00-24:00)" not in p2_b

    # Maintenance purges opted-out contributions on disk even when cold_start triggers.
    res_purge = asyncio.run(store.amaintain_incremental(now=_T0 + 120))
    assert res_purge["purged"] >= 2
    persisted = store.load_profile(now=_T0 + 120)
    assert persisted["identity"] == []
    assert persisted["interests"] == []
    assert persisted["activity_rhythm"]["total_samples"] == 0


def test_incremental_cursor_processes_overflow_evidence_across_passes_and_weekly_never_advances_it(
    tmp_path, monkeypatch,
):
    from memory import user_profile as up_mod

    # Shrink evidence budget tightly so 6 entries span 2 passes.
    monkeypatch.setattr(up_mod, "USER_PROFILE_SYNTHESIS_EVIDENCE_MAX_TOKENS", 60)
    _write_char_json(tmp_path, "小天", "persona.json", {
        "master": {
            "facts": [
                {"id": f"m{i}", "text": f"测试长期兴趣条目编号{i:02d}关于独立开发与摄影记录"}
                for i in range(1, 7)
            ],
        },
    })
    store = _make_store(tmp_path)
    inc_prompts: list[str] = []

    class _FakeLLM:
        async def ainvoke(self, prompt):
            inc_prompts.append(prompt)
            # Pick the first evidence id present in this prompt.
            import re as _re
            first_ev = _re.search(r"\[(ev_\d+)\]", prompt).group(1)
            return SimpleNamespace(content=json.dumps([
                {
                    "section": "identity",
                    "op": "add",
                    "text": f"批次吸收_{len(inc_prompts)}",
                    "evidence_ids": [first_ev],
                },
            ], ensure_ascii=False))

        async def aclose(self):
            return None

    async def fake_create(*args, **kwargs):
        return _FakeLLM()

    monkeypatch.setattr("utils.llm_client.create_chat_llm_async", fake_create)

    # Pass 1 processes a subset of evidence (budget-limited).
    res1 = asyncio.run(store.amaintain_incremental(now=_T0))
    assert res1["saved"] is True
    assert res1["shown_count"] < 6
    shown_pass1 = inc_prompts[0]

    # First-ever incremental commit seeds last_weekly_at so an immediate weekly
    # check in the same idle tick hits cooldown instead of double-billing.
    async def fake_thinking(api_config, prompt, **kwargs):
        return SimpleNamespace(content="[]"), 2048

    monkeypatch.setattr("memory.thinking_llm.ainvoke_thinking", fake_thinking)
    res_week_early = asyncio.run(store.amaintain_weekly(now=_T0 + _HOUR))
    assert res_week_early["skipped"] == "cooldown"

    # Once the 7-day weekly window elapses, weekly calibration runs and MUST NOT
    # mark remaining unprocessed evidence as processed!
    t_week = _T0 + USER_PROFILE_WEEKLY_INTERVAL_DAYS * _DAY + 60
    res_week = asyncio.run(store.amaintain_weekly(now=t_week))
    assert res_week["saved"] is True

    # Next incremental pass MUST still run and prioritize the previously
    # excluded evidence instead of skipping as "unchanged"!
    t2 = t_week + 60
    res2 = asyncio.run(store.amaintain_incremental(now=t2))
    assert res2.get("skipped") is None
    assert res2["saved"] is True
    assert len(inc_prompts) == 2

    import re as _re

    def _extract_ev_ids(prompt_text: str) -> list[str]:
        m = _re.search(
            r"======以下为私聊证据======\n(.*?)\n======以上为私聊证据======",
            prompt_text,
            flags=_re.S,
        )
        assert m is not None
        return _re.findall(r"\[(ev_\d+)\]", m.group(1))

    ev_ids_pass1 = _extract_ev_ids(shown_pass1)
    ev_ids_pass2 = _extract_ev_ids(inc_prompts[1])
    assert ev_ids_pass1 and ev_ids_pass2
    assert ev_ids_pass2[0] not in set(ev_ids_pass1)
    assert set(ev_ids_pass2) - set(ev_ids_pass1)


def test_oversized_first_category_does_not_empty_slice_or_starve_later_categories(tmp_path):
    store = _make_store(tmp_path)
    seed = {
        "version": 1,
        "identity": [
            {
                "id": f"id_{i}",
                "text": f"长期背景特征条目编号{i}：平时独立开发图形渲染工具并记录详细架构笔记与设计思考",
                "confidence": 0.9,
                "evidence_ids": ["ev_1"],
                "updated_at": _T0 + i,
            }
            for i in range(10)
        ],
        "interests": [],
        "communication_style": [
            {
                "id": "sty_1",
                "text": "聊技术问题时先列结论再展开",
                "confidence": 0.9,
                "evidence_ids": ["ev_2"],
                "updated_at": _T0,
            },
        ],
        "active_concerns": [
            {
                "id": "con_1",
                "text": "准备下周版本上线",
                "ttl_days": 21,
                "created_at": _T0,
                "expires_at": _T0 + 21 * _DAY,
                "evidence_ids": ["ev_3"],
                "updated_at": _T0,
            },
        ],
        "activity_rhythm": {
            "weekday_hours": [0] * 24,
            "weekend_hours": [0] * 24,
            "total_samples": 0,
            "last_recorded_at": None,
        },
        "meta": {"last_incremental_at": _T0, "last_weekly_at": _T0, "last_evidence_fingerprint": "fp", "last_evidence_count": 4},
    }
    with open(store.profile_path, "w", encoding="utf-8") as f:
        json.dump(seed, f, ensure_ascii=False)

    dialog = store.render_for_dialog("zh", character_name="小天", now=_T0 + 60)
    assert dialog != ""
    assert count_tokens(dialog) <= USER_PROFILE_DIALOG_RENDER_MAX_TOKENS
    # Must include at least one identity item, communication style, AND active concern.
    assert "长期背景特征条目编号" in dialog
    assert "先列结论再展开" in dialog
    assert "准备下周版本上线" in dialog


def test_rendered_synthesis_prompts_have_valid_single_brace_json_examples():
    import re as _re
    from config.prompts.prompts_user_profile import (
        USER_PROFILE_LOCALES,
        get_user_profile_incremental_prompt,
        get_user_profile_weekly_calibration_prompt,
    )
    from memory.user_profile import _fill_template

    for loc in USER_PROFILE_LOCALES:
        for getter in (
            get_user_profile_incremental_prompt,
            get_user_profile_weekly_calibration_prompt,
        ):
            rendered = _fill_template(
                getter(loc),
                {
                    "CURRENT_PROFILE": "(empty)",
                    "NEW_EVIDENCE": "[ev_1] (persona:master) sample",
                    "TODAY": "2026-11-01",
                },
            )
            assert "{{" not in rendered, f"double open brace leaked in {loc}"
            assert "}}" not in rendered, f"double close brace leaked in {loc}"
            # The last line is the JSON example array; verify it parses cleanly.
            last_line = rendered.strip().splitlines()[-1].strip()
            parsed = json.loads(last_line)
            assert isinstance(parsed, list) and len(parsed) >= 1
            assert not _re.search(r"\{(CURRENT_PROFILE|NEW_EVIDENCE|TODAY)\}", rendered)


def test_failed_incremental_and_weekly_calls_enter_cooldown_without_retry_storm(
    tmp_path, monkeypatch,
):
    _write_char_json(tmp_path, "小天", "persona.json", {
        "master": {
            "facts": [
                {"id": f"m{i}", "text": f"用户稳定事实条目{i}"}
                for i in range(5)
            ],
        },
    })
    store = _make_store(tmp_path)
    inc_calls: list[str] = []

    class _BadLLM:
        async def ainvoke(self, prompt):
            inc_calls.append(prompt)
            return SimpleNamespace(content="not valid json at all")

        async def aclose(self):
            return None

    async def fake_create(*args, **kwargs):
        return _BadLLM()

    monkeypatch.setattr("utils.llm_client.create_chat_llm_async", fake_create)

    res1 = asyncio.run(store.amaintain_incremental(now=_T0))
    assert res1["failed"] is True
    assert len(inc_calls) == 1

    # Next idle tick 40s later MUST hit cooldown (0 extra paid LLM calls).
    res2 = asyncio.run(store.amaintain_incremental(now=_T0 + 40))
    assert res2["skipped"] == "cooldown"
    assert len(inc_calls) == 1

    # Seed a non-empty profile with expired weekly clock, then fail weekly calibration.
    profile = store.load_profile(now=_T0 + 40)
    profile["identity"].append({
        "id": "id_1",
        "text": "喜欢写代码",
        "confidence": 0.8,
        "evidence_ids": ["ev_1"],
        "updated_at": _T0,
    })
    profile["meta"]["last_weekly_at"] = None
    with open(store.profile_path, "w", encoding="utf-8") as f:
        json.dump(profile, f, ensure_ascii=False)

    weekly_calls: list[str] = []

    async def failing_thinking(api_config, prompt, **kwargs):
        weekly_calls.append(prompt)
        raise RuntimeError("upstream 500")

    monkeypatch.setattr("memory.thinking_llm.ainvoke_thinking", failing_thinking)

    w1 = asyncio.run(store.amaintain_weekly(now=_T0 + 80))
    assert w1["failed"] is True
    assert len(weekly_calls) == 1

    # 40 seconds later -> hits cooldown instead of hammering thinking model.
    w2 = asyncio.run(store.amaintain_weekly(now=_T0 + 120))
    assert w2["skipped"] == "cooldown"
    assert len(weekly_calls) == 1

    # After 24h backoff, weekly calibration is allowed to retry.
    w3 = asyncio.run(
        store.amaintain_weekly(
            now=_T0 + 80 + USER_PROFILE_INCREMENTAL_INTERVAL_HOURS * _HOUR + 60,
        )
    )
    assert w3["failed"] is True
    assert len(weekly_calls) == 2


def test_idle_loop_throttles_repeated_user_profile_disk_scans(monkeypatch):
    from app.memory_server import evidence_loops, gates, runtime
    from config import USER_PROFILE_IDLE_CHECK_INTERVAL_SECONDS
    from tests.fake_clock import patch_module_clock

    inc_mock = AsyncMock(return_value={"skipped": "cold_start"})
    week_mock = AsyncMock(return_value={"skipped": "empty_profile"})
    fake_store = SimpleNamespace(
        amaintain_incremental=inc_mock,
        amaintain_weekly=week_mock,
    )
    monkeypatch.setattr(runtime, "user_profile_store", fake_store)
    monkeypatch.setattr(gates, "_is_idle", lambda: True)
    monkeypatch.setattr(gates, "_ais_powerful_memory_enabled", AsyncMock(return_value=True))
    monkeypatch.setattr(evidence_loops, "_last_user_profile_idle_check_mono", None)

    clock = [1000.0]
    patch_module_clock(monkeypatch, evidence_loops, monotonic=lambda: clock[0])

    asyncio.run(evidence_loops._maintain_shared_user_profile())
    assert inc_mock.await_count == 1
    assert week_mock.await_count == 1

    # 40s later -> throttled, zero disk scans.
    clock[0] += 40.0
    asyncio.run(evidence_loops._maintain_shared_user_profile())
    assert inc_mock.await_count == 1
    assert week_mock.await_count == 1

    # Past USER_PROFILE_IDLE_CHECK_INTERVAL_SECONDS -> allowed again.
    clock[0] += USER_PROFILE_IDLE_CHECK_INTERVAL_SECONDS + 1.0
    asyncio.run(evidence_loops._maintain_shared_user_profile())
    assert inc_mock.await_count == 2
    assert week_mock.await_count == 2

    # Disabling powerful memory blocks incremental and weekly even after interval elapses.
    clock[0] += USER_PROFILE_IDLE_CHECK_INTERVAL_SECONDS + 1.0
    monkeypatch.setattr(gates, "_ais_powerful_memory_enabled", AsyncMock(return_value=False))
    asyncio.run(evidence_loops._maintain_shared_user_profile())
    assert inc_mock.await_count == 2
    assert week_mock.await_count == 2

    # Disabling powerful memory after incremental finishes skips weekly calibration.
    toggle_states = [True, False]
    monkeypatch.setattr(
        gates,
        "_ais_powerful_memory_enabled",
        AsyncMock(side_effect=lambda: toggle_states.pop(0)),
    )
    asyncio.run(evidence_loops._maintain_shared_user_profile())
    assert inc_mock.await_count == 3
    assert week_mock.await_count == 2


def test_refine_replaces_stale_provenance_so_opt_out_of_refining_character_invalidates_claim(
    tmp_path, monkeypatch,
):
    chars = {
        "主人": {"档案名": "阿明"},
        "猫娘": {"小天": {}, "小雪": {}, "小春": {}},
    }
    _write_char_json(tmp_path, "小天", "persona.json", {
        "master": {
            "facts": [
                {"id": "a1", "text": "目前住在东京"},
                {"id": "a2", "text": "平时喜欢写图形工具"},
                {"id": "a3", "text": "周末去旧书店"},
                {"id": "a4", "text": "习惯早起散步"},
            ],
        },
    })
    store = _make_store(tmp_path, characters=chars)
    ev1, _ = store.collect_private_user_evidence()
    ev1_tokyo = next(it["id"] for it in ev1 if it["text"] == "目前住在东京")

    class _Pass1LLM:
        async def ainvoke(self, prompt):
            return SimpleNamespace(content=json.dumps([
                {"section": "identity", "op": "add", "text": "住在东京", "evidence_ids": [ev1_tokyo]},
            ], ensure_ascii=False))

        async def aclose(self):
            return None

    async def fake_pass1(*args, **kwargs):
        return _Pass1LLM()

    monkeypatch.setattr("utils.llm_client.create_chat_llm_async", fake_pass1)
    assert asyncio.run(store.amaintain_incremental(now=_T0))["saved"] is True
    id_entry_id = store.load_profile(now=_T0 + 10)["identity"][0]["id"]

    # Character B (小雪) brings newer evidence refining location to Osaka.
    _write_char_json(tmp_path, "小雪", "persona.json", {
        "master": {"facts": [{"id": "b1", "text": "最近刚搬到大阪生活"}]},
    })
    ev2, _ = store.collect_private_user_evidence()
    ev2_osaka = next(it["id"] for it in ev2 if it["text"] == "最近刚搬到大阪生活")

    class _Pass2LLM:
        async def ainvoke(self, prompt):
            return SimpleNamespace(content=json.dumps([
                {
                    "section": "identity",
                    "op": "refine",
                    "target_id": id_entry_id,
                    "text": "已搬到大阪",
                    "evidence_ids": [ev2_osaka],
                },
            ], ensure_ascii=False))

        async def aclose(self):
            return None

    async def fake_pass2(*args, **kwargs):
        return _Pass2LLM()

    monkeypatch.setattr("utils.llm_client.create_chat_llm_async", fake_pass2)
    t2 = _T0 + USER_PROFILE_INCREMENTAL_INTERVAL_HOURS * _HOUR + 60
    assert asyncio.run(store.amaintain_incremental(now=t2))["saved"] is True
    assert "已搬到大阪" in store.render_for_dialog("zh", character_name="小春", now=t2 + 10)

    # Now opt out 小雪 -> A's stale Tokyo source MUST NOT keep "已搬到大阪" alive for 小春!
    chars["猫娘"]["小雪"]["_reserved"] = {"share_user_profile": False}
    assert "已搬到大阪" not in store.render_for_dialog("zh", character_name="小春", now=t2 + 20)


def test_serialize_profile_for_prompt_round_robins_all_four_sections_within_budget(monkeypatch):
    from memory import user_profile as up_mod

    monkeypatch.setattr(up_mod, "USER_PROFILE_SYNTHESIS_CURRENT_MAX_TOKENS", 180)
    full_profile = {
        "identity": [
            {"id": f"id_{i}", "text": f"较长背景特征描述条目{i}用于占满线性预算空间测试截断行为", "confidence": 0.8}
            for i in range(10)
        ],
        "interests": [
            {"id": f"int_{i}", "topic": f"热门兴趣方向编号{i}", "polarity": "positive", "heat": 0.9, "why": "经常讨论设计和体验细节"}
            for i in range(12)
        ],
        "communication_style": [
            {"id": "sty_keep", "text": "技术话题先给结论", "confidence": 0.9},
        ],
        "active_concerns": [
            {"id": "con_keep", "text": "下周发布新版本", "ttl_days": 14},
        ],
    }
    serialized = UserProfileStore._serialize_profile_for_prompt(full_profile)
    assert count_tokens(serialized) <= 180
    assert "[identity|id_0]" in serialized
    assert "[interests|int_0]" in serialized
    assert "[communication_style|sty_keep]" in serialized
    assert "[active_concerns|con_keep]" in serialized


def test_synthesis_evidence_preserves_event_and_created_timestamps(tmp_path):
    _write_char_json(tmp_path, "小天", "persona.json", {
        "master": {
            "facts": [
                {
                    "id": "p1",
                    "text": "住在东京",
                    "created_at": "2026-01-15T10:00:00",
                },
                {
                    "id": "p2",
                    "text": "参加期末考试",
                    "created_at": "2026-03-01T08:00:00",
                    "event_start_at": "2026-03-15T09:00:00",
                    "event_end_at": "2026-03-16T18:00:00",
                },
            ],
        },
    })
    _write_char_json(tmp_path, "小天", "facts.json", [
        {
            "id": "f1",
            "entity": "master",
            "source": "user_observation",
            "text": "去大阪出差",
            "created_at": "2026-10-20T09:00:00",
            "event_when_raw": {"offset": 5, "unit": "day"},
            "event_start_at": "2026-10-25T00:00:00",
        },
    ])
    store = _make_store(tmp_path)
    evidence, _ = store.collect_private_user_evidence()
    block, _, _ = store._serialize_evidence_for_prompt(evidence)

    assert "recorded=2026-01-15" in block
    assert "event=2026-03-15..2026-03-16" in block
    assert "recorded=2026-03-01" in block
    assert "event=2026-10-25" in block
    assert "recorded=2026-10-20" in block


def test_weekly_refine_replaces_provenance_so_opt_out_of_refining_character_hides_claim(
    tmp_path, monkeypatch,
):
    chars = {
        "主人": {"档案名": "阿明"},
        "猫娘": {"小天": {}, "小雪": {}, "小春": {}},
    }
    _write_char_json(tmp_path, "小天", "persona.json", {
        "master": {
            "facts": [
                {"id": "a1", "text": "目前住在东京", "created_at": "2026-01-10T10:00:00"},
                {"id": "a2", "text": "平时喜欢写图形工具", "created_at": "2026-01-11T10:00:00"},
                {"id": "a3", "text": "周末去旧书店", "created_at": "2026-01-12T10:00:00"},
                {"id": "a4", "text": "习惯早起散步", "created_at": "2026-01-13T10:00:00"},
            ],
        },
    })
    store = _make_store(tmp_path, characters=chars)
    ev1, _ = store.collect_private_user_evidence()
    ev1_tokyo = next(it["id"] for it in ev1 if it["text"] == "目前住在东京")

    class _Pass1LLM:
        async def ainvoke(self, prompt):
            return SimpleNamespace(content=json.dumps([
                {"section": "identity", "op": "add", "text": "住在东京", "evidence_ids": [ev1_tokyo]},
            ], ensure_ascii=False))

        async def aclose(self):
            return None

    async def fake_pass1(*args, **kwargs):
        return _Pass1LLM()

    monkeypatch.setattr("utils.llm_client.create_chat_llm_async", fake_pass1)
    assert asyncio.run(store.amaintain_incremental(now=_T0))["saved"] is True
    id_entry_id = store.load_profile(now=_T0 + 10)["identity"][0]["id"]
    processed_before = list(store.load_profile(now=_T0 + 10)["meta"]["processed_source_keys"])

    # Character B (小雪) brings newer evidence; weekly calibration refines row to Osaka.
    _write_char_json(tmp_path, "小雪", "persona.json", {
        "master": {
            "facts": [{"id": "b1", "text": "最近刚搬到大阪生活", "created_at": "2026-10-20T10:00:00"}],
        },
    })
    ev2, _ = store.collect_private_user_evidence()
    ev2_osaka = next(it["id"] for it in ev2 if it["text"] == "最近刚搬到大阪生活")

    async def fake_weekly(api_config, prompt, **kwargs):
        ops = [
            {
                "section": "identity",
                "op": "refine",
                "target_id": id_entry_id,
                "text": "已搬到大阪",
                "evidence_ids": [ev2_osaka],
            },
        ]
        return SimpleNamespace(content=json.dumps(ops, ensure_ascii=False)), 2048

    monkeypatch.setattr("memory.thinking_llm.ainvoke_thinking", fake_weekly)
    t_week = _T0 + USER_PROFILE_WEEKLY_INTERVAL_DAYS * _DAY + 60
    res_week = asyncio.run(store.amaintain_weekly(now=t_week))
    assert res_week["saved"] is True
    assert res_week["refined"] == 1
    # Weekly calibration must not advance incremental processed_source_keys.
    assert store.load_profile(now=t_week + 10)["meta"]["processed_source_keys"] == processed_before
    assert "已搬到大阪" in store.render_for_dialog("zh", character_name="小春", now=t_week + 10)

    # Opting out 小雪 MUST immediately hide the Osaka claim from 小春 even while 小天 stays active!
    chars["猫娘"]["小雪"]["_reserved"] = {"share_user_profile": False}
    assert "已搬到大阪" not in store.render_for_dialog("zh", character_name="小春", now=t_week + 20)


def test_unreadable_characters_fails_closed_without_purging_or_leaking_rhythm(tmp_path, monkeypatch):
    chars = {
        "主人": {"档案名": "阿明"},
        "猫娘": {
            "小天": {},
            "小雪": {},
        },
    }
    _write_char_json(tmp_path, "小天", "persona.json", {
        "master": {
            "facts": [
                {"id": "a1", "text": "喜欢独立游戏开发"},
                {"id": "a2", "text": "平时爱喝手冲咖啡"},
                {"id": "a3", "text": "周末去旧书店"},
                {"id": "a4", "text": "正在写图形渲染器"},
            ],
        },
    })
    broken = [False]

    def _load_chars():
        if broken[0]:
            raise OSError("temporary characters.json read failure")
        return chars

    cm = SimpleNamespace(
        memory_dir=str(tmp_path),
        load_root_state=lambda: {},
        load_characters=_load_chars,
        aload_characters=AsyncMock(side_effect=_load_chars),
        aget_model_api_config=AsyncMock(
            return_value={"model": "m", "base_url": "http://127.0.0.1:1", "api_key": "k"},
        ),
    )
    store = UserProfileStore(config_manager=cm)
    ev, _ = store.collect_private_user_evidence()
    ev_game = next(it["id"] for it in ev if it["text"] == "喜欢独立游戏开发")

    class _LLM:
        async def ainvoke(self, prompt):
            return SimpleNamespace(content=json.dumps([
                {"section": "identity", "op": "add", "text": "独立游戏开发者", "evidence_ids": [ev_game]},
            ], ensure_ascii=False))

        async def aclose(self):
            return None

    async def fake_create(*args, **kwargs):
        return _LLM()

    monkeypatch.setattr("utils.llm_client.create_chat_llm_async", fake_create)
    assert asyncio.run(store.amaintain_incremental(now=_T0))["saved"] is True

    # Record enough evening rhythm samples under 小天, then opt 小天 out later.
    t_eve = datetime(2026, 11, 4, 21, 0, 0).timestamp()
    for i in range(USER_PROFILE_RHYTHM_MIN_SAMPLES):
        assert store.record_user_activity("小天", at=t_eve + i * 60) is True
    chars["猫娘"]["小天"]["_reserved"] = {"share_user_profile": False}

    # Simulate transient load_characters() failure while 小天's buckets still exist on disk.
    broken[0] = True
    assert is_character_profile_shared(None, "小天") is False
    # 1. Fail-closed on activity recording and all render slices.
    assert store.record_user_activity("小天", at=t_eve + 3600) is False
    assert store.render_for_dialog("zh", character_name="小雪", now=_T0 + 60) == ""
    assert store.render_for_proactive_phase1("zh", character_name="小雪", now=_T0 + 60) == ""
    assert store.render_for_proactive_phase2("zh", character_name="小雪", now=_T0 + 60) == ""
    assert asyncio.run(store.arender_proactive_slices("zh", character_name="小雪", now=_T0 + 60))["enabled"] is False

    # 2. Maintenance skips without purging entries, processed_source_keys, or fingerprint!
    res_inc = asyncio.run(store.amaintain_incremental(now=_T0 + 120))
    assert res_inc == {"skipped": "characters_unreadable", "purged": 0}
    res_wk = asyncio.run(store.amaintain_weekly(now=_T0 + 120))
    assert res_wk == {"skipped": "characters_unreadable", "purged": 0}
    persisted = store.load_profile(now=_T0 + 120)
    assert len(persisted["identity"]) == 1
    assert len(persisted["meta"]["processed_source_keys"]) == 4
    assert persisted["meta"]["last_evidence_fingerprint"]

    # 3. Once characters.json recovers, opted-out 小天 IS cleanly purged and re-opt-in rebuilds!
    broken[0] = False
    res_after = asyncio.run(store.amaintain_incremental(now=_T0 + 180))
    assert res_after["purged"] >= 2
    after_purge = store.load_profile(now=_T0 + 180)
    assert after_purge["identity"] == []
    assert after_purge["meta"]["last_evidence_fingerprint"] == ""


def test_interest_polarity_change_without_why_clears_stale_reason(tmp_path):
    profile = {
        "identity": [],
        "interests": [
            {
                "id": "int_coffee",
                "topic": "咖啡",
                "polarity": "positive",
                "heat": 0.8,
                "why": "来自角色A的旧理由：享受咖啡因",
                "evidence_ids": ["ev_a"],
                "source_keys": ["小天|persona:master|aaa"],
                "updated_at": _T0,
            },
        ],
        "communication_style": [],
        "active_concerns": [],
    }
    ev_map = {"ev_b": ["小雪|persona:master|bbb"]}

    # 1. A bare confirmation keeps the original reason and its complete supporting source.
    same_profile = json.loads(json.dumps(profile))
    UserProfileStore._apply_ops_to_profile(
        same_profile,
        [{"section": "interests", "op": "add", "topic": "咖啡", "polarity": "positive", "heat": 0.7, "evidence_ids": ["ev_b"]}],
        allowed_ops=frozenset({"add"}),
        evidence_id_to_source_keys=ev_map,
        now=_T0 + 10,
    )
    assert same_profile["interests"][0]["why"] == "来自角色A的旧理由：享受咖啡因"
    assert same_profile["interests"][0]["source_keys"] == ["小天|persona:master|aaa"]

    # 2. Polarity flip without new why MUST clear stale why and replace source_keys with B's!
    flip_profile = json.loads(json.dumps(profile))
    UserProfileStore._apply_ops_to_profile(
        flip_profile,
        [{"section": "interests", "op": "add", "topic": "咖啡", "polarity": "negative", "heat": 0.85, "evidence_ids": ["ev_b"]}],
        allowed_ops=frozenset({"add"}),
        evidence_id_to_source_keys=ev_map,
        now=_T0 + 20,
    )
    assert flip_profile["interests"][0]["polarity"] == "negative"
    assert flip_profile["interests"][0]["why"] == ""
    assert flip_profile["interests"][0]["source_keys"] == ["小雪|persona:master|bbb"]


def test_evidence_collection_stages_per_character_and_rolls_back_on_mid_read_recovery_or_commit(
    tmp_path, monkeypatch,
):
    import builtins
    from memory.long_term_sync import JOURNAL, advance_view_generation

    chars = {"主人": {"档案名": "阿明"}, "猫娘": {"小天": {}, "小雪": {}}}
    _write_char_json(tmp_path, "小天", "persona.json", {
        "master": {"facts": [{"id": "p1", "text": "小天待回滚的persona条目"}]},
    })
    _write_char_json(tmp_path, "小天", "facts.json", [
        {"id": "f1", "entity": "master", "source": "user_observation", "text": "小天待回滚的fact条目"},
    ])
    _write_char_json(tmp_path, "小雪", "persona.json", {
        "master": {"facts": [{"id": "p2", "text": "小雪健康一致条目"}]},
    })
    store = _make_store(tmp_path, characters=chars)

    real_open = builtins.open
    t_dir = os.path.join(str(tmp_path), "小天")
    t_persona = os.path.normcase(os.path.abspath(os.path.join(t_dir, "persona.json")))

    # Case 1: Recovery journal appears AFTER persona.json is read and BEFORE facts.json is read.
    injected_journal = [False]

    def open_inject_journal(file, *args, **kwargs):
        fh = real_open(file, *args, **kwargs)
        if not injected_journal[0] and os.path.normcase(os.path.abspath(str(file))) == t_persona:
            injected_journal[0] = True
            with real_open(os.path.join(t_dir, JOURNAL), "w", encoding="utf-8") as jf:
                json.dump({"phase": "applying"}, jf)
        return fh

    monkeypatch.setattr(builtins, "open", open_inject_journal)
    ev1, _, skeys1, rec1 = store._collect_private_evidence_with_state()
    monkeypatch.setattr(builtins, "open", real_open)
    assert "小天" in rec1
    assert [it["text"] for it in ev1] == ["小雪健康一致条目"]
    assert all(not sk.startswith("小天|") for sk in skeys1)

    os.remove(os.path.join(t_dir, JOURNAL))

    # Case 2: Snapshot commit advances generation AFTER persona.json is read and BEFORE facts.json finishes.
    advance_view_generation(t_dir)
    injected_gen = [False]

    def open_advance_gen(file, *args, **kwargs):
        fh = real_open(file, *args, **kwargs)
        if not injected_gen[0] and os.path.normcase(os.path.abspath(str(file))) == t_persona:
            injected_gen[0] = True
            advance_view_generation(t_dir)
        return fh

    monkeypatch.setattr(builtins, "open", open_advance_gen)
    ev2, _, skeys2, rec2 = store._collect_private_evidence_with_state()
    monkeypatch.setattr(builtins, "open", real_open)
    assert "小天" in rec2
    assert [it["text"] for it in ev2] == ["小雪健康一致条目"]
    assert all(not sk.startswith("小天|") for sk in skeys2)


def test_duplicate_timing_uses_structured_date_and_weekly_prioritizes_recent_evidence(
    tmp_path, monkeypatch,
):
    from memory import user_profile as up_mod

    chars = {"主人": {"档案名": "阿明"}, "猫娘": {"小天": {}, "小雪": {}}}
    # Same text appears in Jan (recorded only) and Oct (event + recorded):
    # string order would wrongly pick "recorded=2026-01-15" > "event=2026-10-25...".
    _write_char_json(tmp_path, "小天", "persona.json", {
        "master": {
            "facts": [
                {"id": "old_dup", "text": "准备去大阪出差", "created_at": "2026-01-15T10:00:00"},
                {
                    "id": "old_pad_1",
                    "text": "AAAAAA一月记录的较长旧事项用于占满每周预算前端位置一",
                    "created_at": "2026-01-10T10:00:00",
                },
                {
                    "id": "old_pad_2",
                    "text": "AAAAAB一月记录的较长旧事项用于占满每周预算前端位置二",
                    "created_at": "2026-01-11T10:00:00",
                },
            ],
        },
    })
    _write_char_json(tmp_path, "小雪", "facts.json", [
        {
            "id": "new_dup",
            "entity": "master",
            "source": "user_observation",
            "text": "准备去大阪出差",
            "created_at": "2026-10-20T09:00:00",
            "event_when_raw": {"offset": 5, "unit": "day"},
            "event_start_at": "2026-10-25T00:00:00",
        },
        {
            "id": "newest_done",
            "entity": "master",
            "source": "user_observation",
            "text": "ZZZZZZ十一月刚确认产品发布已经圆满结束",
            "created_at": "2026-11-28T12:00:00",
        },
    ])

    store = _make_store(tmp_path, characters=chars)
    evidence, _ = store.collect_private_user_evidence()
    dup_item = next(it for it in evidence if it["text"] == "准备去大阪出差")
    assert "event=2026-10-25" in dup_item["timing"]
    assert "recorded=2026-10-20" in dup_item["timing"]

    # Weekly prefer_recent puts newest Nov record inside tight budget ahead of alphabetically earlier Jan rows.
    monkeypatch.setattr(up_mod, "USER_PROFILE_SYNTHESIS_EVIDENCE_MAX_TOKENS", 60)
    weekly_block, weekly_map, _ = store._serialize_evidence_for_prompt(evidence, prefer_recent=True)
    assert "十一月刚确认产品发布已经圆满结束" in weekly_block
    assert weekly_map


def test_large_corpus_over_5000_keys_persists_all_processed_keys_without_looping(
    tmp_path, monkeypatch,
):
    _write_char_json(tmp_path, "小天", "persona.json", {
        "master": {
            "facts": [{"id": f"m{i}", "text": f"用户事实_{i:04d}"} for i in range(5005)],
        },
    })
    store = _make_store(tmp_path)
    evidence, fp, active_skeys, _ = store._collect_private_evidence_with_state()
    assert len(active_skeys) == 5005

    # Pretend first 5000 keys were already processed in earlier passes; last 5 remain.
    sorted_keys = sorted(active_skeys)
    seed = {
        "version": 1,
        "identity": [],
        "interests": [],
        "communication_style": [],
        "active_concerns": [],
        "activity_rhythm": {"weekday_hours": [0] * 24, "weekend_hours": [0] * 24, "total_samples": 0, "last_recorded_at": None},
        "meta": {
            "last_incremental_at": _T0 - 48 * _HOUR,
            "last_weekly_at": _T0 - 48 * _HOUR,
            "last_evidence_fingerprint": "",
            "last_evidence_count": 5005,
            "processed_source_keys": sorted_keys[:5000],
        },
    }
    with open(store.profile_path, "w", encoding="utf-8") as f:
        json.dump(seed, f, ensure_ascii=False)

    calls = 0

    class _NoopLLM:
        async def ainvoke(self, prompt):
            nonlocal calls
            calls += 1
            return SimpleNamespace(content="[]")

        async def aclose(self):
            return None

    async def fake_create(*args, **kwargs):
        return _NoopLLM()

    monkeypatch.setattr("utils.llm_client.create_chat_llm_async", fake_create)
    res1 = asyncio.run(store.amaintain_incremental(now=_T0))
    assert res1["saved"] is True
    assert calls == 1

    saved_prof = store.load_profile(now=_T0 + 10)
    assert len(saved_prof["meta"]["processed_source_keys"]) == 5005
    assert saved_prof["meta"]["last_evidence_fingerprint"] == fp

    # Next day with unchanged corpus MUST skip cleanly (0 LLM calls, no infinite loop).
    res2 = asyncio.run(store.amaintain_incremental(now=_T0 + 25 * _HOUR))
    assert res2["skipped"] == "unchanged"
    assert calls == 1


def test_outbox_replay_deduplicates_activity_rhythm_by_op_id_not_timestamp(tmp_path, monkeypatch):
    from app.memory_server import outbox_infra, post_turn, runtime

    store = _make_store(tmp_path)
    monkeypatch.setattr(runtime, "user_profile_store", store)
    t_chat = datetime(2026, 11, 5, 22, 15, 0)

    # Same durable op_id replayed after crash -> counted strictly once.
    assert store.record_user_activity("小天", at=t_chat, op_id="op_replay_1") is True
    assert store.record_user_activity("小天", at=t_chat, op_id="op_replay_1") is False
    # Distinct op_id at the exact same timestamp -> counted normally.
    assert store.record_user_activity("小天", at=t_chat, op_id="op_replay_2") is True
    prof = store.load_profile(now=t_chat.timestamp() + 10)
    assert prof["activity_rhythm"]["total_samples"] == 2
    assert prof["activity_rhythm"]["weekday_hours"][22] == 2

    # End-to-end via outbox_infra._run_outbox_op context var propagation.
    seen_op_ids: list[str | None] = []

    async def _stub_handler(name: str, payload: dict) -> None:
        seen_op_ids.append(outbox_infra.get_current_outbox_op_id())
        await post_turn._record_user_profile_activity(
            name,
            conversation_at=t_chat,
            op_id=outbox_infra.get_current_outbox_op_id(),
        )

    monkeypatch.setitem(outbox_infra._OUTBOX_HANDLERS, "test_rhythm_op", _stub_handler)
    monkeypatch.setattr(runtime, "outbox", SimpleNamespace(aappend_done=AsyncMock(), aappend_attempt=AsyncMock()))
    op = {"op_id": "op_durable_99", "type": "test_rhythm_op", "payload": {}}
    asyncio.run(outbox_infra._run_outbox_op("小天", op))
    asyncio.run(outbox_infra._run_outbox_op("小天", op))
    assert seen_op_ids == ["op_durable_99", "op_durable_99"]
    assert store.load_profile(now=t_chat.timestamp() + 20)["activity_rhythm"]["total_samples"] == 3


def test_clinical_label_filter_blocks_multilingual_diagnoses_and_corrupted_interests_degrades(
    tmp_path,
):
    store = _make_store(tmp_path)
    # Corrupted non-list interests + clinical diagnosis on disk MUST degrade cleanly on read.
    corrupted = {
        "version": 1,
        "identity": [
            {"id": "id_bad_en", "text": "The user has depression", "confidence": 0.9, "updated_at": _T0},
            {"id": "id_bad_ja", "text": "うつ病の傾向がある", "confidence": 0.9, "updated_at": _T0},
            {"id": "id_bad_ko", "text": "불안장애가 있음", "confidence": 0.9, "updated_at": _T0},
            {"id": "id_ok", "text": "Sometimes feels tired after late shifts", "confidence": 0.8, "updated_at": _T0},
        ],
        "interests": 1,
        "communication_style": [{"id": "sty_ok", "text": "prefers calm and direct chats", "confidence": 0.8, "updated_at": _T0}],
        "active_concerns": [],
        "activity_rhythm": {"weekday_hours": [0] * 24, "weekend_hours": [0] * 24, "total_samples": 0, "last_recorded_at": None},
        "meta": {},
    }
    with open(store.profile_path, "w", encoding="utf-8") as f:
        json.dump(corrupted, f, ensure_ascii=False)

    prof = store.load_profile(now=_T0 + 10)
    assert prof["interests"] == []
    assert [it["id"] for it in prof["identity"]] == ["id_ok"]
    assert [it["id"] for it in prof["communication_style"]] == ["sty_ok"]

    # Apply path also blocks standalone depression while keeping ordinary descriptions.
    counts = UserProfileStore._apply_ops_to_profile(
        prof,
        [
            {"section": "identity", "op": "add", "text": "The user has depression", "evidence_ids": ["ev_1"]},
            {"section": "identity", "op": "add", "text": "Enjoys quiet evening walks", "evidence_ids": ["ev_1"]},
        ],
        allowed_ops=frozenset({"add"}),
        evidence_id_to_source_keys={"ev_1": ["小天|persona:master|1"]},
        now=_T0 + 20,
    )
    assert counts["rejected"] == 1
    assert counts["added"] == 1


def test_transient_unreadable_persona_or_facts_defers_purge_instead_of_deleting_profile(
    tmp_path, monkeypatch,
):
    chars = {"主人": {"档案名": "阿明"}, "猫娘": {"小天": {}, "小雪": {}}}
    _write_char_json(tmp_path, "小天", "persona.json", {
        "master": {
            "facts": [
                {"id": "a1", "text": "喜欢手冲浅烘咖啡"},
                {"id": "a2", "text": "平时喜欢写图形工具"},
                {"id": "a3", "text": "周末常去城东旧书店"},
                {"id": "a4", "text": "习惯早起散步"},
            ],
        },
    })
    store = _make_store(tmp_path, characters=chars)
    ev, _ = store.collect_private_user_evidence()
    ev_coffee = next(it["id"] for it in ev if it["text"] == "喜欢手冲浅烘咖啡")

    class _LLM:
        async def ainvoke(self, prompt):
            return SimpleNamespace(content=json.dumps([
                {"section": "identity", "op": "add", "text": "爱喝手冲浅烘咖啡", "evidence_ids": [ev_coffee]},
            ], ensure_ascii=False))

        async def aclose(self):
            return None

    async def fake_create(*args, **kwargs):
        return _LLM()

    monkeypatch.setattr("utils.llm_client.create_chat_llm_async", fake_create)
    assert asyncio.run(store.amaintain_incremental(now=_T0))["saved"] is True
    assert "爱喝手冲浅烘咖啡" in store.render_for_dialog("zh", character_name="小雪", now=_T0 + 10)

    # Corrupt/unreadable existing persona.json (JSONDecodeError): MUST defer purge,
    # NOT treat read failure as confirmed retirement!
    persona_path = os.path.join(str(tmp_path), "小天", "persona.json")
    with open(persona_path, "w", encoding="utf-8") as f:
        f.write("{corrupted partial json")

    res_bad = asyncio.run(store.amaintain_incremental(now=_T0 + 60))
    assert res_bad["purged"] == 0
    persisted = store.load_profile(now=_T0 + 60)
    assert len(persisted["identity"]) == 1
    assert "爱喝手冲浅烘咖啡" in store.render_for_dialog("zh", character_name="小雪", now=_T0 + 60)

    # However, if 小天 explicitly opts out even while persona.json is unreadable,
    # opt-out STILL immediately hides and purges 小天's entries!
    chars["猫娘"]["小天"]["_reserved"] = {"share_user_profile": False}
    assert "爱喝手冲浅烘咖啡" not in store.render_for_dialog("zh", character_name="小雪", now=_T0 + 90)
    res_optout = asyncio.run(store.amaintain_incremental(now=_T0 + 90))
    assert res_optout["purged"] == 1
    assert store.load_profile(now=_T0 + 90)["identity"] == []


def test_weekly_toctou_opt_out_blocks_expire_and_partial_purge_prunes_processed_keys(
    tmp_path, monkeypatch,
):
    chars = {"主人": {"档案名": "阿明"}, "猫娘": {"小天": {}, "小雪": {}}}
    _write_char_json(tmp_path, "小天", "persona.json", {
        "master": {
            "facts": [
                {"id": "a1", "text": "下周准备提交毕业论文"},
                {"id": "a2", "text": "平时喜欢写 Rust 工具"},
                {"id": "a3", "text": "周末去旧书店"},
                {"id": "a4", "text": "喜欢喝手冲咖啡"},
            ],
        },
    })
    _write_char_json(tmp_path, "小雪", "persona.json", {
        "master": {
            "facts": [
                {"id": "b1", "text": "毕业论文其实已经提前交完了"},
                {"id": "b2", "text": "平时喜欢听爵士乐"},
            ],
        },
    })
    store = _make_store(tmp_path, characters=chars)
    ev, _ = store.collect_private_user_evidence()
    ev_thesis = next(it["id"] for it in ev if it["text"] == "下周准备提交毕业论文")
    ev_jazz = next(it["id"] for it in ev if it["text"] == "平时喜欢听爵士乐")

    class _IncLLM:
        async def ainvoke(self, prompt):
            return SimpleNamespace(content=json.dumps([
                {"section": "active_concerns", "op": "add", "text": "下周提交毕业论文", "ttl_days": 14, "evidence_ids": [ev_thesis]},
                {"section": "interests", "op": "add", "topic": "爵士乐", "polarity": "positive", "heat": 0.8, "why": "下班常听", "evidence_ids": [ev_jazz]},
            ], ensure_ascii=False))

        async def aclose(self):
            return None

    async def fake_create(*args, **kwargs):
        return _IncLLM()

    monkeypatch.setattr("utils.llm_client.create_chat_llm_async", fake_create)
    assert asyncio.run(store.amaintain_incremental(now=_T0))["saved"] is True
    con_id = store.load_profile(now=_T0 + 10)["active_concerns"][0]["id"]

    # Case 1: 小雪 opts out WHILE weekly LLM is in flight; model tries to expire 小天's concern
    # based on 小雪's evidence -> MUST abort commit, keep 小天's concern, and purge 小雪!
    async def fake_weekly_optout_midflight(api_config, prompt, **kwargs):
        chars["猫娘"]["小雪"]["_reserved"] = {"share_user_profile": False}
        return SimpleNamespace(content=json.dumps([
            {"section": "active_concerns", "op": "expire", "target_id": con_id},
        ], ensure_ascii=False)), 2048

    monkeypatch.setattr("memory.thinking_llm.ainvoke_thinking", fake_weekly_optout_midflight)
    t_week = _T0 + USER_PROFILE_WEEKLY_INTERVAL_DAYS * _DAY + 60
    res_toctou = asyncio.run(store.amaintain_weekly(now=t_week))
    assert res_toctou["skipped"] == "sources_changed"
    prof_after = store.load_profile(now=t_week + 10)
    # 小天's concern MUST survive; 小雪's interest and processed keys MUST be purged!
    assert len(prof_after["active_concerns"]) == 1
    assert prof_after["interests"] == []
    assert all(not sk.startswith("小雪|") for sk in prof_after["meta"]["processed_source_keys"])
    assert prof_after["meta"]["last_evidence_fingerprint"] == ""

    # Case 2: Re-opt in 小雪, then opt out 小天 BEFORE weekly runs (profile still non-empty via 小雪):
    # weekly returns [] -> partial purge MUST remove 小天's processed_source_keys so re-opt-in rebuilds!
    chars["猫娘"]["小雪"]["_reserved"] = {"share_user_profile": True}
    assert asyncio.run(store.amaintain_incremental(now=t_week + 120))["saved"] is True
    chars["猫娘"]["小天"]["_reserved"] = {"share_user_profile": False}

    async def fake_weekly_noop(api_config, prompt, **kwargs):
        return SimpleNamespace(content="[]"), 2048

    monkeypatch.setattr("memory.thinking_llm.ainvoke_thinking", fake_weekly_noop)
    res_partial = asyncio.run(store.amaintain_weekly(now=t_week + 240))
    assert res_partial["saved"] is True
    assert res_partial["purged"] >= 1
    prof_partial = store.load_profile(now=t_week + 250)
    assert all(not sk.startswith("小天|") for sk in prof_partial["meta"]["processed_source_keys"])
    assert prof_partial["meta"]["last_evidence_fingerprint"] == ""


def test_interest_refine_omitting_why_clears_old_source_reason_and_nonclinical_depression_allowed():
    profile = {
        "identity": [],
        "interests": [
            {
                "id": "int_coffee",
                "topic": "咖啡",
                "polarity": "positive",
                "heat": 0.8,
                "why": "来自角色A的理由：享受咖啡因",
                "evidence_ids": ["ev_a"],
                "source_keys": ["小天|persona:master|aaa"],
                "updated_at": _T0,
            },
        ],
        "communication_style": [],
        "active_concerns": [],
    }
    ev_map = {"ev_b": ["小雪|persona:master|bbb"]}
    counts = UserProfileStore._apply_ops_to_profile(
        profile,
        [
            # Refine citing B without why MUST clear A's stale why.
            {"section": "interests", "op": "refine", "target_id": "int_coffee", "heat": 0.9, "evidence_ids": ["ev_b"]},
            # Non-clinical historical interest MUST be allowed.
            {"section": "interests", "op": "add", "topic": "History of the Great Depression", "polarity": "positive", "heat": 0.8, "evidence_ids": ["ev_b"]},
            # Clinical user diagnosis MUST still be rejected.
            {"section": "identity", "op": "add", "text": "The user has depression", "evidence_ids": ["ev_b"]},
        ],
        allowed_ops=frozenset({"add", "refine"}),
        evidence_id_to_source_keys=ev_map,
        now=_T0 + 10,
    )
    assert counts["refined"] == 1
    assert counts["added"] == 1
    assert counts["rejected"] == 1
    coffee = next(it for it in profile["interests"] if it["id"] == "int_coffee")
    assert coffee["why"] == ""
    assert coffee["source_keys"] == ["小雪|persona:master|bbb"]
    assert any(it["topic"] == "History of the Great Depression" for it in profile["interests"])
    assert profile["identity"] == []


def test_idle_maintain_checks_is_idle_after_awaiting_powerful_memory_toggle(monkeypatch):
    from app.memory_server import evidence_loops, gates, runtime

    inc_mock = AsyncMock(return_value={"skipped": "cold_start"})
    week_mock = AsyncMock(return_value={"skipped": "empty_profile"})
    monkeypatch.setattr(runtime, "user_profile_store", SimpleNamespace(
        amaintain_incremental=inc_mock,
        amaintain_weekly=week_mock,
    ))
    monkeypatch.setattr(evidence_loops, "_last_user_profile_idle_check_mono", None)

    idle_flag = [True]
    monkeypatch.setattr(gates, "_is_idle", lambda: idle_flag[0])

    async def _powerful_then_user_speaks():
        # Simulate user message arriving while awaiting powerful-memory config check.
        idle_flag[0] = False
        return True

    monkeypatch.setattr(gates, "_ais_powerful_memory_enabled", _powerful_then_user_speaks)
    asyncio.run(evidence_loops._maintain_shared_user_profile())
    assert inc_mock.await_count == 0
    assert week_mock.await_count == 0


def test_real_config_manager_missing_or_corrupt_characters_json_does_not_fallback_and_purge(
    tmp_path, monkeypatch,
):
    from utils.config_manager import ConfigManager

    cfg_dir = tmp_path / "config"
    mem_dir = tmp_path / "memory"
    cfg_dir.mkdir()
    mem_dir.mkdir()

    cm = ConfigManager()
    monkeypatch.setattr(cm, "config_dir", cfg_dir)
    monkeypatch.setattr(cm, "memory_dir", mem_dir)
    store = UserProfileStore(config_manager=cm)

    # Custom character NOT in get_default_characters().
    custom_chars = {
        "主人": {"档案名": "阿明"},
        "猫娘": {"自定义角色": {}},
    }
    chars_file = cfg_dir / "characters.json"
    chars_file.write_text(json.dumps(custom_chars, ensure_ascii=False), encoding="utf-8")
    _write_char_json(mem_dir, "自定义角色", "persona.json", {
        "master": {
            "facts": [
                {"id": "c1", "text": "喜欢写渲染引擎"},
                {"id": "c2", "text": "爱喝手冲咖啡"},
                {"id": "c3", "text": "周末去旧书店"},
                {"id": "c4", "text": "习惯早起散步"},
            ],
        },
    })

    ev, _ = store.collect_private_user_evidence()
    ev_render = next(it["id"] for it in ev if it["text"] == "喜欢写渲染引擎")

    class _LLM:
        async def ainvoke(self, prompt):
            return SimpleNamespace(content=json.dumps([
                {"section": "identity", "op": "add", "text": "图形渲染开发者", "evidence_ids": [ev_render]},
            ], ensure_ascii=False))

        async def aclose(self):
            return None

    async def fake_create(*args, **kwargs):
        return _LLM()

    monkeypatch.setattr("utils.llm_client.create_chat_llm_async", fake_create)
    assert asyncio.run(store.amaintain_incremental(now=_T0))["saved"] is True
    assert len(store.load_profile(now=_T0 + 10)["identity"]) == 1

    # 1. Runtime characters.json temporarily missing: real ConfigManager.load_characters()
    # would return default characters, NOT raise, yet UserProfileStore MUST fail closed
    # as characters_unreadable and preserve 自定义角色's derived traits!
    chars_file.unlink()
    assert store._load_characters_readonly() is None
    res_missing = asyncio.run(store.amaintain_incremental(now=_T0 + 60))
    assert res_missing == {"skipped": "characters_unreadable", "purged": 0}
    assert len(store.load_profile(now=_T0 + 60)["identity"]) == 1

    # 2. Runtime characters.json corrupted: also fails closed without purging!
    chars_file.write_text("{broken json", encoding="utf-8")
    assert store._load_characters_readonly() is None
    res_corrupt = asyncio.run(store.amaintain_incremental(now=_T0 + 120))
    assert res_corrupt == {"skipped": "characters_unreadable", "purged": 0}
    assert len(store.load_profile(now=_T0 + 120)["identity"]) == 1

    # 3. Malformed non-mapping "猫娘" list MUST fail closed (never fail open as shared);
    # valid empty mapping {"猫娘": {}} MUST still pass so deleted characters can purge.
    chars_file.write_text(json.dumps({"猫娘": []}, ensure_ascii=False), encoding="utf-8")
    assert store._load_characters_readonly() is None
    assert is_character_profile_shared({"猫娘": []}, "自定义角色") is False
    assert asyncio.run(store.amaintain_incremental(now=_T0 + 180)) == {
        "skipped": "characters_unreadable",
        "purged": 0,
    }
    assert len(store.load_profile(now=_T0 + 180)["identity"]) == 1

    chars_file.write_text(json.dumps({"猫娘": {}}, ensure_ascii=False), encoding="utf-8")
    assert store._load_characters_readonly() == {"猫娘": {}}
    res_empty = asyncio.run(store.amaintain_incremental(now=_T0 + 240))
    assert res_empty["purged"] == 1
    assert store.load_profile(now=_T0 + 240)["identity"] == []


def test_utf8_decode_error_and_malformed_master_facts_mark_character_recovering(
    tmp_path, monkeypatch,
):
    store = _make_store(tmp_path)
    _write_char_json(tmp_path, "小天", "persona.json", {
        "master": {
            "facts": [
                {"id": "a1", "text": "在杭州工作"},
                {"id": "a2", "text": "喜欢骑行"},
                {"id": "a3", "text": "平时喝乌龙茶"},
            ],
        },
    })
    _write_char_json(tmp_path, "小雪", "persona.json", {
        "master": {
            "facts": [
                {"id": "b1", "text": "周末常去爬山"},
            ],
        },
    })
    ev, _ = store.collect_private_user_evidence()
    ev_a1 = next(it["id"] for it in ev if it["text"] == "在杭州工作")
    ev_b1 = next(it["id"] for it in ev if it["text"] == "周末常去爬山")

    class _LLM:
        async def ainvoke(self, prompt):
            return SimpleNamespace(content=json.dumps([
                {"section": "identity", "op": "add", "text": "杭州骑行者", "evidence_ids": [ev_a1]},
                {"section": "interests", "op": "add", "topic": "周末爬山", "polarity": "positive", "evidence_ids": [ev_b1]},
            ], ensure_ascii=False))

        async def aclose(self):
            return None

    async def fake_create(*args, **kwargs):
        return _LLM()

    monkeypatch.setattr("utils.llm_client.create_chat_llm_async", fake_create)
    assert asyncio.run(store.amaintain_incremental(now=_T0))["saved"] is True

    # 1. Invalid UTF-8 in 小雪's persona.json must mark 小雪 recovering without crashing 小天.
    (tmp_path / "小雪" / "persona.json").write_bytes(b"\xff\xfeinvalid-utf8")
    ev_u, _, _, rec_u = store._collect_private_evidence_with_state()
    assert "小雪" in rec_u
    assert any(it["text"] == "在杭州工作" for it in ev_u)
    assert asyncio.run(store.amaintain_incremental(now=_T0 + 60))["purged"] == 0
    assert len(store.load_profile(now=_T0 + 60)["interests"]) == 1

    # 2. Invalid UTF-8 in 小雪's facts.json also marks 小雪 recovering.
    _write_char_json(tmp_path, "小雪", "persona.json", {"master": {"facts": [{"id": "b1", "text": "周末常去爬山"}]}})
    (tmp_path / "小雪" / "facts.json").write_bytes(b"\x80\x81bad-utf8")
    _, _, _, rec_f = store._collect_private_evidence_with_state()
    assert "小雪" in rec_f

    # 3. Malformed master.facts (dict or explicit JSON null) marks 小雪 recovering without purging,
    # while missing optional sections remain valid empty evidence.
    (tmp_path / "小雪" / "facts.json").unlink()
    _write_char_json(tmp_path, "小雪", "persona.json", {"master": {"facts": {}}})
    _, _, _, rec_m = store._collect_private_evidence_with_state()
    assert "小雪" in rec_m
    assert asyncio.run(store.amaintain_incremental(now=_T0 + 120))["purged"] == 0
    assert len(store.load_profile(now=_T0 + 120)["interests"]) == 1

    _write_char_json(tmp_path, "小雪", "persona.json", {"master": {"facts": None}})
    _, _, _, rec_null_facts = store._collect_private_evidence_with_state()
    assert "小雪" in rec_null_facts
    assert asyncio.run(store.amaintain_incremental(now=_T0 + 150))["purged"] == 0
    assert len(store.load_profile(now=_T0 + 150)["interests"]) == 1

    _write_char_json(tmp_path, "小雪", "persona.json", {"master": None})
    _, _, _, rec_null_master = store._collect_private_evidence_with_state()
    assert "小雪" in rec_null_master

    _write_char_json(tmp_path, "小雪", "persona.json", {"master": {}})
    _, _, _, rec_missing_facts = store._collect_private_evidence_with_state()
    assert "小雪" not in rec_missing_facts


def test_pre_llm_gate_cancels_after_disk_scan_without_recording_failure_cooldown(
    tmp_path, monkeypatch,
):
    store = _make_store(tmp_path)
    _write_char_json(tmp_path, "小天", "persona.json", {
        "master": {
            "facts": [
                {"id": "p1", "text": "喜欢写 Python"},
                {"id": "p2", "text": "在准备架构评审"},
                {"id": "p3", "text": "晚上十点后活跃"},
                {"id": "p4", "text": "周末常去咖啡馆"},
            ],
        },
    })
    llm_calls = [0]

    async def fake_inc_model(prompt):
        llm_calls[0] += 1
        return []

    async def fake_wk_model(prompt):
        llm_calls[0] += 1
        return []

    monkeypatch.setattr(store, "_acall_incremental_model", fake_inc_model)
    monkeypatch.setattr(store, "_acall_weekly_model", fake_wk_model)

    async def _deny():
        return False

    res_inc = asyncio.run(store.amaintain_incremental(now=_T0, should_call_model=_deny))
    assert res_inc["skipped"] == "precondition_cancelled"
    assert llm_calls[0] == 0
    assert store.load_profile(now=_T0 + 10)["meta"]["last_incremental_attempt_at"] is None

    # Seed one item so weekly reaches pre-LLM gate and verifies cancellation does not set cooldown.
    ev, _ = store.collect_private_user_evidence()
    prof = store.load_profile(now=_T0 + 20)
    prof["identity"].append({
        "id": "id_seed",
        "text": "Python 开发者",
        "confidence": 0.8,
        "source_keys": [ev[0]["source_key"]],
        "updated_at": _T0 + 20,
    })
    with open(store.profile_path, "w", encoding="utf-8") as f:
        json.dump(prof, f, ensure_ascii=False)

    res_wk = asyncio.run(store.amaintain_weekly(now=_T0 + 10 * _DAY, should_call_model=_deny))
    assert res_wk["skipped"] == "precondition_cancelled"
    assert llm_calls[0] == 0
    assert store.load_profile(now=_T0 + 10 * _DAY + 10)["meta"]["last_weekly_attempt_at"] is None


def test_commit_blocks_stale_ops_on_current_profile_revocation_or_recovering_source(
    tmp_path, monkeypatch,
):
    chars = {"主人": {"档案名": "阿明"}, "猫娘": {"小天": {}, "小雪": {}}}
    store = _make_store(tmp_path, characters=chars)
    _write_char_json(tmp_path, "小天", "persona.json", {
        "master": {
            "facts": [
                {"id": "a1", "text": "在准备四月马拉松"},
                {"id": "a2", "text": "平时用 Rust"},
                {"id": "a3", "text": "喜欢早起"},
            ],
        },
    })
    _write_char_json(tmp_path, "小雪", "persona.json", {
        "master": {
            "facts": [
                {"id": "b1", "text": "最近膝盖不太舒服暂停跑步"},
            ],
        },
    })
    ev, _ = store.collect_private_user_evidence()
    ev_a1 = next(it["id"] for it in ev if it["text"] == "在准备四月马拉松")
    ev_b1 = next(it["id"] for it in ev if it["text"] == "最近膝盖不太舒服暂停跑步")

    # Initial incremental seeds A's concern and B's interest.
    async def seed_inc(prompt):
        return [
            {"section": "active_concerns", "op": "add", "text": "备战四月马拉松", "evidence_ids": [ev_a1]},
            {"section": "interests", "op": "add", "topic": "长跑", "polarity": "negative", "why": "膝盖暂停跑步", "evidence_ids": [ev_b1]},
        ]

    monkeypatch.setattr(store, "_acall_incremental_model", seed_inc)
    assert asyncio.run(store.amaintain_incremental(now=_T0))["saved"] is True
    concern_id = store.load_profile(now=_T0 + 10)["active_concerns"][0]["id"]

    # Scenario 1: B's entry appears in CURRENT_PROFILE, and B's persona.json becomes
    # unreadable (recovering) while weekly LLM is in flight. Model tries to expire A's
    # concern; commit MUST abort (unverified prompt source) while preserving B's entry!
    async def wk_recovering(prompt):
        (tmp_path / "小雪" / "persona.json").write_text("{corrupt", encoding="utf-8")
        return [{"section": "active_concerns", "op": "expire", "target_id": concern_id}]

    monkeypatch.setattr(store, "_acall_weekly_model", wk_recovering)
    res_rec = asyncio.run(store.amaintain_weekly(now=_T0 + 8 * _DAY))
    assert res_rec["skipped"] == "sources_changed"
    prof_rec = store.load_profile(now=_T0 + 8 * _DAY + 10)
    assert len(prof_rec["active_concerns"]) == 1
    assert len(prof_rec["interests"]) == 1

    # Restore 小雪's persona.json, then test Scenario 2: B's evidence is NOT in NEW_EVIDENCE
    # (only shown via CURRENT_PROFILE) and B opts out while weekly LLM is in flight ->
    # commit MUST abort A's expire AND purge B's interest!
    _write_char_json(tmp_path, "小雪", "persona.json", {
        "master": {"facts": [{"id": "b1", "text": "最近膝盖不太舒服暂停跑步"}]},
    })

    def _only_a_evidence(*args, **kwargs):
        return ("(none)", {}, set())

    monkeypatch.setattr(store, "_serialize_evidence_for_prompt", _only_a_evidence)

    async def wk_optout_profile_source(prompt):
        chars["猫娘"]["小雪"] = {"_reserved": {"share_user_profile": False}}
        return [{"section": "active_concerns", "op": "expire", "target_id": concern_id}]

    monkeypatch.setattr(store, "_acall_weekly_model", wk_optout_profile_source)
    res_opt = asyncio.run(store.amaintain_weekly(now=_T0 + 9 * _DAY))
    assert res_opt["skipped"] == "sources_changed"
    assert res_opt["purged"] >= 1
    prof_after = store.load_profile(now=_T0 + 9 * _DAY + 10)
    assert len(prof_after["active_concerns"]) == 1
    assert prof_after["interests"] == []


def test_partial_source_key_trim_persists_and_unblocks_incremental_progress(
    tmp_path, monkeypatch,
):
    chars = {"主人": {"档案名": "阿明"}, "猫娘": {"小天": {}, "小雪": {}}}
    store = _make_store(tmp_path, characters=chars)
    _write_char_json(tmp_path, "小天", "persona.json", {
        "master": {
            "facts": [
                {"id": "a1", "text": "喜欢手工咖啡"},
                {"id": "a2", "text": "在学习 Rust"},
                {"id": "a3", "text": "平时早起慢跑"},
                {"id": "a4", "text": "喜欢科幻小说"},
            ],
        },
    })
    _write_char_json(tmp_path, "小雪", "persona.json", {
        "master": {"facts": [{"id": "b1", "text": "喜欢手工咖啡"}]},
    })
    ev, _ = store.collect_private_user_evidence()
    coffee_item = next(it for it in ev if it["text"] == "喜欢手工咖啡")
    assert len(coffee_item["source_keys"]) == 2

    # Seed an entry backed by BOTH 小天 and 小雪, with only coffee processed so far.
    prof = store.load_profile(now=_T0)
    # Generate the entry as in production: one cited fact has two independent witnesses.
    counts = store._apply_ops_to_profile(
        prof, [{"section": "interests", "op": "add", "topic": "手工咖啡", "polarity": "positive",
                "heat": 0.8, "evidence_ids": [coffee_item["id"]]}],
        allowed_ops=frozenset({"add"}), now=_T0,
        evidence_id_to_source_keys={coffee_item["id"]: coffee_item["source_keys"]},
    )
    assert counts["added"] == 1
    with open(store.profile_path, "w", encoding="utf-8") as f:
        json.dump(prof, f, ensure_ascii=False)

    # 小雪 opts out -> entry survives (purged == 0) with 小天's key only!
    chars["猫娘"]["小雪"] = {"_reserved": {"share_user_profile": False}}
    inc_calls = [0]

    async def _inc_model(prompt):
        inc_calls[0] += 1
        return []

    monkeypatch.setattr(store, "_acall_incremental_model", _inc_model)
    res = asyncio.run(store.amaintain_incremental(now=_T0 + 25 * _HOUR))
    assert res["saved"] is True
    assert inc_calls[0] == 1
    saved = store.load_profile(now=_T0 + 25 * _HOUR + 10)
    assert len(saved["interests"]) == 1
    expected_a_key = next(sk for sk in coffee_item["source_keys"] if sk.startswith("小天|"))
    assert saved["interests"][0]["source_keys"] == [expected_a_key]


def test_pre_send_opt_out_and_real_idle_loop_gate_block_llm_dispatch(
    tmp_path, monkeypatch,
):
    from app.memory_server import evidence_loops, gates, runtime

    chars = {"主人": {"档案名": "阿明"}, "猫娘": {"小天": {}, "小雪": {}}}
    store = _make_store(tmp_path, characters=chars)
    _write_char_json(tmp_path, "小天", "persona.json", {
        "master": {
            "facts": [
                {"id": "a1", "text": "喜欢写编译器"},
                {"id": "a2", "text": "周末去书店"},
                {"id": "a3", "text": "习惯喝美式"},
            ],
        },
    })
    _write_char_json(tmp_path, "小雪", "persona.json", {
        "master": {"facts": [{"id": "b1", "text": "私密偏好条目"}]},
    })

    # 1. Pre-send revocation: 小雪 opts out during prompt serialization -> LLM is NEVER called.
    llm_invoked = [0]
    llm_closed = [0]

    class _TrackingLLM:
        async def ainvoke(self, prompt):
            llm_invoked[0] += 1
            return SimpleNamespace(content="[]")

        async def aclose(self):
            llm_closed[0] += 1

    async def fake_create(*args, **kwargs):
        return _TrackingLLM()

    monkeypatch.setattr("utils.llm_client.create_chat_llm_async", fake_create)
    orig_ser = store._serialize_evidence_for_prompt

    def _opt_out_during_serialize(*args, **kwargs):
        out = orig_ser(*args, **kwargs)
        chars["猫娘"]["小雪"] = {"_reserved": {"share_user_profile": False}}
        return out

    monkeypatch.setattr(store, "_serialize_evidence_for_prompt", _opt_out_during_serialize)
    res_revoked = asyncio.run(store.amaintain_incremental(now=_T0))
    assert res_revoked["skipped"] == "sources_changed"
    assert llm_invoked[0] == 0

    # Restore serialization & opt 小雪 back in for idle-loop real-store gate tests.
    monkeypatch.setattr(store, "_serialize_evidence_for_prompt", orig_ser)
    chars["猫娘"]["小雪"] = {}

    # 2. Idle flips False inside aget_model_api_config -> client closes cleanly, 0 LLM calls, no failure cooldown.
    idle_flag = [True]
    orig_get_cfg = store._config_manager.aget_model_api_config

    async def _cfg_then_user_speaks(tier):
        cfg = await orig_get_cfg(tier)
        idle_flag[0] = False
        return cfg

    monkeypatch.setattr(store._config_manager, "aget_model_api_config", _cfg_then_user_speaks)
    monkeypatch.setattr(runtime, "user_profile_store", store)
    monkeypatch.setattr(gates, "_is_idle", lambda: idle_flag[0])
    monkeypatch.setattr(gates, "_ais_powerful_memory_enabled", AsyncMock(return_value=True))
    monkeypatch.setattr(evidence_loops, "_last_user_profile_idle_check_mono", None)

    asyncio.run(evidence_loops._maintain_shared_user_profile())
    assert llm_invoked[0] == 0
    assert llm_closed[0] == 1
    assert store.load_profile(now=_T0 + 10)["meta"]["last_incremental_attempt_at"] is None

    # 3. Control run staying idle through the scheduler -> real store executes LLM call.
    idle_flag[0] = True
    monkeypatch.setattr(store._config_manager, "aget_model_api_config", orig_get_cfg)
    monkeypatch.setattr(evidence_loops, "_last_user_profile_idle_check_mono", None)
    asyncio.run(evidence_loops._maintain_shared_user_profile())
    assert llm_invoked[0] == 1
    assert llm_closed[0] == 2


def test_stale_processed_keys_cleanup_mid_config_opt_out_and_cancel_aclose_error(
    tmp_path, monkeypatch,
):
    chars = {"主人": {"档案名": "阿明"}, "猫娘": {"小天": {}, "小雪": {}}}
    store = _make_store(tmp_path, characters=chars)
    _write_char_json(tmp_path, "小天", "persona.json", {
        "master": {
            "facts": [
                {"id": "a1", "text": "在深圳工作"},
                {"id": "a2", "text": "喜欢听爵士乐"},
                {"id": "a3", "text": "周末去骑车"},
            ],
        },
    })
    _write_char_json(tmp_path, "小雪", "persona.json", {
        "master": {"facts": [{"id": "b1", "text": "只跟小雪提过的私聊点"}]},
    })
    ev, _ = store.collect_private_user_evidence()
    b_key = next(it["source_key"] for it in ev if it["source_key"].startswith("小雪|"))

    # 1. Opted-out character's key only lives in processed_source_keys (no profile entries) ->
    # stale_processed still triggers persistence so later re-opt-in can re-synthesize it!
    prof = store.load_profile(now=_T0)
    prof["meta"]["processed_source_keys"] = [b_key]
    prof["meta"]["last_incremental_at"] = _T0
    with open(store.profile_path, "w", encoding="utf-8") as f:
        json.dump(prof, f, ensure_ascii=False)
    chars["猫娘"]["小雪"] = {"_reserved": {"share_user_profile": False}}
    asyncio.run(store.amaintain_incremental(now=_T0 + 60))
    assert b_key not in store.load_profile(now=_T0 + 70)["meta"]["processed_source_keys"]

    # 2. Opt-out during aget_model_api_config + aclose() raising on cancel path ->
    # LLM is never invoked, skip reason is sources_changed, and failure cooldown stays None.
    chars["猫娘"]["小雪"] = {}
    llm_invoked = [0]

    class _FailingCloseLLM:
        async def ainvoke(self, prompt):
            llm_invoked[0] += 1
            return SimpleNamespace(content="[]")

        async def aclose(self):
            raise RuntimeError("boom on close")

    async def fake_create(*args, **kwargs):
        return _FailingCloseLLM()

    orig_get_cfg = store._config_manager.aget_model_api_config

    async def _cfg_then_opt_out(tier):
        cfg = await orig_get_cfg(tier)
        chars["猫娘"]["小雪"] = {"_reserved": {"share_user_profile": False}}
        return cfg

    monkeypatch.setattr("utils.llm_client.create_chat_llm_async", fake_create)
    monkeypatch.setattr(store._config_manager, "aget_model_api_config", _cfg_then_opt_out)
    res = asyncio.run(store.amaintain_incremental(now=_T0 + 25 * _HOUR))
    assert res["skipped"] == "sources_changed"
    assert llm_invoked[0] == 0
    assert store.load_profile(now=_T0 + 25 * _HOUR + 10)["meta"]["last_incremental_attempt_at"] is None


def test_weekly_thinking_gate_cancels_after_client_create_and_before_transient_retry(
    tmp_path, monkeypatch,
):
    import memory.thinking_llm as thinking_mod

    chars = {"主人": {"档案名": "阿明"}, "猫娘": {"小天": {}, "小雪": {}}}
    store = _make_store(tmp_path, characters=chars)
    _write_char_json(tmp_path, "小天", "persona.json", {
        "master": {
            "facts": [
                {"id": "a1", "text": "喜欢手工咖啡"},
                {"id": "a2", "text": "在学 TypeScript"},
                {"id": "a3", "text": "习惯早睡"},
            ],
        },
    })
    _write_char_json(tmp_path, "小雪", "persona.json", {
        "master": {"facts": [{"id": "b1", "text": "小雪私聊偏好"}]},
    })
    ev, _ = store.collect_private_user_evidence()
    a_key = next(it["source_key"] for it in ev if it["source_key"].startswith("小天|"))
    prof = store.load_profile(now=_T0)
    prof["identity"].append({
        "id": "id_a",
        "text": "偏好手工咖啡",
        "confidence": 0.8,
        "source_keys": [a_key],
        "updated_at": _T0,
    })
    with open(store.profile_path, "w", encoding="utf-8") as f:
        json.dump(prof, f, ensure_ascii=False)

    # 1. User resumes speaking during thinking_llm._acreate -> client closed cleanly,
    # 0 ainvoke calls, skipped=precondition_cancelled, no failure cooldown recorded.
    idle_flag = [True]
    invoke_count = [0]
    close_count = [0]

    class _FakeThinkingLLM:
        async def ainvoke(self, prompt):
            invoke_count[0] += 1
            return SimpleNamespace(content="[]")

        async def aclose(self):
            close_count[0] += 1

    async def _acreate_then_user_speaks(api_config, *, timeout, output_cap):
        idle_flag[0] = False
        return _FakeThinkingLLM()

    monkeypatch.setattr(thinking_mod, "_acreate", _acreate_then_user_speaks)

    async def _gate():
        return idle_flag[0]

    res1 = asyncio.run(store.amaintain_weekly(now=_T0 + 8 * _DAY, should_call_model=_gate))
    assert res1["skipped"] == "precondition_cancelled"
    assert invoke_count[0] == 0
    assert close_count[0] == 1
    assert store.load_profile(now=_T0 + 8 * _DAY + 10)["meta"]["last_weekly_attempt_at"] is None

    # 2. First attempt hits transient 503; during backoff sleep 小雪 opts out ->
    # retry is cancelled BEFORE recreating client/dispatching 2nd LLM call!
    idle_flag[0] = True
    invoke_count[0] = 0
    close_count[0] = 0
    create_count = [0]

    class _TransientOnceLLM:
        async def ainvoke(self, prompt):
            invoke_count[0] += 1
            err = RuntimeError("upstream 503")
            err.status_code = 503
            raise err

        async def aclose(self):
            close_count[0] += 1

    async def _acreate_transient(api_config, *, timeout, output_cap):
        create_count[0] += 1
        return _TransientOnceLLM()

    async def _sleep_then_opt_out(delay):
        chars["猫娘"]["小雪"] = {"_reserved": {"share_user_profile": False}}

    monkeypatch.setattr(thinking_mod, "_acreate", _acreate_transient)
    monkeypatch.setattr(thinking_mod, "_compute_transient_backoff", lambda exc: 0.01)
    monkeypatch.setattr(thinking_mod.asyncio, "sleep", _sleep_then_opt_out)

    res2 = asyncio.run(store.amaintain_weekly(now=_T0 + 9 * _DAY, should_call_model=_gate))
    assert res2["skipped"] == "sources_changed"
    assert invoke_count[0] == 1
    assert create_count[0] == 1
    assert close_count[0] == 1
    assert store.load_profile(now=_T0 + 9 * _DAY + 10)["meta"]["last_weekly_attempt_at"] is None


def test_truncated_incremental_output_salvages_complete_ops_and_budget_matches_guard(
    tmp_path, monkeypatch,
):
    from config import LLM_OUTPUT_GUARD_MAX_TOKENS, USER_PROFILE_INCREMENTAL_MAX_OUTPUT_TOKENS
    from config.prompts.prompts_user_profile import (
        USER_PROFILE_INCREMENTAL_PROMPT,
        USER_PROFILE_LOCALES,
    )
    from memory.user_profile import _parse_ops_json

    assert USER_PROFILE_INCREMENTAL_MAX_OUTPUT_TOKENS >= LLM_OUTPUT_GUARD_MAX_TOKENS
    for loc in USER_PROFILE_LOCALES:
        assert "12" in USER_PROFILE_INCREMENTAL_PROMPT[loc]

    # Truncated JSON array mid-object salvages the complete preceding entries.
    truncated_payload = (
        '[{"section": "interests", "op": "add", "topic": "胶片摄影", '
        '"polarity": "positive", "heat": 0.8, "why": "多次聊起胶卷冲洗", "evidence_ids": ["ev_1"]}, '
        '{"section": "identity", "op": "add", "text": "后端工程师", "evidence_ids": ["ev_2"]}, '
        '{"section": "communication_style", "op": "add", "text": "聊技术时偏'
    )
    salvaged = _parse_ops_json(SimpleNamespace(content=truncated_payload))
    assert isinstance(salvaged, list) and len(salvaged) == 2
    assert salvaged[0]["topic"] == "胶片摄影"
    assert salvaged[1]["text"] == "后端工程师"

    # Completely broken / non-array / zero-complete-object outputs still fail cleanly.
    assert _parse_ops_json(SimpleNamespace(content='[{"section": "identity", "op": "ad')) is None
    assert _parse_ops_json(SimpleNamespace(content='{"broken": [{"a": 1}')) is None
    assert _parse_ops_json(SimpleNamespace(content="not json at all")) is None

    # End-to-end incremental run through _acall_incremental_model applies salvaged ops,
    # marks ONLY their cited evidence processed, and keeps cut-off evidence pending for next pass.
    chars = {"主人": {"档案名": "阿明"}, "猫娘": {"小天": {}}}
    store = _make_store(tmp_path, characters=chars)
    _write_char_json(tmp_path, "小天", "persona.json", {
        "master": {
            "facts": [
                {"id": "p1", "text": "热爱胶片摄影和暗房冲洗"},
                {"id": "p2", "text": "从事后端工程开发"},
                {"id": "p3", "text": "聊技术时偏好直接给结论"},
                {"id": "p4", "text": "周末常去爬山"},
            ],
        },
    })
    ev_all, _, _, _ = store._collect_private_evidence_with_state(characters_data=chars)
    ev_by_id = {item["id"]: item["source_key"] for item in ev_all}
    responses = [
        truncated_payload,
        '[{"section": "communication_style", "op": "add", "text": "聊技术时偏好直接给结论", "evidence_ids": ["ev_3"]}]',
    ]
    seen_prompts: list[str] = []

    class _SeqLLM:
        async def ainvoke(self, prompt):
            seen_prompts.append(prompt)
            return SimpleNamespace(content=responses.pop(0))

        async def aclose(self):
            return None

    async def fake_create(*args, **kwargs):
        return _SeqLLM()

    monkeypatch.setattr("utils.llm_client.create_chat_llm_async", fake_create)
    res = asyncio.run(store.amaintain_incremental(now=_T0))
    assert res.get("saved") is True
    assert res.get("truncated") is True
    assert res.get("added") == 2
    prof = store.load_profile(now=_T0 + 60)
    assert any(it["topic"] == "胶片摄影" for it in prof["interests"])
    assert any(it["text"] == "后端工程师" for it in prof["identity"])
    processed_after_trunc = set(prof["meta"]["processed_source_keys"])
    assert ev_by_id["ev_1"] in processed_after_trunc
    assert ev_by_id["ev_2"] in processed_after_trunc
    assert ev_by_id["ev_3"] not in processed_after_trunc
    assert ev_by_id["ev_4"] not in processed_after_trunc
    assert prof["meta"]["last_evidence_fingerprint"] == ""

    # Next day (with NO new user facts) MUST NOT skip as unchanged; it picks up pending ev_3!
    res2 = asyncio.run(store.amaintain_incremental(now=_T0 + 25 * _HOUR))
    assert res2.get("saved") is True
    assert res2.get("truncated") is False
    assert res2.get("added") == 1
    assert len(seen_prompts) == 2
    prof2 = store.load_profile(now=_T0 + 25 * _HOUR + 60)
    assert any(it["text"] == "聊技术时偏好直接给结论" for it in prof2["communication_style"])
    assert set(ev_by_id.values()).issubset(set(prof2["meta"]["processed_source_keys"]))


def test_cold_storage_duplicates_excluded_from_evidence_and_render(tmp_path):
    from memory import cold_store

    chars = {"主人": {"档案名": "阿明"}, "猫娘": {"小天": {}}}
    store = _make_store(tmp_path, characters=chars)
    char_dir = str(tmp_path / "小天")
    _write_char_json(tmp_path, "小天", "persona.json", {
        "master": {
            "facts": [
                {"id": "p_cold", "text": "曾经喜欢熬夜打牌"},
                {"id": "p_live", "text": "喜欢早起跑步"},
            ],
        },
    })
    _write_char_json(tmp_path, "小天", "facts.json", [
        {"id": "f_cold", "entity": "master", "text": "旧工作在广州"},
        {"id": "f_live", "entity": "master", "text": "现在定居成都"},
    ])

    # Snapshot source keys before demotion into cold storage, and seed derived profile traits.
    ev_before, _, _, _ = store._collect_private_evidence_with_state(characters_data=chars)
    cold_persona_skey = next(e["source_key"] for e in ev_before if "熬夜打牌" in e["text"])
    cold_fact_skey = next(e["source_key"] for e in ev_before if "旧工作在广州" in e["text"])
    live_skey = next(e["source_key"] for e in ev_before if "早起跑步" in e["text"])

    prof = store.load_profile(now=_T0)
    prof["identity"].extend([
        {
            "id": "id_cold_p",
            "text": "熬夜打牌爱好者",
            "confidence": 0.8,
            "evidence_ids": ["ev_1"],
            "source_keys": [cold_persona_skey],
            "updated_at": _T0,
        },
        {
            "id": "id_cold_f",
            "text": "在广州上班",
            "confidence": 0.8,
            "evidence_ids": ["ev_2"],
            "source_keys": [cold_fact_skey],
            "updated_at": _T0,
        },
        {
            "id": "id_live",
            "text": "晨跑爱好者",
            "confidence": 0.8,
            "evidence_ids": ["ev_3"],
            "source_keys": [live_skey],
            "updated_at": _T0,
        },
    ])
    with open(store.profile_path, "w", encoding="utf-8") as f:
        json.dump(prof, f, ensure_ascii=False)

    # Demote p_cold (persona cold archive) and f_cold (fact cold shard) while keeping active copies
    # on disk (simulating interrupted demotion or cloudsave restore of an older active file).
    persona_cold_dir = cold_store.cold_dir(char_dir, "persona")
    os.makedirs(persona_cold_dir, exist_ok=True)
    with open(
        os.path.join(persona_cold_dir, "2026-11-01_12345678.json"), "w", encoding="utf-8",
    ) as f:
        json.dump(
            [{"id": "p_cold", "entity": "master", "subject": "master", "text": "曾经喜欢熬夜打牌"}],
            f,
            ensure_ascii=False,
        )
    cold_store.append(
        char_dir,
        [{
            "id": "f_cold",
            "entity": "master",
            "text": "旧工作在广州",
            "arbitration_archived_at": "2026-11-01T00:00:00",
        }],
    )

    ev_after, _, active_skeys, _ = store._collect_private_evidence_with_state(characters_data=chars)
    texts_after = [e["text"] for e in ev_after]
    assert "曾经喜欢熬夜打牌" not in texts_after
    assert "旧工作在广州" not in texts_after
    assert "喜欢早起跑步" in texts_after
    assert "现在定居成都" in texts_after
    assert cold_persona_skey not in active_skeys
    assert cold_fact_skey not in active_skeys

    rendered = store.render_for_dialog("zh", character_name="小天", now=_T0 + 60)
    assert "熬夜打牌爱好者" not in rendered
    assert "在广州上班" not in rendered
    assert "晨跑爱好者" in rendered


def test_character_rename_preserves_profile_ownership_and_activity_rhythm(tmp_path, monkeypatch):
    from utils.config_manager.reserved_schema import assign_new_character_uid

    cat_cfg: dict = {}
    assign_new_character_uid(cat_cfg)
    chars = {"主人": {"档案名": "阿明"}, "猫娘": {"小天": cat_cfg}}
    store = _make_store(tmp_path, characters=chars)
    _write_char_json(tmp_path, "小天", "persona.json", {
        "master": {
            "facts": [
                {"id": "p1", "text": "热爱手冲咖啡"},
                {"id": "p2", "text": "从事分布式系统开发"},
                {"id": "p3", "text": "周末常去骑行"},
                {"id": "p4", "text": "喜欢听爵士黑胶"},
            ],
        },
    })

    # Record 12 local evening activity samples and synthesize profile traits under old name.
    t_evening = datetime(2026, 11, 2, 22, 0).timestamp()
    for i in range(12):
        assert store.record_user_activity("小天", at=t_evening + i * 60) is True

    inc_calls = [0]

    async def fake_inc(prompt, **kwargs):
        inc_calls[0] += 1
        return [{
            "section": "identity",
            "op": "add",
            "text": "分布式系统工程师",
            "evidence_ids": ["ev_1"],
        }]

    monkeypatch.setattr(store, "_acall_incremental_model", fake_inc)
    res = asyncio.run(store.amaintain_incremental(now=_T0))
    assert res.get("saved") is True
    assert inc_calls[0] == 1

    # Rename 小天 -> 小天天 (move memory directory and roster key, preserving immutable character_uid).
    (tmp_path / "小天").rename(tmp_path / "小天天")
    chars["猫娘"]["小天天"] = chars["猫娘"].pop("小天")

    # Render immediately preserves both synthesized traits and all 12 rhythm samples.
    dialog_after = store.render_for_dialog("zh", character_name="小天天", now=_T0 + 60)
    p2_after = store.render_for_proactive_phase2("zh", character_name="小天天", now=_T0 + 60)
    assert "分布式系统工程师" in dialog_after
    assert p2_after != ""

    # Maintenance 25h later sees unchanged UID-anchored evidence with 0 purges and 0 extra LLM calls.
    res_after = asyncio.run(store.amaintain_incremental(now=_T0 + 25 * _HOUR))
    assert res_after.get("skipped") == "unchanged"
    assert res_after.get("purged") == 0
    assert inc_calls[0] == 1

    # Opting out the renamed character immediately purges both its traits and rhythm bucket.
    chars["猫娘"]["小天天"]["_reserved"]["share_user_profile"] = False
    assert store.render_for_dialog("zh", character_name="小天天", now=_T0 + 26 * _HOUR) == ""
    assert store.render_for_proactive_phase2("zh", character_name="小天天", now=_T0 + 26 * _HOUR) == ""
    res_optout = asyncio.run(store.amaintain_incremental(now=_T0 + 26 * _HOUR))
    assert res_optout.get("purged", 0) >= 2



def test_recovering_character_does_not_stall_healthy_characters_in_incremental_or_weekly(
    tmp_path, monkeypatch,
):
    chars = {"主人": {"档案名": "阿明"}, "猫娘": {"小天": {}, "小雪": {}}}
    store = _make_store(tmp_path, characters=chars)

    # Seed healthy character 小天 (4 facts) + character 小雪 with corrupted facts.json (recovering).
    _write_char_json(tmp_path, "小天", "persona.json", {
        "master": {
            "facts": [
                {"id": "a1", "text": "喜欢写 Rust 工具"},
                {"id": "a2", "text": "周末去公园慢跑"},
                {"id": "a3", "text": "习惯喝手冲浅烘咖啡"},
                {"id": "a4", "text": "偏好直接讨论方案细节"},
            ],
        },
    })
    snow_dir = tmp_path / "小雪"
    snow_dir.mkdir(parents=True, exist_ok=True)
    (snow_dir / "facts.json").write_text("{corrupt json", encoding="utf-8")

    # Existing profile already carries a trait backed by recovering character 小雪.
    snow_skey = "小雪|fact:master|deadbeef1234"
    prof = store.load_profile(now=_T0)
    prof["identity"].append({
        "id": "id_snow",
        "text": "小雪记录的旧背景",
        "confidence": 0.8,
        "evidence_ids": ["ev_old"],
        "source_keys": [snow_skey],
        "updated_at": _T0 - _DAY,
    })
    with open(store.profile_path, "w", encoding="utf-8") as f:
        json.dump(prof, f, ensure_ascii=False)

    # 1. Incremental synthesis MUST NOT stall with sources_changed; 小雪's trait is omitted
    # from CURRENT_PROFILE (never sent to LLM) yet preserved on disk while 小天 synthesizes!
    inc_prompts: list[str] = []

    async def fake_inc(prompt, **kwargs):
        inc_prompts.append(prompt)
        return [{
            "section": "interests",
            "op": "add",
            "topic": "Rust 开发",
            "polarity": "positive",
            "heat": 0.85,
            "why": "喜欢写 Rust 工具",
            "evidence_ids": ["ev_1"],
        }]

    monkeypatch.setattr(store, "_acall_incremental_model", fake_inc)
    res_inc = asyncio.run(store.amaintain_incremental(now=_T0 + 2 * _DAY))
    assert res_inc.get("saved") is True
    assert res_inc.get("added") == 1
    assert len(inc_prompts) == 1
    assert "小雪记录的旧背景" not in inc_prompts[0]
    saved_after_inc = store.load_profile(now=_T0 + 2 * _DAY + 10)
    assert any(it["id"] == "id_snow" for it in saved_after_inc["identity"])
    assert any(it["topic"] == "Rust 开发" for it in saved_after_inc["interests"])

    # 2. Weekly calibration ALSO proceeds for healthy 小天 traits without exposing 小雪's recovering trait.
    week_prompts: list[str] = []

    async def fake_week(prompt, **kwargs):
        week_prompts.append(prompt)
        return []

    monkeypatch.setattr(store, "_acall_weekly_model", fake_week)
    res_week = asyncio.run(store.amaintain_weekly(now=_T0 + 10 * _DAY))
    assert res_week.get("saved") is True
    assert len(week_prompts) == 1
    assert "小雪记录的旧背景" not in week_prompts[0]
    assert "Rust 开发" in week_prompts[0]

    # 3. If ONLY recovering character's traits exist, weekly skips cleanly with empty_profile (0 LLM).
    only_recovering = store.load_profile(now=_T0 + 18 * _DAY)
    only_recovering["interests"] = []
    only_recovering["meta"]["last_weekly_at"] = _T0
    with open(store.profile_path, "w", encoding="utf-8") as f:
        json.dump(only_recovering, f, ensure_ascii=False)
    res_week_empty = asyncio.run(store.amaintain_weekly(now=_T0 + 20 * _DAY))
    assert res_week_empty.get("skipped") == "empty_profile"
    assert len(week_prompts) == 1


def test_write_failure_sets_in_memory_cooldown_and_write_fence_skips_idle_maintenance(
    tmp_path, monkeypatch,
):
    from app.memory_server import evidence_loops, gates, runtime
    from utils import cloudsave_runtime

    chars = {"主人": {"档案名": "阿明"}, "猫娘": {"小天": {}}}
    store = _make_store(tmp_path, characters=chars)
    _write_char_json(tmp_path, "小天", "persona.json", {
        "master": {
            "facts": [
                {"id": "p1", "text": "喜欢听爵士乐"},
                {"id": "p2", "text": "周末去骑行"},
                {"id": "p3", "text": "在深圳工作"},
                {"id": "p4", "text": "爱喝手冲咖啡"},
            ],
        },
    })

    # 1. Incremental disk write fails (returns False) -> next idle tick 10 min later MUST hit cooldown!
    inc_calls = [0]

    async def fake_inc(prompt, **kwargs):
        inc_calls[0] += 1
        return [{
            "section": "interests",
            "op": "add",
            "topic": "爵士乐",
            "polarity": "positive",
            "heat": 0.8,
            "why": "经常听",
            "evidence_ids": ["ev_1"],
        }]

    orig_write = store._write_unlocked
    monkeypatch.setattr(store, "_acall_incremental_model", fake_inc)
    monkeypatch.setattr(store, "_write_unlocked", lambda profile: False)

    r1 = asyncio.run(store.amaintain_incremental(now=_T0))
    assert r1.get("saved") is False
    assert inc_calls[0] == 1

    # 10 minutes later (next idle check) -> blocked by in-memory cooldown, 0 extra LLM calls!
    r2 = asyncio.run(store.amaintain_incremental(now=_T0 + 600))
    assert r2.get("skipped") == "cooldown"
    assert inc_calls[0] == 1

    # 25 hours later with disk writable again -> succeeds and clears in-memory cooldown.
    monkeypatch.setattr(store, "_write_unlocked", orig_write)
    r3 = asyncio.run(store.amaintain_incremental(now=_T0 + 25 * _HOUR))
    assert r3.get("saved") is True
    assert inc_calls[0] == 2

    # 2. Weekly disk write fails -> next tick 10 min later hits in-memory cooldown (0 extra LLM calls).
    week_calls = [0]

    async def fake_week(prompt, **kwargs):
        week_calls[0] += 1
        return []

    monkeypatch.setattr(store, "_acall_weekly_model", fake_week)
    monkeypatch.setattr(store, "_write_unlocked", lambda profile: False)

    t_week = _T0 + 10 * _DAY
    w1 = asyncio.run(store.amaintain_weekly(now=t_week))
    assert w1.get("saved") is False
    assert week_calls[0] == 1
    w2 = asyncio.run(store.amaintain_weekly(now=t_week + 600))
    assert w2.get("skipped") == "cooldown"
    assert week_calls[0] == 1

    # 3. Cloudsave write fence active -> _maintain_shared_user_profile skips before calling store.
    inc_spy = AsyncMock(return_value={"skipped": "cooldown"})
    week_spy = AsyncMock(return_value={"skipped": "cooldown"})
    monkeypatch.setattr(
        runtime,
        "user_profile_store",
        SimpleNamespace(amaintain_incremental=inc_spy, amaintain_weekly=week_spy),
    )
    monkeypatch.setattr(gates, "_is_idle", lambda: True)
    monkeypatch.setattr(gates, "_ais_powerful_memory_enabled", AsyncMock(return_value=True))
    monkeypatch.setattr(evidence_loops, "_last_user_profile_idle_check_mono", None)
    monkeypatch.setattr(cloudsave_runtime, "is_write_fence_active", lambda cm: True)

    asyncio.run(evidence_loops._maintain_shared_user_profile())
    assert inc_spy.await_count == 0
    assert week_spy.await_count == 0


def test_api_user_profile_single_scan_include_dialog_and_unknown_character_fail_closed(
    tmp_path, monkeypatch,
):
    from app.memory_server import routes, runtime

    chars = {"主人": {"档案名": "阿明"}, "猫娘": {"小天": {}}}
    store = _make_store(tmp_path, characters=chars)
    _write_char_json(tmp_path, "小天", "persona.json", {
        "master": {"facts": [{"id": "p1", "text": "喜欢猫和独立游戏"}]},
    })
    ev, _, _, _ = store._collect_private_evidence_with_state(characters_data=chars)
    skey = ev[0]["source_key"]
    prof = store.load_profile(now=_T0)
    prof["identity"].append({
        "id": "id_1",
        "text": "独立开发者",
        "confidence": 0.9,
        "evidence_ids": ["ev_1"],
        "source_keys": [skey],
        "updated_at": _T0,
    })
    prof["interests"].append({
        "id": "int_1",
        "topic": "独立游戏",
        "polarity": "positive",
        "heat": 0.9,
        "why": "经常聊起",
        "evidence_ids": ["ev_1"],
        "source_keys": [skey],
        "updated_at": _T0,
    })
    with open(store.profile_path, "w", encoding="utf-8") as f:
        json.dump(prof, f, ensure_ascii=False)

    # 1. Unknown character not in roster fails closed (enabled=False, empty slices).
    assert is_character_profile_shared(chars, "不存在的角色") is False
    monkeypatch.setattr(runtime, "user_profile_store", store)
    unknown_body = asyncio.run(routes.api_user_profile("不存在的角色", lang="zh"))
    assert unknown_body == {
        "enabled": False,
        "dialog": "",
        "proactive_p1": "",
        "proactive_p2": "",
    }

    # 2. Known character renders all slices with AT MOST ONE evidence disk scan.
    scan_count = [0]
    orig_collect = store._collect_private_evidence_with_state

    def _counting_collect(*args, **kwargs):
        scan_count[0] += 1
        return orig_collect(*args, **kwargs)

    monkeypatch.setattr(store, "_collect_private_evidence_with_state", _counting_collect)
    full_body = asyncio.run(routes.api_user_profile("小天", lang="zh", include_dialog=True))
    assert full_body["enabled"] is True
    assert "独立开发者" in full_body["dialog"]
    assert "独立游戏" in full_body["proactive_p1"]
    assert scan_count[0] == 1

    # 3. include_dialog=False omits dialog rendering while still returning proactive_p1 in 1 scan.
    scan_count[0] = 0
    proactive_body = asyncio.run(routes.api_user_profile("小天", lang="zh", include_dialog=False))
    assert proactive_body["enabled"] is True
    assert proactive_body["dialog"] == ""
    assert "独立游戏" in proactive_body["proactive_p1"]
    assert scan_count[0] == 1


def test_thinking_before_invoke_latency_deducted_from_call_timeout(monkeypatch):
    import pytest
    from memory import thinking_llm as thinking_mod
    from tests.fake_clock import patch_module_clock

    clock = [100.0]
    seen_timeouts: list[float] = []

    patch_module_clock(monkeypatch, thinking_mod, monotonic=lambda: clock[0])

    async def slow_gate() -> bool:
        clock[0] += 4.0  # Simulate 4s spent scanning disk in before_invoke.
        return True

    class _FastLLM:
        async def ainvoke(self, prompt):
            return SimpleNamespace(content="[]")

        async def aclose(self):
            return None

    async def fake_acreate(api_config, *, timeout, output_cap):
        seen_timeouts.append(timeout)
        return _FastLLM()

    monkeypatch.setattr(thinking_mod, "_acreate", fake_acreate)
    asyncio.run(thinking_mod.ainvoke_thinking(
        {"model": "m", "base_url": "http://localhost", "api_key": "k"},
        "hello",
        timeout=15.0,
        call_label="test_timeout_deduct",
        before_invoke=slow_gate,
    ))
    assert seen_timeouts == [pytest.approx(11.0)]

    # If before_invoke exhausts the entire budget, TimeoutError is raised before creating client.
    seen_timeouts.clear()

    async def exhausting_gate() -> bool:
        clock[0] += 20.0
        return True

    with pytest.raises(TimeoutError):
        asyncio.run(thinking_mod.ainvoke_thinking(
            {"model": "m", "base_url": "http://localhost", "api_key": "k"},
            "hello",
            timeout=15.0,
            call_label="test_timeout_exhausted",
            before_invoke=exhausting_gate,
        ))
    assert seen_timeouts == []


def test_thinking_before_invoke_bounded_by_remaining_timeout_and_retry_floor(monkeypatch):
    import pytest
    from memory import thinking_llm as thinking_mod
    from tests.fake_clock import patch_module_clock

    # 1. Hanging post-client before_invoke is bounded by remaining budget and closes client.
    closed = [0]
    gate_calls = [0]

    async def hang_on_second_gate() -> bool:
        gate_calls[0] += 1
        if gate_calls[0] == 1:
            return True
        await until_cut_off()
        return True

    class _TrackedLLM:
        async def ainvoke(self, prompt):
            raise AssertionError("should not dispatch when second gate times out")

        async def aclose(self):
            closed[0] += 1

    async def fake_acreate_hang(api_config, *, timeout, output_cap):
        return _TrackedLLM()

    monkeypatch.setattr(thinking_mod, "_acreate", fake_acreate_hang)
    with pytest.raises(TimeoutError):
        asyncio.run(thinking_mod.ainvoke_thinking(
            {"model": "m", "base_url": "http://localhost", "api_key": "k"},
            "hello",
            timeout=0.05,
            call_label="test_before_invoke_wall_timeout",
            before_invoke=hang_on_second_gate,
        ))
    assert closed[0] == 1

    # 2. On transient retry, if before_invoke drops remaining below _MIN_RETRY_REMAINING_SECONDS,
    # abandon retry with the original transient exception and close any created client.
    clock = [100.0]
    patch_module_clock(monkeypatch, thinking_mod, monotonic=lambda: clock[0])

    class _Transient503(Exception):
        status_code = 503

    monkeypatch.setattr(thinking_mod, "_compute_transient_backoff", lambda exc: 1.0)
    _real_sleep = asyncio.sleep

    async def fake_sleep(delay: float) -> None:
        clock[0] += delay

    monkeypatch.setattr(thinking_mod.asyncio, "sleep", fake_sleep)

    dispatches = [0]
    retry_closed = [0]
    retry_gate_calls = [0]

    async def slow_retry_gate() -> bool:
        retry_gate_calls[0] += 1
        # Calls 1-2: attempt 1. Call 3: retry pre-client gate (leaves 5.5s).
        # Call 4: retry post-client gate consumes 2.0s -> 3.5s < _MIN_RETRY_REMAINING_SECONDS (5.0s).
        if retry_gate_calls[0] == 4:
            clock[0] += 2.0
        return True

    class _FlakyLLM:
        async def ainvoke(self, prompt):
            dispatches[0] += 1
            clock[0] += 3.5  # Attempt 1 took 3.5s of a 10s budget; after 1s sleep -> 5.5s left.
            raise _Transient503("upstream busy")

        async def aclose(self):
            retry_closed[0] += 1

    async def fake_acreate_retry(api_config, *, timeout, output_cap):
        return _FlakyLLM()

    monkeypatch.setattr(thinking_mod, "_acreate", fake_acreate_retry)
    with pytest.raises(_Transient503):
        asyncio.run(thinking_mod.ainvoke_thinking(
            {"model": "m", "base_url": "http://localhost", "api_key": "k"},
            "hello",
            timeout=10.0,
            call_label="test_retry_floor_after_gate",
            before_invoke=slow_retry_gate,
        ))
    assert dispatches[0] == 1
    assert retry_closed[0] == 2

    # 3a. When the retry post-client gate genuinely hangs until asyncio.timeout
    # expires, the created retry client is closed, no second dispatch occurs,
    # and the original 503 is preserved.
    import time as _real_time

    monkeypatch.setattr(thinking_mod, "time", _real_time)
    monkeypatch.setattr(thinking_mod, "_MIN_RETRY_REMAINING_SECONDS", 0.02)
    monkeypatch.setattr(thinking_mod, "_compute_transient_backoff", lambda exc: 0.0)
    monkeypatch.setattr(thinking_mod.asyncio, "sleep", _real_sleep)

    retry_to_calls = [0]
    retry_to_closed = [0]
    retry_to_dispatches = [0]

    async def hang_on_retry_second_gate() -> bool:
        retry_to_calls[0] += 1
        # Calls 1-2: attempt 1. Call 3: retry pre-client gate.
        # Call 4: retry post-client gate hangs past the short budget.
        if retry_to_calls[0] == 4:
            await until_cut_off()
        return True

    class _FlakyLLM2:
        async def ainvoke(self, prompt):
            retry_to_dispatches[0] += 1
            raise _Transient503("upstream busy 2")

        async def aclose(self):
            retry_to_closed[0] += 1

    async def fake_acreate_retry2(api_config, *, timeout, output_cap):
        return _FlakyLLM2()

    monkeypatch.setattr(thinking_mod, "_acreate", fake_acreate_retry2)
    with pytest.raises(_Transient503):
        asyncio.run(thinking_mod.ainvoke_thinking(
            {"model": "m", "base_url": "http://localhost", "api_key": "k"},
            "hello",
            timeout=0.08,
            call_label="test_retry_gate_real_timeout_preserves_503",
            before_invoke=hang_on_retry_second_gate,
        ))
    assert retry_to_dispatches[0] == 1
    assert retry_to_closed[0] == 2

    # 3b. When before_invoke itself actively raises TimeoutError while budget
    # remains, that callback error propagates unchanged instead of being masked as 503.
    own_to_calls = [0]
    own_to_closed = [0]

    async def callback_raises_own_timeout() -> bool:
        own_to_calls[0] += 1
        if own_to_calls[0] == 4:
            raise TimeoutError("gate internal timeout")
        return True

    class _FlakyLLM3:
        async def ainvoke(self, prompt):
            raise _Transient503("upstream busy 3")

        async def aclose(self):
            own_to_closed[0] += 1

    async def fake_acreate_retry3(api_config, *, timeout, output_cap):
        return _FlakyLLM3()

    monkeypatch.setattr(thinking_mod, "_acreate", fake_acreate_retry3)
    with pytest.raises(TimeoutError, match="gate internal timeout"):
        asyncio.run(thinking_mod.ainvoke_thinking(
            {"model": "m", "base_url": "http://localhost", "api_key": "k"},
            "hello",
            timeout=5.0,
            call_label="test_retry_gate_own_timeout_propagates",
            before_invoke=callback_raises_own_timeout,
        ))
    assert own_to_closed[0] == 2


def test_incremental_twelve_op_cap_keeps_uncovered_evidence_pending_while_empty_advances(
    tmp_path, monkeypatch,
):
    import re

    chars = {"主人": {"档案名": "阿明"}, "猫娘": {"小天": {}}}
    store = _make_store(tmp_path, characters=chars)
    facts = [{"id": f"p{i}", "text": f"测试偏好条目编号{i}"} for i in range(13)]
    _write_char_json(tmp_path, "小天", "persona.json", {"master": {"facts": facts}})

    # First pass: model emits a valid non-truncated 12-op array covering ev_1..ev_12,
    # leaving ev_13 uncovered due to the 12-op prompt cap.
    ops_12 = [
        {
            "op": "add",
            "section": "interests",
            "topic": f"兴趣{i}",
            "polarity": "positive",
            "heat": 0.7,
            "why": f"原因{i}",
            "evidence_ids": [f"ev_{i}"],
        }
        for i in range(1, 13)
    ]
    seen_prompts: list[str] = []

    async def fake_model_pass1(prompt: str, *, should_call_model=None):
        seen_prompts.append(prompt)
        return (ops_12, False)

    monkeypatch.setattr(store, "_acall_incremental_model", fake_model_pass1)
    res1 = asyncio.run(store.amaintain_incremental(now=_T0, characters_data=chars))
    assert res1["saved"] is True
    assert res1["op_cap_hit"] is True
    prof1 = store.load_profile(now=_T0)
    assert len(prof1["meta"]["processed_source_keys"]) == 12
    assert prof1["meta"]["last_evidence_fingerprint"] == ""

    # Second pass after cooldown: the first evidence line in pass 2 must be the
    # exact uncovered ev_13 from pass 1; returning [] ("no update needed") still
    # advances all shown keys and seals the fingerprint.
    async def fake_model_pass2(prompt: str, *, should_call_model=None):
        seen_prompts.append(prompt)
        return ([], False)

    monkeypatch.setattr(store, "_acall_incremental_model", fake_model_pass2)
    t1 = _T0 + 30 * 3600
    res2 = asyncio.run(store.amaintain_incremental(now=t1, characters_data=chars))
    assert res2["saved"] is True
    assert res2["op_cap_hit"] is False
    ev_lines_pass1 = re.findall(r"\[(ev_\d+)\]", seen_prompts[0])
    ev_lines_pass2 = re.findall(r"\[(ev_\d+)\]", seen_prompts[1])
    assert ev_lines_pass1[-1] == "ev_13"
    assert ev_lines_pass2[0] == "ev_13"
    prof2 = store.load_profile(now=t1)
    assert len(prof2["meta"]["processed_source_keys"]) == 13
    assert prof2["meta"]["last_evidence_fingerprint"] != ""

    # Third pass with unchanged evidence skips immediately without calling the model.
    t2 = t1 + 30 * 3600
    res3 = asyncio.run(store.amaintain_incremental(now=t2, characters_data=chars))
    assert res3["skipped"] == "unchanged"
    assert len(seen_prompts) == 2


def test_section_cap_preserves_recovering_character_entries(tmp_path, monkeypatch):
    from memory.user_profile import _SECTION_LIMITS
    from utils.config_manager.reserved_schema import assign_new_character_uid, get_character_uid

    rec_cfg: dict = {}
    healthy_cfg: dict = {}
    assign_new_character_uid(rec_cfg)
    assign_new_character_uid(healthy_cfg)
    rec_owner = f"uid:{get_character_uid(rec_cfg)}"
    chars = {
        "主人": {"档案名": "阿明"},
        "猫娘": {
            "小天": rec_cfg,
            "小夜": healthy_cfg,
        },
    }
    store = _make_store(tmp_path, characters=chars)
    # Recovering char A has unreadable persona.json; healthy char B has enough facts
    # to pass USER_PROFILE_COLD_START_MIN_EVIDENCE.
    p_a = tmp_path / "小天" / "persona.json"
    p_a.parent.mkdir(parents=True, exist_ok=True)
    p_a.write_text("{broken json", encoding="utf-8")
    n_facts = max(5, USER_PROFILE_COLD_START_MIN_EVIDENCE)
    _write_char_json(tmp_path, "小夜", "persona.json", {
        "master": {
            "facts": [{"id": f"b{i}", "text": f"健康角色事实{i}"} for i in range(n_facts)]
        }
    })
    ev, _, _, recovering = store._collect_private_evidence_with_state(characters_data=chars)
    assert rec_owner in recovering
    healthy_skey = ev[0]["source_key"]
    rec_skey = f"{rec_owner}|persona|recovering123"

    cap = _SECTION_LIMITS["identity"]
    prof = store.load_profile(now=_T0)
    # Fill identity to cap: 1 oldest entry from recovering char A + (cap - 1) healthy entries,
    # plus a protected interest from recovering char A to verify add-dedupe protection.
    prof["identity"].append({
        "id": "id_recovering_oldest",
        "text": "恢复中角色的旧身份条目",
        "confidence": 0.8,
        "evidence_ids": ["ev_old"],
        "source_keys": [rec_skey],
        "updated_at": _T0 - 10000,
    })
    for idx in range(cap - 1):
        prof["identity"].append({
            "id": f"id_healthy_{idx}",
            "text": f"健康身份条目{idx}",
            "confidence": 0.8,
            "evidence_ids": ["ev_h"],
            "source_keys": [healthy_skey],
            "updated_at": _T0 - 5000 + idx * 10,
        })
    prof["interests"].append({
        "id": "int_recovering_coffee",
        "topic": "咖啡",
        "polarity": "positive",
        "heat": 0.8,
        "why": "恢复中来源的理由",
        "evidence_ids": ["ev_old"],
        "source_keys": [rec_skey],
        "updated_at": _T0 - 10000,
    })
    prof["meta"]["processed_source_keys"] = [rec_skey]
    with open(store.profile_path, "w", encoding="utf-8") as f:
        json.dump(prof, f, ensure_ascii=False)

    async def fake_inc(prompt: str, *, should_call_model=None):
        return (
            [
                {
                    "op": "add",
                    "section": "identity",
                    "text": "新加入的健康身份条目",
                    "confidence": 0.9,
                    "evidence_ids": ["ev_1"],
                },
                {
                    "op": "add",
                    "section": "interests",
                    "topic": "咖啡",
                    "polarity": "negative",
                    "heat": 0.9,
                    "why": "不应覆盖恢复中条目",
                    "evidence_ids": ["ev_2"],
                },
            ],
            False,
        )

    monkeypatch.setattr(store, "_acall_incremental_model", fake_inc)
    res = asyncio.run(store.amaintain_incremental(now=_T0 + 100, characters_data=chars))
    assert res["saved"] is True
    assert res["purged"] == 0
    assert res["rejected"] == 1
    after = store.load_profile(now=_T0 + 100)
    assert len(after["identity"]) == cap
    ids = {row["id"] for row in after["identity"]}
    assert "id_recovering_oldest" in ids
    assert "id_healthy_0" not in ids
    assert any(row["text"] == "新加入的健康身份条目" for row in after["identity"])
    coffee = next(row for row in after["interests"] if row["id"] == "int_recovering_coffee")
    assert coffee["polarity"] == "positive"
    assert coffee["source_keys"] == [rec_skey]
    # ev_2 was deferred because it collided with a protected recovering entry.
    assert ev[1]["source_key"] not in after["meta"]["processed_source_keys"]
    assert after["meta"]["last_evidence_fingerprint"] == ""

    # Also verify: when identity is 100% full of recovering entries, a healthy add
    # AND a same-batch follow-up mutation on that newly added item dropped by
    # recovery-narrowed truncation are BOTH deferred and removed even if one of
    # their source keys was already present in processed_source_keys.
    prof_full = store.load_profile(now=_T0 + 200)
    prof_full["identity"] = [
        {
            "id": f"id_rec_full_{idx}",
            "text": f"恢复占位{idx}",
            "confidence": 0.8,
            "evidence_ids": ["ev_old"],
            "source_keys": [rec_skey],
            "updated_at": _T0 - 10000 + idx,
        }
        for idx in range(cap)
    ]
    # Pre-seed ev[0] as already processed from a prior pass to verify explicit
    # deferral also removes it from the merged watermark.
    prof_full["meta"]["processed_source_keys"] = [rec_skey, ev[0]["source_key"]]
    prof_full["meta"]["last_incremental_at"] = None
    prof_full["meta"]["last_incremental_attempt_at"] = None
    with open(store.profile_path, "w", encoding="utf-8") as f:
        json.dump(prof_full, f, ensure_ascii=False)

    async def fake_inc_blocked(prompt: str, *, should_call_model=None):
        # Extract the exact ev_ids for ev[0] (pre-processed) and ev[1] (unprocessed)
        # so we reference both an already-processed source and a fresh same-batch
        # follow-up source regardless of serialization ordering.
        import re as _re
        ev0_match = _re.search(rf"\[(ev_\d+)\][^\n]*{_re.escape(ev[0]['text'])}", prompt)
        ev1_match = _re.search(rf"\[(ev_\d+)\][^\n]*{_re.escape(ev[1]['text'])}", prompt)
        assert ev0_match and ev1_match
        ev0_id = ev0_match.group(1)
        ev1_id = ev1_match.group(1)
        return (
            [
                {
                    "op": "add",
                    "section": "identity",
                    "text": "被恢复占位暂缓的新身份",
                    "confidence": 0.9,
                    "evidence_ids": [ev0_id],
                },
                {
                    "op": "add",
                    "section": "identity",
                    "text": "被恢复占位暂缓的新身份",
                    "confidence": 0.95,
                    "evidence_ids": [ev1_id],
                },
            ],
            False,
        )

    monkeypatch.setattr(store, "_acall_incremental_model", fake_inc_blocked)
    res_blocked = asyncio.run(store.amaintain_incremental(now=_T0 + 300, characters_data=chars))
    assert res_blocked["saved"] is True
    after_blocked = store.load_profile(now=_T0 + 300)
    assert len(after_blocked["identity"]) == cap
    assert all(row["id"].startswith("id_rec_full_") for row in after_blocked["identity"])
    # Both ev[0] (pre-existing watermark!) and ev[1] (same-batch follow-up add!) are absent.
    assert ev[0]["source_key"] not in after_blocked["meta"]["processed_source_keys"]
    assert ev[1]["source_key"] not in after_blocked["meta"]["processed_source_keys"]
    assert after_blocked["meta"]["last_evidence_fingerprint"] == ""


def test_commit_uses_current_time_so_expired_concern_is_not_resurrected(tmp_path, monkeypatch):
    from memory import user_profile as up_mod

    chars = {"主人": {"档案名": "阿明"}, "猫娘": {"小天": {}}}
    store = _make_store(tmp_path, characters=chars)
    n_facts = max(5, USER_PROFILE_COLD_START_MIN_EVIDENCE)
    _write_char_json(tmp_path, "小天", "persona.json", {
        "master": {
            "facts": [{"id": f"p{i}", "text": f"测试日常事实条目{i}"} for i in range(n_facts)]
        }
    })
    ev, _, _, _ = store._collect_private_evidence_with_state(characters_data=chars)
    skey = ev[0]["source_key"]

    clock = [_T0]
    monkeypatch.setattr(up_mod, "_now", lambda: clock[0])

    # 1. Incremental commit must read with commit-time clock so expired concern is pruned.
    prof = store.load_profile(now=_T0)
    prof["active_concerns"].append({
        "id": "con_expiring",
        "text": "快到期的临期关注事项",
        "ttl_days": 3,
        "expires_at": _T0 + 2.0,
        "evidence_ids": ["ev_1"],
        "source_keys": [skey],
        "updated_at": _T0 - 100.0,
    })
    with open(store.profile_path, "w", encoding="utf-8") as f:
        json.dump(prof, f, ensure_ascii=False)

    async def slow_inc_model(prompt: str, *, should_call_model=None):
        clock[0] = _T0 + 10.0
        return (
            [{
                "op": "refine",
                "section": "active_concerns",
                "target_id": "con_expiring",
                "text": "企图续命的关注事项",
                "ttl_days": 7,
                "evidence_ids": ["ev_1"],
            }],
            False,
        )

    monkeypatch.setattr(store, "_acall_incremental_model", slow_inc_model)
    res = asyncio.run(store.amaintain_incremental(characters_data=chars))
    assert res["saved"] is True
    assert res["refined"] == 0
    assert res["rejected"] == 1
    assert store.load_profile(now=_T0 + 10.0)["active_concerns"] == []

    # 2. Weekly calibration commit must likewise use commit-time clock.
    t_week = _T0 + (USER_PROFILE_WEEKLY_INTERVAL_DAYS + 1) * _DAY
    clock[0] = t_week
    prof_w = store.load_profile(now=t_week)
    prof_w["active_concerns"].append({
        "id": "con_weekly_expiring",
        "text": "周校准期间到期的关注事项",
        "ttl_days": 3,
        "expires_at": t_week + 2.0,
        "evidence_ids": ["ev_1"],
        "source_keys": [skey],
        "updated_at": t_week - 100.0,
    })
    with open(store.profile_path, "w", encoding="utf-8") as f:
        json.dump(prof_w, f, ensure_ascii=False)

    async def slow_weekly_model(prompt: str, *, should_call_model=None):
        clock[0] = t_week + 10.0
        return [{
            "op": "refine",
            "section": "active_concerns",
            "target_id": "con_weekly_expiring",
            "text": "周校准企图续命的关注事项",
            "ttl_days": 7,
            "evidence_ids": ["ev_1"],
        }]

    monkeypatch.setattr(store, "_acall_weekly_model", slow_weekly_model)
    res_w = asyncio.run(store.amaintain_weekly(characters_data=chars))
    assert res_w["saved"] is True
    assert res_w["refined"] == 0
    assert res_w["rejected"] == 1
    assert store.load_profile(now=t_week + 10.0)["active_concerns"] == []


def test_idle_maintenance_dispatch_gate_rechecks_fence_after_powerful_memory(monkeypatch):
    from app.memory_server import evidence_loops, gates, runtime
    from utils import cloudsave_runtime

    fenced = [False]
    gate_results: list[bool] = []

    async def flip_fence_during_powerful_check():
        # Cloudsave maintenance starts during the async powerful-memory config read.
        fenced[0] = True
        return True

    async def fake_inc(*, should_call_model=None):
        assert should_call_model is not None
        gate_results.append(await should_call_model())
        return {"skipped": "test"}

    monkeypatch.setattr(runtime, "_memory_storage_blocked_after_init", False)
    monkeypatch.setattr(
        runtime,
        "user_profile_store",
        SimpleNamespace(amaintain_incremental=fake_inc, amaintain_weekly=AsyncMock()),
    )
    monkeypatch.setattr(gates, "_is_idle", lambda: True)
    monkeypatch.setattr(gates, "_ais_powerful_memory_enabled", flip_fence_during_powerful_check)
    monkeypatch.setattr(evidence_loops, "_last_user_profile_idle_check_mono", None)
    monkeypatch.setattr(cloudsave_runtime, "is_write_fence_active", lambda cm: fenced[0])

    # Entry gate sees fenced flip during powerful_memory check and exits before invoking store.
    asyncio.run(evidence_loops._maintain_shared_user_profile())
    assert gate_results == []

    # Now allow entry (fence off at entry), then flip fence during dispatch gate's powerful_memory read.
    calls = [0]

    async def flip_on_second_call():
        calls[0] += 1
        if calls[0] >= 2:
            fenced[0] = True
        return True

    fenced[0] = False
    monkeypatch.setattr(gates, "_ais_powerful_memory_enabled", flip_on_second_call)
    monkeypatch.setattr(evidence_loops, "_last_user_profile_idle_check_mono", None)
    asyncio.run(evidence_loops._maintain_shared_user_profile())
    assert gate_results == [False]


def test_proactive_new_dialog_omits_shared_profile_and_phase2_revalidates_both_slices(
    tmp_path, monkeypatch,
):
    import inspect
    from app.memory_server import routes, runtime
    from main_logic.proactive_chat import service as proactive_service

    chars = {"主人": {"档案名": "阿明"}, "猫娘": {"小天": {"share_user_profile": True}}}
    store = _make_store(tmp_path, characters=chars)
    _write_char_json(tmp_path, "小天", "persona.json", {
        "master": {"facts": [{"id": "p1", "text": "在北京做后端研发"}]},
    })
    ev, _, _, _ = store._collect_private_evidence_with_state(characters_data=chars)
    skey = ev[0]["source_key"]
    prof = store.load_profile(now=_T0)
    prof["identity"].append({
        "id": "id_1",
        "text": "后端研发工程师",
        "confidence": 0.9,
        "evidence_ids": ["ev_1"],
        "source_keys": [skey],
        "updated_at": _T0,
    })
    prof["activity_rhythm"] = {
        "weekday_hours": [0] * 20 + [5, 5, 2, 0],
        "weekend_hours": [0] * 24,
        "total_samples": 12,
        "last_recorded_at": _T0,
    }
    with open(store.profile_path, "w", encoding="utf-8") as f:
        json.dump(prof, f, ensure_ascii=False)

    monkeypatch.setattr(runtime, "user_profile_store", store)

    # 1. Phase 2 helper requests include_dialog=1 and returns BOTH dialog and rhythm slices.
    seen_params: list[dict] = []

    async def fake_get(url, params=None, timeout=None):
        seen_params.append(dict(params or {}))
        include_dialog = (params or {}).get("include_dialog", "1") != "0"
        body = await routes.api_user_profile(
            "小天",
            lang=(params or {}).get("lang"),
            include_dialog=include_dialog,
        )
        return SimpleNamespace(status_code=200, json=lambda: body)

    monkeypatch.setattr(
        "utils.internal_http_client.get_internal_http_client",
        lambda: SimpleNamespace(get=fake_get),
    )

    dialog_on, p2_on = asyncio.run(
        proactive_service._fetch_proactive_phase2_user_profile_slices("小天", "zh")
    )
    assert seen_params[-1]["include_dialog"] == "1"
    assert "后端研发工程师" in dialog_on
    assert "晚间 (18:00-24:00)" in p2_on

    # 2. If character opts out during Phase 1, Phase 2 revalidation clears BOTH slices.
    chars["猫娘"]["小天"]["share_user_profile"] = False
    dialog_off, p2_off = asyncio.run(
        proactive_service._fetch_proactive_phase2_user_profile_slices("小天", "zh")
    )
    assert dialog_off == ""
    assert p2_off == ""

    # 3. /new_dialog endpoint forwards include_user_profile cleanly (default True, False for proactive).
    forwarded: list[bool] = []

    async def fake_inner_new_dialog(
        character_name, language=None, render_language=None, *, include_user_profile=True,
    ):
        forwarded.append(include_user_profile)
        return "ok"

    monkeypatch.setattr(routes, "_new_dialog", fake_inner_new_dialog)
    asyncio.run(routes.new_dialog("小天"))
    asyncio.run(routes.new_dialog("小天", include_user_profile=False))
    assert forwarded == [True, False]

    # 4. handle_proactive_chat safely defaults None locale params when passing
    # include_user_profile=0 to /new_dialog and refreshes Phase 2 dual slices.
    assert proactive_service._new_dialog_locale_params(
        {},
        SimpleNamespace(user_language=None),
    ) is None
    src = inspect.getsource(proactive_service.handle_proactive_chat)
    assert "_new_dialog_locale_params(command, mgr) or {}" in src
    assert '"include_user_profile": "0"' in src
    assert "_fetch_proactive_phase2_user_profile_slices(" in src
    assert "inner_thoughts=phase2_inner_thoughts" in src


