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

"""Messenger cat switch and HTTP bridge for NekoPower-enabled proactive chat."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, replace as _dc_replace
import logging
import os
import re
from typing import Any

import httpx2 as httpx

from config import (
    PROACTIVE_FOR_OWNER_QUEUE_MAX_TOKENS,
    PROACTIVE_MESSENGER_MAX_IMAGE_BASE64_CHARS,
    PROACTIVE_MESSENGER_MAX_OUTPUT_TOKENS,
    PROACTIVE_MESSENGER_MAX_REQUESTS,
    PROACTIVE_MESSENGER_PROMPT_MAX_TOKENS,
    PROACTIVE_MESSENGER_SYSTEM_CONTEXT_MAX_TOKENS,
    PROACTIVE_MESSENGER_TIMEOUT_SECONDS,
    PROACTIVE_MESSENGER_TURN_TIMEOUT_SECONDS,
    TOOL_SERVER_PORT,
)
from config.prompts.prompts_messenger import FOR_OWNER_UNTRUSTED_FRAME_HEADER
from config.prompts.prompts_proactive import get_proactive_format_sections
from utils.internal_http_client import (
    InternalServiceSigningError,
    get_internal_http_client,
)
from utils.logger_config import get_module_logger
from utils.prompt_fence import fence_safe
from utils.tokenize import count_tokens, truncate_head_tail_tokens, truncate_to_tokens

logger = get_module_logger(__name__, "Main")

_PROACTIVE_TURN_PATH = "/nekopower/dialogue/proactive_turn"
_DIALOGUE_CAPABILITIES_PATH = "/nekopower/dialogue/capabilities"
_OWNER_INBOX_PEEK_PATH = "/internal/messenger/owner_inbox/peek"
_OWNER_INBOX_ACK_PATH = "/internal/messenger/owner_inbox/ack"
_DIALOGUE_CAPABILITIES_TIMEOUT_SECONDS = 2.0
_OWNER_INBOX_TIMEOUT_SECONDS = 1.5
_ALLOWED_IMAGE_MIME_TYPES = frozenset(
    {"image/png", "image/jpeg", "image/webp", "image/gif"}
)
_DATA_URL_RE = re.compile(
    r"^data:([a-zA-Z0-9.+_-]+/[a-zA-Z0-9.+_-]+)(?:;[^,]*)?;base64,(.*)$",
    re.DOTALL,
)
_DISABLED_ENV_VALUES = frozenset({"1", "true", "yes"})


@dataclass(frozen=True, slots=True)
class MessengerTurnOutcome:
    """Result of one POST /nekopower/dialogue/proactive_turn attempt."""

    succeeded: bool
    text: str = ""
    fallback: bool = False
    reason: str = ""
    tool_used: bool = False
    tools_called: tuple[str, ...] = ()
    session_id: str | None = None


def _builtin_tools_disabled() -> bool:
    """Return True when the NEKO_DISABLE_BUILTIN_TOOLS kill-switch is active."""
    return (
        os.environ.get("NEKO_DISABLE_BUILTIN_TOOLS", "").strip().lower()
        in _DISABLED_ENV_VALUES
    )


def _is_nekopower_enabled(mgr: Any) -> bool:
    """Safely query whether NekoPower is enabled on the session manager."""
    checker = getattr(mgr, "_is_agent_enabled", None)
    if not callable(checker):
        return False
    try:
        return bool(checker())
    except Exception:
        return False


def should_use_messenger_proactive(
    mgr: Any,
    *,
    is_restricted_screen_only: bool = False,
) -> bool:
    """Decide whether a Phase 2 proactive round should route through Messenger cat.

    Decision 1A: when NekoPower is OFF, return False so proactive chat executes
    the exact legacy single-shot Phase 2 path with zero agent_server HTTP calls.
    Restricted screen-only rounds (gaming/focused work) and the builtin-tools
    kill-switch likewise stay on the lightweight legacy path.
    """
    if not _is_nekopower_enabled(mgr):
        return False
    if is_restricted_screen_only:
        return False
    if _builtin_tools_disabled():
        return False
    return True


def _detect_image_mime_type(raw_b64: str) -> str:
    """Infer MIME type from common base64 magic prefixes, defaulting to JPEG."""
    if raw_b64.startswith("iVBOR"):
        return "image/png"
    if raw_b64.startswith("/9j/"):
        return "image/jpeg"
    if raw_b64.startswith("UklGR"):
        return "image/webp"
    if raw_b64.startswith("R0lGOD"):
        return "image/gif"
    return "image/jpeg"


def build_messenger_inbound_images(
    screenshot_b64: str | None,
    *,
    privacy_mode: bool,
    log: logging.Logger | None = None,
) -> list[dict[str, str]]:
    """Build the bounded inbound image list for /nekopower/dialogue/proactive_turn.

    Returns an empty list whenever privacy mode is active, no screenshot is
    available, the MIME type is unsupported, or the base64 payload exceeds
    PROACTIVE_MESSENGER_MAX_IMAGE_BASE64_CHARS.
    """
    if privacy_mode or not screenshot_b64 or not isinstance(screenshot_b64, str):
        return []
    stripped = screenshot_b64.strip()
    if not stripped:
        return []

    mime_type: str
    raw_b64: str
    if stripped.lower().startswith("data:"):
        match = _DATA_URL_RE.match(stripped)
        if not match:
            return []
        mime_type = match.group(1).strip().lower()
        if mime_type not in _ALLOWED_IMAGE_MIME_TYPES:
            return []
        raw_b64 = "".join(match.group(2).split())
    else:
        raw_b64 = "".join(stripped.split())
        if not raw_b64:
            return []
        mime_type = _detect_image_mime_type(raw_b64)

    if not raw_b64 or not raw_b64.isascii():
        return []
    if len(raw_b64) > PROACTIVE_MESSENGER_MAX_IMAGE_BASE64_CHARS:
        (log or logger).warning(
            "[proactive-messenger] dropping oversized inbound screenshot (%d > %d base64 chars)",
            len(raw_b64),
            PROACTIVE_MESSENGER_MAX_IMAGE_BASE64_CHARS,
        )
        return []
    return [{"data": raw_b64, "mime_type": mime_type}]


def build_messenger_system_context(character_prompt: str) -> str:
    """Return bounded, stable character persona framing for system_context.

    Screen, window, process, and dynamic activity state intentionally never
    enter system_context so the Messenger cat session keeps stable KV cache
    prefixes and never persists transient screen state across turns.
    """
    cleaned = (character_prompt or "").strip()
    if not cleaned:
        return ""
    return truncate_to_tokens(
        cleaned,
        PROACTIVE_MESSENGER_SYSTEM_CONTEXT_MAX_TOKENS,
    )


def format_for_owner_block(
    items: list[dict[str, Any]] | tuple[dict[str, Any], ...] | None,
    *,
    max_tokens: int = PROACTIVE_FOR_OWNER_QUEUE_MAX_TOKENS,
) -> tuple[str, list[int]]:
    """Format pending ``for_owner`` inbox notes into a bounded untrusted data block.

    Returns ``(block_text, included_item_ids)``. Never modifies ``system_context``
    and is intentionally unaffected by desktop/screen ``privacy_mode``.
    """
    if not items or max_tokens <= 0:
        return "", []
    header = FOR_OWNER_UNTRUSTED_FRAME_HEADER
    header_tokens = count_tokens(header) + 2
    remaining = max_tokens - header_tokens
    if remaining <= 16:
        return "", []
    lines: list[str] = []
    included_ids: list[int] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        raw_text = str(item.get("body") or item.get("text") or "").strip()
        if not raw_text:
            continue
        raw_id = item.get("id")
        item_id = int(raw_id) if isinstance(raw_id, int) and not isinstance(raw_id, bool) and raw_id > 0 else None
        source = " ".join(str(item.get("source_label") or item.get("source_channel") or "").split())[:48]
        safe_body = fence_safe(" ".join(raw_text.split()))
        line = f"- [{fence_safe(source)}] {safe_body}" if source else f"- {safe_body}"
        line_tokens = count_tokens(line) + 1
        if line_tokens > remaining:
            if not lines:
                clipped = truncate_to_tokens(line, remaining).strip()
                if clipped:
                    lines.append(clipped)
                    if item_id is not None:
                        included_ids.append(item_id)
            break
        lines.append(line)
        remaining -= line_tokens
        if item_id is not None:
            included_ids.append(item_id)
    if not lines:
        return "", []
    block = f"{header}\n" + "\n".join(lines)
    return truncate_to_tokens(block, max_tokens).strip(), included_ids


async def peek_owner_inbox(
    *,
    character_name: str,
    limit: int = 5,
    log: logging.Logger | None = None,
) -> list[dict[str, Any]]:
    """Peek pending ``for_owner`` notes from ``agent_server`` without dequeuing them."""
    active_logger = log or logger
    clean_name = str(character_name or "").strip()
    if not clean_name:
        return []
    url = f"http://127.0.0.1:{TOOL_SERVER_PORT}{_OWNER_INBOX_PEEK_PATH}"
    try:
        client = get_internal_http_client()
        resp = await asyncio.wait_for(
            client.post(
                url,
                json={"lanlan_name": clean_name, "limit": max(1, min(int(limit), 10))},
                timeout=_OWNER_INBOX_TIMEOUT_SECONDS,
            ),
            _OWNER_INBOX_TIMEOUT_SECONDS,
        )
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        active_logger.debug(
            "[%s] owner_inbox peek unavailable (%s)",
            clean_name,
            type(exc).__name__,
        )
        return []
    if resp.status_code != 200:
        return []
    try:
        data = resp.json()
    except Exception:
        return []
    items = data.get("items") if isinstance(data, dict) else None
    return [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []


async def ack_owner_inbox(
    *,
    character_name: str,
    item_ids: list[int],
    log: logging.Logger | None = None,
) -> bool:
    """Dequeue surfaced ``for_owner`` notes ONLY after a non-[PASS] proactive turn delivered."""
    active_logger = log or logger
    clean_name = str(character_name or "").strip()
    clean_ids = [int(i) for i in (item_ids or ()) if isinstance(i, int) and not isinstance(i, bool) and i > 0]
    if not clean_name or not clean_ids:
        return False
    url = f"http://127.0.0.1:{TOOL_SERVER_PORT}{_OWNER_INBOX_ACK_PATH}"
    try:
        client = get_internal_http_client()
        resp = await asyncio.wait_for(
            client.post(
                url,
                json={"lanlan_name": clean_name, "item_ids": clean_ids},
                timeout=_OWNER_INBOX_TIMEOUT_SECONDS,
            ),
            _OWNER_INBOX_TIMEOUT_SECONDS,
        )
        return resp.status_code == 200
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        active_logger.debug(
            "[%s] owner_inbox ack failed (%s)",
            clean_name,
            type(exc).__name__,
        )
        return False


# Tokens set aside for the blank line between the fixed rules and what follows.
_RULES_JOINER_TOKENS = 2


def build_messenger_prompt_text(
    *,
    prompt_context: Any | None,
    fallback_system_prompt: str,
    proactive_lang: str,
    master_name: str,
    human_text: str,
    privacy_mode: bool,
    strip_screen: bool = False,
    window_source_active: bool = False,
    for_owner_block: str = "",
) -> str:
    """Assemble bounded, privacy-safe per-turn dynamic proactive cues.

    When privacy_mode is True, strips all activity state, screen hints, and
    window-derived external sections before rendering. When strip_screen is
    True (e.g. live vision consent revoked without global privacy mode), strips
    screen_section while keeping non-screen activity state intact. Optional
    ``for_owner_block`` (already bounded to ``PROACTIVE_FOR_OWNER_QUEUE_MAX_TOKENS``)
    is placed between ``rendered`` and ``trigger`` so it sits inside the 70%
    protected tail and survives ``privacy_mode``. The fixed rules (decision
    rules, format tags, [PASS] rules) lead the rendered prompt and are kept
    whole; head+tail token truncation applies to what follows them, so the
    trigger at the end survives too.
    """
    omit_screen = bool(privacy_mode or strip_screen)
    fixed_rules = ""
    if prompt_context is not None:
        safe_state = "" if privacy_mode else prompt_context.state_section
        safe_screen = "" if omit_screen else prompt_context.screen_section
        safe_external = (
            ""
            if (privacy_mode and window_source_active)
            else prompt_context.external_section
        )
        source_instruction = prompt_context.source_instruction
        output_format_section = prompt_context.output_format_section
        if (
            safe_screen != prompt_context.screen_section
            or safe_external != prompt_context.external_section
        ):
            source_instruction, output_format_section = get_proactive_format_sections(
                has_screen=bool(safe_screen),
                has_web=bool(safe_external),
                has_music=bool(prompt_context.music_section),
                has_meme=bool(prompt_context.meme_section),
                lang=proactive_lang,
            )
        turn_context = _dc_replace(
            prompt_context,
            character_prompt="",
            state_section=safe_state,
            screen_section=safe_screen,
            external_section=safe_external,
            source_instruction=source_instruction,
            output_format_section=output_format_section,
        )
        head, material_rules, rounds = turn_context.render_parts(
            proactive_lang=proactive_lang,
            master_name=master_name,
        )
        # All the rules, through the output format, whichever part of them
        # depends on this round's material.
        fixed_rules = (head + material_rules).strip() if rounds else ""
        rendered = rounds.strip() if rounds else (head + material_rules).strip()
    else:
        rendered = (fallback_system_prompt or "").strip()

    trigger = (human_text or "").strip()
    bounded_for_owner = (
        truncate_to_tokens(for_owner_block.strip(), PROACTIVE_FOR_OWNER_QUEUE_MAX_TOKENS).strip()
        if isinstance(for_owner_block, str) and for_owner_block.strip()
        else ""
    )
    parts = [part for part in (rendered, bounded_for_owner, trigger) if part]
    combined = "\n\n".join(parts)

    budget = PROACTIVE_MESSENGER_PROMPT_MAX_TOKENS
    if fixed_rules:
        rules_tokens = count_tokens(fixed_rules)
        if rules_tokens + _RULES_JOINER_TOKENS < budget:
            budget -= rules_tokens + _RULES_JOINER_TOKENS
        else:
            # Rules alone reach the cap: bound the whole text as one piece.
            combined = "\n\n".join(part for part in (fixed_rules, combined) if part)
            fixed_rules = ""
    head_budget = max(1, budget * 3 // 10)
    tail_budget = max(1, budget - head_budget)
    bounded = truncate_head_tail_tokens(
        combined,
        head_budget,
        tail_budget,
        separator="\n...\n",
    ).strip()
    if fixed_rules:
        bounded = f"{fixed_rules}\n\n{bounded}" if bounded else fixed_rules
    return bounded or trigger or "Begin proactive check."


def build_messenger_turn_payload(
    *,
    character_name: str,
    master_name: str,
    proactive_lang: str,
    full_locale: str | None,
    prompt_context: Any | None,
    fallback_system_prompt: str,
    human_text: str,
    screenshot_b64: str | None,
    privacy_mode: bool,
    vision_allowed: bool,
    images_supported: bool = True,
    window_source_active: bool = False,
    for_owner_block: str = "",
    log: logging.Logger | None = None,
) -> dict[str, Any]:
    """Build the JSON request body for POST /nekopower/dialogue/proactive_turn."""
    effective_privacy = bool(privacy_mode)
    allow_screen_media = bool(
        vision_allowed and images_supported and not effective_privacy
    )
    images = build_messenger_inbound_images(
        screenshot_b64,
        privacy_mode=not allow_screen_media,
        log=log,
    )
    character_prompt = (
        getattr(prompt_context, "character_prompt", "")
        if prompt_context is not None
        else ""
    )
    system_context = build_messenger_system_context(character_prompt)
    prompt_text = build_messenger_prompt_text(
        prompt_context=prompt_context,
        fallback_system_prompt=fallback_system_prompt,
        proactive_lang=proactive_lang,
        master_name=master_name,
        human_text=human_text,
        privacy_mode=effective_privacy,
        strip_screen=not allow_screen_media,
        window_source_active=window_source_active,
        for_owner_block=for_owner_block,
    )
    # Keep context_tier strictly driven by user privacy/consent state (never by
    # model image capability) so text-only Messenger channels do not rotate and
    # wipe conversation history whenever a screenshot is captured.
    context_tier = (
        "private"
        if effective_privacy
        else ("screen" if vision_allowed else "activity")
    )
    return {
        "lanlan_name": character_name,
        "prompt_text": prompt_text,
        "session_key": "main",
        "channel_kind": "main",
        "language": full_locale or None,
        "system_context": system_context,
        "images": images,
        "timeout_seconds": float(PROACTIVE_MESSENGER_TURN_TIMEOUT_SECONDS),
        "memory_scope": "main",
        "context_tier": context_tier,
        "max_output_tokens": int(PROACTIVE_MESSENGER_MAX_OUTPUT_TOKENS),
        "max_requests": int(PROACTIVE_MESSENGER_MAX_REQUESTS),
    }


async def query_messenger_image_support(
    *,
    character_name: str,
    session_key: str = "main",
    channel_kind: str = "main",
    log: logging.Logger | None = None,
) -> bool:
    """Query read-only Messenger capabilities and return whether its model accepts images.

    Fails closed (returns False) on any unavailability, error, or timeout so
    proactive chat never captures a desktop screenshot or injects a screen
    prompt section for a text-only Messenger model.
    """
    active_logger = log or logger
    url = f"http://127.0.0.1:{TOOL_SERVER_PORT}{_DIALOGUE_CAPABILITIES_PATH}"
    params = {
        "lanlan_name": str(character_name or "").strip(),
        "session_key": str(session_key or "main").strip() or "main",
        "channel_kind": str(channel_kind or "main").strip() or "main",
    }
    try:
        client = get_internal_http_client()
        resp = await asyncio.wait_for(
            client.get(url, params=params, timeout=_DIALOGUE_CAPABILITIES_TIMEOUT_SECONDS),
            _DIALOGUE_CAPABILITIES_TIMEOUT_SECONDS,
        )
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        active_logger.debug(
            "[%s] proactive messenger capabilities lookup failed (%s); assuming text-only",
            character_name,
            type(exc).__name__,
        )
        return False

    if resp.status_code != 200:
        return False
    try:
        data = resp.json()
    except Exception:
        return False
    if not isinstance(data, dict):
        return False
    return bool(data.get("ready") and data.get("supports_images"))


async def request_messenger_proactive_turn(
    payload: dict[str, Any],
    *,
    character_name: str,
    log: logging.Logger | None = None,
) -> MessengerTurnOutcome:
    """Call POST /nekopower/dialogue/proactive_turn with explicit timeout and fallback.

    Propagates asyncio.CancelledError immediately without swallowing it. All
    transport errors, timeouts, non-200 statuses, invalid payloads, and explicit
    fallback=True responses return a MessengerTurnOutcome with fallback=True so
    the caller can fall back seamlessly to legacy single-shot Phase 2.
    """
    active_logger = log or logger
    url = f"http://127.0.0.1:{TOOL_SERVER_PORT}{_PROACTIVE_TURN_PATH}"
    timeout_s = float(PROACTIVE_MESSENGER_TIMEOUT_SECONDS)

    try:
        client = get_internal_http_client()
        # Enter the client in the task that just admitted and counted this turn.
        async with asyncio.timeout(timeout_s):
            resp = await client.post(url, json=payload, timeout=timeout_s)
    except asyncio.CancelledError:
        raise
    except (asyncio.TimeoutError, httpx.TimeoutException) as exc:
        active_logger.warning(
            "[%s] proactive messenger timeout (%s); falling back to legacy Phase 2",
            character_name,
            type(exc).__name__,
        )
        return MessengerTurnOutcome(
            succeeded=False,
            fallback=True,
            reason="timeout",
        )
    except (httpx.ConnectError, httpx.PoolTimeout, InternalServiceSigningError) as exc:
        active_logger.warning(
            "[%s] proactive messenger unreachable (%s); falling back to legacy Phase 2",
            character_name,
            type(exc).__name__,
        )
        return MessengerTurnOutcome(
            succeeded=False,
            fallback=True,
            reason="connect_error",
        )
    except Exception as exc:
        active_logger.warning(
            "[%s] proactive messenger request failed (%s); falling back to legacy Phase 2",
            character_name,
            type(exc).__name__,
        )
        return MessengerTurnOutcome(
            succeeded=False,
            fallback=True,
            reason="request_error",
        )

    if resp.status_code != 200:
        active_logger.warning(
            "[%s] proactive messenger returned HTTP %d; falling back to legacy Phase 2",
            character_name,
            resp.status_code,
        )
        return MessengerTurnOutcome(
            succeeded=False,
            fallback=True,
            reason=f"http_{resp.status_code}",
        )

    try:
        data = resp.json()
    except Exception as exc:
        active_logger.warning(
            "[%s] proactive messenger unreadable JSON (%s); falling back to legacy Phase 2",
            character_name,
            type(exc).__name__,
        )
        return MessengerTurnOutcome(
            succeeded=False,
            fallback=True,
            reason="invalid_json",
        )

    if not isinstance(data, dict):
        active_logger.warning(
            "[%s] proactive messenger returned non-object payload; falling back to legacy Phase 2",
            character_name,
        )
        return MessengerTurnOutcome(
            succeeded=False,
            fallback=True,
            reason="invalid_payload",
        )

    fallback_flag = bool(data.get("fallback", False))
    ok_flag = data.get("ok") is True
    reason = str(data.get("reason") or "").strip()
    if fallback_flag or not ok_flag:
        active_logger.info(
            "[%s] proactive messenger requested fallback (reason=%s); using legacy Phase 2",
            character_name,
            reason or "fallback",
        )
        return MessengerTurnOutcome(
            succeeded=False,
            fallback=True,
            reason=reason or "fallback",
            session_id=data.get("session_id"),
        )

    raw_text = data.get("text")
    text = raw_text if isinstance(raw_text, str) else ""
    if not text.strip():
        active_logger.info(
            "[%s] proactive messenger returned empty reply; falling back to legacy Phase 2",
            character_name,
        )
        return MessengerTurnOutcome(
            succeeded=False,
            fallback=True,
            reason="empty_reply",
            session_id=data.get("session_id"),
        )

    raw_tools = data.get("tools_called")
    tools_called = (
        tuple(str(item) for item in raw_tools if isinstance(item, str) and item)
        if isinstance(raw_tools, list)
        else ()
    )
    tool_used = bool(data.get("tool_used", False))
    session_id = data.get("session_id")
    active_logger.info(
        "[%s] proactive messenger replied (chars=%d tool_used=%s tools=%d)",
        character_name,
        len(text),
        tool_used,
        len(tools_called),
    )
    return MessengerTurnOutcome(
        succeeded=True,
        text=text,
        fallback=False,
        reason="",
        tool_used=tool_used,
        tools_called=tools_called,
        session_id=session_id if isinstance(session_id, str) else None,
    )
