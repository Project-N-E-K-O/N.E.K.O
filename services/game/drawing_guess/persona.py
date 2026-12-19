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

"""In-character replies, spoiler guards, audience facts and round evaluations."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Awaitable, Callable
from typing import Any

from config.prompts.prompts_drawing_guess import (
    DRAWING_GUESS_CHAT_EXTRA_RULES,
    DRAWING_GUESS_CONTEXT_BEGIN,
    DRAWING_GUESS_CONTEXT_END,
    DRAWING_GUESS_GAME_LINE_EXTRA_RULES,
    build_drawing_guess_character_profile_section,
    build_drawing_guess_character_system_prompt,
    get_drawing_guess_summary_evaluation,
)

from ..drawing_guess_svg import (
    GAME_CHAT_MAX_HISTORY_ITEMS,
    GAME_CHAT_MAX_TEXT_CHARS,
    _drawing_guess_chat_public_details,
    _parse_json_object_payload,
    _recent_game_chat_payload,
    _strip_json_fence,
    _truncate_text,
)
from ..drawing_guess_words import (
    MAX_AI_GUESS_ATTEMPTS,
    DrawingGuessWord,
    _has_unscored_user_guess_success,
    _normalize_locale,
    _score_payload,
    _word_public,
)


def _sanitize_persona_line(value: Any, *, max_chars: int = 220) -> str:
    text = _strip_json_fence(str(value or "")).strip()
    parsed = _parse_json_object_payload(text)
    if parsed:
        text = str(parsed.get("line") or parsed.get("message") or "").strip()
    lines = [
        line.strip().strip("\"'")
        for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        if line.strip()
    ]
    if not lines:
        return ""
    line = lines[0]
    line = re.sub(r"^\s*(?:assistant|ai|character|neko)\s*[:：]\s*", "", line, flags=re.I).strip()
    return _truncate_text(line, max_chars)


def _drawing_guess_character_profile_section(character_profile_prompt: str) -> str:
    profile = _truncate_text(character_profile_prompt, 3600).strip()
    return build_drawing_guess_character_profile_section(profile)


# Escape raw separators before passing user text through the prompt fence.
_JSON_RAW_LINE_BREAK_ESCAPES = {0x85: "\\u0085", 0x2028: "\\u2028", 0x2029: "\\u2029"}


def _drawing_guess_context_payload(payload: dict[str, Any]) -> str:
    from utils.prompt_fence import fence_safe

    # The payload carries the player's and live audience's words. Raw line
    # separators are written as escapes first: the escaper would otherwise
    # turn them into line breaks inside a JSON string.
    serialized = json.dumps(payload, ensure_ascii=False).translate(_JSON_RAW_LINE_BREAK_ESCAPES)
    return f"{DRAWING_GUESS_CONTEXT_BEGIN}\n{fence_safe(serialized)}\n{DRAWING_GUESS_CONTEXT_END}"


def _drawing_guess_character_system_prompt(
    *,
    lanlan_name: str,
    master_name: str,
    lanlan_prompt: str,
    locale: str,
    character_profile_prompt: str = "",
    extra_rules: str = "",
    timed_help: bool = False,
) -> str:
    character_setting = _truncate_text(lanlan_prompt, 3600).strip()
    profile_section = _drawing_guess_character_profile_section(character_profile_prompt)
    return build_drawing_guess_character_system_prompt(
        character_setting=character_setting,
        lanlan_name=lanlan_name,
        master_name=master_name,
        locale=locale,
        profile_section=profile_section,
        extra_rules=extra_rules,
        timed_help=timed_help,
    )


def _build_drawing_guess_chat_prompts(
    *,
    session: dict[str, Any],
    locale: str,
    lanlan_name: str,
    master_name: str,
    lanlan_prompt: str,
    user_text: str,
    event: str,
    character_profile_prompt: str = "",
    event_roles_fn: Callable[[str], dict],
    scene_premise_fn: Callable[[str], str],
) -> tuple[str, str]:
    system_prompt = _drawing_guess_character_system_prompt(
        lanlan_name=lanlan_name,
        master_name=master_name,
        lanlan_prompt=lanlan_prompt,
        character_profile_prompt=character_profile_prompt,
        locale=locale,
        extra_rules=DRAWING_GUESS_CHAT_EXTRA_RULES,
    )
    public_details = _drawing_guess_chat_public_details(session, locale, event)
    user_payload = {
        "task": "free_in_character_reply",
        "event": event,
        "premise": scene_premise_fn(event),
        "event_roles": event_roles_fn(event),
        "locale": locale,
        "phase": str(session.get("phase") or ""),
        "scores": _score_payload(session),
        "ai_guess_attempts": int(session.get("ai_guess_attempts") or 0),
        "max_ai_guess_attempts": MAX_AI_GUESS_ATTEMPTS,
        "recent_game_chat": _recent_game_chat_payload(session),
        "public_details": public_details,
        "user_text": _truncate_text(user_text, GAME_CHAT_MAX_TEXT_CHARS),
        "safety": {
            "do_not_reveal_hidden_answers": not bool(
                public_details.get("allow_character_drawing_answer_reveal")
            ),
            "do_not_mention_candidate_lists": True,
            "do_not_reveal_or_infer_user_card_options": True,
            "one_line_only": True,
        },
    }
    return system_prompt, _drawing_guess_context_payload(user_payload)


async def _generate_persona_chat_line(
    *,
    session: dict[str, Any],
    locale: str,
    lanlan_name: str,
    user_text: str,
    event: str,
    timeout_seconds: float,
    build_prompts_fn: Callable[..., tuple[str, str]],
    get_character_info_fn: Callable[[str], dict],
    guard_hidden_answer_fn: Callable[..., tuple[str, bool]],
    invoke_persona_line_fn: Callable[..., Awaitable[Any]],
    persona_scope_fn: Callable[[str], tuple[str | None, Callable[[], bool]]],
    log: logging.Logger,
) -> str | None:
    try:
        from utils.llm_client import HumanMessage, SystemMessage, create_chat_llm_async
        from utils.token_tracker import set_call_type

        char_info = get_character_info_fn(lanlan_name)
        model = str(char_info.get("model") or "")
        if not model.strip():
            return None
        system_prompt, user_prompt = build_prompts_fn(
            session=session,
            locale=locale,
            lanlan_name=str(char_info.get("lanlan_name") or lanlan_name or ""),
            master_name=str(char_info.get("master_name") or "player"),
            lanlan_prompt=str(char_info.get("lanlan_prompt") or ""),
            user_text=user_text,
            event=event,
            character_profile_prompt=str(char_info.get("character_profile_prompt") or ""),
        )
        set_call_type("drawing_guess_chat")
        scope = persona_scope_fn(lanlan_name)
        llm = await create_chat_llm_async(
            model,
            str(char_info.get("base_url") or "") or None,
            str(char_info.get("api_key") or "") or None,
            provider_type=str(char_info.get("provider_type") or "") or None,
            api_protocol=str(char_info.get("api_protocol") or "") or None,
            # Room for models that always think (the cap covers reasoning + answer);
            # the line's length is bounded by _sanitize_persona_line.
            max_completion_tokens=400,
            timeout=timeout_seconds,
        )
        result = await invoke_persona_line_fn(
            scope,
            llm,
            [SystemMessage(content=system_prompt), HumanMessage(content=user_prompt)],
            timeout=timeout_seconds + 2.0,
        )
        line = _sanitize_persona_line(getattr(result, "content", ""))
        if _has_unscored_user_guess_success(line, session):
            return None
        line, answer_blocked = guard_hidden_answer_fn(
            line,
            session=session,
        )
        if answer_blocked:
            log.info(
                "drawing_guess persona chat rejected: lanlan=%s session=%s event=%s reason=hidden_answer_alias",
                lanlan_name,
                session.get("session_id") or "",
                event,
            )
            return None
        if line:
            log.info(
                "drawing_guess persona chat ready: lanlan=%s session=%s event=%s source=model",
                lanlan_name,
                session.get("session_id") or "",
                event,
            )
            return line
    except asyncio.TimeoutError:
        log.info("drawing_guess persona chat timed out: lanlan=%s event=%s", lanlan_name, event)
    except Exception as exc:
        log.info(
            "drawing_guess persona chat unavailable: lanlan=%s event=%s err=%s",
            lanlan_name,
            event,
            type(exc).__name__,
        )
    return None


def _build_drawing_guess_game_line_prompts(
    *,
    session: dict[str, Any],
    locale: str,
    lanlan_name: str,
    master_name: str,
    lanlan_prompt: str,
    event: str,
    details: dict[str, Any] | None,
    character_profile_prompt: str = "",
    event_roles_fn: Callable[[str], dict],
    scene_premise_fn: Callable[[str], str],
) -> tuple[str, str]:
    system_prompt = _drawing_guess_character_system_prompt(
        lanlan_name=lanlan_name,
        master_name=master_name,
        lanlan_prompt=lanlan_prompt,
        character_profile_prompt=character_profile_prompt,
        locale=locale,
        extra_rules=DRAWING_GUESS_GAME_LINE_EXTRA_RULES,
        timed_help=event == "user_guess_question",
    )
    user_payload = {
        "task": "free_in_character_game_reply",
        "event": event,
        "premise": scene_premise_fn(event),
        "event_roles": event_roles_fn(event),
        "locale": locale,
        "phase": str(session.get("phase") or ""),
        "scores": _score_payload(session),
        "ai_guess_attempts": int(session.get("ai_guess_attempts") or 0),
        "max_ai_guess_attempts": MAX_AI_GUESS_ATTEMPTS,
        "recent_game_chat": _recent_game_chat_payload(session),
        "public_details": details or {},
        "output": {
            "json_line_only": True,
            "chat_bubble_length": True,
            "backend_judgement_is_authoritative": event in {"user_guess_correct", "user_guess_wrong"},
            "settlement_evaluation": event == "summary_evaluation",
            "do_not_copy_recent_game_chat": event == "summary_evaluation",
        },
    }
    public_details = dict(details or {})
    if event == "user_guess_question":
        user_payload["output"] = {"chat_bubble_length": True}
        # The current input occupies the same one slot as an ordinary clue.
        user_payload["recent_game_chat"] = user_payload["recent_game_chat"][1 - GAME_CHAT_MAX_HISTORY_ITEMS:]
        user_payload["user_text"] = _truncate_text(public_details.pop("user_text"), GAME_CHAT_MAX_TEXT_CHARS)
        user_payload["public_details"] = public_details
    if event == "live_interject":
        live_audience_messages = str(public_details.pop("live_audience_messages", "") or "")
        user_payload["public_details"] = public_details
        user_payload["live_audience_messages"] = live_audience_messages
        user_payload["output"]["reply_to_live_audience_only"] = True
        user_payload["output"]["do_not_score_player_turn"] = True
    return system_prompt, _drawing_guess_context_payload(user_payload)


def _empty_live_lines(*, busy: bool = False) -> dict[str, Any]:
    result: dict[str, Any] = {"ok": True, "lines": []}
    if busy:
        result["busy"] = True
    return result


def _live_prompt_snapshot(session: dict[str, Any]) -> tuple[str, str, list[dict[str, str]]]:
    return (
        str(session.get("phase") or ""),
        str(session.get("round_id") or ""),
        _recent_game_chat_payload(session),
    )


def _return_live_callbacks(inbox, callbacks, live_lines) -> None:
    remaining: list[dict[str, Any]] = []
    for callback in callbacks:
        if inbox is None or not inbox.accept(callback):
            remaining.append(callback)
    if remaining:
        live_lines.settle(remaining, False)


async def _generate_persona_game_line(
    *,
    session: dict[str, Any],
    locale: str,
    lanlan_name: str,
    event: str,
    fallback: str,
    details: dict[str, Any] | None = None,
    timeout_seconds: float,
    build_prompts_fn: Callable[..., tuple[str, str]],
    get_character_info_fn: Callable[[str], dict],
    guard_hidden_answer_fn: Callable[..., tuple[str, bool]],
    hidden_answer_fn: Callable[[dict], DrawingGuessWord | None],
    invoke_persona_line_fn: Callable[..., Awaitable[Any]],
    matches_exact_fn: Callable[[Any, DrawingGuessWord], bool],
    persona_scope_fn: Callable[[str], tuple[str | None, Callable[[], bool]]],
    log: logging.Logger,
) -> tuple[str, str]:
    try:
        from utils.llm_client import HumanMessage, SystemMessage, create_chat_llm_async
        from utils.token_tracker import set_call_type

        char_info = get_character_info_fn(lanlan_name)
        model = str(char_info.get("model") or "")
        if not model.strip():
            return fallback, "fallback"
        system_prompt, user_prompt = build_prompts_fn(
            session=session,
            locale=locale,
            lanlan_name=str(char_info.get("lanlan_name") or lanlan_name or ""),
            master_name=str(char_info.get("master_name") or "player"),
            lanlan_prompt=str(char_info.get("lanlan_prompt") or ""),
            event=event,
            details=details,
            character_profile_prompt=str(char_info.get("character_profile_prompt") or ""),
        )
        set_call_type("drawing_guess_game_line")
        scope = persona_scope_fn(lanlan_name)
        llm = await create_chat_llm_async(
            model,
            str(char_info.get("base_url") or "") or None,
            str(char_info.get("api_key") or "") or None,
            provider_type=str(char_info.get("provider_type") or "") or None,
            api_protocol=str(char_info.get("api_protocol") or "") or None,
            # Room for models that always think (the cap covers reasoning + answer);
            # the line's length is bounded by _sanitize_persona_line.
            max_completion_tokens=400,
            timeout=timeout_seconds,
        )
        result = await invoke_persona_line_fn(
            scope,
            llm,
            [SystemMessage(content=system_prompt), HumanMessage(content=user_prompt)],
            timeout=timeout_seconds + 1.0,
        )
        raw = getattr(result, "content", "")
        source = "persona_model"
        if event == "user_guess_question":
            # The ordinary game reply can select an existing clock read. Never
            # pass its prose to a time receipt, or let it reveal an answer.
            choice = _parse_json_object_payload(raw) or {}
            intent, confidence = choice.get("intent"), choice.get("confidence")
            if type(confidence) not in (float, int) or not 0.45 <= confidence <= 1:
                return fallback, "fallback"
            if intent in ("game_time", "review_follow") and confidence >= 0.8:
                return "", intent
            if intent not in ("hint", "chat") or not isinstance(choice.get("line"), str):
                return fallback, "fallback"
            source = intent
        line = _sanitize_persona_line(raw)
        if _has_unscored_user_guess_success(line, session):
            return fallback, "fallback"
        public_details = details if isinstance(details, dict) else {}
        hidden_answer = hidden_answer_fn(session)
        allow_answer_reveal = bool(public_details.get("allow_answer_reveal"))
        # A successful visual guess is allowed to say the word it just
        # guessed.  This is not prior-answer disclosure: the backend derives
        # the permission only when the declared guess itself exactly matches
        # the hidden answer.
        if (
            not allow_answer_reveal
            and event == "ai_guess_attempt"
            and public_details.get("speak_as_visual_guess") is True
            and hidden_answer is not None
            and matches_exact_fn(public_details.get("guess_label"), hidden_answer)
        ):
            allow_answer_reveal = True
        line, answer_blocked = guard_hidden_answer_fn(
            line,
            session=session,
            allow_answer_reveal=allow_answer_reveal,
            answer=hidden_answer,
        )
        if answer_blocked:
            log.info(
                "drawing_guess persona game line rejected: lanlan=%s session=%s event=%s reason=hidden_answer_alias",
                lanlan_name,
                session.get("session_id") or "",
                event,
            )
            return fallback, "fallback"
        if line:
            log.info(
                "drawing_guess persona game line ready: lanlan=%s session=%s event=%s source=model",
                lanlan_name,
                session.get("session_id") or "",
                event,
            )
            return line, source
    except asyncio.TimeoutError:
        log.info("drawing_guess persona game line timed out: lanlan=%s event=%s", lanlan_name, event)
    except Exception as exc:
        log.info(
            "drawing_guess persona game line unavailable: lanlan=%s event=%s err=%s",
            lanlan_name,
            event,
            type(exc).__name__,
        )
    return fallback, "fallback"


def _summary_evaluation_fallback(locale: str, *, correct: bool) -> str:
    return get_drawing_guess_summary_evaluation(_normalize_locale(locale), correct=correct)


async def _generate_summary_evaluation(
    *,
    session: dict[str, Any],
    locale: str,
    lanlan_name: str,
    correct: bool,
    answer: DrawingGuessWord,
    guessed_word: DrawingGuessWord | None,
    attempts: int,
    game_line_fn: Callable[..., Awaitable[tuple[str, str]]],
) -> tuple[str, str]:
    details: dict[str, Any] = {
        "answer_label": _word_public(answer, locale)["label"],
        "allow_answer_reveal": True,
        "correct": bool(correct),
        "attempt": attempts,
        "max_attempts": MAX_AI_GUESS_ATTEMPTS,
        "evaluate_the_user_drawing_only": True,
        "do_not_copy_guess_line_or_chat": True,
    }
    if guessed_word is not None:
        details["guess_label"] = _word_public(guessed_word, locale)["label"]
    return await game_line_fn(
        session=session,
        locale=locale,
        lanlan_name=lanlan_name,
        event="summary_evaluation",
        fallback=_summary_evaluation_fallback(locale, correct=correct),
        details=details,
    )
