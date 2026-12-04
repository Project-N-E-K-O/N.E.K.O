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
  performs all 3 Decision 1C writes:
    (a) ``channel:<subject_key>:<YYYY-MM-DD>`` experience card,
    (b) ``<= 200 tok`` idempotent ``owner-dm-memo:<id>`` into ``/cache/{name}``,
    (c) Stage-1 ``extract_owner_dm_facts`` for owner-sent inbound messages ONLY
        (``<= 40``/batch, up to ``owner_dm_extract_max_batches`` batches per pass).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import sqlite3
import time
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import Any

from config import nekopower_settings as settings
from config.prompts.prompts_messenger import (
    CHANNEL_CONSOLIDATION_SYSTEM_PROMPT,
    detect_sensitive_note_line,
)
from nekopower.host.ledger import Ledger
from nekopower.host.memory_bridge import MemoryBridge, NullMemoryBridge

logger = logging.getLogger(__name__)

ConsolidationLlmFn = Callable[[str, str], Awaitable[str]]
UiNoticeFallbackFn = Callable[[str, str, str], Awaitable[None]]

_OWNER_EXTRACT_BATCH_SIZE = 40
_MAX_CHANNELS_PER_TICK = 8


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


async def default_consolidation_llm(system_prompt: str, user_prompt: str) -> str:
    """Call the configured ``memory`` tier LLM without touching task-agent free daily quota."""
    from utils.config_manager import get_config_manager
    from utils.llm_client import HumanMessage, SystemMessage, create_chat_llm_async
    from utils.token_tracker import llm_call_context
    from utils.tokenize import truncate_to_tokens

    api_cfg = await asyncio.to_thread(get_config_manager(migrate=False).get_model_api_config, "memory")
    if not isinstance(api_cfg, dict) or not api_cfg.get("model") or not api_cfg.get("api_key"):
        raise RuntimeError("memory_model_not_configured")

    timeout_s = float(settings.MESSENGER_CONSOLIDATION_TIMEOUT_SECONDS)
    output_cap = int(settings.MESSENGER_CONSOLIDATION_OUTPUT_MAX_TOKENS)
    bounded_user = await asyncio.to_thread(
        truncate_to_tokens,
        str(user_prompt or ""),
        int(settings.MESSENGER_CONSOLIDATION_INPUT_MAX_TOKENS) + 512,
    )
    llm = None
    try:
        async with asyncio.timeout(timeout_s):
            llm = await create_chat_llm_async(
                str(api_cfg["model"]),
                api_cfg.get("base_url") or "",
                str(api_cfg["api_key"]),
                max_completion_tokens=output_cap,
                timeout=timeout_s,
                max_retries=0,
                provider_type=api_cfg.get("provider_type"),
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

    async def _list_candidate_channels(self) -> list[dict[str, Any]]:
        """Return distinct channels in ``channel_messages`` that have unconsolidated rows."""

        def work(conn: sqlite3.Connection) -> list[dict[str, Any]]:
            rows = conn.execute(
                """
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
                    COALESCE(c.last_consolidated_at, 0.0) AS last_consolidated_at
                FROM channel_messages m
                LEFT JOIN channel_consolidation_cursors c
                    ON c.channel_slug = m.channel_slug
                WHERE m.id > COALESCE(c.last_message_id, 0)
                GROUP BY m.channel_slug
                ORDER BY COALESCE(c.last_consolidated_at, 0.0) ASC, MIN(m.created_at) ASC
                LIMIT ?
                """,
                (_MAX_CHANNELS_PER_TICK * 2,),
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
                    }
                )
            return out

        return await self._ledger.run(work)

    async def _is_channel_due(self, info: dict[str, Any], now: float) -> bool:
        """Apply per-channel 8h interval + 10m quiet tail / 1h max wait (no night quiet window)."""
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
        """Consolidate all due external channels (up to ``_MAX_CHANNELS_PER_TICK`` per pass)."""
        now = float(self._clock())
        candidates = await self._list_candidate_channels()
        processed = 0
        skipped = 0
        failed = 0
        details: list[dict[str, Any]] = []
        for info in candidates:
            if processed >= _MAX_CHANNELS_PER_TICK:
                break
            if not force and not await self._is_channel_due(info, now):
                skipped += 1
                continue
            outcome = await self.consolidate_channel(info["channel_slug"], now=now)
            details.append(outcome)
            if outcome.get("status") == "consolidated":
                processed += 1
            elif outcome.get("status") in ("empty", "not_due", "busy"):
                skipped += 1
            else:
                failed += 1
        return {
            "processed": processed,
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

        def load_batch(conn: sqlite3.Connection) -> tuple[int, list[dict[str, Any]], str]:
            cur_row = conn.execute(
                "SELECT last_message_id FROM channel_consolidation_cursors WHERE channel_slug = ?",
                (channel_slug,),
            ).fetchone()
            cursor_id = int(cur_row["last_message_id"]) if cur_row is not None else 0
            rows = conn.execute(
                "SELECT id, platform, external_chat_id, chat_type, lanlan_name, direction, "
                "sender_id, sender_name, text, created_at "
                "FROM channel_messages "
                "WHERE channel_slug = ? AND id > ? "
                "ORDER BY id ASC LIMIT 500",
                (channel_slug, cursor_id),
            ).fetchall()
            items = [dict(r) for r in rows]
            display_name = ""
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
            return cursor_id, items, display_name

        cursor_id, raw_rows, display_name = await self._ledger.run(load_batch)
        if not raw_rows:
            return {"channel_slug": channel_slug, "status": "empty"}

        platform = str(raw_rows[0].get("platform") or "").strip().lower()
        external_chat_id = str(raw_rows[0].get("external_chat_id") or "").strip()
        chat_type = str(raw_rows[0].get("chat_type") or "group").strip().lower()
        lanlan_name = next((str(r.get("lanlan_name") or "").strip() for r in raw_rows if str(r.get("lanlan_name") or "").strip()), "")
        if not platform or not external_chat_id or not lanlan_name:
            return {"channel_slug": channel_slug, "status": "missing_metadata"}

        # Fail-closed live owner verification via trust_store (Decision 1C).
        is_verified_owner_dm = False
        if chat_type == "dm":
            account_id = f"{platform}:{external_chat_id}"
            try:
                profile = await self._memory_bridge.get_trust_profile(account_id)
                is_verified_owner_dm = isinstance(profile, dict) and profile.get("is_owner") is True
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - fail closed
                is_verified_owner_dm = False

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

        def _pack_window() -> tuple[list[dict[str, Any]], list[str], list[str], int]:
            selected_rows: list[dict[str, Any]] = []
            formatted_lines: list[str] = []
            owner_msgs: list[str] = []
            used_tokens = 0
            for row in raw_rows:
                row_text = str(row.get("text") or "").strip()
                if not row_text:
                    selected_rows.append(row)
                    continue
                is_owner_inbound = (
                    is_verified_owner_dm
                    and str(row.get("direction") or "") == "inbound"
                    and str(row.get("sender_id") or "").strip() == external_chat_id
                )
                if is_owner_inbound and len(owner_msgs) >= max_owner_msgs and selected_rows:
                    # Stop at the owner-extraction batch boundary so remaining owner messages
                    # stay ahead of the cursor for the next consolidation cycle.
                    break
                direction = str(row.get("direction") or "inbound")
                who = (
                    lanlan_name
                    if direction == "outbound"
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
                    owner_msgs.append(row_text)
            last_id = int(selected_rows[-1]["id"]) if selected_rows else cursor_id
            return selected_rows, formatted_lines, owner_msgs, last_id

        selected_rows, formatted_lines, owner_inbound_msgs, batch_last_msg_id = await asyncio.to_thread(_pack_window)
        if not selected_rows:
            return {"channel_slug": channel_slug, "status": "empty"}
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
        user_payload = (
            f"Channel: {fence_safe(channel_label)} (platform={platform}, chat_type={chat_type}, "
            f"is_owner_dm={'true' if is_verified_owner_dm else 'false'})\n"
            f"Messages:\n" + "\n".join(formatted_lines)
        )

        try:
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

        title = _sanitize_for_memory(str(parsed.get("title") or "")) or f"{channel_label} chat"
        summary = _sanitize_for_memory(str(parsed.get("summary") or ""))
        outcome = _sanitize_for_memory(str(parsed.get("outcome") or ""))
        if not summary:
            summary = title

        # 1. Write shared experience card (ALL channels), tagged with forget_keys=[subject_key].
        subject_key = channel_subject_key(platform, external_chat_id, chat_type)
        start_ts = float(selected_rows[0].get("created_at") or now)
        end_ts = float(selected_rows[-1].get("created_at") or now)
        day_iso = datetime.fromtimestamp(end_ts, tz=timezone.utc).strftime("%Y-%m-%d")
        exp_key = f"channel:{subject_key}:{day_iso}"
        exp_res = await self._memory_bridge.write_channel_experience(
            lanlan_name,
            key=exp_key,
            title=title,
            summary=summary,
            outcome=outcome,
            status="completed",
            event_start_at=datetime.fromtimestamp(start_ts, tz=timezone.utc).isoformat(),
            event_end_at=datetime.fromtimestamp(end_ts, tz=timezone.utc).isoformat(),
            forget_keys=[subject_key],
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

        # 2. Decision 1C: Verified Owner DM extra writes (idempotent memo + Stage-1 owner-only fact extract).
        memo_written = False
        extracted_count = 0
        if is_verified_owner_dm:
            raw_memo = _sanitize_for_memory(str(parsed.get("owner_dm_memo") or "")) or summary
            bounded_memo = await asyncio.to_thread(
                truncate_to_tokens,
                raw_memo,
                int(settings.MESSENGER_OWNER_DM_MEMO_MAX_TOKENS),
            )
            slug_hash = hashlib.sha256(channel_slug.encode("utf-8")).hexdigest()[:12]
            idem_key = f"owner-dm-memo:{slug_hash}-{batch_last_msg_id}"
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

            # Stage-1 owner-only HumanMessage extraction in <=40 batches, capped at max_extract_batches.
            for idx in range(0, len(owner_inbound_msgs), _OWNER_EXTRACT_BATCH_SIZE):
                chunk = owner_inbound_msgs[idx : idx + _OWNER_EXTRACT_BATCH_SIZE]
                ext_res = await self._memory_bridge.extract_owner_dm_facts(
                    lanlan_name,
                    platform=platform,
                    sender_id=external_chat_id,
                    messages=chunk,
                )
                if not isinstance(ext_res, dict) or not ext_res.get("ok"):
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
                extracted_count += int(ext_res.get("processed") or len(chunk))

        # 3. Enqueue for_owner[] items (or UI notice fallback when NekoPower is disabled).
        raw_for_owner = parsed.get("for_owner")
        for_owner_enqueued = 0
        if isinstance(raw_for_owner, list):
            nekopower_active = self._is_nekopower_enabled()
            for item in raw_for_owner[:2]:
                clean_item = _sanitize_for_memory(str(item or ""))
                if not clean_item:
                    continue
                if nekopower_active:
                    await self._ledger.enqueue_owner_inbox(
                        lanlan_name,
                        clean_item,
                        source_kind="channel_consolidation",
                        source_channel=channel_slug,
                        source_label=channel_label,
                    )
                    for_owner_enqueued += 1
                elif self._ui_notice_fallback is not None:
                    try:
                        await self._ui_notice_fallback(lanlan_name, clean_item, channel_label)
                        for_owner_enqueued += 1
                    except Exception:  # noqa: BLE001 - best-effort UI fallback
                        logger.debug("[ChannelConsolidation] UI fallback notice failed for %s", channel_slug)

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
                         last_message_id, last_consolidated_at, last_attempt_at, consecutive_failures, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
                    ON CONFLICT(channel_slug) DO UPDATE SET
                        lanlan_name = excluded.lanlan_name,
                        platform = excluded.platform,
                        external_chat_id = excluded.external_chat_id,
                        chat_type = excluded.chat_type,
                        last_message_id = MAX(channel_consolidation_cursors.last_message_id, excluded.last_message_id),
                        last_consolidated_at = excluded.last_consolidated_at,
                        last_attempt_at = excluded.last_attempt_at,
                        consecutive_failures = 0,
                        updated_at = excluded.updated_at
                    """,
                    (channel_slug, lanlan_name, platform, external_chat_id, chat_type, last_message_id, now, now, now),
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
