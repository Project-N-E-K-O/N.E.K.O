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

"""Locked player input, drawing timeouts and AI guess settlement."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from config.prompts.prompts_drawing_guess import (
    get_drawing_guess_fallback_line as _localized_line,
)

from ..drawing_guess_svg import (
    _append_game_chat,
)
from ..drawing_guess_words import (
    _WORD_BY_ID,
    MAX_AI_GUESS_ATTEMPTS,
    ROUND_DRAW_SECONDS,
    DrawingGuessWord,
    _is_ai_retry_hint,
    _is_direct_answer_request,
    _is_hint_request,
    _store_ai_guess_transition_result,
    _store_user_guess_transition_result,
    _user_word_options_public,
    _word_public,
)
from .persona import (
    _summary_evaluation_fallback,
)
from .review import (
    _adopt_pending_ai_drawing_review,
)
from .vision import (
    _wrong_word,
)


async def _handle_drawing_guess_input_payload_locked(
    data: dict[str, Any],
    session: dict[str, Any],
    locale: str,
    text: str,
    *,
    public_state_fn: Callable[[dict, str], dict],
    hint_confidence: float,
    classify_intent_fn: Callable[..., Awaitable[dict | None]],
    clock_fn: Callable[..., Callable[[str], str | None] | None],
    extract_classifier_guess_fn: Callable[[str, Any], DrawingGuessWord | None],
    extract_guess_fn: Callable[[str], DrawingGuessWord | None],
    chat_line_fn: Callable[..., Awaitable[str | None]],
    game_line_fn: Callable[..., Awaitable[tuple[str, str]]],
    vision_turn_fn: Callable[..., Awaitable[dict]],
) -> dict[str, Any]:
    if data.get("summary_chat_only"):
        lanlan_name = str(session.get("lanlan_name") or data.get("lanlan_name") or "")
        _append_game_chat(session, "user", text, kind="summary_chat")
        line = await chat_line_fn(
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
            "state": public_state_fn(session, locale),
        }

    if session.get("phase") != "user_guessing":
        _adopt_pending_ai_drawing_review(session, reason="round_input_after_phase_advanced")
        phase = str(session.get("phase") or "")
        lanlan_name = str(session.get("lanlan_name") or data.get("lanlan_name") or "")
        feedback_intent: dict[str, Any] | None = None
        if phase == "ai_guess_feedback" and not _is_ai_retry_hint(text):
            feedback_intent = await classify_intent_fn(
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
                and float(feedback_intent.get("confidence") or 0.0) >= hint_confidence
            )
        ):
            return await vision_turn_fn(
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
            return await vision_turn_fn(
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
            line = await chat_line_fn(
                session=session,
                locale=locale,
                lanlan_name=lanlan_name,
                user_text=text,
                event=event,
            )
            source = "persona_model" if line else "fallback"
            line = line or _localized_line(locale, "chat_fallback")
            if phase == "ai_guess_feedback":
                chat_guess = extract_guess_fn(line)
                if chat_guess is not None:
                    return await vision_turn_fn(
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
                "state": public_state_fn(session, locale),
            }
        return {
            "ok": True,
            "handled": False,
            "reason": "not_user_guessing",
            "state": public_state_fn(session, locale),
        }

    word = _WORD_BY_ID[str(session["ai_word_id"])]
    guessed_word = extract_guess_fn(text)
    input_intent: dict[str, Any] | None = None
    command = {"/neko time": "game_time", "/neko advice": "review_follow"}.get(text.casefold())
    clock = clock_fn(session, text, voice=data.get("input_kind") == "user-voice", command=command)
    quick_help = _is_hint_request(text)
    if command and clock:
        input_intent = {"intent": command, "confidence": 1.0}
    elif guessed_word is None and not quick_help:
        lanlan_name = str(session.get("lanlan_name") or data.get("lanlan_name") or "")
        input_intent = await classify_intent_fn(
            session=session,
            locale=locale,
            lanlan_name=lanlan_name,
            user_text=text,
            phase="user_guessing",
            **({"timing": True} if clock else {}),
        )
        if (
            input_intent
            and input_intent.get("intent") == "guess"
            and float(input_intent.get("confidence") or 0.0) >= 0.45
        ):
            guessed_word = extract_classifier_guess_fn(text, input_intent.get("guess_text"))

    def time_reply(action):
        line = clock(action)
        return {
            "ok": True, "handled": bool(line), "kind": "chat", "source": "game_time",
            "message": line or "", "state": public_state_fn(session, locale),
        }

    if (
        clock and input_intent and input_intent.get("intent") in {"game_time", "review_follow"}
        and float(input_intent.get("confidence") or 0.0) >= 0.8
    ):
        return time_reply(input_intent["intent"])

    if guessed_word is not None:
        _append_game_chat(session, "user", text, kind="user_guess")
        guessed_public = _word_public(guessed_word, locale)
        if guessed_word.id == word.id:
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
                "state": public_state_fn(session, locale),
            }
            _store_user_guess_transition_result(session, locale, result)
            try:
                line, line_source = await game_line_fn(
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
        line, line_source = await game_line_fn(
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
            "state": public_state_fn(session, locale),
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
            "state": public_state_fn(session, locale),
        }
        _store_user_guess_transition_result(session, locale, result)
        try:
            line, line_source = await game_line_fn(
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
    if quick_help or (
        input_intent
        and input_intent.get("intent") == "hint"
        and float(input_intent.get("confidence") or 0.0) >= 0.45
    ):
        # A clue word only opens a possible help request. When a live
        # comparison is available, use this same call to choose the reply.
        timed_help = bool(clock and quick_help)
        hint_details = {
            "character_private_answer_label": _word_public(word, locale)["label"],
            "allow_answer_reveal": False,
        }
        if timed_help:
            hint_details["user_text"] = text
        else:
            _append_game_chat(session, "user", text, kind="hint_request")
            hint_details.update(generate_hint_from_answer=True, do_not_use_fixed_hint_template=True)
        line, line_source = await game_line_fn(
            session=session,
            locale=locale,
            lanlan_name=str(session.get("lanlan_name") or data.get("lanlan_name") or ""),
            event="user_guess_question" if timed_help else "hint_request",
            fallback=_localized_line(locale, "chat_fallback"),
            details=hint_details,
        )
        if timed_help:
            if line_source in ("game_time", "review_follow"):
                return time_reply(line_source)
            if line_source != "hint":
                _append_game_chat(session, "user", text, kind="chat")
                _append_game_chat(session, "assistant", line, kind="chat_reply")
                return {
                    "ok": True, "handled": True, "kind": "chat", "message": line,
                    "source": "persona_model" if line_source == "chat" else line_source,
                    "state": public_state_fn(session, locale),
                }
            _append_game_chat(session, "user", text, kind="hint_request")
            line_source = "persona_model"
        _append_game_chat(session, "assistant", line, kind="hint")
        return {
            "ok": True,
            "handled": True,
            "kind": "hint",
            "correct": False,
            "message": line,
            "message_source": line_source,
            "state": public_state_fn(session, locale),
        }

    _append_game_chat(session, "user", text, kind="chat")
    lanlan_name = str(session.get("lanlan_name") or data.get("lanlan_name") or "")
    line = await chat_line_fn(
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
        "state": public_state_fn(session, locale),
    }


async def _handle_drawing_guess_timeout_payload(
    *,
    data: dict[str, Any],
    session: dict[str, Any],
    locale: str,
    public_state_fn: Callable[[dict, str], dict],
    ai_transition_fn: Callable[[dict, str], dict],
    game_line_fn: Callable[..., Awaitable[tuple[str, str]]],
    settle_timeout_fn: Callable[..., Awaitable[dict]],
    user_transition_fn: Callable[[dict, str], dict | None],
) -> dict[str, Any]:
    phase = session.get("phase")
    timeout_kind = str(data.get("timeout_kind") or "").strip()
    if timeout_kind not in {"", "user_guessing", "ai_guessing"}:
        return {
            "ok": False,
            "reason": "invalid_timeout_kind",
            "state": public_state_fn(session, locale),
        }
    if timeout_kind == "user_guessing":
        if phase == "word_picking":
            recovered = user_transition_fn(session, locale)
            if recovered is not None:
                return recovered
            return {
                "ok": False,
                "reason": "timeout_transition_unavailable",
                "state": public_state_fn(session, locale),
            }
        if phase != "user_guessing":
            return {
                "ok": False,
                "reason": "stale_timeout_phase",
                "state": public_state_fn(session, locale),
            }
    elif timeout_kind == "ai_guessing":
        if phase == "summary":
            return ai_transition_fn(session, locale)
        if phase not in {"user_drawing", "ai_guessing", "ai_guess_feedback"}:
            return {
                "ok": False,
                "reason": "stale_timeout_phase",
                "state": public_state_fn(session, locale),
            }
    if phase == "user_guessing":
        _adopt_pending_ai_drawing_review(session, reason="round_timeout_received")
    if phase == "word_picking":
        recovered = user_transition_fn(session, locale)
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
            "state": public_state_fn(session, locale),
        }
        _store_user_guess_transition_result(session, locale, result)
        try:
            line, line_source = await game_line_fn(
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
        return {"ok": True, "phase": session["phase"], "state": public_state_fn(session, locale)}
    if phase in {"ai_guessing", "ai_guess_feedback"}:
        return await settle_timeout_fn(data=data, session=session, locale=locale)
    return {"ok": True, "phase": session.get("phase"), "state": public_state_fn(session, locale)}


async def _settle_drawing_guess_ai_timeout(
    *,
    data: dict[str, Any],
    session: dict[str, Any],
    locale: str,
    public_state_fn: Callable[[dict, str], dict],
    game_line_fn: Callable[..., Awaitable[tuple[str, str]]],
    evaluate_fn: Callable[..., Awaitable[tuple[str, str]]],
    write_memory_fn: Callable[..., Awaitable[dict]],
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
        "state": public_state_fn(session, locale),
    }
    _store_ai_guess_transition_result(session, locale, result)
    # Both lines use the same settled state and neither depends on the other.
    # Overlap them so the longer reply budget plus memory still fits the 30s
    # timeout-command contract. Always cancel/join the child with this request.
    evaluation_task = asyncio.create_task(
        evaluate_fn(
            session=session,
            locale=locale,
            lanlan_name=lanlan_name,
            correct=False,
            answer=answer,
            guessed_word=None,
            attempts=attempts,
        )
    )
    try:
        line, line_source = await game_line_fn(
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
        result["memory"] = await write_memory_fn(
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
    public_state_fn: Callable[[dict, str], dict],
    model_budget_seconds: float,
    vision_scope_fn: Callable[[dict], Callable[[], bool]],
    game_line_fn: Callable[..., Awaitable[tuple[str, str]]],
    evaluate_fn: Callable[..., Awaitable[tuple[str, str]]],
    text_guess_fn: Callable[..., Awaitable[dict | None]],
    vision_guess_fn: Callable[..., Awaitable[dict | None]],
    guard_hidden_answer_fn: Callable[..., tuple[str, bool]],
    matches_word_fn: Callable[[Any, DrawingGuessWord], bool],
    write_memory_fn: Callable[..., Awaitable[dict]],
    log: logging.Logger,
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

    vision_is_current = vision_scope_fn(session)
    model_guess = proposed_guess
    if model_guess is None:
        try:
            async with asyncio.timeout(model_budget_seconds):
                model_guess = await vision_guess_fn(
                    session=guess_session,
                    locale=locale,
                    lanlan_name=lanlan_name,
                    image_data_url=image_data_url,
                    user_hint=user_hint,
                    is_current=vision_is_current,
                )
                if model_guess is None:
                    model_guess = await text_guess_fn(
                        session=guess_session,
                        locale=locale,
                        lanlan_name=lanlan_name,
                        user_hint=user_hint,
                    )
        except TimeoutError:
            log.info(
                "drawing_guess combined guess budget exhausted: lanlan=%s session=%s",
                lanlan_name,
                session.get("session_id") or "",
            )
    source = str(model_guess.get("source") or "model_guess") if model_guess else "fallback_static"
    if model_guess:
        guessed_word = model_guess["word"]
        correct = matches_word_fn(guessed_word.id, answer)
        message = model_guess.get("message") or ""
        confidence = float(model_guess.get("confidence") or 0.0)
    else:
        correct = matches_word_fn(user_hint, answer)
        guessed_word = answer if correct else _wrong_word(answer)
        message = ""
        confidence = 1.0 if correct else 0.2

    # The structured guess is authoritative.  A correct guess may naturally
    # name itself, while a short line attached to a *different* guess must not
    # smuggle the still-hidden answer into the chat bubble.
    if message and not correct:
        message, answer_blocked = guard_hidden_answer_fn(
            message,
            session=session,
            answer=answer,
        )
        if answer_blocked:
            log.info(
                "drawing_guess visual guess line rejected: lanlan=%s session=%s source=%s reason=hidden_answer_alias",
                lanlan_name,
                session.get("session_id") or "",
                source,
            )

    round_will_summarize = bool(
        correct or (not live_preview and (settle_on_miss or attempts >= MAX_AI_GUESS_ATTEMPTS))
    )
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
        line_details.update(
            {
                "allow_answer_reveal": False,
                "speak_as_visual_guess": True,
                "do_not_imply_prior_knowledge": True,
            }
        )
        message, message_source = await game_line_fn(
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
        "evaluation": (_summary_evaluation_fallback(locale, correct=correct) if round_is_complete else None),
        "message_source": message_source,
        "evaluation_source": "fallback" if round_is_complete else None,
        "confidence": confidence,
        "source": source,
        "live_preview": live_preview,
        "answer": _word_public(answer, locale) if round_is_complete else None,
        "memory": None,
        "can_retry": session["phase"] == "ai_guess_feedback",
        "state": public_state_fn(session, locale),
    }
    if round_is_complete:
        _store_ai_guess_transition_result(session, locale, result)
        try:
            evaluation, evaluation_source = await evaluate_fn(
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
            result["memory"] = await write_memory_fn(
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
    log.info(
        "drawing_guess AI vision result: lanlan=%s session=%s source=%s attempt=%s correct=%s",
        lanlan_name,
        session.get("session_id") or "",
        source,
        attempts,
        bool(correct),
    )
    return result
