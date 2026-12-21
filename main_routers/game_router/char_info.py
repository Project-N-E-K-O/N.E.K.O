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

"""Thin facade for character/LLM info resolution and request-language absorption.

Domain logic lives in ``services/game/character_info.py``. This module wires
router-scoped ``shared_state`` getters and preserves module-level late-binding
hooks relied on by existing tests.
"""

from typing import Any, Dict

from services.game import character_info as _svc
from services.game.character_info import (  # noqa: F401
    _GAME_CHARACTER_PROFILE_FIELD_MAX_CHARS,
    _GAME_CHARACTER_PROFILE_MAX_CHARS,
    _extract_request_language_full,
    _extract_request_render_language_full,
    _format_game_character_profile_prompt,
    _normalize_game_character_profile_value,
    _ordered_game_character_profile_keys,
    _replace_game_character_profile_placeholders,
)
from utils.language_utils import get_global_language_full

from ..shared_state import get_config_manager, get_session_manager
from ._shared import logger


def _apply_request_render_language(data: Any, manager: Any) -> str | None:
    """Apply a request-only renderer locale using router logger routing."""
    return _svc._apply_request_render_language(data, manager, log=logger)


def _absorb_request_language(data: Any, character_name: str | None) -> str | None:
    """Extract frontend i18n language and write back via router ``get_session_manager``."""
    return _svc._absorb_request_language(
        data,
        character_name,
        session_manager_getter=get_session_manager,
        log=logger,
    )


def _resolve_game_prompt_locale(
    character_name: str | None = None,
    data: Any = None,
    *,
    absorb_request_language: bool = True,
) -> str:
    """Resolve the full game prompt locale through this module's late-bound hooks."""
    return _svc._resolve_game_prompt_locale(
        character_name,
        data,
        absorb_request_language=absorb_request_language,
        session_manager_getter=get_session_manager,
        global_language_getter=get_global_language_full,
        absorb_fn=_absorb_request_language,
        log=logger,
    )


def _resolve_game_prompt_language(
    character_name: str | None = None,
    data: Any = None,
) -> str:
    """Resolve the short game prompt language code via ``_resolve_game_prompt_locale``."""
    return _svc._resolve_game_prompt_language(
        character_name,
        data,
        locale_resolver=_resolve_game_prompt_locale,
    )


def _get_character_info(character_name: str | None = None) -> Dict[str, Any]:
    """Get character metadata and ``game_main`` config via late-bound router hooks."""
    current_getter = globals().get("_get_current_character_info")
    legacy_getter = (
        current_getter
        if callable(current_getter) and getattr(current_getter, "__name__", "") != "_get_current_character_info"
        else None
    )
    return _svc._get_character_info(
        character_name,
        config_manager_getter=get_config_manager,
        locale_resolver=_resolve_game_prompt_locale,
        language_resolver=_resolve_game_prompt_language,
        legacy_current_getter=legacy_getter,
    )


def _get_current_character_info() -> Dict[str, Any]:
    """Get the current character's info from shared_state."""
    return _get_character_info()


def _get_game_route_tier_llm_info(character_name: str | None, model_type: str) -> Dict[str, Any]:
    """Resolve character metadata overridden with the requested minigame model tier."""
    return _svc._get_game_route_tier_llm_info(
        character_name,
        model_type,
        character_info_getter=_get_character_info,
        config_manager_getter=get_config_manager,
    )


def _get_game_route_summary_llm_info(character_name: str | None = None) -> Dict[str, Any]:
    """Resolve character metadata using the ``game_summary`` model tier."""
    return _get_game_route_tier_llm_info(character_name, "game_summary")


def _get_game_route_recognition_llm_info(character_name: str | None = None) -> Dict[str, Any]:
    """Resolve character metadata using the ``game_recognition`` model tier."""
    return _get_game_route_tier_llm_info(character_name, "game_recognition")
