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

"""Game route supersession, character switching, clean shutdown and postgame delivery."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from utils.game_route_state import _route_state_key
from utils.takeover_lease import TakeoverKind, get_takeover_lease_registry

from ..badminton_scores import (
    _badminton_end_payload_completed_round,
    _badminton_score_totals_from_data,
    _normalize_badminton_mode,
    _remember_badminton_score_session,
)
from ..memory_policy import (
    _game_memory_postgame_context_enabled,
    _normalize_game_memory_tail_count,
)
from ..postgame import _normalize_postgame_options
from .lifecycle import (
    _TAKEOVER_LEASE_KEY,
    _TAKEOVER_TOKEN_KEY,
    _clear_route_activity_flags,
    _release_game_route_lease,
    _update_route_start_state_from_payload,
)
from .protocol import _public_route_state, _sdk_route_instance_ids


@dataclass(frozen=True, slots=True, kw_only=True)
class RouteTransitions:
    """The authoritative state map, ordered locks and idempotent finalizer."""

    states: dict
    route_lock: Callable[[str, str], asyncio.Lock]
    supersede_lock: Callable[[str], asyncio.Lock]
    finalize: Callable[..., Awaitable[dict]]


async def _finalize_superseded_route_if_current(
    old_state: dict,
    *,
    character_name: str,
    old_game_type: str,
    old_session_id: str,
    new_game_type: str,
    new_session_id: str,
    log: logging.Logger,
    session_manager_fn: Callable[[], Any],
    route_states: dict,
    finalize_fn: Callable[..., Awaitable[dict]],
    release_takeover_fn: Callable[..., bool],
) -> bool:
    """Finish or recover a superseded game route; returns False if takeover release still fails."""
    current_old_state = route_states.get(_route_state_key(character_name, old_game_type))
    if current_old_state is not old_state:
        return True
    exit_task = old_state.get("_exit_task")
    if exit_task is not None:
        done_fn = getattr(exit_task, "done", None)
        is_done = bool(done_fn()) if callable(done_fn) else False
        if not is_done:
            try:
                await asyncio.shield(exit_task)
            except asyncio.CancelledError:
                current_task = asyncio.current_task()
                task_cancelled = getattr(exit_task, "cancelled", None)
                if (current_task is not None and current_task.cancelling()) or not (
                    callable(task_cancelled) and task_cancelled()
                ):
                    raise
                log.warning(
                    "🎮 旧游戏路由退出任务已取消，继续尝试回收接管令牌: old_game=%s old_session=%s lanlan=%s",
                    old_game_type,
                    old_session_id,
                    character_name,
                )
            except Exception as exc:
                log.warning(
                    "🎮 旧游戏路由退出任务异常结束，继续尝试回收接管令牌: old_game=%s old_session=%s lanlan=%s err=%s",
                    old_game_type,
                    old_session_id,
                    character_name,
                    type(exc).__name__,
                )
        else:
            task_cancelled = getattr(exit_task, "cancelled", None)
            task_exception = getattr(exit_task, "exception", None)
            if callable(task_cancelled) and task_cancelled():
                log.warning(
                    "🎮 旧游戏路由退出任务此前已取消，继续尝试回收接管令牌: old_game=%s old_session=%s lanlan=%s",
                    old_game_type,
                    old_session_id,
                    character_name,
                )
            elif callable(task_exception):
                exc = task_exception()
                if exc is not None:
                    log.warning(
                        "🎮 旧游戏路由退出任务此前异常结束，继续尝试回收接管令牌: old_game=%s old_session=%s lanlan=%s err=%s",
                        old_game_type,
                        old_session_id,
                        character_name,
                        type(exc).__name__,
                    )
        if old_state.get("game_route_active"):
            _clear_route_activity_flags(old_state)
        if old_state.get(_TAKEOVER_TOKEN_KEY) is not None or old_state.get(_TAKEOVER_LEASE_KEY) is not None:
            try:
                release_takeover_fn(old_state, session_manager_fn().get(character_name))
            except Exception as exc:
                log.warning(
                    "🎮 supersede 重试回收旧游戏路由接管令牌失败: old_game=%s old_session=%s lanlan=%s err=%s",
                    old_game_type,
                    old_session_id,
                    character_name,
                    type(exc).__name__,
                )
                return False
        return True
    if not old_state.get("game_route_active"):
        if old_state.get(_TAKEOVER_TOKEN_KEY) is not None or old_state.get(_TAKEOVER_LEASE_KEY) is not None:
            try:
                release_takeover_fn(old_state, session_manager_fn().get(character_name))
            except Exception as exc:
                log.warning(
                    "🎮 supersede 回收残留接管令牌失败: old_game=%s old_session=%s lanlan=%s err=%s",
                    old_game_type,
                    old_session_id,
                    character_name,
                    type(exc).__name__,
                )
                return False
        return True
    log.warning(
        "🎮 新游戏路由启动前发现旧 active route，先结束旧局: old_game=%s old_session=%s new_game=%s new_session=%s lanlan=%s",
        old_game_type,
        old_session_id,
        new_game_type,
        new_session_id,
        character_name,
    )
    try:
        await finalize_fn(
            old_state,
            reason="superseded_by_route_start",
            close_game_session=True,
        )
    except Exception as exc:
        log.warning(
            "🎮 supersede 结束旧 active route 失败: old_game=%s old_session=%s lanlan=%s err=%s",
            old_game_type,
            old_session_id,
            character_name,
            type(exc).__name__,
        )
        return False
    return True


def _deactivate_unstarted_route(state: dict, exit_reason: str) -> None:
    """Flip a just-activated route off without running its exit flow."""
    _clear_route_activity_flags(state)
    state["exit_reason"] = exit_reason


def _route_slot_owned_by_external(
    character_name: str, mgr, *, route_states: dict, is_slot_taken_fn: Callable[..., bool]
) -> bool:
    """True when a non-game external route or external GAME reservation occupies this character.

    ``main_logic/core/turn.py`` consults the same ``is_route_slot_taken`` gate
    before opening a mini-game window (including registered routes, active
    icebreaker onboarding, and character mutation barriers). The game kind owned
    by game_router's own ``_game_route_states`` is excluded so an older
    mini-game route is replaced by the supersede flow in ``game_route_start``,
    while an explicit non-route ``GAME`` lease keeps the slot until released.
    """
    takeover_owner = getattr(mgr, "takeover_owner", None)
    owner = takeover_owner() if callable(takeover_owner) else None
    if is_slot_taken_fn(character_name, kind="game", takeover_owner=owner):
        return True
    lease = get_takeover_lease_registry().get_exclusive_lease(character_name)
    if lease is None or not lease.is_locked:
        return False
    if lease.kind is not TakeoverKind.GAME:
        return True
    if not lease._legacy_managed:
        bound_state = lease.payload.get("state")
        if not isinstance(bound_state, dict) or not any(st is bound_state for st in route_states.values()):
            return True
    return False


async def _start_watch_speech_takeover(
    state: dict, manager, *, log: logging.Logger, close_inbox_fn: Callable[..., None]
) -> None:
    """Caller holds the route/supersede locks; no host resources are started yet."""
    try:
        await manager.interrupt_ordinary_speech_for_takeover()
    except (Exception, asyncio.CancelledError) as exc:
        # Roll back synchronously before releasing either lock. Do not launch a
        # postgame task which could later unmute a replacement route, and do not
        # report successful startup when ordinary audio could still be playing.
        _deactivate_unstarted_route(state, "speech_takeover_failed")
        # The token was acquired under these same locks, so a mismatch is a bug:
        # force the release (logged as an error) rather than staying muted.
        token = state.pop(_TAKEOVER_TOKEN_KEY, None)
        try:
            manager.release_takeover(token, force=True)
        finally:
            _release_game_route_lease(state)
            close_inbox_fn(state, manager)
        log.warning("watch-together speech takeover failed: error_type=%s", type(exc).__name__)
        raise


def is_game_route_locked(
    character_name: str, *, active_state_fn: Callable[..., dict | None], route_states: dict
) -> bool:
    """True while a game route occupies ``character_name``'s slot.

    The exit flow flips ``game_route_active`` off first and releases the
    session takeover only after cancelling route speech and pushing the window
    close, so the slot stays occupied while a route state still carries its
    takeover token. The token lives on the route state (popped exactly at the
    release point), not on the manager, so a manager replaced mid-teardown
    cannot unlock the slot early.
    """
    if active_state_fn(character_name) is not None:
        return True
    target = str(character_name or "")
    return any(
        str(state.get("lanlan_name") or "") == target and _TAKEOVER_TOKEN_KEY in state
        for state in list(route_states.values())
    )


async def finalize_game_routes_for_character(
    old_character_name: str, *, routes: RouteTransitions, log: logging.Logger
) -> int:
    """Finalize every active game route for ``old_character_name`` synchronously.

    B8: when the user switches the active character via
    ``POST /api/characters/current_catgirl``, the previous character may
    still own an active game route. Without this hook, the route's heartbeat
    keeps the slot live for up to 10-60s while the now-irrelevant
    ``OmniOfflineClient`` keeps consuming events (and the stale
    SessionManager takeover keeps muting the new character's ordinary
    chat output). Finalizing immediately at switch time releases the
    takeover and closes the LLM session.

    Concurrency (codex P2 follow-up): the snapshot + iterate + finalize
    block runs under the per-``character_name`` supersede lock (the same OUTER
    lock ``game_route_start`` takes). Without it, a concurrent
    ``/route/start`` for the same ``character_name`` can activate a NEW route
    AFTER we snapshot ``_game_route_states`` and escape cleanup — the
    character switch then completes with an old-character route still
    active (takeover, session, heartbeat all live), defeating B8's
    "immediate teardown on switch" guarantee. Holding the supersede lock
    across the whole sweep forces any concurrent ``/route/start`` for the
    same ``character_name`` to land strictly before (in which case our
    snapshot includes it) or strictly after (in which case our cleanup
    completed first and the new route is intentional post-switch state
    the caller can deal with separately).

    Lock ordering: OUTER ``_route_supersede_locks[character_name]`` then
    INNER ``_route_state_locks[(character, game_type)]`` per iteration.
    Same direction as ``game_route_start`` — no deadlock window.

    Returns the number of routes finalized.
    """
    target = str(old_character_name or "")
    if not target:
        return 0
    supersede_lock = routes.supersede_lock(target)
    finalized_count = 0
    async with supersede_lock:
        candidates = [
            candidate
            for candidate in list(routes.states.values())
            if candidate.get("game_route_active") and str(candidate.get("lanlan_name") or "") == target
        ]
        for old_state in candidates:
            old_game_type = str(old_state.get("game_type") or "")
            log.warning(
                "🎮 角色切换前结束旧角色游戏路由: lanlan=%s game=%s session=%s",
                target,
                old_game_type,
                old_state.get("session_id") or "",
            )
            route_lock = routes.route_lock(target, old_game_type)
            try:
                async with route_lock:
                    if not old_state.get("game_route_active"):
                        if old_state.get("_exit_task"):
                            await asyncio.shield(old_state["_exit_task"])
                        continue
                    await routes.finalize(
                        old_state,
                        reason="character_switch",
                        close_game_session=True,
                    )
                    finalized_count += 1
            except Exception as exc:
                log.warning(
                    "🎮 角色切换收尾失败: lanlan=%s game=%s err=%s",
                    target,
                    old_game_type,
                    type(exc).__name__,
                )
    return finalized_count


async def _complete_game_end_from_payload(
    game_type: str,
    data: dict,
    *,
    default_reason: str = "game_end",
    routes: RouteTransitions,
    resolve_name_fn: Callable[[Any], str],
    is_badminton_fn: Callable[[Any], bool],
    debug_event_fn: Callable[..., Any],
    update_memory_fn: Callable[..., None],
    absorb_language_fn: Callable[..., Any],
    update_language_fn: Callable[..., None],
    close_session_fn: Callable[..., Awaitable[Any]],
    remember_end_fn: Callable[..., None],
    deliver_postgame_fn: Callable[..., Awaitable[dict]],
    end_debug_log_fn: Callable[..., Any],
) -> dict:
    session_id = str(data.get("session_id", "default"))
    route_instance_ids = _sdk_route_instance_ids(data)
    route_instance_id = route_instance_ids[0] if route_instance_ids else ""
    character_name = resolve_name_fn(data.get("lanlan_name"))
    exit_reason = str(data.get("reason") or default_reason)
    postgame_options = _normalize_postgame_options(data.get("postgameProactive"), reason=exit_reason)
    state = None
    route_was_already_completed = False
    if character_name:
        # Serialize the no-match decision against route/start. If this end won
        # the lock before activation, leave a bounded exact-session tombstone;
        # if start won, adopt the now-active state and finalize it normally.
        supersede_lock = routes.supersede_lock(character_name)
        end_route_lock = routes.route_lock(character_name, game_type)
        async with supersede_lock:
            async with end_route_lock:
                candidate = routes.states.get(_route_state_key(character_name, game_type))
                candidate_session_matches = bool(
                    candidate and str(candidate.get("session_id") or "") == session_id
                )
                candidate_instance_id = str((candidate or {}).get("_sdk_route_instance_id") or "")
                candidate_instance_matches = bool(
                    (not candidate_instance_id and not route_instance_ids)
                    or (candidate_instance_id and candidate_instance_id in route_instance_ids)
                )
                if candidate_session_matches and candidate_instance_matches:
                    if candidate.get("game_route_active") is True:
                        state = candidate
                    elif candidate.get("_exit_task") or candidate.get("_exit_flow_started"):
                        # A completed route remains in the bounded route-state
                        # registry until the normal timeout sweep. A duplicate
                        # pagehide/end for that exact route is idempotent: it
                        # must not create an end-before-start tombstone that
                        # would suppress a later intentional restart using the
                        # same client session id.
                        state = candidate
                        route_was_already_completed = True
                    else:
                        pending_ids = route_instance_ids or ("",)
                        for pending_id in pending_ids:
                            remember_end_fn(
                                character_name,
                                game_type,
                                session_id,
                                pending_id,
                            )
                    for pending_id in route_instance_ids:
                        if pending_id == candidate_instance_id:
                            continue
                        remember_end_fn(
                            character_name,
                            game_type,
                            session_id,
                            pending_id,
                        )
                elif candidate_session_matches and candidate_instance_id:
                    # A delayed retry from an older route generation must never
                    # finalize the currently active generation or poison a later
                    # start with a tombstone. An ID-less legacy end is stale too
                    # once the server has an identified SDK route generation.
                    return {
                        "ok": True,
                        "closed": False,
                        "route_closed": False,
                        "session_id": session_id,
                        "reason": "stale_route_instance",
                    }
                else:
                    pending_ids = route_instance_ids or ("",)
                    for pending_id in pending_ids:
                        remember_end_fn(
                            character_name,
                            game_type,
                            session_id,
                            pending_id,
                        )
    debug_event_fn(
        game_type,
        session_id,
        character_name=character_name,
        category="route",
        event="route_end_requested",
        message="小游戏路由结束请求",
        details={
            "reason": exit_reason,
            "matched_active_route": bool(state and str(state.get("session_id") or "") == session_id),
            "postgame_enabled": postgame_options.get("enabled"),
        },
    )
    archive = None
    archive_memory = None
    postgame_result = None
    if state and str(state.get("session_id") or "") == session_id:
        if route_was_already_completed:
            # Reuse the cached finalize result so close requests remain
            # idempotent, but never deliver postgame/memory a second time.
            finalized = await routes.finalize(
                state,
                reason=str(state.get("exit_reason") or exit_reason),
                close_game_session=True,
                close_debug_log=False,
            )
            archive = finalized.get("archive")
            archive_memory = finalized.get("archive_memory")
            closed = bool(finalized.get("game_session_closed"))
        else:
            # Only the matching active route may heal the manager before its
            # postgame delivery; stale end requests must remain side-effect free.
            absorb_language_fn(data, character_name)
            update_language_fn(state, data)
            score_session_mode = (
                _normalize_badminton_mode(state.get("mode")) if is_badminton_fn(game_type) else ""
            )
            _update_route_start_state_from_payload(state, data, exiting=True)
            current_state = data.get("currentState")
            if isinstance(current_state, dict):
                state["last_state"] = current_state
                if isinstance(current_state.get("score"), dict):
                    state["finalScore"] = dict(current_state.get("score") or {})
            final_score = data.get("finalScore")
            if isinstance(final_score, dict):
                state["finalScore"] = final_score
            if "game_memory_tail_count" in data or "gameMemoryTailCount" in data:
                state["game_memory_tail_count"] = _normalize_game_memory_tail_count(
                    data.get("game_memory_tail_count", data.get("gameMemoryTailCount"))
                )
            update_memory_fn(state, data, game_type=game_type)
            # B1: serialize against /route/start supersede + heartbeat sweep
            # finalize. ``_finalize_game_route_state`` itself dedupes via the
            # state-attached ``_exit_task``, but ``/route/start`` scans across
            # all game types for this character. Take the same per-character OUTER
            # supersede lock before the per-(character, game_type) INNER lock so a
            # late badminton end cannot clear the takeover for a freshly
            # started soccer route.
            supersede_lock = routes.supersede_lock(character_name)
            end_route_lock = routes.route_lock(character_name, game_type)
            try:
                async with supersede_lock:
                    async with end_route_lock:
                        finalized = await routes.finalize(
                            state,
                            reason=exit_reason,
                            close_game_session=True,
                            close_debug_log=False,
                        )
                archive = finalized["archive"]
                archive_memory = finalized["archive_memory"]
                if (
                    is_badminton_fn(game_type)
                    and state.get("game_started") is True
                    and _badminton_end_payload_completed_round(data)
                ):
                    score_session_totals = _badminton_score_totals_from_data(state.get("finalScore"))
                    if score_session_totals:
                        _remember_badminton_score_session(
                            character_name,
                            session_id,
                            score_session_mode,
                            score_session_totals,
                        )
                if _game_memory_postgame_context_enabled(archive) is False:
                    postgame_options["enabled"] = False
                if isinstance(archive_memory, dict) and archive_memory.get("status") == "skipped":
                    postgame_options["enabled"] = False
                postgame_result = await deliver_postgame_fn(
                    game_type,
                    session_id,
                    character_name,
                    archive,
                    postgame_options,
                    postgame_snapshot=finalized.get("postgame_context_snapshot"),
                    source_state=state,
                )
                # B5: closing the LLM session is the inner finalize's job (now
                # that ``close_game_session=True`` reliably propagates via
                # OR-merge). Calling ``_close_and_remove_session`` again here
                # would race a finalize-from-heartbeat-sweep at the same key and
                # double-close the underlying ``OmniOfflineClient``.
                closed = bool(finalized.get("game_session_closed"))
            except BaseException:
                state["_exit_defer_debug_log_close"] = False
                raise
    else:
        # No active route matched — fall through to the legacy direct close
        # so an out-of-sync ``/game_end`` (e.g. page reloaded after the
        # backend already finalized via heartbeat sweep) still cleans up a
        # lingering LLM session if one exists.
        closed = await close_session_fn(game_type, session_id, character_name)
    result = {
        "ok": True,
        "closed": closed,
        "session_id": session_id,
        "route_closed": bool(archive),
        "archive": archive,
    }
    if archive_memory is not None:
        result["archive_memory"] = archive_memory
    if postgame_result is not None:
        result["postgame"] = postgame_result
    if state:
        result["should_resume_external_on_exit"] = state.get("should_resume_external_on_exit")
        result["before_game_external_mode"] = state.get("before_game_external_mode")
        result["state"] = _public_route_state(state)
    debug_event_fn(
        game_type,
        session_id,
        character_name=character_name,
        category="route",
        event="route_end_completed",
        message="小游戏路由结束完成",
        details={
            "reason": exit_reason,
            "closed": closed,
            "route_closed": bool(archive),
            "archive_memory_status": archive_memory.get("status")
            if isinstance(archive_memory, dict)
            else None,
            "postgame_status": postgame_result.get("status") if isinstance(postgame_result, dict) else None,
        },
    )
    end_debug_log_fn(game_type, session_id, character_name=character_name, reason=exit_reason)
    if state:
        state["_exit_defer_debug_log_close"] = False
        if "finalized" in locals() and isinstance(finalized, dict):
            finalized["debug_log_ended"] = True
    return result
