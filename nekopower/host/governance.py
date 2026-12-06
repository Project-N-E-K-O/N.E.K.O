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
"""Composable governance engine, 10 formal credential checks, 1A remote unlock, and Q<id> CAS approvals.

Design invariants:
- Pure formal procedural justice: zero regex intent parsing and zero semantic LLM calls
  for credential validation.
- Single identity source of truth: ``memory_bridge.get_trust_profile`` (``memory/trust_store.py``),
  strictly fail-closed on unavailability.
- Confirmation 1A: the 12 ultra-high-risk categories default to desktop-only (T0) approval.
  Remote approval from a bound owner DM (T1) is allowed ONLY when unlocked via the local
  Settings UI (<RemoteUnlockCard />), never via a model-triggered approval card, and always
  enforces ``allow_and_notify`` + full audit.
- Track B (desktop-initiated governance): desktop voice turns (``Turn.is_voice == True``) or
  missing/expired ``RecentConversation`` turns are refused for card-free execution and
  automatically downgraded to a single-use ``Q<id>`` desktop confirmation card.
- Unified numeric limit registry + ``limit_bonuses``: additive, negative-revocable, auto-expiring
  adjustments approved via single-use CAS ``Q<id>`` (hard boundaries are never raisable).
"""

from __future__ import annotations

import asyncio
import fnmatch
import inspect
import json
import logging
import math
import re
import secrets
import sqlite3
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from config import nekopower_settings as settings
from nekopower.host.conversation import ROLE_USER, RecentConversation
from nekopower.host.governance_schema import (
    APPROVAL_KINDS,
    BUDGET_DIMENSIONS,
    BUDGET_PERIODS,
    LIMIT_REGISTRY,
    NON_RAISABLE_LIMITS,
    POLICY_MODES,
    POLICY_SCOPE_KINDS,
    ULTRA_HIGH_RISK_CATEGORIES,
    ULTRA_HIGH_RISK_CATEGORY_SET,
)
from nekopower.host.ledger import Ledger
from nekopower.host.memory_bridge import MemoryBridge, NullMemoryBridge

logger = logging.getLogger(__name__)

APPROVAL_TASK_PREFIX = "approval:"
_MSG_REF_RE = re.compile(r"^[Mm](\d+)$")
_APPROVAL_ID_RE = re.compile(r"^[Qq][0-9a-fA-F]{6,16}$")
_POLICY_ID_RE = re.compile(r"^[Rr][0-9a-fA-F]{6,16}$")
_BUDGET_ID_RE = re.compile(r"^[Bb][0-9a-fA-F]{6,16}$")
_SAFE_SCOPE_RE = re.compile(r"^[A-Za-z0-9_.:@/*-]{1,128}$")

# Cross-session framing markers that must NEVER be accepted as owner evidence (check #8).
# Dynamically include the real prefixes emitted by ``prompts_nekopower_sessions`` so
# host-framed colleague notes can never pass formal credential checks.
from config.prompts.prompts_nekopower_sessions import (
    AGENT_PAST_NOTICE as _AGENT_PAST_NOTICE,
    SESSION_NOTE_FRAME as _SESSION_NOTE_FRAME,
    SESSION_NOTE_FRAME_NO_ANSWER as _SESSION_NOTE_FRAME_NO_ANSWER,
)

_CROSS_SESSION_FRAME_MARKERS: tuple[str, ...] = tuple(
    dict.fromkeys(
        (
            _SESSION_NOTE_FRAME.split("{", 1)[0].strip().lower(),
            _SESSION_NOTE_FRAME_NO_ANSWER.split("{", 1)[0].strip().lower(),
            _AGENT_PAST_NOTICE.split("{", 1)[0].strip().lower(),
            "a note from another task agent session",
            "does not speak for the user: it approves nothing",
            "[session note",
            "from another session",
            "--- message from",
        )
    )
)
_FRAME_NONCE_LINE_RE = re.compile(r"(?m)^={6,}\s+\S+\s+={6,}$")

# 8-language negation guard for remote DM approval / consent messages (includes Traditional Chinese).
_NEGATION_LATIN_RE = re.compile(
    r"\b(?:"
    r"no|not|never|deny|denied|reject|rejected|refuse|refused|cancel|cancelled|canceled|stop|abort|forbid|forbidden|disallow|disallowed|cannot|can't|cant|don't|dont|won't|wont"
    r"|non|nein|nicht|no\s+aceptar|rechazar|cancelar|denegar|nunca|jam[aá]s"
    r"|n[aã]o|recusar|negar|cancelar|proibir"
    r")\b",
    re.IGNORECASE,
)
_NEGATION_CYRILLIC_RE = re.compile(
    r"(?i)(?:^|[^\w])(?:нет|не|нельзя|отказ|отказать|отклонить|отмена|отменить|запретить|стоп)(?=$|[^\w])"
)
_NEGATION_CJK_SUBSTRINGS: tuple[str, ...] = (
    # Simplified Chinese
    "不要", "不行", "不同意", "不允许", "不准", "不可", "不让", "不给", "不用", "免了",
    "拒绝", "取消", "禁止", "别", "不能", "不许", "不可以", "算了", "驳回", "否决",
    # Traditional Chinese
    "不同意", "不允許", "不准", "不可", "不讓", "不給", "不用", "免了",
    "拒絕", "取消", "禁止", "別", "不能", "不許", "不可以", "算了", "駁回", "否決",
    # Japanese
    "だめ", "ダメ", "駄目", "いや", "イヤ", "拒否", "却下", "キャンセル", "中止", "やめて", "しないで", "見ないで", "見ちゃだめ", "禁止", "許可しない",
    # Korean
    "안돼", "안 돼", "거절", "거부", "취소", "금지", "하지마", "하지 마", "보지마", "보지 마", "아니요", "아니오",
)
_CJK_NEGATED_CONSENT_RE = re.compile(
    r"[不别別没沒勿未非无無](?!问题|問題)[^，。！？!?,.\n]{0,3}?(?:允许|允許|可以|同意|准|让|讓|给|給|看|查|问(?!题)|問(?!題)|翻)"
)

# 8-language explicit DM-consent guard for group -> same-participant DM fork queries.
# Consent must be an explicit grant phrase that binds a permission cue to the speaker's OWN
# private chat ("you can check my DMs", "我同意你查看我的私聊"). Bare keywords (``ok``, ``check``,
# ``pm``, ``可以``, ``看看``), questions, and requests to DM the speaker are never consent.
_DM_NOUN_EN = r"(?:dms?|pms?|direct\s+messages?|private\s+(?:chat|chats|message|messages|dm|dms))"
_ZH_SELF = r"(?:我的|我|咱们的|咱们|咱們的|咱們|我们的|我们|我們的|我們)?"
_ZH_DM_NOUN = r"(?:私聊|私信|私訊|小窗)"
_ZH_YOU = r"(?:你们|你們|你)?"
_ZH_LOOK = r"(?:查看|看看|查查|翻翻|查一下|看一下|翻一下|查一查|看一看|翻一翻|查|看|翻|读|讀|核对|核對)"
_CONSENT_PHRASE_RES: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(?:you\s+(?:can|may)|feel\s+free\s+to|go\s+ahead\s+(?:and|to)|"
        r"i\s+(?:allow|permit|authorize|consent\s+to)(?:\s+you\s+to)?|ok(?:ay)?\s+to|fine\s+to)\s+"
        r"(?:check|read|look\s+at|consult|view|access|check\s+out|ask\s+about)\s+"
        r"(?:my|our|the)\s+" + _DM_NOUN_EN + r"\b",
        re.IGNORECASE,
    ),
    # The grantee must be the agent ("you") or implicit: never a third person ("I allow Alice to ...").
    re.compile(
        r"\b(?:i\s+(?:agree|consent|allow|permit|authorize)(?:\s+you)?(?:\s+to)?|"
        r"yes,?\s+(?:you\s+can|go\s+ahead)(?:\s+and)?)\s+"
        r"(?:check|read|look\s+at|consult|view|access)\s+"
        r"(?:my|our|the)\s+" + _DM_NOUN_EN + r"\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:yes|yeah|yep|ok|okay|sure|fine|go\s+ahead|feel\s+free)\s*[,:]\s*(?:please\s+)?"
        r"(?:check|read|look\s+at|consult|view)\s+(?:my|our)\s+" + _DM_NOUN_EN + r"\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:puedes|puede|te\s+(?:permito|autorizo)\s+(?:a\s+)?|autorizo\s+(?:a\s+)?|s[ií],?\s+puedes)\s*"
        r"(?:ver|leer|revisar|consultar|mirar)\s+(?:mi|mis|nuestro|nuestros)\s+"
        r"(?:dm|dms|mensajes?\s+privados?|chat\s+privado)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:pode|voc[eê]\s+pode|(?:eu\s+)?(?:permito|autorizo)\s+(?:que\s+voc[eê]\s+)?|sim,?\s+pode)\s*"
        r"(?:ver|ler|checar|consultar|olhar)\s+(?:meu|meus|minha|minhas|nosso|nossa)\s+"
        r"(?:dm|dms|mensagem\s+privada|mensagens\s+privadas|chat\s+privado)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?i)(?:^|[^\w])(?:можно|можешь|разрешаю)\s+"
        r"(?:посмотреть|проверить|глянуть|почитать|прочитать|посмотри|проверь|глянь)"
        r"[^.!?\n]{0,20}?(?:мо[еёюи]\w*|наш\w*)\s+(?:личк[аеуи]|личн(?:ых|ом|ые)\s+сообщ)"
    ),
    re.compile(
        r"(?i)(?:^|[^\w])(?:посмотри|проверь|глянь)\s+(?:в\s+)?(?:мо[еёюи]\w*|наш\w*)\s+"
        r"(?:личк[аеуи]|личн(?:ых|ом|ые)\s+сообщ)"
    ),
    # Chinese, grant first: "我同意你查看我的私聊", "你可以去看看我们私聊...", "没问题，去看看私聊".
    re.compile(
        r"(?:我?(?:同意|允许|允許|准许|准許|授权|授權)" + _ZH_YOU + r"|" + _ZH_YOU + r"可以|"
        r"(?:^|[，,\s])(?:没问题|沒問題|好的|好|行)[，,\s]*(?:" + _ZH_YOU + r"可以|去)?)\s*(?:去)?"
        + _ZH_LOOK + r"(?:一下|下)?" + _ZH_SELF + _ZH_DM_NOUN
    ),
    # Chinese, topic first: "我的私聊你可以看". The private chat must be the speaker's own: either an
    # explicit first-person possessive, or a clause-initial noun (never mid-phrase after "小王的").
    re.compile(
        r"(?:(?:我的|咱们的|咱們的|我们的|我們的|我们|我們|咱们|咱們)|(?:^|[，,、]))" + _ZH_DM_NOUN
        + r"(?:记录|記錄|内容|內容|消息|里|裡|中)?\s*"
        + _ZH_YOU + r"(?:可以|允许|允許|同意)(?:去)?" + _ZH_LOOK
    ),
    # Japanese / Korean: the private chat must be the speaker's own, via an explicit first-person
    # possessive or a clause-initial noun (never after another possessive such as "彼の" / "친구의").
    re.compile(
        r"(?:(?:私|わたし|僕|俺)の|(?:^|[、，,]))(?:DM|ダイレクトメッセージ|個人チャット)(?:を|の履歴を)?"
        r"(?:見て|確認して|読んで)(?:もいい|いい|大丈夫|構わない|かまわない|ください|OK)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:(?:내|제|저의|나의)\s*|(?:^|[,，])\s*)(?:DM|디엠|개인\s*메시지)(?:을|를)?\s*"
        r"(?:봐도\s*돼|봐도돼|봐도\s*됩니다|확인해도\s*돼|확인해도돼|확인해\s*봐도\s*돼|읽어도\s*돼)",
        re.IGNORECASE,
    ),
)
_CLAUSE_SPLIT_RE = re.compile(r"(?<=[.!?。！？;；\n])")
_QUESTION_TAIL_RE = re.compile(
    r"""(?:[?？]|(?:吗|嗎|么|麼|でしょうか|ですか|까요|나요|인가요)(?=$|[，,。！？!?\s"'”’）)])"""
    r"""|(?:呢|か)[\s"'”’）)]*$)"""
)

_MODE_PRIORITY: dict[str, int] = {
    "allow": 1,
    "allow_and_notify": 2,
    "require_approval": 3,
    "deny": 4,
}


def is_approval_task_id(task_id: str | None) -> bool:
    """Return True when ``task_id`` identifies a Messenger governance ``Q<id>`` card."""
    return isinstance(task_id, str) and task_id.startswith(APPROVAL_TASK_PREFIX)


def approval_id_from_task_id(task_id: str) -> str:
    """Extract the ``Q<id>`` approval ID from an ``approval:Q<id>`` task ID."""
    if not is_approval_task_id(task_id):
        return ""
    return task_id[len(APPROVAL_TASK_PREFIX) :].strip()


def normalize_approval_id(raw: str) -> str:
    """Validate and canonicalize a ``Q<id>`` identifier (uppercase Q, lowercase hex)."""
    cleaned = str(raw or "").strip()
    if not _APPROVAL_ID_RE.fullmatch(cleaned):
        return ""
    return "Q" + cleaned[1:].lower()


_SQLITE_MAX_INT64 = (1 << 63) - 1
_EXT_CHANNEL_SLUG_RE = re.compile(r"(?:^|__|[-:])ext_([A-Za-z0-9_.-]+)_(dm|group)(?:__|[:/-]|$)", re.IGNORECASE)


def normalize_msg_ref(raw: str) -> tuple[str, int] | None:
    """Parse ``M<id>`` into ``('M<id>', int_id)`` or return None if malformed or out of int64 range."""
    cleaned = str(raw or "").strip()
    match = _MSG_REF_RE.fullmatch(cleaned)
    if match is None:
        return None
    digits = match.group(1)
    if len(digits) > 19:
        return None
    msg_id = int(digits)
    if msg_id <= 0 or msg_id > _SQLITE_MAX_INT64:
        return None
    return f"M{msg_id}", msg_id


def _canonical_limit_scope(scope_key: str) -> str:
    """Normalize ``global``, ``platform:<p>``, and ``chat_type:<t>`` scopes while preserving channel slug case."""
    clean = str(scope_key or "global").strip() or "global"
    lowered = clean.lower()
    if lowered == "global" or lowered.startswith(("platform:", "chat_type:")):
        return lowered
    return clean


def _limit_scope_for(spec: Any, scope_key: str) -> str:
    """Return the scope a bonus of ``spec`` is recorded and read under.

    A limit registered with ``scope="global"`` is enforced once for everyone and read
    with ``scope_key="global"``; a bonus asked for under a channel or any other scope
    would never be read there, so it is always kept under ``global``.
    """
    if getattr(spec, "scope", "") == "global":
        return "global"
    return _canonical_limit_scope(scope_key)


def _limit_bonus_scope_candidates(scope_key: str) -> tuple[str, ...]:
    """Return SQL lookup scope keys for ``limit_bonuses`` including legacy case variants for platform/chat_type."""
    raw = str(scope_key or "global").strip() or "global"
    canon = _canonical_limit_scope(raw)
    if canon == "global":
        return ("global",)
    candidates: list[str] = ["global", canon]
    if raw not in candidates:
        candidates.append(raw)
    return tuple(candidates)


_EVIDENCE_CONSUMED_SQL = (
    "SELECT 1 FROM governance_audit "
    "WHERE evidence_ref = ? "
    "AND ("
    "  (ok = 1 AND ("
    "    action_kind IN ('policy_upsert', 'policy_delete', 'budget_upsert', 'budget_delete', 'limit_bonus_applied') "
    "    OR action_kind LIKE 'approval_approved:%'"
    "  )) "
    "  OR (decision = 'denied' AND action_kind LIKE 'approval_denied:%')"
    ") LIMIT 1"
)


_ACTOR_MIRROR_RULE_ID = "__actor_mirror__"


def _canonical_actor_key(raw: Any) -> str:
    """Normalize an actor key by lowercasing only the platform prefix while preserving ID case."""
    s = str(raw or "").strip()
    if not s:
        return ""
    if ":" in s:
        plat, rest = s.split(":", 1)
        plat_clean = plat.strip().lower()
        rest_clean = rest.strip()
        return f"{plat_clean}:{rest_clean}" if plat_clean and rest_clean else s
    return s


def _canonical_origin_actors(raw: Any) -> list[str]:
    """Return a sorted, deduplicated list of canonical originating actor keys."""
    if isinstance(raw, (list, tuple, set, frozenset)):
        return sorted({_canonical_actor_key(a) for a in raw if _canonical_actor_key(a)})
    return []


def _approval_dedup_signature(kind: str, payload: dict[str, Any]) -> str:
    """Compute a deterministic canonical signature of an approval payload for pending deduplication."""
    clean = {k: v for k, v in (payload or {}).items() if k != "_desktop_only"}
    norm_origins = _canonical_origin_actors(clean.get("origin_actor_keys"))
    if kind == "action":
        sig_obj: dict[str, Any] = {
            "tool": str(clean.get("tool") or "").strip().lower(),
            "args_hash": str(clean.get("args_hash") or "").strip(),
        }
        if norm_origins:
            sig_obj["origin_actor_keys"] = norm_origins
        return json.dumps(sig_obj, sort_keys=True, ensure_ascii=False)
    if kind == "limit_raise":
        sig_obj = {
            "limit_key": str(clean.get("limit_key") or "").strip(),
            "scope_key": _canonical_limit_scope(str(clean.get("scope_key") or "global")),
            "delta": float(clean.get("delta") or 0.0),
            "duration_hours": (
                float(clean["duration_hours"])
                if isinstance(clean.get("duration_hours"), (int, float))
                and not isinstance(clean.get("duration_hours"), bool)
                else None
            ),
        }
        if norm_origins:
            sig_obj["origin_actor_keys"] = norm_origins
        return json.dumps(sig_obj, sort_keys=True, ensure_ascii=False)
    return json.dumps(clean, sort_keys=True, ensure_ascii=False, default=str)


def _normalize_proposed_usage(proposed_usage: dict[str, float] | None) -> dict[str, float]:
    """Validate and canonicalize budget usage dimensions before budget checks and ledger writes."""
    if not proposed_usage:
        return {}
    normalized: dict[str, float] = {}
    for raw_dim, raw_amount in proposed_usage.items():
        clean_dim = str(raw_dim or "").strip().lower()
        if clean_dim not in BUDGET_DIMENSIONS:
            raise ValueError("invalid_budget_dimension")
        if clean_dim in normalized:
            raise ValueError(f"duplicate_budget_dimension:{clean_dim}")
        if isinstance(raw_amount, bool):
            raise ValueError("invalid_usage_amount")
        val = float(raw_amount)
        if not math.isfinite(val) or val < 0.0:
            raise ValueError("invalid_usage_amount")
        normalized[clean_dim] = val
    return normalized


def _normalize_policy_fields(
    *,
    scope_kind: Any,
    scope_value: Any = "",
    action_pattern: Any,
    mode: Any,
    policy_id: Any = "",
    expires_at: Any = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Validate and normalize governance policy fields consistently across direct and approval paths."""
    clean_scope_kind = str(scope_kind or "").strip().lower()
    clean_scope_value = str(scope_value or "").strip()
    clean_action = str(action_pattern or "").strip().lower()
    clean_mode = str(mode or "").strip().lower()
    if clean_scope_kind not in POLICY_SCOPE_KINDS:
        raise ValueError("invalid_scope_kind")
    if clean_scope_kind == "all":
        clean_scope_value = ""
    elif not clean_scope_value or not _SAFE_SCOPE_RE.fullmatch(clean_scope_value):
        raise ValueError("invalid_scope_value")
    elif clean_scope_kind in ("platform", "chat_type"):
        clean_scope_value = clean_scope_value.lower()
    if not clean_action or not _SAFE_SCOPE_RE.fullmatch(clean_action):
        raise ValueError("invalid_action_pattern")
    if clean_mode not in POLICY_MODES:
        raise ValueError("invalid_policy_mode")
    raw_pid = str(policy_id or "").strip()
    if raw_pid:
        if not _POLICY_ID_RE.fullmatch(raw_pid):
            raise ValueError("invalid_policy_id")
        rid = "R" + raw_pid[1:].lower()
    else:
        rid = ""
    exp_val: float | None = None
    if expires_at is not None:
        if isinstance(expires_at, bool):
            raise ValueError("invalid_expires_at")
        try:
            exp_num = float(expires_at)
        except (TypeError, ValueError, OverflowError):
            raise ValueError("invalid_expires_at") from None
        if not math.isfinite(exp_num) or exp_num <= 0.0 or exp_num > 253402300799.0 or (now is not None and exp_num <= now):
            raise ValueError("invalid_expires_at")
        try:
            datetime.fromtimestamp(exp_num, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            raise ValueError("invalid_expires_at") from None
        exp_val = exp_num
    return {
        "policy_id": rid,
        "scope_kind": clean_scope_kind,
        "scope_value": clean_scope_value,
        "action_pattern": clean_action,
        "mode": clean_mode,
        "expires_at": exp_val,
    }


def _normalize_budget_fields(
    *,
    scope_kind: Any,
    scope_value: Any = "",
    actor_key: Any = "",
    dimension: Any,
    period: Any,
    limit_value: Any,
    rule_id: Any = "",
) -> dict[str, Any]:
    """Validate and normalize budget rule fields consistently across direct and approval paths."""
    clean_scope_kind = str(scope_kind or "").strip().lower()
    clean_scope_value = str(scope_value or "").strip()
    clean_actor = _canonical_actor_key(actor_key)
    clean_dim = str(dimension or "").strip().lower()
    clean_period = str(period or "").strip().lower()
    if clean_scope_kind not in POLICY_SCOPE_KINDS:
        raise ValueError("invalid_scope_kind")
    if clean_scope_kind == "all":
        clean_scope_value = ""
    elif not clean_scope_value or not _SAFE_SCOPE_RE.fullmatch(clean_scope_value):
        raise ValueError("invalid_scope_value")
    elif clean_scope_kind in ("platform", "chat_type"):
        clean_scope_value = clean_scope_value.lower()
    if clean_dim not in BUDGET_DIMENSIONS:
        raise ValueError("invalid_budget_dimension")
    if clean_period not in BUDGET_PERIODS:
        raise ValueError("invalid_budget_period")
    if isinstance(limit_value, bool):
        raise ValueError("invalid_limit_value")
    try:
        val = float(limit_value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError("invalid_limit_value") from None
    if not math.isfinite(val) or val < 0.0:
        raise ValueError("invalid_limit_value")
    raw_bid = str(rule_id or "").strip()
    if raw_bid:
        if not _BUDGET_ID_RE.fullmatch(raw_bid):
            raise ValueError("invalid_budget_id")
        bid = "B" + raw_bid[1:].lower()
    else:
        bid = ""
    return {
        "rule_id": bid,
        "scope_kind": clean_scope_kind,
        "scope_value": clean_scope_value,
        "actor_key": clean_actor,
        "dimension": clean_dim,
        "period": clean_period,
        "limit_value": val,
    }


def _usage_scope_matches(
    row_scope_key: str,
    scope_kind: str,
    scope_value: str,
    *,
    current_slug: str,
) -> bool:
    """Return True if a ``budget_usage_ledger.scope_key`` row belongs to the rule's scope."""
    if scope_kind == "all":
        return True
    if scope_kind == "channel":
        return row_scope_key == scope_value
    if row_scope_key == current_slug:
        return True
    match = _EXT_CHANNEL_SLUG_RE.search(row_scope_key)
    if match is None:
        return False
    row_plat, row_chat_type = match.group(1).lower(), match.group(2).lower()
    if scope_kind == "platform":
        return row_plat == scope_value.lower()
    if scope_kind == "chat_type":
        return row_chat_type == scope_value.lower()
    return False


def format_evidence_excerpt(ref: str, text: str) -> str:
    """Format the 60-char audit excerpt ``'<ref>: <text[:60]>'`` (formal check #7)."""
    clean_ref = str(ref or "").strip()
    collapsed = " ".join(str(text or "").split())
    limit = int(settings.MESSENGER_EVIDENCE_EXCERPT_CHARS)
    snippet = collapsed[:limit]
    if clean_ref and snippet:
        return f"{clean_ref}: {snippet}"
    return clean_ref or snippet


def contains_negation(text: str) -> bool:
    """Return True if ``text`` contains an explicit refusal/negation term in any supported language."""
    clean = str(text or "").strip()
    if not clean:
        return False
    if _NEGATION_LATIN_RE.search(clean) is not None:
        return True
    if _NEGATION_CYRILLIC_RE.search(clean) is not None:
        return True
    lowered = clean.lower()
    return any(tok in lowered or tok in clean for tok in _NEGATION_CJK_SUBSTRINGS)


def contains_dm_consent(text: str) -> bool:
    """Return True only when ``text`` explicitly grants permission to consult the speaker's own DM.

    Questions, requests to DM the speaker, and bare keyword co-occurrence (``ok`` + ``pm``) never
    count; a non-question clause must carry a full grant phrase bound to a private-chat noun.
    """
    clean = str(text or "").strip()
    if not clean or contains_negation(clean) or _CJK_NEGATED_CONSENT_RE.search(clean) is not None:
        return False
    for clause in _CLAUSE_SPLIT_RE.split(clean):
        piece = clause.strip()
        if not piece or _QUESTION_TAIL_RE.search(piece) is not None:
            continue
        if any(pat.search(piece) is not None for pat in _CONSENT_PHRASE_RES):
            return True
    return False


def is_cross_session_framed(text: str) -> bool:
    """Return True if ``text`` carries cross-session note framing (formal check #8)."""
    raw = str(text or "")
    lowered = raw.lstrip().lower()
    if any(marker and (lowered.startswith(marker) or marker in lowered[:400]) for marker in _CROSS_SESSION_FRAME_MARKERS):
        return True
    return _FRAME_NONCE_LINE_RE.search(raw) is not None


def _end_of_day_utc(now: float) -> float:
    """Return exclusive epoch timestamp of next-day 00:00:00 UTC for the day containing ``now``."""
    dt = datetime.fromtimestamp(now, tz=timezone.utc)
    next_midnight = dt.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    return next_midnight.timestamp()


def _period_window_start(period: str, now: float) -> float:
    """Return epoch start of the current daily or weekly UTC window."""
    dt = datetime.fromtimestamp(now, tz=timezone.utc)
    if period == "weekly":
        start = dt.replace(hour=0, minute=0, second=0, microsecond=0)
        return start.timestamp() - (dt.weekday() * 86400.0)
    return dt.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


def _canonical_account(platform: str, sender_id: str) -> str:
    plat = str(platform or "").strip().lower()
    actor = str(sender_id or "").strip()
    return f"{plat}:{actor}" if plat and actor else ""


@dataclass(frozen=True, slots=True)
class EvidenceResult:
    """Result of formal procedural credential verification."""

    ok: bool
    ref: str = ""
    excerpt: str = ""
    trust_tier: str = "T2"
    reason: str = ""
    downgrade_to_card: bool = False
    text: str = ""


class ApprovalValidationConflictError(RuntimeError):
    """Raised when a pending approval fails live CAS pre-validation (e.g. exhausted headroom or expired policy)."""

    def __init__(self, reason: str) -> None:
        self.reason = str(reason or "approval_conflict")
        super().__init__(self.reason)


@dataclass(frozen=True, slots=True)
class EvaluationResult:
    """Result of evaluating one action against 1A rules, budgets, and policies."""

    decision: str  # "allow" | "allow_and_notify" | "require_approval" | "deny" | "budget_exceeded"
    reason: str = ""
    policy_id: str = ""
    budget_rule_id: str = ""
    budget_scope_key: str = ""
    ultra_high_risk_category: str = ""
    desktop_only: bool = False
    notify: bool = False
    hint: str = ""
    reserved_usage_ids: tuple[int, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "decision": self.decision,
            "reason": self.reason,
            "policy_id": self.policy_id,
            "budget_rule_id": self.budget_rule_id,
            "budget_scope_key": self.budget_scope_key,
            "ultra_high_risk_category": self.ultra_high_risk_category,
            "desktop_only": self.desktop_only,
            "notify": self.notify,
            "hint": self.hint,
        }


ApprovalCardHook = Callable[[dict[str, Any]], Awaitable[None] | None]
ApprovalClosedHook = Callable[[dict[str, Any]], Awaitable[None] | None]
OwnerNotifyHook = Callable[[dict[str, Any]], Awaitable[None] | None]
RequesterWakeHook = Callable[[dict[str, Any]], Awaitable[None] | None]


async def _invoke_hook(hook: Callable[..., Any] | None, payload: dict[str, Any], label: str) -> None:
    if hook is None:
        return
    try:
        res = hook(payload)
        if inspect.isawaitable(res):
            await res
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - notification hooks must never break governance commit
        logger.warning("[Governance] hook %s failed (exc_type=%s)", label, type(exc).__name__)


class GovernanceEngine:
    """Composable governance, formal credential verifier, 1A unlock store, and Q<id> CAS engine."""

    def __init__(
        self,
        ledger: Ledger,
        memory_bridge: MemoryBridge | None = None,
        *,
        conversation: RecentConversation | None = None,
        clock: Callable[[], float] = time.time,
        on_approval_opened: ApprovalCardHook | None = None,
        on_approval_closed: ApprovalClosedHook | None = None,
        on_owner_notify: OwnerNotifyHook | None = None,
        on_requester_wake: RequesterWakeHook | None = None,
    ) -> None:
        self._ledger = ledger
        self._memory_bridge: MemoryBridge = memory_bridge or NullMemoryBridge()
        self._conversation = conversation
        self._clock = clock
        self._on_approval_opened = on_approval_opened
        self._on_approval_closed = on_approval_closed
        self._on_owner_notify = on_owner_notify
        self._on_requester_wake = on_requester_wake
        self._bg_tasks: set[asyncio.Task[Any]] = set()
        self._pending_budget_settlements: list[dict[str, Any]] = []
        self._flush_settlements_task: asyncio.Task[tuple[int, sqlite3.OperationalError | None]] | None = None

    async def aclose(self) -> None:
        """Drain any shielded CAS/notification tasks (including late-commit callbacks) before ledger shutdown."""
        while self._bg_tasks:
            pending = list(self._bg_tasks)
            await asyncio.gather(*pending, return_exceptions=True)
        await self.flush_pending_budget_settlements()

    def set_hooks(
        self,
        *,
        on_approval_opened: ApprovalCardHook | None = None,
        on_approval_closed: ApprovalClosedHook | None = None,
        on_owner_notify: OwnerNotifyHook | None = None,
        on_requester_wake: RequesterWakeHook | None = None,
    ) -> None:
        """Attach or replace lifecycle callbacks (desktop WS broadcast, owner DM copy, wake)."""
        if on_approval_opened is not None:
            self._on_approval_opened = on_approval_opened
        if on_approval_closed is not None:
            self._on_approval_closed = on_approval_closed
        if on_owner_notify is not None:
            self._on_owner_notify = on_owner_notify
        if on_requester_wake is not None:
            self._on_requester_wake = on_requester_wake

    # ------------------------------------------------------------------
    # Audit logging (checks #6 & #7)
    # ------------------------------------------------------------------

    async def record_audit(
        self,
        *,
        actor_channel_slug: str,
        actor_trust_tier: str,
        action_kind: str,
        target_scope: str = "",
        evidence_ref: str = "",
        evidence_excerpt: str = "",
        decision: str,
        ok: bool,
        reason: str = "",
        detail: dict[str, Any] | None = None,
    ) -> int:
        """Persist one immutable audit record (both approvals and denials)."""
        now = self._clock()
        detail_json = json.dumps(detail or {}, ensure_ascii=False)

        def work(conn: sqlite3.Connection) -> int:
            cur = conn.execute(
                "INSERT INTO governance_audit "
                "(ts, actor_channel_slug, actor_trust_tier, action_kind, target_scope, "
                "evidence_ref, evidence_excerpt, decision, ok, reason, detail_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    now,
                    str(actor_channel_slug or ""),
                    str(actor_trust_tier or "T2"),
                    str(action_kind or ""),
                    str(target_scope or ""),
                    str(evidence_ref or ""),
                    str(evidence_excerpt or "")[:200],
                    str(decision or ""),
                    1 if ok else 0,
                    str(reason or ""),
                    detail_json,
                ),
            )
            return int(cur.lastrowid)

        return await self._ledger.run(work)

    async def list_audit(self, *, limit: int = 100) -> list[dict[str, Any]]:
        """Return recent governance audit entries newest-first."""
        capped = max(1, min(int(limit), 500))

        def work(conn: sqlite3.Connection) -> list[dict[str, Any]]:
            rows = conn.execute(
                "SELECT id, ts, actor_channel_slug, actor_trust_tier, action_kind, target_scope, "
                "evidence_ref, evidence_excerpt, decision, ok, reason, detail_json "
                "FROM governance_audit ORDER BY id DESC LIMIT ?",
                (capped,),
            ).fetchall()
            out: list[dict[str, Any]] = []
            for r in rows:
                try:
                    parsed_detail = json.loads(r["detail_json"] or "{}")
                except Exception:  # noqa: BLE001
                    parsed_detail = {}
                out.append(
                    {
                        "id": int(r["id"]),
                        "ts": float(r["ts"]),
                        "actor_channel_slug": str(r["actor_channel_slug"]),
                        "actor_trust_tier": str(r["actor_trust_tier"]),
                        "action_kind": str(r["action_kind"]),
                        "target_scope": str(r["target_scope"]),
                        "evidence_ref": str(r["evidence_ref"]),
                        "evidence_excerpt": str(r["evidence_excerpt"]),
                        "decision": str(r["decision"]),
                        "ok": bool(r["ok"]),
                        "reason": str(r["reason"]),
                        "detail": parsed_detail,
                    }
                )
            return out

        return await self._ledger.run(work)

    # ------------------------------------------------------------------
    # Formal credential verification (10 objective checks, zero LLM)
    # ------------------------------------------------------------------

    async def _is_live_owner(self, platform: str, sender_id: str) -> tuple[bool, bool]:
        """Return ``(is_owner, loaded)`` from ``trust_store`` fail-closed."""
        account_id = _canonical_account(platform, sender_id)
        if not account_id:
            return False, True
        try:
            profile = await self._memory_bridge.get_trust_profile(account_id)
        except Exception:  # noqa: BLE001 - fail-closed on trust_store outage
            return False, False
        if not isinstance(profile, dict) or profile.get("loaded", True) is False:
            return False, False
        return bool(profile.get("is_owner")), True

    async def verify_evidence(
        self,
        *,
        evidence_ref: str,
        caller_channel_slug: str,
        action_kind: str,
        target_scope: str = "",
        require_non_negated: bool = False,
        require_owner_dm: bool = True,
        required_target_id: str = "",
        disallow_reuse: bool = True,
    ) -> EvidenceResult:
        """Verify an external ``M<id>`` message against all formal procedural checks.

        Checks enforced:
        1. Same channel (``row.channel_slug == caller_channel_slug``)
        2. Inbound message (``row.direction == 'in'``)
        3. Confirmed owner via live ``trust_store`` (``is_owner == True``; fail-closed)
        4. Freshness (``0 <= now - created_at <= MESSENGER_EVIDENCE_TTL_SECONDS``)
        5. Audit denial recorded on every rejection (#6) with ``ref: text[:60]`` (#7)
        6. Cross-session frames rejected (#8)
        7. Optional 8-language negation rejection for remote approval / consent
        8. Target ID binding (when ``required_target_id`` is specified) and single-use check
        """
        parsed = normalize_msg_ref(evidence_ref)
        if parsed is None:
            res = EvidenceResult(ok=False, ref=str(evidence_ref or ""), reason="invalid_evidence_ref")
            await self.record_audit(
                actor_channel_slug=caller_channel_slug,
                actor_trust_tier="T2",
                action_kind=action_kind,
                target_scope=target_scope,
                evidence_ref=res.ref,
                evidence_excerpt=res.ref,
                decision="reject_evidence",
                ok=False,
                reason=res.reason,
            )
            return res
        canonical_ref, msg_id = parsed

        def load_row(conn: sqlite3.Connection) -> dict[str, Any] | None:
            row = conn.execute(
                "SELECT id, channel_slug, platform, external_chat_id, chat_type, direction, "
                "sender_id, text, created_at FROM channel_messages WHERE id = ?",
                (msg_id,),
            ).fetchone()
            return dict(row) if row is not None else None

        row = await self._ledger.run(load_row)
        if row is None:
            res = EvidenceResult(ok=False, ref=canonical_ref, reason="evidence_not_found")
            await self.record_audit(
                actor_channel_slug=caller_channel_slug,
                actor_trust_tier="T2",
                action_kind=action_kind,
                target_scope=target_scope,
                evidence_ref=canonical_ref,
                evidence_excerpt=canonical_ref,
                decision="reject_evidence",
                ok=False,
                reason=res.reason,
            )
            return res

        msg_text = str(row.get("text") or "")
        excerpt = format_evidence_excerpt(canonical_ref, msg_text)

        async def _fail(reason: str, *, tier: str = "T2") -> EvidenceResult:
            await self.record_audit(
                actor_channel_slug=caller_channel_slug,
                actor_trust_tier=tier,
                action_kind=action_kind,
                target_scope=target_scope,
                evidence_ref=canonical_ref,
                evidence_excerpt=excerpt,
                decision="reject_evidence",
                ok=False,
                reason=reason,
            )
            return EvidenceResult(ok=False, ref=canonical_ref, excerpt=excerpt, trust_tier=tier, reason=reason)

        # Check #1: same channel
        if str(row.get("channel_slug") or "") != str(caller_channel_slug or ""):
            return await _fail("evidence_wrong_channel")
        # Check #2: inbound only
        if str(row.get("direction") or "") != "in":
            return await _fail("evidence_not_inbound")
        # Check #8: cross-session frame cannot serve as owner instruction
        if is_cross_session_framed(msg_text):
            return await _fail("evidence_cross_session_framed")
        # Check #4: freshness <= 24h (and reject future-dated tampering)
        now = self._clock()
        created_at = float(row.get("created_at") or 0.0)
        age = now - created_at
        if age < -60.0 or age > float(settings.MESSENGER_EVIDENCE_TTL_SECONDS):
            return await _fail("evidence_expired")
        # Check #3: confirmed owner via live trust_store (and DM channel when required)
        chat_type = str(row.get("chat_type") or "group").strip().lower()
        if require_owner_dm and chat_type != "dm":
            return await _fail("evidence_not_owner_dm")
        is_owner, loaded = await self._is_live_owner(str(row.get("platform") or ""), str(row.get("sender_id") or ""))
        if not loaded:
            return await _fail("trust_store_unavailable")
        if not is_owner:
            return await _fail("evidence_not_owner")
        if require_non_negated and contains_negation(msg_text):
            return await _fail("evidence_contains_negation", tier="T1")
        clean_target = str(required_target_id or "").strip()
        if clean_target and (
            re.search(
                rf"(?<![A-Za-z0-9_]){re.escape(clean_target)}(?![A-Za-z0-9_])",
                msg_text,
                flags=re.IGNORECASE,
            )
            is None
        ):
            return await _fail("evidence_missing_target_id", tier="T1")
        if disallow_reuse:
            def _already_used(conn: sqlite3.Connection) -> bool:
                hit = conn.execute(_EVIDENCE_CONSUMED_SQL, (canonical_ref,)).fetchone()
                return hit is not None

            if await self._ledger.run(_already_used):
                return await _fail("evidence_already_used", tier="T1")
        return EvidenceResult(
            ok=True,
            ref=canonical_ref,
            excerpt=excerpt,
            trust_tier="T1",
            text=msg_text,
        )

    async def verify_desktop_turn_evidence(
        self,
        *,
        lanlan_name: str,
        action_kind: str,
        target_scope: str = "",
        event_id: str = "",
        require_non_negated: bool = False,
    ) -> EvidenceResult:
        """Track B formal check (#10): verify an in-memory typed desktop user turn.

        Fail-closed: voice turns (``Turn.is_voice == True``), missing turns, turns evicted
        from the 24-message ring or older than 30 minutes, or cross-session framed text are
        ALL refused for card-free execution with ``downgrade_to_card=True``.
        """
        if self._conversation is None:
            await self.record_audit(
                actor_channel_slug="desktop:main",
                actor_trust_tier="T0",
                action_kind=action_kind,
                target_scope=target_scope,
                evidence_ref=event_id or "desktop:missing",
                evidence_excerpt=event_id or "desktop:missing",
                decision="downgrade_to_card",
                ok=False,
                reason="recent_conversation_unavailable",
            )
            return EvidenceResult(
                ok=False,
                ref=event_id,
                trust_tier="T0",
                reason="recent_conversation_unavailable",
                downgrade_to_card=True,
            )

        clean_event_id = str(event_id or "").strip()
        if not clean_event_id:
            await self.record_audit(
                actor_channel_slug="desktop:main",
                actor_trust_tier="T0",
                action_kind=action_kind,
                target_scope=target_scope,
                evidence_ref="desktop:missing",
                evidence_excerpt="desktop:missing",
                decision="downgrade_to_card",
                ok=False,
                reason="missing_desktop_turn_event_id",
            )
            return EvidenceResult(
                ok=False,
                ref="",
                trust_tier="T0",
                reason="missing_desktop_turn_event_id",
                downgrade_to_card=True,
            )

        now = self._clock()
        turns = self._conversation.recent(lanlan_name)
        matched = None
        for turn in reversed(turns):
            if turn.event_id == clean_event_id:
                matched = turn
                break

        if matched is None:
            await self.record_audit(
                actor_channel_slug="desktop:main",
                actor_trust_tier="T0",
                action_kind=action_kind,
                target_scope=target_scope,
                evidence_ref=event_id or "desktop:missing",
                evidence_excerpt=event_id or "desktop:missing",
                decision="downgrade_to_card",
                ok=False,
                reason="desktop_turn_not_found",
            )
            return EvidenceResult(
                ok=False,
                ref=event_id,
                trust_tier="T0",
                reason="desktop_turn_not_found",
                downgrade_to_card=True,
            )

        ref = matched.event_id or f"desktop:{int(matched.at)}"
        excerpt = format_evidence_excerpt(ref, matched.text)

        async def _downgrade(reason: str) -> EvidenceResult:
            await self.record_audit(
                actor_channel_slug="desktop:main",
                actor_trust_tier="T0",
                action_kind=action_kind,
                target_scope=target_scope,
                evidence_ref=ref,
                evidence_excerpt=excerpt,
                decision="downgrade_to_card",
                ok=False,
                reason=reason,
            )
            return EvidenceResult(
                ok=False,
                ref=ref,
                excerpt=excerpt,
                trust_tier="T0",
                reason=reason,
                downgrade_to_card=True,
            )

        if matched.role != ROLE_USER:
            return await _downgrade("desktop_turn_not_user")
        if matched.is_voice:
            return await _downgrade("desktop_voice_turn_requires_card")
        age = now - float(matched.at)
        if age < -60.0 or age > float(settings.TASK_AGENT_EXCERPT_MAX_AGE_SECONDS):
            return await _downgrade("desktop_turn_expired")
        if is_cross_session_framed(matched.text):
            return await _downgrade("evidence_cross_session_framed")
        if require_non_negated and contains_negation(matched.text):
            return await _downgrade("evidence_contains_negation")
        return EvidenceResult(
            ok=True,
            ref=ref,
            excerpt=excerpt,
            trust_tier="T0",
            text=matched.text,
        )

    # ------------------------------------------------------------------
    # Confirmation 1A: 12 ultra-high-risk categories (Settings UI ONLY)
    # ------------------------------------------------------------------

    async def set_remote_unlock(
        self,
        category: str,
        *,
        enabled: bool,
        duration_hours: float | None = None,
        reason: str = "",
        unlocked_by: str = "desktop_ui",
    ) -> dict[str, Any]:
        """Enable or revoke remote T1 approval for one 1A category. LOCAL DESKTOP SETTINGS UI ONLY."""
        clean_cat = str(category or "").strip().lower()
        if clean_cat not in ULTRA_HIGH_RISK_CATEGORY_SET:
            raise ValueError(f"unknown_ultra_high_risk_category:{clean_cat}")
        if unlocked_by != "desktop_ui":
            await self.record_audit(
                actor_channel_slug=unlocked_by,
                actor_trust_tier="T1",
                action_kind="remote_unlock",
                target_scope=clean_cat,
                decision="deny",
                ok=False,
                reason="remote_unlock_settings_only",
            )
            raise PermissionError("remote_unlock_settings_only")
        clean_reason = str(reason or "").strip()[:200]
        hours = 0.0
        if enabled:
            hours = (
                float(settings.MESSENGER_REMOTE_UNLOCK_DEFAULT_HOURS)
                if duration_hours is None
                else float(duration_hours)
            )
            if not math.isfinite(hours) or hours <= 0.0 or hours > float(settings.MESSENGER_REMOTE_UNLOCK_MAX_HOURS):
                raise ValueError("invalid_unlock_duration")

        def work(conn: sqlite3.Connection) -> dict[str, Any]:
            tx_now = self._clock()
            tx_expires_at = (tx_now + (hours * 3600.0)) if enabled else None
            if enabled:
                conn.execute(
                    "INSERT INTO remote_unlocks (category, unlocked_at, expires_at, unlocked_by, reason) "
                    "VALUES (?, ?, ?, 'desktop_ui', ?) "
                    "ON CONFLICT(category) DO UPDATE SET unlocked_at = excluded.unlocked_at, "
                    "expires_at = excluded.expires_at, unlocked_by = excluded.unlocked_by, reason = excluded.reason",
                    (clean_cat, tx_now, tx_expires_at, clean_reason),
                )
                entry: dict[str, Any] = {
                    "category": clean_cat,
                    "unlocked": True,
                    "unlocked_at": tx_now,
                    "expires_at": tx_expires_at,
                    "reason": clean_reason,
                }
            else:
                conn.execute("DELETE FROM remote_unlocks WHERE category = ?", (clean_cat,))
                entry = {
                    "category": clean_cat,
                    "unlocked": False,
                    "unlocked_at": None,
                    "expires_at": None,
                    "reason": "",
                }
            conn.execute(
                "INSERT INTO governance_audit "
                "(ts, actor_channel_slug, actor_trust_tier, action_kind, target_scope, "
                "evidence_ref, evidence_excerpt, decision, ok, reason, detail_json) "
                "VALUES (?, 'desktop:settings', 'T0', ?, ?, '', '', 'allow', 1, ?, ?)",
                (
                    tx_now,
                    "remote_unlock_enable" if enabled else "remote_unlock_revoke",
                    clean_cat,
                    clean_reason,
                    json.dumps({"expires_at": entry["expires_at"]}, ensure_ascii=False),
                ),
            )
            return entry

        return await self._ledger.run(work)

    async def revoke_all_remote_unlocks(self) -> int:
        """Immediately revoke every active remote 1A unlock (one-click Settings button)."""

        def work(conn: sqlite3.Connection) -> int:
            tx_now = self._clock()
            cur = conn.execute("DELETE FROM remote_unlocks")
            removed = int(cur.rowcount)
            conn.execute(
                "INSERT INTO governance_audit "
                "(ts, actor_channel_slug, actor_trust_tier, action_kind, target_scope, "
                "evidence_ref, evidence_excerpt, decision, ok, reason, detail_json) "
                "VALUES (?, 'desktop:settings', 'T0', 'remote_unlock_revoke_all', 'all', '', '', 'allow', 1, '', ?)",
                (tx_now, json.dumps({"revoked_count": removed}, ensure_ascii=False)),
            )
            return removed

        return await self._ledger.run(work)

    async def is_remote_unlocked(self, category: str) -> bool:
        """Return True iff ``category`` is an active non-expired Settings remote unlock."""
        clean_cat = str(category or "").strip().lower()
        if clean_cat not in ULTRA_HIGH_RISK_CATEGORY_SET:
            return False
        now = self._clock()

        def work(conn: sqlite3.Connection) -> bool:
            conn.execute("DELETE FROM remote_unlocks WHERE expires_at <= ?", (now,))
            row = conn.execute(
                "SELECT 1 FROM remote_unlocks WHERE category = ? AND expires_at > ?",
                (clean_cat, now),
            ).fetchone()
            return row is not None

        return await self._ledger.run(work)

    async def list_remote_unlocks(self) -> list[dict[str, Any]]:
        """Return all 12 ultra-high-risk categories with their live Settings unlock status."""
        now = self._clock()

        def work(conn: sqlite3.Connection) -> list[dict[str, Any]]:
            conn.execute("DELETE FROM remote_unlocks WHERE expires_at <= ?", (now,))
            rows = {
                str(r["category"]): dict(r)
                for r in conn.execute(
                    "SELECT category, unlocked_at, expires_at, unlocked_by, reason FROM remote_unlocks"
                ).fetchall()
            }
            out: list[dict[str, Any]] = []
            for cat in ULTRA_HIGH_RISK_CATEGORIES:
                row = rows.get(cat)
                if row is not None and float(row["expires_at"]) > now:
                    out.append(
                        {
                            "category": cat,
                            "unlocked": True,
                            "unlocked_at": float(row["unlocked_at"]),
                            "expires_at": float(row["expires_at"]),
                            "reason": str(row.get("reason") or ""),
                        }
                    )
                else:
                    out.append(
                        {
                            "category": cat,
                            "unlocked": False,
                            "unlocked_at": None,
                            "expires_at": None,
                            "reason": "",
                        }
                    )
            return out

        return await self._ledger.run(work)

    # ------------------------------------------------------------------
    # Composable governance policies (R<id>) & budget rules (B<id>)
    # ------------------------------------------------------------------

    async def upsert_policy(
        self,
        *,
        scope_kind: str,
        scope_value: str = "",
        action_pattern: str,
        mode: str,
        policy_id: str = "",
        evidence_ref: str = "",
        evidence_excerpt: str = "",
        created_by: str = "desktop_ui",
        expires_at: float | None = None,
        enabled: bool = True,
    ) -> dict[str, Any]:
        """Create or update a composable governance policy ``R<id>``."""
        now = self._clock()
        norm = _normalize_policy_fields(
            scope_kind=scope_kind,
            scope_value=scope_value,
            action_pattern=action_pattern,
            mode=mode,
            policy_id=policy_id,
            expires_at=expires_at,
            now=now,
        )
        clean_scope_kind = norm["scope_kind"]
        clean_scope_value = norm["scope_value"]
        clean_action = norm["action_pattern"]
        clean_mode = norm["mode"]
        rid = norm["policy_id"] or f"R{secrets.token_hex(4)}"
        exp_val = norm["expires_at"]

        clean_ev_ref = str(evidence_ref or "").strip()
        clean_ev_excerpt = str(evidence_excerpt or "")[:200]
        actor_slug = str(created_by or "desktop_ui")
        actor_tier = "T0" if created_by in ("desktop_ui", "desktop_text") else "T1"
        target_scope = f"{clean_scope_kind}:{clean_scope_value or '*'}"

        def work(conn: sqlite3.Connection) -> dict[str, Any]:
            tx_now = self._clock()
            if exp_val is not None and exp_val <= tx_now:
                raise ValueError("invalid_expires_at")
            if actor_tier != "T0" and clean_ev_ref.startswith("M"):
                reused = conn.execute(_EVIDENCE_CONSUMED_SQL, (clean_ev_ref,)).fetchone()
                if reused is not None:
                    raise ValueError("evidence_already_used")
            conn.execute(
                "INSERT INTO governance_policies "
                "(id, scope_kind, scope_value, action_pattern, mode, evidence_ref, evidence_excerpt, "
                "created_by, created_at, updated_at, expires_at, enabled) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET scope_kind = excluded.scope_kind, "
                "scope_value = excluded.scope_value, action_pattern = excluded.action_pattern, "
                "mode = excluded.mode, evidence_ref = excluded.evidence_ref, "
                "evidence_excerpt = excluded.evidence_excerpt, updated_at = excluded.updated_at, "
                "expires_at = excluded.expires_at, enabled = excluded.enabled",
                (
                    rid,
                    clean_scope_kind,
                    clean_scope_value,
                    clean_action,
                    clean_mode,
                    clean_ev_ref,
                    clean_ev_excerpt,
                    actor_slug,
                    tx_now,
                    tx_now,
                    exp_val,
                    1 if enabled else 0,
                ),
            )
            conn.execute(
                "INSERT INTO governance_audit "
                "(ts, actor_channel_slug, actor_trust_tier, action_kind, target_scope, "
                "evidence_ref, evidence_excerpt, decision, ok, reason, detail_json) "
                "VALUES (?, ?, ?, 'policy_upsert', ?, ?, ?, ?, 1, '', ?)",
                (
                    tx_now,
                    actor_slug,
                    actor_tier,
                    target_scope,
                    clean_ev_ref,
                    clean_ev_excerpt,
                    clean_mode,
                    json.dumps({"policy_id": rid, "action_pattern": clean_action}, ensure_ascii=False),
                ),
            )
            return {
                "id": rid,
                "scope_kind": clean_scope_kind,
                "scope_value": clean_scope_value,
                "action_pattern": clean_action,
                "mode": clean_mode,
                "evidence_ref": clean_ev_ref,
                "evidence_excerpt": clean_ev_excerpt,
                "created_by": actor_slug,
                "updated_at": tx_now,
                "expires_at": exp_val,
                "enabled": bool(enabled),
            }

        return await self._ledger.run(work)

    async def delete_policy(
        self,
        policy_id: str,
        *,
        actor: str = "desktop_ui",
        evidence_ref: str = "",
        evidence_excerpt: str = "",
    ) -> bool:
        """Delete a governance policy ``R<id>``."""
        clean = str(policy_id or "").strip()
        if not _POLICY_ID_RE.fullmatch(clean):
            return False
        rid = "R" + clean[1:].lower()
        clean_ev_ref = str(evidence_ref or "").strip()
        clean_ev_excerpt = str(evidence_excerpt or "")[:200]
        actor_tier = "T0" if actor in ("desktop_ui", "desktop_text") else "T1"
        now = self._clock()

        def work(conn: sqlite3.Connection) -> bool:
            if actor_tier != "T0" and clean_ev_ref.startswith("M"):
                reused = conn.execute(_EVIDENCE_CONSUMED_SQL, (clean_ev_ref,)).fetchone()
                if reused is not None:
                    raise ValueError("evidence_already_used")
            cur = conn.execute("DELETE FROM governance_policies WHERE id = ?", (rid,))
            removed = cur.rowcount > 0
            conn.execute(
                "INSERT INTO governance_audit "
                "(ts, actor_channel_slug, actor_trust_tier, action_kind, target_scope, "
                "evidence_ref, evidence_excerpt, decision, ok, reason, detail_json) "
                "VALUES (?, ?, ?, 'policy_delete', ?, ?, ?, ?, ?, '', '{}')",
                (
                    now,
                    str(actor or "desktop_ui"),
                    actor_tier,
                    rid,
                    clean_ev_ref,
                    clean_ev_excerpt,
                    "allow" if removed else "not_found",
                    1 if removed else 0,
                ),
            )
            return removed

        return await self._ledger.run(work)

    async def list_policies(self) -> list[dict[str, Any]]:
        """List all persisted governance policies."""
        now = self._clock()

        def work(conn: sqlite3.Connection) -> list[dict[str, Any]]:
            rows = conn.execute(
                "SELECT id, scope_kind, scope_value, action_pattern, mode, evidence_ref, "
                "evidence_excerpt, created_by, created_at, updated_at, expires_at, enabled "
                "FROM governance_policies ORDER BY updated_at DESC, id ASC"
            ).fetchall()
            out: list[dict[str, Any]] = []
            for r in rows:
                exp = float(r["expires_at"]) if r["expires_at"] is not None else None
                out.append(
                    {
                        "id": str(r["id"]),
                        "scope_kind": str(r["scope_kind"]),
                        "scope_value": str(r["scope_value"]),
                        "action_pattern": str(r["action_pattern"]),
                        "mode": str(r["mode"]),
                        "evidence_ref": str(r["evidence_ref"]),
                        "evidence_excerpt": str(r["evidence_excerpt"]),
                        "created_by": str(r["created_by"]),
                        "created_at": float(r["created_at"]),
                        "updated_at": float(r["updated_at"]),
                        "expires_at": exp,
                        "enabled": bool(r["enabled"]) and (exp is None or exp > now),
                    }
                )
            return out

        return await self._ledger.run(work)

    async def upsert_budget_rule(
        self,
        *,
        scope_kind: str,
        scope_value: str = "",
        actor_key: str = "",
        dimension: str,
        period: str,
        limit_value: float,
        rule_id: str = "",
        evidence_ref: str = "",
        evidence_excerpt: str = "",
        created_by: str = "desktop_ui",
        enabled: bool = True,
    ) -> dict[str, Any]:
        """Create or update an external-channel governance budget rule ``B<id>``."""
        norm = _normalize_budget_fields(
            scope_kind=scope_kind,
            scope_value=scope_value,
            actor_key=actor_key,
            dimension=dimension,
            period=period,
            limit_value=limit_value,
            rule_id=rule_id,
        )
        clean_scope_kind = norm["scope_kind"]
        clean_scope_value = norm["scope_value"]
        clean_actor = norm["actor_key"]
        clean_dim = norm["dimension"]
        clean_period = norm["period"]
        val = norm["limit_value"]
        bid = norm["rule_id"] or f"B{secrets.token_hex(4)}"
        now = self._clock()

        clean_ev_ref = str(evidence_ref or "").strip()
        clean_ev_excerpt = str(evidence_excerpt or "")[:200]
        actor_slug = str(created_by or "desktop_ui")
        actor_tier = "T0" if created_by in ("desktop_ui", "desktop_text") else "T1"
        target_scope = f"{clean_scope_kind}:{clean_scope_value or '*'}"

        def work(conn: sqlite3.Connection) -> dict[str, Any]:
            if actor_tier != "T0" and clean_ev_ref.startswith("M"):
                reused = conn.execute(_EVIDENCE_CONSUMED_SQL, (clean_ev_ref,)).fetchone()
                if reused is not None:
                    raise ValueError("evidence_already_used")
            conn.execute(
                "INSERT INTO budget_rules "
                "(id, scope_kind, scope_value, actor_key, dimension, period, limit_value, "
                "evidence_ref, evidence_excerpt, created_by, created_at, updated_at, enabled) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET scope_kind = excluded.scope_kind, "
                "scope_value = excluded.scope_value, actor_key = excluded.actor_key, "
                "dimension = excluded.dimension, period = excluded.period, "
                "limit_value = excluded.limit_value, evidence_ref = excluded.evidence_ref, "
                "evidence_excerpt = excluded.evidence_excerpt, updated_at = excluded.updated_at, "
                "enabled = excluded.enabled",
                (
                    bid,
                    clean_scope_kind,
                    clean_scope_value,
                    clean_actor,
                    clean_dim,
                    clean_period,
                    val,
                    clean_ev_ref,
                    clean_ev_excerpt,
                    actor_slug,
                    now,
                    now,
                    1 if enabled else 0,
                ),
            )
            conn.execute(
                "INSERT INTO governance_audit "
                "(ts, actor_channel_slug, actor_trust_tier, action_kind, target_scope, "
                "evidence_ref, evidence_excerpt, decision, ok, reason, detail_json) "
                "VALUES (?, ?, ?, 'budget_upsert', ?, ?, ?, 'allow', 1, '', ?)",
                (
                    now,
                    actor_slug,
                    actor_tier,
                    target_scope,
                    clean_ev_ref,
                    clean_ev_excerpt,
                    json.dumps(
                        {"budget_id": bid, "dimension": clean_dim, "period": clean_period, "limit_value": val},
                        ensure_ascii=False,
                    ),
                ),
            )
            return {
                "id": bid,
                "scope_kind": clean_scope_kind,
                "scope_value": clean_scope_value,
                "actor_key": clean_actor,
                "dimension": clean_dim,
                "period": clean_period,
                "limit_value": val,
                "evidence_ref": clean_ev_ref,
                "evidence_excerpt": clean_ev_excerpt,
                "created_by": actor_slug,
                "updated_at": now,
                "enabled": bool(enabled),
            }

        return await self._ledger.run(work)

    async def delete_budget_rule(
        self,
        rule_id: str,
        *,
        actor: str = "desktop_ui",
        evidence_ref: str = "",
        evidence_excerpt: str = "",
    ) -> bool:
        """Delete a budget rule ``B<id>``."""
        clean = str(rule_id or "").strip()
        if not _BUDGET_ID_RE.fullmatch(clean):
            return False
        bid = "B" + clean[1:].lower()
        clean_ev_ref = str(evidence_ref or "").strip()
        clean_ev_excerpt = str(evidence_excerpt or "")[:200]
        actor_tier = "T0" if actor in ("desktop_ui", "desktop_text") else "T1"
        now = self._clock()

        def work(conn: sqlite3.Connection) -> bool:
            if actor_tier != "T0" and clean_ev_ref.startswith("M"):
                reused = conn.execute(_EVIDENCE_CONSUMED_SQL, (clean_ev_ref,)).fetchone()
                if reused is not None:
                    raise ValueError("evidence_already_used")
            cur = conn.execute("DELETE FROM budget_rules WHERE id = ?", (bid,))
            removed = cur.rowcount > 0
            conn.execute(
                "INSERT INTO governance_audit "
                "(ts, actor_channel_slug, actor_trust_tier, action_kind, target_scope, "
                "evidence_ref, evidence_excerpt, decision, ok, reason, detail_json) "
                "VALUES (?, ?, ?, 'budget_delete', ?, ?, ?, ?, ?, '', '{}')",
                (
                    now,
                    str(actor or "desktop_ui"),
                    actor_tier,
                    bid,
                    clean_ev_ref,
                    clean_ev_excerpt,
                    "allow" if removed else "not_found",
                    1 if removed else 0,
                ),
            )
            return removed

        return await self._ledger.run(work)

    async def actors_with_budget_rules(
        self,
        actor_keys: Sequence[str],
        *,
        channel_slug: str,
        platform: str = "",
        chat_type: str = "",
    ) -> set[str]:
        """Return the subset of ``actor_keys`` with enabled actor-scoped budget rules on this channel."""
        clean_actors = sorted({_canonical_actor_key(a) for a in actor_keys if _canonical_actor_key(a)})
        if not clean_actors:
            return set()
        clean_actor_set = set(clean_actors)
        lowered_actors = sorted({a.lower() for a in clean_actors})
        clean_slug = str(channel_slug or "").strip()
        clean_plat = str(platform or "").strip().lower()
        clean_ct = str(chat_type or "").strip().lower()

        def work(conn: sqlite3.Connection) -> set[str]:
            placeholders = ",".join("?" for _ in lowered_actors)
            rows = conn.execute(
                f"SELECT scope_kind, scope_value, actor_key FROM budget_rules "
                f"WHERE enabled = 1 AND LOWER(actor_key) IN ({placeholders})",
                tuple(lowered_actors),
            ).fetchall()
            matched: set[str] = set()
            for r in rows:
                sk = str(r["scope_kind"] or "").strip().lower()
                sv = str(r["scope_value"] or "").strip()
                ak = _canonical_actor_key(r["actor_key"])
                if not ak or ak not in clean_actor_set:
                    continue
                if (
                    sk == "all"
                    or (sk == "channel" and sv == clean_slug)
                    or (sk == "platform" and sv.lower() == clean_plat)
                    or (sk == "chat_type" and sv.lower() == clean_ct)
                ):
                    matched.add(ak)
            return matched

        return await self._ledger.run(work)

    async def list_budget_rules(self) -> list[dict[str, Any]]:
        """List all persisted external-channel budget rules."""

        def work(conn: sqlite3.Connection) -> list[dict[str, Any]]:
            rows = conn.execute(
                "SELECT id, scope_kind, scope_value, actor_key, dimension, period, limit_value, "
                "evidence_ref, evidence_excerpt, created_by, created_at, updated_at, enabled "
                "FROM budget_rules ORDER BY updated_at DESC, id ASC"
            ).fetchall()
            return [
                {
                    "id": str(r["id"]),
                    "scope_kind": str(r["scope_kind"]),
                    "scope_value": str(r["scope_value"]),
                    "actor_key": str(r["actor_key"]),
                    "dimension": str(r["dimension"]),
                    "period": str(r["period"]),
                    "limit_value": float(r["limit_value"]),
                    "evidence_ref": str(r["evidence_ref"]),
                    "evidence_excerpt": str(r["evidence_excerpt"]),
                    "created_by": str(r["created_by"]),
                    "created_at": float(r["created_at"]),
                    "updated_at": float(r["updated_at"]),
                    "enabled": bool(r["enabled"]),
                }
                for r in rows
            ]

        return await self._ledger.run(work)

    async def record_budget_usage(
        self,
        *,
        scope_key: str,
        dimension: str,
        amount: float,
        actor_key: str = "",
        platform: str = "",
        chat_type: str = "",
        rule_id: str = "",
        reference_id: str = "",
    ) -> int:
        """Record one usage increment in ``budget_usage_ledger`` for external channel budget tracking."""
        clean_dim = str(dimension or "").strip().lower()
        if clean_dim not in BUDGET_DIMENSIONS:
            raise ValueError("invalid_budget_dimension")
        val = float(amount)
        if not math.isfinite(val) or val < 0.0:
            raise ValueError("invalid_usage_amount")
        clean_plat = str(platform or "").strip().lower()
        clean_chat = str(chat_type or "").strip().lower()

        def work(conn: sqlite3.Connection) -> int:
            now = self._clock()
            cur = conn.execute(
                "INSERT INTO budget_usage_ledger "
                "(rule_id, scope_key, platform, chat_type, actor_key, dimension, amount, recorded_at, reference_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    str(rule_id or ""),
                    str(scope_key or "global"),
                    clean_plat,
                    clean_chat,
                    str(actor_key or ""),
                    clean_dim,
                    val,
                    now,
                    str(reference_id or ""),
                ),
            )
            return int(cur.lastrowid)

        return await self._ledger.run(work)

    async def release_budget_usage(self, usage_row_ids: Sequence[int]) -> int:
        """Delete previously reserved ``budget_usage_ledger`` rows when a governed tool fails before completing."""
        ids = [int(rid) for rid in usage_row_ids if isinstance(rid, int) and rid > 0]
        if not ids:
            return 0
        placeholders = ",".join("?" for _ in ids)

        def work(conn: sqlite3.Connection) -> int:
            cur = conn.execute(
                f"DELETE FROM budget_usage_ledger WHERE id IN ({placeholders})",
                tuple(ids),
            )
            return int(cur.rowcount)

        return await self._ledger.run(work)

    async def _release_budget_usage_with_retry(
        self,
        usage_row_ids: Sequence[int],
        *,
        max_attempts: int = 5,
        base_delay: float = 0.05,
        raise_on_failure: bool = False,
    ) -> int:
        """Retry releasing unhanded-off budget reservations across transient SQLite lock/busy errors."""
        ids = [int(rid) for rid in usage_row_ids if isinstance(rid, int) and rid > 0]
        if not ids:
            return 0
        attempts = max(1, int(max_attempts))
        for attempt in range(attempts):
            try:
                return await self.release_budget_usage(ids)
            except sqlite3.OperationalError:
                if attempt + 1 >= attempts:
                    logger.warning(
                        "[Governance] failed to refund reserved budget usage %s after %d attempts",
                        ids,
                        attempts,
                    )
                    if raise_on_failure:
                        raise
                    return 0
                await asyncio.sleep(base_delay * (2 ** attempt))
        return 0

    async def settle_budget_reservation(
        self,
        reserved_usage_ids: Sequence[int],
        *,
        scope_key: str,
        platform: str = "",
        chat_type: str = "",
        actor_key: str = "",
        extra_actor_keys: Sequence[str] = (),
        actual_usage: dict[str, float] | None = None,
        reference_id: str = "",
        max_attempts: int = 5,
        base_delay: float = 0.05,
        _enqueue_on_failure: bool = True,
    ) -> tuple[int, ...]:
        """Atomically replace reserved ``budget_usage_ledger`` rows with final measured usage."""
        ids = [int(rid) for rid in reserved_usage_ids if isinstance(rid, int) and rid > 0]
        clean_actual: dict[str, float] = {}
        for raw_dim, raw_val in (actual_usage or {}).items():
            clean_dim = str(raw_dim or "").strip().lower()
            if clean_dim not in BUDGET_DIMENSIONS:
                raise ValueError("invalid_budget_dimension")
            val = float(raw_val)
            if not math.isfinite(val) or val < 0.0:
                raise ValueError("invalid_usage_amount")
            if val > 0.0:
                clean_actual[clean_dim] = val
        if not ids and not clean_actual:
            return ()
        extra_actors = tuple(str(a).strip() for a in extra_actor_keys if str(a).strip())
        # Capture accounting timestamp once before first attempt so deferred retries across
        # UTC midnight still attribute consumption to the original window.
        recorded_at = self._clock()

        def work(conn: sqlite3.Connection) -> tuple[int, ...]:
            if ids:
                placeholders = ",".join("?" for _ in ids)
                conn.execute(
                    f"DELETE FROM budget_usage_ledger WHERE id IN ({placeholders})",
                    tuple(ids),
                )
            if not clean_actual:
                return ()
            return self._insert_budget_usage_conn(
                conn,
                channel_slug=str(scope_key or "global"),
                platform=platform,
                chat_type=chat_type,
                actor_key=actor_key,
                extra_actor_keys=extra_actors,
                proposed_usage=clean_actual,
                now=recorded_at,
                reference_id=reference_id,
            )

        attempts = max(1, int(max_attempts))
        last_exc: sqlite3.OperationalError | None = None
        for attempt in range(attempts):
            try:
                return await self._ledger.run(work)
            except sqlite3.OperationalError as exc:
                last_exc = exc
                if attempt + 1 >= attempts:
                    break
                await asyncio.sleep(base_delay * (2 ** attempt))
        if _enqueue_on_failure:
            if len(self._pending_budget_settlements) < 256:
                self._pending_budget_settlements.append(
                    {
                        "reserved_usage_ids": list(ids),
                        "scope_key": str(scope_key or "global"),
                        "platform": platform,
                        "chat_type": chat_type,
                        "actor_key": actor_key,
                        "extra_actor_keys": list(extra_actors),
                        "actual_usage": dict(clean_actual),
                        "reference_id": reference_id,
                        "recorded_at": recorded_at,
                    }
                )
                logger.warning(
                    "[Governance] failed to settle budget reservation %s after %d attempts; queued for deferred flush",
                    ids,
                    attempts,
                )
            else:
                logger.warning(
                    "[Governance] failed to settle budget reservation %s after %d attempts; "
                    "deferred settlement queue full (%d), settlement dropped",
                    ids,
                    attempts,
                    len(self._pending_budget_settlements),
                )
        else:
            logger.warning(
                "[Governance] failed to settle budget reservation %s after %d attempts",
                ids,
                attempts,
            )
        assert last_exc is not None
        raise last_exc

    async def flush_pending_budget_settlements(self, *, raise_on_error: bool = False) -> int:
        """Atomically commit all queued deferred budget settlements inside one shielded tracked task."""
        total_committed = 0
        max_rounds = 8
        for _ in range(max_rounds):
            inflight = self._flush_settlements_task
            if inflight is not None and not inflight.done():
                committed_in, err_in = await asyncio.shield(inflight)
                total_committed += committed_in
                if err_in is not None:
                    if raise_on_error:
                        raise err_in
                    return total_committed
                if not self._pending_budget_settlements:
                    return total_committed
                continue
            if not self._pending_budget_settlements:
                return total_committed
            batch = list(self._pending_budget_settlements)

            async def _run_batch() -> tuple[int, sqlite3.OperationalError | None]:
                def work(conn: sqlite3.Connection) -> int:
                    committed = 0
                    for item in batch:
                        r_ids = [int(rid) for rid in item.get("reserved_usage_ids") or () if isinstance(rid, int) and rid > 0]
                        if r_ids:
                            ph = ",".join("?" for _ in r_ids)
                            conn.execute(
                                f"DELETE FROM budget_usage_ledger WHERE id IN ({ph})",
                                tuple(r_ids),
                            )
                        actual = item.get("actual_usage") or {}
                        if actual:
                            self._insert_budget_usage_conn(
                                conn,
                                channel_slug=str(item.get("scope_key") or "global"),
                                platform=str(item.get("platform") or ""),
                                chat_type=str(item.get("chat_type") or ""),
                                actor_key=str(item.get("actor_key") or ""),
                                extra_actor_keys=tuple(item.get("extra_actor_keys") or ()),
                                proposed_usage=actual,
                                now=float(item.get("recorded_at") or self._clock()),
                                reference_id=str(item.get("reference_id") or ""),
                            )
                        committed += 1
                    return committed

                try:
                    committed_count = await self._ledger.run(work)
                except sqlite3.OperationalError as exc:
                    return 0, exc
                # Remove committed batch items ONLY after the SQLite transaction succeeds so
                # caller cancellation or transient errors can never drop unsettled entries.
                batch_identities = {id(it) for it in batch}
                self._pending_budget_settlements[:] = [
                    it for it in self._pending_budget_settlements if id(it) not in batch_identities
                ]
                return committed_count, None

            task = self._track_bg_task(_run_batch())
            self._flush_settlements_task = task
            try:
                committed_now, err_now = await asyncio.shield(task)
            finally:
                if self._flush_settlements_task is task and task.done():
                    self._flush_settlements_task = None
            total_committed += committed_now
            if err_now is not None:
                if raise_on_error:
                    raise err_now
                return total_committed
            if not self._pending_budget_settlements:
                return total_committed
        if self._pending_budget_settlements and raise_on_error:
            raise sqlite3.OperationalError("pending_budget_settlements_unflushed")
        return total_committed

    def _pending_settlements_present(self) -> bool:
        """Return True if deferred budget settlements are queued or mid-flush."""
        return bool(
            self._pending_budget_settlements
            or (self._flush_settlements_task is not None and not self._flush_settlements_task.done())
        )

    # ------------------------------------------------------------------
    # Unified numeric limit registry + limit_bonuses
    # ------------------------------------------------------------------

    @staticmethod
    def _clamp_limit_value(spec: Any, raw_total: float, *, base_value: float | None = None) -> float:
        base = float(spec.default) if base_value is None else float(base_value)
        bounded = max(spec.min_value, raw_total)
        if spec.max_bonus is not None:
            bounded = min(base + spec.max_bonus, bounded)
        return bounded

    @staticmethod
    def _configured_budget_cap_conn(
        conn: sqlite3.Connection,
        *,
        limit_key: str,
        clean_scope: str,
    ) -> float | None:
        """Return the tightest configured enabled ``budget_rules.limit_value`` for ``(limit_key, clean_scope)``."""
        dim_map = {
            "channel_daily_count": "count",
            "channel_daily_tokens": "tokens",
            "channel_daily_duration_seconds": "duration",
        }
        dim = dim_map.get(limit_key)
        if not dim:
            return None
        if clean_scope == "global":
            sk, sv = "all", ""
        elif clean_scope.startswith("platform:"):
            sk, sv = "platform", clean_scope.split(":", 1)[1]
        elif clean_scope.startswith("chat_type:"):
            sk, sv = "chat_type", clean_scope.split(":", 1)[1]
        else:
            sk, sv = "channel", clean_scope
        if sk == "channel":
            row = conn.execute(
                "SELECT MIN(limit_value) AS min_cap FROM budget_rules "
                "WHERE enabled = 1 AND dimension = ? AND scope_kind = 'channel' AND scope_value = ?",
                (dim, sv),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT MIN(limit_value) AS min_cap FROM budget_rules "
                "WHERE enabled = 1 AND dimension = ? AND scope_kind = ? AND LOWER(scope_value) = LOWER(?)",
                (dim, sk, sv),
            ).fetchone()
        if row is not None and row["min_cap"] is not None:
            return float(row["min_cap"])
        return None

    async def _effective_limit_parts(self, limit_key: str, scope_key: str = "global") -> tuple[float, float, float]:
        """Return ``(raw_total, active_bonus_sum, clamped_effective)`` for ``(limit_key, scope_key)``."""
        spec = LIMIT_REGISTRY.get(limit_key)
        if spec is None:
            raise ValueError(f"unknown_limit_key:{limit_key}")
        clean_scope = _limit_scope_for(spec, scope_key)

        def work(conn: sqlite3.Connection) -> tuple[float, float, float]:
            now = self._clock()
            scopes = _limit_bonus_scope_candidates(clean_scope)
            placeholders = ",".join("?" for _ in scopes)
            row = conn.execute(
                f"SELECT COALESCE(SUM(delta), 0.0) AS total FROM limit_bonuses "
                f"WHERE limit_key = ? AND (scope_key IN ({placeholders}) "
                f"OR (LOWER(scope_key) = ? AND LOWER(scope_key) LIKE 'platform:%') "
                f"OR (LOWER(scope_key) = ? AND LOWER(scope_key) LIKE 'chat_type:%')) "
                f"AND revoked_at IS NULL AND expires_at > ?",
                (limit_key, *scopes, clean_scope, clean_scope, now),
            ).fetchone()
            bonus = float(row["total"]) if row is not None and row["total"] is not None else 0.0
            configured_cap = self._configured_budget_cap_conn(
                conn, limit_key=limit_key, clean_scope=clean_scope
            )
            base_val = configured_cap if configured_cap is not None else float(spec.default)
            raw_total = base_val + bonus
            return raw_total, bonus, self._clamp_limit_value(spec, raw_total, base_value=base_val)

        return await self._ledger.run(work)

    async def effective_limit(self, limit_key: str, scope_key: str = "global") -> float:
        """Return clamped ``default + sum(active limit_bonuses)`` bounded by ``[min_value, default + max_bonus]``."""
        _raw, _bonus, effective = await self._effective_limit_parts(limit_key, scope_key)
        return effective

    async def apply_limit_bonus(
        self,
        *,
        limit_key: str,
        delta: float,
        scope_key: str = "global",
        duration_hours: float | None = None,
        reason: str = "",
        approval_id: str = "",
        evidence_ref: str = "",
        granted_by: str = "desktop_ui",
    ) -> dict[str, Any]:
        """Record an additive (or negative-revoking) temporary bonus in ``limit_bonuses``."""
        clean_key = str(limit_key or "").strip()
        if clean_key in NON_RAISABLE_LIMITS:
            raise ValueError(f"limit_not_raisable:{clean_key}")
        spec = LIMIT_REGISTRY.get(clean_key)
        if spec is None:
            raise ValueError(f"unknown_limit_key:{clean_key}")
        num_delta = float(delta)
        if not math.isfinite(num_delta) or num_delta == 0.0:
            raise ValueError("invalid_limit_delta")
        clean_scope = _limit_scope_for(spec, scope_key)
        hours: float | None = None
        if duration_hours is not None:
            hours = float(duration_hours)
            if not math.isfinite(hours) or hours <= 0.0 or hours > 720.0:
                raise ValueError("invalid_duration_hours")

        clean_ev_ref = str(evidence_ref or "").strip()
        actor_slug = str(granted_by or "desktop_ui")
        actor_tier = "T0" if granted_by in ("desktop_ui", "desktop_text") else "T1"
        clean_reason = str(reason or "").strip()[:240]

        def work(conn: sqlite3.Connection) -> dict[str, Any]:
            now = self._clock()
            if actor_tier != "T0" and clean_ev_ref.startswith("M"):
                reused = conn.execute(_EVIDENCE_CONSUMED_SQL, (clean_ev_ref,)).fetchone()
                if reused is not None:
                    raise ValueError("evidence_already_used")
            expires_at = _end_of_day_utc(now) if hours is None else now + (hours * 3600.0)
            scopes = _limit_bonus_scope_candidates(clean_scope)
            placeholders = ",".join("?" for _ in scopes)
            b_row = conn.execute(
                f"SELECT COALESCE(SUM(delta), 0.0) AS total FROM limit_bonuses "
                f"WHERE limit_key = ? AND (scope_key IN ({placeholders}) "
                f"OR (LOWER(scope_key) = ? AND LOWER(scope_key) LIKE 'platform:%') "
                f"OR (LOWER(scope_key) = ? AND LOWER(scope_key) LIKE 'chat_type:%')) "
                f"AND revoked_at IS NULL AND expires_at > ?",
                (clean_key, *scopes, clean_scope, clean_scope, now),
            ).fetchone()
            active_bonus = float(b_row["total"]) if b_row is not None and b_row["total"] is not None else 0.0
            if spec.max_bonus is not None and num_delta > 0.0 and (active_bonus + num_delta) > spec.max_bonus:
                raise ValueError(f"limit_bonus_exceeds_max_bonus:{spec.max_bonus:g}")
            cur = conn.execute(
                "INSERT INTO limit_bonuses "
                "(limit_key, scope_key, delta, reason, approval_id, evidence_ref, granted_by, created_at, expires_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    clean_key,
                    clean_scope,
                    num_delta,
                    clean_reason,
                    str(approval_id or ""),
                    clean_ev_ref,
                    actor_slug,
                    now,
                    expires_at,
                ),
            )
            configured_cap = self._configured_budget_cap_conn(
                conn, limit_key=clean_key, clean_scope=clean_scope
            )
            is_reference_only = bool(spec.enforced_by == "budget_rule" and configured_cap is None)
            base_val = configured_cap if configured_cap is not None else float(spec.default)
            effective = self._clamp_limit_value(spec, base_val + active_bonus + num_delta, base_value=base_val)
            conn.execute(
                "INSERT INTO governance_audit "
                "(ts, actor_channel_slug, actor_trust_tier, action_kind, target_scope, "
                "evidence_ref, evidence_excerpt, decision, ok, reason, detail_json) "
                "VALUES (?, ?, ?, 'limit_bonus_applied', ?, ?, '', 'allow', 1, ?, ?)",
                (
                    now,
                    actor_slug,
                    actor_tier,
                    f"{clean_key}@{clean_scope}",
                    clean_ev_ref,
                    clean_reason,
                    json.dumps(
                        {
                            "delta": num_delta,
                            "configured_cap": configured_cap,
                            "effective": effective,
                            "is_reference_only": is_reference_only,
                            "expires_at": expires_at,
                            "approval_id": approval_id,
                        },
                        ensure_ascii=False,
                    ),
                ),
            )
            return {
                "id": int(cur.lastrowid),
                "limit_key": clean_key,
                "scope_key": clean_scope,
                "delta": num_delta,
                "reason": clean_reason,
                "approval_id": str(approval_id or ""),
                "evidence_ref": clean_ev_ref,
                "granted_by": actor_slug,
                "created_at": now,
                "expires_at": expires_at,
                "configured_cap": configured_cap,
                "effective": effective,
                "is_reference_only": is_reference_only,
            }

        return await self._ledger.run(work)

    async def get_limit_snapshot(self, scope_key: str = "global") -> dict[str, Any]:
        """Return every registered limit with default, active bonus, effective value, and active bonus rows."""
        clean_scope = _canonical_limit_scope(scope_key)

        def work(conn: sqlite3.Connection) -> tuple[dict[str, float], list[dict[str, Any]], dict[str, float | None]]:
            now = self._clock()
            scopes = _limit_bonus_scope_candidates(clean_scope)
            placeholders = ",".join("?" for _ in scopes)
            rows = conn.execute(
                f"SELECT id, limit_key, scope_key, delta, reason, approval_id, evidence_ref, "
                f"granted_by, created_at, expires_at FROM limit_bonuses "
                f"WHERE (scope_key IN ({placeholders}) "
                f"OR (LOWER(scope_key) = ? AND LOWER(scope_key) LIKE 'platform:%') "
                f"OR (LOWER(scope_key) = ? AND LOWER(scope_key) LIKE 'chat_type:%')) "
                f"AND revoked_at IS NULL AND expires_at > ? "
                f"ORDER BY id DESC",
                (*scopes, clean_scope, clean_scope, now),
            ).fetchall()
            bonuses_by_key: dict[str, float] = {}
            active_rows: list[dict[str, Any]] = []
            for r in rows:
                lk = str(r["limit_key"])
                row_spec = LIMIT_REGISTRY.get(lk)
                if (
                    row_spec is not None
                    and row_spec.scope == "global"
                    and _canonical_limit_scope(str(r["scope_key"])) != "global"
                ):
                    # A bonus of a global limit kept under another scope is never read
                    # (``_effective_limit_parts``): not shown as if it counted.
                    continue
                d = float(r["delta"])
                bonuses_by_key[lk] = bonuses_by_key.get(lk, 0.0) + d
                active_rows.append(
                    {
                        "id": int(r["id"]),
                        "limit_key": lk,
                        "scope_key": str(r["scope_key"]),
                        "delta": d,
                        "reason": str(r["reason"]),
                        "approval_id": str(r["approval_id"]),
                        "evidence_ref": str(r["evidence_ref"]),
                        "granted_by": str(r["granted_by"]),
                        "created_at": float(r["created_at"]),
                        "expires_at": float(r["expires_at"]),
                    }
                )
            configured_caps = {
                spec.key: self._configured_budget_cap_conn(conn, limit_key=spec.key, clean_scope=clean_scope)
                for spec in LIMIT_REGISTRY.values()
            }
            return bonuses_by_key, active_rows, configured_caps

        bonuses_by_key, active_rows, configured_caps = await self._ledger.run(work)
        limits: list[dict[str, Any]] = []
        for spec in LIMIT_REGISTRY.values():
            bonus = bonuses_by_key.get(spec.key, 0.0)
            cfg_cap = configured_caps.get(spec.key)
            base_val = cfg_cap if cfg_cap is not None else float(spec.default)
            limits.append(
                {
                    "key": spec.key,
                    "default": spec.default,
                    "configured_cap": cfg_cap,
                    "bonus": bonus,
                    "effective": self._clamp_limit_value(spec, base_val + bonus, base_value=base_val),
                    "max_bonus": spec.max_bonus,
                    "unit": spec.unit,
                    "scope": spec.scope,
                    "enforced_by": spec.enforced_by,
                }
            )
        return {
            "scope_key": clean_scope,
            "limits": limits,
            "active_bonuses": active_rows,
            "non_raisable": sorted(NON_RAISABLE_LIMITS),
        }

    # ------------------------------------------------------------------
    # Action evaluation (1A -> Budgets -> Composable Policies)
    # ------------------------------------------------------------------

    @staticmethod
    def _scope_matches(
        scope_kind: str,
        scope_value: str,
        *,
        channel_slug: str,
        platform: str,
        chat_type: str,
    ) -> bool:
        if scope_kind == "all":
            return True
        if scope_kind == "channel":
            return scope_value == channel_slug
        if scope_kind == "platform":
            return scope_value.lower() == platform.lower()
        if scope_kind == "chat_type":
            return scope_value.lower() == chat_type.lower()
        return False

    async def evaluate_action(
        self,
        *,
        action_kind: str,
        channel_slug: str,
        platform: str = "",
        chat_type: str = "group",
        actor_key: str = "",
        extra_actor_keys: Sequence[str] = (),
        trust_tier: str = "T2",
        ultra_high_risk_category: str = "",
        proposed_usage: dict[str, float] | None = None,
        evidence_ref: str = "",
        evidence_excerpt: str = "",
        default_decision: str = "require_approval",
        reserve_budget: bool = False,
        reference_id: str = "",
        already_approved: bool = False,
    ) -> EvaluationResult:
        """Evaluate an action against 12 ultra-high-risk rules, budget rules, and composable policies.

        When ``reserve_budget=True`` and ``proposed_usage`` is provided, policy matching, budget
        verification, and ``budget_usage_ledger`` reservation execute inside a single SQLite
        transaction so concurrent channels cannot both bypass a shared cap.
        """
        clean_action = str(action_kind or "").strip().lower()
        clean_cat = str(ultra_high_risk_category or "").strip().lower()

        # 1. Confirmation 1A: 12 ultra-high-risk categories ALWAYS require approval.
        if clean_cat:
            if clean_cat not in ULTRA_HIGH_RISK_CATEGORY_SET:
                res = EvaluationResult(
                    decision="deny",
                    reason=f"unknown_ultra_high_risk_category:{clean_cat}",
                    ultra_high_risk_category=clean_cat,
                )
                await self.record_audit(
                    actor_channel_slug=channel_slug,
                    actor_trust_tier=trust_tier,
                    action_kind=clean_action,
                    target_scope=channel_slug,
                    evidence_ref=evidence_ref,
                    evidence_excerpt=evidence_excerpt,
                    decision=res.decision,
                    ok=False,
                    reason=res.reason,
                )
                return res
            unlocked = await self.is_remote_unlocked(clean_cat)
            res = EvaluationResult(
                decision="require_approval",
                reason="ultra_high_risk_remote_unlocked" if unlocked else "ultra_high_risk_desktop_only",
                ultra_high_risk_category=clean_cat,
                desktop_only=not unlocked,
                notify=True,
            )
            await self.record_audit(
                actor_channel_slug=channel_slug,
                actor_trust_tier=trust_tier,
                action_kind=clean_action,
                target_scope=channel_slug,
                evidence_ref=evidence_ref,
                evidence_excerpt=evidence_excerpt,
                decision=res.decision,
                ok=False,
                reason=res.reason,
                detail={"category": clean_cat, "desktop_only": res.desktop_only},
            )
            return res

        usage_check = _normalize_proposed_usage(proposed_usage)
        ref_id = str(reference_id or clean_action)
        if usage_check and self._pending_settlements_present():
            await self.flush_pending_budget_settlements(raise_on_error=True)

        # 2 & 3. Atomically evaluate policies, check active budgets, reserve usage, and write audit
        # inside ONE SQLite transaction using the transaction-entry clock so post-commit audit errors
        # cannot orphan a budget reservation and UTC midnight boundaries stay exact.
        def eval_and_maybe_reserve(conn: sqlite3.Connection) -> tuple[EvaluationResult, float]:
            tx_now = self._clock()

            def _insert_audit_conn(
                *,
                decision: str,
                ok: bool,
                reason: str,
                detail: dict[str, Any] | None = None,
            ) -> None:
                conn.execute(
                    "INSERT INTO governance_audit "
                    "(ts, actor_channel_slug, actor_trust_tier, action_kind, target_scope, "
                    "evidence_ref, evidence_excerpt, decision, ok, reason, detail_json) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        tx_now,
                        str(channel_slug or ""),
                        str(trust_tier or "T2"),
                        clean_action,
                        str(channel_slug or ""),
                        str(evidence_ref or ""),
                        str(evidence_excerpt or "")[:200],
                        decision,
                        1 if ok else 0,
                        reason,
                        json.dumps(detail or {}, ensure_ascii=False),
                    ),
                )

            rows = conn.execute(
                "SELECT id, scope_kind, scope_value, action_pattern, mode, expires_at "
                "FROM governance_policies WHERE enabled = 1"
            ).fetchall()
            matched: list[dict[str, Any]] = []
            for r in rows:
                exp = float(r["expires_at"]) if r["expires_at"] is not None else None
                if exp is not None and exp <= tx_now:
                    continue
                if not self._scope_matches(
                    str(r["scope_kind"]),
                    str(r["scope_value"]),
                    channel_slug=channel_slug,
                    platform=platform,
                    chat_type=chat_type,
                ):
                    continue
                if fnmatch.fnmatchcase(clean_action, str(r["action_pattern"])):
                    matched.append(dict(r))

            if matched:
                winner = max(matched, key=lambda r: _MODE_PRIORITY.get(str(r["mode"]), 0))
                mode = str(winner["mode"])
                policy_id = str(winner["id"])
                reason = f"matched_policy:{policy_id}"
            else:
                mode = "allow" if default_decision == "allow" else "require_approval"
                policy_id = ""
                reason = "default_allow" if mode == "allow" else "no_matching_policy"

            # Explicit policy deny short-circuits without checking or consuming budgets.
            if mode == "deny":
                _insert_audit_conn(
                    decision="deny",
                    ok=False,
                    reason=reason,
                    detail={"policy_id": policy_id} if policy_id else None,
                )
                return (
                    EvaluationResult(
                        decision="deny",
                        reason=reason,
                        policy_id=policy_id,
                    ),
                    tx_now,
                )

            if usage_check:
                budget_hit = self._check_budgets_conn(
                    conn,
                    channel_slug=channel_slug,
                    platform=platform,
                    chat_type=chat_type,
                    actor_key=actor_key,
                    extra_actor_keys=extra_actor_keys,
                    proposed_usage=usage_check,
                    now=tx_now,
                )
                if budget_hit is not None:
                    _insert_audit_conn(
                        decision="budget_exceeded",
                        ok=False,
                        reason=budget_hit.reason,
                        detail={
                            "budget_rule_id": budget_hit.budget_rule_id,
                            "budget_scope_key": budget_hit.budget_scope_key,
                        },
                    )
                    return budget_hit, tx_now

            reserved_ids: tuple[int, ...] = ()
            if reserve_budget and usage_check and (
                mode in ("allow", "allow_and_notify")
                or (already_approved and mode == "require_approval")
            ):
                reserved_ids = self._insert_budget_usage_conn(
                    conn,
                    channel_slug=channel_slug,
                    platform=platform,
                    chat_type=chat_type,
                    actor_key=actor_key,
                    extra_actor_keys=extra_actor_keys,
                    proposed_usage=usage_check,
                    now=tx_now,
                    reference_id=ref_id,
                )

            notify = mode == "allow_and_notify"
            should_audit = bool(matched) or mode != "allow"
            if should_audit:
                _insert_audit_conn(
                    decision=mode,
                    ok=mode in ("allow", "allow_and_notify"),
                    reason=reason,
                    detail={"policy_id": policy_id} if policy_id else None,
                )
            return (
                EvaluationResult(
                    decision=mode,
                    reason=reason,
                    policy_id=policy_id,
                    notify=notify,
                    reserved_usage_ids=reserved_ids,
                ),
                tx_now,
            )

        ledger_task = self._track_bg_task(self._ledger.run(eval_and_maybe_reserve))
        try:
            res, tx_now = await asyncio.shield(ledger_task)
        except asyncio.CancelledError:
            # If the caller cancels while the SQLite reservation is still running, release
            # any committed rows once the transaction finishes so capacity is never leaked.
            if reserve_budget:
                def _refund_late_reservation(fut: asyncio.Future[Any]) -> None:
                    if fut.cancelled() or fut.exception() is not None:
                        return
                    late_res, _ = fut.result()
                    if late_res.reserved_usage_ids:
                        self._track_bg_task(self._release_budget_usage_with_retry(late_res.reserved_usage_ids))

                ledger_task.add_done_callback(_refund_late_reservation)
            raise

        # Close the event-loop yield window: if a deferred settlement arrived while the
        # admission transaction ran, flush it and re-verify budgets atomically before allowing.
        if (
            usage_check
            and (res.reserved_usage_ids or res.decision in ("allow", "allow_and_notify"))
            and self._pending_settlements_present()
        ):
            for _ in range(3):
                if not self._pending_settlements_present():
                    break
                try:
                    await self.flush_pending_budget_settlements(raise_on_error=True)
                except BaseException:
                    if res.reserved_usage_ids:
                        refund_task = self._track_bg_task(
                            self._release_budget_usage_with_retry(res.reserved_usage_ids)
                        )
                        try:
                            await asyncio.shield(refund_task)
                        except BaseException:  # noqa: BLE001 - refund stays tracked for aclose()
                            pass
                    raise
                recheck_usage = {dim: 0.0 for dim in usage_check} if res.reserved_usage_ids else usage_check

                def _recheck_eval(conn: sqlite3.Connection) -> EvaluationResult | None:
                    now_r = self._clock()
                    hit = self._check_budgets_conn(
                        conn,
                        channel_slug=channel_slug,
                        platform=platform,
                        chat_type=chat_type,
                        actor_key=actor_key,
                        extra_actor_keys=extra_actor_keys,
                        proposed_usage=recheck_usage,
                        now=now_r,
                    )
                    if hit is None:
                        return None
                    if res.reserved_usage_ids:
                        ph = ",".join("?" for _ in res.reserved_usage_ids)
                        conn.execute(
                            f"DELETE FROM budget_usage_ledger WHERE id IN ({ph})",
                            tuple(res.reserved_usage_ids),
                        )
                    conn.execute(
                        "INSERT INTO governance_audit "
                        "(ts, actor_channel_slug, actor_trust_tier, action_kind, target_scope, "
                        "evidence_ref, evidence_excerpt, decision, ok, reason, detail_json) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, 'budget_exceeded', 0, ?, ?)",
                        (
                            now_r,
                            str(channel_slug or ""),
                            str(trust_tier or "T2"),
                            clean_action,
                            str(channel_slug or ""),
                            str(evidence_ref or ""),
                            str(evidence_excerpt or "")[:200],
                            hit.reason,
                            json.dumps(
                                {
                                    "budget_rule_id": hit.budget_rule_id,
                                    "budget_scope_key": hit.budget_scope_key,
                                },
                                ensure_ascii=False,
                            ),
                        ),
                    )
                    return hit

                try:
                    post_hit = await self._ledger.run(_recheck_eval)
                except BaseException:
                    if res.reserved_usage_ids:
                        self._track_bg_task(self._release_budget_usage_with_retry(res.reserved_usage_ids))
                    raise
                if post_hit is not None:
                    return post_hit
            else:
                if self._pending_settlements_present():
                    if res.reserved_usage_ids:
                        self._track_bg_task(self._release_budget_usage_with_retry(res.reserved_usage_ids))
                    raise sqlite3.OperationalError("pending_budget_settlements_unflushed")

        if res.notify:
            try:
                await _invoke_hook(
                    self._on_owner_notify,
                    {
                        "kind": "allow_and_notify",
                        "action_kind": clean_action,
                        "channel_slug": channel_slug,
                        "platform": platform,
                        "chat_type": chat_type,
                        "policy_id": res.policy_id,
                        "evidence_ref": evidence_ref,
                        "evidence_excerpt": evidence_excerpt,
                        "ts": tx_now,
                    },
                    "on_owner_notify",
                )
            except BaseException:
                # Caller never received reserved_usage_ids, so refund before propagating cancellation/error.
                if res.reserved_usage_ids:
                    refund_task = self._track_bg_task(
                        self._release_budget_usage_with_retry(res.reserved_usage_ids)
                    )
                    try:
                        await asyncio.shield(refund_task)
                    except BaseException:  # noqa: BLE001 - refund stays tracked for aclose()
                        pass
                raise
        return res

    @staticmethod
    def _insert_budget_usage_conn(
        conn: sqlite3.Connection,
        *,
        channel_slug: str,
        platform: str = "",
        chat_type: str = "",
        actor_key: str,
        extra_actor_keys: Sequence[str] = (),
        proposed_usage: dict[str, float],
        now: float,
        reference_id: str,
    ) -> tuple[int, ...]:
        clean_plat = str(platform or "").strip().lower()
        clean_chat = str(chat_type or "").strip().lower()
        primary_actor = _canonical_actor_key(actor_key)
        mirror_actors = [
            ak
            for ak in dict.fromkeys(_canonical_actor_key(a) for a in extra_actor_keys)
            if ak and ak != primary_actor
        ]
        row_ids: list[int] = []
        for raw_dim, raw_amount in proposed_usage.items():
            clean_dim = str(raw_dim or "").strip().lower()
            if clean_dim not in BUDGET_DIMENSIONS:
                raise ValueError("invalid_budget_dimension")
            val = float(raw_amount)
            if not math.isfinite(val) or val < 0.0:
                raise ValueError("invalid_usage_amount")
            cur = conn.execute(
                "INSERT INTO budget_usage_ledger "
                "(rule_id, scope_key, platform, chat_type, actor_key, dimension, amount, recorded_at, reference_id) "
                "VALUES ('', ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    str(channel_slug or "global"),
                    clean_plat,
                    clean_chat,
                    primary_actor,
                    clean_dim,
                    val,
                    now,
                    str(reference_id or ""),
                ),
            )
            row_ids.append(int(cur.lastrowid))
            for mirror_ak in mirror_actors:
                mcur = conn.execute(
                    "INSERT INTO budget_usage_ledger "
                    "(rule_id, scope_key, platform, chat_type, actor_key, dimension, amount, recorded_at, reference_id) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        _ACTOR_MIRROR_RULE_ID,
                        str(channel_slug or "global"),
                        clean_plat,
                        clean_chat,
                        mirror_ak,
                        clean_dim,
                        val,
                        now,
                        str(reference_id or ""),
                    ),
                )
                row_ids.append(int(mcur.lastrowid))
        return tuple(row_ids)

    def _check_budgets_conn(
        self,
        conn: sqlite3.Connection,
        *,
        channel_slug: str,
        platform: str,
        chat_type: str,
        actor_key: str,
        extra_actor_keys: Sequence[str] = (),
        proposed_usage: dict[str, float],
        now: float,
    ) -> EvaluationResult | None:
        dim_to_limit_key = {
            "tokens": "channel_daily_tokens",
            "count": "channel_daily_count",
            "duration": "channel_daily_duration_seconds",
        }
        norm_usage = _normalize_proposed_usage(proposed_usage)
        actor_set = {
            _canonical_actor_key(a)
            for a in (actor_key, *extra_actor_keys)
            if _canonical_actor_key(a)
        }
        rules = conn.execute(
            "SELECT id, scope_kind, scope_value, actor_key, dimension, period, limit_value "
            "FROM budget_rules WHERE enabled = 1"
        ).fetchall()
        for r in rules:
            dim = str(r["dimension"])
            if dim not in norm_usage:
                continue
            if not self._scope_matches(
                str(r["scope_kind"]),
                str(r["scope_value"]),
                channel_slug=channel_slug,
                platform=platform,
                chat_type=chat_type,
            ):
                continue
            rule_scope_kind = str(r["scope_kind"])
            rule_scope_value = str(r["scope_value"])
            rule_actor = _canonical_actor_key(r["actor_key"])
            if rule_actor and rule_actor not in actor_set:
                continue
            win_start = _period_window_start(str(r["period"]), now)
            if rule_scope_kind == "all":
                if rule_actor:
                    a_rows = conn.execute(
                        "SELECT actor_key, amount FROM budget_usage_ledger "
                        "WHERE dimension = ? AND LOWER(actor_key) = ? AND recorded_at >= ?",
                        (dim, rule_actor.lower(), win_start),
                    ).fetchall()
                    used = sum(
                        float(ur["amount"])
                        for ur in a_rows
                        if _canonical_actor_key(ur["actor_key"]) == rule_actor
                    )
                else:
                    used_row = conn.execute(
                        "SELECT COALESCE(SUM(amount), 0.0) AS total FROM budget_usage_ledger "
                        "WHERE dimension = ? AND rule_id != ? AND recorded_at >= ?",
                        (dim, _ACTOR_MIRROR_RULE_ID, win_start),
                    ).fetchone()
                    used = float(used_row["total"]) if used_row is not None and used_row["total"] is not None else 0.0
                budget_scope_key = "global"
                bonus_scopes: tuple[str, ...] = ("global",)
            elif rule_scope_kind == "channel":
                if rule_actor:
                    a_rows = conn.execute(
                        "SELECT actor_key, amount FROM budget_usage_ledger "
                        "WHERE dimension = ? AND scope_key = ? AND LOWER(actor_key) = ? AND recorded_at >= ?",
                        (dim, channel_slug, rule_actor.lower(), win_start),
                    ).fetchall()
                    used = sum(
                        float(ur["amount"])
                        for ur in a_rows
                        if _canonical_actor_key(ur["actor_key"]) == rule_actor
                    )
                else:
                    used_row = conn.execute(
                        "SELECT COALESCE(SUM(amount), 0.0) AS total FROM budget_usage_ledger "
                        "WHERE dimension = ? AND scope_key = ? AND rule_id != ? AND recorded_at >= ?",
                        (dim, channel_slug, _ACTOR_MIRROR_RULE_ID, win_start),
                    ).fetchone()
                    used = float(used_row["total"]) if used_row is not None and used_row["total"] is not None else 0.0
                budget_scope_key = channel_slug
                bonus_scopes = ("global", channel_slug)
            else:
                if rule_actor:
                    u_rows = conn.execute(
                        "SELECT scope_key, platform, chat_type, actor_key, amount FROM budget_usage_ledger "
                        "WHERE dimension = ? AND LOWER(actor_key) = ? AND recorded_at >= ?",
                        (dim, rule_actor.lower(), win_start),
                    ).fetchall()
                    u_rows = [ur for ur in u_rows if _canonical_actor_key(ur["actor_key"]) == rule_actor]
                else:
                    u_rows = conn.execute(
                        "SELECT scope_key, platform, chat_type, amount FROM budget_usage_ledger "
                        "WHERE dimension = ? AND rule_id != ? AND recorded_at >= ?",
                        (dim, _ACTOR_MIRROR_RULE_ID, win_start),
                    ).fetchall()
                target_val = rule_scope_value.lower()

                def _row_matches_shared_rule(ur: sqlite3.Row) -> bool:
                    # Prefer explicit platform/chat_type columns persisted at write time so long
                    # platform names truncated in channel_slug still aggregate accurately; fall
                    # back to slug parsing only for legacy rows with empty metadata columns.
                    row_plat = str(ur["platform"] or "").strip().lower()
                    row_chat = str(ur["chat_type"] or "").strip().lower()
                    if rule_scope_kind == "platform" and row_plat:
                        return row_plat == target_val
                    if rule_scope_kind == "chat_type" and row_chat:
                        return row_chat == target_val
                    return _usage_scope_matches(
                        str(ur["scope_key"]),
                        rule_scope_kind,
                        rule_scope_value,
                        current_slug=channel_slug,
                    )

                used = sum(float(ur["amount"]) for ur in u_rows if _row_matches_shared_rule(ur))
                budget_scope_key = f"{rule_scope_kind}:{rule_scope_value.lower()}"
                bonus_scopes = _limit_bonus_scope_candidates(f"{rule_scope_kind}:{rule_scope_value}")
            # Include active temporary limit bonuses scoped to this rule's coverage.
            limit_key = dim_to_limit_key.get(dim, "")
            bonus = 0.0
            if limit_key:
                b_placeholders = ",".join("?" for _ in bonus_scopes)
                if rule_scope_kind in ("platform", "chat_type"):
                    b_row = conn.execute(
                        f"SELECT COALESCE(SUM(delta), 0.0) AS total FROM limit_bonuses "
                        f"WHERE limit_key = ? AND (scope_key IN ({b_placeholders}) OR LOWER(scope_key) = ?) "
                        f"AND revoked_at IS NULL AND expires_at > ?",
                        (limit_key, *bonus_scopes, budget_scope_key, now),
                    ).fetchone()
                else:
                    b_row = conn.execute(
                        f"SELECT COALESCE(SUM(delta), 0.0) AS total FROM limit_bonuses "
                        f"WHERE limit_key = ? AND scope_key IN ({b_placeholders}) "
                        f"AND revoked_at IS NULL AND expires_at > ?",
                        (limit_key, *bonus_scopes, now),
                    ).fetchone()
                bonus = float(b_row["total"]) if b_row is not None and b_row["total"] is not None else 0.0
                spec = LIMIT_REGISTRY.get(limit_key)
                if spec is not None and spec.max_bonus is not None:
                    bonus = min(bonus, spec.max_bonus)
            effective_cap = max(0.0, float(r["limit_value"]) + bonus)
            delta = float(norm_usage[dim])
            if used + delta > effective_cap:
                return EvaluationResult(
                    decision="budget_exceeded",
                    reason=f"budget_exceeded:{dim}:{used + delta:.2f}>{effective_cap:.2f}",
                    budget_rule_id=str(r["id"]),
                    budget_scope_key=budget_scope_key,
                    hint=(
                        f"Call request_limit_raise(limit_key='{limit_key}', delta=..., "
                        f"scope_key='{budget_scope_key}', reason=...) to request a temporary raise."
                    ),
                )
        return None

    async def _check_budgets(
        self,
        *,
        channel_slug: str,
        platform: str,
        chat_type: str,
        actor_key: str,
        proposed_usage: dict[str, float],
        now: float,
    ) -> EvaluationResult | None:
        return await self._ledger.run(
            lambda conn: self._check_budgets_conn(
                conn,
                channel_slug=channel_slug,
                platform=platform,
                chat_type=chat_type,
                actor_key=actor_key,
                proposed_usage=proposed_usage,
                now=now,
            )
        )

    # ------------------------------------------------------------------
    # Unified Q<id> Single-Use CAS Approval State Machine
    # ------------------------------------------------------------------

    @staticmethod
    def _find_matching_approved_action_conn(
        conn: sqlite3.Connection,
        *,
        clean_slug: str,
        clean_action: str,
        clean_hash: str,
        expected_origin_actors: list[str] | None = None,
    ) -> sqlite3.Row | None:
        rows = conn.execute(
            "SELECT id, approval_id, payload_json FROM owner_effects "
            "WHERE effect_kind = 'action' AND target_key = ? "
            "ORDER BY applied_at ASC, id ASC",
            (clean_slug,),
        ).fetchall()
        for r in rows:
            try:
                payload = json.loads(r["payload_json"] or "{}")
            except Exception:  # noqa: BLE001
                continue
            if not isinstance(payload, dict):
                continue
            if (
                str(payload.get("tool") or "").strip().lower() == clean_action
                and str(payload.get("args_hash") or "").strip() == clean_hash
            ):
                if expected_origin_actors is not None:
                    grant_origins = _canonical_origin_actors(payload.get("origin_actor_keys"))
                    if grant_origins != expected_origin_actors:
                        continue
                return r
        return None

    async def consume_approved_action(
        self,
        *,
        channel_slug: str,
        action_kind: str,
        args_hash: str,
        actor_key: str = "",
        extra_actor_keys: Sequence[str] = (),
        origin_actor_keys: Sequence[str] | None = None,
    ) -> str | None:
        """Atomically consume one approved single-use ``kind='action'`` grant matching ``(channel, tool, args_hash, origin_actor_keys)``."""
        approval_id, _budget_hit, _reserved = await self.consume_approved_action_and_reserve_budget(
            channel_slug=channel_slug,
            action_kind=action_kind,
            args_hash=args_hash,
            actor_key=actor_key,
            extra_actor_keys=extra_actor_keys,
            origin_actor_keys=origin_actor_keys,
        )
        return approval_id

    async def consume_approved_dialogue_messages(
        self,
        *,
        channel_slug: str,
        msg_ids: Sequence[int],
        args_hash: str = "",
        tool_name: str = "dialogue_turn",
    ) -> tuple[str | None, int]:
        """Atomically consume approved ``dialogue_turn`` or ``group_prefilter`` coverage for ``msg_ids``.

        Ensures unapproved messages in the same channel cannot hijack a channel-level grant,
        while preserving remaining approved ``waiting_msg_ids`` when a large approved batch
        is split across multiple sub-turns. Returns ``(approval_id, effect_row_id)``.
        """
        appr_id, eff_id, _budget_hit, _reserved = await self.consume_approved_dialogue_messages_and_reserve_budget(
            channel_slug=channel_slug,
            msg_ids=msg_ids,
            args_hash=args_hash,
            tool_name=tool_name,
        )
        return appr_id, eff_id

    async def consume_approved_dialogue_messages_and_reserve_budget(
        self,
        *,
        channel_slug: str,
        msg_ids: Sequence[int],
        args_hash: str = "",
        tool_name: str = "dialogue_turn",
        platform: str = "",
        chat_type: str = "group",
        actor_key: str = "",
        extra_actor_keys: Sequence[str] = (),
        proposed_usage: dict[str, float] | None = None,
        reference_id: str = "",
    ) -> tuple[str | None, int, EvaluationResult | None, tuple[int, ...]]:
        """Atomically check budgets, consume approved dialogue/prefilter coverage, and reserve usage."""
        clean_slug = str(channel_slug or "").strip()
        clean_tool = str(tool_name or "dialogue_turn").strip().lower()
        req_ids = sorted({int(m) for m in msg_ids if isinstance(m, int) and m > 0})
        if not clean_slug:
            return None, 0, None, ()
        usage_check = _normalize_proposed_usage(proposed_usage)
        ref_id = str(reference_id or clean_tool)
        if usage_check and (
            self._pending_budget_settlements
            or (self._flush_settlements_task is not None and not self._flush_settlements_task.done())
        ):
            await self.flush_pending_budget_settlements(raise_on_error=True)

        def work(conn: sqlite3.Connection) -> tuple[str | None, int, EvaluationResult | None, tuple[int, ...]]:
            now = self._clock()
            rows = conn.execute(
                "SELECT id, approval_id, payload_json FROM owner_effects "
                "WHERE effect_kind = 'action' AND target_key = ? "
                "ORDER BY applied_at ASC, id ASC",
                (clean_slug,),
            ).fetchall()
            matched_row: sqlite3.Row | None = None
            matched_payload: dict[str, Any] | None = None
            matched_remaining: list[int] | None = None
            for r in rows:
                try:
                    payload = json.loads(r["payload_json"] or "{}")
                except Exception:  # noqa: BLE001
                    continue
                if not isinstance(payload, dict):
                    continue
                if str(payload.get("tool") or "").strip().lower() != clean_tool:
                    continue
                raw_waiting = payload.get("waiting_msg_ids")
                grant_ids = {
                    int(m)
                    for m in (raw_waiting if isinstance(raw_waiting, list) else [])
                    if isinstance(m, int) and m > 0
                }
                if req_ids:
                    if not set(req_ids).issubset(grant_ids):
                        continue
                    matched_remaining = sorted(grant_ids - set(req_ids))
                    matched_row = r
                    matched_payload = payload
                    break
                if args_hash and str(payload.get("args_hash") or "").strip() != args_hash:
                    continue
                if grant_ids:
                    continue
                matched_remaining = None
                matched_row = r
                matched_payload = payload
                break
            if matched_row is None or matched_payload is None:
                return None, 0, None, ()
            if usage_check:
                budget_hit = self._check_budgets_conn(
                    conn,
                    channel_slug=clean_slug,
                    platform=platform,
                    chat_type=chat_type,
                    actor_key=actor_key,
                    extra_actor_keys=extra_actor_keys,
                    proposed_usage=usage_check,
                    now=now,
                )
                if budget_hit is not None:
                    return None, 0, budget_hit, ()
            if matched_remaining is not None:
                matched_payload["waiting_msg_ids"] = matched_remaining
                new_kind = "action" if matched_remaining else "action_consumed"
                cur = conn.execute(
                    "UPDATE owner_effects SET effect_kind = ?, payload_json = ? "
                    "WHERE id = ? AND effect_kind = 'action'",
                    (new_kind, json.dumps(matched_payload, ensure_ascii=False), int(matched_row["id"])),
                )
            else:
                cur = conn.execute(
                    "UPDATE owner_effects SET effect_kind = 'action_consumed' "
                    "WHERE id = ? AND effect_kind = 'action'",
                    (int(matched_row["id"]),),
                )
            if cur.rowcount != 1:
                return None, 0, None, ()
            approval_id = str(matched_row["approval_id"])
            reserved_ids: tuple[int, ...] = ()
            if usage_check:
                reserved_ids = self._insert_budget_usage_conn(
                    conn,
                    channel_slug=clean_slug,
                    platform=platform,
                    chat_type=chat_type,
                    actor_key=actor_key,
                    extra_actor_keys=extra_actor_keys,
                    proposed_usage=usage_check,
                    now=now,
                    reference_id=ref_id,
                )
            conn.execute(
                "INSERT INTO governance_audit "
                "(ts, actor_channel_slug, actor_trust_tier, action_kind, target_scope, "
                "evidence_ref, evidence_excerpt, decision, ok, reason, detail_json) "
                "VALUES (?, ?, 'T2', ?, ?, ?, ?, 'allow', 1, 'approved_action_consumed', ?)",
                (
                    now,
                    clean_slug,
                    f"action_consumed:{clean_tool}",
                    clean_slug,
                    approval_id,
                    f"{approval_id}: {clean_tool}"[:200],
                    json.dumps({"approval_id": approval_id, "msg_ids": req_ids}, ensure_ascii=False),
                ),
            )
            return approval_id, int(matched_row["id"]), None, reserved_ids

        consume_task = self._track_bg_task(self._ledger.run(work))
        try:
            appr_id, eff_id, budget_hit, reserved_ids = await asyncio.shield(consume_task)
        except asyncio.CancelledError:
            # If cancelled while the SQLite consume+reserve transaction is in flight and it commits,
            # restore the consumed message IDs and refund any reserved budget rows so neither is leaked.
            def _rollback_late_dialogue_consume(fut: asyncio.Future[Any]) -> None:
                if fut.cancelled() or fut.exception() is not None:
                    return
                late_appr_id, late_eff_id, _late_hit, late_res_ids = fut.result()
                if late_appr_id is not None and late_eff_id > 0:
                    async def _undo_dialogue_consume() -> None:
                        if late_res_ids:
                            await self._release_budget_usage_with_retry(late_res_ids)
                        await self.restore_approved_dialogue_messages(
                            effect_row_id=late_eff_id,
                            msg_ids=req_ids,
                            approval_id=late_appr_id,
                            channel_slug=clean_slug,
                            reason="cancelled_during_consume",
                        )

                    self._track_bg_task(_undo_dialogue_consume())

            consume_task.add_done_callback(_rollback_late_dialogue_consume)
            raise
        if (
            usage_check
            and appr_id is not None
            and budget_hit is None
            and self._pending_settlements_present()
        ):
            async def _undo_dialogue_admission(reason: str) -> None:
                first_err: BaseException | None = None
                if reserved_ids:
                    try:
                        await self._release_budget_usage_with_retry(reserved_ids, raise_on_failure=True)
                    except BaseException as exc:  # noqa: BLE001 - still attempt grant restore before raising
                        first_err = exc
                if eff_id > 0:
                    try:
                        await self.restore_approved_dialogue_messages(
                            effect_row_id=eff_id,
                            msg_ids=req_ids,
                            approval_id=appr_id,
                            channel_slug=clean_slug,
                            reason=reason,
                            raise_on_failure=True,
                        )
                    except BaseException as exc:  # noqa: BLE001
                        if first_err is None:
                            first_err = exc
                if first_err is not None:
                    raise first_err

            for _ in range(3):
                if not self._pending_settlements_present():
                    break
                try:
                    await self.flush_pending_budget_settlements(raise_on_error=True)
                    recheck_usage = {dim: 0.0 for dim in usage_check} if reserved_ids else usage_check
                    post_hit = await self._ledger.run(
                        lambda conn: self._check_budgets_conn(
                            conn,
                            channel_slug=clean_slug,
                            platform=platform,
                            chat_type=chat_type,
                            actor_key=actor_key,
                            extra_actor_keys=extra_actor_keys,
                            proposed_usage=recheck_usage,
                            now=self._clock(),
                        )
                    )
                except BaseException:
                    try:
                        await asyncio.shield(
                            self._track_bg_task(_undo_dialogue_admission("recheck_failed_during_consume"))
                        )
                    except BaseException:  # noqa: BLE001 - preserve original error/cancellation
                        pass
                    raise
                if post_hit is not None:
                    await asyncio.shield(self._track_bg_task(_undo_dialogue_admission("budget_exceeded_post_flush")))
                    return None, 0, post_hit, ()
            else:
                if self._pending_settlements_present():
                    await asyncio.shield(self._track_bg_task(_undo_dialogue_admission("flush_failed_during_consume")))
                    raise sqlite3.OperationalError("pending_budget_settlements_unflushed")
        return appr_id, eff_id, budget_hit, reserved_ids

    async def restore_approved_dialogue_messages(
        self,
        *,
        effect_row_id: int,
        msg_ids: Sequence[int],
        approval_id: str = "",
        channel_slug: str = "",
        reason: str = "pre_execution_retry",
        raise_on_failure: bool = False,
    ) -> None:
        """Restore consumed ``dialogue_turn`` message IDs back into ``owner_effects`` before retry."""
        if effect_row_id <= 0:
            return
        restore_ids = sorted({int(m) for m in msg_ids if isinstance(m, int) and m > 0})

        def work(conn: sqlite3.Connection) -> None:
            now = self._clock()
            row = conn.execute(
                "SELECT id, approval_id, payload_json FROM owner_effects WHERE id = ?",
                (int(effect_row_id),),
            ).fetchone()
            if row is None:
                return
            try:
                payload = json.loads(row["payload_json"] or "{}")
            except Exception:  # noqa: BLE001
                payload = {}
            if not isinstance(payload, dict):
                payload = {}
            existing = {
                int(m)
                for m in (
                    payload.get("waiting_msg_ids")
                    if isinstance(payload.get("waiting_msg_ids"), list)
                    else []
                )
                if isinstance(m, int) and m > 0
            }
            payload["waiting_msg_ids"] = sorted(existing | set(restore_ids))
            conn.execute(
                "UPDATE owner_effects SET effect_kind = 'action', payload_json = ? WHERE id = ?",
                (json.dumps(payload, ensure_ascii=False), int(effect_row_id)),
            )
            if restore_ids:
                # Re-assert dispatch_pending=1 for restored unexecuted messages in case a concurrent
                # inbound TTL sweep cleared them while this grant was briefly action_consumed.
                # Propagate transient lock/busy OperationalErrors so the whole transaction rolls back
                # and retries atomically; skip only when channel_messages table is absent in isolation.
                r_ph = ",".join("?" for _ in restore_ids)
                try:
                    conn.execute(
                        f"UPDATE channel_messages SET dispatch_pending = 1 "
                        f"WHERE id IN ({r_ph}) AND direction = 'in'",
                        tuple(restore_ids),
                    )
                except sqlite3.OperationalError as exc:
                    if "no such table" not in str(exc).lower():
                        raise
            appr = str(approval_id or row["approval_id"] or "")
            conn.execute(
                "INSERT INTO governance_audit "
                "(ts, actor_channel_slug, actor_trust_tier, action_kind, target_scope, "
                "evidence_ref, evidence_excerpt, decision, ok, reason, detail_json) "
                "VALUES (?, ?, 'T0', 'approved_action_compensated', ?, ?, ?, 'restored', 1, ?, ?)",
                (
                    now,
                    str(channel_slug or ""),
                    str(channel_slug or ""),
                    appr,
                    f"{appr}: dialogue_turn restored"[:200],
                    str(reason or "pre_execution_retry"),
                    json.dumps(
                        {"approval_id": appr, "effect_row_id": int(effect_row_id), "msg_ids": restore_ids},
                        ensure_ascii=False,
                    ),
                ),
            )

        for attempt in range(5):
            try:
                await self._ledger.run(work)
                return
            except sqlite3.OperationalError:
                if attempt >= 4:
                    logger.warning(
                        "[Governance] failed to restore consumed dialogue messages %s after retries",
                        approval_id,
                    )
                    if raise_on_failure:
                        raise
                    return
                await asyncio.sleep(0.05 * (2 ** attempt))

    async def consume_approved_action_and_reserve_budget(
        self,
        *,
        channel_slug: str,
        action_kind: str,
        args_hash: str,
        platform: str = "",
        chat_type: str = "group",
        actor_key: str = "",
        extra_actor_keys: Sequence[str] = (),
        origin_actor_keys: Sequence[str] | None = None,
        trust_tier: str = "T2",
        proposed_usage: dict[str, float] | None = None,
        reference_id: str = "",
        evidence_ref: str = "",
        evidence_excerpt: str = "",
    ) -> tuple[str | None, EvaluationResult | None, tuple[int, ...]]:
        """Atomically verify budgets, consume one approved ``kind='action'`` grant, and reserve usage."""
        clean_slug = str(channel_slug or "").strip()
        clean_action = str(action_kind or "").strip().lower()
        clean_hash = str(args_hash or "").strip()
        if not clean_slug or not clean_action or not clean_hash:
            return None, None, ()
        usage_check = _normalize_proposed_usage(proposed_usage)
        ref_id = str(reference_id or clean_action)
        expected_origins = (
            _canonical_origin_actors(list(origin_actor_keys))
            if origin_actor_keys is not None
            else _canonical_origin_actors([actor_key, *extra_actor_keys])
        )
        if usage_check and self._pending_settlements_present():
            await self.flush_pending_budget_settlements(raise_on_error=True)

        def work(conn: sqlite3.Connection) -> tuple[str | None, EvaluationResult | None, tuple[int, ...], int]:
            now = self._clock()
            matched_row = self._find_matching_approved_action_conn(
                conn,
                clean_slug=clean_slug,
                clean_action=clean_action,
                clean_hash=clean_hash,
                expected_origin_actors=expected_origins,
            )
            if matched_row is None:
                return None, None, (), 0
            if usage_check:
                budget_hit = self._check_budgets_conn(
                    conn,
                    channel_slug=clean_slug,
                    platform=platform,
                    chat_type=chat_type,
                    actor_key=actor_key,
                    extra_actor_keys=extra_actor_keys,
                    proposed_usage=usage_check,
                    now=now,
                )
                if budget_hit is not None:
                    # Leave the single-use grant unconsumed when budget is concurrently exhausted.
                    return None, budget_hit, (), 0
            cur = conn.execute(
                "UPDATE owner_effects SET effect_kind = 'action_consumed' "
                "WHERE id = ? AND effect_kind = 'action'",
                (int(matched_row["id"]),),
            )
            if cur.rowcount != 1:
                return None, None, (), 0
            approval_id = str(matched_row["approval_id"])
            conn.execute(
                "INSERT INTO governance_audit "
                "(ts, actor_channel_slug, actor_trust_tier, action_kind, target_scope, "
                "evidence_ref, evidence_excerpt, decision, ok, reason, detail_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, 'allow', 1, 'approved_action_consumed', ?)",
                (
                    now,
                    clean_slug,
                    str(trust_tier or "T2"),
                    f"action_consumed:{clean_action}",
                    clean_slug,
                    approval_id,
                    f"{approval_id}: {clean_action}"[:200],
                    json.dumps({"approval_id": approval_id, "args_hash": clean_hash}),
                ),
            )
            reserved_ids: tuple[int, ...] = ()
            if usage_check:
                reserved_ids = self._insert_budget_usage_conn(
                    conn,
                    channel_slug=clean_slug,
                    platform=platform,
                    chat_type=chat_type,
                    actor_key=actor_key,
                    extra_actor_keys=extra_actor_keys,
                    proposed_usage=usage_check,
                    now=now,
                    reference_id=ref_id,
                )
            return approval_id, None, reserved_ids, int(matched_row["id"])

        consume_task = self._track_bg_task(self._ledger.run(work))
        try:
            approval_id, budget_hit, reserved_ids, effect_row_id = await asyncio.shield(consume_task)
        except asyncio.CancelledError:
            # If cancelled while the SQLite transaction is in flight and it commits, restore
            # the single-use grant and refund the reserved budget rows so neither is leaked.
            def _rollback_late_consume(fut: asyncio.Future[Any]) -> None:
                if fut.cancelled() or fut.exception() is not None:
                    return
                late_appr, _late_hit, late_res_ids, late_effect_id = fut.result()
                if late_appr is not None or late_res_ids:
                    async def _undo() -> None:
                        ids = [int(rid) for rid in late_res_ids if isinstance(rid, int) and rid > 0]

                        def _atomic_compensate(conn: sqlite3.Connection) -> None:
                            comp_now = self._clock()
                            if ids:
                                placeholders = ",".join("?" for _ in ids)
                                conn.execute(
                                    f"DELETE FROM budget_usage_ledger WHERE id IN ({placeholders})",
                                    tuple(ids),
                                )
                            if late_effect_id > 0:
                                conn.execute(
                                    "UPDATE owner_effects SET effect_kind = 'action' "
                                    "WHERE id = ? AND effect_kind = 'action_consumed'",
                                    (late_effect_id,),
                                )
                            conn.execute(
                                "INSERT INTO governance_audit "
                                "(ts, actor_channel_slug, actor_trust_tier, action_kind, target_scope, "
                                "evidence_ref, evidence_excerpt, decision, ok, reason, detail_json) "
                                "VALUES (?, ?, ?, 'approved_action_compensated', ?, ?, ?, 'restored', 1, "
                                "'cancelled_before_execution', ?)",
                                (
                                    comp_now,
                                    clean_slug,
                                    str(trust_tier or "T2"),
                                    clean_slug,
                                    str(late_appr or ""),
                                    f"{late_appr or ''}: {clean_action} restored"[:200],
                                    json.dumps(
                                        {
                                            "approval_id": late_appr,
                                            "effect_row_id": late_effect_id,
                                            "refunded_usage_ids": ids,
                                        },
                                        ensure_ascii=False,
                                    ),
                                ),
                            )

                        for attempt in range(5):
                            try:
                                await self._ledger.run(_atomic_compensate)
                                return
                            except sqlite3.OperationalError:
                                if attempt >= 4:
                                    logger.warning(
                                        "[Governance] failed to compensate cancelled action consume %s after retries",
                                        late_appr,
                                    )
                                    return
                                await asyncio.sleep(0.05 * (2 ** attempt))

                    self._track_bg_task(_undo())

            consume_task.add_done_callback(_rollback_late_consume)
            raise
        if (
            usage_check
            and approval_id is not None
            and budget_hit is None
            and self._pending_settlements_present()
        ):
            async def _undo_action_admission(reason: str) -> None:
                ids = [int(rid) for rid in reserved_ids if isinstance(rid, int) and rid > 0]

                def _comp_work(conn: sqlite3.Connection) -> None:
                    c_now = self._clock()
                    if ids:
                        ph = ",".join("?" for _ in ids)
                        conn.execute(
                            f"DELETE FROM budget_usage_ledger WHERE id IN ({ph})",
                            tuple(ids),
                        )
                    if effect_row_id > 0:
                        conn.execute(
                            "UPDATE owner_effects SET effect_kind = 'action' "
                            "WHERE id = ? AND effect_kind = 'action_consumed'",
                            (effect_row_id,),
                        )
                    conn.execute(
                        "INSERT INTO governance_audit "
                        "(ts, actor_channel_slug, actor_trust_tier, action_kind, target_scope, "
                        "evidence_ref, evidence_excerpt, decision, ok, reason, detail_json) "
                        "VALUES (?, ?, ?, 'approved_action_compensated', ?, ?, ?, 'restored', 1, ?, ?)",
                        (
                            c_now,
                            clean_slug,
                            str(trust_tier or "T2"),
                            clean_slug,
                            str(approval_id or ""),
                            f"{approval_id or ''}: {clean_action} restored"[:200],
                            reason,
                            json.dumps(
                                {
                                    "approval_id": approval_id,
                                    "effect_row_id": effect_row_id,
                                    "refunded_usage_ids": ids,
                                },
                                ensure_ascii=False,
                            ),
                        ),
                    )

                last_comp_exc: sqlite3.OperationalError | None = None
                for attempt in range(5):
                    try:
                        await self._ledger.run(_comp_work)
                        return
                    except sqlite3.OperationalError as exc:
                        last_comp_exc = exc
                        if attempt >= 4:
                            logger.warning(
                                "[Governance] failed to compensate action consume %s "
                                "(effect_row_id=%d, reserved_ids=%s) after retries",
                                approval_id,
                                effect_row_id,
                                ids,
                            )
                            raise
                        await asyncio.sleep(0.05 * (2 ** attempt))
                if last_comp_exc is not None:
                    raise last_comp_exc

            for _ in range(3):
                if not self._pending_settlements_present():
                    break
                try:
                    await self.flush_pending_budget_settlements(raise_on_error=True)
                    recheck_usage = {dim: 0.0 for dim in usage_check} if reserved_ids else usage_check
                    post_hit = await self._ledger.run(
                        lambda conn: self._check_budgets_conn(
                            conn,
                            channel_slug=clean_slug,
                            platform=platform,
                            chat_type=chat_type,
                            actor_key=actor_key,
                            extra_actor_keys=extra_actor_keys,
                            proposed_usage=recheck_usage,
                            now=self._clock(),
                        )
                    )
                except BaseException:
                    try:
                        await asyncio.shield(
                            self._track_bg_task(_undo_action_admission("recheck_failed_during_consume"))
                        )
                    except BaseException:  # noqa: BLE001 - preserve original error/cancellation
                        pass
                    raise
                if post_hit is not None:
                    # Propagate compensation failure so uncompensated grant/reservation loss is never
                    # disguised as a normal budget_exceeded rejection.
                    await asyncio.shield(self._track_bg_task(_undo_action_admission("budget_exceeded_post_flush")))
                    approval_id = None
                    budget_hit = post_hit
                    reserved_ids = ()
                    break
            else:
                if self._pending_settlements_present():
                    await asyncio.shield(self._track_bg_task(_undo_action_admission("flush_failed_during_consume")))
                    raise sqlite3.OperationalError("pending_budget_settlements_unflushed")
        if budget_hit is not None:
            await self.record_audit(
                actor_channel_slug=clean_slug,
                actor_trust_tier=trust_tier,
                action_kind=clean_action,
                target_scope=clean_slug,
                evidence_ref=evidence_ref,
                evidence_excerpt=evidence_excerpt,
                decision="budget_exceeded",
                ok=False,
                reason=budget_hit.reason,
                detail={
                    "budget_rule_id": budget_hit.budget_rule_id,
                    "budget_scope_key": budget_hit.budget_scope_key,
                },
            )
        return approval_id, budget_hit, reserved_ids

    @staticmethod
    def build_desktop_question_row(approval: dict[str, Any]) -> dict[str, Any]:
        """Serialize a pending ``approval_requests`` row into a ``nekopower_question`` card payload."""
        q_id = str(approval["id"])
        kind = str(approval["kind"])
        payload = approval.get("payload") if isinstance(approval.get("payload"), dict) else {}
        ultra_cat = str(approval.get("ultra_high_risk_category") or "")
        reason_text = str(approval.get("reason") or "")
        if kind == "limit_raise" and payload.get("limit_key"):
            lk = str(payload.get("limit_key") or "")
            raw_delta = payload.get("delta")
            unit = str(payload.get("unit") or "").strip()
            delta_str = f"{float(raw_delta):+g}" if isinstance(raw_delta, (int, float)) else str(raw_delta or "")
            unit_part = f" {unit}" if unit else ""
            raw_dur = payload.get("duration_hours")
            dur_str = (
                f"for {float(raw_dur):g}h"
                if isinstance(raw_dur, (int, float)) and not isinstance(raw_dur, bool) and float(raw_dur) > 0
                else "until UTC midnight"
            )
            change_summary = f"{lk} {delta_str}{unit_part} ({dur_str})".strip()
            line = f"{change_summary} — {reason_text}" if reason_text and change_summary not in reason_text else change_summary
        elif kind == "policy_upsert":
            p_mode = str(payload.get("mode") or "").strip() or "allow"
            p_pat = str(payload.get("action_pattern") or "*").strip()
            p_sk = str(payload.get("scope_kind") or "all").strip()
            p_sv = str(payload.get("scope_value") or "").strip()
            p_scope = p_sk if p_sk in ("all", "global") or not p_sv else f"{p_sk}:{p_sv}"
            p_id = str(payload.get("policy_id") or "").strip()
            p_id_part = f" [overwrite {p_id}]" if p_id else ""
            p_exp = payload.get("expires_at")
            p_exp_part = ""
            if isinstance(p_exp, (int, float)) and not isinstance(p_exp, bool) and math.isfinite(float(p_exp)) and float(p_exp) > 0:
                try:
                    p_exp_part = (
                        f" (expires {datetime.fromtimestamp(float(p_exp), tz=timezone.utc).strftime('%Y-%m-%d %H:%M UTC')})"
                    )
                except (OverflowError, OSError, ValueError):
                    p_exp_part = ""
            change_summary = f"policy {p_mode} '{p_pat}' on {p_scope}{p_id_part}{p_exp_part}".strip()
            line = f"{change_summary} — {reason_text}" if reason_text and change_summary not in reason_text else change_summary
        elif kind == "budget_upsert":
            b_dim = str(payload.get("dimension") or "").strip()
            b_per = str(payload.get("period") or "").strip()
            raw_lim = payload.get("limit_value")
            b_lim = (
                f"{float(raw_lim):g}"
                if isinstance(raw_lim, (int, float)) and not isinstance(raw_lim, bool)
                else str(raw_lim or "")
            )
            b_sk = str(payload.get("scope_kind") or "all").strip()
            b_sv = str(payload.get("scope_value") or "").strip()
            b_scope = b_sk if b_sk in ("all", "global") or not b_sv else f"{b_sk}:{b_sv}"
            b_actor = str(payload.get("actor_key") or "").strip()
            b_actor_part = f" actor={b_actor}" if b_actor else ""
            b_id = str(payload.get("rule_id") or "").strip()
            b_id_part = f" [overwrite {b_id}]" if b_id else ""
            change_summary = f"budget {b_dim}/{b_per}={b_lim} on {b_scope}{b_actor_part}{b_id_part}".strip()
            line = f"{change_summary} — {reason_text}" if reason_text and change_summary not in reason_text else change_summary
        elif kind == "action" and payload.get("args_summary"):
            tool_label = str(payload.get("tool") or approval.get("action_kind") or q_id)
            summary_text = str(payload.get("args_summary") or "").strip()
            change_summary = f"{tool_label}: {summary_text}" if summary_text else tool_label
            line = f"{change_summary} — {reason_text}" if reason_text and summary_text not in reason_text else (reason_text or change_summary)
        else:
            line = str(reason_text or approval.get("action_kind") or q_id)
        return {
            "task_id": f"{APPROVAL_TASK_PREFIX}{q_id}",
            "title": str(approval.get("action_kind") or kind),
            "lanlan_name": str(approval.get("lanlan_name") or ""),
            "route": "messenger_governance",
            "question": {
                "id": q_id,
                "kind": "permission",
                "domain": "messenger_governance",
                "category": ultra_cat or kind,
                "options": ["once", "deny"],
                "line": line,
                "detail": {
                    "approval_id": q_id,
                    "approval_kind": kind,
                    "action_kind": str(approval.get("action_kind") or ""),
                    "target_scope": str(approval.get("target_scope") or ""),
                    "requester_channel_slug": str(approval.get("requester_channel_slug") or ""),
                    "ultra_high_risk_category": ultra_cat,
                    "desktop_only": bool(approval.get("desktop_only", False)),
                    "reason": str(approval.get("reason") or ""),
                    "evidence_ref": str(approval.get("evidence_ref") or ""),
                    "evidence_excerpt": str(approval.get("evidence_excerpt") or ""),
                    "expires_at": approval.get("expires_at"),
                    **payload,
                },
            },
        }

    async def create_approval(
        self,
        *,
        kind: str,
        lanlan_name: str = "",
        requester_channel_slug: str = "",
        requester_session_id: str = "",
        action_kind: str = "",
        target_scope: str = "global",
        ultra_high_risk_category: str = "",
        payload: dict[str, Any] | None = None,
        reason: str = "",
        evidence_ref: str = "",
        evidence_excerpt: str = "",
        ttl_seconds: float | None = None,
        desktop_only: bool = False,
        dedup_pending: bool = False,
        enforce_rate_limit: bool = True,
    ) -> dict[str, Any]:
        """Register a single-use ``Q<id>`` approval request and push to desktop + bound owner DMs."""
        clean_kind = str(kind or "action").strip().lower()
        if clean_kind not in APPROVAL_KINDS:
            raise ValueError(f"invalid_approval_kind:{clean_kind}")
        clean_action = str(action_kind or clean_kind).strip().lower()
        clean_cat = str(ultra_high_risk_category or "").strip().lower()
        # Confirmation 1A: models can NEVER request a remote-unlock via an approval card.
        if clean_action == "remote_unlock" or (
            isinstance(payload, dict) and payload.get("request_remote_unlock") is True
        ):
            await self.record_audit(
                actor_channel_slug=requester_channel_slug,
                actor_trust_tier="T2",
                action_kind="remote_unlock",
                target_scope=clean_cat or target_scope,
                evidence_ref=evidence_ref,
                evidence_excerpt=evidence_excerpt,
                decision="deny",
                ok=False,
                reason="remote_unlock_settings_only",
            )
            raise PermissionError("remote_unlock_settings_only")
        if clean_cat and clean_cat not in ULTRA_HIGH_RISK_CATEGORY_SET:
            raise ValueError(f"unknown_ultra_high_risk_category:{clean_cat}")

        forced_desktop_only = bool(desktop_only or clean_kind == "desktop_governance")
        effective_desktop_only = forced_desktop_only or (
            bool(clean_cat) and not await self.is_remote_unlocked(clean_cat)
        )

        q_id = f"Q{secrets.token_hex(4)}"
        ttl = float(settings.MESSENGER_APPROVAL_TTL_SECONDS) if ttl_seconds is None else max(60.0, float(ttl_seconds))
        clean_payload = {k: v for k, v in (payload or {}).items() if k != "_desktop_only"}
        if forced_desktop_only:
            clean_payload["_desktop_only"] = True
        payload_json = json.dumps(clean_payload, ensure_ascii=False)
        clean_reason = str(reason or "").strip()[:300]
        clean_requester = str(requester_channel_slug or "").strip()
        rate_cap = max(1, int(settings.MESSENGER_APPROVAL_REQUESTS_PER_CHANNEL_HOUR))

        def work(conn: sqlite3.Connection) -> tuple[dict[str, Any] | None, bool, str]:
            now = self._clock()
            expires_at = now + ttl
            clean_target_scope = str(target_scope or "global")
            if dedup_pending and clean_requester:
                existing_rows = conn.execute(
                    "SELECT * FROM approval_requests "
                    "WHERE requester_channel_slug = ? AND kind = ? AND action_kind = ? "
                    "AND target_scope = ? AND status = 'pending' AND expires_at > ? "
                    "ORDER BY created_at DESC",
                    (clean_requester, clean_kind, clean_action, clean_target_scope, now),
                ).fetchall()
                req_sig = _approval_dedup_signature(clean_kind, clean_payload)
                for existing_row in existing_rows:
                    item = self._row_to_approval(existing_row, now=now)
                    if not isinstance(item.get("payload"), dict):
                        continue
                    if _approval_dedup_signature(clean_kind, item["payload"]) != req_sig:
                        continue
                    item["desktop_only"] = bool(
                        item["kind"] == "desktop_governance"
                        or item["payload"].get("_desktop_only") is True
                        or effective_desktop_only
                    )
                    item["deduped"] = True
                    return item, True, ""
            if enforce_rate_limit and clean_requester and not clean_requester.startswith("desktop:"):
                cnt_row = conn.execute(
                    "SELECT COUNT(*) AS cnt FROM approval_requests "
                    "WHERE requester_channel_slug = ? AND created_at >= ?",
                    (clean_requester, now - 3600.0),
                ).fetchone()
                recent_count = int(cnt_row["cnt"]) if cnt_row is not None else 0
                if recent_count >= rate_cap:
                    return None, False, "approval_rate_limited"
            conn.execute(
                "INSERT INTO approval_requests "
                "(id, kind, lanlan_name, requester_channel_slug, requester_session_id, "
                "action_kind, target_scope, ultra_high_risk_category, payload_json, reason, "
                "evidence_ref, evidence_excerpt, status, created_at, expires_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)",
                (
                    q_id,
                    clean_kind,
                    str(lanlan_name or ""),
                    clean_requester,
                    str(requester_session_id or ""),
                    clean_action,
                    str(target_scope or "global"),
                    clean_cat,
                    payload_json,
                    clean_reason,
                    str(evidence_ref or ""),
                    str(evidence_excerpt or "")[:200],
                    now,
                    expires_at,
                ),
            )
            conn.execute(
                "INSERT INTO governance_audit "
                "(ts, actor_channel_slug, actor_trust_tier, action_kind, target_scope, "
                "evidence_ref, evidence_excerpt, decision, ok, reason, detail_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', 1, ?, ?)",
                (
                    now,
                    clean_requester,
                    "T0" if clean_kind == "desktop_governance" else "T2",
                    f"approval_created:{clean_action}",
                    str(target_scope or "global"),
                    str(evidence_ref or ""),
                    str(evidence_excerpt or "")[:200],
                    clean_reason,
                    json.dumps({"approval_id": q_id, "desktop_only": effective_desktop_only}, ensure_ascii=False),
                ),
            )
            return (
                {
                    "id": q_id,
                    "kind": clean_kind,
                    "lanlan_name": str(lanlan_name or ""),
                    "requester_channel_slug": clean_requester,
                    "requester_session_id": str(requester_session_id or ""),
                    "action_kind": clean_action,
                    "target_scope": str(target_scope or "global"),
                    "ultra_high_risk_category": clean_cat,
                    "desktop_only": effective_desktop_only,
                    "payload": clean_payload,
                    "reason": clean_reason,
                    "evidence_ref": str(evidence_ref or ""),
                    "evidence_excerpt": str(evidence_excerpt or "")[:200],
                    "status": "pending",
                    "created_at": now,
                    "expires_at": expires_at,
                },
                False,
                "",
            )

        async def _dispatch_opened(item: dict[str, Any]) -> None:
            card = self.build_desktop_question_row(item)
            await _invoke_hook(self._on_approval_opened, card, "on_approval_opened")
            await _invoke_hook(
                self._on_owner_notify,
                {"kind": "approval_requested", "approval": item},
                "on_owner_notify",
            )

        create_task = self._track_bg_task(self._ledger.run(work))
        try:
            approval, was_deduped, err_reason = await asyncio.shield(create_task)
        except asyncio.CancelledError:
            # If cancelled while the SQLite insert is in flight and it commits a new card,
            # still deliver desktop + owner-DM notifications once the write settles.
            def _on_late_create(fut: asyncio.Future[Any]) -> None:
                if fut.cancelled() or fut.exception() is not None:
                    return
                late_appr, late_deduped, _late_err = fut.result()
                if late_appr is not None and not late_deduped:
                    self._track_bg_task(_dispatch_opened(late_appr))

            create_task.add_done_callback(_on_late_create)
            raise
        if approval is None:
            await self.record_audit(
                actor_channel_slug=clean_requester,
                actor_trust_tier="T2",
                action_kind=f"approval_created:{clean_action}",
                target_scope=target_scope,
                evidence_ref=evidence_ref,
                evidence_excerpt=evidence_excerpt,
                decision="deny",
                ok=False,
                reason=err_reason or "approval_rejected",
            )
            raise ValueError(err_reason or "approval_rejected")
        if was_deduped:
            return approval
        hook_task = self._track_bg_task(_dispatch_opened(approval))
        await asyncio.shield(hook_task)
        return approval

    async def request_limit_raise(
        self,
        *,
        limit_key: str,
        delta: float,
        scope_key: str = "global",
        duration_hours: float | None = None,
        reason: str = "",
        lanlan_name: str = "",
        requester_channel_slug: str = "",
        requester_session_id: str = "",
        evidence_ref: str = "",
        evidence_excerpt: str = "",
        origin_actor_keys: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        """Request a temporary numeric limit raise as a single-use ``Q<id>`` approval card."""
        clean_key = str(limit_key or "").strip()
        if clean_key in NON_RAISABLE_LIMITS:
            await self.record_audit(
                actor_channel_slug=requester_channel_slug,
                actor_trust_tier="T2",
                action_kind="limit_raise_request",
                target_scope=clean_key,
                evidence_ref=evidence_ref,
                evidence_excerpt=evidence_excerpt,
                decision="deny",
                ok=False,
                reason=f"limit_not_raisable:{clean_key}",
            )
            raise ValueError(f"limit_not_raisable:{clean_key}")
        spec = LIMIT_REGISTRY.get(clean_key)
        if spec is None:
            raise ValueError(f"unknown_limit_key:{clean_key}")
        num_delta = float(delta)
        if not math.isfinite(num_delta) or num_delta == 0.0:
            raise ValueError("invalid_limit_delta")
        if duration_hours is not None:
            hours = float(duration_hours)
            if not math.isfinite(hours) or hours <= 0.0 or hours > 720.0:
                raise ValueError("invalid_duration_hours")
        else:
            hours = None
        clean_scope = _limit_scope_for(spec, scope_key)
        raw_total, active_bonus, current_effective = await self._effective_limit_parts(clean_key, clean_scope)
        if spec.max_bonus is not None and num_delta > 0.0 and (active_bonus + num_delta) > spec.max_bonus:
            raise ValueError(f"limit_bonus_exceeds_max_bonus:{spec.max_bonus:g}")
        base_cap = raw_total - active_bonus
        proposed_effective = self._clamp_limit_value(spec, raw_total + num_delta, base_value=base_cap)
        clean_origins = list(dict.fromkeys(str(a).strip() for a in (origin_actor_keys or ()) if str(a).strip()))
        req_payload: dict[str, Any] = {
            "limit_key": clean_key,
            "delta": num_delta,
            "scope_key": clean_scope,
            "duration_hours": hours,
            "unit": spec.unit,
            "current_effective": current_effective,
            "proposed_effective": proposed_effective,
        }
        if clean_origins:
            req_payload["origin_actor_keys"] = clean_origins
        return await self.create_approval(
            kind="limit_raise",
            lanlan_name=lanlan_name,
            requester_channel_slug=requester_channel_slug,
            requester_session_id=requester_session_id,
            action_kind=f"limit_raise:{clean_key}",
            target_scope=clean_scope,
            payload=req_payload,
            reason=reason or f"Raise {clean_key} by {num_delta:g} {spec.unit}",
            evidence_ref=evidence_ref,
            evidence_excerpt=evidence_excerpt,
            dedup_pending=True,
        )

    async def get_approval(self, approval_id: str) -> dict[str, Any] | None:
        """Fetch one ``Q<id>`` approval record by ID with computed ``desktop_only`` flag."""
        q_id = normalize_approval_id(approval_id)
        if not q_id:
            return None
        now = self._clock()

        def work(conn: sqlite3.Connection) -> dict[str, Any] | None:
            r = conn.execute(
                "SELECT * FROM approval_requests WHERE id = ?",
                (q_id,),
            ).fetchone()
            if r is None:
                return None
            item = self._row_to_approval(r, now=now)
            if not isinstance(item.get("payload"), dict):
                logger.warning(
                    "[Governance] approval row %s has non-object payload; forcing desktop_only",
                    item.get("id", ""),
                )
                item["payload"] = {}
                item["desktop_only"] = True
                return item
            cat = item["ultra_high_risk_category"]
            cat_unlocked = False
            if cat:
                u = conn.execute(
                    "SELECT 1 FROM remote_unlocks WHERE category = ? AND expires_at > ?",
                    (cat, now),
                ).fetchone()
                cat_unlocked = u is not None
            item["desktop_only"] = bool(
                item["kind"] == "desktop_governance"
                or item["payload"].get("_desktop_only") is True
                or (cat and not cat_unlocked)
            )
            return item

        return await self._ledger.run(work)

    @staticmethod
    def _row_to_approval(r: sqlite3.Row, *, now: float) -> dict[str, Any]:
        raw_payload = r["payload_json"]
        if isinstance(raw_payload, str) and raw_payload.strip():
            try:
                payload: Any = json.loads(raw_payload)
            except Exception:  # noqa: BLE001
                payload = None
        else:
            payload = None
        status = str(r["status"])
        expires_at = float(r["expires_at"])
        if status == "pending" and expires_at <= now:
            status = "expired"
        return {
            "id": str(r["id"]),
            "kind": str(r["kind"]),
            "lanlan_name": str(r["lanlan_name"]),
            "requester_channel_slug": str(r["requester_channel_slug"]),
            "requester_session_id": str(r["requester_session_id"]),
            "action_kind": str(r["action_kind"]),
            "target_scope": str(r["target_scope"]),
            "ultra_high_risk_category": str(r["ultra_high_risk_category"]),
            "payload": payload,
            "reason": str(r["reason"]),
            "evidence_ref": str(r["evidence_ref"]),
            "evidence_excerpt": str(r["evidence_excerpt"]),
            "status": status,
            "decision": str(r["decision"]),
            "decision_note": str(r["decision_note"]),
            "decided_by": str(r["decided_by"]),
            "decided_evidence_ref": str(r["decided_evidence_ref"]),
            "created_at": float(r["created_at"]),
            "expires_at": expires_at,
            "decided_at": float(r["decided_at"]) if r["decided_at"] is not None else None,
        }

    async def expire_stale_approvals(self) -> list[dict[str, Any]]:
        """Transition overdue pending ``Q<id>`` approvals to ``expired``, audit, and broadcast close."""
        now = self._clock()

        def work(conn: sqlite3.Connection) -> list[dict[str, Any]]:
            rows = conn.execute(
                "SELECT * FROM approval_requests WHERE status = 'pending' AND expires_at <= ?",
                (now,),
            ).fetchall()
            if not rows:
                return []
            ids = [str(r["id"]) for r in rows]
            placeholders = ",".join("?" for _ in ids)
            conn.execute(
                f"UPDATE approval_requests SET status = 'expired', decision = 'expired', "
                f"decided_by = 'system_ttl', decided_at = ? "
                f"WHERE id IN ({placeholders}) AND status = 'pending'",
                (now, *ids),
            )
            expired_items = []
            for r in rows:
                item = self._row_to_approval(r, now=now)
                if not isinstance(item.get("payload"), dict):
                    item["payload"] = {}
                expired_items.append(item)
            for item in expired_items:
                conn.execute(
                    "INSERT INTO governance_audit "
                    "(ts, actor_channel_slug, actor_trust_tier, action_kind, target_scope, "
                    "evidence_ref, evidence_excerpt, decision, ok, reason, detail_json) "
                    "VALUES (?, 'system:ttl', 'T0', ?, ?, ?, ?, 'expired', 0, 'approval_ttl_expired', ?)",
                    (
                        now,
                        f"approval_expired:{item['action_kind']}",
                        str(item["target_scope"] or ""),
                        str(item["evidence_ref"] or ""),
                        str(item["evidence_excerpt"] or "")[:200],
                        json.dumps({"approval_id": item["id"]}, ensure_ascii=False),
                    ),
                )
            return expired_items

        async def _dispatch_expired(items: list[dict[str, Any]]) -> None:
            for item in items:
                await _invoke_hook(self._on_approval_closed, item, "on_approval_closed")
                if str(item.get("action_kind") or "").strip().lower() in ("dialogue_turn", "group_prefilter"):
                    # Release waiting_msg_ids from _scheduled_msg_ids and dispatch_pending so
                    # expired unapproved dialogue batches are never stranded in memory.
                    await _invoke_hook(self._on_requester_wake, item, "on_requester_wake")

        expire_task = self._track_bg_task(self._ledger.run(work))
        try:
            expired = await asyncio.shield(expire_task)
        except asyncio.CancelledError:
            def _on_late_expire(fut: asyncio.Future[Any]) -> None:
                if fut.cancelled() or fut.exception() is not None:
                    return
                late_items = fut.result()
                if late_items:
                    self._track_bg_task(_dispatch_expired(late_items))

            expire_task.add_done_callback(_on_late_expire)
            raise
        if expired:
            hook_task = self._track_bg_task(_dispatch_expired(expired))
            await asyncio.shield(hook_task)
        return expired

    async def list_approvals(self, *, status: str | None = None, limit: int | None = 50) -> list[dict[str, Any]]:
        """List approval requests (expiring overdue pending ones first). Pass ``limit=None`` for all rows."""
        await self.expire_stale_approvals()
        now = self._clock()
        capped = max(1, min(int(limit), 200)) if limit is not None else None
        unlocked_set = {u["category"] for u in await self.list_remote_unlocks() if u["unlocked"]}

        def work(conn: sqlite3.Connection) -> list[dict[str, Any]]:
            if status == "pending":
                sql = "SELECT * FROM approval_requests WHERE status = 'pending' AND expires_at > ? ORDER BY created_at ASC"
                params: tuple[Any, ...] = (now,)
            elif status:
                sql = "SELECT * FROM approval_requests WHERE status = ? ORDER BY created_at ASC"
                params = (status,)
            else:
                sql = "SELECT * FROM approval_requests ORDER BY created_at DESC"
                params = ()
            cursor = conn.execute(sql, params)
            out: list[dict[str, Any]] = []
            for r in cursor:
                item = self._row_to_approval(r, now=now)
                if not isinstance(item.get("payload"), dict):
                    logger.warning(
                        "[Governance] skipped approval row %s with non-object payload",
                        item.get("id", ""),
                    )
                    continue
                cat = item["ultra_high_risk_category"]
                item["desktop_only"] = bool(
                    item["kind"] == "desktop_governance"
                    or item["payload"].get("_desktop_only") is True
                    or (cat and cat not in unlocked_set)
                )
                out.append(item)
                if capped is not None and len(out) >= capped:
                    break
            return out

        return await self._ledger.run(work)

    async def list_pending_question_rows(self) -> list[dict[str, Any]]:
        """Return all non-expired pending ``Q<id>`` approvals formatted for ``GET /console/questions``."""
        pending = await self.list_approvals(status="pending", limit=None)
        rows: list[dict[str, Any]] = []
        for item in pending:
            try:
                rows.append(self.build_desktop_question_row(item))
            except Exception as exc:  # noqa: BLE001 - isolate one corrupt approval row from blocking others
                logger.warning(
                    "[Governance] skipped malformed pending approval card %s (exc_type=%s)",
                    item.get("id", ""),
                    type(exc).__name__,
                )
        return rows

    async def resolve_approval_desktop(
        self,
        approval_id: str,
        choice: str,
        *,
        note: str = "",
        decided_by: str = "desktop_ui",
        raise_on_validation_conflict: bool = False,
    ) -> dict[str, Any] | None:
        """Resolve a pending ``Q<id>`` from local desktop UI / chat card / HUD via single-use SQLite CAS."""
        q_id = normalize_approval_id(approval_id)
        if not q_id:
            return None
        norm_choice = str(choice or "").strip().lower()
        if norm_choice in ("once", "allow", "approve", "approved", "yes", "session", "always"):
            decision = "approved"
        elif norm_choice in ("deny", "denied", "reject", "rejected", "no"):
            decision = "denied"
        else:
            raise ValueError(f"invalid_approval_choice:{choice}")
        return await self._commit_approval_cas(
            q_id=q_id,
            decision=decision,
            note=str(note or "").strip()[:300],
            decided_by=decided_by,
            decided_trust_tier="T0",
            decided_channel_slug="desktop:ui",
            decided_evidence_ref="desktop_ui",
            decided_evidence_excerpt=format_evidence_excerpt("desktop_ui", note or decision),
            is_remote=False,
            raise_on_validation_conflict=raise_on_validation_conflict,
        )

    async def resolve_approval_from_owner_dm(
        self,
        approval_id: str,
        *,
        evidence_ref: str,
        channel_slug: str,
        decision: str = "approved",
        note: str = "",
    ) -> dict[str, Any]:
        """Resolve a pending ``Q<id>`` from a bound owner DM using formal ``M<id>`` evidence + CAS."""
        q_id = normalize_approval_id(approval_id)
        if not q_id:
            return {"ok": False, "reason": "invalid_approval_id"}
        norm_dec = "approved" if str(decision or "").strip().lower() in ("approve", "approved", "allow", "yes", "once") else "denied"
        ev = await self.verify_evidence(
            evidence_ref=evidence_ref,
            caller_channel_slug=channel_slug,
            action_kind=f"approval_remote_{norm_dec}",
            target_scope=q_id,
            require_non_negated=(norm_dec == "approved"),
            require_owner_dm=True,
            required_target_id=q_id,
            disallow_reuse=True,
        )
        if not ev.ok:
            return {"ok": False, "reason": ev.reason, "evidence_ref": ev.ref}

        existing = await self.get_approval(q_id)
        if existing is None or existing["status"] != "pending":
            await self.record_audit(
                actor_channel_slug=channel_slug,
                actor_trust_tier="T1",
                action_kind=f"approval_remote_{norm_dec}",
                target_scope=q_id,
                evidence_ref=ev.ref,
                evidence_excerpt=ev.excerpt,
                decision="not_pending",
                ok=False,
                reason="approval_not_pending",
            )
            return {"ok": False, "reason": "approval_not_pending"}

        # Track B desktop governance confirmation cards (including downgraded policy/budget/limit mutations) are desktop-only.
        if (
            existing["kind"] == "desktop_governance"
            or (isinstance(existing.get("payload"), dict) and existing["payload"].get("_desktop_only") is True)
        ) and norm_dec == "approved":
            await self.record_audit(
                actor_channel_slug=channel_slug,
                actor_trust_tier="T1",
                action_kind="approval_remote_approved",
                target_scope=q_id,
                evidence_ref=ev.ref,
                evidence_excerpt=ev.excerpt,
                decision="deny",
                ok=False,
                reason="desktop_governance_desktop_only",
            )
            return {"ok": False, "reason": "desktop_governance_desktop_only"}

        # Confirmation 1A: 12 ultra-high-risk categories require an active Settings remote unlock.
        cat = existing["ultra_high_risk_category"]
        if cat and norm_dec == "approved":
            if not await self.is_remote_unlocked(cat):
                await self.record_audit(
                    actor_channel_slug=channel_slug,
                    actor_trust_tier="T1",
                    action_kind="approval_remote_approved",
                    target_scope=q_id,
                    evidence_ref=ev.ref,
                    evidence_excerpt=ev.excerpt,
                    decision="deny",
                    ok=False,
                    reason="ultra_high_risk_desktop_only",
                    detail={"category": cat},
                )
                return {"ok": False, "reason": "ultra_high_risk_desktop_only", "category": cat}

        try:
            committed = await self._commit_approval_cas(
                q_id=q_id,
                decision=norm_dec,
                note=str(note or ev.text).strip()[:300],
                decided_by=f"owner_dm:{channel_slug}",
                decided_trust_tier="T1",
                decided_channel_slug=channel_slug,
                decided_evidence_ref=ev.ref,
                decided_evidence_excerpt=ev.excerpt,
                is_remote=True,
                require_remote_unlock_category=cat if (cat and norm_dec == "approved") else "",
                raise_on_validation_conflict=True,
            )
        except ApprovalValidationConflictError as exc:
            return {"ok": False, "reason": exc.reason}
        if committed is None:
            return {"ok": False, "reason": "approval_not_pending"}
        return {"ok": True, "approval": committed}

    async def _dispatch_approval_post_commit(
        self,
        approval: dict[str, Any],
        *,
        decision: str,
        is_remote: bool,
        decided_channel_slug: str,
    ) -> None:
        """Broadcast close across desktop surfaces, copy receipt to owner DMs, and wake requester."""
        await _invoke_hook(self._on_approval_closed, approval, "on_approval_closed")
        await _invoke_hook(
            self._on_owner_notify,
            {
                "kind": "approval_resolved",
                "approval": approval,
                "is_remote": is_remote,
                "decided_channel_slug": decided_channel_slug,
                "force_notify": bool(is_remote and approval["ultra_high_risk_category"] and decision == "approved"),
            },
            "on_owner_notify",
        )
        await _invoke_hook(self._on_requester_wake, approval, "on_requester_wake")

    def _track_bg_task(self, coro: Awaitable[Any]) -> asyncio.Task[Any]:
        task = asyncio.ensure_future(coro)
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)
        return task

    async def _commit_approval_cas(
        self,
        *,
        q_id: str,
        decision: str,
        note: str,
        decided_by: str,
        decided_trust_tier: str,
        decided_channel_slug: str,
        decided_evidence_ref: str,
        decided_evidence_excerpt: str,
        is_remote: bool,
        require_remote_unlock_category: str = "",
        raise_on_validation_conflict: bool = False,
    ) -> dict[str, Any] | None:
        """Atomically transition ``approval_requests`` from pending -> approved/denied and apply side effects."""

        def cas_work(conn: sqlite3.Connection) -> tuple[dict[str, Any] | None, str]:
            # Capture timestamp inside the active SQLite transaction (after BEGIN IMMEDIATE).
            now = self._clock()
            if is_remote and decided_evidence_ref.startswith("M"):
                reused = conn.execute(_EVIDENCE_CONSUMED_SQL, (decided_evidence_ref,)).fetchone()
                if reused is not None:
                    return None, "evidence_already_used"
            pre = conn.execute(
                "SELECT kind, target_scope, payload_json FROM approval_requests "
                "WHERE id = ? AND status = 'pending' AND expires_at > ?",
                (q_id, now),
            ).fetchone()
            if pre is None:
                return None, "approval_not_pending"
            raw_pre_payload = pre["payload_json"]
            if not isinstance(raw_pre_payload, str) or not raw_pre_payload.strip():
                return None, "invalid_approval_payload"
            try:
                pre_payload = json.loads(raw_pre_payload)
            except Exception:  # noqa: BLE001
                return None, "invalid_approval_payload"
            if not isinstance(pre_payload, dict):
                return None, "invalid_approval_payload"
            pre_kind = str(pre["kind"])
            if is_remote and decision == "approved":
                if pre_kind == "desktop_governance" or pre_payload.get("_desktop_only") is True:
                    return None, "desktop_governance_desktop_only"
            if require_remote_unlock_category:
                unlocked = conn.execute(
                    "SELECT 1 FROM remote_unlocks WHERE category = ? AND expires_at > ?",
                    (require_remote_unlock_category, now),
                ).fetchone()
                if unlocked is None:
                    return None, "ultra_high_risk_desktop_only"

            # Pre-validate side-effect payloads against live state BEFORE transitioning status to 'approved'
            # so stale/ungrantable requests return a clean conflict without committing a false approval.
            validated_limit_raise: tuple[str, str, float, float] | None = None
            validated_policy_norm: dict[str, Any] | None = None
            validated_budget_norm: dict[str, Any] | None = None
            if decision == "approved":
                if pre_kind == "limit_raise":
                    lk = str(pre_payload.get("limit_key") or "").strip()
                    spec = LIMIT_REGISTRY.get(lk)
                    if spec is None or lk in NON_RAISABLE_LIMITS:
                        return None, f"limit_not_raisable:{lk}"
                    raw_delta = pre_payload.get("delta")
                    if isinstance(raw_delta, bool) or not isinstance(raw_delta, (int, float)):
                        return None, "invalid_limit_delta"
                    delta = float(raw_delta)
                    if not math.isfinite(delta) or delta == 0.0:
                        return None, "invalid_limit_delta"
                    scope_key = _limit_scope_for(
                        spec, str(pre_payload.get("scope_key") or pre["target_scope"] or "global")
                    )
                    scopes = _limit_bonus_scope_candidates(scope_key)
                    placeholders = ",".join("?" for _ in scopes)
                    b_row = conn.execute(
                        f"SELECT COALESCE(SUM(delta), 0.0) AS total FROM limit_bonuses "
                        f"WHERE limit_key = ? AND (scope_key IN ({placeholders}) "
                        f"OR (LOWER(scope_key) = ? AND LOWER(scope_key) LIKE 'platform:%') "
                        f"OR (LOWER(scope_key) = ? AND LOWER(scope_key) LIKE 'chat_type:%')) "
                        f"AND revoked_at IS NULL AND expires_at > ?",
                        (lk, *scopes, scope_key, scope_key, now),
                    ).fetchone()
                    active_bonus = float(b_row["total"]) if b_row is not None and b_row["total"] is not None else 0.0
                    if spec.max_bonus is not None and delta > 0.0 and (active_bonus + delta) > spec.max_bonus:
                        return None, f"limit_bonus_exceeds_max_bonus:{spec.max_bonus:g}"
                    dur = pre_payload.get("duration_hours")
                    exp = _end_of_day_utc(now) if dur is None else now + (float(dur) * 3600.0)
                    validated_limit_raise = (lk, scope_key, delta, exp)
                elif pre_kind == "policy_upsert":
                    try:
                        validated_policy_norm = _normalize_policy_fields(
                            scope_kind=pre_payload.get("scope_kind") or "all",
                            scope_value=pre_payload.get("scope_value") or "",
                            action_pattern=pre_payload.get("action_pattern") or "*",
                            mode=pre_payload.get("mode") or "allow_and_notify",
                            policy_id=pre_payload.get("policy_id") or "",
                            expires_at=pre_payload.get("expires_at"),
                            now=now,
                        )
                    except ValueError as exc:
                        return None, "policy_already_expired" if str(exc) == "invalid_expires_at" else str(exc)
                elif pre_kind == "budget_upsert":
                    try:
                        validated_budget_norm = _normalize_budget_fields(
                            scope_kind=pre_payload.get("scope_kind") or "all",
                            scope_value=pre_payload.get("scope_value") or "",
                            actor_key=pre_payload.get("actor_key") or "",
                            dimension=pre_payload.get("dimension") or "count",
                            period=pre_payload.get("period") or "daily",
                            limit_value=(
                                pre_payload.get("limit_value")
                                if pre_payload.get("limit_value") is not None
                                else 0.0
                            ),
                            rule_id=pre_payload.get("rule_id") or "",
                        )
                    except ValueError as exc:
                        return None, str(exc)

            cur = conn.execute(
                "UPDATE approval_requests "
                "SET status = ?, decision = ?, decision_note = ?, decided_by = ?, "
                "decided_evidence_ref = ?, decided_at = ? "
                "WHERE id = ? AND status = 'pending' AND expires_at > ?",
                (decision, decision, note, decided_by, decided_evidence_ref, now, q_id, now),
            )
            if cur.rowcount != 1:
                return None, "approval_not_pending"
            row = conn.execute("SELECT * FROM approval_requests WHERE id = ?", (q_id,)).fetchone()
            if row is None:
                return None, "approval_not_pending"
            approval = self._row_to_approval(row, now=now)
            # Apply deterministic side-effects inside the same SQLite transaction when approved.
            if decision == "approved":
                payload = approval["payload"]
                kind = approval["kind"]
                if kind == "limit_raise" and validated_limit_raise is not None:
                    lk, scope_key, delta, exp = validated_limit_raise
                    conn.execute(
                        "INSERT INTO limit_bonuses "
                        "(limit_key, scope_key, delta, reason, approval_id, evidence_ref, granted_by, created_at, expires_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            lk,
                            scope_key,
                            delta,
                            approval["reason"][:240],
                            q_id,
                            decided_evidence_ref,
                            decided_by,
                            now,
                            exp,
                        ),
                    )
                    conn.execute(
                        "INSERT INTO owner_effects (approval_id, effect_kind, target_key, payload_json, applied_at) "
                        "VALUES (?, 'limit_bonus', ?, ?, ?)",
                        (q_id, f"{lk}@{scope_key}", json.dumps({"delta": delta, "expires_at": exp}), now),
                    )
                elif kind == "policy_upsert" and validated_policy_norm is not None:
                    norm = validated_policy_norm
                    rid = norm["policy_id"] or f"R{secrets.token_hex(4)}"
                    conn.execute(
                        "INSERT INTO governance_policies "
                        "(id, scope_kind, scope_value, action_pattern, mode, evidence_ref, evidence_excerpt, "
                        "created_by, created_at, updated_at, expires_at, enabled) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1) "
                        "ON CONFLICT(id) DO UPDATE SET scope_kind = excluded.scope_kind, "
                        "scope_value = excluded.scope_value, action_pattern = excluded.action_pattern, "
                        "mode = excluded.mode, evidence_ref = excluded.evidence_ref, "
                        "evidence_excerpt = excluded.evidence_excerpt, updated_at = excluded.updated_at, "
                        "expires_at = excluded.expires_at, enabled = 1",
                        (
                            rid,
                            norm["scope_kind"],
                            norm["scope_value"],
                            norm["action_pattern"],
                            norm["mode"],
                            decided_evidence_ref,
                            decided_evidence_excerpt[:200],
                            decided_by,
                            now,
                            now,
                            norm["expires_at"],
                        ),
                    )
                    conn.execute(
                        "INSERT INTO owner_effects (approval_id, effect_kind, target_key, payload_json, applied_at) "
                        "VALUES (?, 'policy_upsert', ?, ?, ?)",
                        (q_id, rid, json.dumps({**norm, "policy_id": rid}, ensure_ascii=False), now),
                    )
                elif kind == "budget_upsert" and validated_budget_norm is not None:
                    norm_b = validated_budget_norm
                    bid = norm_b["rule_id"] or f"B{secrets.token_hex(4)}"
                    conn.execute(
                        "INSERT INTO budget_rules "
                        "(id, scope_kind, scope_value, actor_key, dimension, period, limit_value, "
                        "evidence_ref, evidence_excerpt, created_by, created_at, updated_at, enabled) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1) "
                        "ON CONFLICT(id) DO UPDATE SET scope_kind = excluded.scope_kind, "
                        "scope_value = excluded.scope_value, actor_key = excluded.actor_key, "
                        "dimension = excluded.dimension, period = excluded.period, "
                        "limit_value = excluded.limit_value, evidence_ref = excluded.evidence_ref, "
                        "evidence_excerpt = excluded.evidence_excerpt, updated_at = excluded.updated_at, enabled = 1",
                        (
                            bid,
                            norm_b["scope_kind"],
                            norm_b["scope_value"],
                            norm_b["actor_key"],
                            norm_b["dimension"],
                            norm_b["period"],
                            norm_b["limit_value"],
                            decided_evidence_ref,
                            decided_evidence_excerpt[:200],
                            decided_by,
                            now,
                            now,
                        ),
                    )
                    conn.execute(
                        "INSERT INTO owner_effects (approval_id, effect_kind, target_key, payload_json, applied_at) "
                        "VALUES (?, 'budget_upsert', ?, ?, ?)",
                        (q_id, bid, json.dumps({**norm_b, "rule_id": bid}, ensure_ascii=False), now),
                    )
                else:
                    conn.execute(
                        "INSERT INTO owner_effects (approval_id, effect_kind, target_key, payload_json, applied_at) "
                        "VALUES (?, ?, ?, ?, ?)",
                        (q_id, kind, approval["target_scope"], json.dumps(payload, ensure_ascii=False), now),
                    )
            # Write resolution audit atomically inside the same SQLite transaction so cancellation
            # after commit can never lose the audit trail.
            audit_detail = json.dumps(
                {
                    "approval_id": q_id,
                    "decided_by": decided_by,
                    "ultra_high_risk_category": approval["ultra_high_risk_category"],
                },
                ensure_ascii=False,
            )
            conn.execute(
                "INSERT INTO governance_audit "
                "(ts, actor_channel_slug, actor_trust_tier, action_kind, target_scope, "
                "evidence_ref, evidence_excerpt, decision, ok, reason, detail_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    now,
                    str(decided_channel_slug or ""),
                    str(decided_trust_tier or "T2"),
                    f"approval_{decision}:{approval['action_kind']}",
                    str(approval["target_scope"] or ""),
                    str(decided_evidence_ref or ""),
                    str(decided_evidence_excerpt or "")[:200],
                    str(decision or ""),
                    1 if decision == "approved" else 0,
                    str(note or ""),
                    audit_detail,
                ),
            )
            return approval, ""

        ledger_task = self._track_bg_task(self._ledger.run(cas_work))
        try:
            approval, fail_reason = await asyncio.shield(ledger_task)
        except asyncio.CancelledError:
            # If the caller cancels while the SQLite transaction is in flight, still deliver
            # close/notify/wake once the transaction finishes committing.
            def _on_late_commit(fut: asyncio.Future[Any]) -> None:
                if fut.cancelled() or fut.exception() is not None:
                    return
                late_approval, _ = fut.result()
                if late_approval is not None:
                    self._track_bg_task(
                        self._dispatch_approval_post_commit(
                            late_approval,
                            decision=decision,
                            is_remote=is_remote,
                            decided_channel_slug=decided_channel_slug,
                        )
                    )

            ledger_task.add_done_callback(_on_late_commit)
            raise

        if approval is None:
            await self.expire_stale_approvals()
            await self.record_audit(
                actor_channel_slug=decided_channel_slug,
                actor_trust_tier=decided_trust_tier,
                action_kind=f"approval_{decision}",
                target_scope=q_id,
                evidence_ref=decided_evidence_ref,
                evidence_excerpt=decided_evidence_excerpt,
                decision="conflict",
                ok=False,
                reason=fail_reason,
            )
            if raise_on_validation_conflict and fail_reason and fail_reason not in (
                "approval_not_pending",
                "evidence_already_used",
                "desktop_governance_desktop_only",
                "ultra_high_risk_desktop_only",
            ):
                raise ApprovalValidationConflictError(fail_reason)
            return None

        hook_task = self._track_bg_task(
            self._dispatch_approval_post_commit(
                approval,
                decision=decision,
                is_remote=is_remote,
                decided_channel_slug=decided_channel_slug,
            )
        )
        await asyncio.shield(hook_task)
        return approval

    # ------------------------------------------------------------------
    # Track B helper: desktop-initiated governance request
    # ------------------------------------------------------------------

    async def execute_desktop_governance(
        self,
        *,
        lanlan_name: str,
        action_kind: str,
        payload: dict[str, Any],
        target_scope: str = "global",
        ultra_high_risk_category: str = "",
        reason: str = "",
        event_id: str = "",
    ) -> dict[str, Any]:
        """Execute a Track B desktop governance request, downgrading voice/missing turns to a Q<id> card."""
        if action_kind == "remote_unlock":
            await self.record_audit(
                actor_channel_slug="desktop:main",
                actor_trust_tier="T0",
                action_kind="remote_unlock",
                target_scope=target_scope,
                decision="deny",
                ok=False,
                reason="remote_unlock_settings_only",
            )
            return {"ok": False, "reason": "remote_unlock_settings_only"}

        # Normalize & validate mutation payload identically before either direct execution or Q<id> card creation.
        normalized_payload: dict[str, Any] = dict(payload or {})
        now = self._clock()
        if action_kind == "policy_upsert":
            normalized_payload = _normalize_policy_fields(
                scope_kind=normalized_payload.get("scope_kind") or "all",
                scope_value=normalized_payload.get("scope_value") or "",
                action_pattern=normalized_payload.get("action_pattern") or "*",
                mode=normalized_payload.get("mode") or "allow_and_notify",
                policy_id=normalized_payload.get("policy_id") or "",
                expires_at=normalized_payload.get("expires_at"),
                now=now,
            )
        elif action_kind == "budget_upsert":
            normalized_payload = _normalize_budget_fields(
                scope_kind=normalized_payload.get("scope_kind") or "all",
                scope_value=normalized_payload.get("scope_value") or "",
                actor_key=normalized_payload.get("actor_key") or "",
                dimension=normalized_payload.get("dimension") or "count",
                period=normalized_payload.get("period") or "daily",
                limit_value=normalized_payload.get("limit_value") if normalized_payload.get("limit_value") is not None else 0.0,
                rule_id=normalized_payload.get("rule_id") or "",
            )
        elif action_kind == "limit_raise":
            clean_key = str(normalized_payload.get("limit_key") or "").strip()
            if clean_key in NON_RAISABLE_LIMITS:
                raise ValueError(f"limit_not_raisable:{clean_key}")
            spec = LIMIT_REGISTRY.get(clean_key)
            if spec is None:
                raise ValueError(f"unknown_limit_key:{clean_key}")
            raw_delta = normalized_payload.get("delta")
            if isinstance(raw_delta, bool) or not isinstance(raw_delta, (int, float)):
                raise ValueError("invalid_limit_delta")
            num_delta = float(raw_delta)
            if not math.isfinite(num_delta) or num_delta == 0.0:
                raise ValueError("invalid_limit_delta")
            clean_scope = str(normalized_payload.get("scope_key") or target_scope or "global").strip() or "global"
            if spec.scope == "global":
                # Recorded under ``global`` (``_limit_scope_for``): the card and the audit say so too.
                clean_scope = "global"
                target_scope = "global"
            _raw_tot, active_bonus, _eff = await self._effective_limit_parts(clean_key, clean_scope)
            if spec.max_bonus is not None and num_delta > 0.0 and (active_bonus + num_delta) > spec.max_bonus:
                raise ValueError(f"limit_bonus_exceeds_max_bonus:{spec.max_bonus:g}")
            raw_dur = normalized_payload.get("duration_hours")
            clean_dur: float | None = None
            if raw_dur is not None:
                if isinstance(raw_dur, bool) or not isinstance(raw_dur, (int, float)):
                    raise ValueError("invalid_duration_hours")
                clean_dur = float(raw_dur)
                if not math.isfinite(clean_dur) or clean_dur <= 0.0 or clean_dur > 720.0:
                    raise ValueError("invalid_duration_hours")
            normalized_payload = {
                "limit_key": clean_key,
                "delta": num_delta,
                "scope_key": clean_scope,
                "duration_hours": clean_dur,
                "unit": spec.unit,
            }

        ev = await self.verify_desktop_turn_evidence(
            lanlan_name=lanlan_name,
            action_kind=action_kind,
            target_scope=target_scope,
            event_id=event_id,
            require_non_negated=True,
        )
        if not ev.ok or ultra_high_risk_category:
            # Voice turn, missing/expired turn, or ultra-high-risk: always issue a Q<id> desktop card.
            approval_kind = (
                action_kind
                if action_kind in ("policy_upsert", "budget_upsert", "limit_raise")
                else "desktop_governance"
            )
            approval = await self.create_approval(
                kind=approval_kind,
                lanlan_name=lanlan_name,
                requester_channel_slug="desktop:main",
                action_kind=action_kind,
                target_scope=target_scope,
                ultra_high_risk_category=ultra_high_risk_category,
                payload=normalized_payload,
                reason=reason or f"Confirm desktop governance action: {action_kind}",
                evidence_ref=ev.ref,
                evidence_excerpt=ev.excerpt,
                desktop_only=True,
            )
            return {
                "ok": False,
                "requires_approval": True,
                "reason": ev.reason or "ultra_high_risk_requires_card",
                "approval": approval,
            }

        # Verified typed desktop turn (is_voice == False) for non-ultra-high-risk governance mutation.
        if action_kind == "policy_upsert":
            policy = await self.upsert_policy(
                scope_kind=normalized_payload["scope_kind"],
                scope_value=normalized_payload["scope_value"],
                action_pattern=normalized_payload["action_pattern"],
                mode=normalized_payload["mode"],
                policy_id=normalized_payload["policy_id"],
                evidence_ref=ev.ref,
                evidence_excerpt=ev.excerpt,
                created_by="desktop_text",
                expires_at=normalized_payload["expires_at"],
            )
            return {"ok": True, "policy": policy, "evidence_ref": ev.ref}
        if action_kind == "budget_upsert":
            rule = await self.upsert_budget_rule(
                scope_kind=normalized_payload["scope_kind"],
                scope_value=normalized_payload["scope_value"],
                actor_key=normalized_payload["actor_key"],
                dimension=normalized_payload["dimension"],
                period=normalized_payload["period"],
                limit_value=normalized_payload["limit_value"],
                rule_id=normalized_payload["rule_id"],
                evidence_ref=ev.ref,
                evidence_excerpt=ev.excerpt,
                created_by="desktop_text",
            )
            return {"ok": True, "budget_rule": rule, "evidence_ref": ev.ref}
        if action_kind == "limit_raise":
            bonus = await self.apply_limit_bonus(
                limit_key=normalized_payload["limit_key"],
                delta=normalized_payload["delta"],
                scope_key=normalized_payload["scope_key"],
                duration_hours=normalized_payload["duration_hours"],
                reason=reason,
                evidence_ref=ev.ref,
                granted_by="desktop_text",
            )
            return {"ok": True, "limit_bonus": bonus, "evidence_ref": ev.ref}
        raise ValueError(f"unsupported_desktop_governance_action:{action_kind}")

    async def overview(self) -> dict[str, Any]:
        """Return full governance console snapshot: policies, budgets, remote unlocks, limits, approvals, audit."""
        await self.expire_stale_approvals()
        return {
            "policies": await self.list_policies(),
            "budgets": await self.list_budget_rules(),
            "remote_unlocks": await self.list_remote_unlocks(),
            "limits": await self.get_limit_snapshot("global"),
            "approvals": await self.list_approvals(limit=50),
            "audit": await self.list_audit(limit=50),
        }

    async def cleanup_expired(self) -> dict[str, int]:
        """Expire overdue approvals, remote unlocks, and aged limit bonuses (called by SpaceKeeper)."""
        await self.flush_pending_budget_settlements()
        expired_approvals = await self.expire_stale_approvals()
        now = self._clock()
        stale_cutoff = now - (30 * 86400.0)

        def work(conn: sqlite3.Connection) -> tuple[int, int]:
            c1 = conn.execute("DELETE FROM remote_unlocks WHERE expires_at <= ?", (now,))
            c2 = conn.execute("DELETE FROM limit_bonuses WHERE expires_at <= ?", (stale_cutoff,))
            return int(c1.rowcount), int(c2.rowcount)

        unlocks_removed, bonuses_removed = await self._ledger.run(work)
        return {
            "approvals_expired": len(expired_approvals),
            "remote_unlocks_expired": unlocks_removed,
            "limit_bonuses_pruned": bonuses_removed,
        }
