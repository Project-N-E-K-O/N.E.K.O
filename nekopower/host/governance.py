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
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timezone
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
_CROSS_SESSION_FRAME_MARKERS: tuple[str, ...] = (
    "[session note",
    "from another session",
    "SESSION_NOTE_FRAME",
    "--- message from",
)

# 8-language negation guard for remote DM approval / consent messages (includes Traditional Chinese).
_NEGATION_LATIN_RE = re.compile(
    r"\b(?:"
    r"no|not|never|deny|denied|reject|rejected|refuse|refused|cancel|cancelled|canceled|stop|abort|forbid|disallow|don't|dont|won't|wont"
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
    "不要", "不行", "不同意", "拒绝", "取消", "禁止", "别", "不能", "不许", "不可以", "算了", "驳回", "否决",
    # Traditional Chinese
    "不同意", "拒絕", "取消", "禁止", "別", "不能", "不許", "不可以", "算了", "駁回", "否決",
    # Japanese
    "だめ", "ダメ", "駄目", "いや", "イヤ", "拒否", "却下", "キャンセル", "中止", "やめて", "しないで", "禁止", "許可しない",
    # Korean
    "안돼", "안 돼", "거절", "거부", "취소", "금지", "하지마", "하지 마", "아니요", "아니오",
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


def normalize_msg_ref(raw: str) -> tuple[str, int] | None:
    """Parse ``M<id>`` into ``('M<id>', int_id)`` or return None if malformed."""
    cleaned = str(raw or "").strip()
    match = _MSG_REF_RE.fullmatch(cleaned)
    if match is None:
        return None
    msg_id = int(match.group(1))
    if msg_id <= 0:
        return None
    return f"M{msg_id}", msg_id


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


def is_cross_session_framed(text: str) -> bool:
    """Return True if ``text`` carries cross-session note framing (formal check #8)."""
    lowered = str(text or "").lstrip().lower()
    return any(lowered.startswith(marker.lower()) or marker.lower() in lowered[:120] for marker in _CROSS_SESSION_FRAME_MARKERS)


def _end_of_day_utc(now: float) -> float:
    """Return epoch timestamp of 23:59:59 UTC for the day containing ``now``."""
    dt = datetime.fromtimestamp(now, tz=timezone.utc)
    eod = dt.replace(hour=23, minute=59, second=59, microsecond=0)
    ts = eod.timestamp()
    if ts <= now:
        return now + 3600.0
    return ts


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


@dataclass(frozen=True, slots=True)
class EvaluationResult:
    """Result of evaluating one action against 1A rules, budgets, and policies."""

    decision: str  # "allow" | "allow_and_notify" | "require_approval" | "deny" | "budget_exceeded"
    reason: str = ""
    policy_id: str = ""
    budget_rule_id: str = ""
    ultra_high_risk_category: str = ""
    desktop_only: bool = False
    notify: bool = False
    hint: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "decision": self.decision,
            "reason": self.reason,
            "policy_id": self.policy_id,
            "budget_rule_id": self.budget_rule_id,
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

        now = self._clock()
        turns = self._conversation.recent(lanlan_name)
        matched = None
        if event_id:
            for turn in reversed(turns):
                if turn.event_id == event_id:
                    matched = turn
                    break
        else:
            for turn in reversed(turns):
                if turn.role == ROLE_USER:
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
        now = self._clock()
        clean_reason = str(reason or "").strip()[:200]
        if enabled:
            hours = (
                float(settings.MESSENGER_REMOTE_UNLOCK_DEFAULT_HOURS)
                if duration_hours is None
                else float(duration_hours)
            )
            if not math.isfinite(hours) or hours <= 0.0 or hours > float(settings.MESSENGER_REMOTE_UNLOCK_MAX_HOURS):
                raise ValueError("invalid_unlock_duration")
            expires_at = now + (hours * 3600.0)
        else:
            expires_at = 0.0

        def work(conn: sqlite3.Connection) -> dict[str, Any]:
            if enabled:
                conn.execute(
                    "INSERT INTO remote_unlocks (category, unlocked_at, expires_at, unlocked_by, reason) "
                    "VALUES (?, ?, ?, 'desktop_ui', ?) "
                    "ON CONFLICT(category) DO UPDATE SET unlocked_at = excluded.unlocked_at, "
                    "expires_at = excluded.expires_at, unlocked_by = excluded.unlocked_by, reason = excluded.reason",
                    (clean_cat, now, expires_at, clean_reason),
                )
                return {
                    "category": clean_cat,
                    "unlocked": True,
                    "unlocked_at": now,
                    "expires_at": expires_at,
                    "reason": clean_reason,
                }
            conn.execute("DELETE FROM remote_unlocks WHERE category = ?", (clean_cat,))
            return {
                "category": clean_cat,
                "unlocked": False,
                "unlocked_at": None,
                "expires_at": None,
                "reason": "",
            }

        entry = await self._ledger.run(work)
        await self.record_audit(
            actor_channel_slug="desktop:settings",
            actor_trust_tier="T0",
            action_kind="remote_unlock_enable" if enabled else "remote_unlock_revoke",
            target_scope=clean_cat,
            decision="allow",
            ok=True,
            reason=clean_reason,
            detail={"expires_at": entry["expires_at"]},
        )
        return entry

    async def revoke_all_remote_unlocks(self) -> int:
        """Immediately revoke every active remote 1A unlock (one-click Settings button)."""

        def work(conn: sqlite3.Connection) -> int:
            cur = conn.execute("DELETE FROM remote_unlocks")
            return int(cur.rowcount)

        removed = await self._ledger.run(work)
        await self.record_audit(
            actor_channel_slug="desktop:settings",
            actor_trust_tier="T0",
            action_kind="remote_unlock_revoke_all",
            target_scope="all",
            decision="allow",
            ok=True,
            detail={"revoked_count": removed},
        )
        return removed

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
        if not clean_action or not _SAFE_SCOPE_RE.fullmatch(clean_action):
            raise ValueError("invalid_action_pattern")
        if clean_mode not in POLICY_MODES:
            raise ValueError("invalid_policy_mode")
        if policy_id:
            if not _POLICY_ID_RE.fullmatch(policy_id.strip()):
                raise ValueError("invalid_policy_id")
            rid = "R" + policy_id.strip()[1:].lower()
        else:
            rid = f"R{secrets.token_hex(4)}"
        now = self._clock()
        exp_val: float | None = None
        if expires_at is not None:
            exp_num = float(expires_at)
            if not math.isfinite(exp_num) or exp_num <= now:
                raise ValueError("invalid_expires_at")
            exp_val = exp_num

        def work(conn: sqlite3.Connection) -> dict[str, Any]:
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
                    str(evidence_ref or ""),
                    str(evidence_excerpt or "")[:200],
                    str(created_by or "desktop_ui"),
                    now,
                    now,
                    exp_val,
                    1 if enabled else 0,
                ),
            )
            return {
                "id": rid,
                "scope_kind": clean_scope_kind,
                "scope_value": clean_scope_value,
                "action_pattern": clean_action,
                "mode": clean_mode,
                "evidence_ref": str(evidence_ref or ""),
                "evidence_excerpt": str(evidence_excerpt or "")[:200],
                "created_by": str(created_by or "desktop_ui"),
                "updated_at": now,
                "expires_at": exp_val,
                "enabled": bool(enabled),
            }

        row = await self._ledger.run(work)
        await self.record_audit(
            actor_channel_slug=str(created_by or "desktop_ui"),
            actor_trust_tier="T0" if created_by == "desktop_ui" else "T1",
            action_kind="policy_upsert",
            target_scope=f"{clean_scope_kind}:{clean_scope_value or '*'}",
            evidence_ref=evidence_ref,
            evidence_excerpt=evidence_excerpt,
            decision=clean_mode,
            ok=True,
            detail={"policy_id": rid, "action_pattern": clean_action},
        )
        return row

    async def delete_policy(self, policy_id: str, *, actor: str = "desktop_ui") -> bool:
        """Delete a governance policy ``R<id>``."""
        clean = str(policy_id or "").strip()
        if not _POLICY_ID_RE.fullmatch(clean):
            return False
        rid = "R" + clean[1:].lower()

        def work(conn: sqlite3.Connection) -> bool:
            cur = conn.execute("DELETE FROM governance_policies WHERE id = ?", (rid,))
            return cur.rowcount > 0

        removed = await self._ledger.run(work)
        await self.record_audit(
            actor_channel_slug=actor,
            actor_trust_tier="T0" if actor == "desktop_ui" else "T1",
            action_kind="policy_delete",
            target_scope=rid,
            decision="allow" if removed else "not_found",
            ok=removed,
        )
        return removed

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
        clean_scope_kind = str(scope_kind or "").strip().lower()
        clean_scope_value = str(scope_value or "").strip()
        clean_actor = str(actor_key or "").strip()
        clean_dim = str(dimension or "").strip().lower()
        clean_period = str(period or "").strip().lower()
        if clean_scope_kind not in POLICY_SCOPE_KINDS:
            raise ValueError("invalid_scope_kind")
        if clean_scope_kind == "all":
            clean_scope_value = ""
        elif not clean_scope_value or not _SAFE_SCOPE_RE.fullmatch(clean_scope_value):
            raise ValueError("invalid_scope_value")
        if clean_dim not in BUDGET_DIMENSIONS:
            raise ValueError("invalid_budget_dimension")
        if clean_period not in BUDGET_PERIODS:
            raise ValueError("invalid_budget_period")
        val = float(limit_value)
        if not math.isfinite(val) or val < 0.0:
            raise ValueError("invalid_limit_value")
        if rule_id:
            if not _BUDGET_ID_RE.fullmatch(rule_id.strip()):
                raise ValueError("invalid_budget_id")
            bid = "B" + rule_id.strip()[1:].lower()
        else:
            bid = f"B{secrets.token_hex(4)}"
        now = self._clock()

        def work(conn: sqlite3.Connection) -> dict[str, Any]:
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
                    str(evidence_ref or ""),
                    str(evidence_excerpt or "")[:200],
                    str(created_by or "desktop_ui"),
                    now,
                    now,
                    1 if enabled else 0,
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
                "evidence_ref": str(evidence_ref or ""),
                "evidence_excerpt": str(evidence_excerpt or "")[:200],
                "created_by": str(created_by or "desktop_ui"),
                "updated_at": now,
                "enabled": bool(enabled),
            }

        row = await self._ledger.run(work)
        await self.record_audit(
            actor_channel_slug=str(created_by or "desktop_ui"),
            actor_trust_tier="T0" if created_by == "desktop_ui" else "T1",
            action_kind="budget_upsert",
            target_scope=f"{clean_scope_kind}:{clean_scope_value or '*'}",
            evidence_ref=evidence_ref,
            evidence_excerpt=evidence_excerpt,
            decision="allow",
            ok=True,
            detail={"budget_id": bid, "dimension": clean_dim, "period": clean_period, "limit_value": val},
        )
        return row

    async def delete_budget_rule(self, rule_id: str, *, actor: str = "desktop_ui") -> bool:
        """Delete a budget rule ``B<id>``."""
        clean = str(rule_id or "").strip()
        if not _BUDGET_ID_RE.fullmatch(clean):
            return False
        bid = "B" + clean[1:].lower()

        def work(conn: sqlite3.Connection) -> bool:
            cur = conn.execute("DELETE FROM budget_rules WHERE id = ?", (bid,))
            return cur.rowcount > 0

        removed = await self._ledger.run(work)
        await self.record_audit(
            actor_channel_slug=actor,
            actor_trust_tier="T0" if actor == "desktop_ui" else "T1",
            action_kind="budget_delete",
            target_scope=bid,
            decision="allow" if removed else "not_found",
            ok=removed,
        )
        return removed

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
        now = self._clock()

        def work(conn: sqlite3.Connection) -> int:
            cur = conn.execute(
                "INSERT INTO budget_usage_ledger "
                "(rule_id, scope_key, actor_key, dimension, amount, recorded_at, reference_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    str(rule_id or ""),
                    str(scope_key or "global"),
                    str(actor_key or ""),
                    clean_dim,
                    val,
                    now,
                    str(reference_id or ""),
                ),
            )
            return int(cur.lastrowid)

        return await self._ledger.run(work)

    # ------------------------------------------------------------------
    # Unified numeric limit registry + limit_bonuses
    # ------------------------------------------------------------------

    async def effective_limit(self, limit_key: str, scope_key: str = "global") -> float:
        """Return ``max(min_value, default + sum(active limit_bonuses))`` for ``(limit_key, scope_key)``."""
        spec = LIMIT_REGISTRY.get(limit_key)
        if spec is None:
            raise ValueError(f"unknown_limit_key:{limit_key}")
        now = self._clock()
        clean_scope = str(scope_key or "global").strip() or "global"

        def work(conn: sqlite3.Connection) -> float:
            scopes = (clean_scope,) if clean_scope == "global" else ("global", clean_scope)
            placeholders = ",".join("?" for _ in scopes)
            row = conn.execute(
                f"SELECT COALESCE(SUM(delta), 0.0) AS total FROM limit_bonuses "
                f"WHERE limit_key = ? AND scope_key IN ({placeholders}) "
                f"AND revoked_at IS NULL AND expires_at > ?",
                (limit_key, *scopes, now),
            ).fetchone()
            bonus = float(row["total"]) if row is not None and row["total"] is not None else 0.0
            return max(spec.min_value, spec.default + bonus)

        return await self._ledger.run(work)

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
        if clean_key not in LIMIT_REGISTRY:
            raise ValueError(f"unknown_limit_key:{clean_key}")
        num_delta = float(delta)
        if not math.isfinite(num_delta) or num_delta == 0.0:
            raise ValueError("invalid_limit_delta")
        clean_scope = str(scope_key or "global").strip() or "global"
        now = self._clock()
        if duration_hours is None:
            expires_at = _end_of_day_utc(now)
        else:
            hours = float(duration_hours)
            if not math.isfinite(hours) or hours <= 0.0 or hours > 720.0:
                raise ValueError("invalid_duration_hours")
            expires_at = now + (hours * 3600.0)

        def work(conn: sqlite3.Connection) -> dict[str, Any]:
            cur = conn.execute(
                "INSERT INTO limit_bonuses "
                "(limit_key, scope_key, delta, reason, approval_id, evidence_ref, granted_by, created_at, expires_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    clean_key,
                    clean_scope,
                    num_delta,
                    str(reason or "").strip()[:240],
                    str(approval_id or ""),
                    str(evidence_ref or ""),
                    str(granted_by or "desktop_ui"),
                    now,
                    expires_at,
                ),
            )
            return {
                "id": int(cur.lastrowid),
                "limit_key": clean_key,
                "scope_key": clean_scope,
                "delta": num_delta,
                "reason": str(reason or "").strip()[:240],
                "approval_id": str(approval_id or ""),
                "evidence_ref": str(evidence_ref or ""),
                "granted_by": str(granted_by or "desktop_ui"),
                "created_at": now,
                "expires_at": expires_at,
            }

        entry = await self._ledger.run(work)
        effective = await self.effective_limit(clean_key, clean_scope)
        entry["effective"] = effective
        await self.record_audit(
            actor_channel_slug=str(granted_by or "desktop_ui"),
            actor_trust_tier="T0" if granted_by == "desktop_ui" else "T1",
            action_kind="limit_bonus_applied",
            target_scope=f"{clean_key}@{clean_scope}",
            evidence_ref=evidence_ref,
            decision="allow",
            ok=True,
            reason=str(reason or "").strip()[:240],
            detail={"delta": num_delta, "effective": effective, "expires_at": expires_at, "approval_id": approval_id},
        )
        return entry

    async def get_limit_snapshot(self, scope_key: str = "global") -> dict[str, Any]:
        """Return every registered limit with default, active bonus, effective value, and active bonus rows."""
        now = self._clock()
        clean_scope = str(scope_key or "global").strip() or "global"

        def work(conn: sqlite3.Connection) -> tuple[dict[str, float], list[dict[str, Any]]]:
            scopes = (clean_scope,) if clean_scope == "global" else ("global", clean_scope)
            placeholders = ",".join("?" for _ in scopes)
            rows = conn.execute(
                f"SELECT id, limit_key, scope_key, delta, reason, approval_id, evidence_ref, "
                f"granted_by, created_at, expires_at FROM limit_bonuses "
                f"WHERE scope_key IN ({placeholders}) AND revoked_at IS NULL AND expires_at > ? "
                f"ORDER BY id DESC",
                (*scopes, now),
            ).fetchall()
            bonuses_by_key: dict[str, float] = {}
            active_rows: list[dict[str, Any]] = []
            for r in rows:
                lk = str(r["limit_key"])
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
            return bonuses_by_key, active_rows

        bonuses_by_key, active_rows = await self._ledger.run(work)
        limits: list[dict[str, Any]] = []
        for spec in LIMIT_REGISTRY.values():
            bonus = bonuses_by_key.get(spec.key, 0.0)
            limits.append(
                {
                    "key": spec.key,
                    "default": spec.default,
                    "bonus": bonus,
                    "effective": max(spec.min_value, spec.default + bonus),
                    "unit": spec.unit,
                    "scope": spec.scope,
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
        trust_tier: str = "T2",
        ultra_high_risk_category: str = "",
        proposed_usage: dict[str, float] | None = None,
        evidence_ref: str = "",
        evidence_excerpt: str = "",
    ) -> EvaluationResult:
        """Evaluate an action against 12 ultra-high-risk rules, budget rules, and composable policies."""
        clean_action = str(action_kind or "").strip().lower()
        clean_cat = str(ultra_high_risk_category or "").strip().lower()
        now = self._clock()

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

        # 2. Check active budget rules (money / duration / tokens / count).
        usage_check = proposed_usage or {}
        if usage_check:
            budget_hit = await self._check_budgets(
                channel_slug=channel_slug,
                platform=platform,
                chat_type=chat_type,
                actor_key=actor_key,
                proposed_usage=usage_check,
                now=now,
            )
            if budget_hit is not None:
                await self.record_audit(
                    actor_channel_slug=channel_slug,
                    actor_trust_tier=trust_tier,
                    action_kind=clean_action,
                    target_scope=channel_slug,
                    evidence_ref=evidence_ref,
                    evidence_excerpt=evidence_excerpt,
                    decision="budget_exceeded",
                    ok=False,
                    reason=budget_hit.reason,
                    detail={"budget_rule_id": budget_hit.budget_rule_id},
                )
                return budget_hit

        # 3. Evaluate composable governance policies (precedence: deny > require_approval > allow_and_notify > allow).
        def find_policies(conn: sqlite3.Connection) -> list[dict[str, Any]]:
            rows = conn.execute(
                "SELECT id, scope_kind, scope_value, action_pattern, mode, expires_at "
                "FROM governance_policies WHERE enabled = 1"
            ).fetchall()
            matched: list[dict[str, Any]] = []
            for r in rows:
                exp = float(r["expires_at"]) if r["expires_at"] is not None else None
                if exp is not None and exp <= now:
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
            return matched

        matched_policies = await self._ledger.run(find_policies)
        if not matched_policies:
            res = EvaluationResult(
                decision="require_approval",
                reason="no_matching_policy",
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

        winner = max(matched_policies, key=lambda r: _MODE_PRIORITY.get(str(r["mode"]), 0))
        mode = str(winner["mode"])
        policy_id = str(winner["id"])
        notify = mode == "allow_and_notify"
        ok = mode in ("allow", "allow_and_notify")
        res = EvaluationResult(
            decision=mode,
            reason=f"matched_policy:{policy_id}",
            policy_id=policy_id,
            notify=notify,
        )
        await self.record_audit(
            actor_channel_slug=channel_slug,
            actor_trust_tier=trust_tier,
            action_kind=clean_action,
            target_scope=channel_slug,
            evidence_ref=evidence_ref,
            evidence_excerpt=evidence_excerpt,
            decision=mode,
            ok=ok,
            reason=res.reason,
            detail={"policy_id": policy_id},
        )
        if notify:
            await _invoke_hook(
                self._on_owner_notify,
                {
                    "kind": "allow_and_notify",
                    "action_kind": clean_action,
                    "channel_slug": channel_slug,
                    "platform": platform,
                    "chat_type": chat_type,
                    "policy_id": policy_id,
                    "evidence_ref": evidence_ref,
                    "evidence_excerpt": evidence_excerpt,
                    "ts": now,
                },
                "on_owner_notify",
            )
        return res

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
        dim_to_limit_key = {
            "tokens": "channel_daily_tokens",
            "count": "channel_daily_count",
            "duration": "channel_daily_duration_seconds",
            "money": "channel_daily_money_usd",
        }

        def work(conn: sqlite3.Connection) -> EvaluationResult | None:
            rules = conn.execute(
                "SELECT id, scope_kind, scope_value, actor_key, dimension, period, limit_value "
                "FROM budget_rules WHERE enabled = 1"
            ).fetchall()
            for r in rules:
                dim = str(r["dimension"])
                if dim not in proposed_usage:
                    continue
                if not self._scope_matches(
                    str(r["scope_kind"]),
                    str(r["scope_value"]),
                    channel_slug=channel_slug,
                    platform=platform,
                    chat_type=chat_type,
                ):
                    continue
                rule_actor = str(r["actor_key"] or "")
                if rule_actor and rule_actor != actor_key:
                    continue
                win_start = _period_window_start(str(r["period"]), now)
                if rule_actor:
                    used_row = conn.execute(
                        "SELECT COALESCE(SUM(amount), 0.0) AS total FROM budget_usage_ledger "
                        "WHERE dimension = ? AND scope_key = ? AND actor_key = ? AND recorded_at >= ?",
                        (dim, channel_slug, rule_actor, win_start),
                    ).fetchone()
                else:
                    used_row = conn.execute(
                        "SELECT COALESCE(SUM(amount), 0.0) AS total FROM budget_usage_ledger "
                        "WHERE dimension = ? AND scope_key = ? AND recorded_at >= ?",
                        (dim, channel_slug, win_start),
                    ).fetchone()
                used = float(used_row["total"]) if used_row is not None and used_row["total"] is not None else 0.0
                # Include active temporary limit bonuses for this dimension & scope.
                limit_key = dim_to_limit_key.get(dim, "")
                bonus = 0.0
                if limit_key:
                    b_row = conn.execute(
                        "SELECT COALESCE(SUM(delta), 0.0) AS total FROM limit_bonuses "
                        "WHERE limit_key = ? AND scope_key IN ('global', ?) "
                        "AND revoked_at IS NULL AND expires_at > ?",
                        (limit_key, channel_slug, now),
                    ).fetchone()
                    bonus = float(b_row["total"]) if b_row is not None and b_row["total"] is not None else 0.0
                effective_cap = max(0.0, float(r["limit_value"]) + bonus)
                delta = float(proposed_usage[dim])
                if used + delta > effective_cap:
                    return EvaluationResult(
                        decision="budget_exceeded",
                        reason=f"budget_exceeded:{dim}:{used + delta:.2f}>{effective_cap:.2f}",
                        budget_rule_id=str(r["id"]),
                        hint=f"Call request_limit_raise(limit_key='{limit_key}', delta=..., reason=...) to request a temporary raise.",
                    )
            return None

        return await self._ledger.run(work)

    # ------------------------------------------------------------------
    # Unified Q<id> Single-Use CAS Approval State Machine
    # ------------------------------------------------------------------

    @staticmethod
    def build_desktop_question_row(approval: dict[str, Any]) -> dict[str, Any]:
        """Serialize a pending ``approval_requests`` row into a ``nekopower_question`` card payload."""
        q_id = str(approval["id"])
        kind = str(approval["kind"])
        payload = approval.get("payload") if isinstance(approval.get("payload"), dict) else {}
        ultra_cat = str(approval.get("ultra_high_risk_category") or "")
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
                "line": str(approval.get("reason") or approval.get("action_kind") or q_id),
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

        desktop_only = False
        if clean_cat:
            desktop_only = not await self.is_remote_unlocked(clean_cat)
        elif clean_kind == "desktop_governance":
            desktop_only = True

        q_id = f"Q{secrets.token_hex(4)}"
        now = self._clock()
        ttl = float(settings.MESSENGER_APPROVAL_TTL_SECONDS) if ttl_seconds is None else max(60.0, float(ttl_seconds))
        expires_at = now + ttl
        clean_payload = dict(payload or {})
        payload_json = json.dumps(clean_payload, ensure_ascii=False)
        clean_reason = str(reason or "").strip()[:300]

        def work(conn: sqlite3.Connection) -> dict[str, Any]:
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
                    str(requester_channel_slug or ""),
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
            return {
                "id": q_id,
                "kind": clean_kind,
                "lanlan_name": str(lanlan_name or ""),
                "requester_channel_slug": str(requester_channel_slug or ""),
                "requester_session_id": str(requester_session_id or ""),
                "action_kind": clean_action,
                "target_scope": str(target_scope or "global"),
                "ultra_high_risk_category": clean_cat,
                "desktop_only": desktop_only,
                "payload": clean_payload,
                "reason": clean_reason,
                "evidence_ref": str(evidence_ref or ""),
                "evidence_excerpt": str(evidence_excerpt or "")[:200],
                "status": "pending",
                "created_at": now,
                "expires_at": expires_at,
            }

        approval = await self._ledger.run(work)
        await self.record_audit(
            actor_channel_slug=requester_channel_slug,
            actor_trust_tier="T0" if clean_kind == "desktop_governance" else "T2",
            action_kind=f"approval_created:{clean_action}",
            target_scope=target_scope,
            evidence_ref=evidence_ref,
            evidence_excerpt=evidence_excerpt,
            decision="pending",
            ok=True,
            reason=clean_reason,
            detail={"approval_id": q_id, "desktop_only": desktop_only},
        )
        card = self.build_desktop_question_row(approval)
        await _invoke_hook(self._on_approval_opened, card, "on_approval_opened")
        await _invoke_hook(
            self._on_owner_notify,
            {"kind": "approval_requested", "approval": approval},
            "on_owner_notify",
        )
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
        if clean_key not in LIMIT_REGISTRY:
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
        clean_scope = str(scope_key or "global").strip() or "global"
        current_effective = await self.effective_limit(clean_key, clean_scope)
        spec = LIMIT_REGISTRY[clean_key]
        return await self.create_approval(
            kind="limit_raise",
            lanlan_name=lanlan_name,
            requester_channel_slug=requester_channel_slug,
            requester_session_id=requester_session_id,
            action_kind=f"limit_raise:{clean_key}",
            target_scope=clean_scope,
            payload={
                "limit_key": clean_key,
                "delta": num_delta,
                "scope_key": clean_scope,
                "duration_hours": hours,
                "unit": spec.unit,
                "current_effective": current_effective,
                "proposed_effective": max(spec.min_value, current_effective + num_delta),
            },
            reason=reason or f"Raise {clean_key} by {num_delta:g} {spec.unit}",
            evidence_ref=evidence_ref,
            evidence_excerpt=evidence_excerpt,
        )

    async def get_approval(self, approval_id: str) -> dict[str, Any] | None:
        """Fetch one ``Q<id>`` approval record by ID."""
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
            return self._row_to_approval(r, now=now)

        return await self._ledger.run(work)

    @staticmethod
    def _row_to_approval(r: sqlite3.Row, *, now: float) -> dict[str, Any]:
        try:
            payload = json.loads(r["payload_json"] or "{}")
        except Exception:  # noqa: BLE001
            payload = {}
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
            return [self._row_to_approval(r, now=now) for r in rows]

        expired = await self._ledger.run(work)
        for item in expired:
            await self.record_audit(
                actor_channel_slug="system:ttl",
                actor_trust_tier="T0",
                action_kind=f"approval_expired:{item['action_kind']}",
                target_scope=item["target_scope"],
                evidence_ref=item["evidence_ref"],
                evidence_excerpt=item["evidence_excerpt"],
                decision="expired",
                ok=False,
                reason="approval_ttl_expired",
                detail={"approval_id": item["id"]},
            )
            await _invoke_hook(self._on_approval_closed, item, "on_approval_closed")
        return expired

    async def list_approvals(self, *, status: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        """List approval requests (expiring overdue pending ones first)."""
        await self.expire_stale_approvals()
        now = self._clock()
        capped = max(1, min(int(limit), 200))
        unlocked_set = {u["category"] for u in await self.list_remote_unlocks() if u["unlocked"]}

        def work(conn: sqlite3.Connection) -> list[dict[str, Any]]:
            if status:
                rows = conn.execute(
                    "SELECT * FROM approval_requests WHERE status = ? ORDER BY created_at ASC LIMIT ?",
                    (status, capped),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM approval_requests ORDER BY created_at DESC LIMIT ?",
                    (capped,),
                ).fetchall()
            out: list[dict[str, Any]] = []
            for r in rows:
                item = self._row_to_approval(r, now=now)
                cat = item["ultra_high_risk_category"]
                item["desktop_only"] = bool(
                    item["kind"] == "desktop_governance" or (cat and cat not in unlocked_set)
                )
                out.append(item)
            return out

        return await self._ledger.run(work)

    async def list_pending_question_rows(self) -> list[dict[str, Any]]:
        """Return all pending ``Q<id>`` approvals formatted for ``GET /console/questions``."""
        pending = await self.list_approvals(status="pending", limit=50)
        return [self.build_desktop_question_row(item) for item in pending]

    async def resolve_approval_desktop(
        self,
        approval_id: str,
        choice: str,
        *,
        note: str = "",
        decided_by: str = "desktop_ui",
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

        # Track B desktop governance confirmation cards are desktop-only.
        if existing["kind"] == "desktop_governance" and norm_dec == "approved":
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
        )
        if committed is None:
            return {"ok": False, "reason": "approval_not_pending"}
        return {"ok": True, "approval": committed}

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
    ) -> dict[str, Any] | None:
        """Atomically transition ``approval_requests`` from pending -> approved/denied and apply side effects."""
        now = self._clock()

        def cas_work(conn: sqlite3.Connection) -> tuple[dict[str, Any] | None, str]:
            if require_remote_unlock_category:
                unlocked = conn.execute(
                    "SELECT 1 FROM remote_unlocks WHERE category = ? AND expires_at > ?",
                    (require_remote_unlock_category, now),
                ).fetchone()
                if unlocked is None:
                    return None, "ultra_high_risk_desktop_only"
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
                if kind == "limit_raise":
                    lk = str(payload.get("limit_key") or "")
                    if lk in LIMIT_REGISTRY and lk not in NON_RAISABLE_LIMITS:
                        delta = float(payload.get("delta") or 0.0)
                        scope_key = str(payload.get("scope_key") or approval["target_scope"] or "global")
                        dur = payload.get("duration_hours")
                        exp = _end_of_day_utc(now) if dur is None else now + (float(dur) * 3600.0)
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
                elif kind == "policy_upsert":
                    rid = str(payload.get("policy_id") or f"R{secrets.token_hex(4)}")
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
                            str(payload.get("scope_kind") or "all"),
                            str(payload.get("scope_value") or ""),
                            str(payload.get("action_pattern") or "*"),
                            str(payload.get("mode") or "allow_and_notify"),
                            decided_evidence_ref,
                            decided_evidence_excerpt[:200],
                            decided_by,
                            now,
                            now,
                            payload.get("expires_at"),
                        ),
                    )
                    conn.execute(
                        "INSERT INTO owner_effects (approval_id, effect_kind, target_key, payload_json, applied_at) "
                        "VALUES (?, 'policy_upsert', ?, ?, ?)",
                        (q_id, rid, json.dumps(payload, ensure_ascii=False), now),
                    )
                elif kind == "budget_upsert":
                    bid = str(payload.get("rule_id") or f"B{secrets.token_hex(4)}")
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
                            str(payload.get("scope_kind") or "all"),
                            str(payload.get("scope_value") or ""),
                            str(payload.get("actor_key") or ""),
                            str(payload.get("dimension") or "count"),
                            str(payload.get("period") or "daily"),
                            float(payload.get("limit_value") or 0.0),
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
                        (q_id, bid, json.dumps(payload, ensure_ascii=False), now),
                    )
                else:
                    conn.execute(
                        "INSERT INTO owner_effects (approval_id, effect_kind, target_key, payload_json, applied_at) "
                        "VALUES (?, ?, ?, ?, ?)",
                        (q_id, kind, approval["target_scope"], json.dumps(payload, ensure_ascii=False), now),
                    )
            return approval, ""

        approval, fail_reason = await self._ledger.run(cas_work)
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
            return None

        await self.record_audit(
            actor_channel_slug=decided_channel_slug,
            actor_trust_tier=decided_trust_tier,
            action_kind=f"approval_{decision}:{approval['action_kind']}",
            target_scope=approval["target_scope"],
            evidence_ref=decided_evidence_ref,
            evidence_excerpt=decided_evidence_excerpt,
            decision=decision,
            ok=(decision == "approved"),
            reason=note,
            detail={
                "approval_id": q_id,
                "decided_by": decided_by,
                "ultra_high_risk_category": approval["ultra_high_risk_category"],
            },
        )
        # Broadcast close across all desktop/Electron windows + copy receipt to other bound owner DMs.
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
        # Wake the requesting session/channel on approval or denial.
        await _invoke_hook(self._on_requester_wake, approval, "on_requester_wake")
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
                payload=payload,
                reason=reason or f"Confirm desktop governance action: {action_kind}",
                evidence_ref=ev.ref,
                evidence_excerpt=ev.excerpt,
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
                scope_kind=str(payload.get("scope_kind") or "all"),
                scope_value=str(payload.get("scope_value") or ""),
                action_pattern=str(payload.get("action_pattern") or "*"),
                mode=str(payload.get("mode") or "allow_and_notify"),
                policy_id=str(payload.get("policy_id") or ""),
                evidence_ref=ev.ref,
                evidence_excerpt=ev.excerpt,
                created_by="desktop_text",
                expires_at=payload.get("expires_at"),
            )
            return {"ok": True, "policy": policy, "evidence_ref": ev.ref}
        if action_kind == "budget_upsert":
            rule = await self.upsert_budget_rule(
                scope_kind=str(payload.get("scope_kind") or "all"),
                scope_value=str(payload.get("scope_value") or ""),
                actor_key=str(payload.get("actor_key") or ""),
                dimension=str(payload.get("dimension") or "count"),
                period=str(payload.get("period") or "daily"),
                limit_value=float(payload.get("limit_value") or 0.0),
                rule_id=str(payload.get("rule_id") or ""),
                evidence_ref=ev.ref,
                evidence_excerpt=ev.excerpt,
                created_by="desktop_text",
            )
            return {"ok": True, "budget_rule": rule, "evidence_ref": ev.ref}
        if action_kind == "limit_raise":
            bonus = await self.apply_limit_bonus(
                limit_key=str(payload.get("limit_key") or ""),
                delta=float(payload.get("delta") or 0.0),
                scope_key=str(payload.get("scope_key") or target_scope or "global"),
                duration_hours=payload.get("duration_hours"),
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
