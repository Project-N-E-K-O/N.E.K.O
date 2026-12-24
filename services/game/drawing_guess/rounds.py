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

"""Round admission, lock ownership, drawing and live audience handling."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from config.prompts.prompts_drawing_guess import (
    get_drawing_guess_fallback_line as _localized_line,
)
from utils.character_name import PROFILE_NAME_MAX_UNITS, validate_character_name

from ..drawing_guess_svg import (
    _append_game_chat,
    _drawing_guess_chat_public_details,
)
from ..drawing_guess_words import (
    _AI_DRAWING_REVIEW_KEY,
    _LIVE_BUSY_KEY,
    _LIVE_IDLE_PHASES,
    _WORD_BY_ID,
    ROUND_GUESS_SECONDS,
    _normalize_word_cycle_state,
    _pick_round_words,
    _session_key,
)
from ..memory_policy import _GAME_MEMORY_ARCHIVE_OWNER_FEATURE
from .persona import (
    _empty_live_lines,
    _live_prompt_snapshot,
    _return_live_callbacks,
)
from .plans import (
    _fallback_svg,
)
from .review import (
    _adopt_pending_ai_drawing_review,
    _cache_ai_drawing_review_result,
    _drawing_with_review_pending,
)


@dataclass(frozen=True, slots=True, kw_only=True)
class RoundAccess:
    """Session and route hooks for one request, including the host's ownership checks."""

    require_session: Callable[[dict], tuple[dict | None, str | None]]
    resolve_locale: Callable[..., str]
    acquire_lock: Callable[[dict, str], Awaitable[tuple[asyncio.Lock | None, dict | None]]]
    identity_error: Callable[[dict, dict], str | None]
    public_state: Callable[[dict, str], dict]
    sync_state: Callable[[dict, str], None]


async def start_round(
    data: dict[str, Any],
    *,
    access: RoundAccess,
    cleanup_sessions_fn: Callable[[], None],
    memory_consent_fn: Callable[..., str],
    route_identity_error_fn: Callable[..., str | None],
    sessions_fn: Callable[[], dict[str, dict]],
    active_route_fn: Callable[[str, str], dict | None],
    route_lock_fn: Callable[[str, str], asyncio.Lock],
    mismatch_reason_fn: Callable[..., str | None],
    clock: Callable[[], float],
    new_round_id: Callable[[], Any],
) -> dict[str, Any]:
    character_name = str(data.get("lanlan_name") or "").strip()
    session_id = str(data.get("session_id") or "").strip()
    if not character_name:
        return {"ok": False, "reason": "missing_lanlan_name"}
    name_check = validate_character_name(character_name, allow_dots=True, max_units=PROFILE_NAME_MAX_UNITS)
    if not name_check.ok and name_check.code != "reserved_route_name":
        return {"ok": False, "reason": "invalid_lanlan_name"}
    character_name = name_check.normalized
    if not session_id:
        return {"ok": False, "reason": "missing_session_id"}

    # Round creation updates both feature state and the generic SDK route state.
    # Serialize it with route start/end/supersede, then validate identity inside
    # the lock so a request queued behind a lifecycle transition cannot revive
    # an obsolete route generation.
    async with route_lock_fn(character_name, "drawing_guess"):
        identity_error = route_identity_error_fn(data)
        if identity_error:
            return {"ok": False, "reason": identity_error}

        cleanup_sessions_fn()
        locale = access.resolve_locale(data)
        session_key = _session_key(character_name, session_id)
        previous_session = sessions_fn().get(session_key)
        requested_generation = str(data.get("sdk_route_instance_id") or "").strip()
        if isinstance(previous_session, dict) and mismatch_reason_fn(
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
        now = clock()
        session = {
            "lanlan_name": character_name,
            "session_id": session_id,
            "round_id": str(new_round_id()),
            "locale": locale,
            "phase": "ai_drawing",
            "ai_word_id": ai_word.id,
            "user_word_options": [word.id for word in user_options],
            "user_score": 0,
            "ai_score": 0,
            "ai_guess_attempts": 0,
            "created_at": now,
            "last_activity": now,
            "memory_consent": memory_consent_fn(
                data,
                sdk_route_instance_id=requested_generation,
            ),
            "game_chat_history": [],
            "client_round_token": data.get("client_round_token"),
            "word_cycle": word_cycle,
        }
        if requested_generation:
            session["_sdk_route_instance_id"] = requested_generation
        sessions_fn()[session_key] = session
        if requested_generation:
            # This feature persists its own compact, answer-aware round summaries.
            # Claim archive ownership only after the active SDK route identity has
            # been validated and the round session exists under the lifecycle lock,
            # so generic postgame memory cannot write a second summary.
            route_state = active_route_fn(character_name, "drawing_guess")
            if isinstance(route_state, dict):
                route_state["game_memory_archive_owner"] = _GAME_MEMORY_ARCHIVE_OWNER_FEATURE
        access.sync_state(session, locale)
        return {"ok": True, "state": access.public_state(session, locale)}


async def draw(
    data: dict[str, Any], *, access: RoundAccess, draw_fn: Callable[..., Awaitable[dict]]
) -> dict[str, Any]:
    session, error = access.require_session(data)
    if error or session is None:
        return {"ok": False, "reason": error}
    locale = access.resolve_locale(data, session)
    lock, busy = await access.acquire_lock(session, locale)
    if busy is not None:
        return busy
    try:
        identity_error = access.identity_error(data, session)
        if identity_error:
            return {"ok": False, "reason": identity_error}
        return await draw_fn(data, session, locale)
    finally:
        if lock is not None:
            lock.release()


async def _drawing_guess_ai_draw_locked(
    data: dict[str, Any],
    session: dict[str, Any],
    locale: str,
    *,
    access: RoundAccess,
    generate_drawing_fn: Callable[..., Awaitable[dict | None]],
    game_line_fn: Callable[..., Awaitable[tuple[str, str]]],
    log: logging.Logger,
) -> dict[str, Any]:
    if session.get("phase") != "ai_drawing":
        return {
            "ok": True,
            "skipped": True,
            "reason": "not_ai_drawing",
            "phase": session.get("phase"),
            "state": access.public_state(session, locale),
        }
    word = _WORD_BY_ID[str(session["ai_word_id"])]
    character_name = str(session.get("lanlan_name") or data.get("lanlan_name") or "")
    drawing = await generate_drawing_fn(word, locale, character_name)
    identity_error = access.identity_error(data, session)
    if identity_error:
        return {"ok": False, "reason": identity_error}
    if not drawing:
        drawing = {
            "svg": _fallback_svg(word.id),
            "caption": "",
            "source": "fallback_static",
            "sanitizer": {"ok": True, "fallback": True},
        }
    log.info(
        "drawing_guess AI drawing ready: lanlan=%s session=%s source=%s attempt=%s fallback=%s repair=%s",
        character_name,
        session.get("session_id") or "",
        drawing.get("source"),
        (drawing.get("sanitizer") or {}).get("attempt"),
        bool((drawing.get("sanitizer") or {}).get("fallback")),
        (drawing.get("sanitizer") or {}).get("repair"),
    )
    line, line_source = await game_line_fn(
        session=session,
        locale=locale,
        character_name=character_name,
        event="ai_drawing_ready",
        fallback=_localized_line(locale, "ai_drawing_ready"),
    )
    identity_error = access.identity_error(data, session)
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
    access.sync_state(session, locale)
    return {
        "ok": True,
        "phase": session["phase"],
        "drawing": drawing,
        "review_pending": review_pending,
        "guess_seconds": ROUND_GUESS_SECONDS,
        "message": line,
        "message_source": line_source,
        "state": access.public_state(session, locale),
    }


async def review_drawing(
    data: dict[str, Any], *, access: RoundAccess, review_fn: Callable[..., Awaitable[dict]]
) -> dict[str, Any]:
    session, error = access.require_session(data)
    if error or session is None:
        return {"ok": False, "reason": error}
    locale = access.resolve_locale(data, session)
    identity_error = access.identity_error(data, session)
    if identity_error:
        return {"ok": False, "reason": identity_error}
    result = await review_fn(data, session, locale)
    identity_error = access.identity_error(data, session)
    return {"ok": False, "reason": identity_error} if identity_error else result


async def _drawing_guess_ai_draw_review_in_background(
    data: dict[str, Any],
    session: dict[str, Any],
    locale: str,
    *,
    access: RoundAccess,
    max_revisions: int,
    review_response_fn: Callable[[dict, str, dict], dict],
    revise_drawing_fn: Callable[..., Awaitable[dict | None]],
    review_drawing_fn: Callable[..., Awaitable[dict]],
) -> dict[str, Any]:
    record = session.get(_AI_DRAWING_REVIEW_KEY)
    if not isinstance(record, dict) or record.get("round_id") != session.get("round_id"):
        return {
            "ok": True,
            "skipped": True,
            "reason": "no_pending_ai_drawing_review",
            "phase": session.get("phase"),
            "review_pending": False,
            "state": access.public_state(session, locale),
        }
    cached_result = record.get("result")
    if isinstance(cached_result, dict):
        return review_response_fn(session, locale, cached_result)
    if not record.get("pending"):
        return {
            "ok": True,
            "skipped": True,
            "reason": "ai_drawing_review_not_pending",
            "phase": session.get("phase"),
            "review_pending": False,
            "state": access.public_state(session, locale),
        }
    if record.get("processing"):
        return {
            "ok": True,
            "skipped": True,
            "reason": "ai_drawing_review_in_progress",
            "phase": session.get("phase"),
            "review_pending": True,
            "state": access.public_state(session, locale),
        }

    drawing = record.get("drawing")
    original_plan = drawing.get("plan") if isinstance(drawing, dict) else None
    if not isinstance(drawing, dict) or not isinstance(original_plan, dict):
        _adopt_pending_ai_drawing_review(session, reason="drawing_plan_unavailable")
        cached_result = record.get("result")
        if isinstance(cached_result, dict):
            return review_response_fn(session, locale, cached_result)
        return {"ok": False, "reason": "drawing_plan_unavailable"}
    if session.get("phase") != "user_guessing":
        _adopt_pending_ai_drawing_review(session, reason="round_already_advanced")
        cached_result = record.get("result")
        if isinstance(cached_result, dict):
            return review_response_fn(session, locale, cached_result)
        return {"ok": False, "reason": "round_already_advanced"}

    character_name = str(session.get("lanlan_name") or data.get("lanlan_name") or "")
    record["processing"] = True
    try:
        review = await review_drawing_fn(
            session=session,
            locale=locale,
            character_name=character_name,
            image_data_url=str(data.get("image_data_url") or ""),
        )
        identity_error = access.identity_error(data, session)
        if identity_error:
            return {"ok": False, "reason": identity_error}
        if session.get(_AI_DRAWING_REVIEW_KEY) is not record or not record.get("pending"):
            cached_result = record.get("result")
            if isinstance(cached_result, dict):
                return review_response_fn(session, locale, cached_result)
            return {"ok": False, "reason": "stale_drawing_review"}
        if session.get("phase") != "user_guessing":
            _adopt_pending_ai_drawing_review(session, reason="round_advanced_during_review")
            cached_result = record.get("result")
            if isinstance(cached_result, dict):
                return review_response_fn(session, locale, cached_result)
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
            if revision_count < max_revisions:
                record["revision_count"] = revision_count + 1
                answer = _WORD_BY_ID.get(str(session.get("ai_word_id") or ""))
                revised_drawing = None
                if answer is not None:
                    revised_drawing = await revise_drawing_fn(
                        word=answer,
                        locale=locale,
                        character_name=character_name,
                        original_plan=original_plan,
                        review=review,
                    )
                identity_error = access.identity_error(data, session)
                if identity_error:
                    return {"ok": False, "reason": identity_error}
                if session.get(_AI_DRAWING_REVIEW_KEY) is not record or not record.get("pending"):
                    cached_result = record.get("result")
                    if isinstance(cached_result, dict):
                        return review_response_fn(session, locale, cached_result)
                    return {"ok": False, "reason": "stale_drawing_review"}
                if session.get("phase") != "user_guessing":
                    _adopt_pending_ai_drawing_review(session, reason="round_advanced_during_revision")
                    cached_result = record.get("result")
                    if isinstance(cached_result, dict):
                        return review_response_fn(session, locale, cached_result)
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
        access.sync_state(session, locale)
        return review_response_fn(session, locale, cached_result)
    finally:
        if session.get(_AI_DRAWING_REVIEW_KEY) is record:
            record["processing"] = False


async def _handle_drawing_guess_input_payload(
    data: dict[str, Any], *, access: RoundAccess, handle_input_fn: Callable[..., Awaitable[dict]]
) -> dict[str, Any]:
    session, error = access.require_session(data)
    if error or session is None:
        return {"ok": False, "reason": error}
    locale = access.resolve_locale(data, session)
    text = str(data.get("text") or "").strip()
    if not text:
        return {"ok": False, "reason": "missing_text"}
    lock, busy = await access.acquire_lock(session, locale)
    if busy is not None:
        return busy
    try:
        identity_error = access.identity_error(data, session)
        if identity_error:
            return {"ok": False, "reason": identity_error}
        result = await handle_input_fn(data, session, locale, text)
        identity_error = access.identity_error(data, session)
        return {"ok": False, "reason": identity_error} if identity_error else result
    finally:
        if lock is not None:
            lock.release()


async def handle_external_drawing_guess_transcript(
    character_name: str,
    session_id: str,
    text: str,
    *,
    route_state: dict[str, Any] | None = None,
    request_id: str | None = None,
    source: str = "external_voice_route",
    kind: str = "user-voice",
    sessions_fn: Callable[[], dict[str, dict]],
    submit_input_fn: Callable[[dict], Awaitable[dict]],
) -> dict[str, Any]:
    state = route_state if isinstance(route_state, dict) else {}
    last_state = state.get("last_state") if isinstance(state.get("last_state"), dict) else {}
    session = sessions_fn().get(_session_key(character_name, session_id))
    data: dict[str, Any] = {
        "lanlan_name": character_name,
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
    image_data_url = str(
        state.get("_last_canvas_image_data_url") or state.get("last_canvas_image_data_url") or ""
    )
    if image_data_url and phase in {"user_drawing", "ai_guessing", "ai_guess_feedback"}:
        data["image_data_url"] = image_data_url
    return await submit_input_fn(data)


async def live(
    data: dict[str, Any],
    *,
    access: RoundAccess,
    live_inbox_fn: Callable[[dict], tuple[dict | None, Any]],
    game_line_fn: Callable[..., Awaitable[tuple[str, str]]],
    session_lock_fn: Callable[[dict], asyncio.Lock],
    load_live_fn: Callable[[], tuple[Callable[[dict], bool], Any]],
    render_callbacks_fn: Callable[..., str],
    log: logging.Logger,
) -> dict[str, Any]:
    session, error = access.require_session(data)
    if error or session is None:
        return {"ok": False, "reason": error}
    locale = access.resolve_locale(data, session)
    identity_error = access.identity_error(data, session)
    if identity_error:
        return {"ok": False, "reason": identity_error}
    if str(session.get("phase") or "") not in _LIVE_IDLE_PHASES:
        return _empty_live_lines()
    if session_lock_fn(session).locked():
        return _empty_live_lines(busy=True)
    state, inbox = live_inbox_fn(session)
    if state is None or inbox is None or not getattr(inbox, "pending", 0):
        return _empty_live_lines()
    if state.get(_LIVE_BUSY_KEY):
        return _empty_live_lines(busy=True)

    callback_is_expired, live_lines = load_live_fn()

    state[_LIVE_BUSY_KEY] = True
    callbacks: list[dict[str, Any]] = []
    try:
        callbacks = inbox.take(live_lines.INTERJECT_TAKE)
        if not callbacks:
            return _empty_live_lines()
        character_name = str(session.get("lanlan_name") or data.get("lanlan_name") or "")
        details = _drawing_guess_chat_public_details(session, locale, "live_interject")
        details["live_audience_messages"] = render_callbacks_fn(
            callbacks,
            locale=locale,
            character_name=character_name,
        )
        details["allow_answer_reveal"] = False
        prompt_snapshot = _live_prompt_snapshot(session)
        line, source = await game_line_fn(
            session=session,
            locale=locale,
            character_name=character_name,
            event="live_interject",
            fallback="",
            details=details,
        )
        lock, busy = await access.acquire_lock(session, locale)
        if busy is not None:
            _return_live_callbacks(inbox, callbacks, live_lines)
            return _empty_live_lines(busy=True)
        try:
            identity_error = access.identity_error(data, session)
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
        log.info(
            "drawing_guess live interject failed: lanlan=%s session=%s err=%s",
            session.get("lanlan_name") or "",
            session.get("session_id") or "",
            type(exc).__name__,
        )
        return _empty_live_lines()
    finally:
        state[_LIVE_BUSY_KEY] = False


async def choose_word(
    data: dict[str, Any], *, access: RoundAccess, choose_word_fn: Callable[[dict, dict, str], dict]
) -> dict[str, Any]:
    session, error = access.require_session(data)
    if error or session is None:
        return {"ok": False, "reason": error}
    locale = access.resolve_locale(data, session)
    lock, busy = await access.acquire_lock(session, locale)
    if busy is not None:
        return busy
    try:
        identity_error = access.identity_error(data, session)
        if identity_error:
            return {"ok": False, "reason": identity_error}
        return choose_word_fn(data, session, locale)
    finally:
        if lock is not None:
            lock.release()


async def timeout(
    data: dict[str, Any], *, access: RoundAccess, timeout_fn: Callable[..., Awaitable[dict]]
) -> dict[str, Any]:
    session, error = access.require_session(data)
    if error or session is None:
        return {"ok": False, "reason": error}
    locale = access.resolve_locale(data, session)
    lock, busy = await access.acquire_lock(session, locale)
    if busy is not None:
        return busy
    try:
        identity_error = access.identity_error(data, session)
        if identity_error:
            return {"ok": False, "reason": identity_error}
        result = await timeout_fn(
            data=data,
            session=session,
            locale=locale,
        )
        identity_error = access.identity_error(data, session)
        return {"ok": False, "reason": identity_error} if identity_error else result
    finally:
        if lock is not None:
            lock.release()


async def vision_guess(
    data: dict[str, Any], *, access: RoundAccess, vision_turn_fn: Callable[..., Awaitable[dict]]
) -> dict[str, Any]:
    session, error = access.require_session(data)
    if error or session is None:
        return {"ok": False, "reason": error}
    locale = access.resolve_locale(data, session)
    if session.get("phase") not in {"user_drawing", "ai_guessing", "ai_guess_feedback"}:
        return {
            "ok": True,
            "handled": False,
            "reason": "not_ai_guessing",
            "state": access.public_state(session, locale),
        }

    lock, busy = await access.acquire_lock(session, locale)
    if busy is not None:
        return busy
    try:
        identity_error = access.identity_error(data, session)
        if identity_error:
            return {"ok": False, "reason": identity_error}
        if session.get("phase") not in {"user_drawing", "ai_guessing", "ai_guess_feedback"}:
            return {
                "ok": True,
                "handled": False,
                "reason": "not_ai_guessing",
                "state": access.public_state(session, locale),
            }
        result = await vision_turn_fn(
            session=session,
            locale=locale,
            character_name=str(session.get("lanlan_name") or data.get("lanlan_name") or ""),
            image_data_url=str(data.get("image_data_url") or ""),
            user_hint=str(data.get("user_hint") or "").strip(),
            settle_on_miss=bool(data.get("settle_on_miss") or data.get("time_expired")),
        )
        identity_error = access.identity_error(data, session)
        return {"ok": False, "reason": identity_error} if identity_error else result
    finally:
        if lock is not None:
            lock.release()
