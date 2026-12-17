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

"""Compatibility facade for Soccer PassiveGuard decision-question routing.

Canonical domain implementation lives in ``services/game/passive_guard_decision.py``.
"""

from typing import Any, Dict, Optional

from services.game import passive_guard_decision as _svc
from services.game.passive_guard_decision import (  # noqa: F401
    ACTIONS,
    CANCEL,
    CANCEL_THRESHOLD,
    DECISION_TIMEOUT_SECONDS,
    OBSERVE,
    PREPARE,
    RESCUE,
    USER_STAGES,
    _LATEST_LINES,
    _MAX_STATE_DIALOGUES,
    _SPEECH_HELPS,
    _compact_state,
    _dialog_lines,
    _is_user_stage,
    _neko_lines,
    _pre_game_context,
    _probabilities,
    _prompt_type,
    _reply_to_speech,
    _stage_number,
    _teaching,
    _user_stage_options,
    action_from_answer,
    build_question,
)


async def decide_passive_guard(
    data: Dict[str, Any],
    route_state: Any,
    *,
    chat_config: Dict[str, Any],
    language: Optional[str],
) -> Optional[Dict[str, Any]]:
    """Delegate PassiveGuard decision evaluation using this facade's timeout constant."""
    return await _svc.decide_passive_guard(
        data,
        route_state,
        chat_config=chat_config,
        language=language,
        timeout=DECISION_TIMEOUT_SECONDS,
    )
