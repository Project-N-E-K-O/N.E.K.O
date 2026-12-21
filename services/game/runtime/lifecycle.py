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

"""Route creation, lease ownership, activity and bounded output queues."""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Callable
from typing import Any

from utils.game_route_state import (
    _GAME_ROUTE_HEARTBEAT_TIMEOUT_SECONDS,
    _GAME_ROUTE_HIDDEN_HEARTBEAT_TIMEOUT_SECONDS,
    _route_state_key,
)
from utils.takeover_lease import (
    TakeoverKind,
    TakeoverLease,
    get_takeover_lease_registry,
)

from ..common import (
    _DEFAULT_LAST_FULL_DIALOGUE_COUNT,
    _coerce_payload_bool,
    _coerce_payload_float,
)
from ..context import _empty_game_context_signals
from ..memory_policy import (
    _DEFAULT_BADMINTON_GAME_MEMORY_ENABLED,
    _DEFAULT_GAME_MEMORY_TAIL_COUNT,
    _DEFAULT_SOCCER_GAME_MEMORY_ENABLED,
    _GAME_MEMORY_ARCHIVE_OWNER_GENERIC,
    _game_memory_policy_fields,
    _game_memory_policy_from_payload,
    _normalize_game_memory_type,
)

_GAME_ROUTE_ACTIVATION_LOG_LIMIT = 32


# Route-state slot for the inbox behind SessionManager._takeover_callback_sink.
_TAKEOVER_CALLBACK_INBOX_KEY = "_takeover_callback_inbox"


# Route-state slot for the SessionManager.acquire_takeover token; every exit
# path releases exactly this token (a stale token releases nothing).
_TAKEOVER_TOKEN_KEY = "_takeover_token"


# Route-state slot for the explicit TakeoverKind.GAME TakeoverLease handle.
_TAKEOVER_LEASE_KEY = "_takeover_lease"


def _release_game_route_lease(state: dict) -> bool:
    """Release the TakeoverLease bound to ``state`` if it still owns the character slot."""
    lease = state.pop(_TAKEOVER_LEASE_KEY, None)
    if isinstance(lease, TakeoverLease):
        return lease.release()
    character_name = str(state.get("lanlan_name") or "")
    if not character_name:
        return False
    existing = get_takeover_lease_registry().get_exclusive_lease(character_name, kind=TakeoverKind.GAME)
    if existing is not None and existing.payload.get("state") is state:
        return existing.release()
    return False


def _clear_route_activity_flags(state: dict) -> None:
    """Flip every route-activity flag off (exit flow and unstarted rollback)."""
    state["game_route_active"] = False
    state["game_external_voice_route_active"] = False
    state["game_external_text_route_active"] = False
    state["heartbeat_enabled"] = False
    lease = state.get(_TAKEOVER_LEASE_KEY)
    if isinstance(lease, TakeoverLease):
        lease.enter_draining()


def _close_takeover_callback_inbox(
    state: dict,
    mgr=None,
    *,
    handoff: bool = True,
    log: logging.Logger,
    resolve_ack_fn: Callable[[dict, bool], None],
) -> None:
    """Close this route's takeover inbox; recent cues return to ordinary delivery.

    Call after the takeover flags are cleared, so resubmitted cues are queued
    for normal proactive delivery instead of the closed sink. With
    ``handoff=False`` (another owner holds the takeover by now) the cues are
    declined instead: resubmitting them would land in that owner's sink.
    """
    close = getattr(state.get(_TAKEOVER_CALLBACK_INBOX_KEY), "close", None)
    if not callable(close):
        return
    submit = getattr(mgr, "submit_proactive_callback", None) if handoff else None
    for callback in close() or ():
        if callable(submit):
            try:
                submit(
                    callback,
                    priority=callback.get("priority", 0),
                    coalesce_key=callback.get("coalesce_key") or None,
                )
                continue
            except Exception as exc:
                log.warning("takeover inbox handoff failed: %s", type(exc).__name__)
        resolve_ack_fn(callback, False)


def _release_route_takeover(state: dict, mgr=None, *, close_inbox_fn: Callable[..., None]) -> bool:
    """Release this route's takeover and settle its parked callbacks.

    The one release step shared by the exit flow and the stale-state sweep.
    Only the route's own token releases the takeover, so one another owner
    (or a newer route) holds by now stays in place. Parked cues are handed
    back only when nobody holds the takeover afterwards; otherwise they are
    declined, since they answer the route that ended, not the one that took
    over. Returns that same "nobody else holds it" verdict (``handoff``):
    when it is False the newer owner's side effects (e.g. its voice lease)
    must be left alone too.
    """
    takeover_token = state.get(_TAKEOVER_TOKEN_KEY)
    if mgr is not None:
        released = mgr.release_takeover(takeover_token)
        # Drop the token only after the release call returned: if the release
        # raised, the token stays on the state so a later sweep can still release it.
        state.pop(_TAKEOVER_TOKEN_KEY, None)
        _release_game_route_lease(state)
    else:
        released = False
        # Release the lease before dropping the token so any lease on_release hook
        # still sees the token as current and unmutes the bound SessionManager.
        try:
            _release_game_route_lease(state)
        finally:
            state.pop(_TAKEOVER_TOKEN_KEY, None)
    takeover_owner = getattr(mgr, "takeover_owner", None)
    handoff = released or not callable(takeover_owner) or takeover_owner() is None
    close_inbox_fn(state, mgr, handoff=handoff)
    return handoff


_GAME_ROUTE_OUTPUT_LIMIT = 50


_GAME_ROUTE_HEARTBEAT_INTERVAL_SECONDS = 2.5


_GAME_ROUTE_HEARTBEAT_SWEEP_SECONDS = 2.0


def _find_game_route_state_for_session(
    game_type: str, session_id: str, character_name: str | None = None, *, route_states: dict
) -> dict | None:
    for state in route_states.values():
        if (
            str(state.get("game_type") or "") == str(game_type or "")
            and str(state.get("session_id") or "") == str(session_id or "")
            and (not character_name or str(state.get("lanlan_name") or "") == str(character_name or ""))
        ):
            return state
    return None


def _build_route_state(
    game_type: str,
    session_id: str,
    character_name: str,
    last_full_dialogue_count: int | None = None,
    *,
    detect_external_fn: Callable[[Any], tuple[str, bool]],
    session_manager_fn: Callable[[], Any],
) -> dict:
    session_manager = session_manager_fn()
    mgr = session_manager.get(character_name)
    before_mode, before_active = detect_external_fn(mgr)
    try:
        keep_last = int(last_full_dialogue_count or _DEFAULT_LAST_FULL_DIALOGUE_COUNT)
    except (TypeError, ValueError):
        keep_last = _DEFAULT_LAST_FULL_DIALOGUE_COUNT
    keep_last = max(1, min(keep_last, 50))

    now = time.time()
    return {
        "game_type": game_type,
        "session_id": session_id,
        "lanlan_name": character_name,
        # Unique per activation: a restart with the same game type and session
        # id (e.g. the default session) is still a different route instance.
        "_route_activation_id": uuid.uuid4().hex,
        "before_game_external_mode": before_mode,
        "before_game_external_active": before_active,
        "game_route_active": True,
        "game_external_voice_route_active": False,
        "game_external_text_route_active": False,
        "game_input_mode": "none",
        "activation_source": "game_event",
        "external_suspended_by_game": False,
        "should_resume_external_on_exit": before_mode == "audio" and before_active,
        "game_input_activation_log": [],
        "game_dialog_log": [],
        "game_dialog_seq": 0,
        "pending_outputs": [],
        "game_context_summary": "",
        "game_context_signals": _empty_game_context_signals(),
        "game_context_recent_ids": [],
        "game_context_organizer": {
            "running": False,
            "degraded": False,
            "failure_count": 0,
            "last_organized_id": "",
            "source": None,
            "error": "",
        },
        "game_last_full_dialogue_count": keep_last,
        "game_memory_tail_count": _DEFAULT_GAME_MEMORY_TAIL_COUNT,
        "soccer_game_memory_enabled": _DEFAULT_SOCCER_GAME_MEMORY_ENABLED,
        "soccer_game_memory_player_interaction_enabled": _DEFAULT_SOCCER_GAME_MEMORY_ENABLED,
        "soccer_game_memory_event_reply_enabled": _DEFAULT_SOCCER_GAME_MEMORY_ENABLED,
        "soccer_game_memory_archive_enabled": _DEFAULT_SOCCER_GAME_MEMORY_ENABLED,
        "soccer_game_memory_postgame_context_enabled": _DEFAULT_SOCCER_GAME_MEMORY_ENABLED,
        "badminton_game_memory_enabled": _DEFAULT_BADMINTON_GAME_MEMORY_ENABLED,
        "badminton_game_memory_player_interaction_enabled": _DEFAULT_BADMINTON_GAME_MEMORY_ENABLED,
        "badminton_game_memory_event_reply_enabled": _DEFAULT_BADMINTON_GAME_MEMORY_ENABLED,
        "badminton_game_memory_archive_enabled": _DEFAULT_BADMINTON_GAME_MEMORY_ENABLED,
        "badminton_game_memory_postgame_context_enabled": _DEFAULT_BADMINTON_GAME_MEMORY_ENABLED,
        "game_memory_enabled": _DEFAULT_SOCCER_GAME_MEMORY_ENABLED,
        "game_memory_player_interaction_enabled": _DEFAULT_SOCCER_GAME_MEMORY_ENABLED,
        "game_memory_event_reply_enabled": _DEFAULT_SOCCER_GAME_MEMORY_ENABLED,
        "game_memory_archive_enabled": _DEFAULT_SOCCER_GAME_MEMORY_ENABLED,
        "game_memory_archive_owner": _GAME_MEMORY_ARCHIVE_OWNER_GENERIC,
        "game_memory_postgame_context_enabled": _DEFAULT_SOCCER_GAME_MEMORY_ENABLED,
        "last_state": {},
        "finalScore": {},
        "preGameContext": {},
        "pre_game_context_source": "",
        "pre_game_context_error": "",
        "nekoInitiated": False,
        "nekoInviteText": "",
        "game_started": False,
        "game_started_at": None,
        "game_started_elapsed_ms": None,
        "game_exit_started_elapsed_ms": None,
        "accidental_game_entry_exit": False,
        "created_at": now,
        "last_activity": now,
        "heartbeat_enabled": True,
        "last_heartbeat_at": now,
        "heartbeat_interval_seconds": _GAME_ROUTE_HEARTBEAT_INTERVAL_SECONDS,
        "heartbeat_timeout_seconds": _GAME_ROUTE_HEARTBEAT_TIMEOUT_SECONDS,
        "hidden_heartbeat_timeout_seconds": _GAME_ROUTE_HIDDEN_HEARTBEAT_TIMEOUT_SECONDS,
        "page_visible": True,
        "visibility_state": "visible",
    }


def _activate_game_route(
    game_type: str,
    session_id: str,
    character_name: str,
    last_full_dialogue_count: int | None = None,
    *,
    allow_same_kind_supersede: bool = True,
    log: logging.Logger,
    route_states: dict,
    build_state_fn: Callable[..., dict],
) -> dict:
    state = build_state_fn(game_type, session_id, character_name, last_full_dialogue_count)
    lease = get_takeover_lease_registry().acquire(
        character_name,
        TakeoverKind.GAME,
        owner_id=str(session_id or game_type or ""),
        allow_same_kind_supersede=allow_same_kind_supersede,
        payload={"state": state},
    )
    state[_TAKEOVER_LEASE_KEY] = lease
    try:
        route_states[_route_state_key(character_name, game_type)] = state
    except BaseException:
        state.pop(_TAKEOVER_LEASE_KEY, None)
        lease.release()
        raise
    log.info(
        "🎮 游戏路由已激活: game=%s session=%s lanlan=%s before=%s active=%s",
        game_type,
        session_id,
        character_name,
        state["before_game_external_mode"],
        state["before_game_external_active"],
    )
    return state


def _append_route_activation(state: dict, source: str, mode: str, detail: dict | None = None) -> None:
    state["game_input_mode"] = mode
    state["activation_source"] = source
    state["last_activity"] = time.time()
    if mode == "voice":
        state["game_external_voice_route_active"] = True
    elif mode == "text":
        state["game_external_text_route_active"] = True

    clean_detail = detail or {}
    log = state.setdefault("game_input_activation_log", [])
    if not isinstance(log, list):
        log = []
        state["game_input_activation_log"] = log

    # Raw realtime audio arrives as a high-frequency chunk stream.  The
    # activation log records route mode changes, not every chunk.
    if not clean_detail:
        for item in reversed(log):
            if (
                isinstance(item, dict)
                and item.get("source") == source
                and item.get("mode") == mode
                and not item.get("detail")
            ):
                item["ts"] = state["last_activity"]
                return

    log.append(
        {
            "source": source,
            "mode": mode,
            "detail": clean_detail,
            "ts": state["last_activity"],
        }
    )
    if len(log) > _GAME_ROUTE_ACTIVATION_LOG_LIMIT:
        del log[:-_GAME_ROUTE_ACTIVATION_LOG_LIMIT]


def _append_game_output(state: dict, output: dict) -> None:
    # B2: once finalize has started, ``pending_outputs`` will never be
    # drained again (the route is exiting, the game page won't ``/drain``
    # any further). Late writes accumulate into oblivion.
    if state.get("_exit_flow_started"):
        return
    pending = state.setdefault("pending_outputs", [])
    pending.append(output)
    del pending[:-_GAME_ROUTE_OUTPUT_LIMIT]
    state["last_activity"] = time.time()


def _update_route_visibility_from_payload(state: dict, data: dict) -> None:
    visibility = str(data.get("visibilityState") or data.get("visibility_state") or "").strip().lower()
    if visibility:
        state["visibility_state"] = visibility[:32]

    page_visible = data.get("pageVisible")
    if isinstance(page_visible, bool):
        state["page_visible"] = page_visible
    elif visibility:
        state["page_visible"] = visibility == "visible"


def _update_game_memory_enabled_from_payload(
    state: dict,
    data: dict,
    game_type: str | None = None,
) -> None:
    gt = _normalize_game_memory_type(game_type or state.get("game_type") or "soccer")
    policy = _game_memory_policy_from_payload(gt, data, current=state)
    if policy is not None:
        fields = _game_memory_policy_fields(gt)
        for field in fields:
            state[field] = policy[field]
        state["game_memory_enabled"] = policy[fields[0]]
        state["gameMemoryEnabled"] = policy[fields[0]]
        state["game_memory_player_interaction_enabled"] = policy[fields[1]]
        state["game_memory_event_reply_enabled"] = policy[fields[2]]
        state["game_memory_archive_enabled"] = policy[fields[3]]
        state["game_memory_postgame_context_enabled"] = policy[fields[4]]


def _update_route_start_state_from_payload(state: dict, data: dict, *, exiting: bool = False) -> bool:
    """Track whether the user actually clicked the game Start button."""
    was_started = state.get("game_started") is True
    started_value = None
    if "gameStarted" in data:
        started_value = _coerce_payload_bool(data.get("gameStarted"))
    elif "game_started" in data:
        started_value = _coerce_payload_bool(data.get("game_started"))

    elapsed_ms = None
    for key in ("gameStartedElapsedMs", "game_started_elapsed_ms"):
        if key in data:
            elapsed_ms = _coerce_payload_float(data.get(key))
            break
    if elapsed_ms is not None:
        elapsed_ms = max(0.0, elapsed_ms)
        state["game_started_elapsed_ms"] = elapsed_ms
        if exiting:
            state["game_exit_started_elapsed_ms"] = elapsed_ms

    if started_value is True:
        state["game_started"] = True
        if not was_started:
            state["game_started_at"] = time.time() - ((elapsed_ms or 0.0) / 1000.0)
    elif started_value is False and not was_started:
        state["game_started"] = False

    accidental = _coerce_payload_bool(data.get("accidentalGameEntry"))
    if accidental is None:
        accidental = _coerce_payload_bool(data.get("accidental_game_entry"))
    if accidental is True:
        state["accidental_game_entry_exit"] = True

    started_now = not was_started and state.get("game_started") is True
    if started_now:
        # Count plays at first game_started false→true edge, not /route/start:
        # frontend _prepareGameForStartScreen opens start screen and calls route/start first,
        # while game_started remains false. Closing there records accidental_page_entry;
        # opening without playing must not count. This function merges every gameStarted-reporting path;
        # was_started guarantees once per game. game_type comes from state (written by route/start).
        #
        # Omit neko_initiated: state["nekoInitiated"] comes only from route/start payload,
        # while accepted invitations use window.open(game_url), forwarding lanlan_name/session_id without
        # filling nekoInitiated, mislabeling invited games false. Correcting requires changing nekoInitiated (also drives
        # pregame tone analysis, outside scope) or three-endpoint from_invite plumbing (Electron insufficiently verifiable).
        # This dimension was not requested; omit unreliable data. Invitation→play conversion uses mini_game_invited and total plays.
        try:
            from utils.instrument import counter as _instr_counter

            _instr_counter(
                "mini_game_played",
                game_type=str(state.get("game_type") or "")[:24],
            )
        except Exception:
            # Best-effort telemetry; failure never affects game state machine.
            pass
    return started_now
