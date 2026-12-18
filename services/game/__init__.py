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

"""Game domain services sunk out of ``main_routers/game_router/``.

Provides framework-free business logic, persistence helpers, prompt builders,
event sanitizers, difficulty balance policies, postgame delivery/finalize
orchestration, Drawing Guess word/SVG/plan engines, and bounded LLM/decision
orchestration for mini-game routes. Must never import ``fastapi``,
``starlette``, ``main_routers``, ``main_logic``, or ``app``.
"""

from .badminton_scores import (
    aget_badminton_leaderboard,
    asubmit_badminton_score,
    get_badminton_leaderboard,
    submit_badminton_score,
)
from .drawing_guess_svg import (
    build_drawing_guess_memory_summary,
    render_drawing_guess_plan_to_svg,
    sanitize_drawing_guess_plan,
    sanitize_drawing_guess_svg,
    validated_drawing_guess_from_plan,
)
from .drawing_guess_words import (
    DrawingGuessWord,
    WORDS,
    extract_drawing_guess_word,
    guard_drawing_guess_hidden_answer,
    matches_drawing_guess_word,
    new_drawing_guess_word_cycle,
    normalize_drawing_guess_locale,
    pick_drawing_guess_round_words,
)
from .postgame import (
    build_game_postgame_context_text,
    build_game_postgame_event,
    build_game_postgame_realtime_nudge_instruction,
    build_postgame_context_snapshot,
    game_voice_lease_release_needed,
    normalize_postgame_options,
)

__all__ = [
    "DrawingGuessWord",
    "WORDS",
    "aget_badminton_leaderboard",
    "asubmit_badminton_score",
    "build_drawing_guess_memory_summary",
    "build_game_postgame_context_text",
    "build_game_postgame_event",
    "build_game_postgame_realtime_nudge_instruction",
    "build_postgame_context_snapshot",
    "extract_drawing_guess_word",
    "game_voice_lease_release_needed",
    "get_badminton_leaderboard",
    "guard_drawing_guess_hidden_answer",
    "matches_drawing_guess_word",
    "new_drawing_guess_word_cycle",
    "normalize_drawing_guess_locale",
    "normalize_postgame_options",
    "pick_drawing_guess_round_words",
    "render_drawing_guess_plan_to_svg",
    "sanitize_drawing_guess_plan",
    "sanitize_drawing_guess_svg",
    "submit_badminton_score",
    "validated_drawing_guess_from_plan",
]
