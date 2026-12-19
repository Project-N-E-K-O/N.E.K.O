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

"""External text, voice and media routing, playback and transcript delivery."""

from __future__ import annotations

import json
import logging
import math
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Dict

from config.prompts.prompts_minigame_route import get_compact_realtime_context_texts

from ..character_info import (
    _extract_request_language_full,
    _extract_request_render_language_full,
)
from ..memory_policy import (
    _game_memory_camel_key,
    _game_memory_player_interaction_enabled,
    _game_memory_policy,
    _game_memory_policy_fields,
    _normalize_game_memory_type,
)
from .lifecycle import _append_game_output, _append_route_activation


@dataclass(frozen=True, slots=True, kw_only=True)
class InputDelivery:
    """Late-bound delivery adapters shared by voice and text input."""

    build_meta: Callable[..., dict]
    text_input_type: str
    voice_input_type: str
    append_dialog: Callable[[dict, dict], None]
    debug_event: Callable[..., Any]
    update_language: Callable[[dict, dict], None]
    run_chat: Callable[..., Awaitable[dict]]
    accept_role_voice: Callable[[Any, dict, str], None]
    submit_drawing_text: Callable[..., Awaitable[dict]]


def _update_game_route_language_from_payload(
    state: dict, data: dict, *, log: logging.Logger, session_manager_fn: Callable[[], Any]
) -> None:
    """Refresh route-local prompt locale using the live preference precedence."""
    request_language_full = _extract_request_language_full(data)
    if request_language_full:
        state["user_language"] = request_language_full
        state["user_language_source"] = "request"
        return

    manager_language_full = None
    manager_render_language_full = None
    manager_language_is_explicit = False
    try:
        lanlan_name = str(state.get("lanlan_name") or "").strip()
        manager = session_manager_fn().get(lanlan_name) if lanlan_name else None
        if manager is not None:
            manager_language_is_explicit = bool(getattr(manager, "_user_language_explicit", False))
            manager_language_full = _extract_request_language_full(
                {
                    "language": getattr(manager, "user_language", None),
                }
            )
            manager_render_language_full = _extract_request_render_language_full(
                {
                    "render_language": getattr(
                        manager,
                        "_conversation_render_language",
                        None,
                    ),
                }
            )
    except Exception:
        log.debug(
            "game route language refresh failed to inspect explicit manager locale: lanlan=%s",
            state.get("lanlan_name"),
        )
    if manager_language_is_explicit and manager_language_full:
        state["user_language"] = manager_language_full
        state["user_language_source"] = "session"
        return

    request_render_language_full = _extract_request_render_language_full(data)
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
    mirror_meta_fn: Callable[..., dict],
) -> Dict[str, Any]:
    speak = getattr(mgr, "mirror_assistant_speech", None)
    if not callable(speak):
        return {"ok": False, "reason": "project_tts_method_unavailable", "audio_sent": False}
    metadata = mirror_meta_fn(
        source="game_route",
        kind=game_type,
        session_id=session_id,
        event=event if isinstance(event, dict) else {},
    )
    before_state = _project_tts_pipeline_state(mgr)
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
                "after": _project_tts_pipeline_state(mgr),
            },
            "voice_source": {"provider": "project_tts", "method": "project_tts"},
        }
    if isinstance(result, dict):
        result.setdefault("playback_gain", playback_gain)
        result.setdefault("tts_pipeline", {})
        result["tts_pipeline"] = {
            "before": before_state,
            "after": _project_tts_pipeline_state(mgr),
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
    mirror_meta_fn: Callable[..., dict],
) -> Dict[str, Any]:
    mirror = getattr(mgr, "mirror_assistant_output", None)
    if not callable(mirror):
        return {"ok": False, "reason": "project_text_mirror_method_unavailable", "mirrored": False}
    metadata = mirror_meta_fn(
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
    return _build_external_user_event(state, text, kind="user-text", source="external_text_route")


def _build_external_voice_event(state: dict, text: str) -> dict:
    return _build_external_user_event(state, text, kind="user-voice", source="external_voice_route")


def _build_external_user_event(state: dict, text: str, *, kind: str, source: str) -> dict:
    current_state = state.get("last_state") if isinstance(state.get("last_state"), dict) else {}
    event_type = "user_text" if kind == "user-text" else "user_voice"
    game_type = _normalize_game_memory_type(state.get("game_type"))
    policy = _game_memory_policy(game_type, state)
    fields = _game_memory_policy_fields(game_type)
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
        "pendingItems": [
            {
                "type": event_type,
                "kind": kind,
                "textRaw": text,
                "snapshot": current_state,
            }
        ],
    }
    if game_type in {"soccer", "badminton"}:
        event.update(
            {
                f"{game_type}GameMemoryEnabled": master,
                f"{game_type}_game_memory_enabled": master,
                f"{game_type}GameMemoryPlayerInteractionEnabled": player_interaction,
                f"{game_type}_game_memory_player_interaction_enabled": player_interaction,
                f"{game_type}GameMemoryEventReplyEnabled": event_reply,
                f"{game_type}_game_memory_event_reply_enabled": event_reply,
            }
        )
        score = (
            current_state.get("score")
            if isinstance(current_state.get("score"), dict)
            else {
                "player": 0,
                "ai": 0,
            }
        )
        try:
            score_diff = int(score.get("ai", 0)) - int(score.get("player", 0))
        except (TypeError, ValueError):
            score_diff = 0
        event.update(
            {
                "round": current_state.get("round"),
                "mood": current_state.get("mood"),
                "score": score,
                "scoreDiff": score_diff,
                "difficulty": current_state.get("difficulty"),
            }
        )
        event["pendingItems"][0]["round"] = current_state.get("round")
    return event


def _voice_already_seen(
    state: dict,
    text: str,
    request_id: str | None,
    *,
    lanlan_name: str,
    now: float,
    dedup_ttl_seconds: float,
    max_seen_ids: int,
    log: logging.Logger,
) -> bool:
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
    ttl_cutoff = now - dedup_ttl_seconds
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
        log.info(
            "🎮 游戏语音转写去重: lanlan=%s request_id_present=%s text_length=%s",
            lanlan_name,
            bool(current_request_id),
            len(text),
        )
        return True
    # 3. Inserting a new key (or a no_id repeat past 1s window) — only
    #    now enforce the LRU cap.
    while len(seen_ids) >= max_seen_ids:
        seen_ids.popitem(last=False)
    seen_ids[idempotency_key] = now
    seen_ids.move_to_end(idempotency_key)
    return False


async def _route_external_transcript_to_game(
    lanlan_name: str,
    state: dict,
    text: str,
    *,
    source: str,
    mode: str,
    kind: str,
    request_id: str | None = None,
    delivery: InputDelivery,
    log: logging.Logger,
    active_state_fn: Callable[..., dict | None],
    session_manager_fn: Callable[[], Any],
    clock: Callable[[], float],
    max_seen_ids: int,
    dedup_ttl_seconds: float,
) -> bool:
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
        log.info(
            "🎮 transcript short-circuit: route exiting/inactive lanlan=%s mode=%s kind=%s",
            lanlan_name,
            mode,
            kind,
        )
        return True

    now = clock()
    if kind == "user-voice":
        if _voice_already_seen(
            state,
            text,
            request_id,
            lanlan_name=lanlan_name,
            now=now,
            dedup_ttl_seconds=dedup_ttl_seconds,
            max_seen_ids=max_seen_ids,
            log=log,
        ):
            return True

    mgr = session_manager_fn().get(lanlan_name)
    game_type = str(state.get("game_type") or "soccer")
    if kind == "user-voice" and game_type in {"badminton", "soccer"} and mgr is not None:
        # An accepted transcript intervenes between showing and saving a guide.
        delivery.accept_role_voice(mgr, state, text)
    session_id = str(state.get("session_id") or "default")
    memory_enabled = _game_memory_player_interaction_enabled(state, game_type)
    delivery.debug_event(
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
    memory_fields = _game_memory_policy_fields(game_type)
    normalized_memory_type = _normalize_game_memory_type(game_type)
    memory_player_camel_key = (
        _game_memory_camel_key(normalized_memory_type, memory_fields[1])
        if normalized_memory_type in {"soccer", "badminton"}
        else "gameMemoryPlayerInteractionEnabled"
    )
    memory_player_snake_key = memory_fields[1]
    _append_route_activation(
        state,
        "external_voice_hijacked_by_game" if kind == "user-voice" else "external_text_hijacked_by_game",
        mode,
        {"request_id": request_id or ""},
    )
    if mgr and hasattr(mgr, "mirror_user_input"):
        mirror_metadata = delivery.build_meta(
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
            input_type=(delivery.voice_input_type if kind == "user-voice" else delivery.text_input_type),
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
    if active_state_fn(lanlan_name, game_type) is not state:
        log.info(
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
            log.debug("🎮 游戏外部输入打断当前语音失败: %s", type(exc).__name__)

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
            result = await delivery.submit_drawing_text(
                lanlan_name,
                session_id,
                text,
                route_state=state,
                request_id=request_id,
                source=source,
                kind=kind,
            )
            if (
                isinstance(result, dict) and result.get("source") == "game_time" and result.get("message")
                and mgr is not None and session_manager_fn().get(lanlan_name) is mgr
                and active_state_fn(lanlan_name, game_type) is state
            ):
                await mgr.render_chat_blocks(
                    [{"type": "text", "plain_text": True, "text": result["message"]}],
                    request_id=request_id, source="system", source_name="N.E.K.O.",
                )
        except Exception as exc:
            log.warning(
                "drawing_guess external text handling failed: error_type=%s",
                type(exc).__name__,
            )
        return True

    event = (
        _build_external_voice_event(state, text)
        if kind == "user-voice"
        else _build_external_text_event(state, text)
    )
    delivery.append_dialog(
        state,
        {
            "type": "user",
            "source": source,
            "text": text,
            "request_id": request_id or "",
        },
    )
    _append_game_output(
        state,
        {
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
        },
    )
    llm_started_at = clock()
    # Main-window text/realtime voice can arrive without a route-page payload.
    # Refresh from the live manager so a WebSocket render-language update is
    # visible immediately instead of waiting for the next route heartbeat.
    delivery.update_language(state, {})
    route_prompt_locale = str(state.get("user_language") or "").strip()
    game_chat_kwargs = {"prompt_locale": route_prompt_locale} if route_prompt_locale else {}
    result = await delivery.run_chat(
        game_type,
        session_id,
        event,
        expected_route_state=state,
        expected_route_instance_id=str(state.get("_sdk_route_instance_id") or ""),
        **game_chat_kwargs,
    )
    if result.get("skipped"):
        return True
    result_ts = clock()
    delivery.append_dialog(
        state,
        {
            "type": "assistant",
            "source": "game_llm",
            "line": result.get("line", ""),
            "control": result.get("control", {}),
            "request_id": request_id or "",
        },
    )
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
    _append_game_output(state, output)

    line = str(result.get("line") or "").strip()
    if not line and mgr and hasattr(mgr, "send_status"):
        await mgr.send_status(
            json.dumps(
                {
                    "code": "GAME_ROUTE_LLM_FAILED",
                    "details": {"source": source, "error": result.get("error", "empty_line")},
                }
            )
        )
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
    active_state_fn: Callable[..., dict | None],
    route_transcript_fn: Callable[..., Awaitable[bool]],
) -> bool:
    """Route a voice transcript into the active game route, if any.

    Also registered as the ``game`` kind's ``route_voice_transcript`` in
    ``utils.external_route_registry`` so ``main_logic`` can dispatch
    transcripts without taking a ``main_logic → main_routers`` import.
    """
    state = active_state_fn(lanlan_name, game_type)
    if not state or (expected_state is not None and state is not expected_state):
        return False
    if session_id and str(state.get("session_id") or "") != str(session_id):
        return False
    if sdk_route_instance_id is not None and str(state.get("_sdk_route_instance_id") or "") != str(
        sdk_route_instance_id or ""
    ):
        return False
    return await route_transcript_fn(
        lanlan_name,
        state,
        transcript,
        source="external_voice_route",
        mode="voice",
        kind="user-voice",
        request_id=request_id,
    )


async def route_external_stream_message(
    lanlan_name: str,
    message: dict,
    *,
    expected_state: dict | None = None,
    active_state_fn: Callable[..., dict | None],
    session_manager_fn: Callable[[], Any],
    clock: Callable[[], float],
    route_transcript_fn: Callable[..., Awaitable[bool]],
    try_routed_text_fn: Callable[..., Awaitable[bool]],
    route_voice_fn: Callable[..., Awaitable[bool]],
) -> bool:
    """Return True when a main WebSocket stream_data message was consumed by game routing."""
    state = active_state_fn(lanlan_name)
    if not state or (expected_state is not None and state is not expected_state):
        return False

    mgr = session_manager_fn().get(lanlan_name)
    input_type = message.get("input_type")
    game_type = str(state.get("game_type") or "soccer")
    request_id = str(message.get("request_id") or "") or None

    if input_type == "text":
        text = str(message.get("data") or "").strip()
        owner = getattr(mgr, "_role_runtime", None)
        if text and owner is not None and game_type in {"badminton", "soccer"}:
            if await try_routed_text_fn(owner, state, message):
                return True
        return await route_transcript_fn(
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
            return await route_voice_fn(
                lanlan_name,
                transcript,
                request_id=request_id,
                game_type=game_type,
                session_id=str(state.get("session_id") or ""),
                expected_state=state,
            )
        _append_route_activation(state, "external_voice_hijacked_by_game", "voice")
        if not state.get("_voice_stt_gate_active_notified"):
            state["_voice_stt_gate_active_notified"] = True
            status_payload = {
                "code": "GAME_VOICE_STT_GATE_ACTIVE",
                "details": {
                    "game_type": game_type,
                    "session_id": str(state.get("session_id") or ""),
                    "lanlan_name": lanlan_name,
                    **(
                        {
                            "sdk_route_instance_id": str(state.get("_sdk_route_instance_id")),
                        }
                        if state.get("_sdk_route_instance_id")
                        else {}
                    ),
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
            _append_game_output(
                state,
                {
                    "type": "game_voice_stt_gate",
                    "source": "external_voice_hijacked_by_game",
                    "request_id": request_id or "",
                    "ts": clock(),
                    "status": "active",
                    "details": status_payload["details"],
                },
            )
            if mgr and hasattr(mgr, "send_status"):
                await mgr.send_status(json.dumps(status_payload))
        return True

    if input_type in {"screen", "camera"}:
        if mgr and hasattr(mgr, "send_status"):
            await mgr.send_status(
                json.dumps(
                    {
                        "code": "GAME_ROUTE_MEDIA_SKIPPED",
                        "details": {"input_type": input_type, "game_type": game_type},
                    }
                )
            )
        return True

    return True


def _compact_realtime_context_text(
    game_type: str, payload: Dict[str, Any], language: str | None = None
) -> str:
    """Build a short non-voice context block for an active Realtime session.

    This is intentionally not a semantic summary. The game side sends current
    state plus recent evidence; the Realtime model decides how to use it.
    """
    state = payload.get("state") if isinstance(payload.get("state"), dict) else {}
    items = payload.get("pendingItems") if isinstance(payload.get("pendingItems"), list) else []
    source = str(payload.get("source") or "game")
    texts = get_compact_realtime_context_texts(language)

    safe_items = []
    for item in items[-6:]:
        if not isinstance(item, dict):
            continue
        safe_items.append(
            {
                "type": item.get("type"),
                "kind": item.get("kind"),
                "textRaw": item.get("textRaw"),
                "round": item.get("round"),
                "snapshot": item.get("snapshot"),
            }
        )

    context = {
        "game": game_type,
        "source": source,
        "currentState": state,
        "recentItems": safe_items,
        "instruction": texts["instruction"],
    }
    return f"{texts['header']}\n" + json.dumps(context, ensure_ascii=False)


async def _load_game_character_prompt_locale(lanlan_name: str, *, log: logging.Logger) -> tuple[str, bool]:
    """Read the durable template locale and report whether the read was authoritative."""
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
            f"http://127.0.0.1:{MEMORY_SERVER_PORT}/prompt-locale/{quote(lanlan_name, safe='')}",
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
        log.debug(
            "game character prompt locale unavailable: %s",
            type(exc).__name__,
        )
        return "", False
