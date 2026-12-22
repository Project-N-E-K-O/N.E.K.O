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

"""HTTP adapters and compatibility exports for proactive chat."""

import asyncio
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse

from config.prompts._gender import prompt_character
from main_logic.activity.system_presence import get_system_inactive_reason
from main_logic.activity.system_signals import is_remote_backend_deployment
from main_logic.proactive_chat import service as proactive_service
from main_logic.proactive_chat.contracts import (
    PROACTIVE_REASON_ERROR_INTERNAL,
    PROACTIVE_REASON_ERROR_TIMEOUT,
    PROACTIVE_REASON_PASS_ROUTE_ACTIVE,
    PROACTIVE_REASON_PASS_SYSTEM_INACTIVE,
    ProactiveChatCommand,
    _proactive_error_body,
    _proactive_pass_body,
)
from main_logic.proactive_chat.decisions import build_proactive_response
from main_logic.proactive_chat.mini_game_invite import (
    _push_mini_game_invite_resolved,
    _run_mini_game_invite_short_circuit,
)
from main_logic.proactive_chat.music_recommendation import (
    _record_music_played_through,
)
from main_logic.proactive_chat.music_refusal import record_music_card_choice
from utils.takeover_lease import get_takeover_lease_registry
from utils.theater_activity import is_theater_active
from main_routers.recommendation_router import capture_owner, attach_music_recommendation, attach_proactive_recommendations

from ..shared_state import get_config_manager, get_session_manager
from ._shared import _is_loopback_request, _validate_local_mutation_request, logger, router

__all__ = [
    "_PHASE1_FETCH_PER_SOURCE",
    "_PHASE1_TOTAL_TOPIC_TARGET",
    "_open_threads_for_activity_state",
    "_meme_proxy_candidate_fetchable",
    "_proactive_llm_retry_error_types",
    "_safe_fire_proactive_done",
    "_push_mini_game_invite_options",
    "_render_followup_topic_hooks",
    "_resolve_proactive_locale",
    "_resolve_topic_hook_locale",
    "build_proactive_response",
    "proactive_chat",
    "proactive_music_card_decision",
    "proactive_music_played_through",
]


# Transitional helper exports retained for callers/tests that historically
# imported internals from the Router module. The canonical owners now live in
# ``main_logic.proactive_chat``.
_proactive_llm_retry_error_types = proactive_service._proactive_llm_retry_error_types
_PHASE1_FETCH_PER_SOURCE = proactive_service._PHASE1_FETCH_PER_SOURCE
_PHASE1_TOTAL_TOPIC_TARGET = proactive_service._PHASE1_TOTAL_TOPIC_TARGET
_open_threads_for_activity_state = proactive_service._open_threads_for_activity_state
_render_followup_topic_hooks = proactive_service._render_followup_topic_hooks
_resolve_proactive_locale = proactive_service._resolve_proactive_locale
_resolve_topic_hook_locale = proactive_service._resolve_topic_hook_locale

_MEME_PROXY_CANDIDATE_CHECK_LIMIT = 3
_MEME_PROXY_CANDIDATE_TIMEOUT_SECONDS = 6.0


async def _meme_proxy_candidate_fetchable(url: str) -> tuple[bool, str]:
    """Return whether the existing meme proxy can fetch this candidate now."""
    if not url:
        return False, "missing_url"
    try:
        from .meme_proxy import fetch_meme_image_response

        response = await asyncio.wait_for(
            fetch_meme_image_response(url, write_cache=False),
            timeout=_MEME_PROXY_CANDIDATE_TIMEOUT_SECONDS,
        )
    except Exception as exc:
        return False, type(exc).__name__

    status_code = int(getattr(response, "status_code", 0) or 0)
    if status_code < 200 or status_code >= 300:
        return False, f"proxy_status_{status_code}"
    media_type = str(getattr(response, "media_type", "") or "").lower()
    if not media_type.startswith("image/"):
        return False, f"proxy_media_type:{media_type or 'missing'}"
    if not (getattr(response, "body", b"") or b""):
        return False, "proxy_empty_body"
    return True, media_type


async def _safe_fire_proactive_done(scope: dict) -> None:
    """Preserve the legacy exception-path DONE compatibility helper."""
    mgr = scope.get("mgr")
    state_event = scope.get("_SE")
    emitted = scope.get("_proactive_done_emitted", False)
    if mgr is None or state_event is None or emitted:
        return
    try:
        await mgr.state.fire(state_event.PROACTIVE_DONE)
    except Exception as exc:
        logger.warning("safe_fire_proactive_done 异常: %s", exc)


async def _push_mini_game_invite_options(mgr: Any, payload: dict) -> None:
    """Send invite options at the Router/WebSocket boundary."""
    websocket = mgr.websocket
    if not websocket or not hasattr(websocket, "send_json"):
        return
    client_state = getattr(websocket, "client_state", None)
    if client_state is not None and client_state != client_state.CONNECTED:
        return
    await websocket.send_json(payload)


def _is_unpatched_helper(fn: Any, expected_module: str, expected_qualname: str) -> bool:
    """Return True when ``fn`` is still the unpatched legacy helper from ``expected_module``."""
    return (
        callable(fn)
        and getattr(fn, "__module__", "") == expected_module
        and getattr(fn, "__qualname__", "") == expected_qualname
        and not hasattr(fn, "__wrapped__")
    )


def _is_theater_blocking(character_name: str) -> bool:
    """Query theater activity via TakeoverLeaseRegistry while honoring module-level patches."""
    if _is_unpatched_helper(is_theater_active, "utils.theater_activity", "is_theater_active"):
        return get_takeover_lease_registry().is_theater_active(character_name)
    return bool(is_theater_active(character_name))


def _external_route_active_for(character_name: str) -> bool:
    """Proactive chat stays out while any external route owns the character."""
    # Imported lazily to avoid router cycles; importing game_router is what
    # registers the ``game`` kind in the external-route registry.
    from main_routers import game_router  # noqa: F401
    from utils.external_route_registry import is_external_route_active

    if not _is_unpatched_helper(
        is_external_route_active,
        "utils.external_route_registry",
        "is_external_route_active",
    ):
        return bool(is_external_route_active(character_name))
    return bool(
        get_takeover_lease_registry().has_blocking_activity(
            character_name,
            include_theater=False,
            include_icebreaker=False,
        )
        or is_external_route_active(character_name)
    )


def _adapt_result(result) -> JSONResponse:
    return JSONResponse(result.body, status_code=result.status_code)


def _local_system_inactive_reason(
    request: Request, *, voice_session_active: bool = False,
) -> str | None:
    """Why the local desktop session should not be spoken to, or ``None``.

    The OS signals describe the machine the backend runs on. They only say
    something about the user when the request comes straight from this
    machine; for remote clients (another device, a proxy, a declared remote
    deployment) they are ignored and only the frontend's own wake guard
    applies. ``voice_session_active`` (a voice call is running in the client)
    limits the gate to lock and suspend.
    """
    try:
        if is_remote_backend_deployment() or not _is_loopback_request(request):
            return None
        return get_system_inactive_reason(voice_session_active=voice_session_active)
    except Exception as exc:  # noqa: BLE001 - this guard must never block proactive chat
        logger.debug("System presence check skipped: %s", exc)
        return None


@router.post("/proactive_chat")
async def proactive_chat(request: Request):
    """Validate HTTP input and delegate proactive behavior to the domain service."""
    validation_error = _validate_local_mutation_request(request)
    if validation_error is not None:
        return validation_error

    try:
        config_manager = get_config_manager()
        session_manager = get_session_manager()
        # Preserve both the legacy exception priority and snapshot timing:
        # character lookup and its exact nine-value unpack happen before the
        # request body is read.
        (
            master_name_current,
            her_name_current,
            character_data_2,
            character_data_3,
            character_data_4,
            character_prompt_map,
            character_data_6,
            character_data_7,
            character_data_8,
        ) = await config_manager.aget_character_data()
        character_data = (
            master_name_current,
            her_name_current,
            character_data_2,
            character_data_3,
            character_data_4,
            character_prompt_map,
            character_data_6,
            character_data_7,
            character_data_8,
        )
        payload = await request.json()
        command = ProactiveChatCommand.from_payload(payload)
        character_name = command.lanlan_name or her_name_current
        inactive_reason = _local_system_inactive_reason(
            request,
            # Only a voice-mode request can claim a running voice call; a text
            # request carrying the field by mistake stays display-off gated.
            voice_session_active=(
                command.voice_mode
                and isinstance(payload, dict)
                and payload.get("voice_session_active") is True
            ),
        )
        if inactive_reason is not None:
            # Display off, session locked, asleep, or just back from one of
            # those: nobody is there to hear it. The frontend treats this
            # like a busy server and does not count it as an attempt.
            logger.info("[%s] 主动搭话本轮未发起：系统处于非活动状态 (%s)", character_name, inactive_reason)
            return JSONResponse(
                _proactive_pass_body(
                    PROACTIVE_REASON_PASS_SYSTEM_INACTIVE,
                    message="local session inactive; proactive skipped",
                    system_inactive_reason=inactive_reason,
                )
            )
        if _is_theater_blocking(character_name):
            # Server-side backstop for the frontend theater suppression: a
            # performance owns the character, so ordinary proactive chat passes.
            logger.info("[%s] 主动搭话本轮未发起：小剧场演绎中", character_name)
            return JSONResponse(
                _proactive_pass_body(
                    PROACTIVE_REASON_PASS_ROUTE_ACTIVE,
                    message="theater session active; ordinary proactive skipped",
                )
            )
        try:
            recommendation_owner = await capture_owner()
        except Exception as exc:
            recommendation_owner = None
            logger.warning("Recommendation identity unavailable: %s", type(exc).__name__)
        with prompt_character(character_name):
            result = await proactive_service.handle_proactive_chat(
                command,
                config_manager=config_manager,
                session_manager=session_manager,
                character_data=character_data,
                game_route_active_for=_external_route_active_for,
                break_config_manager_provider=get_config_manager,
                run_mini_game_invite_short_circuit=(_run_mini_game_invite_short_circuit),
                push_mini_game_invite_options=_push_mini_game_invite_options,
                push_mini_game_invite_resolved=_push_mini_game_invite_resolved,
                meme_proxy_candidate_fetchable=_meme_proxy_candidate_fetchable,
            )
        try:
            if recommendation_owner is not None:
                await attach_music_recommendation(result.body, recommendation_owner, character_name)
        except Exception as exc:
            # Delivery already committed. Evidence failure must not replay the
            # dialogue or silently restore autoplay on the client.
            logger.warning("Music recommendation registration failed: %s", type(exc).__name__)
        try:
            if recommendation_owner is not None:
                await attach_proactive_recommendations(result.body, recommendation_owner, character_name)
        except Exception as exc:
            logger.warning("Proactive recommendation registration failed: %s", type(exc).__name__)
        return _adapt_result(result)
    except asyncio.TimeoutError:
        logger.error("主动搭话超时")
        return JSONResponse(
            _proactive_error_body(
                PROACTIVE_REASON_ERROR_TIMEOUT,
                error="AI处理超时",
            ),
            status_code=504,
        )
    except Exception as exc:
        logger.error("主动搭话接口异常: %s", exc)
        return JSONResponse(
            _proactive_error_body(
                PROACTIVE_REASON_ERROR_INTERNAL,
                error="服务器内部错误",
                detail=str(exc),
            ),
            status_code=500,
        )


async def _read_music_feedback(request: Request) -> tuple[dict, str]:
    """Parse a music feedback body and resolve its character name."""
    try:
        data = await request.json()
    except Exception:
        data = {}
    if not isinstance(data, dict):
        data = {}
    try:
        config_manager = get_config_manager()
        (
            _,
            her_name_default,
            _,
            _,
            _,
            _,
            _,
            _,
            _,
        ) = await config_manager.aget_character_data()
    except Exception:
        her_name_default = ""
    character_name = str(data.get("lanlan_name") or her_name_default or "").strip()
    return data, character_name


def _missing_character_name() -> JSONResponse:
    return JSONResponse(
        {"success": False, "error": "lanlan_name missing"},
        status_code=400,
    )


@router.post("/proactive/music_played_through")
async def proactive_music_played_through(request: Request):
    """Record completion feedback for a recommended song."""
    validation_error = _validate_local_mutation_request(request)
    if validation_error is not None:
        return validation_error

    _, character_name = await _read_music_feedback(request)
    if not character_name:
        return _missing_character_name()
    cleared = _record_music_played_through(character_name)
    return JSONResponse(
        {"success": True, "cleared": cleared, "lanlan_name": character_name}
    )


@router.post("/proactive/music_card_decision")
async def proactive_music_card_decision(request: Request):
    """Count the user's own choice on a music recommendation card.

    Two consecutive skips pause music recommendations; a manual accept breaks
    the streak. Choices are keyed by card id, so a retry from another window
    is not a second card. Countdown auto-accepts are not reported by the client.
    """
    validation_error = _validate_local_mutation_request(request)
    if validation_error is not None:
        return validation_error

    data, character_name = await _read_music_feedback(request)
    if not character_name:
        return _missing_character_name()
    decision = data.get("decision")
    card_id = data.get("recommendation_id")
    if decision not in ("skipped", "accepted"):
        return JSONResponse(
            {"success": False, "error": "invalid decision"},
            status_code=400,
        )
    if not isinstance(card_id, str) or not card_id or len(card_id) > 100:
        return JSONResponse(
            {"success": False, "error": "recommendation_id missing"},
            status_code=400,
        )
    cooldown = record_music_card_choice(character_name, card_id, decision)
    return JSONResponse(
        {"success": True, "cooldown": cooldown, "lanlan_name": character_name}
    )
