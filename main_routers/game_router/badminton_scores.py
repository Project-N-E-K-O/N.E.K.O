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

"""Thin HTTP router and facade bindings for badminton leaderboard endpoints.

Domain logic and SQLite persistence live in ``services/game/badminton_scores.py``.
This module owns FastAPI request validation/CSRF mapping and forwards
module-level override hooks to preserve existing test monkeypatch surfaces.
"""

import sqlite3
from pathlib import Path
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse

from services.game import badminton_scores as _svc
from services.game.badminton_scores import (  # noqa: F401
    _BADMINTON_GAME_TYPES,
    _BADMINTON_PX_PER_METER,
    _BADMINTON_SCORE_SESSION_TTL_SECONDS,
    _BADMINTON_SCORING_MODES,
    _BADMINTON_SHOT_TYPE_ALIASES,
    _badminton_end_payload_completed_round,
    _badminton_leaderboard_total_players,
    _badminton_leaderboard_total_scores,
    _badminton_personal_best,
    _badminton_player_identity,
    _badminton_rank_for_row,
    _badminton_recent_score_sessions,
    _badminton_row_to_public_dict,
    _badminton_score_data_for_insert,
    _badminton_score_rows,
    _badminton_score_session_key_from_payload,
    _badminton_score_submission_allowed,
    _badminton_score_totals_from_data,
    _badminton_score_totals_match_submission,
    _consume_badminton_score_session,
    _ensure_badminton_scores_schema,
    _format_badminton_distance_meters,
    _is_badminton_game_type,
    _is_badminton_scoring_mode,
    _normalize_badminton_distance,
    _normalize_badminton_mode,
    _normalize_badminton_non_negative_int,
    _prune_badminton_score_sessions,
    _release_badminton_score_session_reservation,
    _remember_badminton_score_session,
    _score_db_game_slug,
)

from ..shared_state import get_config_manager
from ._shared import logger, router

_BADMINTON_SCORES_DB_PATH: Path | None = None
_BADMINTON_LEGACY_SCORES_DB_PATH: Path = _svc._BADMINTON_LEGACY_SCORES_DB_PATH


def _get_badminton_scores_db_path(game_type: Any = "badminton") -> Path:
    """Resolve the badminton scores DB path using this module's late-bound hooks."""
    return _svc._get_badminton_scores_db_path(
        game_type,
        db_path_override=_BADMINTON_SCORES_DB_PATH,
        config_manager_getter=get_config_manager,
    )


def _prepare_badminton_scores_db_path(game_type: Any = "badminton") -> Path:
    """Prepare the badminton scores DB path and run one-time legacy migration."""
    return _svc._prepare_badminton_scores_db_path(
        game_type,
        db_path_override=_BADMINTON_SCORES_DB_PATH,
        legacy_db_path=_BADMINTON_LEGACY_SCORES_DB_PATH,
        config_manager_getter=get_config_manager,
        migration_flag_holder=_prepare_badminton_scores_db_path,
        log=logger,
    )


def _open_badminton_scores_db(game_type: Any = "badminton") -> sqlite3.Connection:
    """Open a SQLite connection to the prepared badminton scores DB."""
    return _svc._open_badminton_scores_db(
        game_type,
        db_path_override=_BADMINTON_SCORES_DB_PATH,
        legacy_db_path=_BADMINTON_LEGACY_SCORES_DB_PATH,
        config_manager_getter=get_config_manager,
        migration_flag_holder=_prepare_badminton_scores_db_path,
        log=logger,
    )


def _badminton_insert_score(data: dict, *, game_type: Any = "badminton") -> tuple[int, int, bool]:
    """Insert a badminton score through this module's late-bound DB opener."""
    return _svc._badminton_insert_score(
        data,
        game_type=game_type,
        open_db_fn=_open_badminton_scores_db,
    )


@router.get("/{game_type}/leaderboard")
async def game_badminton_leaderboard(
    game_type: str,
    session_id: str = "",
    lanlan_name: str = "",
    limit: int = 10,
    offset: int = 0,
):
    """Return the paginated badminton leaderboard without blocking the event loop."""
    return await _svc.aget_badminton_leaderboard(
        game_type,
        session_id=session_id,
        lanlan_name=lanlan_name,
        limit=limit,
        offset=offset,
        open_db_fn=_open_badminton_scores_db,
    )


@router.post("/{game_type}/leaderboard")
async def game_badminton_leaderboard_submit(game_type: str, request: Request):
    """Validate HTTP framing/CSRF and delegate badminton score submission to the service."""
    raw_ct = request.headers.get("content-type", "")
    if raw_ct and raw_ct.split(";", 1)[0].strip().lower() != "application/json":
        return JSONResponse({"ok": False, "reason": "unsupported_media_type"}, status_code=415)
    try:
        data = await request.json()
    except Exception:
        data = {}
    if not isinstance(data, dict):
        return {"ok": False, "reason": "invalid_body"}
    from ..system_router._shared import _validate_local_mutation_request

    validation_error = _validate_local_mutation_request(
        request,
        payload=data,
        error_defaults={"ok": False, "reason": "csrf_validation_failed"},
    )
    if validation_error is not None:
        return validation_error
    return await _svc.asubmit_badminton_score(
        game_type,
        data,
        insert_score_fn=_badminton_insert_score,
    )
