# -*- coding: utf-8 -*-
"""Drawing Guess HTTP endpoints and compatibility facade.

The drawing_guess services own rounds, turn decisions and model calls.
This module validates requests and binds host hooks at call time. Existing
waiters, tests and the external game route share the same session objects.
"""

from __future__ import annotations

import asyncio
import random
import time
import uuid
from typing import Any
from xml.etree import ElementTree as ET  # noqa: F401
from xml.sax.saxutils import quoteattr  # noqa: F401

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse  # noqa: F401

from config.prompts._gender import prompt_character
from config.prompts.prompts_drawing_guess import (  # noqa: F401
    DRAWING_GUESS_CHAT_EXTRA_RULES,
    DRAWING_GUESS_CONTEXT_BEGIN,
    DRAWING_GUESS_CONTEXT_END,
    DRAWING_GUESS_GAME_LINE_EXTRA_RULES,
    DRAWING_GUESS_PLAN_RETRY_RULES,
    DRAWING_GUESS_SVG_RETRY_RULES,
    DRAWING_GUESS_WORD_DATA,
    build_drawing_guess_character_profile_section,
    build_drawing_guess_character_system_prompt,
    build_drawing_guess_drawing_review_system_prompt,
    build_drawing_guess_input_intent_system_prompt,
    build_drawing_guess_plan_system_prompt,
    build_drawing_guess_svg_system_prompt,
    build_drawing_guess_vision_system_prompt,
    get_drawing_guess_event_roles,
    get_drawing_guess_scene_premise,
)
from config.prompts.prompts_drawing_guess import (
    get_drawing_guess_fallback_line as _localized_line,
)
from main_logic.mini_game_sdk import run_isolated_structured_output  # noqa: F401
from services.game import drawing_guess_words as _dg_words_svc
from services.game.drawing_guess import rounds as _rounds
from services.game.drawing_guess import turns as _turns
from services.game.drawing_guess.vision import VISION_GUESS_MAX_CANDIDATES  # noqa: F401
from services.game.drawing_guess_svg import (  # noqa: F401
    _DRAWING_PLAN_COMMON_KEYS,
    _DRAWING_PLAN_ELEMENT_TYPES,
    _DRAWING_PLAN_GEOMETRY_KEYS,
    _DRAWING_PLAN_PATH_ARITY,
    _DRAWING_PLAN_PATH_TOKEN_RE,
    _DRAWING_PLAN_SAFE_HEX_RE,
    _DRAWING_PLAN_SAFE_PATH_RE,
    _DRAWING_PLAN_STYLE_ALIASES,
    _DRAWING_PLAN_TOP_LEVEL_KEYS,
    _SVG_ALLOWED_ATTRS,
    _SVG_ALLOWED_TAGS,
    _SVG_COMMON_ATTRS,
    _SVG_DRAWING_TAGS,
    _SVG_NUMERIC_ATTRS,
    _SVG_REPAIR_DROP_TAGS,
    _SVG_REPAIR_LEAF_TAGS,
    _SVG_SAFE_COLOR_WORD_RE,
    _SVG_SAFE_HEX_RE,
    _SVG_SAFE_NUMBER_RE,
    _SVG_SAFE_PATH_RE,
    _SVG_SAFE_POINTS_RE,
    _SVG_SAFE_RGB_RE,
    _SVG_SAFE_TRANSFORM_RE,
    _SVG_SAFE_VIEWBOX_RE,
    DRAWING_PLAN_HEIGHT,
    DRAWING_PLAN_MAX_BYTES,
    DRAWING_PLAN_MAX_ELEMENTS,
    DRAWING_PLAN_MAX_PATH_CHARS,
    DRAWING_PLAN_MAX_PATH_COMMANDS,
    DRAWING_PLAN_MAX_POINTS_PER_ELEMENT,
    DRAWING_PLAN_MAX_STROKE_WIDTH,
    DRAWING_PLAN_MAX_TOTAL_POINTS,
    DRAWING_PLAN_VERSION,
    DRAWING_PLAN_WIDTH,
    GAME_CHAT_MAX_HISTORY_ITEMS,
    GAME_CHAT_MAX_TEXT_CHARS,
    MEMORY_SUMMARY_MAX_CHARS,
    MEMORY_SUMMARY_TIMEOUT_SECONDS,
    MODEL_SVG_MAX_ATTR_LENGTH,
    MODEL_SVG_MAX_BYTES,
    MODEL_SVG_MAX_CAPTION_CHARS,
    MODEL_SVG_MAX_DEPTH,
    MODEL_SVG_MAX_ELEMENTS,
    MODEL_SVG_MAX_PATHS,
    VISION_GUESS_MAX_DATA_URL_CHARS,
)
from services.game.drawing_guess_words import (  # noqa: F401
    _AI_DRAWING_REVIEW_KEY,
    _AI_GUESS_TRANSITION_LOCALE_KEY,
    _AI_GUESS_TRANSITION_ROUND_KEY,
    _LIVE_BUSY_KEY,
    _LIVE_IDLE_PHASES,
    _SESSION_LOCK_KEY,
    _USER_GUESS_TRANSITION_LOCALE_KEY,
    _USER_GUESS_TRANSITION_ROUND_KEY,
    _WORD_BY_ID,
    _WORD_IDS,
    MAX_AI_GUESS_ATTEMPTS,
    ROUND_AI_GUESS_SECONDS,
    ROUND_DRAW_SECONDS,
    ROUND_GUESS_SECONDS,
    SESSION_CLEANUP_INTERVAL_SECONDS,
    SESSION_TTL_SECONDS,
    SUPPORTED_LOCALES,
    USER_DRAW_OPTION_COUNT,
    WORD_DEDUP_POOL_SIZE,
    WORD_DEDUP_ROLLOVER_REMAINING,
    WORDS,
    DrawingGuessWord,
    _drawing_guess_sessions,
)
from utils.character_name import PROFILE_NAME_MAX_UNITS, validate_character_name  # noqa: F401
from utils.game_route_state import (
    _get_active_game_route_state,
    _get_route_lock,
    game_route_identity_mismatch_reason,
)
from utils.logger_config import get_module_logger

from .memory_policy import _GAME_MEMORY_ARCHIVE_OWNER_FEATURE  # noqa: F401
from .route_lifecycle import _TAKEOVER_CALLBACK_INBOX_KEY  # noqa: F401

router = APIRouter(prefix="/api/game/drawing_guess", tags=["drawing_guess"])
logger = get_module_logger(__name__, "Game")

DRAWING_PLAN_MODEL_TIMEOUT_SECONDS = 30.0
GAME_CHAT_TIMEOUT_SECONDS = 16.0
# Allow slower compatible endpoints to finish a short character reply. The
# browser's input/timeout requests allow 30s, including intent classification.
GAME_EVENT_LINE_TIMEOUT_SECONDS = 16.0
INPUT_INTENT_TIMEOUT_SECONDS = 8.0
AI_GUESS_FEEDBACK_HINT_CONFIDENCE = 0.6
AI_GUESS_MODEL_BUDGET_SECONDS = float(ROUND_AI_GUESS_SECONDS)
TEXT_GUESS_TIMEOUT_SECONDS = float(ROUND_AI_GUESS_SECONDS)
VISION_GUESS_TIMEOUT_SECONDS = float(ROUND_AI_GUESS_SECONDS)
DRAWING_REVIEW_TIMEOUT_SECONDS = 24.0
DRAWING_REVIEW_MAX_COMPLETION_TOKENS = 260
DRAWING_REVIEW_MIN_CONFIDENCE = 0.55
MAX_AI_DRAWING_REVISIONS = 1

_session_cleanup_task: asyncio.Task[None] | None = None


# Re-export extracted Drawing Guess helpers on the facade module for caller and monkeypatch compatibility.
from . import (
    _drawing_guess_svg as _drawing_guess_svg_mod,
)
from . import (
    _drawing_guess_words as _drawing_guess_words_mod,
)
from ._drawing_guess_models import (  # noqa: F401
    _adopt_pending_ai_drawing_review,
    _ai_drawing_review_candidates,
    _ai_drawing_review_response,
    _build_ai_drawing_review_messages,
    _build_drawing_guess_chat_prompts,
    _build_drawing_guess_game_line_prompts,
    _build_drawing_guess_plan_prompts,
    _build_drawing_guess_plan_retry_prompt,
    _build_drawing_guess_plan_revision_prompts,
    _build_drawing_guess_plan_revision_retry_prompt,
    _build_drawing_guess_svg_prompts,
    _build_drawing_guess_svg_retry_prompt,
    _build_game_input_intent_prompts,
    _build_text_context_guess_prompts,
    _build_vision_guess_messages,
    _build_vision_guess_prompt_parts,
    _cache_ai_drawing_review_result,
    _call_drawing_guess_plan_model,
    _classify_game_input_intent,
    _drawing_guess_character_profile_section,
    _drawing_guess_character_system_prompt,
    _drawing_guess_context_payload,
    _drawing_guess_live_inbox,
    _drawing_vision_scope,
    _drawing_with_review_pending,
    _empty_live_lines,
    _fallback_svg,
    _generate_model_drawing,
    _generate_model_drawing_revision,
    _generate_persona_chat_line,
    _generate_persona_game_line,
    _generate_summary_evaluation,
    _generate_text_context_guess,
    _generate_vision_guess,
    _live_prompt_snapshot,
    _parse_ai_drawing_review_payload,
    _parse_game_input_intent_payload,
    _parse_vision_guess_payload,
    _recent_drawing_context_payload,
    _render_live_audience_messages,
    _resolve_vision_guess_word,
    _return_live_callbacks,
    _review_ai_drawing,
    _run_drawing_plan_attempts,
    _sanitize_persona_line,
    _summary_evaluation_fallback,
    _validate_model_drawing_output,
    _vision_guess_candidates,
    _wrong_word,
)
from ._drawing_guess_svg import (  # noqa: F401
    _append_game_chat,
    _bounded_vision_image_data_url,
    _build_drawing_guess_memory_summary,
    _drawing_guess_chat_public_details,
    _drawing_guess_event_roles,
    _drawing_guess_memory_label,
    _drawing_guess_round_memory_consent,
    _drawing_guess_scene_premise,
    _drawing_plan_coordinate,
    _drawing_plan_object_from_payload,
    _drawing_plan_svg_number,
    _drawing_plan_to_svg,
    _drawing_plan_visible_color,
    _extract_svg_fragment,
    _is_repairable_svg_reference_reason,
    _is_safe_svg_attr_value,
    _is_safe_svg_color,
    _is_svg_text_leak,
    _iter_balanced_json_object_candidates,
    _local_xml_name,
    _maybe_write_drawing_guess_memory_summary,
    _normalize_drawing_plan_color,
    _normalize_drawing_plan_number,
    _normalize_drawing_plan_path,
    _normalize_memory_consent,
    _normalize_repaired_svg_attr,
    _parse_json_object_payload,
    _parse_model_drawing_plan_payload,
    _parse_model_svg_payload,
    _post_drawing_guess_memory_summary,
    _recent_game_chat_payload,
    _repair_svg_xml_tree,
    _sanitize_drawing_plan,
    _sanitize_memory_summary_text,
    _sanitize_model_svg,
    _sanitize_svg_element,
    _serialize_svg_element,
    _strip_json_fence,
    _strip_repairable_svg_references,
    _svg_attr_has_external_reference,
    _SvgRepairParser,
    _truncate_text,
    _validated_drawing_from_plan,
    _wrap_svg,
)
from ._drawing_guess_words import (  # noqa: F401
    _AI_RETRY_HINT_RE,
    _ALIAS_NEGATION_SUFFIXES,
    _CJK_ALIAS_NEGATION_RE,
    _CJK_ALIAS_PREFIX_CHARS,
    _CJK_ALIAS_SUFFIX_CHARS,
    _CJK_CHAR_RE,
    _HAN_INNER_SPACE_RE,
    _KOREAN_AFFIRMATIVE_QUESTION_SUFFIXES,
    _SPACED_ALIAS_NEGATION_RE,
    _TEXT_NORMALIZER_RE,
    _USER_GUESS_INTENT_RE,
    _USER_GUESS_SUCCESS_LINE_RE,
    _WORD_EXTRA_ALIASES,
    _acquire_session_lock,
    _activate_word_cycle_pool,
    _alias_is_negated,
    _cjk_boundary_ok,
    _cleanup_sessions,
    _collapse_han_spaces,
    _contains_alias_with_guess_boundary,
    _contains_alias_with_output_boundary,
    _draw_word_ids_from_cycle,
    _draw_words_from_cycle,
    _drawing_guess_route_identity_error,
    _drawing_guess_session_identity_error,
    _ensure_user_word_options,
    _exclude_word_id_from_cycle,
    _extract_explicit_classifier_guess,
    _extract_user_guess_word,
    _fold_guess_text,
    _get_session_lock,
    _guard_hidden_answer_model_line,
    _has_unscored_user_guess_success,
    _has_user_guess_intent,
    _hidden_answer_for_model_output,
    _is_ai_retry_hint,
    _is_direct_answer_request,
    _is_hint_request,
    _is_hint_request_legacy,
    _looks_like_compact_word_guess,
    _matches_exact_word_alias,
    _matches_word,
    _mentions_word_alias,
    _model_output_mentions_word,
    _new_word_cycle_state,
    _normalize_guess_text,
    _normalize_locale,
    _normalize_word_cycle_state,
    _payload,
    _peek_word_ids_from_cycle,
    _pick_round_words,
    _pick_user_word_options,
    _public_round_state,
    _public_word_cycle_state,
    _require_session,
    _reset_word_cycle_state,
    _resolve_round_locale,
    _rollover_word_cycle_pool_if_needed,
    _score_payload,
    _sdk_bound_drawing_guess_session_is_current,
    _session_cleanup_loop,
    _session_key,
    _shuffled_word_ids,
    _spaced_guess_text,
    _sync_active_route_state,
    _touch,
    _unique_valid_word_ids,
    _user_word_options_public,
    _validate_drawing_guess_mutation,
    _word_aliases,
    _word_label,
    _word_public,
)

# Expose facade dataclass to sibling modules for runtime typing.get_type_hints() without circular imports.
_drawing_guess_words_mod.DrawingGuessWord = DrawingGuessWord
_drawing_guess_svg_mod.DrawingGuessWord = DrawingGuessWord


def _round_access() -> _rounds.RoundAccess:
    """Resolve hooks here so changing a facade binding affects the next request."""
    return _rounds.RoundAccess(
        require_session=_require_session,
        resolve_locale=_resolve_round_locale,
        acquire_lock=_acquire_session_lock,
        identity_error=_drawing_guess_session_identity_error,
        public_state=_public_round_state,
        sync_state=_sync_active_route_state,
    )


def _live_services():
    # Load the callback transport only if the idle round has an audience.
    from main_logic.proactive_delivery import callback_is_expired
    from main_logic.watch_together import live as live_lines

    return callback_is_expired, live_lines


@router.on_event("startup")
async def _start_session_cleanup_task() -> None:
    global _session_cleanup_task
    if _session_cleanup_task is None or _session_cleanup_task.done():
        _session_cleanup_task = asyncio.create_task(
            _session_cleanup_loop(),
            name="drawing_guess_session_cleanup",
        )


@router.on_event("shutdown")
async def _stop_session_cleanup_task() -> None:
    global _session_cleanup_task
    task = _session_cleanup_task
    _session_cleanup_task = None
    if task is None:
        return
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


@router.post("/round/start")
async def drawing_guess_round_start(request: Request):
    data = await _payload(request)
    validation_error = _validate_drawing_guess_mutation(request, data)
    if validation_error is not None:
        return validation_error
    return await _rounds.start_round(
        data,
        access=_round_access(),
        cleanup_sessions_fn=_cleanup_sessions,
        memory_consent_fn=_drawing_guess_round_memory_consent,
        route_identity_error_fn=_drawing_guess_route_identity_error,
        sessions_fn=lambda: _drawing_guess_sessions,
        active_route_fn=_get_active_game_route_state,
        route_lock_fn=_get_route_lock,
        mismatch_reason_fn=game_route_identity_mismatch_reason,
        clock=time.time,
        new_round_id=uuid.uuid4,
    )


@router.post("/ai-draw")
async def drawing_guess_ai_draw(request: Request):
    data = await _payload(request)
    validation_error = _validate_drawing_guess_mutation(request, data)
    if validation_error is not None:
        return validation_error
    return await _rounds.draw(data, access=_round_access(), draw_fn=_drawing_guess_ai_draw_locked)


async def _drawing_guess_ai_draw_locked(
    data: dict[str, Any], session: dict[str, Any], locale: str
) -> dict[str, Any]:
    with prompt_character(session.get("lanlan_name")):
        return await _rounds._drawing_guess_ai_draw_locked(
            data,
            session,
            locale,
            access=_round_access(),
            generate_drawing_fn=_generate_model_drawing,
            game_line_fn=_generate_persona_game_line,
            log=logger,
        )


@router.post("/ai-draw/review")
async def drawing_guess_ai_draw_review(request: Request):
    data = await _payload(request)
    validation_error = _validate_drawing_guess_mutation(request, data)
    if validation_error is not None:
        return validation_error
    return await _rounds.review_drawing(
        data, access=_round_access(), review_fn=_drawing_guess_ai_draw_review_in_background
    )


async def _drawing_guess_ai_draw_review_in_background(
    data: dict[str, Any],
    session: dict[str, Any],
    locale: str,
) -> dict[str, Any]:
    return await _rounds._drawing_guess_ai_draw_review_in_background(
        data,
        session,
        locale,
        access=_round_access(),
        max_revisions=MAX_AI_DRAWING_REVISIONS,
        review_response_fn=_ai_drawing_review_response,
        revise_drawing_fn=_generate_model_drawing_revision,
        review_drawing_fn=_review_ai_drawing,
    )


async def _handle_drawing_guess_input_payload(data: dict[str, Any]) -> dict[str, Any]:
    return await _rounds._handle_drawing_guess_input_payload(
        data, access=_round_access(), handle_input_fn=_handle_drawing_guess_input_payload_locked
    )


async def _handle_drawing_guess_input_payload_locked(
    data: dict[str, Any],
    session: dict[str, Any],
    locale: str,
    text: str,
) -> dict[str, Any]:
    with prompt_character(session.get("lanlan_name")):
        return await _turns._handle_drawing_guess_input_payload_locked(
            data,
            session,
            locale,
            text,
            public_state_fn=_public_round_state,
            hint_confidence=AI_GUESS_FEEDBACK_HINT_CONFIDENCE,
            classify_intent_fn=_classify_game_input_intent,
            extract_classifier_guess_fn=_extract_explicit_classifier_guess,
            extract_guess_fn=_extract_user_guess_word,
            chat_line_fn=_generate_persona_chat_line,
            game_line_fn=_generate_persona_game_line,
            vision_turn_fn=_run_drawing_guess_vision_turn,
        )


@router.post("/input")
async def drawing_guess_input(request: Request):
    data = await _payload(request)
    validation_error = _validate_drawing_guess_mutation(request, data)
    if validation_error is not None:
        return validation_error
    return await _handle_drawing_guess_input_payload(data)


async def handle_external_drawing_guess_transcript(
    character_name: str,
    session_id: str,
    text: str,
    *,
    route_state: dict[str, Any] | None = None,
    request_id: str | None = None,
    source: str = "external_voice_route",
    kind: str = "user-voice",
) -> dict[str, Any]:
    return await _rounds.handle_external_drawing_guess_transcript(
        character_name,
        session_id,
        text,
        route_state=route_state,
        request_id=request_id,
        source=source,
        kind=kind,
        sessions_fn=lambda: _drawing_guess_sessions,
        submit_input_fn=_handle_drawing_guess_input_payload,
    )


@router.post("/live")
async def drawing_guess_live(request: Request):
    """Speak held plugin responses during an idle drawing-guess gap."""
    data = await _payload(request)
    validation_error = _validate_drawing_guess_mutation(request, data)
    if validation_error is not None:
        return validation_error
    return await _rounds.live(
        data,
        access=_round_access(),
        live_inbox_fn=_drawing_guess_live_inbox,
        game_line_fn=_generate_persona_game_line,
        session_lock_fn=_get_session_lock,
        load_live_fn=_live_services,
        render_callbacks_fn=_render_live_audience_messages,
        log=logger,
    )


@router.post("/choose-word")
async def drawing_guess_choose_word(request: Request):
    data = await _payload(request)
    validation_error = _validate_drawing_guess_mutation(request, data)
    if validation_error is not None:
        return validation_error
    return await _rounds.choose_word(
        data, access=_round_access(), choose_word_fn=_drawing_guess_choose_word_locked
    )


def _drawing_guess_choose_word_locked(
    data: dict[str, Any],
    session: dict[str, Any],
    locale: str,
) -> dict[str, Any]:
    """Delegate locked word selection to the Drawing Guess domain service."""
    return _dg_words_svc._choose_word_for_session(
        data,
        session,
        locale,
        public_round_state_fn=_public_round_state,
        ensure_options_fn=_ensure_user_word_options,
        options_public_fn=_user_word_options_public,
        sync_active_route_state_fn=_sync_active_route_state,
    )


@router.post("/timeout")
async def drawing_guess_timeout(request: Request):
    data = await _payload(request)
    validation_error = _validate_drawing_guess_mutation(request, data)
    if validation_error is not None:
        return validation_error
    return await _rounds.timeout(
        data, access=_round_access(), timeout_fn=_handle_drawing_guess_timeout_payload
    )


def _store_user_guess_transition_result(
    session: dict[str, Any],
    locale: str,
    result: dict[str, Any],
) -> None:
    """Delegate caching of the user-guess transition payload."""
    _dg_words_svc._store_user_guess_transition_result(session, locale, result)


def _user_guess_transition_result(
    session: dict[str, Any],
    locale: str,
) -> dict[str, Any] | None:
    """Delegate recovery/re-localization of the user-guess transition payload."""
    return _dg_words_svc._user_guess_transition_result(
        session,
        locale,
        localized_line_fn=_localized_line,
        public_round_state_fn=_public_round_state,
        options_public_fn=_user_word_options_public,
    )


def _store_ai_guess_transition_result(
    session: dict[str, Any],
    locale: str,
    result: dict[str, Any],
) -> None:
    """Delegate caching of the AI-guess transition payload."""
    _dg_words_svc._store_ai_guess_transition_result(session, locale, result)


def _ai_guess_transition_result(
    session: dict[str, Any],
    locale: str,
) -> dict[str, Any]:
    """Delegate recovery/re-localization of the AI-guess transition payload."""
    return _dg_words_svc._ai_guess_transition_result(
        session,
        locale,
        localized_line_fn=_localized_line,
        summary_evaluation_fallback_fn=_summary_evaluation_fallback,
        public_round_state_fn=_public_round_state,
    )


async def _handle_drawing_guess_timeout_payload(
    *,
    data: dict[str, Any],
    session: dict[str, Any],
    locale: str,
) -> dict[str, Any]:
    with prompt_character(session.get("lanlan_name")):
        return await _turns._handle_drawing_guess_timeout_payload(
            data=data,
            session=session,
            locale=locale,
            public_state_fn=_public_round_state,
            ai_transition_fn=_ai_guess_transition_result,
            game_line_fn=_generate_persona_game_line,
            settle_timeout_fn=_settle_drawing_guess_ai_timeout,
            user_transition_fn=_user_guess_transition_result,
        )


async def _settle_drawing_guess_ai_timeout(
    *,
    data: dict[str, Any],
    session: dict[str, Any],
    locale: str,
) -> dict[str, Any]:
    return await _turns._settle_drawing_guess_ai_timeout(
        data=data,
        session=session,
        locale=locale,
        public_state_fn=_public_round_state,
        game_line_fn=_generate_persona_game_line,
        evaluate_fn=_generate_summary_evaluation,
        write_memory_fn=_maybe_write_drawing_guess_memory_summary,
    )


async def _run_drawing_guess_vision_turn(
    *,
    session: dict[str, Any],
    locale: str,
    character_name: str,
    image_data_url: str,
    user_hint: str,
    settle_on_miss: bool = False,
    live_preview: bool = False,
    proposed_guess: dict[str, Any] | None = None,
) -> dict[str, Any]:
    with prompt_character(session.get("lanlan_name")):
        return await _turns._run_drawing_guess_vision_turn(
            session=session,
            locale=locale,
            character_name=character_name,
            image_data_url=image_data_url,
            user_hint=user_hint,
            settle_on_miss=settle_on_miss,
            live_preview=live_preview,
            proposed_guess=proposed_guess,
            public_state_fn=_public_round_state,
            model_budget_seconds=AI_GUESS_MODEL_BUDGET_SECONDS,
            vision_scope_fn=_drawing_vision_scope,
            game_line_fn=_generate_persona_game_line,
            evaluate_fn=_generate_summary_evaluation,
            text_guess_fn=_generate_text_context_guess,
            vision_guess_fn=_generate_vision_guess,
            guard_hidden_answer_fn=_guard_hidden_answer_model_line,
            matches_word_fn=_matches_word,
            write_memory_fn=_maybe_write_drawing_guess_memory_summary,
            log=logger,
        )


@router.post("/vision-guess")
async def drawing_guess_vision_guess(request: Request):
    data = await _payload(request)
    validation_error = _validate_drawing_guess_mutation(request, data)
    if validation_error is not None:
        return validation_error
    return await _rounds.vision_guess(
        data, access=_round_access(), vision_turn_fn=_run_drawing_guess_vision_turn
    )


__all__ = [
    "random",
    "MAX_AI_GUESS_ATTEMPTS",
    "ROUND_AI_GUESS_SECONDS",
    "ROUND_DRAW_SECONDS",
    "ROUND_GUESS_SECONDS",
    "SUPPORTED_LOCALES",
    "WORDS",
    "_drawing_guess_sessions",
    "_matches_word",
    "router",
]
