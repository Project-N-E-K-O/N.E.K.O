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

"""Per-channel 8-hour consolidation for external Messenger channels (§4.1 & Decision 1C).

Design invariants:
- Strictly inside ``nekopower/host/`` layering: NEVER imports ``memory``, ``knowledge``,
  ``main_logic``, ``main_routers``, or ``services``. All memory writes travel over the
  injected ``MemoryBridge``.
- Uses the main app's ``memory`` model tier (NEVER charges task-agent free daily quota).
- Per-channel 8h interval (dynamically readable via ``governance.effective_limit``),
  10-minute quiet tail / 1-hour maximum deferral, no night quiet window, and zero LLM
  calls when no new messages exist.
- Hard input cap (``channel_consolidation_input_max_tokens``, default 4,000 tokens);
  cursor advances ONLY to the last message ID actually included AND ONLY after every
  required downstream write succeeds (fail-closed).
- Group / non-owner DM: writes ``channel:<subject_key>:<YYYY-MM-DD>`` shared experience
  card tagged with ``forget_keys=[subject_key]`` + optional ``for_owner[]`` inbox items.
- Verified Owner DM (live fail-closed ``trust_store`` check via ``memory_bridge``):
  legacy plugins perform all 3 Decision 1C writes:
    (a) ``channel:<subject_key>:<YYYY-MM-DD>`` experience card,
    (b) ``<= 200 tok`` idempotent ``owner-dm-memo:<id>`` into ``/cache/{name}``,
    (c) Stage-1 ``extract_owner_dm_facts`` for owner-sent inbound messages ONLY
        (``<= 40``/batch, up to ``owner_dm_extract_max_batches`` batches per pass).
  Native platforms perform (a) and (c) only, never the synthesized AI memo (b).
  Native fact input additionally requires ingress-verified T1 owner provenance;
  historical non-owner messages are not promoted after binding.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import sqlite3
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import Any

from config import nekopower_settings as settings
from config.prompts.prompts_messenger import (
    CHANNEL_CONSOLIDATION_SYSTEM_PROMPT,
    detect_sensitive_note_line,
)
from utils.platform_content import canonical_platform_words
from nekopower.host.platform_input import restore_content
from nekopower.host.ledger import Ledger
from nekopower.host.memory_bridge import MemoryBridge, NullMemoryBridge

logger = logging.getLogger(__name__)

ConsolidationLlmFn = Callable[[str, str], Awaitable[str]]
UiNoticeFallbackFn = Callable[[str, str, str], Awaitable[None]]

_OWNER_EXTRACT_BATCH_SIZE = 40
_OWNER_EXTRACT_MESSAGE_TOKENS = 400
_MAX_CHANNELS_PER_TICK = 8


def _owner_fact_segments(text: str) -> list[str]:
    """Split canonical words without truncation under the existing memory endpoint cap."""
    from utils.tokenize import count_tokens

    pieces = []
    while text:
        if max(count_tokens(text), count_tokens(text.strip())) <= _OWNER_EXTRACT_MESSAGE_TOKENS:
            pieces.append(text)
            break
        low, high = 1, len(text)
        while low < high:
            middle = (low + high + 1) // 2
            prefix = text[:middle]
            if max(count_tokens(prefix), count_tokens(prefix.strip())) <= _OWNER_EXTRACT_MESSAGE_TOKENS:
                low = middle
            else:
                high = middle - 1
        pieces.append(text[:low])
        text = text[low:]
    # The receiving endpoint skips blank messages. Filter before assigning
    # source IDs/progress indices so processed counts remain a strict contract.
    return [piece for piece in pieces if piece.strip()]


def _encode_scope_component(value: str) -> str:
    """Mirror ``memory.scopes._encode_component`` without importing ``memory``."""
    cleaned = str(value or "").strip()
    if "%" in cleaned or ":" in cleaned:
        cleaned = cleaned.replace("%", "%25").replace(":", "%3A")
    return cleaned


def channel_subject_key(platform: str, external_chat_id: str, chat_type: str) -> str:
    """Build the canonical ``MemorySubject.key`` for a group chat or DM participant."""
    kind = "participant" if str(chat_type or "").strip().lower() == "dm" else "group_chat"
    plat = _encode_scope_component(str(platform or "").strip().lower())
    chat = _encode_scope_component(str(external_chat_id or "").strip())
    return f"{kind}:{plat}:{chat}"


def _sanitize_for_memory(text: str) -> str:
    """Drop any line containing L0 secrets/personal contacts before persisting."""
    if not isinstance(text, str) or not text.strip():
        return ""
    safe_lines = [
        ln.strip()
        for ln in text.splitlines()
        if ln.strip() and detect_sensitive_note_line(ln) is None
    ]
    return " ".join(safe_lines).strip()


def _parse_consolidation_json(raw: str) -> dict[str, Any] | None:
    text = str(raw or "").strip()
    if not text:
        return None
    if text.startswith("```"):
        lines = [ln for ln in text.splitlines() if not ln.strip().startswith("```")]
        text = "\n".join(lines).strip()
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        parsed = json.loads(text[start : end + 1])
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


async def default_consolidation_llm(
    system_prompt: str,
    user_prompt: str,
    *,
    max_input_tokens: int | None = None,
) -> str:
    """Call the configured ``memory`` tier LLM without touching task-agent free daily quota."""
    from utils.config_manager import get_config_manager
    from utils.llm_client import HumanMessage, SystemMessage, create_chat_llm_async
    from utils.token_tracker import llm_call_context
    from utils.tokenize import truncate_to_tokens

    api_cfg = await asyncio.to_thread(get_config_manager(migrate=False).get_model_api_config, "memory")
    if not isinstance(api_cfg, dict) or not api_cfg.get("model") or not api_cfg.get("base_url"):
        raise RuntimeError("memory_model_not_configured")

    timeout_s = float(settings.MESSENGER_CONSOLIDATION_TIMEOUT_SECONDS)
    output_cap = int(settings.MESSENGER_CONSOLIDATION_OUTPUT_MAX_TOKENS)
    default_cap = int(settings.MESSENGER_CONSOLIDATION_INPUT_MAX_TOKENS) + 512
    input_cap = max(256, int(max_input_tokens)) if max_input_tokens is not None else default_cap
    bounded_user = await asyncio.to_thread(
        truncate_to_tokens,
        str(user_prompt or ""),
        input_cap,
    )
    llm = None
    try:
        async with asyncio.timeout(timeout_s):
            llm = await create_chat_llm_async(
                str(api_cfg["model"]),
                str(api_cfg["base_url"]),
                api_cfg.get("api_key") or None,
                max_completion_tokens=output_cap,
                timeout=timeout_s,
                max_retries=0,
                provider_type=api_cfg.get("provider_type"),
                api_protocol=api_cfg.get("api_protocol"),
                streaming=False,
            )
            with llm_call_context("messenger_channel_consolidation"):
                response = await llm.ainvoke(
                    [
                        SystemMessage(content=system_prompt),
                        HumanMessage(content=bounded_user),
                    ]
                )
        raw_content = getattr(response, "content", "")
        if isinstance(raw_content, list):
            return "\n".join(
                str(p.get("text") or "")
                for p in raw_content
                if isinstance(p, dict) and p.get("type") == "text"
            )
        return str(raw_content or "")
    finally:
        close = getattr(llm, "aclose", None)
        if close is not None:
            try:
                await close()
            except Exception:  # noqa: BLE001 - best-effort cleanup
                pass


class ChannelConsolidator:
    """Periodic per-channel 8-hour memory consolidator for external Messenger chats."""

    def __init__(
        self,
        ledger: Ledger,
        memory_bridge: MemoryBridge | None = None,
        *,
        governance: Any = None,
        enabled: Callable[[], bool] | None = None,
        ui_notice_fallback: UiNoticeFallbackFn | None = None,
        llm_fn: ConsolidationLlmFn | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._ledger = ledger
        self._memory_bridge: MemoryBridge = memory_bridge if memory_bridge is not None else NullMemoryBridge()
        self._governance = governance
        self._enabled = enabled
        self._ui_notice_fallback = ui_notice_fallback
        self._llm_fn: ConsolidationLlmFn = llm_fn if llm_fn is not None else default_consolidation_llm
        self._clock = clock if clock is not None else ledger._clock
        self._channel_locks: dict[str, asyncio.Lock] = {}

    def _is_nekopower_enabled(self) -> bool:
        if self._enabled is None:
            return True
        try:
            return bool(self._enabled())
        except Exception:  # noqa: BLE001 - fail closed on switch read error
            return False

    async def _effective_limit(self, key: str, scope_key: str, default: float) -> float:
        if self._governance is None or not callable(getattr(self._governance, "effective_limit", None)):
            return float(default)
        try:
            val = await self._governance.effective_limit(key, scope_key=scope_key)
            return float(val)
        except Exception:  # noqa: BLE001 - fallback to static default
            return float(default)

    async def _list_candidate_channels(
        self,
        *,
        after_anchor: float | None = None,
        after_slug: str = "",
        limit: int = 64,
    ) -> list[dict[str, Any]]:
        """Return distinct channels in ``channel_messages`` that have unconsolidated rows, keyset-paginated by due anchor."""

        def work(conn: sqlite3.Connection) -> list[dict[str, Any]]:
            having_clause = ""
            params: list[Any] = []
            if after_anchor is not None:
                having_clause = (
                    "HAVING (CASE WHEN COALESCE(c.last_consolidated_at, 0.0) > 0.0 "
                    "THEN c.last_consolidated_at ELSE MIN(m.created_at) END > ?) "
                    "OR (CASE WHEN COALESCE(c.last_consolidated_at, 0.0) > 0.0 "
                    "THEN c.last_consolidated_at ELSE MIN(m.created_at) END = ? "
                    "AND m.channel_slug > ?)"
                )
                params.extend([float(after_anchor), float(after_anchor), str(after_slug)])
            params.append(max(1, int(limit)))
            rows = conn.execute(
                f"""
                SELECT
                    m.channel_slug AS channel_slug,
                    MAX(m.id) AS max_id,
                    MIN(m.created_at) AS first_msg_ts,
                    MAX(m.created_at) AS last_msg_ts,
                    MAX(m.platform) AS platform,
                    MAX(m.external_chat_id) AS external_chat_id,
                    MAX(m.chat_type) AS chat_type,
                    MAX(m.lanlan_name) AS lanlan_name,
                    COALESCE(c.last_message_id, 0) AS cursor_msg_id,
                    COALESCE(c.last_consolidated_at, 0.0) AS last_consolidated_at,
                    COALESCE(c.last_attempt_at, 0.0) AS last_attempt_at,
                    COALESCE(c.consecutive_failures, 0) AS consecutive_failures,
                    CASE
                        WHEN COALESCE(c.last_consolidated_at, 0.0) > 0.0 THEN c.last_consolidated_at
                        ELSE MIN(m.created_at)
                    END AS due_anchor
                FROM channel_messages m
                LEFT JOIN channel_consolidation_cursors c
                    ON c.channel_slug = m.channel_slug
                WHERE m.id > COALESCE(c.last_message_id, 0)
                  AND m.direction IN ('in', 'out')
                GROUP BY m.channel_slug
                {having_clause}
                ORDER BY due_anchor ASC, m.channel_slug ASC
                LIMIT ?
                """,
                tuple(params),
            ).fetchall()
            out: list[dict[str, Any]] = []
            for r in rows:
                out.append(
                    {
                        "channel_slug": str(r["channel_slug"]),
                        "max_id": int(r["max_id"]),
                        "first_msg_ts": float(r["first_msg_ts"]),
                        "last_msg_ts": float(r["last_msg_ts"]),
                        "platform": str(r["platform"] or ""),
                        "external_chat_id": str(r["external_chat_id"] or ""),
                        "chat_type": str(r["chat_type"] or "group"),
                        "lanlan_name": str(r["lanlan_name"] or ""),
                        "cursor_msg_id": int(r["cursor_msg_id"]),
                        "last_consolidated_at": float(r["last_consolidated_at"]),
                        "last_attempt_at": float(r["last_attempt_at"]),
                        "consecutive_failures": int(r["consecutive_failures"]),
                        "due_anchor": float(r["due_anchor"]),
                    }
                )
            return out

        return await self._ledger.run(work)

    async def _is_channel_due(self, info: dict[str, Any], now: float) -> bool:
        """Apply per-channel 8h interval + 10m quiet tail / 1h max wait + failure backoff."""
        failures = int(info.get("consecutive_failures") or 0)
        last_attempt = float(info.get("last_attempt_at") or 0.0)
        if failures > 0 and last_attempt > 0.0:
            backoff_s = min(3_600.0, 300.0 * (2 ** min(failures - 1, 4)))
            if now < last_attempt + backoff_s:
                return False
        slug = info["channel_slug"]
        interval = await self._effective_limit(
            "channel_consolidation_interval_seconds",
            slug,
            float(settings.MESSENGER_CONSOLIDATION_INTERVAL_HOURS) * 3_600.0,
        )
        base_anchor = (
            float(info["last_consolidated_at"])
            if float(info["last_consolidated_at"]) > 0.0
            else float(info["first_msg_ts"])
        )
        due_at = base_anchor + interval
        if now < due_at:
            return False
        quiet_for = now - float(info["last_msg_ts"])
        overdue_for = now - due_at
        if quiet_for >= float(settings.MESSENGER_CONSOLIDATION_QUIET_SECONDS):
            return True
        if overdue_for >= float(settings.MESSENGER_CONSOLIDATION_MAX_WAIT_SECONDS):
            return True
        return False

    async def run_due_channels(self, *, force: bool = False) -> dict[str, Any]:
        """Consolidate all due external channels (up to ``_MAX_CHANNELS_PER_TICK`` attempted per pass)."""
        now = float(self._clock())
        processed = 0
        attempted = 0
        skipped = 0
        failed = 0
        details: list[dict[str, Any]] = []
        seen_slugs: set[str] = set()
        page_size = 64
        after_anchor: float | None = None
        after_slug = ""
        while attempted < _MAX_CHANNELS_PER_TICK:
            candidates = await self._list_candidate_channels(
                after_anchor=after_anchor,
                after_slug=after_slug,
                limit=page_size,
            )
            if not candidates:
                break
            last_row = candidates[-1]
            for info in candidates:
                if attempted >= _MAX_CHANNELS_PER_TICK:
                    break
                slug = info["channel_slug"]
                if slug in seen_slugs:
                    continue
                seen_slugs.add(slug)
                if not force and not await self._is_channel_due(info, now):
                    skipped += 1
                    continue
                outcome = await self.consolidate_channel(slug, now=now)
                details.append(outcome)
                status = outcome.get("status")
                if status == "consolidated":
                    processed += 1
                    attempted += 1
                elif status in ("empty", "not_due", "busy"):
                    skipped += 1
                elif status == "missing_metadata":
                    # Backed off in the cursor table; must not consume one of the attempt slots.
                    failed += 1
                else:
                    failed += 1
                    attempted += 1
            if len(candidates) < page_size:
                break
            after_anchor = float(last_row["due_anchor"])
            after_slug = str(last_row["channel_slug"])
        return {
            "processed": processed,
            "attempted": attempted,
            "skipped": skipped,
            "failed": failed,
            "details": details,
        }

    async def consolidate_channel(
        self,
        channel_slug: str,
        *,
        now: float | None = None,
    ) -> dict[str, Any]:
        """Run one bounded consolidation pass for ``channel_slug``."""
        lock = self._channel_locks.setdefault(channel_slug, asyncio.Lock())
        if lock.locked():
            return {"channel_slug": channel_slug, "status": "busy"}
        async with lock:
            return await self._consolidate_locked(channel_slug, now=float(self._clock() if now is None else now))

    async def _consolidate_locked(self, channel_slug: str, *, now: float) -> dict[str, Any]:
        from utils.prompt_fence import fence_safe
        from utils.tokenize import count_tokens, truncate_to_tokens

        def load_batch(conn: sqlite3.Connection) -> tuple[int, int, int, str, str, list[dict[str, Any]], str, str]:
            cur_row = conn.execute(
                "SELECT last_message_id, memo_message_id, extracted_message_id, "
                "pending_memo_key, pending_memo_text "
                "FROM channel_consolidation_cursors WHERE channel_slug = ?",
                (channel_slug,),
            ).fetchone()
            cursor_id = int(cur_row["last_message_id"]) if cur_row is not None else 0
            memo_done_id = int(cur_row["memo_message_id"]) if cur_row is not None else 0
            extracted_done_id = int(cur_row["extracted_message_id"]) if cur_row is not None else 0
            pending_memo_key = str(cur_row["pending_memo_key"] or "") if cur_row is not None else ""
            pending_memo_text = str(cur_row["pending_memo_text"] or "") if cur_row is not None else ""
            rows = conn.execute(
                "SELECT id, platform, external_chat_id, chat_type, lanlan_name, direction, "
                "sender_id, sender_name, text, content_json, created_at, plugin_id, trust_tier, is_owner, status "
                "FROM channel_messages "
                "WHERE channel_slug = ? AND id > ? AND direction IN ('in', 'out') "
                "ORDER BY id ASC LIMIT 500",
                (channel_slug, cursor_id),
            ).fetchall()
            items = [dict(r) for r in rows]
            display_name = ""
            peer_sender_id = ""
            if items:
                pol = conn.execute(
                    "SELECT display_name, lanlan_name FROM channel_policies "
                    "WHERE platform = ? AND external_chat_id = ?",
                    (str(items[0]["platform"]), str(items[0]["external_chat_id"])),
                ).fetchone()
                if pol is not None:
                    display_name = str(pol["display_name"] or "").strip()
                    if not items[0].get("lanlan_name") and pol["lanlan_name"]:
                        for it in items:
                            it["lanlan_name"] = str(pol["lanlan_name"])
                if str(items[0].get("chat_type") or "").strip().lower() == "dm":
                    for it in items:
                        if str(it.get("direction") or "") == "in" and str(it.get("sender_id") or "").strip():
                            peer_sender_id = str(it["sender_id"]).strip()
                            break
                    if not peer_sender_id:
                        prev_in = conn.execute(
                            "SELECT sender_id FROM channel_messages "
                            "WHERE channel_slug = ? AND direction = 'in' AND sender_id != '' "
                            "ORDER BY id DESC LIMIT 1",
                            (channel_slug,),
                        ).fetchone()
                        if prev_in is not None:
                            peer_sender_id = str(prev_in["sender_id"] or "").strip()
            return (
                cursor_id,
                memo_done_id,
                extracted_done_id,
                pending_memo_key,
                pending_memo_text,
                items,
                display_name,
                peer_sender_id,
            )

        (
            cursor_id,
            memo_done_id,
            extracted_done_id,
            pending_memo_key,
            pending_memo_text,
            raw_rows,
            display_name,
            peer_sender_id,
        ) = await self._ledger.run(load_batch)
        if not raw_rows:
            return {"channel_slug": channel_slug, "status": "empty"}

        platform = str(raw_rows[0].get("platform") or "").strip().lower()
        external_chat_id = str(raw_rows[0].get("external_chat_id") or "").strip()
        chat_type = str(raw_rows[0].get("chat_type") or "group").strip().lower()
        lanlan_name = next((str(r.get("lanlan_name") or "").strip() for r in raw_rows if str(r.get("lanlan_name") or "").strip()), "")
        if not platform or not external_chat_id or not lanlan_name:
            # Record a failed attempt so the channel backs off instead of reclaiming the front of
            # every pass.
            await self._save_cursor(
                channel_slug=channel_slug,
                lanlan_name=lanlan_name,
                platform=platform,
                external_chat_id=external_chat_id,
                chat_type=chat_type,
                last_message_id=cursor_id,
                now=now,
                succeeded=False,
            )
            return {"channel_slug": channel_slug, "status": "missing_metadata"}

        dm_peer_id = (peer_sender_id or external_chat_id) if chat_type == "dm" else ""

        # Reserved source IDs are assigned by the host, never by model output.
        # Split writeback policies, not legacy plugin IDs: pending memo retries
        # must keep their original endpoint/key/body across legacy source changes.
        native_platform = str(raw_rows[0].get("plugin_id") or "") == f"@host:{platform}"
        boundary = next((i for i, row in enumerate(raw_rows)
                         if (str(row.get("plugin_id") or "") == f"@host:{platform}")
                         != native_platform), len(raw_rows))
        raw_rows = raw_rows[:boundary]

        async def live_owner_status() -> bool | None:
            if chat_type != "dm":
                return False
            try:
                profile = await self._memory_bridge.get_trust_profile(f"{platform}:{dm_peer_id}")
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - preserve cursor on transient failure
                logger.warning("[ChannelConsolidation] trust lookup failed for %s: %s", channel_slug, type(exc).__name__)
                return None
            if (
                not isinstance(profile, dict)
                or profile.get("loaded") is False
                or not isinstance(profile.get("is_owner"), bool)
            ):
                return None
            if profile["is_owner"]:
                return True
            # QR C2C identity grants DM continuity, not global/group privileges.
            if native_platform and platform == "qq_official":
                dm_owner = profile.get("is_owner_dm", False)
                return dm_owner if isinstance(dm_owner, bool) else None
            return False

        async def trust_unavailable() -> dict[str, Any]:
            await self._save_cursor(
                channel_slug=channel_slug, lanlan_name=lanlan_name, platform=platform,
                external_chat_id=external_chat_id, chat_type=chat_type,
                last_message_id=cursor_id, now=now, succeeded=False,
            )
            return {"channel_slug": channel_slug, "status": "trust_unavailable"}

        is_verified_owner_dm = await live_owner_status()
        if is_verified_owner_dm is None:
            return await trust_unavailable()

        if native_platform and chat_type == "dm":
            from nekopower.host.platform_identity import seal_pending_owner_verdict

            def seal_pending(conn):
                refreshed = []
                for row in raw_rows:
                    if (row.get("direction") == "in" and row.get("sender_id") == dm_peer_id
                            and restore_content(row.get("content_json", "")).get("owner_verification_pending") is True):
                        current = seal_pending_owner_verdict(
                            conn, row["id"], plugin_id=f"@host:{platform}",
                            trust_tier="T1" if is_verified_owner_dm else "T2",
                        )
                        if current is None:
                            continue
                        row = current
                    refreshed.append(row)
                return refreshed

            raw_rows = await self._ledger.run(seal_pending)

        input_budget = int(
            await self._effective_limit(
                "channel_consolidation_input_max_tokens",
                channel_slug,
                float(settings.MESSENGER_CONSOLIDATION_INPUT_MAX_TOKENS),
            )
        )
        max_extract_batches = max(
            1,
            int(
                await self._effective_limit(
                    "owner_dm_extract_max_batches",
                    channel_slug,
                    float(settings.MESSENGER_OWNER_DM_EXTRACTION_MAX_BATCHES),
                )
            ),
        )
        max_owner_msgs = max_extract_batches * _OWNER_EXTRACT_BATCH_SIZE

        def _parse_pending_memo_end_id(memo_key: str) -> int:
            if not memo_key:
                return 0
            slug_hash = hashlib.sha256(channel_slug.encode("utf-8")).hexdigest()[:12]
            prefix = f"owner-dm-memo:{slug_hash}-"
            if not memo_key.startswith(prefix):
                return 0
            suffix = memo_key[len(prefix):]
            return int(suffix) if suffix.isdigit() else 0

        pinned_end_id = 0
        if is_verified_owner_dm and not native_platform:
            pending_end_id = (
                _parse_pending_memo_end_id(pending_memo_key)
                if pending_memo_key and pending_memo_text
                else 0
            )
            if pending_end_id > cursor_id:
                pinned_end_id = pending_end_id
            elif memo_done_id > cursor_id:
                pinned_end_id = memo_done_id
            if pinned_end_id > cursor_id and not any(int(r["id"]) <= pinned_end_id for r in raw_rows):
                pinned_end_id = 0

        def _pack_window() -> tuple[list[dict[str, Any]], list[str], list[tuple[int, str, float]], int]:
            selected_rows: list[dict[str, Any]] = []
            formatted_lines: list[str] = []
            owner_msgs: list[tuple[int, str, float]] = []
            used_tokens = 0
            for row in raw_rows:
                if pinned_end_id > cursor_id and int(row["id"]) > pinned_end_id:
                    # Keep retry window endpoint pinned to the persisted pending/completed
                    # memo boundary so newly arrived messages cannot alter ``idem_key`` and
                    # trigger overlapping duplicate memo writes.
                    break
                content = restore_content(row.get("content_json", ""))
                if (native_platform and is_verified_owner_dm and row.get("direction") == "in"
                        and row.get("is_owner") == 1 and row.get("trust_tier") == "T1"
                        and row.get("status", "done") != "done"
                        and any(a.get("type") == "audio" and not a.get("transcript")
                                for a in content.get("attachments", []))):
                    # Dispatch may still be transcribing. Never advance beyond
                    # a voice message before its durable ASR outcome is settled.
                    break
                row_text = str(row.get("text") or "").strip()
                if not row_text:
                    selected_rows.append(row)
                    continue
                direction = str(row.get("direction") or "in")
                is_owner_inbound = (
                    is_verified_owner_dm
                    and direction == "in"
                    and str(row.get("sender_id") or "").strip() == dm_peer_id
                    and (
                        not native_platform
                        or (
                            row.get("plugin_id") == f"@host:{platform}"
                            and row.get("trust_tier") == "T1" and row.get("is_owner") == 1
                            and row.get("chat_type") == "dm"
                            and row.get("lanlan_name") == lanlan_name
                        )
                    )
                )
                if is_owner_inbound and len(owner_msgs) >= max_owner_msgs and selected_rows:
                    # Stop at the owner-extraction batch boundary so remaining owner messages
                    # stay ahead of the cursor for the next consolidation cycle.
                    break
                who = (
                    lanlan_name
                    if direction == "out"
                    else (str(row.get("sender_name") or row.get("sender_id") or "user").strip())
                )
                ts_val = float(row.get("created_at") or now)
                ts_str = datetime.fromtimestamp(ts_val, tz=timezone.utc).strftime("%Y-%m-%d %H:%M")
                line = f"[{ts_str}] {fence_safe(who)}: {fence_safe(' '.join(row_text.split()))}"
                tok = count_tokens(line) + 1
                if selected_rows and used_tokens + tok > input_budget:
                    break
                if not selected_rows and tok > input_budget:
                    line = truncate_to_tokens(line, input_budget)
                    tok = input_budget
                selected_rows.append(row)
                formatted_lines.append(line)
                used_tokens += tok
                if is_owner_inbound:
                    # Quoted third-party text and attachment annotations are reply
                    # context, NOT evidence of facts spoken by this owner.
                    content = restore_content(row.get("content_json", ""))
                    owner_text = (canonical_platform_words([content], include_host_transcripts=native_platform) if content else row_text).strip()
                    if owner_text:
                        owner_msgs.append((int(row["id"]), owner_text, ts_val))
            last_id = int(selected_rows[-1]["id"]) if selected_rows else cursor_id
            return selected_rows, formatted_lines, owner_msgs, last_id

        selected_rows, formatted_lines, owner_inbound_msgs, batch_last_msg_id = await asyncio.to_thread(_pack_window)
        if not selected_rows:
            return {"channel_slug": channel_slug, "status": "empty"}
        if (
            is_verified_owner_dm
            and pinned_end_id > cursor_id
            and batch_last_msg_id < pinned_end_id
            and any(int(r["id"]) == pinned_end_id for r in raw_rows)
        ):
            # Current tightened budget cannot pack up to the persisted pending/completed
            # memo window endpoint; keep pending_memo_key/text and cursor intact instead of
            # overwriting with a shorter overlapping window.
            logger.warning(
                "[ChannelConsolidation] budget too small to reach pinned window end %d for %s (packed=%d); retaining pending state",
                pinned_end_id,
                channel_slug,
                batch_last_msg_id,
            )
            await self._save_cursor(
                channel_slug=channel_slug,
                lanlan_name=lanlan_name,
                platform=platform,
                external_chat_id=external_chat_id,
                chat_type=chat_type,
                last_message_id=cursor_id,
                now=now,
                succeeded=False,
            )
            return {"channel_slug": channel_slug, "status": "pending_window_budget_too_small"}
        if not formatted_lines:
            # All rows had blank text; advance cursor cleanly with 0 LLM calls.
            await self._save_cursor(
                channel_slug=channel_slug,
                lanlan_name=lanlan_name,
                platform=platform,
                external_chat_id=external_chat_id,
                chat_type=chat_type,
                last_message_id=batch_last_msg_id,
                now=now,
                succeeded=True,
            )
            return {"channel_slug": channel_slug, "status": "consolidated", "llm_called": False, "last_message_id": batch_last_msg_id}

        channel_label = display_name or f"{platform}:{external_chat_id}"
        user_header = (
            f"Channel: {fence_safe(channel_label)} (platform={platform}, chat_type={chat_type}, "
            f"is_owner_dm={'true' if is_verified_owner_dm else 'false'})\n"
            f"Messages:\n"
        )
        user_payload = user_header + "\n".join(formatted_lines)
        header_tokens = await asyncio.to_thread(count_tokens, user_header)
        prompt_input_cap = input_budget + header_tokens + 64

        try:
            if self._llm_fn is default_consolidation_llm:
                raw_reply = await default_consolidation_llm(
                    CHANNEL_CONSOLIDATION_SYSTEM_PROMPT,
                    user_payload,
                    max_input_tokens=prompt_input_cap,
                )
            else:
                raw_reply = await self._llm_fn(CHANNEL_CONSOLIDATION_SYSTEM_PROMPT, user_payload)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - keep cursor untouched for retry
            logger.warning("[ChannelConsolidation] LLM failed for %s: %s", channel_slug, type(exc).__name__)
            await self._save_cursor(
                channel_slug=channel_slug,
                lanlan_name=lanlan_name,
                platform=platform,
                external_chat_id=external_chat_id,
                chat_type=chat_type,
                last_message_id=cursor_id,
                now=now,
                succeeded=False,
            )
            return {"channel_slug": channel_slug, "status": "llm_error", "error": type(exc).__name__}

        parsed = _parse_consolidation_json(raw_reply)
        if parsed is None:
            logger.warning("[ChannelConsolidation] unreadable JSON for %s", channel_slug)
            await self._save_cursor(
                channel_slug=channel_slug,
                lanlan_name=lanlan_name,
                platform=platform,
                external_chat_id=external_chat_id,
                chat_type=chat_type,
                last_message_id=cursor_id,
                now=now,
                succeeded=False,
            )
            return {"channel_slug": channel_slug, "status": "parse_error"}

        safe_channel_label = _sanitize_for_memory(channel_label)
        fallback_title = f"{safe_channel_label} chat" if safe_channel_label else "Channel summary"
        safe_source_label = safe_channel_label or "channel"
        title = _sanitize_for_memory(str(parsed.get("title") or "")) or fallback_title
        summary = _sanitize_for_memory(str(parsed.get("summary") or ""))
        outcome = _sanitize_for_memory(str(parsed.get("outcome") or ""))
        if not summary:
            summary = title

        # 1. Write shared experience card (ALL channels), tagged with forget_keys so
        # both default-scope participant/group forget and conversation-scoped dm:<chat_id>
        # forget cleanly erase the digest card. Window-scoped key prevents same-day
        # 8h passes from overwriting earlier summaries while staying idempotent on retry.
        subject_key = channel_subject_key(
            platform,
            dm_peer_id if chat_type == "dm" else external_chat_id,
            chat_type,
        )
        forget_keys = [subject_key]
        if chat_type == "dm":
            # Global-identity platforms store the DM subject under the literal ``scope="dm"``.
            forget_keys.append(f"{subject_key}|scope=dm")
            dm_scope_key = f"{subject_key}|scope=dm:{_encode_scope_component(external_chat_id)}"
            forget_keys.append(dm_scope_key)
        start_ts = float(selected_rows[0].get("created_at") or now)
        end_ts = float(selected_rows[-1].get("created_at") or now)
        # The key's day comes from the FIRST message of the window (not the last): the window start is
        # stable across retries (the cursor has not moved), while a retry that picks up newer messages
        # from the next UTC day must not mint a second card for the same earlier messages.
        day_iso = datetime.fromtimestamp(start_ts, tz=timezone.utc).strftime("%Y-%m-%d")
        first_msg_id = int(selected_rows[0]["id"])
        exp_key = f"channel:{subject_key}:{day_iso}:m{first_msg_id}"
        exp_res = await self._memory_bridge.write_channel_experience(
            lanlan_name,
            key=exp_key,
            title=title,
            summary=summary,
            outcome=outcome,
            status="completed",
            event_start_at=datetime.fromtimestamp(start_ts, tz=timezone.utc).isoformat(),
            event_end_at=datetime.fromtimestamp(end_ts, tz=timezone.utc).isoformat(),
            forget_keys=forget_keys,
        )
        if not isinstance(exp_res, dict) or (not exp_res.get("ok") and exp_res.get("result") != "fenced"):
            logger.warning("[ChannelConsolidation] experience upsert failed for %s: %r", channel_slug, exp_res)
            await self._save_cursor(
                channel_slug=channel_slug,
                lanlan_name=lanlan_name,
                platform=platform,
                external_chat_id=external_chat_id,
                chat_type=chat_type,
                last_message_id=cursor_id,
                now=now,
                succeeded=False,
            )
            return {"channel_slug": channel_slug, "status": "experience_write_failed"}

        # PROMPT-INTEGRATION: core.owner_memory.writeback
        # Native platforms reuse NEKO's Stage-1/organizer for durable owner facts.
        # Never inject a synthesized assistant memo into main history: it can include
        # pre-binding/non-owner text. Channel experience stays channel-scoped.
        memo_written = False
        extracted_count = 0
        if is_verified_owner_dm:
            is_verified_owner_dm = await live_owner_status()
            if is_verified_owner_dm is None:
                return await trust_unavailable()
        if is_verified_owner_dm:
            if not native_platform:
                if memo_done_id >= batch_last_msg_id:
                    # Memo for this exact window was already persisted on an earlier attempt
                    # before a downstream stage failed; skip re-writing to avoid HTTP 422
                    # idempotency-key content mismatch on retry.
                    memo_written = True
                else:
                    slug_hash = hashlib.sha256(channel_slug.encode("utf-8")).hexdigest()[:12]
                    idem_key = f"owner-dm-memo:{slug_hash}-{batch_last_msg_id}"
                    if pending_memo_key == idem_key and pending_memo_text:
                        # Replay the exact payload persisted before an earlier 503 / lost-response
                        # attempt so /cache receives the identical content hash instead of HTTP 422.
                        bounded_memo = pending_memo_text
                    else:
                        raw_memo = _sanitize_for_memory(str(parsed.get("owner_dm_memo") or "")) or summary
                        bounded_memo = await asyncio.to_thread(
                            truncate_to_tokens,
                            raw_memo,
                            int(settings.MESSENGER_OWNER_DM_MEMO_MAX_TOKENS),
                        )
                        await self._record_pending_memo(
                            channel_slug=channel_slug,
                            lanlan_name=lanlan_name,
                            platform=platform,
                            external_chat_id=external_chat_id,
                            chat_type=chat_type,
                            last_message_id=cursor_id,
                            now=now,
                            memo_key=idem_key,
                            memo_text=bounded_memo,
                        )
                    memo_res = await self._memory_bridge.write_owner_dm_memo(
                        lanlan_name,
                        idempotency_key=idem_key,
                        memo_text=bounded_memo,
                    )
                    if not isinstance(memo_res, dict) or not memo_res.get("ok"):
                        logger.warning("[ChannelConsolidation] owner_dm_memo write failed for %s: %r", channel_slug, memo_res)
                        await self._save_cursor(
                            channel_slug=channel_slug,
                            lanlan_name=lanlan_name,
                            platform=platform,
                            external_chat_id=external_chat_id,
                            chat_type=chat_type,
                            last_message_id=cursor_id,
                            now=now,
                            succeeded=False,
                        )
                        return {"channel_slug": channel_slug, "status": "memo_write_failed"}
                    memo_written = True
                    await self._record_stage_checkpoint(
                        channel_slug=channel_slug,
                        lanlan_name=lanlan_name,
                        platform=platform,
                        external_chat_id=external_chat_id,
                        chat_type=chat_type,
                        last_message_id=cursor_id,
                        now=now,
                        memo_message_id=batch_last_msg_id,
                        clear_pending_memo=True,
                    )

            # Stage-1 owner-only HumanMessage extraction in <=40 batches, resuming after
            # ``extracted_done_id`` so partial failures never duplicate already-extracted facts.
            progress_row = await self._ledger.run(lambda conn: conn.execute(
                "SELECT owner_extract_progress FROM channel_consolidation_cursors WHERE channel_slug=?",
                (channel_slug,),
            ).fetchone())
            progress = json.loads(progress_row[0]) if progress_row and progress_row[0] else {}

            def pack_segments():
                from utils.tokenize import tokenizer_identity

                def fingerprint(pieces):
                    return hashlib.sha256(json.dumps(pieces, ensure_ascii=False).encode()).hexdigest()

                packed = []
                for mid, txt, ts in owner_inbound_msgs:
                    if mid <= extracted_done_id:
                        continue
                    pieces = _owner_fact_segments(txt) if native_platform else [txt]
                    identity = f"owner-facts-v1:{_OWNER_EXTRACT_MESSAGE_TOKENS}:{tokenizer_identity()}"
                    committed = progress.get("segments", 0)
                    resume = (mid == progress.get("message_id")
                              and type(committed) is int and 0 <= committed <= len(pieces)
                              and progress.get("segmenter") == identity
                              and progress.get("fingerprint") == fingerprint(pieces[:committed]))
                    for index, piece in enumerate(pieces):
                        if resume and index < committed:
                            continue
                        source = f"owner_dm:{channel_slug}:M{mid}"
                        if len(pieces) > 1:
                            source += f":S{index}:H{hashlib.sha256(piece.encode()).hexdigest()}"
                        checkpoint = {"message_id": mid, "segments": index + 1,
                                      "segmenter": identity, "fingerprint": fingerprint(pieces[:index + 1])}
                        packed.append((mid, piece, ts, source, index + 1, index + 1 == len(pieces), checkpoint))
                return packed

            pending_owner_msgs = await asyncio.to_thread(pack_segments)
            idx, extract_batches = 0, 0
            chunk_limit = _OWNER_EXTRACT_BATCH_SIZE
            while idx < len(pending_owner_msgs):
                if extract_batches >= max_extract_batches:
                    # Partial-row progress is durable; the original row cursor
                    # cannot advance until every segment has been extracted.
                    return {"channel_slug": channel_slug, "status": "owner_extract_pending"}
                # Revalidate each chunk; completed checkpoints survive a retry.
                is_verified_owner_dm = await live_owner_status()
                if is_verified_owner_dm is None:
                    return await trust_unavailable()
                if not is_verified_owner_dm:
                    break
                chunk_pairs = pending_owner_msgs[idx : idx + chunk_limit]
                chunk_texts = [pair[1] for pair in chunk_pairs]
                chunk_prov = [
                    {"source_id": source, "created_at": int(round(ts * 1000.0))}
                    for _, _, ts, source, _, _, _ in chunk_pairs
                ]
                chunk_last_id = max((pair[0] for pair in chunk_pairs if pair[5]), default=extracted_done_id)
                last = chunk_pairs[-1]
                segment_progress = ("" if last[5] else json.dumps(last[6]))
                ext_res = await self._memory_bridge.extract_owner_dm_facts(
                    lanlan_name,
                    platform=platform,
                    sender_id=dm_peer_id,
                    messages=chunk_texts,
                    message_provenance=chunk_prov,
                    **({"lossless": True} if native_platform else {}),
                )
                if (native_platform and isinstance(ext_res, dict) and not ext_res.get("ok")
                        and ext_res.get("reason") == "fact_input_budget_exceeded"):
                    fit = ext_res.get("retry_message_count")
                    if type(fit) is int and 0 < fit < len(chunk_pairs):
                        # This refusal ran no model and wrote no facts. Strictly
                        # decreasing prefixes bound retries; only successful model
                        # batches spend the configured per-pass call budget.
                        chunk_limit = fit
                        continue
                if (not isinstance(ext_res, dict) or not ext_res.get("ok")
                        or ("processed" in ext_res and ext_res["processed"] != len(chunk_texts))):
                    logger.warning("[ChannelConsolidation] owner_dm_extract failed for %s: %r", channel_slug, ext_res)
                    await self._save_cursor(
                        channel_slug=channel_slug,
                        lanlan_name=lanlan_name,
                        platform=platform,
                        external_chat_id=external_chat_id,
                        chat_type=chat_type,
                        last_message_id=cursor_id,
                        now=now,
                        succeeded=False,
                    )
                    return {"channel_slug": channel_slug, "status": "owner_extract_failed"}
                idx += len(chunk_pairs)
                # A large first prefix must not throttle later, shorter bodies.
                chunk_limit = _OWNER_EXTRACT_BATCH_SIZE
                extract_batches += 1
                extracted_count += int(ext_res.get("processed") or len(chunk_texts))
                await self._record_stage_checkpoint(
                    channel_slug=channel_slug,
                    lanlan_name=lanlan_name,
                    platform=platform,
                    external_chat_id=external_chat_id,
                    chat_type=chat_type,
                    last_message_id=cursor_id,
                    now=now,
                    extracted_message_id=chunk_last_id,
                    owner_extract_progress=segment_progress,
                )

        # 3. Enqueue for_owner[] items (or UI notice fallback when NekoPower is disabled).
        raw_for_owner = parsed.get("for_owner")
        for_owner_enqueued = 0
        if isinstance(raw_for_owner, list):
            clean_for_owner = [
                cleaned
                for item in raw_for_owner[:2]
                if (cleaned := _sanitize_for_memory(str(item or "")))
            ]
            if clean_for_owner:
                nekopower_active = self._is_nekopower_enabled()
                if nekopower_active:
                    for clean_item in clean_for_owner:
                        try:
                            await self._ledger.enqueue_owner_inbox(
                                lanlan_name,
                                clean_item,
                                source_kind="channel_consolidation",
                                source_channel=channel_slug,
                                source_label=safe_source_label,
                            )
                            for_owner_enqueued += 1
                        except asyncio.CancelledError:
                            raise
                        except Exception as exc:  # noqa: BLE001 - isolate channel error and preserve cursor
                            logger.warning(
                                "[ChannelConsolidation] owner_inbox enqueue failed for %s: %s",
                                channel_slug,
                                type(exc).__name__,
                            )
                            try:
                                await self._save_cursor(
                                    channel_slug=channel_slug,
                                    lanlan_name=lanlan_name,
                                    platform=platform,
                                    external_chat_id=external_chat_id,
                                    chat_type=chat_type,
                                    last_message_id=cursor_id,
                                    now=now,
                                    succeeded=False,
                                )
                            except Exception:  # noqa: BLE001 - best-effort failure backoff write
                                pass
                            return {"channel_slug": channel_slug, "status": "owner_inbox_failed"}
                else:
                    if self._ui_notice_fallback is None:
                        logger.warning(
                            "[ChannelConsolidation] NekoPower disabled and no UI fallback configured for %s; retaining cursor",
                            channel_slug,
                        )
                        await self._save_cursor(
                            channel_slug=channel_slug,
                            lanlan_name=lanlan_name,
                            platform=platform,
                            external_chat_id=external_chat_id,
                            chat_type=chat_type,
                            last_message_id=cursor_id,
                            now=now,
                            succeeded=False,
                        )
                        return {"channel_slug": channel_slug, "status": "ui_notice_unavailable"}
                    for clean_item in clean_for_owner:
                        try:
                            await self._ui_notice_fallback(lanlan_name, clean_item, safe_source_label)
                            for_owner_enqueued += 1
                        except asyncio.CancelledError:
                            raise
                        except Exception as exc:  # noqa: BLE001 - preserve cursor for retry
                            logger.warning(
                                "[ChannelConsolidation] UI fallback notice failed for %s: %s",
                                channel_slug,
                                type(exc).__name__,
                            )
                            await self._save_cursor(
                                channel_slug=channel_slug,
                                lanlan_name=lanlan_name,
                                platform=platform,
                                external_chat_id=external_chat_id,
                                chat_type=chat_type,
                                last_message_id=cursor_id,
                                now=now,
                                succeeded=False,
                            )
                            return {"channel_slug": channel_slug, "status": "ui_notice_failed"}

        # 4. Advance cursor ONLY after all required writes succeeded.
        await self._save_cursor(
            channel_slug=channel_slug,
            lanlan_name=lanlan_name,
            platform=platform,
            external_chat_id=external_chat_id,
            chat_type=chat_type,
            last_message_id=batch_last_msg_id,
            now=now,
            succeeded=True,
        )
        return {
            "channel_slug": channel_slug,
            "status": "consolidated",
            "llm_called": True,
            "last_message_id": batch_last_msg_id,
            "experience_key": exp_key,
            "is_verified_owner_dm": is_verified_owner_dm,
            "memo_written": memo_written,
            "owner_extracted_messages": extracted_count,
            "for_owner_enqueued": for_owner_enqueued,
        }

    async def _record_pending_memo(
        self,
        *,
        channel_slug: str,
        lanlan_name: str,
        platform: str,
        external_chat_id: str,
        chat_type: str,
        last_message_id: int,
        now: float,
        memo_key: str,
        memo_text: str,
    ) -> None:
        """Persist the exact memo payload before sending an idempotent write so retries replay verbatim."""

        def work(conn: sqlite3.Connection) -> None:
            conn.execute(
                """
                INSERT INTO channel_consolidation_cursors
                    (channel_slug, lanlan_name, platform, external_chat_id, chat_type,
                     last_message_id, pending_memo_key, pending_memo_text,
                     last_consolidated_at, last_attempt_at, consecutive_failures, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0.0, ?, 0, ?)
                ON CONFLICT(channel_slug) DO UPDATE SET
                    pending_memo_key = excluded.pending_memo_key,
                    pending_memo_text = excluded.pending_memo_text,
                    updated_at = excluded.updated_at
                """,
                (
                    channel_slug,
                    lanlan_name,
                    platform,
                    external_chat_id,
                    chat_type,
                    last_message_id,
                    memo_key,
                    memo_text,
                    now,
                    now,
                ),
            )

        await self._ledger.run(work)

    async def _record_stage_checkpoint(
        self,
        *,
        channel_slug: str,
        lanlan_name: str,
        platform: str,
        external_chat_id: str,
        chat_type: str,
        last_message_id: int,
        now: float,
        memo_message_id: int | None = None,
        extracted_message_id: int | None = None,
        owner_extract_progress: str | None = None,
        clear_pending_memo: bool = False,
    ) -> None:
        """Persist sub-stage progress so retries skip already-committed memo/extraction batches."""
        memo_val = int(memo_message_id or 0)
        ext_val = int(extracted_message_id or 0)

        def work(conn: sqlite3.Connection) -> None:
            clear_sql = (
                ", pending_memo_key = '', pending_memo_text = ''" if clear_pending_memo else ""
            )
            conn.execute(
                f"""
                INSERT INTO channel_consolidation_cursors
                    (channel_slug, lanlan_name, platform, external_chat_id, chat_type,
                     last_message_id, memo_message_id, extracted_message_id,
                     last_consolidated_at, last_attempt_at, consecutive_failures, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0.0, ?, 0, ?)
                ON CONFLICT(channel_slug) DO UPDATE SET
                    memo_message_id = MAX(channel_consolidation_cursors.memo_message_id, excluded.memo_message_id),
                    extracted_message_id = MAX(channel_consolidation_cursors.extracted_message_id, excluded.extracted_message_id),
                    updated_at = excluded.updated_at{clear_sql}
                """,
                (
                    channel_slug,
                    lanlan_name,
                    platform,
                    external_chat_id,
                    chat_type,
                    last_message_id,
                    memo_val,
                    ext_val,
                    now,
                    now,
                ),
            )

            if owner_extract_progress is not None:
                conn.execute(
                    "UPDATE channel_consolidation_cursors SET owner_extract_progress=? WHERE channel_slug=?",
                    (owner_extract_progress, channel_slug),
                )

        await self._ledger.run(work)

    async def _save_cursor(
        self,
        *,
        channel_slug: str,
        lanlan_name: str,
        platform: str,
        external_chat_id: str,
        chat_type: str,
        last_message_id: int,
        now: float,
        succeeded: bool,
    ) -> None:
        def work(conn: sqlite3.Connection) -> None:
            if succeeded:
                conn.execute(
                    """
                    INSERT INTO channel_consolidation_cursors
                        (channel_slug, lanlan_name, platform, external_chat_id, chat_type,
                         last_message_id, memo_message_id, extracted_message_id,
                         last_consolidated_at, last_attempt_at, consecutive_failures, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
                    ON CONFLICT(channel_slug) DO UPDATE SET
                        lanlan_name = excluded.lanlan_name,
                        platform = excluded.platform,
                        external_chat_id = excluded.external_chat_id,
                        chat_type = excluded.chat_type,
                        last_message_id = MAX(channel_consolidation_cursors.last_message_id, excluded.last_message_id),
                        memo_message_id = MAX(channel_consolidation_cursors.memo_message_id, excluded.memo_message_id),
                        extracted_message_id = MAX(channel_consolidation_cursors.extracted_message_id, excluded.extracted_message_id),
                        pending_memo_key = '',
                        pending_memo_text = '',
                        last_consolidated_at = excluded.last_consolidated_at,
                        last_attempt_at = excluded.last_attempt_at,
                        consecutive_failures = 0,
                        updated_at = excluded.updated_at
                    """,
                    (
                        channel_slug,
                        lanlan_name,
                        platform,
                        external_chat_id,
                        chat_type,
                        last_message_id,
                        last_message_id,
                        last_message_id,
                        now,
                        now,
                        now,
                    ),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO channel_consolidation_cursors
                        (channel_slug, lanlan_name, platform, external_chat_id, chat_type,
                         last_message_id, last_consolidated_at, last_attempt_at, consecutive_failures, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, 0.0, ?, 1, ?)
                    ON CONFLICT(channel_slug) DO UPDATE SET
                        last_attempt_at = excluded.last_attempt_at,
                        consecutive_failures = channel_consolidation_cursors.consecutive_failures + 1,
                        updated_at = excluded.updated_at
                    """,
                    (channel_slug, lanlan_name, platform, external_chat_id, chat_type, last_message_id, now, now),
                )

        await self._ledger.run(work)
