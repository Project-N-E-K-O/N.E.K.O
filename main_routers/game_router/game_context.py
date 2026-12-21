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

"""Thin facade for game context signals, formatting, and organizer AI calls.

Canonical domain implementation lives in ``services/game/context.py``.
"""

from services.game import context as _svc
from services.game.context import (  # noqa: F401
    _GAME_CONTEXT_FAILURE_FALLBACK_KEEP_COUNT,
    _GAME_CONTEXT_FAILURE_VISIBLE_WINDOW_MAX_COUNT,
    _GAME_CONTEXT_FINALIZE_WAIT_SECONDS,
    _GAME_CONTEXT_MAX_EVIDENCE_PER_SIGNAL,
    _GAME_CONTEXT_MAX_SIGNALS_PER_GROUP,
    _GAME_CONTEXT_ORGANIZE_TRIGGER_COUNT,
    _GAME_CONTEXT_RECENT_KEEP_COUNT,
    _GAME_CONTEXT_RECENT_WINDOW_MAX_COUNT,
    _GAME_CONTEXT_SIGNAL_GROUPS,
    _GAME_EVENT_MEMORY_LABEL_KEYS,
    _LEGACY_SIGNAL_GROUP_ALIASES,
    _build_game_context_organizer_payload,
    _build_game_context_prompt_payload,
    _compact_nonempty_game_context_signals,
    _dialog_id_index,
    _dialog_memory_line,
    _empty_game_context_signals,
    _extract_score_text,
    _format_game_context_for_prompt,
    _format_ts,
    _game_context_dialog_lines,
    _game_context_recent_dialogues,
    _game_context_signals_text,
    _game_dialog_item_allowed_for_memory,
    _merge_game_context_evidence,
    _merge_game_context_signals,
    _normalize_game_context_evidence,
    _normalize_game_context_organizer_state,
    _normalize_game_context_signal_entry,
    _normalize_game_context_signals,
    _normalize_signal_label,
    _normalize_text_items,
    _signals_compact_for_prompt,
)

from ._shared import logger
from .char_info import _get_game_route_summary_llm_info


async def _run_game_context_organizer_ai(state: dict, snapshot: list[dict]) -> dict:
    """Delegate in-game context summarization with late-bound summary LLM resolution."""
    return await _svc._run_game_context_organizer_ai(
        state,
        snapshot,
        summary_llm_info_getter=_get_game_route_summary_llm_info,
        log=logger,
    )
