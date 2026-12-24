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

"""Thin router facade for postgame delivery and the game-route finalize flow.

Canonical domain logic and delivery/finalize orchestration live in
``services/game/postgame.py``. 

This module preserves specific monkeypatch hooks for tests. The following 
symbols are actively late-bound and support monkeypatching on this facade:
_route_heartbeat_expired, _finalize_game_route, get_game_route_store,
logger, _normalize_postgame_options, _postgame_event_is_known.
Other re-exported symbols are merely for import compatibility; patching them 
here will not affect consumption inside services.game.* internals.
"""

from contextlib import asynccontextmanager
import time
from typing import Any, Optional

from config.prompts._gender import prompt_character
from services.game import postgame as _svc
from services.game.postgame import (  # noqa: F401
    _GAME_SPEECH_CANCEL_SETTLE_SECONDS,
    _POSTGAME_DELIVERY_BODY_TIMEOUT_SECONDS,
    _POSTGAME_DELIVERY_LOCK_TIMEOUT_SECONDS,
    _POSTGAME_REALTIME_NUDGE_DELAYS,
    _POSTGAME_REALTIME_UNORGANIZED_LIMIT,
    _POSTGAME_REALTIME_UNORGANIZED_MAX_TOKENS,
    _POSTGAME_SKIP_REASONS,
    _append_token_limited_lines,
    _archive_unorganized_dialogues,
    _build_postgame_context_snapshot,
    _game_voice_lease_release_needed,
    _is_gemini_realtime_session,
    _normalize_postgame_options,
    _postgame_context_request_id,
    _postgame_last_signals,
    _postgame_nudge_tasks,
)
from utils.game_log import (
    mark_game_session_debug_log_ended as _mark_game_session_debug_log_ended,
)
from utils.game_route_state import _game_route_states, _get_supersede_lock

from ..shared_state import get_session_manager
from ._shared import logger
from .archive import (
    _archive_game_context_degraded,
    _archive_last_assistant_line,
    _archive_last_user_text,
    _archive_prompt_language,
    _archive_score_text,
    _build_game_archive,
    _build_game_archive_memory_skipped_result,
    _fallback_game_archive_memory_highlights,
    _game_archive_memory_skip_reason,
    _normalize_game_archive_memory_highlights,
    _submit_game_archive_to_memory,
)
from .route_lifecycle import (
    _cancel_game_context_organizer_before_disabled_archive,
    _clear_route_activity_flags,
    _push_game_speech_cancel,
    _push_game_window_state_change,
    _release_route_takeover,
    _settle_game_context_organizer_before_archive,
)
from .session_pool import (
    _close_and_remove_session,
    _game_session_create_locks,
    _game_session_key,
    _game_sessions,
)


def _postgame_replacement_route_active(source_state: Optional[dict]) -> bool:
    """Return whether another active game route now owns the same character."""
    return _svc._postgame_replacement_route_active(
        source_state,
        route_states=_game_route_states,
    )


@asynccontextmanager
async def _postgame_delivery_guard(source_state: Optional[dict]):
    """Serialize an irreversible postgame publish using late-bound timeout hooks."""
    async with _svc._postgame_delivery_guard(
        source_state,
        lock_timeout_seconds=_POSTGAME_DELIVERY_LOCK_TIMEOUT_SECONDS,
        body_timeout_seconds=_POSTGAME_DELIVERY_BODY_TIMEOUT_SECONDS,
        get_supersede_lock_fn=_get_supersede_lock,
        replacement_route_active_fn=_postgame_replacement_route_active,
    ) as may_deliver:
        yield may_deliver


async def _cancel_route_game_speech_preloads(state: dict) -> None:
    """Cancel and drain bounded preload tasks owned by this route."""
    await _svc._cancel_route_game_speech_preloads(
        state,
        settle_seconds=_GAME_SPEECH_CANCEL_SETTLE_SECONDS,
        log=logger,
    )


async def _cancel_route_game_speech(state: dict, mgr: Any) -> None:
    """Cancel backend and browser audio via this module's late-bound cancel hook."""
    await _svc._cancel_route_game_speech(
        state,
        mgr,
        push_speech_cancel_fn=_push_game_speech_cancel,
        settle_seconds=_GAME_SPEECH_CANCEL_SETTLE_SECONDS,
        log=logger,
    )


def _build_game_postgame_context_text(archive: dict) -> str:
    """Build postgame Realtime context with late-bound archive helpers."""
    return _svc._build_game_postgame_context_text(
        archive,
        archive_prompt_language_fn=_archive_prompt_language,
        archive_game_context_degraded_fn=_archive_game_context_degraded,
        archive_score_text_fn=_archive_score_text,
        normalize_highlights_fn=_normalize_game_archive_memory_highlights,
        fallback_highlights_fn=_fallback_game_archive_memory_highlights,
        archive_last_user_text_fn=_archive_last_user_text,
        archive_last_assistant_line_fn=_archive_last_assistant_line,
    )


def _build_game_postgame_realtime_nudge_instruction(archive: dict, options: dict) -> str:
    """Build postgame Realtime nudge instruction with late-bound archive helpers."""
    return _svc._build_game_postgame_realtime_nudge_instruction(
        archive,
        options,
        archive_prompt_language_fn=_archive_prompt_language,
        archive_game_context_degraded_fn=_archive_game_context_degraded,
        archive_score_text_fn=_archive_score_text,
        normalize_highlights_fn=_normalize_game_archive_memory_highlights,
    )


def _build_game_postgame_event(game_type: str, archive: dict, options: dict) -> dict:
    """Build postgame text-bubble event with late-bound archive helpers."""
    return _svc._build_game_postgame_event(
        game_type,
        archive,
        options,
        archive_prompt_language_fn=_archive_prompt_language,
        archive_score_text_fn=_archive_score_text,
        normalize_highlights_fn=_normalize_game_archive_memory_highlights,
    )


def _active_realtime_session(mgr: Any) -> Any | None:
    """Return the active ``OmniRealtimeClient`` attached to ``mgr``, if any."""
    if not (mgr and getattr(mgr, "is_active", False)):
        return None
    session = getattr(mgr, "session", None)
    try:
        from main_logic.omni_realtime_client import OmniRealtimeClient
    except Exception:
        return None
    return session if isinstance(session, OmniRealtimeClient) else None


async def _fire_proactive_phase2(state_machine: Any) -> None:
    """Advance ``state_machine`` into ``PROACTIVE_PHASE2`` when supported."""
    from main_logic.session_state import SessionEvent

    if state_machine and hasattr(state_machine, "fire"):
        await state_machine.fire(SessionEvent.PROACTIVE_PHASE2)


async def _fire_proactive_done(state_machine: Any) -> None:
    """Advance ``state_machine`` into ``PROACTIVE_DONE`` when supported."""
    from main_logic.session_state import SessionEvent

    if state_machine and hasattr(state_machine, "fire"):
        await state_machine.fire(SessionEvent.PROACTIVE_DONE)


async def _run_postgame_realtime_nudge_task(
    mgr: Any,
    archive: dict,
    options: dict,
    delays: tuple[float, ...],
    *,
    expected_session: Any | None = None,
    source_state: Optional[dict] = None,
) -> None:
    """Delegate Realtime nudge retries with late-bound session and guard hooks."""
    await _svc._run_postgame_realtime_nudge_task(
        mgr,
        archive,
        options,
        delays,
        expected_session=expected_session,
        source_state=source_state,
        build_nudge_instruction_fn=_build_game_postgame_realtime_nudge_instruction,
        delivery_guard_fn=_postgame_delivery_guard,
        active_realtime_session_fn=_active_realtime_session,
        log=logger,
    )


async def _deliver_postgame_to_realtime(
    mgr: Any,
    archive: dict,
    options: dict,
    *,
    source_state: Optional[dict] = None,
) -> dict:
    """Delegate postgame Realtime delivery using late-bound facade hooks."""
    return await _svc._deliver_postgame_to_realtime(
        mgr,
        archive,
        options,
        source_state=source_state,
        active_realtime_session_fn=_active_realtime_session,
        is_gemini_realtime_session_fn=_is_gemini_realtime_session,
        build_context_text_fn=_build_game_postgame_context_text,
        build_nudge_instruction_fn=_build_game_postgame_realtime_nudge_instruction,
        delivery_guard_fn=_postgame_delivery_guard,
        run_nudge_task_fn=_run_postgame_realtime_nudge_task,
        nudge_delays=_POSTGAME_REALTIME_NUDGE_DELAYS,
        nudge_tasks=_postgame_nudge_tasks,
        log=logger,
    )


async def _deliver_postgame_text_bubble(
    game_type: str,
    session_id: str,
    mgr: Any,
    archive: dict,
    options: dict,
    *,
    postgame_snapshot: Optional[dict] = None,
    source_state: Optional[dict] = None,
) -> dict:
    """Delegate postgame text-bubble delivery using late-bound runtime and session hooks."""
    # Late import avoids a package cycle with ``.runtime`` and keeps patches on
    # ``runtime._run_game_chat`` effective at call time.
    from . import runtime as _runtime

    return await _svc._deliver_postgame_text_bubble(
        game_type,
        session_id,
        mgr,
        archive,
        options,
        postgame_snapshot=postgame_snapshot,
        source_state=source_state,
        active_realtime_session_fn=_active_realtime_session,
        build_postgame_event_fn=_build_game_postgame_event,
        delivery_guard_fn=_postgame_delivery_guard,
        run_game_chat_fn=_runtime._run_game_chat,
        archive_prompt_language_fn=_archive_prompt_language,
        fire_proactive_phase2_fn=_fire_proactive_phase2,
        fire_proactive_done_fn=_fire_proactive_done,
        game_session_key_fn=_game_session_key,
        game_sessions=_game_sessions,
        game_session_create_locks=_game_session_create_locks,
        log=logger,
    )


async def _deliver_game_postgame(
    game_type: str,
    session_id: str,
    character_name: str,
    archive: dict,
    options: dict,
    *,
    postgame_snapshot: Optional[dict] = None,
    source_state: Optional[dict] = None,
) -> dict:
    """Delegate postgame dispatch with late-bound manager and delivery hooks."""
    with prompt_character(character_name):
        return await _svc._deliver_game_postgame(
            game_type,
            session_id,
            character_name,
            archive,
            options,
            postgame_snapshot=postgame_snapshot,
            source_state=source_state,
            session_manager_getter=get_session_manager,
            active_realtime_session_fn=_active_realtime_session,
            deliver_realtime_fn=_deliver_postgame_to_realtime,
            deliver_text_bubble_fn=_deliver_postgame_text_bubble,
        )


async def _finalize_game_route_state(
    state: dict,
    *,
    reason: str,
    close_game_session: bool = False,
    close_debug_log: bool = True,
) -> dict:
    """Run the game route exit flow once via late-bound teardown hooks."""
    with prompt_character(state.get("lanlan_name")):
        return await _svc._finalize_game_route_state(
            state,
            reason=reason,
            close_game_session=close_game_session,
            close_debug_log=close_debug_log,
            finalize_inner_fn=_finalize_game_route_state_inner,
            close_and_remove_session_fn=_close_and_remove_session,
            mark_debug_log_ended_fn=_mark_game_session_debug_log_ended,
        )


async def _finalize_game_route_state_inner(
    state: dict,
    *,
    reason: str,
) -> dict:
    """Delegate single-run route teardown with late-bound router dependencies."""
    return await _svc._finalize_game_route_state_inner(
        state,
        reason=reason,
        session_manager_getter=get_session_manager,
        build_postgame_context_snapshot_fn=_build_postgame_context_snapshot,
        clear_route_activity_flags_fn=_clear_route_activity_flags,
        cancel_route_speech_preloads_fn=_cancel_route_game_speech_preloads,
        cancel_route_speech_fn=_cancel_route_game_speech,
        push_window_state_change_fn=_push_game_window_state_change,
        release_route_takeover_fn=_release_route_takeover,
        game_voice_lease_release_needed_fn=_game_voice_lease_release_needed,
        archive_memory_skip_reason_fn=_game_archive_memory_skip_reason,
        cancel_organizer_fn=_cancel_game_context_organizer_before_disabled_archive,
        settle_organizer_fn=_settle_game_context_organizer_before_archive,
        build_game_archive_fn=_build_game_archive,
        build_archive_memory_skipped_result_fn=_build_game_archive_memory_skipped_result,
        submit_archive_to_memory_fn=_submit_game_archive_to_memory,
        close_and_remove_session_fn=_close_and_remove_session,
        mark_debug_log_ended_fn=_mark_game_session_debug_log_ended,
        now_fn=time.time,
        log=logger,
    )
