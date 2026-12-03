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
- Privacy & isolation:
  * Only private-chat user-side evidence from opted-in characters enters
    synthesis (scoped group/member/person entries and ``ai_disclosure`` rows are
    strictly excluded).
  * Characters may opt out via ``share_user_profile = False`` (under
    ``_reserved`` or legacy top-level key); opted-out characters neither
    contribute evidence/activity nor receive shared profile injections.
  * Local 0-LLM activity rhythm statistics track only user-utterance timestamps
    and are never gated by screen/OS privacy mode.
  * Raw profile text and private evidence never go to ``logger`` (only counts,
    IDs, and short fingerprint prefixes).
"""

from __future__ import annotations

import asyncio
from datetime import datetime
import hashlib
import json
import math
import os
import re
import secrets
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
from utils.config_manager.reserved_schema import get_reserved
from utils.file_utils import atomic_write_json, robust_json_loads
from utils.logger_config import get_module_logger
from utils.prompt_fence import fence_safe
from utils.tokenize import (
    take_lines_within_token_budget,
    truncate_to_tokens,
)

logger = get_module_logger(__name__, "Memory")

_SCHEMA_VERSION = 1
_DAY_SECONDS = 86400.0
_HOUR_SECONDS = 3600.0

_PRIVATE_EVIDENCE_ENTITIES = frozenset({"master", "relationship"})
_VALID_SECTIONS = frozenset(
    {"identity", "interests", "communication_style", "active_concerns"}
)
_VALID_POLARITIES = frozenset({"positive", "negative", "neutral"})
_INCREMENTAL_OPS = frozenset({"add", "refine", "weaken", "expire"})
_WEEKLY_OPS = frozenset({"refine", "weaken", "expire"})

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

# Conservative denylist against clinical/diagnostic labeling in synthesized traits.
_CLINICAL_LABEL_RE = re.compile(
    r"(?:"
    r"抑郁症|憂鬱症|焦虑症|焦慮症|双相情感障碍|雙相情感障礙|精神分裂|边缘型人格|邊緣型人格|"
    r"回避型依恋|迴避型依戀|回避型人格|迴避型人格|自恋型人格|自戀型人格|强迫症|強迫症|"
    r"创伤后应激|創傷後壓力|注意缺陷|多动症|多動症|心理疾病|精神疾病|"
    r"\b(?:clinical\s+depression|major\s+depressive|anxiety\s+disorder|bipolar\s+disorder|"
    r"borderline\s+personality|narcissistic\s+personality|avoidant\s+attachment|"
    r"schizophrenia|ptsd|adhd|ocd|mental\s+illness|psychiatric\s+disorder)\b"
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


def _clean_item_text(raw: Any, max_tokens: int = USER_PROFILE_ITEM_TEXT_MAX_TOKENS) -> str:
    if not isinstance(raw, str):
        return ""
    cleaned = " ".join(raw.split())
    if not cleaned:
        return ""
    cleaned = fence_safe(cleaned)
    return truncate_to_tokens(cleaned, max_tokens).strip()


def _has_clinical_label(text: str) -> bool:
    return bool(text and _CLINICAL_LABEL_RE.search(text))


def _fill_template(template: str, values: Mapping[str, str]) -> str:
    """Substitute prompt placeholders in one pass so data never re-expands."""
    return _PLACEHOLDER_RE.sub(lambda m: values.get(m.group(1), m.group(0)), template)


def _default_rhythm() -> dict[str, Any]:
    return {
        "weekday_hours": [0] * 24,
        "weekend_hours": [0] * 24,
        "total_samples": 0,
        "last_recorded_at": None,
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
            "last_weekly_at": None,
            "last_evidence_fingerprint": "",
            "last_evidence_count": 0,
        },
    }


def _normalize_hour_buckets(raw: Any) -> list[int]:
    if not isinstance(raw, list) or len(raw) != 24:
        return [0] * 24
    return [max(0, _as_int(v, 0)) for v in raw]


def _normalize_evidence_ids(raw: Any) -> list[str]:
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
            if len(out) >= 6:
                break
    return out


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
                    "evidence_ids": _normalize_evidence_ids(entry.get("evidence_ids")),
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
                    "evidence_ids": _normalize_evidence_ids(entry.get("evidence_ids")),
                    "updated_at": updated_at,
                }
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
    for entry in raw.get("interests") or []:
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
            "evidence_ids": _normalize_evidence_ids(entry.get("evidence_ids")),
            "updated_at": _as_float(entry.get("updated_at"), now) or now,
        })
    interests_out.sort(
        key=lambda r: (float(r.get("heat") or 0.0), float(r.get("updated_at") or 0.0)),
        reverse=True,
    )
    base["interests"] = interests_out[:USER_PROFILE_MAX_INTERESTS]

    raw_rhythm = raw.get("activity_rhythm")
    if isinstance(raw_rhythm, dict):
        weekday = _normalize_hour_buckets(raw_rhythm.get("weekday_hours"))
        weekend = _normalize_hour_buckets(raw_rhythm.get("weekend_hours"))
        total = max(0, _as_int(raw_rhythm.get("total_samples"), sum(weekday) + sum(weekend)))
        base["activity_rhythm"] = {
            "weekday_hours": weekday,
            "weekend_hours": weekend,
            "total_samples": total,
            "last_recorded_at": _as_float(raw_rhythm.get("last_recorded_at")),
        }

    raw_meta = raw.get("meta")
    if isinstance(raw_meta, dict):
        base["meta"] = {
            "last_incremental_at": _as_float(raw_meta.get("last_incremental_at")),
            "last_weekly_at": _as_float(raw_meta.get("last_weekly_at")),
            "last_evidence_fingerprint": str(raw_meta.get("last_evidence_fingerprint") or "").strip(),
            "last_evidence_count": max(0, _as_int(raw_meta.get("last_evidence_count"), 0)),
        }
    return base


def is_character_profile_shared(
    characters_data: Mapping[str, Any] | None,
    character_name: str | None,
) -> bool:
    """Return False when a character explicitly opts out of the shared user profile.

    Defaults to True when unset or unreadable; never writes defaults back to
    ``characters.json``.
    """
    if not character_name or not isinstance(characters_data, Mapping):
        return True
    catgirls = characters_data.get("猫娘")
    if not isinstance(catgirls, Mapping):
        return True
    entry = catgirls.get(character_name)
    if not isinstance(entry, Mapping):
        return True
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


def _summarize_activity_rhythm(rhythm: Mapping[str, Any], lang: str) -> str:
    """Summarize 24h local timestamp histograms when enough user samples exist."""
    total = _as_int(rhythm.get("total_samples"), 0)
    if total < USER_PROFILE_RHYTHM_MIN_SAMPLES:
        return ""
    weekday = _normalize_hour_buckets(rhythm.get("weekday_hours"))
    weekend = _normalize_hour_buckets(rhythm.get("weekend_hours"))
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


def _parse_ops_json(resp: Any) -> list[dict[str, Any]] | None:
    """Parse a model response into a list of operation dicts, or None on failure."""
    raw = getattr(resp, "content", resp)
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text).strip()
    try:
        parsed = robust_json_loads(text)
    except Exception:
        return None
    if not isinstance(parsed, list):
        return None
    return [item for item in parsed if isinstance(item, dict)]


class UserProfileStore:
    """File-backed shared cross-character user profile with dialectic updates."""

    def __init__(self, config_manager=None) -> None:
        self._config_manager = config_manager or get_config_manager()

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

    def _load_characters_readonly(self) -> dict[str, Any]:
        try:
            data = self._config_manager.load_characters()
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    # ── 0-LLM local user activity rhythm ─────────────────────────────

    def record_user_activity(
        self,
        character_name: str,
        *,
        at: datetime | float | None = None,
        characters_data: Mapping[str, Any] | None = None,
    ) -> bool:
        """Record one private-chat user utterance timestamp (0-LLM, privacy-independent)."""
        if not character_name:
            return False
        chars = characters_data if characters_data is not None else self._load_characters_readonly()
        if not is_character_profile_shared(chars, character_name):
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

        bucket_key = "weekend_hours" if dt.weekday() >= 5 else "weekday_hours"
        hour = int(dt.hour) % 24
        with _file_lock_for(self.profile_path):
            profile = self._read_unlocked(now=ts)
            rhythm = profile["activity_rhythm"]
            rhythm[bucket_key][hour] = _as_int(rhythm[bucket_key][hour], 0) + 1
            rhythm["total_samples"] = _as_int(rhythm.get("total_samples"), 0) + 1
            rhythm["last_recorded_at"] = ts
            return self._write_unlocked(profile)

    async def arecord_user_activity(
        self,
        character_name: str,
        *,
        at: datetime | float | None = None,
        characters_data: Mapping[str, Any] | None = None,
    ) -> bool:
        return await asyncio.to_thread(
            self.record_user_activity,
            character_name,
            at=at,
            characters_data=characters_data,
        )

    # ── Private-chat user-side evidence collection (read-only) ───────

    def collect_private_user_evidence(
        self,
        *,
        characters_data: Mapping[str, Any] | None = None,
    ) -> tuple[list[dict[str, str]], str]:
        """Collect private-chat user-side evidence across opted-in characters.

        Strictly excludes scoped (group/member/person) entries, permanently
        suppressed entries, protected character-card entries, and AI-only
        ``ai_disclosure`` facts. Never creates character directories.
        Returns ``(evidence_items, sha256_fingerprint)``.
        """
        chars = characters_data if characters_data is not None else self._load_characters_readonly()
        catgirls = chars.get("猫娘") if isinstance(chars, Mapping) else None
        if not isinstance(catgirls, Mapping):
            return [], ""

        from memory.long_term_sync import (
            LongTermMemoryRecoveryRequired,
            consistent_view_read,
            require_consistent_views,
        )

        memory_dir = str(self._config_manager.memory_dir)
        raw_records: list[tuple[str, str, str]] = []  # (origin_kind, key, text)
        seen_texts: set[str] = set()

        for char_name in sorted(catgirls.keys()):
            if not is_character_profile_shared(chars, char_name):
                continue
            if not character_dir_is_within_memory_root(memory_dir, char_name):
                continue
            char_dir = os.path.join(memory_dir, char_name)
            if not os.path.isdir(char_dir):
                continue
            # Honor the snapshot recovery fence: skip characters whose views
            # are awaiting recovery so partial snapshots never enter synthesis.
            try:
                require_consistent_views(char_dir)
            except LongTermMemoryRecoveryRequired:
                continue

            # 1. Private persona entries (master & relationship only).
            persona_path = os.path.join(char_dir, "persona.json")
            if os.path.exists(persona_path):
                try:
                    with consistent_view_read(persona_path):
                        with open(persona_path, encoding="utf-8") as f:
                            persona = json.load(f)
                except (LongTermMemoryRecoveryRequired, json.JSONDecodeError, OSError):
                    persona = None
                if isinstance(persona, dict):
                    for entity in ("master", "relationship"):
                        section = persona.get(entity)
                        facts = section.get("facts", []) if isinstance(section, dict) else []
                        if not isinstance(facts, list):
                            continue
                        for entry in facts:
                            if isinstance(entry, dict):
                                if not is_legacy_private_entry(entry):
                                    continue
                                if entry.get("protected") or is_permanently_suppressed(entry):
                                    continue
                                text = _clean_item_text(entry.get("text"), max_tokens=60)
                            elif isinstance(entry, str):
                                text = _clean_item_text(entry, max_tokens=60)
                            else:
                                continue
                            norm_key = text.casefold()
                            if not text or norm_key in seen_texts:
                                continue
                            seen_texts.add(norm_key)
                            raw_records.append((f"persona:{entity}", norm_key, text))

            # 2. Private user-side facts (excluding ai_disclosure & archived).
            facts_path = os.path.join(char_dir, "facts.json")
            if os.path.exists(facts_path):
                try:
                    with consistent_view_read(facts_path):
                        with open(facts_path, encoding="utf-8") as f:
                            facts_data = json.load(f)
                except (LongTermMemoryRecoveryRequired, json.JSONDecodeError, OSError):
                    facts_data = None
                if isinstance(facts_data, list):
                    for fact in facts_data:
                        if not isinstance(fact, dict):
                            continue
                        if not is_legacy_private_entry(fact):
                            continue
                        if fact.get("archived") or is_permanently_suppressed(fact):
                            continue
                        if str(fact.get("source") or "").strip().lower() == "ai_disclosure":
                            continue
                        entity = str(fact.get("entity") or "master").strip()
                        if entity not in _PRIVATE_EVIDENCE_ENTITIES:
                            continue
                        text = _clean_item_text(fact.get("text"), max_tokens=60)
                        norm_key = text.casefold()
                        if not text or norm_key in seen_texts:
                            continue
                        seen_texts.add(norm_key)
                        raw_records.append((f"fact:{entity}", norm_key, text))

        if not raw_records:
            return [], ""

        raw_records.sort(key=lambda item: (item[0], item[1]))
        evidence: list[dict[str, str]] = []
        hasher = hashlib.sha256()
        for idx, (origin, norm_key, text) in enumerate(raw_records, 1):
            ev_id = f"ev_{idx}"
            evidence.append({"id": ev_id, "origin": origin, "text": text})
            hasher.update(f"{origin}|{norm_key}\n".encode("utf-8"))
        return evidence, hasher.hexdigest()

    # ── Dialectic op application ─────────────────────────────────────

    @staticmethod
    def _apply_ops_to_profile(
        profile: dict[str, Any],
        ops: list[dict[str, Any]],
        *,
        allowed_ops: frozenset[str],
        valid_evidence_ids: set[str] | None,
        now: float,
    ) -> dict[str, int]:
        """Apply validated dialectic operations to ``profile`` in place."""
        counts = {"added": 0, "refined": 0, "weakened": 0, "expired": 0, "rejected": 0}
        for raw in ops:
            section = str(raw.get("section") or "").strip()
            op = str(raw.get("op") or "").strip().lower()
            if section not in _VALID_SECTIONS or op not in allowed_ops:
                counts["rejected"] += 1
                continue

            ev_ids = _normalize_evidence_ids(raw.get("evidence_ids"))
            if valid_evidence_ids is not None:
                ev_ids = [eid for eid in ev_ids if eid in valid_evidence_ids]
                if not ev_ids:
                    counts["rejected"] += 1
                    continue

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

                if op == "expire":
                    items.pop(target_idx)
                    counts["expired"] += 1
                    continue

                if op == "weaken":
                    score_key = "heat" if section == "interests" else "confidence"
                    if section == "active_concerns":
                        # Shorten remaining TTL by half when weakened.
                        remaining = max(0.0, float(target.get("expires_at", now)) - now)
                        if remaining <= _DAY_SECONDS:
                            items.pop(target_idx)
                            counts["expired"] += 1
                        else:
                            target["expires_at"] = now + remaining * 0.5
                            target["updated_at"] = now
                            if ev_ids:
                                target["evidence_ids"] = _normalize_evidence_ids(
                                    list(target.get("evidence_ids") or []) + ev_ids
                                )
                            counts["weakened"] += 1
                    else:
                        new_val = round(float(target.get(score_key, 0.7)) - 0.25, 3)
                        if new_val < 0.25:
                            items.pop(target_idx)
                            counts["expired"] += 1
                        else:
                            target[score_key] = new_val
                            target["updated_at"] = now
                            if ev_ids:
                                target["evidence_ids"] = _normalize_evidence_ids(
                                    list(target.get("evidence_ids") or []) + ev_ids
                                )
                            counts["weakened"] += 1
                    continue

                # op == "refine"
                if section == "interests":
                    topic = _clean_item_text(raw.get("topic") or target.get("topic"))
                    why = _clean_item_text(raw.get("why") if "why" in raw else target.get("why"))
                    if not topic or _has_clinical_label(topic) or _has_clinical_label(why):
                        counts["rejected"] += 1
                        continue
                    polarity_raw = str(raw.get("polarity") or target.get("polarity") or "positive").strip().lower()
                    polarity = polarity_raw if polarity_raw in _VALID_POLARITIES else target.get("polarity", "positive")
                    heat = _clamp(_as_float(raw.get("heat"), target.get("heat", 0.6)) or 0.6, 0.25, 1.0)
                    target["topic"] = topic
                    target["why"] = why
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
                if ev_ids:
                    target["evidence_ids"] = _normalize_evidence_ids(
                        list(target.get("evidence_ids") or []) + ev_ids
                    )
                counts["refined"] += 1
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
                    existing["polarity"] = polarity
                    existing["heat"] = round(max(float(existing.get("heat", 0.0)), heat), 3)
                    if why:
                        existing["why"] = why
                    existing["evidence_ids"] = _normalize_evidence_ids(
                        list(existing.get("evidence_ids") or []) + ev_ids
                    )
                    existing["updated_at"] = now
                    counts["refined"] += 1
                else:
                    items.append({
                        "id": f"{prefix}_{secrets.token_hex(4)}",
                        "topic": topic,
                        "polarity": polarity,
                        "heat": round(heat, 3),
                        "why": why,
                        "evidence_ids": ev_ids,
                        "updated_at": now,
                    })
                    counts["added"] += 1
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
                    existing["updated_at"] = now
                    existing["evidence_ids"] = _normalize_evidence_ids(
                        list(existing.get("evidence_ids") or []) + ev_ids
                    )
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
                elif section == "active_concerns":
                    ttl_days = int(
                        _clamp(
                            _as_int(raw.get("ttl_days"), USER_PROFILE_CONCERN_DEFAULT_TTL_DAYS),
                            USER_PROFILE_CONCERN_MIN_TTL_DAYS,
                            USER_PROFILE_CONCERN_MAX_TTL_DAYS,
                        )
                    )
                    items.append({
                        "id": f"{prefix}_{secrets.token_hex(4)}",
                        "text": text,
                        "ttl_days": ttl_days,
                        "created_at": now,
                        "expires_at": now + ttl_days * _DAY_SECONDS,
                        "evidence_ids": ev_ids,
                        "updated_at": now,
                    })
                    counts["added"] += 1
                else:
                    confidence = _clamp(_as_float(raw.get("confidence"), 0.7) or 0.7, 0.25, 1.0)
                    items.append({
                        "id": f"{prefix}_{secrets.token_hex(4)}",
                        "text": text,
                        "confidence": round(confidence, 3),
                        "evidence_ids": ev_ids,
                        "updated_at": now,
                    })
                    counts["added"] += 1

        # Enforce per-section caps cleanly.
        for section, limit in _SECTION_LIMITS.items():
            if section == "interests":
                profile[section].sort(
                    key=lambda r: (float(r.get("heat") or 0.0), float(r.get("updated_at") or 0.0)),
                    reverse=True,
                )
            else:
                profile[section].sort(
                    key=lambda r: float(r.get("updated_at") or 0.0), reverse=True,
                )
            profile[section] = profile[section][:limit]
        return counts

    # ── Prompt builders for synthesis ────────────────────────────────

    @staticmethod
    def _serialize_profile_for_prompt(profile: Mapping[str, Any]) -> str:
        lines: list[str] = []
        for entry in profile.get("identity") or []:
            lines.append(f"[identity|{entry['id']}] {entry['text']} (conf={entry.get('confidence', 0.7)})")
        for entry in profile.get("interests") or []:
            why = f" - {entry['why']}" if entry.get("why") else ""
            lines.append(
                f"[interests|{entry['id']}] {entry['topic']} "
                f"({entry.get('polarity', 'positive')}, heat={entry.get('heat', 0.6)}){why}"
            )
        for entry in profile.get("communication_style") or []:
            lines.append(
                f"[communication_style|{entry['id']}] {entry['text']} "
                f"(conf={entry.get('confidence', 0.7)})"
            )
        for entry in profile.get("active_concerns") or []:
            lines.append(
                f"[active_concerns|{entry['id']}] {entry['text']} "
                f"(ttl_days={entry.get('ttl_days', USER_PROFILE_CONCERN_DEFAULT_TTL_DAYS)})"
            )
        if not lines:
            return "(empty)"
        kept, _ = take_lines_within_token_budget(
            lines, USER_PROFILE_SYNTHESIS_CURRENT_MAX_TOKENS,
        )
        return "\n".join(kept) if kept else "(empty)"

    @staticmethod
    def _serialize_evidence_for_prompt(evidence: list[dict[str, str]]) -> tuple[str, set[str]]:
        lines = [f"[{item['id']}] ({item['origin']}) {item['text']}" for item in evidence]
        kept, _ = take_lines_within_token_budget(
            lines, USER_PROFILE_SYNTHESIS_EVIDENCE_MAX_TOKENS,
        )
        valid_ids = {evidence[i]["id"] for i in range(len(kept))}
        return "\n".join(kept), valid_ids

    @staticmethod
    def _detect_prompt_lang(evidence: list[dict[str, str]]) -> str:
        from utils.language_utils import (
            detect_prompt_language_with_ascii_fallback,
            get_global_language_full,
        )

        sample = "\n".join(item["text"] for item in evidence[:20])
        return normalize_user_profile_locale(
            detect_prompt_language_with_ascii_fallback(
                sample, ui_language=get_global_language_full(),
            )
        )

    # ── Background dialectic maintenance (incremental + weekly) ──────

    async def amaintain_incremental(
        self,
        *,
        now: float | None = None,
        characters_data: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Run one watermark-gated incremental dialectic update (0 LLM when idle/unchanged)."""
        ts = float(now if now is not None else _now())
        async with _synthesis_alock_for(self.profile_path):
            profile = await self.aload_profile(now=ts)
            last_at = _as_float(profile["meta"].get("last_incremental_at"))
            if (
                last_at is not None
                and ts - last_at < USER_PROFILE_INCREMENTAL_INTERVAL_HOURS * _HOUR_SECONDS
            ):
                return {"skipped": "cooldown"}

            evidence, fingerprint = await asyncio.to_thread(
                self.collect_private_user_evidence, characters_data=characters_data,
            )
            if len(evidence) < USER_PROFILE_COLD_START_MIN_EVIDENCE:
                return {"skipped": "cold_start", "evidence_count": len(evidence)}
            if fingerprint == profile["meta"].get("last_evidence_fingerprint"):
                return {"skipped": "unchanged", "evidence_count": len(evidence)}

            lang = await asyncio.to_thread(self._detect_prompt_lang, evidence)
            current_block = await asyncio.to_thread(
                self._serialize_profile_for_prompt, profile,
            )
            evidence_block, shown_ids = await asyncio.to_thread(
                self._serialize_evidence_for_prompt, evidence,
            )
            if not shown_ids:
                return {"skipped": "empty_evidence"}
            prompt = _fill_template(
                get_user_profile_incremental_prompt(lang),
                {
                    "CURRENT_PROFILE": fence_safe(current_block),
                    "NEW_EVIDENCE": fence_safe(evidence_block),
                    "TODAY": datetime.fromtimestamp(ts).strftime("%Y-%m-%d"),
                },
            )

            ops = await self._acall_incremental_model(prompt)
            if ops is None:
                return {"failed": True}

            def _commit() -> dict[str, Any]:
                with _file_lock_for(self.profile_path):
                    fresh = self._read_unlocked(now=ts)
                    counts = self._apply_ops_to_profile(
                        fresh,
                        ops,
                        allowed_ops=_INCREMENTAL_OPS,
                        valid_evidence_ids=shown_ids,
                        now=ts,
                    )
                    fresh["meta"]["last_incremental_at"] = ts
                    fresh["meta"]["last_evidence_fingerprint"] = fingerprint
                    fresh["meta"]["last_evidence_count"] = len(evidence)
                    saved = self._write_unlocked(fresh)
                    return {"saved": saved, "evidence_count": len(evidence), **counts}

            outcome = await asyncio.to_thread(_commit)
            logger.info(
                "[UserProfile] incremental done fp=%s ev=%d added=%d refined=%d weakened=%d expired=%d rejected=%d saved=%s",
                fingerprint[:8],
                len(evidence),
                outcome.get("added", 0),
                outcome.get("refined", 0),
                outcome.get("weakened", 0),
                outcome.get("expired", 0),
                outcome.get("rejected", 0),
                outcome.get("saved", False),
            )
            return outcome

    async def amaintain_weekly(
        self,
        *,
        now: float | None = None,
        characters_data: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Run one weekly deep dialectic calibration with thinking enabled."""
        ts = float(now if now is not None else _now())
        async with _synthesis_alock_for(self.profile_path):
            profile = await self.aload_profile(now=ts)
            last_weekly = _as_float(profile["meta"].get("last_weekly_at"))
            if (
                last_weekly is not None
                and ts - last_weekly < USER_PROFILE_WEEKLY_INTERVAL_DAYS * _DAY_SECONDS
            ):
                return {"skipped": "cooldown"}

            has_items = any(
                profile.get(sec) for sec in _VALID_SECTIONS
            )
            if not has_items:
                return {"skipped": "empty_profile"}

            evidence, fingerprint = await asyncio.to_thread(
                self.collect_private_user_evidence, characters_data=characters_data,
            )
            lang = await asyncio.to_thread(self._detect_prompt_lang, evidence)
            current_block = await asyncio.to_thread(
                self._serialize_profile_for_prompt, profile,
            )
            evidence_block, _ = await asyncio.to_thread(
                self._serialize_evidence_for_prompt, evidence,
            )
            prompt = _fill_template(
                get_user_profile_weekly_calibration_prompt(lang),
                {
                    "CURRENT_PROFILE": fence_safe(current_block),
                    "NEW_EVIDENCE": fence_safe(evidence_block or "(none)"),
                    "TODAY": datetime.fromtimestamp(ts).strftime("%Y-%m-%d"),
                },
            )

            ops = await self._acall_weekly_model(prompt)
            if ops is None:
                return {"failed": True}

            def _commit() -> dict[str, Any]:
                with _file_lock_for(self.profile_path):
                    fresh = self._read_unlocked(now=ts)
                    counts = self._apply_ops_to_profile(
                        fresh,
                        ops,
                        allowed_ops=_WEEKLY_OPS,
                        valid_evidence_ids=None,
                        now=ts,
                    )
                    fresh["meta"]["last_weekly_at"] = ts
                    if fingerprint:
                        fresh["meta"]["last_evidence_fingerprint"] = fingerprint
                        fresh["meta"]["last_evidence_count"] = len(evidence)
                    saved = self._write_unlocked(fresh)
                    return {"saved": saved, **counts}

            outcome = await asyncio.to_thread(_commit)
            logger.info(
                "[UserProfile] weekly calibration done refined=%d weakened=%d expired=%d rejected=%d saved=%s",
                outcome.get("refined", 0),
                outcome.get("weakened", 0),
                outcome.get("expired", 0),
                outcome.get("rejected", 0),
                outcome.get("saved", False),
            )
            return outcome

    async def _acall_incremental_model(self, prompt: str) -> list[dict[str, Any]] | None:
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
            )
            try:
                resp = await llm.ainvoke(prompt)  # noqa: LLM_INPUT_BUDGET  # current profile capped at USER_PROFILE_SYNTHESIS_CURRENT_MAX_TOKENS and evidence at USER_PROFILE_SYNTHESIS_EVIDENCE_MAX_TOKENS.
            finally:
                await llm.aclose()
            return _parse_ops_json(resp)
        except Exception as exc:
            logger.warning(
                "[UserProfile] incremental model call failed: %s", type(exc).__name__,
            )
            return None

    async def _acall_weekly_model(self, prompt: str) -> list[dict[str, Any]] | None:
        from memory.thinking_llm import ainvoke_thinking
        from utils.token_tracker import set_call_type

        try:
            set_call_type("memory_user_profile_weekly")
            api_config = await self._config_manager.aget_model_api_config("memory")
            resp, _ = await ainvoke_thinking(  # noqa: LLM_INPUT_BUDGET  # current profile and evidence are token-capped before prompt assembly.
                api_config,
                prompt,
                timeout=MEMORY_LLM_HARD_TIMEOUT_SECONDS,
                call_label="shared user_profile_weekly",
            )
            return _parse_ops_json(resp)
        except Exception as exc:
            logger.warning(
                "[UserProfile] weekly calibration model call failed: %s", type(exc).__name__,
            )
            return None

    # ── Consumer-specific token-budgeted renderers ───────────────────

    def _render_bounded_section(
        self,
        slice_kind: str,
        lines: list[str],
        *,
        lang: str,
        max_tokens: int,
    ) -> str:
        if not lines:
            return ""
        header = f"### {get_user_profile_section_header(slice_kind, lang)}"
        all_lines = [header, *lines]
        kept, _ = take_lines_within_token_budget(all_lines, max_tokens)
        if len(kept) <= 1:
            return ""
        return "\n".join(kept)

    def render_for_dialog(
        self,
        lang: str = "zh",
        *,
        character_name: str | None = None,
        characters_data: Mapping[str, Any] | None = None,
        master_card: Mapping[str, Any] | None = None,
        now: float | None = None,
    ) -> str:
        """Render the main-dialog ``/new_dialog`` slice (<= 250 tokens)."""
        chars = characters_data if characters_data is not None else self._load_characters_readonly()
        if character_name and not is_character_profile_shared(chars, character_name):
            return ""
        profile = self.load_profile(now=now)
        norm_lang = normalize_user_profile_locale(lang)
        lines: list[str] = []

        # Identity: read-only static master card baseline + synthesized identity traits.
        card = master_card if master_card is not None else (chars.get("主人") if isinstance(chars, Mapping) else None)
        id_parts = _extract_master_card_baseline(card) + [
            item["text"] for item in profile["identity"]
        ]
        # Avoid injecting a pure static card block when no dialectic/profile entries
        # exist yet so /new_dialog stays unchanged on cold start.
        has_synthesized = bool(
            profile["identity"]
            or profile["communication_style"]
            or profile["active_concerns"]
        )
        if not has_synthesized:
            return ""

        if id_parts:
            dedup_id: list[str] = []
            seen: set[str] = set()
            for part in id_parts:
                key = part.casefold()
                if key not in seen:
                    seen.add(key)
                    dedup_id.append(part)
            lines.append(
                f"- {get_user_profile_group_label('identity', norm_lang)}: {'; '.join(dedup_id)}"
            )
        if profile["communication_style"]:
            style_text = "; ".join(item["text"] for item in profile["communication_style"])
            lines.append(
                f"- {get_user_profile_group_label('style', norm_lang)}: {style_text}"
            )
        if profile["active_concerns"]:
            concern_text = "; ".join(item["text"] for item in profile["active_concerns"])
            lines.append(
                f"- {get_user_profile_group_label('concerns', norm_lang)}: {concern_text}"
            )

        return self._render_bounded_section(
            "dialog",
            lines,
            lang=norm_lang,
            max_tokens=USER_PROFILE_DIALOG_RENDER_MAX_TOKENS,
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
        chars = characters_data if characters_data is not None else self._load_characters_readonly()
        if character_name and not is_character_profile_shared(chars, character_name):
            return ""
        profile = self.load_profile(now=now)
        interests = profile["interests"]
        if not interests:
            return ""
        norm_lang = normalize_user_profile_locale(lang)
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
        lines: list[str] = []
        if likes:
            lines.append(
                f"- {get_user_profile_group_label('likes', norm_lang)}: {'; '.join(likes)}"
            )
        if dislikes:
            lines.append(
                f"- {get_user_profile_group_label('dislikes', norm_lang)}: {'; '.join(dislikes)}"
            )
        if neutral:
            lines.append(
                f"- {get_user_profile_group_label('neutral', norm_lang)}: {'; '.join(neutral)}"
            )
        return self._render_bounded_section(
            "proactive_p1",
            lines,
            lang=norm_lang,
            max_tokens=USER_PROFILE_PROACTIVE_P1_RENDER_MAX_TOKENS,
        )

    def render_for_proactive_phase2(
        self,
        lang: str = "zh",
        *,
        character_name: str | None = None,
        characters_data: Mapping[str, Any] | None = None,
        now: float | None = None,
    ) -> str:
        """Render the proactive Phase 2 / Messenger Cat slice (<= 200 tokens)."""
        chars = characters_data if characters_data is not None else self._load_characters_readonly()
        if character_name and not is_character_profile_shared(chars, character_name):
            return ""
        profile = self.load_profile(now=now)
        norm_lang = normalize_user_profile_locale(lang)
        lines: list[str] = []
        if profile["communication_style"]:
            style_text = "; ".join(item["text"] for item in profile["communication_style"])
            lines.append(
                f"- {get_user_profile_group_label('style', norm_lang)}: {style_text}"
            )
        if profile["active_concerns"]:
            concern_text = "; ".join(item["text"] for item in profile["active_concerns"])
            lines.append(
                f"- {get_user_profile_group_label('concerns', norm_lang)}: {concern_text}"
            )
        rhythm_summary = _summarize_activity_rhythm(profile["activity_rhythm"], norm_lang)
        if rhythm_summary:
            lines.append(
                f"- {get_user_profile_group_label('rhythm', norm_lang)}: {rhythm_summary}"
            )
        return self._render_bounded_section(
            "proactive_p2",
            lines,
            lang=norm_lang,
            max_tokens=USER_PROFILE_PROACTIVE_P2_RENDER_MAX_TOKENS,
        )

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

    async def arender_proactive_slices(
        self,
        lang: str = "zh",
        *,
        character_name: str | None = None,
        characters_data: Mapping[str, Any] | None = None,
        now: float | None = None,
    ) -> dict[str, Any]:
        """Return ``{enabled, proactive_p1, proactive_p2}`` for proactive chat in one read."""
        def _build() -> dict[str, Any]:
            chars = characters_data if characters_data is not None else self._load_characters_readonly()
            enabled = is_character_profile_shared(chars, character_name)
            if not enabled:
                return {"enabled": False, "proactive_p1": "", "proactive_p2": ""}
            return {
                "enabled": True,
                "proactive_p1": self.render_for_proactive_phase1(
                    lang, character_name=character_name, characters_data=chars, now=now,
                ),
                "proactive_p2": self.render_for_proactive_phase2(
                    lang, character_name=character_name, characters_data=chars, now=now,
                ),
            }

        return await asyncio.to_thread(_build)
