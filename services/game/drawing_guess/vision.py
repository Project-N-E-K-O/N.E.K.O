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

"""Input classification, image or text guesses and blind drawing review."""

from __future__ import annotations

import asyncio
import json
import logging
import random
from collections.abc import Callable
from typing import Any

from config.prompts.prompts_drawing_guess import (
    build_drawing_guess_drawing_review_system_prompt,
    build_drawing_guess_input_intent_system_prompt,
    build_drawing_guess_vision_system_prompt,
)

from ..drawing_guess_svg import (
    GAME_CHAT_MAX_TEXT_CHARS,
    _parse_json_object_payload,
    _recent_game_chat_payload,
    _truncate_text,
)
from ..drawing_guess_words import (
    _WORD_BY_ID,
    MAX_AI_GUESS_ATTEMPTS,
    WORDS,
    DrawingGuessWord,
    _normalize_guess_text,
    _word_label,
)
from .persona import (
    _drawing_guess_character_profile_section,
    _drawing_guess_context_payload,
    _sanitize_persona_line,
)


def _build_game_input_intent_prompts(
    *,
    session: dict[str, Any],
    locale: str,
    lanlan_name: str,
    master_name: str,
    lanlan_prompt: str,
    user_text: str,
    phase: str,
    timing: bool = False,
) -> tuple[str, str]:
    system_prompt = build_drawing_guess_input_intent_system_prompt(
        lanlan_name=lanlan_name,
        master_name=master_name,
        lanlan_prompt=lanlan_prompt,
        timing=timing and phase == "user_guessing",
    )
    user_payload = {
        "task": "classify_drawing_guess_input",
        "locale": locale,
        "phase": phase,
        "user_text": _truncate_text(user_text, GAME_CHAT_MAX_TEXT_CHARS),
        "candidate_words": _vision_guess_candidates(locale) if phase == "user_guessing" else [],
        "recent_game_chat": _recent_game_chat_payload(session),
        "rules": {
            "chat_can_mention_art_style_or_the_character_without_being_a_guess": True,
            "guess_can_include_casual_chat_around_the_answer": True,
            "hint_can_include_teasing_or_correction_around_the_clue": True,
            "feedback_phase_should_not_force_retry": True,
            "guess_text_should_be_the_proposed_answer_only": True,
            "guess_text_must_be_explicitly_present_in_user_text": True,
            "description_without_answer_word_is_not_a_guess_in_user_guessing": phase == "user_guessing",
            "feedback_description_of_drawn_object_is_hint": phase == "ai_guess_feedback",
        },
    }
    return system_prompt, json.dumps(user_payload, ensure_ascii=False)


def _parse_game_input_intent_payload(raw: Any, *, timing: bool = False) -> dict[str, Any] | None:
    parsed = _parse_json_object_payload(raw)
    if not parsed:
        return None
    intent = str(parsed.get("intent") or "").strip().lower()
    if intent not in {"guess", "hint", "chat"} and not (timing and intent in {"game_time", "review_follow"}):
        return None
    try:
        confidence = max(0.0, min(1.0, float(parsed.get("confidence"))))
    except (TypeError, ValueError):
        confidence = 0.0
    return {
        "intent": intent,
        "guess_text": _truncate_text(parsed.get("guess_text"), GAME_CHAT_MAX_TEXT_CHARS),
        "confidence": confidence,
    }


async def _classify_game_input_intent(
    *,
    session: dict[str, Any],
    locale: str,
    lanlan_name: str,
    user_text: str,
    phase: str,
    timing: bool = False,
    timeout_seconds: float,
    get_character_info_fn: Callable[[str], dict],
    log: logging.Logger,
) -> dict[str, Any] | None:
    try:
        from utils.llm_client import HumanMessage, SystemMessage, create_chat_llm_async
        from utils.token_tracker import set_call_type

        char_info = get_character_info_fn(lanlan_name)
        model = str(char_info.get("model") or "")
        if not model.strip():
            return None
        system_prompt, user_prompt = _build_game_input_intent_prompts(
            session=session,
            locale=locale,
            lanlan_name=str(char_info.get("lanlan_name") or lanlan_name or ""),
            master_name=str(char_info.get("master_name") or "player"),
            lanlan_prompt=str(char_info.get("lanlan_prompt") or ""),
            user_text=user_text,
            phase=phase,
            timing=timing,
        )
        set_call_type("drawing_guess_input_intent")
        llm = await create_chat_llm_async(
            model,
            str(char_info.get("base_url") or "") or None,
            str(char_info.get("api_key") or "") or None,
            provider_type=str(char_info.get("provider_type") or "") or None,
            api_protocol=str(char_info.get("api_protocol") or "") or None,
            max_completion_tokens=160,
            timeout=timeout_seconds,
        )
        async with llm:
            result = await asyncio.wait_for(
                llm.ainvoke(
                    [  # noqa: LLM_INPUT_BUDGET  # bounded intent prompt: one truncated user line, recent in-memory game chat, fixed small candidate bank.
                        SystemMessage(content=system_prompt),
                        HumanMessage(content=user_prompt),
                    ]
                ),
                timeout=timeout_seconds + 2.0,
            )
        intent = _parse_game_input_intent_payload(
            getattr(result, "content", ""), timing=timing and phase == "user_guessing"
        )
        if intent:
            log.info(
                "drawing_guess input intent ready: lanlan=%s session=%s phase=%s intent=%s confidence=%.2f",
                lanlan_name,
                session.get("session_id") or "",
                phase,
                intent["intent"],
                intent["confidence"],
            )
        return intent
    except asyncio.TimeoutError:
        log.info("drawing_guess input intent timed out: lanlan=%s phase=%s", lanlan_name, phase)
    except Exception as exc:
        log.info(
            "drawing_guess input intent unavailable: lanlan=%s phase=%s err=%s",
            lanlan_name,
            phase,
            type(exc).__name__,
        )
    return None


VISION_GUESS_MAX_CANDIDATES = 60


def _vision_guess_candidates(locale: str) -> list[dict[str, str]]:
    candidates: list[dict[str, str]] = []
    for word in WORDS[:VISION_GUESS_MAX_CANDIDATES]:
        candidates.append(
            {
                "id": word.id,
                "label": _word_label(word, locale),
                "category": word.category,
            }
        )
    return candidates


def _recent_drawing_context_payload(session: dict[str, Any]) -> list[dict[str, str]]:
    phases = {"user_drawing", "ai_guessing", "ai_guess_feedback"}
    kinds = {"chat", "hint", "vision_guess"}
    return [
        item
        for item in _recent_game_chat_payload(session)
        if item.get("phase") in phases and item.get("kind") in kinds
    ]


def _resolve_vision_guess_word(
    parsed: dict[str, Any], locale: str, *, matches_word_fn: Callable[[Any, DrawingGuessWord], bool]
) -> DrawingGuessWord | None:
    values = [
        parsed.get("guess_id"),
        parsed.get("guess"),
        parsed.get("label"),
        parsed.get("answer"),
    ]
    for value in values:
        text = str(value or "").strip()
        if not text:
            continue
        lowered = text.lower().replace(" ", "_")
        if lowered in _WORD_BY_ID:
            return _WORD_BY_ID[lowered]
        for word in WORDS:
            if matches_word_fn(text, word) or _normalize_guess_text(
                _word_label(word, locale)
            ) == _normalize_guess_text(text):
                return word
    return None


def _parse_vision_guess_payload(
    raw: Any, locale: str, *, matches_word_fn: Callable[[Any, DrawingGuessWord], bool]
) -> dict[str, Any] | None:
    parsed = _parse_json_object_payload(raw)
    if isinstance(parsed, dict):
        return parsed
    text = _sanitize_persona_line(raw, max_chars=180)
    if not text:
        return None
    for word in WORDS:
        if matches_word_fn(text, word):
            return {
                "guess_id": word.id,
                "confidence": 0.5,
                "short_line": text,
            }
    return None


def _build_vision_guess_prompt_parts(
    *,
    session: dict[str, Any],
    locale: str,
    lanlan_name: str,
    master_name: str,
    lanlan_prompt: str,
    user_hint: str,
    character_profile_prompt: str = "",
) -> tuple[str, str]:
    profile_section = _drawing_guess_character_profile_section(character_profile_prompt)
    character_setting = _truncate_text(lanlan_prompt, 3600).strip()
    system_prompt = build_drawing_guess_vision_system_prompt(
        character_setting=character_setting,
        lanlan_name=lanlan_name,
        master_name=master_name,
        profile_section=profile_section,
        image_available=True,
    )
    user_payload = {
        "task": "guess_user_drawing",
        "locale": locale,
        "attempt": int(session.get("ai_guess_attempts") or 0),
        "max_attempts": MAX_AI_GUESS_ATTEMPTS,
        "candidates": _vision_guess_candidates(locale),
        "user_hint": _truncate_text(user_hint, GAME_CHAT_MAX_TEXT_CHARS),
        "recent_game_chat": _recent_game_chat_payload(session),
        "answer_is_in_candidates": True,
    }
    return system_prompt, _drawing_guess_context_payload(user_payload)


def _build_vision_guess_messages(
    *,
    session: dict[str, Any],
    locale: str,
    lanlan_name: str,
    master_name: str,
    lanlan_prompt: str,
    data_url: str,
    user_hint: str,
    character_profile_prompt: str = "",
) -> list[dict[str, Any]]:
    system_prompt, user_text = _build_vision_guess_prompt_parts(
        session=session,
        locale=locale,
        lanlan_name=lanlan_name,
        master_name=master_name,
        lanlan_prompt=lanlan_prompt,
        user_hint=user_hint,
        character_profile_prompt=character_profile_prompt,
    )
    return [
        {"role": "system", "content": system_prompt},
        {
            "role": "user",
            "content": [
                {"type": "image_url", "image_url": {"url": data_url}},
                {"type": "text", "text": user_text},
            ],
        },
    ]


def _build_text_context_guess_prompts(
    *,
    session: dict[str, Any],
    locale: str,
    lanlan_name: str,
    master_name: str,
    lanlan_prompt: str,
    user_hint: str,
    character_profile_prompt: str = "",
) -> tuple[str, str]:
    profile_section = _drawing_guess_character_profile_section(character_profile_prompt)
    character_setting = _truncate_text(lanlan_prompt, 3600).strip()
    system_prompt = build_drawing_guess_vision_system_prompt(
        character_setting=character_setting,
        lanlan_name=lanlan_name,
        master_name=master_name,
        profile_section=profile_section,
        image_available=False,
    )
    user_payload = {
        "task": "guess_user_drawing_from_text_context",
        "locale": locale,
        "attempt": int(session.get("ai_guess_attempts") or 0),
        "max_attempts": MAX_AI_GUESS_ATTEMPTS,
        "candidates": _vision_guess_candidates(locale),
        "user_hint": _truncate_text(user_hint, GAME_CHAT_MAX_TEXT_CHARS),
        "drawing_stage_context": _recent_drawing_context_payload(session),
        "answer_is_in_candidates": True,
        "limits": {
            "do_not_claim_to_see_the_image": True,
            "do_not_reveal_hidden_answer_unless_guessing_it": True,
        },
    }
    return system_prompt, _drawing_guess_context_payload(user_payload)


async def _generate_text_context_guess(
    *,
    session: dict[str, Any],
    locale: str,
    lanlan_name: str,
    user_hint: str,
    timeout_seconds: float,
    get_character_info_fn: Callable[[str], dict],
    parse_guess_fn: Callable[[Any, str], dict | None],
    resolve_guess_fn: Callable[[dict, str], DrawingGuessWord | None],
    log: logging.Logger,
) -> dict[str, Any] | None:
    try:
        from utils.llm_client import HumanMessage, SystemMessage, create_chat_llm_async
        from utils.token_tracker import set_call_type

        char_info = get_character_info_fn(lanlan_name)
        model = str(char_info.get("model") or "")
        if not model.strip():
            return None
        system_prompt, user_prompt = _build_text_context_guess_prompts(
            session=session,
            locale=locale,
            lanlan_name=str(char_info.get("lanlan_name") or lanlan_name or ""),
            master_name=str(char_info.get("master_name") or "player"),
            lanlan_prompt=str(char_info.get("lanlan_prompt") or ""),
            user_hint=user_hint,
            character_profile_prompt=str(char_info.get("character_profile_prompt") or ""),
        )
        set_call_type("drawing_guess_text_guess")
        llm = await create_chat_llm_async(
            model,
            str(char_info.get("base_url") or "") or None,
            str(char_info.get("api_key") or "") or None,
            provider_type=str(char_info.get("provider_type") or "") or None,
            api_protocol=str(char_info.get("api_protocol") or "") or None,
            max_completion_tokens=360,
            timeout=timeout_seconds,
        )
        async with llm:
            result = await asyncio.wait_for(
                llm.ainvoke(
                    [  # noqa: LLM_INPUT_BUDGET  # bounded text-only game prompt: fixed candidate bank, drawing-stage chat, truncated hint/persona.
                        SystemMessage(content=system_prompt),
                        HumanMessage(content=user_prompt),
                    ]
                ),
                timeout=timeout_seconds + 2.0,
            )
        parsed = parse_guess_fn(getattr(result, "content", ""), locale)
        if not parsed:
            log.info(
                "drawing_guess text guess rejected: lanlan=%s session=%s reason=model_payload_unparseable",
                lanlan_name,
                session.get("session_id") or "",
            )
            return None
        guessed_word = resolve_guess_fn(parsed, locale)
        if guessed_word is None:
            log.info(
                "drawing_guess text guess rejected: lanlan=%s session=%s reason=guess_not_in_candidates",
                lanlan_name,
                session.get("session_id") or "",
            )
            return None
        try:
            confidence = max(0.0, min(1.0, float(parsed.get("confidence"))))
        except (TypeError, ValueError):
            confidence = 0.0
        line = _sanitize_persona_line(
            parsed.get("short_line") or parsed.get("line") or parsed.get("message"), max_chars=180
        )
        log.info(
            "drawing_guess text guess ready: lanlan=%s session=%s source=model confidence=%.2f",
            lanlan_name,
            session.get("session_id") or "",
            confidence,
        )
        return {
            "word": guessed_word,
            "confidence": confidence,
            "message": line,
            "source": "text_context_model",
        }
    except asyncio.TimeoutError:
        log.info("drawing_guess text guess timed out: lanlan=%s", lanlan_name)
    except Exception as exc:
        log.info(
            "drawing_guess text guess unavailable: lanlan=%s err=%s",
            lanlan_name,
            type(exc).__name__,
        )
    return None


async def _generate_vision_guess(
    *,
    session: dict[str, Any],
    locale: str,
    lanlan_name: str,
    image_data_url: str,
    user_hint: str,
    is_current=None,
    timeout_seconds: float,
    bounded_image_fn: Callable[[Any], str | None],
    vision_scope_fn: Callable[[dict], Callable[[], bool]],
    get_character_info_fn: Callable[[str], dict],
    parse_guess_fn: Callable[[Any, str], dict | None],
    resolve_guess_fn: Callable[[dict, str], DrawingGuessWord | None],
    log: logging.Logger,
) -> dict[str, Any] | None:
    current = is_current if is_current is not None else vision_scope_fn(session)
    data_url = bounded_image_fn(image_data_url)
    if not data_url:
        log.info(
            "drawing_guess vision guess skipped: lanlan=%s session=%s reason=invalid_image",
            lanlan_name,
            session.get("session_id") or "",
        )
        return None
    try:
        char_info = get_character_info_fn(lanlan_name)

        from utils.game_vision import analyze_game_vision

        raw_messages = _build_vision_guess_messages(
            session=session,
            locale=locale,
            lanlan_name=str(char_info.get("lanlan_name") or lanlan_name or ""),
            master_name=str(char_info.get("master_name") or "player"),
            lanlan_prompt=str(char_info.get("lanlan_prompt") or ""),
            data_url=data_url,
            user_hint=user_hint,
            character_profile_prompt=str(char_info.get("character_profile_prompt") or ""),
        )
        raw = await analyze_game_vision(
            system_prompt=str(raw_messages[0]["content"]),
            text=raw_messages[1]["content"][1]["text"],
            attachments=[{"type": "image", "image_data_url": data_url}],
            max_completion_tokens=420,
            timeout=timeout_seconds,
            is_current=current,
        )
        parsed = parse_guess_fn(raw, locale)
        if not parsed:
            log.info(
                "drawing_guess vision guess rejected: lanlan=%s session=%s reason=model_payload_unparseable",
                lanlan_name,
                session.get("session_id") or "",
            )
            return None
        guessed_word = resolve_guess_fn(parsed, locale)
        if guessed_word is None:
            log.info(
                "drawing_guess vision guess rejected: lanlan=%s session=%s reason=guess_not_in_candidates",
                lanlan_name,
                session.get("session_id") or "",
            )
            return None
        confidence_raw = parsed.get("confidence")
        try:
            confidence = max(0.0, min(1.0, float(confidence_raw)))
        except (TypeError, ValueError):
            confidence = 0.0
        line = _sanitize_persona_line(
            parsed.get("short_line") or parsed.get("line") or parsed.get("message"), max_chars=180
        )
        log.info(
            "drawing_guess vision guess ready: lanlan=%s session=%s source=model confidence=%.2f",
            lanlan_name,
            session.get("session_id") or "",
            confidence,
        )
        return {
            "word": guessed_word,
            "confidence": confidence,
            "message": line,
            "source": "vision_model",
        }
    except ValueError as exc:
        if str(exc) == "route_inactive":
            raise asyncio.CancelledError from exc
        log.info("drawing_guess shared vision unavailable: lanlan=%s", lanlan_name)
    except asyncio.TimeoutError:
        log.info("drawing_guess vision guess timed out: lanlan=%s", lanlan_name)
    except Exception as exc:
        log.info(
            "drawing_guess vision guess unavailable: lanlan=%s err=%s",
            lanlan_name,
            type(exc).__name__,
        )
    return None


def _ai_drawing_review_candidates(locale: str, round_id: Any) -> list[dict[str, str]]:
    candidates = _vision_guess_candidates(locale)
    if not candidates:
        return []
    offset = sum(ord(char) for char in str(round_id or "")) % len(candidates)
    return candidates[offset:] + candidates[:offset]


def _build_ai_drawing_review_messages(
    *,
    session: dict[str, Any],
    locale: str,
    data_url: str,
) -> list[Any]:
    from utils.llm_client import HumanMessage, SystemMessage

    user_payload = json.dumps(
        {
            "task": "identify_the_single_canvas_drawing_for_quality_review",
            "locale": locale,
            "candidates": _ai_drawing_review_candidates(locale, session.get("round_id")),
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return [
        SystemMessage(content=build_drawing_guess_drawing_review_system_prompt()),
        HumanMessage(
            content=[
                {"type": "image_url", "image_url": {"url": data_url}},
                {"type": "text", "text": user_payload},
            ]
        ),
    ]


def _parse_ai_drawing_review_payload(
    raw: Any,
    *,
    locale: str,
    answer: DrawingGuessWord,
    min_confidence: float,
    parse_guess_fn: Callable[[Any, str], dict | None],
    resolve_guess_fn: Callable[[dict, str], DrawingGuessWord | None],
) -> dict[str, Any] | None:
    parsed = parse_guess_fn(raw, locale)
    if not parsed:
        return None
    guessed_word = resolve_guess_fn(parsed, locale)
    if guessed_word is None:
        return None
    try:
        confidence = max(0.0, min(1.0, float(parsed.get("confidence"))))
    except (TypeError, ValueError):
        confidence = 0.0
    raw_issues = parsed.get("issues")
    issues = (
        [_truncate_text(issue, 140) for issue in raw_issues[:3] if str(issue or "").strip()]
        if isinstance(raw_issues, list)
        else []
    )
    return {
        "available": True,
        "accepted": guessed_word.id == answer.id and confidence >= min_confidence,
        "guess_id": guessed_word.id,
        "confidence": confidence,
        "issues": issues,
        "source": "vision_model",
    }


async def _review_ai_drawing(
    *,
    session: dict[str, Any],
    locale: str,
    lanlan_name: str,
    image_data_url: str,
    max_completion_tokens: int,
    timeout_seconds: float,
    bounded_image_fn: Callable[[Any], str | None],
    vision_scope_fn: Callable[[dict], Callable[[], bool]],
    parse_review_fn: Callable[..., dict | None],
) -> dict[str, Any]:
    current = vision_scope_fn(session)
    data_url = bounded_image_fn(image_data_url)
    if not data_url:
        return {
            "available": False,
            "accepted": False,
            "reason": "invalid_image",
            "source": "unavailable",
        }
    try:
        from utils.game_vision import analyze_game_vision

        messages = _build_ai_drawing_review_messages(
            session=session,
            locale=locale,
            data_url=data_url,
        )
        raw = await analyze_game_vision(
            system_prompt=messages[0].content,
            text=messages[1].content[1]["text"],
            attachments=[{"type": "image", "image_data_url": data_url}],
            max_completion_tokens=max_completion_tokens,
            timeout=timeout_seconds,
            is_current=current,
        )
        answer_id = str(session.get("ai_word_id") or "")
        answer = _WORD_BY_ID.get(answer_id)
        if answer is None:
            return {
                "available": False,
                "accepted": False,
                "reason": "answer_unavailable",
                "source": "unavailable",
            }
        parsed = parse_review_fn(
            raw,
            locale=locale,
            answer=answer,
        )
        if parsed is None:
            return {
                "available": False,
                "accepted": False,
                "reason": "model_payload_unparseable",
                "source": "unavailable",
            }
        return parsed
    except ValueError as exc:
        if str(exc) == "route_inactive":
            raise asyncio.CancelledError from exc
        reason = {
            "vision_unavailable": "no_vision_model",
            "timeout": "timeout",
            "invalid_image": "invalid_image",
        }.get(str(exc), "model_unavailable")
        return {"available": False, "accepted": False, "reason": reason, "source": "unavailable"}
    except asyncio.TimeoutError:
        return {
            "available": False,
            "accepted": False,
            "reason": "timeout",
            "source": "unavailable",
        }
    except Exception:
        return {
            "available": False,
            "accepted": False,
            "reason": "model_unavailable",
            "source": "unavailable",
        }


def _wrong_word(answer: DrawingGuessWord) -> DrawingGuessWord:
    same_category = [word for word in WORDS if word.category == answer.category and word.id != answer.id]
    pool = same_category or [word for word in WORDS if word.id != answer.id]
    return random.choice(pool)
