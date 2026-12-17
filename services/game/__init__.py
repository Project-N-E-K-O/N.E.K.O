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
event sanitizers, difficulty balance policies, and bounded LLM/decision
orchestration for mini-game routes. Must never import ``fastapi``,
``starlette``, ``main_routers``, ``main_logic``, or ``app``.
"""

from .badminton_scores import (
    aget_badminton_leaderboard,
    asubmit_badminton_score,
    get_badminton_leaderboard,
    submit_badminton_score,
)

__all__ = [
    "aget_badminton_leaderboard",
    "asubmit_badminton_score",
    "get_badminton_leaderboard",
    "submit_badminton_score",
]
