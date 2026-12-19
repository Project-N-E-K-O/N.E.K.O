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

"""Adapters for external input, lifetime operations and the periodic sweep.

Framework errors and host-owned role hooks are translated here. Each
iteration uses the latest runtime bindings for the next sweep.
"""

from __future__ import annotations

import json  # noqa: F401
import math  # noqa: F401
from collections import OrderedDict  # noqa: F401
from typing import Any, Dict

from fastapi import HTTPException

from services.game.runtime import external as _external
from services.game.runtime import maintenance as _maintenance
from services.game.runtime import termination as _termination
from services.game.runtime.external import (  # noqa: F401
    _build_external_text_event,
    _build_external_user_event,
    _build_external_voice_event,
    _compact_realtime_context_text,
    _game_route_event_has_user_input,
    _normalize_game_voice_playback_gain,
    _project_tts_pipeline_state,
)
from services.game.runtime.maintenance import (  # noqa: F401
    _EXPIRED_ROUTE_RELEASE_FAILURES_KEY,
    _EXPIRED_ROUTE_RELEASE_MAX_ATTEMPTS,
)
from services.game.runtime.termination import (  # noqa: F401
    _deactivate_unstarted_route,
)
from utils.takeover_lease import TakeoverKind, get_takeover_lease_registry  # noqa: F401

from .route_lifecycle import _TAKEOVER_LEASE_KEY, _release_game_route_lease  # noqa: F401


def _route_transitions() -> _termination.RouteTransitions:
    from . import runtime as _rt

    return _termination.RouteTransitions(
        states=_rt._game_route_states,
        route_lock=_rt._get_route_lock,
        supersede_lock=_rt._get_supersede_lock,
        finalize=_rt._finalize_game_route_state,
    )


def _accept_role_voice(manager, state, text) -> None:
    from main_logic.role_runtime.install_game import dispatch_routed
    from main_logic.role_runtime.runtime import interrupt

    interrupt(manager)
    dispatch_routed(getattr(manager, "_role_runtime", None), state, text, "voice")


async def _submit_drawing_text(lanlan_name, session_id, text, **kwargs):
    from .drawing_guess import handle_external_drawing_guess_transcript

    return await handle_external_drawing_guess_transcript(lanlan_name, session_id, text, **kwargs)


async def _try_routed_text(owner, state, message) -> bool:
    from main_logic.role_runtime import install_game

    return await install_game.try_routed_text(owner, state, message)


async def _finalize_superseded_route_if_current(
    old_state: dict,
    *,
    lanlan_name: str,
    old_game_type: str,
    old_session_id: str,
    new_game_type: str,
    new_session_id: str,
) -> bool:
    from . import runtime as _rt

    return await _termination._finalize_superseded_route_if_current(
        old_state,
        lanlan_name=lanlan_name,
        old_game_type=old_game_type,
        old_session_id=old_session_id,
        new_game_type=new_game_type,
        new_session_id=new_session_id,
        log=_rt.logger,
        session_manager_fn=_rt.get_session_manager,
        route_states=_rt._game_route_states,
        finalize_fn=_rt._finalize_game_route_state,
        release_takeover_fn=_rt._release_route_takeover,
    )


def _route_slot_owned_by_external(lanlan_name: str, mgr) -> bool:
    from . import runtime as _rt

    return _termination._route_slot_owned_by_external(
        lanlan_name, mgr, route_states=_rt._game_route_states, is_slot_taken_fn=_rt.is_route_slot_taken
    )


async def _start_watch_speech_takeover(state: dict, manager) -> None:
    from . import runtime as _rt

    await _termination._start_watch_speech_takeover(
        state, manager, log=_rt.logger, close_inbox_fn=_rt._close_takeover_callback_inbox
    )


def _update_game_route_language_from_payload(state: dict, data: dict) -> None:
    from . import runtime as _rt

    _external._update_game_route_language_from_payload(
        state, data, log=_rt.logger, session_manager_fn=_rt.get_session_manager
    )


async def _speak_game_line_via_project_tts(
    mgr: Any,
    line: str,
    *,
    request_id: str | None = None,
    game_type: str = "",
    session_id: str = "",
    mirror_text: bool = True,
    emit_turn_end: bool = True,
    interrupt_audio: bool = False,
    playback_gain: float = 1.0,
    reuse_synthesized_audio: bool = False,
    wait_for_audio_completion: bool = False,
    event: dict | None = None,
    speech_correlation_id: str = "",
) -> Dict[str, Any]:
    from . import runtime as _rt

    return await _external._speak_game_line_via_project_tts(
        mgr,
        line,
        request_id=request_id,
        game_type=game_type,
        session_id=session_id,
        mirror_text=mirror_text,
        emit_turn_end=emit_turn_end,
        interrupt_audio=interrupt_audio,
        playback_gain=playback_gain,
        reuse_synthesized_audio=reuse_synthesized_audio,
        wait_for_audio_completion=wait_for_audio_completion,
        event=event,
        speech_correlation_id=speech_correlation_id,
        mirror_meta_fn=_rt.build_mirror_meta,
    )


async def _mirror_game_assistant_text(
    mgr: Any,
    line: str,
    *,
    request_id: str | None = None,
    game_type: str = "",
    session_id: str = "",
    source: str = "game_llm",
    turn_id: str | None = None,
    event: dict | None = None,
    finalize_turn: bool = False,
) -> Dict[str, Any]:
    from . import runtime as _rt

    return await _external._mirror_game_assistant_text(
        mgr,
        line,
        request_id=request_id,
        game_type=game_type,
        session_id=session_id,
        source=source,
        turn_id=turn_id,
        event=event,
        finalize_turn=finalize_turn,
        mirror_meta_fn=_rt.build_mirror_meta,
    )


async def _route_external_transcript_to_game(
    lanlan_name: str,
    state: dict,
    text: str,
    *,
    source: str,
    mode: str,
    kind: str,
    request_id: str | None = None,
) -> bool:
    from . import runtime as _rt

    return await _external._route_external_transcript_to_game(
        lanlan_name,
        state,
        text,
        source=source,
        mode=mode,
        kind=kind,
        request_id=request_id,
        delivery=_external.InputDelivery(
            build_meta=_rt.build_mirror_meta,
            text_input_type=_rt.MIRROR_USER_TEXT_INPUT_TYPE,
            voice_input_type=_rt.MIRROR_USER_VOICE_TRANSCRIPT_INPUT_TYPE,
            append_dialog=_rt._append_game_dialog,
            debug_event=_rt._append_game_session_debug_log,
            update_language=_rt._update_game_route_language_from_payload,
            run_chat=_rt._run_game_chat,
            accept_role_voice=_accept_role_voice,
            submit_drawing_text=_submit_drawing_text,
        ),
        log=_rt.logger,
        active_state_fn=_rt._get_active_game_route_state,
        session_manager_fn=_rt.get_session_manager,
        clock=_rt.time.time,
        max_seen_ids=_rt._EXTERNAL_VOICE_DEDUP_MAX_ENTRIES,
        dedup_ttl_seconds=_rt._EXTERNAL_VOICE_DEDUP_TTL_SECONDS,
    )


async def route_external_voice_transcript(
    lanlan_name: str,
    transcript: str,
    *,
    request_id: str | None = None,
    game_type: str | None = None,
    session_id: str | None = None,
    sdk_route_instance_id: str | None = None,
    expected_state: dict | None = None,
) -> bool:
    from . import runtime as _rt

    return await _external.route_external_voice_transcript(
        lanlan_name,
        transcript,
        request_id=request_id,
        game_type=game_type,
        session_id=session_id,
        sdk_route_instance_id=sdk_route_instance_id,
        expected_state=expected_state,
        active_state_fn=_rt._get_active_game_route_state,
        route_transcript_fn=_rt._route_external_transcript_to_game,
    )


def is_game_route_locked(lanlan_name: str) -> bool:
    from . import runtime as _rt

    return _termination.is_game_route_locked(
        lanlan_name, active_state_fn=_rt._get_active_game_route_state, route_states=_rt._game_route_states
    )


async def finalize_game_routes_for_character(old_lanlan_name: str) -> int:
    from . import runtime as _rt

    return await _termination.finalize_game_routes_for_character(
        old_lanlan_name, routes=_route_transitions(), log=_rt.logger
    )


async def route_external_stream_message(
    lanlan_name: str,
    message: dict,
    *,
    expected_state: dict | None = None,
) -> bool:
    from . import runtime as _rt

    return await _external.route_external_stream_message(
        lanlan_name,
        message,
        expected_state=expected_state,
        active_state_fn=_rt._get_active_game_route_state,
        session_manager_fn=_rt.get_session_manager,
        clock=_rt.time.time,
        route_transcript_fn=_rt._route_external_transcript_to_game,
        try_routed_text_fn=_try_routed_text,
        route_voice_fn=_rt.route_external_voice_transcript,
    )


async def _complete_game_end_from_payload(
    game_type: str,
    data: dict,
    *,
    default_reason: str = "game_end",
) -> dict:
    from . import runtime as _rt

    if str(game_type or "") == "new_user_icebreaker":
        raise HTTPException(
            status_code=400,
            detail={
                "ok": False,
                "reason": "not_a_game_route",
                "route": "/api/icebreaker/route/end",
            },
        )

    return await _termination._complete_game_end_from_payload(
        game_type,
        data,
        default_reason=default_reason,
        routes=_route_transitions(),
        resolve_name_fn=_rt._resolve_lanlan_name,
        is_badminton_fn=_rt._is_badminton_game_type,
        debug_event_fn=_rt._append_game_session_debug_log,
        update_memory_fn=_rt._update_game_memory_enabled_from_payload,
        absorb_language_fn=_rt._absorb_request_language,
        update_language_fn=_rt._update_game_route_language_from_payload,
        close_session_fn=_rt._close_and_remove_session,
        remember_end_fn=_rt._remember_game_route_end_before_start,
        deliver_postgame_fn=_rt._deliver_game_postgame,
        end_debug_log_fn=_rt._mark_game_session_debug_log_ended,
    )


async def _load_game_character_prompt_locale(lanlan_name: str) -> tuple[str, bool]:
    from . import runtime as _rt

    return await _external._load_game_character_prompt_locale(lanlan_name, log=_rt.logger)


async def cleanup_expired_sessions():
    """Clean up expired game sessions. Can be registered as a background task by the startup event."""
    from . import runtime as _rt

    next_session_cleanup_at = 0.0
    while True:
        await _rt.asyncio.sleep(_rt._GAME_ROUTE_HEARTBEAT_SWEEP_SECONDS)
        now = _rt.time.time()
        next_session_cleanup_at = await _maintenance.sweep_expired_sessions(
            now,
            next_session_cleanup_at,
            routes=_route_transitions(),
            log=_rt.logger,
            close_session_fn=_rt._close_and_remove_session,
            clock=_rt.time.time,
            session_timeout_seconds=_rt._SESSION_TIMEOUT_SECONDS,
            sweep_interval_seconds=_rt._SESSION_CLEANUP_SWEEP_SECONDS,
            sessions=_rt._game_sessions,
            parse_key_fn=_rt._parse_game_session_key,
            drop_expired_fn=_rt._drop_expired_route_states,
            heartbeat_expired_fn=_rt._route_heartbeat_expired,
            liveness_fn=_rt._route_liveness_at,
            timeout_fn=_rt._route_heartbeat_timeout_seconds,
        )


async def _drop_expired_route_states(now: float) -> None:
    from . import runtime as _rt

    await _maintenance._drop_expired_route_states(
        now,
        log=_rt.logger,
        session_manager_fn=_rt.get_session_manager,
        route_states=_rt._game_route_states,
        release_takeover_fn=_rt._release_route_takeover,
        close_inbox_fn=_rt._close_takeover_callback_inbox,
        session_timeout_seconds=_rt._SESSION_TIMEOUT_SECONDS,
        max_release_attempts=_rt._EXPIRED_ROUTE_RELEASE_MAX_ATTEMPTS,
    )
