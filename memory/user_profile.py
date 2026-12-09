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

"""Shared cross-character user profile with lightweight dialectic synthesis.

Storage & cloudsave contract
----------------------------
- Persisted at ``memory/_user_profile.json`` (derived, rebuildable cache at the
  memory root, intentionally NOT in ``MANAGED_MEMORY_FILENAMES`` so mixed-version
  cloudsave clients never reject sync snapshots).
- No long-lived in-process state cache: every read inspects disk under a
  module-level file lock so cloud restores, resets, or reloads never leave stale
  state behind.
- Read paths never create character directories and never mutate ``characters.json``.
- Privacy, provenance & isolation:
  * Only private-chat user-side evidence from opted-in characters enters
    synthesis (scoped group/member/person entries, permanently suppressed rows,
    protected card entries, and ``ai_disclosure`` rows are strictly excluded).
  * Characters may opt out via ``share_user_profile = False`` (under
    ``_reserved`` or legacy top-level key); opted-out characters neither
    contribute evidence/activity nor receive shared profile injections.
  * Every synthesized profile entry carries stable ``source_keys`` linking back
    to its supporting private-chat evidence; opt-out, deletion, or permanent
    suppression of supporting evidence deterministically invalidates derived
    entries on read and prunes them on maintenance.
  * Local 0-LLM activity rhythm statistics are bucketed per character so an
    opted-out character's samples are excluded immediately; they track only
    user-utterance timestamps and are never gated by screen/OS privacy mode.
  * Raw profile text and private evidence never go to ``logger`` (only counts,
    IDs, and short fingerprint prefixes).
"""

from __future__ import annotations

import asyncio
from contextlib import closing
from collections.abc import Awaitable, Callable
from datetime import datetime
import hashlib
import inspect
import json
import math
import os
from pathlib import Path
import re
import secrets
import sqlite3
import threading
import time
from typing import Any, Mapping

from config import (
    MEMORY_LLM_HARD_TIMEOUT_SECONDS,
    USER_PROFILE_COLD_START_MIN_EVIDENCE,
    USER_PROFILE_CONCERN_DEFAULT_TTL_DAYS,
    USER_PROFILE_CONCERN_MAX_TTL_DAYS,
    USER_PROFILE_CONCERN_MIN_TTL_DAYS,
    USER_PROFILE_DIALOG_RENDER_MAX_TOKENS,
    USER_PROFILE_FILENAME,
    USER_PROFILE_INCREMENTAL_INTERVAL_HOURS,
    USER_PROFILE_INCREMENTAL_MAX_OUTPUT_TOKENS,
    USER_PROFILE_ITEM_TEXT_MAX_TOKENS,
    USER_PROFILE_MAX_ACTIVE_CONCERNS,
    USER_PROFILE_MAX_IDENTITY_TRAITS,
    USER_PROFILE_MAX_INTERESTS,
    USER_PROFILE_MAX_STYLE_RULES,
    USER_PROFILE_PROACTIVE_P1_RENDER_MAX_TOKENS,
    USER_PROFILE_PROACTIVE_P2_RENDER_MAX_TOKENS,
    USER_PROFILE_RHYTHM_MIN_SAMPLES,
    USER_PROFILE_SYNTHESIS_CURRENT_MAX_TOKENS,
    USER_PROFILE_SYNTHESIS_EVIDENCE_MAX_TOKENS,
    USER_PROFILE_WEEKLY_INTERVAL_DAYS,
)
from config.prompts.prompts_user_profile import (
    format_user_profile_today,
    get_user_profile_group_label,
    get_user_profile_incremental_prompt,
    get_user_profile_rhythm_period_label,
    get_user_profile_section_header,
    get_user_profile_weekly_calibration_prompt,
    normalize_user_profile_locale,
)
from memory import character_dir_is_within_memory_root
from memory.introspection import is_permanently_suppressed
from memory.scopes import is_legacy_private_entry
from utils.cloudsave_runtime import MaintenanceModeError, assert_cloudsave_writable
from utils.config_manager import get_config_manager
from utils.config_manager.reserved_schema import (
    get_character_uid,
    get_reserved,
    is_valid_character_uid,
)
from utils.file_utils import atomic_write_json, robust_json_loads
from utils.logger_config import get_module_logger
from utils.prompt_fence import fence_safe
from utils.tokenize import (
    count_tokens,
    take_lines_within_token_budget,
    truncate_to_tokens,
    truncate_to_tokens_at_boundary,
)

logger = get_module_logger(__name__, "Memory")

_SCHEMA_VERSION = 1
_DAY_SECONDS = 86400.0
_HOUR_SECONDS = 3600.0
_PRECONDITION_CANCELLED = object()

_PRIVATE_EVIDENCE_ENTITIES = frozenset({"master"})
_VALID_SECTIONS = frozenset(
    {"identity", "interests", "communication_style", "active_concerns"}
)
_VALID_POLARITIES = frozenset({"positive", "negative", "neutral"})
_INCREMENTAL_OPS = frozenset({"add", "refine", "weaken", "expire"})
_WEEKLY_OPS = frozenset({"refine", "weaken", "expire"})
# Matches the per-pass op cap instructed in config/prompts/prompts_user_profile.py
# so a full-cap incremental response keeps uncovered evidence pending instead of
# advancing the watermark over every shown fact.
_INCREMENTAL_PROMPT_MAX_OPS = 12

_SECTION_ID_PREFIX = {
    "identity": "id",
    "interests": "int",
    "communication_style": "sty",
    "active_concerns": "con",
}

_SECTION_LIMITS = {
    "identity": USER_PROFILE_MAX_IDENTITY_TRAITS,
    "interests": USER_PROFILE_MAX_INTERESTS,
    "communication_style": USER_PROFILE_MAX_STYLE_RULES,
    "active_concerns": USER_PROFILE_MAX_ACTIVE_CONCERNS,
}

# Conservative denylist against clinical/diagnostic labeling in synthesized traits
# covering all eight supported prompt locales while allowing ordinary mood/stress descriptions.
_CLINICAL_LABEL_RE = re.compile(
    r"(?:"
    r"抑郁症|憂鬱症|重度抑郁|重度憂鬱|焦虑症|焦慮症|双相情感障碍|雙相情感障礙|精神分裂|"
    r"边缘型人格|邊緣型人格|回避型依恋|迴避型依戀|焦虑型依恋|焦慮型依戀|回避型人格|迴避型人格|"
    r"自恋型人格|自戀型人格|人格障碍|人格障礙|强迫症|強迫症|创伤后应激|創傷後壓力|"
    r"注意缺陷|多动症|多動症|心理疾病|精神疾病|"
    r"うつ病|鬱病|不安障害|双極性障害|統合失調症|パーソナリティ障害|境界性人格|回避型愛着|強迫性障害|精神疾患|"
    r"우울증|불안장애|양극성\s*장애|조현병|성격장애|회피형\s*애착|강박장애|정신질환|"
    r"\b(?:clinical\s+depression|major\s+depressive|depressive\s+disorder|"
    r"(?<!great\s)(?<!economic\s)(?<!tropical\s)depression|"
    r"anxiety\s+disorder|bipolar(?:\s+disorder)?|borderline\s+personality|"
    r"narcissistic\s+personality|personality\s+disorder|avoidant\s+attachment|"
    r"anxious\s+attachment|attachment\s+styles?|schizophrenia|ptsd|adhd|ocd|"
    r"mental\s+illness|psychiatric\s+disorder|"
    r"депресси\w*|тревожн\w*\s+расстройств\w*|биполярн\w*\s+расстройств\w*|шизофрени\w*|"
    r"расстройств\w*\s+личности|избегающ\w*\s+тип\w*\s+привязанности|"
    r"психическ\w*\s+(?:заболевани\w*|расстройств\w*)|"
    r"depresi[oó]n|trastorno\s+de\s+ansiedad|trastorno\s+bipolar|esquizofrenia|"
    r"trastorno\s+de\s+la\s+personalidad|apego\s+evitativo|enfermedad\s+mental|"
    r"depress[aã]o|transtorno\s+de\s+ansiedade|transtorno\s+bipolar|"
    r"transtorno\s+de\s+personalidade|doen[cç]a\s+mental)\b"
    r")",
    re.IGNORECASE,
)

_PLACEHOLDER_RE = re.compile(r"\{(CURRENT_PROFILE|NEW_EVIDENCE|TODAY)\}")

# Master-card keys skipped when deriving read-only identity baseline lines.
_MASTER_CARD_SKIP_KEYS = frozenset({"_reserved", "档案名", "name", "uid", "id"})

# Module-level locks serialize file IO and synthesis across runtime reloads.
_FILE_LOCKS: dict[str, threading.Lock] = {}
_FILE_LOCKS_GUARD = threading.Lock()
_SYNTHESIS_ALOCKS: dict[str, asyncio.Lock] = {}
_SYNTHESIS_ALOCKS_GUARD = threading.Lock()


def _now() -> float:
    return time.time()


def _file_lock_for(path: str) -> threading.Lock:
    key = os.path.realpath(path)
    with _FILE_LOCKS_GUARD:
        lock = _FILE_LOCKS.get(key)
        if lock is None:
            lock = _FILE_LOCKS[key] = threading.Lock()
        return lock


def _synthesis_alock_for(path: str) -> asyncio.Lock:
    key = os.path.realpath(path)
    with _SYNTHESIS_ALOCKS_GUARD:
        lock = _SYNTHESIS_ALOCKS.get(key)
        if lock is None:
            lock = _SYNTHESIS_ALOCKS[key] = asyncio.Lock()
        return lock


def _as_float(raw: Any, default: float | None = None) -> float | None:
    if isinstance(raw, bool) or raw is None:
        return default
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return default
    return val if math.isfinite(val) else default


def _as_int(raw: Any, default: int = 0) -> int:
    if isinstance(raw, bool) or raw is None:
        return default
    try:
        return int(raw)
    except (TypeError, ValueError):
        return default


def _clamp(val: float, low: float, high: float) -> float:
    return max(low, min(high, val))


def _collapse_text(raw: Any) -> str:
    if not isinstance(raw, str):
        return ""
    cleaned = " ".join(raw.split())
    return fence_safe(cleaned) if cleaned else ""


def _clean_item_text(raw: Any, max_tokens: int = USER_PROFILE_ITEM_TEXT_MAX_TOKENS) -> str:
    """Normalize one synthesized profile string and cap it at ``max_tokens``.

    The stored text goes into dialog and proactive prompts verbatim, so an
    over-long one is shortened at a sentence or clause boundary and marked,
    never left as half a sentence.
    """
    cleaned = _collapse_text(raw)
    return truncate_to_tokens_at_boundary(cleaned, max_tokens).strip() if cleaned else ""


def _clean_evidence_text(raw: Any, max_tokens: int) -> str:
    """Normalize one evidence string with a plain cut at ``max_tokens``.

    The result is hashed into the evidence ``source_key`` that profile
    entries cite as provenance, so its form must not change between
    versions: a different cut would orphan every entry resting on a long
    fact until the next synthesis rebuilt it.
    """
    cleaned = _collapse_text(raw)
    return truncate_to_tokens(cleaned, max_tokens).strip() if cleaned else ""


def _has_clinical_label(text: str) -> bool:
    return bool(text and _CLINICAL_LABEL_RE.search(text))


def _iso_date_prefix(raw: Any) -> str:
    """Extract a ``YYYY-MM-DD`` calendar date from an ISO-8601 timestamp."""
    if not isinstance(raw, str):
        return ""
    cleaned = raw.strip()
    if not cleaned:
        return ""
    from memory.temporal import _parse_iso_safe

    parsed = _parse_iso_safe(cleaned)
    if parsed is not None:
        return parsed.strftime("%Y-%m-%d")
    match = re.match(r"^(\d{4}-\d{2}-\d{2})\b", cleaned)
    return match.group(1) if match else ""


def _extract_entry_timing(entry: Mapping[str, Any] | None) -> tuple[str, tuple[str, str]]:
    """Extract formatted timing label and structured freshness sort key.

    Preserves ``event_start_at`` / ``event_end_at`` / ``created_at`` so
    incremental synthesis and weekly calibration can tell already-finished
    dated plans from active concerns and rank records chronologically by
    parsed date rather than display-string prefix order.
    """
    if not isinstance(entry, Mapping):
        return "", ("", "")
    rec = _iso_date_prefix(entry.get("created_at"))
    start = _iso_date_prefix(entry.get("event_start_at"))
    end = _iso_date_prefix(entry.get("event_end_at"))
    has_explicit_when = bool(entry.get("event_when_raw"))
    parts: list[str] = []
    if start and end and end != start:
        parts.append(f"event={start}..{end}")
    elif start and (has_explicit_when or not rec or start != rec):
        parts.append(f"event={start}")
    elif end:
        parts.append(f"event=..{end}")
    if rec and (not parts or rec != start):
        parts.append(f"recorded={rec}")
    event_date = end or start
    effective_date = rec or event_date
    return ", ".join(parts), (effective_date, event_date)


def _format_entry_timing(entry: Mapping[str, Any] | None) -> str:
    """Format resolved event/recording dates for synthesis evidence lines."""
    return _extract_entry_timing(entry)[0]


def _fill_template(template: str, values: Mapping[str, str]) -> str:
    """Substitute prompt placeholders in one pass so data never re-expands."""
    return _PLACEHOLDER_RE.sub(lambda m: values.get(m.group(1), m.group(0)), template)


def _default_char_rhythm() -> dict[str, Any]:
    return {
        "weekday_hours": [0] * 24,
        "weekend_hours": [0] * 24,
        "total_samples": 0,
        "last_recorded_at": None,
    }


def _default_rhythm() -> dict[str, Any]:
    return {
        "weekday_hours": [0] * 24,
        "weekend_hours": [0] * 24,
        "total_samples": 0,
        "last_recorded_at": None,
        "by_character": {},
        "recent_op_ids": [],
    }


def _empty_profile() -> dict[str, Any]:
    return {
        "version": _SCHEMA_VERSION,
        "identity": [],
        "interests": [],
        "communication_style": [],
        "active_concerns": [],
        "activity_rhythm": _default_rhythm(),
        "meta": {
            "last_incremental_at": None,
            "last_incremental_attempt_at": None,
            "last_weekly_at": None,
            "last_weekly_attempt_at": None,
            "last_evidence_fingerprint": "",
            "last_evidence_count": 0,
            "processed_source_keys": [],
        },
    }


def _normalize_hour_buckets(raw: Any) -> list[int]:
    if not isinstance(raw, list) or len(raw) != 24:
        return [0] * 24
    return [max(0, _as_int(v, 0)) for v in raw]


def _normalize_str_list(
    raw: Any,
    *,
    limit: int | None = 8,
    keep_tail: bool = False,
) -> list[str]:
    if not isinstance(raw, list):
        return []
    seen: set[str] = set()
    out: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            continue
        cleaned = item.strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            out.append(cleaned)
            if limit is not None and not keep_tail and len(out) >= limit:
                break
    if limit is not None and keep_tail and len(out) > limit:
        return out[-limit:]
    return out


def _source_key_character(source_key: str) -> str:
    """Extract the owning character name from a ``{char}|{origin}|{hash}`` key."""
    char_name, sep, _ = str(source_key or "").partition("|")
    return char_name if sep else ""


def _source_groups(entry: Mapping[str, Any], keys: list[str]) -> list[list[str]]:
    """Each distinct cited fact needs one surviving witness. Old flat lists prove no alternatives."""
    groups = entry.get("source_groups")
    if (entry.get("source_groups_version") == 2 and isinstance(groups, list) and 0 < len(groups) <= 12
            and all(isinstance(group, list) and 0 < len(group) <= 12
                    and all(isinstance(key, str) for key in group) for group in groups)
            and {key for group in groups for key in group} == set(keys)):
        return groups
    return [[key] for key in keys]


def _extend_fact_support(entry, groups):
    """Either independent proof can support the complete statement."""
    old = _source_groups(entry, entry.get("source_keys") or [])
    if not groups:
        return
    if old:
        # Either complete proof suffices: (A and B) or C = (A or C) and (B or C).
        clauses = {frozenset(a + b) for a in old for b in groups}
        combined = [sorted(c) for c in sorted(clauses, key=lambda c: (len(c), sorted(c)))
                    if not any(other < c for other in clauses)]
    else:
        combined = groups
    keys = _normalize_str_list([key for group in combined for key in group], limit=None)
    if len(keys) > 12 or len(combined) > 12:
        # Keep a complete proof within the stored limit; truncating clauses can reveal a private detail.
        combined = groups
        keys = _normalize_str_list([key for group in combined for key in group], limit=None)
    entry.update(source_groups_version=2, source_keys=keys, source_groups=combined)


def _normalize_profile_data(raw: Any, *, now: float) -> dict[str, Any]:
    """Normalize disk JSON into a clean, schema-safe profile dict."""
    base = _empty_profile()
    if not isinstance(raw, dict):
        return base

    def _norm_text_items(
        items: Any, *, prefix: str, limit: int, with_ttl: bool = False,
    ) -> list[dict[str, Any]]:
        if not isinstance(items, list):
            return []
        result: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        for entry in items:
            if not isinstance(entry, dict):
                continue
            text = _clean_item_text(entry.get("text"))
            if not text or _has_clinical_label(text):
                continue
            eid = str(entry.get("id") or "").strip() or f"{prefix}_{secrets.token_hex(4)}"
            if eid in seen_ids:
                continue
            updated_at = _as_float(entry.get("updated_at"), now) or now
            source_keys = _normalize_str_list(entry.get("source_keys"), limit=12)
            if with_ttl:
                ttl_days = int(
                    _clamp(
                        _as_int(entry.get("ttl_days"), USER_PROFILE_CONCERN_DEFAULT_TTL_DAYS),
                        USER_PROFILE_CONCERN_MIN_TTL_DAYS,
                        USER_PROFILE_CONCERN_MAX_TTL_DAYS,
                    )
                )
                created_at = _as_float(entry.get("created_at"), updated_at) or updated_at
                expires_at = _as_float(
                    entry.get("expires_at"),
                    created_at + ttl_days * _DAY_SECONDS,
                )
                if expires_at is None or expires_at <= now:
                    continue
                row = {
                    "id": eid,
                    "text": text,
                    "ttl_days": ttl_days,
                    "created_at": created_at,
                    "expires_at": expires_at,
                    "evidence_ids": _normalize_str_list(entry.get("evidence_ids"), limit=6),
                    "source_keys": source_keys,
                    "updated_at": updated_at,
                }
            else:
                confidence = _clamp(_as_float(entry.get("confidence"), 0.7) or 0.7, 0.0, 1.0)
                if confidence < 0.25:
                    continue
                row = {
                    "id": eid,
                    "text": text,
                    "confidence": round(confidence, 3),
                    "evidence_ids": _normalize_str_list(entry.get("evidence_ids"), limit=6),
                    "source_keys": source_keys,
                    "updated_at": updated_at,
                }
            if "source_groups" in entry:
                row["source_groups"] = _source_groups(entry, source_keys)
                row["source_groups_version"] = 2
            seen_ids.add(eid)
            result.append(row)
        result.sort(key=lambda r: float(r.get("updated_at") or 0.0), reverse=True)
        return result[:limit]

    base["identity"] = _norm_text_items(
        raw.get("identity"),
        prefix=_SECTION_ID_PREFIX["identity"],
        limit=USER_PROFILE_MAX_IDENTITY_TRAITS,
    )
    base["communication_style"] = _norm_text_items(
        raw.get("communication_style"),
        prefix=_SECTION_ID_PREFIX["communication_style"],
        limit=USER_PROFILE_MAX_STYLE_RULES,
    )
    base["active_concerns"] = _norm_text_items(
        raw.get("active_concerns"),
        prefix=_SECTION_ID_PREFIX["active_concerns"],
        limit=USER_PROFILE_MAX_ACTIVE_CONCERNS,
        with_ttl=True,
    )

    interests_out: list[dict[str, Any]] = []
    seen_interest_ids: set[str] = set()
    raw_interests = raw.get("interests")
    for entry in (raw_interests if isinstance(raw_interests, list) else []):
        if not isinstance(entry, dict):
            continue
        topic = _clean_item_text(entry.get("topic"))
        if not topic or _has_clinical_label(topic):
            continue
        why = _clean_item_text(entry.get("why"))
        if _has_clinical_label(why):
            why = ""
        polarity_raw = str(entry.get("polarity") or "positive").strip().lower()
        polarity = polarity_raw if polarity_raw in _VALID_POLARITIES else "positive"
        heat = _clamp(_as_float(entry.get("heat"), 0.6) or 0.6, 0.0, 1.0)
        if heat < 0.25:
            continue
        eid = str(entry.get("id") or "").strip() or f"int_{secrets.token_hex(4)}"
        if eid in seen_interest_ids:
            continue
        seen_interest_ids.add(eid)
        interests_out.append({
            "id": eid,
            "topic": topic,
            "polarity": polarity,
            "heat": round(heat, 3),
            "why": why,
            "evidence_ids": _normalize_str_list(entry.get("evidence_ids"), limit=6),
            "source_keys": _normalize_str_list(entry.get("source_keys"), limit=12),
            "updated_at": _as_float(entry.get("updated_at"), now) or now,
        })
        topic_support = entry.get("topic_support")
        if why and isinstance(topic_support, dict):
            keys = _normalize_str_list(topic_support.get("source_keys"), limit=None)
            if 0 < len(keys) <= 12:
                interests_out[-1]["topic_support"] = {
                    "source_keys": keys, "source_groups_version": 2,
                    "source_groups": _source_groups(topic_support, keys),
                }
        if "source_groups" in entry:
            interests_out[-1]["source_groups"] = _source_groups(entry, interests_out[-1]["source_keys"])
            interests_out[-1]["source_groups_version"] = 2
    interests_out.sort(
        key=lambda r: (float(r.get("heat") or 0.0), float(r.get("updated_at") or 0.0)),
        reverse=True,
    )
    base["interests"] = interests_out[:USER_PROFILE_MAX_INTERESTS]

    raw_rhythm = raw.get("activity_rhythm")
    if isinstance(raw_rhythm, dict):
        by_char_clean: dict[str, dict[str, Any]] = {}
        raw_by_char = raw_rhythm.get("by_character")
        if isinstance(raw_by_char, dict):
            for cname, cdata in raw_by_char.items():
                if not isinstance(cname, str) or not cname.strip() or not isinstance(cdata, dict):
                    continue
                cw = _normalize_hour_buckets(cdata.get("weekday_hours"))
                ce = _normalize_hour_buckets(cdata.get("weekend_hours"))
                by_char_clean[cname] = {
                    "weekday_hours": cw,
                    "weekend_hours": ce,
                    "total_samples": max(0, _as_int(cdata.get("total_samples"), sum(cw) + sum(ce))),
                    "last_recorded_at": _as_float(cdata.get("last_recorded_at")),
                }
        weekday = _normalize_hour_buckets(raw_rhythm.get("weekday_hours"))
        weekend = _normalize_hour_buckets(raw_rhythm.get("weekend_hours"))
        total = max(0, _as_int(raw_rhythm.get("total_samples"), sum(weekday) + sum(weekend)))
        base["activity_rhythm"] = {
            "weekday_hours": weekday,
            "weekend_hours": weekend,
            "total_samples": total,
            "last_recorded_at": _as_float(raw_rhythm.get("last_recorded_at")),
            "by_character": by_char_clean,
            "recent_op_ids": _normalize_str_list(
                raw_rhythm.get("recent_op_ids"), limit=256, keep_tail=True,
            ),
        }

    raw_meta = raw.get("meta")
    if isinstance(raw_meta, dict):
        base["meta"] = {
            "last_incremental_at": _as_float(raw_meta.get("last_incremental_at")),
            "last_incremental_attempt_at": _as_float(raw_meta.get("last_incremental_attempt_at")),
            "last_weekly_at": _as_float(raw_meta.get("last_weekly_at")),
            "last_weekly_attempt_at": _as_float(raw_meta.get("last_weekly_attempt_at")),
            "last_evidence_fingerprint": str(raw_meta.get("last_evidence_fingerprint") or "").strip(),
            "last_evidence_count": max(0, _as_int(raw_meta.get("last_evidence_count"), 0)),
            "processed_source_keys": _normalize_str_list(
                raw_meta.get("processed_source_keys"), limit=None,
            ),
        }
    return base


def is_character_profile_shared(
    characters_data: Mapping[str, Any] | None,
    character_name: str | None,
) -> bool:
    """Return whether a character is allowed to participate in the shared profile.

    Fails closed (returns False) when ``characters_data`` is unreadable (None or
    non-mapping), when the catgirl roster field is non-mapping, or when a
    non-empty ``character_name`` is absent from the roster (or has a non-mapping
    entry). Configured roster characters without an explicit
    ``share_user_profile`` flag default to True; never writes defaults back to
    ``characters.json``.
    """
    if not isinstance(characters_data, Mapping):
        return False
    catgirls = characters_data.get("猫娘")
    if not isinstance(catgirls, Mapping):
        return False
    if not character_name:
        return True
    entry = catgirls.get(character_name)
    if not isinstance(entry, Mapping):
        return False
    receipt = get_reserved(dict(entry), "profile_sharing_receipt")
    if receipt is not None and (not isinstance(receipt, dict) or receipt.get("awaitingFirstRead") or receipt.get("enabled") is not True
                                or receipt.get("uid") != get_character_uid(dict(entry))):
        return False
    return character_profile_sharing_preference(entry)


def character_profile_sharing_preference(entry: Mapping[str, Any]) -> bool:
    """Read the saved switch independently of an imported role's temporary consent gate."""
    raw = get_reserved(
        dict(entry),
        "share_user_profile",
        default=True,
        legacy_keys=("share_user_profile",),
    )
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        return raw.strip().lower() not in ("false", "0", "no", "off")
    if isinstance(raw, (int, float)):
        return bool(raw)
    return True


def _extract_master_card_baseline(master_card: Mapping[str, Any] | None) -> list[str]:
    """Build concise, read-only identity lines from the static master card."""
    if not isinstance(master_card, Mapping):
        return []
    lines: list[str] = []
    for key, val in master_card.items():
        if not isinstance(key, str) or not key.strip():
            continue
        k = key.strip()
        if k.startswith("_") or k in _MASTER_CARD_SKIP_KEYS:
            continue
        if isinstance(val, (str, int, float)) and not isinstance(val, bool):
            text = _clean_item_text(str(val), max_tokens=24)
            if text:
                lines.append(f"{fence_safe(k)}: {text}")
        if len(lines) >= 6:
            break
    return lines


_OWNER_UID_PREFIX = "uid:"


def _character_owner_id(
    characters_data: Mapping[str, Any] | None,
    character_name: str,
) -> str:
    """Return immutable ``uid:<character_uid>`` when available, else ``character_name``.

    Anchoring ``source_keys``, ``processed_source_keys``, and per-character
    ``activity_rhythm`` buckets to the immutable ``character_uid`` preserves
    profile ownership and accumulated rhythm samples across character renames
    without requiring a cross-process rename migration.
    """
    if isinstance(characters_data, Mapping):
        catgirls = characters_data.get("猫娘")
        if isinstance(catgirls, Mapping):
            entry = catgirls.get(character_name)
            if isinstance(entry, Mapping):
                uid = get_character_uid(dict(entry))
                if uid:
                    return f"{_OWNER_UID_PREFIX}{uid}"
    return character_name


def _is_owner_shared(
    characters_data: Mapping[str, Any] | None,
    owner_key: str,
) -> bool:
    """Return whether an owner key (``uid:<uid>`` or legacy name) maps to a shared character."""
    if not owner_key or not isinstance(characters_data, Mapping):
        return False
    catgirls = characters_data.get("猫娘")
    if not isinstance(catgirls, Mapping):
        return False
    if owner_key.startswith(_OWNER_UID_PREFIX):
        uid = owner_key[len(_OWNER_UID_PREFIX):]
        if is_valid_character_uid(uid):
            matched = [
                cname
                for cname, entry in catgirls.items()
                if isinstance(entry, Mapping) and get_character_uid(dict(entry)) == uid
            ]
            if matched:
                return all(
                    is_character_profile_shared(characters_data, cname)
                    for cname in matched
                )
    return is_character_profile_shared(characters_data, owner_key)


def _aggregate_opted_in_rhythm(
    rhythm: Mapping[str, Any],
    characters_data: Mapping[str, Any] | None,
    preserve_owners: set[str] | frozenset[str] = frozenset(),
) -> tuple[list[int], list[int], int]:
    """Aggregate activity buckets excluding opted-out characters when per-character data exists."""
    if not isinstance(characters_data, Mapping):
        return [0] * 24, [0] * 24, 0
    by_char = rhythm.get("by_character")
    if isinstance(by_char, Mapping) and by_char:
        weekday = [0] * 24
        weekend = [0] * 24
        total = 0
        for owner_key, cdata in by_char.items():
            if not isinstance(cdata, Mapping):
                continue
            if owner_key not in preserve_owners and not _is_owner_shared(characters_data, owner_key):
                continue
            cw = _normalize_hour_buckets(cdata.get("weekday_hours"))
            ce = _normalize_hour_buckets(cdata.get("weekend_hours"))
            for h in range(24):
                weekday[h] += cw[h]
                weekend[h] += ce[h]
            total += max(0, _as_int(cdata.get("total_samples"), sum(cw) + sum(ce)))
        return weekday, weekend, total

    weekday = _normalize_hour_buckets(rhythm.get("weekday_hours"))
    weekend = _normalize_hour_buckets(rhythm.get("weekend_hours"))
    total = max(0, _as_int(rhythm.get("total_samples"), sum(weekday) + sum(weekend)))
    return weekday, weekend, total


def _summarize_activity_rhythm(
    rhythm: Mapping[str, Any],
    lang: str,
    *,
    characters_data: Mapping[str, Any] | None = None,
) -> str:
    """Summarize 24h local timestamp histograms when enough opted-in samples exist."""
    weekday, weekend, total = _aggregate_opted_in_rhythm(rhythm, characters_data)
    if total < USER_PROFILE_RHYTHM_MIN_SAMPLES:
        return ""
    combined = [weekday[h] + weekend[h] for h in range(24)]
    grand = sum(combined)
    if grand < USER_PROFILE_RHYTHM_MIN_SAMPLES:
        return ""
    periods = (
        ("late_night", sum(combined[0:6])),
        ("morning", sum(combined[6:12])),
        ("afternoon", sum(combined[12:18])),
        ("evening", sum(combined[18:24])),
    )
    ranked = sorted(periods, key=lambda item: item[1], reverse=True)
    picked = [
        get_user_profile_rhythm_period_label(name, lang)
        for name, count in ranked[:2]
        if count / grand >= 0.25
    ]
    if not picked:
        return ""
    return ", ".join(picked)


def _salvage_truncated_json_array(text: str) -> list[dict[str, Any]] | None:
    """Salvage complete JSON object elements from a truncated top-level JSON array."""
    start = text.find("[")
    if start < 0:
        return None
    first_brace = text.find("{")
    if first_brace >= 0 and first_brace < start:
        return None
    decoder = json.JSONDecoder()
    pos = start + 1
    length = len(text)
    salvaged: list[dict[str, Any]] = []
    while pos < length:
        while pos < length and text[pos] in " \t\r\n,":
            pos += 1
        if pos >= length or text[pos] == "]":
            break
        try:
            obj, end = decoder.raw_decode(text, pos)
        except json.JSONDecodeError:
            break
        if isinstance(obj, dict):
            salvaged.append(obj)
        pos = end
    return salvaged if salvaged else None


def _parse_ops_json_with_meta(resp: Any) -> tuple[list[dict[str, Any]] | None, bool]:
    """Parse a model response into ``(ops, truncated)``.

    When an oversized response is truncated mid-array, salvages any complete
    JSON object entries preceding the truncation point and sets ``truncated=True``
    so incremental maintenance only advances watermarks for applied operations
    instead of marking cut-off evidence as processed.
    """
    raw = getattr(resp, "content", resp)
    if not isinstance(raw, str):
        return None, False
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text).strip()
    try:
        parsed = robust_json_loads(text)
    except Exception:
        salvaged = _salvage_truncated_json_array(text)
        return salvaged, bool(salvaged)
    if not isinstance(parsed, list):
        return None, False
    return [item for item in parsed if isinstance(item, dict)], False


def _parse_ops_json(resp: Any) -> list[dict[str, Any]] | None:
    """Parse a model response into a list of operation dicts, or None on failure."""
    ops, _ = _parse_ops_json_with_meta(resp)
    return ops


class UserProfileStore:
    """File-backed shared cross-character user profile with dialectic updates."""

    def __init__(self, config_manager=None) -> None:
        self._config_manager = config_manager or get_config_manager()
        self._last_incremental_attempt_mem: float | None = None
        self._last_weekly_attempt_mem: float | None = None

    @property
    def profile_path(self) -> str:
        return os.path.join(str(self._config_manager.memory_dir), USER_PROFILE_FILENAME)

    def _read_unlocked(self, *, now: float) -> dict[str, Any]:
        path = self.profile_path
        if not os.path.exists(path):
            return _empty_profile()
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except (json.JSONDecodeError, OSError):
            return _empty_profile()
        return _normalize_profile_data(data, now=now)

    def _write_unlocked(self, profile: dict[str, Any]) -> bool:
        path = self.profile_path
        try:
            assert_cloudsave_writable(
                self._config_manager,
                operation="save",
                target=f"memory/{USER_PROFILE_FILENAME}",
            )
            os.makedirs(os.path.dirname(path), exist_ok=True)
            atomic_write_json(path, profile, indent=2, ensure_ascii=False)
            return True
        except (MaintenanceModeError, OSError) as exc:
            logger.warning(
                "[UserProfile] write skipped/failed: %s", type(exc).__name__,
            )
            return False

    def load_profile(self, *, now: float | None = None) -> dict[str, Any]:
        """Read-only load of the normalized shared profile (never writes disk)."""
        ts = float(now if now is not None else _now())
        with _file_lock_for(self.profile_path):
            return self._read_unlocked(now=ts)

    async def aload_profile(self, *, now: float | None = None) -> dict[str, Any]:
        return await asyncio.to_thread(self.load_profile, now=now)

    @staticmethod
    def _validate_authoritative_characters(data: Any) -> dict[str, Any] | None:
        """Accept only a dict whose catgirl roster field is a mapping (empty dict allowed)."""
        if not isinstance(data, dict):
            return None
        if not isinstance(data.get("猫娘"), Mapping):
            return None
        return data

    def _sharing_roster(self, characters_data=None):
        """Check durable grants even before the sync worker's first network read."""
        chars = characters_data if characters_data is not None else self._load_characters_readonly()
        root = getattr(self._config_manager, "app_docs_dir", None)
        if root is None or not isinstance(chars, Mapping) or not isinstance(chars.get("猫娘"), Mapping):
            return chars
        db = Path(root) / "chat_sync" / "state.sqlite3"
        try:
            db.stat()
            with closing(sqlite3.connect(db.absolute().as_uri() + "?mode=ro", uri=True)) as conn:
                columns = {row[1] for row in conn.execute("PRAGMA table_info(sync_bindings)")}
                # Read-only callers may run before the sync worker upgrades the old database.
                history = "COALESCE(activated_once, generation > 1)" if "activated_once" in columns else "generation > 1"
                owners = dict(conn.execute("SELECT character_uid, owner_id FROM sync_bindings "
                                           f"WHERE binding_id IS NOT NULL OR {history}"))
        except FileNotFoundError:
            return chars
        except (OSError, sqlite3.Error):
            return None
        roster = dict(chars["猫娘"])
        for name, role in roster.items():
            uid = get_character_uid(role) if isinstance(role, dict) else None
            if uid not in owners:
                continue
            receipt = get_reserved(role, "profile_sharing_receipt")
            if (not isinstance(receipt, dict) or receipt.get("owner") != owners[uid]
                    or receipt.get("uid") != uid or type(receipt.get("revision")) is not int
                    or not 0 <= receipt["revision"] <= 2**53 - 1):
                roster[name] = {**role, "_reserved": {**role.get("_reserved", {}),
                                                      "profile_sharing_receipt": {"awaitingFirstRead": True}}}
        return {**chars, "猫娘": roster}

    def _load_characters_readonly(self) -> dict[str, Any] | None:
        """Load the authoritative runtime character config strictly read-only.

        For real ``ConfigManager`` instances (unless ``load_characters`` is
        explicitly overridden on the instance), reads the runtime
        ``characters.json`` directly from disk so missing or unreadable files
        never silently fall back to ``get_default_characters()`` or seed copies
        and read paths never trigger in-place migration writes. Returns ``None``
        whenever the authoritative configuration is missing, unreadable, or
        malformed (including a non-mapping roster field) so callers fail closed
        and defer destructive provenance reconciliation.
        """
        cm = self._config_manager
        loader_overridden = "load_characters" in getattr(cm, "__dict__", {})
        get_runtime_path = getattr(cm, "get_runtime_config_path", None)
        if not loader_overridden and callable(get_runtime_path):
            try:
                runtime_path = str(get_runtime_path("characters.json"))
                with open(runtime_path, encoding="utf-8") as f:
                    data = json.load(f)
                return self._validate_authoritative_characters(data)
            except Exception:
                return None

        loader = getattr(cm, "load_characters", None)
        if not callable(loader):
            return None
        try:
            params = inspect.signature(loader).parameters
            kwargs: dict[str, Any] = {}
            if "require_authoritative" in params:
                kwargs["require_authoritative"] = True
            if "allow_missing_default" in params:
                kwargs["allow_missing_default"] = False
            data = loader(**kwargs)
            return self._validate_authoritative_characters(data)
        except Exception:
            return None

    # ── 0-LLM local user activity rhythm ─────────────────────────────

    def record_user_activity(
        self,
        character_name: str,
        *,
        at: datetime | float | None = None,
        characters_data: Mapping[str, Any] | None = None,
        op_id: str | None = None,
    ) -> bool:
        """Record one private-chat user utterance timestamp (0-LLM, privacy-independent).

        When ``op_id`` is provided (from durable outbox replay), deduplication state
        is committed atomically alongside the bucket increment so crash replays of
        the same outbox operation never double-count a turn.
        """
        if not character_name:
            return False
        chars = self._sharing_roster(characters_data)
        if chars is None or not is_character_profile_shared(chars, character_name):
            return False

        if isinstance(at, datetime):
            dt = at
            ts = at.timestamp()
        elif isinstance(at, (int, float)) and not isinstance(at, bool) and math.isfinite(at):
            ts = float(at)
            dt = datetime.fromtimestamp(ts)
        else:
            ts = _now()
            dt = datetime.fromtimestamp(ts)

        owner_id = _character_owner_id(chars, character_name)
        dedup_key = (
            f"{owner_id}:{op_id.strip()}"
            if isinstance(op_id, str) and op_id.strip()
            else ""
        )
        legacy_dedup_key = (
            f"{character_name}:{op_id.strip()}"
            if isinstance(op_id, str) and op_id.strip() and owner_id != character_name
            else ""
        )
        bucket_key = "weekend_hours" if dt.weekday() >= 5 else "weekday_hours"
        hour = int(dt.hour) % 24
        with _file_lock_for(self.profile_path):
            profile = self._read_unlocked(now=ts)
            rhythm = profile["activity_rhythm"]
            recent_ops = list(rhythm.get("recent_op_ids") or [])
            if (dedup_key and dedup_key in recent_ops) or (
                legacy_dedup_key and legacy_dedup_key in recent_ops
            ):
                return False
            by_char = rhythm.setdefault("by_character", {})
            c_rhythm = by_char.get(owner_id)
            if not isinstance(c_rhythm, dict):
                c_rhythm = _default_char_rhythm()
                by_char[owner_id] = c_rhythm
            c_rhythm[bucket_key][hour] = _as_int(c_rhythm[bucket_key][hour], 0) + 1
            c_rhythm["total_samples"] = _as_int(c_rhythm.get("total_samples"), 0) + 1
            c_rhythm["last_recorded_at"] = ts
            if dedup_key:
                recent_ops.append(dedup_key)
                rhythm["recent_op_ids"] = recent_ops[-256:]

            # Keep top-level aggregate synced with currently opted-in characters.
            agg_w, agg_e, agg_total = _aggregate_opted_in_rhythm(rhythm, chars)
            rhythm["weekday_hours"] = agg_w
            rhythm["weekend_hours"] = agg_e
            rhythm["total_samples"] = agg_total
            rhythm["last_recorded_at"] = ts
            return self._write_unlocked(profile)

    async def arecord_user_activity(
        self,
        character_name: str,
        *,
        at: datetime | float | None = None,
        characters_data: Mapping[str, Any] | None = None,
        op_id: str | None = None,
    ) -> bool:
        return await asyncio.to_thread(
            self.record_user_activity,
            character_name,
            at=at,
            characters_data=characters_data,
            op_id=op_id,
        )

    # ── Private-chat user-side evidence collection (read-only) ───────

    def _collect_private_evidence_with_state(
        self,
        *,
        characters_data: Mapping[str, Any] | None = None,
    ) -> tuple[list[dict[str, Any]], str, set[str], set[str]]:
        """Collect opted-in private-chat user evidence and snapshot recovery state.

        Returns ``(evidence_items, sha256_fingerprint, active_source_keys, recovering_chars)``.
        Strictly excludes scoped (group/member/person) entries, permanently
        suppressed entries, protected character-card entries, and AI-only
        ``ai_disclosure`` facts. Never creates character directories.

        Both ``persona.json`` and ``facts.json`` for a character are read inside
        a single ``consistent_view_read`` fence and staged per character before
        committing into the shared set so recovery or a mid-read snapshot commit
        discards that character cleanly without leaking partial or mixed-generation
        entries.
        """
        # Maintenance and render callers pass the roster already checked for this snapshot.
        # Re-reading consent here could turn an unavailable database into an empty corpus.
        chars = characters_data if characters_data is not None else self._sharing_roster()
        catgirls = chars.get("猫娘") if isinstance(chars, Mapping) else None
        if not isinstance(catgirls, Mapping):
            return [], "", set(), set()

        from memory import cold_store
        from memory.facts._shared import _fact_scoped_identity, _is_cold_row
        from memory.long_term_sync import (
            LongTermMemoryRecoveryRequired,
            consistent_view_read,
            require_consistent_views,
        )

        memory_dir = str(self._config_manager.memory_dir)
        # Map deduped norm_key -> (origin, text, [source_keys...], timing, timing_key)
        # Only sources supporting the displayed date can witness that dated claim.
        deduped: dict[str, tuple[str, str, list[str], str, tuple[str, str]]] = {}
        active_source_keys: set[str] = set()
        recovering_chars: set[str] = set()

        for char_name in sorted(catgirls.keys()):
            if not is_character_profile_shared(chars, char_name):
                role = catgirls[char_name]
                receipt = get_reserved(role, "profile_sharing_receipt") if isinstance(role, dict) else None
                if isinstance(receipt, dict) and receipt.get("awaitingFirstRead") and character_profile_sharing_preference(role):
                    # Hide pending evidence from prompts, but preserve it through unrelated maintenance.
                    recovering_chars.update((char_name, _character_owner_id(chars, char_name)))
                continue
            if not character_dir_is_within_memory_root(memory_dir, char_name):
                continue
            char_dir = os.path.join(memory_dir, char_name)
            if not os.path.isdir(char_dir):
                continue

            owner_id = _character_owner_id(chars, char_name)
            staged: list[tuple[str, str, str, str, tuple[str, str]]] = []
            persona_path = os.path.join(char_dir, "persona.json")
            facts_path = os.path.join(char_dir, "facts.json")
            unreadable = False
            try:
                with consistent_view_read(persona_path):
                    # 1. Private persona entries (master only; relationship entries stay
                    # strictly per-character so cross-character synthesis cannot leak
                    # character-specific nicknames, promises, or dynamics).
                    if os.path.exists(persona_path):
                        try:
                            with open(persona_path, encoding="utf-8") as f:
                                persona = json.load(f)
                        except FileNotFoundError:
                            persona = None
                        except (json.JSONDecodeError, UnicodeDecodeError, OSError):
                            unreadable = True
                            persona = None
                        else:
                            if not isinstance(persona, dict):
                                unreadable = True
                                persona = None
                        if not unreadable and isinstance(persona, dict):
                            if "master" in persona:
                                raw_section = persona["master"]
                                if not isinstance(raw_section, dict):
                                    unreadable = True
                                    facts = []
                                elif "facts" in raw_section:
                                    raw_facts = raw_section["facts"]
                                    if not isinstance(raw_facts, list):
                                        unreadable = True
                                        facts = []
                                    else:
                                        facts = raw_facts
                                else:
                                    facts = []
                            else:
                                facts = []
                            if not unreadable:
                                facts = cold_store.without_cold_copies(
                                    char_dir, "persona", facts, lambda _row: "master",
                                )
                                for entry in facts:
                                    if isinstance(entry, dict):
                                        if not is_legacy_private_entry(entry):
                                            continue
                                        if entry.get("protected") or is_permanently_suppressed(entry):
                                            continue
                                        text = _clean_evidence_text(entry.get("text"), max_tokens=60)
                                        entry_id = str(entry.get("id") or "").strip()
                                        timing, timing_key = _extract_entry_timing(entry)
                                    elif isinstance(entry, str):
                                        text = _clean_evidence_text(entry, max_tokens=60)
                                        entry_id = ""
                                        timing, timing_key = "", ("", "")
                                    else:
                                        continue
                                    if text:
                                        staged.append(
                                            ("persona:master", entry_id, text, timing, timing_key)
                                        )

                    # 2. Private user-side facts (excluding ai_disclosure & archived).
                    if not unreadable:
                        require_consistent_views(char_dir)
                        if os.path.exists(facts_path):
                            try:
                                with open(facts_path, encoding="utf-8") as f:
                                    facts_data = json.load(f)
                            except FileNotFoundError:
                                facts_data = None
                            except (json.JSONDecodeError, UnicodeDecodeError, OSError):
                                unreadable = True
                                facts_data = None
                            else:
                                if not isinstance(facts_data, list):
                                    unreadable = True
                                    facts_data = None
                            if not unreadable and isinstance(facts_data, list):
                                facts_data = cold_store.without_cold_copies(
                                    char_dir,
                                    "fact",
                                    facts_data,
                                    lambda row: row.get("entity") or "master",
                                    identity=_fact_scoped_identity,
                                )
                                for fact in facts_data:
                                    if not isinstance(fact, dict):
                                        continue
                                    if not is_legacy_private_entry(fact):
                                        continue
                                    if (
                                        fact.get("archived")
                                        or is_permanently_suppressed(fact)
                                        or _is_cold_row(fact)
                                    ):
                                        continue
                                    if str(fact.get("source") or "").strip().lower() == "ai_disclosure":
                                        continue
                                    entity = str(fact.get("entity") or "master").strip()
                                    if entity not in _PRIVATE_EVIDENCE_ENTITIES:
                                        continue
                                    text = _clean_evidence_text(fact.get("text"), max_tokens=60)
                                    entry_id = str(fact.get("id") or "").strip()
                                    timing, timing_key = _extract_entry_timing(fact)
                                    if text:
                                        staged.append(
                                            (f"fact:{entity}", entry_id, text, timing, timing_key)
                                        )
            except LongTermMemoryRecoveryRequired:
                recovering_chars.add(owner_id)
                recovering_chars.add(char_name)
                continue
            if unreadable:
                # Defer destructive provenance pruning for characters whose
                # existing evidence files transiently failed to read/decode,
                # rather than treating an I/O error as confirmed retirement.
                recovering_chars.add(owner_id)
                recovering_chars.add(char_name)
                continue

            for origin, entry_id, text, timing, timing_key in staged:
                norm_key = text.casefold()
                digest = hashlib.sha256(
                    f"{entry_id}|{norm_key}|{timing}".encode("utf-8")
                ).hexdigest()[:12]
                skey = f"{owner_id}|{origin}|{digest}"
                active_source_keys.add(skey)
                existing = deduped.get(norm_key)
                if existing is None or (timing_key, timing) > (existing[4], existing[3]):
                    deduped[norm_key] = (origin, text, [skey], timing, timing_key)
                elif timing == existing[3] and skey not in existing[2]:
                    existing[2].append(skey)

        if not deduped:
            return [], "", active_source_keys, recovering_chars

        ordered = sorted(
            deduped.items(),
            key=lambda item: (item[1][0], item[0]),
        )
        evidence: list[dict[str, Any]] = []
        hasher = hashlib.sha256()
        for idx, (norm_key, (origin, text, skeys, timing, timing_key)) in enumerate(ordered, 1):
            ev_id = f"ev_{idx}"
            sorted_skeys = sorted(skeys)
            evidence.append({
                "id": ev_id,
                "origin": origin,
                "text": text,
                "timing": timing,
                "timing_key": timing_key,
                "source_key": sorted_skeys[0],
                "source_keys": sorted_skeys,
            })
            hasher.update(
                f"{origin}|{norm_key}|{timing}|{'+'.join(sorted_skeys)}\n".encode("utf-8")
            )
        return evidence, hasher.hexdigest(), active_source_keys, recovering_chars

    def collect_private_user_evidence(
        self,
        *,
        characters_data: Mapping[str, Any] | None = None,
    ) -> tuple[list[dict[str, Any]], str]:
        """Collect private-chat user-side evidence across opted-in characters."""
        chars = self._sharing_roster(characters_data)
        if chars is None:
            return [], ""
        evidence, fp, _, _ = self._collect_private_evidence_with_state(
            characters_data=chars,
        )
        return evidence, fp

    # ── Deterministic provenance invalidation (opt-out / suppression) ─

    @staticmethod
    def _filter_profile_by_provenance(
        profile: dict[str, Any],
        *,
        characters_data: Mapping[str, Any] | None,
        active_source_keys: set[str],
        recovering_chars: set[str],
        for_render: bool = False,
    ) -> tuple[dict[str, Any], int]:
        """Filter out derived entries which no longer have a witness for every cited fact.

        Entries that carry ``source_keys`` (all model-synthesized entries) must
        retain an active, opted-in supporting source for each fact (or a source
        owned by a character currently in snapshot recovery). Returns
        ``(filtered_profile, removed_count)``.
        """
        filtered = {
            **profile,
            "activity_rhythm": dict(profile.get("activity_rhythm") or _default_rhythm()),
            "meta": dict(profile.get("meta") or {}),
        }
        removed = 0
        reconsider: set[str] = set()

        def live_support(entry):
            skeys = _normalize_str_list(entry.get("source_keys"), limit=12)
            if not skeys:
                return entry  # Old manually seeded rows can have no model provenance.
            valid_skeys: list[str] = []
            for sk in skeys:
                owner = _source_key_character(sk)
                if owner:
                    shared = _is_owner_shared(characters_data, owner)
                    if owner in recovering_chars and (shared or not for_render):
                        valid_skeys.append(sk)
                        continue
                    if not shared:
                        continue
                if sk in active_source_keys:
                    valid_skeys.append(sk)
            groups = [[sk for sk in group if sk in valid_skeys] for group in _source_groups(entry, skeys)]
            # Legacy lists filled to the cap may have omitted an entire cited fact.
            unverified_tail = len(skeys) == 12 and "source_groups" not in entry
            if unverified_tail or not valid_skeys or not all(groups):
                reconsider.update(valid_skeys)
                return None
            if len(valid_skeys) == len(skeys):
                return entry
            return {**entry, "source_keys": valid_skeys, "source_groups": groups, "source_groups_version": 2}

        for section in _VALID_SECTIONS:
            kept: list[dict[str, Any]] = []
            for entry in profile.get(section) or []:
                live = live_support(entry)
                if section == "interests" and entry.get("why") and entry.get("topic_support"):
                    topic = live_support(entry["topic_support"])
                    if live is None and topic:
                        live = {**entry, **topic, "why": ""}
                    if live is not None:
                        live = dict(live)
                        if live.get("why") and topic:
                            live["topic_support"] = topic
                        else:
                            live.pop("topic_support", None)
                if live is None:
                    removed += 1
                else:
                    kept.append(live)
            filtered[section] = kept

        # Also purge opted-out / removed characters from per-character rhythm buckets.
        rhythm = filtered["activity_rhythm"]
        by_char = rhythm.get("by_character")
        if isinstance(by_char, dict) and by_char:
            kept_by_char = {
                owner_key: cdata
                for owner_key, cdata in by_char.items()
                if _is_owner_shared(characters_data, owner_key) or (not for_render and owner_key in recovering_chars)
            }
            if len(kept_by_char) != len(by_char):
                removed += len(by_char) - len(kept_by_char)
                rhythm["by_character"] = kept_by_char
                if kept_by_char:
                    agg_w, agg_e, agg_total = _aggregate_opted_in_rhythm(rhythm, characters_data, set() if for_render else recovering_chars)
                else:
                    agg_w, agg_e, agg_total = [0] * 24, [0] * 24, 0
                rhythm["weekday_hours"] = agg_w
                rhythm["weekend_hours"] = agg_e
                rhythm["total_samples"] = agg_total

        if reconsider:
            filtered["meta"]["processed_source_keys"] = [
                key for key in filtered["meta"].get("processed_source_keys", []) if key not in reconsider
            ]
            filtered["meta"]["last_evidence_fingerprint"] = ""
        return filtered, removed

    # ── Dialectic op application ─────────────────────────────────────

    @staticmethod
    def _apply_ops_to_profile(
        profile: dict[str, Any],
        ops: list[dict[str, Any]],
        *,
        allowed_ops: frozenset[str],
        evidence_id_to_source_keys: Mapping[str, list[str]] | None,
        require_evidence_for_ops: frozenset[str] | None = None,
        now: float,
        applied_source_keys_out: set[str] | None = None,
        deferred_source_keys_out: set[str] | None = None,
        protected_chars: set[str] | frozenset[str] = frozenset(),
    ) -> dict[str, int]:
        """Apply validated dialectic operations to ``profile`` in place."""
        counts = {"added": 0, "refined": 0, "weakened": 0, "expired": 0, "rejected": 0}
        added_item_sources: dict[str, tuple[str, list[str]]] = {}
        required_ops = (
            allowed_ops
            if require_evidence_for_ops is None
            else require_evidence_for_ops
        )

        def _is_protected(entry: Mapping[str, Any]) -> bool:
            if not protected_chars:
                return False
            skeys = _normalize_str_list(entry.get("source_keys"), limit=12)
            return any(_source_key_character(sk) in protected_chars for sk in skeys)

        for raw in ops:
            section = str(raw.get("section") or "").strip()
            op = str(raw.get("op") or "").strip().lower()
            if section not in _VALID_SECTIONS or op not in allowed_ops:
                counts["rejected"] += 1
                continue

            ev_ids = _normalize_str_list(raw.get("evidence_ids"), limit=None)
            if evidence_id_to_source_keys is not None:
                ev_ids = [eid for eid in ev_ids if eid in evidence_id_to_source_keys]
            if len(ev_ids) > 6:
                counts["rejected"] += 1
                continue
            groups: list[list[str]] = []
            resolved_skeys: list[str] = []
            if evidence_id_to_source_keys is not None:
                groups = [evidence_id_to_source_keys[eid] for eid in ev_ids]
                # Reserve a witness for every cited fact before filling the bounded list with alternatives.
                required = [group[0] for group in groups if group]
                resolved_skeys = _normalize_str_list(required + [sk for group in groups for sk in group], limit=12)
                groups = [[sk for sk in group if sk in resolved_skeys] for group in groups]
                if not all(groups):
                    counts["rejected"] += 1
                    continue
                if op in required_ops and (not ev_ids or not resolved_skeys):
                    counts["rejected"] += 1
                    continue
            elif require_evidence_for_ops is not None and op in require_evidence_for_ops:
                counts["rejected"] += 1
                continue

            def _record_applied_sources(_skeys: list[str] = resolved_skeys) -> None:
                if applied_source_keys_out is not None and _skeys:
                    applied_source_keys_out.update(_skeys)

            def _record_target_sources(
                target_row: Mapping[str, Any],
                *,
                deleted: bool = False,
                _skeys: list[str] = resolved_skeys,
            ) -> None:
                tid = str(target_row.get("id") or "")
                if tid and tid in added_item_sources:
                    sec, prev_skeys = added_item_sources[tid]
                    if deleted:
                        added_item_sources.pop(tid, None)
                        if applied_source_keys_out is not None:
                            applied_source_keys_out.update(prev_skeys)
                            if _skeys:
                                applied_source_keys_out.update(_skeys)
                    else:
                        added_item_sources[tid] = (sec, prev_skeys + list(_skeys))
                    return
                _record_applied_sources(_skeys)

            items: list[dict[str, Any]] = profile[section]
            target_id = str(raw.get("target_id") or "").strip()

            if op in ("refine", "weaken", "expire"):
                target_idx = next(
                    (i for i, row in enumerate(items) if row.get("id") == target_id),
                    None,
                )
                if target_idx is None:
                    counts["rejected"] += 1
                    continue
                target = items[target_idx]
                if _is_protected(target):
                    counts["rejected"] += 1
                    continue

                if op == "expire":
                    items.pop(target_idx)
                    counts["expired"] += 1
                    _record_target_sources(target, deleted=True)
                    continue

                if op == "weaken":
                    score_key = "heat" if section == "interests" else "confidence"
                    deleted_target = False
                    if section == "active_concerns":
                        remaining = max(0.0, float(target.get("expires_at", now)) - now)
                        if remaining <= _DAY_SECONDS:
                            items.pop(target_idx)
                            counts["expired"] += 1
                            deleted_target = True
                        else:
                            target["expires_at"] = now + remaining * 0.5
                            target["updated_at"] = now
                            if ev_ids:
                                target["evidence_ids"] = _normalize_str_list(
                                    list(target.get("evidence_ids") or []) + ev_ids, limit=6,
                                )
                            counts["weakened"] += 1
                    else:
                        new_val = round(float(target.get(score_key, 0.7)) - 0.25, 3)
                        if new_val < 0.25:
                            items.pop(target_idx)
                            counts["expired"] += 1
                            deleted_target = True
                        else:
                            target[score_key] = new_val
                            target["updated_at"] = now
                            if ev_ids:
                                target["evidence_ids"] = _normalize_str_list(
                                    list(target.get("evidence_ids") or []) + ev_ids, limit=6,
                                )
                            counts["weakened"] += 1
                    _record_target_sources(target, deleted=deleted_target)
                    continue

                # op == "refine"
                if section == "interests":
                    topic = _clean_item_text(raw.get("topic") or target.get("topic"))
                    polarity_raw = str(raw.get("polarity") or target.get("polarity") or "positive").strip().lower()
                    polarity = polarity_raw if polarity_raw in _VALID_POLARITIES else target.get("polarity", "positive")
                    # Refine replaces provenance with the newly cited evidence,
                    # so omit-why must not carry over an earlier source's why.
                    why = _clean_item_text(raw.get("why")) if "why" in raw else ""
                    if not topic or _has_clinical_label(topic) or _has_clinical_label(why):
                        counts["rejected"] += 1
                        continue
                    heat = _clamp(_as_float(raw.get("heat"), target.get("heat", 0.6)) or 0.6, 0.25, 1.0)
                    target["topic"] = topic
                    target["why"] = why
                    target.pop("topic_support", None)
                    target["polarity"] = polarity
                    target["heat"] = round(heat, 3)
                    target["updated_at"] = now
                else:
                    new_text = _clean_item_text(raw.get("text"))
                    if not new_text or _has_clinical_label(new_text):
                        counts["rejected"] += 1
                        continue
                    target["text"] = new_text
                    target["updated_at"] = now
                    if section == "active_concerns":
                        ttl_days = int(
                            _clamp(
                                _as_int(raw.get("ttl_days"), target.get("ttl_days", USER_PROFILE_CONCERN_DEFAULT_TTL_DAYS)),
                                USER_PROFILE_CONCERN_MIN_TTL_DAYS,
                                USER_PROFILE_CONCERN_MAX_TTL_DAYS,
                            )
                        )
                        target["ttl_days"] = ttl_days
                        target["expires_at"] = now + ttl_days * _DAY_SECONDS
                # Semantic refinement replaces the claim with one backed by the
                # cited evidence; replace provenance instead of unioning stale
                # source_keys so opting out or suppressing the refining source
                # deterministically invalidates the refined claim.
                if ev_ids:
                    target["evidence_ids"] = _normalize_str_list(ev_ids, limit=6)
                if resolved_skeys:
                    target.update(source_groups_version=2, source_keys=resolved_skeys, source_groups=groups)
                counts["refined"] += 1
                _record_target_sources(target)
                continue

            # op == "add"
            prefix = _SECTION_ID_PREFIX[section]
            if section == "interests":
                topic = _clean_item_text(raw.get("topic"))
                why = _clean_item_text(raw.get("why"))
                if not topic or _has_clinical_label(topic) or _has_clinical_label(why):
                    counts["rejected"] += 1
                    continue
                polarity_raw = str(raw.get("polarity") or "positive").strip().lower()
                polarity = polarity_raw if polarity_raw in _VALID_POLARITIES else "positive"
                heat = _clamp(_as_float(raw.get("heat"), 0.65) or 0.65, 0.25, 1.0)
                existing = next(
                    (row for row in items if row.get("topic", "").casefold() == topic.casefold()),
                    None,
                )
                if existing is not None:
                    if _is_protected(existing):
                        counts["rejected"] += 1
                        if deferred_source_keys_out is not None and resolved_skeys:
                            deferred_source_keys_out.update(resolved_skeys)
                        continue
                    polarity_changed = existing.get("polarity") != polarity
                    semantic_changed = (
                        polarity_changed
                        or (bool(why) and why != existing.get("why"))
                    )
                    if polarity_changed:
                        existing.pop("topic_support", None)
                    elif semantic_changed and existing.get("source_keys"):
                        # An earlier reason independently supports the topic, even if the new reason is withdrawn.
                        bare_groups = _source_groups(existing, existing["source_keys"])
                        _extend_fact_support(existing.setdefault("topic_support", {}), bare_groups)
                    existing["polarity"] = polarity
                    existing["heat"] = round(max(float(existing.get("heat", 0.0)), heat), 3)
                    if why:
                        existing["why"] = why
                    elif polarity_changed:
                        existing["why"] = ""
                    if semantic_changed:
                        existing["evidence_ids"] = _normalize_str_list(ev_ids, limit=6)
                        existing.update(source_groups_version=2, source_keys=resolved_skeys, source_groups=groups)
                    else:
                        existing["evidence_ids"] = _normalize_str_list(
                            list(existing.get("evidence_ids") or []) + ev_ids, limit=6,
                        )
                        # A bare confirmation neither proves the reason nor invalidates its original witness.
                        if why or not existing.get("why"):
                            _extend_fact_support(existing, groups)
                        elif groups:
                            _extend_fact_support(existing.setdefault("topic_support", {}), groups)
                    existing["updated_at"] = now
                    counts["refined"] += 1
                    _record_target_sources(existing)
                else:
                    new_id = f"{prefix}_{secrets.token_hex(4)}"
                    items.append({
                        "id": new_id,
                        "topic": topic,
                        "polarity": polarity,
                        "heat": round(heat, 3),
                        "why": why,
                        "evidence_ids": ev_ids,
                        "source_keys": resolved_skeys,
                        "source_groups": groups,
                        "source_groups_version": 2,
                        "updated_at": now,
                    })
                    counts["added"] += 1
                    added_item_sources[new_id] = (section, list(resolved_skeys))
            else:
                text = _clean_item_text(raw.get("text"))
                if not text or _has_clinical_label(text):
                    counts["rejected"] += 1
                    continue
                existing = next(
                    (row for row in items if row.get("text", "").casefold() == text.casefold()),
                    None,
                )
                if existing is not None:
                    if _is_protected(existing):
                        counts["rejected"] += 1
                        if deferred_source_keys_out is not None and resolved_skeys:
                            deferred_source_keys_out.update(resolved_skeys)
                        continue
                    existing["updated_at"] = now
                    existing["evidence_ids"] = _normalize_str_list(
                        list(existing.get("evidence_ids") or []) + ev_ids, limit=6,
                    )
                    _extend_fact_support(existing, groups)
                    if section == "active_concerns":
                        ttl_days = int(
                            _clamp(
                                _as_int(raw.get("ttl_days"), USER_PROFILE_CONCERN_DEFAULT_TTL_DAYS),
                                USER_PROFILE_CONCERN_MIN_TTL_DAYS,
                                USER_PROFILE_CONCERN_MAX_TTL_DAYS,
                            )
                        )
                        existing["ttl_days"] = ttl_days
                        existing["expires_at"] = now + ttl_days * _DAY_SECONDS
                    counts["refined"] += 1
                    _record_target_sources(existing)
                elif section == "active_concerns":
                    ttl_days = int(
                        _clamp(
                            _as_int(raw.get("ttl_days"), USER_PROFILE_CONCERN_DEFAULT_TTL_DAYS),
                            USER_PROFILE_CONCERN_MIN_TTL_DAYS,
                            USER_PROFILE_CONCERN_MAX_TTL_DAYS,
                        )
                    )
                    new_id = f"{prefix}_{secrets.token_hex(4)}"
                    items.append({
                        "id": new_id,
                        "text": text,
                        "ttl_days": ttl_days,
                        "created_at": now,
                        "expires_at": now + ttl_days * _DAY_SECONDS,
                        "evidence_ids": ev_ids,
                        "source_keys": resolved_skeys,
                        "source_groups": groups,
                        "source_groups_version": 2,
                        "updated_at": now,
                    })
                    counts["added"] += 1
                    added_item_sources[new_id] = (section, list(resolved_skeys))
                else:
                    confidence = _clamp(_as_float(raw.get("confidence"), 0.7) or 0.7, 0.25, 1.0)
                    new_id = f"{prefix}_{secrets.token_hex(4)}"
                    items.append({
                        "id": new_id,
                        "text": text,
                        "confidence": round(confidence, 3),
                        "evidence_ids": ev_ids,
                        "source_keys": resolved_skeys,
                        "source_groups": groups,
                        "source_groups_version": 2,
                        "updated_at": now,
                    })
                    counts["added"] += 1
                    added_item_sources[new_id] = (section, list(resolved_skeys))

        # Enforce per-section caps cleanly while reserving slots for temporarily
        # unverifiable entries from recovering characters so healthy-source adds
        # never evict them while their processed_source_keys remain preserved.
        recovery_evicted_ids: set[str] = set()
        for section, limit in _SECTION_LIMITS.items():
            sort_key = (
                (lambda r: (float(r.get("heat") or 0.0), float(r.get("updated_at") or 0.0)))
                if section == "interests"
                else (lambda r: float(r.get("updated_at") or 0.0))
            )
            if protected_chars:
                protected_items = [r for r in profile[section] if _is_protected(r)]
                mutable_items = [r for r in profile[section] if not _is_protected(r)]
                protected_items.sort(key=sort_key, reverse=True)
                kept_protected = protected_items[:limit]
                remaining_cap = max(0, limit - len(kept_protected))
                mutable_items.sort(key=sort_key, reverse=True)
                for idx, row in enumerate(mutable_items[remaining_cap:], start=remaining_cap):
                    if idx < limit and row.get("id"):
                        recovery_evicted_ids.add(str(row["id"]))
                kept = kept_protected + mutable_items[:remaining_cap]
                kept.sort(key=sort_key, reverse=True)
                profile[section] = kept
            else:
                profile[section].sort(key=sort_key, reverse=True)
                profile[section] = profile[section][:limit]

        # Reconcile newly added items against post-truncation survivors:
        # surviving adds advance applied_source_keys_out, whereas adds evicted
        # solely because recovering entries narrowed capacity are deferred so
        # their evidence stays pending until recovery finishes.
        if added_item_sources:
            surviving_by_sec = {
                sec: {str(row.get("id")) for row in profile[sec] if row.get("id")}
                for sec in _VALID_SECTIONS
            }
            for item_id, (sec, skeys) in added_item_sources.items():
                if not skeys:
                    continue
                if item_id in surviving_by_sec[sec]:
                    if applied_source_keys_out is not None:
                        applied_source_keys_out.update(skeys)
                elif item_id in recovery_evicted_ids:
                    if deferred_source_keys_out is not None:
                        deferred_source_keys_out.update(skeys)
        return counts

    # ── Prompt builders for synthesis ────────────────────────────────

    @staticmethod
    def _serialize_profile_for_prompt_with_sources(
        profile: Mapping[str, Any],
        *,
        exclude_chars: set[str] | frozenset[str] = frozenset(),
    ) -> tuple[str, set[str]]:
        """Serialize current profile sections round-robin and collect shown source keys.

        Round-robin allocation across the four sections guarantees that full
        ``identity`` / ``interests`` lists never crowd out
        ``communication_style`` or ``active_concerns`` (and their ``target_id``s)
        in incremental synthesis or weekly calibration prompts. Also returns the
        ``source_keys`` backing every profile entry actually rendered into the
        prompt so commit-time provenance verification covers ``CURRENT_PROFILE``
        as well as ``NEW_EVIDENCE``. Entries backed by any character in
        ``exclude_chars`` (e.g. unreadable or recovering characters) are omitted
        from ``CURRENT_PROFILE`` so unverified traits are never sent to the
        external LLM and never block synthesis for healthy characters.
        """
        def _entry_excluded(skeys: list[str]) -> bool:
            if not exclude_chars:
                return False
            return any(_source_key_character(sk) in exclude_chars for sk in skeys)

        def _collect_rows(
            entries: Any,
            formatter: Callable[[Mapping[str, Any]], str],
        ) -> list[tuple[str, list[str]]]:
            rows: list[tuple[str, list[str]]] = []
            for entry in (entries or []):
                skeys = _normalize_str_list(entry.get("source_keys"), limit=12)
                if _entry_excluded(skeys):
                    continue
                rows.append((formatter(entry), skeys))
            return rows

        section_rows: list[list[tuple[str, list[str]]]] = [
            _collect_rows(
                profile.get("identity"),
                lambda entry: f"[identity|{entry['id']}] {entry['text']} (conf={entry.get('confidence', 0.7)})",
            ),
            _collect_rows(
                profile.get("interests"),
                lambda entry: (
                    f"[interests|{entry['id']}] {entry['topic']} "
                    f"({entry.get('polarity', 'positive')}, heat={entry.get('heat', 0.6)})"
                    + (f" - {entry['why']}" if entry.get("why") else "")
                ),
            ),
            _collect_rows(
                profile.get("communication_style"),
                lambda entry: (
                    f"[communication_style|{entry['id']}] {entry['text']} "
                    f"(conf={entry.get('confidence', 0.7)})"
                ),
            ),
            _collect_rows(
                profile.get("active_concerns"),
                lambda entry: (
                    f"[active_concerns|{entry['id']}] {entry['text']} "
                    f"(ttl_days={entry.get('ttl_days', USER_PROFILE_CONCERN_DEFAULT_TTL_DAYS)})"
                ),
            ),
        ]
        non_empty = [rows for rows in section_rows if rows]
        if not non_empty:
            return "(empty)", set()

        selected: list[list[tuple[str, list[str]]]] = [[] for _ in non_empty]

        def _join(buckets: list[list[tuple[str, list[str]]]]) -> str:
            return "\n".join(line for bucket in buckets for line, _ in bucket)

        max_depth = max(len(rows) for rows in non_empty)
        for depth in range(max_depth):
            any_added = False
            for idx, rows in enumerate(non_empty):
                if depth >= len(rows):
                    continue
                trial = [list(b) for b in selected]
                trial[idx].append(rows[depth])
                if count_tokens(_join(trial)) <= USER_PROFILE_SYNTHESIS_CURRENT_MAX_TOKENS:
                    selected = trial
                    any_added = True
            if not any_added:
                break
        rendered = _join(selected)
        shown_skeys: set[str] = {
            sk
            for bucket in selected
            for _, skeys in bucket
            for sk in skeys
        }
        return (rendered if rendered else "(empty)"), shown_skeys

    @classmethod
    def _serialize_profile_for_prompt(cls, profile: Mapping[str, Any]) -> str:
        """Serialize current profile sections round-robin within the synthesis budget."""
        rendered, _ = cls._serialize_profile_for_prompt_with_sources(profile)
        return rendered

    @staticmethod
    def _serialize_evidence_for_prompt(
        evidence: list[dict[str, Any]],
        *,
        processed_source_keys: set[str] | None = None,
        prefer_recent: bool = False,
    ) -> tuple[str, dict[str, list[str]], set[str]]:
        """Serialize evidence within budget for incremental or weekly synthesis.

        Returns ``(prompt_block, ev_id_to_source_keys, shown_source_keys)``.
        When ``prefer_recent`` is False (incremental synthesis), unprocessed
        sources are placed first so budget-excluded entries remain pending for
        the next pass. When ``prefer_recent`` is True (weekly calibration),
        more recently dated evidence is placed first with deterministic
        tie-breaking so calibration sees recent completions and updates before
        older rows fill the 2,400-token budget.
        """
        if prefer_recent:
            ordered = sorted(
                evidence,
                key=lambda item: (
                    str(item.get("origin") or ""),
                    str(item.get("text") or "").casefold(),
                    str(item.get("id") or ""),
                ),
            )
            ordered.sort(
                key=lambda item: item.get("timing_key") or ("", ""),
                reverse=True,
            )
        else:
            processed = processed_source_keys or set()
            unprocessed: list[dict[str, Any]] = []
            already: list[dict[str, Any]] = []
            for item in evidence:
                skeys = item.get("source_keys") or [item["source_key"]]
                if any(sk not in processed for sk in skeys):
                    unprocessed.append(item)
                else:
                    already.append(item)
            ordered = unprocessed + already
        lines = [
            f"[{item['id']}] ({item['origin']}, {item['timing']}) {item['text']}"
            if item.get("timing")
            else f"[{item['id']}] ({item['origin']}) {item['text']}"
            for item in ordered
        ]
        kept, _ = take_lines_within_token_budget(
            lines, USER_PROFILE_SYNTHESIS_EVIDENCE_MAX_TOKENS,
        )
        shown_items = ordered[:len(kept)]
        ev_map: dict[str, list[str]] = {}
        shown_skeys: set[str] = set()
        for item in shown_items:
            skeys = list(item.get("source_keys") or [item["source_key"]])
            ev_map[item["id"]] = skeys
            shown_skeys.update(skeys)
        return "\n".join(kept), ev_map, shown_skeys

    @staticmethod
    def _detect_prompt_lang(evidence: list[dict[str, Any]]) -> str:
        from utils.language_utils import (
            detect_prompt_language_with_ascii_fallback,
            get_global_language_full,
        )

        sample = "\n".join(str(item.get("text") or "") for item in evidence[:20])
        return normalize_user_profile_locale(
            detect_prompt_language_with_ascii_fallback(
                sample, ui_language=get_global_language_full(),
            )
        )

    # ── Background dialectic maintenance (incremental + weekly) ──────

    @staticmethod
    def _has_unverified_prompt_source(
        prompt_skeys: set[str],
        latest_chars: Mapping[str, Any],
        latest_active_skeys: set[str],
    ) -> bool:
        """Return True if any prompt-backing source is revoked, missing, or unreadable.

        Unlike provenance pruning (which preserves existing entries for
        ``recovering_chars``), authorizing a newly generated LLM batch requires
        every source shown in ``CURRENT_PROFILE`` or ``NEW_EVIDENCE`` to still
        be shared and actively verified on disk.
        """
        for sk in prompt_skeys:
            owner = _source_key_character(sk)
            if owner and not _is_owner_shared(latest_chars, owner):
                return True
            if sk not in latest_active_skeys:
                return True
        return False

    async def _areverify_prompt_sources(
        self,
        prompt_skeys: set[str],
        *,
        characters_data: Mapping[str, Any] | None = None,
    ) -> str | None:
        """Re-check authoritative sharing and evidence right before sending a prompt.

        Returns a skip reason (``'characters_unreadable'`` or ``'sources_changed'``)
        when any source rendered into ``CURRENT_PROFILE`` or ``NEW_EVIDENCE`` is
        no longer verified, preventing revoked private data from being transmitted
        to an external LLM.
        """
        if not prompt_skeys:
            return None
        latest_chars = await asyncio.to_thread(self._sharing_roster, characters_data)
        if latest_chars is None:
            return "characters_unreadable"
        _, _, latest_active_skeys, _ = await asyncio.to_thread(
            self._collect_private_evidence_with_state, characters_data=latest_chars,
        )
        if self._has_unverified_prompt_source(prompt_skeys, latest_chars, latest_active_skeys):
            return "sources_changed"
        return None

    @staticmethod
    async def _invoke_model_wrapper(
        caller: Callable[..., Awaitable[Any]],
        prompt: str,
        *,
        should_call_model: Callable[[], Awaitable[bool]] | None = None,
    ) -> Any:
        """Invoke a model wrapper, forwarding ``should_call_model`` when accepted."""
        if should_call_model is not None:
            try:
                params = inspect.signature(caller).parameters
                accepts_gate = (
                    "should_call_model" in params
                    or any(
                        p.kind == inspect.Parameter.VAR_KEYWORD
                        for p in params.values()
                    )
                )
            except (TypeError, ValueError):
                accepts_gate = False
            if accepts_gate:
                return await caller(prompt, should_call_model=should_call_model)
        return await caller(prompt)

    async def amaintain_incremental(
        self,
        *,
        now: float | None = None,
        characters_data: Mapping[str, Any] | None = None,
        should_call_model: Callable[[], Awaitable[bool]] | None = None,
    ) -> dict[str, Any]:
        """Run one watermark-gated incremental dialectic update (0 LLM when idle/unchanged)."""
        ts = float(now if now is not None else _now())
        async with _synthesis_alock_for(self.profile_path):
            chars = await asyncio.to_thread(self._sharing_roster, characters_data)
            if chars is None:
                return {"skipped": "characters_unreadable", "purged": 0}
            profile = await self.aload_profile(now=ts)
            evidence, fingerprint, active_skeys, recovering_chars = await asyncio.to_thread(
                self._collect_private_evidence_with_state, characters_data=chars,
            )

            # Deterministic 0-LLM provenance reconciliation: purge traits or rhythm
            # buckets belonging to opted-out characters or retired/suppressed facts,
            # and persist in-place source_keys trims even when no full entry was
            # removed, so downstream CURRENT_PROFILE serialization never carries
            # stale revoked keys.
            pruned_profile, purged = self._filter_profile_by_provenance(
                profile,
                characters_data=chars,
                active_source_keys=active_skeys,
                recovering_chars=recovering_chars,
            )
            stale_processed = any(
                sk not in active_skeys and _source_key_character(sk) not in recovering_chars
                for sk in (profile["meta"].get("processed_source_keys") or [])
            )
            profile_changed = purged > 0 or pruned_profile != profile or stale_processed
            if profile_changed:
                def _persist_purge() -> None:
                    with _file_lock_for(self.profile_path):
                        fresh = self._read_unlocked(now=ts)
                        cleaned, removed = self._filter_profile_by_provenance(
                            fresh,
                            characters_data=chars,
                            active_source_keys=active_skeys,
                            recovering_chars=recovering_chars,
                        )
                        prev_processed = list(cleaned["meta"].get("processed_source_keys") or [])
                        cleaned_processed = [
                            sk for sk in prev_processed
                            if sk in active_skeys or _source_key_character(sk) in recovering_chars
                        ]
                        if (
                            removed > 0
                            or cleaned != fresh
                            or len(cleaned_processed) != len(prev_processed)
                        ):
                            # Retain only still-active (or recovering) processed keys
                            # and clear the legacy full-corpus fingerprint so later
                            # re-opt-in cleanly re-synthesizes restored sources.
                            cleaned["meta"]["processed_source_keys"] = cleaned_processed
                            cleaned["meta"]["last_evidence_fingerprint"] = ""
                            self._write_unlocked(cleaned)

                await asyncio.to_thread(_persist_purge)
            profile = pruned_profile

            last_at = _as_float(profile["meta"].get("last_incremental_at"))
            last_attempt = _as_float(profile["meta"].get("last_incremental_attempt_at"))
            mem_attempt = (
                self._last_incremental_attempt_mem
                if self._last_incremental_attempt_mem is not None
                and self._last_incremental_attempt_mem <= ts + 60.0
                else None
            )
            last_refs = [v for v in (last_at, last_attempt, mem_attempt) if v is not None]
            if (
                last_refs
                and ts - max(last_refs) < USER_PROFILE_INCREMENTAL_INTERVAL_HOURS * _HOUR_SECONDS
            ):
                return {"skipped": "cooldown", "purged": purged}

            if len(evidence) < USER_PROFILE_COLD_START_MIN_EVIDENCE:
                return {"skipped": "cold_start", "evidence_count": len(evidence), "purged": purged}

            processed_set = set(profile["meta"].get("processed_source_keys") or [])
            # Legacy compatibility: if processed_source_keys is empty but the old
            # fingerprint matches, treat as unchanged.
            if not processed_set and fingerprint == profile["meta"].get("last_evidence_fingerprint"):
                return {"skipped": "unchanged", "evidence_count": len(evidence), "purged": purged}
            has_unprocessed = any(
                any(sk not in processed_set for sk in (item.get("source_keys") or [item["source_key"]]))
                for item in evidence
            )
            if not has_unprocessed:
                return {"skipped": "unchanged", "evidence_count": len(evidence), "purged": purged}

            lang = await asyncio.to_thread(self._detect_prompt_lang, evidence)
            current_block, shown_profile_skeys = await asyncio.to_thread(
                lambda: self._serialize_profile_for_prompt_with_sources(
                    profile, exclude_chars=recovering_chars,
                ),
            )
            evidence_block, shown_ev_map, shown_skeys = await asyncio.to_thread(
                self._serialize_evidence_for_prompt,
                evidence,
                processed_source_keys=processed_set,
            )
            if not shown_ev_map:
                return {"skipped": "empty_evidence", "purged": purged}
            prompt = _fill_template(
                get_user_profile_incremental_prompt(lang),
                {
                    "CURRENT_PROFILE": fence_safe(current_block),
                    "NEW_EVIDENCE": fence_safe(evidence_block),
                    "TODAY": format_user_profile_today(datetime.fromtimestamp(ts).date(), lang),
                },
            )
            prompt_skeys: set[str] = {
                sk for skeys in shown_ev_map.values() for sk in skeys
            } | shown_profile_skeys

            cancel_reason: list[str] = ["precondition_cancelled"]

            async def _dispatch_gate() -> bool:
                skip_reason = await self._areverify_prompt_sources(
                    prompt_skeys, characters_data=characters_data,
                )
                if skip_reason is not None:
                    cancel_reason[0] = skip_reason
                    return False
                if should_call_model is not None and not await should_call_model():
                    cancel_reason[0] = "precondition_cancelled"
                    return False
                return True

            if not await _dispatch_gate():
                return {"skipped": cancel_reason[0], "purged": purged}

            raw_ops = await self._invoke_model_wrapper(
                self._acall_incremental_model,
                prompt,
                should_call_model=_dispatch_gate,
            )
            if raw_ops is _PRECONDITION_CANCELLED:
                return {"skipped": cancel_reason[0], "purged": purged}
            if isinstance(raw_ops, tuple) and len(raw_ops) == 2:
                ops, ops_truncated = raw_ops[0], bool(raw_ops[1])
            else:
                ops, ops_truncated = raw_ops, False
            if ops is None:
                def _record_inc_attempt() -> tuple[bool, float]:
                    with _file_lock_for(self.profile_path):
                        attempt_ts = float(now) if now is not None else max(ts, float(_now()))
                        fresh = self._read_unlocked(now=attempt_ts)
                        fresh["meta"]["last_incremental_attempt_at"] = attempt_ts
                        return self._write_unlocked(fresh), attempt_ts

                attempt_saved, attempt_ts = await asyncio.to_thread(_record_inc_attempt)
                self._last_incremental_attempt_mem = None if attempt_saved else attempt_ts
                return {"failed": True, "purged": purged}

            commit_ts_box: list[float] = [ts]

            def _commit() -> dict[str, Any]:
                with _file_lock_for(self.profile_path):
                    latest_chars = self._sharing_roster(characters_data)
                    if latest_chars is None:
                        return {"skipped": "characters_unreadable", "purged": purged}
                    _, _, latest_active_skeys, latest_recovering_chars = (
                        self._collect_private_evidence_with_state(characters_data=latest_chars)
                    )
                    commit_ts = float(now) if now is not None else max(ts, float(_now()))
                    commit_ts_box[0] = commit_ts
                    fresh = self._read_unlocked(now=commit_ts)
                    cleaned, removed = self._filter_profile_by_provenance(
                        fresh,
                        characters_data=latest_chars,
                        active_source_keys=latest_active_skeys,
                        recovering_chars=latest_recovering_chars,
                    )
                    if self._has_unverified_prompt_source(
                        prompt_skeys, latest_chars, latest_active_skeys,
                    ):
                        prev_processed = list(cleaned["meta"].get("processed_source_keys") or [])
                        cleaned_processed = [
                            sk for sk in prev_processed
                            if sk in latest_active_skeys
                            or _source_key_character(sk) in latest_recovering_chars
                        ]
                        if (
                            removed > 0
                            or cleaned != fresh
                            or len(cleaned_processed) != len(prev_processed)
                        ):
                            cleaned["meta"]["processed_source_keys"] = cleaned_processed
                            cleaned["meta"]["last_evidence_fingerprint"] = ""
                            self._write_unlocked(cleaned)
                        return {"skipped": "sources_changed", "purged": purged + removed}

                    fresh = cleaned

                    applied_skeys: set[str] = set()
                    deferred_skeys: set[str] = set()
                    counts = self._apply_ops_to_profile(
                        fresh,
                        ops,
                        allowed_ops=_INCREMENTAL_OPS,
                        evidence_id_to_source_keys=shown_ev_map,
                        now=commit_ts,
                        applied_source_keys_out=applied_skeys,
                        deferred_source_keys_out=deferred_skeys,
                        protected_chars=latest_recovering_chars,
                    )
                    # Partial batch: either the JSON array was truncated mid-stream
                    # and salvaged, the model hit the prompt's 12-op ceiling while
                    # leaving some shown evidence uncovered, or recovery-slot
                    # protection deferred one or more healthy adds. Exclude deferred
                    # sources on all paths and keep uncovered facts pending on
                    # cap-hit/truncated batches, while complete sub-cap responses
                    # (including ``[]`` for "no update needed") still advance all
                    # non-deferred shown keys.
                    effective_applied = applied_skeys - deferred_skeys
                    op_cap_hit = (
                        len(ops) >= _INCREMENTAL_PROMPT_MAX_OPS
                        and not shown_skeys.issubset(effective_applied)
                    )
                    partial_batch = ops_truncated or op_cap_hit or bool(deferred_skeys)
                    newly_processed = (
                        effective_applied
                        if (ops_truncated or op_cap_hit)
                        else (shown_skeys - deferred_skeys)
                    )
                    merged_processed = (
                        (set(fresh["meta"].get("processed_source_keys") or []) | newly_processed)
                        - deferred_skeys
                    )
                    # Drop keys whose source vanished (except recovering characters)
                    # without imposing an arbitrary truncation cap below the live
                    # corpus size, so large corpora advance cleanly to completion
                    # instead of re-processing dropped tail keys every day.
                    kept_processed = sorted(
                        sk for sk in merged_processed
                        if sk in latest_active_skeys
                        or _source_key_character(sk) in latest_recovering_chars
                    )
                    fresh["meta"]["last_incremental_at"] = commit_ts
                    fresh["meta"]["last_incremental_attempt_at"] = commit_ts
                    # Seed the weekly calibration clock on first-ever synthesis so
                    # a freshly built profile does not immediately pay for a
                    # thinking-on weekly calibration in the exact same idle tick.
                    if fresh["meta"].get("last_weekly_at") is None:
                        fresh["meta"]["last_weekly_at"] = commit_ts
                    fresh["meta"]["processed_source_keys"] = kept_processed
                    if not partial_batch and latest_active_skeys.issubset(kept_processed):
                        fresh["meta"]["last_evidence_fingerprint"] = fingerprint
                    else:
                        fresh["meta"]["last_evidence_fingerprint"] = ""
                    fresh["meta"]["last_evidence_count"] = len(evidence)
                    saved = self._write_unlocked(fresh)
                    return {
                        "saved": saved,
                        "truncated": ops_truncated,
                        "op_cap_hit": op_cap_hit,
                        "evidence_count": len(evidence),
                        "shown_count": len(shown_ev_map),
                        "purged": purged + removed,
                        **counts,
                    }

            outcome = await asyncio.to_thread(_commit)
            if "skipped" in outcome:
                return outcome
            self._last_incremental_attempt_mem = (
                None if outcome.get("saved") else commit_ts_box[0]
            )
            logger.info(
                "[UserProfile] incremental done fp=%s ev=%d shown=%d added=%d refined=%d weakened=%d expired=%d rejected=%d purged=%d saved=%s",
                fingerprint[:8],
                len(evidence),
                outcome.get("shown_count", 0),
                outcome.get("added", 0),
                outcome.get("refined", 0),
                outcome.get("weakened", 0),
                outcome.get("expired", 0),
                outcome.get("rejected", 0),
                outcome.get("purged", purged),
                outcome.get("saved", False),
            )
            return outcome

    async def amaintain_weekly(
        self,
        *,
        now: float | None = None,
        characters_data: Mapping[str, Any] | None = None,
        should_call_model: Callable[[], Awaitable[bool]] | None = None,
    ) -> dict[str, Any]:
        """Run one weekly deep dialectic calibration with thinking enabled.

        Intentionally never advances the incremental evidence watermark
        (``processed_source_keys`` / ``last_evidence_fingerprint``), because
        weekly calibration only performs ``refine / weaken / expire`` and cannot
        add new traits from unseen evidence.

        Also intentionally exempt from ``USER_PROFILE_COLD_START_MIN_EVIDENCE``:
        the cold-start threshold gates creating new traits from sparse facts in
        ``amaintain_incremental``, whereas weekly calibration only refines,
        weakens, or expires already-existing profile traits (and skips with
        ``empty_profile`` whenever no traits survive provenance filtering).
        """
        ts = float(now if now is not None else _now())
        async with _synthesis_alock_for(self.profile_path):
            chars = await asyncio.to_thread(self._sharing_roster, characters_data)
            if chars is None:
                return {"skipped": "characters_unreadable", "purged": 0}
            profile = await self.aload_profile(now=ts)
            last_weekly = _as_float(profile["meta"].get("last_weekly_at"))
            last_weekly_attempt = _as_float(profile["meta"].get("last_weekly_attempt_at"))
            mem_weekly_attempt = (
                self._last_weekly_attempt_mem
                if self._last_weekly_attempt_mem is not None
                and self._last_weekly_attempt_mem <= ts + 60.0
                else None
            )
            weekly_attempt_refs = [
                v for v in (last_weekly_attempt, mem_weekly_attempt) if v is not None
            ]
            if (
                last_weekly is not None
                and ts - last_weekly < USER_PROFILE_WEEKLY_INTERVAL_DAYS * _DAY_SECONDS
            ) or (
                weekly_attempt_refs
                and ts - max(weekly_attempt_refs)
                < USER_PROFILE_INCREMENTAL_INTERVAL_HOURS * _HOUR_SECONDS
            ):
                return {"skipped": "cooldown"}

            evidence, _, active_skeys, recovering_chars = await asyncio.to_thread(
                self._collect_private_evidence_with_state, characters_data=chars,
            )
            pruned_profile, purged = self._filter_profile_by_provenance(
                profile,
                characters_data=chars,
                active_source_keys=active_skeys,
                recovering_chars=recovering_chars,
            )
            stale_processed = any(
                sk not in active_skeys and _source_key_character(sk) not in recovering_chars
                for sk in (profile["meta"].get("processed_source_keys") or [])
            )
            profile_changed = purged > 0 or pruned_profile != profile or stale_processed
            profile = pruned_profile
            has_items = any(profile.get(sec) for sec in _VALID_SECTIONS)
            if not has_items:
                if profile_changed:
                    def _persist_weekly_purge() -> None:
                        with _file_lock_for(self.profile_path):
                            fresh = self._read_unlocked(now=ts)
                            cleaned, removed = self._filter_profile_by_provenance(
                                fresh,
                                characters_data=chars,
                                active_source_keys=active_skeys,
                                recovering_chars=recovering_chars,
                            )
                            prev_processed = list(cleaned["meta"].get("processed_source_keys") or [])
                            cleaned_processed = [
                                sk for sk in prev_processed
                                if sk in active_skeys or _source_key_character(sk) in recovering_chars
                            ]
                            if (
                                removed > 0
                                or cleaned != fresh
                                or len(cleaned_processed) != len(prev_processed)
                            ):
                                cleaned["meta"]["processed_source_keys"] = cleaned_processed
                                cleaned["meta"]["last_evidence_fingerprint"] = ""
                                self._write_unlocked(cleaned)

                    await asyncio.to_thread(_persist_weekly_purge)
                return {"skipped": "empty_profile", "purged": purged}

            lang = await asyncio.to_thread(self._detect_prompt_lang, evidence)
            current_block, shown_profile_skeys = await asyncio.to_thread(
                lambda: self._serialize_profile_for_prompt_with_sources(
                    profile, exclude_chars=recovering_chars,
                ),
            )
            if current_block == "(empty)":
                return {"skipped": "empty_profile", "purged": purged}
            evidence_block, shown_ev_map, _ = await asyncio.to_thread(
                self._serialize_evidence_for_prompt,
                evidence,
                prefer_recent=True,
            )
            prompt = _fill_template(
                get_user_profile_weekly_calibration_prompt(lang),
                {
                    "CURRENT_PROFILE": fence_safe(current_block),
                    "NEW_EVIDENCE": fence_safe(evidence_block or "(none)"),
                    "TODAY": format_user_profile_today(datetime.fromtimestamp(ts).date(), lang),
                },
            )
            prompt_skeys: set[str] = {
                sk for skeys in shown_ev_map.values() for sk in skeys
            } | shown_profile_skeys

            cancel_reason: list[str] = ["precondition_cancelled"]

            async def _dispatch_gate() -> bool:
                skip_reason = await self._areverify_prompt_sources(
                    prompt_skeys, characters_data=characters_data,
                )
                if skip_reason is not None:
                    cancel_reason[0] = skip_reason
                    return False
                if should_call_model is not None and not await should_call_model():
                    cancel_reason[0] = "precondition_cancelled"
                    return False
                return True

            if not await _dispatch_gate():
                return {"skipped": cancel_reason[0], "purged": purged}

            ops = await self._invoke_model_wrapper(
                self._acall_weekly_model,
                prompt,
                should_call_model=_dispatch_gate,
            )
            if ops is _PRECONDITION_CANCELLED:
                return {"skipped": cancel_reason[0], "purged": purged}
            if ops is None:
                def _record_weekly_attempt() -> tuple[bool, float]:
                    with _file_lock_for(self.profile_path):
                        attempt_ts = float(now) if now is not None else max(ts, float(_now()))
                        fresh = self._read_unlocked(now=attempt_ts)
                        fresh["meta"]["last_weekly_attempt_at"] = attempt_ts
                        return self._write_unlocked(fresh), attempt_ts

                attempt_saved, attempt_ts = await asyncio.to_thread(_record_weekly_attempt)
                self._last_weekly_attempt_mem = None if attempt_saved else attempt_ts
                return {"failed": True, "purged": purged}

            commit_ts_box: list[float] = [ts]

            def _commit() -> dict[str, Any]:
                with _file_lock_for(self.profile_path):
                    latest_chars = self._sharing_roster(characters_data)
                    if latest_chars is None:
                        return {"skipped": "characters_unreadable", "purged": purged}
                    _, _, latest_active_skeys, latest_recovering_chars = (
                        self._collect_private_evidence_with_state(characters_data=latest_chars)
                    )
                    commit_ts = float(now) if now is not None else max(ts, float(_now()))
                    commit_ts_box[0] = commit_ts
                    fresh = self._read_unlocked(now=commit_ts)
                    cleaned, removed = self._filter_profile_by_provenance(
                        fresh,
                        characters_data=latest_chars,
                        active_source_keys=latest_active_skeys,
                        recovering_chars=latest_recovering_chars,
                    )
                    prev_processed = list(cleaned["meta"].get("processed_source_keys") or [])
                    cleaned_processed = [
                        sk for sk in prev_processed
                        if sk in latest_active_skeys
                        or _source_key_character(sk) in latest_recovering_chars
                    ]
                    if self._has_unverified_prompt_source(
                        prompt_skeys, latest_chars, latest_active_skeys,
                    ):
                        if (
                            removed > 0
                            or cleaned != fresh
                            or len(cleaned_processed) != len(prev_processed)
                        ):
                            cleaned["meta"]["processed_source_keys"] = cleaned_processed
                            cleaned["meta"]["last_evidence_fingerprint"] = ""
                            self._write_unlocked(cleaned)
                        return {"skipped": "sources_changed", "purged": max(purged, removed)}

                    fresh = cleaned
                    if removed > 0 or len(cleaned_processed) != len(prev_processed):
                        # Remove invalidated keys from incremental progress so
                        # re-opting-in later rebuilds purged traits cleanly,
                        # without ever marking weekly's shown evidence processed.
                        fresh["meta"]["processed_source_keys"] = cleaned_processed
                        fresh["meta"]["last_evidence_fingerprint"] = ""
                    counts = self._apply_ops_to_profile(
                        fresh,
                        ops,
                        allowed_ops=_WEEKLY_OPS,
                        evidence_id_to_source_keys=shown_ev_map,
                        require_evidence_for_ops=frozenset({"refine"}),
                        now=commit_ts,
                        protected_chars=latest_recovering_chars,
                    )
                    # Never advance incremental processed_source_keys or
                    # last_evidence_fingerprint from weekly calibration.
                    fresh["meta"]["last_weekly_at"] = commit_ts
                    fresh["meta"]["last_weekly_attempt_at"] = commit_ts
                    saved = self._write_unlocked(fresh)
                    return {"saved": saved, "purged": max(purged, removed), **counts}

            outcome = await asyncio.to_thread(_commit)
            if "skipped" in outcome:
                return outcome
            self._last_weekly_attempt_mem = (
                None if outcome.get("saved") else commit_ts_box[0]
            )
            logger.info(
                "[UserProfile] weekly calibration done refined=%d weakened=%d expired=%d rejected=%d purged=%d saved=%s",
                outcome.get("refined", 0),
                outcome.get("weakened", 0),
                outcome.get("expired", 0),
                outcome.get("rejected", 0),
                outcome.get("purged", purged),
                outcome.get("saved", False),
            )
            return outcome

    async def _acall_incremental_model(
        self,
        prompt: str,
        *,
        should_call_model: Callable[[], Awaitable[bool]] | None = None,
    ) -> Any:
        from utils.llm_client import create_chat_llm_async
        from utils.token_tracker import set_call_type

        try:
            set_call_type("memory_user_profile_incremental")
            api_config = await self._config_manager.aget_model_api_config("memory")
            llm = await create_chat_llm_async(
                api_config["model"],
                api_config["base_url"],
                api_config["api_key"],
                timeout=MEMORY_LLM_HARD_TIMEOUT_SECONDS,
                max_retries=0,
                max_completion_tokens=USER_PROFILE_INCREMENTAL_MAX_OUTPUT_TOKENS,
                provider_type=api_config.get("provider_type"),
                api_protocol=api_config.get("api_protocol"),
            )
            cancelled = False
            try:
                if should_call_model is not None and not await should_call_model():
                    cancelled = True
                    return _PRECONDITION_CANCELLED
                resp = await llm.ainvoke(prompt)  # noqa: LLM_INPUT_BUDGET  # current profile capped at USER_PROFILE_SYNTHESIS_CURRENT_MAX_TOKENS and evidence at USER_PROFILE_SYNTHESIS_EVIDENCE_MAX_TOKENS.
            finally:
                if cancelled:
                    try:
                        await llm.aclose()
                    except Exception:
                        logger.debug(
                            "[UserProfile] ignored client close error on cancelled incremental call"
                        )
                else:
                    await llm.aclose()
            return _parse_ops_json_with_meta(resp)
        except Exception as exc:
            logger.warning(
                "[UserProfile] incremental model call failed: %s", type(exc).__name__,
            )
            return None

    async def _acall_weekly_model(
        self,
        prompt: str,
        *,
        should_call_model: Callable[[], Awaitable[bool]] | None = None,
    ) -> Any:
        from memory.thinking_llm import ThinkingCallCancelled, ainvoke_thinking
        from utils.token_tracker import set_call_type

        try:
            set_call_type("memory_user_profile_weekly")
            api_config = await self._config_manager.aget_model_api_config("memory")
            if should_call_model is not None and not await should_call_model():
                return _PRECONDITION_CANCELLED
            extra_kwargs: dict[str, Any] = {}
            if should_call_model is not None:
                try:
                    params = inspect.signature(ainvoke_thinking).parameters
                    if "before_invoke" in params or any(
                        p.kind == inspect.Parameter.VAR_KEYWORD
                        for p in params.values()
                    ):
                        extra_kwargs["before_invoke"] = should_call_model
                except (TypeError, ValueError):
                    pass
            resp, _ = await ainvoke_thinking(  # noqa: LLM_INPUT_BUDGET  # current profile and evidence are token-capped before prompt assembly.
                api_config,
                prompt,
                timeout=MEMORY_LLM_HARD_TIMEOUT_SECONDS,
                call_label="shared user_profile_weekly",
                **extra_kwargs,
            )
            return _parse_ops_json(resp)
        except ThinkingCallCancelled:
            return _PRECONDITION_CANCELLED
        except Exception as exc:
            logger.warning(
                "[UserProfile] weekly calibration model call failed: %s", type(exc).__name__,
            )
            return None

    # ── Consumer-specific token-budgeted renderers ───────────────────

    @staticmethod
    def _render_grouped_section(
        slice_kind: str,
        groups: list[tuple[str, list[str]]],
        *,
        lang: str,
        max_tokens: int,
    ) -> str:
        """Render labeled category groups while budgeting individual entries fairly.

        Adds entries round-robin across non-empty groups so one oversized
        category (e.g., 8 long communication-style rules) can never starve
        later categories or collapse the entire slice to empty.
        """
        non_empty = [
            (label, [item for item in items if item])
            for label, items in groups
            if any(items)
        ]
        if not non_empty:
            return ""
        header = f"### {get_user_profile_section_header(slice_kind, lang)}"
        if count_tokens(header) >= max_tokens:
            return ""

        selected: list[list[str]] = [[] for _ in non_empty]

        def _format_candidate(candidate_selected: list[list[str]]) -> str:
            lines = [header]
            for (label, _), picked in zip(non_empty, candidate_selected):
                if picked:
                    lines.append(f"- {label}: {'; '.join(picked)}")
            return "\n".join(lines)

        max_depth = max(len(items) for _, items in non_empty)
        for depth in range(max_depth):
            any_added = False
            for idx, (_, items) in enumerate(non_empty):
                if depth >= len(items):
                    continue
                entry = items[depth]
                trial = [list(p) for p in selected]
                trial[idx].append(entry)
                rendered = _format_candidate(trial)
                if count_tokens(rendered) <= max_tokens:
                    selected = trial
                    any_added = True
                elif not selected[idx]:
                    # Try truncating the group's first entry so the category still
                    # fits gracefully when individual entries are long.
                    base_without = _format_candidate(selected)
                    label = non_empty[idx][0]
                    prefix_overhead = count_tokens(f"\n- {label}: ")
                    avail = max_tokens - count_tokens(base_without) - prefix_overhead
                    if avail >= 6:
                        shortened = truncate_to_tokens_at_boundary(entry, avail).strip()
                        if shortened:
                            trial_short = [list(p) for p in selected]
                            trial_short[idx].append(shortened)
                            if count_tokens(_format_candidate(trial_short)) <= max_tokens:
                                selected = trial_short
                                any_added = True
            if not any_added and all(bool(p) for p in selected):
                break

        if not any(selected):
            return ""
        return _format_candidate(selected)

    def _load_validated_profile_for_render(
        self,
        *,
        chars: Mapping[str, Any] | None,
        now: float | None,
    ) -> dict[str, Any]:
        """Load disk profile and deterministically filter invalidated provenance."""
        profile = self.load_profile(now=now)
        has_provenance = any(
            entry.get("source_keys")
            for sec in _VALID_SECTIONS
            for entry in (profile.get(sec) or [])
        )
        if not has_provenance:
            return profile
        _, _, active_skeys, recovering_chars = self._collect_private_evidence_with_state(
            characters_data=chars,
        )
        filtered, _ = self._filter_profile_by_provenance(
            profile,
            characters_data=chars,
            active_source_keys=active_skeys,
            recovering_chars=recovering_chars,
            for_render=True,
        )
        return filtered

    def _format_dialog_from_profile(
        self,
        profile: Mapping[str, Any],
        norm_lang: str,
        *,
        chars: Mapping[str, Any],
        master_card: Mapping[str, Any] | None = None,
    ) -> str:
        has_synthesized = bool(
            profile["identity"]
            or profile["communication_style"]
            or profile["active_concerns"]
        )
        if not has_synthesized:
            return ""

        card = master_card if master_card is not None else (chars.get("主人") if isinstance(chars, Mapping) else None)
        id_parts = _extract_master_card_baseline(card) + [
            item["text"] for item in profile["identity"]
        ]
        dedup_id: list[str] = []
        seen: set[str] = set()
        for part in id_parts:
            key = part.casefold()
            if key not in seen:
                seen.add(key)
                dedup_id.append(part)

        groups: list[tuple[str, list[str]]] = [
            (get_user_profile_group_label("identity", norm_lang), dedup_id),
            (
                get_user_profile_group_label("style", norm_lang),
                [item["text"] for item in profile["communication_style"]],
            ),
            (
                get_user_profile_group_label("concerns", norm_lang),
                [item["text"] for item in profile["active_concerns"]],
            ),
        ]
        return self._render_grouped_section(
            "dialog",
            groups,
            lang=norm_lang,
            max_tokens=USER_PROFILE_DIALOG_RENDER_MAX_TOKENS,
        )

    def _format_proactive_p1_from_profile(
        self,
        profile: Mapping[str, Any],
        norm_lang: str,
    ) -> str:
        interests = profile["interests"]
        if not interests:
            return ""
        likes = [
            f"{it['topic']} ({it['why']})" if it.get("why") else it["topic"]
            for it in interests if it.get("polarity") == "positive"
        ]
        dislikes = [
            f"{it['topic']} ({it['why']})" if it.get("why") else it["topic"]
            for it in interests if it.get("polarity") == "negative"
        ]
        neutral = [
            it["topic"] for it in interests if it.get("polarity") == "neutral"
        ]
        groups: list[tuple[str, list[str]]] = [
            (get_user_profile_group_label("likes", norm_lang), likes),
            (get_user_profile_group_label("dislikes", norm_lang), dislikes),
            (get_user_profile_group_label("neutral", norm_lang), neutral),
        ]
        return self._render_grouped_section(
            "proactive_p1",
            groups,
            lang=norm_lang,
            max_tokens=USER_PROFILE_PROACTIVE_P1_RENDER_MAX_TOKENS,
        )

    def _format_proactive_p2_from_profile(
        self,
        profile: Mapping[str, Any],
        norm_lang: str,
        *,
        chars: Mapping[str, Any],
    ) -> str:
        rhythm_summary = _summarize_activity_rhythm(
            profile["activity_rhythm"], norm_lang, characters_data=chars,
        )
        if not rhythm_summary:
            return ""
        groups: list[tuple[str, list[str]]] = [
            (
                get_user_profile_group_label("rhythm", norm_lang),
                [rhythm_summary],
            ),
        ]
        return self._render_grouped_section(
            "proactive_p2",
            groups,
            lang=norm_lang,
            max_tokens=USER_PROFILE_PROACTIVE_P2_RENDER_MAX_TOKENS,
        )

    def render_for_dialog(
        self,
        lang: str = "zh",
        *,
        character_name: str | None = None,
        characters_data: Mapping[str, Any] | None = None,
        master_card: Mapping[str, Any] | None = None,
        now: float | None = None,
    ) -> str:
        """Render the main-dialog ``/new_dialog`` slice (``USER_PROFILE_DIALOG_RENDER_MAX_TOKENS``)."""
        chars = self._sharing_roster(characters_data)
        if chars is None or (character_name and not is_character_profile_shared(chars, character_name)):
            return ""
        profile = self._load_validated_profile_for_render(chars=chars, now=now)
        return self._format_dialog_from_profile(
            profile,
            normalize_user_profile_locale(lang),
            chars=chars,
            master_card=master_card,
        )

    def render_for_proactive_phase1(
        self,
        lang: str = "zh",
        *,
        character_name: str | None = None,
        characters_data: Mapping[str, Any] | None = None,
        now: float | None = None,
    ) -> str:
        """Render the proactive Phase 1 slice (interests & fatigue zones, <= 200 tokens)."""
        chars = self._sharing_roster(characters_data)
        if chars is None or (character_name and not is_character_profile_shared(chars, character_name)):
            return ""
        profile = self._load_validated_profile_for_render(chars=chars, now=now)
        return self._format_proactive_p1_from_profile(
            profile, normalize_user_profile_locale(lang),
        )

    def render_for_proactive_phase2(
        self,
        lang: str = "zh",
        *,
        character_name: str | None = None,
        characters_data: Mapping[str, Any] | None = None,
        now: float | None = None,
    ) -> str:
        """Render the proactive Phase 2 / Messenger Cat rhythm slice (<= 200 tokens).

        Phase 2 and Messenger Cat already receive ``identity``,
        ``communication_style``, and ``active_concerns`` via ``/new_dialog``'s
        ``inner_thoughts`` block, so this slice carries only the non-overlapping
        0-LLM ``activity_rhythm`` summary to avoid prompt duplication.
        """
        chars = self._sharing_roster(characters_data)
        if chars is None or (character_name and not is_character_profile_shared(chars, character_name)):
            return ""
        profile = self.load_profile(now=now)
        return self._format_proactive_p2_from_profile(
            profile, normalize_user_profile_locale(lang), chars=chars,
        )

    def render_all_slices(
        self,
        lang: str = "zh",
        *,
        character_name: str | None = None,
        characters_data: Mapping[str, Any] | None = None,
        master_card: Mapping[str, Any] | None = None,
        now: float | None = None,
        include_dialog: bool = True,
    ) -> dict[str, Any]:
        """Render requested user-profile slices from a single validated disk scan."""
        chars = self._sharing_roster(characters_data)
        if chars is None or not is_character_profile_shared(chars, character_name):
            return {
                "enabled": False,
                "dialog": "",
                "proactive_p1": "",
                "proactive_p2": "",
            }
        norm_lang = normalize_user_profile_locale(lang)
        profile = self._load_validated_profile_for_render(chars=chars, now=now)
        return {
            "enabled": True,
            "dialog": (
                self._format_dialog_from_profile(
                    profile, norm_lang, chars=chars, master_card=master_card,
                )
                if include_dialog
                else ""
            ),
            "proactive_p1": self._format_proactive_p1_from_profile(profile, norm_lang),
            "proactive_p2": self._format_proactive_p2_from_profile(
                profile, norm_lang, chars=chars,
            ),
        }

    async def arender_for_dialog(
        self,
        lang: str = "zh",
        *,
        character_name: str | None = None,
        characters_data: Mapping[str, Any] | None = None,
        master_card: Mapping[str, Any] | None = None,
        now: float | None = None,
    ) -> str:
        return await asyncio.to_thread(
            self.render_for_dialog,
            lang,
            character_name=character_name,
            characters_data=characters_data,
            master_card=master_card,
            now=now,
        )

    async def arender_all_slices(
        self,
        lang: str = "zh",
        *,
        character_name: str | None = None,
        characters_data: Mapping[str, Any] | None = None,
        master_card: Mapping[str, Any] | None = None,
        now: float | None = None,
        include_dialog: bool = True,
    ) -> dict[str, Any]:
        """Return ``{enabled, dialog, proactive_p1, proactive_p2}`` in a single scan."""
        return await asyncio.to_thread(
            self.render_all_slices,
            lang,
            character_name=character_name,
            characters_data=characters_data,
            master_card=master_card,
            now=now,
            include_dialog=include_dialog,
        )

    async def arender_proactive_slices(
        self,
        lang: str = "zh",
        *,
        character_name: str | None = None,
        characters_data: Mapping[str, Any] | None = None,
        now: float | None = None,
    ) -> dict[str, Any]:
        """Return ``{enabled, proactive_p1, proactive_p2}`` for proactive chat in one read."""
        result = await self.arender_all_slices(
            lang,
            character_name=character_name,
            characters_data=characters_data,
            now=now,
            include_dialog=False,
        )
        return {
            "enabled": result["enabled"],
            "proactive_p1": result["proactive_p1"],
            "proactive_p2": result["proactive_p2"],
        }
