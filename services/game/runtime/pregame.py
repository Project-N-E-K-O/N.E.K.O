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

"""Pregame defaults, prompts, model selection and bounded retries."""

from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import quote

from config.prompts.prompts_badminton import (
    get_badminton_pregame_context_formatter_labels,
)
from config.prompts.prompts_minigame_common import PREGAME_CONTEXT_INPUT_WATERMARK
from config.prompts.prompts_soccer import (
    get_soccer_opening_line_max_chars,
    get_soccer_pregame_context_formatter_labels,
    get_soccer_pregame_context_prompt,
)
from utils.game_log import append_game_session_debug_log

from ..badminton_scores import _normalize_badminton_mode
from ..balance import _SOCCER_EMOTION_INERTIA
from ..common import (
    _is_repeated_neko_invite,
    _normalize_short_text,
    _strip_json_fence,
)
from ..context import _normalize_text_items

_SOCCER_MOODS = {"calm", "happy", "angry", "relaxed", "sad", "surprised"}


_SOCCER_DIFFICULTIES = {"max", "lv2", "lv3", "lv4"}


_SOCCER_DEFAULT_DIFFICULTIES = ("lv2", "lv3")


_SOCCER_GAME_STANCES = {
    "neutral_play",
    "teaching",
    "soft_teasing",
    "competitive",
    "punishing",
    "withdrawn",
}


def _soccer_random_default_difficulty() -> str:
    # Default lv2 matches frontend DEFAULT_DIFFICULTY_INDEX / prompts_soccer initialDifficulty;
    # lv3 remains valid in _SOCCER_DEFAULT_DIFFICULTIES, allowing upstream to explicitly soften one tier.
    return "lv2"


def _default_soccer_pregame_context(*, initial_difficulty: str | None = None) -> dict:
    difficulty = (
        initial_difficulty
        if initial_difficulty in _SOCCER_DEFAULT_DIFFICULTIES
        else _soccer_random_default_difficulty()
    )
    return {
        "launchIntent": "unknown",
        "confidence": 0.0,
        "evidence": [],
        "nekoEmotion": "calm",
        "emotionIntensity": 0.0,
        "emotionInertia": "low",
        "gameStance": "neutral_play",
        "stanceNote": "证据不足，按普通陪玩开局。",
        "initialMood": "calm",
        "initialDifficulty": difficulty,
        "openingLine": "",
        "tonePolicy": "普通陪玩，轻松自然，不强行解释成哄开心或关系修复。",
        "difficultyPolicy": "普通陪玩默认中等难度；后续由局内互动和游戏 AI 自然调整。",
        "moodPolicy": "沿用普通陪玩表现；不引入强情绪惯性。",
        "softeningSignals": [],
        "hardeningSignals": [],
        "neutralEventPolicy": "普通比赛事件只产生即时反应，不强行改变关系状态。",
        "specialPolicies": [],
        "postgameCarryback": "赛后只按真实比赛过程和互动自然归档。",
    }


def _normalize_soccer_pregame_context(
    value: Any,
    *,
    neko_invite_text: str = "",
    prompt_locale: str | None = None,
    validation_issues: list[dict[str, Any]] | None = None,
) -> tuple[dict, bool]:
    """Normalize model output. Returns (context, had_invalid_fields)."""
    base = _default_soccer_pregame_context()
    issues = validation_issues if validation_issues is not None else []

    def mark_invalid(field: str, reason: str, **details: Any) -> None:
        issue = {"field": field, "reason": reason}
        issue.update(details)
        issues.append(issue)

    if not isinstance(value, dict):
        mark_invalid("$", "expected_object", actual_type=type(value).__name__)
        return base, True

    context = dict(base)

    string_fields = (
        "launchIntent",
        "nekoEmotion",
        "stanceNote",
        "tonePolicy",
        "difficultyPolicy",
        "moodPolicy",
        "neutralEventPolicy",
        "postgameCarryback",
    )
    for field in string_fields:
        if field in value:
            text = _normalize_short_text(value.get(field), max_chars=220)
            if text:
                context[field] = text
            elif value.get(field) not in (None, ""):
                mark_invalid(field, "invalid_text", actual_type=type(value.get(field)).__name__)

    if "confidence" in value:
        try:
            confidence = float(value.get("confidence"))
            if 0.0 <= confidence <= 1.0:
                context["confidence"] = confidence
            else:
                mark_invalid("confidence", "out_of_range", minimum=0.0, maximum=1.0)
        except (TypeError, ValueError):
            mark_invalid("confidence", "not_number", actual_type=type(value.get("confidence")).__name__)

    if "emotionIntensity" in value:
        try:
            intensity = float(value.get("emotionIntensity"))
            if 0.0 <= intensity <= 1.0:
                context["emotionIntensity"] = intensity
            else:
                mark_invalid("emotionIntensity", "out_of_range", minimum=0.0, maximum=1.0)
        except (TypeError, ValueError):
            mark_invalid(
                "emotionIntensity",
                "not_number",
                actual_type=type(value.get("emotionIntensity")).__name__,
            )

    if "emotionInertia" in value:
        inertia = str(value.get("emotionInertia") or "").strip()
        if inertia in _SOCCER_EMOTION_INERTIA:
            context["emotionInertia"] = inertia
        else:
            mark_invalid("emotionInertia", "unsupported_value")

    if "gameStance" in value:
        stance = str(value.get("gameStance") or "").strip()
        if stance in _SOCCER_GAME_STANCES:
            context["gameStance"] = stance
        else:
            mark_invalid("gameStance", "unsupported_value")

    if "initialMood" in value:
        mood = str(value.get("initialMood") or "").strip()
        if mood in _SOCCER_MOODS:
            context["initialMood"] = mood
        else:
            mark_invalid("initialMood", "unsupported_value")

    if "initialDifficulty" in value:
        difficulty = str(value.get("initialDifficulty") or "").strip()
        if difficulty in _SOCCER_DIFFICULTIES:
            context["initialDifficulty"] = difficulty
        else:
            mark_invalid("initialDifficulty", "unsupported_value")

    if "openingLine" in value:
        opening_line = _normalize_short_text(value.get("openingLine"), max_chars=0)
        max_chars = get_soccer_opening_line_max_chars(opening_line, locale=prompt_locale)
        if len(opening_line) > max_chars:
            mark_invalid("openingLine", "too_long", actual_length=len(opening_line), maximum=max_chars)
            opening_line = ""
        if opening_line and _is_repeated_neko_invite(opening_line, neko_invite_text):
            opening_line = ""
        context["openingLine"] = opening_line

    for field in ("evidence", "softeningSignals", "hardeningSignals", "specialPolicies"):
        if field in value:
            items = _normalize_text_items(value.get(field), max_items=5, max_chars=100)
            if items or value.get(field) in (None, "", []):
                context[field] = items
            else:
                mark_invalid(field, "invalid_list", actual_type=type(value.get(field)).__name__)

    # Ordinary play and fallback starts must never default to max.
    if context["gameStance"] == "neutral_play":
        if context["initialDifficulty"] not in _SOCCER_DEFAULT_DIFFICULTIES:
            mark_invalid("initialDifficulty", "not_allowed_for_neutral_play")
        context["initialDifficulty"] = _soccer_random_default_difficulty()
        if not context.get("difficultyPolicy"):
            context["difficultyPolicy"] = base["difficultyPolicy"]

    return context, bool(issues)


def _format_soccer_pregame_context_for_prompt(pre_game_context: Any, language: str | None = None) -> str:
    if not isinstance(pre_game_context, dict):
        return ""
    compact = json.dumps(pre_game_context, ensure_ascii=False, separators=(",", ":"))
    labels = get_soccer_pregame_context_formatter_labels(language)
    return f"{labels['header']}\n{compact}\n{labels['usage']}\n"


_BADMINTON_EXPRESSIONS = {"cheer", "shock", "hype", "anticipate", "bored", "tease"}


_BADMINTON_INTENSITIES = {"low", "medium", "high"}


def _default_badminton_pregame_context(
    *, initial_difficulty: str | None = None, mode: str = "spectator"
) -> dict:
    normalized_mode = _normalize_badminton_mode(mode)
    difficulty = initial_difficulty if initial_difficulty in _SOCCER_DIFFICULTIES else "lv2"
    mode_label = {
        "spectator": "自由练习",
        "duel": "羽毛球对拉",
    }.get(normalized_mode, "羽毛球挑战")
    return {
        "launchIntent": "unknown",
        "confidence": 0.0,
        "evidence": [],
        "nekoEmotion": "calm",
        "emotionIntensity": 0.0,
        "emotionInertia": "low",
        "gameStance": "neutral_play",
        "stanceNote": f"证据不足，按普通{mode_label}陪玩开局。",
        "initialMood": "calm",
        "initialExpression": "anticipate",
        "initialIntensity": "low",
        "initialDifficulty": difficulty,
        "openingLine": "",
        "tonePolicy": "普通陪玩，轻松自然，不强行解释成哄开心或关系修复。",
        "difficultyPolicy": "duel 默认 lv2；spectator 忽略初始 difficulty，由局内事件自然调整。",
        "moodPolicy": "沿用普通羽毛球陪玩表现；不引入强情绪惯性。",
        "expressionPolicy": "默认期待/轻吐槽；根据成功、失误、连中和对拉比分自然变化。",
        "softeningSignals": [],
        "hardeningSignals": [],
        "specialPolicies": [],
        "postgameCarryback": "赛后只按真实羽毛球过程和互动自然归档。",
    }


def _normalize_badminton_pregame_context(
    value: Any,
    *,
    neko_invite_text: str = "",
    mode: str = "spectator",
) -> tuple[dict, bool]:
    """Normalize badminton pregame model output. Returns (context, had_invalid_fields)."""
    base = _default_badminton_pregame_context(mode=mode)
    if not isinstance(value, dict):
        return base, True

    context = dict(base)
    invalid = False

    string_fields = (
        "launchIntent",
        "nekoEmotion",
        "stanceNote",
        "tonePolicy",
        "difficultyPolicy",
        "moodPolicy",
        "expressionPolicy",
        "postgameCarryback",
    )
    for field in string_fields:
        if field in value:
            text = _normalize_short_text(value.get(field), max_chars=220)
            if text:
                context[field] = text
            elif value.get(field) not in (None, ""):
                invalid = True

    if "confidence" in value:
        try:
            confidence = float(value.get("confidence"))
            if 0.0 <= confidence <= 1.0:
                context["confidence"] = confidence
            else:
                invalid = True
        except (TypeError, ValueError):
            invalid = True

    if "emotionIntensity" in value:
        try:
            intensity = float(value.get("emotionIntensity"))
            if 0.0 <= intensity <= 1.0:
                context["emotionIntensity"] = intensity
            else:
                invalid = True
        except (TypeError, ValueError):
            invalid = True

    if "emotionInertia" in value:
        inertia = str(value.get("emotionInertia") or "").strip()
        if inertia in _SOCCER_EMOTION_INERTIA:
            context["emotionInertia"] = inertia
        else:
            invalid = True

    if "gameStance" in value:
        stance = str(value.get("gameStance") or "").strip()
        if stance in _SOCCER_GAME_STANCES:
            context["gameStance"] = stance
        else:
            invalid = True

    if "initialMood" in value:
        mood = str(value.get("initialMood") or "").strip()
        if mood in _SOCCER_MOODS:
            context["initialMood"] = mood
        else:
            invalid = True

    if "initialExpression" in value:
        expression = str(value.get("initialExpression") or "").strip()
        if expression in _BADMINTON_EXPRESSIONS:
            context["initialExpression"] = expression
        else:
            invalid = True

    if "initialIntensity" in value:
        intensity = str(value.get("initialIntensity") or "").strip()
        if intensity in _BADMINTON_INTENSITIES:
            context["initialIntensity"] = intensity
        else:
            invalid = True

    if "initialDifficulty" in value:
        difficulty = str(value.get("initialDifficulty") or "").strip()
        if difficulty in _SOCCER_DIFFICULTIES:
            context["initialDifficulty"] = difficulty
        else:
            invalid = True

    if "openingLine" in value:
        opening_line = _normalize_short_text(value.get("openingLine"), max_chars=0)
        if len(opening_line) > 15:
            opening_line = ""
            invalid = True
        if opening_line and _is_repeated_neko_invite(opening_line, neko_invite_text):
            opening_line = ""
        context["openingLine"] = opening_line

    for field in ("evidence", "softeningSignals", "hardeningSignals", "specialPolicies"):
        if field in value:
            items = _normalize_text_items(value.get(field), max_items=5, max_chars=100)
            if items or value.get(field) in (None, "", []):
                context[field] = items
            else:
                invalid = True

    if context["gameStance"] == "neutral_play":
        if context["initialDifficulty"] not in _SOCCER_DEFAULT_DIFFICULTIES:
            invalid = True
        context["initialDifficulty"] = "lv2"
        if context["initialMood"] == "angry":
            context["initialMood"] = "calm"
            invalid = True
        if context["initialIntensity"] == "high":
            context["initialIntensity"] = "low"
            invalid = True

    return context, invalid


def _format_badminton_pregame_context_for_prompt(
    pre_game_context: Any,
    language: str | None = None,
    *,
    mode: str = "spectator",
) -> str:
    if not isinstance(pre_game_context, dict):
        return ""
    compact = json.dumps(pre_game_context, ensure_ascii=False, separators=(",", ":"))
    labels = get_badminton_pregame_context_formatter_labels(language)
    mode_label = {
        "spectator": "羽毛球自由练习",
        "duel": "羽毛球对拉",
    }.get(_normalize_badminton_mode(mode), "羽毛球挑战")
    return f"{labels['header']}\nmode={mode_label}\n{compact}\n{labels['usage']}\n"


async def _fetch_recent_history_for_pregame(
    character_name: str, *, language: str | None = None, log: logging.Logger
) -> tuple[str, str]:
    try:
        from config import MEMORY_SERVER_PORT
        from utils.internal_http_client import get_internal_http_client

        client = get_internal_http_client()
        response = await client.get(
            f"http://127.0.0.1:{MEMORY_SERVER_PORT}/get_recent_history/{quote(str(character_name or ''), safe='')}",
            params={"language": language} if language else None,
            timeout=5.0,
        )
        if not response.is_success:
            return "", "recent_history_failed"
        return str(response.text or ""), ""
    except Exception as exc:
        log.warning("🎮 开局近期记录读取失败，使用空历史: lanlan=%s err=%s", character_name, type(exc).__name__)
        return "", "recent_history_failed"


async def _run_pregame_context_ai(
    *,
    character_name: str,
    master_name: str,
    character_prompt: str,
    recent_history: str,
    neko_initiated: bool,
    neko_invite_text: str,
    prompt_template: str,
    extra_payload: dict | None = None,
    log: logging.Logger,
    character_info_fn: Callable[[str], dict],
    content_error: type[ValueError],
) -> dict:
    char_info = character_info_fn(character_name)
    user_payload = {
        "lanlanName": character_name,
        "masterName": master_name,
        "recentHistory": recent_history or "开始聊天前，没有历史记录。",
        "nekoInitiated": bool(neko_initiated),
        "nekoInviteText": neko_invite_text,
        "characterPromptExcerpt": str(character_prompt or "")[:1200],
    }
    if isinstance(extra_payload, dict):
        user_payload.update(extra_payload)

    try:
        from utils.file_utils import robust_json_loads
        from utils.llm_client import HumanMessage, SystemMessage, create_chat_llm_async
        from utils.token_tracker import set_call_type

        set_call_type("game_pregame_context")
        llm = await create_chat_llm_async(
            char_info["model"],
            char_info["base_url"],
            char_info["api_key"],
            provider_type=char_info.get("provider_type"),
            api_protocol=char_info.get("api_protocol"),
            max_completion_tokens=900,
            timeout=20,
        )
        async with llm:
            result = await llm.ainvoke(
                [  # noqa: LLM_INPUT_BUDGET  # game-session-scoped input (snapshot / history / archive / config), bounded by a single finite game; not external free-text. Deeper per-field truncation tracked as a game-domain follow-up.
                    SystemMessage(content=prompt_template),
                    HumanMessage(
                        content=f"{json.dumps(user_payload, ensure_ascii=False)}\n{PREGAME_CONTEXT_INPUT_WATERMARK}"
                    ),
                ]
            )
    except Exception as exc:
        log.warning("🎮 开局上下文分析失败: lanlan=%s err=%s", character_name, type(exc).__name__)
        raise

    raw = _strip_json_fence(str(result.content or ""))
    try:
        parsed = robust_json_loads(raw)
    except Exception as exc:
        raise content_error("invalid_json") from exc
    if not isinstance(parsed, dict):
        raise content_error("json_not_object")
    return parsed


async def _run_soccer_pregame_context_ai(
    *,
    character_name: str,
    master_name: str,
    character_prompt: str,
    recent_history: str,
    neko_initiated: bool,
    neko_invite_text: str,
    prompt_locale: str | None = None,
    structured_output_attempt: int = 1,
    structured_output_isolation_id: str = "",
    character_info_fn: Callable[[str], dict],
    pregame_context_fn: Callable[..., Awaitable[dict]],
) -> dict:
    char_info = character_info_fn(character_name)
    return await pregame_context_fn(
        character_name=character_name,
        master_name=master_name,
        character_prompt=character_prompt,
        recent_history=recent_history,
        neko_initiated=neko_initiated,
        neko_invite_text=neko_invite_text,
        prompt_template=get_soccer_pregame_context_prompt(
            # The fallback also needs a full locale: this path runs only when prompt_locale is empty, and a short code collapses traditional Chinese to zh
            # (issue #2500 step 2). Match the two `or user_language_full` expressions below.
            prompt_locale or char_info.get("user_language_full") or char_info.get("user_language")
        ),
        extra_payload={
            "gameType": "soccer",
            # This per-attempt nonce keeps provider/proxy response caches from
            # treating the retry as the same request.  It carries no previous
            # output or conversation state.
            "structuredOutputAttempt": structured_output_attempt,
            "structuredOutputIsolationId": structured_output_isolation_id,
        },
    )


def _record_soccer_pregame_retry_failures(
    *,
    game_type: str,
    session_id: str,
    character_name: str,
    failures: Any,
    recovered: bool,
) -> None:
    for failure in tuple(failures or ())[:2]:
        attempt = int(getattr(failure, "attempt", 0) or 0)
        will_retry = attempt == 1
        issues = [
            {
                "field": str(issue.get("field") or ""),
                "reason": str(issue.get("reason") or "invalid"),
                **{key: value for key, value in issue.items() if key not in {"field", "reason"}},
            }
            for issue in tuple(getattr(failure, "issues", ()) or ())[:32]
            if isinstance(issue, dict)
        ]
        append_game_session_debug_log(
            game_type,
            session_id,
            character_name=character_name,
            level="warning",
            category="pregame",
            event="structured_output_retry" if will_retry else "structured_output_retry_exhausted",
            source="sdk_backend",
            message=(
                "小游戏结构化 LLM 输出不合规，使用独立通道重试"
                if will_retry
                else "小游戏结构化 LLM 输出独立通道重试后仍不合规"
            ),
            details={
                "attempt": attempt,
                "kind": str(getattr(failure, "kind", "") or ""),
                "reason": str(getattr(failure, "reason", "") or ""),
                "issues": issues,
                "recovered": bool(recovered),
                "will_retry": will_retry,
            },
            sensitive_possible=False,
        )


async def _build_soccer_pregame_context(
    *,
    game_type: str,
    session_id: str,
    character_name: str,
    neko_initiated: bool,
    neko_invite_text: str,
    prompt_locale: str | None = None,
    log: logging.Logger,
    character_info_fn: Callable[[str], dict],
    debug_material_fn: Callable[..., None],
    recent_history_fn: Callable[..., Awaitable[tuple[str, str]]],
    soccer_context_fn: Callable[..., Awaitable[dict]],
    attempts_exhausted: type[ValueError],
    run_structured_fn: Callable[..., Awaitable[Any]],
) -> tuple[dict, str, str]:
    char_info = character_info_fn(character_name)
    effective_prompt_locale = (
        prompt_locale or char_info.get("user_language_full") or char_info.get("user_language")
    )
    recent_history, history_error = await recent_history_fn(
        character_name,
        language=effective_prompt_locale,
    )
    debug_material_fn(
        "pregame_recent_history",
        recent_history or "开始聊天前，没有历史记录。",
        game_type=game_type,
        session_id=session_id,
        character_name=character_name,
        source="memory_server_recent_history" if not history_error else "fallback_empty_history",
    )

    async def attempt_factory(attempt: int, isolation_id: str) -> dict:
        return await soccer_context_fn(
            character_name=character_name,
            master_name=str(char_info.get("master_name") or "玩家"),
            character_prompt=str(char_info.get("character_prompt") or ""),
            recent_history=recent_history,
            neko_initiated=neko_initiated,
            neko_invite_text=neko_invite_text,
            prompt_locale=effective_prompt_locale,
            structured_output_attempt=attempt,
            structured_output_isolation_id=isolation_id,
        )

    def validator(raw_context: Any) -> tuple[dict, list[dict[str, Any]]]:
        validation_issues: list[dict[str, Any]] = []
        context, _ = _normalize_soccer_pregame_context(
            raw_context,
            neko_invite_text=neko_invite_text,
            prompt_locale=effective_prompt_locale,
            validation_issues=validation_issues,
        )
        return context, validation_issues

    try:
        structured_result = await run_structured_fn(
            attempt_factory,
            validator,
            content_retries=1,
        )
    except attempts_exhausted as exc:
        _record_soccer_pregame_retry_failures(
            game_type=game_type,
            session_id=session_id,
            character_name=character_name,
            failures=exc.failures,
            recovered=False,
        )
        log.warning(
            "🎮 开局上下文 JSON 非法，独立通道重试仍失败，使用普通陪玩兜底: lanlan=%s err=%s",
            character_name,
            type(exc).__name__,
        )
        context = _default_soccer_pregame_context()
        return context, "fallback", "invalid_json"
    except Exception:
        context = _default_soccer_pregame_context()
        return context, "fallback", "ai_failed"

    _record_soccer_pregame_retry_failures(
        game_type=game_type,
        session_id=session_id,
        character_name=character_name,
        failures=structured_result.failures,
        recovered=structured_result.recovered,
    )
    context = structured_result.value
    invalid_fields = not structured_result.valid
    source = "ai"
    error = "invalid_fields" if invalid_fields else history_error
    debug_material_fn(
        "pregame_context",
        {
            "source": source,
            "error": error,
            "attempts": structured_result.attempts,
            "recovered": structured_result.recovered,
            "invalidFields": list(structured_result.issues),
            "context": context,
        },
        game_type=game_type,
        session_id=session_id,
        character_name=character_name,
        source="game_pregame_context",
    )
    return context, source, error


async def _build_badminton_pregame_context(
    *,
    game_type: str,
    session_id: str,
    character_name: str,
    neko_initiated: bool,
    neko_invite_text: str,
    mode: str = "spectator",
    prompt_locale: str | None = None,
    log: logging.Logger,
    character_info_fn: Callable[[str], dict],
    debug_material_fn: Callable[..., None],
    recent_history_fn: Callable[..., Awaitable[tuple[str, str]]],
    pregame_context_fn: Callable[..., Awaitable[dict]],
    badminton_prompt_fn: Callable[[str | None], str],
) -> tuple[dict, str, str]:
    normalized_mode = _normalize_badminton_mode(mode)
    char_info = character_info_fn(character_name)
    effective_prompt_locale = (
        prompt_locale or char_info.get("user_language_full") or char_info.get("user_language")
    )
    recent_history, history_error = await recent_history_fn(
        character_name,
        language=effective_prompt_locale,
    )
    debug_material_fn(
        "pregame_recent_history",
        recent_history or "开始聊天前，没有历史记录。",
        game_type=game_type,
        session_id=session_id,
        character_name=character_name,
        source="memory_server_recent_history" if not history_error else "fallback_empty_history",
    )

    try:
        raw_context = await pregame_context_fn(
            character_name=character_name,
            master_name=str(char_info.get("master_name") or "玩家"),
            character_prompt=str(char_info.get("character_prompt") or ""),
            recent_history=recent_history,
            neko_initiated=neko_initiated,
            neko_invite_text=neko_invite_text,
            prompt_template=badminton_prompt_fn(effective_prompt_locale),
            extra_payload={"gameType": game_type, "mode": normalized_mode},
        )
    except ValueError as exc:
        log.warning(
            "🎮 羽毛球开局上下文 JSON 非法，使用普通陪玩兜底: lanlan=%s err=%s",
            character_name,
            type(exc).__name__,
        )
        context = _default_badminton_pregame_context(mode=normalized_mode)
        return context, "fallback", "invalid_json"
    except Exception:
        context = _default_badminton_pregame_context(mode=normalized_mode)
        return context, "fallback", "ai_failed"

    context, invalid_fields = _normalize_badminton_pregame_context(
        raw_context,
        neko_invite_text=neko_invite_text,
        mode=normalized_mode,
    )
    source = "ai"
    error = "invalid_fields" if invalid_fields else history_error
    debug_material_fn(
        "pregame_context",
        {
            "source": source,
            "error": error,
            "mode": normalized_mode,
            "context": context,
        },
        game_type=game_type,
        session_id=session_id,
        character_name=character_name,
        source="game_pregame_context",
    )
    return context, source, error
