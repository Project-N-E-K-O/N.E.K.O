"""Drawing Guess LLM prompt builders, plan/vision/persona generators, and drawing review helpers."""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .drawing_guess import DrawingGuessWord

def _build_drawing_guess_plan_prompts(
    *,
    word: DrawingGuessWord,
    locale: str,
    lanlan_name: str,
    master_name: str,
    lanlan_prompt: str,
) -> tuple[str, str]:
    from . import drawing_guess as _dg
    system_prompt = _dg.build_drawing_guess_plan_system_prompt(
        lanlan_name=lanlan_name,
        master_name=master_name,
        lanlan_prompt=lanlan_prompt,
    )
    user_prompt = json.dumps(
        {
            "task": "draw_the_answer_as_a_safe_drawing_plan",
            "locale": locale,
            "answer_id": word.id,
            "answer_label": _dg._word_label(word, locale),
            "category": word.category,
            "forbidden_words": sorted({str(term) for term in _dg._word_aliases(word) if str(term or "").strip()}),
            "canvas": {
                "version": _dg.DRAWING_PLAN_VERSION,
                "width": _dg.DRAWING_PLAN_WIDTH,
                "height": _dg.DRAWING_PLAN_HEIGHT,
            },
        },
        ensure_ascii=False,
    )
    return system_prompt, user_prompt


def _build_drawing_guess_plan_retry_prompt(
    *,
    original_user_prompt: str,
    rejection_reason: str,
    attempt: int,
) -> str:
    from . import drawing_guess as _dg
    try:
        payload = json.loads(original_user_prompt)
    except Exception:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    payload.update({
        "task": "retry_draw_the_answer_as_a_safe_drawing_plan",
        "attempt": attempt,
        "previous_rejection_reason": _dg._truncate_text(rejection_reason, 180),
        "retry_rules": list(_dg.DRAWING_GUESS_PLAN_RETRY_RULES),
    })
    return json.dumps(payload, ensure_ascii=False)


def _build_drawing_guess_plan_revision_retry_prompt(
    *,
    original_user_prompt: str,
    rejection_reason: str,
    attempt: int,
) -> str:
    from . import drawing_guess as _dg
    try:
        payload = json.loads(original_user_prompt)
    except Exception:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    payload.update({
        "task": "retry_revise_the_drawing_plan_after_visual_review",
        "attempt": attempt,
        "previous_rejection_reason": _dg._truncate_text(rejection_reason, 180),
        "retry_rules": [
            "Return strict JSON only with exactly one top-level plan field.",
            "The plan field must contain the complete replacement plan, not a patch.",
            *_dg.DRAWING_GUESS_PLAN_RETRY_RULES,
        ],
    })
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def _build_drawing_guess_plan_revision_prompts(
    *,
    word: DrawingGuessWord,
    locale: str,
    lanlan_name: str,
    master_name: str,
    lanlan_prompt: str,
    original_plan: dict[str, Any],
    review: dict[str, Any],
) -> tuple[str, str]:
    from . import drawing_guess as _dg
    system_prompt = _dg.build_drawing_guess_plan_system_prompt(
        lanlan_name=lanlan_name,
        master_name=master_name,
        lanlan_prompt=lanlan_prompt,
    )
    issues = [
        _dg._truncate_text(issue, 140)
        for issue in (review.get("issues") or [])[:3]
        if str(issue or "").strip()
    ]
    user_prompt = json.dumps(
        {
            "task": "revise_the_drawing_plan_once_after_visual_review",
            "locale": locale,
            "answer_id": word.id,
            "answer_label": _dg._word_label(word, locale),
            "category": word.category,
            "forbidden_words": sorted({str(term) for term in _dg._word_aliases(word) if str(term or "").strip()}),
            "original_plan": original_plan,
            "visual_review": {
                "most_similar_candidate_id": str(review.get("guess_id") or "")[:64],
                "confidence": float(review.get("confidence") or 0.0),
                "issues": issues,
            },
            "revision_rules": [
                "Return the complete replacement inside exactly one top-level plan field; do not return a patch or a bare plan object.",
                "Make the intended answer more recognizable by clarifying confusing regions and adding distinguishing context or detail.",
                "Revise any shapes that caused visual confusion without flattening the whole drawing into a minimal icon.",
                *_dg.DRAWING_GUESS_PLAN_RETRY_RULES,
            ],
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return system_prompt, user_prompt


def _build_drawing_guess_svg_prompts(
    *,
    word: DrawingGuessWord,
    locale: str,
    lanlan_name: str,
    master_name: str,
    lanlan_prompt: str,
) -> tuple[str, str]:
    from . import drawing_guess as _dg
    answer_label = _dg._word_label(word, locale)
    forbidden_words = sorted({str(term) for term in _dg._word_aliases(word) if str(term or "").strip()})
    system_prompt = _dg.build_drawing_guess_svg_system_prompt(
        lanlan_name=lanlan_name,
        master_name=master_name,
        lanlan_prompt=lanlan_prompt,
    )
    user_prompt = json.dumps(
        {
            "task": "draw_the_answer_as_safe_svg",
            "locale": locale,
            "answer_id": word.id,
            "answer_label": answer_label,
            "category": word.category,
            "forbidden_words": forbidden_words,
            "canvas": {"viewBox": "0 0 240 180"},
        },
        ensure_ascii=False,
    )
    return system_prompt, user_prompt


def _build_drawing_guess_svg_retry_prompt(
    *,
    original_user_prompt: str,
    rejection_reason: str,
    attempt: int,
) -> str:
    from . import drawing_guess as _dg
    try:
        payload = json.loads(original_user_prompt)
    except Exception:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    payload.update({
        "task": "retry_draw_the_answer_as_safe_svg",
        "attempt": attempt,
        "previous_rejection_reason": rejection_reason,
        "retry_rules": list(_dg.DRAWING_GUESS_SVG_RETRY_RULES),
    })
    return json.dumps(payload, ensure_ascii=False)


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
    from utils.llm_client import HumanMessage, SystemMessage, create_chat_llm_async
    from utils.token_tracker import set_call_type

    if not str(model or "").strip():
        return None

    set_call_type(call_type)
    llm = await create_chat_llm_async(
        model,
        base_url or None,
        api_key or None,
        max_retries=0,
        max_completion_tokens=4000,
        timeout=_dg.DRAWING_PLAN_MODEL_TIMEOUT_SECONDS,
        provider_type=provider_type,
        api_protocol=api_protocol,
    )
    async with llm:
        result = await _dg.asyncio.wait_for(
            llm.ainvoke([  # noqa: LLM_INPUT_BUDGET  # bounded game prompt: fixed schema + one word + truncated persona excerpt.
                SystemMessage(content=system_prompt),
                HumanMessage(content=user_prompt),
            ]),
            timeout=_dg.DRAWING_PLAN_MODEL_TIMEOUT_SECONDS + 2.0,
        )
    return str(getattr(result, "content", "") or "").strip()


def _validate_model_drawing_output(
    raw: str | None, *, word: DrawingGuessWord, attempt: int, revision: bool,
) -> tuple[dict[str, Any] | None, str]:
    from . import drawing_guess as _dg
    if not raw:
        return None, "model_payload_unparseable" if revision else "empty_model_response"
    raw_plan = _dg._parse_model_drawing_plan_payload(raw)
    if raw_plan is not None:
        return _dg._validated_drawing_from_plan(
            raw_plan,
            word=word,
            source="model_plan_revision" if revision else "model_plan",
            sanitizer={"attempt": attempt, **({"revision": 1} if revision else {})},
        )
    # Revisions only replace validated plans. Initial drawings retain the
    # existing safe SVG fallback for models that answer in SVG instead of JSON.
    parsed = None if revision else _dg._parse_model_svg_payload(raw)
    if not parsed:
        return None, "model_payload_unparseable"
    sanitized_svg, reason = _dg._sanitize_model_svg(parsed.get("svg"), word)
    if not sanitized_svg:
        return None, reason
    caption = str(parsed.get("caption") or "")[:_dg.MODEL_SVG_MAX_CAPTION_CHARS]
    if _dg._is_svg_text_leak(caption, word):
        caption = ""
    sanitizer: dict[str, Any] = {"ok": True, "attempt": attempt}
    if reason != "ok":
        sanitizer["repair"] = reason
    return {
        "svg": sanitized_svg,
        "caption": caption,
        "source": "model_svg",
        "sanitizer": sanitizer,
    }, "ok"


async def _run_drawing_plan_attempts(
    *, word: DrawingGuessWord, char_info: dict[str, Any], lanlan_name: str,
    system_prompt: str, user_prompt: str, revision: bool = False,
) -> dict[str, Any] | None:
    from . import drawing_guess as _dg
    current_attempt = 0
    rejection_reason = "not_attempted"

    async def attempt_factory(attempt: int, isolation_id: str) -> str | None:
        nonlocal current_attempt
        current_attempt = attempt
        prompt = user_prompt
        if attempt > 1:
            retry_prompt = (_dg._build_drawing_guess_plan_revision_retry_prompt if revision
                            else _dg._build_drawing_guess_plan_retry_prompt)
            prompt = retry_prompt(
                original_user_prompt=user_prompt,
                rejection_reason=rejection_reason,
                attempt=attempt,
            )
        # Preserve the stable system prefix. Only the original task and a
        # validation reason enter a retry, never the rejected model response.
        payload = json.loads(prompt)
        payload.update(structuredOutputAttempt=attempt, structuredOutputIsolationId=isolation_id)
        return await _dg._call_drawing_guess_plan_model(
            model=str(char_info.get("model") or ""),
            base_url=str(char_info.get("base_url") or ""),
            api_key=str(char_info.get("api_key") or ""),
            system_prompt=system_prompt,
            user_prompt=json.dumps(payload, ensure_ascii=False),
            provider_type=str(char_info.get("provider_type") or "") or None,
            api_protocol=str(char_info.get("api_protocol") or "") or None,
            call_type="drawing_guess_drawing_revision" if revision else "drawing_guess_drawing_plan",
        )

    def validator(raw: str | None) -> tuple[dict[str, Any] | None, list[dict[str, str]]]:
        nonlocal rejection_reason
        drawing, rejection_reason = _dg._validate_model_drawing_output(
            raw, word=word, attempt=current_attempt, revision=revision,
        )
        if drawing is not None:
            return drawing, []
        _dg.logger.info(
            "drawing_guess %s rejected: lanlan=%s attempt=%s reason=%s",
            "drawing revision" if revision else "model drawing plan",
            lanlan_name, current_attempt, rejection_reason,
        )
        return None, [{"field": "drawing", "reason": rejection_reason}]

    # The SDK owns the hard retry bound. The factory creates/closes a fresh
    # provider client and message list each time, with no hidden network retry.
    result = await _dg.run_isolated_structured_output(attempt_factory, validator, content_retries=1)
    return result.value if result.valid else None


async def _generate_model_drawing(word: DrawingGuessWord, locale: str, lanlan_name: str) -> dict[str, Any] | None:
    from . import drawing_guess as _dg
    try:
        from . import _get_character_info

        char_info = _get_character_info(lanlan_name)
        model = str(char_info.get("model") or "")
        if not model.strip():
            return None
        system_prompt, user_prompt = _dg._build_drawing_guess_plan_prompts(
            word=word,
            locale=locale,
            lanlan_name=str(char_info.get("lanlan_name") or lanlan_name or ""),
            master_name=str(char_info.get("master_name") or "player"),
            lanlan_prompt=str(char_info.get("lanlan_prompt") or ""),
        )
        return await _dg._run_drawing_plan_attempts(
            word=word, char_info=char_info, lanlan_name=lanlan_name,
            system_prompt=system_prompt, user_prompt=user_prompt,
        )
    except _dg.asyncio.TimeoutError:
        _dg.logger.info("drawing_guess model drawing plan timed out: lanlan=%s", lanlan_name)
        return None
    except Exception as exc:
        _dg.logger.info(
            "drawing_guess model drawing plan unavailable: lanlan=%s err=%s",
            lanlan_name,
            type(exc).__name__,
        )
        return None


async def _generate_model_drawing_revision(
    *,
    word: DrawingGuessWord,
    locale: str,
    lanlan_name: str,
    original_plan: dict[str, Any],
    review: dict[str, Any],
) -> dict[str, Any] | None:
    from . import drawing_guess as _dg
    try:
        from . import _get_character_info

        char_info = _get_character_info(lanlan_name)
        model = str(char_info.get("model") or "")
        if not model.strip():
            return None
        system_prompt, user_prompt = _dg._build_drawing_guess_plan_revision_prompts(
            word=word,
            locale=locale,
            lanlan_name=str(char_info.get("lanlan_name") or lanlan_name or ""),
            master_name=str(char_info.get("master_name") or "player"),
            lanlan_prompt=str(char_info.get("lanlan_prompt") or ""),
            original_plan=original_plan,
            review=review,
        )
        return await _dg._run_drawing_plan_attempts(
            word=word, char_info=char_info, lanlan_name=lanlan_name,
            system_prompt=system_prompt, user_prompt=user_prompt, revision=True,
        )
    except _dg.asyncio.TimeoutError:
        _dg.logger.info("drawing_guess drawing revision timed out: lanlan=%s", lanlan_name)
    except Exception as exc:
        _dg.logger.info(
            "drawing_guess drawing revision unavailable: lanlan=%s err=%s",
            lanlan_name,
            type(exc).__name__,
        )
    return None


def _sanitize_persona_line(value: Any, *, max_chars: int = 220) -> str:
    from . import drawing_guess as _dg
    text = _dg._strip_json_fence(str(value or "")).strip()
    parsed = _dg._parse_json_object_payload(text)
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
    return _dg._truncate_text(line, max_chars)


def _drawing_guess_character_profile_section(character_profile_prompt: str) -> str:
    from . import drawing_guess as _dg
    profile = _dg._truncate_text(character_profile_prompt, 3600).strip()
    return _dg.build_drawing_guess_character_profile_section(profile)


# Line separators json.dumps leaves raw with ensure_ascii=False, as JSON escapes.
_JSON_RAW_LINE_BREAK_ESCAPES = {0x85: "\\u0085", 0x2028: "\\u2028", 0x2029: "\\u2029"}


def _drawing_guess_context_payload(payload: dict[str, Any]) -> str:
    from . import drawing_guess as _dg
    from utils.prompt_fence import fence_safe
    # The payload carries the player's and live audience's words. Raw line
    # separators are written as escapes first: the escaper would otherwise
    # turn them into line breaks inside a JSON string.
    serialized = json.dumps(payload, ensure_ascii=False).translate(_JSON_RAW_LINE_BREAK_ESCAPES)
    return (
        f"{_dg.DRAWING_GUESS_CONTEXT_BEGIN}\n"
        f"{fence_safe(serialized)}\n"
        f"{_dg.DRAWING_GUESS_CONTEXT_END}"
    )


def _drawing_guess_character_system_prompt(
    *,
    lanlan_name: str,
    master_name: str,
    lanlan_prompt: str,
    locale: str,
    character_profile_prompt: str = "",
    extra_rules: str = "",
) -> str:
    from . import drawing_guess as _dg
    character_setting = _dg._truncate_text(lanlan_prompt, 3600).strip()
    profile_section = _dg._drawing_guess_character_profile_section(character_profile_prompt)
    return _dg.build_drawing_guess_character_system_prompt(
        character_setting=character_setting,
        lanlan_name=lanlan_name,
        master_name=master_name,
        locale=locale,
        profile_section=profile_section,
        extra_rules=extra_rules,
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
) -> tuple[str, str]:
    from . import drawing_guess as _dg
    system_prompt = _dg._drawing_guess_character_system_prompt(
        lanlan_name=lanlan_name,
        master_name=master_name,
        lanlan_prompt=lanlan_prompt,
        character_profile_prompt=character_profile_prompt,
        locale=locale,
        extra_rules=_dg.DRAWING_GUESS_CHAT_EXTRA_RULES,
    )
    public_details = _dg._drawing_guess_chat_public_details(session, locale, event)
    user_payload = {
        "task": "free_in_character_reply",
        "event": event,
        "premise": _dg._drawing_guess_scene_premise(event),
        "event_roles": _dg._drawing_guess_event_roles(event),
        "locale": locale,
        "phase": str(session.get("phase") or ""),
        "scores": _dg._score_payload(session),
        "ai_guess_attempts": int(session.get("ai_guess_attempts") or 0),
        "max_ai_guess_attempts": _dg.MAX_AI_GUESS_ATTEMPTS,
        "recent_game_chat": _dg._recent_game_chat_payload(session),
        "public_details": public_details,
        "user_text": _dg._truncate_text(user_text, _dg.GAME_CHAT_MAX_TEXT_CHARS),
        "safety": {
            "do_not_reveal_hidden_answers": not bool(public_details.get("allow_character_drawing_answer_reveal")),
            "do_not_mention_candidate_lists": True,
            "do_not_reveal_or_infer_user_card_options": True,
            "one_line_only": True,
        },
    }
    return system_prompt, _dg._drawing_guess_context_payload(user_payload)


def _persona_scope(name: str):
    """Capture the existing game role before the first await, without starting one."""
    from main_logic.role_runtime.settings import enabled
    from main_routers.shared_state import get_session_manager

    manager = get_session_manager().get(name) if enabled() else None
    owner = getattr(manager, "_role_runtime", None)
    if owner is None:
        return None, lambda: True
    generation = owner.reload_generation if owner.current() else None

    def current():
        return (
            get_session_manager().get(name) is manager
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
        _dispatch_persona_line(role_id, llm, messages, current), timeout=timeout,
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
                        role_id, "game", input_tokens=inputs, output_tokens=outputs,
                        cached_tokens=cached, cache_write_tokens=written,
                    )
                    break
        except Exception:
            # A malformed optional receipt must not discard a usable line.
            _dg.logger.debug("drawing_guess: skipped unreadable usage receipt")
        return result


async def _generate_persona_chat_line(
    *,
    session: dict[str, Any],
    locale: str,
    lanlan_name: str,
    user_text: str,
    event: str,
) -> str | None:
    from . import drawing_guess as _dg
    try:
        from . import _get_character_info
        from utils.llm_client import HumanMessage, SystemMessage, create_chat_llm_async
        from utils.token_tracker import set_call_type

        char_info = _get_character_info(lanlan_name)
        model = str(char_info.get("model") or "")
        if not model.strip():
            return None
        system_prompt, user_prompt = _dg._build_drawing_guess_chat_prompts(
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
        scope = _persona_scope(lanlan_name)
        llm = await create_chat_llm_async(
            model,
            str(char_info.get("base_url") or "") or None,
            str(char_info.get("api_key") or "") or None,
            provider_type=str(char_info.get("provider_type") or "") or None,
            api_protocol=str(char_info.get("api_protocol") or "") or None,
            # Room for models that always think (the cap covers reasoning + answer);
            # the line's length is bounded by _sanitize_persona_line.
            max_completion_tokens=400,
            timeout=_dg.GAME_CHAT_TIMEOUT_SECONDS,
        )
        result = await _invoke_persona_line(
            scope, llm, [SystemMessage(content=system_prompt), HumanMessage(content=user_prompt)],
            timeout=_dg.GAME_CHAT_TIMEOUT_SECONDS + 2.0,
        )
        line = _dg._sanitize_persona_line(getattr(result, "content", ""))
        if _dg._has_unscored_user_guess_success(line, session):
            return None
        line, answer_blocked = _dg._guard_hidden_answer_model_line(
            line,
            session=session,
        )
        if answer_blocked:
            _dg.logger.info(
                "drawing_guess persona chat rejected: lanlan=%s session=%s event=%s reason=hidden_answer_alias",
                lanlan_name,
                session.get("session_id") or "",
                event,
            )
            return None
        if line:
            _dg.logger.info(
                "drawing_guess persona chat ready: lanlan=%s session=%s event=%s source=model",
                lanlan_name,
                session.get("session_id") or "",
                event,
            )
            return line
    except _dg.asyncio.TimeoutError:
        _dg.logger.info("drawing_guess persona chat timed out: lanlan=%s event=%s", lanlan_name, event)
    except Exception as exc:
        _dg.logger.info(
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
) -> tuple[str, str]:
    from . import drawing_guess as _dg
    system_prompt = _dg._drawing_guess_character_system_prompt(
        lanlan_name=lanlan_name,
        master_name=master_name,
        lanlan_prompt=lanlan_prompt,
        character_profile_prompt=character_profile_prompt,
        locale=locale,
        extra_rules=_dg.DRAWING_GUESS_GAME_LINE_EXTRA_RULES,
    )
    user_payload = {
        "task": "free_in_character_game_reply",
        "event": event,
        "premise": _dg._drawing_guess_scene_premise(event),
        "event_roles": _dg._drawing_guess_event_roles(event),
        "locale": locale,
        "phase": str(session.get("phase") or ""),
        "scores": _dg._score_payload(session),
        "ai_guess_attempts": int(session.get("ai_guess_attempts") or 0),
        "max_ai_guess_attempts": _dg.MAX_AI_GUESS_ATTEMPTS,
        "recent_game_chat": _dg._recent_game_chat_payload(session),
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
    if event == "live_interject":
        live_audience_messages = str(public_details.pop("live_audience_messages", "") or "")
        user_payload["public_details"] = public_details
        user_payload["live_audience_messages"] = live_audience_messages
        user_payload["output"]["reply_to_live_audience_only"] = True
        user_payload["output"]["do_not_score_player_turn"] = True
    return system_prompt, _dg._drawing_guess_context_payload(user_payload)


def _empty_live_lines(*, busy: bool = False) -> dict[str, Any]:
    result: dict[str, Any] = {"ok": True, "lines": []}
    if busy:
        result["busy"] = True
    return result


def _render_live_audience_messages(
    callbacks: list[dict[str, Any]],
    *,
    locale: str,
    lanlan_name: str,
) -> str:
    from main_logic.core.callback_render import _build_callback_instruction
    from . import _get_character_info

    char_info = _get_character_info(lanlan_name)
    # The game-line system prompt already controls how to answer the live audience.
    return _build_callback_instruction(
        callbacks,
        lang=locale,
        lanlan_name=str(char_info.get("lanlan_name") or lanlan_name or ""),
        master_name=str(char_info.get("master_name") or "player"),
        include_plugin_guidance=False,
    )


def _drawing_guess_live_inbox(
    session: dict[str, Any],
) -> tuple[dict[str, Any] | None, Any]:
    from . import drawing_guess as _dg
    lanlan_name = str(session.get("lanlan_name") or "")
    state = _dg._get_active_game_route_state(lanlan_name, "drawing_guess") if lanlan_name else None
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


def _live_prompt_snapshot(session: dict[str, Any]) -> tuple[str, str, list[dict[str, str]]]:
    from . import drawing_guess as _dg
    return (
        str(session.get("phase") or ""),
        str(session.get("round_id") or ""),
        _dg._recent_game_chat_payload(session),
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
) -> tuple[str, str]:
    from . import drawing_guess as _dg
    try:
        from . import _get_character_info
        from utils.llm_client import HumanMessage, SystemMessage, create_chat_llm_async
        from utils.token_tracker import set_call_type

        char_info = _get_character_info(lanlan_name)
        model = str(char_info.get("model") or "")
        if not model.strip():
            return fallback, "fallback"
        system_prompt, user_prompt = _dg._build_drawing_guess_game_line_prompts(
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
        scope = _persona_scope(lanlan_name)
        llm = await create_chat_llm_async(
            model,
            str(char_info.get("base_url") or "") or None,
            str(char_info.get("api_key") or "") or None,
            provider_type=str(char_info.get("provider_type") or "") or None,
            api_protocol=str(char_info.get("api_protocol") or "") or None,
            # Room for models that always think (the cap covers reasoning + answer);
            # the line's length is bounded by _sanitize_persona_line.
            max_completion_tokens=400,
            timeout=_dg.GAME_EVENT_LINE_TIMEOUT_SECONDS,
        )
        result = await _invoke_persona_line(
            scope, llm, [SystemMessage(content=system_prompt), HumanMessage(content=user_prompt)],
            timeout=_dg.GAME_EVENT_LINE_TIMEOUT_SECONDS + 1.0,
        )
        line = _dg._sanitize_persona_line(getattr(result, "content", ""))
        if _dg._has_unscored_user_guess_success(line, session):
            return fallback, "fallback"
        public_details = details if isinstance(details, dict) else {}
        hidden_answer = _dg._hidden_answer_for_model_output(session)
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
            and _dg._matches_exact_word_alias(public_details.get("guess_label"), hidden_answer)
        ):
            allow_answer_reveal = True
        line, answer_blocked = _dg._guard_hidden_answer_model_line(
            line,
            session=session,
            allow_answer_reveal=allow_answer_reveal,
            answer=hidden_answer,
        )
        if answer_blocked:
            _dg.logger.info(
                "drawing_guess persona game line rejected: lanlan=%s session=%s event=%s reason=hidden_answer_alias",
                lanlan_name,
                session.get("session_id") or "",
                event,
            )
            return fallback, "fallback"
        if line:
            _dg.logger.info(
                "drawing_guess persona game line ready: lanlan=%s session=%s event=%s source=model",
                lanlan_name,
                session.get("session_id") or "",
                event,
            )
            return line, "persona_model"
    except _dg.asyncio.TimeoutError:
        _dg.logger.info("drawing_guess persona game line timed out: lanlan=%s event=%s", lanlan_name, event)
    except Exception as exc:
        _dg.logger.info(
            "drawing_guess persona game line unavailable: lanlan=%s event=%s err=%s",
            lanlan_name,
            event,
            type(exc).__name__,
        )
    return fallback, "fallback"


def _summary_evaluation_fallback(locale: str, *, correct: bool) -> str:
    from . import drawing_guess as _dg
    normalized_locale = _dg._normalize_locale(locale)
    if normalized_locale == "zh-CN":
        if correct:
            return "\u5355\u72ec\u770b\u8fd9\u5f20\u753b\uff0c\u7ebf\u7d22\u8fd8\u662f\u633a\u6e05\u695a\u7684\uff0c\u96be\u602a\u6211\u4e00\u773c\u5c31\u6293\u5230\u4e86\u3002"
        return "\u5355\u72ec\u770b\u8fd9\u5f20\u753b\uff0c\u5b83\u628a\u7b54\u6848\u85cf\u5f97\u6709\u70b9\u72e1\u733e\uff0c\u4f46\u8fd9\u6837\u53cd\u800c\u633a\u6709\u610f\u601d\u3002"
    localized = {
        "zh-TW": (
            "單獨看這張畫，線索還是挺清楚的，難怪我一眼就抓到了。",
            "單獨看這張畫，它把答案藏得有點狡猾，但這樣反而挺有意思。",
        ),
        "ja": (
            "この絵だけを見ても手がかりは十分伝わっていて、すぐに気づけたのも納得だよ。",
            "この絵だけを見ると答えを少し巧妙に隠していて、それがかえって面白かったよ。",
        ),
        "ko": (
            "이 그림만 봐도 단서가 꽤 분명해서 내가 바로 알아본 게 당연했어.",
            "이 그림만 보면 답을 제법 영리하게 숨겨 두어서 오히려 더 재미있었어.",
        ),
        "ru": (
            "Даже без дополнительных подсказок рисунок получился достаточно ясным, поэтому ответ сразу бросился в глаза.",
            "Сам по себе рисунок хитро прячет ответ, и именно поэтому разгадывать его было интересно.",
        ),
        "pt": (
            "Mesmo sem outras pistas, o desenho ficou claro o bastante para eu perceber a resposta de imediato.",
            "Visto sozinho, o desenho esconde a resposta de um jeito esperto, e isso deixa a brincadeira mais divertida.",
        ),
        "es": (
            "Incluso sin más pistas, el dibujo quedó lo bastante claro como para captar la respuesta enseguida.",
            "Por sí solo, el dibujo esconde la respuesta con bastante ingenio, y eso hace el juego más divertido.",
        ),
    }.get(normalized_locale)
    if localized:
        return localized[0 if correct else 1]
    if correct:
        return "Looking at your drawing on its own, the clue came through clearly enough for me to catch it."
    return "Looking at your drawing on its own, it kept the answer hidden in a playful way."


async def _generate_summary_evaluation(
    *,
    session: dict[str, Any],
    locale: str,
    lanlan_name: str,
    correct: bool,
    answer: DrawingGuessWord,
    guessed_word: DrawingGuessWord | None,
    attempts: int,
) -> tuple[str, str]:
    from . import drawing_guess as _dg
    details: dict[str, Any] = {
        "answer_label": _dg._word_public(answer, locale)["label"],
        "allow_answer_reveal": True,
        "correct": bool(correct),
        "attempt": attempts,
        "max_attempts": _dg.MAX_AI_GUESS_ATTEMPTS,
        "evaluate_the_user_drawing_only": True,
        "do_not_copy_guess_line_or_chat": True,
    }
    if guessed_word is not None:
        details["guess_label"] = _dg._word_public(guessed_word, locale)["label"]
    return await _dg._generate_persona_game_line(
        session=session,
        locale=locale,
        lanlan_name=lanlan_name,
        event="summary_evaluation",
        fallback=_dg._summary_evaluation_fallback(locale, correct=correct),
        details=details,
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
    from . import drawing_guess as _dg
    system_prompt = _dg.build_drawing_guess_input_intent_system_prompt(
        lanlan_name=lanlan_name,
        master_name=master_name,
        lanlan_prompt=lanlan_prompt,
        timing=timing and phase == "user_guessing",
    )
    user_payload = {
        "task": "classify_drawing_guess_input",
        "locale": locale,
        "phase": phase,
        "user_text": _dg._truncate_text(user_text, _dg.GAME_CHAT_MAX_TEXT_CHARS),
        "candidate_words": _dg._vision_guess_candidates(locale) if phase == "user_guessing" else [],
        "recent_game_chat": _dg._recent_game_chat_payload(session),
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
    from . import drawing_guess as _dg
    parsed = _dg._parse_json_object_payload(raw)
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
        "guess_text": _dg._truncate_text(parsed.get("guess_text"), _dg.GAME_CHAT_MAX_TEXT_CHARS),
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
) -> dict[str, Any] | None:
    from . import drawing_guess as _dg
    try:
        from . import _get_character_info
        from utils.llm_client import HumanMessage, SystemMessage, create_chat_llm_async
        from utils.token_tracker import set_call_type

        char_info = _get_character_info(lanlan_name)
        model = str(char_info.get("model") or "")
        if not model.strip():
            return None
        system_prompt, user_prompt = _dg._build_game_input_intent_prompts(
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
            timeout=_dg.INPUT_INTENT_TIMEOUT_SECONDS,
        )
        async with llm:
            result = await _dg.asyncio.wait_for(
                llm.ainvoke([  # noqa: LLM_INPUT_BUDGET  # bounded intent prompt: one truncated user line, recent in-memory game chat, fixed small candidate bank.
                    SystemMessage(content=system_prompt),
                    HumanMessage(content=user_prompt),
                ]),
                timeout=_dg.INPUT_INTENT_TIMEOUT_SECONDS + 2.0,
            )
        intent = _dg._parse_game_input_intent_payload(
            getattr(result, "content", ""), timing=timing and phase == "user_guessing",
        )
        if intent:
            _dg.logger.info(
                "drawing_guess input intent ready: lanlan=%s session=%s phase=%s intent=%s confidence=%.2f",
                lanlan_name,
                session.get("session_id") or "",
                phase,
                intent["intent"],
                intent["confidence"],
            )
        return intent
    except _dg.asyncio.TimeoutError:
        _dg.logger.info("drawing_guess input intent timed out: lanlan=%s phase=%s", lanlan_name, phase)
    except Exception as exc:
        _dg.logger.info(
            "drawing_guess input intent unavailable: lanlan=%s phase=%s err=%s",
            lanlan_name,
            phase,
            type(exc).__name__,
        )
    return None


def _vision_guess_candidates(locale: str) -> list[dict[str, str]]:
    from . import drawing_guess as _dg
    candidates: list[dict[str, str]] = []
    for word in _dg.WORDS[:_dg.VISION_GUESS_MAX_CANDIDATES]:
        candidates.append({
            "id": word.id,
            "label": _dg._word_label(word, locale),
            "category": word.category,
        })
    return candidates


def _recent_drawing_context_payload(session: dict[str, Any]) -> list[dict[str, str]]:
    from . import drawing_guess as _dg
    phases = {"user_drawing", "ai_guessing", "ai_guess_feedback"}
    kinds = {"chat", "hint", "vision_guess"}
    return [
        item
        for item in _dg._recent_game_chat_payload(session)
        if item.get("phase") in phases and item.get("kind") in kinds
    ]


def _resolve_vision_guess_word(parsed: dict[str, Any], locale: str) -> DrawingGuessWord | None:
    from . import drawing_guess as _dg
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
        if lowered in _dg._WORD_BY_ID:
            return _dg._WORD_BY_ID[lowered]
        for word in _dg.WORDS:
            if _dg._matches_word(text, word) or _dg._normalize_guess_text(_dg._word_label(word, locale)) == _dg._normalize_guess_text(text):
                return word
    return None


def _parse_vision_guess_payload(raw: Any, locale: str) -> dict[str, Any] | None:
    from . import drawing_guess as _dg
    parsed = _dg._parse_json_object_payload(raw)
    if isinstance(parsed, dict):
        return parsed
    text = _dg._sanitize_persona_line(raw, max_chars=180)
    if not text:
        return None
    for word in _dg.WORDS:
        if _dg._matches_word(text, word):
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
    from . import drawing_guess as _dg
    profile_section = _dg._drawing_guess_character_profile_section(character_profile_prompt)
    character_setting = _dg._truncate_text(lanlan_prompt, 3600).strip()
    system_prompt = _dg.build_drawing_guess_vision_system_prompt(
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
        "max_attempts": _dg.MAX_AI_GUESS_ATTEMPTS,
        "candidates": _dg._vision_guess_candidates(locale),
        "user_hint": _dg._truncate_text(user_hint, _dg.GAME_CHAT_MAX_TEXT_CHARS),
        "recent_game_chat": _dg._recent_game_chat_payload(session),
        "answer_is_in_candidates": True,
    }
    return system_prompt, _dg._drawing_guess_context_payload(user_payload)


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
    from . import drawing_guess as _dg
    system_prompt, user_text = _dg._build_vision_guess_prompt_parts(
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
    from . import drawing_guess as _dg
    profile_section = _dg._drawing_guess_character_profile_section(character_profile_prompt)
    character_setting = _dg._truncate_text(lanlan_prompt, 3600).strip()
    system_prompt = _dg.build_drawing_guess_vision_system_prompt(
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
        "max_attempts": _dg.MAX_AI_GUESS_ATTEMPTS,
        "candidates": _dg._vision_guess_candidates(locale),
        "user_hint": _dg._truncate_text(user_hint, _dg.GAME_CHAT_MAX_TEXT_CHARS),
        "drawing_stage_context": _dg._recent_drawing_context_payload(session),
        "answer_is_in_candidates": True,
        "limits": {
            "do_not_claim_to_see_the_image": True,
            "do_not_reveal_hidden_answer_unless_guessing_it": True,
        },
    }
    return system_prompt, _dg._drawing_guess_context_payload(user_payload)


async def _generate_text_context_guess(
    *,
    session: dict[str, Any],
    locale: str,
    lanlan_name: str,
    user_hint: str,
) -> dict[str, Any] | None:
    from . import drawing_guess as _dg
    try:
        from . import _get_character_info
        from utils.llm_client import HumanMessage, SystemMessage, create_chat_llm_async
        from utils.token_tracker import set_call_type

        char_info = _get_character_info(lanlan_name)
        model = str(char_info.get("model") or "")
        if not model.strip():
            return None
        system_prompt, user_prompt = _dg._build_text_context_guess_prompts(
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
            timeout=_dg.TEXT_GUESS_TIMEOUT_SECONDS,
        )
        async with llm:
            result = await _dg.asyncio.wait_for(
                llm.ainvoke([  # noqa: LLM_INPUT_BUDGET  # bounded text-only game prompt: fixed candidate bank, drawing-stage chat, truncated hint/persona.
                    SystemMessage(content=system_prompt),
                    HumanMessage(content=user_prompt),
                ]),
                timeout=_dg.TEXT_GUESS_TIMEOUT_SECONDS + 2.0,
            )
        parsed = _dg._parse_vision_guess_payload(getattr(result, "content", ""), locale)
        if not parsed:
            _dg.logger.info(
                "drawing_guess text guess rejected: lanlan=%s session=%s reason=model_payload_unparseable",
                lanlan_name,
                session.get("session_id") or "",
            )
            return None
        guessed_word = _dg._resolve_vision_guess_word(parsed, locale)
        if guessed_word is None:
            _dg.logger.info(
                "drawing_guess text guess rejected: lanlan=%s session=%s reason=guess_not_in_candidates",
                lanlan_name,
                session.get("session_id") or "",
            )
            return None
        try:
            confidence = max(0.0, min(1.0, float(parsed.get("confidence"))))
        except (TypeError, ValueError):
            confidence = 0.0
        line = _dg._sanitize_persona_line(parsed.get("short_line") or parsed.get("line") or parsed.get("message"), max_chars=180)
        _dg.logger.info(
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
    except _dg.asyncio.TimeoutError:
        _dg.logger.info("drawing_guess text guess timed out: lanlan=%s", lanlan_name)
    except Exception as exc:
        _dg.logger.info(
            "drawing_guess text guess unavailable: lanlan=%s err=%s",
            lanlan_name,
            type(exc).__name__,
        )
    return None


def _drawing_vision_scope(session: dict[str, Any]):
    """A request-scoped fence; never retain a round or image beyond the call."""
    from . import drawing_guess as _dg
    scope_keys = ("session_id", "round_id", "client_round_token", "phase",
                  "lanlan_name", "_sdk_route_instance_id")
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
    lanlan_name: str,
    image_data_url: str,
    user_hint: str,
    is_current=None,
) -> dict[str, Any] | None:
    from . import drawing_guess as _dg
    current = is_current if is_current is not None else _dg._drawing_vision_scope(session)
    data_url = _dg._bounded_vision_image_data_url(image_data_url)
    if not data_url:
        _dg.logger.info(
            "drawing_guess vision guess skipped: lanlan=%s session=%s reason=invalid_image",
            lanlan_name,
            session.get("session_id") or "",
        )
        return None
    try:
        from . import _get_character_info

        char_info = _get_character_info(lanlan_name)

        from utils.game_vision import analyze_game_vision

        raw_messages = _dg._build_vision_guess_messages(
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
            timeout=_dg.VISION_GUESS_TIMEOUT_SECONDS,
            is_current=current,
        )
        parsed = _dg._parse_vision_guess_payload(raw, locale)
        if not parsed:
            _dg.logger.info(
                "drawing_guess vision guess rejected: lanlan=%s session=%s reason=model_payload_unparseable",
                lanlan_name,
                session.get("session_id") or "",
            )
            return None
        guessed_word = _dg._resolve_vision_guess_word(parsed, locale)
        if guessed_word is None:
            _dg.logger.info(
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
        line = _dg._sanitize_persona_line(parsed.get("short_line") or parsed.get("line") or parsed.get("message"), max_chars=180)
        _dg.logger.info(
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
            raise _dg.asyncio.CancelledError from exc
        _dg.logger.info("drawing_guess shared vision unavailable: lanlan=%s", lanlan_name)
    except _dg.asyncio.TimeoutError:
        _dg.logger.info("drawing_guess vision guess timed out: lanlan=%s", lanlan_name)
    except Exception as exc:
        _dg.logger.info(
            "drawing_guess vision guess unavailable: lanlan=%s err=%s",
            lanlan_name,
            type(exc).__name__,
        )
    return None


def _ai_drawing_review_candidates(locale: str, round_id: Any) -> list[dict[str, str]]:
    from . import drawing_guess as _dg
    candidates = _dg._vision_guess_candidates(locale)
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
    from . import drawing_guess as _dg
    from utils.llm_client import HumanMessage, SystemMessage

    user_payload = json.dumps(
        {
            "task": "identify_the_single_canvas_drawing_for_quality_review",
            "locale": locale,
            "candidates": _dg._ai_drawing_review_candidates(locale, session.get("round_id")),
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return [
        SystemMessage(content=_dg.build_drawing_guess_drawing_review_system_prompt()),
        HumanMessage(content=[
            {"type": "image_url", "image_url": {"url": data_url}},
            {"type": "text", "text": user_payload},
        ]),
    ]


def _parse_ai_drawing_review_payload(
    raw: Any,
    *,
    locale: str,
    answer: DrawingGuessWord,
) -> dict[str, Any] | None:
    from . import drawing_guess as _dg
    parsed = _dg._parse_vision_guess_payload(raw, locale)
    if not parsed:
        return None
    guessed_word = _dg._resolve_vision_guess_word(parsed, locale)
    if guessed_word is None:
        return None
    try:
        confidence = max(0.0, min(1.0, float(parsed.get("confidence"))))
    except (TypeError, ValueError):
        confidence = 0.0
    raw_issues = parsed.get("issues")
    issues = (
        [_dg._truncate_text(issue, 140) for issue in raw_issues[:3] if str(issue or "").strip()]
        if isinstance(raw_issues, list)
        else []
    )
    return {
        "available": True,
        "accepted": guessed_word.id == answer.id and confidence >= _dg.DRAWING_REVIEW_MIN_CONFIDENCE,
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
) -> dict[str, Any]:
    from . import drawing_guess as _dg
    current = _dg._drawing_vision_scope(session)
    data_url = _dg._bounded_vision_image_data_url(image_data_url)
    if not data_url:
        return {
            "available": False,
            "accepted": False,
            "reason": "invalid_image",
            "source": "unavailable",
        }
    try:
        from utils.game_vision import analyze_game_vision

        messages = _dg._build_ai_drawing_review_messages(
            session=session,
            locale=locale,
            data_url=data_url,
        )
        raw = await analyze_game_vision(
            system_prompt=messages[0].content,
            text=messages[1].content[1]["text"],
            attachments=[{"type": "image", "image_data_url": data_url}],
            max_completion_tokens=_dg.DRAWING_REVIEW_MAX_COMPLETION_TOKENS,
            timeout=_dg.DRAWING_REVIEW_TIMEOUT_SECONDS,
            is_current=current,
        )
        answer_id = str(session.get("ai_word_id") or "")
        answer = _dg._WORD_BY_ID.get(answer_id)
        if answer is None:
            return {
                "available": False,
                "accepted": False,
                "reason": "answer_unavailable",
                "source": "unavailable",
            }
        parsed = _dg._parse_ai_drawing_review_payload(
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
            raise _dg.asyncio.CancelledError from exc
        reason = {"vision_unavailable": "no_vision_model", "timeout": "timeout",
                  "invalid_image": "invalid_image"}.get(str(exc), "model_unavailable")
        return {"available": False, "accepted": False, "reason": reason, "source": "unavailable"}
    except _dg.asyncio.TimeoutError:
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


def _fallback_svg(word_id: str) -> str:
    from . import drawing_guess as _dg
    common = {
        "apple": '<circle cx="118" cy="96" r="42" fill="#e85d5d"/><path d="M120 54 C126 36 143 33 154 40 C142 48 130 53 120 54Z" fill="#4f9a5f"/><path d="M118 54 C116 43 119 37 126 31" stroke="#6b4b31" stroke-width="6" fill="none" stroke-linecap="round"/>',
        "banana": '<path d="M63 70 C102 128 163 128 192 69 C163 100 105 105 77 55Z" fill="#f4cf45" stroke="#9f7b20" stroke-width="7" stroke-linejoin="round"/>',
        "cat": '<circle cx="120" cy="92" r="38" fill="#d7dde5" stroke="#31485a" stroke-width="5"/><path d="M88 66 L98 29 L116 62Z M124 62 L145 29 L152 68Z" fill="#d7dde5" stroke="#31485a" stroke-width="5"/><circle cx="106" cy="88" r="5" fill="#31485a"/><circle cx="134" cy="88" r="5" fill="#31485a"/><path d="M120 99 L112 111 M120 99 L128 111" stroke="#31485a" stroke-width="4" stroke-linecap="round"/>',
        "dog": '<circle cx="120" cy="94" r="36" fill="#c9935b" stroke="#5b3a24" stroke-width="5"/><ellipse cx="82" cy="88" rx="18" ry="32" fill="#8b5b34"/><ellipse cx="158" cy="88" rx="18" ry="32" fill="#8b5b34"/><circle cx="108" cy="91" r="5"/><circle cx="132" cy="91" r="5"/><ellipse cx="120" cy="106" rx="9" ry="6" fill="#332018"/>',
        "fish": '<ellipse cx="115" cy="92" rx="54" ry="31" fill="#5bb6d6" stroke="#23566b" stroke-width="5"/><path d="M164 92 L205 60 L205 124Z" fill="#5bb6d6" stroke="#23566b" stroke-width="5"/><circle cx="92" cy="84" r="5" fill="#15333f"/><path d="M102 118 C118 126 137 126 152 116" stroke="#23566b" stroke-width="5" fill="none"/>',
        "bird": '<ellipse cx="116" cy="96" rx="42" ry="30" fill="#76b6e8" stroke="#2f5472" stroke-width="5"/><circle cx="88" cy="78" r="23" fill="#76b6e8" stroke="#2f5472" stroke-width="5"/><path d="M66 78 L42 67 L66 91Z" fill="#e6a53a"/><path d="M124 94 C151 67 176 79 183 99 C160 97 143 108 124 94Z" fill="#a8d3f0" stroke="#2f5472" stroke-width="4"/>',
        "rabbit": '<circle cx="120" cy="102" r="35" fill="#ece7df" stroke="#4f5963" stroke-width="5"/><ellipse cx="101" cy="53" rx="12" ry="39" fill="#ece7df" stroke="#4f5963" stroke-width="5"/><ellipse cx="139" cy="53" rx="12" ry="39" fill="#ece7df" stroke="#4f5963" stroke-width="5"/><circle cx="108" cy="96" r="4"/><circle cx="132" cy="96" r="4"/><path d="M120 105 L112 115 M120 105 L128 115" stroke="#4f5963" stroke-width="4" stroke-linecap="round"/>',
        "turtle": '<ellipse cx="120" cy="100" rx="50" ry="32" fill="#6aa66a" stroke="#2f5935" stroke-width="5"/><circle cx="176" cy="96" r="17" fill="#88bd80" stroke="#2f5935" stroke-width="5"/><path d="M91 80 L115 121 M145 80 L119 121 M79 101 H160" stroke="#2f5935" stroke-width="4"/><circle cx="181" cy="91" r="3"/>',
        "flower": '<circle cx="120" cy="82" r="14" fill="#efb343"/><g fill="#ec7aa7"><circle cx="120" cy="49" r="20"/><circle cx="151" cy="72" r="20"/><circle cx="139" cy="111" r="20"/><circle cx="101" cy="111" r="20"/><circle cx="89" cy="72" r="20"/></g><path d="M120 98 V150" stroke="#3f8d4b" stroke-width="7"/><path d="M120 130 C92 118 84 143 92 151" fill="#65b96c"/>',
        "tree": '<rect x="108" y="92" width="25" height="55" fill="#8b5a35"/><circle cx="120" cy="64" r="35" fill="#579b5f"/><circle cx="88" cy="84" r="28" fill="#579b5f"/><circle cx="153" cy="84" r="30" fill="#579b5f"/>',
        "sun": '<circle cx="120" cy="90" r="38" fill="#f7c948"/><g stroke="#f0a020" stroke-width="8" stroke-linecap="round"><path d="M120 28 V12"/><path d="M120 168 V152"/><path d="M58 90 H40"/><path d="M200 90 H182"/><path d="M76 46 L63 33"/><path d="M164 134 L177 147"/><path d="M164 46 L177 33"/><path d="M76 134 L63 147"/></g>',
        "moon": '<path d="M141 34 C102 45 82 83 94 119 C104 151 140 161 171 140 C140 140 113 119 111 88 C109 60 122 43 141 34Z" fill="#d6dce8" stroke="#78879a" stroke-width="5"/>',
        "star": '<polygon points="120,28 137,72 184,72 146,101 160,148 120,120 80,148 94,101 56,72 103,72" fill="#f4c542" stroke="#9c7423" stroke-width="5" stroke-linejoin="round"/>',
        "cloud": '<path d="M65 113 C50 111 39 100 39 86 C39 72 51 60 66 60 C74 42 91 34 110 40 C121 25 146 27 158 45 C179 45 196 62 196 84 C196 103 181 116 162 116 H66Z" fill="#dbe8f4" stroke="#6f879a" stroke-width="5"/>',
        "umbrella": '<path d="M45 96 C66 45 176 45 197 96 Z" fill="#e87373" stroke="#814545" stroke-width="5"/><path d="M120 96 V142 C120 158 96 158 96 142" stroke="#4d4d4d" stroke-width="7" fill="none" stroke-linecap="round"/><path d="M72 96 C80 77 91 66 120 96 C146 66 163 77 170 96" stroke="#814545" stroke-width="4" fill="none"/>',
        "cup": '<path d="M75 55 H151 L143 134 C141 148 84 148 82 134Z" fill="#f0f5f7" stroke="#4b6470" stroke-width="5"/><path d="M150 78 H174 C192 78 192 111 171 112 H149" fill="none" stroke="#4b6470" stroke-width="6"/><path d="M82 65 H143" stroke="#7cc3d0" stroke-width="8"/>',
        "book": '<path d="M54 48 H112 C123 48 128 55 128 66 V143 C122 134 112 131 96 131 H54Z" fill="#6aa4d8" stroke="#2f5575" stroke-width="5"/><path d="M128 66 C128 55 134 48 146 48 H186 V131 H145 C136 131 130 135 128 143Z" fill="#f2d680" stroke="#7f6530" stroke-width="5"/>',
        "chair": '<rect x="76" y="53" width="88" height="58" rx="8" fill="#c58b57" stroke="#6a4427" stroke-width="5"/><path d="M83 111 V151 M157 111 V151 M73 111 H169" stroke="#6a4427" stroke-width="7" stroke-linecap="round"/>',
        "bed": '<rect x="48" y="82" width="148" height="48" rx="8" fill="#8cb7d8" stroke="#41617a" stroke-width="5"/><rect x="58" y="61" width="48" height="31" rx="6" fill="#f4f1ea" stroke="#9a9388" stroke-width="4"/><path d="M48 130 V150 M196 130 V150" stroke="#41617a" stroke-width="7"/>',
        "clock": '<circle cx="120" cy="91" r="50" fill="#f5f0e8" stroke="#3f4d5a" stroke-width="6"/><path d="M120 91 V58 M120 91 L147 105" stroke="#3f4d5a" stroke-width="6" stroke-linecap="round"/><circle cx="120" cy="91" r="5" fill="#3f4d5a"/>',
        "key": '<circle cx="82" cy="91" r="25" fill="none" stroke="#b38b28" stroke-width="8"/><path d="M106 91 H185 M155 91 V116 M174 91 V108" stroke="#b38b28" stroke-width="8" stroke-linecap="round"/>',
        "phone": '<rect x="83" y="34" width="74" height="122" rx="12" fill="#2f3b45" stroke="#111a20" stroke-width="5"/><rect x="94" y="51" width="52" height="82" rx="5" fill="#9ed6e0"/><circle cx="120" cy="144" r="5" fill="#d9e0e3"/>',
        "car": '<path d="M54 105 L70 73 H151 L176 105 Z" fill="#df6b55" stroke="#663128" stroke-width="5"/><rect x="45" y="100" width="150" height="35" rx="10" fill="#df6b55" stroke="#663128" stroke-width="5"/><circle cx="79" cy="137" r="14" fill="#333"/><circle cx="163" cy="137" r="14" fill="#333"/>',
        "bus": '<rect x="42" y="54" width="156" height="81" rx="12" fill="#f3c84b" stroke="#6f5a24" stroke-width="5"/><rect x="58" y="70" width="34" height="28" fill="#d7edf5"/><rect x="101" y="70" width="34" height="28" fill="#d7edf5"/><rect x="144" y="70" width="34" height="28" fill="#d7edf5"/><circle cx="77" cy="138" r="12"/><circle cx="162" cy="138" r="12"/>',
        "bicycle": '<circle cx="78" cy="124" r="29" fill="none" stroke="#2d4f60" stroke-width="6"/><circle cx="164" cy="124" r="29" fill="none" stroke="#2d4f60" stroke-width="6"/><path d="M78 124 L109 83 L132 124 H78 L116 124 L164 124 M109 83 H141 M109 83 L101 68" stroke="#2d4f60" stroke-width="6" fill="none" stroke-linecap="round" stroke-linejoin="round"/>',
        "boat": '<path d="M53 111 H190 L169 145 H78Z" fill="#8fb7d6" stroke="#42586e" stroke-width="5"/><path d="M112 111 V45 L167 111Z" fill="#f0d37e" stroke="#806b38" stroke-width="5"/><path d="M112 55 L72 111 H112Z" fill="#ffffff" stroke="#806b38" stroke-width="5"/>',
        "train": '<rect x="53" y="55" width="134" height="76" rx="12" fill="#7ab2dc" stroke="#36566e" stroke-width="5"/><rect x="70" y="70" width="31" height="29" fill="#e4f3fa"/><rect x="113" y="70" width="31" height="29" fill="#e4f3fa"/><circle cx="83" cy="135" r="11"/><circle cx="157" cy="135" r="11"/><path d="M55 153 H186" stroke="#36566e" stroke-width="6"/>',
        "airplane": '<path d="M35 94 L202 54 C214 51 221 67 210 74 L149 112 L163 150 L143 156 L119 126 L70 145 L58 133 L96 112 L58 107Z" fill="#d6dde6" stroke="#596675" stroke-width="5" stroke-linejoin="round"/>',
        "house": '<path d="M53 91 L120 37 L188 91" fill="none" stroke="#754634" stroke-width="8" stroke-linecap="round" stroke-linejoin="round"/><rect x="70" y="91" width="101" height="61" fill="#efd2a4" stroke="#754634" stroke-width="5"/><rect x="111" y="113" width="24" height="39" fill="#8d5a3c"/>',
        "door": '<rect x="82" y="38" width="78" height="118" rx="5" fill="#a97045" stroke="#5d371f" stroke-width="6"/><circle cx="143" cy="99" r="5" fill="#f0cf6a"/><path d="M72 157 H170" stroke="#5d371f" stroke-width="6"/>',
        "hat": '<path d="M78 96 C83 47 157 47 162 96 Z" fill="#6e87a8" stroke="#33465f" stroke-width="5"/><ellipse cx="120" cy="111" rx="78" ry="19" fill="#6e87a8" stroke="#33465f" stroke-width="5"/><path d="M85 93 H155" stroke="#e5c35c" stroke-width="7"/>',
        "shoe": '<path d="M57 109 C83 111 96 86 116 68 C130 84 151 99 185 103 C199 105 202 131 183 136 H62 C45 136 43 112 57 109Z" fill="#70533d" stroke="#34251b" stroke-width="5"/><path d="M106 93 H148" stroke="#f3e8d0" stroke-width="5" stroke-linecap="round"/>',
        "cake": '<rect x="64" y="84" width="112" height="55" rx="8" fill="#f4b6c2" stroke="#8a4a55" stroke-width="5"/><path d="M64 101 C81 115 95 87 112 101 C130 115 143 87 176 101" fill="#fff4f7" stroke="#8a4a55" stroke-width="4"/><path d="M102 84 V57 M120 84 V50 M138 84 V57" stroke="#d28b2f" stroke-width="5"/><circle cx="120" cy="47" r="6" fill="#f0c94a"/>',
        "pizza": '<path d="M67 42 L184 89 L88 146Z" fill="#f0c36a" stroke="#8b5f2c" stroke-width="5" stroke-linejoin="round"/><path d="M67 42 C104 27 155 42 184 89" stroke="#b75a3a" stroke-width="10" fill="none"/><g fill="#c9473c"><circle cx="111" cy="82" r="8"/><circle cx="139" cy="96" r="8"/><circle cx="104" cy="119" r="8"/></g>',
        "ice_cream": '<path d="M93 89 L120 154 L148 89Z" fill="#d79a55" stroke="#80562e" stroke-width="5"/><circle cx="120" cy="75" r="31" fill="#f3a7c3" stroke="#8b5267" stroke-width="5"/><circle cx="97" cy="88" r="24" fill="#f6d7a8" stroke="#8b5267" stroke-width="4"/><circle cx="145" cy="88" r="24" fill="#b9dfc2" stroke="#8b5267" stroke-width="4"/>',
        "toothbrush": '<path d="M65 125 L164 62" stroke="#4f9ec4" stroke-width="14" stroke-linecap="round"/><rect x="153" y="42" width="39" height="34" rx="6" fill="#ffffff" stroke="#49708a" stroke-width="4"/><path d="M160 46 V71 M169 46 V71 M178 46 V71" stroke="#9fcfe0" stroke-width="4"/>',
        "guitar": '<ellipse cx="102" cy="109" rx="34" ry="43" fill="#bf7a3a" stroke="#5e371c" stroke-width="5"/><ellipse cx="137" cy="86" rx="25" ry="32" fill="#bf7a3a" stroke="#5e371c" stroke-width="5"/><circle cx="119" cy="101" r="13" fill="#4a2b18"/><path d="M143 70 L189 28" stroke="#5e371c" stroke-width="10" stroke-linecap="round"/><path d="M107 102 L177 39" stroke="#2d1a0e" stroke-width="3"/>',
        "ball": '<circle cx="120" cy="91" r="50" fill="#ffffff" stroke="#303840" stroke-width="5"/><path d="M120 41 C100 64 100 119 120 141 M120 41 C140 64 140 119 120 141 M73 91 H167" stroke="#303840" stroke-width="5" fill="none"/>',
        "kite": '<polygon points="120,31 174,88 120,146 66,88" fill="#7fc7d9" stroke="#2e6775" stroke-width="5"/><path d="M120 31 V146 M66 88 H174 M120 146 C111 164 94 153 88 169" stroke="#2e6775" stroke-width="4" fill="none"/><path d="M86 169 L99 161 M86 169 L98 177" stroke="#c06b42" stroke-width="4"/>',
        "heart": '<path d="M120 145 C82 112 56 91 64 62 C70 39 99 34 120 59 C141 34 170 39 176 62 C184 91 158 112 120 145Z" fill="#df5b78" stroke="#86324a" stroke-width="5"/>',
        "table": '<rect x="48" y="74" width="144" height="24" rx="5" fill="#b57945" stroke="#5f3b22" stroke-width="5"/><path d="M70 98 V151 M170 98 V151 M104 98 L92 151 M136 98 L148 151" stroke="#5f3b22" stroke-width="7" stroke-linecap="round"/>',
        "lamp": '<path d="M93 58 H147 L162 96 H78Z" fill="#f0d37e" stroke="#7c6532" stroke-width="5"/><path d="M120 96 V139" stroke="#4c5964" stroke-width="8" stroke-linecap="round"/><path d="M91 148 H149" stroke="#4c5964" stroke-width="8" stroke-linecap="round"/><circle cx="120" cy="43" r="9" fill="#f9e78a"/>',
        "spoon": '<ellipse cx="91" cy="67" rx="23" ry="32" fill="#dce6ee" stroke="#596b78" stroke-width="5"/><path d="M105 93 L160 149" stroke="#596b78" stroke-width="11" stroke-linecap="round"/>',
        "fork": '<path d="M93 36 V92 M111 36 V92 M129 36 V92 M91 92 H131" stroke="#596b78" stroke-width="7" stroke-linecap="round"/><path d="M111 92 V151" stroke="#596b78" stroke-width="12" stroke-linecap="round"/>',
        "bottle": '<path d="M102 45 H138 V72 C153 82 159 96 159 119 V151 H81 V119 C81 96 87 82 102 72Z" fill="#88d0df" stroke="#3c6672" stroke-width="5"/><rect x="101" y="28" width="38" height="22" rx="4" fill="#5ca8bd" stroke="#3c6672" stroke-width="5"/><path d="M91 109 H149" stroke="#ffffff" stroke-width="7" opacity=".75"/>',
        "backpack": '<rect x="73" y="62" width="94" height="89" rx="18" fill="#6aa4d8" stroke="#2f5575" stroke-width="5"/><path d="M92 62 C95 34 145 34 148 62 M73 100 C54 103 54 135 73 138 M167 100 C186 103 186 135 167 138" fill="none" stroke="#2f5575" stroke-width="6" stroke-linecap="round"/><rect x="94" y="102" width="52" height="34" rx="7" fill="#f2d680" stroke="#7f6530" stroke-width="4"/>',
        "scissors": '<circle cx="82" cy="123" r="18" fill="none" stroke="#4c5964" stroke-width="6"/><circle cx="119" cy="123" r="18" fill="none" stroke="#4c5964" stroke-width="6"/><path d="M101 111 L172 48 M101 135 L172 158" stroke="#4c5964" stroke-width="7" stroke-linecap="round"/><path d="M107 119 L151 78 M107 129 L151 128" stroke="#b9c5cf" stroke-width="6" stroke-linecap="round"/>',
        "pencil": '<path d="M57 139 L153 43 L179 69 L83 165Z" fill="#f2c34e" stroke="#7b5a1e" stroke-width="5"/><path d="M153 43 L176 20 L203 47 L179 69Z" fill="#ef8f8f" stroke="#7b5a1e" stroke-width="5"/><path d="M57 139 L45 177 L83 165Z" fill="#f4d6a5" stroke="#7b5a1e" stroke-width="5"/><path d="M45 177 L61 161" stroke="#2f3033" stroke-width="6"/>',
        "camera": '<rect x="58" y="67" width="124" height="78" rx="12" fill="#536675" stroke="#26333d" stroke-width="5"/><rect x="82" y="50" width="42" height="21" rx="5" fill="#536675" stroke="#26333d" stroke-width="5"/><circle cx="122" cy="106" r="27" fill="#d8edf5" stroke="#26333d" stroke-width="6"/><circle cx="122" cy="106" r="12" fill="#3d6f8a"/><circle cx="166" cy="82" r="6" fill="#f0c94a"/>',
        "television": '<rect x="45" y="48" width="150" height="91" rx="10" fill="#2f3b45" stroke="#111a20" stroke-width="5"/><rect x="58" y="61" width="124" height="65" rx="5" fill="#9ed6e0"/><path d="M120 139 V157 M84 157 H156" stroke="#2f3b45" stroke-width="7" stroke-linecap="round"/>',
        "computer": '<rect x="55" y="44" width="130" height="80" rx="8" fill="#dce8ee" stroke="#3f5968" stroke-width="5"/><rect x="69" y="58" width="102" height="51" rx="4" fill="#8ecae6"/><path d="M120 124 V143 M80 151 H160" stroke="#3f5968" stroke-width="7" stroke-linecap="round"/><rect x="64" y="156" width="112" height="14" rx="5" fill="#dce8ee" stroke="#3f5968" stroke-width="4"/>',
        "shirt": '<path d="M82 55 L105 43 H135 L158 55 L184 82 L161 106 L151 94 V154 H89 V94 L79 106 L56 82Z" fill="#78b9e6" stroke="#2f5575" stroke-width="5" stroke-linejoin="round"/><path d="M105 43 C110 58 130 58 135 43" stroke="#2f5575" stroke-width="4" fill="none"/>',
        "pants": '<path d="M83 42 H157 L150 157 H122 L120 94 L118 157 H90Z" fill="#5f83bd" stroke="#2d456c" stroke-width="5" stroke-linejoin="round"/><path d="M83 65 H157 M120 64 V95" stroke="#2d456c" stroke-width="4"/>',
        "sock": '<path d="M94 39 H139 V111 C154 111 172 122 174 139 C160 150 117 150 99 140 C92 136 94 125 94 113Z" fill="#f5f0e8" stroke="#66717a" stroke-width="5"/><path d="M96 58 H138" stroke="#e87373" stroke-width="8"/>',
        "glasses": '<circle cx="88" cy="94" r="30" fill="none" stroke="#2f3b45" stroke-width="7"/><circle cx="152" cy="94" r="30" fill="none" stroke="#2f3b45" stroke-width="7"/><path d="M118 94 H122 M58 88 L31 74 M182 88 L209 74" stroke="#2f3b45" stroke-width="6" stroke-linecap="round"/>',
        "candle": '<rect x="96" y="73" width="48" height="84" rx="8" fill="#f8e8b0" stroke="#8a6f32" stroke-width="5"/><path d="M120 74 C100 53 121 38 120 24 C139 43 146 58 120 74Z" fill="#f59f3a" stroke="#8a4a22" stroke-width="4"/><path d="M120 74 V91" stroke="#5a4320" stroke-width="4"/>',
        "broom": '<path d="M76 148 L162 36" stroke="#7c5630" stroke-width="9" stroke-linecap="round"/><path d="M61 137 L99 157 L82 174 L45 156Z" fill="#d6a858" stroke="#7c5630" stroke-width="5"/><path d="M58 147 L92 164 M70 136 L103 153" stroke="#7c5630" stroke-width="4"/>',
        "bucket": '<path d="M70 74 H170 L158 154 H82Z" fill="#7fc7d9" stroke="#2e6775" stroke-width="5"/><path d="M80 77 C85 38 155 38 160 77" fill="none" stroke="#2e6775" stroke-width="6"/><path d="M82 104 H158" stroke="#ffffff" stroke-width="7" opacity=".65"/>',
        "ladder": '<path d="M83 38 L65 157 M157 38 L175 157" stroke="#8b5a35" stroke-width="8" stroke-linecap="round"/><path d="M91 66 H149 M85 94 H155 M79 123 H161 M72 151 H168" stroke="#8b5a35" stroke-width="7" stroke-linecap="round"/>',
        "bridge": '<path d="M40 126 C78 72 162 72 200 126" fill="none" stroke="#6a7d8f" stroke-width="10" stroke-linecap="round"/><path d="M45 126 H195 M72 126 V151 M120 93 V151 M168 126 V151" stroke="#6a7d8f" stroke-width="7" stroke-linecap="round"/><path d="M37 154 H203" stroke="#7fc7d9" stroke-width="8" stroke-linecap="round"/>',
    }
    return _dg._wrap_svg(common.get(word_id, common["heart"]))


def _wrong_word(answer: DrawingGuessWord) -> DrawingGuessWord:
    from . import drawing_guess as _dg
    same_category = [word for word in _dg.WORDS if word.category == answer.category and word.id != answer.id]
    pool = same_category or [word for word in _dg.WORDS if word.id != answer.id]
    return _dg.random.choice(pool)


def _drawing_with_review_pending(drawing: dict[str, Any], pending: bool) -> dict[str, Any]:
    public_drawing = dict(drawing)
    public_drawing["review_pending"] = bool(pending)
    return public_drawing


def _cache_ai_drawing_review_result(
    session: dict[str, Any],
    *,
    drawing: dict[str, Any],
    status: str,
    accepted: bool,
    corrected: bool,
    unavailable: bool,
    reason: str,
    confidence: float | None = None,
) -> dict[str, Any] | None:
    from . import drawing_guess as _dg
    record = session.get(_dg._AI_DRAWING_REVIEW_KEY)
    if not isinstance(record, dict) or record.get("round_id") != session.get("round_id"):
        return None
    public_review: dict[str, Any] = {
        "status": str(status),
        "accepted": bool(accepted),
        "corrected": bool(corrected),
        "unavailable": bool(unavailable),
        "reason": str(reason),
    }
    if confidence is not None:
        public_review["confidence"] = round(max(0.0, min(1.0, float(confidence))), 3)
    result = {
        "drawing": _dg._drawing_with_review_pending(drawing, False),
        "review": public_review,
    }
    record["pending"] = False
    record["status"] = str(status)
    record["result"] = result
    return result


def _adopt_pending_ai_drawing_review(session: dict[str, Any], *, reason: str) -> bool:
    from . import drawing_guess as _dg
    record = session.get(_dg._AI_DRAWING_REVIEW_KEY)
    if (
        not isinstance(record, dict)
        or record.get("round_id") != session.get("round_id")
        or not record.get("pending")
    ):
        return False
    drawing = record.get("drawing")
    if not isinstance(drawing, dict):
        record["pending"] = False
        record["status"] = "unavailable"
        return False
    _dg._cache_ai_drawing_review_result(
        session,
        drawing=drawing,
        status="draft_adopted",
        accepted=False,
        corrected=False,
        unavailable=True,
        reason=reason,
    )
    return True


def _ai_drawing_review_response(
    session: dict[str, Any],
    locale: str,
    result: dict[str, Any],
) -> dict[str, Any]:
    from . import drawing_guess as _dg
    record = session.get(_dg._AI_DRAWING_REVIEW_KEY)
    return {
        "ok": True,
        "kind": "ai_drawing_review",
        "phase": session.get("phase"),
        "review_pending": False,
        "drawing": result.get("drawing"),
        "review": result.get("review"),
        "guess_seconds": _dg.ROUND_GUESS_SECONDS,
        "message": str(record.get("message") or "") if isinstance(record, dict) else "",
        "message_source": str(record.get("message_source") or "") if isinstance(record, dict) else "",
        "state": _dg._public_round_state(session, locale),
    }
