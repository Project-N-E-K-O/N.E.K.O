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

"""Passive-guard decisions and bounded fallback for the soccer route."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any, Dict

from config.prompts.prompts_soccer import (
    get_soccer_passive_guard_system_prompt,
    get_soccer_passive_guard_user_prompt,
)

from ..common import _normalize_short_text, _strip_json_fence
from ..context import _build_game_context_prompt_payload, _game_context_recent_dialogues

_PASSIVE_GUARD_ACTIONS = {
    "observe_more",
    "cancel_candidate",
    "send_rescue_hint",
    "prepare_exit_prompt",
}


_PASSIVE_GUARD_EXIT_TYPES = {"none", "surrender", "rest"}


def _passive_guard_stage_number(stage: Any) -> int:
    try:
        return int(stage)
    except Exception:
        return 0


def _normalize_passive_guard_result(value: Any, *, stage: Any, prompt_type: str) -> Dict[str, Any]:
    if not isinstance(value, dict):
        value = {}
    stage_num = _passive_guard_stage_number(stage)
    prompt_type = prompt_type if prompt_type in {"surrender", "rest"} else "surrender"

    action = str(value.get("recommendedAction") or "").strip()
    if action not in _PASSIVE_GUARD_ACTIONS:
        action = "observe_more"

    exit_type = str(value.get("exitPromptType") or "").strip()
    if exit_type not in _PASSIVE_GUARD_EXIT_TYPES:
        exit_type = "none"

    classification = _normalize_short_text(value.get("classification"), max_chars=40) or "inconclusive"
    if str(stage) in {"user_soothing", "user_recovery"} and classification in {"soothed", "recovered"}:
        action = "cancel_candidate"
        exit_type = "none"

    if action == "prepare_exit_prompt":
        if stage_num < 8:
            action = "observe_more"
            exit_type = "none"
        elif prompt_type == "rest":
            exit_type = "rest"
        else:
            exit_type = "surrender"
    else:
        exit_type = "none"

    try:
        confidence = float(value.get("confidence", 0.0))
    except Exception:
        confidence = 0.0
    confidence = max(0.0, min(1.0, confidence))

    evidence = value.get("evidenceTags")
    if not isinstance(evidence, list):
        evidence = []
    evidence_tags = [_normalize_short_text(item, max_chars=40) for item in evidence[:8]]
    evidence_tags = [item for item in evidence_tags if item]

    return {
        "ok": True,
        "classification": classification,
        "confidence": confidence,
        "recommendedAction": action,
        "exitPromptType": exit_type,
        "evidenceTags": evidence_tags,
        "counterAction": _normalize_short_text(value.get("counterAction"), max_chars=80),
        "reasonForDebug": _normalize_short_text(value.get("reasonForDebug"), max_chars=160),
    }


async def _run_soccer_passive_guard_ai(
    data: Dict[str, Any],
    *,
    route_state: dict | None,
    char_info: dict,
    language: str | None,
    decide_fn: Callable[..., Awaitable[dict | None]],
    log: logging.Logger,
    monotonic: Callable[[], float],
) -> Dict[str, Any]:
    stage = data.get("stage")
    prompt_type = str(data.get("promptType") or "surrender").strip()

    context_payload = _build_game_context_prompt_payload(route_state)
    recent_dialogues = []
    if isinstance(route_state, dict):
        recent_dialogues = _game_context_recent_dialogues(route_state, keep_count=15)

    payload = {
        "staticRules": {
            "schemaVersion": 1,
            "stageLessThan8CannotOpenPrompt": True,
            "ordinaryExitType": "surrender",
            "withdrawnExitType": "rest",
            "teachingNeverUsesPrompt": True,
        },
        "preGameContext": data.get("preGameContext") or (route_state or {}).get("preGameContext"),
        "contextSummaryAndSignals": context_payload,
        "recentDialogues": recent_dialogues,
        "currentState": data.get("currentState"),
        "passiveGuardState": data.get("passiveGuardState"),
        "stage": stage,
        "trigger": data.get("trigger"),
        "promptType": prompt_type,
    }
    if data.get("userSpeech"):
        # Only the sidecar sees this input; logs below intentionally do not print it.
        payload["userSpeech"] = _normalize_short_text(data.get("userSpeech"), max_chars=240)

    # A decision model (or a rehost on a chat model with token probabilities)
    # first, by vendor; any miss falls back to the chat prompt below.

    decision_started = monotonic()
    try:
        decided = await decide_fn(data, route_state, chat_config=char_info, language=language)
    except Exception as exc:
        log.info("🎮 PassiveGuard decision skipped: %s", type(exc).__name__)
        decided = None
    if decided is not None:
        normalized = _normalize_passive_guard_result(decided, stage=stage, prompt_type=prompt_type)
        log.info(
            "🎮 PassiveGuard 判定(决策): stage=%s prompt_type=%s action=%s exit=%s classification=%s",
            stage,
            prompt_type,
            normalized["recommendedAction"],
            normalized["exitPromptType"],
            normalized["classification"],
        )
        return normalized

    prompt_payload = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))

    from utils.file_utils import robust_json_loads
    from utils.llm_client import HumanMessage, SystemMessage, create_chat_llm_async
    from utils.token_tracker import set_call_type

    set_call_type("game_passive_guard")
    llm = await create_chat_llm_async(
        char_info["model"],
        char_info["base_url"],
        char_info["api_key"],
        provider_type=char_info.get("provider_type"),
        api_protocol=char_info.get("api_protocol"),
        max_completion_tokens=500,
        timeout=6,
    )
    async with llm:
        result = await asyncio.wait_for(
            llm.ainvoke(
                [  # noqa: LLM_INPUT_BUDGET  # Soccer passive-guard input is bounded by compact context, capped recent dialogues, and short user speech.
                    SystemMessage(content=get_soccer_passive_guard_system_prompt(language)),
                    HumanMessage(
                        content=get_soccer_passive_guard_user_prompt(language).format(payload=prompt_payload)
                    ),
                ]
            ),
            # What is left of the time the chat alone had: a decision question
            # that missed must not make the whole answer later than before.
            timeout=max(1.0, 6.5 - (monotonic() - decision_started)),
        )

    raw = _strip_json_fence(str(result.content or ""))
    parsed = robust_json_loads(raw)
    normalized = _normalize_passive_guard_result(parsed, stage=stage, prompt_type=prompt_type)
    log.info(
        "🎮 PassiveGuard 判定: stage=%s prompt_type=%s action=%s exit=%s classification=%s",
        stage,
        prompt_type,
        normalized["recommendedAction"],
        normalized["exitPromptType"],
        normalized["classification"],
    )
    return normalized
