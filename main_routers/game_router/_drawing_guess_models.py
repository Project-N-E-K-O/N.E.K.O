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

"""Drawing Guess model adapters and late-bound compatibility exports.

The service modules own prompts and decisions. Role-runtime inference slots,
callback rendering and ownership checks must stay in the host. Callback
arguments are resolved from drawing_guess on each invocation.
"""

from __future__ import annotations

from typing import Any

from services.game.drawing_guess import persona as _persona
from services.game.drawing_guess import plans as _plans
from services.game.drawing_guess import review as _review
from services.game.drawing_guess import vision as _vision
from services.game.drawing_guess.persona import (  # noqa: F401
    _drawing_guess_character_profile_section,
    _drawing_guess_character_system_prompt,
    _drawing_guess_context_payload,
    _empty_live_lines,
    _live_prompt_snapshot,
    _return_live_callbacks,
    _sanitize_persona_line,
    _summary_evaluation_fallback,
)
from services.game.drawing_guess.plans import (  # noqa: F401
    _build_drawing_guess_plan_retry_prompt,
    _build_drawing_guess_plan_revision_retry_prompt,
    _build_drawing_guess_svg_retry_prompt,
    _fallback_svg,
)
from services.game.drawing_guess.review import (  # noqa: F401
    _adopt_pending_ai_drawing_review,
    _cache_ai_drawing_review_result,
    _drawing_with_review_pending,
)
from services.game.drawing_guess.vision import (  # noqa: F401
    _ai_drawing_review_candidates,
    _build_ai_drawing_review_messages,
    _build_game_input_intent_prompts,
    _build_text_context_guess_prompts,
    _build_vision_guess_messages,
    _build_vision_guess_prompt_parts,
    _parse_game_input_intent_payload,
    _recent_drawing_context_payload,
    _vision_guess_candidates,
    _wrong_word,
)
from services.game.drawing_guess_words import DrawingGuessWord


def _build_drawing_guess_plan_prompts(
    *,
    word: DrawingGuessWord,
    locale: str,
    character_name: str,
    master_name: str,
    character_prompt: str,
) -> tuple[str, str]:
    from . import drawing_guess as _dg

    return _plans._build_drawing_guess_plan_prompts(
        word=word,
        locale=locale,
        character_name=character_name,
        master_name=master_name,
        character_prompt=character_prompt,
        word_aliases_fn=_dg._word_aliases,
        system_prompt_fn=_dg.build_drawing_guess_plan_system_prompt,
    )


def _build_drawing_guess_plan_revision_prompts(
    *,
    word: DrawingGuessWord,
    locale: str,
    character_name: str,
    master_name: str,
    character_prompt: str,
    original_plan: dict[str, Any],
    review: dict[str, Any],
) -> tuple[str, str]:
    from . import drawing_guess as _dg

    return _plans._build_drawing_guess_plan_revision_prompts(
        word=word,
        locale=locale,
        character_name=character_name,
        master_name=master_name,
        character_prompt=character_prompt,
        original_plan=original_plan,
        review=review,
        word_aliases_fn=_dg._word_aliases,
        system_prompt_fn=_dg.build_drawing_guess_plan_system_prompt,
    )


def _build_drawing_guess_svg_prompts(
    *,
    word: DrawingGuessWord,
    locale: str,
    character_name: str,
    master_name: str,
    character_prompt: str,
) -> tuple[str, str]:
    from . import drawing_guess as _dg

    return _plans._build_drawing_guess_svg_prompts(
        word=word,
        locale=locale,
        character_name=character_name,
        master_name=master_name,
        character_prompt=character_prompt,
        word_aliases_fn=_dg._word_aliases,
        system_prompt_fn=_dg.build_drawing_guess_svg_system_prompt,
    )


async def _call_drawing_guess_plan_model(
    *,
    model: str,
    base_url: str,
    api_key: str,
    system_prompt: str,
    user_prompt: str,
    provider_type: str | None = None,
    api_protocol: str | None = None,
    call_type: str = "drawing_guess_drawing_plan",
) -> str | None:
    from . import drawing_guess as _dg

    return await _plans._call_drawing_guess_plan_model(
        model=model,
        base_url=base_url,
        api_key=api_key,
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        provider_type=provider_type,
        api_protocol=api_protocol,
        call_type=call_type,
        timeout_seconds=_dg.DRAWING_PLAN_MODEL_TIMEOUT_SECONDS,
    )


def _validate_model_drawing_output(
    raw: str | None,
    *,
    word: DrawingGuessWord,
    attempt: int,
    revision: bool,
) -> tuple[dict[str, Any] | None, str]:
    from . import drawing_guess as _dg

    return _plans._validate_model_drawing_output(
        raw,
        word=word,
        attempt=attempt,
        revision=revision,
        text_leak_fn=_dg._is_svg_text_leak,
        sanitize_svg_fn=_dg._sanitize_model_svg,
        validated_plan_fn=_dg._validated_drawing_from_plan,
    )


async def _run_drawing_plan_attempts(
    *,
    word: DrawingGuessWord,
    char_info: dict[str, Any],
    character_name: str,
    system_prompt: str,
    user_prompt: str,
    revision: bool = False,
) -> dict[str, Any] | None:
    from . import drawing_guess as _dg

    return await _plans._run_drawing_plan_attempts(
        word=word,
        char_info=char_info,
        character_name=character_name,
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        revision=revision,
        call_model_fn=_dg._call_drawing_guess_plan_model,
        validate_drawing_fn=_dg._validate_model_drawing_output,
        log=_dg.logger,
        run_structured_fn=_dg.run_isolated_structured_output,
    )


async def _generate_model_drawing(
    word: DrawingGuessWord, locale: str, character_name: str
) -> dict[str, Any] | None:
    from . import _get_character_info
    from . import drawing_guess as _dg

    return await _plans._generate_model_drawing(
        word,
        locale,
        character_name,
        build_prompts_fn=_dg._build_drawing_guess_plan_prompts,
        get_character_info_fn=_get_character_info,
        run_attempts_fn=_dg._run_drawing_plan_attempts,
        log=_dg.logger,
    )


async def _generate_model_drawing_revision(
    *,
    word: DrawingGuessWord,
    locale: str,
    character_name: str,
    original_plan: dict[str, Any],
    review: dict[str, Any],
) -> dict[str, Any] | None:
    from . import _get_character_info
    from . import drawing_guess as _dg

    return await _plans._generate_model_drawing_revision(
        word=word,
        locale=locale,
        character_name=character_name,
        original_plan=original_plan,
        review=review,
        build_prompts_fn=_dg._build_drawing_guess_plan_revision_prompts,
        get_character_info_fn=_get_character_info,
        run_attempts_fn=_dg._run_drawing_plan_attempts,
        log=_dg.logger,
    )


def _build_drawing_guess_chat_prompts(
    *,
    session: dict[str, Any],
    locale: str,
    character_name: str,
    master_name: str,
    character_prompt: str,
    user_text: str,
    event: str,
    character_profile_prompt: str = "",
) -> tuple[str, str]:
    from . import drawing_guess as _dg

    return _persona._build_drawing_guess_chat_prompts(
        session=session,
        locale=locale,
        character_name=character_name,
        master_name=master_name,
        character_prompt=character_prompt,
        user_text=user_text,
        event=event,
        character_profile_prompt=character_profile_prompt,
        event_roles_fn=_dg._drawing_guess_event_roles,
        scene_premise_fn=_dg._drawing_guess_scene_premise,
    )


def _persona_scope(name: str):
    """Capture the existing game role before the first await, without starting one."""
    from main_logic.role_runtime.settings import enabled
    from main_routers import shared_state

    def lookup():
        try:
            sessions = shared_state.get_session_manager()
        except shared_state.SharedStateNotInitialized:
            return None
        return sessions.get(name)

    manager = lookup() if enabled() else None
    owner = getattr(manager, "_role_runtime", None)
    if owner is None:
        return None, lambda: True
    generation = owner.reload_generation if owner.current() else None

    def current():
        return (
            lookup() is manager
            and owner.current()
            and owner.reload_generation == generation
        )

    return owner.kernel.role_id, current


async def _invoke_persona_line(scope, llm, messages, timeout):
    role_id, current = scope
    async with llm:
        result = await _request_persona_line(role_id, llm, messages, timeout, current=current)
    # Usage belongs to the original role, even if it changed during inference or close.
    return result if current() else None


async def _request_persona_line(role_id, llm, messages, timeout, *, current=None):
    from . import drawing_guess as _dg

    return await _dg.asyncio.wait_for(
        _dispatch_persona_line(role_id, llm, messages, current),
        timeout=timeout,
    )


async def _dispatch_persona_line(role_id, llm, messages, current):
    # wait_for schedules a task. Check the role inside it, just before admission.
    if current is not None and not current():
        return None

    async def send():
        # Both callers bound the persona excerpt, round facts and recent chat.
        return await llm.ainvoke(messages)  # noqa: LLM_INPUT_BUDGET

    if role_id is None:
        return await send()
    from main_logic.role_runtime.resources import inference_budget
    from utils.token_tracker.receipts import reported_token_counts

    with inference_budget.attempt(role_id, "game") as admitted:
        if not admitted:
            return None  # The game already supplies a local line for this case.
        result = await send()
        # The existing tracker owns billing. Observe at most one complete numeric
        # receipt here, even if the line is later rejected by the spoiler guard.
        try:
            metadata = getattr(result, "response_metadata", None)
            primary = metadata.get("token_usage") if isinstance(metadata, dict) else None
            for usage in (primary, getattr(result, "usage_metadata", None)):
                counts = reported_token_counts(usage) if isinstance(usage, dict) else None
                if counts is not None:
                    inputs, outputs, cached, written = counts
                    inference_budget.record_usage(
                        role_id,
                        "game",
                        input_tokens=inputs,
                        output_tokens=outputs,
                        cached_tokens=cached,
                        cache_write_tokens=written,
                    )
                    break
        except Exception:
            # A malformed optional receipt must not discard a usable line.
            from . import drawing_guess as _dg

            _dg.logger.debug("drawing_guess: skipped unreadable usage receipt")
        return result


async def _generate_persona_chat_line(
    *,
    session: dict[str, Any],
    locale: str,
    character_name: str,
    user_text: str,
    event: str,
) -> str | None:
    from . import _get_character_info
    from . import drawing_guess as _dg

    return await _persona._generate_persona_chat_line(
        session=session,
        locale=locale,
        character_name=character_name,
        user_text=user_text,
        event=event,
        timeout_seconds=_dg.GAME_CHAT_TIMEOUT_SECONDS,
        build_prompts_fn=_dg._build_drawing_guess_chat_prompts,
        get_character_info_fn=_get_character_info,
        guard_hidden_answer_fn=_dg._guard_hidden_answer_model_line,
        invoke_persona_line_fn=_invoke_persona_line,
        persona_scope_fn=_persona_scope,
        log=_dg.logger,
    )


def _build_drawing_guess_game_line_prompts(
    *,
    session: dict[str, Any],
    locale: str,
    character_name: str,
    master_name: str,
    character_prompt: str,
    event: str,
    details: dict[str, Any] | None,
    character_profile_prompt: str = "",
) -> tuple[str, str]:
    from . import drawing_guess as _dg

    return _persona._build_drawing_guess_game_line_prompts(
        session=session,
        locale=locale,
        character_name=character_name,
        master_name=master_name,
        character_prompt=character_prompt,
        event=event,
        details=details,
        character_profile_prompt=character_profile_prompt,
        event_roles_fn=_dg._drawing_guess_event_roles,
        scene_premise_fn=_dg._drawing_guess_scene_premise,
    )


def _render_live_audience_messages(
    callbacks: list[dict[str, Any]],
    *,
    locale: str,
    character_name: str,
) -> str:
    from main_logic.core.callback_render import _build_callback_instruction

    from . import _get_character_info

    char_info = _get_character_info(character_name)
    # The game-line system prompt already controls how to answer the live audience.
    return _build_callback_instruction(
        callbacks,
        lang=locale,
        character_name=str(char_info.get("lanlan_name") or character_name or ""),
        master_name=str(char_info.get("master_name") or "player"),
        include_plugin_guidance=False,
    )


def _drawing_guess_live_inbox(
    session: dict[str, Any],
) -> tuple[dict[str, Any] | None, Any]:
    from . import drawing_guess as _dg

    character_name = str(session.get("lanlan_name") or "")
    state = _dg._get_active_game_route_state(character_name, "drawing_guess") if character_name else None
    if not isinstance(state, dict):
        return None, None
    if _dg.game_route_identity_mismatch_reason(
        expected_session_id=state.get("session_id"),
        expected_sdk_route_instance_id=state.get("_sdk_route_instance_id"),
        actual_session_id=session.get("session_id"),
        actual_sdk_route_instance_id=session.get("_sdk_route_instance_id"),
    ):
        return None, None
    return state, state.get(_dg._TAKEOVER_CALLBACK_INBOX_KEY)


async def _generate_persona_game_line(
    *,
    session: dict[str, Any],
    locale: str,
    character_name: str,
    event: str,
    fallback: str,
    details: dict[str, Any] | None = None,
) -> tuple[str, str]:
    from . import _get_character_info
    from . import drawing_guess as _dg

    return await _persona._generate_persona_game_line(
        session=session,
        locale=locale,
        character_name=character_name,
        event=event,
        fallback=fallback,
        details=details,
        timeout_seconds=_dg.GAME_EVENT_LINE_TIMEOUT_SECONDS,
        build_prompts_fn=_dg._build_drawing_guess_game_line_prompts,
        get_character_info_fn=_get_character_info,
        guard_hidden_answer_fn=_dg._guard_hidden_answer_model_line,
        hidden_answer_fn=_dg._hidden_answer_for_model_output,
        invoke_persona_line_fn=_invoke_persona_line,
        matches_exact_fn=_dg._matches_exact_word_alias,
        persona_scope_fn=_persona_scope,
        log=_dg.logger,
    )


async def _generate_summary_evaluation(
    *,
    session: dict[str, Any],
    locale: str,
    character_name: str,
    correct: bool,
    answer: DrawingGuessWord,
    guessed_word: DrawingGuessWord | None,
    attempts: int,
) -> tuple[str, str]:
    from . import drawing_guess as _dg

    return await _persona._generate_summary_evaluation(
        session=session,
        locale=locale,
        character_name=character_name,
        correct=correct,
        answer=answer,
        guessed_word=guessed_word,
        attempts=attempts,
        game_line_fn=_dg._generate_persona_game_line,
    )


async def _classify_game_input_intent(
    *,
    session: dict[str, Any],
    locale: str,
    character_name: str,
    user_text: str,
    phase: str,
) -> dict[str, Any] | None:
    from . import _get_character_info
    from . import drawing_guess as _dg

    return await _vision._classify_game_input_intent(
        session=session,
        locale=locale,
        character_name=character_name,
        user_text=user_text,
        phase=phase,
        timeout_seconds=_dg.INPUT_INTENT_TIMEOUT_SECONDS,
        get_character_info_fn=_get_character_info,
        log=_dg.logger,
    )


def _resolve_vision_guess_word(parsed: dict[str, Any], locale: str) -> DrawingGuessWord | None:
    from . import drawing_guess as _dg

    return _vision._resolve_vision_guess_word(parsed, locale, matches_word_fn=_dg._matches_word)


def _parse_vision_guess_payload(raw: Any, locale: str) -> dict[str, Any] | None:
    from . import drawing_guess as _dg

    return _vision._parse_vision_guess_payload(raw, locale, matches_word_fn=_dg._matches_word)


async def _generate_text_context_guess(
    *,
    session: dict[str, Any],
    locale: str,
    character_name: str,
    user_hint: str,
) -> dict[str, Any] | None:
    from . import _get_character_info
    from . import drawing_guess as _dg

    return await _vision._generate_text_context_guess(
        session=session,
        locale=locale,
        character_name=character_name,
        user_hint=user_hint,
        timeout_seconds=_dg.TEXT_GUESS_TIMEOUT_SECONDS,
        get_character_info_fn=_get_character_info,
        parse_guess_fn=_dg._parse_vision_guess_payload,
        resolve_guess_fn=_dg._resolve_vision_guess_word,
        log=_dg.logger,
    )


def _drawing_vision_scope(session: dict[str, Any]):
    """A request-scoped fence; never retain a round or image beyond the call."""
    from . import drawing_guess as _dg

    scope_keys = (
        "session_id",
        "round_id",
        "client_round_token",
        "phase",
        "lanlan_name",
        "_sdk_route_instance_id",
    )
    identity = tuple(session.get(key) for key in scope_keys)
    key = _dg._session_key(str(session.get("lanlan_name") or ""), str(session.get("session_id") or ""))
    registered = _dg._drawing_guess_sessions.get(key) is session

    def is_current():
        return (
            identity == tuple(session.get(key) for key in scope_keys)
            and (not registered or _dg._drawing_guess_sessions.get(key) is session)
            and _dg._sdk_bound_drawing_guess_session_is_current(session)
        )

    return is_current


async def _generate_vision_guess(
    *,
    session: dict[str, Any],
    locale: str,
    character_name: str,
    image_data_url: str,
    user_hint: str,
    is_current=None,
) -> dict[str, Any] | None:
    from . import _get_character_info
    from . import drawing_guess as _dg

    return await _vision._generate_vision_guess(
        session=session,
        locale=locale,
        character_name=character_name,
        image_data_url=image_data_url,
        user_hint=user_hint,
        is_current=is_current,
        timeout_seconds=_dg.VISION_GUESS_TIMEOUT_SECONDS,
        bounded_image_fn=_dg._bounded_vision_image_data_url,
        vision_scope_fn=_dg._drawing_vision_scope,
        get_character_info_fn=_get_character_info,
        parse_guess_fn=_dg._parse_vision_guess_payload,
        resolve_guess_fn=_dg._resolve_vision_guess_word,
        log=_dg.logger,
    )


def _parse_ai_drawing_review_payload(
    raw: Any,
    *,
    locale: str,
    answer: DrawingGuessWord,
) -> dict[str, Any] | None:
    from . import drawing_guess as _dg

    return _vision._parse_ai_drawing_review_payload(
        raw,
        locale=locale,
        answer=answer,
        min_confidence=_dg.DRAWING_REVIEW_MIN_CONFIDENCE,
        parse_guess_fn=_dg._parse_vision_guess_payload,
        resolve_guess_fn=_dg._resolve_vision_guess_word,
    )


async def _review_ai_drawing(
    *,
    session: dict[str, Any],
    locale: str,
    character_name: str,
    image_data_url: str,
) -> dict[str, Any]:
    from . import drawing_guess as _dg

    return await _vision._review_ai_drawing(
        session=session,
        locale=locale,
        character_name=character_name,
        image_data_url=image_data_url,
        max_completion_tokens=_dg.DRAWING_REVIEW_MAX_COMPLETION_TOKENS,
        timeout_seconds=_dg.DRAWING_REVIEW_TIMEOUT_SECONDS,
        bounded_image_fn=_dg._bounded_vision_image_data_url,
        vision_scope_fn=_dg._drawing_vision_scope,
        parse_review_fn=_dg._parse_ai_drawing_review_payload,
    )


def _ai_drawing_review_response(
    session: dict[str, Any],
    locale: str,
    result: dict[str, Any],
) -> dict[str, Any]:
    from . import drawing_guess as _dg

    return _review._ai_drawing_review_response(
        session, locale, result, public_state_fn=_dg._public_round_state
    )
