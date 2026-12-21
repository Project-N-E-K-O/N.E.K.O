# -*- coding: utf-8 -*-
"""Unit tests for persona conflict natural clarification (needs_confirm loop).

Covers:
1. Prompt contracts (8 locales, zh-TW script, anti-objectifying terms).
2. Persona arbitration -> needs_confirm transition, fail-closed downgrades
   (scoped domains, non-private entities, speaker trust override, truncation,
   missing/suppressed old text, already-landed new text), and skipping in
   subsequent resolve_corrections batches.
3. Read-only due selection, three-tier pacing (character-wide 6h ask cooldown,
   per-item 24h re-ask cooldown, short 2h [PASS] cooldown, preserved across
   max-asks settlement), max 2 asks, TTL expiry, auto-skip on live resolution,
   and pruning.
4. /followup_topics & /record_surfaced API contract and idle maintenance filter.
5. Proactive topic-hook rendering, reminiscence suppression retention,
   CommitmentOffer tracking (including [PASS] cooldown and delivery retry),
   and backward compatibility when no clarification is present.
"""
from __future__ import annotations

import asyncio
import json
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from config import (
    PERSONA_CLARIFICATION_ITEM_COOLDOWN_HOURS,
    PERSONA_CLARIFICATION_MAX_ASKS,
    PERSONA_CLARIFICATION_PASS_COOLDOWN_HOURS,
    PERSONA_CLARIFICATION_SURFACE_COOLDOWN_HOURS,
    PERSONA_CLARIFICATION_TEXT_MAX_TOKENS,
    PERSONA_CLARIFICATION_TTL_DAYS,
)
from config.prompts.prompts_visit import find_visit_forbidden_terms
from memory.persona import PersonaManager
from memory.persona.corrections import is_clarification_pending
from utils.tokenize import count_tokens

_NAME = "小天"
_T0 = 1_800_000_000.0
_HOUR = 3600.0
_DAY = 86400.0
_LOCALES = ("zh", "zh-TW", "en", "ja", "ko", "ru", "es", "pt")


def _make_pm(tmp_path) -> PersonaManager:
    pm = PersonaManager()
    pm._config_manager = SimpleNamespace(
        memory_dir=str(tmp_path),
        load_root_state=lambda: {},
        aget_model_api_config=AsyncMock(
            return_value={"model": "m", "base_url": "http://127.0.0.1:1", "api_key": "k"},
        ),
        aget_character_data=AsyncMock(
            return_value=(None, None, None, None, {"human": "阿明"}, None, None, None, None),
        ),
    )
    return pm


def _write_persona(tmp_path, name: str, sections: dict) -> None:
    char_dir = os.path.join(str(tmp_path), name)
    os.makedirs(char_dir, exist_ok=True)
    with open(os.path.join(char_dir, "persona.json"), "w", encoding="utf-8") as f:
        json.dump(sections, f, ensure_ascii=False, indent=2)


def _write_corrections(tmp_path, name: str, rows: list[dict]) -> None:
    char_dir = os.path.join(str(tmp_path), name)
    os.makedirs(char_dir, exist_ok=True)
    with open(os.path.join(char_dir, "persona_corrections.json"), "w", encoding="utf-8") as f:
        json.dump(rows, f, ensure_ascii=False, indent=2)


def _read_corrections(tmp_path, name: str) -> list[dict]:
    path = os.path.join(str(tmp_path), name, "persona_corrections.json")
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _read_persona(tmp_path, name: str) -> dict:
    path = os.path.join(str(tmp_path), name, "persona.json")
    with open(path, encoding="utf-8") as f:
        return json.load(f)


# ── 1. Prompt tables & i18n contracts ────────────────────────────────


def test_correction_and_clarification_prompts_cover_all_locales_without_forbidden_terms():
    from config.prompts import prompts_activity as pa
    from config.prompts import prompts_memory as pm_prompts

    assert set(pm_prompts.PERSONA_CORRECTION_PROMPT) == set(_LOCALES)
    for lang, prompt in pm_prompts.PERSONA_CORRECTION_PROMPT.items():
        assert "- needs_confirm:" in prompt, lang
        assert find_visit_forbidden_terms(prompt) == [], lang

    assert set(pa.TOPIC_CLARIFICATION_CUE_INTROS) == set(pa.TOPIC_MEMORY_CUE_INTROS)
    assert set(pa.TOPIC_CLARIFICATION_CUE_LABELS) == set(pa.TOPIC_MEMORY_CUE_LABELS)
    for lang, intro in pa.TOPIC_CLARIFICATION_CUE_INTROS.items():
        assert intro.strip(), lang
        assert find_visit_forbidden_terms(intro) == [], lang
    for lang, label in pa.TOPIC_CLARIFICATION_CUE_LABELS.items():
        rendered = label.format(old="喜欢喝美式", new="改喝拿铁")
        assert "喜欢喝美式" in rendered and "改喝拿铁" in rendered, lang
        assert find_visit_forbidden_terms(label) == [], lang

    # Traditional Chinese check for zh-TW templates.
    assert "確認" in pa.TOPIC_CLARIFICATION_CUE_INTROS["zh-TW"]
    assert "確認" in pm_prompts.PERSONA_CORRECTION_PROMPT["zh-TW"]
    for simplified in ("确认", "线索", "说法", "档案"):
        assert simplified not in pa.TOPIC_CLARIFICATION_CUE_INTROS["zh-TW"]
        assert simplified not in pa.TOPIC_CLARIFICATION_CUE_LABELS["zh-TW"]


# ── 2. Arbitration -> needs_confirm & fail-closed guards ─────────────


def test_resolve_corrections_transitions_private_conflict_to_needs_confirm_and_skips_re_arbitration(
    tmp_path, monkeypatch,
):
    pm = _make_pm(tmp_path)
    _write_persona(tmp_path, _NAME, {
        "master": {"facts": [{"id": "p1", "text": "平时不喝咖啡"}]},
        "neko": {"facts": []},
        "relationship": {"facts": []},
    })
    _write_corrections(tmp_path, _NAME, [{
        "correction_id": "corr_001",
        "entity": "master",
        "old_text": "平时不喝咖啡",
        "new_text": "最近每天早上都会喝冰美式",
        "queued_at": "2026-11-01T10:00:00",
    }])

    calls: list[str] = []

    async def fake_thinking(api_config, prompt, **kwargs):
        calls.append(prompt)
        return SimpleNamespace(content=json.dumps([{"index": 0, "action": "needs_confirm"}])), None

    monkeypatch.setattr("memory.thinking_llm.ainvoke_thinking", fake_thinking)

    resolved = asyncio.run(pm.resolve_corrections(_NAME))
    assert resolved == 1
    assert len(calls) == 1

    # Persona stays untouched; queue row transitions in-place to needs_confirm.
    persona = _read_persona(tmp_path, _NAME)
    assert [e["text"] for e in persona["master"]["facts"]] == ["平时不喝咖啡"]
    rows = _read_corrections(tmp_path, _NAME)
    assert len(rows) == 1
    assert rows[0]["correction_id"] == "corr_001"
    assert rows[0]["status"] == "needs_confirm"
    assert rows[0]["clarification_ask_count"] == 0
    assert rows[0]["clarification_last_surfaced_at"] is None
    assert is_clarification_pending(rows[0])

    # Subsequent resolve_corrections skips needs_confirm rows with 0 LLM calls.
    resolved_again = asyncio.run(pm.resolve_corrections(_NAME))
    assert resolved_again == 0
    assert len(calls) == 1


@pytest.mark.parametrize(
    "case",
    ["scoped", "neko_entity", "old_missing", "new_already_live", "truncated", "old_live_and_retired", "reopened"],
)
def test_needs_confirm_fails_closed_for_disallowed_cases(tmp_path, case):
    pm = _make_pm(tmp_path)
    if case == "scoped":
        from memory.scopes import MemorySubject

        subj = MemorySubject.group_chat("qq", "42")
        entity = subj.persona_section_key
        persona = {
            entity: {
                **subj.as_entry_fields(),
                "entity": subj.kind,
                "facts": [{
                    "id": "g1",
                    "text": "群里每周五开黑",
                    **subj.as_entry_fields(),
                }],
            },
        }
        row = {
            "id": "corr_scoped",
            "entity": entity,
            **subj.as_entry_fields(),
            "old_text": "群里每周五开黑",
            "new_text": "群里改成周六开黑",
        }
    elif case == "neko_entity":
        entity = "neko"
        persona = {"neko": {"facts": [{"id": "n1", "text": "喜欢听雨声"}]}}
        row = {
            "id": "corr_neko",
            "entity": "neko",
            "old_text": "喜欢听雨声",
            "new_text": "讨厌下雨天",
        }
    elif case == "old_missing":
        entity = "master"
        persona = {"master": {"facts": [{"id": "m1", "text": "喜欢看电影"}]}}
        row = {
            "id": "corr_missing",
            "entity": "master",
            "old_text": "平时不喝咖啡",
            "new_text": "每天喝拿铁",
        }
    elif case == "new_already_live":
        entity = "master"
        persona = {
            "master": {
                "facts": [
                    {"id": "m1", "text": "平时不喝咖啡"},
                    {"id": "m2", "text": "每天喝拿铁"},
                ],
            },
        }
        row = {
            "id": "corr_live",
            "entity": "master",
            "old_text": "平时不喝咖啡",
            "new_text": "每天喝拿铁",
        }
    elif case == "reopened":
        entity = "master"
        persona = {"master": {"facts": [{"id": "m1", "text": "住在北京"}]}}
        row = {
            "id": "corr_reopened",
            "entity": "master",
            "old_text": "住在北京",
            "new_text": "住在上海",
            "clarification_reopened": True,
        }
    elif case == "old_live_and_retired":
        from memory.introspection import PERMANENT_SUPPRESSION_KEY, build_permanent_suppression

        entity = "master"
        persona = {
            "master": {
                "facts": [
                    {
                        "id": "m_ret",
                        "text": "喜欢喝咖啡",
                        PERMANENT_SUPPRESSION_KEY: build_permanent_suppression(
                            "stale", "2026-10-01T00:00:00", issue="stale",
                        ),
                    },
                    {"id": "m_live", "text": "喜欢喝咖啡"},
                ],
            },
        }
        row = {
            "id": "corr_live_and_retired",
            "entity": "master",
            "old_text": "喜欢喝咖啡",
            "new_text": "讨厌喝咖啡",
        }
    else:  # truncated
        entity = "master"
        persona = {"master": {"facts": [{"id": "m1", "text": "平时不喝咖啡"}]}}
        row = {
            "id": "corr_trunc",
            "entity": "master",
            "old_text": "平时不喝咖啡",
            "new_text": "每天喝拿铁",
        }

    _write_persona(tmp_path, _NAME, persona)
    _write_corrections(tmp_path, _NAME, [row])

    resolved = asyncio.run(pm._apply_correction_results(
        _NAME,
        [row],
        {0},
        [{"index": 0, "action": "needs_confirm"}],
        truncated_indices={0} if case == "truncated" else None,
    ))
    assert resolved == 1
    assert _read_corrections(tmp_path, _NAME) == []
    assert pm.get_due_clarification(_NAME, now=_T0) is None

    with open(os.path.join(str(tmp_path), _NAME, "persona.json"), encoding="utf-8") as f:
        updated_persona = json.load(f)
    texts = [
        f["text"] if isinstance(f, dict) else str(f)
        for f in updated_persona[entity]["facts"]
    ]
    if case in ("scoped", "neko_entity", "truncated", "old_live_and_retired"):
        # Disallowed domains/states with a live contradicting old claim fail closed to keep_old.
        assert row["old_text"] in texts
        assert row["new_text"] not in texts
    elif case == "reopened":
        # Fresh confirmation reopened row converges cleanly to keep_new without keeping both.
        assert row["new_text"] in texts
        assert row["old_text"] not in texts
    elif case == "old_missing":
        # No live contradicting old claim -> safe to keep_both (add new_text).
        assert row["new_text"] in texts
    elif case == "new_already_live":
        # Both live claims already existed before arbitration -> both must survive.
        assert row["old_text"] in texts
        assert row["new_text"] in texts


def test_speaker_trust_override_beats_needs_confirm(tmp_path):
    pm = _make_pm(tmp_path)
    _write_persona(tmp_path, _NAME, {
        "master": {
            "facts": [{
                "id": "m1",
                "text": "喜欢喝咖啡",
                "speaker_id": "qq:u_high",
                "speaker_trust": 0.9,
            }],
        },
    })
    row = {
        "correction_id": "corr_trust",
        "entity": "master",
        "old_text": "喜欢喝咖啡",
        "new_text": "不喜欢喝咖啡",
        "old_speaker_id": "qq:u_high",
        "old_speaker_trust": 0.9,
        "new_speaker_id": "qq:u_low",
        "new_speaker_trust": 0.1,
    }
    _write_corrections(tmp_path, _NAME, [row])

    resolved = asyncio.run(pm._apply_correction_results(
        _NAME, [row], {0}, [{"index": 0, "action": "needs_confirm"}],
    ))
    assert resolved == 1
    assert _read_corrections(tmp_path, _NAME) == []
    # High-trust old claim won via trust override instead of queueing clarification.
    assert [e["text"] for e in _read_persona(tmp_path, _NAME)["master"]["facts"]] == ["喜欢喝咖啡"]


def test_manual_resolution_still_works_on_needs_confirm_row(tmp_path):
    pm = _make_pm(tmp_path)
    _write_persona(tmp_path, _NAME, {
        "master": {"facts": [{"id": "m1", "text": "不吃香菜"}]},
    })
    _write_corrections(tmp_path, _NAME, [{
        "correction_id": "clr_manual",
        "entity": "master",
        "old_text": "不吃香菜",
        "new_text": "最近开始吃香菜了",
        "status": "needs_confirm",
        "clarification_marked_at": _T0,
        "clarification_ask_count": 1,
        "clarification_last_surfaced_at": _T0 + _HOUR,
    }])

    res = asyncio.run(pm.aresolve_correction_manual(
        _NAME, None, "keep_new", correction_id="clr_manual",
    ))
    assert res["remaining_corrections"] == 0
    assert [e["text"] for e in _read_persona(tmp_path, _NAME)["master"]["facts"]] == ["最近开始吃香菜了"]
    assert _read_corrections(tmp_path, _NAME) == []


# ── 3. Cooldown, max asks, TTL, auto-settlement, read-only safety ────


def test_get_due_clarification_never_creates_missing_character_directory(tmp_path):
    pm = _make_pm(tmp_path)
    assert pm.get_due_clarification("ghost_char", now=_T0) is None
    assert not os.path.exists(os.path.join(str(tmp_path), "ghost_char"))


def test_clarification_character_cooldown_max_asks_and_pruning(tmp_path):
    pm = _make_pm(tmp_path)
    _write_persona(tmp_path, _NAME, {
        "master": {
            "facts": [
                {"id": "m1", "text": "不喝咖啡"},
                {"id": "m2", "text": "养了一只蓝猫"},
            ],
        },
    })
    _write_corrections(tmp_path, _NAME, [
        {
            "id": "clr_1",
            "entity": "master",
            "old_text": "不喝咖啡",
            "new_text": "每天喝拿铁",
            "status": "needs_confirm",
            "clarification_marked_at": _T0,
            "clarification_ask_count": 0,
            "clarification_last_surfaced_at": None,
        },
        {
            "id": "clr_2",
            "entity": "master",
            "old_text": "养了一只蓝猫",
            "new_text": "养了一只橘猫",
            "status": "needs_confirm",
            "clarification_marked_at": _T0 + 60,
            "clarification_ask_count": 0,
            "clarification_last_surfaced_at": None,
        },
    ])

    char_cooldown = PERSONA_CLARIFICATION_SURFACE_COOLDOWN_HOURS * _HOUR
    item_cooldown = PERSONA_CLARIFICATION_ITEM_COOLDOWN_HOURS * _HOUR
    assert PERSONA_CLARIFICATION_SURFACE_COOLDOWN_HOURS == 6
    assert PERSONA_CLARIFICATION_ITEM_COOLDOWN_HOURS == 24
    assert PERSONA_CLARIFICATION_PASS_COOLDOWN_HOURS == 2
    assert PERSONA_CLARIFICATION_MAX_ASKS == 2

    # FIFO oldest first.
    t1 = _T0 + 120
    first = pm.get_due_clarification(_NAME, now=t1)
    assert first == {
        "id": "clr_1",
        "old_text": "不喝咖啡",
        "new_text": "每天喝拿铁",
        "entity": "master",
    }

    # Ask #1 starts character-wide 6h cooldown (clr_2 is also held back).
    assert asyncio.run(pm.amark_clarification_surfaced(_NAME, ["clr_1"], now=t1)) == ["clr_1"]
    assert pm.get_due_clarification(_NAME, now=t1 + char_cooldown - 60) is None

    # After 6h character cooldown, clr_1 is still inside its 24h per-item
    # cooldown, so a *different* pending item (clr_2) can surface right away.
    assert pm.get_due_clarification(_NAME, now=t1 + char_cooldown + 60)["id"] == "clr_2"

    # After 24h per-item cooldown (with clr_2 still unasked), clr_1 (oldest FIFO)
    # becomes due for its 2nd (final) ask.
    t2 = t1 + item_cooldown + 60
    assert pm.get_due_clarification(_NAME, now=t2)["id"] == "clr_1"
    assert asyncio.run(pm.amark_clarification_surfaced(_NAME, ["clr_1"], now=t2)) == ["clr_1"]

    # Even though clr_1 reached max asks, it stays on disk during its final 6h
    # character-wide cooldown so clr_2 is still paced by the character-wide limit.
    assert pm.get_due_clarification(_NAME, now=t2 + _HOUR) is None
    assert asyncio.run(pm.aprune_settled_clarifications(_NAME, now=t2 + _HOUR)) == 0

    # Once the 6h character-wide cooldown ends, clr_2 becomes due and clr_1 can be pruned.
    t3 = t2 + char_cooldown + 60
    assert pm.get_due_clarification(_NAME, now=t3)["id"] == "clr_2"
    assert asyncio.run(pm.aprune_settled_clarifications(_NAME, now=t3)) == 1
    assert [row["id"] for row in _read_corrections(tmp_path, _NAME)] == ["clr_2"]


def test_clarification_auto_skips_when_expired_or_resolved_in_persona_and_truncates(tmp_path):
    pm = _make_pm(tmp_path)
    long_old = "平时特别喜欢在周末去城东那家老字号书店看建筑杂志和喝手冲" * 6
    long_new = "最近改成了周末在家里研究胶片摄影和冲洗黑白照片" * 6
    _write_persona(tmp_path, _NAME, {
        "master": {
            "facts": [
                {"id": "m1", "text": "不吃辣"},
                {"id": "m2", "text": "超爱吃麻辣火锅"},
                {"id": "m3", "text": long_old},
            ],
        },
    })
    _write_corrections(tmp_path, _NAME, [
        {
            # Already resolved because new_text is live in persona.
            "id": "clr_resolved",
            "entity": "master",
            "old_text": "不吃辣",
            "new_text": "超爱吃麻辣火锅",
            "status": "needs_confirm",
            "clarification_marked_at": _T0,
            "clarification_ask_count": 0,
            "clarification_last_surfaced_at": None,
        },
        {
            # Expired beyond TTL.
            "id": "clr_expired",
            "entity": "master",
            "old_text": long_old,
            "new_text": "改去图书馆",
            "status": "needs_confirm",
            "clarification_marked_at": _T0 - (PERSONA_CLARIFICATION_TTL_DAYS + 1) * _DAY,
            "clarification_ask_count": 0,
            "clarification_last_surfaced_at": None,
        },
        {
            # Active, very long texts get token-capped.
            "id": "clr_long",
            "entity": "master",
            "old_text": long_old,
            "new_text": long_new,
            "status": "needs_confirm",
            "clarification_marked_at": _T0 + 10,
            "clarification_ask_count": 0,
            "clarification_last_surfaced_at": None,
        },
    ])

    due = pm.get_due_clarification(_NAME, now=_T0 + _HOUR)
    assert due is not None and due["id"] == "clr_long"
    assert count_tokens(due["old_text"]) <= PERSONA_CLARIFICATION_TEXT_MAX_TOKENS
    assert count_tokens(due["new_text"]) <= PERSONA_CLARIFICATION_TEXT_MAX_TOKENS

    pruned = asyncio.run(pm.aprune_settled_clarifications(_NAME, now=_T0 + _HOUR))
    assert pruned == 2
    assert [row["id"] for row in _read_corrections(tmp_path, _NAME)] == ["clr_long"]


# ── 4. Memory server API contract ────────────────────────────────────


def test_followup_topics_and_record_surfaced_carry_clarification(tmp_path, monkeypatch):
    from app.memory_server import routes, runtime
    from memory.persona import corrections as corrections_mod
    from tests.fake_clock import patch_module_clock

    # Pin clock inside TTL window so this API test never drifts with wall-clock time.
    patch_module_clock(monkeypatch, corrections_mod, time=lambda: _T0 + _HOUR)

    pm = _make_pm(tmp_path)
    _write_persona(tmp_path, _NAME, {
        "master": {"facts": [{"id": "m1", "text": "平时不喝咖啡"}]},
    })
    _write_corrections(tmp_path, _NAME, [{
        "id": "clr_api_1",
        "entity": "master",
        "old_text": "平时不喝咖啡",
        "new_text": "最近每天喝美式",
        "status": "needs_confirm",
        "clarification_marked_at": _T0,
        "clarification_ask_count": 0,
        "clarification_last_surfaced_at": None,
    }])

    reflections = SimpleNamespace(
        aget_followup_topics=AsyncMock(return_value=[]),
        arecord_surfaced=AsyncMock(),
    )
    monkeypatch.setattr(runtime, "reflection_engine", reflections)
    monkeypatch.setattr(runtime, "pinned_fact_store", None)
    monkeypatch.setattr(runtime, "persona_manager", pm)

    body = asyncio.run(routes.api_followup_topics(_NAME))
    assert body["topics"] == []
    assert body["commitment"] is None
    assert body["clarification"] == {
        "id": "clr_api_1",
        "old_text": "平时不喝咖啡",
        "new_text": "最近每天喝美式",
        "entity": "master",
    }

    req = SimpleNamespace(json=AsyncMock(return_value={
        "reflection_ids": [],
        "commitment_ids": [],
        "clarification_ids": ["clr_api_1"],
    }))
    rec = asyncio.run(routes.api_record_surfaced(req, _NAME))
    assert rec == {"ok": True, "clarifications_recorded": True}
    reflections.arecord_surfaced.assert_not_awaited()

    # Now inside 24h cooldown.
    assert asyncio.run(routes.api_followup_topics(_NAME))["clarification"] is None

    # Unknown id reports False.
    req_missing = SimpleNamespace(json=AsyncMock(return_value={
        "clarification_ids": ["clr_gone"],
    }))
    assert asyncio.run(routes.api_record_surfaced(req_missing, _NAME)) == {
        "ok": True,
        "clarifications_recorded": False,
    }


# ── 5. Topic hooks, reminiscence suppression & CommitmentOffer ───────


def test_topic_hook_prompt_orders_commitment_clarification_then_memories():
    from config.prompts.prompts_activity import (
        TOPIC_CLARIFICATION_CUE_INTROS,
        TOPIC_COMMITMENT_CUE_INTROS,
        TOPIC_MEMORY_CUE_INTROS,
    )
    from main_logic.proactive_chat.service import (
        _drop_reminiscence_cues,
        _offered_clarification_ids,
        _render_followup_topic_hooks,
    )

    commitment = {"id": "pin_1", "text": "明天提醒带伞", "due": "2026-11-03"}
    clarification = {"id": "clr_1", "old_text": "不喝咖啡", "new_text": "每天喝美式"}
    topics = [{"id": "ref_1", "text": "之前聊过的那家书店"}]

    prompt, ref_ids = _render_followup_topic_hooks(
        "zh", topics, commitment=commitment, clarification=clarification,
    )
    assert (
        prompt.index(TOPIC_COMMITMENT_CUE_INTROS["zh"])
        < prompt.index(TOPIC_CLARIFICATION_CUE_INTROS["zh"])
        < prompt.index(TOPIC_MEMORY_CUE_INTROS["zh"])
    )
    assert "不喝咖啡" in prompt and "每天喝美式" in prompt
    assert ref_ids == ["ref_1"]
    assert _offered_clarification_ids(clarification) == ["clr_1"]
    assert _offered_clarification_ids({"id": "clr_same", "old_text": "一样", "new_text": "一样"}) == []

    # Reminiscence suppression drops old reflections while keeping clarification.
    kept_prompt, kept_refs, kept_commitments = _drop_reminiscence_cues(
        _NAME,
        "zh",
        None,
        [],
        clarification=clarification,
        clarification_ids=["clr_1"],
    )
    assert TOPIC_CLARIFICATION_CUE_INTROS["zh"] in kept_prompt
    assert TOPIC_MEMORY_CUE_INTROS["zh"] not in kept_prompt
    assert (kept_refs, kept_commitments) == ([], [])


def test_commitment_offer_records_clarifications_on_reply_and_falls_back_to_delivery(monkeypatch):
    from main_logic.proactive_chat import delivery as proactive_delivery
    from main_logic.proactive_chat.delivery import CommittedDelivery, _record_committed_delivery

    # 1. Partial failure: commitment lands, clarification fails -> stays unrecorded.
    post = AsyncMock(return_value=SimpleNamespace(
        status_code=200,
        json=lambda: {"ok": True, "commitments_recorded": True, "clarifications_recorded": False},
    ))
    monkeypatch.setattr(
        proactive_delivery, "_get_internal_http_client", lambda: SimpleNamespace(post=post),
    )

    offer = proactive_delivery.CommitmentOffer(
        _NAME, ["pin_1"], clarification_ids=["clr_1"], memory_server_port=1,
    )
    asyncio.run(offer.record_if_offered())
    post.assert_not_awaited()

    offer.mark_model_replied()
    asyncio.run(offer.record_if_offered())
    assert post.await_args.kwargs["json"] == {
        "reflection_ids": [],
        "commitment_ids": ["pin_1"],
        "clarification_ids": ["clr_1"],
        "clarification_count_ask": False,
    }
    assert offer.unrecorded_ids == []
    assert offer.unrecorded_clarification_ids == ["clr_1"]

    # 2. Delivery fallback posts unrecorded clarification_ids without decaying reminiscence.
    for name in (
        "_record_proactive_chat",
        "_record_proactive_material",
        "_mini_game_invite_count_post_response_chat",
    ):
        monkeypatch.setattr(proactive_delivery, name, lambda *a, **k: None)
    monkeypatch.setattr(proactive_delivery, "_increment_proactive_chat_total", AsyncMock())
    reminiscence = []
    monkeypatch.setattr(proactive_delivery, "_record_reminiscence_usage", reminiscence.append)
    post.reset_mock()
    delivery = CommittedDelivery(
        turn_id="t",
        primary_channel="chat",
        source_links=[],
        delivered_tag="CHAT",
        delivered_music_link=None,
        is_music_used=False,
        action_note="",
        vision_screenshot_b64=None,
    )
    asyncio.run(_record_committed_delivery(
        mgr=SimpleNamespace(current_speech_id="t"),
        delivery=delivery,
        character_name=_NAME,
        response_text="对了，你最近是不是开始喝美式啦？",
        source_tag="CHAT",
        active_channels=[],
        has_unfinished_thread=False,
        surfaced_reflection_ids=[],
        surfaced_commitment_ids=offer.unrecorded_ids,
        surfaced_clarification_ids=offer.unrecorded_clarification_ids,
        selected_web_link=None,
        selected_web_topic_key=None,
        web_parsed=None,
        selected_music_link=None,
        selected_music_topic_key=None,
        selected_meme_link=None,
        selected_meme_topic_key=None,
        meme_content=None,
    ))
    assert reminiscence == []
    [call] = post.await_args_list
    assert call.kwargs["json"] == {
        "reflection_ids": [],
        "commitment_ids": [],
        "clarification_ids": ["clr_1"],
    }


def test_idle_maintenance_skips_arbitration_for_needs_confirm_only_and_prunes(
    tmp_path, monkeypatch,
):
    from app.memory_server import evidence_loops, gates, runtime

    class _Stop(BaseException):
        pass

    sleeps = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) > 1:
            raise _Stop

    pm = _make_pm(tmp_path)
    pm.aload_pending_corrections = AsyncMock(return_value=[{
        "id": "clr_only",
        "entity": "master",
        "old_text": "不喝咖啡",
        "new_text": "每天喝拿铁",
        "status": "needs_confirm",
        "clarification_marked_at": _T0,
    }])
    pm.aprune_settled_clarifications = AsyncMock(return_value=1)

    resolve_mock = AsyncMock(return_value=0)
    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(gates, "_is_idle", lambda: True)
    monkeypatch.setattr(gates, "_ais_powerful_memory_enabled", AsyncMock(return_value=True))
    monkeypatch.setattr(
        runtime,
        "_config_manager",
        SimpleNamespace(aload_characters=AsyncMock(return_value={"猫娘": {_NAME: {}}})),
    )
    monkeypatch.setattr(runtime, "persona_manager", pm)
    monkeypatch.setattr(
        runtime,
        "recent_history_manager",
        SimpleNamespace(aget_recent_history=AsyncMock(return_value=[]), compress_threshold=20),
    )
    monkeypatch.setattr(evidence_loops, "_resolve_persona_corrections_with_language", resolve_mock)
    monkeypatch.setattr(evidence_loops, "_spawn_review_with_character_language", AsyncMock())
    monkeypatch.setattr(evidence_loops, "_review_pinned_facts", AsyncMock(return_value={}))
    monkeypatch.setattr(
        "app.memory_server.legacy_dedup.run", AsyncMock(return_value={}),
    )

    with pytest.raises(_Stop):
        asyncio.run(evidence_loops._periodic_idle_maintenance_loop())

    resolve_mock.assert_not_awaited()
    pm.aprune_settled_clarifications.assert_awaited_once_with(_NAME)


def test_messenger_prompt_includes_clarification_cue_via_memory_context():
    from main_logic.proactive_chat.generation import Phase2PromptContext
    from main_logic.proactive_chat.messenger import build_messenger_prompt_text
    from main_logic.proactive_chat.service import _render_followup_topic_hooks

    clarification = {
        "id": "clr_msg_1",
        "old_text": "不喝咖啡",
        "new_text": "最近每天喝美式",
    }
    cue_prompt, ref_ids = _render_followup_topic_hooks(
        "zh", [], clarification=clarification,
    )
    assert ref_ids == []
    assert "不喝咖啡" in cue_prompt and "最近每天喝美式" in cue_prompt

    ctx = Phase2PromptContext(
        music_playing_hint="",
        character_prompt="你是小天。",
        inner_thoughts="",
        state_section="",
        memory_context="之前的聊天记录\n" + cue_prompt,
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
        human_text="开始主动搭话检查",
        privacy_mode=True,
    )
    assert "不喝咖啡" in rendered and "最近每天喝美式" in rendered


# ── 6. Codex review regressions ──────────────────────────────────────


def test_requeueing_same_pair_reopens_needs_confirm_row_and_prevents_loop(tmp_path):
    pm = _make_pm(tmp_path)
    _write_persona(tmp_path, _NAME, {
        "master": {"facts": [{"id": "m1", "text": "平时不喝咖啡"}]},
    })
    _write_corrections(tmp_path, _NAME, [{
        "correction_id": "clr_reopen",
        "entity": "master",
        "old_text": "平时不喝咖啡",
        "new_text": "最近每天喝美式",
        "status": "needs_confirm",
        "clarification_marked_at": _T0,
        "clarification_ask_count": 1,
        "clarification_last_surfaced_at": _T0 + _HOUR,
    }])

    # Fresh confirming evidence re-enqueues the same pair -> row reopens.
    asyncio.run(pm._aqueue_correction(_NAME, "平时不喝咖啡", "最近每天喝美式", "master"))
    rows = _read_corrections(tmp_path, _NAME)
    assert len(rows) == 1
    assert not is_clarification_pending(rows[0])
    assert rows[0]["clarification_reopened"] is True
    assert "clarification_ask_count" not in rows[0]

    # Even if arbitration hesitates and returns needs_confirm again, a reopened
    # row never loops back into clarification.
    resolved = asyncio.run(pm._apply_correction_results(
        _NAME, rows, {0}, [{"index": 0, "action": "needs_confirm"}],
    ))
    assert resolved == 1
    assert _read_corrections(tmp_path, _NAME) == []


def test_surfaced_record_retry_within_cooldown_preserves_ask_count(tmp_path):
    pm = _make_pm(tmp_path)
    _write_persona(tmp_path, _NAME, {
        "master": {"facts": [{"id": "m1", "text": "平时不喝咖啡"}]},
    })
    _write_corrections(tmp_path, _NAME, [{
        "correction_id": "clr_retry",
        "entity": "master",
        "old_text": "平时不喝咖啡",
        "new_text": "最近每天喝美式",
        "status": "needs_confirm",
        "clarification_marked_at": _T0,
        "clarification_ask_count": 0,
        "clarification_last_surfaced_at": None,
    }])

    # First offer records ask #1.
    assert asyncio.run(pm.amark_clarification_surfaced(_NAME, ["clr_retry"], now=_T0 + 10)) == ["clr_retry"]
    # Delivery retry 5 seconds later (simulated lost response) is idempotent.
    assert asyncio.run(pm.amark_clarification_surfaced(_NAME, ["clr_retry"], now=_T0 + 15)) == ["clr_retry"]
    rows = _read_corrections(tmp_path, _NAME)
    assert rows[0]["clarification_ask_count"] == 1
    assert rows[0]["clarification_last_surfaced_at"] == pytest.approx(_T0 + 10)

    # Even after the 6h character-wide cooldown elapses, the same item stays in
    # its 24h per-item cooldown (not offered again, and retries remain idempotent).
    t_after_char = _T0 + 10 + PERSONA_CLARIFICATION_SURFACE_COOLDOWN_HOURS * _HOUR + 60
    assert pm.get_due_clarification(_NAME, now=t_after_char) is None
    assert asyncio.run(pm.amark_clarification_surfaced(_NAME, ["clr_retry"], now=t_after_char)) == ["clr_retry"]
    assert _read_corrections(tmp_path, _NAME)[0]["clarification_ask_count"] == 1

    # After 24h per-item cooldown, the second real offer is eligible!
    t2 = _T0 + 10 + PERSONA_CLARIFICATION_ITEM_COOLDOWN_HOURS * _HOUR + 60
    assert pm.get_due_clarification(_NAME, now=t2)["id"] == "clr_retry"


def test_unrenderable_long_prefix_pair_does_not_block_next_clarification(tmp_path):
    pm = _make_pm(tmp_path)
    shared_prefix = "平时非常喜欢在周末上午去城东那家安静的旧书店里一边看杂志一边喝手冲咖啡" * 5
    long_old = shared_prefix + "并且习惯带笔记本写日记"
    long_new = shared_prefix + "并且习惯听古典黑胶唱片"
    _write_persona(tmp_path, _NAME, {
        "master": {
            "facts": [
                {"id": "m1", "text": long_old},
                {"id": "m2", "text": "养了一只蓝猫"},
            ],
        },
    })
    _write_corrections(tmp_path, _NAME, [
        {
            "correction_id": "clr_long_same_prefix",
            "entity": "master",
            "old_text": long_old,
            "new_text": long_new,
            "status": "needs_confirm",
            "clarification_marked_at": _T0,
            "clarification_ask_count": 0,
            "clarification_last_surfaced_at": None,
        },
        {
            "correction_id": "clr_next_ok",
            "entity": "master",
            "old_text": "养了一只蓝猫",
            "new_text": "养了一只橘猫",
            "status": "needs_confirm",
            "clarification_marked_at": _T0 + 60,
            "clarification_ask_count": 0,
            "clarification_last_surfaced_at": None,
        },
    ])

    due = pm.get_due_clarification(_NAME, now=_T0 + _HOUR)
    assert due is not None and due["id"] == "clr_next_ok"
    assert asyncio.run(pm.aprune_settled_clarifications(_NAME, now=_T0 + _HOUR)) == 1
    assert [row["correction_id"] for row in _read_corrections(tmp_path, _NAME)] == ["clr_next_ok"]


def test_snapshot_recovery_fence_aborts_clarification_selection_and_pruning(tmp_path):
    from memory.long_term_sync import JOURNAL

    pm = _make_pm(tmp_path)
    # Temporary partially applied persona lacks old_text while recovery journal exists.
    _write_persona(tmp_path, _NAME, {"master": {"facts": []}})
    _write_corrections(tmp_path, _NAME, [{
        "correction_id": "clr_recovery",
        "entity": "master",
        "old_text": "平时不喝咖啡",
        "new_text": "最近每天喝美式",
        "status": "needs_confirm",
        "clarification_marked_at": _T0,
        "clarification_ask_count": 0,
        "clarification_last_surfaced_at": None,
    }])
    journal_path = os.path.join(str(tmp_path), _NAME, JOURNAL)
    with open(journal_path, "w", encoding="utf-8") as f:
        json.dump({"state": "pending"}, f)

    # Selection, surfacing mutation, and pruning must all abort without touching the row.
    assert pm.get_due_clarification(_NAME, now=_T0 + _HOUR) is None
    assert asyncio.run(
        pm.amark_clarification_surfaced(_NAME, ["clr_recovery"], count_ask=True, now=_T0 + _HOUR)
    ) == []
    assert asyncio.run(pm.aprune_settled_clarifications(_NAME, now=_T0 + _HOUR)) == 0
    rows_after = _read_corrections(tmp_path, _NAME)
    assert [row["correction_id"] for row in rows_after] == ["clr_recovery"]
    assert rows_after[0]["clarification_ask_count"] == 0


def test_reopening_and_consuming_offered_clarification_preserves_character_cooldown(tmp_path):
    pm = _make_pm(tmp_path)
    _write_persona(tmp_path, _NAME, {
        "master": {
            "facts": [
                {"id": "m1", "text": "平时不喝咖啡"},
                {"id": "m2", "text": "养了一只蓝猫"},
            ],
        },
    })
    _write_corrections(tmp_path, _NAME, [
        {
            "correction_id": "clr_a",
            "entity": "master",
            "old_text": "平时不喝咖啡",
            "new_text": "最近每天喝美式",
            "status": "needs_confirm",
            "clarification_marked_at": _T0,
            "clarification_ask_count": 0,
            "clarification_last_surfaced_at": None,
        },
        {
            "correction_id": "clr_b",
            "entity": "master",
            "old_text": "养了一只蓝猫",
            "new_text": "养了一只橘猫",
            "status": "needs_confirm",
            "clarification_marked_at": _T0 + 60,
            "clarification_ask_count": 0,
            "clarification_last_surfaced_at": None,
        },
    ])

    cooldown = PERSONA_CLARIFICATION_SURFACE_COOLDOWN_HOURS * _HOUR
    # Offer clarification A at _T0 + 120.
    assert asyncio.run(pm.amark_clarification_surfaced(_NAME, ["clr_a"], now=_T0 + 120)) == ["clr_a"]

    # User immediately confirms A -> A is reopened and resolved/consumed.
    asyncio.run(pm._aqueue_correction(_NAME, "平时不喝咖啡", "最近每天喝美式", "master"))
    rows = _read_corrections(tmp_path, _NAME)
    reopened_idx = next(i for i, r in enumerate(rows) if r["correction_id"] == "clr_a")
    assert asyncio.run(pm._apply_correction_results(
        _NAME, rows, {reopened_idx}, [{"index": reopened_idx, "action": "keep_new"}],
    )) == 1
    assert [r["correction_id"] for r in _read_corrections(tmp_path, _NAME)] == ["clr_b"]

    # Even though A is completely gone, B must still wait out the full 24h cooldown!
    assert pm.get_due_clarification(_NAME, now=_T0 + 180) is None
    assert pm.get_due_clarification(_NAME, now=_T0 + 120 + cooldown - 60) is None
    assert pm.get_due_clarification(_NAME, now=_T0 + 120 + cooldown + 60)["id"] == "clr_b"


def test_intent_leak_labels_include_clarification_intros_and_hooks_preserve_long_distinct_texts():
    from config.prompts.prompts_activity import get_proactive_intent_leak_labels
    from main_logic.topic.hooks import clarification_cue_texts

    leak_labels = get_proactive_intent_leak_labels()
    assert "记忆确认线索" in leak_labels
    assert "記憶確認線索" in leak_labels
    assert "gentle memory check" in leak_labels

    # Texts differing only after 120 characters (still well under 80 tokens) must not collapse.
    prefix = "My preferred quiet coffee shop near the downtown park where I usually sit by the window on " * 2
    old_t, new_t = clarification_cue_texts({
        "old_text": prefix + "Mondays.",
        "new_text": prefix + "Fridays.",
    })
    assert old_t.endswith("Mondays.") and new_t.endswith("Fridays.") and old_t != new_t


def test_reopen_preserves_cooldown_when_sidecar_write_fails(tmp_path, monkeypatch):
    import memory.persona.corrections as corr_mod
    from tests.fake_clock import patch_module_clock

    pm = _make_pm(tmp_path)
    patch_module_clock(monkeypatch, corr_mod, time=lambda: _T0 + 150.0)
    _write_persona(tmp_path, _NAME, {
        "master": {
            "facts": [
                {"id": "m1", "text": "平时不喝咖啡"},
                {"id": "m2", "text": "养了一只蓝猫"},
            ],
        },
    })
    _write_corrections(tmp_path, _NAME, [
        {
            "correction_id": "clr_fail_a",
            "entity": "master",
            "old_text": "平时不喝咖啡",
            "new_text": "最近每天喝美式",
            "status": "needs_confirm",
            "clarification_marked_at": _T0,
            "clarification_ask_count": 0,
            "clarification_last_surfaced_at": None,
        },
        {
            "correction_id": "clr_fail_b",
            "entity": "master",
            "old_text": "养了一只蓝猫",
            "new_text": "养了一只橘猫",
            "status": "needs_confirm",
            "clarification_marked_at": _T0 + 60,
            "clarification_ask_count": 0,
            "clarification_last_surfaced_at": None,
        },
    ])

    real_atomic_write = corr_mod.atomic_write_json

    def failing_sidecar_write(path, data, **kwargs):
        if str(path).endswith("clarification_state.json"):
            raise OSError("disk full on sidecar")
        return real_atomic_write(path, data, **kwargs)

    monkeypatch.setattr(corr_mod, "atomic_write_json", failing_sidecar_write)

    cooldown = PERSONA_CLARIFICATION_SURFACE_COOLDOWN_HOURS * _HOUR
    # Both surfaced write and reopen write fail on the sidecar.
    assert asyncio.run(
        pm.amark_clarification_surfaced(_NAME, ["clr_fail_a"], now=_T0 + 120)
    ) == ["clr_fail_a"]
    asyncio.run(pm._aqueue_correction(_NAME, "平时不喝咖啡", "最近每天喝美式", "master"))

    # Reopened row preserves clarification_last_surfaced_at on disk as fallback.
    rows = _read_corrections(tmp_path, _NAME)
    reopened = next(r for r in rows if r["correction_id"] == "clr_fail_a")
    assert reopened.get("clarification_reopened") is True
    assert reopened.get("clarification_last_surfaced_at") == _T0 + 120

    # Same instance AND a fresh PersonaManager (simulating restart) both honor 24h cooldown.
    assert pm.get_due_clarification(_NAME, now=_T0 + 180) is None
    fresh_pm = _make_pm(tmp_path)
    assert fresh_pm.get_due_clarification(_NAME, now=_T0 + 180) is None
    assert fresh_pm.get_due_clarification(_NAME, now=_T0 + 120 + cooldown - 60) is None
    assert fresh_pm.get_due_clarification(_NAME, now=_T0 + 120 + cooldown + 60)["id"] == "clr_fail_b"


def test_pass_cooldown_does_not_burn_ask_count_and_delivery_counts_idempotently(tmp_path):
    pm = _make_pm(tmp_path)
    _write_persona(tmp_path, _NAME, {
        "master": {"facts": [{"id": "m1", "text": "平时不喝咖啡"}]},
    })
    _write_corrections(tmp_path, _NAME, [{
        "correction_id": "clr_pass",
        "entity": "master",
        "old_text": "平时不喝咖啡",
        "new_text": "最近每天喝美式",
        "status": "needs_confirm",
        "clarification_marked_at": _T0,
        "clarification_ask_count": 0,
        "clarification_last_surfaced_at": None,
    }])

    char_cooldown = PERSONA_CLARIFICATION_SURFACE_COOLDOWN_HOURS * _HOUR
    item_cooldown = PERSONA_CLARIFICATION_ITEM_COOLDOWN_HOURS * _HOUR
    pass_cooldown = PERSONA_CLARIFICATION_PASS_COOLDOWN_HOURS * _HOUR
    # 1. Model replied [PASS] -> short 2h pass cooldown starts, ask_count remains 0!
    assert asyncio.run(
        pm.amark_clarification_surfaced(_NAME, ["clr_pass"], count_ask=False, now=_T0 + 60)
    ) == ["clr_pass"]
    row_after_pass = _read_corrections(tmp_path, _NAME)[0]
    assert row_after_pass["clarification_ask_count"] == 0
    assert pm.get_due_clarification(_NAME, now=_T0 + 60 + pass_cooldown - 60) is None
    # After only 2h (without waiting 6h or 24h), the passed item is offerable again.
    assert pm.get_due_clarification(_NAME, now=_T0 + 60 + pass_cooldown + 60)["id"] == "clr_pass"

    # 2. If the same turn actually committed delivery 5s later -> ask_count increments to 1,
    # and a duplicate retry inside item cooldown remains 1!
    assert asyncio.run(
        pm.amark_clarification_surfaced(_NAME, ["clr_pass"], count_ask=True, now=_T0 + 65)
    ) == ["clr_pass"]
    assert asyncio.run(
        pm.amark_clarification_surfaced(_NAME, ["clr_pass"], count_ask=True, now=_T0 + 70)
    ) == ["clr_pass"]
    row_after_deliver = _read_corrections(tmp_path, _NAME)[0]
    assert row_after_deliver["clarification_ask_count"] == 1

    # 3. Same item stays held past 6h char cooldown until its 24h per-item cooldown elapses.
    assert pm.get_due_clarification(_NAME, now=_T0 + 65 + char_cooldown + 60) is None
    assert pm.get_due_clarification(_NAME, now=_T0 + 65 + item_cooldown + 60)["id"] == "clr_pass"


def test_future_skewed_timestamp_does_not_lock_out_clarifications_and_reopen_race_keeps_cooldown(
    tmp_path,
):
    pm = _make_pm(tmp_path)
    _write_persona(tmp_path, _NAME, {
        "master": {
            "facts": [
                {"id": "m1", "text": "平时不喝咖啡"},
                {"id": "m2", "text": "养了一只蓝猫"},
            ],
        },
    })
    # Write a corrupted future timestamp (+30 days) into the sidecar and row.
    _write_corrections(tmp_path, _NAME, [
        {
            "correction_id": "clr_skew",
            "entity": "master",
            "old_text": "平时不喝咖啡",
            "new_text": "最近每天喝美式",
            "status": "needs_confirm",
            "clarification_marked_at": _T0,
            "clarification_ask_count": 0,
            "clarification_last_surfaced_at": _T0 + 30 * _DAY,
        },
        {
            "correction_id": "clr_other",
            "entity": "master",
            "old_text": "养了一只蓝猫",
            "new_text": "养了一只橘猫",
            "status": "needs_confirm",
            "clarification_marked_at": _T0 + 60,
            "clarification_ask_count": 0,
            "clarification_last_surfaced_at": None,
        },
    ])
    sidecar = os.path.join(str(tmp_path), _NAME, "clarification_state.json")
    with open(sidecar, "w", encoding="utf-8") as f:
        json.dump({"last_surfaced_at": _T0 + 30 * _DAY}, f)

    # Future timestamp must be ignored so clarifications are never permanently locked out.
    due = pm.get_due_clarification(_NAME, now=_T0 + _HOUR)
    assert due is not None and due["id"] == "clr_skew"

    # Race: clr_skew is reopened right before /record_surfaced(count_ask=False)
    # arrives -> sidecar pass cooldown is persisted so clr_other waits out 2h
    # (and does not wait out the 6h asked cooldown).
    pass_cooldown = PERSONA_CLARIFICATION_PASS_COOLDOWN_HOURS * _HOUR
    asyncio.run(pm._aqueue_correction(_NAME, "平时不喝咖啡", "最近每天喝美式", "master"))
    assert asyncio.run(
        pm.amark_clarification_surfaced(_NAME, ["clr_skew"], count_ask=False, now=_T0 + _HOUR + 10)
    ) == ["clr_skew"]
    assert pm.get_due_clarification(_NAME, now=_T0 + _HOUR + 60) is None
    assert pm.get_due_clarification(_NAME, now=_T0 + _HOUR + 10 + pass_cooldown + 60)["id"] == "clr_other"


def test_imprint_health_score_does_not_penalize_needs_confirm_clarifications(tmp_path, monkeypatch):
    from memory.analytics import imprint

    _write_persona(tmp_path, _NAME, {
        "master": {"facts": [{"id": "m1", "text": "平时不喝咖啡"}]},
    })
    _write_corrections(tmp_path, _NAME, [{
        "correction_id": "clr_health",
        "entity": "master",
        "old_text": "平时不喝咖啡",
        "new_text": "最近每天喝美式",
        "status": "needs_confirm",
        "clarification_marked_at": _T0,
    }])
    monkeypatch.setattr(imprint, "funnel_counts", lambda *a, **k: {})

    report = imprint.build_memory_overview(_NAME, memory_dir=tmp_path)
    consistency = next(
        dim for dim in report["health"]["dimensions"] if dim["key"] == "consistency"
    )
    assert consistency["score"] == 100
    assert consistency["metrics"]["pending_corrections"] == 0
    assert not any(f["code"] == "N1" for f in consistency["findings"])
    # Still listed for optional manual resolution with status preserved.
    assert len(report["memories"]["pending_corrections"]) == 1
    assert report["memories"]["pending_corrections"][0]["status"] == "needs_confirm"


def test_same_reflection_retry_does_not_reopen_needs_confirm_but_fresh_evidence_does(tmp_path):
    pm = _make_pm(tmp_path)
    _write_persona(tmp_path, _NAME, {
        "master": {"facts": [{"id": "m1", "text": "住在北京"}]},
    })

    # 1. Initial promote_fresh call using the production persisted reflection schema
    # (memory/reflection/evidence_flow.py + synthesis.py).
    ref_v1 = {
        "id": "ref_1",
        "text": "住在上海",
        "reinforcement": 2.0,
        "user_fact_reinforce_count": 1,
        "user_confirm_count": 1,
        "rein_last_signal_at": "2026-11-01T10:00:00",
        "source_fact_ids": ["f1", "f2"],
        "counted_fact_ids": ["f1", "f2"],
        "confirmed_at": "2026-11-01T10:00:00",
    }
    asyncio.run(pm._aqueue_correction(
        _NAME, "住在北京", "住在上海", "master",
        new_source="reflection",
        new_source_id="ref_1",
        new_initial_evidence=ref_v1,
    ))
    rows = _read_corrections(tmp_path, _NAME)
    assert len(rows) == 1
    assert rows[0].get("new_evidence_token")

    # Arbitration parks the row as needs_confirm.
    assert asyncio.run(pm._apply_correction_results(
        _NAME, rows, {0}, [{"index": 0, "action": "needs_confirm"}],
    )) == 1
    parked = _read_corrections(tmp_path, _NAME)
    assert parked[0]["status"] == "needs_confirm"

    # 2. Background promote_fresh retries the EXACT SAME reflection (no new signal):
    # MUST be idempotent and keep status == "needs_confirm" (never set clarification_reopened!).
    asyncio.run(pm._aqueue_correction(
        _NAME, "住在北京", "住在上海", "master",
        new_source="reflection",
        new_source_id="ref_1",
        new_initial_evidence=ref_v1,
    ))
    after_retry = _read_corrections(tmp_path, _NAME)
    assert after_retry[0]["status"] == "needs_confirm"
    assert not after_retry[0].get("clarification_reopened")

    # 3. Genuine fresh confirmation arrives (aapply_signal updates user_confirm_count /
    # user_fact_reinforce_count / rein_last_signal_at while confirmed_at stays unchanged):
    # MUST reopen the row for arbitration!
    ref_v2 = {
        **ref_v1,
        "reinforcement": 3.0,
        "user_fact_reinforce_count": 2,
        "user_confirm_count": 2,
        "rein_last_signal_at": "2026-11-02T12:00:00",
        "source_fact_ids": ["f1", "f2", "f3"],
        "counted_fact_ids": ["f1", "f2", "f3"],
    }
    asyncio.run(pm._aqueue_correction(
        _NAME, "住在北京", "住在上海", "master",
        new_source="reflection",
        new_source_id="ref_1",
        new_initial_evidence=ref_v2,
    ))
    after_fresh = _read_corrections(tmp_path, _NAME)
    assert after_fresh[0].get("status") != "needs_confirm"
    assert after_fresh[0].get("clarification_reopened") is True


def test_clarification_edge_guards_for_legacy_migration_skew_and_backfill(tmp_path):
    pm = _make_pm(tmp_path)
    item_cooldown = PERSONA_CLARIFICATION_ITEM_COOLDOWN_HOURS * _HOUR
    _write_persona(tmp_path, _NAME, {
        "master": {
            "facts": [
                {"id": "m1", "text": "平时不喝咖啡"},
                {"id": "m2", "text": "养了一只蓝猫"},
            ],
        },
    })

    # 1. Legacy row (ask_count=1, no clarification_last_counted_at) after per-item cooldown:
    # count_ask=False migrates prior counted_at before writing new surfaced_at,
    # so committed delivery moments later increments ask_count from 1 to 2!
    t_old = _T0
    t_round2 = _T0 + item_cooldown + 120
    _write_corrections(tmp_path, _NAME, [{
        "correction_id": "clr_legacy",
        "entity": "master",
        "old_text": "平时不喝咖啡",
        "new_text": "最近每天喝美式",
        "status": "needs_confirm",
        "clarification_marked_at": t_old - 60,
        "clarification_ask_count": 1,
        "clarification_last_surfaced_at": t_old,
    }])
    assert asyncio.run(
        pm.amark_clarification_surfaced(_NAME, ["clr_legacy"], count_ask=False, now=t_round2)
    ) == ["clr_legacy"]
    mid = _read_corrections(tmp_path, _NAME)[0]
    assert mid["clarification_ask_count"] == 1
    assert mid["clarification_last_counted_at"] == t_old
    assert asyncio.run(
        pm.amark_clarification_surfaced(_NAME, ["clr_legacy"], count_ask=True, now=t_round2 + 5)
    ) == ["clr_legacy"]
    after = _read_corrections(tmp_path, _NAME)[0]
    assert after["clarification_ask_count"] == 2

    # 2. Historical backfill of older ts (t_old) must NOT overwrite newer valid sidecar (t_round2 + 5)!
    assert pm._write_clarification_last_surfaced_at_sync(_NAME, t_old, now=t_round2 + 60) is True
    assert pm._read_clarification_last_surfaced_at(_NAME, now=t_round2 + 60) == t_round2 + 5

    # 3. Externally corrupted future disk sidecar must NOT shadow valid in-memory cooldown!
    sidecar = os.path.join(str(tmp_path), _NAME, "clarification_state.json")
    with open(sidecar, "w", encoding="utf-8") as f:
        json.dump({"last_surfaced_at": t_round2 + 30 * _DAY}, f)
    assert pm._read_clarification_last_surfaced_at(_NAME, now=t_round2 + 60) == t_round2 + 5

    # 4. aprune_settled_clarifications ignores future-skewed surfaced_ts (> now + 60s)
    # so settled rows (ask_count == 2) are pruned instead of lingering forever!
    _write_corrections(tmp_path, _NAME, [{
        "correction_id": "clr_skew_prune",
        "entity": "master",
        "old_text": "平时不喝咖啡",
        "new_text": "最近每天喝美式",
        "status": "needs_confirm",
        "clarification_marked_at": t_old,
        "clarification_ask_count": 2,
        "clarification_last_surfaced_at": t_round2 + 30 * _DAY,
    }])
    assert asyncio.run(pm.aprune_settled_clarifications(_NAME, now=t_round2 + 60)) == 1
    assert _read_corrections(tmp_path, _NAME) == []


def test_seen_evidence_tokens_not_truncated_after_nine_sources(tmp_path):
    pm = _make_pm(tmp_path)
    _write_persona(tmp_path, _NAME, {
        "master": {"facts": [{"id": "m1", "text": "住在北京"}]},
    })

    # Queue 9 distinct sources for the same pair before parking as needs_confirm.
    for i in range(1, 10):
        asyncio.run(pm._aqueue_correction(
            _NAME, "住在北京", "住在上海", "master",
            new_source="reflection",
            new_source_id=f"ref_{i}",
            new_initial_evidence={"id": f"ref_{i}", "text": "住在上海", "reinforcement": float(i)},
        ))
    rows = _read_corrections(tmp_path, _NAME)
    assert len(rows) == 1
    assert len(rows[0]["seen_evidence_tokens"]) == 9

    assert asyncio.run(pm._apply_correction_results(
        _NAME, rows, {0}, [{"index": 0, "action": "needs_confirm"}],
    )) == 1
    assert _read_corrections(tmp_path, _NAME)[0]["status"] == "needs_confirm"

    # Retrying the very first source (ref_1) MUST stay idempotent (still needs_confirm,
    # NOT reopened as "fresh" evidence due to an 8-element cap!).
    asyncio.run(pm._aqueue_correction(
        _NAME, "住在北京", "住在上海", "master",
        new_source="reflection",
        new_source_id="ref_1",
        new_initial_evidence={"id": "ref_1", "text": "住在上海", "reinforcement": 1.0},
    ))
    after = _read_corrections(tmp_path, _NAME)
    assert after[0]["status"] == "needs_confirm"
    assert not after[0].get("clarification_reopened")


def test_ignored_or_non_confirming_feedback_does_not_reopen_needs_confirm(tmp_path):
    from memory.evidence import compute_evidence_snapshot

    pm = _make_pm(tmp_path)
    _write_persona(tmp_path, _NAME, {
        "master": {"facts": [{"id": "m1", "text": "住在北京"}]},
    })
    ref_v1 = {
        "id": "ref_ign",
        "text": "住在上海",
        "reinforcement": 3.0,
        "disputation": 0.0,
        "user_fact_reinforce_count": 1,
        "user_confirm_count": 1,
        "rein_last_signal_at": "2026-11-01T10:00:00",
        "source_fact_ids": ["f1"],
        "counted_fact_ids": ["f1"],
        "confirmed_at": "2026-11-01T10:00:00",
    }
    asyncio.run(pm._aqueue_correction(
        _NAME, "住在北京", "住在上海", "master",
        new_source="reflection",
        new_source_id="ref_ign",
        new_initial_evidence=ref_v1,
    ))
    rows = _read_corrections(tmp_path, _NAME)
    assert asyncio.run(pm._apply_correction_results(
        _NAME, rows, {0}, [{"index": 0, "action": "needs_confirm"}],
    )) == 1
    assert _read_corrections(tmp_path, _NAME)[0]["status"] == "needs_confirm"

    # Simulate 'ignored' feedback (-0.2 reinforcement, updated rein_last_signal_at)
    # via the production compute_evidence_snapshot helper: MUST NOT reopen!
    ignored_snap = compute_evidence_snapshot(
        ref_v1, {"reinforcement": -0.2}, "2026-11-02T09:00:00", "ignored",
    )
    ref_ignored = {**ref_v1, **ignored_snap}
    assert ref_ignored["reinforcement"] == pytest.approx(2.8)
    assert ref_ignored["rein_last_signal_at"] == "2026-11-02T09:00:00"
    assert pm.has_pending_clarification_for_source(
        _NAME, source="reflection", source_id="ref_ign", initial_evidence=ref_ignored,
    ) is True

    asyncio.run(pm._aqueue_correction(
        _NAME, "住在北京", "住在上海", "master",
        new_source="reflection",
        new_source_id="ref_ign",
        new_initial_evidence=ref_ignored,
    ))
    after_ignored = _read_corrections(tmp_path, _NAME)
    assert after_ignored[0]["status"] == "needs_confirm"
    assert not after_ignored[0].get("clarification_reopened")

    # Genuine positive user confirmation (user_confirm_count 1 -> 2) MUST unpause and reopen!
    confirm_snap = compute_evidence_snapshot(
        ref_ignored, {"reinforcement": 1.0}, "2026-11-03T10:00:00", "user_confirm",
    )
    ref_confirmed = {**ref_ignored, **confirm_snap}
    assert ref_confirmed["user_confirm_count"] == 2
    assert pm.has_pending_clarification_for_source(
        _NAME, source="reflection", source_id="ref_ign", initial_evidence=ref_confirmed,
    ) is False

    asyncio.run(pm._aqueue_correction(
        _NAME, "住在北京", "住在上海", "master",
        new_source="reflection",
        new_source_id="ref_ign",
        new_initial_evidence=ref_confirmed,
    ))
    after_confirm = _read_corrections(tmp_path, _NAME)
    assert after_confirm[0].get("status") != "needs_confirm"
    assert after_confirm[0].get("clarification_reopened") is True


def test_promotion_merge_pauses_retries_while_awaiting_clarification_without_blocking(
    tmp_path, monkeypatch,
):
    from datetime import datetime, timedelta
    from memory.event_log import EventLog
    from memory.facts import FactStore
    from memory.reflection import ReflectionEngine

    pm = _make_pm(tmp_path)
    cm = pm._config_manager
    _write_persona(tmp_path, _NAME, {
        "master": {"facts": [{"id": "m1", "text": "住在北京"}]},
    })

    # Seed reflection that already queued a conflict parked as needs_confirm.
    old_attempt = (datetime.now() - timedelta(hours=2)).isoformat()
    reflection = {
        "id": "ref_wait",
        "entity": "master",
        "text": "住在上海",
        "status": "confirmed",
        "reinforcement": 4.0,
        "disputation": 0.0,
        "user_fact_reinforce_count": 1,
        "user_confirm_count": 1,
        "rein_last_signal_at": datetime.now().isoformat(),
        "source_fact_ids": ["f1"],
        "counted_fact_ids": ["f1"],
        "confirmed_at": old_attempt,
        "promote_attempt_count": 1,
        "last_promote_attempt_at": old_attempt,
    }
    ref_path = os.path.join(str(tmp_path), _NAME, "reflections.json")
    with open(ref_path, "w", encoding="utf-8") as f:
        json.dump([reflection], f, ensure_ascii=False)

    asyncio.run(pm._aqueue_correction(
        _NAME, "住在北京", "住在上海", "master",
        new_source="reflection",
        new_source_id="ref_wait",
        new_initial_evidence=reflection,
    ))
    rows = _read_corrections(tmp_path, _NAME)
    assert asyncio.run(pm._apply_correction_results(
        _NAME, rows, {0}, [{"index": 0, "action": "needs_confirm"}],
    )) == 1

    monkeypatch.setattr("memory.event_log.get_config_manager", lambda: cm)
    monkeypatch.setattr("memory.facts.get_config_manager", lambda: cm)
    monkeypatch.setattr("memory.reflection.manager.get_config_manager", lambda: cm)
    ev_log = EventLog()
    ev_log._config_manager = cm
    fs = FactStore()
    fs._config_manager = cm
    engine = ReflectionEngine(fs, pm, event_log=ev_log)
    engine._config_manager = cm
    llm_mock = AsyncMock(return_value={"action": "promote_fresh"})
    monkeypatch.setattr(engine, "_allm_call_promotion_merge", llm_mock)
    monkeypatch.setattr(pm, "_texts_may_contradict", lambda a, b, **kw: True)

    # Repeated background promote passes (well past backoff, > max retries = 5)
    # MUST pause cleanly without calling the LLM, bumping promote_attempt_count,
    # or transitioning the reflection to terminal promote_blocked!
    for _ in range(8):
        outcome = asyncio.run(engine._apromote_with_merge(_NAME, dict(reflection)))
        assert outcome == "skip_retry_pending"
    assert llm_mock.await_count == 0
    with open(ref_path, encoding="utf-8") as f:
        saved_refs = json.load(f)
    assert saved_refs[0]["status"] == "confirmed"
    assert saved_refs[0]["promote_attempt_count"] == 1

    # Once genuine fresh positive confirmation arrives (user_confirm_count 1 -> 2),
    # _apromote_with_merge resumes cleanly and reopens the clarification row!
    saved_refs[0]["user_confirm_count"] = 2
    saved_refs[0]["reinforcement"] = 5.0
    with open(ref_path, "w", encoding="utf-8") as f:
        json.dump(saved_refs, f, ensure_ascii=False)

    resumed = asyncio.run(engine._apromote_with_merge(_NAME, dict(saved_refs[0])))
    assert resumed == "queued_correction"
    assert llm_mock.await_count == 1
    reopened = _read_corrections(tmp_path, _NAME)
    assert reopened[0].get("clarification_reopened") is True
    assert reopened[0].get("status") != "needs_confirm"


def test_pruned_expired_clarification_persists_settlement_so_unchanged_reflection_never_recreates_it(
    tmp_path, monkeypatch,
):
    from datetime import datetime, timedelta
    import time as _time
    from memory.event_log import EventLog
    from memory.facts import FactStore
    from memory.reflection import ReflectionEngine

    pm = _make_pm(tmp_path)
    cm = pm._config_manager
    _write_persona(tmp_path, _NAME, {
        "master": {"facts": [{"id": "m1", "text": "住在北京"}]},
    })

    old_attempt = (datetime.now() - timedelta(hours=2)).isoformat()
    reflection = {
        "id": "ref_exp",
        "entity": "master",
        "text": "住在上海",
        "status": "confirmed",
        "reinforcement": 4.0,
        "disputation": 0.0,
        "user_fact_reinforce_count": 1,
        "user_confirm_count": 1,
        "rein_last_signal_at": datetime.now().isoformat(),
        "source_fact_ids": ["f1"],
        "counted_fact_ids": ["f1"],
        "confirmed_at": old_attempt,
        "promote_attempt_count": 1,
        "last_promote_attempt_at": old_attempt,
    }
    ref_path = os.path.join(str(tmp_path), _NAME, "reflections.json")
    with open(ref_path, "w", encoding="utf-8") as f:
        json.dump([reflection], f, ensure_ascii=False)

    asyncio.run(pm._aqueue_correction(
        _NAME, "住在北京", "住在上海", "master",
        new_source="reflection",
        new_source_id="ref_exp",
        new_initial_evidence=reflection,
    ))
    rows = _read_corrections(tmp_path, _NAME)
    assert asyncio.run(pm._apply_correction_results(
        _NAME, rows, {0}, [{"index": 0, "action": "needs_confirm"}],
    )) == 1

    # Advance past 14-day TTL so aprune_settled_clarifications removes the row.
    expired_now = _time.time() + (PERSONA_CLARIFICATION_TTL_DAYS + 2) * _DAY
    assert asyncio.run(pm.aprune_settled_clarifications(_NAME, now=expired_now)) == 1
    assert _read_corrections(tmp_path, _NAME) == []

    # 1. Unchanged reflection MUST remain paused after pruning (never recreates row!).
    assert pm.has_pending_clarification_for_source(
        _NAME, source="reflection", source_id="ref_exp", initial_evidence=reflection,
    ) is True

    monkeypatch.setattr("memory.event_log.get_config_manager", lambda: cm)
    monkeypatch.setattr("memory.facts.get_config_manager", lambda: cm)
    monkeypatch.setattr("memory.reflection.manager.get_config_manager", lambda: cm)
    ev_log = EventLog()
    ev_log._config_manager = cm
    fs = FactStore()
    fs._config_manager = cm
    engine = ReflectionEngine(fs, pm, event_log=ev_log)
    engine._config_manager = cm
    llm_mock = AsyncMock(return_value={"action": "promote_fresh"})
    monkeypatch.setattr(engine, "_allm_call_promotion_merge", llm_mock)
    monkeypatch.setattr(pm, "_texts_may_contradict", lambda a, b, **kw: True)

    assert asyncio.run(engine._apromote_with_merge(_NAME, dict(reflection))) == "skip_retry_pending"
    assert llm_mock.await_count == 0
    assert _read_corrections(tmp_path, _NAME) == []

    # 2. Direct _aqueue_correction with unchanged evidence also stays quiet.
    asyncio.run(pm._aqueue_correction(
        _NAME, "住在北京", "住在上海", "master",
        new_source="reflection",
        new_source_id="ref_exp",
        new_initial_evidence=reflection,
    ))
    assert _read_corrections(tmp_path, _NAME) == []

    # 3. Genuine fresh positive confirmation (user_confirm_count 1 -> 2) DOES reopen!
    ref_fresh = {**reflection, "user_confirm_count": 2, "reinforcement": 5.0}
    with open(ref_path, "w", encoding="utf-8") as f:
        json.dump([ref_fresh], f, ensure_ascii=False)
    assert pm.has_pending_clarification_for_source(
        _NAME, source="reflection", source_id="ref_exp", initial_evidence=ref_fresh,
    ) is False
    assert asyncio.run(engine._apromote_with_merge(_NAME, dict(ref_fresh))) == "queued_correction"
    assert llm_mock.await_count == 1
    recreated = _read_corrections(tmp_path, _NAME)
    assert len(recreated) == 1
    assert recreated[0].get("clarification_reopened") is True


def test_ai_disclosure_counted_facts_do_not_reopen_and_edited_reflection_unpauses(tmp_path):
    pm = _make_pm(tmp_path)
    _write_persona(tmp_path, _NAME, {
        "master": {"facts": [{"id": "m1", "text": "住在北京"}]},
    })
    ref_v1 = {
        "id": "ref_ai_guard",
        "entity": "master",
        "text": "住在上海",
        "user_fact_reinforce_count": 1,
        "user_confirm_count": 1,
        "fact_source_counts": {"user": 1, "ai": 0},
        "source_fact_ids": ["f_user_1"],
        "counted_fact_ids": ["f_user_1"],
        "confirmed_at": "2026-11-01T10:00:00",
    }
    asyncio.run(pm._aqueue_correction(
        _NAME, "住在北京", "住在上海", "master",
        new_source="reflection",
        new_source_id="ref_ai_guard",
        new_initial_evidence=ref_v1,
    ))
    rows = _read_corrections(tmp_path, _NAME)
    assert asyncio.run(pm._apply_correction_results(
        _NAME, rows, {0}, [{"index": 0, "action": "needs_confirm"}],
    )) == 1

    # 1. Character repeats itself -> _arecord_covered_facts_locked appends ai_disclosure
    # to counted_fact_ids and increments fact_source_counts['ai'] ONLY: MUST stay paused
    # and MUST NOT reopen needs_confirm!
    ref_ai_repeat = {
        **ref_v1,
        "fact_source_counts": {"user": 1, "ai": 2},
        "counted_fact_ids": ["f_user_1", "f_ai_1", "f_ai_2"],
    }
    assert pm.has_pending_clarification_for_source(
        _NAME, source="reflection", source_id="ref_ai_guard", initial_evidence=ref_ai_repeat,
    ) is True
    asyncio.run(pm._aqueue_correction(
        _NAME, "住在北京", "住在上海", "master",
        new_source="reflection",
        new_source_id="ref_ai_guard",
        new_initial_evidence=ref_ai_repeat,
    ))
    after_ai = _read_corrections(tmp_path, _NAME)
    assert after_ai[0]["status"] == "needs_confirm"
    assert not after_ai[0].get("clarification_reopened")

    # 2. User edits reflection text via amanual_review_reflection(decision='edit'):
    # same ID & counters, different non-conflicting claim -> MUST NOT stay paused!
    ref_edited = {
        **ref_ai_repeat,
        "text": "平时喜欢喝手冲咖啡",
    }
    assert pm.has_pending_clarification_for_source(
        _NAME, source="reflection", source_id="ref_ai_guard", initial_evidence=ref_edited,
    ) is False

    # 3. Genuine user-authored supporting fact (fact_source_counts['user'] 1 -> 2) DOES reopen!
    ref_user_backed = {
        **ref_ai_repeat,
        "fact_source_counts": {"user": 2, "ai": 2},
        "counted_fact_ids": ["f_user_1", "f_ai_1", "f_ai_2", "f_user_2"],
    }
    assert pm.has_pending_clarification_for_source(
        _NAME, source="reflection", source_id="ref_ai_guard", initial_evidence=ref_user_backed,
    ) is False
    asyncio.run(pm._aqueue_correction(
        _NAME, "住在北京", "住在上海", "master",
        new_source="reflection",
        new_source_id="ref_ai_guard",
        new_initial_evidence=ref_user_backed,
    ))
    after_user = _read_corrections(tmp_path, _NAME)
    assert after_user[0].get("status") != "needs_confirm"
    assert after_user[0].get("clarification_reopened") is True


def test_reopened_settled_conflict_advances_watermark_so_keep_old_is_not_overturned(tmp_path):
    import time as _time

    pm = _make_pm(tmp_path)
    _write_persona(tmp_path, _NAME, {
        "master": {"facts": [{"id": "m1", "text": "住在北京"}]},
    })
    ref_v1 = {
        "id": "ref_adv",
        "entity": "master",
        "text": "住在上海",
        "user_fact_reinforce_count": 1,
        "user_confirm_count": 1,
        "fact_source_counts": {"user": 1, "ai": 0},
        "confirmed_at": "2026-11-01T10:00:00",
    }
    asyncio.run(pm._aqueue_correction(
        _NAME, "住在北京", "住在上海", "master",
        new_source="reflection",
        new_source_id="ref_adv",
        new_initial_evidence=ref_v1,
    ))
    rows = _read_corrections(tmp_path, _NAME)
    assert asyncio.run(pm._apply_correction_results(
        _NAME, rows, {0}, [{"index": 0, "action": "needs_confirm"}],
    )) == 1

    # Quietly settle via TTL expiry so watermark moves into clarification_state.json.
    expired_now = _time.time() + (PERSONA_CLARIFICATION_TTL_DAYS + 2) * _DAY
    assert asyncio.run(pm.aprune_settled_clarifications(_NAME, now=expired_now)) == 1
    assert _read_corrections(tmp_path, _NAME) == []

    # Fresh confirmation reopens the conflict, and arbitration chooses keep_old.
    ref_v2 = {**ref_v1, "user_confirm_count": 2}
    asyncio.run(pm._aqueue_correction(
        _NAME, "住在北京", "住在上海", "master",
        new_source="reflection",
        new_source_id="ref_adv",
        new_initial_evidence=ref_v2,
    ))
    reopened_rows = _read_corrections(tmp_path, _NAME)
    assert len(reopened_rows) == 1
    assert reopened_rows[0].get("clarification_reopened") is True
    assert asyncio.run(pm._apply_correction_results(
        _NAME, reopened_rows, {0}, [{"index": 0, "action": "keep_old"}],
    )) == 1
    assert _read_corrections(tmp_path, _NAME) == []

    # Re-queuing the EXACT SAME ref_v2 evidence MUST now skip instead of spawning
    # a second reopened row that could overturn keep_old into keep_new.
    assert pm.has_pending_clarification_for_source(
        _NAME, source="reflection", source_id="ref_adv", initial_evidence=ref_v2,
    ) is True
    asyncio.run(pm._aqueue_correction(
        _NAME, "住在北京", "住在上海", "master",
        new_source="reflection",
        new_source_id="ref_adv",
        new_initial_evidence=ref_v2,
    ))
    assert _read_corrections(tmp_path, _NAME) == []


def test_unconfirmed_legacy_or_aliased_reflection_does_not_spuriously_reopen(tmp_path):
    pm = _make_pm(tmp_path)
    _write_persona(tmp_path, _NAME, {
        "master": {"facts": [{"id": "m1", "text": "住在北京"}]},
    })

    # 1. Pre-upgrade legacy needs_confirm row without watermarks + zero-confirmation dict.
    _write_corrections(tmp_path, _NAME, [{
        "correction_id": "clr_legacy_no_wm",
        "entity": "master",
        "old_text": "住在北京",
        "new_text": "住在上海",
        "status": "needs_confirm",
        "clarification_marked_at": _T0,
    }])
    asyncio.run(pm._aqueue_correction(
        _NAME, "住在北京", "住在上海", "master",
        new_source="reflection",
        new_source_id="ref_zero",
        new_initial_evidence={"id": "ref_zero", "text": "住在上海"},
    ))
    rows = _read_corrections(tmp_path, _NAME)
    assert rows[0]["status"] == "needs_confirm"
    assert not rows[0].get("clarification_reopened")

    # 2. Same reflection ID switching source label (reflection -> reflection_time_driven)
    # with unchanged confirmation counters MUST NOT reopen.
    ref_v1 = {
        "id": "ref_alias",
        "entity": "master",
        "text": "养了一只橘猫",
        "user_fact_reinforce_count": 1,
        "user_confirm_count": 1,
        "confirmed_at": "2026-11-01T10:00:00",
    }
    _write_persona(tmp_path, _NAME, {
        "master": {"facts": [{"id": "m1", "text": "养了一只蓝猫"}]},
    })
    _write_corrections(tmp_path, _NAME, [])
    asyncio.run(pm._aqueue_correction(
        _NAME, "养了一只蓝猫", "养了一只橘猫", "master",
        new_source="reflection",
        new_source_id="ref_alias",
        new_initial_evidence=ref_v1,
    ))
    rows = _read_corrections(tmp_path, _NAME)
    assert asyncio.run(pm._apply_correction_results(
        _NAME, rows, {0}, [{"index": 0, "action": "needs_confirm"}],
    )) == 1
    asyncio.run(pm._aqueue_correction(
        _NAME, "养了一只蓝猫", "养了一只橘猫", "master",
        new_source="reflection_time_driven",
        new_source_id="ref_alias",
        new_initial_evidence=ref_v1,
    ))
    after_alias = _read_corrections(tmp_path, _NAME)
    assert after_alias[0]["status"] == "needs_confirm"
    assert not after_alias[0].get("clarification_reopened")


def test_alternating_reflection_aliases_share_watermark_and_event_window_scoping(tmp_path):
    import time as _time

    pm = _make_pm(tmp_path)
    _write_persona(tmp_path, _NAME, {
        "master": {"facts": [{"id": "m1", "text": "住在北京"}]},
    })
    ref_v1 = {
        "id": "ref_alt",
        "entity": "master",
        "text": "住在上海",
        "user_fact_reinforce_count": 1,
        "user_confirm_count": 1,
        "confirmed_at": "2026-11-01T10:00:00",
    }
    asyncio.run(pm._aqueue_correction(
        _NAME, "住在北京", "住在上海", "master",
        new_source="reflection",
        new_source_id="ref_alt",
        new_initial_evidence=ref_v1,
    ))
    rows = _read_corrections(tmp_path, _NAME)
    assert asyncio.run(pm._apply_correction_results(
        _NAME, rows, {0}, [{"index": 0, "action": "needs_confirm"}],
    )) == 1
    expired_now = _time.time() + (PERSONA_CLARIFICATION_TTL_DAYS + 2) * _DAY
    assert asyncio.run(pm.aprune_settled_clarifications(_NAME, now=expired_now)) == 1

    # Reopen once with count=2 under reflection_time_driven, consume as keep_old.
    ref_v2 = {**ref_v1, "user_confirm_count": 2}
    asyncio.run(pm._aqueue_correction(
        _NAME, "住在北京", "住在上海", "master",
        new_source="reflection_time_driven",
        new_source_id="ref_alt",
        new_initial_evidence=ref_v2,
    ))
    reopened = _read_corrections(tmp_path, _NAME)
    assert len(reopened) == 1 and reopened[0].get("clarification_reopened") is True
    assert asyncio.run(pm._apply_correction_results(
        _NAME, reopened, {0}, [{"index": 0, "action": "keep_old"}],
    )) == 1
    assert _read_corrections(tmp_path, _NAME) == []

    # Retrying count=2 under the other alias 'reflection' MUST be skipped (not reopened again!).
    asyncio.run(pm._aqueue_correction(
        _NAME, "住在北京", "住在上海", "master",
        new_source="reflection",
        new_source_id="ref_alt",
        new_initial_evidence=ref_v2,
    ))
    assert _read_corrections(tmp_path, _NAME) == []

    # Newer count=3 under 'reflection' DOES reopen, and ONLY marks the matching event window.
    _write_corrections(tmp_path, _NAME, [{
        "correction_id": "other_window",
        "entity": "master",
        "old_text": "住在北京",
        "new_text": "住在上海",
        "new_event_when_raw": "去年冬天",
        "new_event_start_at": "2025-12-01",
        "new_event_end_at": "2026-02-28",
    }])
    ref_v3 = {**ref_v1, "user_confirm_count": 3}
    asyncio.run(pm._aqueue_correction(
        _NAME, "住在北京", "住在上海", "master",
        new_source="reflection",
        new_source_id="ref_alt",
        new_initial_evidence=ref_v3,
    ))
    rows_v3 = _read_corrections(tmp_path, _NAME)
    assert len(rows_v3) == 2
    other = next(r for r in rows_v3 if r.get("correction_id") == "other_window")
    matched = next(r for r in rows_v3 if r.get("correction_id") != "other_window")
    assert not other.get("clarification_reopened")
    assert matched.get("clarification_reopened") is True


def test_reopened_row_retained_when_settled_sidecar_write_fails_until_recovery(
    tmp_path, monkeypatch,
):
    import time as _time
    import memory.persona.corrections as corr_mod

    pm = _make_pm(tmp_path)
    _write_persona(tmp_path, _NAME, {
        "master": {"facts": [{"id": "m1", "text": "住在北京"}]},
    })
    ref_v1 = {
        "id": "ref_retry_wm",
        "entity": "master",
        "text": "住在上海",
        "user_fact_reinforce_count": 1,
        "user_confirm_count": 1,
        "confirmed_at": "2026-11-01T10:00:00",
    }
    asyncio.run(pm._aqueue_correction(
        _NAME, "住在北京", "住在上海", "master",
        new_source="reflection",
        new_source_id="ref_retry_wm",
        new_initial_evidence=ref_v1,
    ))
    rows = _read_corrections(tmp_path, _NAME)
    assert asyncio.run(pm._apply_correction_results(
        _NAME, rows, {0}, [{"index": 0, "action": "needs_confirm"}],
    )) == 1
    expired_now = _time.time() + (PERSONA_CLARIFICATION_TTL_DAYS + 2) * _DAY
    assert asyncio.run(pm.aprune_settled_clarifications(_NAME, now=expired_now)) == 1

    # Simulate transient OSError on clarification_state.json during reopen and first consume.
    orig_atomic = corr_mod.atomic_write_json
    fail_sidecar = [True]

    def flaky_atomic(path, data, **kwargs):
        if fail_sidecar[0] and str(path).endswith("clarification_state.json"):
            raise OSError("disk temporarily unavailable")
        return orig_atomic(path, data, **kwargs)

    monkeypatch.setattr(corr_mod, "atomic_write_json", flaky_atomic)

    ref_v2 = {**ref_v1, "user_confirm_count": 2}
    asyncio.run(pm._aqueue_correction(
        _NAME, "住在北京", "住在上海", "master",
        new_source="reflection",
        new_source_id="ref_retry_wm",
        new_initial_evidence=ref_v2,
    ))
    reopened = _read_corrections(tmp_path, _NAME)
    assert len(reopened) == 1
    assert asyncio.run(pm._apply_correction_results(
        _NAME, reopened, {0}, [{"index": 0, "action": "keep_old"}],
    )) == 1
    # Row must NOT be dropped while sidecar watermark sync failed, and must be
    # parked in pending_settle_sync so retries flush the sidecar directly with 0 LLM calls.
    retained = _read_corrections(tmp_path, _NAME)
    assert len(retained) == 1
    assert retained[0].get("status") == "pending_settle_sync"
    # While awaiting sidecar flush, unchanged count=2 stays paused and resolve_corrections makes 0 LLM calls.
    assert pm.has_pending_clarification_for_source(
        _NAME, source="reflection", source_id="ref_retry_wm", initial_evidence=ref_v2,
    ) is True
    llm_spy = AsyncMock(side_effect=AssertionError("LLM must not be invoked for pending_settle_sync"))
    monkeypatch.setattr("memory.thinking_llm.ainvoke_thinking", llm_spy)
    assert asyncio.run(pm.resolve_corrections(_NAME)) == 0
    llm_spy.assert_not_awaited()
    assert len(_read_corrections(tmp_path, _NAME)) == 1  # Still failed sidecar; not dead-lettered!

    # Once sidecar writes recover, resolve_corrections flushes pending_settle_sync with 0 LLM calls.
    fail_sidecar[0] = False
    assert asyncio.run(pm.resolve_corrections(_NAME)) == 0
    llm_spy.assert_not_awaited()
    assert _read_corrections(tmp_path, _NAME) == []

    # Now same count=2 is skipped, while newer count=3 reopens cleanly with clarification_reopened=True.
    asyncio.run(pm._aqueue_correction(
        _NAME, "住在北京", "住在上海", "master",
        new_source="reflection",
        new_source_id="ref_retry_wm",
        new_initial_evidence=ref_v2,
    ))
    assert _read_corrections(tmp_path, _NAME) == []
    ref_v3 = {**ref_v1, "user_confirm_count": 3}
    asyncio.run(pm._aqueue_correction(
        _NAME, "住在北京", "住在上海", "master",
        new_source="reflection",
        new_source_id="ref_retry_wm",
        new_initial_evidence=ref_v3,
    ))
    reopened_v3 = _read_corrections(tmp_path, _NAME)
    assert len(reopened_v3) == 1
    assert reopened_v3[0].get("clarification_reopened") is True


def test_promotion_merge_rechecks_clarification_under_write_lock_and_scoped_needs_confirm(
    tmp_path, monkeypatch,
):
    from datetime import datetime, timedelta
    from memory.event_log import EventLog
    from memory.facts import FactStore
    from memory.reflection import ReflectionEngine
    from memory.scopes import MemorySubject

    pm = _make_pm(tmp_path)
    cm = pm._config_manager

    # 1. Scoped group conflict with needs_confirm: when live_old is absent, degrade to keep_both
    # so new_text is preserved instead of silently dropped; when live_old is live, fail closed to keep_old.
    subj = MemorySubject.group_chat("qq", "99")
    scoped_entity = subj.persona_section_key
    _write_persona(tmp_path, _NAME, {
        "master": {"facts": [{"id": "m1", "text": "住在北京"}]},
        scoped_entity: {
            **subj.as_entry_fields(),
            "entity": subj.kind,
            "facts": [],
        },
    })
    scoped_row = {
        "correction_id": "corr_scoped_missing",
        "entity": scoped_entity,
        **subj.as_entry_fields(),
        "old_text": "群里周五开黑",
        "new_text": "群里周六开黑",
    }
    _write_corrections(tmp_path, _NAME, [scoped_row])
    assert asyncio.run(pm._apply_correction_results(
        _NAME, [scoped_row], {0}, [{"index": 0, "action": "needs_confirm"}],
    )) == 1
    assert [
        f["text"] for f in _read_persona(tmp_path, _NAME)[scoped_entity]["facts"]
    ] == ["群里周六开黑"]

    # 2. Race: conflict transitions to needs_confirm WHILE promotion LLM call is awaiting ->
    # write-lock recheck aborts both merge_into and promote_fresh without modifying persona!
    old_attempt = (datetime.now() - timedelta(hours=2)).isoformat()
    reflection = {
        "id": "ref_race",
        "entity": "master",
        "text": "住在上海",
        "status": "confirmed",
        "reinforcement": 4.0,
        "disputation": 0.0,
        "user_fact_reinforce_count": 1,
        "user_confirm_count": 1,
        "rein_last_signal_at": datetime.now().isoformat(),
        "confirmed_at": old_attempt,
        "promote_attempt_count": 0,
        "last_promote_attempt_at": old_attempt,
    }
    ref_path = os.path.join(str(tmp_path), _NAME, "reflections.json")
    with open(ref_path, "w", encoding="utf-8") as f:
        json.dump([reflection], f, ensure_ascii=False)

    # Seed ordinary (non-needs_confirm) pending row before promotion LLM runs.
    asyncio.run(pm._aqueue_correction(
        _NAME, "住在北京", "住在上海", "master",
        new_source="reflection",
        new_source_id="ref_race",
        new_initial_evidence=reflection,
    ))

    monkeypatch.setattr("memory.event_log.get_config_manager", lambda: cm)
    monkeypatch.setattr("memory.facts.get_config_manager", lambda: cm)
    monkeypatch.setattr("memory.reflection.manager.get_config_manager", lambda: cm)
    ev_log = EventLog()
    ev_log._config_manager = cm
    fs = FactStore()
    fs._config_manager = cm
    engine = ReflectionEngine(fs, pm, event_log=ev_log)
    engine._config_manager = cm

    parked: list[bool] = []

    async def llm_while_arbitration_parks(*args, **kwargs):
        # Concurrently park the pending correction as needs_confirm mid-LLM-await!
        pending = _read_corrections(tmp_path, _NAME)
        await pm._apply_correction_results(
            _NAME, pending, {0}, [{"index": 0, "action": "needs_confirm"}],
        )
        parked.append(True)
        return {
            "action": "merge_into",
            "target_id": "persona.master.m1",
            "merged_text": "曾经住在北京，现在住在上海",
        }

    monkeypatch.setattr(engine, "_allm_call_promotion_merge", llm_while_arbitration_parks)
    outcome = asyncio.run(engine._apromote_with_merge(_NAME, dict(reflection)))
    assert outcome == "skip_retry_pending"
    assert parked == [True]
    assert [e["text"] for e in _read_persona(tmp_path, _NAME)["master"]["facts"]] == ["住在北京"]


def test_actively_reopened_clarification_resolved_keep_old_persists_settlement_marker(tmp_path):
    pm = _make_pm(tmp_path)
    _write_persona(tmp_path, _NAME, {
        "master": {"facts": [{"id": "m1", "text": "住在北京"}]},
    })
    ref_v1 = {
        "id": "ref_active_reopen",
        "entity": "master",
        "text": "住在上海",
        "user_fact_reinforce_count": 1,
        "user_confirm_count": 1,
        "confirmed_at": "2026-11-01T10:00:00",
    }
    # 1. Queue and park as active needs_confirm (NO TTL pruning, NO clarification_state.json yet).
    asyncio.run(pm._aqueue_correction(
        _NAME, "住在北京", "住在上海", "master",
        new_source="reflection",
        new_source_id="ref_active_reopen",
        new_initial_evidence=ref_v1,
    ))
    rows = _read_corrections(tmp_path, _NAME)
    assert asyncio.run(pm._apply_correction_results(
        _NAME, rows, {0}, [{"index": 0, "action": "needs_confirm"}],
    )) == 1
    assert not os.path.exists(os.path.join(str(tmp_path), _NAME, "clarification_state.json"))

    # 2. Fresh confirmation reopens the active row in place; arbitration chooses keep_old.
    ref_v2 = {**ref_v1, "user_confirm_count": 2}
    asyncio.run(pm._aqueue_correction(
        _NAME, "住在北京", "住在上海", "master",
        new_source="reflection",
        new_source_id="ref_active_reopen",
        new_initial_evidence=ref_v2,
    ))
    reopened = _read_corrections(tmp_path, _NAME)
    assert len(reopened) == 1 and reopened[0].get("clarification_reopened") is True
    assert asyncio.run(pm._apply_correction_results(
        _NAME, reopened, {0}, [{"index": 0, "action": "keep_old"}],
    )) == 1
    assert _read_corrections(tmp_path, _NAME) == []

    # 3. Retrying the EXACT SAME ref_v2 MUST stay paused / skipped (must NOT restart clarification!).
    assert pm.has_pending_clarification_for_source(
        _NAME, source="reflection", source_id="ref_active_reopen", initial_evidence=ref_v2,
    ) is True
    asyncio.run(pm._aqueue_correction(
        _NAME, "住在北京", "住在上海", "master",
        new_source="reflection",
        new_source_id="ref_active_reopen",
        new_initial_evidence=ref_v2,
    ))
    assert _read_corrections(tmp_path, _NAME) == []

    # 4. Newer confirmation (count=3) still reopens cleanly.
    ref_v3 = {**ref_v1, "user_confirm_count": 3}
    assert pm.has_pending_clarification_for_source(
        _NAME, source="reflection", source_id="ref_active_reopen", initial_evidence=ref_v3,
    ) is False
    asyncio.run(pm._aqueue_correction(
        _NAME, "住在北京", "住在上海", "master",
        new_source="reflection",
        new_source_id="ref_active_reopen",
        new_initial_evidence=ref_v3,
    ))
    reopened_v3 = _read_corrections(tmp_path, _NAME)
    assert len(reopened_v3) == 1 and reopened_v3[0].get("clarification_reopened") is True


def test_manual_keep_old_on_clarification_persists_settlement_marker(tmp_path):
    pm = _make_pm(tmp_path)
    _write_persona(tmp_path, _NAME, {
        "master": {"facts": [{"id": "m1", "text": "住在北京"}]},
    })
    ref_v1 = {
        "id": "ref_manual_ko",
        "entity": "master",
        "text": "住在上海",
        "user_fact_reinforce_count": 1,
        "user_confirm_count": 1,
        "confirmed_at": "2026-11-01T10:00:00",
    }
    asyncio.run(pm._aqueue_correction(
        _NAME, "住在北京", "住在上海", "master",
        new_source="reflection",
        new_source_id="ref_manual_ko",
        new_initial_evidence=ref_v1,
    ))
    rows = _read_corrections(tmp_path, _NAME)
    assert asyncio.run(pm._apply_correction_results(
        _NAME, rows, {0}, [{"index": 0, "action": "needs_confirm"}],
    )) == 1
    assert _read_corrections(tmp_path, _NAME)[0]["status"] == "needs_confirm"

    # User manually resolves the needs_confirm row as keep_old.
    res = asyncio.run(pm.aresolve_correction_manual(_NAME, 0, "keep_old"))
    assert res["action"] == "keep_old"
    assert _read_corrections(tmp_path, _NAME) == []

    # Same unchanged reflection evidence MUST stay paused and NOT re-queue the conflict.
    assert pm.has_pending_clarification_for_source(
        _NAME, source="reflection", source_id="ref_manual_ko", initial_evidence=ref_v1,
    ) is True
    asyncio.run(pm._aqueue_correction(
        _NAME, "住在北京", "住在上海", "master",
        new_source="reflection",
        new_source_id="ref_manual_ko",
        new_initial_evidence=ref_v1,
    ))
    assert _read_corrections(tmp_path, _NAME) == []

    # Genuine new confirmation (count=2) still reopens cleanly.
    ref_v2 = {**ref_v1, "user_confirm_count": 2}
    assert pm.has_pending_clarification_for_source(
        _NAME, source="reflection", source_id="ref_manual_ko", initial_evidence=ref_v2,
    ) is False
    asyncio.run(pm._aqueue_correction(
        _NAME, "住在北京", "住在上海", "master",
        new_source="reflection",
        new_source_id="ref_manual_ko",
        new_initial_evidence=ref_v2,
    ))
    reopened = _read_corrections(tmp_path, _NAME)
    assert len(reopened) == 1 and reopened[0].get("clarification_reopened") is True


@pytest.mark.parametrize("case", ["scoped", "neko_entity", "truncated"])
def test_ineligible_domain_needs_confirm_writes_new_when_old_is_gone(tmp_path, case):
    """When an ineligible-domain row (scoped / neko / truncated) gets needs_confirm
    and old_text is already absent from persona, degrade to keep_both so new_text
    is preserved instead of silently dropped."""
    from memory.scopes import MemorySubject

    pm = _make_pm(tmp_path)
    if case == "scoped":
        subj = MemorySubject.group_chat("qq", "123456")
        section_key = subj.persona_section_key
        _write_persona(tmp_path, _NAME, {
            section_key: {
                **subj.as_entry_fields(),
                "entity": subj.kind,
                "facts": [
                    {"id": "g1", "text": "群名叫开黑小队", **subj.as_entry_fields()},
                ],
            },
        })
        asyncio.run(pm._aqueue_correction(
            _NAME, "群里每周五开黑", "群里改成周六开黑", section_key,
            subject_fields=subj.as_entry_fields(),
        ))
        rows = _read_corrections(tmp_path, _NAME)
        assert asyncio.run(pm._apply_correction_results(
            _NAME, rows, {0}, [{"index": 0, "action": "needs_confirm"}],
        )) == 1
        assert _read_corrections(tmp_path, _NAME) == []
        facts = [f["text"] for f in _read_persona(tmp_path, _NAME)[section_key]["facts"]]
        assert "群名叫开黑小队" in facts
        assert "群里改成周六开黑" in facts
    elif case == "neko_entity":
        _write_persona(tmp_path, _NAME, {
            "neko": {"facts": [{"id": "n1", "text": "喜欢晒太阳"}]},
        })
        asyncio.run(pm._aqueue_correction(
            _NAME, "喜欢吃小鱼干", "喜欢吃三文鱼", "neko",
        ))
        rows = _read_corrections(tmp_path, _NAME)
        assert asyncio.run(pm._apply_correction_results(
            _NAME, rows, {0}, [{"index": 0, "action": "needs_confirm"}],
        )) == 1
        assert _read_corrections(tmp_path, _NAME) == []
        facts = [f["text"] for f in _read_persona(tmp_path, _NAME)["neko"]["facts"]]
        assert "喜欢晒太阳" in facts
        assert "喜欢吃三文鱼" in facts
    else:
        _write_persona(tmp_path, _NAME, {
            "master": {"facts": [{"id": "m1", "text": "养了一只橘猫"}]},
        })
        asyncio.run(pm._aqueue_correction(
            _NAME, "曾经住在北京", "现在搬到了深圳", "master",
        ))
        rows = _read_corrections(tmp_path, _NAME)
        assert asyncio.run(pm._apply_correction_results(
            _NAME, rows, {0}, [{"index": 0, "action": "needs_confirm"}],
            truncated_indices={0},
        )) == 1
        assert _read_corrections(tmp_path, _NAME) == []
        facts = [f["text"] for f in _read_persona(tmp_path, _NAME)["master"]["facts"]]
        assert "养了一只橘猫" in facts
        assert "现在搬到了深圳" in facts


def test_whitespace_padded_conflict_stays_consistent_across_settled_and_sidecar(tmp_path):
    """Whitespace-padded old/new texts must not cause settled pruning or sidecar
    lookups to diverge from arbitration."""
    pm = _make_pm(tmp_path)
    _write_persona(tmp_path, _NAME, {
        "master": {"facts": [{"id": "m1", "text": "住在北京 "}]},
    })
    ref_v1 = {
        "id": "ref_ws_1",
        "entity": "master",
        "text": "住在上海 ",
        "user_fact_reinforce_count": 1,
        "user_confirm_count": 1,
        "confirmed_at": "2026-11-01T10:00:00",
    }
    asyncio.run(pm._aqueue_correction(
        _NAME, "住在北京 ", "住在上海 ", "master",
        new_source="reflection",
        new_source_id="ref_ws_1",
        new_initial_evidence=ref_v1,
    ))
    rows = _read_corrections(tmp_path, _NAME)
    assert asyncio.run(pm._apply_correction_results(
        _NAME, rows, {0}, [{"index": 0, "action": "needs_confirm"}],
    )) == 1
    # Row must remain pending and pickable (not prematurely pruned as settled).
    assert asyncio.run(pm.aprune_settled_clarifications(_NAME)) == 0
    picked = pm.get_due_clarification(_NAME)
    assert picked is not None

    # After manual keep_old, both padded and stripped lookups hit the settled marker.
    res = asyncio.run(pm.aresolve_correction_manual(_NAME, 0, "keep_old"))
    assert res["action"] == "keep_old"
    for old_q, new_q in (("住在北京 ", "住在上海 "), ("住在北京", "住在上海")):
        assert pm._check_settled_clarification_source(
            _NAME,
            entity="master",
            scope=None,
            old_text=old_q,
            new_text=new_q,
            source="reflection",
            source_id="ref_ws_1",
            initial_evidence=ref_v1,
        ) == "skip"


def test_repeated_external_import_fusion_does_not_reopen_waiting_clarification(tmp_path):
    """Re-queuing with the same external_import fusion source_id must not reopen
    a waiting needs_confirm clarification row."""
    pm = _make_pm(tmp_path)
    _write_persona(tmp_path, _NAME, {
        "master": {"facts": [{"id": "m1", "text": "住在北京"}]},
    })
    src_id = "markdown:fusion:master:abc123"
    asyncio.run(pm._aqueue_correction(
        _NAME, "住在北京", "住在上海", "master",
        new_source="external_import",
        new_source_id=src_id,
    ))
    rows = _read_corrections(tmp_path, _NAME)
    assert asyncio.run(pm._apply_correction_results(
        _NAME, rows, {0}, [{"index": 0, "action": "needs_confirm"}],
    )) == 1
    assert _read_corrections(tmp_path, _NAME)[0]["status"] == "needs_confirm"

    # Re-importing the exact same batch leaves the row waiting (not reopened).
    asyncio.run(pm._aqueue_correction(
        _NAME, "住在北京", "住在上海", "master",
        new_source="external_import",
        new_source_id=src_id,
    ))
    after = _read_corrections(tmp_path, _NAME)
    assert len(after) == 1
    assert after[0]["status"] == "needs_confirm"
    assert not after[0].get("clarification_reopened")


def test_promotion_checks_backoff_before_reading_clarification_files(tmp_path, monkeypatch):
    """Reflections still inside backoff must short-circuit before calling
    ahas_pending_clarification_for_source to avoid unnecessary disk reads."""
    from datetime import datetime
    from memory.event_log import EventLog
    from memory.facts import FactStore
    from memory.reflection import ReflectionEngine

    pm = _make_pm(tmp_path)
    cm = pm._config_manager
    monkeypatch.setattr("memory.event_log.get_config_manager", lambda: cm)
    monkeypatch.setattr("memory.facts.get_config_manager", lambda: cm)
    monkeypatch.setattr("memory.reflection.manager.get_config_manager", lambda: cm)
    ev_log = EventLog()
    ev_log._config_manager = cm
    fs = FactStore()
    fs._config_manager = cm
    engine = ReflectionEngine(fs, pm, event_log=ev_log)
    engine._config_manager = cm

    now_iso = datetime.now().isoformat()
    ref_entry = {
        "id": "ref_backoff_first",
        "entity": "master",
        "text": "住在上海",
        "status": "confirmed",
        "reinforcement": 5.0,
        "disputation": 0.0,
        "user_fact_reinforce_count": 2,
        "user_confirm_count": 1,
        "rein_last_signal_at": now_iso,
        "confirmed_at": "2026-11-01T10:00:00",
        "promote_attempt_count": 1,
        "last_promote_attempt_at": now_iso,
    }
    ref_path = os.path.join(str(tmp_path), _NAME, "reflections.json")
    os.makedirs(os.path.dirname(ref_path), exist_ok=True)
    with open(ref_path, "w", encoding="utf-8") as f:
        json.dump([ref_entry], f, ensure_ascii=False)

    clarification_spy = AsyncMock(return_value=False)
    monkeypatch.setattr(pm, "ahas_pending_clarification_for_source", clarification_spy)

    outcome = asyncio.run(engine._apromote_with_merge(_NAME, dict(ref_entry)))
    assert outcome == "skip_retry_pending"
    assert clarification_spy.await_count == 0


def test_external_import_batch_fingerprint_change_never_reopens_clarification(tmp_path):
    """Changing an unrelated entry in an imported file (changing batch fingerprint)
    must neither reopen a waiting clarification nor resurrect a settled one,
    while genuine user chat confirmation still reopens it."""
    pm = _make_pm(tmp_path)
    _write_persona(tmp_path, _NAME, {
        "master": {"facts": [{"id": "m1", "text": "住在北京"}]},
    })
    asyncio.run(pm._aqueue_correction(
        _NAME, "住在北京", "住在上海", "master",
        new_source="external_import",
        new_source_id="markdown:fusion:master:fp_v1",
    ))
    rows = _read_corrections(tmp_path, _NAME)
    assert asyncio.run(pm._apply_correction_results(
        _NAME, rows, {0}, [{"index": 0, "action": "needs_confirm"}],
    )) == 1

    # New batch fingerprint from the same external import source must NOT reopen.
    asyncio.run(pm._aqueue_correction(
        _NAME, "住在北京", "住在上海", "master",
        new_source="external_import",
        new_source_id="markdown:fusion:master:fp_v2",
    ))
    after = _read_corrections(tmp_path, _NAME)
    assert len(after) == 1
    assert after[0]["status"] == "needs_confirm"
    assert not after[0].get("clarification_reopened")

    # After manual keep_old settlement, a third batch fingerprint stays skipped too.
    assert asyncio.run(pm.aresolve_correction_manual(_NAME, 0, "keep_old"))["action"] == "keep_old"
    asyncio.run(pm._aqueue_correction(
        _NAME, "住在北京", "住在上海", "master",
        new_source="external_import",
        new_source_id="markdown:fusion:master:fp_v3",
    ))
    assert _read_corrections(tmp_path, _NAME) == []

    # Direct user chat observation (no external_import source) still queues cleanly.
    asyncio.run(pm._aqueue_correction(
        _NAME, "住在北京", "住在上海", "master",
    ))
    assert len(_read_corrections(tmp_path, _NAME)) == 1


def test_reflection_alias_watermark_merge_preserves_newer_confirmed_at(tmp_path):
    """Merging legacy reflection alias watermarks must keep the chronologically
    newer confirmed_at and only treat strictly newer confirmed_at as fresh evidence."""
    from memory.persona.corrections import (
        _merge_watermark_dict,
        _source_has_new_positive_evidence,
    )

    newer = {"ufr": 2, "uc": 2, "ufc": 0, "confirmed_at": "2026-11-05T10:00:00"}
    older = {"ufr": 1, "uc": 1, "ufc": 0, "confirmed_at": "2026-11-01T10:00:00"}
    merged = _merge_watermark_dict(newer, older)
    assert merged["uc"] == 2
    assert merged["confirmed_at"] == "2026-11-05T10:00:00"

    existing = {
        "seen_evidence_tokens": ["reflection_time_driven:r_alias|ufr=1|uc=1|ufc=0|c=2026-11-01T10:00:00"],
        "seen_source_watermarks": {
            "reflection:r_alias": newer,
            "reflection_time_driven:r_alias": older,
        },
    }
    # Same or older confirmed_at retry must NOT be treated as fresh evidence.
    assert _source_has_new_positive_evidence(
        existing, "reflection", "r_alias",
        {"user_fact_reinforce_count": 2, "user_confirm_count": 2, "confirmed_at": "2026-11-05T10:00:00"},
    ) is False
    assert _source_has_new_positive_evidence(
        existing, "reflection_time_driven", "r_alias",
        {"user_fact_reinforce_count": 2, "user_confirm_count": 2, "confirmed_at": "2026-11-02T10:00:00"},
    ) is False
    # Strictly newer confirmed_at still counts as fresh confirmation even with unchanged count.
    assert _source_has_new_positive_evidence(
        existing, "reflection", "r_alias",
        {"user_fact_reinforce_count": 2, "user_confirm_count": 2, "confirmed_at": "2026-11-06T10:00:00"},
    ) is True


def test_arbitration_matches_whitespace_padded_persona_old_text(tmp_path):
    """A whitespace-padded persona fact must match a stripped queued old_text
    during arbitration so needs_confirm parks cleanly."""
    pm = _make_pm(tmp_path)
    _write_persona(tmp_path, _NAME, {
        "master": {"facts": [{"id": "m1", "text": "住在北京 "}]},
    })
    asyncio.run(pm._aqueue_correction(_NAME, "住在北京", "住在上海", "master"))
    rows = _read_corrections(tmp_path, _NAME)
    assert asyncio.run(pm._apply_correction_results(
        _NAME, rows, {0}, [{"index": 0, "action": "needs_confirm"}],
    )) == 1
    after_rows = _read_corrections(tmp_path, _NAME)
    assert len(after_rows) == 1
    assert after_rows[0]["status"] == "needs_confirm"
    assert [f["text"] for f in _read_persona(tmp_path, _NAME)["master"]["facts"]] == ["住在北京 "]


def test_sidecar_read_failure_never_clobbers_settled_sources(tmp_path, monkeypatch):
    """Transient OSError on reading clarification_state.json must fail closed
    without clobbering existing settled_sources, while confirmed corrupt content
    (such as top-level [] or invalid JSON) is quarantined and self-healed so
    pending_settle_sync rows and pruning never wedge permanently."""
    import builtins
    import glob

    pm = _make_pm(tmp_path)
    state_path = os.path.join(str(tmp_path), _NAME, "clarification_state.json")
    os.makedirs(os.path.dirname(state_path), exist_ok=True)
    valid_content = json.dumps({"settled_sources": {"k1": {"entity": "master"}}})
    with open(state_path, "w", encoding="utf-8") as f:
        f.write(valid_content)

    # 1. Transient OSError fails closed without clobbering existing valid sidecar.
    real_open = builtins.open

    def _transient_open(file, *args, **kwargs):
        if str(file) == state_path:
            raise OSError("temporarily locked")
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", _transient_open)
    assert pm._write_clarification_last_surfaced_at_sync(
        _NAME, 1_700_000_000.0, now=1_700_000_010.0,
    ) is False
    monkeypatch.setattr(builtins, "open", real_open)
    with open(state_path, encoding="utf-8") as f:
        assert f.read() == valid_content

    # 2. Confirmed corrupt sidecar (top-level []) is quarantined and self-healed
    #    on the next aprune_settled_clarifications pass, unblocking pending_settle_sync.
    _write_persona(tmp_path, _NAME, {
        "master": {"facts": [{"id": "m1", "text": "平时不喝咖啡"}]},
    })
    _write_corrections(tmp_path, _NAME, [{
        "correction_id": "clr_heal_sync",
        "entity": "master",
        "old_text": "平时不喝咖啡",
        "new_text": "最近每天喝美式",
        "status": "pending_settle_sync",
        "clarification_reopened": True,
        "seen_source_watermarks": {
            "reflection:ref_heal": {"ufr": 1, "uc": 2, "ufc": 0, "confirmed_at": "2026-11-02T10:00:00"},
        },
        "seen_evidence_tokens": [
            "reflection:ref_heal|ufr=1|uc=2|ufc=0|c=2026-11-02T10:00:00",
        ],
    }])
    with open(state_path, "w", encoding="utf-8") as f:
        f.write("[]")

    assert asyncio.run(pm.aprune_settled_clarifications(_NAME, now=_T0)) == 1
    assert _read_corrections(tmp_path, _NAME) == []
    with open(state_path, encoding="utf-8") as f:
        healed = json.load(f)
    assert isinstance(healed, dict) and healed.get("settled_sources")
    quarantined = glob.glob(f"{state_path}.corrupt-*")
    assert len(quarantined) == 1
    with open(quarantined[0], encoding="utf-8") as f:
        assert f.read() == "[]"

    # 3. Partial sidecar write failure during aprune_settled_clarifications preserves
    #    original queue ordering instead of moving failed rows to the tail.
    _write_persona(tmp_path, _NAME, {
        "master": {
            "facts": [
                {"id": "m1", "text": "平时不喝咖啡"},
                {"id": "m2", "text": "住在北京"},
                {"id": "m3", "text": "养了一只蓝猫"},
            ],
        },
    })
    _write_corrections(tmp_path, _NAME, [
        {
            "correction_id": "row_first_sync",
            "entity": "master",
            "old_text": "平时不喝咖啡",
            "new_text": "最近每天喝美式",
            "status": "pending_settle_sync",
            "clarification_reopened": True,
            "seen_source_watermarks": {
                "reflection:r_order": {"ufr": 1, "uc": 2, "ufc": 0, "confirmed_at": ""},
            },
        },
        {
            "correction_id": "row_middle_active",
            "entity": "master",
            "old_text": "住在北京",
            "new_text": "住在上海",
            "status": "needs_confirm",
            "clarification_marked_at": _T0,
            "clarification_ask_count": 0,
        },
        {
            "correction_id": "row_last_expired",
            "entity": "master",
            "old_text": "养了一只蓝猫",
            "new_text": "养了一只橘猫",
            "status": "needs_confirm",
            "clarification_marked_at": _T0 - (PERSONA_CLARIFICATION_TTL_DAYS + 1) * _DAY,
            "clarification_ask_count": 0,
        },
    ])
    monkeypatch.setattr(pm, "_sync_reopened_settled_markers_sync", lambda *a, **kw: False)
    assert asyncio.run(pm.aprune_settled_clarifications(_NAME, now=_T0 + 60.0)) == 1
    assert [r["correction_id"] for r in _read_corrections(tmp_path, _NAME)] == [
        "row_first_sync", "row_middle_active",
    ]


def test_settled_marker_separates_event_windows_from_windowless_conflicts(tmp_path):
    """A settled windowless conflict must block windowless retries without
    suppressing or falsely marking reopened a distinct windowed conflict."""
    pm = _make_pm(tmp_path)
    _write_persona(tmp_path, _NAME, {
        "master": {"facts": [{"id": "m1", "text": "喜欢喝冰美式"}]},
    })
    ref_v1 = {
        "id": "ref_win_sep",
        "entity": "master",
        "text": "喜欢喝热拿铁",
        "user_fact_reinforce_count": 1,
        "user_confirm_count": 1,
        "confirmed_at": "2026-11-01T10:00:00",
    }
    # Settle windowless conflict via manual keep_old.
    asyncio.run(pm._aqueue_correction(
        _NAME, "喜欢喝冰美式", "喜欢喝热拿铁", "master",
        new_source="reflection",
        new_source_id="ref_win_sep",
        new_initial_evidence=ref_v1,
    ))
    rows = _read_corrections(tmp_path, _NAME)
    assert asyncio.run(pm._apply_correction_results(
        _NAME, rows, {0}, [{"index": 0, "action": "needs_confirm"}],
    )) == 1
    assert asyncio.run(pm.aresolve_correction_manual(_NAME, 0, "keep_old"))["action"] == "keep_old"

    # Unchanged windowless retry stays skipped.
    asyncio.run(pm._aqueue_correction(
        _NAME, "喜欢喝冰美式", "喜欢喝热拿铁", "master",
        new_source="reflection",
        new_source_id="ref_win_sep",
        new_initial_evidence=ref_v1,
    ))
    assert _read_corrections(tmp_path, _NAME) == []

    # Same text with a distinct explicit event window ("冬天") queues normally
    # (NOT skipped by the windowless settlement, and NOT falsely marked reopened
    # even when confirmation count increases).
    ref_v2 = {**ref_v1, "user_confirm_count": 2}
    asyncio.run(pm._aqueue_correction(
        _NAME, "喜欢喝冰美式", "喜欢喝热拿铁", "master",
        new_speaker_provenance={
            "event_when_raw": "冬天",
            "event_start_at": "2026-12-01",
            "event_end_at": "2027-02-28",
        },
        new_source="reflection",
        new_source_id="ref_win_sep",
        new_initial_evidence=ref_v2,
    ))
    queued = _read_corrections(tmp_path, _NAME)
    assert len(queued) == 1
    assert queued[0].get("new_event_when_raw") == "冬天"
    assert queued[0].get("new_event_start_at") == "2026-12-01"
    assert not queued[0].get("clarification_reopened")


def test_reopening_pending_settle_sync_mints_fresh_correction_id_for_keep_new(
    tmp_path, monkeypatch,
):
    """When fresh confirmation reopens a pending_settle_sync row before sidecar
    sync succeeds, a fresh correction_id must be minted so keep_new is not
    skipped as already_applied."""
    import memory.persona.corrections as corr_mod

    pm = _make_pm(tmp_path)
    _write_persona(tmp_path, _NAME, {
        "master": {"facts": [{"id": "m1", "text": "住在北京"}]},
    })
    ref_v1 = {
        "id": "ref_sync_reopen_cid",
        "entity": "master",
        "text": "住在上海",
        "user_fact_reinforce_count": 1,
        "user_confirm_count": 1,
        "confirmed_at": "2026-11-01T10:00:00",
    }
    asyncio.run(pm._aqueue_correction(
        _NAME, "住在北京", "住在上海", "master",
        new_source="reflection",
        new_source_id="ref_sync_reopen_cid",
        new_initial_evidence=ref_v1,
    ))
    rows = _read_corrections(tmp_path, _NAME)
    assert asyncio.run(pm._apply_correction_results(
        _NAME, rows, {0}, [{"index": 0, "action": "needs_confirm"}],
    )) == 1

    # Reopen once with count=2, then resolve as keep_old while sidecar write fails.
    ref_v2 = {**ref_v1, "user_confirm_count": 2}
    asyncio.run(pm._aqueue_correction(
        _NAME, "住在北京", "住在上海", "master",
        new_source="reflection",
        new_source_id="ref_sync_reopen_cid",
        new_initial_evidence=ref_v2,
    ))
    reopened = _read_corrections(tmp_path, _NAME)
    old_cid = reopened[0]["correction_id"]

    orig_atomic = corr_mod.atomic_write_json

    def fail_sidecar_atomic(path, data, **kwargs):
        if str(path).endswith("clarification_state.json"):
            raise OSError("disk temporarily unavailable")
        return orig_atomic(path, data, **kwargs)

    monkeypatch.setattr(corr_mod, "atomic_write_json", fail_sidecar_atomic)
    assert asyncio.run(pm._apply_correction_results(
        _NAME, reopened, {0}, [{"index": 0, "action": "keep_old"}],
    )) == 1

    # Old correction_id is stamped onto the kept persona entry; row waits in pending_settle_sync.
    kept_entry = _read_persona(tmp_path, _NAME)["master"]["facts"][0]
    assert old_cid in (kept_entry.get("applied_correction_ids") or [])
    parked_rows = _read_corrections(tmp_path, _NAME)
    assert len(parked_rows) == 1 and parked_rows[0]["status"] == "pending_settle_sync"

    # Fresh confirmation count=3 arrives BEFORE sidecar recovers -> mints a new correction_id.
    ref_v3 = {**ref_v1, "user_confirm_count": 3}
    asyncio.run(pm._aqueue_correction(
        _NAME, "住在北京", "住在上海", "master",
        new_source="reflection",
        new_source_id="ref_sync_reopen_cid",
        new_initial_evidence=ref_v3,
    ))
    reopened_v3 = _read_corrections(tmp_path, _NAME)
    assert len(reopened_v3) == 1
    assert reopened_v3[0].get("status") is None
    assert reopened_v3[0].get("clarification_reopened") is True
    assert reopened_v3[0]["correction_id"] != old_cid

    # Applying keep_new must NOT be skipped as already_applied!
    assert asyncio.run(pm._apply_correction_results(
        _NAME, reopened_v3, {0}, [{"index": 0, "action": "keep_new"}],
    )) == 1
    assert _read_corrections(tmp_path, _NAME) == []
    assert [f["text"] for f in _read_persona(tmp_path, _NAME)["master"]["facts"]] == ["住在上海"]


def test_sidecar_invalid_utf8_and_pipe_delimiter_and_manual_keep_new_whitespace(tmp_path):
    """Invalid UTF-8 sidecar bytes must be safely ignored on read and quarantined
    + self-healed on write; pipe characters in conflict texts must not collide
    in settled_sources; manual keep_new must replace whitespace-padded old
    persona facts cleanly."""
    import glob

    pm = _make_pm(tmp_path)
    state_path = os.path.join(str(tmp_path), _NAME, "clarification_state.json")
    os.makedirs(os.path.dirname(state_path), exist_ok=True)
    raw_bad = b"\xff\xfe\xfd"
    with open(state_path, "wb") as f:
        f.write(raw_bad)
    assert pm._read_clarification_state_dict(_NAME) == {}
    assert pm._read_clarification_last_surfaced_at(_NAME, now=1_700_000_010.0) is None
    assert pm._write_clarification_last_surfaced_at_sync(_NAME, 1_700_000_000.0, now=1_700_000_010.0) is True
    with open(state_path, encoding="utf-8") as f:
        assert json.load(f).get("last_surfaced_at") == 1_700_000_000.0
    quarantined = glob.glob(f"{state_path}.corrupt-*")
    assert len(quarantined) == 1
    with open(quarantined[0], "rb") as f:
        assert f.read() == raw_bad
    os.remove(state_path)
    os.remove(quarantined[0])

    # Pipe delimiter ambiguity check: (old='A|B', new='C') vs (old='A', new='B|C').
    _write_persona(tmp_path, _NAME, {
        "master": {"facts": [{"id": "m1", "text": "A|B"}, {"id": "m2", "text": "A"}]},
    })
    asyncio.run(pm._aqueue_correction(
        _NAME, "A|B", "C", "master",
        new_source="external_import",
        new_source_id="markdown:fusion:master:fp1",
    ))
    rows = _read_corrections(tmp_path, _NAME)
    assert asyncio.run(pm._apply_correction_results(
        _NAME, rows, {0}, [{"index": 0, "action": "needs_confirm"}],
    )) == 1
    assert asyncio.run(pm.aresolve_correction_manual(_NAME, 0, "keep_old"))["action"] == "keep_old"

    # Second distinct conflict (old='A', new='B|C') from same external import must NOT be skipped!
    asyncio.run(pm._aqueue_correction(
        _NAME, "A", "B|C", "master",
        new_source="external_import",
        new_source_id="markdown:fusion:master:fp1",
    ))
    queued_second = _read_corrections(tmp_path, _NAME)
    assert len(queued_second) == 1
    assert queued_second[0]["old_text"] == "A" and queued_second[0]["new_text"] == "B|C"

    # Manual keep_new replaces whitespace-padded old fact rather than duplicating.
    _write_persona(tmp_path, _NAME, {
        "master": {"facts": [{"id": "m3", "text": "住在北京 "}]},
    })
    _write_corrections(tmp_path, _NAME, [])
    pm2 = _make_pm(tmp_path)
    asyncio.run(pm2._aqueue_correction(_NAME, "住在北京", "住在上海", "master"))
    rows_ws = _read_corrections(tmp_path, _NAME)
    assert asyncio.run(pm2._apply_correction_results(
        _NAME, rows_ws, {0}, [{"index": 0, "action": "needs_confirm"}],
    )) == 1
    assert asyncio.run(pm2.aresolve_correction_manual(_NAME, 0, "keep_new"))["action"] == "keep_new"
    assert [f["text"] for f in _read_persona(tmp_path, _NAME)["master"]["facts"]] == ["住在上海"]


def test_clarification_edge_guards_protected_non_dict_empty_subject_case_and_partial_ack(
    tmp_path, monkeypatch,
):
    """Protected old facts must not enter or surface for clarification; non-dict
    queue items must be skipped safely; empty subject strings must be rejected;
    settled markers must preserve meaningful case; partial clarification ack
    must return False; and event-window changes must not be masked."""
    import memory.persona.corrections as corr_mod
    from app.memory_server import routes as mem_routes
    from tests.fake_clock import patch_module_clock

    pm = _make_pm(tmp_path)
    # 1. Protected old fact cannot enter needs_confirm (even when an unprotected
    #    duplicate precedes it), and reopened needs_confirm must not delete the
    #    protected duplicate via keep_new.
    _write_persona(tmp_path, _NAME, {
        "master": {
            "facts": [
                {"id": "u1", "text": "对花生严重过敏"},
                {"id": "p1", "text": "对花生严重过敏", "protected": True},
            ],
        },
    })
    asyncio.run(pm._aqueue_correction(_NAME, "对花生严重过敏", "偶尔吃一点花生", "master"))
    rows = _read_corrections(tmp_path, _NAME)
    assert asyncio.run(pm._apply_correction_results(
        _NAME, rows, {0}, [{"index": 0, "action": "needs_confirm"}],
    )) == 1
    assert _read_corrections(tmp_path, _NAME) == []

    reopened_protected_row = [{
        "correction_id": "clr_reopen_dup_prot",
        "entity": "master",
        "old_text": "对花生严重过敏",
        "new_text": "偶尔吃一点花生",
        "clarification_reopened": True,
    }]
    _write_corrections(tmp_path, _NAME, reopened_protected_row)
    assert asyncio.run(pm._apply_correction_results(
        _NAME, reopened_protected_row, {0}, [{"index": 0, "action": "needs_confirm"}],
    )) == 1
    facts_after = _read_persona(tmp_path, _NAME)["master"]["facts"]
    assert any(f.get("id") == "p1" and f.get("protected") is True for f in facts_after)
    assert not any(f.get("text") == "偶尔吃一点花生" for f in facts_after)

    # 2. Non-dict element in queue + empty subject_id="" row must not crash or surface.
    _write_persona(tmp_path, _NAME, {
        "master": {"facts": [{"id": "m1", "text": "住在北京"}]},
    })
    _write_corrections(tmp_path, _NAME, [
        None,
        {
            "correction_id": "bad_empty_subject",
            "entity": "master",
            "subject_id": "",
            "old_text": "住在北京",
            "new_text": "住在成都",
            "status": "needs_confirm",
            "clarification_marked_at": _T0,
        },
        {
            "correction_id": "good_row",
            "entity": "master",
            "old_text": "住在北京",
            "new_text": "住在上海",
            "status": "needs_confirm",
            "clarification_marked_at": _T0,
        },
    ])
    picked = pm.get_due_clarification(_NAME, now=_T0 + 60.0)
    assert picked is not None and picked["id"] == "good_row"

    # Once the old fact becomes protected by character-card sync, get_due_clarification skips it.
    _write_persona(tmp_path, _NAME, {
        "master": {"facts": [{"id": "m1", "text": "住在北京", "protected": True}]},
    })
    assert pm.get_due_clarification(_NAME, now=_T0 + 60.0) is None

    # 3. Settled marker preserves meaningful case differences ('US' vs 'us').
    _write_persona(tmp_path, _NAME, {
        "master": {"facts": [{"id": "c1", "text": "Region is EU"}]},
    })
    _write_corrections(tmp_path, _NAME, [])
    pm2 = _make_pm(tmp_path)
    asyncio.run(pm2._aqueue_correction(
        _NAME, "Region is EU", "My code is US", "master",
        new_source="external_import",
        new_source_id="md:fusion:master:fp1",
    ))
    r_case = _read_corrections(tmp_path, _NAME)
    assert asyncio.run(pm2._apply_correction_results(
        _NAME, r_case, {0}, [{"index": 0, "action": "needs_confirm"}],
    )) == 1
    assert asyncio.run(pm2.aresolve_correction_manual(_NAME, 0, "keep_old"))["action"] == "keep_old"
    asyncio.run(pm2._aqueue_correction(
        _NAME, "Region is EU", "My code is us", "master",
        new_source="external_import",
        new_source_id="md:fusion:master:fp1",
    ))
    assert len(_read_corrections(tmp_path, _NAME)) == 1

    # 4. Partial clarification ack in _record_surfaced_clarifications returns False.
    class _PartialPM:
        async def amark_clarification_surfaced(self, name, cids, *, count_ask=True):
            return [cids[0]]

    monkeypatch.setattr(mem_routes.runtime, "persona_manager", _PartialPM())
    assert asyncio.run(mem_routes._record_surfaced_clarifications(_NAME, ["A"])) is True
    assert asyncio.run(mem_routes._record_surfaced_clarifications(_NAME, ["A", "B"])) is False

    # 5. has_pending_clarification_for_source distinguishes event windows on the same reflection ID.
    _write_persona(tmp_path, _NAME, {
        "master": {"facts": [{"id": "e1", "text": "每周一跑步"}]},
    })
    _write_corrections(tmp_path, _NAME, [])
    pm3 = _make_pm(tmp_path)
    ref_mon = {
        "id": "ref_ev_win",
        "entity": "master",
        "text": "每周二跑步",
        "user_fact_reinforce_count": 1,
        "user_confirm_count": 1,
        "confirmed_at": "2026-11-01T10:00:00",
        "event_when_raw": "周一",
        "event_start_at": "2026-11-02",
        "event_end_at": "2026-11-02",
    }
    asyncio.run(pm3._aqueue_correction(
        _NAME, "每周一跑步", "每周二跑步", "master",
        new_speaker_provenance=ref_mon,
        new_source="reflection",
        new_source_id="ref_ev_win",
        new_initial_evidence=ref_mon,
    ))
    r_ev = _read_corrections(tmp_path, _NAME)
    assert asyncio.run(pm3._apply_correction_results(
        _NAME, r_ev, {0}, [{"index": 0, "action": "needs_confirm"}],
    )) == 1
    assert pm3.has_pending_clarification_for_source(
        _NAME, source="reflection", source_id="ref_ev_win", initial_evidence=ref_mon,
    ) is True
    ref_tue = {
        **ref_mon,
        "event_when_raw": "周二",
        "event_start_at": "2026-11-03",
        "event_end_at": "2026-11-03",
    }
    assert pm3.has_pending_clarification_for_source(
        _NAME, source="reflection", source_id="ref_ev_win", initial_evidence=ref_tue,
    ) is False

    # 6. Reopening ignores future-skewed (> now + 60s) timestamps in prior_surfaced
    #    in both async and sync paths, preserving the valid past cooldown timestamp.
    fixed_now = _T0 + 600.0
    valid_ts = fixed_now - 300.0
    future_ts = fixed_now + 7200.0
    patch_module_clock(monkeypatch, corr_mod, time=lambda: fixed_now)
    for use_sync in (False, True):
        state_path = tmp_path / _NAME / "clarification_state.json"
        if state_path.exists():
            state_path.unlink()
        pm_skew = _make_pm(tmp_path)
        _write_persona(tmp_path, _NAME, {
            "master": {
                "facts": [
                    {"id": "s1", "text": "早上不喝茶"},
                    {"id": "s2", "text": "养了一只黑猫"},
                ],
            },
        })
        _write_corrections(tmp_path, _NAME, [
            {
                "correction_id": "clr_skew_valid",
                "entity": "master",
                "old_text": "早上不喝茶",
                "new_text": "早上常喝绿茶",
                "status": "needs_confirm",
                "clarification_marked_at": valid_ts - 60.0,
                "clarification_ask_count": 1,
                "clarification_last_surfaced_at": valid_ts,
            },
            {
                "correction_id": "clr_skew_future",
                "entity": "master",
                "old_text": "养了一只黑猫",
                "new_text": "养了一只白猫",
                "status": "needs_confirm",
                "clarification_marked_at": valid_ts - 30.0,
                "clarification_ask_count": 0,
                "clarification_last_surfaced_at": future_ts,
            },
        ])
        real_write = corr_mod.atomic_write_json

        def _fail_sidecar(path, data, **kwargs):
            if str(path).endswith("clarification_state.json"):
                raise OSError("disk full")
            return real_write(path, data, **kwargs)

        monkeypatch.setattr(corr_mod, "atomic_write_json", _fail_sidecar)
        if use_sync:
            pm_skew._queue_correction(_NAME, "早上不喝茶", "早上常喝绿茶", "master")
        else:
            asyncio.run(pm_skew._aqueue_correction(_NAME, "早上不喝茶", "早上常喝绿茶", "master"))
        monkeypatch.setattr(corr_mod, "atomic_write_json", real_write)
        reopened_skew = next(
            r for r in _read_corrections(tmp_path, _NAME)
            if r["correction_id"] == "clr_skew_valid"
        )
        assert reopened_skew.get("clarification_reopened") is True
        assert reopened_skew.get("clarification_last_surfaced_at") == valid_ts


def test_concurrent_fresh_confirmation_during_initial_arbitration_is_not_parked(tmp_path):
    """Fresh positive confirmation arriving while an initial resolve_corrections
    LLM call is in flight must not be swallowed into a parked needs_confirm row,
    while unchanged alias retries still park normally and protected old facts
    remain untouched."""
    pm = _make_pm(tmp_path)
    _write_persona(tmp_path, _NAME, {
        "master": {"facts": [{"id": "m1", "text": "平时不喝咖啡"}]},
    })
    ref_v1 = {
        "id": "ref_inflight",
        "entity": "master",
        "text": "最近每天喝美式",
        "user_fact_reinforce_count": 1,
        "user_confirm_count": 1,
        "confirmed_at": "2026-11-01T10:00:00",
    }
    asyncio.run(pm._aqueue_correction(
        _NAME, "平时不喝咖啡", "最近每天喝美式", "master",
        new_source="reflection",
        new_source_id="ref_inflight",
        new_initial_evidence=ref_v1,
    ))
    # Snapshot taken when the initial resolve_corrections LLM call starts.
    prompt_snapshot = _read_corrections(tmp_path, _NAME)

    # While the LLM call is in flight, fresh user confirmation advances the watermark.
    ref_v2 = {
        **ref_v1,
        "user_confirm_count": 2,
        "confirmed_at": "2026-11-02T10:00:00",
    }
    asyncio.run(pm._aqueue_correction(
        _NAME, "平时不喝咖啡", "最近每天喝美式", "master",
        new_source="reflection",
        new_source_id="ref_inflight",
        new_initial_evidence=ref_v2,
    ))

    # In-flight needs_confirm verdict applies with refresh_pending=True:
    # must converge to keep_new instead of parking with the advanced watermark.
    assert asyncio.run(pm._apply_correction_results(
        _NAME, prompt_snapshot, {0}, [{"index": 0, "action": "needs_confirm"}],
        refresh_pending=True,
    )) == 1
    assert _read_corrections(tmp_path, _NAME) == []
    assert [f["text"] for f in _read_persona(tmp_path, _NAME)["master"]["facts"]] == ["最近每天喝美式"]

    # Contrast 1: unchanged alias retry in flight does NOT advance evidence rev,
    # so the in-flight needs_confirm verdict still parks cleanly.
    pm2 = _make_pm(tmp_path)
    _write_persona(tmp_path, _NAME, {
        "master": {"facts": [{"id": "m2", "text": "住在北京"}]},
    })
    _write_corrections(tmp_path, _NAME, [])
    ref_alias = {
        "id": "ref_inflight_alias",
        "entity": "master",
        "text": "住在上海",
        "user_fact_reinforce_count": 1,
        "user_confirm_count": 1,
        "confirmed_at": "2026-11-01T10:00:00",
    }
    asyncio.run(pm2._aqueue_correction(
        _NAME, "住在北京", "住在上海", "master",
        new_source="reflection",
        new_source_id="ref_inflight_alias",
        new_initial_evidence=ref_alias,
    ))
    alias_snapshot = _read_corrections(tmp_path, _NAME)
    asyncio.run(pm2._aqueue_correction(
        _NAME, "住在北京", "住在上海", "master",
        new_source="reflection_time_driven",
        new_source_id="ref_inflight_alias",
        new_initial_evidence=ref_alias,
    ))
    assert asyncio.run(pm2._apply_correction_results(
        _NAME, alias_snapshot, {0}, [{"index": 0, "action": "needs_confirm"}],
        refresh_pending=True,
    )) == 1
    parked = _read_corrections(tmp_path, _NAME)
    assert len(parked) == 1 and parked[0]["status"] == "needs_confirm"

    # Contrast 2: concurrent fresh confirmation against a protected old fact
    # still preserves the protected fact (keep_old) and never parks.
    pm3 = _make_pm(tmp_path)
    _write_persona(tmp_path, _NAME, {
        "master": {"facts": [{"id": "p1", "text": "对花生严重过敏", "protected": True}]},
    })
    _write_corrections(tmp_path, _NAME, [])
    ref_prot_v1 = {
        "id": "ref_inflight_prot",
        "entity": "master",
        "text": "偶尔吃一点花生",
        "user_fact_reinforce_count": 1,
        "user_confirm_count": 1,
        "confirmed_at": "2026-11-01T10:00:00",
    }
    asyncio.run(pm3._aqueue_correction(
        _NAME, "对花生严重过敏", "偶尔吃一点花生", "master",
        new_source="reflection",
        new_source_id="ref_inflight_prot",
        new_initial_evidence=ref_prot_v1,
    ))
    prot_snapshot = _read_corrections(tmp_path, _NAME)
    asyncio.run(pm3._aqueue_correction(
        _NAME, "对花生严重过敏", "偶尔吃一点花生", "master",
        new_source="reflection",
        new_source_id="ref_inflight_prot",
        new_initial_evidence={**ref_prot_v1, "user_confirm_count": 2},
    ))
    assert asyncio.run(pm3._apply_correction_results(
        _NAME, prot_snapshot, {0}, [{"index": 0, "action": "needs_confirm"}],
        refresh_pending=True,
    )) == 1
    assert _read_corrections(tmp_path, _NAME) == []
    assert [f["text"] for f in _read_persona(tmp_path, _NAME)["master"]["facts"]] == ["对花生严重过敏"]


def test_c2_pass_cooldown_isolation_reopen_fallback_and_consume(tmp_path, monkeypatch):
    """[PASS] uses a dedicated 2h clock independent of the 6h char / 24h item clocks.

    Verifies:
    1. count_ask=False writes last_pass_at (not last_surfaced_at) so another item
       surfaces after 2h without waiting 6h.
    2. Reopening a [PASS]-only row while sidecar writes fail falls back to
       clarification_last_surfaced_at without stamping clarification_last_counted_at,
       so a fresh process honors only the 2h pass cooldown.
    3. Manual resolution and arbitration consumption of a [PASS]-only row persist
       last_pass_at (2h) instead of last_surfaced_at (6h), while asked rows
       persist last_surfaced_at (6h).
    4. A row asked once (t0) and later [PASS]ed after 24h (t0 + 25h) preserves
       its counted timestamp and only enters a 2h pass cooldown after the [PASS].
    5. Reopened-race recording routes count_ask=True to 6h last_surfaced_at.
    """
    import memory.persona.corrections as corr_mod
    from tests.fake_clock import patch_module_clock

    char_cooldown = PERSONA_CLARIFICATION_SURFACE_COOLDOWN_HOURS * _HOUR
    item_cooldown = PERSONA_CLARIFICATION_ITEM_COOLDOWN_HOURS * _HOUR
    pass_cooldown = PERSONA_CLARIFICATION_PASS_COOLDOWN_HOURS * _HOUR
    fixed_now = _T0 + 600.0
    patch_module_clock(monkeypatch, corr_mod, time=lambda: fixed_now)

    # 1. [PASS] writes only last_pass_at; another item surfaces after 2h (not 6h).
    pm = _make_pm(tmp_path)
    _write_persona(tmp_path, _NAME, {
        "master": {
            "facts": [
                {"id": "m1", "text": "平时不喝咖啡"},
                {"id": "m2", "text": "养了一只蓝猫"},
            ],
        },
    })
    _write_corrections(tmp_path, _NAME, [
        {
            "correction_id": "clr_p1",
            "entity": "master",
            "old_text": "平时不喝咖啡",
            "new_text": "最近每天喝美式",
            "status": "needs_confirm",
            "clarification_marked_at": _T0,
            "clarification_ask_count": 0,
            "clarification_last_surfaced_at": None,
        },
        {
            "correction_id": "clr_p2",
            "entity": "master",
            "old_text": "养了一只蓝猫",
            "new_text": "养了一只橘猫",
            "status": "needs_confirm",
            "clarification_marked_at": _T0 + 60,
            "clarification_ask_count": 0,
            "clarification_last_surfaced_at": None,
        },
    ])
    t_pass = fixed_now
    assert asyncio.run(
        pm.amark_clarification_surfaced(_NAME, ["clr_p1"], count_ask=False, now=t_pass)
    ) == ["clr_p1"]
    sidecar_path = tmp_path / _NAME / "clarification_state.json"
    with open(sidecar_path, encoding="utf-8") as f:
        sidecar_data = json.load(f)
    assert sidecar_data.get("last_pass_at") == pytest.approx(t_pass)
    assert "last_surfaced_at" not in sidecar_data
    assert pm.get_due_clarification(_NAME, now=t_pass + pass_cooldown - 60) is None
    assert pm.get_due_clarification(_NAME, now=t_pass + pass_cooldown + 60)["id"] == "clr_p1"

    # 2. Reopening a [PASS]-only row when sidecar writes fail keeps 2h fallback (not 6h).
    sidecar_path.unlink()
    pm_fail = _make_pm(tmp_path)
    _write_corrections(tmp_path, _NAME, [
        {
            "correction_id": "clr_pass_reopen",
            "entity": "master",
            "old_text": "平时不喝咖啡",
            "new_text": "最近每天喝美式",
            "status": "needs_confirm",
            "clarification_marked_at": _T0,
            "clarification_ask_count": 0,
            "clarification_last_surfaced_at": t_pass,
        },
        {
            "correction_id": "clr_waiter",
            "entity": "master",
            "old_text": "养了一只蓝猫",
            "new_text": "养了一只橘猫",
            "status": "needs_confirm",
            "clarification_marked_at": _T0 + 60,
            "clarification_ask_count": 0,
            "clarification_last_surfaced_at": None,
        },
    ])
    real_write = corr_mod.atomic_write_json

    def _fail_sidecar(path, data, **kwargs):
        if str(path).endswith("clarification_state.json"):
            raise OSError("disk full")
        return real_write(path, data, **kwargs)

    monkeypatch.setattr(corr_mod, "atomic_write_json", _fail_sidecar)
    asyncio.run(pm_fail._aqueue_correction(_NAME, "平时不喝咖啡", "最近每天喝美式", "master"))
    monkeypatch.setattr(corr_mod, "atomic_write_json", real_write)

    reopened_row = next(
        r for r in _read_corrections(tmp_path, _NAME) if r["correction_id"] == "clr_pass_reopen"
    )
    assert reopened_row.get("clarification_reopened") is True
    assert reopened_row.get("clarification_last_surfaced_at") == pytest.approx(t_pass)
    assert "clarification_last_counted_at" not in reopened_row

    fresh_pm = _make_pm(tmp_path)
    assert fresh_pm.get_due_clarification(_NAME, now=t_pass + pass_cooldown - 60) is None
    assert fresh_pm.get_due_clarification(_NAME, now=t_pass + pass_cooldown + 60)["id"] == "clr_waiter"

    # 3. Manual resolve of a [PASS]-only row writes last_pass_at (2h) rather than last_surfaced_at (6h).
    if sidecar_path.exists():
        sidecar_path.unlink()
    pm_manual = _make_pm(tmp_path)
    _write_corrections(tmp_path, _NAME, [
        {
            "correction_id": "clr_manual_pass",
            "entity": "master",
            "old_text": "平时不喝咖啡",
            "new_text": "最近每天喝美式",
            "status": "needs_confirm",
            "clarification_marked_at": _T0,
            "clarification_ask_count": 0,
            "clarification_last_surfaced_at": t_pass,
        },
        {
            "correction_id": "clr_manual_next",
            "entity": "master",
            "old_text": "养了一只蓝猫",
            "new_text": "养了一只橘猫",
            "status": "needs_confirm",
            "clarification_marked_at": _T0 + 60,
            "clarification_ask_count": 0,
            "clarification_last_surfaced_at": None,
        },
    ])
    assert asyncio.run(pm_manual.aresolve_correction_manual(_NAME, 0, "keep_old"))["action"] == "keep_old"
    with open(sidecar_path, encoding="utf-8") as f:
        manual_sidecar = json.load(f)
    assert manual_sidecar.get("last_pass_at") == pytest.approx(t_pass)
    assert "last_surfaced_at" not in manual_sidecar
    assert pm_manual.get_due_clarification(_NAME, now=t_pass + pass_cooldown - 60) is None
    assert pm_manual.get_due_clarification(_NAME, now=t_pass + pass_cooldown + 60)["id"] == "clr_manual_next"

    # 3b. Arbitration consumption of a [PASS]-only row also persists last_pass_at (2h), not 6h.
    if sidecar_path.exists():
        sidecar_path.unlink()
    pm_consume = _make_pm(tmp_path)
    _write_corrections(tmp_path, _NAME, [
        {
            "correction_id": "clr_consume_pass",
            "entity": "master",
            "old_text": "平时不喝咖啡",
            "new_text": "最近每天喝美式",
            "clarification_reopened": True,
            "clarification_last_surfaced_at": t_pass,
        },
        {
            "correction_id": "clr_consume_next",
            "entity": "master",
            "old_text": "养了一只蓝猫",
            "new_text": "养了一只橘猫",
            "status": "needs_confirm",
            "clarification_marked_at": _T0 + 60,
            "clarification_ask_count": 0,
            "clarification_last_surfaced_at": None,
        },
    ])
    consume_rows = _read_corrections(tmp_path, _NAME)
    assert asyncio.run(
        pm_consume._apply_correction_results(_NAME, consume_rows, {0}, [{"index": 0, "action": "keep_old"}])
    ) == 1
    with open(sidecar_path, encoding="utf-8") as f:
        consume_sidecar = json.load(f)
    assert consume_sidecar.get("last_pass_at") == pytest.approx(t_pass)
    assert "last_surfaced_at" not in consume_sidecar
    assert pm_consume.get_due_clarification(_NAME, now=t_pass + pass_cooldown - 60) is None
    assert pm_consume.get_due_clarification(_NAME, now=t_pass + pass_cooldown + 60)["id"] == "clr_consume_next"

    # 4. Asked once at t_ask, then [PASS]ed after 24h at t_pass2 -> only 2h pass cooldown applies.
    if sidecar_path.exists():
        sidecar_path.unlink()
    pm_mix = _make_pm(tmp_path)
    t_ask = _T0
    t_pass2 = t_ask + item_cooldown + _HOUR
    _write_corrections(tmp_path, _NAME, [
        {
            "correction_id": "clr_mix",
            "entity": "master",
            "old_text": "平时不喝咖啡",
            "new_text": "最近每天喝美式",
            "status": "needs_confirm",
            "clarification_marked_at": _T0 - 60,
            "clarification_ask_count": 1,
            "clarification_last_surfaced_at": t_ask,
            "clarification_last_counted_at": t_ask,
        },
    ])
    assert asyncio.run(
        pm_mix.amark_clarification_surfaced(_NAME, ["clr_mix"], count_ask=False, now=t_pass2)
    ) == ["clr_mix"]
    row_mix = _read_corrections(tmp_path, _NAME)[0]
    assert row_mix["clarification_last_counted_at"] == pytest.approx(t_ask)
    assert row_mix["clarification_last_surfaced_at"] == pytest.approx(t_pass2)
    assert pm_mix.get_due_clarification(_NAME, now=t_pass2 + pass_cooldown - 60) is None
    assert pm_mix.get_due_clarification(_NAME, now=t_pass2 + pass_cooldown + 60)["id"] == "clr_mix"

    # 5. Reopened-race delivery (count_ask=True) persists 6h last_surfaced_at.
    if sidecar_path.exists():
        sidecar_path.unlink()
    pm_race = _make_pm(tmp_path)
    t_race = fixed_now
    _write_corrections(tmp_path, _NAME, [
        {
            "correction_id": "clr_race_asked",
            "entity": "master",
            "old_text": "平时不喝咖啡",
            "new_text": "最近每天喝美式",
            "clarification_reopened": True,
        },
        {
            "correction_id": "clr_race_other",
            "entity": "master",
            "old_text": "养了一只蓝猫",
            "new_text": "养了一只橘猫",
            "status": "needs_confirm",
            "clarification_marked_at": _T0 + 60,
            "clarification_ask_count": 0,
            "clarification_last_surfaced_at": None,
        },
    ])
    assert asyncio.run(
        pm_race.amark_clarification_surfaced(_NAME, ["clr_race_asked"], count_ask=True, now=t_race)
    ) == ["clr_race_asked"]
    assert pm_race.get_due_clarification(_NAME, now=t_race + pass_cooldown + 60) is None
    assert pm_race.get_due_clarification(_NAME, now=t_race + char_cooldown - 60) is None
    assert pm_race.get_due_clarification(_NAME, now=t_race + char_cooldown + 60)["id"] == "clr_race_other"

    # 6. Pre-existing reopened row A carrying an older counted_at advances BOTH
    # counted_at and surfaced_at when sidecar writes fail while a newer asked row B
    # is present, so deleting B later never downgrades A's 6h asked cooldown to 2h [PASS].
    if sidecar_path.exists():
        sidecar_path.unlink()
    pm_adv = _make_pm(tmp_path)
    t_old_ask = fixed_now - 4 * _HOUR
    t_new_ask = fixed_now - 60.0
    _write_persona(tmp_path, _NAME, {
        "master": {
            "facts": [
                {"id": "m1", "text": "平时不喝咖啡"},
                {"id": "m2", "text": "养了一只蓝猫"},
                {"id": "m3", "text": "住在南京"},
            ],
        },
    })
    _write_corrections(tmp_path, _NAME, [
        {
            "correction_id": "clr_reopened_old",
            "entity": "master",
            "old_text": "平时不喝咖啡",
            "new_text": "最近每天喝美式",
            "clarification_reopened": True,
            "clarification_last_counted_at": t_old_ask,
            "clarification_last_surfaced_at": t_old_ask,
        },
        {
            "correction_id": "clr_asked_newer",
            "entity": "master",
            "old_text": "养了一只蓝猫",
            "new_text": "养了一只橘猫",
            "status": "needs_confirm",
            "clarification_marked_at": t_old_ask,
            "clarification_ask_count": 1,
            "clarification_last_counted_at": t_new_ask,
            "clarification_last_surfaced_at": t_new_ask,
        },
        {
            "correction_id": "clr_third",
            "entity": "master",
            "old_text": "住在南京",
            "new_text": "住在杭州",
            "status": "needs_confirm",
            "clarification_marked_at": t_old_ask + 60,
            "clarification_ask_count": 0,
            "clarification_last_surfaced_at": None,
        },
    ])
    monkeypatch.setattr(corr_mod, "atomic_write_json", _fail_sidecar)
    asyncio.run(pm_adv._aqueue_correction(_NAME, "爱吃甜食", "改吃清淡", "master"))
    monkeypatch.setattr(corr_mod, "atomic_write_json", real_write)

    rows_adv = _read_corrections(tmp_path, _NAME)
    reopened_a = next(r for r in rows_adv if r["correction_id"] == "clr_reopened_old")
    assert reopened_a["clarification_last_counted_at"] == pytest.approx(t_new_ask)
    assert reopened_a["clarification_last_surfaced_at"] == pytest.approx(t_new_ask)

    # Drop B (simulating manual deletion while sidecar stayed unwritable) and restart.
    _write_corrections(
        tmp_path, _NAME, [r for r in rows_adv if r.get("correction_id") != "clr_asked_newer"],
    )
    fresh_adv = _make_pm(tmp_path)
    assert fresh_adv.get_due_clarification(_NAME, now=t_new_ask + pass_cooldown + 60) is None
    assert fresh_adv.get_due_clarification(_NAME, now=t_new_ask + char_cooldown - 60) is None
    assert fresh_adv.get_due_clarification(_NAME, now=t_new_ask + char_cooldown + 60)["id"] == "clr_third"


def test_clarification_sidecar_utf8_bom_and_unique_corrupt_quarantine(tmp_path, monkeypatch):
    """Sidecar readers tolerate UTF-8 BOM without quarantining, and repeated
    corrupt quarantines within the same wall-clock second get distinct filenames."""
    import glob
    import memory.persona.corrections as corr_mod
    from tests.fake_clock import patch_module_clock

    pm = _make_pm(tmp_path)
    char_dir = tmp_path / _NAME
    char_dir.mkdir(parents=True, exist_ok=True)
    state_path = char_dir / "clarification_state.json"

    # 1. UTF-8 with BOM reads cleanly across all sidecar readers without quarantining.
    t_bom = _T0 + 300.0
    payload = {"last_surfaced_at": t_bom, "last_pass_at": t_bom - 60.0, "settled_markers": {"k": {"v": 1}}}
    state_path.write_text(json.dumps(payload), encoding="utf-8-sig")

    assert pm._read_clarification_state_dict(_NAME) == payload
    assert pm._read_clarification_state_dict_strict(_NAME) == payload
    assert pm._read_clarification_last_surfaced_at(_NAME, now=t_bom + 10.0) == pytest.approx(t_bom)
    assert pm._read_clarification_cooldown_at(_NAME, field="last_pass_at", now=t_bom + 10.0) == pytest.approx(t_bom - 60.0)
    assert glob.glob(f"{state_path}.corrupt-*") == []

    # 2. Two corrupt quarantines in the exact same second produce two distinct files.
    patch_module_clock(monkeypatch, corr_mod, time=lambda: 1_750_000_000.0)
    state_path.write_text("{corrupt-1", encoding="utf-8")
    assert pm._read_clarification_state_dict_strict(_NAME) == {}
    state_path.write_text("{corrupt-2", encoding="utf-8")
    assert pm._read_clarification_state_dict_strict(_NAME) == {}

    quarantined = sorted(glob.glob(f"{state_path}.corrupt-1750000000-*"))
    assert len(quarantined) == 2
    assert {open(p, encoding="utf-8").read() for p in quarantined} == {"{corrupt-1", "{corrupt-2"}






