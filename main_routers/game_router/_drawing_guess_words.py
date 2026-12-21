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

"""Thin router facade for Drawing Guess words, guess matching, cycle pools, and sessions.

Canonical domain logic lives in ``services/game/drawing_guess_words.py``.
This module retains FastAPI request/CSRF helpers, ``role_runtime`` clock sync,
and late-binding wrappers that preserve monkeypatch surfaces on
``main_routers.game_router.drawing_guess``.
"""

from __future__ import annotations

__all__ = [
    "DrawingGuessWord",
    "_AI_RETRY_HINT_RE",
    "_ALIAS_NEGATION_SUFFIXES",
    "_CJK_ALIAS_NEGATION_RE",
    "_CJK_ALIAS_PREFIX_CHARS",
    "_CJK_ALIAS_SUFFIX_CHARS",
    "_CJK_CHAR_RE",
    "_HAN_INNER_SPACE_RE",
    "_KOREAN_AFFIRMATIVE_QUESTION_SUFFIXES",
    "_SPACED_ALIAS_NEGATION_RE",
    "_TEXT_NORMALIZER_RE",
    "_USER_GUESS_INTENT_RE",
    "_USER_GUESS_SUCCESS_LINE_RE",
    "_WORD_EXTRA_ALIASES",
    "_activate_word_cycle_pool",
    "_alias_is_negated",
    "_cjk_boundary_ok",
    "_collapse_han_spaces",
    "_contains_alias_with_guess_boundary",
    "_contains_alias_with_output_boundary",
    "_draw_word_ids_from_cycle",
    "_draw_words_from_cycle",
    "_ensure_user_word_options",
    "_exclude_word_id_from_cycle",
    "_extract_explicit_classifier_guess",
    "_extract_user_guess_word",
    "_fold_guess_text",
    "_guard_hidden_answer_model_line",
    "_has_unscored_user_guess_success",
    "_has_user_guess_intent",
    "_hidden_answer_for_model_output",
    "_is_ai_retry_hint",
    "_is_direct_answer_request",
    "_is_hint_request",
    "_is_hint_request_legacy",
    "_looks_like_compact_word_guess",
    "_matches_exact_word_alias",
    "_matches_word",
    "_mentions_word_alias",
    "_model_output_mentions_word",
    "_new_word_cycle_state",
    "_normalize_guess_text",
    "_normalize_locale",
    "_normalize_word_cycle_state",
    "_peek_word_ids_from_cycle",
    "_pick_round_words",
    "_pick_user_word_options",
    "_reset_word_cycle_state",
    "_rollover_word_cycle_pool_if_needed",
    "_score_payload",
    "_session_key",
    "_shuffled_word_ids",
    "_spaced_guess_text",
    "_unique_valid_word_ids",
    "_user_word_options_public",
    "_word_aliases",
    "_word_label",
    "_word_public",
]



import asyncio
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse

from services.game import drawing_guess_words as _svc
from services.game.drawing_guess_words import (  # noqa: F401
    DrawingGuessWord,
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
    _activate_word_cycle_pool,
    _alias_is_negated,
    _cjk_boundary_ok,
    _collapse_han_spaces,
    _contains_alias_with_guess_boundary,
    _contains_alias_with_output_boundary,
    _draw_word_ids_from_cycle,
    _draw_words_from_cycle,
    _ensure_user_word_options,
    _exclude_word_id_from_cycle,
    _fold_guess_text,
    _has_unscored_user_guess_success,
    _has_user_guess_intent,
    _hidden_answer_for_model_output,
    _is_ai_retry_hint,
    _is_direct_answer_request,
    _is_hint_request,
    _is_hint_request_legacy,
    _looks_like_compact_word_guess,
    _new_word_cycle_state,
    _normalize_guess_text,
    _normalize_locale,
    _normalize_word_cycle_state,
    _peek_word_ids_from_cycle,
    _pick_round_words,
    _pick_user_word_options,
    _reset_word_cycle_state,
    _rollover_word_cycle_pool_if_needed,
    _score_payload,
    _session_key,
    _shuffled_word_ids,
    _spaced_guess_text,
    _unique_valid_word_ids,
    _user_word_options_public,
    _word_aliases,
    _word_label,
    _word_public,
)


def _resolve_round_locale(
    data: dict[str, Any], session: dict[str, Any] | None = None
) -> str:
    """Resolve the active Drawing Guess round locale using router language policy."""
    from . import drawing_guess as _dg
    from .char_info import (
        _extract_request_language_full,
        _extract_request_render_language_full,
        _resolve_game_prompt_locale,
    )

    session = session or {}
    request_locale = _extract_request_language_full(data)
    render_locale = _extract_request_render_language_full(data)
    # Legacy follow-up requests may omit both fields. Preserve their round's
    # language; new SDK requests use the shared explicit-preference/UI policy.
    if (
        not request_locale
        and not render_locale
        and session.get("locale") in _dg.SUPPORTED_LOCALES
    ):
        return session["locale"]
    return _dg._normalize_locale(
        _resolve_game_prompt_locale(
            str(data.get("lanlan_name") or session.get("lanlan_name") or ""),
            data,
            absorb_request_language=False,
        )
    )


async def _session_cleanup_loop() -> None:
    """Periodically evict expired Drawing Guess sessions."""
    from . import drawing_guess as _dg

    while True:
        await _dg.asyncio.sleep(_dg.SESSION_CLEANUP_INTERVAL_SECONDS)
        try:
            _dg._cleanup_sessions()
        except Exception as exc:
            _dg.logger.warning("drawing_guess session cleanup failed: %s", exc)


def _cleanup_sessions(now: float | None = None) -> None:
    """Evict expired Drawing Guess sessions from the facade-bound session map."""
    from . import drawing_guess as _dg

    _svc._cleanup_sessions(
        now=_dg.time.time() if now is None else now,
        sessions=_dg._drawing_guess_sessions,
        ttl_seconds=_dg.SESSION_TTL_SECONDS,
    )


def _touch(session: dict[str, Any]) -> None:
    """Update ``session['last_activity']`` using the facade clock."""
    from . import drawing_guess as _dg

    _svc._touch(session, now=_dg.time.time())


def _get_session_lock(session: dict[str, Any]) -> asyncio.Lock:
    """Return or create the per-session lock using the facade ``asyncio.Lock``."""
    from . import drawing_guess as _dg

    return _svc._get_session_lock(session, lock_cls=_dg.asyncio.Lock)


async def _acquire_session_lock(
    session: dict[str, Any], locale: str
) -> tuple[asyncio.Lock | None, dict[str, Any] | None]:
    """Acquire the per-session lock using late-bound facade lock and state helpers."""
    from . import drawing_guess as _dg

    return await _svc._acquire_session_lock(
        session,
        locale,
        get_lock_fn=_dg._get_session_lock,
        public_round_state_fn=_dg._public_round_state,
    )


def _validate_drawing_guess_mutation(
    request: Request,
    data: dict[str, Any],
) -> JSONResponse | None:
    """Reject unauthenticated/cross-site requests and non-JSON Content-Type."""
    from ..system_router._shared import _validate_local_mutation_request

    raw_ct = request.headers.get("content-type", "")
    if raw_ct and raw_ct.split(";", 1)[0].strip().lower() != "application/json":
        return JSONResponse(
            {"ok": False, "reason": "unsupported_media_type"},
            status_code=415,
        )
    return _validate_local_mutation_request(
        request,
        payload=data,
        error_defaults={"ok": False, "reason": "csrf_validation_failed"},
    )


async def _payload(request: Request) -> dict[str, Any]:
    """Read a JSON object body from ``request``, defaulting to an empty dict."""
    try:
        data = await request.json()
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _require_session(
    data: dict[str, Any],
) -> tuple[dict[str, Any] | None, str | None]:
    """Resolve and validate an active Drawing Guess session via facade hooks."""
    from . import drawing_guess as _dg

    return _svc._require_session(
        data,
        sessions=_dg._drawing_guess_sessions,
        session_identity_error_fn=_dg._drawing_guess_session_identity_error,
        touch_fn=_dg._touch,
    )


def _drawing_guess_route_identity_error(
    data: dict[str, Any],
    session: dict[str, Any] | None = None,
) -> str | None:
    """Validate direct round request identity against facade route-state hooks."""
    from . import drawing_guess as _dg

    return _svc._drawing_guess_route_identity_error(
        data,
        session,
        get_active_route_state_fn=_dg._get_active_game_route_state,
        mismatch_reason_fn=_dg.game_route_identity_mismatch_reason,
    )


def _drawing_guess_session_identity_error(
    data: dict[str, Any],
    session: dict[str, Any],
) -> str | None:
    """Revalidate a captured session against the facade session store."""
    from . import drawing_guess as _dg

    return _svc._drawing_guess_session_identity_error(
        data,
        session,
        sessions=_dg._drawing_guess_sessions,
        route_identity_error_fn=_dg._drawing_guess_route_identity_error,
    )


def _sdk_bound_drawing_guess_session_is_current(session: dict[str, Any]) -> bool:
    """Return whether an SDK-bound round session still owns the active route."""
    from . import drawing_guess as _dg

    return _svc._sdk_bound_drawing_guess_session_is_current(
        session,
        session_identity_error_fn=_dg._drawing_guess_session_identity_error,
    )


def _public_word_cycle_state(session: dict[str, Any]) -> dict[str, Any]:
    """Serialize public word-cycle state with late-bound lock inspection."""
    from . import drawing_guess as _dg

    return _svc._public_word_cycle_state(
        session,
        get_lock_fn=_dg._get_session_lock,
    )


def _public_round_state(session: dict[str, Any], locale: str) -> dict[str, Any]:
    """Serialize public round state with late-bound lock inspection."""
    from . import drawing_guess as _dg

    return _svc._public_round_state(
        session,
        locale,
        get_lock_fn=_dg._get_session_lock,
    )


def _sync_active_route_state(session: dict[str, Any], locale: str) -> None:
    """Mirror Drawing Guess round state into the active game route and role game clock."""
    from . import drawing_guess as _dg

    character_name = str(session.get("lanlan_name") or "")
    session_id = str(session.get("session_id") or "")
    key = _dg._session_key(character_name, session_id)
    if _dg._drawing_guess_sessions.get(key) is not session:
        return
    state = (
        _dg._get_active_game_route_state(character_name, "drawing_guess")
        if character_name
        else None
    )
    if not isinstance(state, dict):
        return
    if _dg.game_route_identity_mismatch_reason(
        expected_session_id=state.get("session_id"),
        expected_sdk_route_instance_id=state.get("_sdk_route_instance_id"),
        actual_session_id=session_id,
        actual_sdk_route_instance_id=session.get("_sdk_route_instance_id"),
    ):
        return
    state["last_state"] = _dg._public_round_state(session, locale)
    state["client_round_token"] = session.get("client_round_token")
    state["i18n_language"] = locale
    state["last_activity"] = _dg.time.time()

    # The server owns the guessing clock. A client frame cannot start it.
    from main_logic.role_runtime.settings import deliberation_enabled

    if not deliberation_enabled():
        return

    from main_logic.role_runtime import game_clock
    from main_routers.shared_state import get_session_manager

    from .route_lifecycle import _route_heartbeat_expired

    owner = getattr(get_session_manager().get(character_name), "_role_runtime", None)
    activation = state.get("_route_activation_id")
    round_id = session.get("round_id")
    guessing = session.get("phase") == "user_guessing" and activation and round_id
    scene = f"{activation}/{round_id}" if guessing else None

    def is_current():
        return (
            _dg._get_active_game_route_state(character_name, "drawing_guess") is state
            and state.get("_route_activation_id") == activation
            and not state.get("_exit_flow_started")
            and not _route_heartbeat_expired(state, _dg.time.time())
            and _dg._drawing_guess_sessions.get(key) is session
            and session.get("round_id") == round_id
            and session.get("phase") == "user_guessing"
        )

    game_clock.observe(owner, scene, _dg.ROUND_GUESS_SECONDS, is_current=is_current)
def _matches_word(text: Any, word: DrawingGuessWord, word_aliases_fn: Any = None) -> bool:
    from . import drawing_guess as _dg
    if word_aliases_fn is None:
        word_aliases_fn = _dg._word_aliases
    return _svc._matches_word(text, word, word_aliases_fn=word_aliases_fn)

def _matches_exact_word_alias(text: Any, word: DrawingGuessWord, word_aliases_fn: Any = None) -> bool:
    from . import drawing_guess as _dg
    if word_aliases_fn is None:
        word_aliases_fn = _dg._word_aliases
    return _svc._matches_exact_word_alias(text, word, word_aliases_fn=word_aliases_fn)

def _mentions_word_alias(text: Any, word: DrawingGuessWord, word_aliases_fn: Any = None) -> bool:
    from . import drawing_guess as _dg
    if word_aliases_fn is None:
        word_aliases_fn = _dg._word_aliases
    return _svc._mentions_word_alias(text, word, word_aliases_fn=word_aliases_fn)

def _model_output_mentions_word(text: Any, word: DrawingGuessWord, word_aliases_fn: Any = None) -> bool:
    from . import drawing_guess as _dg
    if word_aliases_fn is None:
        word_aliases_fn = _dg._word_aliases
    return _svc._model_output_mentions_word(text, word, word_aliases_fn=word_aliases_fn)

def _extract_user_guess_word(text: str, word_aliases_fn: Any = None) -> DrawingGuessWord | None:
    from . import drawing_guess as _dg
    explicit_aliases = word_aliases_fn is not None
    if not explicit_aliases:
        word_aliases_fn = _dg._word_aliases
    matches_fn = None if explicit_aliases and _dg._matches_exact_word_alias is _matches_exact_word_alias else _dg._matches_exact_word_alias
    mentions_fn = None if explicit_aliases and _dg._mentions_word_alias is _mentions_word_alias else _dg._mentions_word_alias
    return _svc._extract_user_guess_word(
        text,
        matches_exact_word_alias_fn=matches_fn,
        mentions_word_alias_fn=mentions_fn,
        word_aliases_fn=word_aliases_fn,
    )

def _guard_hidden_answer_model_line(
    line: Any,
    *,
    session: dict[str, Any],
    allow_answer_reveal: bool = False,
    answer: DrawingGuessWord | None = None,
    hidden_answer_for_model_output_fn: Any = None,
    model_output_mentions_word_fn: Any = None,
    word_aliases_fn: Any = None,
) -> tuple[str, bool]:
    from . import drawing_guess as _dg
    explicit_aliases = word_aliases_fn is not None
    if not explicit_aliases:
        word_aliases_fn = _dg._word_aliases
    if hidden_answer_for_model_output_fn is None:
        hidden_answer_for_model_output_fn = _dg._hidden_answer_for_model_output
    
    mentions_fn = model_output_mentions_word_fn
    if mentions_fn is None:
        mentions_fn = None if explicit_aliases and _dg._model_output_mentions_word is _model_output_mentions_word else _dg._model_output_mentions_word
    
    return _svc._guard_hidden_answer_model_line(
        line,
        session=session,
        allow_answer_reveal=allow_answer_reveal,
        answer=answer,
        hidden_answer_for_model_output_fn=hidden_answer_for_model_output_fn,
        model_output_mentions_word_fn=mentions_fn,
        word_aliases_fn=word_aliases_fn,
    )

def _extract_explicit_classifier_guess(
    user_text: str, guess_text: Any,
    word_aliases_fn: Any = None,
    extract_user_guess_word_fn: Any = None,
    mentions_word_alias_fn: Any = None,
) -> DrawingGuessWord | None:
    from . import drawing_guess as _dg
    explicit_aliases = word_aliases_fn is not None
    if not explicit_aliases:
        word_aliases_fn = _dg._word_aliases
    
    extract_fn = extract_user_guess_word_fn
    if extract_fn is None:
        extract_fn = None if explicit_aliases and _dg._extract_user_guess_word is _extract_user_guess_word else _dg._extract_user_guess_word
    
    mentions_fn = mentions_word_alias_fn
    if mentions_fn is None:
        mentions_fn = None if explicit_aliases and _dg._mentions_word_alias is _mentions_word_alias else _dg._mentions_word_alias
    
    return _svc._extract_explicit_classifier_guess(
        user_text,
        guess_text,
        word_aliases_fn=word_aliases_fn,
        extract_user_guess_word_fn=extract_fn,
        mentions_word_alias_fn=mentions_fn,
    )
