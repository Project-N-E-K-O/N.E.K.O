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

"""Lean intent extractor for self-settings (v5.2).

Zero regex NLP parsing:
- 0-LLM fast path ONLY for ``action="list"``, empty-target ``action="undo"``,
  and exact canonical key ``action="get"``.
- All natural-language ``get`` / ``set`` / ``undo`` calls invoke a single
  ``recognition``-tier LLM call (``max_completion_tokens=180``, ``timeout=4.0``,
  zero ``temperature``) that also evaluates ``user_requested_this_change`` against
  the current turn's ``raw_user_text`` (v5.2 §8.1 #2).
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import json
import math
from typing import Any, Awaitable, Callable

from config.prompts.prompts_self_settings import (
    SELF_SETTINGS_EXTRACTOR_SYSTEM_PROMPT,
    SELF_SETTINGS_EXTRACTOR_USER_TEMPLATE,
)
from main_logic.self_settings.registry import (
    resolve_exact_canonical_key,
    resolve_setting_spec,
)
from utils.icebreaker_free_text import extract_first_json_object, strip_json_fence
from utils.logger_config import get_module_logger
from utils.tokenize import truncate_to_tokens

logger = get_module_logger(__name__, "Main")

_VALID_ACTIONS = frozenset({"list", "get", "set", "undo"})

# Hard LLM input/output token budgets and latency cap (v5.2 §3 ④ / §8.4 #2).
SELF_SETTINGS_EXTRACTOR_INPUT_MAX_TOKENS = 128
SELF_SETTINGS_EXTRACTOR_HINTS_MAX_TOKENS = 256
SELF_SETTINGS_EXTRACTOR_OUTPUT_MAX_TOKENS = 180
SELF_SETTINGS_EXTRACTOR_TIMEOUT_SECONDS = 4.0


@dataclass(frozen=True)
class ExtractedIntent:
    """Normalized intent returned by the fast path or the recognition-tier extractor."""

    action: str
    key: str | None = None
    value: Any = None
    user_requested_this_change: bool = False
    confidence: float = 1.0
    raw_request: str = ""
    used_llm: bool = False
    value_provided: bool = True


def extract_fast_path(
    *,
    action: str,
    request: str,
) -> ExtractedIntent | None:
    """Zero-LLM fast path strictly limited to list, empty-target undo, and exact canonical key get."""
    norm_action = (action or "").strip().lower()
    if norm_action not in _VALID_ACTIONS:
        return None

    clean_req = (request or "").strip()

    if norm_action == "list":
        return ExtractedIntent(
            action="list",
            key=None,
            value=None,
            user_requested_this_change=False,
            confidence=1.0,
            raw_request=clean_req,
            used_llm=False,
            value_provided=False,
        )

    if norm_action == "undo" and not clean_req:
        # Empty-target undo bypasses the LLM; because raw_user_text was not
        # verified by the extractor, user_requested_this_change stays False so
        # even LOW-tier rollbacks confirm through a card rather than mutating silently.
        return ExtractedIntent(
            action="undo",
            key=None,
            value=None,
            user_requested_this_change=False,
            confidence=1.0,
            raw_request="",
            used_llm=False,
            value_provided=False,
        )

    if norm_action == "get" and clean_req:
        exact_spec = resolve_exact_canonical_key(clean_req)
        if exact_spec is not None:
            return ExtractedIntent(
                action="get",
                key=exact_spec.key,
                value=None,
                user_requested_this_change=False,
                confidence=1.0,
                raw_request=clean_req,
                used_llm=False,
                value_provided=False,
            )

    return None


def _parse_llm_json(raw_content: str) -> dict[str, Any] | None:
    candidate = extract_first_json_object(raw_content) or strip_json_fence(raw_content)
    if not candidate:
        return None
    try:
        parsed = json.loads(candidate)
    except (TypeError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


async def extract_intent_with_llm(
    *,
    action: str,
    request: str,
    raw_user_text: str = "",
    voices_hint: str = "",
    presets_hint: str = "",
    config_manager: Any = None,
) -> ExtractedIntent | None:
    """Invoke the ``recognition`` tier small model to extract intent and verify user authorization."""
    from utils.config_manager import get_config_manager
    from utils.llm_client import HumanMessage, SystemMessage, create_chat_llm_async

    caller_action = (action or "").strip().lower()
    if caller_action not in _VALID_ACTIONS:
        return None

    clean_req = (request or "").strip()
    if caller_action in ("get", "set", "undo") and not clean_req:
        return None

    cm = config_manager or get_config_manager()
    try:
        cfg = await cm.aget_model_api_config("recognition")
    except Exception as exc:
        logger.debug("self_settings extractor recognition config unavailable: %s", type(exc).__name__)
        return None
    if not isinstance(cfg, dict):
        return None
    model = cfg.get("model")
    api_key = cfg.get("api_key")
    base_url = cfg.get("base_url")
    if not model or (not api_key and cfg.get("provider_type") != "chatgpt"):
        return None

    bounded_request = truncate_to_tokens(clean_req, SELF_SETTINGS_EXTRACTOR_INPUT_MAX_TOKENS)
    normalized_raw_user_text = (raw_user_text or "").strip()
    bounded_user = truncate_to_tokens(normalized_raw_user_text, SELF_SETTINGS_EXTRACTOR_INPUT_MAX_TOKENS)
    user_text_truncated = bool(normalized_raw_user_text) and (bounded_user != normalized_raw_user_text)
    bounded_voices = truncate_to_tokens((voices_hint or "").strip(), SELF_SETTINGS_EXTRACTOR_HINTS_MAX_TOKENS)
    bounded_presets = truncate_to_tokens((presets_hint or "").strip(), SELF_SETTINGS_EXTRACTOR_HINTS_MAX_TOKENS)

    user_prompt = SELF_SETTINGS_EXTRACTOR_USER_TEMPLATE.format(
        action=caller_action,
        request_text=bounded_request,
        user_text=bounded_user or "(empty)",
        voices_hint=bounded_voices or "(none)",
        presets_hint=bounded_presets or "(none)",
    )

    try:
        llm = await create_chat_llm_async(
            model,
            base_url,
            api_key,
            max_completion_tokens=SELF_SETTINGS_EXTRACTOR_OUTPUT_MAX_TOKENS,
            timeout=SELF_SETTINGS_EXTRACTOR_TIMEOUT_SECONDS,
            provider_type=cfg.get("provider_type"),
        )
    except Exception as exc:
        logger.debug("self_settings extractor LLM init failed: %s", type(exc).__name__)
        return None

    try:
        async with llm:
            resp = await asyncio.wait_for(
                llm.ainvoke([
                    SystemMessage(content=SELF_SETTINGS_EXTRACTOR_SYSTEM_PROMPT),
                    HumanMessage(content=user_prompt),
                ]),
                timeout=SELF_SETTINGS_EXTRACTOR_TIMEOUT_SECONDS,
            )
        raw_content = getattr(resp, "content", "") or ""
    except Exception as exc:
        logger.debug("self_settings extractor LLM call failed: %s", type(exc).__name__)
        return None

    parsed = _parse_llm_json(raw_content)
    if parsed is None:
        return None

    raw_key = parsed.get("key")
    spec = resolve_setting_spec(raw_key if isinstance(raw_key, str) else None)
    has_value_key = "value" in parsed
    out_value = parsed.get("value") if has_value_key else None

    try:
        conf = float(parsed.get("confidence", 0.8))
        if not math.isfinite(conf):
            conf = 0.5
    except (TypeError, ValueError, OverflowError):
        conf = 0.5

    # Hard code lock 1: action="get" can NEVER mutate or open a confirmation card.
    if caller_action == "get":
        if spec is None:
            return None
        return ExtractedIntent(
            action="get",
            key=spec.key,
            value=None,
            user_requested_this_change=False,
            confidence=conf,
            raw_request=clean_req,
            used_llm=True,
            value_provided=False,
        )

    # Hard code lock 2: targeted action="undo" with unrecognized key NEVER degrades to latest rollback.
    if caller_action == "undo":
        if spec is None:
            return None
        user_requested = (
            bool(bounded_user)
            and not user_text_truncated
            and (parsed.get("user_requested_this_change") is True)
        )
        return ExtractedIntent(
            action="undo",
            key=spec.key,
            value=None,
            user_requested_this_change=user_requested,
            confidence=conf,
            raw_request=clean_req,
            used_llm=True,
            value_provided=False,
        )

    # Hard code lock 3: action="set" requires a resolved key (writable, guided, or denied),
    # and writable keys must include an explicit "value" key (explicit JSON null still means
    # reset-to-default, while an omitted "value" key is rejected rather than silently resetting).
    if spec is None:
        return None
    if spec.is_writable and not has_value_key:
        return None

    # Strict boolean check: auto-apply requires a non-empty, untruncated current-turn user
    # utterance AND explicit JSON boolean true from the extractor.
    user_requested = (
        bool(bounded_user)
        and not user_text_truncated
        and (parsed.get("user_requested_this_change") is True)
    )
    return ExtractedIntent(
        action="set",
        key=spec.key,
        value=out_value,
        user_requested_this_change=user_requested,
        confidence=conf,
        raw_request=clean_req,
        used_llm=True,
        value_provided=has_value_key,
    )


async def extract_self_settings_intent(
    *,
    action: str,
    request: str,
    raw_user_text: str = "",
    voices_hint: str = "",
    presets_hint: str = "",
    hints_provider: Callable[[], Awaitable[tuple[str, str]]] | None = None,
    config_manager: Any = None,
) -> ExtractedIntent | None:
    """Resolve 2-param tool arguments via strict 0-LLM fast path or one recognition-tier LLM call."""
    fast = extract_fast_path(action=action, request=request)
    if fast is not None:
        return fast

    norm_action = (action or "").strip().lower()
    if norm_action not in _VALID_ACTIONS:
        return None
    if not (request or "").strip():
        return None

    resolved_voices_hint = voices_hint
    resolved_presets_hint = presets_hint
    if hints_provider is not None and not resolved_voices_hint and not resolved_presets_hint:
        try:
            resolved_voices_hint, resolved_presets_hint = await hints_provider()
        except Exception as exc:
            logger.debug("self_settings extractor hints provider failed: %s", type(exc).__name__)

    return await extract_intent_with_llm(
        action=norm_action,
        request=request,
        raw_user_text=raw_user_text,
        voices_hint=resolved_voices_hint,
        presets_hint=resolved_presets_hint,
        config_manager=config_manager,
    )
