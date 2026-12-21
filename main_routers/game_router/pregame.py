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

"""Pregame compatibility facade and SDK retry adapters."""

from __future__ import annotations

import json  # noqa: F401
from typing import Any  # noqa: F401
from urllib.parse import quote  # noqa: F401

from config.prompts._gender import prompt_character
from config.prompts.prompts_badminton import (  # noqa: F401
    get_badminton_pregame_context_formatter_labels,
    get_badminton_pregame_context_prompt,
)
from config.prompts.prompts_minigame_common import PREGAME_CONTEXT_INPUT_WATERMARK  # noqa: F401
from config.prompts.prompts_soccer import (  # noqa: F401
    get_soccer_opening_line_max_chars,  # noqa: F401
    get_soccer_pregame_context_formatter_labels,
    get_soccer_pregame_context_prompt,
)
from main_logic.mini_game_sdk import (
    StructuredOutputAttemptsExhausted,
    StructuredOutputContentError,
    run_isolated_structured_output,
)
from services.game.runtime import pregame as _pregame
from services.game.runtime.pregame import (  # noqa: F401
    _BADMINTON_EXPRESSIONS,
    _BADMINTON_INTENSITIES,
    _SOCCER_DEFAULT_DIFFICULTIES,
    _SOCCER_DIFFICULTIES,
    _SOCCER_GAME_STANCES,
    _SOCCER_MOODS,
    _default_badminton_pregame_context,
    _default_soccer_pregame_context,
    _format_badminton_pregame_context_for_prompt,
    _format_soccer_pregame_context_for_prompt,
    _normalize_badminton_pregame_context,
    _normalize_soccer_pregame_context,
    _record_soccer_pregame_retry_failures,
    _soccer_random_default_difficulty,
)
from utils.game_log import append_game_session_debug_log  # noqa: F401

from ._shared import (  # noqa: F401
    _is_repeated_neko_invite,
    _log_game_debug_material,
    _normalize_short_text,
    _strip_json_fence,
    logger,
)
from .badminton_scores import _normalize_badminton_mode  # noqa: F401
from .balance import _SOCCER_EMOTION_INERTIA  # noqa: F401
from .char_info import _get_character_info
from .game_context import _normalize_text_items  # noqa: F401


async def _fetch_recent_history_for_pregame(
    character_name: str,
    *,
    language: str | None = None,
) -> tuple[str, str]:
    return await _pregame._fetch_recent_history_for_pregame(character_name, language=language, log=logger)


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
) -> dict:
    return await _pregame._run_pregame_context_ai(
        character_name=character_name,
        master_name=master_name,
        character_prompt=character_prompt,
        recent_history=recent_history,
        neko_initiated=neko_initiated,
        neko_invite_text=neko_invite_text,
        prompt_template=prompt_template,
        extra_payload=extra_payload,
        log=logger,
        character_info_fn=_get_character_info,
        content_error=StructuredOutputContentError,
    )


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
) -> dict:
    return await _pregame._run_soccer_pregame_context_ai(
        character_name=character_name,
        master_name=master_name,
        character_prompt=character_prompt,
        recent_history=recent_history,
        neko_initiated=neko_initiated,
        neko_invite_text=neko_invite_text,
        prompt_locale=prompt_locale,
        structured_output_attempt=structured_output_attempt,
        structured_output_isolation_id=structured_output_isolation_id,
        character_info_fn=_get_character_info,
        pregame_context_fn=_run_pregame_context_ai,
    )


async def _build_soccer_pregame_context(
    *,
    game_type: str,
    session_id: str,
    character_name: str,
    neko_initiated: bool,
    neko_invite_text: str,
    prompt_locale: str | None = None,
) -> tuple[dict, str, str]:
    with prompt_character(character_name):
        return await _pregame._build_soccer_pregame_context(
            game_type=game_type,
            session_id=session_id,
            character_name=character_name,
            neko_initiated=neko_initiated,
            neko_invite_text=neko_invite_text,
            prompt_locale=prompt_locale,
            log=logger,
            character_info_fn=_get_character_info,
            debug_material_fn=_log_game_debug_material,
            recent_history_fn=_fetch_recent_history_for_pregame,
            soccer_context_fn=_run_soccer_pregame_context_ai,
            attempts_exhausted=StructuredOutputAttemptsExhausted,
            run_structured_fn=run_isolated_structured_output,
        )


async def _build_badminton_pregame_context(
    *,
    game_type: str,
    session_id: str,
    character_name: str,
    neko_initiated: bool,
    neko_invite_text: str,
    mode: str = "spectator",
    prompt_locale: str | None = None,
) -> tuple[dict, str, str]:
    with prompt_character(character_name):
        return await _pregame._build_badminton_pregame_context(
            game_type=game_type,
            session_id=session_id,
            character_name=character_name,
            neko_initiated=neko_initiated,
            neko_invite_text=neko_invite_text,
            mode=mode,
            prompt_locale=prompt_locale,
            log=logger,
            character_info_fn=_get_character_info,
            debug_material_fn=_log_game_debug_material,
            recent_history_fn=_fetch_recent_history_for_pregame,
            pregame_context_fn=_run_pregame_context_ai,
            badminton_prompt_fn=get_badminton_pregame_context_prompt,
        )
