# Copyright 2025-2026 Project N.E.K.O. Team
# SPDX-License-Identifier: Apache-2.0
"""Shared locale lookup for chat and the plugin host, without importing either runtime."""

import json
from functools import lru_cache
from pathlib import Path

from utils.language_utils import get_global_language_full, normalize_language_code

_STATIC_LOCALES_DIR = Path(__file__).resolve().parents[1] / "static" / "locales"


@lru_cache(maxsize=16)
def _load_locale_messages(locale_code: str) -> dict:
    try:
        with (_STATIC_LOCALES_DIR / f"{locale_code}.json").open("r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def get_locale_text(language: str | None, dotted_key: str, fallback: str) -> str:
    """Look up ``dotted_key`` (e.g. ``visit.debrief.question``) in ``static/locales``; ``fallback`` when absent.

    Language chain: explicit ``language`` (else the global full code), its
    short code, ``en``, ``zh-CN`` (``zh-TW`` is kept, issue #2500).
    """
    # Fallback must use full locale. format='full' below preserves existing orthography but cannot recover
    # lost distinctions: get_global_language() returns short codes, collapsing traditional Chinese to
    # zh before entry, then expanding to zh-CN so static/locales/zh-TW.json is never read
    # (issue #2500). Explicit language arguments still take precedence.
    raw_lang = language or get_global_language_full()
    try:
        lang_full = normalize_language_code(raw_lang, format='full')
    except Exception:
        lang_full = raw_lang or 'en'
    try:
        lang_short = normalize_language_code(raw_lang, format='short')
    except Exception:
        lang_short = 'en'

    candidates: list[str] = []
    for candidate in (lang_full, lang_short, 'en', 'zh-CN'):
        if candidate and candidate not in candidates:
            candidates.append(candidate)

    for locale_code in candidates:
        cursor = _load_locale_messages(locale_code)
        for part in dotted_key.split('.'):
            if not isinstance(cursor, dict):
                cursor = None
                break
            cursor = cursor.get(part)
        if isinstance(cursor, str) and cursor.strip():
            return cursor
    return fallback
