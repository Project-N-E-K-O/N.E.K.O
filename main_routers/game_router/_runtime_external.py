"""Game router TTS playback, external transcript routing, game-end, and cleanup helpers."""

import json
import math
from collections import OrderedDict
from typing import Any, Dict
from fastapi import HTTPException

from .route_lifecycle import _TAKEOVER_LEASE_KEY, _release_game_route_lease
from utils.takeover_lease import TakeoverKind, get_takeover_lease_registry

async def _finalize_superseded_route_if_current(
    old_state: dict,
    *,
    lanlan_name: str,
    old_game_type: str,
    old_session_id: str,
    new_game_type: str,
    new_session_id: str,
) -> bool:
    """Finish or recover a superseded game route; returns False if takeover release still fails."""
    from . import runtime as _rt
    current_old_state = _rt._game_route_states.get(
        _rt._route_state_key(lanlan_name, old_game_type)
    )
    if current_old_state is not old_state:
        return True
    exit_task = old_state.get("_exit_task")
    if exit_task is not None:
        done_fn = getattr(exit_task, "done", None)
        is_done = bool(done_fn()) if callable(done_fn) else False
        if not is_done:
            try:
                await _rt.asyncio.shield(exit_task)
            except _rt.asyncio.CancelledError:
                current_task = _rt.asyncio.current_task()
                task_cancelled = getattr(exit_task, "cancelled", None)
                if (
                    (current_task is not None and current_task.cancelling())
                    or not (callable(task_cancelled) and task_cancelled())
                ):
                    raise
                _rt.logger.warning(
                    "🎮 旧游戏路由退出任务已取消，继续尝试回收接管令牌: old_game=%s old_session=%s lanlan=%s",
                    old_game_type,
                    old_session_id,
                    lanlan_name,
                )
            except Exception as exc:
                _rt.logger.warning(
                    "🎮 旧游戏路由退出任务异常结束，继续尝试回收接管令牌: old_game=%s old_session=%s lanlan=%s err=%s",
                    old_game_type,
                    old_session_id,
                    lanlan_name,
                    exc,
                )
        else:
            task_cancelled = getattr(exit_task, "cancelled", None)
            task_exception = getattr(exit_task, "exception", None)
            if callable(task_cancelled) and task_cancelled():
                _rt.logger.warning(
                    "🎮 旧游戏路由退出任务此前已取消，继续尝试回收接管令牌: old_game=%s old_session=%s lanlan=%s",
                    old_game_type,
                    old_session_id,
                    lanlan_name,
                )
            elif callable(task_exception):
                exc = task_exception()
                if exc is not None:
                    _rt.logger.warning(
                        "🎮 旧游戏路由退出任务此前异常结束，继续尝试回收接管令牌: old_game=%s old_session=%s lanlan=%s err=%s",
                        old_game_type,
                        old_session_id,
                        lanlan_name,
                        exc,
                    )
        if old_state.get("game_route_active"):
            _rt._clear_route_activity_flags(old_state)
        if (
            old_state.get(_rt._TAKEOVER_TOKEN_KEY) is not None
            or old_state.get(_TAKEOVER_LEASE_KEY) is not None
        ):
            try:
                _rt._release_route_takeover(
                    old_state, _rt.get_session_manager().get(lanlan_name)
                )
            except Exception as exc:
                _rt.logger.warning(
                    "🎮 supersede 重试回收旧游戏路由接管令牌失败: old_game=%s old_session=%s lanlan=%s err=%s",
                    old_game_type,
                    old_session_id,
                    lanlan_name,
                    exc,
                )
                return False
        return True
    if not old_state.get("game_route_active"):
        if (
            old_state.get(_rt._TAKEOVER_TOKEN_KEY) is not None
            or old_state.get(_TAKEOVER_LEASE_KEY) is not None
        ):
            try:
                _rt._release_route_takeover(
                    old_state, _rt.get_session_manager().get(lanlan_name)
                )
            except Exception as exc:
                _rt.logger.warning(
                    "🎮 supersede 回收残留接管令牌失败: old_game=%s old_session=%s lanlan=%s err=%s",
                    old_game_type,
                    old_session_id,
                    lanlan_name,
                    exc,
                )
                return False
        return True
    _rt.logger.warning(
        "🎮 新游戏路由启动前发现旧 active route，先结束旧局: old_game=%s old_session=%s new_game=%s new_session=%s lanlan=%s",
        old_game_type,
        old_session_id,
        new_game_type,
        new_session_id,
        lanlan_name,
    )
    try:
        await _rt._finalize_game_route_state(
            old_state,
            reason="superseded_by_route_start",
            close_game_session=True,
        )
    except Exception as exc:
        _rt.logger.warning(
            "🎮 supersede 结束旧 active route 失败: old_game=%s old_session=%s lanlan=%s err=%s",
            old_game_type,
            old_session_id,
            lanlan_name,
            exc,
        )
        return False
    return True


def _deactivate_unstarted_route(state: dict, exit_reason: str) -> None:
    """Flip a just-activated route off without running its exit flow."""
    from . import runtime as _rt
    _rt._clear_route_activity_flags(state)
    state['exit_reason'] = exit_reason


def _route_slot_owned_by_external(lanlan_name: str, mgr) -> bool:
    """True when a non-game external route or external GAME reservation occupies this character.

    ``main_logic/core/turn.py`` consults the same ``is_route_slot_taken`` gate
    before opening a mini-game window (including registered routes, active
    icebreaker onboarding, and character mutation barriers). The game kind owned
    by game_router's own ``_game_route_states`` is excluded so an older
    mini-game route is replaced by the supersede flow in ``game_route_start``,
    while an explicit non-route ``GAME`` lease keeps the slot until released.
    """
    from . import runtime as _rt
    takeover_owner = getattr(mgr, "takeover_owner", None)
    owner = takeover_owner() if callable(takeover_owner) else None
    if _rt.is_route_slot_taken(lanlan_name, kind="game", takeover_owner=owner):
        return True
    lease = get_takeover_lease_registry().get_exclusive_lease(lanlan_name)
    if lease is None or not lease.is_locked:
        return False
    if lease.kind is not TakeoverKind.GAME:
        return True
    if not lease._legacy_managed:
        bound_state = lease.payload.get("state")
        if not isinstance(bound_state, dict) or not any(
            st is bound_state for st in _rt._game_route_states.values()
        ):
            return True
    return False


async def _start_watch_speech_takeover(state: dict, manager) -> None:
    """Caller holds the route/supersede locks; no host resources are started yet."""
    from . import runtime as _rt
    try:
        await manager.interrupt_ordinary_speech_for_takeover()
    except (Exception, _rt.asyncio.CancelledError) as exc:
        # Roll back synchronously before releasing either lock. Do not launch a
        # postgame task which could later unmute a replacement route, and do not
        # report successful startup when ordinary audio could still be playing.
        _rt._deactivate_unstarted_route(state, 'speech_takeover_failed')
        # The token was acquired under these same locks, so a mismatch is a bug:
        # force the release (logged as an error) rather than staying muted.
        token = state.pop(_rt._TAKEOVER_TOKEN_KEY, None)
        try:
            manager.release_takeover(token, force=True)
        finally:
            _release_game_route_lease(state)
            _rt._close_takeover_callback_inbox(state, manager)
        _rt.logger.warning('watch-together speech takeover failed: error_type=%s', type(exc).__name__)
        raise


def _update_game_route_language_from_payload(state: dict, data: dict) -> None:
    """Refresh route-local prompt locale using the live preference precedence."""
    from . import runtime as _rt
    request_language_full = _rt._extract_request_language_full(data)
    if request_language_full:
        state["user_language"] = request_language_full
        state["user_language_source"] = "request"
        return

    manager_language_full = None
    manager_render_language_full = None
    manager_language_is_explicit = False
    try:
        lanlan_name = str(state.get("lanlan_name") or "").strip()
        manager = _rt.get_session_manager().get(lanlan_name) if lanlan_name else None
        if manager is not None:
            manager_language_is_explicit = bool(
                getattr(manager, "_user_language_explicit", False)
            )
            manager_language_full = _rt._extract_request_language_full({
                "language": getattr(manager, "user_language", None),
            })
            manager_render_language_full = _rt._extract_request_render_language_full({
                "render_language": getattr(
                    manager,
                    "_conversation_render_language",
                    None,
                ),
            })
    except Exception:
        _rt.logger.debug(
            "game route language refresh failed to inspect explicit manager locale: lanlan=%s",
            state.get("lanlan_name"),
            exc_info=True,
        )
    if manager_language_is_explicit and manager_language_full:
        state["user_language"] = manager_language_full
        state["user_language_source"] = "session"
        return

    request_render_language_full = _rt._extract_request_render_language_full(data)
    if request_render_language_full:
        state["user_language"] = request_render_language_full
        state["user_language_source"] = "render"
        return

    if manager_render_language_full:
        state["user_language"] = manager_render_language_full
        state["user_language_source"] = "render"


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
    speak = getattr(mgr, "mirror_assistant_speech", None)
    if not callable(speak):
        return {"ok": False, "reason": "project_tts_method_unavailable", "audio_sent": False}
    metadata = _rt.build_mirror_meta(
        source="game_route",
        kind=game_type,
        session_id=session_id,
        event=event if isinstance(event, dict) else {},
    )
    before_state = _rt._project_tts_pipeline_state(mgr)
    try:
        result = await speak(
            line,
            metadata=metadata,
            request_id=request_id,
            mirror_text=mirror_text,
            emit_turn_end_after=emit_turn_end,
            interrupt_audio=interrupt_audio,
            playback_gain=playback_gain,
            reuse_synthesized_audio=reuse_synthesized_audio,
            wait_for_audio_completion=wait_for_audio_completion,
            audio_completion_timeout=45.0,
            speech_correlation_id=speech_correlation_id,
        )
    except Exception as exc:
        return {
            "ok": False,
            "reason": "project_tts_exception",
            "audio_sent": False,
            "audio_queued": False,
            "error_type": type(exc).__name__,
            "error": str(exc),
            "tts_pipeline": {
                "before": before_state,
                "after": _rt._project_tts_pipeline_state(mgr),
            },
            "voice_source": {"provider": "project_tts", "method": "project_tts"},
        }
    if isinstance(result, dict):
        result.setdefault("playback_gain", playback_gain)
        result.setdefault("tts_pipeline", {})
        result["tts_pipeline"] = {
            "before": before_state,
            "after": _rt._project_tts_pipeline_state(mgr),
        }
    return result


def _normalize_game_voice_playback_gain(value: Any) -> float:
    """Clamp a per-request game voice mix without changing global speaker volume."""
    if isinstance(value, bool):
        return 1.0
    try:
        gain = float(value)
    except (TypeError, ValueError):
        return 1.0
    if not math.isfinite(gain):
        return 1.0
    return max(0.0, min(2.0, gain))


def _project_tts_pipeline_state(mgr: Any) -> dict[str, Any]:
    tts_thread = getattr(mgr, "tts_thread", None)
    pending_chunks = getattr(mgr, "tts_pending_chunks", None)
    try:
        pending_count = len(pending_chunks) if pending_chunks is not None else 0
    except Exception:
        pending_count = None
    return {
        "tts_thread_alive": bool(tts_thread and tts_thread.is_alive()),
        "tts_ready": bool(getattr(mgr, "tts_ready", False)),
        "tts_pending_chunks": pending_count,
        "tts_done_queued_for_turn": bool(getattr(mgr, "_tts_done_queued_for_turn", False)),
        "tts_done_pending_until_ready": bool(getattr(mgr, "_tts_done_pending_until_ready", False)),
        "current_speech_id": str(getattr(mgr, "current_speech_id", "") or ""),
    }


def _game_route_event_has_user_input(event: dict | None) -> bool:
    if not isinstance(event, dict):
        return False
    return (
        event.get("hasUserSpeech") is True
        or event.get("hasUserText") is True
        or event.get("kind") in {"user-voice", "user-text"}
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
    mirror = getattr(mgr, "mirror_assistant_output", None)
    if not callable(mirror):
        return {"ok": False, "reason": "project_text_mirror_method_unavailable", "mirrored": False}
    metadata = _rt.build_mirror_meta(
        source=source,
        kind=game_type,
        session_id=session_id,
        event=event if isinstance(event, dict) else {},
    )
    return await mirror(
        line,
        metadata=metadata,
        request_id=request_id,
        turn_id=turn_id,
        finalize_turn=finalize_turn,
    )


def _build_external_text_event(state: dict, text: str) -> dict:
    from . import runtime as _rt
    return _rt._build_external_user_event(state, text, kind="user-text", source="external_text_route")


def _build_external_voice_event(state: dict, text: str) -> dict:
    from . import runtime as _rt
    return _rt._build_external_user_event(state, text, kind="user-voice", source="external_voice_route")


def _build_external_user_event(state: dict, text: str, *, kind: str, source: str) -> dict:
    from . import runtime as _rt
    current_state = state.get("last_state") if isinstance(state.get("last_state"), dict) else {}
    event_type = "user_text" if kind == "user-text" else "user_voice"
    game_type = _rt._normalize_game_memory_type(state.get("game_type"))
    policy = _rt._game_memory_policy(game_type, state)
    fields = _rt._game_memory_policy_fields(game_type)
    master = policy[fields[0]]
    player_interaction = policy[fields[1]]
    event_reply = policy[fields[2]]
    event = {
        "kind": kind,
        "lanlan_name": state.get("lanlan_name") or "",
        "type": event_type,
        "source": source,
        "gameMemoryEnabled": player_interaction,
        "game_memory_enabled": player_interaction,
        "gameMemoryPlayerInteractionEnabled": player_interaction,
        "game_memory_player_interaction_enabled": player_interaction,
        "gameMemoryEventReplyEnabled": event_reply,
        "game_memory_event_reply_enabled": event_reply,
        "textRaw": text,
        "userText": text if kind == "user-text" else "",
        "userVoiceText": text if kind == "user-voice" else "",
        "currentState": current_state,
        "pendingItems": [{
            "type": event_type,
            "kind": kind,
            "textRaw": text,
            "snapshot": current_state,
        }],
    }
    if game_type in {"soccer", "badminton"}:
        event.update({
            f"{game_type}GameMemoryEnabled": master,
            f"{game_type}_game_memory_enabled": master,
            f"{game_type}GameMemoryPlayerInteractionEnabled": player_interaction,
            f"{game_type}_game_memory_player_interaction_enabled": player_interaction,
            f"{game_type}GameMemoryEventReplyEnabled": event_reply,
            f"{game_type}_game_memory_event_reply_enabled": event_reply,
        })
        score = current_state.get("score") if isinstance(current_state.get("score"), dict) else {
            "player": 0,
            "ai": 0,
        }
        try:
            score_diff = int(score.get("ai", 0)) - int(score.get("player", 0))
        except (TypeError, ValueError):
            score_diff = 0
        event.update({
            "round": current_state.get("round"),
            "mood": current_state.get("mood"),
            "score": score,
            "scoreDiff": score_diff,
            "difficulty": current_state.get("difficulty"),
        })
        event["pendingItems"][0]["round"] = current_state.get("round")
    return event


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
    text = str(text or "").strip()
    if not text:
        return True

    # B3: state may have flipped to exiting/inactive between the caller's
    # active-check and this call (the SessionManager dispatcher path in
    # ``main_logic/core.py`` checks once at the dispatcher gate, then
    # awaits us). Re-check here and short-circuit cleanly with no
    # side-effects on a half-archived state. We treat short-circuit as
    # "handled=True" (return True) so the caller does not also drive the
    # transcript through the ordinary chat flow — the route was active at
    # the dispatch gate, so the right semantic is "drop on the floor with
    # no ordinary mirror" not "fall back to ordinary chat".
    if state.get("_exit_flow_started") or state.get("game_route_active") is False:
        _rt.logger.info(
            "🎮 transcript short-circuit: route exiting/inactive lanlan=%s mode=%s kind=%s",
            lanlan_name, mode, kind,
        )
        return True

    now = _rt.time.time()
    if kind == "user-voice":
        # Idempotency on request_id with a bounded TTL set rather than a
        # single "last seen" slot — single-slot would let an out-of-order
        # replay through (voice-1 → voice-2 → voice-1 retry: the second
        # voice-1 passes because last is now voice-2). Each transcript
        # carries its own request_id, so two genuinely-distinct shouts of
        # the same phrase (e.g. "再来！再来！") arrive with different
        # request_ids and both deliver.
        #
        # Fallback for callers that don't send request_id (legacy paths /
        # unit-test scaffolding): key on text alone and gate by the time
        # since last-seen so tight retransmits collapse but a genuine
        # repeat 1s+ later still delivers. (An earlier "text:int(ts)"
        # bucketing missed cross-second close pairs like 0.95s → 1.05s.)
        seen_ids = state.get("_external_voice_seen_request_ids")
        if not isinstance(seen_ids, OrderedDict):
            seen_ids = OrderedDict()
            state["_external_voice_seen_request_ids"] = seen_ids
        # 1. Prune expired entries (TTL) — opportunistic cleanup, always safe.
        ttl_cutoff = now - _rt._EXTERNAL_VOICE_DEDUP_TTL_SECONDS
        while seen_ids:
            oldest_id = next(iter(seen_ids))
            if seen_ids[oldest_id] < ttl_cutoff:
                seen_ids.pop(oldest_id, None)
                continue
            break
        # 2. Decide if the incoming key is a duplicate BEFORE touching the
        #    LRU cap — otherwise an existing-but-oldest entry could be
        #    LRU-evicted in step 3 right before its retry, breaking
        #    request-id idempotency at 64+ unique-id high throughput.
        current_request_id = str(request_id or "")
        idempotency_key = current_request_id or f"__no_id__:{text}"
        last_seen_at = seen_ids.get(idempotency_key)
        is_duplicate = last_seen_at is not None and (
            bool(current_request_id)
            # no request_id → 1s window
            or (now - last_seen_at) < 1.0
        )
        if is_duplicate:
            _rt.logger.info(
                "🎮 游戏语音转写去重: lanlan=%s "
                "request_id_present=%s text_length=%s",
                lanlan_name,
                bool(current_request_id),
                len(text),
            )
            return True
        # 3. Inserting a new key (or a no_id repeat past 1s window) — only
        #    now enforce the LRU cap.
        while len(seen_ids) >= _rt._EXTERNAL_VOICE_DEDUP_MAX_ENTRIES:
            seen_ids.popitem(last=False)
        seen_ids[idempotency_key] = now
        seen_ids.move_to_end(idempotency_key)

    mgr = _rt.get_session_manager().get(lanlan_name)
    game_type = str(state.get("game_type") or "soccer")
    if kind == "user-voice" and game_type in {"badminton", "soccer"} and mgr is not None:
        # An accepted transcript intervenes between showing and saving a guide.
        from main_logic.role_runtime.runtime import interrupt

        interrupt(mgr)
        from main_logic.role_runtime.install_game import dispatch_routed

        dispatch_routed(getattr(mgr, "_role_runtime", None), state, text, "voice")
    session_id = str(state.get("session_id") or "default")
    memory_enabled = _rt._game_memory_player_interaction_enabled(state, game_type)
    _rt._append_game_session_debug_log(
        game_type,
        session_id,
        lanlan_name=lanlan_name,
        category="external_input",
        event="external_input_routed",
        message="外部输入已转入小游戏路由",
        details={
            "source": source,
            "mode": mode,
            "kind": kind,
            "request_id": request_id or "",
            "text_length": len(text),
            "memory_enabled": memory_enabled,
        },
        sensitive_possible=True,
    )
    memory_fields = _rt._game_memory_policy_fields(game_type)
    normalized_memory_type = _rt._normalize_game_memory_type(game_type)
    memory_player_camel_key = (
        _rt._game_memory_camel_key(normalized_memory_type, memory_fields[1])
        if normalized_memory_type in {"soccer", "badminton"}
        else "gameMemoryPlayerInteractionEnabled"
    )
    memory_player_snake_key = memory_fields[1]
    _rt._append_route_activation(
        state,
        "external_voice_hijacked_by_game" if kind == "user-voice" else "external_text_hijacked_by_game",
        mode,
        {"request_id": request_id or ""},
    )
    if mgr and hasattr(mgr, "mirror_user_input"):
        mirror_metadata = _rt.build_mirror_meta(
            source=source,
            kind=game_type,
            session_id=session_id,
            event={"memory_enabled": memory_enabled},
        )
        route_instance_id = str(state.get("_sdk_route_instance_id") or "")
        if route_instance_id:
            mirror_metadata["sdk_route_instance_id"] = route_instance_id
        await mgr.mirror_user_input(
            text,
            metadata=mirror_metadata,
            request_id=request_id,
            input_type=(
                _rt.MIRROR_USER_VOICE_TRANSCRIPT_INPUT_TYPE
                if kind == "user-voice"
                else _rt.MIRROR_USER_TEXT_INPUT_TYPE
            ),
            send_to_frontend=kind == "user-voice",
        )
    # ``mirror_user_input`` awaits the frontend websocket, so a replacement route
    # can start -- and finalize this state -- while we are blocked there.
    # Everything below is a side effect that cannot be taken back:
    # ``send_user_activity()`` is manager-wide and interrupts whatever the
    # CURRENT route is speaking, and the appends land on a route that may
    # already be finalized. ``_run_game_chat`` further down validates ownership
    # for its own call, but that check cannot undo any of these.
    # Returning True (not False) matches how supersession is already reported
    # here: the transcript was consumed and must not be retried elsewhere.
    if _rt._get_active_game_route_state(lanlan_name, game_type) is not state:
        _rt.logger.info(
            "🎮 外部输入镜像期间路由已被替换，跳过后续副作用: game=%s session=%s lanlan=%s",
            game_type,
            session_id,
            lanlan_name,
        )
        return True

    # This scene uses a prepared media-clock reaction track. External text/STT
    # must not start generic game chat or interrupt the track. Host controls own
    # pause/stop; ordinary plugin responses remain behind the takeover gate.
    if game_type == "watch-together":
        return True

    if mgr and hasattr(mgr, "send_user_activity"):
        try:
            await mgr.send_user_activity()
        except Exception as exc:
            _rt.logger.debug("🎮 游戏外部输入打断当前语音失败: %s", exc)

    if game_type == "drawing_guess":
        if kind == "user-voice":
            # The drawing page is the sole consumer of host-owned final ASR.
            # The mirror above becomes the SDK ``voice.onTranscript`` event and
            # the page submits it through the declared ``round:input`` command.
            # Do not also append a generic output or run ``_run_game_chat``
            # here: the page intentionally monitors with ``outputs: false``,
            # and a second backend consumer would judge/reply twice.
            return True

        # Main-window text has no SDK transcript relay. Keep it in the drawing
        # feature's own input policy instead of exposing its private round state
        # (notably ``user_draw_answer``) to the generic game LLM.
        try:
            from .drawing_guess import handle_external_drawing_guess_transcript

            result = await handle_external_drawing_guess_transcript(
                lanlan_name,
                session_id,
                text,
                route_state=state,
                request_id=request_id,
                source=source,
                kind=kind,
            )
            if (isinstance(result, dict) and result.get("source") == "game_time" and result.get("message")
                    and mgr is not None and _rt.get_session_manager().get(lanlan_name) is mgr
                    and _rt._get_active_game_route_state(lanlan_name, game_type) is state):
                await mgr.render_chat_blocks(
                    [{"type": "text", "plain_text": True, "text": result["message"]}],
                    request_id=request_id, source="system", source_name="N.E.K.O.",
                )
        except Exception as exc:
            _rt.logger.warning(
                "drawing_guess external text handling failed: error_type=%s",
                type(exc).__name__,
            )
        return True

    event = (
        _rt._build_external_voice_event(state, text)
        if kind == "user-voice"
        else _rt._build_external_text_event(state, text)
    )
    _rt._append_game_dialog(state, {
        "type": "user",
        "source": source,
        "text": text,
        "request_id": request_id or "",
    })
    _rt._append_game_output(state, {
        "type": "game_external_input",
        "source": source,
        "request_id": request_id or "",
        "ts": now,
        "input_ts": now,
        "event": event,
        "meta": {
            "kind": kind,
            "round": event.get("round"),
            "priority": 8,
            "itemCount": 1,
            "inputText": text,
            "hasUserSpeech": kind == "user-voice",
            "hasUserText": kind == "user-text",
            # Player input and NEKO's direct response share this game-memory switch.
            memory_player_camel_key: memory_enabled,
            memory_player_snake_key: memory_enabled,
            "gameMemoryEnabled": memory_enabled,
            "game_memory_enabled": memory_enabled,
            "inputTs": now,
        },
    })
    llm_started_at = _rt.time.time()
    # Main-window text/realtime voice can arrive without a route-page payload.
    # Refresh from the live manager so a WebSocket render-language update is
    # visible immediately instead of waiting for the next route heartbeat.
    _rt._update_game_route_language_from_payload(state, {})
    route_prompt_locale = str(state.get("user_language") or "").strip()
    game_chat_kwargs = (
        {"prompt_locale": route_prompt_locale}
        if route_prompt_locale
        else {}
    )
    result = await _rt._run_game_chat(
        game_type,
        session_id,
        event,
        expected_route_state=state,
        expected_route_instance_id=str(
            state.get("_sdk_route_instance_id") or ""
        ),
        **game_chat_kwargs,
    )
    if result.get("skipped"):
        return True
    result_ts = _rt.time.time()
    _rt._append_game_dialog(state, {
        "type": "assistant",
        "source": "game_llm",
        "line": result.get("line", ""),
        "control": result.get("control", {}),
        "request_id": request_id or "",
    })
    output = {
        "type": "game_llm_result",
        "source": source,
        "request_id": request_id or "",
        "ts": result_ts,
        "input_ts": now,
        "llm_started_ts": llm_started_at,
        "llm_elapsed_ms": int(max(0.0, result_ts - llm_started_at) * 1000),
        "event": event,
        "result": result,
        "meta": {
            "kind": kind,
            "round": event.get("round"),
            "priority": 8,
            "itemCount": 1,
            "hasUserSpeech": kind == "user-voice",
            "hasUserText": kind == "user-text",
            # Likewise: the player-interaction switch covers both mirrored user input and NEKO's direct reply.
            memory_player_camel_key: memory_enabled,
            memory_player_snake_key: memory_enabled,
            "gameMemoryEnabled": memory_enabled,
            "game_memory_enabled": memory_enabled,
            "voiceAlreadyHandled": False,
            "inputTs": now,
            "llmStartedTs": llm_started_at,
            "llmElapsedMs": int(max(0.0, result_ts - llm_started_at) * 1000),
        },
    }
    _rt._append_game_output(state, output)

    line = str(result.get("line") or "").strip()
    if not line and mgr and hasattr(mgr, "send_status"):
        await mgr.send_status(json.dumps({
            "code": "GAME_ROUTE_LLM_FAILED",
            "details": {"source": source, "error": result.get("error", "empty_line")},
        }))
    return True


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
    """Route a voice transcript into the active game route, if any.

    Also registered as the ``game`` kind's ``route_voice_transcript`` in
    ``utils.external_route_registry`` so ``main_logic`` can dispatch
    transcripts without taking a ``main_logic → main_routers`` import.
    """
    from . import runtime as _rt
    state = _rt._get_active_game_route_state(lanlan_name, game_type)
    if not state or (expected_state is not None and state is not expected_state):
        return False
    if session_id and str(state.get("session_id") or "") != str(session_id):
        return False
    if sdk_route_instance_id is not None and str(
        state.get("_sdk_route_instance_id") or ""
    ) != str(sdk_route_instance_id or ""):
        return False
    return await _rt._route_external_transcript_to_game(
        lanlan_name,
        state,
        transcript,
        source="external_voice_route",
        mode="voice",
        kind="user-voice",
        request_id=request_id,
    )


def is_game_route_locked(lanlan_name: str) -> bool:
    """True while a game route occupies ``lanlan_name``'s slot.

    The exit flow flips ``game_route_active`` off first and releases the
    session takeover only after cancelling route speech and pushing the window
    close, so the slot stays occupied while a route state still carries its
    takeover token. The token lives on the route state (popped exactly at the
    release point), not on the manager, so a manager replaced mid-teardown
    cannot unlock the slot early.
    """
    from . import runtime as _rt
    if _rt._get_active_game_route_state(lanlan_name) is not None:
        return True
    target = str(lanlan_name or "")
    return any(
        str(state.get("lanlan_name") or "") == target and _rt._TAKEOVER_TOKEN_KEY in state
        for state in list(_rt._game_route_states.values())
    )


async def finalize_game_routes_for_character(old_lanlan_name: str) -> int:
    """Finalize every active game route for ``old_lanlan_name`` synchronously.

    B8: when the user switches the active character via
    ``POST /api/characters/current_catgirl``, the previous character may
    still own an active game route. Without this hook, the route's heartbeat
    keeps the slot live for up to 10-60s while the now-irrelevant
    ``OmniOfflineClient`` keeps consuming events (and the stale
    SessionManager takeover keeps muting the new character's ordinary
    chat output). Finalizing immediately at switch time releases the
    takeover and closes the LLM session.

    Concurrency (codex P2 follow-up): the snapshot + iterate + finalize
    block runs under the per-``lanlan_name`` supersede lock (the same OUTER
    lock ``game_route_start`` takes). Without it, a concurrent
    ``/route/start`` for the same ``lanlan_name`` can activate a NEW route
    AFTER we snapshot ``_game_route_states`` and escape cleanup — the
    character switch then completes with an old-character route still
    active (takeover, session, heartbeat all live), defeating B8's
    "immediate teardown on switch" guarantee. Holding the supersede lock
    across the whole sweep forces any concurrent ``/route/start`` for the
    same ``lanlan_name`` to land strictly before (in which case our
    snapshot includes it) or strictly after (in which case our cleanup
    completed first and the new route is intentional post-switch state
    the caller can deal with separately).

    Lock ordering: OUTER ``_route_supersede_locks[lanlan_name]`` then
    INNER ``_route_state_locks[(lanlan, game_type)]`` per iteration.
    Same direction as ``game_route_start`` — no deadlock window.

    Returns the number of routes finalized.
    """
    from . import runtime as _rt
    target = str(old_lanlan_name or "")
    if not target:
        return 0
    supersede_lock = _rt._get_supersede_lock(target)
    finalized_count = 0
    async with supersede_lock:
        candidates = [
            candidate
            for candidate in list(_rt._game_route_states.values())
            if candidate.get("game_route_active")
            and str(candidate.get("lanlan_name") or "") == target
        ]
        for old_state in candidates:
            old_game_type = str(old_state.get("game_type") or "")
            _rt.logger.warning(
                "🎮 角色切换前结束旧角色游戏路由: lanlan=%s game=%s session=%s",
                target,
                old_game_type,
                old_state.get("session_id") or "",
            )
            route_lock = _rt._get_route_lock(target, old_game_type)
            try:
                async with route_lock:
                    if not old_state.get("game_route_active"):
                        if old_state.get("_exit_task"):
                            await _rt.asyncio.shield(old_state["_exit_task"])
                        continue
                    await _rt._finalize_game_route_state(
                        old_state,
                        reason="character_switch",
                        close_game_session=True,
                    )
                    finalized_count += 1
            except Exception as exc:
                _rt.logger.warning(
                    "🎮 角色切换收尾失败: lanlan=%s game=%s err=%s",
                    target,
                    old_game_type,
                    exc,
                    exc_info=True,
                )
    return finalized_count


async def route_external_stream_message(
    lanlan_name: str,
    message: dict,
    *,
    expected_state: dict | None = None,
) -> bool:
    """Return True when a main WebSocket stream_data message was consumed by game routing."""
    from . import runtime as _rt
    state = _rt._get_active_game_route_state(lanlan_name)
    if not state or (expected_state is not None and state is not expected_state):
        return False

    mgr = _rt.get_session_manager().get(lanlan_name)
    input_type = message.get("input_type")
    game_type = str(state.get("game_type") or "soccer")
    request_id = str(message.get("request_id") or "") or None

    if input_type == "text":
        text = str(message.get("data") or "").strip()
        owner = getattr(mgr, "_role_runtime", None)
        if text and owner is not None and game_type in {"badminton", "soccer"}:
            from main_logic.role_runtime import install_game

            if await install_game.try_routed_text(owner, state, message):
                return True
        return await _rt._route_external_transcript_to_game(
            lanlan_name,
            state,
            text,
            source="external_text_route",
            mode="text",
            kind="user-text",
            request_id=request_id,
        )

    if input_type == "audio":
        transcript = str(message.get("transcript") or message.get("text") or "").strip()
        if transcript:
            return await _rt.route_external_voice_transcript(
                lanlan_name,
                transcript,
                request_id=request_id,
                game_type=game_type,
                session_id=str(state.get("session_id") or ""),
                expected_state=state,
            )
        _rt._append_route_activation(state, "external_voice_hijacked_by_game", "voice")
        if not state.get("_voice_stt_gate_active_notified"):
            state["_voice_stt_gate_active_notified"] = True
            status_payload = {
                "code": "GAME_VOICE_STT_GATE_ACTIVE",
                "details": {
                    "game_type": game_type,
                    "session_id": str(state.get("session_id") or ""),
                    "lanlan_name": lanlan_name,
                    **({
                        "sdk_route_instance_id": str(state.get("_sdk_route_instance_id")),
                    } if state.get("_sdk_route_instance_id") else {}),
                    # Stable capability contract: this first edge only means
                    # that the host owns capture and is resolving its backend
                    # transcription route. The actual native/independent
                    # provider arrives through the existing ASR status stream.
                    "capture_owner": "host",
                    "transcription_mode": "backend_pending",
                    "provider": "",
                    "ready": False,
                    "stt_provider": str(message.get("stt_provider") or "realtime"),
                    "message": "游戏期间主语音入口已被游戏路由接管。宿主正在按 Core 能力和用户设置选择原生或独立 STT；最终转写交给游戏路由，普通 chat LLM 输出在 SessionManager 层被静音（session takeover）。",
                },
            }
            _rt._append_game_output(state, {
                "type": "game_voice_stt_gate",
                "source": "external_voice_hijacked_by_game",
                "request_id": request_id or "",
                "ts": _rt.time.time(),
                "status": "active",
                "details": status_payload["details"],
            })
            if mgr and hasattr(mgr, "send_status"):
                await mgr.send_status(json.dumps(status_payload))
        return True

    if input_type in {"screen", "camera"}:
        if mgr and hasattr(mgr, "send_status"):
            await mgr.send_status(json.dumps({
                "code": "GAME_ROUTE_MEDIA_SKIPPED",
                "details": {"input_type": input_type, "game_type": game_type},
            }))
        return True

    return True


def _compact_realtime_context_text(game_type: str, payload: Dict[str, Any], language: str | None = None) -> str:
    """Build a short non-voice context block for an active Realtime session.

    This is intentionally not a semantic summary. The game side sends current
    state plus recent evidence; the Realtime model decides how to use it.
    """
    from . import runtime as _rt
    state = payload.get("state") if isinstance(payload.get("state"), dict) else {}
    items = payload.get("pendingItems") if isinstance(payload.get("pendingItems"), list) else []
    source = str(payload.get("source") or "game")
    texts = _rt.get_compact_realtime_context_texts(language)

    safe_items = []
    for item in items[-6:]:
        if not isinstance(item, dict):
            continue
        safe_items.append({
            "type": item.get("type"),
            "kind": item.get("kind"),
            "textRaw": item.get("textRaw"),
            "round": item.get("round"),
            "snapshot": item.get("snapshot"),
        })

    context = {
        "game": game_type,
        "source": source,
        "currentState": state,
        "recentItems": safe_items,
        "instruction": texts["instruction"],
    }
    return f"{texts['header']}\n" + json.dumps(context, ensure_ascii=False)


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
    session_id = str(data.get('session_id', 'default'))
    route_instance_ids = _rt._sdk_route_instance_ids(data)
    route_instance_id = route_instance_ids[0] if route_instance_ids else ""
    lanlan_name = _rt._resolve_lanlan_name(data.get("lanlan_name"))
    exit_reason = str(data.get("reason") or default_reason)
    postgame_options = _rt._normalize_postgame_options(data.get("postgameProactive"), reason=exit_reason)
    state = None
    route_was_already_completed = False
    if lanlan_name:
        # Serialize the no-match decision against route/start. If this end won
        # the lock before activation, leave a bounded exact-session tombstone;
        # if start won, adopt the now-active state and finalize it normally.
        supersede_lock = _rt._get_supersede_lock(lanlan_name)
        end_route_lock = _rt._get_route_lock(lanlan_name, game_type)
        async with supersede_lock:
            async with end_route_lock:
                candidate = _rt._game_route_states.get(_rt._route_state_key(lanlan_name, game_type))
                candidate_session_matches = bool(
                    candidate and str(candidate.get("session_id") or "") == session_id
                )
                candidate_instance_id = str(
                    (candidate or {}).get("_sdk_route_instance_id") or ""
                )
                candidate_instance_matches = bool(
                    (
                        not candidate_instance_id
                        and not route_instance_ids
                    )
                    or (
                        candidate_instance_id
                        and candidate_instance_id in route_instance_ids
                    )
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
                            _rt._remember_game_route_end_before_start(
                                lanlan_name,
                                game_type,
                                session_id,
                                pending_id,
                            )
                    for pending_id in route_instance_ids:
                        if pending_id == candidate_instance_id:
                            continue
                        _rt._remember_game_route_end_before_start(
                            lanlan_name,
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
                        _rt._remember_game_route_end_before_start(
                            lanlan_name,
                            game_type,
                            session_id,
                            pending_id,
                        )
    _rt._append_game_session_debug_log(
        game_type,
        session_id,
        lanlan_name=lanlan_name,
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
            finalized = await _rt._finalize_game_route_state(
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
            _rt._absorb_request_language(data, lanlan_name)
            _rt._update_game_route_language_from_payload(state, data)
            score_session_mode = _rt._normalize_badminton_mode(state.get("mode")) if _rt._is_badminton_game_type(game_type) else ""
            _rt._update_route_start_state_from_payload(state, data, exiting=True)
            current_state = data.get("currentState")
            if isinstance(current_state, dict):
                state["last_state"] = current_state
                if isinstance(current_state.get("score"), dict):
                    state["finalScore"] = dict(current_state.get("score") or {})
            final_score = data.get("finalScore")
            if isinstance(final_score, dict):
                state["finalScore"] = final_score
            if "game_memory_tail_count" in data or "gameMemoryTailCount" in data:
                state["game_memory_tail_count"] = _rt._normalize_game_memory_tail_count(
                    data.get("game_memory_tail_count", data.get("gameMemoryTailCount"))
                )
            _rt._update_game_memory_enabled_from_payload(state, data, game_type=game_type)
            # B1: serialize against /route/start supersede + heartbeat sweep
            # finalize. ``_finalize_game_route_state`` itself dedupes via the
            # state-attached ``_exit_task``, but ``/route/start`` scans across
            # all game types for this lanlan. Take the same per-lanlan OUTER
            # supersede lock before the per-(lanlan, game_type) INNER lock so a
            # late badminton end cannot clear the takeover for a freshly
            # started soccer route.
            supersede_lock = _rt._get_supersede_lock(lanlan_name)
            end_route_lock = _rt._get_route_lock(lanlan_name, game_type)
            try:
                async with supersede_lock:
                    async with end_route_lock:
                        finalized = await _rt._finalize_game_route_state(
                            state,
                            reason=exit_reason,
                            close_game_session=True,
                            close_debug_log=False,
                        )
                archive = finalized["archive"]
                archive_memory = finalized["archive_memory"]
                if (
                    _rt._is_badminton_game_type(game_type)
                    and state.get("game_started") is True
                    and _rt._badminton_end_payload_completed_round(data)
                ):
                    score_session_totals = _rt._badminton_score_totals_from_data(state.get("finalScore"))
                    if score_session_totals:
                        _rt._remember_badminton_score_session(
                            lanlan_name,
                            session_id,
                            score_session_mode,
                            score_session_totals,
                        )
                if _rt._game_memory_postgame_context_enabled(archive) is False:
                    postgame_options["enabled"] = False
                if isinstance(archive_memory, dict) and archive_memory.get("status") == "skipped":
                    postgame_options["enabled"] = False
                postgame_result = await _rt._deliver_game_postgame(
                    game_type,
                    session_id,
                    lanlan_name,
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
        closed = await _rt._close_and_remove_session(game_type, session_id, lanlan_name)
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
        result["state"] = _rt._public_route_state(state)
    _rt._append_game_session_debug_log(
        game_type,
        session_id,
        lanlan_name=lanlan_name,
        category="route",
        event="route_end_completed",
        message="小游戏路由结束完成",
        details={
            "reason": exit_reason,
            "closed": closed,
            "route_closed": bool(archive),
            "archive_memory_status": archive_memory.get("status") if isinstance(archive_memory, dict) else None,
            "postgame_status": postgame_result.get("status") if isinstance(postgame_result, dict) else None,
        },
    )
    _rt._mark_game_session_debug_log_ended(game_type, session_id, lanlan_name=lanlan_name, reason=exit_reason)
    if state:
        state["_exit_defer_debug_log_close"] = False
        if "finalized" in locals() and isinstance(finalized, dict):
            finalized["debug_log_ended"] = True
    return result


async def _load_game_character_prompt_locale(lanlan_name: str) -> tuple[str, bool]:
    """Read the durable template locale and report whether the read was authoritative."""
    from . import runtime as _rt
    if not lanlan_name:
        return "", False
    try:
        from urllib.parse import quote

        from config import MEMORY_SERVER_PORT
        from utils.internal_http_client import get_internal_http_client
        from utils.language_utils import (
            is_supported_language_code,
            normalize_language_code,
        )

        response = await get_internal_http_client().get(
            f"http://127.0.0.1:{MEMORY_SERVER_PORT}/prompt-locale/"
            f"{quote(lanlan_name, safe='')}",
            timeout=2.5,
        )
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict) or payload.get("success") is not True:
            return "", False
        if "language" not in payload:
            return "", False
        language = payload["language"]
        if language is None or language == "":
            return "", True
        if not is_supported_language_code(language):
            return "", False
        return normalize_language_code(language, format="full"), True
    except Exception as exc:
        _rt.logger.debug(
            "game character prompt locale unavailable: %s",
            type(exc).__name__,
        )
        return "", False


async def cleanup_expired_sessions():
    """Clean up expired game sessions. Can be registered as a background task by the startup event."""
    from . import runtime as _rt
    next_session_cleanup_at = 0.0
    while True:
        await _rt.asyncio.sleep(_rt._GAME_ROUTE_HEARTBEAT_SWEEP_SECONDS)
        now = _rt.time.time()

        try:
            get_takeover_lease_registry().sweep_expired()
        except Exception as e:
            _rt.logger.warning("takeover lease periodic sweep failed: err=%s", e, exc_info=True)

        heartbeat_expired_routes = [
            (k, v) for k, v in list(_rt._game_route_states.items())
            if (
                v.get("game_route_active")
                and v.get("heartbeat_enabled", True)
                and not v.get("_exit_task")
                and _rt._route_heartbeat_expired(v, now)
            )
        ]
        for key, state in heartbeat_expired_routes:
            last_heartbeat = float(state.get("last_heartbeat_at", state.get("created_at", 0)) or 0)
            last_activity = float(state.get("last_activity", state.get("created_at", 0)) or 0)
            idle_seconds = now - _rt._route_liveness_at(state)
            timeout_seconds = _rt._route_heartbeat_timeout_seconds(state)
            _rt.logger.warning(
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
            sweep_lanlan = str(state.get("lanlan_name") or "")
            sweep_game_type = str(state.get("game_type") or "")
            sweep_supersede_lock = _rt._get_supersede_lock(sweep_lanlan)
            sweep_lock = _rt._get_route_lock(sweep_lanlan, sweep_game_type)
            try:
                async with sweep_supersede_lock:
                    async with sweep_lock:
                        # Peer (e.g. /route/start supersede or /route/end) may
                        # have already finalized the slot while we waited for
                        # the locks; recheck and skip if so.
                        if not state.get("game_route_active") or state.get("_exit_task"):
                            if state.get("_exit_task"):
                                await _rt.asyncio.shield(state["_exit_task"])
                            continue
                        # Why: a concurrent ``/route/heartbeat`` may have
                        # bumped ``last_heartbeat_at`` between the lock-free
                        # expired-scan and the lock acquisition above. The
                        # browser is alive; finalizing here would kill a
                        # live route. Re-check inside the lock with a fresh
                        # ``time.time()`` and skip if the route recovered.
                        if not _rt._route_heartbeat_expired(state, _rt.time.time()):
                            continue
                        await _rt._finalize_game_route_state(
                            state,
                            reason="heartbeat_timeout",
                            close_game_session=True,
                        )
            except Exception as e:
                _rt.logger.warning("🎮 游戏页心跳超时退出兜底失败: key=%s err=%s", key, e, exc_info=True)

        if now < next_session_cleanup_at:
            continue
        next_session_cleanup_at = now + _rt._SESSION_CLEANUP_SWEEP_SECONDS

        expired = [
            k for k, v in list(_rt._game_sessions.items())
            if now - v['last_activity'] > _rt._SESSION_TIMEOUT_SECONDS
        ]
        # One bad entry must not end this sweeper task: it also runs the
        # heartbeat-timeout fallback for every route.
        for key in expired:
            try:
                lanlan_name, game_type, session_id = _rt._parse_game_session_key(key)
                if await _rt._close_and_remove_session(game_type, session_id, lanlan_name):
                    _rt.logger.info("🎮 清理过期游戏 session: %s", key)
            except Exception as e:
                _rt.logger.warning("🎮 清理过期游戏 session 失败: key=%s err=%s", key, e, exc_info=True)

        try:
            await _rt._drop_expired_route_states(now)
        except Exception as e:
            _rt.logger.warning("🎮 清理过期游戏路由状态失败: err=%s", e, exc_info=True)


# How many failed sweeps before a state whose release keeps failing is dropped
# anyway (logged as an error; its token may still be held).
_EXPIRED_ROUTE_RELEASE_MAX_ATTEMPTS = 5
_EXPIRED_ROUTE_RELEASE_FAILURES_KEY = "_expired_release_failures"


async def _drop_expired_route_states(now: float) -> None:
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
    from . import runtime as _rt
    expired_routes = [
        (k, v) for k, v in list(_rt._game_route_states.items())
        if (
            not v.get("game_route_active")
            and now - float(v.get("exit_started_at", v.get("last_activity", 0)) or 0) > _rt._SESSION_TIMEOUT_SECONDS
        )
    ]
    for key, state in expired_routes:
        # An earlier key's voice resume awaits: a /route/start may have put a
        # new state at this key meanwhile (or revived this one). Only the
        # state found expired is handled; a newer one is never touched.
        if _rt._game_route_states.get(key) is not state or state.get("game_route_active"):
            continue
        try:
            if state.get(_rt._TAKEOVER_TOKEN_KEY) is not None:
                lanlan_name = str(state.get("lanlan_name") or "")
                mgr = _rt.get_session_manager().get(lanlan_name) if lanlan_name else None
                handoff = _rt._release_route_takeover(state, mgr)
                _rt.logger.warning(
                    "🎮 过期游戏路由仍持有 takeover 令牌，清理前释放: key=%s handoff=%s",
                    key,
                    handoff,
                )
                # Same rule as the exit flow: a newer owner's voice lease stays.
                resume_voice = getattr(mgr, "_resume_independent_voice_input_after_game", None)
                if handoff and callable(resume_voice) and _rt._game_voice_lease_release_needed(mgr):
                    try:
                        await resume_voice()
                    except Exception as exc:
                        _rt.logger.warning("🎮 清理过期游戏路由时恢复语音输入失败: key=%s err=%s", key, exc)
        except Exception as exc:
            failures = int(state.get(_rt._EXPIRED_ROUTE_RELEASE_FAILURES_KEY) or 0) + 1
            state[_rt._EXPIRED_ROUTE_RELEASE_FAILURES_KEY] = failures
            if failures < _rt._EXPIRED_ROUTE_RELEASE_MAX_ATTEMPTS:
                _rt.logger.warning(
                    "🎮 清理过期游戏路由状态失败，下次再试: key=%s attempt=%s err=%s",
                    key, failures, exc, exc_info=failures == 1,
                )
                continue
            token_held = state.get(_rt._TAKEOVER_TOKEN_KEY) is not None
            _rt.logger.error(
                "🎮 清理过期游戏路由状态连续失败 %s 次，放弃并丢弃%s: key=%s err=%s",
                failures,
                "（takeover 令牌可能仍被持有）" if token_held else "",
                key,
                exc,
                exc_info=True,
            )
        # The same holds after this key's own voice resume.
        if _rt._game_route_states.get(key) is state:
            # Decline whatever is still parked (a no-op once the inbox was
            # closed on the normal path), so no callback is left without ack.
            try:
                _rt._close_takeover_callback_inbox(state, handoff=False)
            except Exception as close_exc:
                _rt.logger.warning("🎮 丢弃过期游戏路由时拒收暂扣回调失败: key=%s err=%s", key, close_exc)
            _release_game_route_lease(state)
            _rt._game_route_states.pop(key, None)
            _rt.logger.info("🎮 清理过期游戏路由状态: %s", key)
