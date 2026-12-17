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

"""Compatibility re-export facade for difficulty balance and anger-pressure caps.

Canonical domain implementation lives in ``services/game/balance.py``.
"""

from services.game.balance import (  # noqa: F401
    SOCCER_ANGER_CAP_STRONG_KEYWORDS,
    SOCCER_ANGER_CAP_WEAK_KEYWORDS,
    SOCCER_ANGER_CONTEXT_KEYWORDS,
    _SOCCER_ANGER_PRESSURE_CAP_DEFAULT,
    _SOCCER_ANGER_PRESSURE_CAP_STRONG,
    _SOCCER_ANGER_PRESSURE_CAP_WEAK,
    _SOCCER_EMOTION_INERTIA,
    _apply_badminton_anger_pressure_cap,
    _apply_soccer_anger_pressure_cap,
    _badminton_duel_event_shooter,
    _build_badminton_duel_anger_pressure_cap,
    _build_badminton_duel_balance_hint,
    _build_soccer_anger_pressure_cap,
    _build_soccer_balance_hint,
    _event_current_difficulty,
    _safe_int,
    _soccer_anger_pressure_cap_applicable,
    _soccer_anger_pressure_cap_goals,
    _soccer_context_text_blob,
)
