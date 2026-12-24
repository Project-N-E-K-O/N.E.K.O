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

"""Archive compatibility facade with live session, language and memory adapters."""

from __future__ import annotations

import json  # noqa: F401
import re  # noqa: F401
import time  # noqa: F401
from typing import Any  # noqa: F401
from urllib.parse import quote  # noqa: F401

from config.prompts.prompts_minigame_route import (  # noqa: F401
    get_game_archive_fallback_highlight_labels,
    get_game_archive_highlight_source_labels,
    get_game_archive_memory_highlighter_system_prompt,
    get_game_archive_memory_highlighter_user_prompt,
    get_game_archive_memory_summary_labels,
    get_game_archive_memory_text_labels,
)
from services.game.runtime import archive as _archive
from services.game.runtime.archive import (  # noqa: F401
    _archive_game_context_degraded,
    _archive_last_assistant_line,
    _archive_last_user_text,
    _archive_score_text,
    _archive_time_iso,
    _build_game_archive_memory_skipped_result,
    _game_archive_memory_skip_reason,
    _game_dialog_tail_for_memory,
    _normalize_game_archive_memory_highlights,
    _normalize_memory_highlight_text,
    _route_game_started_elapsed_ms,
    _sdk_memory_submission_fallback_highlights,
    _summarize_game_archive,
)
from utils.language_utils import (  # noqa: F401
    get_global_language_full,
    is_supported_language_code,
    normalize_language_code,
)

from ..shared_state import get_session_manager
from ._shared import (  # noqa: F401
    _ACCIDENTAL_GAME_ENTRY_GRACE_MS,
    _DEFAULT_LAST_FULL_DIALOGUE_COUNT,
    _coerce_payload_float,
    _infer_service_source,
    _log_game_debug_material,
    _normalize_short_text,
    _strip_json_fence,
    logger,
)
from .char_info import _get_game_route_summary_llm_info
from .game_context import (  # noqa: F401
    _dialog_memory_line,
    _extract_score_text,
    _format_ts,
    _game_context_signals_text,
    _game_dialog_item_allowed_for_memory,
    _normalize_game_context_organizer_state,
    _normalize_game_context_signals,
)
from .memory_policy import (  # noqa: F401
    _GAME_MEMORY_ARCHIVE_OWNER_FEATURE,
    _game_memory_archive_enabled,
    _game_memory_policy,
    _normalize_game_memory_archive_owner,
    _normalize_game_memory_tail_count,
)


def _tail_source() -> str:
    """Mark replayed lines without importing memory from the game domain."""
    from memory.message_sources import GAME_ARCHIVE_TAIL_SOURCE

    return GAME_ARCHIVE_TAIL_SOURCE


def _build_game_archive(state: dict) -> dict:
    return _archive._build_game_archive(state, current_language_fn=_current_route_prompt_language_with_source)


def _archive_prompt_language(archive: dict) -> str:
    return _archive._archive_prompt_language(archive, log=logger, session_manager_fn=get_session_manager)


def _current_route_prompt_language_with_source(state: dict) -> tuple[str, str]:
    return _archive._current_route_prompt_language_with_source(
        state, log=logger, session_manager_fn=get_session_manager
    )


def _current_route_prompt_language(state: dict) -> str:
    """Resolve the live session locale before freezing a game archive."""
    return _current_route_prompt_language_with_source(state)[0]


def _archive_memory_language(archive: dict) -> str | None:
    return _archive._archive_memory_language(archive, log=logger, session_manager_fn=get_session_manager)


def _build_game_archive_memory_text(archive: dict) -> str:
    return _archive._build_game_archive_memory_text(archive, archive_language_fn=_archive_prompt_language)


def _fallback_game_archive_memory_highlights(archive: dict) -> dict:
    return _archive._fallback_game_archive_memory_highlights(
        archive, archive_language_fn=_archive_prompt_language
    )


def _build_game_archive_memory_highlight_source(archive: dict) -> str:
    return _archive._build_game_archive_memory_highlight_source(
        archive, archive_language_fn=_archive_prompt_language
    )


async def _select_game_archive_memory_highlights(archive: dict) -> dict:
    return await _archive._select_game_archive_memory_highlights(
        archive,
        log=logger,
        archive_language_fn=_archive_prompt_language,
        summary_model_fn=_get_game_route_summary_llm_info,
    )


async def _ensure_game_archive_memory_highlights(archive: dict) -> dict:
    return await _archive._ensure_game_archive_memory_highlights(
        archive, select_highlights_fn=_select_game_archive_memory_highlights
    )


def _game_dialog_item_to_memory_message(item: dict) -> dict | None:
    return _archive._game_dialog_item_to_memory_message(item, tail_source_fn=_tail_source)


def _build_game_archive_tail_memory_messages(archive: dict, tail_count: int) -> list[dict]:
    return _archive._build_game_archive_tail_memory_messages(archive, tail_count, tail_source_fn=_tail_source)


def _build_game_archive_memory_summary_text(archive: dict, *, tail_count: int | None = None) -> str:
    return _archive._build_game_archive_memory_summary_text(
        archive, tail_count=tail_count, archive_language_fn=_archive_prompt_language
    )


def _build_game_archive_memory_messages(archive: dict, tail_count: int | None = None) -> list[dict]:
    return _archive._build_game_archive_memory_messages(
        archive, tail_count, archive_language_fn=_archive_prompt_language, tail_source_fn=_tail_source
    )


async def _submit_game_archive_to_memory(archive: dict) -> dict:
    return await _archive._submit_game_archive_to_memory(
        archive,
        log=logger,
        memory_language_fn=_archive_memory_language,
        ensure_highlights_fn=_ensure_game_archive_memory_highlights,
        build_messages_fn=_build_game_archive_memory_messages,
        debug_material_fn=_log_game_debug_material,
        record_experience_fn=_record_game_shared_experience,
    )


async def _record_game_shared_experience(archive: dict) -> None:
    return await _archive._record_game_shared_experience(
        archive, log=logger, archive_language_fn=_archive_prompt_language
    )
