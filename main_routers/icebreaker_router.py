# -*- coding: utf-8 -*-
# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.

"""New-user icebreaker endpoints.

This router intentionally does not use the game-route lifecycle. The
icebreaker can append context and speak fixed onboarding lines, but it must not
make ``/api/game/route/active`` report an open mini-game window.
"""
from __future__ import annotations

import asyncio
import re
import time
import weakref
from typing import Any, Dict

from fastapi import APIRouter, Request

from config import (
    ICEBREAKER_FREE_TEXT_ASSISTANT_LINE_MAX_TOKENS,
    ICEBREAKER_FREE_TEXT_INTERPRETER_TIMEOUT_SECONDS,
    ICEBREAKER_FREE_TEXT_OUTPUT_MAX_TOKENS,
    ICEBREAKER_FREE_TEXT_USER_TEXT_MAX_TOKENS,
)
from config.prompts.prompts_icebreaker import (
    CANDY_SESSION_PREFIX,
    build_icebreaker_free_text_prompts,
    is_candy_opening,
)
from main_logic.mirror_meta import build_mirror_meta
from main_logic.tutorial_chat import EPISODE_PREFIX, load_exchange, valid_episode
from utils.external_route_registry import is_external_route_locked
from utils.icebreaker_free_text import (
    normalize_icebreaker_free_text_derail_streak,
    normalize_icebreaker_free_text_options,
    normalize_icebreaker_recent_free_text_turns,
    parse_icebreaker_free_text_decision,
    trim_icebreaker_token_text,
)
from utils.icebreaker_route_state import (
    _get_active_icebreaker_route_state,
    _get_icebreaker_route_lock,
    _public_icebreaker_route_state,
    activate_icebreaker_route,
    finalize_icebreaker_route,
    is_icebreaker_route_active,
    touch_icebreaker_route,
)
from utils.language_utils import is_supported_language_code, normalize_language_code
from utils.llm_client import HumanMessage, SystemMessage, create_chat_llm_async
from utils.logger_config import get_module_logger
from utils.token_tracker import set_call_type
from utils.tutorial_choices_state import record_tutorial_choice

from .shared_state import get_config_manager, get_session_manager


logger = get_module_logger(__name__, "Icebreaker")
router = APIRouter(tags=["icebreaker"], prefix="/api/icebreaker")

ICEBREAKER_SOURCE = "new_user_icebreaker"
# The first meeting reuses its clip IDs, but its old seat-naming sessions
# must not contribute a turn, a voice request or a choice to the candy game.
_FIRST_MEETING_NODES = frozenset(f"seat-{clip}" for clip in range(1601, 1607))
MAX_ICEBREAKER_CONTEXT_TEXT_LENGTH = 2000
ICEBREAKER_MEMORY_CACHE_TIMEOUT_SECONDS = 10.0
_SSML_TAG_PATTERN = re.compile(
    r"</?(?:[a-z][\w-]*:)?(?:"
    r"speak|p|s|break|say-as|phoneme|sub|prosody|emphasis|voice|audio|mark|lang|w|token|express-as|effect"
    r")(?:\s+[^<>\n]{0,120})?\s*/?>",
    re.IGNORECASE,
)


def _resolve_character_name(raw: Any = None) -> str:
    character_name = str(raw or "").strip()
    if character_name:
        return character_name
    try:
        characters = get_config_manager().load_characters()
        return str(characters.get("当前猫娘") or "").strip()
    except Exception:
        return ""


def _normalize_request_language(raw: Any) -> str | None:
    if not is_supported_language_code(raw):
        return None
    try:
        return normalize_language_code(str(raw), format="full")
    except Exception:
        return None


def _absorb_request_language(data: Any, character_name: str | None) -> str | None:
    if not isinstance(data, dict):
        return None
    raw = data.get("i18n_language") or data.get("language") or data.get("lang")
    render_raw = data.get("render_language")
    normalized_full = _normalize_request_language(raw)
    normalized_render = _normalize_request_language(render_raw)
    if not normalized_full and not normalized_render:
        return None
    try:
        manager = get_session_manager().get(str(character_name or "").strip())
        if manager is not None:
            if normalized_full and (
                getattr(manager, "user_language", None) != normalized_full
                or not getattr(manager, "_user_language_explicit", False)
            ):
                setter = getattr(manager, "set_user_language", None)
                if callable(setter):
                    setter(str(raw))
            if normalized_render:
                render_setter = getattr(manager, "set_render_language", None)
                if callable(render_setter):
                    render_setter(str(render_raw))
    except Exception:
        logger.debug("icebreaker absorb request language failed lanlan=%s", character_name, exc_info=True)
    return normalized_full


def _strip_ssml_like_tags(text: str) -> str:
    line = _SSML_TAG_PATTERN.sub("", str(text or ""))
    line = re.sub(r"\s+", " ", line).strip()
    return line[:240]


def _coerce_payload_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"1", "true", "yes", "y", "on"}:
            return True
        if normalized in {"0", "false", "no", "n", "off"}:
            return False
    return None


def _build_icebreaker_memory_message(role: str, text: str) -> dict | None:
    normalized_role = str(role or "").strip().lower()
    if normalized_role not in {"assistant", "user"}:
        return None
    content = str(text or "").strip()
    if not content:
        return None
    return {
        "role": normalized_role,
        "content": [{"type": "text", "text": content}],
    }


async def _cache_icebreaker_context_memory(
    *,
    character_name: str,
    role: str,
    text: str,
    language: str | None = None,
    render_language: str | None = None,
) -> tuple[bool, str]:
    message = _build_icebreaker_memory_message(role, text)
    if message is None:
        return False, "invalid_memory_message"
    try:
        from main_logic.cross_server import _post_memory_server

        ok, err_detail, _ = await _post_memory_server(
            "cache",
            character_name,
            [message],
            timeout_s=ICEBREAKER_MEMORY_CACHE_TIMEOUT_SECONDS,
            language=language,
            render_language=render_language,
        )
        return bool(ok), str(err_detail or "")
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"


def _stale_icebreaker_session_response(
    state: dict | None,
    session_id: str,
    *,
    character_name: str,
    method: str,
    node_id: Any = None,
    previous_owner: dict | None = None,
) -> dict | None:
    if method in ("project_session_history", "tutorial_choices") and (
        _episode_active(state) or session_id.startswith(EPISODE_PREFIX)
    ):
        return {"ok": False, "reason": "transient_episode", "handled": False}
    retired = str(node_id or "") in _FIRST_MEETING_NODES and not session_id.startswith(CANDY_SESSION_PREFIX)
    replaced = previous_owner is not None and previous_owner is not state
    if not (retired or replaced or (state and session_id and session_id != str(state.get("session_id") or ""))):
        return None
    result: Dict[str, Any] = {
        "ok": True,
        "skipped": "stale_session",
        "reason": "session_id_mismatch",
        "handled": False,
        "lanlan_name": character_name,
        "method": method,
        "state": _public_icebreaker_route_state(state),
    }
    if method == "project_tts":
        result.update({
            "audio_sent": False,
            "audio_committed": False,
            "voice_source": {
                "provider": "project_tts",
                "method": "project_tts",
                "skipped": "stale_session",
            },
        })
    return result


def _validate_icebreaker_local_mutation(request: Request, data: dict) -> Any:
    from .system_router import _validate_local_mutation_request

    return _validate_local_mutation_request(
        request,
        payload=data,
        error_defaults={"ok": False, "reason": "csrf_validation_failed"},
    )


def _note_icebreaker_user_engagement(
    mgr: Any,
    character_name: str,
    *,
    at: float | None = None,
) -> None:
    note_engagement = getattr(mgr, "note_user_engagement", None)
    if not callable(note_engagement):
        return
    try:
        if at is None:
            note_engagement()
        else:
            note_engagement(at=at)
    except Exception:
        logger.debug(
            "icebreaker engagement record failed lanlan=%s",
            character_name,
            exc_info=True,
        )


async def _speak_icebreaker_line_via_project_tts(
    mgr: Any,
    line: str,
    *,
    request_id: str | None = None,
    session_id: str = "",
    mirror_text: bool = True,
    emit_turn_end: bool = True,
    interrupt_audio: bool = False,
    event: dict | None = None,
    speech_guard=None,
) -> Dict[str, Any]:
    speak = getattr(mgr, "mirror_assistant_speech", None)
    if not callable(speak):
        return {"ok": False, "reason": "project_tts_method_unavailable", "audio_sent": False}
    metadata = build_mirror_meta(
        source=ICEBREAKER_SOURCE,
        kind=ICEBREAKER_SOURCE,
        session_id=session_id,
        event=event if isinstance(event, dict) else {},
    )
    if speech_guard and interrupt_audio:
        # The guarded mirror prelude otherwise omits the icebreaker request
        # correlation. Apply the same contract, only for our existing envelope.
        previous = mgr.current_speech_id
        correlated = emit_turn_end and not mirror_text and mgr._is_icebreaker_tts_request(metadata, request_id)
        await mgr.interrupt_mirror_speech(
            still_owned=lambda: speech_guard() and mgr.current_speech_id == previous,
            icebreaker_request_id=request_id if correlated else None,
        )
        if not speech_guard() or mgr.current_speech_id != previous:
            return {"ok": False, "reason": "preempted", "audio_sent": False}
        interrupt_audio = False

    return await speak(
        line,
        metadata=metadata,
        request_id=request_id,
        mirror_text=mirror_text,
        emit_turn_end_after=emit_turn_end,
        interrupt_audio=interrupt_audio,
        **({
            "speech_guard": speech_guard,
            "settle_speech_guard": lambda: _settle_episode_switch(mgr.lanlan_name),
        } if speech_guard else {}),
    )


def _tutorial_origin(request: Request):
    from .local_access import validate_local_browser_request

    # The shared validator also knows the public HTTPS origin when TLS ends upstream.
    return (len(request.headers.getlist("origin")) == 1
            and request.headers.get("sec-fetch-site", "same-origin") == "same-origin"
            and not validate_local_browser_request(request, require_json=True))


def _episode_owner(request, data):
    if (not valid_episode(data.get("day"), data.get("branch"), data.get("session_id"))
            or not _tutorial_origin(request)):
        return None
    owner = tuple(data.get(k) for k in ("lanlan_name", "character_uid", "tid", "pid"))
    if any(not isinstance(v, str) or not v.strip() or len(v) > 256 for v in owner):
        return None
    return owner


def _episode_ticket(request, data, state=None):
    from main_logic import tutorial_theater
    from .terminal_control import current_viewing_controller, read_identity

    owner = _episode_owner(request, data)
    if owner is None:
        return None
    name, uid, tid, pid = owner
    if state is not None and (state.get("_tutorial_owner") != owner or state.get("session_id") != data["session_id"]):
        return None
    host = get_session_manager().get(name)
    holder = current_viewing_controller(host) if host else None
    if not holder or host.lanlan_name != name or read_identity(holder.websocket) != (tid, pid):
        return None
    ticket = tutorial_theater.episode_ticket(host, uid, data["day"], data["branch"], state)
    return (host, ticket) if ticket is not None else None


def _episode_active(state):
    return bool(state and str(state.get("session_id", "")).startswith(EPISODE_PREFIX))


def _current_question(request, data, state):
    target = _episode_ticket(request, data, state)
    if target is None:
        return None
    path = data.get("path", "")
    if target[1].path != ("" if path == "root" else path):
        return None
    return target


async def _next_action(host, ticket):
    from main_logic.tutorial_theater import interrupt

    ticket.action += 1
    action = ticket.action
    speech_id, ticket.speech_id = ticket.speech_id, ""
    await interrupt(host, speech_id)
    return action


async def _settle_episode_switch(name: str) -> None:
    """Wait for a brief config read, then let the ticket recheck the actual switch revision."""
    from .characters_router import crud

    lock = crud.character_config_mutation_lock
    if not lock.locked():
        return
    from main_logic.role_runtime.window import pin
    from .terminal_control import current_viewing_controller

    host = get_session_manager().get(name)
    holder = current_viewing_controller(host) if host else None
    if not holder or pin(holder.websocket) is not None:
        return
    # Never acquire the writer lock or delay a choice behind a long mutation.
    # On timeout, the regular ownership check still rejects an unsettled role.
    try:
        async with asyncio.timeout(1):
            await lock.wait_for_release(crud.current_catgirl_snapshot_generation())
    except TimeoutError:
        pass


async def _episode_still_playing(host, ticket, action: int) -> bool:
    # Recheck the same action after a config read, including when the player
    # switched away and back during an asynchronous operation.
    await _settle_episode_switch(ticket.name)
    return ticket.playing(host, action)


@router.post("/tutorial-chat/step")
async def tutorial_chat_step(request: Request):
    """Advance one edge of the confirmed episode, retaining only that exchange."""
    try:
        data = await request.json()
    except ValueError:
        data = None
    fields = {"lanlan_name", "character_uid", "tid", "pid", "day", "branch", "session_id", "path", "_csrf_token"}
    if (not isinstance(data, dict) or data.keys() - fields or not isinstance(data.get("path"), str)
            or not re.fullmatch("[AB]{1,3}", data["path"]) or not _episode_owner(request, data)):
        return {"ok": False, "reason": "invalid_request"}
    validation_error = _validate_icebreaker_local_mutation(request, data)
    if validation_error is not None:
        return validation_error

    await _settle_episode_switch(data["lanlan_name"])
    state = _get_active_icebreaker_route_state(data["lanlan_name"])
    target = _episode_ticket(request, data, state) if state else None
    if not target:
        return {"ok": False, "reason": "stale_ticket"}
    host, ticket = target
    path = data["path"]
    if path[:-1] != ticket.path:
        return {"ok": False, "reason": "invalid_path"}
    action = await _next_action(host, ticket)
    exchanges = await asyncio.to_thread(load_exchange, data["day"], data["branch"], path)
    if not await _episode_still_playing(host, ticket, action):
        return {"ok": False, "reason": "stale_ticket"}
    from config.prompts.prompts_sys import normalize_sys_prompt_locale

    if not exchanges or normalize_sys_prompt_locale(host.user_language) not in exchanges:
        return {"ok": False, "reason": "scene_unavailable"}
    ticket.path, ticket.exchange = path, exchanges
    # A text input already queued before this exchange cannot inherit it.
    ticket.accepted_at = time.time()
    return {"ok": True, "path": path, "lanlan_name": ticket.name, "character_uid": ticket.uid}


async def _tutorial_request(request: Request, *, finish: bool, daily: bool = False):
    # Require same-origin JSON even when a token would allow another local port.
    if not _tutorial_origin(request):
        return None, {"ok": False, "reason": "csrf_validation_failed"}
    try:
        data = await request.json()
    except ValueError:
        data = None
    fields = {"lanlan_name", "tid", "pid", "character_uid", "_csrf_token"}
    invalid = {"ok": False, "reason": "invalid_request"}
    if not isinstance(data, dict):
        return None, invalid
    if daily:
        from main_logic.tutorial_chat import allowed

        fields.update(("day", "branch"))
        if not data.get("character_uid") or not allowed(data.get("day"), data.get("branch")):
            return None, invalid
    if finish:
        fields.update(("ticket", "completed"))
        if not data.get("ticket") or not data.get("character_uid") or type(data.get("completed")) is not bool:
            return None, invalid
        if not daily:
            fields.add("choice")
            if data["completed"] is not True or data.get("choice") not in ("a", "b"):
                return None, invalid
    if (data.keys() - fields or not all(data.get(k) for k in ("lanlan_name", "tid", "pid"))
            or any(not isinstance(v, str) or not v.strip() or len(v) > 256
                   for k, v in data.items() if k not in ("completed", "day"))):
        return None, invalid
    error = _validate_icebreaker_local_mutation(request, data)
    if error is not None:
        return None, error
    from .terminal_control import current_viewing_controller, read_identity

    if finish:
        # Both finale and daily confirmations (including withdrawals) must
        # check the controller and the ticket after the same config read.
        await _settle_episode_switch(data["lanlan_name"])
    manager = get_session_manager().get(data["lanlan_name"])
    holder = current_viewing_controller(manager) if manager else None
    if (not holder or (daily and manager.lanlan_name != data["lanlan_name"])
            or read_identity(holder.websocket) != (data["tid"], data["pid"])):
        return None, {"ok": False, "reason": "host_unavailable"}
    return (manager, holder), data


@router.post("/tutorial-theater/begin")
async def tutorial_theater_begin(request: Request):
    """Bind a short-lived ticket to this page without claiming a game/icebreaker route."""
    return await _begin_tutorial(request, daily=False)


@router.post("/tutorial-chat/begin")
async def tutorial_chat_begin(request: Request):
    """Reserve one packaged lesson for this foreground page. Never start a conversation."""
    return await _begin_tutorial(request, daily=True)


def _tutorial_session_state(host):
    return (
        getattr(host, "_user_turn_serial", 0), host._session_generation,
        getattr(host, "_reload_generation", 0), getattr(host, "_user_session_abandon_epoch", 0),
        getattr(host.session, "_connection_generation", None),
    )


async def _begin_tutorial(request: Request, *, daily: bool):
    owner, data = await _tutorial_request(request, finish=False, daily=daily)
    if owner is None:
        return data
    from main_logic import tutorial_theater
    from main_logic.role_runtime.window import pin
    from .characters_router import crud
    from .terminal_control import current_viewing_controller

    manager, holder = owner
    name = data["lanlan_name"]
    uid = manager._window_initial_uid
    pinned = pin(holder.websocket)
    if not uid or data.get("character_uid", uid) != uid or (pinned is not None and pinned != uid):
        return {"ok": False, "reason": "host_unavailable"}
    controller = weakref.ref(holder)
    scope = getattr(holder.websocket, "_neko_action_scope", None)
    if daily:
        from main_logic.tutorial_chat import load_scene

        if is_external_route_locked(name):
            return {"ok": False, "reason": "route_busy"}
        previous = getattr(manager, "_tutorial_theater", None)
        session, state = manager.session, _tutorial_session_state(manager)
        # A newer begin wins even if its ticket is withdrawn before our I/O ends.
        opening = manager._tutorial_chat_opening = object()
    scene = None
    try:
        if pinned is None:
            current, revision = await crud.current_catgirl_switch_snapshot(get_config_manager())
            if current != name:
                return {"ok": False, "reason": "host_unavailable"}
        if daily:
            scene = await asyncio.to_thread(load_scene, data["day"], data["branch"])
            if scene is None:
                return {"ok": False, "reason": "scene_unavailable"}
            if (getattr(manager, "_tutorial_chat_opening", None) is not opening
                    or getattr(manager, "_tutorial_theater", None) is not previous
                    or manager.session is not session or _tutorial_session_state(manager) != state):
                return {"ok": False, "reason": "stale_ticket"}
    finally:
        if daily and getattr(manager, "_tutorial_chat_opening", None) is opening:
            del manager._tutorial_chat_opening

    def still_controller(host):
        expected = controller()
        return (expected is not None and get_session_manager().get(name) is host
                and current_viewing_controller(host) is expected
                and getattr(expected.websocket, "_neko_action_scope", None) == scope
                and (pinned is not None or crud.is_current_catgirl_switch(name, revision)))

    return tutorial_theater.begin(manager, name, uid, still_controller, scene=scene)


@router.post("/tutorial-theater/finish")
async def tutorial_theater_finish(request: Request):
    """An explicit 'keep chatting' click after either ending. Never submit a chat."""
    owner, data = await _tutorial_request(request, finish=True)
    if owner is None:
        return data
    from main_logic import tutorial_theater

    return tutorial_theater.finish(
        owner[0], data["character_uid"], data["ticket"], data["choice"],
    )


@router.post("/tutorial-chat/finish")
async def tutorial_chat_finish(request: Request):
    """Confirm or withdraw the exact scene, including an unclaimed pending reply."""
    owner, data = await _tutorial_request(request, finish=True, daily=True)
    if owner is None:
        return data
    from main_logic import tutorial_theater

    return tutorial_theater.finish(
        owner[0], data["character_uid"], data["ticket"], data["branch"],
        day=data["day"], completed=data["completed"],
    )


@router.post("/route/start")
async def icebreaker_route_start(request: Request):
    try:
        data = await request.json()
    except Exception:
        data = {}
    if not isinstance(data, dict):
        data = {}
    validation_error = _validate_icebreaker_local_mutation(request, data)
    if validation_error is not None:
        return validation_error

    character_name = _resolve_character_name(data.get("lanlan_name"))
    if not character_name:
        return {"ok": False, "reason": "missing_lanlan_name"}
    session_id = str(data.get("session_id") or "")
    if not session_id:
        return {"ok": False, "reason": "missing_session_id"}

    episode = (session_id.strip().lower().startswith(EPISODE_PREFIX)
               or {"branch", "character_uid", "tid", "pid"} <= data.keys())
    if episode:
        # Do not wait for the character registry inside the route lock or
        # consume a different confirmation published while we waited.
        opening = getattr(get_session_manager().get(character_name), "_tutorial_theater", None)
        await _settle_episode_switch(character_name)
    async with _get_icebreaker_route_lock(character_name):
        # Another kind of external route occupies this character (until its
        # exit flow finishes). The icebreaker is not a registered kind itself,
        # so excluding it only matters once it is. A refused start must not
        # change the shared session language the owning route is using.
        # A character already in an icebreaker route is replacing it (e.g. the
        # tutorial restoring with a new session id): that is not a new claim on
        # the slot, and refusing it would strand the tutorial mid-way. It still
        # leaves the language alone while another route holds the slot.
        slot_taken = is_external_route_locked(character_name, exclude_kind="icebreaker")
        active = _get_active_icebreaker_route_state(character_name)
        if _episode_active(active):
            return {"ok": False, "reason": "route_busy"}
        if episode:
            if active or slot_taken:
                return {"ok": False, "reason": "route_busy"}
            target = _episode_ticket(request, data)
            if not target or target[1] is not opening:
                return {"ok": False, "reason": "stale_ticket"}
            _, ticket = target
            _absorb_request_language(data, character_name)
            state = activate_icebreaker_route(character_name, session_id)
            state["_tutorial_owner"] = _episode_owner(request, data)
            ticket.route, ticket.episode_id = state, session_id
            # The composer can renew its idle timer, never the scene's original deadline.
            return {
                "ok": True,
                "state": _public_icebreaker_route_state(state),
                "remaining_ms": max(0, int((ticket.deadline - time.monotonic()) * 1000)),
            }
        if slot_taken and not is_icebreaker_route_active(character_name):
            logger.info(
                "icebreaker route/start refused: external route owns lanlan=%s",
                character_name,
            )
            return {"ok": False, "reason": "route_owned_by_external"}
        if not slot_taken:
            _absorb_request_language(data, character_name)
        state = activate_icebreaker_route(character_name, session_id)
    return {"ok": True, "state": _public_icebreaker_route_state(state)}


@router.post("/route/end")
async def icebreaker_route_end(request: Request):
    try:
        data = await request.json()
    except Exception:
        data = {}
    if not isinstance(data, dict):
        data = {}
    validation_error = _validate_icebreaker_local_mutation(request, data)
    if validation_error is not None:
        return validation_error

    character_name = _resolve_character_name(data.get("lanlan_name"))
    if not character_name:
        return {"ok": False, "reason": "missing_lanlan_name"}
    session_id = str(data.get("session_id") or "")
    reason = str(data.get("reason") or "icebreaker_end")
    interrupted = None
    ending = None
    if session_id.startswith(EPISODE_PREFIX):
        ending = _get_active_icebreaker_route_state(character_name)
        await _settle_episode_switch(character_name)
    async with _get_icebreaker_route_lock(character_name):
        active_state = _get_active_icebreaker_route_state(character_name)
        if active_state and session_id and session_id != str(active_state.get("session_id") or ""):
            return {
                "ok": False,
                "reason": "session_id_mismatch",
                "handled": False,
                "lanlan_name": character_name,
                "method": "route_end",
                "state": _public_icebreaker_route_state(active_state),
            }
        if _episode_active(active_state):
            # A departing page can release its own route even after a switch.
            # A generic cleanup without its exact identity cannot end it.
            owner = _episode_owner(request, data)
            if not owner or active_state is not ending or active_state.get("_tutorial_owner") != owner:
                return {"ok": False, "reason": "session_id_mismatch"}
            host = get_session_manager().get(character_name)
            ticket = getattr(host, "_tutorial_theater", None)
            if ticket is not None and ticket.route is active_state:
                if not ticket.playing(host, ticket.action):
                    host._tutorial_theater = None
                    ticket.timer.cancel()
                ticket.route = None
                if reason not in ("icebreaker_handoff", "icebreaker_free_text_release"):
                    interrupted = (host, ticket.speech_id)
                ticket.speech_id = ""
        elif (active_state and session_id.startswith(CANDY_SESSION_PREFIX)
              and not is_external_route_locked(character_name, exclude_kind="icebreaker")):
            # Restore only the UI fallback pinned for the first meeting.
            # The closing window may have a stale conversation preference.
            _absorb_request_language({"render_language": data.get("render_language")}, character_name)
        state = finalize_icebreaker_route(character_name, session_id=session_id, reason=reason)
    if interrupted:
        from main_logic.tutorial_theater import interrupt

        await interrupt(*interrupted)
    return {"ok": True, "state": _public_icebreaker_route_state(state)}


@router.get("/route/state")
async def icebreaker_route_state(lanlan_name: str = ""):
    resolved = _resolve_character_name(lanlan_name)
    state = _get_active_icebreaker_route_state(resolved) if resolved else None
    return {"ok": True, "state": _public_icebreaker_route_state(state)}


@router.post("/context")
async def icebreaker_context(request: Request):
    request_arrival_time = time.time()
    try:
        data = await request.json()
    except Exception:
        return {"ok": False, "reason": "invalid_body"}
    if not isinstance(data, dict):
        return {"ok": False, "reason": "invalid_body"}

    validation_error = _validate_icebreaker_local_mutation(request, data)
    if validation_error is not None:
        return validation_error

    role = str(data.get("role") or "").strip()
    text = str(data.get("text") or "").strip()
    if role not in {"assistant", "user"}:
        return {"ok": False, "reason": "invalid_role"}
    if not text:
        return {"ok": False, "reason": "missing_text"}
    if len(text) > MAX_ICEBREAKER_CONTEXT_TEXT_LENGTH:
        return {"ok": False, "reason": "invalid_text_length"}
    if "lanlan_name" not in data or data.get("lanlan_name") is None or str(data.get("lanlan_name") or "").strip() == "":
        return {"ok": False, "reason": "missing_lanlan_name"}

    character_name = _resolve_character_name(data.get("lanlan_name"))
    requested_session_id = str(data.get("session_id") or "")
    event = data.get("event") if isinstance(data.get("event"), dict) else {}
    request_id = str(data.get("request_id") or event.get("request_id") or "").strip()
    # The page reuses one request id for a free-text exchange: the user's line
    # and the reply to it both carry the composer's id. append_context treats
    # the id as one line's retry key, so it is keyed per speaker here;
    # otherwise the reply is dropped as a duplicate of the user's line.
    append_request_id = f"{request_id}:{role}" if request_id else None
    state = _get_active_icebreaker_route_state(character_name)
    if not state:
        return {
            "ok": False,
            "reason": "route_not_active",
            "lanlan_name": character_name,
            "source": ICEBREAKER_SOURCE,
            "method": "project_session_history",
        }
    stale_response = _stale_icebreaker_session_response(
        state,
        requested_session_id,
        character_name=character_name,
        method="project_session_history",
        node_id=event.get("node_id"),
    )
    if stale_response:
        return stale_response
    if not touch_icebreaker_route(state):
        return {
            "ok": False,
            "reason": "route_not_active",
            "lanlan_name": character_name,
            "source": ICEBREAKER_SOURCE,
            "method": "project_session_history",
        }
    request_language = _absorb_request_language(data, character_name)
    request_render_language = _normalize_request_language(data.get("render_language"))
    session_id = requested_session_id or str(state.get("session_id") or "")

    mgr = get_session_manager().get(character_name)
    if not mgr:
        return {"ok": False, "reason": "no_session_manager", "lanlan_name": character_name}

    if role == "user":
        # The input is valid for the active tutorial route even if a downstream
        # context or memory write later fails.
        _note_icebreaker_user_engagement(
            mgr,
            character_name,
            at=request_arrival_time,
        )

    append_context = getattr(mgr, "append_context", None)
    try:
        if not callable(append_context):
            return {"ok": False, "reason": "context_method_unavailable", "lanlan_name": character_name}
        append_result = await append_context(
            source="icebreaker",
            role=role,
            text=text,
            audience="model",
            timing="when_ready",
            lifetime="session_family",
            request_id=append_request_id,
            ordering_key=session_id or None,
            metadata={
                "source": ICEBREAKER_SOURCE,
                "session_id": session_id,
            },
        )
    except Exception as exc:
        logger.warning("icebreaker context append failed for %s: %s", character_name, exc, exc_info=True)
        return {
            "ok": False,
            "reason": "context_write_failed",
            "error": str(exc),
            "lanlan_name": character_name,
            "source": ICEBREAKER_SOURCE,
            "session_id": session_id,
        }
    if getattr(append_result, "deduped", False):
        return {
            "ok": True,
            "deduped": True,
            "method": "project_session_history",
            "lanlan_name": character_name,
            "source": ICEBREAKER_SOURCE,
            "session_id": session_id,
            "memory_cached": False,
        }
    ok = getattr(append_result, "appended", False)
    if not ok:
        return {
            "ok": False,
            "reason": getattr(append_result, "reason", None) or "context_write_failed",
            "lanlan_name": character_name,
            "source": ICEBREAKER_SOURCE,
            "session_id": session_id,
        }

    memory_cached, memory_cache_error = await _cache_icebreaker_context_memory(
        character_name=character_name,
        role=role,
        text=text,
        language=(
            request_language
            or (
                getattr(mgr, "user_language", None)
                if getattr(mgr, "_user_language_explicit", False)
                else None
            )
        ),
        render_language=request_render_language,
    )
    if not memory_cached:
        logger.warning(
            "icebreaker memory cache failed for %s role=%s session=%s: %s",
            character_name,
            role,
            session_id,
            memory_cache_error,
        )

    result = {
        "ok": True,
        "method": "project_session_history",
        "lanlan_name": character_name,
        "source": ICEBREAKER_SOURCE,
        "session_id": session_id,
        "memory_cached": memory_cached,
    }
    return result


@router.post("/free-text/interpret")
async def icebreaker_free_text_interpret(request: Request):
    try:
        data = await request.json()
    except Exception:
        return {"ok": False, "reason": "invalid_body"}
    if not isinstance(data, dict):
        return {"ok": False, "reason": "invalid_body"}

    validation_error = _validate_icebreaker_local_mutation(request, data)
    if validation_error is not None:
        return validation_error

    character_name = _resolve_character_name(data.get("lanlan_name"))
    if not character_name:
        return {"ok": False, "reason": "missing_lanlan_name"}

    user_text = str(data.get("user_text") or "").strip()
    if not user_text:
        return {"ok": False, "reason": "missing_user_text"}
    requested_session_id = str(data.get("session_id") or "")
    if not requested_session_id:
        return {"ok": False, "reason": "missing_session_id", "lanlan_name": character_name}
    state = _get_active_icebreaker_route_state(character_name)
    if not state:
        return {
            "ok": False,
            "reason": "route_not_active",
            "lanlan_name": character_name,
            "source": ICEBREAKER_SOURCE,
            "method": "free_text_interpreter",
        }
    stale_response = _stale_icebreaker_session_response(
        state,
        requested_session_id,
        character_name=character_name,
        method="free_text_interpreter",
        node_id=data.get("node_id"),
    )
    if stale_response:
        return stale_response

    episode = _episode_active(state)
    if episode:
        await _settle_episode_switch(character_name)
        target = _current_question(request, data, state)
        if not target or len(target[1].path) == 3:
            return {"ok": False, "reason": "session_id_mismatch", "handled": False}
        host, ticket = target
    options = normalize_icebreaker_free_text_options(data.get("options"))
    if not options:
        return {"ok": False, "reason": "missing_options", "lanlan_name": character_name}

    if not touch_icebreaker_route(state):
        return {
            "ok": False,
            "reason": "route_not_active",
            "lanlan_name": character_name,
            "source": ICEBREAKER_SOURCE,
            "method": "free_text_interpreter",
        }

    _absorb_request_language(data, character_name)

    if episode:
        action = await _next_action(host, ticket)
        if not await _episode_still_playing(host, ticket, action):
            return {"ok": False, "reason": "session_id_mismatch", "handled": False}

    try:
        api_config = await get_config_manager().aget_model_api_config("recognition")
    except Exception as exc:
        logger.warning("icebreaker free-text: failed to read emotion API config: %s", exc)
        return {"ok": False, "reason": "llm_api_not_configured", "error": str(exc)}
    if episode and not await _episode_still_playing(host, ticket, action):
        return {"ok": False, "reason": "session_id_mismatch", "handled": False}
    model = (api_config or {}).get("model")
    if not model:
        return {"ok": False, "reason": "llm_api_not_configured", "error": "emotion model not set"}

    llm = None
    try:
        llm = await create_chat_llm_async(
            model,
            (api_config or {}).get("base_url"),
            (api_config or {}).get("api_key"),
            provider_type=(api_config or {}).get("provider_type"),
            api_protocol=(api_config or {}).get("api_protocol"),
            timeout=ICEBREAKER_FREE_TEXT_INTERPRETER_TIMEOUT_SECONDS,
            max_retries=1,
            max_completion_tokens=ICEBREAKER_FREE_TEXT_OUTPUT_MAX_TOKENS,
        )
        if episode and not await _episode_still_playing(host, ticket, action):
            return {"ok": False, "reason": "session_id_mismatch", "handled": False}
        prompt_data = dict(data)
        # Only the confirmed ticket can supply scene facts. Never copy an
        # identically named request field into either interpreter path.
        prompt_data.pop("episode", None)
        prompt_data["assistant_line"] = trim_icebreaker_token_text(
            data.get("assistant_line"),
            ICEBREAKER_FREE_TEXT_ASSISTANT_LINE_MAX_TOKENS,
        )
        prompt_data["user_text"] = trim_icebreaker_token_text(
            data.get("user_text"),
            ICEBREAKER_FREE_TEXT_USER_TEXT_MAX_TOKENS,
        )
        system_prompt, user_prompt = build_icebreaker_free_text_prompts(
            prompt_data,
            options,
            recent_turns=normalize_icebreaker_recent_free_text_turns(data.get("recent_free_text_turns")),
            derail_streak=normalize_icebreaker_free_text_derail_streak(data.get("free_text_derail_streak")),
            **({"episode": ticket.episode_references()} if episode else {}),
        )
        set_call_type("icebreaker")
        response = await llm.ainvoke([
            SystemMessage(content=system_prompt),
            HumanMessage(content=user_prompt),
        ])
        decision = parse_icebreaker_free_text_decision(
            getattr(response, "content", ""), candy_opening=is_candy_opening(prompt_data),
        )
    except Exception as exc:
        if episode:
            return {"ok": False, "reason": "free_text_interpreter_failed"}
        logger.warning("icebreaker free-text interpreter failed for %s: %s", character_name, exc, exc_info=True)
        return {"ok": False, "reason": "free_text_interpreter_failed", "error": str(exc)}
    finally:
        if llm is not None:
            try:
                await llm.aclose()
            except Exception:
                if not episode:
                    logger.debug("icebreaker free-text llm close failed", exc_info=True)

    # A skip or reload can retire the scene during recognition. Even a
    # restored session with the same public ID has a new owner.
    if episode and not await _episode_still_playing(host, ticket, action):
        return {"ok": False, "reason": "session_id_mismatch", "handled": False}
    if requested_session_id.startswith(CANDY_SESSION_PREFIX):
        stale_response = _stale_icebreaker_session_response(
            _get_active_icebreaker_route_state(character_name),
            requested_session_id,
            character_name=character_name,
            method="free_text_interpreter",
            previous_owner=state,
        )
        if stale_response:
            return stale_response
    return {"ok": True, **decision}


@router.post("/choice")
async def icebreaker_choice(request: Request):
    """Persist a single effective tutorial choice into the durable choices pool.

    Write-only for now: the choice is recorded so it survives across sessions,
    but it does not enter the memory system and does not influence the model.
    Kept separate from ``/context`` (which feeds transient session history) so the
    pool stays an independent signal we can consume incrementally later.
    """
    choice_arrival_time = time.time()
    try:
        data = await request.json()
    except Exception:
        return {"ok": False, "reason": "invalid_body"}
    if not isinstance(data, dict):
        return {"ok": False, "reason": "invalid_body"}

    validation_error = _validate_icebreaker_local_mutation(request, data)
    if validation_error is not None:
        return validation_error

    character_name = _resolve_character_name(data.get("lanlan_name"))
    if not character_name:
        return {"ok": False, "reason": "missing_lanlan_name"}

    requested_session_id = str(data.get("session_id") or "")
    # A choice must belong to the currently active icebreaker route before entering the 'valid paths' pool, matching /context and
    # /speak exactly: no active route → route_not_active; session mismatch (a new session replacing the old one across two tabs)
    # → reject as stale. This prevents superseded tabs and old requests arriving after route completion
    # from polluting the pool.
    # The final handoff choice will not be lost: frontend recordChoiceToPool starts this request synchronously at the start of handleChoice,
    # while route/end waits for two subsequent appendChatMessage calls (each including a /context
    # round trip). This request therefore precedes route/end by about two round trips and lands while the route is still active.
    active_state = _get_active_icebreaker_route_state(character_name)
    if not active_state:
        return {
            "ok": False,
            "reason": "route_not_active",
            "lanlan_name": character_name,
            "source": ICEBREAKER_SOURCE,
            "method": "tutorial_choices",
        }
    stale_response = _stale_icebreaker_session_response(
        active_state,
        requested_session_id,
        character_name=character_name,
        method="tutorial_choices",
        node_id=data.get("node_id"),
    )
    if stale_response:
        return stale_response

    if not str(data.get("day") or "").strip():
        return {
            "ok": False,
            "reason": "missing_day",
            "source": ICEBREAKER_SOURCE,
        }
    if not (
        str(data.get("node_id") or "").strip()
        and str(data.get("choice") or "").strip()
    ):
        return {
            "ok": False,
            "reason": "invalid_choice",
            "source": ICEBREAKER_SOURCE,
        }

    if not touch_icebreaker_route(active_state):
        return {
            "ok": False,
            "reason": "route_not_active",
            "lanlan_name": character_name,
            "source": ICEBREAKER_SOURCE,
            "method": "tutorial_choices",
        }

    payload = {
        "lanlan_name": character_name,
        "session_id": data.get("session_id"),
        "day": data.get("day"),
        "node_id": data.get("node_id"),
        "choice": data.get("choice"),
        "label": data.get("label"),
        "handoff": data.get("handoff"),
        "completed": data.get("completed"),
        "seq": data.get("seq"),
        "source": ICEBREAKER_SOURCE,
    }
    try:
        mgr = get_session_manager().get(character_name)
    except Exception:
        logger.debug(
            "icebreaker choice manager lookup failed lanlan=%s",
            character_name,
            exc_info=True,
        )
    else:
        if mgr is not None:
            # The choice is valid for the active route even if the downstream
            # durable-state read or write later fails.
            _note_icebreaker_user_engagement(
                mgr,
                character_name,
                at=choice_arrival_time,
            )

    try:
        result = await asyncio.to_thread(record_tutorial_choice, payload)
    except Exception as exc:
        logger.warning("icebreaker choice persist failed for %s: %s", character_name, exc, exc_info=True)
        return {
            "ok": False,
            "reason": "choice_write_failed",
            "error": str(exc),
            "lanlan_name": character_name,
            "source": ICEBREAKER_SOURCE,
        }
    result.setdefault("source", ICEBREAKER_SOURCE)
    return result


@router.post("/speak")
async def icebreaker_speak(request: Request):
    try:
        data = await request.json()
    except Exception:
        return {"ok": False, "reason": "invalid_body"}
    if not isinstance(data, dict):
        return {"ok": False, "reason": "invalid_body"}
    validation_error = _validate_icebreaker_local_mutation(request, data)
    if validation_error is not None:
        return validation_error

    line = _strip_ssml_like_tags(str(data.get("line") or "").strip())
    if not line:
        return {"ok": False, "reason": "missing_line"}
    character_name = _resolve_character_name(data.get("lanlan_name"))
    if not character_name:
        return {"ok": False, "reason": "missing_lanlan_name"}
    requested_session_id = str(data.get("session_id") or "")
    state = _get_active_icebreaker_route_state(character_name)
    if not state:
        return {
            "ok": False,
            "reason": "route_not_active",
            "lanlan_name": character_name,
            "source": ICEBREAKER_SOURCE,
            "method": "project_tts",
            "audio_sent": False,
        }
    stale_response = _stale_icebreaker_session_response(
        state,
        requested_session_id,
        character_name=character_name,
        method="project_tts",
        node_id=data["event"].get("node_id") if isinstance(data.get("event"), dict) else None,
    )
    if stale_response:
        return stale_response
    target = None
    if _episode_active(state):
        await _settle_episode_switch(character_name)
        target = _current_question(request, data, state)
        if not target:
            return {"ok": False, "reason": "session_id_mismatch", "audio_sent": False}
    if not touch_icebreaker_route(state):
        return {
            "ok": False,
            "reason": "route_not_active",
            "lanlan_name": character_name,
            "source": ICEBREAKER_SOURCE,
            "method": "project_tts",
            "audio_sent": False,
        }
    _absorb_request_language(data, character_name)
    session_id = requested_session_id or str(state.get("session_id") or "")
    mgr = get_session_manager().get(character_name)
    if not mgr:
        return {"ok": False, "reason": "no_session_manager", "lanlan_name": character_name}

    guard = None
    request_id = str(data.get("request_id") or "") or None
    interrupt_audio = _coerce_payload_bool(data.get("interrupt_audio")) is True
    if target:
        mgr, ticket = target
        ticket.action += 1
        action = ticket.action

        def guard():
            return ticket.playing(mgr, action)

    try:
        result = await _speak_icebreaker_line_via_project_tts(
            mgr,
            line,
            request_id=request_id,
            session_id=session_id,
            mirror_text=guard is None and _coerce_payload_bool(data.get("mirror_text", True)) is not False,
            emit_turn_end=_coerce_payload_bool(data.get("emit_turn_end", True)) is not False,
            interrupt_audio=interrupt_audio,
            speech_guard=guard,
            event=data.get("event") if isinstance(data.get("event"), dict) else {},
        )
    except Exception as exc:
        if guard:
            return {"ok": False, "reason": "project_tts_failed", "audio_sent": False}
        logger.warning("icebreaker project_tts failed for %s: %s", character_name, exc, exc_info=True)
        return {
            "ok": False,
            "reason": "project_tts_failed",
            "error": str(exc),
            "lanlan_name": character_name,
            "source": ICEBREAKER_SOURCE,
            "session_id": session_id,
            "method": "project_tts",
            "audio_sent": False,
            "voice_source": {"provider": "project_tts", "method": "project_tts"},
        }
    if guard:
        speech_id = result.get("speech_id") or ""
        if not await _episode_still_playing(mgr, ticket, action):
            from main_logic.tutorial_theater import interrupt

            await interrupt(mgr, speech_id)
            return {"ok": False, "reason": "preempted", "audio_sent": False}
        ticket.speech_id = speech_id
    result.setdefault("lanlan_name", character_name)
    result.setdefault("method", "project_tts")
    result.setdefault("voice_source", {"provider": "project_tts", "method": "project_tts"})
    return result
