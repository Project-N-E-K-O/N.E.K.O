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

"""Regression contracts for Memory P0 prompt hardening (slice 4).

Covers four fixes in ``config/prompts/prompts_memory.py`` across all 8 locales:

1. P-01: ``PINNED_FACT_RESOLVE_PROMPT`` preserves the Simplified-Chinese block
   watermarks verbatim across every locale (including ``zh-TW``).
2. P-02a: ``PERSONA_CORRECTION_PROMPT`` includes coarse ``high/medium/low``
   trust guidance in every locale, including ``zh-TW`` in Traditional Chinese.
3. P-02b: ``FACT_EXTRACTION_AI_AWARE_PROMPT`` inlines the 1-10 importance
   rubric and relative-time ``event_when`` JSON schema in every locale (no
   dangling base-prompt reference), and pairs ``KNOWN_POOL`` delimiters in
   below/above style while keeping the conversation watermark Simplified.
4. P-02c: ``HISTORY_REVIEW_PROMPT`` in ``es`` and ``pt`` carries the full
   issue/point rules including the prior-memo retention and pronoun rule
   (matching ``MEMORY_MEMO_WITH_SUMMARY``) while preserving all ``%s`` and
   ``{MASTER_NAME}`` placeholders.
"""
from __future__ import annotations

import re

import pytest

from config.prompts.prompts_memory import (
    FACT_EXTRACTION_AI_AWARE_PROMPT,
    HISTORY_REVIEW_PROMPT,
    PERSONA_CORRECTION_PROMPT,
    PINNED_FACT_RESOLVE_PROMPT,
)
from config.prompts.prompts_sys import MEMORY_MEMO_WITH_SUMMARY
from config.prompts.prompts_visit import find_visit_forbidden_terms
from tests.unit.test_prompt_marker_pairs_are_dual import _pairs_in

LOCALES = ("zh", "zh-TW", "en", "ja", "ko", "ru", "es", "pt")
_UPPER_PLACEHOLDER_RE = re.compile(r"\{[A-Z_]+\}")
_FORMAT_FIELD_RE = re.compile(r"(?<!\{)\{([A-Za-z_][A-Za-z0-9_]*)\}(?!\})")
_PERCENT_S_RE = re.compile(r"%s")


# ── P-01: PINNED_FACT_RESOLVE_PROMPT watermarks ─────────────────────


_ZONE_OPEN = "======以下为常驻区现有条目======"
_ZONE_CLOSE = "======以上为常驻区现有条目======"
_CAND_OPEN = "======以下为新候选======"
_CAND_CLOSE = "======以上为新候选======"


def test_pinned_fact_resolve_prompt_covers_all_locales():
    assert set(PINNED_FACT_RESOLVE_PROMPT) == set(LOCALES)


@pytest.mark.parametrize("lang", LOCALES)
def test_pinned_fact_resolve_prompt_preserves_watermarks_and_placeholders(lang):
    text = PINNED_FACT_RESOLVE_PROMPT[lang]
    for marker in (_ZONE_OPEN, _ZONE_CLOSE, _CAND_OPEN, _CAND_CLOSE):
        assert text.count(marker) == 1, (lang, marker)

    assert text.count("======以上为") == 2, lang
    assert (
        text.index(_ZONE_OPEN)
        < text.index("{ZONE}")
        < text.index(_ZONE_CLOSE)
        < text.index(_CAND_OPEN)
        < text.index("{CANDIDATES}")
        < text.index(_CAND_CLOSE)
    ), lang

    assert set(_UPPER_PLACEHOLDER_RE.findall(text)) == {
        "{LANLAN_NAME}",
        "{MASTER_NAME}",
        "{TODAY}",
        "{ZONE}",
        "{CANDIDATES}",
    }, lang
    assert find_visit_forbidden_terms(text) == [], lang


# ── P-02a: PERSONA_CORRECTION_PROMPT trust guidance ─────────────────


_MEMORY_ENTRIES_OPEN = "======以下为记忆条目======"
_MEMORY_ENTRIES_CLOSE = "======以上为记忆条目======"


def test_persona_correction_prompt_covers_all_locales():
    assert set(PERSONA_CORRECTION_PROMPT) == set(LOCALES)


@pytest.mark.parametrize("lang", LOCALES)
def test_persona_correction_prompt_carries_trust_guidance_and_formats(lang):
    text = PERSONA_CORRECTION_PROMPT[lang]
    assert _MEMORY_ENTRIES_OPEN in text and _MEMORY_ENTRIES_CLOSE in text, lang
    assert "high/medium/low" in text, lang
    assert "trust" in text.lower(), lang

    # Guidance sits between the closing entry delimiter and the action list.
    close_pos = text.index(_MEMORY_ENTRIES_CLOSE)
    trust_pos = text.lower().index("trust")
    merge_pos = text.index("- merge:")
    assert close_pos < trust_pos < merge_pos, lang

    assert set(_FORMAT_FIELD_RE.findall(text)) == {"count", "pairs"}, lang
    rendered = text.format(count=2, pairs="[0] old vs new")
    assert "2" in rendered and "[0] old vs new" in rendered
    assert find_visit_forbidden_terms(text) == [], lang


def test_persona_correction_prompt_zh_tw_uses_traditional_trust_guidance():
    zh_tw = PERSONA_CORRECTION_PROMPT["zh-TW"]
    assert "trust 僅使用 high/medium/low 粗粒度檔位；只把它當作來源線索，不要推斷精確分數。" in zh_tw
    for simplified_fragment in ("仅使用", "档位", "当作", "来源线索", "推断", "精确分数"):
        assert simplified_fragment not in zh_tw


# ── P-02b: FACT_EXTRACTION_AI_AWARE_PROMPT rubric, event_when, delimiters


_DANGLING_BASE_RUBRIC_REFS = (
    "same rubric as base extraction",
    "基本抽出と同じ基準",
    "기본 추출과 동일 기준",
    "те же критерии, что и базовое извлечение",
    "mismo baremo que extracción base",
    "mesmo critério da extração base",
)

_LEGACY_START_END_POOL_MARKERS = (
    "End known facts pool",
    "既知事実プール終わり",
    "기지 사실 풀 끝",
    "Конец пула известных фактов",
    "Fin de la reserva de hechos conocidos",
    "Fim do pool de fatos conhecidos",
)

_EVENT_WHEN_SCHEMA = '{"start": {"offset": <int>, "unit": "<unit>"}, "end": {...}}'
_DIALOGUE_OPEN = "======以下为对话======"
_DIALOGUE_CLOSE = "======以上为对话======"


def test_fact_extraction_ai_aware_prompt_covers_all_locales():
    assert set(FACT_EXTRACTION_AI_AWARE_PROMPT) == set(LOCALES)


@pytest.mark.parametrize("lang", LOCALES)
def test_fact_extraction_ai_aware_inlines_rubric_and_event_when_schema(lang):
    text = FACT_EXTRACTION_AI_AWARE_PROMPT[lang]
    for tier in ("10 =", "8-9 =", "6-7 =", "5 =", "1-4 ="):
        assert tier in text, (lang, tier)
    assert _EVENT_WHEN_SCHEMA in text, lang

    if lang not in ("zh", "zh-TW"):
        for dangling in _DANGLING_BASE_RUBRIC_REFS:
            assert dangling not in text, (lang, dangling)

    assert set(_UPPER_PLACEHOLDER_RE.findall(text)) == {
        "{LANLAN_NAME}",
        "{MASTER_NAME}",
        "{KNOWN_POOL}",
        "{CONVERSATION}",
        "{NOW}",
    }, lang


@pytest.mark.parametrize("lang", LOCALES)
def test_fact_extraction_ai_aware_uses_paired_known_pool_delimiters_and_watermark(lang):
    text = FACT_EXTRACTION_AI_AWARE_PROMPT[lang]
    for legacy in _LEGACY_START_END_POOL_MARKERS:
        assert legacy not in text, (lang, legacy)

    # Conversation watermark stays Simplified in every locale.
    assert text.count(_DIALOGUE_OPEN) == 1, lang
    assert text.count(_DIALOGUE_CLOSE) == 1, lang
    assert text.index(_DIALOGUE_OPEN) < text.index("{CONVERSATION}") < text.index(_DIALOGUE_CLOSE)

    # Exactly two delimiter pairs: KNOWN_POOL (localized below/above) and CONVERSATION (watermark).
    pairs = list(_pairs_in(text))
    assert len(pairs) == 2, (lang, pairs)
    assert all(same_family for _, _, same_family in pairs), (lang, pairs)

    pool_open_body, pool_close_body, _ = pairs[0]
    pool_open = f"======{pool_open_body}======"
    pool_close = f"======{pool_close_body}======"
    assert text.index(pool_open) < text.index("{KNOWN_POOL}") < text.index(pool_close) < text.index(_DIALOGUE_OPEN)


# ── P-02c: HISTORY_REVIEW_PROMPT es/pt Point3 and 8-locale symmetry ──


_HISTORY_OPEN = "======以下为对话历史======"
_HISTORY_CLOSE = "======以上为对话历史======"

_ISSUE_TAGS = {
    "zh": "问题",
    "zh-TW": "問題",
    "en": "Issue",
    "ja": "問題",
    "ko": "문제",
    "ru": "Проблема",
    "es": "Problema",
    "pt": "Problema",
}

_POINT_TAGS = {
    "zh": "要点",
    "zh-TW": "要點",
    "en": "Point",
    "ja": "要点",
    "ko": "요점",
    "ru": "Пункт",
    "es": "Punto",
    "pt": "Ponto",
}


def test_history_review_prompt_covers_all_locales():
    assert set(HISTORY_REVIEW_PROMPT) == set(LOCALES)


@pytest.mark.parametrize("lang", LOCALES)
def test_history_review_prompt_preserves_placeholders_tags_and_watermarks(lang):
    text = HISTORY_REVIEW_PROMPT[lang]
    assert len(_PERCENT_S_RE.findall(text)) == 5, lang
    assert text.count("{MASTER_NAME}") == 1, lang
    assert _HISTORY_OPEN in text and _HISTORY_CLOSE in text, lang

    rendered = (text % ("Alice", "Neko", "[source_index=0] hi", "Alice", "Neko")).replace(
        "{MASTER_NAME}", "Alice"
    )
    assert "%s" not in rendered and "{MASTER_NAME}" not in rendered, lang

    issue_tag = _ISSUE_TAGS[lang]
    for i in range(1, 7):
        assert f"<{issue_tag}{i}>" in text and f"</{issue_tag}{i}>" in text, (lang, i)

    point_tag = _POINT_TAGS[lang]
    for i in range(1, 6):
        assert f"<{point_tag}{i}>" in text and f"</{point_tag}{i}>" in text, (lang, i)

    assert "Game Module Memory Record" in text, lang
    assert "Game Module Postgame Record" in text, lang
    assert find_visit_forbidden_terms(text) == [], lang


@pytest.mark.parametrize(
    ("lang", "point3_tag", "forbid_delete_phrase", "pronoun_word"),
    [
        ("es", "Punto3", "NO debes eliminarlo", "pronombres"),
        ("pt", "Ponto3", "NÃO deve removê-lo", "pronomes"),
    ],
)
def test_history_review_es_pt_point3_protects_prior_memo_and_pronouns(
    lang, point3_tag, forbid_delete_phrase, pronoun_word
):
    text = HISTORY_REVIEW_PROMPT[lang]
    memo_prefix = MEMORY_MEMO_WITH_SUMMARY[lang].split(":", 1)[0]
    match = re.search(rf"<{point3_tag}>(.*?)</{point3_tag}>", text, flags=re.S)
    assert match is not None, (lang, point3_tag)
    point3 = match.group(1)

    assert memo_prefix in point3, (lang, memo_prefix)
    assert forbid_delete_phrase in point3, (lang, forbid_delete_phrase)
    assert pronoun_word in point3.lower(), (lang, pronoun_word)
