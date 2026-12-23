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

"""Compatibility re-export facade for LLM-visible game event sanitizers.

Canonical domain implementation lives in ``services/game/visible_events.py``.
"""

from services.game.visible_events import (  # noqa: F401
    _DRAWING_GUESS_LLM_VISIBLE_DROP_KEYS,
    _GAME_CONTROL_JSON_TRAIL_RE,
    _GAME_CONTROL_PAREN_TRAIL_RE,
    _GAME_INTERNAL_ADVICE_RE,
    _GAME_INTERNAL_CONTROL_LINE_RE,
    _GAME_INTERNAL_LOG_PREFIX_RE,
    _GAME_LLM_VISIBLE_EVENT_TOP_LEVEL_DROP_KEYS,
    _SOCCER_LLM_VISIBLE_SNAPSHOT_DROP_KEYS,
    _build_game_llm_visible_event,
    _normalize_badminton_shot_type,
    _sanitize_badminton_attempts_results,
    _sanitize_badminton_duel_state,
    _sanitize_badminton_event,
    _sanitize_drawing_guess_llm_visible_snapshot,
    _sanitize_game_visible_line,
    _sanitize_soccer_llm_visible_snapshot,
)
