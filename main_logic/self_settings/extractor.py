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

from config.prompts._gender import gendered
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
_VALID_CLAIM_OPERATIONS = frozenset({"set", "undo", "restore_default"})

# Hard LLM input/output token budgets and latency cap (v5.2 §3 ④ / §8.4 #2).
SELF_SETTINGS_EXTRACTOR_INPUT_MAX_TOKENS = 128
SELF_SETTINGS_EXTRACTOR_HINTS_MAX_TOKENS = 256
SELF_SETTINGS_EXTRACTOR_OUTPUT_MAX_TOKENS = 180
SELF_SETTINGS_EXTRACTOR_TIMEOUT_SECONDS = 4.0

# Three-way extractor outcomes for turn-check sidecar routing.
EXTRACTION_STATUS_MATCHED = "matched"
EXTRACTION_STATUS_NO_SETTING_MATCH = "no_setting_match"
EXTRACTION_STATUS_UNAVAILABLE = "unavailable"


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


@dataclass(frozen=True)
class TurnCheckExtractionResult:
    """Three-way extraction outcome for the self-settings turn-check sidecar.

    ``status`` is strictly one of ``"matched"``, ``"no_setting_match"``, or
    ``"unavailable"``. Only ``"no_setting_match"`` (parseable JSON whose key
    did not resolve to any ``SETTING_SPECS`` entry) is eligible for external
    fallback over ZMQ ``:48963``.
    """

    status: str
    intent: ExtractedIntent | None = None
    setting_key: str | None = None
    reason: str = ""
    used_llm: bool = False
    claimed_value: Any = None
    claimed_value_provided: bool = False
    operation_kind: str = "set"
    operation_kind_explicit: bool = False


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


def _parse_confidence(parsed: dict[str, Any]) -> float:
    try:
        conf = float(parsed.get("confidence", 0.8))
        if not math.isfinite(conf):
            return 0.5
        return conf
    except (TypeError, ValueError, OverflowError):
        return 0.5


def _parse_explicit_confidence(parsed: dict[str, Any]) -> float | None:
    """Parse an explicitly provided finite numeric confidence in [0, 1], or None if missing/invalid."""
    if "confidence" not in parsed:
        return None
    raw = parsed.get("confidence")
    if isinstance(raw, bool) or raw is None or not isinstance(raw, (int, float, str)):
        return None
    try:
        conf = float(raw)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(conf):
        return None
    return max(0.0, min(1.0, conf))


async def _call_extractor_llm(
    *,
    action_hint: str,
    clean_req: str,
    raw_user_text: str = "",
    raw_reply_text: str = "",
    voices_hint: str = "",
    presets_hint: str = "",
    config_manager: Any = None,
) -> tuple[dict[str, Any] | None, str, bool, str]:
    """Call the ``recognition`` tier small model and return ``(parsed_json, error_reason, user_text_truncated, bounded_user)``."""
    from utils.config_manager import get_config_manager
    from utils.llm_client import HumanMessage, SystemMessage, create_chat_llm_async

    cm = config_manager or get_config_manager()
    try:
        cfg = await cm.aget_model_api_config("recognition")
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.debug("self_settings extractor recognition config unavailable: %s", type(exc).__name__)
        return None, "config_unavailable", False, ""
    if not isinstance(cfg, dict):
        return None, "config_unavailable", False, ""
    model = cfg.get("model")
    api_key = cfg.get("api_key")
    base_url = cfg.get("base_url")
    if not model or (not api_key and cfg.get("provider_type") != "chatgpt"):
        return None, "unconfigured", False, ""

    bounded_request = truncate_to_tokens(clean_req, SELF_SETTINGS_EXTRACTOR_INPUT_MAX_TOKENS)
    normalized_raw_user_text = (raw_user_text or "").strip()
    bounded_user = truncate_to_tokens(normalized_raw_user_text, SELF_SETTINGS_EXTRACTOR_INPUT_MAX_TOKENS)
    user_text_truncated = bool(normalized_raw_user_text) and (bounded_user != normalized_raw_user_text)
    bounded_reply = truncate_to_tokens((raw_reply_text or "").strip(), SELF_SETTINGS_EXTRACTOR_INPUT_MAX_TOKENS)
    reply_section = f"Assistant reply: {bounded_reply}\n" if bounded_reply else ""
    bounded_voices = truncate_to_tokens((voices_hint or "").strip(), SELF_SETTINGS_EXTRACTOR_HINTS_MAX_TOKENS)
    bounded_presets = truncate_to_tokens((presets_hint or "").strip(), SELF_SETTINGS_EXTRACTOR_HINTS_MAX_TOKENS)

    user_prompt = SELF_SETTINGS_EXTRACTOR_USER_TEMPLATE.format(
        action=action_hint,
        request_text=bounded_request,
        user_text=bounded_user or "(empty)",
        reply_section=reply_section,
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
            api_protocol=cfg.get("api_protocol"),
        )
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.debug("self_settings extractor LLM init failed: %s", type(exc).__name__)
        return None, "llm_init_failed", user_text_truncated, bounded_user

    try:
        async with llm:
            resp = await asyncio.wait_for(
                llm.ainvoke([
                    SystemMessage(content=gendered(SELF_SETTINGS_EXTRACTOR_SYSTEM_PROMPT)),
                    HumanMessage(content=user_prompt),
                ]),
                timeout=SELF_SETTINGS_EXTRACTOR_TIMEOUT_SECONDS,
            )
        raw_content = getattr(resp, "content", "") or ""
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.debug("self_settings extractor LLM call failed: %s", type(exc).__name__)
        return None, "llm_call_failed", user_text_truncated, bounded_user

    parsed = _parse_llm_json(raw_content)
    if parsed is None:
        return None, "invalid_json", user_text_truncated, bounded_user
    return parsed, "", user_text_truncated, bounded_user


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
    caller_action = (action or "").strip().lower()
    if caller_action not in _VALID_ACTIONS:
        return None

    clean_req = (request or "").strip()
    if caller_action in ("get", "set", "undo") and not clean_req:
        return None

    parsed, _err, user_text_truncated, bounded_user = await _call_extractor_llm(
        action_hint=caller_action,
        clean_req=clean_req,
        raw_user_text=raw_user_text,
        voices_hint=voices_hint,
        presets_hint=presets_hint,
        config_manager=config_manager,
    )
    if parsed is None:
        return None

    raw_key = parsed.get("key")
    spec = resolve_setting_spec(raw_key if isinstance(raw_key, str) else None)
    has_value_key = "value" in parsed
    out_value = parsed.get("value") if has_value_key else None
    conf = _parse_confidence(parsed)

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


async def extract_turn_check_lookup_intent(
    *,
    request: str,
    raw_user_text: str = "",
    raw_reply_text: str = "",
    classify_claim_operation: bool = False,
    voices_hint: str = "",
    presets_hint: str = "",
    hints_provider: Callable[[], Awaitable[tuple[str, str]]] | None = None,
    config_manager: Any = None,
) -> TurnCheckExtractionResult:
    """Resolve a read-only ``action="get"`` spec for ``unable`` / ``claimed_done`` turn checks.

    Never mutates, never requires ``"value"``, and separates ``matched``,
    ``no_setting_match`` (eligible for external fallback), and ``unavailable``
    (never falls back to external). For ``claimed_done`` checks, also parses
    ``operation_kind`` (``"set"`` / ``"undo"`` / ``"restore_default"``) from
    the same single LLM call.
    """
    clean_req = (request or "").strip()
    if not clean_req:
        return TurnCheckExtractionResult(status=EXTRACTION_STATUS_UNAVAILABLE, reason="empty_request")

    needs_claim_classification = bool(
        classify_claim_operation and ((raw_user_text or "").strip() or (raw_reply_text or "").strip())
    )
    exact_spec = resolve_exact_canonical_key(clean_req)
    # Non-writable (guided/denied) keys never depend on operation_kind, so keep
    # their 0-LLM exact-key fast path even when classify_claim_operation=True.
    if exact_spec is not None and (not exact_spec.is_writable or not needs_claim_classification):
        return TurnCheckExtractionResult(
            status=EXTRACTION_STATUS_MATCHED,
            intent=ExtractedIntent(
                action="get",
                key=exact_spec.key,
                value=None,
                user_requested_this_change=False,
                confidence=1.0,
                raw_request=clean_req,
                used_llm=False,
                value_provided=False,
            ),
            setting_key=exact_spec.key,
            used_llm=False,
        )

    resolved_voices_hint = voices_hint
    resolved_presets_hint = presets_hint
    if hints_provider is not None and not resolved_voices_hint and not resolved_presets_hint:
        try:
            resolved_voices_hint, resolved_presets_hint = await hints_provider()
        except Exception as exc:
            logger.debug("self_settings turn-check hints provider failed: %s", type(exc).__name__)

    parsed, err_reason, _user_truncated, _bounded_user = await _call_extractor_llm(
        action_hint="get",
        clean_req=clean_req,
        raw_user_text=raw_user_text,
        raw_reply_text=raw_reply_text,
        voices_hint=resolved_voices_hint,
        presets_hint=resolved_presets_hint,
        config_manager=config_manager,
    )
    if parsed is None:
        return TurnCheckExtractionResult(
            status=EXTRACTION_STATUS_UNAVAILABLE,
            setting_key=exact_spec.key if exact_spec is not None else None,
            reason=err_reason or "unavailable",
            used_llm=err_reason in ("llm_call_failed", "invalid_json"),
        )

    if "key" not in parsed:
        return TurnCheckExtractionResult(
            status=EXTRACTION_STATUS_UNAVAILABLE,
            setting_key=exact_spec.key if exact_spec is not None else None,
            reason="missing_key",
            used_llm=True,
        )
    raw_key = parsed.get("key")
    if raw_key is not None and not isinstance(raw_key, str):
        return TurnCheckExtractionResult(
            status=EXTRACTION_STATUS_UNAVAILABLE,
            setting_key=exact_spec.key if exact_spec is not None else None,
            reason="invalid_key_type",
            used_llm=True,
        )
    if isinstance(raw_key, str) and not raw_key.strip():
        return TurnCheckExtractionResult(
            status=EXTRACTION_STATUS_UNAVAILABLE,
            setting_key=exact_spec.key if exact_spec is not None else None,
            reason="missing_key",
            used_llm=True,
        )
    spec = resolve_setting_spec(raw_key) or exact_spec
    if spec is None:
        return TurnCheckExtractionResult(
            status=EXTRACTION_STATUS_NO_SETTING_MATCH,
            reason="no_setting_match",
            used_llm=True,
        )

    # Ordinary claimed_done lookups without a stated target value still emit
    # `"value": null` (locked by test_r2_3). Keep claimed_value_provided=False
    # for null; explicit undo and reset-to-default claims are distinguished by
    # the structured `operation_kind` field returned by the same LLM call.
    raw_claimed = parsed.get("value") if "value" in parsed else None
    claimed_provided = "value" in parsed and raw_claimed is not None
    raw_op = parsed.get("operation_kind")
    op_explicit = False
    if raw_op is None or (isinstance(raw_op, str) and not raw_op.strip()):
        op_kind = "set"
    elif isinstance(raw_op, str) and raw_op.strip().lower() in _VALID_CLAIM_OPERATIONS:
        op_kind = raw_op.strip().lower()
        op_explicit = True
    else:
        if classify_claim_operation and spec.is_writable:
            return TurnCheckExtractionResult(
                status=EXTRACTION_STATUS_UNAVAILABLE,
                reason="invalid_operation_kind",
                setting_key=spec.key,
                used_llm=True,
            )
        op_kind = "set"
    return TurnCheckExtractionResult(
        status=EXTRACTION_STATUS_MATCHED,
        intent=ExtractedIntent(
            action="get",
            key=spec.key,
            value=None,
            user_requested_this_change=False,
            confidence=_parse_confidence(parsed),
            raw_request=clean_req,
            used_llm=True,
            value_provided=False,
        ),
        setting_key=spec.key,
        used_llm=True,
        claimed_value=raw_claimed if claimed_provided else None,
        claimed_value_provided=claimed_provided,
        operation_kind=op_kind,
        operation_kind_explicit=op_explicit,
    )


async def extract_turn_check_promised_intent(
    *,
    request: str,
    raw_user_text: str = "",
    voices_hint: str = "",
    presets_hint: str = "",
    hints_provider: Callable[[], Awaitable[tuple[str, str]]] | None = None,
    config_manager: Any = None,
) -> TurnCheckExtractionResult:
    """Resolve a sidecar-only ``promised`` self-settings intent (``set`` or ``undo`` only).

    The main 2-parameter tool ``_VALID_ACTIONS`` remains untouched. Never
    degrades into ``get``/``list``, distinguishes ``invalid_value`` (matched
    spec with omitted value) from ``no_setting_match``, and separates
    ``unavailable`` (model/config/parse failures) so broken extractors never
    trigger external fallback.
    """
    from utils.turn_check import has_external_subject_cue, looks_like_settings_request

    clean_req = (request or "").strip()
    if not clean_req:
        return TurnCheckExtractionResult(status=EXTRACTION_STATUS_UNAVAILABLE, reason="empty_request")

    resolved_voices_hint = voices_hint
    resolved_presets_hint = presets_hint
    if hints_provider is not None and not resolved_voices_hint and not resolved_presets_hint:
        try:
            resolved_voices_hint, resolved_presets_hint = await hints_provider()
        except Exception as exc:
            logger.debug("self_settings turn-check hints provider failed: %s", type(exc).__name__)

    parsed, err_reason, user_text_truncated, bounded_user = await _call_extractor_llm(
        action_hint="set or undo",
        clean_req=clean_req,
        raw_user_text=raw_user_text,
        voices_hint=resolved_voices_hint,
        presets_hint=resolved_presets_hint,
        config_manager=config_manager,
    )
    if parsed is None:
        return TurnCheckExtractionResult(
            status=EXTRACTION_STATUS_UNAVAILABLE,
            reason=err_reason or "unavailable",
            used_llm=err_reason in ("llm_call_failed", "invalid_json"),
        )

    raw_action_val = parsed.get("action")
    if raw_action_val is not None and not isinstance(raw_action_val, str):
        return TurnCheckExtractionResult(
            status=EXTRACTION_STATUS_UNAVAILABLE,
            reason="invalid_action",
            used_llm=True,
        )
    raw_action = (raw_action_val or "").strip().lower()
    if raw_action not in ("", "set", "undo"):
        return TurnCheckExtractionResult(
            status=EXTRACTION_STATUS_UNAVAILABLE,
            reason="invalid_action",
            used_llm=True,
        )
    chosen_action = "undo" if raw_action == "undo" else "set"
    if "key" not in parsed:
        return TurnCheckExtractionResult(
            status=EXTRACTION_STATUS_UNAVAILABLE,
            reason="missing_key",
            used_llm=True,
        )
    raw_key = parsed.get("key")
    if raw_key is not None and not isinstance(raw_key, str):
        return TurnCheckExtractionResult(
            status=EXTRACTION_STATUS_UNAVAILABLE,
            reason="invalid_key_type",
            used_llm=True,
        )
    if isinstance(raw_key, str) and not raw_key.strip():
        return TurnCheckExtractionResult(
            status=EXTRACTION_STATUS_UNAVAILABLE,
            reason="missing_key",
            used_llm=True,
        )
    has_raw_key = isinstance(raw_key, str) and bool(raw_key.strip())
    spec = resolve_setting_spec(raw_key)
    has_value_key = "value" in parsed
    out_value = parsed.get("value") if has_value_key else None
    conf = _parse_confidence(parsed)
    user_requested = (
        bool(bounded_user)
        and not user_text_truncated
        and (parsed.get("user_requested_this_change") is True)
    )

    if chosen_action == "undo":
        # Hard code lock 2: a non-empty unrecognized key never degrades to latest rollback.
        if has_raw_key and spec is None:
            return TurnCheckExtractionResult(
                status=EXTRACTION_STATUS_NO_SETTING_MATCH,
                reason="no_setting_match",
                used_llm=True,
            )
        if spec is not None:
            return TurnCheckExtractionResult(
                status=EXTRACTION_STATUS_MATCHED,
                intent=ExtractedIntent(
                    action="undo",
                    key=spec.key,
                    value=None,
                    user_requested_this_change=user_requested,
                    confidence=conf,
                    raw_request=clean_req,
                    used_llm=True,
                    value_provided=False,
                ),
                setting_key=spec.key,
                used_llm=True,
            )
        # Untargeted rollback ("restore the setting you just changed"): only matched
        # when the model explicitly returned a valid finite numeric confidence >= 0.5
        # with null key AND local cues confirm it is about app settings rather than
        # an external app.
        explicit_conf = _parse_explicit_confidence(parsed)
        if explicit_conf is None:
            return TurnCheckExtractionResult(
                status=EXTRACTION_STATUS_UNAVAILABLE,
                reason="missing_confidence",
                used_llm=True,
            )
        if explicit_conf < 0.5:
            return TurnCheckExtractionResult(
                status=EXTRACTION_STATUS_UNAVAILABLE,
                reason="low_confidence_undo",
                used_llm=True,
            )
        if (
            looks_like_settings_request(raw_user_text, clean_req)
            and not has_external_subject_cue(raw_user_text, clean_req)
        ):
            return TurnCheckExtractionResult(
                status=EXTRACTION_STATUS_MATCHED,
                intent=ExtractedIntent(
                    action="undo",
                    key=None,
                    value=None,
                    user_requested_this_change=user_requested,
                    confidence=explicit_conf,
                    raw_request=clean_req,
                    used_llm=True,
                    value_provided=False,
                ),
                setting_key=None,
                used_llm=True,
            )
        return TurnCheckExtractionResult(
            status=EXTRACTION_STATUS_NO_SETTING_MATCH,
            reason="no_setting_match",
            used_llm=True,
        )

    # chosen_action == "set"
    if spec is None:
        return TurnCheckExtractionResult(
            status=EXTRACTION_STATUS_NO_SETTING_MATCH,
            reason="no_setting_match",
            used_llm=True,
        )
    if spec.is_writable and not has_value_key:
        # Matched a valid writable setting spec, but no target value was supplied:
        # MUST NOT fall back to external task dispatch.
        return TurnCheckExtractionResult(
            status=EXTRACTION_STATUS_MATCHED,
            intent=None,
            setting_key=spec.key,
            reason="invalid_value",
            used_llm=True,
        )

    return TurnCheckExtractionResult(
        status=EXTRACTION_STATUS_MATCHED,
        intent=ExtractedIntent(
            action="set",
            key=spec.key,
            value=out_value,
            user_requested_this_change=user_requested,
            confidence=conf,
            raw_request=clean_req,
            used_llm=True,
            value_provided=has_value_key,
        ),
        setting_key=spec.key,
        used_llm=True,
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
