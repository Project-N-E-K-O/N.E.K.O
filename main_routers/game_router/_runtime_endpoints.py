"""Extracted heavy endpoint body implementations for game_router.runtime."""

from contextlib import asynccontextmanager

from fastapi import HTTPException, Request

from services.game.runtime import startup as _startup
from .route_lifecycle import _release_game_route_lease
from utils.takeover_lease import (
    TakeoverConflictError,
    TakeoverKind,
    bind_session_manager_takeover_lease,
    get_takeover_lease_registry,
)


def _new_takeover_inbox():
    from main_logic.watch_together.live import LiveInbox

    return LiveInbox()


def _has_in_flight_exit_task(state: dict) -> bool:
    """Return True when ``state`` has an exit task that has not completed yet."""
    exit_task = state.get("_exit_task")
    if exit_task is None:
        return False
    done = getattr(exit_task, "done", None)
    return not (callable(done) and done())


async def _game_route_start_impl(game_type: str, request: Request):
    """Declare that the game window is open and main external inputs are hijacked."""
    from . import runtime as _rt
    try:
        data = await request.json()
    except Exception:
        data = {}
    if not isinstance(data, dict):
        data = {}
    validation_error = _rt._validate_game_mutation_request(request, data)
    if validation_error is not None:
        return validation_error
    if str(game_type or "") == "new_user_icebreaker":
        raise HTTPException(
            status_code=400,
            detail={
                "ok": False,
                "reason": "not_a_game_route",
                "route": "/api/icebreaker/route/start",
            },
        )

    character_name = _rt._resolve_character_name(data.get("lanlan_name"))
    if not character_name:
        return {"ok": False, "reason": "missing_lanlan_name"}
    name_check = _rt.validate_character_name(character_name, allow_dots=True, max_units=_rt.PROFILE_NAME_MAX_UNITS)
    if not name_check.ok and name_check.code != "reserved_route_name":
        return {"ok": False, "reason": "invalid_lanlan_name"}
    character_name = name_check.normalized
    # route/start is a valid new-route entry; resolving prompt locale synchronizes the request's
    # explicit preference and chooses this game's language via session explicit > render fallback.
    # Pure read here: this request can still be retired as a stale generation
    # (tombstone -> ended_before_start) or lose the supersede race, and
    # writing the session language before that decision lets a delayed start
    # carrying an older locale re-render the live route in it. Absorbed
    # below, once this start owns the slot.
    request_prompt_language_full = _rt._resolve_game_prompt_locale(
        character_name, data, absorb_request_language=False,
    )

    session_id = str(data.get("session_id") or "default")
    route_instance_ids = _rt._sdk_route_instance_ids(data)
    route_instance_id = route_instance_ids[0] if route_instance_ids else ""
    # Allow only one active game route per character at a time: before starting, end all other active
    # routes (old same-game sessions, different game_type, and future cross-game coexistence). Otherwise
    # is_game_route_active(character_name) / _get_active_game_route_state(character_name)
    # queries without game_type return whichever route appears first in dict iteration order,
    # making text/voice input ownership nondeterministic.
    #
    # B1: serialize the supersede + activation block under the per-(character,
    # game_type) route lock so heartbeat-sweep finalize and /route/end
    # finalize cannot interleave the close + activate steps. The pregame
    # context build (network call, can take seconds) is intentionally
    # *outside* the lock — by then the new state is already activated, so
    # peers see the new slot via ``_get_active_*`` helpers; holding the
    # lock for the whole pregame would block heartbeat sweep with no
    # benefit.
    #
    # Cross-game_type concurrency (CodeRabbit follow-up):
    # The per-(character, game_type) route lock alone is too narrow for the
    # supersede scan, which iterates `_game_route_states` for ANY active
    # route belonging to `character_name` regardless of `game_type`. Two
    # concurrent /route/start calls for SAME character_name but DIFFERENT
    # game_type acquire different per-key locks, so each scan misses the
    # other's pending activation and both end up activating in parallel,
    # breaking the "one active game route per character" invariant.
    #
    # Fix: take the per-character_name supersede lock as the OUTER lock
    # before the per-(character, game_type) route lock. Acquisition order
    # (documented in `utils/game_route_state.py`) is OUTER->INNER; only
    # the start-flow goes outer->inner, never the other direction, so no
    # deadlock with lifecycle paths, which use the same OUTER->INNER order.
    supersede_lock = _rt._get_supersede_lock(character_name)
    route_lock = _rt._get_route_lock(character_name, game_type)
    async with supersede_lock:
        async with route_lock:
            # A retry after a lost/aborted /route/start ships its earlier,
            # still-unresolved generations behind the primary in
            # sdk_route_instance_ids. The SDK has already committed to [0];
            # the tail exists only so the server can reconcile. Retire it here
            # so a delayed original request for one of those ids cannot arrive
            # afterwards and supersede the generation the SDK now owns —
            # the dual of the retirement /route/end already does for the same
            # candidate list. `[1:]` deliberately, never `or ("",)`: an ID-less
            # legacy start (soccer/badminton) must not be tombstoned.
            for superseded_instance_id in route_instance_ids[1:]:
                _rt._remember_game_route_end_before_start(
                    character_name,
                    game_type,
                    session_id,
                    superseded_instance_id,
                )
            if _rt._consume_game_route_end_before_start(
                character_name, game_type, session_id, route_instance_id,
            ):
                _rt.logger.info(
                    "🎮 route/start 被先到达的页面退出请求抵消: game=%s session=%s lanlan=%s",
                    game_type,
                    session_id,
                    character_name,
                )
                return {
                    "ok": True,
                    "reason": "ended_before_start",
                    "state": {"game_route_active": False},
                }
            # Another kind of external route owns this character: refuse before
            # touching any older game route.
            if _rt._route_slot_owned_by_external(
                character_name, _rt.get_session_manager().get(character_name),
            ):
                _rt.logger.info(
                    "🎮 route/start 被拒：角色正被其它外部路由占用: game=%s session=%s lanlan=%s",
                    game_type,
                    session_id,
                    character_name,
                )
                return {"ok": False, "reason": "route_owned_by_external"}
            # Persist takeover history on every older state object, including
            # routes that already entered postgame and are now inactive. A
            # quickly opened-and-closed successor must not make an older
            # postgame delivery eligible again once no active peer remains.
            for candidate in list(_rt._game_route_states.values()):
                if str(candidate.get("lanlan_name") or "") == character_name:
                    candidate["_sdk_route_superseded"] = True
            for old_state in [
                candidate
                for candidate in list(_rt._game_route_states.values())
                if (
                    candidate.get("game_route_active")
                    or _has_in_flight_exit_task(candidate)
                    or candidate.get(_rt._TAKEOVER_TOKEN_KEY) is not None
                )
                and str(candidate.get("lanlan_name") or "") == character_name
            ]:
                old_game_type = str(old_state.get("game_type") or "")
                old_session_id = str(old_state.get("session_id") or "default")
                old_route_lock = _rt._get_route_lock(character_name, old_game_type)
                if old_route_lock is route_lock:
                    finalized = await _rt._finalize_superseded_route_if_current(
                        old_state,
                        character_name=character_name,
                        old_game_type=old_game_type,
                        old_session_id=old_session_id,
                        new_game_type=game_type,
                        new_session_id=session_id,
                    )
                else:
                    async with old_route_lock:
                        finalized = await _rt._finalize_superseded_route_if_current(
                            old_state,
                            character_name=character_name,
                            old_game_type=old_game_type,
                            old_session_id=old_session_id,
                            new_game_type=game_type,
                            new_session_id=session_id,
                        )
                if finalized is False:
                    return {"ok": False, "reason": "previous_takeover_release_failed"}

            # Re-check after the supersede awaits above; from here to the takeover
            # acquire below nothing awaits, so the check cannot go stale.
            if _rt._route_slot_owned_by_external(
                character_name, _rt.get_session_manager().get(character_name),
            ):
                _rt.logger.info(
                    "🎮 route/start 被拒：收尾旧局期间角色被其它外部路由占用: game=%s session=%s lanlan=%s",
                    game_type,
                    session_id,
                    character_name,
                )
                return {"ok": False, "reason": "route_owned_by_external"}
            existing_game_lease = get_takeover_lease_registry().get_exclusive_lease(
                character_name, kind=TakeoverKind.GAME
            )
            if existing_game_lease is not None:
                bound_state = existing_game_lease.payload.get("state")
                if (
                    isinstance(bound_state, dict)
                    and any(st is bound_state for st in _rt._game_route_states.values())
                    and not bound_state.get("game_route_active")
                    and bound_state.get(_rt._TAKEOVER_TOKEN_KEY) is None
                    and not _has_in_flight_exit_task(bound_state)
                ):
                    existing_game_lease.release()
            if game_type == "soccer":
                _rt._enable_game_session_debug_log(game_type, session_id, character_name=character_name)
            _rt._mark_game_session_debug_log_active(game_type, session_id, character_name=character_name)
            _rt._append_game_session_debug_log(
                game_type,
                session_id,
                character_name=character_name,
                category="route",
                event="route_start_requested",
                message="小游戏路由开始请求",
                details={
                    "neko_initiated": bool(data.get("nekoInitiated")),
                    "mode": data.get("mode") or "",
                    "memory_tail_count": data.get("game_memory_tail_count", data.get("gameMemoryTailCount")),
                },
            )
            neko_initiated = bool(data.get("nekoInitiated"))
            neko_invite_text = _rt._normalize_short_text(data.get("nekoInviteText"), max_chars=120) if neko_initiated else ""
            try:
                state = _rt._activate_game_route(
                    game_type,
                    session_id,
                    character_name,
                    data.get("game_last_full_dialogue_count"),
                    allow_same_kind_supersede=False,
                )
            except TakeoverConflictError:
                _rt.logger.info(
                    "🎮 route/start 被拒：TakeoverLease 竞争冲突: game=%s session=%s lanlan=%s",
                    game_type,
                    session_id,
                    character_name,
                )
                return {"ok": False, "reason": "route_owned_by_external"}
            if route_instance_id:
                state["_sdk_route_instance_id"] = route_instance_id
            # This start now owns the slot, so its locale is finally safe to
            # write onto the shared session (see the pure read at the top).
            _rt._absorb_request_language(data, character_name)
            _rt._update_game_route_language_from_payload(state, data)
            # Take over the SessionManager: ordinary chat LLM output handlers must
            # stay silent during the game, and any voice transcript that reaches
            # the SessionManager must be redirected into route_external_voice_transcript.
            mgr = _rt.get_session_manager().get(character_name)
            if mgr is not None:
                async def _takeover_dispatcher(_lan, transcript_text, *, request_id):
                    return await _rt.route_external_voice_transcript(
                        _lan,
                        transcript_text,
                        request_id=request_id,
                        game_type=game_type,
                        session_id=session_id,
                        expected_state=state,
                    )

                started = await _startup.start_takeover(
                    state, mgr,
                    game_type=game_type,
                    dispatcher=_takeover_dispatcher,
                    bind_lease=bind_session_manager_takeover_lease,
                    deactivate=_rt._deactivate_unstarted_route,
                    release_lease=_release_game_route_lease,
                    release_takeover=_rt._release_route_takeover,
                    new_inbox=_new_takeover_inbox,
                    close_inbox=_rt._close_takeover_callback_inbox,
                    start_watch_speech=_rt._start_watch_speech_takeover,
                    log=_rt.logger,
                )
                if not started:
                    return {"ok": False, "reason": "route_owned_by_external"}
            state["game_memory_tail_count"] = _rt._normalize_game_memory_tail_count(
                data.get("game_memory_tail_count", data.get("gameMemoryTailCount"))
            )
            _rt._update_game_memory_enabled_from_payload(state, data, game_type=game_type)
            state["nekoInitiated"] = neko_initiated
            state["nekoInviteText"] = neko_invite_text
            if _rt._is_badminton_game_type(game_type):
                state["mode"] = _rt._normalize_badminton_mode(data.get("mode"))
            _rt._update_route_start_state_from_payload(state, data)

    def route_start_is_current() -> bool:
        current_state = _rt._get_active_game_route_state(character_name, game_type)
        if (
            current_state is not state
            or state.get("game_route_active") is not True
            or str(state.get("session_id") or "") != session_id
        ):
            return False
        if route_instance_id and (
            str(state.get("_sdk_route_instance_id") or "") != route_instance_id
        ):
            return False
        return True
    # Push WS to coordinate frontend windows: collapse chat.html (its internal collapse-button state and
    # position at workspace bottom-left) and hide pet (live2d/vrm/mmd) containers. This is only a UX event,
    # not part of game-route state decisions; frontend restores on game_window_state_change=closed.
    # Push outside the supersede + activate lock to avoid blocking it. Soccer pregame
    # context building can take seconds while the game window already shows loading;
    # collapsing earlier is smoother, so push before pregame build.
    #
    # Outside-lock stale-opened guard (Codex P1): between releasing start's lock and pushing, a concurrent
    # /route/end or superseding /route/start may already set state.game_route_active
    # false and push closed. Without rechecking, stale opened lands after closed,
    # leaving the UI permanently collapsed with no later closed to cancel it. Recheck the state's active flag and
    # session_id together (the same (character,game_type) dictionary key may already hold a new state
    # from a superseding round).
    mgr_for_ws = _rt.get_session_manager().get(character_name)
    if state.get("game_route_active") is True and route_start_is_current():
        await _rt._push_game_window_state_change(
            mgr_for_ws,
            action="opened",
            character_name=character_name,
            game_type=game_type,
            session_id=session_id,
            route_instance_id=route_instance_id,
        )
    else:
        _rt.logger.info(
            "🎮 game_window_state_change=opened 跳过推送（route 已被 supersede / "
            "end 抵消）: lanlan=%s game=%s session=%s",
            character_name, game_type, session_id,
        )
    if game_type == "soccer" or _rt._is_badminton_game_type(game_type):
        state["heartbeat_enabled"] = False
        try:
            if game_type == "soccer":
                context, source, error = await _rt._build_soccer_pregame_context(
                    game_type=game_type,
                    session_id=session_id,
                    character_name=character_name,
                    neko_initiated=neko_initiated,
                    neko_invite_text=neko_invite_text,
                    prompt_locale=request_prompt_language_full,
                )
            else:
                context, source, error = await _rt._build_badminton_pregame_context(
                    game_type=game_type,
                    session_id=session_id,
                    character_name=character_name,
                    neko_initiated=neko_initiated,
                    neko_invite_text=neko_invite_text,
                    mode=str(state.get("mode") or data.get("mode") or "spectator"),
                    prompt_locale=request_prompt_language_full,
                )
        except Exception as exc:
            _rt.logger.warning("🎮 开局上下文构建异常，使用普通陪玩兜底: lanlan=%s err=%s", character_name, exc)
            _rt._append_game_session_debug_log(
                game_type,
                session_id,
                character_name=character_name,
                level="warning",
                category="route",
                event="pregame_context_exception",
                message="开局上下文构建异常，使用兜底上下文",
                details={"error_type": type(exc).__name__, "error": str(exc)},
            )
            if _rt._is_badminton_game_type(game_type):
                context = _rt._default_badminton_pregame_context(mode=str(state.get("mode") or data.get("mode") or "spectator"))
            else:
                context = _rt._default_soccer_pregame_context()
            source, error = "fallback", "ai_failed"
        async with route_lock:
            if not route_start_is_current():
                return {
                    "ok": True,
                    "reason": "superseded",
                    "state": {"game_route_active": False},
                }
            now = _rt.time.time()
            state["preGameContext"] = context
            state["pre_game_context_source"] = source
            state["pre_game_context_error"] = error
            state["heartbeat_enabled"] = True
            state["last_heartbeat_at"] = now
            state["last_activity"] = now
            _rt._append_game_session_debug_log(
                game_type,
                session_id,
                character_name=character_name,
                category="route",
                event="route_start_completed",
                message="小游戏路由开始完成",
                details={
                    "pre_game_context_source": source,
                    "pre_game_context_error": error,
                    "before_game_external_mode": state.get("before_game_external_mode"),
                    "before_game_external_active": state.get("before_game_external_active"),
                    "heartbeat_enabled": state.get("heartbeat_enabled"),
                },
            )
    else:
        async with route_lock:
            if not route_start_is_current():
                return {
                    "ok": True,
                    "reason": "superseded",
                    "state": {"game_route_active": False},
                }
    if state.get("before_game_external_mode") == "audio" and state.get("before_game_external_active"):
        await _rt.route_external_stream_message(
            character_name,
            {"input_type": "audio"},
            expected_state=state,
        )
    if not (game_type == "soccer" or _rt._is_badminton_game_type(game_type)):
        _rt._append_game_session_debug_log(
            game_type,
            session_id,
            character_name=character_name,
            category="route",
            event="route_start_completed",
            message="小游戏路由开始完成",
            details={
                "before_game_external_mode": state.get("before_game_external_mode"),
                "before_game_external_active": state.get("before_game_external_active"),
                "heartbeat_enabled": state.get("heartbeat_enabled"),
            },
        )
    return {"ok": True, "state": _rt._public_route_state(state)}


def _game_speech_ticket(manager, game_type, data):
    """Only the built-in games have a known direct-reply event contract."""
    if game_type not in ("soccer", "badminton", "air-basketball", "drawing-guess"):
        return None
    from main_logic.role_runtime import actions
    from ._runtime_external import _game_route_event_has_user_input

    event = data.get("event")
    if not isinstance(event, dict):
        event = {}
    direct = (
        event.get("isUserReply") is True
        or event.get("kind") == "user_reply"
        or event.get("source") == "user_reply"
        or (isinstance(event.get("kind", ""), str) and _game_route_event_has_user_input(event))
    )
    return actions.capture(manager, f"game.speak.{game_type}", source="user" if direct else "activity")


async def _game_project_speak_impl(game_type: str, request: Request):
    """Formal B-layer output: speak A.line through the existing project TTS pipeline."""
    from . import runtime as _rt
    try:
        data = await request.json()
    except Exception:
        data = {}
    if not isinstance(data, dict):
        data = {}
    validation_error = _rt._validate_game_mutation_request(request, data)
    if validation_error is not None:
        return validation_error
    if str(game_type or "") == "new_user_icebreaker":
        raise HTTPException(
            status_code=400,
            detail={
                "ok": False,
                "reason": "not_a_game_route",
                "route": "/api/icebreaker/speak",
            },
        )
    if not data:
        return {"ok": False, "reason": "invalid_body"}

    line = str(data.get("line") or "").strip()
    if not line:
        return {"ok": False, "reason": "missing_line"}

    interrupt_audio = _rt._coerce_payload_bool(data.get("interrupt_audio")) is True
    reuse_synthesized_audio = _rt._coerce_payload_bool(data.get("reuse_synthesized_audio")) is True
    # Opt-in, default off: the pre-SDK contract for this endpoint is "return
    # once the line is queued". SDK games that sequence speech themselves ask
    # for the blocking form explicitly; the built-in games keep their latency.
    wait_for_audio_completion = _rt._coerce_payload_bool(
        data.get("wait_for_audio_completion")
    ) is True
    playback_gain = _rt._normalize_game_voice_playback_gain(data.get("playback_gain"))
    character_name, session_id, state, route_error = _rt._sdk_active_route_from_payload(
        game_type,
        data,
        allow_pre_route=True,
    )
    if state is None:
        closed_response = _rt._game_route_closed_session_response(
            data,
            session_id=session_id,
            character_name=character_name,
            method="project_tts",
        )
        if closed_response:
            return closed_response
    if route_error:
        stale_response = _rt._game_route_stale_session_response(
            state,
            session_id,
            character_name=character_name,
            method="project_tts",
        )
        result = stale_response or {
            **route_error,
            "audio_sent": False,
            "audio_committed": False,
            "lanlan_name": character_name,
            "method": "project_tts",
            "voice_source": {
                "provider": "project_tts",
                "method": "project_tts",
                "skipped": route_error.get("reason"),
            },
        }
        _rt._append_game_session_debug_log(
            game_type,
            session_id,
            character_name=character_name,
            level="warning",
            category="speech",
            event="project_speech_skipped",
            message="小游戏项目语音请求被跳过",
            details={"reason": result.get("reason"), "method": "project_tts"},
        )
        return result
    # NOT absorbed here either: _absorb_request_language() writes
    # mgr.user_language, and this request can still be rejected below as `busy`,
    # `route_superseded`, `route_owned_by_other_game` or `stale_session`. A
    # pre-route line from a game that does not own the character would otherwise
    # switch the character's language on its way to being refused. Absorbed
    # under the lock, next to the render-language application, once this request
    # has actually won the speech slot.
    mgr = _rt.get_session_manager().get(character_name)
    if not mgr:
        return {"ok": False, "reason": "no_session_manager", "lanlan_name": character_name}
    # NOT applied here: set_render_language() mutates the shared session manager,
    # and this runs BEFORE the per-character speech lock below. Two overlapping
    # speak requests would each set their own locale and then queue on the lock,
    # so the first one synthesizes under the second one's language -- and
    # game_speech_audio_cache_identity() keys on that same field, so the wrong
    # pronunciation can be cached and replayed later. Applied under the lock.
    _rt._append_game_session_debug_log(
        game_type,
        session_id,
        character_name=character_name,
        category="speech",
        event="project_speech_requested",
        message="小游戏项目语音请求开始",
        details={
            "request_id": str(data.get("request_id") or ""),
            "line_length": len(line),
            "interrupt_audio": interrupt_audio,
            "playback_gain": playback_gain,
            "reuse_synthesized_audio": reuse_synthesized_audio,
            "mirror_text": data.get("mirror_text", True) is not False,
            "emit_turn_end": data.get("emit_turn_end", True) is not False,
            "event_kind": data.get("event", {}).get("kind") if isinstance(data.get("event"), dict) else "",
        },
        sensitive_possible=True,
    )
    pending_speech = int(getattr(mgr, "_sdk_game_speech_pending_count", 0) or 0)
    if pending_speech >= _rt._SDK_GAME_SPEECH_PENDING_LIMIT:
        return {
            "ok": False,
            "reason": "busy",
            "limit": _rt._SDK_GAME_SPEECH_PENDING_LIMIT,
            "audio_sent": False,
            "lanlan_name": character_name,
            "method": "project_tts",
        }
    # Capture before waiting. A subsequent user turn retires this queued line.
    ticket = _game_speech_ticket(mgr, game_type, data)
    request_id = str(data.get("request_id") or "")
    # Built-in request IDs (e.g. badminton's sequence) can restart each match.
    key = repr((session_id, request_id)) if request_id else None
    skipped = {"ok": False, "reason": "speech_suppressed", "audio_sent": False, "audio_queued": False}
    outcome = "skipped"

    async def speak_if_current(*args, **kwargs):
        # Creating the worker yields once more after taking the speech lock.
        if ticket is not None and not ticket.can_speak():
            return skipped
        if ticket is not None and ticket.owner is not None:
            kwargs["speech_guard"] = ticket.can_speak
        return await _rt._speak_game_line_via_project_tts(*args, **kwargs)

    speech_lock = getattr(mgr, "_sdk_game_speech_output_lock", None)
    if not isinstance(speech_lock, _rt.asyncio.Lock):
        speech_lock = _rt.asyncio.Lock()
        mgr._sdk_game_speech_output_lock = speech_lock
    mgr._sdk_game_speech_pending_count = pending_speech + 1
    try:
        if ticket is not None and not ticket.can_speak():
            return {**skipped, "lanlan_name": character_name, "method": "project_tts"}
        async with speech_lock:
            # A request may have waited behind another TTS worker while the game
            # route ended or was replaced. Recheck the authoritative route before
            # launching a worker so stale queued speech can never leak into the
            # next session.
            current_state = _rt._get_active_game_route_state(character_name, game_type)
            route_still_authoritative = (
                current_state is None
                if state is None
                else current_state is state and state.get("game_route_active") is True
            )
            # Only the pre-route leg needs the character-wide question; an
            # identity-matched route already *is* the character's owner.
            foreign_route_owner = (
                state is None
                and route_still_authoritative
                and _rt._character_route_owned_by_another_game(character_name, game_type)
            )
            if foreign_route_owner:
                result = {
                    "ok": False,
                    "reason": "route_owned_by_other_game",
                    "audio_sent": False,
                }
            elif not route_still_authoritative:
                result = {
                    "ok": False,
                    "reason": "route_superseded",
                    "audio_sent": False,
                }
            else:
                stale_response = _rt._game_route_stale_session_response(
                    state,
                    session_id,
                    character_name=character_name,
                    method="project_tts",
                )
                if stale_response:
                    result = stale_response
                elif ticket is not None and (not ticket.can_speak() or not ticket.claim(key)):
                    result = skipped
                else:
                    # This request now owns the speech slot, so its locale can
                    # no longer be read by another request's synthesis.
                    _rt._absorb_request_language(data, character_name)
                    _rt._apply_request_render_language(data, mgr)
                    speech_correlation_id = str(
                        data.get("sdk_speech_correlation_id") or ""
                    ).strip()[:128]
                    speech_task = _rt.asyncio.create_task(
                        speak_if_current(
                            mgr,
                            line,
                            request_id=request_id or None,
                            game_type=game_type,
                            session_id=session_id,
                            mirror_text=data.get("mirror_text", True) is not False,
                            emit_turn_end=data.get("emit_turn_end", True) is not False,
                            interrupt_audio=interrupt_audio,
                            playback_gain=playback_gain,
                            reuse_synthesized_audio=reuse_synthesized_audio,
                            wait_for_audio_completion=wait_for_audio_completion,
                            speech_correlation_id=speech_correlation_id,
                            event=_rt._attach_game_memory_flag_to_event(
                                data.get("event")
                                if isinstance(data.get("event"), dict)
                                else {},
                                state,
                                game_type=game_type,
                            ),
                        )
                    )
                    if state is not None:
                        state["_sdk_active_speech_task"] = speech_task
                        if speech_correlation_id:
                            # Bounded history, not a single slot: a cache hit
                            # returns before playback finishes, so an earlier
                            # utterance can still be playing in the browser when
                            # the next request registers. Cancelling only the
                            # newest correlation at teardown leaves that one
                            # playing past the end of the route -- the browser
                            # ignores a cancel whose correlation does not match
                            # the audio it is playing.
                            outstanding = state.get(
                                "_sdk_active_speech_correlation_ids"
                            )
                            if not isinstance(outstanding, list):
                                outstanding = []
                                state["_sdk_active_speech_correlation_ids"] = (
                                    outstanding
                                )
                            if speech_correlation_id in outstanding:
                                outstanding.remove(speech_correlation_id)
                            outstanding.append(speech_correlation_id)
                            if len(outstanding) > _rt._SDK_GAME_SPEECH_CORRELATION_LIMIT:
                                del outstanding[:-_rt._SDK_GAME_SPEECH_CORRELATION_LIMIT]
                    disconnected = False
                    is_disconnected = getattr(request, "is_disconnected", None)
                    try:
                        while not speech_task.done():
                            done, _ = await _rt.asyncio.wait({speech_task}, timeout=0.1)
                            if done:
                                break
                            if callable(is_disconnected):
                                try:
                                    disconnected = bool(await is_disconnected())
                                except Exception:
                                    disconnected = False
                                if disconnected:
                                    speech_task.cancel()
                                    break
                        if disconnected:
                            try:
                                await speech_task
                            except _rt.asyncio.CancelledError:
                                pass
                            # Cancelling the worker stops the server writing
                            # more chunks; it does not stop what the browser has
                            # already buffered. Teardown pushes a cancel for
                            # every correlation the route registered, but a
                            # pre-route utterance (state is None) is registered
                            # nowhere, and a route-scoped one whose caller
                            # aborted without ending the route gets no teardown
                            # at all. Push for this request's own correlation,
                            # after the worker has drained -- a chunk written
                            # after the cancel would re-latch playback in the
                            # browser. Empty correlation (every built-in REST
                            # caller) is a no-op inside the helper: an unscoped
                            # cancel would kill chat audio this request never
                            # owned.
                            await _rt._push_game_speech_cancel(
                                mgr,
                                character_name=character_name,
                                game_type=game_type,
                                session_id=session_id,
                                route_instance_id=str(
                                    (state or {}).get("_sdk_route_instance_id") or ""
                                ),
                                speech_correlation_id=speech_correlation_id,
                            )
                            result = {
                                "ok": False,
                                "reason": "cancelled",
                                "audio_sent": False,
                                "audio_committed": False,
                            }
                        else:
                            result = await speech_task
                            if result.get("ok") and (result.get("audio_sent") or result.get("audio_queued")):
                                outcome = "accepted" if result.get("audio_queued") else "done"
                    finally:
                        if not speech_task.done():
                            speech_task.cancel()
                            try:
                                await speech_task
                            except _rt.asyncio.CancelledError:
                                pass
                        if (
                            state is not None
                            and state.get("_sdk_active_speech_task") is speech_task
                        ):
                            state.pop("_sdk_active_speech_task", None)
    finally:
        if ticket is not None:
            ticket.finish(outcome)
        remaining = max(0, int(getattr(mgr, "_sdk_game_speech_pending_count", 1) or 1) - 1)
        if remaining:
            mgr._sdk_game_speech_pending_count = remaining
        else:
            try:
                del mgr._sdk_game_speech_pending_count
            except AttributeError:
                pass
    result.setdefault("lanlan_name", character_name)
    result.setdefault("method", "project_tts")
    result.setdefault("voice_source", {"provider": "project_tts", "method": "project_tts"})
    _rt._append_game_session_debug_log(
        game_type,
        session_id,
        character_name=character_name,
        level="info" if result.get("ok", True) else "warning",
        category="speech",
        event="project_speech_result",
        message="小游戏项目语音请求结束",
        details={
            "ok": result.get("ok"),
            "reason": result.get("reason"),
            "audio_sent": result.get("audio_sent"),
            "audio_queued": result.get("audio_queued"),
            "speech_id": result.get("speech_id"),
            "turn_end_emitted": result.get("turn_end_emitted"),
            "interrupt_audio": result.get("interrupt_audio"),
            "playback_gain": result.get("playback_gain", playback_gain),
            "cache_status": result.get("cache_status"),
            "error_type": result.get("error_type"),
            "error": result.get("error"),
            "tts_pipeline": result.get("tts_pipeline"),
            "voice_source": result.get("voice_source"),
        },
        preserve_details=True,
    )
    return result


async def _game_project_speech_preload_impl(game_type: str, request: Request):
    """Silently preload caller-selected text into the official project TTS cache."""
    from . import runtime as _rt
    try:
        data = await request.json()
    except Exception:
        data = {}
    if not isinstance(data, dict):
        data = {}
    validation_error = _rt._validate_game_mutation_request(request, data)
    if validation_error is not None:
        return validation_error
    if str(game_type or "") == "new_user_icebreaker":
        raise HTTPException(
            status_code=400,
            detail={"ok": False, "reason": "not_a_game_route"},
        )
    if not data:
        return {"ok": False, "reason": "invalid_body"}


    raw_lines = data.get("lines")
    if not isinstance(raw_lines, list):
        return {"ok": False, "reason": "invalid_lines"}
    if len(raw_lines) > 32:
        return {"ok": False, "reason": "too_many_lines", "limit": 32}
    lines: list[str] = []
    seen: set[str] = set()
    total_characters = 0
    for value in raw_lines:
        if not isinstance(value, str):
            return {"ok": False, "reason": "invalid_line"}
        clean = value.strip()
        if not clean or len(clean) > 2000:
            return {"ok": False, "reason": "invalid_line"}
        if clean in seen:
            continue
        seen.add(clean)
        total_characters += len(clean)
        if total_characters > 32000:
            return {
                "ok": False,
                "reason": "lines_too_large",
                "limit": 32000,
            }
        lines.append(clean)
    if not lines:
        return {"ok": False, "reason": "missing_lines"}

    character_name = _rt._resolve_character_name(data.get("lanlan_name"))
    if not character_name:
        return {"ok": False, "reason": "missing_lanlan_name"}
    session_id = str(data.get("session_id") or "")
    state = _rt._get_active_game_route_state(character_name, game_type)
    if not state:
        closed_response = _rt._game_route_closed_session_response(
            data,
            session_id=session_id,
            character_name=character_name,
            method="project_tts_preload",
        )
        if closed_response:
            return closed_response
    stale_response = _rt._game_route_stale_session_response(
        state,
        session_id,
        character_name=character_name,
        method="project_tts_preload",
    )
    if stale_response:
        return stale_response
    route_instance_error = _rt._sdk_route_instance_error(state, data)
    if route_instance_error is not None:
        return {
            **route_instance_error,
            "lanlan_name": character_name,
            "method": "project_tts_preload",
        }

    # Absorbed just before the batch is created, below: this request can still
    # be refused as project_tts_preload_unavailable, route_superseded or
    # preload_busy, and writing mgr.user_language before that lets a refused
    # preload switch the character's language.
    mgr = _rt.get_session_manager().get(character_name)
    if not mgr:
        return {"ok": False, "reason": "no_session_manager", "lanlan_name": character_name}
    # NOT applied here: set_render_language() mutates the shared session, and a
    # preload batch holds its own lock for tens of seconds while it synthesizes.
    # A second preload, a speak, or the user switching the chat language would
    # move the field the audio cache identity is derived from, and every line
    # this batch already paid to synthesize gets discarded on completion. Pass
    # the request locale down instead so the batch keys on what it asked for.
    preload_render_language = _rt._extract_request_render_language_full(data) or ""
    preload = getattr(mgr, "preload_game_speech_audio", None)
    if not callable(preload):
        return {"ok": False, "reason": "project_tts_preload_unavailable"}

    _rt._append_game_session_debug_log(
        game_type,
        session_id,
        character_name=character_name,
        category="speech",
        event="project_speech_preload_requested",
        message="小游戏项目语音静默预载开始",
        details={"line_count": len(lines), "total_characters": total_characters},
    )
    route_preload_tasks: set[_rt.asyncio.Task] | None = None
    if state and state.get("game_route_active"):
        preload_route_lock = _rt._get_route_lock(character_name, game_type)
        async with preload_route_lock:
            current_state = _rt._get_active_game_route_state(character_name, game_type)
            if current_state is not state or not state.get("game_route_active"):
                return {
                    "ok": False,
                    "reason": "route_superseded",
                    "lanlan_name": character_name,
                    "method": "project_tts_preload",
                    "results": [],
                }
            raw_route_tasks = state.get("_sdk_active_speech_preload_tasks")
            if not isinstance(raw_route_tasks, set):
                raw_route_tasks = set()
                state["_sdk_active_speech_preload_tasks"] = raw_route_tasks
            raw_route_tasks.difference_update([
                task
                for task in raw_route_tasks
                if not isinstance(task, _rt.asyncio.Task) or task.done()
            ])
            if len(raw_route_tasks) >= _rt._SDK_GAME_ROUTE_PRELOAD_TASK_LIMIT:
                return {
                    "ok": False,
                    "reason": "preload_busy",
                    "limit": _rt._SDK_GAME_ROUTE_PRELOAD_TASK_LIMIT,
                    "lanlan_name": character_name,
                    "method": "project_tts_preload",
                    "results": [],
                }
            _rt._absorb_request_language(data, character_name)
            preload_task = _rt.asyncio.create_task(
                preload(lines, render_language=preload_render_language)
            )
            raw_route_tasks.add(preload_task)
            route_preload_tasks = raw_route_tasks
    else:
        _rt._absorb_request_language(data, character_name)
        preload_task = _rt.asyncio.create_task(
            preload(lines, render_language=preload_render_language)
        )
    is_disconnected = getattr(request, "is_disconnected", None)
    preload_deadline = (
        _rt.asyncio.get_running_loop().time()
        + _rt._SDK_GAME_SPEECH_PRELOAD_TIMEOUT_SECONDS
    )
    cancel_reason = ""
    try:
        while not preload_task.done():
            remaining = preload_deadline - _rt.asyncio.get_running_loop().time()
            if remaining <= 0:
                cancel_reason = "timeout"
                preload_task.cancel()
                break
            done, _ = await _rt.asyncio.wait(
                {preload_task},
                timeout=min(0.1, remaining),
            )
            if done:
                break
            if callable(is_disconnected) and await is_disconnected():
                cancel_reason = "cancelled"
                preload_task.cancel()
                break
        if cancel_reason:
            await _rt._cancel_preload_task_bounded(preload_task)
            result = {"ok": False, "reason": cancel_reason, "results": []}
        else:
            result = await preload_task
    except _rt.asyncio.CancelledError:
        # Two different producers reach this handler, and they must not share an
        # outcome:
        #   * the CHILD was cancelled by someone else -- route teardown calls
        #     _cancel_route_game_speech_preloads(), which cancels the tasks it
        #     owns. ``await preload_task`` then re-raises the child's
        #     cancellation here, and turning that into a normal ``cancelled``
        #     response is correct: an ordinary end-of-round must not 500.
        #   * THIS request task was cancelled. Reporting a value to a caller
        #     that asked us to stop is the same defect that was fixed one layer
        #     down in ``preload_game_speech_audio`` -- the coroutine would keep
        #     running cleanup, logging and response construction after being
        #     told to terminate.
        # ``Task.cancelling()`` is what distinguishes them: it counts cancels
        # delivered to US, so it stays 0 when only the child was cancelled.
        current_task = _rt.asyncio.current_task()
        self_cancelled = bool(current_task is not None and current_task.cancelling())
        await _rt._cancel_preload_task_bounded(preload_task)
        if self_cancelled:
            raise
        result = {"ok": False, "reason": "cancelled", "results": []}
    finally:
        if route_preload_tasks is not None:
            route_preload_tasks.discard(preload_task)
            if (
                not route_preload_tasks
                and state is not None
                and state.get("_sdk_active_speech_preload_tasks") is route_preload_tasks
            ):
                state.pop("_sdk_active_speech_preload_tasks", None)
    if not isinstance(result, dict):
        result = {"ok": False, "reason": "invalid_preload_result", "results": []}
    result.setdefault("lanlan_name", character_name)
    result.setdefault("method", "project_tts_preload")
    _rt._append_game_session_debug_log(
        game_type,
        session_id,
        character_name=character_name,
        level="info" if result.get("ok") else "warning",
        category="speech",
        event="project_speech_preload_result",
        message="小游戏项目语音静默预载结束",
        details={
            "ok": result.get("ok"),
            "reason": result.get("reason"),
            "loaded": result.get("loaded", 0),
            "hits": result.get("hits", 0),
            "failed": result.get("failed", 0),
            "statuses": [
                str(item.get("status") or "")
                for item in result.get("results", [])
                if isinstance(item, dict)
            ][:32],
        },
        preserve_details=True,
    )
    return result


async def _game_realtime_context_impl(game_type: str, request: Request):
    """Inject compact game context into the active Realtime voice session.

    This is the first, deliberately simple bridge for "non-voice information
    entering Realtime". It does not require provider function-calling support;
    for Qwen it falls back to session.update via OmniRealtimeClient.prime_context.
    """
    from . import runtime as _rt
    try:
        data = await request.json()
    except Exception:
        data = {}
    validation_error = _rt._validate_game_mutation_request(request, data)
    if validation_error is not None:
        return validation_error
    if not isinstance(data, dict) or not data:
        return {"ok": False, "reason": "invalid_body"}


    character_name = str(data.get("lanlan_name") or "").strip()
    if not character_name:
        try:
            character_name = _rt._get_current_character_info().get("lanlan_name") or ""
        except Exception:
            character_name = ""

    if not character_name:
        return {"ok": False, "reason": "missing_lanlan_name"}

    route_state = _rt._get_active_game_route_state(character_name, game_type)
    if not isinstance(route_state, dict) or route_state.get("game_route_active") is not True:
        return {"ok": False, "reason": "game_route_inactive", "lanlan_name": character_name}
    route_data = dict(data)
    expected_route_instance_id = str(
        route_state.get("_sdk_route_instance_id") or ""
    ).strip()
    if not expected_route_instance_id and not str(
        route_data.get("session_id") or route_data.get("sessionId") or ""
    ).strip():
        # Legacy built-in games predate SDK route generations. Keep their
        # active-state identity binding without forcing a page migration into
        # this pure SDK change; generated SDK routes remain strictly bound.
        route_data["session_id"] = str(route_state.get("session_id") or "")
    (
        _route_character_name,
        route_session_id,
        authoritative_route_state,
        route_error,
    ) = _rt._sdk_active_route_from_payload(game_type, route_data)
    if route_error is not None:
        return {**route_error, "lanlan_name": character_name}
    if authoritative_route_state is not route_state:
        return {"ok": False, "reason": "route_superseded", "lanlan_name": character_name}

    session_manager = _rt.get_session_manager()
    mgr = session_manager.get(character_name)
    if not mgr:
        return {"ok": False, "reason": "no_session_manager", "lanlan_name": character_name}

    try:
        from main_logic.omni_realtime_client import OmniRealtimeClient
    except Exception as e:
        return {"ok": False, "reason": f"realtime_unavailable: {e}", "lanlan_name": character_name}

    session = getattr(mgr, "session", None)
    if not (getattr(mgr, "is_active", False) and isinstance(session, OmniRealtimeClient)):
        return {"ok": False, "reason": "no_active_realtime_session", "lanlan_name": character_name}

    # Pass data directly so body i18n_language takes first priority (and writes back
    # mgr.user_language), matching other soccer endpoints' _absorb_request_language calls.
    # Resolve full rather than short code: downstream get_compact_realtime_context_texts uses minigame's
    # locale table, where short codes collapse Traditional Chinese to zh (issue #2500 step 2).
    language = _rt._resolve_game_prompt_locale(character_name, data)
    text = _rt._compact_realtime_context_text(game_type, data, language)
    session_id = route_session_id
    _rt._log_game_debug_material(
        "realtime_context",
        text,
        game_type=game_type,
        session_id=session_id,
        character_name=character_name,
        source=str(data.get("source") or ""),
    )
    _rt._append_game_session_debug_log(
        game_type,
        session_id,
        character_name=character_name,
        category="realtime_context",
        event="realtime_context_requested",
        message="小游戏 Realtime 上下文注入请求",
        details={
            "source": data.get("source") or "",
            "bytes": len(text),
            "items": len(data.get("pendingItems") or []),
            "request_id": str(data.get("request_id") or ""),
        },
        sensitive_possible=True,
    )

    if _rt._is_gemini_realtime_session(session):
        _rt.logger.info(
            "🎮 Realtime 上下文跳过: game=%s lanlan=%s reason=gemini_no_session_update bytes=%d",
            game_type,
            character_name,
            len(text),
        )
        _rt._append_game_session_debug_log(
            game_type,
            session_id,
            character_name=character_name,
            category="realtime_context",
            event="realtime_context_skipped",
            message="Realtime 上下文注入跳过",
            details={"reason": "gemini_no_session_update", "bytes": len(text)},
        )
        return {
            "ok": True,
            "action": "skip",
            "reason": "gemini_no_session_update",
            "lanlan_name": character_name,
            "bytes": len(text),
            "items": len(data.get("pendingItems") or []),
        }

    append_context = getattr(mgr, "append_context", None)
    if not callable(append_context):
        return {"ok": False, "reason": "context_method_unavailable", "lanlan_name": character_name}
    @asynccontextmanager
    async def route_guard():
        # Reacquire at wake. The SDK may reuse a session id in the next game.
        async with _rt._get_route_lock(character_name, game_type):
            state = _rt._get_active_game_route_state(character_name, game_type)
            yield (
                state is route_state
                and state.get("game_route_active") is True
                and str(state.get("session_id") or "") == route_session_id
                and str(state.get("_sdk_route_instance_id") or "").strip() == expected_route_instance_id
            )

    try:
        async with route_guard() as valid:
            if not valid:
                return {
                    "ok": False,
                    "reason": "route_superseded",
                    "lanlan_name": character_name,
                }
            if _rt._active_realtime_session(mgr) is not session:
                return {
                    "ok": False,
                    "reason": "realtime_session_changed",
                    "lanlan_name": character_name,
                }
            append_result = await _rt.asyncio.wait_for(
                append_context(
                    source="game.realtime_context",
                    role="system",
                    text=text,
                    audience="model",
                    timing="now",
                    lifetime="current_session",
                    request_id=str(data.get("request_id") or "") or None,
                    ordering_key=route_session_id or None,
                    deferred_guard=route_guard,
                    metadata={
                        "game_route_activation_id": route_state.get("_route_activation_id"),
                        "game_type": game_type,
                        "lanlan_name": character_name,
                        "items": len(data.get("pendingItems") or []),
                    },
                ),
                timeout=15.0,
            )
    except _rt.asyncio.TimeoutError:
        return {"ok": False, "reason": "context_timeout", "lanlan_name": character_name}
    except Exception as e:
        _rt.logger.warning("🎮 Realtime 上下文注入失败: game=%s lanlan=%s err=%s", game_type, character_name, e)
        _rt._append_game_session_debug_log(
            game_type,
            session_id,
            character_name=character_name,
            level="warning",
            category="realtime_context",
            event="realtime_context_failed",
            message="Realtime 上下文注入失败",
            details={"error_type": type(e).__name__, "error": str(e)},
        )
        return {"ok": False, "reason": f"inject_failed: {e}", "lanlan_name": character_name}
    if not getattr(append_result, "appended", False) and not getattr(append_result, "deduped", False):
        reason = getattr(append_result, "reason", None) or "inject_failed"
        _rt._append_game_session_debug_log(
            game_type,
            session_id,
            character_name=character_name,
            level="warning",
            category="realtime_context",
            event="realtime_context_failed",
            message="Realtime 上下文未写入",
            details={"reason": reason},
        )
        return {
            "ok": False,
            "reason": reason,
            "lanlan_name": character_name,
        }

    if getattr(append_result, "reason", None) == "context_superseded":
        return {
            "ok": True,
            "action": "skip",
            "lanlan_name": character_name,
            "context_injected": False,
            "context_queued": False,
            "reason": "context_superseded",
        }

    if "pending_ready" in getattr(append_result, "targets", ()):
        return {
            "ok": True,
            "lanlan_name": character_name,
            "context_injected": False,
            "context_queued": True,
            "reason": "pending_ready",
            "bytes": len(text),
            "items": len(data.get("pendingItems") or []),
        }

    _rt.logger.info("🎮 Realtime 上下文已注入: game=%s lanlan=%s bytes=%d", game_type, character_name, len(text))
    _rt._append_game_session_debug_log(
        game_type,
        session_id,
        character_name=character_name,
        category="realtime_context",
        event="realtime_context_completed",
        message="Realtime 上下文已注入",
        details={
            "bytes": len(text),
            "items": len(data.get("pendingItems") or []),
            "deduped": getattr(append_result, "deduped", False),
        },
    )
    return {
        "ok": True,
        "lanlan_name": character_name,
        "bytes": len(text),
        "items": len(data.get("pendingItems") or []),
    }
