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

"""Heartbeat expiry and bounded cleanup of stale route and session state."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from utils.takeover_lease import get_takeover_lease_registry

from ..postgame import _game_voice_lease_release_needed
from .lifecycle import _TAKEOVER_TOKEN_KEY, _release_game_route_lease
from .termination import RouteTransitions


async def sweep_expired_sessions(
    now: float,
    next_session_cleanup_at: float,
    *,
    routes: RouteTransitions,
    log: logging.Logger,
    close_session_fn: Callable[..., Awaitable[Any]],
    clock: Callable[[], float],
    session_timeout_seconds: float,
    sweep_interval_seconds: float,
    sessions: dict,
    parse_key_fn: Callable[..., tuple[str, str, str]],
    drop_expired_fn: Callable[[float], Awaitable[None]],
    heartbeat_expired_fn: Callable[[dict, float], bool],
    liveness_fn: Callable[[dict], float],
    timeout_fn: Callable[[dict], float],
) -> float:
    """Perform one sweep and return the next slow-cleanup deadline."""
    try:
        get_takeover_lease_registry().sweep_expired()
    except Exception as e:
        log.warning("takeover lease periodic sweep failed: err=%s", type(e).__name__)

    heartbeat_expired_routes = [
        (k, v)
        for k, v in list(routes.states.items())
        if (
            v.get("game_route_active")
            and v.get("heartbeat_enabled", True)
            and not v.get("_exit_task")
            and heartbeat_expired_fn(v, now)
        )
    ]
    for key, state in heartbeat_expired_routes:
        last_heartbeat = float(state.get("last_heartbeat_at", state.get("created_at", 0)) or 0)
        last_activity = float(state.get("last_activity", state.get("created_at", 0)) or 0)
        idle_seconds = now - liveness_fn(state)
        timeout_seconds = timeout_fn(state)
        log.warning(
            "🎮 游戏页心跳超时，执行退出兜底: key=%s idle=%.1fs timeout=%.1fs visible=%s visibility=%s heartbeat_idle=%.1fs activity_idle=%.1fs",
            key,
            idle_seconds,
            timeout_seconds,
            state.get("page_visible"),
            state.get("visibility_state"),
            now - last_heartbeat,
            now - last_activity,
        )
        # B2: serialize against any concurrent /route/start or /route/end
        # under the character OUTER lock and the per-slot INNER lock, in
        # that order. This prevents an old cross-game sweep from clearing
        # shared takeover state after a replacement route activates.
        sweep_character = str(state.get("lanlan_name") or "")
        sweep_game_type = str(state.get("game_type") or "")
        sweep_supersede_lock = routes.supersede_lock(sweep_character)
        sweep_lock = routes.route_lock(sweep_character, sweep_game_type)
        try:
            async with sweep_supersede_lock:
                async with sweep_lock:
                    # Peer (e.g. /route/start supersede or /route/end) may
                    # have already finalized the slot while we waited for
                    # the locks; recheck and skip if so.
                    if not state.get("game_route_active") or state.get("_exit_task"):
                        if state.get("_exit_task"):
                            await asyncio.shield(state["_exit_task"])
                        continue
                    # Why: a concurrent ``/route/heartbeat`` may have
                    # bumped ``last_heartbeat_at`` between the lock-free
                    # expired-scan and the lock acquisition above. The
                    # browser is alive; finalizing here would kill a
                    # live route. Re-check inside the lock with a fresh
                    # ``time.time()`` and skip if the route recovered.
                    if not heartbeat_expired_fn(state, clock()):
                        continue
                    await routes.finalize(
                        state,
                        reason="heartbeat_timeout",
                        close_game_session=True,
                    )
        except Exception as e:
            log.warning("🎮 游戏页心跳超时退出兜底失败: key=%s err=%s", key, type(e).__name__)

    if now < next_session_cleanup_at:
        return next_session_cleanup_at
    next_session_cleanup_at = now + sweep_interval_seconds

    expired = [k for k, v in list(sessions.items()) if now - v["last_activity"] > session_timeout_seconds]
    # One bad entry must not end this sweeper task: it also runs the
    # heartbeat-timeout fallback for every route.
    for key in expired:
        try:
            character_name, game_type, session_id = parse_key_fn(key)
            if await close_session_fn(game_type, session_id, character_name):
                log.info("🎮 清理过期游戏 session: %s", key)
        except Exception as e:
            log.warning("🎮 清理过期游戏 session 失败: key=%s err=%s", key, type(e).__name__)

    try:
        await drop_expired_fn(now)
    except Exception as e:
        log.warning("🎮 清理过期游戏路由状态失败: err=%s", type(e).__name__)
    return next_session_cleanup_at


# How many failed sweeps before a state whose release keeps failing is dropped
# anyway (logged as an error; its token may still be held).
_EXPIRED_ROUTE_RELEASE_MAX_ATTEMPTS = 5


_EXPIRED_ROUTE_RELEASE_FAILURES_KEY = "_expired_release_failures"


async def _drop_expired_route_states(
    now: float,
    *,
    log: logging.Logger,
    session_manager_fn: Callable[[], Any],
    route_states: dict,
    release_takeover_fn: Callable[..., bool],
    close_inbox_fn: Callable[..., None],
    session_timeout_seconds: float,
    max_release_attempts: int,
) -> None:
    """Forget inactive route states whose exit started too long ago.

    An exit flow stuck past the timeout may still hold its takeover token.
    Dropping it with the state would leave the manager taken over with nobody
    able to release it, so the token is released first -- by its own value,
    which leaves a takeover a newer route holds untouched -- followed by the
    rest of what the exit flow does after its release: the parked callbacks
    are handed back (or declined if another owner holds the takeover), and
    the voice input is resumed when this release returned it to core. If the
    stuck flow ever continues, its own release finds no token and its voice
    resume finds the lease already back with core.

    Each state is handled on its own: a failure is logged and leaves that
    state (and whatever token it still holds) in place for the next sweep
    instead of dropping the token with it, and does not stop the others.
    After ``_EXPIRED_ROUTE_RELEASE_MAX_ATTEMPTS`` failed sweeps the state is
    dropped anyway with an error log. Whatever path drops a state, callbacks
    still parked in its inbox are declined right before, so none is left
    waiting for a delivery ack. The retry covers the release itself: once the
    token is gone, a failure in the later steps (inbox handback, voice resume)
    is not retried.
    """
    expired_routes = [
        (k, v)
        for k, v in list(route_states.items())
        if (
            not v.get("game_route_active")
            and now - float(v.get("exit_started_at", v.get("last_activity", 0)) or 0)
            > session_timeout_seconds
        )
    ]
    for key, state in expired_routes:
        # An earlier key's voice resume awaits: a /route/start may have put a
        # new state at this key meanwhile (or revived this one). Only the
        # state found expired is handled; a newer one is never touched.
        if route_states.get(key) is not state or state.get("game_route_active"):
            continue
        try:
            if state.get(_TAKEOVER_TOKEN_KEY) is not None:
                character_name = str(state.get("lanlan_name") or "")
                mgr = session_manager_fn().get(character_name) if character_name else None
                handoff = release_takeover_fn(state, mgr)
                log.warning(
                    "🎮 过期游戏路由仍持有 takeover 令牌，清理前释放: key=%s handoff=%s",
                    key,
                    handoff,
                )
                # Same rule as the exit flow: a newer owner's voice lease stays.
                resume_voice = getattr(mgr, "_resume_independent_voice_input_after_game", None)
                if handoff and callable(resume_voice) and _game_voice_lease_release_needed(mgr):
                    try:
                        await resume_voice()
                    except Exception as exc:
                        log.warning(
                            "🎮 清理过期游戏路由时恢复语音输入失败: key=%s err=%s", key, type(exc).__name__
                        )
        except Exception as exc:
            failures = int(state.get(_EXPIRED_ROUTE_RELEASE_FAILURES_KEY) or 0) + 1
            state[_EXPIRED_ROUTE_RELEASE_FAILURES_KEY] = failures
            if failures < max_release_attempts:
                log.warning(
                    "🎮 清理过期游戏路由状态失败，下次再试: key=%s attempt=%s err=%s",
                    key,
                    failures,
                    type(exc).__name__,
                )
                continue
            token_held = state.get(_TAKEOVER_TOKEN_KEY) is not None
            log.error(
                "🎮 清理过期游戏路由状态连续失败 %s 次，放弃并丢弃%s: key=%s err=%s",
                failures,
                "（takeover 令牌可能仍被持有）" if token_held else "",
                key,
                type(exc).__name__,
            )
        # The same holds after this key's own voice resume.
        if route_states.get(key) is state:
            # Decline whatever is still parked (a no-op once the inbox was
            # closed on the normal path), so no callback is left without ack.
            try:
                close_inbox_fn(state, handoff=False)
            except Exception as close_exc:
                log.warning(
                    "🎮 丢弃过期游戏路由时拒收暂扣回调失败: key=%s err=%s", key, type(close_exc).__name__
                )
            _release_game_route_lease(state)
            route_states.pop(key, None)
            log.info("🎮 清理过期游戏路由状态: %s", key)
