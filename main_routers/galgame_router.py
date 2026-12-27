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

"""
GalGame Router

POST /api/galgame/options — generate three reply candidates (A serious,
B affectionate, C imaginative) for the player given recent dialogue. The
React chat window calls this after each completed neko turn when the
GalGame mode toggle is on.

URL convention: routes declared WITHOUT trailing slash. See the project
``check_api_trailing_slash`` script for enforcement.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from config.api_profiles import DEFAULT_ASSIST_API_PROFILES
from config.prompts.prompts_galgame import (
    GALGAME_DEFAULT_CHARACTER_PLACEHOLDER,
    GALGAME_DEFAULT_MASTER_PLACEHOLDER,
    GALGAME_OPTION_LABELS,
    get_galgame_fallback_options,
    get_galgame_dialogue_footer,
    get_galgame_dialogue_header,
    get_galgame_option_generation_prompt,
    normalize_galgame_locale,
)
from config.prompts.prompts_sys import _loc
from config.providers import normalize_api_dialect
from utils.file_utils import robust_json_loads
from utils.free_route import is_direct_free_text_route
from utils.language_utils import detect_prompt_language
from utils.llm_client import HumanMessage, SystemMessage, create_chat_llm_async
from utils.logger_config import get_module_logger
from utils.token_tracker import set_call_type

from .shared_state import get_config_manager, get_session_manager

router = APIRouter(prefix="/api", tags=["galgame"])

logger = get_module_logger(__name__, "GalGame")

GALGAME_MAX_HISTORY = 8
GALGAME_MAX_TEXT_PER_TURN = 240
GALGAME_OPTION_MAX_TOKENS = 600
GALGAME_OPTION_TIMEOUT_SECONDS = 10.0

# Both regional free recognition endpoints accepted this schema. Other models
# and custom endpoints get the same prompt without additional API parameters.
_OPTION_RESPONSE_FORMAT = {
    "type": "json_schema",
    "json_schema": {
        "name": "reply_options",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {label: {"type": "string"} for label in GALGAME_OPTION_LABELS},
            "required": list(GALGAME_OPTION_LABELS),
            "additionalProperties": False,
        },
    },
}


def _resolve_language(text_sample: str, request_lang: str | None) -> str:
    """Pick the prompt-dict key for the prompt: a short code, or 'zh-TW'.

    Every dict in ``prompts_galgame`` is keyed by the eight core locales with a
    ``zh-TW`` row of its own, so the request language is resolved at FULL width
    (issue #2500 step 2). ``format='short'`` used to collapse Traditional into
    Simplified here, which left those rows unreachable.

    The detection branch cannot just be normalized the same way: ``detect_language``
    reports script families, so Traditional and Simplified both come back as 'zh'
    no matter what the user typed. ``detect_prompt_language`` is the pair that
    refines a Chinese detection with the caller's own locale, which is the only
    signal that separates the two.
    """
    if request_lang:
        try:
            return normalize_galgame_locale(request_lang)
        except Exception:
            # Bad language tag from the client — fall through to text-based detection.
            pass
    try:
        if text_sample.strip():
            # request_lang is unusable by the time we get here, so detect_prompt_language
            # falls back to the process-wide full locale for the Chinese refinement.
            return detect_prompt_language(text_sample, default='en', ui_language=request_lang)
    except Exception:
        # detect_language can choke on emoji-only / very short strings — default to en.
        pass
    return 'en'


def _coerce_messages(raw: Any) -> list[dict[str, str]]:
    if not isinstance(raw, list):
        return []
    # Walk the list back-to-front and stop as soon as we have GALGAME_MAX_HISTORY
    # accepted turns. Forward + slice would force O(n) work on adversarial /
    # buggy clients posting megabyte payloads at this boundary endpoint.
    collected: list[dict[str, str]] = []
    for item in reversed(raw):
        if len(collected) >= GALGAME_MAX_HISTORY:
            break
        if not isinstance(item, dict):
            continue
        role = item.get('role')
        text = item.get('text') if isinstance(item.get('text'), str) else item.get('content')
        if not isinstance(text, str):
            continue
        text = text.strip()
        if not text:
            continue
        if role not in ('assistant', 'user'):
            role = 'assistant' if item.get('isAssistant') else 'user'
        if len(text) > GALGAME_MAX_TEXT_PER_TURN:
            text = text[:GALGAME_MAX_TEXT_PER_TURN].rstrip() + '…'
        collected.append({'role': role, 'text': text})
    collected.reverse()
    return collected


def _format_dialogue(
    messages: list[dict[str, str]],
    character_name: str,
    master_name: str,
) -> str:
    name_for = {'assistant': character_name, 'user': master_name}
    return "\n".join(f"{name_for[msg['role']]}: {msg['text']}" for msg in messages)


def _strip_code_fence(text: str) -> str:
    match = re.search(r"```(?:json)?\s*(.+?)\s*```", text, flags=re.S)
    if match:
        return match.group(1).strip()
    return text.strip()


def _print_galgame_output(content: str, cleaned: str, missing: list[str]) -> None:
    """Opt-in local inspection only. Never send generated dialogue to the logger."""
    if os.environ.get('NEKO_DEBUG_GALGAME') != '1':
        return
    try:
        # Redirected stdout can persist in container or launcher logs.
        console = sys.stdout
        if console is None or not getattr(console, 'isatty', lambda: False)():
            return
        # robust_json_loads reports positions after its repairs. Diagnose the
        # untouched JSON candidate so the offset matches the displayed text.
        try:
            json.loads(cleaned)
            diagnosis = 'valid JSON'
        except json.JSONDecodeError as exc:
            diagnosis = f'{exc.msg} (line {exc.lineno}, column {exc.colno}, offset {exc.pos})'
        candidate = f' cleaned={cleaned!r}' if cleaned != content else ''
        print(
            f'[GalGame raw] missing={",".join(missing)} {diagnosis} content={content!r}{candidate}',
            file=console, flush=True,
        )
    except (OSError, ValueError, RecursionError):
        pass  # A closed console or malformed output must not affect the response.


def _take_label_map(obj: Any) -> dict[str, str]:
    """Pull canonical A/B/C label→text entries out of a dict, if any."""
    if not isinstance(obj, dict):
        return {}
    collected: dict[str, str] = {}
    for label in GALGAME_OPTION_LABELS:
        # Accept both upper and lower-case keys ("a"/"A").
        value = obj.get(label)
        if not isinstance(value, str):
            value = obj.get(label.lower())
        if isinstance(value, str) and value.strip():
            collected[label] = value.strip()
    return collected


def _normalize_options(parsed: Any) -> dict[str, str]:
    """Best-effort parse: return whatever label→text mappings the model produced.

    Returns an empty dict if nothing salvageable, otherwise a 1-3 entry dict
    keyed by canonical labels (A/B/C). Callers fill missing labels from
    fallback rather than throwing the whole batch away — preserves any
    on-style replies the model did manage to generate.

    All recognised shapes are *merged*, not selected, so mixed payloads
    like ``{"A": "topA", "options": [{"label":"B","text":"..."}, ...]}``
    keep both the top-level label and the nested list candidates instead
    of one source silently shadowing the other. First write wins on
    same-label conflicts (top-level > nested-map > list).

    Accepted shapes:
      * ``{"A": "...", "B": "...", "C": "..."}`` (requested format)
      * ``{"options": {"A": "...", ...}}`` (nested label map)
      * ``{"options": [{"label": "A", "text": "..."}, ...]}`` (legacy list)
      * ``{"options": ["serious", "warm", "wild"]}`` (positional list)
      * Top-level list of either dict or string entries
      * Any mix of the above
    """
    by_label: dict[str, str] = {}

    # Shape 1: top-level dict carries A/B/C directly.
    by_label.update(_take_label_map(parsed))

    if isinstance(parsed, dict):
        candidates = parsed.get('options') or parsed.get('candidates') or parsed.get('replies')
    else:
        candidates = parsed

    # Shape 2: the inner container is itself a label map. Don't clobber any
    # top-level entry — first write wins.
    for label, text in _take_label_map(candidates).items():
        by_label.setdefault(label, text)

    # Shape 3/4/5: list of dict (with `label`) or string entries.
    if isinstance(candidates, list):
        leftover: list[str] = []
        for entry in candidates:
            if isinstance(entry, dict):
                text = entry.get('text') or entry.get('content') or entry.get('reply')
                label = entry.get('label')
            elif isinstance(entry, str):
                text = entry
                label = None
            else:
                continue
            if not isinstance(text, str):
                continue
            text = text.strip()
            if not text:
                continue
            normalized_label = str(label).strip().upper() if label else ''
            if normalized_label in GALGAME_OPTION_LABELS:
                # Recognised label. Take it only if no stronger source
                # (top-level / nested map / earlier list entry) already
                # provided this slot. Never push a labeled-but-duplicate
                # entry into leftover — the model intended this text for
                # one specific style, and reusing it as a positional fill
                # for a different label mis-attributes that style.
                if normalized_label not in by_label:
                    by_label[normalized_label] = text
                continue
            leftover.append(text)

        for label in GALGAME_OPTION_LABELS:
            if label in by_label or not leftover:
                continue
            by_label[label] = leftover.pop(0)

    return by_label


def _fallback_options(lang: str) -> list[dict[str, str]]:
    texts = get_galgame_fallback_options(lang)
    return [
        {'label': label, 'text': text}
        for label, text in zip(GALGAME_OPTION_LABELS, texts)
    ]


@router.post('/galgame/options')
async def generate_galgame_options(request: Request):
    """Generate three reply candidates for the player.

    Request body: {
        "messages": [{"role": "assistant"|"user", "text": "..."}],
        "language": "zh"|"en"|...,
        "lanlan_name": "...",
        "master_name": "..."
    }
    Returns: {"success": true, "options": [{"label":"A","text":"..."}, ...]}
    """
    try:
        data = await request.json()
    except Exception:
        return JSONResponse({"success": False, "error": "invalid_json"}, status_code=400)

    if not isinstance(data, dict):
        return JSONResponse({"success": False, "error": "invalid_payload"}, status_code=400)

    # Telemetry: galgame is a feature; counters track which features actually trigger and
    # how often. **Exclude** lanlan_name (user-defined character name: PII + high cardinality).
    try:
        from utils.instrument import counter as _instr_counter
        _instr_counter("feature_invoked", feature="galgame_options")
    except Exception:
        # Telemetry failure must not block galgame endpoints; continue silently without log spam.
        pass

    messages = _coerce_messages(data.get('messages'))
    if not messages or messages[-1]['role'] != 'assistant':
        return JSONResponse(
            {"success": False, "error": "no_assistant_turn"},
            status_code=400,
        )

    last_text = messages[-1]['text']
    lang = _resolve_language(last_text, data.get('language'))

    config_manager = get_config_manager()
    try:
        master_name_current, her_name_current, *_ = await config_manager.aget_character_data()
    except Exception:
        master_name_current, her_name_current = '', ''
    character_name = (data.get('lanlan_name') or her_name_current or '').strip() \
        or _loc(GALGAME_DEFAULT_CHARACTER_PLACEHOLDER, lang)
    master_name = (data.get('master_name') or master_name_current or '').strip() \
        or _loc(GALGAME_DEFAULT_MASTER_PLACEHOLDER, lang)

    # Defense in depth: while the game route owns the session (voice input redirected to game logic),
    # the React composer's galgame panel is not active, so generating options merely
    # wastes recognition-tier tokens. The frontend skips this request when the chat window is hidden (voice-only / proactive
    # paths); mirror core.py's voice-proactive _takeover_active guard here,
    # preventing broken / older clients from bypassing protection against wasted tokens.
    try:
        mgr = get_session_manager().get(character_name)
    except Exception:
        mgr = None
    if mgr is not None and getattr(mgr, "_takeover_active", False):
        logger.info("GalGame options skipped: session takeover active")
        return JSONResponse({
            "success": True,
            "options": _fallback_options(lang),
            "fallback": True,
            "reason": "session_takeover",
        })

    # The user is waiting on these options, so they use the small recognition model.
    model_config = await config_manager.aget_model_api_config('recognition') or {}
    api_key = (model_config.get('api_key') or '').strip()
    model = (model_config.get('model') or '').strip()
    base_url = (model_config.get('base_url') or '').strip()
    if not model or not base_url:
        logger.warning("Recognition model/base_url not configured; returning fallback options")
        return JSONResponse({
            "success": True,
            "options": _fallback_options(lang),
            "fallback": True,
        })

    system_prompt = get_galgame_option_generation_prompt(
        lang,
        character_name=character_name,
        master_name=master_name,
    )
    dialogue_block = "\n".join((
        get_galgame_dialogue_header(lang),
        _format_dialogue(messages, character_name, master_name),
        get_galgame_dialogue_footer(lang),
    ))

    invoke_kwargs = {}
    dialect = normalize_api_dialect(model_config.get("api_protocol"))
    provider_type = (model_config.get("provider_type") or "openai_compatible").strip().lower()
    if (
        provider_type == "openai_compatible"
        and model == DEFAULT_ASSIST_API_PROFILES["free"]["RECOGNITION_MODEL"]
        and is_direct_free_text_route(dialect == "free", base_url)
    ):
        invoke_kwargs["response_format"] = _OPTION_RESPONSE_FORMAT

    set_call_type("galgame_options")
    try:
        llm = await create_chat_llm_async(
            model,
            base_url,
            api_key,
            max_completion_tokens=GALGAME_OPTION_MAX_TOKENS,
            timeout=GALGAME_OPTION_TIMEOUT_SECONDS,
            provider_type=model_config.get('provider_type'),
            api_protocol=model_config.get('api_protocol'),
        )
        async with llm:
            result = await asyncio.wait_for(
                llm.ainvoke(
                    [SystemMessage(content=system_prompt), HumanMessage(content=dialogue_block)],
                    **invoke_kwargs,
                ),
                timeout=GALGAME_OPTION_TIMEOUT_SECONDS,
            )
    except asyncio.TimeoutError:
        logger.warning("GalGame option generation timed out")
        return JSONResponse({
            "success": True,
            "options": _fallback_options(lang),
            "fallback": True,
            "error": "timeout",
        })
    except Exception as exc:
        logger.warning("GalGame option generation failed: %s", type(exc).__name__)
        return JSONResponse({
            "success": True,
            "options": _fallback_options(lang),
            "fallback": True,
            "error": str(exc),
        })

    content = getattr(result, 'content', '') or ''
    raw_text = content.strip()
    cleaned = _strip_code_fence(raw_text)
    parsed_map: dict[str, str] = {}
    parse_error: str | None = None
    if cleaned:
        try:
            parsed = robust_json_loads(cleaned)
            parsed_map = _normalize_options(parsed)
        except Exception as exc:
            parse_error = type(exc).__name__

    if not parsed_map:
        _print_galgame_output(content, cleaned, list(GALGAME_OPTION_LABELS))
        logger.info(
            "GalGame model output unparseable, using fallback "
            "(parse_error=%s raw_len=%d)",
            parse_error, len(raw_text),
        )
        return JSONResponse({
            "success": True,
            "options": _fallback_options(lang),
            "fallback": True,
        })

    fallback_texts = get_galgame_fallback_options(lang)
    options: list[dict[str, str]] = []
    missing_labels: list[str] = []
    for label, fb_text in zip(GALGAME_OPTION_LABELS, fallback_texts):
        text = parsed_map.get(label)
        if text:
            options.append({'label': label, 'text': text})
        else:
            options.append({'label': label, 'text': fb_text})
            missing_labels.append(label)

    if missing_labels:
        _print_galgame_output(content, cleaned, missing_labels)
        logger.info(
            "GalGame partial parse: model returned %d/3 options; filled %s from fallback",
            3 - len(missing_labels), missing_labels,
        )
        return JSONResponse({
            "success": True,
            "options": options,
            "partial": True,
            "missing_labels": missing_labels,
        })

    return JSONResponse({"success": True, "options": options})
