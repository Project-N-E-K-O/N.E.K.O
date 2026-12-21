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

"""Shared APIRouter instance, logger, and facade re-exports for ``game_router``.

Pure domain helpers now live in ``services/game/common.py``; this module keeps
the HTTP ``APIRouter``, the router-scoped ``logger``, and backward-compatible
symbol bindings.
"""

from typing import Any

from fastapi import APIRouter

from services.game import common as _svc_common
from services.game.common import (  # noqa: F401
    _ACCIDENTAL_GAME_ENTRY_GRACE_MS,
    _DEFAULT_LAST_FULL_DIALOGUE_COUNT,
    _GAME_DEBUG_MATERIAL_LOG_LIMIT,
    _coerce_payload_bool,
    _coerce_payload_float,
    _infer_service_source,
    _is_repeated_neko_invite,
    _normalize_short_text,
    _strip_json_fence,
)
from utils.logger_config import get_module_logger

logger = get_module_logger(__name__, "Game")

router = APIRouter(tags=["game"], prefix="/api/game")


def _log_game_debug_material(
    label: str,
    material: Any,
    *,
    game_type: str = "",
    session_id: str = "",
    character_name: str = "",
    source: str = "",
) -> None:
    """Delegate debug-material metadata logging while preserving router logger routing."""
    _svc_common._log_game_debug_material(
        label,
        material,
        game_type=game_type,
        session_id=session_id,
        character_name=character_name,
        source=source,
        log=logger,
    )
