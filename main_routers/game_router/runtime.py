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

"""Game chat dispatch and every HTTP endpoint of the game router.

Keeps the endpoint layer plus the ``_run_game_chat`` main chain: session
chat, route lifecycle endpoints, external transcript routing, end flow and
the periodic cleanup sweep. The mutable domain state now lives with its
owning submodule -- ``session_pool`` (``_game_sessions`` and the create
locks) and ``utils/game_route_state`` (``_game_route_states``) -- and is
shared by reference; ``route_lifecycle`` owns route-state transitions and
``postgame`` owns postgame delivery and the finalize flow.

Split out of the former monolithic ``main_routers/game_router.py``.
"""

from ._shared import (
    _coerce_payload_bool,
    _log_game_debug_material,
    _normalize_short_text,
    _strip_json_fence,
    logger,
    router,
)
from .badminton_scores import (
    _badminton_end_payload_completed_round,
    _badminton_score_totals_from_data,
    _is_badminton_game_type,
    _normalize_badminton_mode,
    _remember_badminton_score_session,
)
from .author_prompt import (
    _normalize_author_managed_prompt,
    _run_author_managed_game_chat,
)
from .balance import (
    _apply_badminton_anger_pressure_cap,
    _apply_soccer_anger_pressure_cap,
    _build_badminton_duel_anger_pressure_cap,
    _build_badminton_duel_balance_hint,
    _build_soccer_anger_pressure_cap,
    _build_soccer_balance_hint,
)
from .char_info import (
    _apply_request_render_language,
    _absorb_request_language,
    _extract_request_language_full,
    _extract_request_render_language_full,
    _get_character_info,
    _get_current_character_info,
    _get_game_route_recognition_llm_info,
    _resolve_game_prompt_locale,
)
from .game_context import (
    _GAME_CONTEXT_FAILURE_VISIBLE_WINDOW_MAX_COUNT,
    # Used by _run_soccer_passive_guard_ai, but omitted from this import
    # when splitting the runtime.py god file (#2270). The endpoint's except Exception
    # swallowed NameError into {"ok": false, "reason": "exception"}, silently degrading
    # the soccer passive guard to observe_more with no visible error.
    _build_game_context_prompt_payload,
    _game_context_recent_dialogues,
)
from .memory_policy import (
    _attach_game_memory_flag_to_event,
    _game_memory_camel_key,
    _game_memory_player_interaction_enabled,
    _game_memory_policy,
    _game_memory_policy_fields,
    _game_memory_postgame_context_enabled,
    _normalize_game_memory_tail_count,
    _normalize_game_memory_type,
)
from .pregame import (
    _SOCCER_DIFFICULTIES,
    _SOCCER_MOODS,
    _build_badminton_pregame_context,
    _build_soccer_pregame_context,
    _default_badminton_pregame_context,
    _default_soccer_pregame_context,
)
from .visible_events import _build_game_llm_visible_event, _sanitize_badminton_event, _sanitize_game_visible_line

# Split domain modules (this file's former state-machine body). Runtime code
# consumes a subset of these names, but EVERY moved name is re-imported on
# purpose: callers and tests keep addressing them as ``runtime.<name>``
# (``gr_patch_all`` then patches every submodule holding the binding), which
# preserves the pre-split monkeypatch semantics. The mutable containers
# (``_game_sessions``, ``_game_session_create_locks``) stay the same object
# as in ``session_pool`` -- from-imports bind by reference, never copy.
from .postgame import (  # noqa: F401
    _POSTGAME_REALTIME_NUDGE_DELAYS,
    _POSTGAME_REALTIME_UNORGANIZED_LIMIT,
    _POSTGAME_REALTIME_UNORGANIZED_MAX_TOKENS,
    _POSTGAME_SKIP_REASONS,
    _active_realtime_session,
    _append_token_limited_lines,
    _archive_unorganized_dialogues,
    _build_game_postgame_context_text,
    _build_game_postgame_event,
    _build_game_postgame_realtime_nudge_instruction,
    _build_postgame_context_snapshot,
    _deliver_game_postgame,
    _deliver_postgame_text_bubble,
    _deliver_postgame_to_realtime,
    _finalize_game_route_state,
    _finalize_game_route_state_inner,
    _game_voice_lease_release_needed,
    _is_gemini_realtime_session,
    _normalize_postgame_options,
    _postgame_context_request_id,
    _postgame_last_signals,
    _run_postgame_realtime_nudge_task,
)
from .route_lifecycle import (  # noqa: F401
    _GAME_ROUTE_ACTIVATION_LOG_LIMIT,
    _GAME_ROUTE_HEARTBEAT_INTERVAL_SECONDS,
    _GAME_ROUTE_HEARTBEAT_SWEEP_SECONDS,
    _GAME_ROUTE_HEARTBEAT_TIMEOUT_SECONDS,
    _GAME_ROUTE_HIDDEN_HEARTBEAT_TIMEOUT_SECONDS,
    _GAME_ROUTE_OUTPUT_LIMIT,
    _activate_game_route,
    _append_game_dialog,
    _append_game_output,
    _append_route_activation,
    _apply_game_context_failure_fallback,
    _apply_game_context_organizer_failure,
    _apply_game_context_organizer_success,
    _build_route_state,
    _cancel_game_context_organizer_before_disabled_archive,
    _detect_before_game_external_state,
    _find_game_route_state_for_session,
    _game_context_pending_dialogues,
    _game_context_recent_id_limit,
    _maybe_schedule_game_context_organizer,
    _next_game_dialog_id,
    _push_game_speech_cancel,
    _push_game_window_state_change,
    _TAKEOVER_CALLBACK_INBOX_KEY,
    _TAKEOVER_TOKEN_KEY,
    _clear_route_activity_flags,
    _close_takeover_callback_inbox,
    _release_route_takeover,
    _route_heartbeat_expired,
    _route_heartbeat_timeout_seconds,
    _route_liveness_at,
    _run_game_context_organizer_task,
    _set_game_context_recent_ids,
    _settle_game_context_organizer_before_archive,
    _should_schedule_game_context_organizer,
    _sync_game_dialog_seq_from_id,
    _update_game_memory_enabled_from_payload,
    _update_route_start_state_from_payload,
    _update_route_visibility_from_payload,
)
from .session_pool import (  # noqa: F401
    _POSTGAME_SESSION_MARKER,
    _POSTGAME_UUID_TAIL_RE,
    _SESSION_CLEANUP_SWEEP_SECONDS,
    _SESSION_TIMEOUT_SECONDS,
    _build_and_register_game_session,
    _build_game_prompt,
    _close_and_remove_session,
    _game_session_create_locks,
    _entry_prompt_locale,
    _game_session_key,
    _game_sessions,
    _get_or_create_session,
    _get_session_create_lock,
    _make_postgame_session_id,
    _parse_game_session_key,
    _refresh_game_session_instructions,
    _route_session_id,
)

import asyncio
import json
import math
import re
import time
from collections import OrderedDict
from typing import Any, Dict, Optional
from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from utils.character_name import PROFILE_NAME_MAX_UNITS, validate_character_name
from config.prompts.prompts_soccer import (
    get_soccer_passive_guard_system_prompt,
    get_soccer_passive_guard_user_prompt,
    get_soccer_quick_lines_prompt,
    get_soccer_quick_lines_user_prompt,
    get_soccer_system_prompt,  # noqa: F401  (re-export: paired with the badminton one below)
)
from config.prompts.prompts_badminton import (
    get_badminton_quick_lines_fallback,
    get_badminton_quick_lines_prompt,
    get_badminton_quick_lines_user_prompt,
    get_badminton_system_prompt,  # noqa: F401  (re-export: tests address it as ``runtime.get_badminton_system_prompt``)
)
from config.prompts.prompts_minigame_route import (
    get_compact_realtime_context_texts,
    get_game_chat_event_user_prompt,
    get_game_recent_history_message_labels,
)
from ..shared_state import get_config_manager, get_session_manager
from utils.external_route_registry import is_route_slot_taken
from main_logic.mirror_meta import (
    MIRROR_USER_TEXT_INPUT_TYPE,
    MIRROR_USER_VOICE_TRANSCRIPT_INPUT_TYPE,
    build_mirror_meta,
)
from utils.game_route_state import (
    _game_route_states,
    _get_active_game_route_state,
    _get_route_lock,
    _get_supersede_lock,
    _route_state_key,
)
from utils.game_log import (
    append_game_session_debug_log as _append_game_session_debug_log,
    enable_game_session_debug_log as _enable_game_session_debug_log,
    mark_game_session_debug_log_active as _mark_game_session_debug_log_active,
    mark_game_session_debug_log_ended as _mark_game_session_debug_log_ended,
    touch_game_session_debug_log as _touch_game_session_debug_log,
)


_SDK_GAME_PROTOCOL_VERSION = "1"
_SDK_GAME_PROTOCOL_TYPE_PATTERN = re.compile(r"^[a-z][a-z0-9:-]{0,63}$")
_SDK_GAME_PROTOCOL_MAX_BYTES = 256 * 1024
_SDK_GAME_PROTOCOL_EVENT_LIMIT = 128
_SDK_GAME_PROTOCOL_VALUE_LIMIT = 64


# Re-export extracted runtime helpers on the facade module for caller and monkeypatch compatibility.
from ._runtime_chat import (
    _validate_game_mutation_request,
    _SDK_GAME_CONTEXT_SCOPES,
    _SDK_GAME_CONTEXT_SCOPE_LIMIT,
    _SDK_GAME_MEMORY_MAX_BYTES,
    _SDK_AUTHOR_CONTROL_MAX_BYTES,
    _SDK_GAME_MEMORY_SUBMISSION_LIMIT,
    _SDK_GAME_SPEECH_PENDING_LIMIT,
    _SDK_GAME_SPEECH_CORRELATION_LIMIT,
    _SDK_GAME_SPEECH_PRELOAD_TIMEOUT_SECONDS,
    _SDK_GAME_ROUTE_PRELOAD_TASK_LIMIT,
    _SDK_GAME_SPEECH_PRELOAD_CANCEL_SETTLE_SECONDS,
    _cancel_preload_task_bounded,
    _SDK_GAME_MIRROR_PUBLISH_TIMEOUT_SECONDS,
    _GAME_ROUTE_END_TOMBSTONE_TTL_SECONDS,
    _GAME_ROUTE_END_TOMBSTONE_LIMIT,
    _SDK_ROUTE_INSTANCE_ID_LIMIT,
    _SDK_ROUTE_INSTANCE_ID_MAX_CHARS,
    _game_route_end_tombstones,
    _sdk_route_instance_ids,
    _prune_game_route_end_tombstones,
    _remember_game_route_end_before_start,
    _consume_game_route_end_before_start,
    _EXTERNAL_VOICE_DEDUP_TTL_SECONDS,
    _EXTERNAL_VOICE_DEDUP_MAX_ENTRIES,
    _SSML_TAG_PATTERN,
    _SOCCER_QUICK_LINE_KEYS,
    _BADMINTON_QUICK_LINE_KEYS,
    _badminton_quick_lines_cache,
    _BADMINTON_QUICK_LINES_CACHE_MAX,
    _badminton_chat_rate_windows,
    _BADMINTON_CHAT_RATE_WINDOW_SECONDS,
    _BADMINTON_CHAT_RATE_MAX,
    _game_dialog_history_user_text,
    _game_dialog_history_assistant_text,
    _build_game_recent_history_messages,
    _reset_game_session_text_history_for_turn,
    _normalize_quick_lines,
    _get_badminton_quick_lines_fallback,
    _SDK_LIFECYCLE_STATE_FIELDS,
    _public_route_state,
    _sdk_bounded_json_copy,
    _sdk_route_instance_error,
    _sdk_active_route_from_payload,
    _character_route_owned_by_another_game,
    _game_route_stale_session_response,
    _game_route_closed_session_response,
    _resolve_lanlan_name,
    _parse_control_instructions,
    _parse_author_managed_control_instructions,
    _strip_ssml_like_tags,
    _check_badminton_chat_rate,
    _run_game_chat,
    _PASSIVE_GUARD_ACTIONS,
    _PASSIVE_GUARD_EXIT_TYPES,
    _passive_guard_stage_number,
    _normalize_passive_guard_result,
    _run_soccer_passive_guard_ai,
    _record_game_chat_result,
    _run_author_managed_game_chat_request,
)
from ._runtime_external import (
    _finalize_superseded_route_if_current,
    _deactivate_unstarted_route,
    _route_slot_owned_by_external,
    _start_watch_speech_takeover,
    _update_game_route_language_from_payload,
    _speak_game_line_via_project_tts,
    _normalize_game_voice_playback_gain,
    _project_tts_pipeline_state,
    _game_route_event_has_user_input,
    _mirror_game_assistant_text,
    _build_external_text_event,
    _build_external_voice_event,
    _build_external_user_event,
    _route_external_transcript_to_game,
    route_external_voice_transcript,
    is_game_route_locked,
    finalize_game_routes_for_character,
    route_external_stream_message,
    _compact_realtime_context_text,
    _complete_game_end_from_payload,
    _load_game_character_prompt_locale,
    cleanup_expired_sessions,
    _EXPIRED_ROUTE_RELEASE_MAX_ATTEMPTS,
    _EXPIRED_ROUTE_RELEASE_FAILURES_KEY,
    _drop_expired_route_states,
)


@router.post("/{game_type}/chat")
async def game_chat(game_type: str, request: Request):
    """Generic game LLM chat endpoint.

    Request body:
        session_id: str  — match/round ID
        event: dict      — game event (format defined by the frontend, passed through to the LLM)

    Response:
        line: str        — neko line
        control: dict    — optional game control instructions (mood, difficulty)
    """
    json_parse_failed = False
    try:
        data = await request.json()
    except Exception:
        data = {}
        json_parse_failed = True
    if not isinstance(data, dict):
        data = {}
        json_parse_failed = True
    validation_error = _validate_game_mutation_request(request, data)
    if validation_error is not None:
        return validation_error
    if json_parse_failed:
        return {"error": "无效的请求体"}

    session_id = str(data.get('session_id', 'default'))
    event = data.get('event', {})
    try:
        author_prompt = _normalize_author_managed_prompt(data.get("prompt"))
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail={
                "ok": False,
                "reason": "invalid_author_prompt",
                "message": str(exc),
            },
        ) from exc
    if author_prompt is not None:
        return await _run_author_managed_game_chat_request(
            game_type,
            data,
            session_id=session_id,
            event=event,
            author_prompt=author_prompt,
        )
    lanlan_name = _resolve_lanlan_name(data.get("lanlan_name"))
    state = _get_active_game_route_state(lanlan_name, game_type) if lanlan_name else None
    if not _is_badminton_game_type(game_type) and (
        not isinstance(state, dict)
        or state.get("game_route_active") is not True
        or str(state.get("session_id") or "") != session_id
    ):
        return {
            "ok": True,
            "skipped": "route_inactive",
            "reason": "route_not_active",
            "handled": False,
            "line": "",
            "control": {},
            "lanlan_name": lanlan_name,
            "method": "game_chat",
        }
    route_instance_error = _sdk_route_instance_error(state, data)
    if route_instance_error is not None:
        return {
            **route_instance_error,
            "skipped": "stale_route_instance",
            "handled": False,
            "line": "",
            "control": {},
            "lanlan_name": lanlan_name,
            "method": "game_chat",
        }
    if state and state.get("session_id") == session_id:
        _update_game_memory_enabled_from_payload(state, data, game_type=game_type)
        if isinstance(event, dict):
            _update_game_memory_enabled_from_payload(state, event, game_type=game_type)
            event = _attach_game_memory_flag_to_event(event, state, game_type=game_type)
    if _is_badminton_game_type(game_type):
        stale_result = _game_route_stale_session_response(
            state,
            session_id,
            lanlan_name=lanlan_name,
            method="game_chat",
        )
        if stale_result is not None:
            return {**stale_result, "line": "", "control": {}}
        if lanlan_name and state is None:
            return {
                "ok": True,
                "skipped": "route_inactive",
                "reason": "route_not_active",
                "handled": False,
                "line": "",
                "control": {},
                "lanlan_name": lanlan_name,
                "method": "game_chat",
            }
        if not _check_badminton_chat_rate(lanlan_name, session_id):
            return {"error": "rate_limited", "line": "", "control": {}, "retry_after": 2}
        event, validation_error = _sanitize_badminton_event(event)
        if event is None:
            return {"error": validation_error or "invalid_event", "line": "", "control": {}}
    # Only a request that is eligible to reach the game LLM may heal the live
    # manager. Stale/inactive badminton tabs must remain side-effect free even
    # when they still carry an old explicit language.
    _absorb_request_language(data, lanlan_name)
    if state and str(state.get("session_id") or "") == session_id:
        _update_game_route_language_from_payload(state, data)
    prompt_locale = _resolve_game_prompt_locale(lanlan_name, data=data)
    if isinstance(event, dict) and lanlan_name:
        event = dict(event)
        event.setdefault("lanlan_name", lanlan_name)
    result = await _run_game_chat(
        game_type,
        session_id,
        event,
        prompt_locale=prompt_locale,
        lanlan_name=lanlan_name,
        expected_route_state=state,
        expected_route_instance_id=str(
            (state or {}).get("_sdk_route_instance_id") or ""
        ),
    )
    return _record_game_chat_result(state, session_id, event, result)


@router.post("/{game_type}/passive-guard")
async def game_passive_guard(game_type: str, request: Request):
    try:
        data = await request.json()
    except Exception:
        data = {}
    if not isinstance(data, dict):
        data = {}
    validation_error = _validate_game_mutation_request(request, data)
    if validation_error is not None:
        return validation_error
    if game_type != "soccer":
        return {
            "ok": False,
            "reason": f"暂不支持 {game_type} 的 PassiveGuard",
            "recommendedAction": "observe_more",
            "exitPromptType": "none",
        }
    if not data:
        return {"ok": False, "reason": "invalid_request"}

    lanlan_name, session_id, _state, route_error = _sdk_active_route_from_payload(
        game_type,
        data,
    )
    if route_error:
        return {
            **route_error,
            "recommendedAction": "observe_more",
            "exitPromptType": "none",
        }
    normalized_data = dict(data)
    normalized_data["session_id"] = session_id
    normalized_data["lanlan_name"] = lanlan_name
    try:
        return await _run_soccer_passive_guard_ai(normalized_data, lanlan_name)
    except asyncio.TimeoutError:
        logger.warning("🎮 PassiveGuard 响应超时: sid=%s", session_id)
        return {"ok": False, "reason": "timeout", "recommendedAction": "observe_more", "exitPromptType": "none"}
    except Exception as e:
        logger.warning("🎮 PassiveGuard 判定失败: sid=%s err=%s", session_id, e, exc_info=True)
        return {"ok": False, "reason": "exception", "recommendedAction": "observe_more", "exitPromptType": "none"}


@router.post("/{game_type}/route/start")
async def game_route_start(game_type: str, request: Request):
    """Declare that the game window is open and main external inputs are hijacked."""
    from ._runtime_endpoints import _game_route_start_impl

    return await _game_route_start_impl(
        game_type,
        request,
    )


@router.get("/{game_type}/route/state")
async def game_route_state(game_type: str, lanlan_name: str = ""):
    resolved = _resolve_lanlan_name(lanlan_name)
    state = _get_active_game_route_state(resolved, game_type) if resolved else None
    return {"ok": True, "state": _public_route_state(state)}


@router.get("/route/active")
async def game_route_any_active(lanlan_name: str = ""):
    """Reconcile late subscribers with the current game window route state.

    ``game_window_state_change`` is edge-triggered, so a newly loaded or
    reconnected chat/pet subscriber can miss the historical ``opened`` event
    while a route is already active. This read-only endpoint lets init code
    query the current state and dispatch its local opened event if needed.
    """
    resolved = _resolve_lanlan_name(lanlan_name)
    state = _get_active_game_route_state(resolved) if resolved else None
    if state is None:
        # This read is the compensation path for a MISSED ``closed`` websocket
        # event, so the caller normally has no record of the route it is about
        # to clear -- and a late STT gate for that route can then re-activate
        # it on the page. Hand back the identity the backend actually
        # finalized, so the caller tombstones a provably dead route instead of
        # whatever identity the page happens to be holding (which would be a
        # guess, and tombstoning a live route rejects its real gate for good).
        ended = None
        for candidate in _game_route_states.values():
            if str(candidate.get("lanlan_name") or "") != resolved:
                continue
            if candidate.get("game_route_active") or not candidate.get("_exit_flow_started"):
                continue
            if ended is None or float(candidate.get("exit_started_at") or 0.0) > float(
                ended.get("exit_started_at") or 0.0
            ):
                ended = candidate
        if ended is None:
            return {"ok": True, "active": False}
        return {
            "ok": True,
            "active": False,
            "ended_route": {
                "game_type": str(ended.get("game_type") or ""),
                "session_id": str(ended.get("session_id") or ""),
                "sdk_route_instance_id": str(ended.get("_sdk_route_instance_id") or ""),
            },
        }
    return {
        "ok": True,
        "active": True,
        "game_type": str(state.get("game_type") or ""),
        "session_id": str(state.get("session_id") or ""),
        "lanlan_name": str(state.get("lanlan_name") or ""),
        "sdk_route_instance_id": str(state.get("_sdk_route_instance_id") or ""),
    }


@router.post("/{game_type}/route/drain")
async def game_route_drain(game_type: str, request: Request):
    """Drain backend outputs caused by hijacked main-window input for the game page."""
    try:
        data = await request.json()
    except Exception:
        data = {}
    if not isinstance(data, dict):
        data = {}
    validation_error = _validate_game_mutation_request(request, data)
    if validation_error is not None:
        return validation_error
    lanlan_name = _resolve_lanlan_name(data.get("lanlan_name"))
    state = _get_active_game_route_state(lanlan_name, game_type) if lanlan_name else None
    if not state:
        return {"ok": True, "outputs": [], "state": {"game_route_active": False}}

    session_id = str(data.get("session_id") or "")
    if session_id and session_id != str(state.get("session_id") or ""):
        return {"ok": True, "outputs": [], "state": _public_route_state(state)}
    route_instance_error = _sdk_route_instance_error(state, data)
    if route_instance_error is not None:
        return {**route_instance_error, "outputs": []}

    _absorb_request_language(data, lanlan_name)
    _update_game_route_language_from_payload(state, data)
    _update_game_memory_enabled_from_payload(state, data, game_type=game_type)
    pending_outputs = state.get("pending_outputs")
    if not isinstance(pending_outputs, list):
        pending_outputs = []
    try:
        requested_limit = int(data.get("limit") or 50)
    except (TypeError, ValueError):
        requested_limit = 50
    limit = max(1, min(requested_limit, 50))
    outputs = list(pending_outputs[:limit])
    state["pending_outputs"] = pending_outputs[limit:]
    return {"ok": True, "outputs": outputs, "state": _public_route_state(state)}


@router.post("/{game_type}/protocol")
async def game_sdk_protocol(game_type: str, request: Request):
    """Accept one bounded v1 event/state/result envelope from a connected game."""
    try:
        data = await request.json()
    except Exception:
        data = {}
    validation_error = _validate_game_mutation_request(request, data)
    if validation_error is not None:
        return validation_error
    if not isinstance(data, dict) or not data:
        return {"ok": False, "reason": "invalid_body"}


    lanlan_name, session_id, state, route_error = _sdk_active_route_from_payload(
        game_type,
        data,
    )
    if route_error is not None:
        return route_error

    protocol_version = str(
        data.get("protocolVersion") or data.get("protocol_version") or ""
    ).strip()
    kind = str(data.get("kind") or "").strip()
    message_type = str(data.get("type") or "").strip()
    sequence = data.get("sequence")
    envelope_session_id = str(data.get("sessionId") or session_id).strip()
    if protocol_version != _SDK_GAME_PROTOCOL_VERSION:
        return {"ok": False, "reason": "incompatible_version"}
    if kind not in {"event", "state", "result"}:
        return {"ok": False, "reason": "invalid_kind"}
    if not _SDK_GAME_PROTOCOL_TYPE_PATTERN.fullmatch(message_type):
        return {"ok": False, "reason": "invalid_type"}
    if not isinstance(sequence, int) or isinstance(sequence, bool) or sequence <= 0:
        return {"ok": False, "reason": "invalid_sequence"}
    if envelope_session_id != session_id:
        return {"ok": False, "reason": "session_id_mismatch"}
    try:
        payload = _sdk_bounded_json_copy(
            data.get("payload"),
            field="protocol_payload",
            maximum_bytes=_SDK_GAME_PROTOCOL_MAX_BYTES,
        )
    except ValueError as exc:
        return {"ok": False, "reason": str(exc)}

    last_sequence = int(state.get("_sdk_protocol_last_sequence") or 0)
    if sequence <= last_sequence:
        return {"ok": False, "reason": "sequence_replayed", "last_sequence": last_sequence}
    state["_sdk_protocol_last_sequence"] = sequence
    record = {
        "type": message_type,
        "sequence": sequence,
        "timestamp": data.get("timestamp"),
        "payload": payload,
    }
    if kind == "event":
        records = state.get("_sdk_protocol_events")
        if not isinstance(records, list):
            records = []
            state["_sdk_protocol_events"] = records
        records.append(record)
        if len(records) > _SDK_GAME_PROTOCOL_EVENT_LIMIT:
            del records[:-_SDK_GAME_PROTOCOL_EVENT_LIMIT]
    else:
        key = f"_sdk_protocol_{kind}s"
        records = state.get(key)
        if not isinstance(records, OrderedDict):
            records = OrderedDict()
            state[key] = records
        records.pop(message_type, None)
        records[message_type] = record
        while len(records) > _SDK_GAME_PROTOCOL_VALUE_LIMIT:
            records.popitem(last=False)
    state["last_activity"] = time.time()
    _append_game_session_debug_log(
        game_type,
        session_id,
        lanlan_name=lanlan_name,
        category="sdk_protocol",
        event="sdk_protocol_accepted",
        message="小游戏 SDK 协议消息已接收",
        details={"kind": kind, "type": message_type, "sequence": sequence},
    )
    return {
        "ok": True,
        "accepted": True,
        "kind": kind,
        "type": message_type,
        "sequence": sequence,
        "session_id": session_id,
    }


@router.post("/{game_type}/context/read")
async def game_sdk_context_read(game_type: str, request: Request):
    """Return only reviewed, bounded host context scopes to a connected game."""
    try:
        data = await request.json()
    except Exception:
        data = {}
    validation_error = _validate_game_mutation_request(request, data)
    if validation_error is not None:
        return validation_error
    if not isinstance(data, dict) or not data:
        return {"ok": False, "reason": "invalid_body"}


    lanlan_name, session_id, state, route_error = _sdk_active_route_from_payload(
        game_type,
        data,
        allow_pre_route=True,
    )
    if route_error is not None:
        return route_error
    raw_scopes = data.get("scopes")
    if (
        not isinstance(raw_scopes, list)
        or not raw_scopes
        or len(raw_scopes) > _SDK_GAME_CONTEXT_SCOPE_LIMIT
    ):
        return {"ok": False, "reason": "invalid_scopes"}
    scopes: list[str] = []
    for value in raw_scopes:
        scope = str(value or "").strip()
        if not _SDK_GAME_PROTOCOL_TYPE_PATTERN.fullmatch(scope):
            return {"ok": False, "reason": "invalid_scope"}
        if scope not in scopes:
            scopes.append(scope)

    available: dict[str, Any] = {}
    scope_metadata: dict[str, Any] = {}
    unavailable: list[str] = []
    for scope in scopes:
        if scope not in _SDK_GAME_CONTEXT_SCOPES:
            unavailable.append(scope)
            continue
        if scope == "character-public":
            language, language_resolved = await _load_game_character_prompt_locale(lanlan_name)
            available[scope] = {
                "lanlan_name": lanlan_name,
                "language": language,
                "language_preference_resolved": language_resolved,
                "game_type": game_type,
            }
        elif state is None:
            unavailable.append(scope)
        elif scope == "recent-chat-summary":
            available[scope] = {
                "summary": _normalize_short_text(
                    state.get("game_context_summary"),
                    max_chars=900,
                ),
            }
        elif scope == "current-state":
            available[scope] = state.get("last_state") if isinstance(state.get("last_state"), dict) else {}
        elif scope == "pregame-context":
            available[scope] = state.get("preGameContext") if isinstance(state.get("preGameContext"), dict) else {}
            scope_metadata[scope] = {
                "source": _normalize_short_text(state.get("pre_game_context_source"), max_chars=80),
                "error": _normalize_short_text(state.get("pre_game_context_error"), max_chars=500),
            }
    try:
        bounded = _sdk_bounded_json_copy(
            {"scopes": available, "scope_metadata": scope_metadata},
            field="context_response",
            maximum_bytes=_SDK_GAME_PROTOCOL_MAX_BYTES,
        )
    except ValueError as exc:
        return {"ok": False, "reason": str(exc)}
    return {
        "ok": True,
        "session_id": session_id,
        "scopes": bounded["scopes"],
        "scope_metadata": bounded["scope_metadata"],
        "unavailable_scopes": unavailable,
    }


@router.post("/{game_type}/memory/submit")
async def game_sdk_memory_submit(game_type: str, request: Request):
    """Accept bounded user-visible game material after host memory consent."""
    try:
        data = await request.json()
    except Exception:
        data = {}
    validation_error = _validate_game_mutation_request(request, data)
    if validation_error is not None:
        return validation_error
    if not isinstance(data, dict) or not data:
        return {"ok": False, "reason": "invalid_body"}

    lanlan_name, session_id, state, route_error = _sdk_active_route_from_payload(
        game_type,
        data,
    )
    if route_error is not None:
        return route_error
    if not _game_memory_player_interaction_enabled(state, game_type):
        return {"ok": False, "reason": "consent_required"}
    submission = data.get("submission")
    if not isinstance(submission, dict) or not submission:
        return {"ok": False, "reason": "invalid_submission"}
    if any(key not in {"events", "state", "result", "summary"} for key in submission):
        return {"ok": False, "reason": "invalid_submission_field"}
    if "events" in submission and (
        not isinstance(submission.get("events"), list)
        or len(submission.get("events") or []) > 64
    ):
        return {"ok": False, "reason": "invalid_events"}
    try:
        bounded = _sdk_bounded_json_copy(
            submission,
            field="memory_submission",
            maximum_bytes=_SDK_GAME_MEMORY_MAX_BYTES,
        )
    except ValueError as exc:
        return {"ok": False, "reason": str(exc)}

    submissions = state.get("_sdk_memory_submissions")
    if not isinstance(submissions, list):
        submissions = []
        state["_sdk_memory_submissions"] = submissions
    submissions.append(bounded)
    if len(submissions) > _SDK_GAME_MEMORY_SUBMISSION_LIMIT:
        del submissions[:-_SDK_GAME_MEMORY_SUBMISSION_LIMIT]

    if isinstance(bounded.get("state"), dict):
        state["last_state"] = bounded["state"]
    if bounded.get("summary") is not None:
        summary = bounded["summary"]
        if not isinstance(summary, str):
            summary = json.dumps(summary, ensure_ascii=False, separators=(",", ":"))
        state["game_context_summary"] = _normalize_short_text(summary, max_chars=900)
    state["last_activity"] = time.time()
    _append_game_session_debug_log(
        game_type,
        session_id,
        lanlan_name=lanlan_name,
        category="sdk_memory",
        event="sdk_memory_submitted",
        message="小游戏 SDK 可见记忆材料已提交",
        details={
            "submission_count": len(submissions),
            "event_count": len(bounded.get("events") or []),
            "has_state": isinstance(bounded.get("state"), dict),
            "has_result": isinstance(bounded.get("result"), dict),
            "has_summary": bounded.get("summary") is not None,
        },
        sensitive_possible=True,
    )
    return {
        "ok": True,
        "accepted": True,
        "session_id": session_id,
        "submission_count": len(submissions),
    }


@router.post("/{game_type}/route/voice-transcript")
async def game_route_voice_transcript(game_type: str, request: Request):
    """Accept final text from an independent STT gate and route it into the game."""
    try:
        data = await request.json()
    except Exception:
        data = {}
    validation_error = _validate_game_mutation_request(request, data)
    if validation_error is not None:
        return validation_error
    if not isinstance(data, dict) or not data:
        return {"ok": False, "reason": "invalid_body"}

    transcript = str(data.get("transcript") or data.get("text") or "").strip()
    if not transcript:
        return {"ok": False, "reason": "missing_transcript"}

    lanlan_name = _resolve_lanlan_name(data.get("lanlan_name"))
    if not lanlan_name:
        return {"ok": False, "reason": "missing_lanlan_name"}

    _resolved_name, session_id, state, route_error = _sdk_active_route_from_payload(
        game_type,
        {**data, "lanlan_name": lanlan_name},
    )
    if route_error is not None:
        return {**route_error, "handled": False}

    _absorb_request_language(data, lanlan_name)
    _update_game_route_language_from_payload(state, data)

    current_state = data.get("currentState")
    if isinstance(current_state, dict):
        state["last_state"] = current_state
    _update_route_start_state_from_payload(state, data)
    _update_game_memory_enabled_from_payload(state, data, game_type=game_type)

    handled = await route_external_voice_transcript(
        lanlan_name,
        transcript,
        request_id=str(data.get("request_id") or "") or None,
        game_type=game_type,
        session_id=session_id or None,
        expected_state=state,
    )
    return {"ok": True, "handled": handled, "state": _public_route_state(state)}


@router.post("/{game_type}/route/heartbeat")
async def game_route_heartbeat(game_type: str, request: Request):
    """Refresh the game page heartbeat used to detect missed exit cleanup."""
    try:
        data = await request.json()
    except Exception:
        data = {}
    if not isinstance(data, dict):
        data = {}
    validation_error = _validate_game_mutation_request(request, data)
    if validation_error is not None:
        return validation_error

    lanlan_name = _resolve_lanlan_name(data.get("lanlan_name"))
    state = _get_active_game_route_state(lanlan_name, game_type) if lanlan_name else None
    if not state:
        return {"ok": True, "active": False, "state": {"game_route_active": False}}

    route_lock = _get_route_lock(lanlan_name, game_type)
    async with route_lock:
        current_state = _get_active_game_route_state(lanlan_name, game_type)
        if current_state is not state or current_state.get("game_route_active") is not True:
            return {
                "ok": True,
                "active": False,
                "state": _public_route_state(current_state),
            }

        session_id = str(data.get("session_id") or "")
        if session_id and session_id != str(state.get("session_id") or ""):
            return {"ok": True, "active": False, "reason": "session_id_mismatch", "state": _public_route_state(state)}
        route_instance_error = _sdk_route_instance_error(state, data)
        if route_instance_error is not None:
            return {**route_instance_error, "active": False}

        _absorb_request_language(data, lanlan_name)
        _update_game_route_language_from_payload(state, data)

        now = time.time()
        state["last_heartbeat_at"] = now
        state["last_activity"] = now
        _touch_game_session_debug_log(game_type, str(state.get("session_id") or session_id or "default"), lanlan_name=lanlan_name)
        _update_route_visibility_from_payload(state, data)
        _update_route_start_state_from_payload(state, data)
        _update_game_memory_enabled_from_payload(state, data, game_type=game_type)
        reported_state = data.get("currentState")
        if isinstance(reported_state, dict):
            state["last_state"] = reported_state

        heartbeat_timeout = _route_heartbeat_timeout_seconds(state)
        return {
            "ok": True,
            "active": True,
            "heartbeat_interval_seconds": _GAME_ROUTE_HEARTBEAT_INTERVAL_SECONDS,
            "heartbeat_timeout_seconds": heartbeat_timeout,
            "foreground_heartbeat_timeout_seconds": _GAME_ROUTE_HEARTBEAT_TIMEOUT_SECONDS,
            "hidden_heartbeat_timeout_seconds": _GAME_ROUTE_HIDDEN_HEARTBEAT_TIMEOUT_SECONDS,
            "state": _public_route_state(state),
        }


@router.post("/{game_type}/route/end")
async def game_route_end(game_type: str, request: Request):
    """End the game route using the same cleanup contract as the public game end."""
    try:
        data = await request.json()
    except Exception:
        data = {}
    if not isinstance(data, dict):
        data = {}
    validation_error = _validate_game_mutation_request(request, data)
    if validation_error is not None:
        return validation_error
    return await _complete_game_end_from_payload(game_type, data, default_reason="route_end")


@router.post("/{game_type}/mirror-assistant")
async def game_project_mirror_assistant(game_type: str, request: Request):
    """Mirror A.line into the normal chat display without invoking TTS."""
    try:
        data = await request.json()
    except Exception:
        data = {}
    validation_error = _validate_game_mutation_request(request, data)
    if validation_error is not None:
        return validation_error
    if not isinstance(data, dict) or not data:
        return {"ok": False, "reason": "invalid_body"}

    line = _strip_ssml_like_tags(str(data.get("line") or "").strip())
    if not line:
        return {"ok": False, "reason": "missing_line"}

    lanlan_name, session_id, state, route_error = _sdk_active_route_from_payload(
        game_type,
        data,
        allow_pre_route=True,
    )
    if state is None:
        closed_response = _game_route_closed_session_response(
            data,
            session_id=session_id,
            lanlan_name=lanlan_name,
            method="project_text_mirror",
        )
        if closed_response:
            return closed_response
    if route_error:
        stale_response = _game_route_stale_session_response(
            state,
            session_id,
            lanlan_name=lanlan_name,
            method="project_text_mirror",
        )
        if stale_response:
            return stale_response
        return {
            **route_error,
            "mirrored": False,
            "lanlan_name": lanlan_name,
            "method": "project_text_mirror",
        }
    # Absorbed under the route lock below, after the ownership fence: this
    # request can still be refused as route_superseded or
    # route_owned_by_other_game, and writing mgr.user_language before that lets
    # a refused pre-route mirror switch the character's language.
    mgr = get_session_manager().get(lanlan_name)
    if not mgr:
        return {"ok": False, "reason": "no_session_manager", "lanlan_name": lanlan_name}
    event = _attach_game_memory_flag_to_event(
        data.get("event") if isinstance(data.get("event"), dict) else {},
        state,
        game_type=game_type,
    )
    source_state = state
    source_route_instance_id = str(
        (source_state or {}).get("_sdk_route_instance_id") or ""
    )
    finalize_raw = data.get("finalize_turn")
    finalize_turn = _game_route_event_has_user_input(event) if finalize_raw is None else finalize_raw is not False
    # The route lock is the irreversible publish boundary.  Lifecycle
    # teardown/start/finalize uses the same per-slot lock, so the frozen route
    # either remains authoritative through both chat publication and optional
    # turn-end, or loses before anything is emitted.  A post-await check alone
    # can only protect the dialog append; it cannot retract a websocket/sync
    # message already sent by mirror_assistant_output().
    route_lock = _get_route_lock(lanlan_name, game_type)
    async with route_lock:
        current_state = _get_active_game_route_state(lanlan_name, game_type)
        current_route_instance_id = str(
            (current_state or {}).get("_sdk_route_instance_id") or ""
        )
        if not (
            current_state is source_state
            and current_route_instance_id == source_route_instance_id
        ):
            return {
                "ok": False,
                "reason": "route_superseded",
                "mirrored": False,
                "lanlan_name": lanlan_name,
                "method": "project_text_mirror",
            }
        # Same fence as /speak: pre-route mirroring is admitted on an empty own
        # slot, which says nothing about who owns the character right now.
        if source_state is None and _character_route_owned_by_another_game(
            lanlan_name, game_type,
        ):
            return {
                "ok": False,
                "reason": "route_owned_by_other_game",
                "mirrored": False,
                "lanlan_name": lanlan_name,
                "method": "project_text_mirror",
            }
        # Admitted: this request owns the character's output right now.
        _absorb_request_language(data, lanlan_name)
        _apply_request_render_language(data, mgr)
        try:
            result = await asyncio.wait_for(
                _mirror_game_assistant_text(
                    mgr,
                    line,
                    request_id=str(data.get("request_id") or "") or None,
                    game_type=game_type,
                    session_id=session_id,
                    source=str(data.get("source") or "game_llm"),
                    turn_id=str(data.get("turn_id") or "") or None,
                    event=event,
                    finalize_turn=finalize_turn,
                ),
                timeout=_SDK_GAME_MIRROR_PUBLISH_TIMEOUT_SECONDS,
            )
        except TimeoutError:
            return {
                "ok": False,
                "reason": "mirror_timeout",
                "mirrored": False,
                "lanlan_name": lanlan_name,
                "method": "project_text_mirror",
            }
        if (
            result.get("ok")
            and current_state is not None
            and str(event.get("kind") or "") == "opening-line"
        ):
            _append_game_dialog(current_state, {
                "type": "assistant",
                "source": "opening_line",
                "kind": "opening-line",
                "line": line,
                "request_id": str(data.get("request_id") or "") or "",
            })
    result.setdefault("lanlan_name", lanlan_name)
    result.setdefault("method", "project_text_mirror")
    return result


@router.post("/{game_type}/speak")
async def game_project_speak(game_type: str, request: Request):
    """Formal B-layer output: speak A.line through the existing project TTS pipeline."""
    from ._runtime_endpoints import _game_project_speak_impl

    return await _game_project_speak_impl(
        game_type,
        request,
    )


@router.post("/{game_type}/speech/preload")
async def game_project_speech_preload(game_type: str, request: Request):
    """Silently preload caller-selected text into the official project TTS cache."""
    from ._runtime_endpoints import _game_project_speech_preload_impl

    return await _game_project_speech_preload_impl(
        game_type,
        request,
    )


@router.post("/{game_type}/realtime-context")
async def game_realtime_context(game_type: str, request: Request):
    """Inject compact game context into the active Realtime voice session.

    This is the first, deliberately simple bridge for "non-voice information
    entering Realtime". It does not require provider function-calling support;
    for Qwen it falls back to session.update via OmniRealtimeClient.prime_context.
    """
    from ._runtime_endpoints import _game_realtime_context_impl

    return await _game_realtime_context_impl(
        game_type,
        request,
    )


@router.post("/{game_type}/end")
async def game_end(game_type: str, request: Request):
    """End a game round and clean up the matching LLM session."""
    try:
        data = await request.json()
    except Exception:
        data = {}
    if not isinstance(data, dict):
        data = {}
    validation_error = _validate_game_mutation_request(request, data)
    if validation_error is not None:
        return validation_error
    return await _complete_game_end_from_payload(game_type, data, default_reason="game_end")


@router.post("/{game_type}/quick-lines")
async def game_quick_lines(game_type: str, request: Request):
    """Generate character-specific quick lines when entering a game.

    Product-wise, this is part of in-game context initialization: the backend
    tells the LLM that the current character is about to play with the user and
    asks it to generate backup short lines for that persona. On success the
    frontend replaces built-in quick lines; on failure it keeps the built-ins.

    quick-lines is the first soccer endpoint that hits the LLM before
    /route/start, so this absorbs ``i18n_language`` from the request body and
    heals mgr.user_language. Otherwise the first quick lines can inherit English
    from the global cache populated during ``start_session``.
    """
    try:
        data = await request.json()
    except Exception:
        data = {}
    if not isinstance(data, dict):
        data = {}
    validation_error = _validate_game_mutation_request(request, data)
    if validation_error is not None:
        return validation_error

    if game_type != "soccer" and not _is_badminton_game_type(game_type):
        return {"ok": False, "error": f"暂不支持 {game_type} 的快路径文案生成", "lines": {}}

    fallback_language = None
    session_id = ""
    requested_name = ""
    try:
        session_id = str(data.get("session_id") or data.get("sessionId") or "").strip()
        try:
            current_name = _get_current_character_info().get("lanlan_name") or ""
        except Exception:
            current_name = ""
        requested_name = _resolve_lanlan_name(data.get("lanlan_name") or current_name)
        # quick-lines is the first LLM endpoint in the soccer flow: explicit preference can synchronize to session,
        # while render-only fallback selects only this template, preventing the first dialogue batch from using stale cached language.
        # Resolve full codes consistently so soccer and badminton preserve regional variants such as zh-TW.
        language = _resolve_game_prompt_locale(requested_name, data=data)
        char_info = _get_character_info(requested_name)
        fallback_language = language
        cache_key = ""
        if _is_badminton_game_type(game_type):
            cache_lanlan = _normalize_short_text(
                char_info.get("lanlan_name") or requested_name or "",
                max_chars=80,
            )
            cache_lang = _normalize_short_text(language or "", max_chars=20)
            cache_mode = _normalize_badminton_mode(data.get("mode"))
            cache_key = f"{cache_lanlan}:{cache_lang}:{cache_mode}"
            cached = _badminton_quick_lines_cache.get(cache_key)
            if cached:
                _badminton_quick_lines_cache.move_to_end(cache_key)
                _append_game_session_debug_log(
                    game_type,
                    session_id,
                    lanlan_name=requested_name,
                    category="quick_lines",
                    event="quick_lines_cached",
                    message="游戏快路径台词命中缓存",
                    details={"character": char_info["lanlan_name"], "mode": cache_mode, "keys": sorted(cached.keys())},
                )
                return {
                    "ok": True,
                    "character": char_info["lanlan_name"],
                    "lines": cached,
                    "missing": [],
                    "cached": True,
                }
        if _is_badminton_game_type(game_type):
            prompt_template = get_badminton_quick_lines_prompt(language, mode=cache_mode)
            user_prompt = get_badminton_quick_lines_user_prompt(language, mode=cache_mode)
            allowed_keys = _BADMINTON_QUICK_LINE_KEYS
        else:
            prompt_template = get_soccer_quick_lines_prompt(language)
            user_prompt = get_soccer_quick_lines_user_prompt(language)
            allowed_keys = _SOCCER_QUICK_LINE_KEYS
        prompt = prompt_template.format(
            name=char_info['lanlan_name'],
            personality=char_info['lanlan_prompt'],
        )

        from utils.file_utils import robust_json_loads
        from utils.llm_client import HumanMessage, SystemMessage, create_chat_llm_async
        from utils.token_tracker import set_call_type

        set_call_type("game_quick_lines")
        llm = await create_chat_llm_async(
            char_info['model'],
            char_info['base_url'],
            char_info['api_key'],
            provider_type=char_info.get('provider_type'),
            max_completion_tokens=800,
            timeout=20,
        )
        async with llm:
            result = await llm.ainvoke([  # noqa: LLM_INPUT_BUDGET  # game-session-scoped input (snapshot / history / archive / config), bounded by a single finite game; not external free-text. Deeper per-field truncation tracked as a game-domain follow-up.
                SystemMessage(content=prompt),
                HumanMessage(content=user_prompt),
            ])

        raw = _strip_json_fence(str(result.content or ""))
        parsed = robust_json_loads(raw)
        lines = _normalize_quick_lines(parsed, allowed_keys)
        if _is_badminton_game_type(game_type):
            if cache_key:
                _badminton_quick_lines_cache[cache_key] = lines
                _badminton_quick_lines_cache.move_to_end(cache_key)
                while len(_badminton_quick_lines_cache) > _BADMINTON_QUICK_LINES_CACHE_MAX:
                    _badminton_quick_lines_cache.popitem(last=False)
        missing = sorted(allowed_keys - set(lines.keys()))

        logger.info(
            "🎮 生成游戏快路径台词: game=%s character=%s keys=%d missing=%s",
            game_type, char_info['lanlan_name'], len(lines), missing,
        )
        _append_game_session_debug_log(
            game_type,
            session_id,
            lanlan_name=requested_name,
            category="quick_lines",
            event="quick_lines_completed",
            message="游戏快路径台词生成完成",
            details={
                "character": char_info["lanlan_name"],
                "keys": sorted(lines.keys()),
                "missing": missing,
                "raw_length": len(raw),
            },
            sensitive_possible=True,
        )
        return {
            "ok": bool(lines),
            "character": char_info['lanlan_name'],
            "lines": lines,
            "missing": missing,
            "raw": raw[:1200],
        }
    except Exception as e:
        logger.warning("🎮 生成游戏快路径台词失败: game=%s err=%s", game_type, e, exc_info=True)
        _append_game_session_debug_log(
            game_type,
            session_id,
            lanlan_name=requested_name,
            level="warning",
            category="quick_lines",
            event="quick_lines_failed",
            message="游戏快路径台词生成失败",
            details={"error_type": type(e).__name__, "error": str(e)},
        )
        if _is_badminton_game_type(game_type):
            return {
                "ok": True,
                "error": str(e),
                "lines": _get_badminton_quick_lines_fallback(fallback_language),
                "fallback": True,
            }
        return {"ok": False, "error": str(e), "lines": {}}


@router.get("/{game_type}/characters")
async def game_character_names(game_type: str):
    """Expose only bounded display names from the existing character registry."""
    characters = await asyncio.to_thread(get_config_manager().load_characters)
    nekos = characters.get("猫娘", {}) if isinstance(characters, dict) else {}
    if not isinstance(nekos, dict):
        return {"names": []}
    if len(nekos) > 256:
        raise HTTPException(status_code=413, detail="character_list_too_large")
    names = []
    for name in nekos:
        if not isinstance(name, str) or not name.strip() or name != name.strip() or len(name) > 128:
            raise HTTPException(status_code=422, detail="invalid_character_name")
        names.append(name)
    return {"names": names}


@router.get("/{game_type}/character")
async def game_character(game_type: str, request: Request = None):
    """Return current character information for model replacement.

    The response includes the current model type and frontend-addressable model
    paths resolved by the host. Each mini game chooses the renderer it supports
    without redefining the current character's model-selection policy.
    """
    try:
        config_manager = get_config_manager()
        characters = await asyncio.to_thread(config_manager.load_characters)
        requested_name = (
            str(request.query_params.get('lanlan_name') or '').strip()
            if request is not None
            else ''
        )
        all_nekos = characters.get('猫娘', {}) if isinstance(characters, dict) else {}
        current_name = (
            requested_name
            if requested_name and isinstance(all_nekos, dict) and requested_name in all_nekos
            else characters.get('当前猫娘', '')
        )
        neko_data = characters.get('猫娘', {}).get(current_name, {})

        # Get _reserved.avatar configuration.
        reserved = neko_data.get('_reserved', {})
        avatar = reserved.get('avatar', {}) if isinstance(reserved, dict) else {}
        if not isinstance(avatar, dict):
            avatar = {}

        model_type = avatar.get('model_type', '') if isinstance(avatar, dict) else ''
        live3d_sub_type = avatar.get('live3d_sub_type', '') if isinstance(avatar, dict) else ''
        model_type = neko_data.get('model_type') or model_type
        live3d_sub_type = neko_data.get('live3d_sub_type') or live3d_sub_type

        # Extract each model type's path.
        live2d_path = ''
        mmd_path = ''
        vrm_path = ''
        pngtuber_path = ''

        if isinstance(avatar, dict):
            pngtuber_info = avatar.get('pngtuber', {})
            if isinstance(pngtuber_info, dict):
                raw_png = pngtuber_info.get('idle_image', '')
                if isinstance(raw_png, str) and len(raw_png) <= 2048:
                    from ..config_router.page_config import _resolve_pngtuber_image_path

                    pngtuber_path = await asyncio.to_thread(
                        _resolve_pngtuber_image_path, raw_png, config_manager, current_name,
                    )
            # The canonical resolver owns legacy aliases and fallback policy,
            # including malformed/missing reserved Live2D subobjects.
            if isinstance(neko_data, dict):
                # Live2D may come from static, user imports, CFA fallback directories, or Workshop.
                # Main Live2D keeps the canonical default model; backups for other main types must not impersonate the global default character.
                from ..characters_router import get_current_live2d_model

                try:
                    model_response = await get_current_live2d_model(current_name)
                    response_body = getattr(model_response, 'body', b'')
                    if response_body:
                        model_payload = json.loads(response_body.decode('utf-8'))
                        model_info = model_payload.get('model_info') or {}
                        if not (model_info.get('is_fallback') is True and model_type in (
                            'vrm', 'mmd', 'pngtuber', 'live3d',
                        )):
                            live2d_path = model_info.get('path', '')
                except Exception as exc:
                    logger.warning("🎮 Live2D 模型路径解析失败: %s", type(exc).__name__)

            mmd_info = avatar.get('mmd', {})
            if not isinstance(mmd_info, dict):
                mmd_info = {}
            # Match the trusted provider's legacy character projection.
            raw_mmd = neko_data.get('mmd')
            if not isinstance(raw_mmd, str) or not raw_mmd.strip():
                raw_mmd = mmd_info.get('model_path', '')
            if not raw_mmd and (model_type == 'mmd' or (
                model_type == 'live3d' and live3d_sub_type == 'mmd'
            )):
                raw_mmd = neko_data.get('model_path', '')
            if isinstance(raw_mmd, str) and raw_mmd.strip() and len(raw_mmd) <= 2048:
                from ..config_router.page_config import _resolve_mmd_path

                mmd_path = await asyncio.to_thread(
                    _resolve_mmd_path, raw_mmd.strip().replace('\\', '/'), config_manager, current_name,
                )

            from utils.config_manager.reserved_schema import get_reserved

            raw_vrm = get_reserved(neko_data, 'avatar', 'vrm', 'model_path',
                                   default='', legacy_keys=('vrm',))
            if isinstance(raw_vrm, str) and raw_vrm.strip() and len(raw_vrm) <= 2048:
                from ..config_router import _resolve_vrm_path

                vrm_path = await asyncio.to_thread(
                    _resolve_vrm_path, raw_vrm.strip(), config_manager, current_name,
                )

        language, language_preference_resolved = (
            await _load_game_character_prompt_locale(current_name)
        )
        return {
            'lanlan_name': current_name,
            'language': language,
            'language_preference_resolved': language_preference_resolved,
            'model_type': model_type,
            'live3d_sub_type': live3d_sub_type,
            'live2d_path': live2d_path,
            'mmd_path': mmd_path,
            'vrm_path': vrm_path,
            'pngtuber_path': pngtuber_path,
        }
    except Exception as e:
        logger.error("🎮 获取角色信息失败: %s", e)
        return {"error": str(e)}
