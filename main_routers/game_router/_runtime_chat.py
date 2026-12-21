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

"""HTTP validation and runtime bindings for game chat and SDK admission.

The service layer owns chat decisions. Mutable caches and role-runtime
lookups are bound here so the runtime facade remains the shared owner.
"""

from __future__ import annotations

import asyncio
import json  # noqa: F401
import re  # noqa: F401
from collections import OrderedDict
from typing import Any, Dict, Optional

from fastapi import Request
from fastapi.responses import JSONResponse

from config.prompts._gender import prompt_character
from services.game.runtime import chat as _chat
from services.game.runtime import passive_guard as _passive_guard
from services.game.runtime import protocol as _protocol
from services.game.runtime.chat import (  # noqa: F401
    _build_game_recent_history_messages,
    _game_dialog_history_assistant_text,
    _game_dialog_history_user_text,
)
from services.game.runtime.passive_guard import (  # noqa: F401
    _PASSIVE_GUARD_ACTIONS,
    _PASSIVE_GUARD_EXIT_TYPES,
    _normalize_passive_guard_result,
    _passive_guard_stage_number,
)
from services.game.runtime.protocol import (  # noqa: F401
    _BADMINTON_CHAT_RATE_MAX,
    _BADMINTON_CHAT_RATE_WINDOW_SECONDS,
    _BADMINTON_QUICK_LINE_KEYS,
    _BADMINTON_QUICK_LINES_CACHE_MAX,
    _EXTERNAL_VOICE_DEDUP_MAX_ENTRIES,
    _EXTERNAL_VOICE_DEDUP_TTL_SECONDS,
    _GAME_ROUTE_END_TOMBSTONE_LIMIT,
    _GAME_ROUTE_END_TOMBSTONE_TTL_SECONDS,
    _SDK_AUTHOR_CONTROL_MAX_BYTES,
    _SDK_GAME_CONTEXT_SCOPE_LIMIT,
    _SDK_GAME_CONTEXT_SCOPES,
    _SDK_GAME_MEMORY_MAX_BYTES,
    _SDK_GAME_MEMORY_SUBMISSION_LIMIT,
    _SDK_GAME_MIRROR_PUBLISH_TIMEOUT_SECONDS,
    _SDK_GAME_ROUTE_PRELOAD_TASK_LIMIT,
    _SDK_GAME_SPEECH_CORRELATION_LIMIT,
    _SDK_GAME_SPEECH_PENDING_LIMIT,
    _SDK_GAME_SPEECH_PRELOAD_CANCEL_SETTLE_SECONDS,
    _SDK_GAME_SPEECH_PRELOAD_TIMEOUT_SECONDS,
    _SDK_LIFECYCLE_STATE_FIELDS,
    _SDK_ROUTE_INSTANCE_ID_LIMIT,
    _SDK_ROUTE_INSTANCE_ID_MAX_CHARS,
    _SOCCER_QUICK_LINE_KEYS,
    _SSML_TAG_PATTERN,
    _game_route_closed_session_response,
    _game_route_stale_session_response,
    _normalize_quick_lines,
    _parse_author_managed_control_instructions,
    _public_route_state,
    _sdk_bounded_json_copy,
    _sdk_route_instance_error,
    _sdk_route_instance_ids,
    _strip_ssml_like_tags,
)


def _validate_game_mutation_request(
    request: Request,
    data: Any = None,
) -> JSONResponse | None:
    """Reject unauthenticated/cross-site requests and explicit non-JSON Content-Type."""
    from ..system_router._shared import _validate_local_mutation_request

    raw_ct = request.headers.get("content-type", "")
    if raw_ct and raw_ct.split(";", 1)[0].strip().lower() != "application/json":
        return JSONResponse(
            {"ok": False, "reason": "unsupported_media_type"},
            status_code=415,
        )
    payload = data if isinstance(data, dict) else None
    return _validate_local_mutation_request(
        request,
        payload=payload,
        error_defaults={"ok": False, "reason": "csrf_validation_failed"},
    )


async def _cancel_preload_task_bounded(task: asyncio.Task) -> None:
    from . import runtime as _rt

    await _protocol._cancel_preload_task_bounded(
        task, log=_rt.logger, cancel_timeout_seconds=_rt._SDK_GAME_SPEECH_PRELOAD_CANCEL_SETTLE_SECONDS
    )


# A page-exit beacon can reach the backend before its already-dispatched
# route/start request enters the activation lock. Keep a short, bounded marker
# so that exact start is consumed instead of resurrecting a route after the
# page is gone. Entries are removed on match, expiry, and capacity eviction.
_game_route_end_tombstones: OrderedDict[tuple[str, str, str, str], float] = OrderedDict()


def _prune_game_route_end_tombstones(now: float | None = None) -> None:
    from . import runtime as _rt

    _protocol._prune_game_route_end_tombstones(
        now,
        monotonic=_rt.time.monotonic,
        tombstones=_rt._game_route_end_tombstones,
        limit=_rt._GAME_ROUTE_END_TOMBSTONE_LIMIT,
    )


def _remember_game_route_end_before_start(
    character_name: str,
    game_type: str,
    session_id: str,
    route_instance_id: str = "",
) -> None:
    from . import runtime as _rt

    _protocol._remember_game_route_end_before_start(
        character_name,
        game_type,
        session_id,
        route_instance_id,
        monotonic=_rt.time.monotonic,
        tombstones=_rt._game_route_end_tombstones,
        ttl_seconds=_rt._GAME_ROUTE_END_TOMBSTONE_TTL_SECONDS,
        prune_fn=_rt._prune_game_route_end_tombstones,
    )


def _consume_game_route_end_before_start(
    character_name: str,
    game_type: str,
    session_id: str,
    route_instance_id: str = "",
) -> bool:
    from . import runtime as _rt

    return _protocol._consume_game_route_end_before_start(
        character_name,
        game_type,
        session_id,
        route_instance_id,
        monotonic=_rt.time.monotonic,
        tombstones=_rt._game_route_end_tombstones,
        prune_fn=_rt._prune_game_route_end_tombstones,
    )


_badminton_quick_lines_cache: OrderedDict[str, Dict[str, list[str]]] = OrderedDict()


_badminton_chat_rate_windows: OrderedDict[str, list[float]] = OrderedDict()


def _reset_game_session_text_history_for_turn(entry: dict, route_state: dict | None) -> None:
    from . import runtime as _rt

    _chat._reset_game_session_text_history_for_turn(
        entry, route_state, entry_locale_fn=_rt._entry_prompt_locale
    )


def _sdk_active_route_from_payload(
    game_type: str,
    data: dict,
    *,
    allow_pre_route: bool = False,
) -> tuple[str, str, dict | None, dict | None]:
    from . import runtime as _rt

    return _protocol._sdk_active_route_from_payload(
        game_type,
        data,
        allow_pre_route=allow_pre_route,
        active_state_fn=_rt._get_active_game_route_state,
        resolve_name_fn=_rt._resolve_character_name,
        instance_error_fn=_rt._sdk_route_instance_error,
    )


def _character_route_owned_by_another_game(character_name: str, game_type: str) -> bool:
    from . import runtime as _rt

    return _protocol._character_route_owned_by_another_game(
        character_name, game_type, active_state_fn=_rt._get_active_game_route_state
    )


def _resolve_character_name(raw: Any = None) -> str:
    from . import runtime as _rt

    return _protocol._resolve_character_name(raw, character_info_fn=_rt._get_current_character_info)


def _parse_control_instructions(reply: str, game_type: str = "soccer") -> Dict[str, Any]:
    from . import runtime as _rt

    return _protocol._parse_control_instructions(
        reply, game_type, is_badminton_fn=_rt._is_badminton_game_type
    )


def _check_badminton_chat_rate(character_name: str, session_id: str) -> bool:
    from . import runtime as _rt

    return _protocol._check_badminton_chat_rate(
        character_name,
        session_id,
        monotonic=_rt.time.monotonic,
        windows=_rt._badminton_chat_rate_windows,
        max_calls=_rt._BADMINTON_CHAT_RATE_MAX,
        window_seconds=_rt._BADMINTON_CHAT_RATE_WINDOW_SECONDS,
    )


async def _aim_options(game_type: str, session_id: str, character_name: str, event: dict):
    """Resolve the optional role-runtime hook only for a live aiming event."""
    from main_logic.role_runtime import settings

    if not settings.enabled():
        return {}, None
    from main_logic.role_runtime.install_game import aim_options
    from main_routers.shared_state import SharedStateNotInitialized

    from . import runtime as _rt

    match = _rt._find_game_route_state_for_session(game_type, session_id, character_name)
    if match is None:
        return {}, None
    try:
        sessions = _rt.get_session_manager()
    except SharedStateNotInitialized:
        return {}, None
    return await aim_options(sessions.get(character_name), match, event)


async def _run_game_chat(
    game_type: str,
    session_id: str,
    event: Any,
    *,
    character_name: str = "",
    allow_postgame: bool = False,
    postgame_snapshot: Optional[dict] = None,
    postgame_meta_out: Optional[Dict[str, Any]] = None,
    prompt_locale: str | None = None,
    author_prompt: Dict[str, Any] | None = None,
    expected_route_state: dict | None = None,
    expected_route_instance_id: str = "",
) -> Dict[str, Any]:
    from . import runtime as _rt

    with prompt_character(_chat._chat_character_name(event, character_name)):
        return await _chat._run_game_chat(
            game_type,
            session_id,
            event,
            character_name=character_name,
            allow_postgame=allow_postgame,
            postgame_snapshot=postgame_snapshot,
            postgame_meta_out=postgame_meta_out,
            prompt_locale=prompt_locale,
            author_prompt=author_prompt,
            expected_route_state=expected_route_state,
            expected_route_instance_id=expected_route_instance_id,
            pool=_chat.ChatSessionPool(
                find_route=_rt._find_game_route_state_for_session,
                cache_key=_rt._game_session_key,
                sessions=_rt._game_sessions,
                create_locks=_rt._game_session_create_locks,
                make_postgame_id=_rt._make_postgame_session_id,
                get_or_create=_rt._get_or_create_session,
                refresh_instructions=_rt._refresh_game_session_instructions,
                entry_locale=_rt._entry_prompt_locale,
                reset_history=_rt._reset_game_session_text_history_for_turn,
            ),
            log=_rt.logger,
            is_badminton_fn=_rt._is_badminton_game_type,
            debug_event_fn=_rt._append_game_session_debug_log,
            clock=_rt.time.perf_counter,
            parse_control_fn=_rt._parse_control_instructions,
            author_chat_fn=_rt._run_author_managed_game_chat,
            aim_options_fn=_aim_options,
        )


async def _run_soccer_passive_guard_ai(data: Dict[str, Any], character_name: str) -> Dict[str, Any]:
    from . import runtime as _rt

    route_state = _rt._find_game_route_state_for_session(
        "soccer", str(data.get("session_id") or ""), character_name
    )
    char_info = _rt._get_game_route_recognition_llm_info(character_name)
    # Full locale code: short codes collapse zh-TW to zh, making the soccer Traditional Chinese template unreachable
    # (#2500 step 2). _resolve_game_prompt_locale is the full-code twin of
    # _absorb_request_language's priority chain: explicit request > explicit manager preference > render-only
    # request language > nonexplicit mgr.user_language > global cache. Only explicit request language
    # is written back to mgr.user_language.
    language = _rt._resolve_game_prompt_locale(character_name, data) or char_info.get("user_language_full")
    from .passive_guard_decision import decide_passive_guard

    return await _passive_guard._run_soccer_passive_guard_ai(
        data,
        route_state=route_state,
        char_info=char_info,
        language=language,
        decide_fn=decide_passive_guard,
        log=_rt.logger,
        monotonic=_rt.time.monotonic,
    )


def _record_game_chat_result(
    state: dict | None,
    session_id: str,
    event: Any,
    result: Dict[str, Any],
) -> Dict[str, Any]:
    from . import runtime as _rt

    return _chat._record_game_chat_result(
        state, session_id, event, result, append_dialog_fn=_rt._append_game_dialog
    )


async def _run_author_managed_game_chat_request(
    game_type: str,
    data: dict,
    *,
    session_id: str,
    event: Any,
    author_prompt: Dict[str, Any],
) -> Dict[str, Any]:
    from . import runtime as _rt

    return await _chat._run_author_managed_game_chat_request(
        game_type,
        data,
        session_id=session_id,
        event=event,
        author_prompt=author_prompt,
        active_route_fn=_rt._sdk_active_route_from_payload,
        update_memory_fn=_rt._update_game_memory_enabled_from_payload,
        attach_memory_fn=_rt._attach_game_memory_flag_to_event,
        absorb_language_fn=_rt._absorb_request_language,
        update_language_fn=_rt._update_game_route_language_from_payload,
        resolve_locale_fn=_rt._resolve_game_prompt_locale,
        run_chat_fn=_rt._run_game_chat,
        record_chat_fn=_rt._record_game_chat_result,
    )
