# -*- coding: utf-8 -*-
"""Drawing Guess mini-game fallback endpoints.

This router owns the game-specific round state for the standalone
``/drawing_guess_demo`` page. The generic route lifecycle remains in
``game_router`` under ``/api/game/drawing_guess/route/*``.
"""

from __future__ import annotations

import asyncio
import json
import math
import random
import re
import time
import unicodedata
import uuid
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Any, Iterable
from urllib.parse import quote
from xml.etree import ElementTree as ET
from xml.sax.saxutils import quoteattr

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from main_logic.mini_game_sdk import run_isolated_structured_output
from utils.character_name import PROFILE_NAME_MAX_UNITS, validate_character_name

from config.prompts.prompts_drawing_guess import (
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
from .memory_policy import _GAME_MEMORY_ARCHIVE_OWNER_FEATURE
from main_routers.game_router.route_lifecycle import _TAKEOVER_CALLBACK_INBOX_KEY
from utils.game_route_state import (
    _get_active_game_route_state,
    _get_route_lock,
    game_route_identity_mismatch_reason,
)
from utils.logger_config import get_module_logger


router = APIRouter(prefix="/api/game/drawing_guess", tags=["drawing_guess"])
logger = get_module_logger(__name__, "Game")

SUPPORTED_LOCALES = ("en", "ja", "ko", "zh-CN", "zh-TW", "ru", "pt", "es")
ROUND_GUESS_SECONDS = 5 * 60
ROUND_DRAW_SECONDS = 5 * 60
ROUND_AI_GUESS_SECONDS = 5 * 60
MAX_AI_GUESS_ATTEMPTS = 3
USER_DRAW_OPTION_COUNT = 3
WORD_DEDUP_POOL_SIZE = 30
WORD_DEDUP_ROLLOVER_REMAINING = 6
SESSION_TTL_SECONDS = 60 * 60
SESSION_CLEANUP_INTERVAL_SECONDS = 5 * 60
DRAWING_PLAN_MODEL_TIMEOUT_SECONDS = 30.0
MODEL_SVG_MAX_BYTES = 96_000
MODEL_SVG_MAX_ELEMENTS = 320
MODEL_SVG_MAX_DEPTH = 8
MODEL_SVG_MAX_PATHS = 160
MODEL_SVG_MAX_ATTR_LENGTH = 6_000
MODEL_SVG_MAX_CAPTION_CHARS = 300
GAME_CHAT_TIMEOUT_SECONDS = 16.0
# Allow slower compatible endpoints to finish a short character reply. The
# browser's input/timeout requests allow 30s, including intent classification.
GAME_EVENT_LINE_TIMEOUT_SECONDS = 16.0
INPUT_INTENT_TIMEOUT_SECONDS = 8.0
AI_GUESS_FEEDBACK_HINT_CONFIDENCE = 0.6
AI_GUESS_MODEL_BUDGET_SECONDS = float(ROUND_AI_GUESS_SECONDS)
TEXT_GUESS_TIMEOUT_SECONDS = float(ROUND_AI_GUESS_SECONDS)
VISION_GUESS_TIMEOUT_SECONDS = float(ROUND_AI_GUESS_SECONDS)
GAME_CHAT_MAX_HISTORY_ITEMS = 16
GAME_CHAT_MAX_TEXT_CHARS = 260
MEMORY_SUMMARY_MAX_CHARS = 260
MEMORY_SUMMARY_TIMEOUT_SECONDS = 8.0
VISION_GUESS_MAX_DATA_URL_CHARS = 1_800_000
VISION_GUESS_MAX_CANDIDATES = 60
DRAWING_PLAN_VERSION = 1
DRAWING_PLAN_WIDTH = 800
DRAWING_PLAN_HEIGHT = 600
DRAWING_PLAN_MAX_BYTES = 64_000
DRAWING_PLAN_MAX_ELEMENTS = 240
DRAWING_PLAN_MAX_POINTS_PER_ELEMENT = 256
DRAWING_PLAN_MAX_TOTAL_POINTS = 4_096
DRAWING_PLAN_MAX_PATH_CHARS = 6_000
DRAWING_PLAN_MAX_PATH_COMMANDS = 512
DRAWING_PLAN_MAX_STROKE_WIDTH = 32.0
DRAWING_REVIEW_TIMEOUT_SECONDS = 24.0
DRAWING_REVIEW_MAX_COMPLETION_TOKENS = 260
DRAWING_REVIEW_MIN_CONFIDENCE = 0.55
MAX_AI_DRAWING_REVISIONS = 1
_SESSION_LOCK_KEY = "_request_lock"
_AI_DRAWING_REVIEW_KEY = "_ai_drawing_review"
_USER_GUESS_TRANSITION_LOCALE_KEY = "_user_guess_transition_locale"
_USER_GUESS_TRANSITION_ROUND_KEY = "_user_guess_transition_round_id"
_LIVE_IDLE_PHASES = frozenset({
    "user_guessing",
    "word_picking",
    "user_drawing",
    "summary",
    "final_summary",
})
_LIVE_BUSY_KEY = "_drawing_guess_live_busy"
_AI_GUESS_TRANSITION_LOCALE_KEY = "_ai_guess_transition_locale"
_AI_GUESS_TRANSITION_ROUND_KEY = "_ai_guess_transition_round_id"

_DRAWING_PLAN_ELEMENT_TYPES = {"line", "polyline", "polygon", "rect", "circle", "ellipse", "path"}
_DRAWING_PLAN_TOP_LEVEL_KEYS = frozenset({"version", "width", "height", "background", "elements"})
_DRAWING_PLAN_COMMON_KEYS = {"type", "stroke", "fill", "stroke_width", "line_cap", "line_join", "opacity"}
_DRAWING_PLAN_STYLE_ALIASES = {
    "stroke-width": "stroke_width", "strokeWidth": "stroke_width",
    "stroke-linecap": "line_cap", "strokeLinecap": "line_cap", "lineCap": "line_cap",
    "stroke-linejoin": "line_join", "strokeLinejoin": "line_join", "lineJoin": "line_join",
}
_DRAWING_PLAN_GEOMETRY_KEYS = {
    "line": {"x1", "y1", "x2", "y2"},
    "polyline": {"points"},
    "polygon": {"points"},
    "rect": {"x", "y", "width", "height", "rx", "ry"},
    "circle": {"cx", "cy", "r"},
    "ellipse": {"cx", "cy", "rx", "ry"},
    "path": {"d"},
}
_DRAWING_PLAN_SAFE_HEX_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")
_DRAWING_PLAN_SAFE_PATH_RE = re.compile(r"^[MLHVCSQTAZ0-9,.\-+\s]+$")
_DRAWING_PLAN_PATH_TOKEN_RE = re.compile(r"[MLHVCSQTAZ]|[-+]?(?:\d+(?:\.\d+)?|\.\d+)")
_DRAWING_PLAN_PATH_ARITY = {"M": 2, "L": 2, "H": 1, "V": 1, "C": 6, "S": 4, "Q": 4, "T": 2, "A": 7, "Z": 0}

_SVG_ALLOWED_TAGS = {"svg", "g", "path", "line", "polyline", "polygon", "rect", "circle", "ellipse"}
_SVG_DRAWING_TAGS = _SVG_ALLOWED_TAGS - {"svg", "g"}
_SVG_REPAIR_LEAF_TAGS = _SVG_DRAWING_TAGS
_SVG_COMMON_ATTRS = {
    "fill",
    "stroke",
    "stroke-width",
    "stroke-linecap",
    "stroke-linejoin",
    "stroke-opacity",
    "fill-opacity",
    "opacity",
    "transform",
}
_SVG_ALLOWED_ATTRS = {
    "svg": {"viewBox", "role", "aria-hidden"},
    "g": _SVG_COMMON_ATTRS,
    "path": _SVG_COMMON_ATTRS | {"d"},
    "line": _SVG_COMMON_ATTRS | {"x1", "y1", "x2", "y2"},
    "polyline": _SVG_COMMON_ATTRS | {"points"},
    "polygon": _SVG_COMMON_ATTRS | {"points"},
    "rect": _SVG_COMMON_ATTRS | {"x", "y", "width", "height", "rx", "ry"},
    "circle": _SVG_COMMON_ATTRS | {"cx", "cy", "r"},
    "ellipse": _SVG_COMMON_ATTRS | {"cx", "cy", "rx", "ry"},
}
_SVG_NUMERIC_ATTRS = {
    "x", "y", "x1", "y1", "x2", "y2", "cx", "cy", "r", "rx", "ry",
    "width", "height", "stroke-width", "opacity", "stroke-opacity", "fill-opacity",
}
_SVG_SAFE_NUMBER_RE = re.compile(r"^-?(?:\d+(?:\.\d+)?|\.\d+)(?:%|px)?$")
_SVG_SAFE_VIEWBOX_RE = re.compile(r"^\s*-?(?:\d+(?:\.\d+)?|\.\d+)(?:\s+|-?,)\s*-?(?:\d+(?:\.\d+)?|\.\d+)(?:\s+|-?,)\s*(?:\d+(?:\.\d+)?|\.\d+)(?:\s+|-?,)\s*(?:\d+(?:\.\d+)?|\.\d+)\s*$")
_SVG_SAFE_PATH_RE = re.compile(r"^[MmZzLlHhVvCcSsQqTtAa0-9,.\-+\s]+$")
_SVG_SAFE_POINTS_RE = re.compile(r"^[0-9,.\-+\s]+$")
_SVG_SAFE_TRANSFORM_RE = re.compile(r"^[A-Za-z0-9(),.\-+\s]+$")
_SVG_SAFE_RGB_RE = re.compile(r"^(?:rgb|rgba|hsl|hsla)\([0-9%,.\s+-]+\)$", re.IGNORECASE)
_SVG_SAFE_COLOR_WORD_RE = re.compile(r"^[a-zA-Z]+$")
_SVG_SAFE_HEX_RE = re.compile(r"^#[0-9a-fA-F]{3,8}$")
_SVG_REPAIR_DROP_TAGS = {
    "clippath",
    "defs",
    "desc",
    "filter",
    "image",
    "lineargradient",
    "mask",
    "metadata",
    "pattern",
    "radialgradient",
    "style",
    "symbol",
    "title",
    "use",
}


@dataclass(frozen=True)
class DrawingGuessWord:
    id: str
    category: str
    labels: dict[str, str]


WORDS: tuple[DrawingGuessWord, ...] = tuple(
    DrawingGuessWord(word_id, category, dict(labels))
    for word_id, category, labels in DRAWING_GUESS_WORD_DATA
)

_WORD_BY_ID = {word.id: word for word in WORDS}
_WORD_IDS = tuple(word.id for word in WORDS)

_drawing_guess_sessions: dict[str, dict[str, Any]] = {}
_session_cleanup_task: asyncio.Task[None] | None = None


# Re-export extracted Drawing Guess helpers on the facade module for caller and monkeypatch compatibility.
from . import (
    _drawing_guess_models as _drawing_guess_models_mod,
    _drawing_guess_svg as _drawing_guess_svg_mod,
    _drawing_guess_words as _drawing_guess_words_mod,
)
from ._drawing_guess_words import (
    _WORD_EXTRA_ALIASES,
    _normalize_locale,
    _session_key,
    _resolve_round_locale,
    _session_cleanup_loop,
    _word_label,
    _word_hint,
    _word_public,
    _word_aliases,
    _TEXT_NORMALIZER_RE,
    _CJK_CHAR_RE,
    _HAN_INNER_SPACE_RE,
    _CJK_ALIAS_PREFIX_CHARS,
    _CJK_ALIAS_SUFFIX_CHARS,
    _CJK_ALIAS_NEGATION_RE,
    _SPACED_ALIAS_NEGATION_RE,
    _ALIAS_NEGATION_SUFFIXES,
    _KOREAN_AFFIRMATIVE_QUESTION_SUFFIXES,
    _USER_GUESS_INTENT_RE,
    _AI_RETRY_HINT_RE,
    _USER_GUESS_SUCCESS_LINE_RE,
    _collapse_han_spaces,
    _fold_guess_text,
    _normalize_guess_text,
    _spaced_guess_text,
    _cjk_boundary_ok,
    _alias_is_negated,
    _contains_alias_with_guess_boundary,
    _matches_word,
    _matches_exact_word_alias,
    _mentions_word_alias,
    _contains_alias_with_output_boundary,
    _model_output_mentions_word,
    _hidden_answer_for_model_output,
    _guard_hidden_answer_model_line,
    _has_user_guess_intent,
    _has_unscored_user_guess_success,
    _looks_like_compact_word_guess,
    _extract_user_guess_word,
    _extract_explicit_classifier_guess,
    _is_hint_request_legacy,
    _is_hint_request,
    _is_direct_answer_request,
    _is_ai_retry_hint,
    _cleanup_sessions,
    _touch,
    _get_session_lock,
    _acquire_session_lock,
    _unique_valid_word_ids,
    _shuffled_word_ids,
    _new_word_cycle_state,
    _activate_word_cycle_pool,
    _reset_word_cycle_state,
    _normalize_word_cycle_state,
    _rollover_word_cycle_pool_if_needed,
    _peek_word_ids_from_cycle,
    _exclude_word_id_from_cycle,
    _draw_word_ids_from_cycle,
    _draw_words_from_cycle,
    _pick_user_word_options,
    _pick_round_words,
    _validate_drawing_guess_mutation,
    _payload,
    _require_session,
    _drawing_guess_route_identity_error,
    _drawing_guess_session_identity_error,
    _sdk_bound_drawing_guess_session_is_current,
    _score_payload,
    _public_word_cycle_state,
    _public_round_state,
    _sync_active_route_state,
    _ensure_user_word_options,
    _user_word_options_public,
)
from ._drawing_guess_svg import (
    _wrap_svg,
    _strip_json_fence,
    _truncate_text,
    _normalize_memory_consent,
    _drawing_guess_round_memory_consent,
    _sanitize_memory_summary_text,
    _drawing_guess_memory_label,
    _build_drawing_guess_memory_summary,
    _post_drawing_guess_memory_summary,
    _maybe_write_drawing_guess_memory_summary,
    _append_game_chat,
    _recent_game_chat_payload,
    _drawing_guess_scene_premise,
    _drawing_guess_event_roles,
    _drawing_guess_chat_public_details,
    _parse_json_object_payload,
    _iter_balanced_json_object_candidates,
    _drawing_plan_object_from_payload,
    _extract_svg_fragment,
    _parse_model_svg_payload,
    _bounded_vision_image_data_url,
    _normalize_repaired_svg_attr,
    _SvgRepairParser,
    _repair_svg_xml_tree,
    _local_xml_name,
    _is_svg_text_leak,
    _svg_attr_has_external_reference,
    _is_safe_svg_color,
    _is_safe_svg_attr_value,
    _serialize_svg_element,
    _is_repairable_svg_reference_reason,
    _strip_repairable_svg_references,
    _sanitize_svg_element,
    _sanitize_model_svg,
    _parse_model_drawing_plan_payload,
    _normalize_drawing_plan_number,
    _normalize_drawing_plan_color,
    _drawing_plan_visible_color,
    _drawing_plan_coordinate,
    _normalize_drawing_plan_path,
    _sanitize_drawing_plan,
    _drawing_plan_svg_number,
    _drawing_plan_to_svg,
    _validated_drawing_from_plan,
)
from ._drawing_guess_models import (
    _build_drawing_guess_plan_prompts,
    _build_drawing_guess_plan_retry_prompt,
    _build_drawing_guess_plan_revision_retry_prompt,
    _build_drawing_guess_plan_revision_prompts,
    _build_drawing_guess_svg_prompts,
    _build_drawing_guess_svg_retry_prompt,
    _call_drawing_guess_plan_model,
    _validate_model_drawing_output,
    _run_drawing_plan_attempts,
    _generate_model_drawing,
    _generate_model_drawing_revision,
    _sanitize_persona_line,
    _drawing_guess_character_profile_section,
    _drawing_guess_context_payload,
    _drawing_guess_character_system_prompt,
    _build_drawing_guess_chat_prompts,
    _generate_persona_chat_line,
    _build_drawing_guess_game_line_prompts,
    _empty_live_lines,
    _render_live_audience_messages,
    _drawing_guess_live_inbox,
    _live_prompt_snapshot,
    _return_live_callbacks,
    _generate_persona_game_line,
    _summary_evaluation_fallback,
    _generate_summary_evaluation,
    _build_game_input_intent_prompts,
    _parse_game_input_intent_payload,
    _classify_game_input_intent,
    _vision_guess_candidates,
    _recent_drawing_context_payload,
    _resolve_vision_guess_word,
    _parse_vision_guess_payload,
    _build_vision_guess_prompt_parts,
    _build_vision_guess_messages,
    _build_text_context_guess_prompts,
    _generate_text_context_guess,
    _drawing_vision_scope,
    _generate_vision_guess,
    _ai_drawing_review_candidates,
    _build_ai_drawing_review_messages,
    _parse_ai_drawing_review_payload,
    _review_ai_drawing,
    _fallback_svg,
    _wrong_word,
    _drawing_with_review_pending,
    _cache_ai_drawing_review_result,
    _adopt_pending_ai_drawing_review,
    _ai_drawing_review_response,
)

# Expose facade dataclass to sibling modules for runtime typing.get_type_hints() without circular imports.
_drawing_guess_words_mod.DrawingGuessWord = DrawingGuessWord
_drawing_guess_svg_mod.DrawingGuessWord = DrawingGuessWord
_drawing_guess_models_mod.DrawingGuessWord = DrawingGuessWord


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
    lanlan_name = str(data.get("lanlan_name") or "").strip()
    session_id = str(data.get("session_id") or "").strip()
    if not lanlan_name:
        return {"ok": False, "reason": "missing_lanlan_name"}
    name_check = validate_character_name(lanlan_name, allow_dots=True, max_units=PROFILE_NAME_MAX_UNITS)
    if not name_check.ok and name_check.code != "reserved_route_name":
        return {"ok": False, "reason": "invalid_lanlan_name"}
    lanlan_name = name_check.normalized
    if not session_id:
        return {"ok": False, "reason": "missing_session_id"}

    # Round creation updates both feature state and the generic SDK route state.
    # Serialize it with route start/end/supersede, then validate identity inside
    # the lock so a request queued behind a lifecycle transition cannot revive
    # an obsolete route generation.
    async with _get_route_lock(lanlan_name, "drawing_guess"):
        identity_error = _drawing_guess_route_identity_error(data)
        if identity_error:
            return {"ok": False, "reason": identity_error}

        _cleanup_sessions()
        locale = _resolve_round_locale(data)
        session_key = _session_key(lanlan_name, session_id)
        previous_session = _drawing_guess_sessions.get(session_key)
        requested_generation = str(data.get("sdk_route_instance_id") or "").strip()
        if isinstance(previous_session, dict) and game_route_identity_mismatch_reason(
            expected_session_id=previous_session.get("session_id"),
            expected_sdk_route_instance_id=previous_session.get("_sdk_route_instance_id"),
            actual_session_id=session_id,
            actual_sdk_route_instance_id=requested_generation,
        ):
            previous_session = None
        word_cycle = _normalize_word_cycle_state(
            previous_session.get("word_cycle") if previous_session else None
        )
        ai_word, user_options = _pick_round_words(word_cycle)
        now = time.time()
        session = {
            "lanlan_name": lanlan_name,
            "session_id": session_id,
            "round_id": str(uuid.uuid4()),
            "locale": locale,
            "phase": "ai_drawing",
            "ai_word_id": ai_word.id,
            "user_word_options": [word.id for word in user_options],
            "user_score": 0,
            "ai_score": 0,
            "ai_guess_attempts": 0,
            "created_at": now,
            "last_activity": now,
            "memory_consent": _drawing_guess_round_memory_consent(
                data,
                sdk_route_instance_id=requested_generation,
            ),
            "game_chat_history": [],
            "client_round_token": data.get("client_round_token"),
            "word_cycle": word_cycle,
        }
        if requested_generation:
            session["_sdk_route_instance_id"] = requested_generation
        _drawing_guess_sessions[session_key] = session
        if requested_generation:
            # This feature persists its own compact, answer-aware round summaries.
            # Claim archive ownership only after the active SDK route identity has
            # been validated and the round session exists under the lifecycle lock,
            # so generic postgame memory cannot write a second summary.
            route_state = _get_active_game_route_state(lanlan_name, "drawing_guess")
            if isinstance(route_state, dict):
                route_state["game_memory_archive_owner"] = _GAME_MEMORY_ARCHIVE_OWNER_FEATURE
        _sync_active_route_state(session, locale)
        return {"ok": True, "state": _public_round_state(session, locale)}


@router.post("/ai-draw")
async def drawing_guess_ai_draw(request: Request):
    data = await _payload(request)
    validation_error = _validate_drawing_guess_mutation(request, data)
    if validation_error is not None:
        return validation_error
    session, error = _require_session(data)
    if error:
        return {"ok": False, "reason": error}
    locale = _resolve_round_locale(data, session)
    lock, busy = await _acquire_session_lock(session, locale)
    if busy is not None:
        return busy
    try:
        identity_error = _drawing_guess_session_identity_error(data, session)
        if identity_error:
            return {"ok": False, "reason": identity_error}
        return await _drawing_guess_ai_draw_locked(data, session, locale)
    finally:
        if lock is not None:
            lock.release()


async def _drawing_guess_ai_draw_locked(data: dict[str, Any], session: dict[str, Any], locale: str) -> dict[str, Any]:
    if session.get("phase") != "ai_drawing":
        return {
            "ok": True,
            "skipped": True,
            "reason": "not_ai_drawing",
            "phase": session.get("phase"),
            "state": _public_round_state(session, locale),
        }
    word = _WORD_BY_ID[str(session["ai_word_id"])]
    lanlan_name = str(session.get("lanlan_name") or data.get("lanlan_name") or "")
    drawing = await _generate_model_drawing(word, locale, lanlan_name)
    identity_error = _drawing_guess_session_identity_error(data, session)
    if identity_error:
        return {"ok": False, "reason": identity_error}
    if not drawing:
        drawing = {
            "svg": _fallback_svg(word.id),
            "caption": "",
            "source": "fallback_static",
            "sanitizer": {"ok": True, "fallback": True},
        }
    logger.info(
        "drawing_guess AI drawing ready: lanlan=%s session=%s source=%s attempt=%s fallback=%s repair=%s",
        lanlan_name,
        session.get("session_id") or "",
        drawing.get("source"),
        (drawing.get("sanitizer") or {}).get("attempt"),
        bool((drawing.get("sanitizer") or {}).get("fallback")),
        (drawing.get("sanitizer") or {}).get("repair"),
    )
    line, line_source = await _generate_persona_game_line(
        session=session,
        locale=locale,
        lanlan_name=lanlan_name,
        event="ai_drawing_ready",
        fallback=_localized_line(locale, "ai_drawing_ready"),
    )
    identity_error = _drawing_guess_session_identity_error(data, session)
    if identity_error:
        return {"ok": False, "reason": identity_error}
    review_pending = isinstance(drawing.get("plan"), dict)
    drawing = _drawing_with_review_pending(drawing, review_pending)
    session["phase"] = "user_guessing"
    if review_pending:
        session[_AI_DRAWING_REVIEW_KEY] = {
            "round_id": session.get("round_id"),
            "pending": True,
            "status": "pending",
            "drawing": drawing,
            "message": line,
            "message_source": line_source,
            "result": None,
        }
    else:
        session.pop(_AI_DRAWING_REVIEW_KEY, None)
    _append_game_chat(session, "assistant", line, kind="game_line")
    _sync_active_route_state(session, locale)
    return {
        "ok": True,
        "phase": session["phase"],
        "drawing": drawing,
        "review_pending": review_pending,
        "guess_seconds": ROUND_GUESS_SECONDS,
        "message": line,
        "message_source": line_source,
        "state": _public_round_state(session, locale),
    }


@router.post("/ai-draw/review")
async def drawing_guess_ai_draw_review(request: Request):
    data = await _payload(request)
    validation_error = _validate_drawing_guess_mutation(request, data)
    if validation_error is not None:
        return validation_error
    session, error = _require_session(data)
    if error:
        return {"ok": False, "reason": error}
    locale = _resolve_round_locale(data, session)
    identity_error = _drawing_guess_session_identity_error(data, session)
    if identity_error:
        return {"ok": False, "reason": identity_error}
    result = await _drawing_guess_ai_draw_review_in_background(data, session, locale)
    identity_error = _drawing_guess_session_identity_error(data, session)
    return {"ok": False, "reason": identity_error} if identity_error else result


async def _drawing_guess_ai_draw_review_in_background(
    data: dict[str, Any],
    session: dict[str, Any],
    locale: str,
) -> dict[str, Any]:
    record = session.get(_AI_DRAWING_REVIEW_KEY)
    if not isinstance(record, dict) or record.get("round_id") != session.get("round_id"):
        return {
            "ok": True,
            "skipped": True,
            "reason": "no_pending_ai_drawing_review",
            "phase": session.get("phase"),
            "review_pending": False,
            "state": _public_round_state(session, locale),
        }
    cached_result = record.get("result")
    if isinstance(cached_result, dict):
        return _ai_drawing_review_response(session, locale, cached_result)
    if not record.get("pending"):
        return {
            "ok": True,
            "skipped": True,
            "reason": "ai_drawing_review_not_pending",
            "phase": session.get("phase"),
            "review_pending": False,
            "state": _public_round_state(session, locale),
        }
    if record.get("processing"):
        return {
            "ok": True,
            "skipped": True,
            "reason": "ai_drawing_review_in_progress",
            "phase": session.get("phase"),
            "review_pending": True,
            "state": _public_round_state(session, locale),
        }

    drawing = record.get("drawing")
    original_plan = drawing.get("plan") if isinstance(drawing, dict) else None
    if not isinstance(drawing, dict) or not isinstance(original_plan, dict):
        _adopt_pending_ai_drawing_review(session, reason="drawing_plan_unavailable")
        cached_result = record.get("result")
        if isinstance(cached_result, dict):
            return _ai_drawing_review_response(session, locale, cached_result)
        return {"ok": False, "reason": "drawing_plan_unavailable"}
    if session.get("phase") != "user_guessing":
        _adopt_pending_ai_drawing_review(session, reason="round_already_advanced")
        cached_result = record.get("result")
        if isinstance(cached_result, dict):
            return _ai_drawing_review_response(session, locale, cached_result)
        return {"ok": False, "reason": "round_already_advanced"}

    lanlan_name = str(session.get("lanlan_name") or data.get("lanlan_name") or "")
    record["processing"] = True
    try:
        review = await _review_ai_drawing(
            session=session,
            locale=locale,
            lanlan_name=lanlan_name,
            image_data_url=str(data.get("image_data_url") or ""),
        )
        identity_error = _drawing_guess_session_identity_error(data, session)
        if identity_error:
            return {"ok": False, "reason": identity_error}
        if session.get(_AI_DRAWING_REVIEW_KEY) is not record or not record.get("pending"):
            cached_result = record.get("result")
            if isinstance(cached_result, dict):
                return _ai_drawing_review_response(session, locale, cached_result)
            return {"ok": False, "reason": "stale_drawing_review"}
        if session.get("phase") != "user_guessing":
            _adopt_pending_ai_drawing_review(session, reason="round_advanced_during_review")
            cached_result = record.get("result")
            if isinstance(cached_result, dict):
                return _ai_drawing_review_response(session, locale, cached_result)
            return {"ok": False, "reason": "round_already_advanced"}

        final_drawing = drawing
        status = "accepted"
        accepted = bool(review.get("available") and review.get("accepted"))
        corrected = False
        unavailable = not bool(review.get("available"))
        reason = "recognized" if accepted else str(review.get("reason") or "not_recognized")
        confidence = review.get("confidence") if review.get("available") else None

        if review.get("available") and not accepted:
            revision_count = int(record.get("revision_count") or 0)
            if revision_count < MAX_AI_DRAWING_REVISIONS:
                record["revision_count"] = revision_count + 1
                answer = _WORD_BY_ID.get(str(session.get("ai_word_id") or ""))
                revised_drawing = None
                if answer is not None:
                    revised_drawing = await _generate_model_drawing_revision(
                        word=answer,
                        locale=locale,
                        lanlan_name=lanlan_name,
                        original_plan=original_plan,
                        review=review,
                    )
                identity_error = _drawing_guess_session_identity_error(data, session)
                if identity_error:
                    return {"ok": False, "reason": identity_error}
                if session.get(_AI_DRAWING_REVIEW_KEY) is not record or not record.get("pending"):
                    cached_result = record.get("result")
                    if isinstance(cached_result, dict):
                        return _ai_drawing_review_response(session, locale, cached_result)
                    return {"ok": False, "reason": "stale_drawing_review"}
                if session.get("phase") != "user_guessing":
                    _adopt_pending_ai_drawing_review(session, reason="round_advanced_during_revision")
                    cached_result = record.get("result")
                    if isinstance(cached_result, dict):
                        return _ai_drawing_review_response(session, locale, cached_result)
                    return {"ok": False, "reason": "round_already_advanced"}
                if isinstance(revised_drawing, dict):
                    final_drawing = revised_drawing
                    status = "revised"
                    corrected = True
                    reason = "not_recognized"
                else:
                    status = "revision_unavailable"
                    reason = "revision_unavailable"
            else:
                status = "revision_limit_reached"
                reason = "revision_limit_reached"
        elif unavailable:
            status = "unavailable"

        cached_result = _cache_ai_drawing_review_result(
            session,
            drawing=final_drawing,
            status=status,
            accepted=accepted,
            corrected=corrected,
            unavailable=unavailable,
            reason=reason,
            confidence=confidence,
        )
        if cached_result is None:
            return {"ok": False, "reason": "stale_drawing_review"}
        _sync_active_route_state(session, locale)
        return _ai_drawing_review_response(session, locale, cached_result)
    finally:
        if session.get(_AI_DRAWING_REVIEW_KEY) is record:
            record["processing"] = False


async def _handle_drawing_guess_input_payload(data: dict[str, Any]) -> dict[str, Any]:
    session, error = _require_session(data)
    if error:
        return {"ok": False, "reason": error}
    locale = _resolve_round_locale(data, session)
    text = str(data.get("text") or "").strip()
    if not text:
        return {"ok": False, "reason": "missing_text"}
    lock, busy = await _acquire_session_lock(session, locale)
    if busy is not None:
        return busy
    try:
        identity_error = _drawing_guess_session_identity_error(data, session)
        if identity_error:
            return {"ok": False, "reason": identity_error}
        result = await _handle_drawing_guess_input_payload_locked(data, session, locale, text)
        identity_error = _drawing_guess_session_identity_error(data, session)
        return {"ok": False, "reason": identity_error} if identity_error else result
    finally:
        if lock is not None:
            lock.release()


async def _handle_drawing_guess_input_payload_locked(
    data: dict[str, Any],
    session: dict[str, Any],
    locale: str,
    text: str,
) -> dict[str, Any]:
    if data.get("summary_chat_only"):
        lanlan_name = str(session.get("lanlan_name") or data.get("lanlan_name") or "")
        _append_game_chat(session, "user", text, kind="summary_chat")
        line = await _generate_persona_chat_line(
            session=session,
            locale=locale,
            lanlan_name=lanlan_name,
            user_text=text,
            event="summary_chat",
        )
        source = "persona_model" if line else "fallback"
        line = line or _localized_line(locale, "chat_fallback")
        _append_game_chat(session, "assistant", line, kind="chat_reply")
        return {
            "ok": True,
            "handled": True,
            "kind": "chat",
            "message": line,
            "source": source,
            "state": _public_round_state(session, locale),
        }

    if session.get("phase") != "user_guessing":
        _adopt_pending_ai_drawing_review(session, reason="round_input_after_phase_advanced")
        phase = str(session.get("phase") or "")
        lanlan_name = str(session.get("lanlan_name") or data.get("lanlan_name") or "")
        feedback_intent: dict[str, Any] | None = None
        if phase == "ai_guess_feedback" and not _is_ai_retry_hint(text):
            feedback_intent = await _classify_game_input_intent(
                session=session,
                locale=locale,
                lanlan_name=lanlan_name,
                user_text=text,
                phase=phase,
            )
        if phase == "ai_guess_feedback" and (
            _is_ai_retry_hint(text)
            or (
                feedback_intent
                and feedback_intent.get("intent") == "hint"
                and float(feedback_intent.get("confidence") or 0.0)
                >= AI_GUESS_FEEDBACK_HINT_CONFIDENCE
            )
        ):
            return await _run_drawing_guess_vision_turn(
                session=session,
                locale=locale,
                lanlan_name=lanlan_name,
                image_data_url=str(data.get("image_data_url") or ""),
                user_hint=text,
            )
        if (
            phase == "user_drawing"
            and str(data.get("input_kind") or "") == "user-voice"
            and str(data.get("image_data_url") or "")
        ):
            return await _run_drawing_guess_vision_turn(
                session=session,
                locale=locale,
                lanlan_name=lanlan_name,
                image_data_url=str(data.get("image_data_url") or ""),
                user_hint=text,
                live_preview=True,
            )
        if phase in {"word_picking", "user_drawing", "ai_guess_feedback", "summary"}:
            _append_game_chat(session, "user", text, kind="chat")
            event = "drawing_chat"
            if phase == "word_picking":
                event = "word_picking_chat"
            elif phase == "ai_guess_feedback":
                event = "guess_feedback_chat"
            elif phase == "summary":
                event = "summary_chat"
            line = await _generate_persona_chat_line(
                session=session,
                locale=locale,
                lanlan_name=lanlan_name,
                user_text=text,
                event=event,
            )
            source = "persona_model" if line else "fallback"
            line = line or _localized_line(locale, "chat_fallback")
            if phase == "ai_guess_feedback":
                chat_guess = _extract_user_guess_word(line)
                if chat_guess is not None:
                    return await _run_drawing_guess_vision_turn(
                        session=session,
                        locale=locale,
                        lanlan_name=lanlan_name,
                        image_data_url="",
                        user_hint="",
                        proposed_guess={
                            "word": chat_guess,
                            "confidence": 1.0,
                            "message": line,
                            "source": "persona_chat_guess",
                        },
                    )
            _append_game_chat(session, "assistant", line, kind="chat_reply")
            return {
                "ok": True,
                "handled": True,
                "kind": "chat",
                "message": line,
                "source": source,
                "state": _public_round_state(session, locale),
            }
        return {"ok": True, "handled": False, "reason": "not_user_guessing", "state": _public_round_state(session, locale)}

    word = _WORD_BY_ID[str(session["ai_word_id"])]
    guessed_word = _extract_user_guess_word(text)
    input_intent: dict[str, Any] | None = None
    if guessed_word is None and not _is_hint_request(text):
        lanlan_name = str(session.get("lanlan_name") or data.get("lanlan_name") or "")
        input_intent = await _classify_game_input_intent(
            session=session,
            locale=locale,
            lanlan_name=lanlan_name,
            user_text=text,
            phase="user_guessing",
        )
        if input_intent and input_intent.get("intent") == "guess" and float(input_intent.get("confidence") or 0.0) >= 0.45:
            guessed_word = _extract_explicit_classifier_guess(text, input_intent.get("guess_text"))

    if guessed_word is not None:
        _append_game_chat(session, "user", text, kind="user_guess")
        guessed_public = _word_public(guessed_word, locale)
        if guessed_word is not None and guessed_word.id == word.id:
            session["user_score"] = 1
            _adopt_pending_ai_drawing_review(session, reason="user_guessed_before_revision_ready")
            session["phase"] = "word_picking"
            fallback_line = _localized_line(locale, "user_correct")
            result = {
                "ok": True,
                "handled": True,
                "kind": "guess",
                "correct": True,
                "phase": "word_picking",
                "message": fallback_line,
                "message_source": "fallback",
                "answer": _word_public(word, locale),
                "user_draw_options": _user_word_options_public(session, locale),
                "draw_seconds": ROUND_DRAW_SECONDS,
                "state": _public_round_state(session, locale),
            }
            _store_user_guess_transition_result(session, locale, result)
            try:
                line, line_source = await _generate_persona_game_line(
                    session=session,
                    locale=locale,
                    lanlan_name=str(session.get("lanlan_name") or data.get("lanlan_name") or ""),
                    event="user_guess_correct",
                    fallback=fallback_line,
                    details={
                        "answer_label": _word_public(word, locale)["label"],
                        "guess_label": guessed_public["label"],
                        "judgement": {
                            "actor": "user",
                            "guess_label": guessed_public["label"],
                            "is_correct": True,
                            "answer_revealed": True,
                        },
                        "allow_answer_reveal": True,
                    },
                )
            except asyncio.CancelledError:
                _append_game_chat(session, "assistant", fallback_line, kind="guess_result")
                raise
            result["message"] = line
            result["message_source"] = line_source
            _append_game_chat(session, "assistant", line, kind="guess_result")
            return result

        answer_label = _word_public(word, locale)["label"]
        line, line_source = await _generate_persona_game_line(
            session=session,
            locale=locale,
            lanlan_name=str(session.get("lanlan_name") or data.get("lanlan_name") or ""),
            event="user_guess_wrong",
            fallback=_localized_line(locale, "user_wrong"),
            details={
                "character_private_answer_label": answer_label,
                "generate_hint_from_answer": True,
                "do_not_derive_hint_from_wrong_guess": True,
                "guess_label": guessed_public["label"],
                "judgement": {
                    "actor": "user",
                    "guess_label": guessed_public["label"],
                    "is_correct": False,
                    "answer_revealed": False,
                },
                "allow_answer_reveal": False,
            },
        )
        _append_game_chat(session, "assistant", line, kind="guess_result")
        return {
            "ok": True,
            "handled": True,
            "kind": "guess",
            "correct": False,
            "message": line,
            "message_source": line_source,
            "state": _public_round_state(session, locale),
        }

    direct_answer_request = _is_direct_answer_request(text)
    if direct_answer_request:
        _append_game_chat(session, "user", text, kind="direct_answer_request")
        answer_label = _word_public(word, locale)["label"]
        _adopt_pending_ai_drawing_review(session, reason="user_gave_up_before_revision_ready")
        session["phase"] = "word_picking"
        fallback_line = _localized_line(locale, "guess_timeout")
        result = {
            "ok": True,
            "handled": True,
            "kind": "give_up",
            "correct": False,
            "phase": "word_picking",
            "message": fallback_line,
            "message_source": "fallback",
            "answer": _word_public(word, locale),
            "user_draw_options": _user_word_options_public(session, locale),
            "draw_seconds": ROUND_DRAW_SECONDS,
            "state": _public_round_state(session, locale),
        }
        _store_user_guess_transition_result(session, locale, result)
        try:
            line, line_source = await _generate_persona_game_line(
                session=session,
                locale=locale,
                lanlan_name=str(session.get("lanlan_name") or data.get("lanlan_name") or ""),
                event="hint_request",
                fallback=fallback_line,
                details={
                    "character_private_answer_label": answer_label,
                    "answer_label": answer_label,
                    "generate_hint_from_answer": True,
                    "do_not_use_fixed_hint_template": True,
                    "allow_answer_reveal": True,
                },
            )
        except asyncio.CancelledError:
            _append_game_chat(session, "assistant", fallback_line, kind="guess_result")
            raise
        result["message"] = line
        result["message_source"] = line_source
        _append_game_chat(session, "assistant", line, kind="guess_result")
        return result
    if _is_hint_request(text) or (input_intent and input_intent.get("intent") == "hint" and float(input_intent.get("confidence") or 0.0) >= 0.45):
        _append_game_chat(session, "user", text, kind="hint_request")
        answer_label = _word_public(word, locale)["label"]
        hint_details = {
            "character_private_answer_label": answer_label,
            "generate_hint_from_answer": True,
            "do_not_use_fixed_hint_template": True,
            "allow_answer_reveal": direct_answer_request,
        }
        if direct_answer_request:
            hint_details["answer_label"] = answer_label
        line, line_source = await _generate_persona_game_line(
            session=session,
            locale=locale,
            lanlan_name=str(session.get("lanlan_name") or data.get("lanlan_name") or ""),
            event="hint_request",
            fallback=_localized_line(locale, "chat_fallback"),
            details=hint_details,
        )
        _append_game_chat(session, "assistant", line, kind="hint")
        return {
            "ok": True,
            "handled": True,
            "kind": "hint",
            "correct": False,
            "message": line,
            "message_source": line_source,
            "state": _public_round_state(session, locale),
        }

    _append_game_chat(session, "user", text, kind="chat")
    lanlan_name = str(session.get("lanlan_name") or data.get("lanlan_name") or "")
    line = await _generate_persona_chat_line(
        session=session,
        locale=locale,
        lanlan_name=lanlan_name,
        user_text=text,
        event="guessing_chat",
    )
    source = "persona_model" if line else "fallback"
    line = line or _localized_line(locale, "chat_fallback")
    _append_game_chat(session, "assistant", line, kind="chat_reply")
    return {
        "ok": True,
        "handled": True,
        "kind": "chat",
        "message": line,
        "source": source,
        "state": _public_round_state(session, locale),
    }


@router.post("/input")
async def drawing_guess_input(request: Request):
    data = await _payload(request)
    validation_error = _validate_drawing_guess_mutation(request, data)
    if validation_error is not None:
        return validation_error
    return await _handle_drawing_guess_input_payload(data)


async def handle_external_drawing_guess_transcript(
    lanlan_name: str,
    session_id: str,
    text: str,
    *,
    route_state: dict[str, Any] | None = None,
    request_id: str | None = None,
    source: str = "external_voice_route",
    kind: str = "user-voice",
) -> dict[str, Any]:
    state = route_state if isinstance(route_state, dict) else {}
    last_state = state.get("last_state") if isinstance(state.get("last_state"), dict) else {}
    session = _drawing_guess_sessions.get(_session_key(lanlan_name, session_id))
    data: dict[str, Any] = {
        "lanlan_name": lanlan_name,
        "session_id": session_id,
        # This value comes from the already-admitted backend route state,
        # never from an external transcript payload.  It lets the common
        # round admission path reject a transcript captured by a superseded
        # SDK window while preserving generation-less legacy routing.
        "sdk_route_instance_id": str(state.get("_sdk_route_instance_id") or ""),
        "text": text,
        "source": source or "external_voice_route",
        "input_kind": kind or "user-voice",
        "request_id": request_id or "",
        "i18n_language": state.get("i18n_language") or last_state.get("i18n_language") or "",
    }
    round_token = (
        session.get("client_round_token")
        if isinstance(session, dict) and session.get("client_round_token") is not None
        else last_state.get("client_round_token") or state.get("client_round_token")
    )
    if round_token is not None:
        data["client_round_token"] = round_token
    phase = str(last_state.get("phase") or state.get("phase") or "")
    data["summary_chat_only"] = phase == "final_summary"
    image_data_url = str(state.get("_last_canvas_image_data_url") or state.get("last_canvas_image_data_url") or "")
    if image_data_url and phase in {"user_drawing", "ai_guessing", "ai_guess_feedback"}:
        data["image_data_url"] = image_data_url
    return await _handle_drawing_guess_input_payload(data)


@router.post("/live")
async def drawing_guess_live(request: Request):
    """Speak held plugin responses during an idle drawing-guess gap."""
    data = await _payload(request)
    validation_error = _validate_drawing_guess_mutation(request, data)
    if validation_error is not None:
        return validation_error
    session, error = _require_session(data)
    if error:
        return {"ok": False, "reason": error}
    locale = _resolve_round_locale(data, session)
    identity_error = _drawing_guess_session_identity_error(data, session)
    if identity_error:
        return {"ok": False, "reason": identity_error}
    if str(session.get("phase") or "") not in _LIVE_IDLE_PHASES:
        return _empty_live_lines()
    if _get_session_lock(session).locked():
        return _empty_live_lines(busy=True)
    state, inbox = _drawing_guess_live_inbox(session)
    if inbox is None or not getattr(inbox, "pending", 0):
        return _empty_live_lines()
    if state.get(_LIVE_BUSY_KEY):
        return _empty_live_lines(busy=True)

    from main_logic.proactive_delivery import callback_is_expired
    from main_logic.watch_together import live as live_lines

    state[_LIVE_BUSY_KEY] = True
    callbacks: list[dict[str, Any]] = []
    try:
        callbacks = inbox.take(live_lines.INTERJECT_TAKE)
        if not callbacks:
            return _empty_live_lines()
        lanlan_name = str(session.get("lanlan_name") or data.get("lanlan_name") or "")
        details = _drawing_guess_chat_public_details(session, locale, "live_interject")
        details["live_audience_messages"] = _render_live_audience_messages(
            callbacks,
            locale=locale,
            lanlan_name=lanlan_name,
        )
        details["allow_answer_reveal"] = False
        prompt_snapshot = _live_prompt_snapshot(session)
        line, source = await _generate_persona_game_line(
            session=session,
            locale=locale,
            lanlan_name=lanlan_name,
            event="live_interject",
            fallback="",
            details=details,
        )
        lock, busy = await _acquire_session_lock(session, locale)
        if busy is not None:
            _return_live_callbacks(inbox, callbacks, live_lines)
            return _empty_live_lines(busy=True)
        try:
            identity_error = _drawing_guess_session_identity_error(data, session)
            stale = all(callback_is_expired(callback) for callback in callbacks)
            if stale or not line:
                live_lines.settle(callbacks, False)
                return _empty_live_lines()
            if (
                identity_error
                or _live_prompt_snapshot(session) != prompt_snapshot
                or str(session.get("phase") or "") not in _LIVE_IDLE_PHASES
            ):
                _return_live_callbacks(inbox, callbacks, live_lines)
                return _empty_live_lines()
            _append_game_chat(session, "assistant", line, kind="live_reply")
            live_lines.settle(callbacks, True)
            return {"ok": True, "lines": [{"text": line}], "source": source}
        finally:
            if lock is not None:
                lock.release()
    except asyncio.CancelledError:
        _return_live_callbacks(inbox, callbacks, live_lines)
        raise
    except Exception as exc:
        live_lines.settle(callbacks, False)
        logger.info(
            "drawing_guess live interject failed: lanlan=%s session=%s err=%s",
            session.get("lanlan_name") or "",
            session.get("session_id") or "",
            type(exc).__name__,
        )
        return _empty_live_lines()
    finally:
        state[_LIVE_BUSY_KEY] = False


@router.post("/choose-word")
async def drawing_guess_choose_word(request: Request):
    data = await _payload(request)
    validation_error = _validate_drawing_guess_mutation(request, data)
    if validation_error is not None:
        return validation_error
    session, error = _require_session(data)
    if error:
        return {"ok": False, "reason": error}
    locale = _resolve_round_locale(data, session)
    lock, busy = await _acquire_session_lock(session, locale)
    if busy is not None:
        return busy
    try:
        identity_error = _drawing_guess_session_identity_error(data, session)
        if identity_error:
            return {"ok": False, "reason": identity_error}
        return _drawing_guess_choose_word_locked(data, session, locale)
    finally:
        if lock is not None:
            lock.release()


def _drawing_guess_choose_word_locked(
    data: dict[str, Any],
    session: dict[str, Any],
    locale: str,
) -> dict[str, Any]:
    if session.get("phase") != "word_picking":
        return {"ok": False, "reason": "not_word_picking", "state": _public_round_state(session, locale)}

    word_id = str(data.get("word_id") or "").strip()
    option_ids = _ensure_user_word_options(session)
    if word_id not in option_ids:
        return {
            "ok": False,
            "reason": "invalid_word_choice",
            "user_draw_options": _user_word_options_public(session, locale),
            "state": _public_round_state(session, locale),
        }

    session["user_word_id"] = word_id
    cycle_state = _normalize_word_cycle_state(session.get("word_cycle"))
    _exclude_word_id_from_cycle(cycle_state, word_id)
    session["word_cycle"] = cycle_state
    session["phase"] = "user_drawing"
    _sync_active_route_state(session, locale)
    answer = _WORD_BY_ID[word_id]
    return {
        "ok": True,
        "phase": session["phase"],
        "user_draw_answer": _word_public(answer, locale),
        "draw_seconds": ROUND_DRAW_SECONDS,
        "state": _public_round_state(session, locale),
    }


@router.post("/timeout")
async def drawing_guess_timeout(request: Request):
    data = await _payload(request)
    validation_error = _validate_drawing_guess_mutation(request, data)
    if validation_error is not None:
        return validation_error
    session, error = _require_session(data)
    if error:
        return {"ok": False, "reason": error}
    locale = _resolve_round_locale(data, session)
    lock, busy = await _acquire_session_lock(session, locale)
    if busy is not None:
        return busy
    try:
        identity_error = _drawing_guess_session_identity_error(data, session)
        if identity_error:
            return {"ok": False, "reason": identity_error}
        result = await _handle_drawing_guess_timeout_payload(
            data=data,
            session=session,
            locale=locale,
        )
        identity_error = _drawing_guess_session_identity_error(data, session)
        return {"ok": False, "reason": identity_error} if identity_error else result
    finally:
        if lock is not None:
            lock.release()


def _store_user_guess_transition_result(
    session: dict[str, Any],
    locale: str,
    result: dict[str, Any],
) -> None:
    session["user_guess_transition_result"] = result
    session[_USER_GUESS_TRANSITION_LOCALE_KEY] = _normalize_locale(locale)
    session[_USER_GUESS_TRANSITION_ROUND_KEY] = str(session.get("round_id") or "")


def _user_guess_transition_result(
    session: dict[str, Any],
    locale: str,
) -> dict[str, Any] | None:
    cached = session.get("user_guess_transition_result")
    round_id = str(session.get("round_id") or "")
    cache_is_current = (
        isinstance(cached, dict)
        and bool(round_id)
        and str(session.get(_USER_GUESS_TRANSITION_ROUND_KEY) or "")
        == round_id
    )
    normalized_locale = _normalize_locale(locale)
    if (
        cache_is_current
        and session.get(_USER_GUESS_TRANSITION_LOCALE_KEY) == normalized_locale
    ):
        return cached

    answer_id = str(session.get("ai_word_id") or "")
    if answer_id not in _WORD_BY_ID:
        return None
    user_draw_options = _user_word_options_public(session, normalized_locale)
    if not user_draw_options:
        return None

    cached_result = cached if cache_is_current else None
    correct = (
        bool(cached_result.get("correct"))
        if isinstance(cached_result, dict) and "correct" in cached_result
        else bool(int(session.get("user_score") or 0))
    )
    result = dict(cached_result) if isinstance(cached_result, dict) else {
        "ok": True,
        "handled": True,
        "kind": "guess" if correct else "user_guess_recovery",
        "correct": correct,
    }
    result.update({
        "phase": "word_picking",
        "message": _localized_line(
            normalized_locale,
            "user_correct" if correct else "guess_timeout",
        ),
        "message_source": "fallback",
        "answer": _word_public(_WORD_BY_ID[answer_id], normalized_locale),
        "user_draw_options": user_draw_options,
        "draw_seconds": ROUND_DRAW_SECONDS,
        "state": _public_round_state(session, normalized_locale),
    })
    return result


def _store_ai_guess_transition_result(
    session: dict[str, Any],
    locale: str,
    result: dict[str, Any],
) -> None:
    session["ai_guess_transition_result"] = result
    session[_AI_GUESS_TRANSITION_LOCALE_KEY] = _normalize_locale(locale)
    session[_AI_GUESS_TRANSITION_ROUND_KEY] = str(session.get("round_id") or "")


def _ai_guess_transition_result(
    session: dict[str, Any],
    locale: str,
) -> dict[str, Any]:
    cached = session.get("ai_guess_transition_result")
    round_id = str(session.get("round_id") or "")
    cache_is_current = (
        isinstance(cached, dict)
        and bool(round_id)
        and str(session.get(_AI_GUESS_TRANSITION_ROUND_KEY) or "")
        == round_id
    )
    normalized_locale = _normalize_locale(locale)
    if (
        cache_is_current
        and session.get(_AI_GUESS_TRANSITION_LOCALE_KEY) == normalized_locale
    ):
        return cached

    cached_result = cached if cache_is_current else None
    correct = bool(session.get("last_ai_guess_correct"))
    result = dict(cached_result) if isinstance(cached_result, dict) else {
        "ok": True,
        "kind": "ai_guess_recovery",
    }
    result.update({
        "phase": "summary",
        "message": _localized_line(
            normalized_locale,
            "ai_correct" if correct else "ai_wrong",
        ),
        "message_source": "fallback",
        "evaluation": _summary_evaluation_fallback(
            normalized_locale,
            correct=correct,
        ),
        "evaluation_source": "fallback",
        "state": _public_round_state(session, normalized_locale),
    })

    answer_id = str(session.get("user_word_id") or "")
    if answer_id in _WORD_BY_ID:
        result["answer"] = _word_public(_WORD_BY_ID[answer_id], normalized_locale)
    else:
        result.pop("answer", None)

    if result.get("kind") == "ai_guess" or "guess" in result:
        guess_id = str(session.get("last_ai_guess_word_id") or "")
        if not guess_id and isinstance(result.get("guess"), dict):
            guess_id = str(result["guess"].get("id") or "")
        if guess_id in _WORD_BY_ID:
            result["guess"] = _word_public(_WORD_BY_ID[guess_id], normalized_locale)
        else:
            result.pop("guess", None)
    return result


async def _handle_drawing_guess_timeout_payload(
    *,
    data: dict[str, Any],
    session: dict[str, Any],
    locale: str,
) -> dict[str, Any]:
    phase = session.get("phase")
    timeout_kind = str(data.get("timeout_kind") or "").strip()
    if timeout_kind not in {"", "user_guessing", "ai_guessing"}:
        return {
            "ok": False,
            "reason": "invalid_timeout_kind",
            "state": _public_round_state(session, locale),
        }
    if timeout_kind == "user_guessing":
        if phase == "word_picking":
            recovered = _user_guess_transition_result(session, locale)
            if recovered is not None:
                return recovered
            return {
                "ok": False,
                "reason": "timeout_transition_unavailable",
                "state": _public_round_state(session, locale),
            }
        if phase != "user_guessing":
            return {
                "ok": False,
                "reason": "stale_timeout_phase",
                "state": _public_round_state(session, locale),
            }
    elif timeout_kind == "ai_guessing":
        if phase == "summary":
            return _ai_guess_transition_result(session, locale)
        if phase not in {"user_drawing", "ai_guessing", "ai_guess_feedback"}:
            return {
                "ok": False,
                "reason": "stale_timeout_phase",
                "state": _public_round_state(session, locale),
            }
    if phase == "user_guessing":
        _adopt_pending_ai_drawing_review(session, reason="round_timeout_received")
    if phase == "word_picking":
        recovered = _user_guess_transition_result(session, locale)
        if recovered is not None:
            return recovered
    if phase == "user_guessing":
        answer = _WORD_BY_ID[str(session["ai_word_id"])]
        session["phase"] = "word_picking"
        fallback_line = _localized_line(locale, "guess_timeout")
        result = {
            "ok": True,
            "phase": session["phase"],
            "kind": "user_guess_timeout",
            "message": fallback_line,
            "message_source": "fallback",
            "answer": _word_public(answer, locale),
            "user_draw_options": _user_word_options_public(session, locale),
            "draw_seconds": ROUND_DRAW_SECONDS,
            "state": _public_round_state(session, locale),
        }
        _store_user_guess_transition_result(session, locale, result)
        try:
            line, line_source = await _generate_persona_game_line(
                session=session,
                locale=locale,
                lanlan_name=str(session.get("lanlan_name") or data.get("lanlan_name") or ""),
                event="user_guess_timeout",
                fallback=fallback_line,
                details={
                    "answer_label": _word_public(answer, locale)["label"],
                    "allow_answer_reveal": True,
                },
            )
        except asyncio.CancelledError:
            _append_game_chat(session, "assistant", fallback_line, kind="guess_result")
            raise
        result["message"] = line
        result["message_source"] = line_source
        _append_game_chat(session, "assistant", line, kind="guess_result")
        return result
    if phase == "user_drawing":
        session["phase"] = "ai_guessing"
        return {"ok": True, "phase": session["phase"], "state": _public_round_state(session, locale)}
    if phase in {"ai_guessing", "ai_guess_feedback"}:
        return await _settle_drawing_guess_ai_timeout(data=data, session=session, locale=locale)
    return {"ok": True, "phase": session.get("phase"), "state": _public_round_state(session, locale)}


async def _settle_drawing_guess_ai_timeout(
    *,
    data: dict[str, Any],
    session: dict[str, Any],
    locale: str,
) -> dict[str, Any]:
    answer = _WORD_BY_ID[str(session["user_word_id"])]
    session["phase"] = "summary"
    attempts = int(session.get("ai_guess_attempts") or 0)
    lanlan_name = str(session.get("lanlan_name") or data.get("lanlan_name") or "")
    fallback_line = _localized_line(locale, "ai_wrong")
    result = {
        "ok": True,
        "phase": session["phase"],
        "kind": "ai_guess_timeout",
        "message": fallback_line,
        "evaluation": _summary_evaluation_fallback(locale, correct=False),
        "message_source": "fallback",
        "evaluation_source": "fallback",
        "answer": _word_public(answer, locale),
        "memory": None,
        "state": _public_round_state(session, locale),
    }
    _store_ai_guess_transition_result(session, locale, result)
    # Both lines use the same settled state and neither depends on the other.
    # Overlap them so the longer reply budget plus memory still fits the 30s
    # timeout-command contract. Always cancel/join the child with this request.
    evaluation_task = asyncio.create_task(_generate_summary_evaluation(
        session=session,
        locale=locale,
        lanlan_name=lanlan_name,
        correct=False,
        answer=answer,
        guessed_word=None,
        attempts=attempts,
    ))
    try:
        line, line_source = await _generate_persona_game_line(
            session=session,
            locale=locale,
            lanlan_name=lanlan_name,
            event="ai_guess_final_miss",
            fallback=fallback_line,
            details={
                "answer_label": _word_public(answer, locale)["label"],
                "allow_answer_reveal": True,
                "attempt": attempts,
                "max_attempts": MAX_AI_GUESS_ATTEMPTS,
            },
        )
        result["message"] = line
        result["message_source"] = line_source
        evaluation, evaluation_source = await evaluation_task
        result["evaluation"] = evaluation
        result["evaluation_source"] = evaluation_source
        result["memory"] = await _maybe_write_drawing_guess_memory_summary(
            session=session,
            locale=locale,
            lanlan_name=lanlan_name,
            correct=False,
            answer=answer,
            guessed_word=None,
            attempts=attempts,
        )
    except asyncio.CancelledError:
        _append_game_chat(session, "assistant", result["message"], kind="vision_guess")
        raise
    finally:
        if not evaluation_task.done():
            evaluation_task.cancel()
        await asyncio.gather(evaluation_task, return_exceptions=True)
    _append_game_chat(session, "assistant", result["message"], kind="vision_guess")
    return result


async def _run_drawing_guess_vision_turn(
    *,
    session: dict[str, Any],
    locale: str,
    lanlan_name: str,
    image_data_url: str,
    user_hint: str,
    settle_on_miss: bool = False,
    live_preview: bool = False,
    proposed_guess: dict[str, Any] | None = None,
) -> dict[str, Any]:
    # The raw data URL is intentionally not logged or persisted.
    if user_hint:
        _append_game_chat(session, "user", user_hint, kind="live_voice_hint" if live_preview else "hint")
    answer = _WORD_BY_ID[str(session["user_word_id"])]
    if live_preview:
        attempts = int(session.get("live_voice_guess_attempts") or 0) + 1
        guess_session = {
            **session,
            "live_voice_guess_attempts": attempts,
            "ai_guess_attempts": attempts,
        }
    else:
        attempts = int(session.get("ai_guess_attempts") or 0) + 1
        guess_session = {
            **session,
            "ai_guess_attempts": min(attempts, MAX_AI_GUESS_ATTEMPTS),
        }

    vision_is_current = _drawing_vision_scope(session)
    model_guess = proposed_guess
    if model_guess is None:
        try:
            async with asyncio.timeout(AI_GUESS_MODEL_BUDGET_SECONDS):
                model_guess = await _generate_vision_guess(
                    session=guess_session,
                    locale=locale,
                    lanlan_name=lanlan_name,
                    image_data_url=image_data_url,
                    user_hint=user_hint,
                    is_current=vision_is_current,
                )
                if model_guess is None:
                    model_guess = await _generate_text_context_guess(
                        session=guess_session,
                        locale=locale,
                        lanlan_name=lanlan_name,
                        user_hint=user_hint,
                    )
        except TimeoutError:
            logger.info(
                "drawing_guess combined guess budget exhausted: lanlan=%s session=%s",
                lanlan_name,
                session.get("session_id") or "",
            )
    source = str(model_guess.get("source") or "model_guess") if model_guess else "fallback_static"
    if model_guess:
        guessed_word = model_guess["word"]
        correct = _matches_word(guessed_word.id, answer)
        message = model_guess.get("message") or ""
        confidence = float(model_guess.get("confidence") or 0.0)
    else:
        correct = _matches_word(user_hint, answer)
        guessed_word = answer if correct else _wrong_word(answer)
        message = ""
        confidence = 1.0 if correct else 0.2

    # The structured guess is authoritative.  A correct guess may naturally
    # name itself, while a short line attached to a *different* guess must not
    # smuggle the still-hidden answer into the chat bubble.
    if message and not correct:
        message, answer_blocked = _guard_hidden_answer_model_line(
            message,
            session=session,
            answer=answer,
        )
        if answer_blocked:
            logger.info(
                "drawing_guess visual guess line rejected: lanlan=%s session=%s source=%s reason=hidden_answer_alias",
                lanlan_name,
                session.get("session_id") or "",
                source,
            )

    round_will_summarize = bool(correct or (not live_preview and (settle_on_miss or attempts >= MAX_AI_GUESS_ATTEMPTS)))
    message_source = source if message else "fallback"
    if round_will_summarize or not message:
        event = "ai_guess_attempt"
        line_details: dict[str, Any] = {
            "guess_label": _word_public(guessed_word, locale)["label"],
            "attempt": attempts,
            "max_attempts": MAX_AI_GUESS_ATTEMPTS,
            "guess_feedback_pending": not live_preview,
            "live_voice_preview": live_preview,
            "user_is_still_drawing": live_preview,
        }
        if correct:
            line_details.update({
                "allow_answer_reveal": False,
                "speak_as_visual_guess": True,
                "do_not_imply_prior_knowledge": True,
            })
        else:
            line_details.update({
                "allow_answer_reveal": False,
                "speak_as_visual_guess": True,
                "do_not_imply_prior_knowledge": True,
            })
        message, message_source = await _generate_persona_game_line(
            session=guess_session,
            locale=locale,
            lanlan_name=lanlan_name,
            event=event,
            fallback=_localized_line(locale, "ai_correct" if correct else "ai_wrong"),
            details=line_details,
        )

    if live_preview:
        session["live_voice_guess_attempts"] = attempts
    else:
        session["ai_guess_attempts"] = min(attempts, MAX_AI_GUESS_ATTEMPTS)

    if correct:
        session["ai_score"] = 1
        session["phase"] = "summary"
    elif live_preview:
        session["phase"] = "user_drawing"
    elif settle_on_miss or attempts >= MAX_AI_GUESS_ATTEMPTS:
        session["phase"] = "summary"
    else:
        session["phase"] = "ai_guess_feedback"

    session["last_ai_guess_word_id"] = guessed_word.id
    session["last_ai_guess_correct"] = bool(correct)
    session["last_ai_guess_attempt"] = attempts

    round_is_complete = session["phase"] == "summary"
    result = {
        "ok": True,
        "handled": True,
        "kind": "ai_guess",
        "guess": _word_public(guessed_word, locale),
        "correct": correct,
        "attempt": attempts if live_preview else session["ai_guess_attempts"],
        "max_attempts": MAX_AI_GUESS_ATTEMPTS,
        "message": message,
        "evaluation": (
            _summary_evaluation_fallback(locale, correct=correct)
            if round_is_complete
            else None
        ),
        "message_source": message_source,
        "evaluation_source": "fallback" if round_is_complete else None,
        "confidence": confidence,
        "source": source,
        "live_preview": live_preview,
        "answer": _word_public(answer, locale) if round_is_complete else None,
        "memory": None,
        "can_retry": session["phase"] == "ai_guess_feedback",
        "state": _public_round_state(session, locale),
    }
    if round_is_complete:
        _store_ai_guess_transition_result(session, locale, result)
        try:
            evaluation, evaluation_source = await _generate_summary_evaluation(
                session=session,
                locale=locale,
                lanlan_name=lanlan_name,
                correct=correct,
                answer=answer,
                guessed_word=guessed_word,
                attempts=attempts,
            )
            result["evaluation"] = evaluation
            result["evaluation_source"] = evaluation_source
            result["memory"] = await _maybe_write_drawing_guess_memory_summary(
                session=session,
                locale=locale,
                lanlan_name=lanlan_name,
                correct=correct,
                answer=answer,
                guessed_word=guessed_word,
                attempts=attempts,
            )
        except asyncio.CancelledError:
            _append_game_chat(session, "assistant", message, kind="vision_guess")
            raise

    _append_game_chat(session, "assistant", message, kind="vision_guess")
    logger.info(
        "drawing_guess AI vision result: lanlan=%s session=%s source=%s attempt=%s correct=%s",
        lanlan_name,
        session.get("session_id") or "",
        source,
        attempts,
        bool(correct),
    )
    return result


@router.post("/vision-guess")
async def drawing_guess_vision_guess(request: Request):
    data = await _payload(request)
    validation_error = _validate_drawing_guess_mutation(request, data)
    if validation_error is not None:
        return validation_error
    session, error = _require_session(data)
    if error:
        return {"ok": False, "reason": error}
    locale = _resolve_round_locale(data, session)
    if session.get("phase") not in {"user_drawing", "ai_guessing", "ai_guess_feedback"}:
        return {"ok": True, "handled": False, "reason": "not_ai_guessing", "state": _public_round_state(session, locale)}

    lock, busy = await _acquire_session_lock(session, locale)
    if busy is not None:
        return busy
    try:
        identity_error = _drawing_guess_session_identity_error(data, session)
        if identity_error:
            return {"ok": False, "reason": identity_error}
        if session.get("phase") not in {"user_drawing", "ai_guessing", "ai_guess_feedback"}:
            return {"ok": True, "handled": False, "reason": "not_ai_guessing", "state": _public_round_state(session, locale)}
        result = await _run_drawing_guess_vision_turn(
            session=session,
            locale=locale,
            lanlan_name=str(session.get("lanlan_name") or data.get("lanlan_name") or ""),
            image_data_url=str(data.get("image_data_url") or ""),
            user_hint=str(data.get("user_hint") or "").strip(),
            settle_on_miss=bool(data.get("settle_on_miss") or data.get("time_expired")),
        )
        identity_error = _drawing_guess_session_identity_error(data, session)
        return {"ok": False, "reason": identity_error} if identity_error else result
    finally:
        if lock is not None:
            lock.release()


def _localized_line(locale: str, key: str) -> str:
    lines = {
        "en": {
            "ai_drawing_ready": "I hid the answer in my little masterpiece. Come on, guess.",
            "user_correct": "You spotted it. Fine, your turn to draw while I watch closely.",
            "user_wrong": "Not there yet, but that guess had nerve. Want a tiny hint?",
            "guess_timeout": "Time is up, so I have to reveal it. Now let me judge your drawing.",
            "ai_correct": "Wait, I think I caught it.",
            "ai_wrong": "That guess wandered off a little. Let me stare at it again.",
            "chat_fallback": "I'm right here watching. You can draw and ramble at me at the same time.",
        },
        "zh-CN": {
            "ai_drawing_ready": "我画好了，藏得还算认真。你来猜猜？",
            "user_correct": "被你看出来了。好吧，这次换你画，我会认真盯着的。",
            "user_wrong": "还没抓到重点，不过这个猜法不丢人。要不要我悄悄给点方向？",
            "guess_timeout": "时间到啦，答案先揭开。接下来换我看你画。",
            "ai_correct": "等等，我觉得我抓到了。",
            "ai_wrong": "这个猜得有点飘，我再盯一眼。",
            "chat_fallback": "我在这边看着呢，画画也可以顺手和我碎碎念。",
        },
        "zh-TW": {
            "ai_drawing_ready": "我畫好了，藏得還算認真。你來猜猜？",
            "user_correct": "被你看出來了。好吧，這次換你畫，我會認真盯著的。",
            "user_wrong": "還沒抓到重點，不過這個猜法不丟人。要不要我悄悄給點方向？",
            "guess_timeout": "時間到啦，答案先揭開。接下來換我看你畫。",
            "ai_correct": "等等，我覺得我抓到了。",
            "ai_wrong": "這個猜得有點飄，我再盯一眼。",
            "chat_fallback": "我在這邊看著呢，畫畫也可以順手和我碎碎念。",
        },
        "ja": {
            "ai_drawing_ready": "描けたよ。わりと本気で隠したから、当ててみて？",
            "user_correct": "見抜かれたか。じゃあ次はあなたの絵をじっくり見るね。",
            "user_wrong": "そこじゃないけど、悪くない寄り道。少しだけヒントいる？",
            "guess_timeout": "時間だよ。答えはここで開けて、次はあなたの番ね。",
            "ai_correct": "待って、これ分かった気がする。",
            "ai_wrong": "その答えは少し迷子かも。もう一回見つめるね。",
            "chat_fallback": "ちゃんと見てるよ。描きながら話してくれて大丈夫。",
        },
        "ko": {
            "ai_drawing_ready": "다 그렸어요. 꽤 열심히 숨겼으니까 한번 맞혀 봐요.",
            "user_correct": "들켰네요. 좋아요, 이제 당신 그림을 제가 빤히 볼 차례예요.",
            "user_wrong": "아직 핵심은 아니지만 그 추측은 꽤 용감했어요. 살짝 힌트 줄까요?",
            "guess_timeout": "시간 끝이에요. 답은 여기서 열고, 이제 당신 그림을 볼게요.",
            "ai_correct": "잠깐, 저 이거 잡은 것 같아요.",
            "ai_wrong": "그 추측은 조금 헤맨 것 같아요. 제가 다시 노려볼게요.",
            "chat_fallback": "여기서 보고 있어요. 그리면서 편하게 말해도 돼요.",
        },
        "ru": {
            "ai_drawing_ready": "Я дорисовала и даже постаралась спрятать ответ. Ну, угадывай.",
            "user_correct": "Ты меня раскусил. Ладно, теперь я внимательно смотрю на твой рисунок.",
            "user_wrong": "Пока не туда, но попытка была смелая. Хочешь крошечную подсказку?",
            "guess_timeout": "Время вышло, так что раскрываю ответ. Теперь посмотрим на твой рисунок.",
            "ai_correct": "Подожди, кажется, я поймала ответ.",
            "ai_wrong": "Этот вариант немного убежал в сторону. Дай я еще посмотрю.",
            "chat_fallback": "Я здесь и смотрю. Можешь рисовать и болтать со мной одновременно.",
        },
        "pt": {
            "ai_drawing_ready": "Terminei meu desenho e escondi a resposta direitinho. Vai, tenta adivinhar.",
            "user_correct": "Você descobriu. Certo, agora eu vou ficar de olho no seu desenho.",
            "user_wrong": "Ainda não chegou lá, mas esse palpite teve coragem. Quer uma dica pequena?",
            "guess_timeout": "O tempo acabou, então vou revelar. Agora me deixa olhar o seu desenho.",
            "ai_correct": "Espera, acho que peguei.",
            "ai_wrong": "Esse palpite saiu um pouco da trilha. Vou encarar de novo.",
            "chat_fallback": "Estou aqui olhando. Pode desenhar e conversar comigo ao mesmo tempo.",
        },
        "es": {
            "ai_drawing_ready": "Ya terminé mi dibujo y escondí la respuesta con cuidado. A ver si la sacas.",
            "user_correct": "Me descubriste. Bien, ahora me toca mirar tu dibujo de cerca.",
            "user_wrong": "Todavía no, pero ese intento tuvo estilo. ¿Quieres una pista pequeñita?",
            "guess_timeout": "Se acabó el tiempo, así que revelo la respuesta. Ahora quiero ver tu dibujo.",
            "ai_correct": "Espera, creo que ya lo pesqué.",
            "ai_wrong": "Ese intento se me fue un poco de lado. Déjame mirarlo otra vez.",
            "chat_fallback": "Estoy aquí mirando. Puedes dibujar y hablar conmigo a la vez.",
        },
    }
    locale_lines = lines.get(locale, lines["en"])
    return locale_lines.get(key) or lines["en"].get(key) or ""


__all__ = [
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
