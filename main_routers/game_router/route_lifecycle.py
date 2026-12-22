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

"""Adapter for game-route transitions and the per-route context organizer.

The shared route map remains owned by utils.game_route_state. This facade
binds the session manager and delivery adapters, and keeps WebSocket pushes
and client-type detection outside the services.
"""

from __future__ import annotations

import asyncio
import re  # noqa: F401
import time  # noqa: F401
import uuid  # noqa: F401
from typing import Any

from config.prompts._gender import prompt_character
from config.ws_events import WsEventType

from services.game.runtime import lifecycle as _lifecycle
from services.game.runtime import organizer as _organizer
from services.game.runtime.lifecycle import (  # noqa: F401
    _GAME_ROUTE_ACTIVATION_LOG_LIMIT,
    _GAME_ROUTE_HEARTBEAT_INTERVAL_SECONDS,
    _GAME_ROUTE_HEARTBEAT_SWEEP_SECONDS,
    _GAME_ROUTE_OUTPUT_LIMIT,
    _TAKEOVER_CALLBACK_INBOX_KEY,
    _TAKEOVER_LEASE_KEY,
    _TAKEOVER_TOKEN_KEY,
    _append_game_output,
    _append_route_activation,
    _clear_route_activity_flags,
    _release_game_route_lease,
    _update_game_memory_enabled_from_payload,
    _update_route_start_state_from_payload,
    _update_route_visibility_from_payload,
)
from services.game.runtime.organizer import (  # noqa: F401
    _game_context_pending_dialogues,
    _game_context_recent_id_limit,
    _next_game_dialog_id,
    _should_schedule_game_context_organizer,
    _sync_game_dialog_seq_from_id,
)
from utils import game_route_state
from utils.game_route_state import (  # noqa: F401
    _GAME_ROUTE_HEARTBEAT_TIMEOUT_SECONDS,
    _GAME_ROUTE_HIDDEN_HEARTBEAT_TIMEOUT_SECONDS,
    _game_route_states,
    _route_state_key,
)
from utils.takeover_lease import (  # noqa: F401
    TakeoverKind,
    TakeoverLease,
    get_takeover_lease_registry,
)

from ..shared_state import get_session_manager
from ._shared import (  # noqa: F401
    _DEFAULT_LAST_FULL_DIALOGUE_COUNT,
    _coerce_payload_bool,
    _coerce_payload_float,
    _normalize_short_text,
    logger,
)
from .game_context import (  # noqa: F401
    _GAME_CONTEXT_FAILURE_FALLBACK_KEEP_COUNT,
    _GAME_CONTEXT_FAILURE_VISIBLE_WINDOW_MAX_COUNT,
    _GAME_CONTEXT_FINALIZE_WAIT_SECONDS,
    _GAME_CONTEXT_ORGANIZE_TRIGGER_COUNT,
    _GAME_CONTEXT_RECENT_KEEP_COUNT,
    _GAME_CONTEXT_RECENT_WINDOW_MAX_COUNT,
    _dialog_id_index,
    _empty_game_context_signals,
    _merge_game_context_signals,
    _normalize_game_context_organizer_state,
    _run_game_context_organizer_ai,
)
from .memory_policy import (  # noqa: F401
    _DEFAULT_BADMINTON_GAME_MEMORY_ENABLED,
    _DEFAULT_GAME_MEMORY_TAIL_COUNT,
    _DEFAULT_SOCCER_GAME_MEMORY_ENABLED,
    _GAME_MEMORY_ARCHIVE_OWNER_GENERIC,
    _game_memory_policy_fields,
    _game_memory_policy_from_payload,
    _normalize_game_memory_type,
)


def _resolve_callback_ack(callback: dict, delivered: bool) -> None:
    from main_logic.proactive_delivery import resolve_callback_delivery_ack

    resolve_callback_delivery_ack(callback, delivered)


# Keep the original names imported by the route facade and drawing-guess sessions.
_route_heartbeat_expired = game_route_state._route_heartbeat_expired
_route_heartbeat_timeout_seconds = game_route_state._route_heartbeat_timeout_seconds
_route_liveness_at = game_route_state._route_liveness_at


_GAME_WINDOW_STATE_CHANGE_PUSH_TIMEOUT_SECONDS = 2.0


def _close_takeover_callback_inbox(state: dict, mgr=None, *, handoff: bool = True) -> None:
    _lifecycle._close_takeover_callback_inbox(
        state, mgr, handoff=handoff, log=logger, resolve_ack_fn=_resolve_callback_ack
    )


def _release_route_takeover(state: dict, mgr=None) -> bool:
    return _lifecycle._release_route_takeover(state, mgr, close_inbox_fn=_close_takeover_callback_inbox)


async def _push_game_window_state_change(
    mgr,
    *,
    action: str,
    character_name: str,
    game_type: str,
    session_id: str = "",
    route_instance_id: str = "",
) -> None:
    """Broadcast the 'game window opened/closed' WS event so the chat.html / pet
    multi-windows can collapse / restore in sync (user-level UX linkage; not
    involved in any game-route state decisions, purely drives frontend layout).

    Single source of truth: ``game_route_start`` pushes ``opened`` after
    activation, and ``_finalize_game_route_state_inner`` pushes ``closed`` after
    flipping the state to inactive. All finalize paths (/route/end / heartbeat
    sweep / supersede) go through the inner helper, keeping coverage in sync
    with ``is_game_route_active`` — the frontend never ends up in an orphaned
    "game already over but the UI is still locked collapsed" state.

    Multi-window forwarding relies on the existing ``WS_PROXY_CHANNELS.RAW_MESSAGE``
    IPC (the pet main window receives WS → the forwarder relays it to chat.html),
    the same bus as mini_game_invite_resolved; no new IPC channel needed.
    """
    if not mgr or not character_name:
        return
    payload: dict[str, Any] = WsEventType.GAME_WINDOW_STATE_CHANGE.frame(
        action=action,
        lanlan_name=character_name,
        game_type=game_type,
    )
    if session_id:
        payload["session_id"] = session_id
    if route_instance_id:
        payload["sdk_route_instance_id"] = route_instance_id
    try:
        ws = getattr(mgr, "websocket", None)
        if ws is None or not hasattr(ws, "send_json"):
            return
        client_state = getattr(ws, "client_state", None)
        if client_state is not None and client_state != client_state.CONNECTED:
            return
        await asyncio.wait_for(
            ws.send_json(payload),
            timeout=_GAME_WINDOW_STATE_CHANGE_PUSH_TIMEOUT_SECONDS,
        )
    except Exception as exc:
        logger.warning(
            "game_window_state_change WS push failed (action=%s, game=%s, lanlan=%s): %s",
            action,
            game_type,
            character_name,
            exc,
        )


_GAME_ROUTE_SPEECH_CANCEL_PUSH_TIMEOUT_SECONDS = 2.0


async def _push_game_speech_cancel(
    mgr,
    *,
    character_name: str,
    game_type: str,
    session_id: str,
    route_instance_id: str,
    speech_correlation_id: str,
) -> None:
    """Cancel browser-buffered audio owned by one exact SDK speech request."""
    correlation_id = str(speech_correlation_id or "").strip()[:128]
    if not mgr or not character_name or not correlation_id:
        return
    payload: dict[str, Any] = WsEventType.GAME_ROUTE_SPEECH_CANCEL.frame(
        lanlan_name=character_name,
        game_type=game_type,
        session_id=session_id,
        sdk_speech_correlation_id=correlation_id,
    )
    if route_instance_id:
        payload["sdk_route_instance_id"] = route_instance_id
    try:
        ws = getattr(mgr, "websocket", None)
        if ws is None or not hasattr(ws, "send_json"):
            return
        client_state = getattr(ws, "client_state", None)
        if client_state is not None and client_state != client_state.CONNECTED:
            return
        await asyncio.wait_for(
            ws.send_json(payload),
            timeout=_GAME_ROUTE_SPEECH_CANCEL_PUSH_TIMEOUT_SECONDS,
        )
    except Exception as exc:
        logger.warning(
            "game_route_speech_cancel WS push failed (game=%s, session=%s, lanlan=%s): %s",
            game_type,
            session_id,
            character_name,
            exc,
        )


def _detect_before_game_external_state(mgr: Any) -> tuple[str, bool]:
    """Return (mode, active) for the current ordinary external session."""
    if not mgr or not getattr(mgr, "is_active", False):
        return "none", False
    session = getattr(mgr, "session", None)
    try:
        from main_logic.omni_offline_client import OmniOfflineClient
        from main_logic.omni_realtime_client import OmniRealtimeClient
    except Exception:
        return str(getattr(mgr, "input_mode", "") or "none"), True
    if isinstance(session, OmniRealtimeClient):
        return "audio", True
    if isinstance(session, OmniOfflineClient):
        return "text", True
    return str(getattr(mgr, "input_mode", "") or "none"), True


def _find_game_route_state_for_session(
    game_type: str,
    session_id: str,
    character_name: str | None = None,
) -> dict | None:
    return _lifecycle._find_game_route_state_for_session(
        game_type, session_id, character_name, route_states=_game_route_states
    )


def _build_route_state(
    game_type: str,
    session_id: str,
    character_name: str,
    last_full_dialogue_count: int | None = None,
) -> dict:
    return _lifecycle._build_route_state(
        game_type,
        session_id,
        character_name,
        last_full_dialogue_count,
        detect_external_fn=_detect_before_game_external_state,
        session_manager_fn=get_session_manager,
    )


def _activate_game_route(
    game_type: str,
    session_id: str,
    character_name: str,
    last_full_dialogue_count: int | None = None,
    *,
    allow_same_kind_supersede: bool = True,
) -> dict:
    return _lifecycle._activate_game_route(
        game_type,
        session_id,
        character_name,
        last_full_dialogue_count,
        allow_same_kind_supersede=allow_same_kind_supersede,
        log=logger,
        route_states=_game_route_states,
        build_state_fn=_build_route_state,
    )


def _apply_game_context_failure_fallback(
    state: dict,
    pending: list[dict],
    *,
    reason: str,
) -> bool:
    return _organizer._apply_game_context_failure_fallback(state, pending, reason=reason, log=logger)


def _set_game_context_recent_ids(state: dict, dialogues: list[dict] | None = None) -> None:
    _organizer._set_game_context_recent_ids(state, dialogues, log=logger)


def _maybe_schedule_game_context_organizer(state: dict) -> None:
    _organizer._maybe_schedule_game_context_organizer(state, run_task_fn=_run_game_context_organizer_task)


def _append_game_dialog(state: dict, item: dict) -> None:
    _organizer._append_game_dialog(
        state, item, log=logger, schedule_fn=_maybe_schedule_game_context_organizer
    )


def _apply_game_context_organizer_success(state: dict, snapshot: list[dict], result: dict) -> None:
    _organizer._apply_game_context_organizer_success(state, snapshot, result, log=logger)


def _apply_game_context_organizer_failure(state: dict, snapshot: list[dict], error: Exception) -> None:
    _organizer._apply_game_context_organizer_failure(state, snapshot, error, log=logger)


async def _run_game_context_organizer_task(state: dict, snapshot: list[dict]) -> None:
    with prompt_character(state.get("lanlan_name")):
        await _organizer._run_game_context_organizer_task(
            state,
            snapshot,
            log=logger,
            organize_fn=_run_game_context_organizer_ai,
            schedule_fn=_maybe_schedule_game_context_organizer,
        )


async def _settle_game_context_organizer_before_archive(state: dict) -> None:
    await _organizer._settle_game_context_organizer_before_archive(
        state, log=logger, wait_seconds=_GAME_CONTEXT_FINALIZE_WAIT_SECONDS
    )


async def _cancel_game_context_organizer_before_disabled_archive(state: dict) -> None:
    await _organizer._cancel_game_context_organizer_before_disabled_archive(state, log=logger)
