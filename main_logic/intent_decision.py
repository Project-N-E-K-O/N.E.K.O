"""Bounded background intent selection. No tool registration or state mutation."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Callable

from config.prompts.prompts_role_intent import (
    ACTION_QUESTION,
    SKIP,
    SOURCE_QUESTION,
    SOURCES,
    role_intent_data,
    role_intent_prompt,
)
from main_logic.role_runtime.intent import source_allowed
from utils.decision_client import ChoiceQuestion, DecisionClient, routing
from utils.free_route import free_route_region

logger = logging.getLogger(__name__)
TIMEOUT_SECONDS = 8.0
_MIN_SECOND_REQUEST_SECONDS = 1.0
MAX_OPTIONS = 32
MIN_CONFIDENCE = 0.8
_FREE_BACKOFF_SECONDS = 300
_free_retry_at: dict[str, float] = {}


def _compact(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _descriptions(values, limit):
    return type(values) is dict and len(values) <= limit and all(
        type(key) is str and 0 < len(key) <= 64 and key.strip()
        and type(desc) is str and 0 < len(desc) <= 256 and desc.strip()
        for key, desc in values.items()
    )


def valid_inputs(text, options, context, slots) -> bool:
    """Check one domain or the combined offer without truncating words or dropping options."""
    return bool(
        type(text) is str and 0 < len(text) <= 500 and text.strip()
        and type(context) is str and len(context) <= 512
        and _descriptions(options, MAX_OPTIONS) and options and not SKIP.keys() & options.keys()
        and type(slots) is dict and slots.keys() <= options.keys()
        and all(_descriptions(fields, 8) for fields in slots.values())
        and len(_compact([options, slots])) <= 8192
    )


def _confident(value):
    return type(value) in (float, int) and MIN_CONFIDENCE <= value <= 1.0


def _native_selection(answers, options):
    selected = {}
    confidence = 1.0
    for name, choices in (("action", options), ("source", SOURCES)):
        answer = answers.get(name)
        key = getattr(answer, "value", None)
        if type(key) is not str or key not in choices or key in SKIP:
            return None
        score = (answer.probabilities or {}).get(key)
        if score is None:
            score = answer.confidence
        if not _confident(score):
            return None
        selected[name] = key
        confidence = min(confidence, score)
    return {**selected, "confidence": confidence, "args": {}}


def _parse(raw, options, slots, selected):
    if type(raw) is not str or not raw or len(raw) > 4096:
        return None
    content = raw.strip()
    if content.startswith("```json") and content.endswith("```"):
        content = content[7:-3].strip()
    result = json.loads(content)
    if type(result) is not dict or result.keys() != {"action", "source", "confidence", "args"}:
        return None
    action, args = result["action"], result["args"]
    if (type(action) is not str or action not in options or result["source"] not in ("request", "context")
            or not _confident(result["confidence"]) or type(args) is not dict
            or not args.keys() <= slots.get(action, {}).keys()):
        return None
    if any(type(v) not in (str, int, bool) or (type(v) is str and len(v) > 500) for v in args.values()):
        return None
    if selected:
        # Extraction cannot promote a contextual suggestion to a user request.
        if any(result[key] != selected[key] for key in ("action", "source")):
            return None
        result["confidence"] = min(result["confidence"], selected["confidence"])
    return result


def _service_failure(exc):
    from httpx import HTTPStatusError, TransportError
    from openai import APIConnectionError, APIStatusError

    return isinstance(exc, (TimeoutError, TransportError, HTTPStatusError, APIConnectionError, APIStatusError))


def _output_limit(text, slots, selected):
    # Only an available literal passage can require copying a long part of the input.
    if (len(text) <= 64 or "fragment" not in slots.get("bookmark_save", {})
            or (selected and selected["action"] != "bookmark_save")):
        return 256
    return min(1536, max(256, len(_compact(text).encode("utf-8")) + 128))


async def _recognize(manager, state, options, slots, selected, language, can_prepare, admit):
    from utils.llm_client import HumanMessage, SystemMessage
    from utils.llm_client.warm_pool import get_warm_chat_llm
    from utils.token_tracker.call_context import llm_call_context

    cfg = await manager.aget_model_api_config("recognition")
    if not can_prepare():
        return None
    if not cfg or not cfg.get("model") or (not cfg.get("api_key") and cfg.get("provider_type") != "chatgpt"):
        return None
    # This opt-in JSON prompt is independent of the native/rehost rollout.
    # A rejected template must not be retried on each new user message.
    free = str(cfg.get("api_protocol") or "").strip().lower() == routing.FREE_TIER_DIALECT
    route = (free_route_region(True, cfg.get("base_url")) or "other") if free else None
    if route and time.monotonic() < _free_retry_at.get(route, 0.0):
        return None
    output_limit = _output_limit(state["message"], slots, selected)
    if selected:
        key = selected["action"]
        state = dict(state, action=key, source=selected["source"], description=options[key], slots=slots[key])
    else:
        state = dict(state, options=options, slots=slots)
    messages = [
        SystemMessage(content=role_intent_prompt(language)),
        HumanMessage(content=role_intent_data(_compact(state))),
    ]
    llm = await get_warm_chat_llm(
        cfg["model"], cfg.get("base_url"), cfg.get("api_key"),
        provider_type=cfg.get("provider_type"), api_protocol=cfg.get("api_protocol"), max_retries=0,
    )
    if not admit():
        return None
    try:
        with llm_call_context("role_intent"):
            response = await llm.ainvoke(  # noqa: LLM_INPUT_BUDGET  # Bounded state, turn and option schema.
                messages, max_completion_tokens=output_limit, timeout=TIMEOUT_SECONDS,
            )
    except Exception as exc:
        if route and _service_failure(exc):
            _free_retry_at[route] = time.monotonic() + _FREE_BACKOFF_SECONDS
            logger.info("Role intent unavailable on %s, backing off for %d s", route, _FREE_BACKOFF_SECONDS)
        raise
    # A delivered but unusable answer belongs to this turn alone.
    metadata = getattr(response, "response_metadata", None) or {}
    if metadata.get("finish_reason") in ("length", "max_tokens") or getattr(response, "tool_calls", None):
        return None
    return _parse(response.content, options, slots, selected)


async def decide(
    text: str, *, options: dict[str, str], context: str, current: Callable[[], bool],
    ui_language: str | None = None, slots: dict[str, dict[str, str]] | None = None,
    reserve: Callable[[], bool] | None = None,
    available: Callable[[], bool] | None = None,
) -> dict | None:
    """Ask once for a choice, then only if needed for free-form arguments.

    The host owns the live role, switch, deadline and per-request admission.
    Only reserve spends a slot. Check availability before preparing clients.
    A configured client records its usage once. No result commits an action.
    """
    from utils.config_manager import get_config_manager

    slots = {} if slots is None else slots
    if not valid_inputs(text, options, context, slots):
        return None

    def can_prepare():
        return current() and (available is None or available())

    def admit():
        return can_prepare() and (reserve is None or reserve())

    try:
        async with asyncio.timeout(TIMEOUT_SECONDS) as deadline:
            if not can_prepare():
                return None
            manager = get_config_manager()
            try:
                decision = await manager.aget_model_api_config("decision")
            except Exception:
                decision = None
            state = {"context": context, "message": text}
            selected = None
            # A rehost sends one request per question and only supports A-Z.
            # Use the site's single JSON call when native selection is unavailable.
            tried_native = routing.site_question_would_send(
                routing.SITE_ROLE_INTENT, decision_config=decision, chat_config=None, rehost=False,
            )
            if tried_native:
                questions = {
                    "action": ChoiceQuestion(ACTION_QUESTION, {**options, **SKIP}),
                    "source": ChoiceQuestion(SOURCE_QUESTION, SOURCES),
                }
                if not admit():
                    return None
                try:
                    response = await DecisionClient(config_manager=manager).decide(
                        state=_compact(state), questions=questions, config=decision,
                        timeout=TIMEOUT_SECONDS, allow_fallback=False,
                        respect_cooldown=True, call_type="role_intent",
                    )
                except Exception:
                    response = None
                if not current():
                    return None
                if response is not None:
                    # A weak or ambiguous native answer is a decision to abstain.
                    selected = _native_selection(response.answers, options)
                    if not selected or not slots.get(selected["action"]):
                        return selected
                    if not source_allowed(selected["action"], selected["source"]):
                        return None

            # A slow decision or pooled-client setup can leave too little time
            # for a second request. Check again just before spending its slot.
            def enough_time():
                remaining = deadline.when() - asyncio.get_running_loop().time()
                return remaining >= _MIN_SECOND_REQUEST_SECONDS if tried_native else remaining > 0

            def can_recognize():
                return enough_time() and can_prepare()

            if not can_recognize():
                return None
            result = await _recognize(
                manager, state, options, slots, selected, ui_language, can_recognize, lambda: enough_time() and admit(),
            )
            return result if current() else None
    except Exception as exc:
        # A provider error can contain user input. Only record its type.
        logger.debug("Role intent unavailable (%s)", type(exc).__name__)
        return None
