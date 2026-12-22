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

"""Thin facade for author-managed mini-game dialogue prompt execution.

Canonical domain implementation lives in ``services/game/author_prompt.py``.
"""

from typing import Any, Dict

from services.game import author_prompt as _svc
from services.game.author_prompt import (  # noqa: F401
    _AUTHOR_PROMPT_MAX_CONTENT_CHARS,
    _AUTHOR_PROMPT_MAX_MESSAGES,
    _AUTHOR_PROMPT_MAX_TOTAL_CHARS,
    _AUTHOR_PROMPT_MODE,
    _AUTHOR_PROMPT_ROLES,
    _AUTHOR_PROMPT_TIMEOUT_SECONDS,
    _build_author_managed_messages,
    _normalize_author_managed_prompt,
)

from .char_info import _get_character_info


async def _run_author_managed_game_chat(
    game_type: str,
    character_name: str,
    prompt: Dict[str, Any],
    *,
    prompt_locale: str | None = None,
) -> Dict[str, Any]:
    """Delegate bounded author-managed chat execution with late-bound character info."""
    return await _svc._run_author_managed_game_chat(
        game_type,
        character_name,
        prompt,
        prompt_locale=prompt_locale,
        character_info_getter=_get_character_info,
        timeout=_AUTHOR_PROMPT_TIMEOUT_SECONDS,
    )
