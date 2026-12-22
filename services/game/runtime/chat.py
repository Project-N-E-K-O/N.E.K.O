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

"""Session admission, history replay, chat responses and result recording."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import (
    Any,
    Dict,
    Optional,
)

from config.prompts.prompts_minigame_route import (
    get_game_chat_event_user_prompt,
    get_game_recent_history_message_labels,
)

from ..author_prompt import _normalize_author_managed_prompt
from ..badminton_scores import _normalize_badminton_mode
from ..balance import (
    _apply_badminton_anger_pressure_cap,
    _apply_soccer_anger_pressure_cap,
    _build_badminton_duel_anger_pressure_cap,
    _build_badminton_duel_balance_hint,
    _build_soccer_anger_pressure_cap,
    _build_soccer_balance_hint,
)
from ..context import (
    _GAME_CONTEXT_FAILURE_VISIBLE_WINDOW_MAX_COUNT,
    _game_context_recent_dialogues,
)
from ..visible_events import _build_game_llm_visible_event, _sanitize_game_visible_line
from .protocol import _parse_author_managed_control_instructions


def _game_dialog_history_user_text(item: dict, labels: dict[str, str]) -> str:
    item_type = item.get("type")
    if item_type == "user":
        text = str(item.get("text") or "").strip()
        return labels["player_line"].format(text=text) if text else ""
    if item_type == "game_event":
        kind = str(item.get("kind") or "event")
        text = str(item.get("text") or "").strip()
        if text:
            return labels["game_event_text"].format(kind=kind, text=text)
        return labels["game_event"].format(kind=kind)
    return ""


def _game_dialog_history_assistant_text(item: dict) -> str:
    item_type = item.get("type")
    if item_type == "assistant":
        line = str(item.get("line") or "").strip()
    elif item_type == "game_event":
        line = str(item.get("result_line") or "").strip()
    else:
        return ""
    return _sanitize_game_visible_line(line)


def _build_game_recent_history_messages(state: dict | None, language: str | None = None) -> list:
    if not isinstance(state, dict):
        return []
    from utils.llm_client import AIMessage, HumanMessage

    labels = get_game_recent_history_message_labels(language)
    messages = []
    last_role = "system"
    dialogues = _game_context_recent_dialogues(state, _GAME_CONTEXT_FAILURE_VISIBLE_WINDOW_MAX_COUNT)
    if dialogues and isinstance(dialogues[-1], dict) and dialogues[-1].get("type") == "user":
        dialogues = dialogues[:-1]
    for item in dialogues:
        if not isinstance(item, dict):
            continue
        user_text = _game_dialog_history_user_text(item, labels)
        assistant_text = _game_dialog_history_assistant_text(item)
        if user_text:
            if last_role == "human" and messages:
                previous_content = str(getattr(messages[-1], "content", "")).rstrip()
                messages[-1].content = f"{previous_content}\n{user_text}" if previous_content else user_text
            else:
                messages.append(HumanMessage(content=user_text))
            last_role = "human"
        if assistant_text:
            if last_role == "human":
                messages.append(AIMessage(content=assistant_text))
                last_role = "ai"
            else:
                messages.append(
                    HumanMessage(content=labels["previous_character_output"].format(text=assistant_text))
                )
                last_role = "human"
    return messages


def _reset_game_session_text_history_for_turn(
    entry: dict, route_state: dict | None, *, entry_locale_fn: Callable[[dict], str]
) -> None:
    session = entry.get("session") if isinstance(entry, dict) else None
    if session is None:
        return
    from utils.llm_client import SystemMessage

    instructions = str(entry.get("instructions") or getattr(session, "_instructions", "") or "")
    language = entry_locale_fn(entry)
    history = [SystemMessage(content=instructions)] if instructions else []
    history.extend(_build_game_recent_history_messages(route_state, language))
    session._instructions = instructions
    session._conversation_history = history


@dataclass(frozen=True, slots=True, kw_only=True)
class ChatSessionPool:
    """Host-owned session pool and live route lookups for one game chat."""

    find_route: Callable[[str, str, str], dict | None]
    cache_key: Callable[..., Any]
    sessions: dict
    create_locks: dict
    make_postgame_id: Callable[[str], str]
    get_or_create: Callable[..., Awaitable[dict]]
    refresh_instructions: Callable[..., Awaitable[Any]]
    entry_locale: Callable[[dict], str]
    reset_history: Callable[[dict, dict | None], None]


async def _run_author_chat(
    game_type: str,
    session_id: str,
    character_name: str,
    *,
    normalized_author_prompt: dict,
    pre_state: dict | None,
    expected_route_state: dict | None,
    expected_route_instance_id: str,
    prompt_locale: str | None,
    request_started_at: float,
    pool: ChatSessionPool,
    clock: Callable[[], float],
    author_chat_fn: Callable[..., Awaitable[dict]],
    debug_event_fn: Callable[..., Any],
    log: logging.Logger,
) -> Dict[str, Any]:
    """A prompt owned by a game must belong to the same live route before and after inference."""
    if not isinstance(pre_state, dict) or (
        pre_state.get("game_route_active") is not True
        or str(pre_state.get("session_id") or "") != str(session_id or "")
        or (expected_route_state is not None and pre_state is not expected_route_state)
        or (
            expected_route_instance_id
            and str(pre_state.get("_sdk_route_instance_id") or "") != expected_route_instance_id
        )
    ):
        return {"line": "", "control": {}, "skipped": "route_inactive"}

    try:
        author_result = await author_chat_fn(
            game_type,
            character_name,
            normalized_author_prompt,
            prompt_locale=prompt_locale,
        )
    except asyncio.TimeoutError:
        debug_event_fn(
            game_type,
            session_id,
            character_name=character_name,
            level="warning",
            category="llm",
            event="game_chat_timeout",
            message="作者编排的小游戏 LLM 响应超时，返回空台词",
            details={"timeout_seconds": 15.0, "prompt_mode": "author-managed"},
        )
        return {"error": "LLM 响应超时", "line": "", "control": {}}
    except Exception as exc:
        log.error(
            "🎮 作者编排的游戏 LLM 调用失败: game=%s sid=%s error_type=%s",
            game_type,
            session_id,
            type(exc).__name__,
        )
        debug_event_fn(
            game_type,
            session_id,
            character_name=character_name,
            level="error",
            category="llm",
            event="game_chat_exception",
            message="作者编排的小游戏主 LLM 调用失败",
            details={
                "error_type": type(exc).__name__,
                "prompt_mode": "author-managed",
            },
        )
        return {
            "error": "provider_unavailable",
            "reason": "provider_error",
            "error_type": type(exc).__name__,
            "line": "",
            "control": {},
        }

    post_state = pool.find_route(game_type, session_id, character_name)
    if not isinstance(post_state, dict) or (
        post_state.get("game_route_active") is not True
        or str(post_state.get("session_id") or "") != str(session_id or "")
        or post_state is not pre_state
        or (expected_route_state is not None and post_state is not expected_route_state)
        or (
            expected_route_instance_id
            and str(post_state.get("_sdk_route_instance_id") or "") != expected_route_instance_id
        )
    ):
        skipped = (
            "route_inactive"
            if isinstance(post_state, dict) and post_state.get("game_route_active") is not True
            else "route_superseded"
        )
        return {"line": "", "control": {}, "skipped": skipped}

    result = _parse_author_managed_control_instructions(author_result["reply"])
    total_elapsed_ms = int((clock() - request_started_at) * 1000)
    result["metrics"] = {
        "llm_ms": author_result["llm_ms"],
        "total_ms": total_elapsed_ms,
    }
    result["llm_source"] = author_result["source"]
    log.info(
        "🎮 [%s:%s] 作者编排 LLM 完成: messages=%s roles=%s llm_ms=%s total_ms=%s",
        game_type,
        session_id,
        author_result["message_count"],
        ",".join(author_result["roles"]),
        author_result["llm_ms"],
        total_elapsed_ms,
    )
    debug_event_fn(
        game_type,
        session_id,
        character_name=character_name,
        category="llm",
        event="game_chat_completed",
        message="作者编排的小游戏主 LLM 返回完成",
        details={
            "prompt_mode": "author-managed",
            "message_count": author_result["message_count"],
            "roles": author_result["roles"],
            "llm_ms": author_result["llm_ms"],
            "total_ms": total_elapsed_ms,
            "line_length": len(result.get("line") or ""),
            "control_keys": sorted((result.get("control") or {}).keys()),
        },
    )
    return result


def _chat_character_name(event: Any, character_name: str = "") -> str:
    """The character this chat plays as: the one named on the event, else the caller's."""
    named = (event.get("lanlan_name") or event.get("lanlanName")) if isinstance(event, dict) else ""
    return str(named or "").strip() or str(character_name or "").strip()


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
    pool: ChatSessionPool,
    log: logging.Logger,
    is_badminton_fn: Callable[[Any], bool],
    debug_event_fn: Callable[..., Any],
    clock: Callable[[], float],
    parse_control_fn: Callable[..., dict],
    author_chat_fn: Callable[..., Awaitable[dict]],
    aim_options_fn: Callable[..., Awaitable[tuple[dict, Callable[[], bool] | None]]],
) -> Dict[str, Any]:
    """Run A-layer game LLM for both HTTP game events and hijacked external text.

    B1/B2/B3: short-circuit if the route is mid-exit (or already
    inactive). Otherwise the chat would call ``stream_text`` against a
    session that finalize is about to close, and ``_append_game_dialog``
    afterwards would write into an already-archived state slot.

    ``allow_postgame=True`` is the legitimate exception: postgame text
    bubble runs *after* finalize on purpose (designed teardown step).
    The caller (``_deliver_postgame_text_bubble``) is responsible for
    closing the freshly-built session afterwards via
    ``_close_and_remove_session`` so the bypass doesn't leak a client.

    Postgame uses a private ``::postgame::<uuid>``-suffixed cache key so
    a racing ``/route/start`` reusing the user-facing ``session_id``
    cannot land on the same ``_game_sessions`` slot. The user-facing
    ``session_id`` is preserved for route_state lookups via
    ``_route_session_id``.
    """
    request_started_at = clock()

    try:
        normalized_author_prompt = _normalize_author_managed_prompt(author_prompt)
    except ValueError as exc:
        return {
            "error": "invalid_author_prompt",
            "message": str(exc),
            "line": "",
            "control": {},
        }

    if not event and normalized_author_prompt is None:
        return {"error": "缺少 event 字段", "line": "", "control": {}}
    character_name = _chat_character_name(event, character_name)
    debug_event_fn(
        game_type,
        session_id,
        character_name=character_name,
        category="llm",
        event="game_chat_requested",
        message="小游戏主 LLM 请求开始",
        details={
            "allow_postgame": allow_postgame,
            "kind": event.get("kind") if isinstance(event, dict) else "",
            "round": event.get("round") if isinstance(event, dict) else None,
            "event_type": type(event).__name__,
        },
        sensitive_possible=isinstance(event, dict)
        and any(event.get(key) for key in ("textRaw", "userText", "userVoiceText")),
    )

    if normalized_author_prompt is None and game_type == "soccer" and isinstance(event, dict):
        balance_hint = _build_soccer_balance_hint(event)
        if balance_hint:
            event = dict(event)
            event["balanceHint"] = balance_hint
    elif normalized_author_prompt is None and is_badminton_fn(game_type) and isinstance(event, dict):
        route_state = pool.find_route(game_type, session_id, character_name)
        event_mode = _normalize_badminton_mode(
            event.get("mode") or (route_state.get("mode") if isinstance(route_state, dict) else "")
        )
        if event_mode == "duel":
            balance_hint = _build_badminton_duel_balance_hint(event)
            if balance_hint:
                event = dict(event)
                event["mode"] = "duel"
                event["balanceHint"] = balance_hint

    chat_session_id = pool.make_postgame_id(session_id) if allow_postgame else session_id

    # B1/B2: pre-create short-circuit. If the route is mid-exit (or
    # already inactive) we must not spawn a fresh ``OmniOfflineClient``
    # — that would survive past the finalize and become a permanent leak
    # since nothing else in the lifecycle would close it.
    if not allow_postgame:
        pre_state = pool.find_route(game_type, session_id, character_name)
        if expected_route_state is not None and (
            pre_state is not expected_route_state
            or (
                expected_route_instance_id
                and str((pre_state or {}).get("_sdk_route_instance_id") or "") != expected_route_instance_id
            )
        ):
            return {"line": "", "control": {}, "skipped": "route_superseded"}
        if isinstance(pre_state, dict) and (
            pre_state.get("_exit_flow_started") or pre_state.get("game_route_active") is False
        ):
            log.info(
                "🎮 chat short-circuit (pre-create): route exiting/inactive game=%s sid=%s lanlan=%s",
                game_type,
                session_id,
                character_name,
            )
            return {"line": "", "control": {}, "skipped": "route_inactive"}

    if normalized_author_prompt is not None:
        if allow_postgame:
            return {
                "error": "author_prompt_postgame_unsupported",
                "line": "",
                "control": {},
            }
        return await _run_author_chat(
            game_type,
            session_id,
            character_name,
            normalized_author_prompt=normalized_author_prompt,
            pre_state=pre_state,
            expected_route_state=expected_route_state,
            expected_route_instance_id=expected_route_instance_id,
            prompt_locale=prompt_locale,
            request_started_at=request_started_at,
            pool=pool,
            author_chat_fn=author_chat_fn,
            debug_event_fn=debug_event_fn,
            log=log,
            clock=clock,
        )

    try:
        entry = await pool.get_or_create(
            game_type,
            chat_session_id,
            character_name,
            postgame_snapshot=postgame_snapshot if allow_postgame else None,
            prompt_locale=prompt_locale,
        )
    except Exception as e:
        log.error("🎮 创建游戏 session 失败: %s", type(e).__name__)
        return {"error": f"创建 session 失败: {e}"}

    # Re-resolve canonical character_name for state lookups.
    character_name = str(entry.get("lanlan_name") or character_name or "").strip()

    # Why: caller's ``finally`` (``_deliver_postgame_text_bubble``) needs
    # to reach this entry even if the awaits below raise
    # ``asyncio.CancelledError`` — which is ``BaseException``, not
    # ``Exception``, so it bypasses the structured error-result paths
    # that attach ``_postgame_entry``/``_postgame_cache_session_id``.
    # We populate a shared out-dict the caller pre-allocates so the
    # metadata is observable on every termination path (success,
    # exception, cancellation).
    if allow_postgame and postgame_meta_out is not None:
        postgame_meta_out["_postgame_entry"] = entry
        postgame_meta_out["_postgame_cache_session_id"] = chat_session_id

    # CR Major (PR #1127 r3182158697): when the post-lock route_inactive
    # short-circuit trips and our build won the race against a finalize
    # that ran during ``session.connect``, the freshly-registered entry
    # would otherwise survive until the 30-min idle sweep. We capture
    # the orphan inside the lock and close it AFTER releasing
    # ``entry['lock']`` — ``_close_and_remove_session`` re-acquires that
    # same lock, so closing through it under the lock would deadlock.
    orphan_session_to_close = None
    short_circuit_route_inactive = False
    async with entry["lock"]:
        # B2: short-circuit if a finalize already kicked off (heartbeat
        # sweep, character switch, /route/end). Without this guard the
        # chat call below would still ``stream_text`` against an
        # already-closed ``OmniOfflineClient`` and append to a
        # ``pending_outputs`` / ``game_dialog_log`` slot whose archive
        # has already been written.
        if not allow_postgame:
            route_state = pool.find_route(game_type, session_id, character_name)
            if expected_route_state is not None and (
                route_state is not expected_route_state
                or (
                    expected_route_instance_id
                    and str((route_state or {}).get("_sdk_route_instance_id") or "")
                    != expected_route_instance_id
                )
            ):
                return {"line": "", "control": {}, "skipped": "route_superseded"}
            if isinstance(route_state, dict) and (
                route_state.get("_exit_flow_started") or route_state.get("game_route_active") is False
            ):
                log.info(
                    "🎮 chat short-circuit: route exiting/inactive game=%s sid=%s lanlan=%s",
                    game_type,
                    session_id,
                    character_name,
                )
                # Evict our entry IFF the cache still points at us. If
                # a peer creator already overwrote our slot, they own
                # the close.
                key = pool.cache_key(character_name, game_type, chat_session_id)
                cached = pool.sessions.get(key)
                if cached is entry:
                    pool.sessions.pop(key, None)
                    create_lock = pool.create_locks.get(key)
                    waiters = getattr(create_lock, "_waiters", None) if create_lock else None
                    if not waiters:
                        pool.create_locks.pop(key, None)
                    orphan_session_to_close = entry.get("session")
                short_circuit_route_inactive = True

        if not short_circuit_route_inactive:
            # B1: bail if our entry has been popped from the cache (peer
            # creator overwrote us, or finalize closed the session while
            # we were waiting on entry['lock']). Continuing would call
            # ``stream_text`` on a closed client.
            current_entry = pool.sessions.get(pool.cache_key(character_name, game_type, chat_session_id))
            if current_entry is not entry:
                log.info(
                    "🎮 chat short-circuit: entry no longer cached game=%s sid=%s lanlan=%s",
                    game_type,
                    session_id,
                    character_name,
                )
                evicted_result: Dict[str, Any] = {"line": "", "control": {}, "skipped": "entry_evicted"}
                if allow_postgame:
                    evicted_result["_postgame_entry"] = entry
                    evicted_result["_postgame_cache_session_id"] = chat_session_id
                return evicted_result

            session = entry["session"]
            reply_chunks = entry["reply_chunks"]
            try:
                await pool.refresh_instructions(
                    entry,
                    game_type,
                    chat_session_id,
                    character_name,
                    postgame_snapshot=postgame_snapshot if allow_postgame else None,
                    prompt_locale=prompt_locale,
                )
            except Exception as e:
                log.error("🎮 更新游戏 session 指令失败: %s", type(e).__name__)
                err_result: Dict[str, Any] = {
                    "error": f"更新 session 指令失败: {e}",
                    "line": "",
                    "control": {},
                }
                if allow_postgame:
                    err_result["_postgame_entry"] = entry
                    err_result["_postgame_cache_session_id"] = chat_session_id
                return err_result

            if not allow_postgame:
                history_state = pool.find_route(game_type, session_id, character_name)
                pool.reset_history(entry, history_state)

            # Clear the previous reply.
            reply_chunks.clear()

            if game_type == "soccer" and isinstance(event, dict):
                route_state = pool.find_route(game_type, session_id, character_name)
                anger_pressure_cap = _build_soccer_anger_pressure_cap(
                    event,
                    route_state,
                    character_prompt=str(entry.get("character_prompt") or ""),
                    language=pool.entry_locale(entry),
                )
                if anger_pressure_cap:
                    event = dict(event)
                    event["angerPressureCap"] = anger_pressure_cap
            elif is_badminton_fn(game_type) and isinstance(event, dict):
                route_state = pool.find_route(game_type, session_id, character_name)
                event_mode = _normalize_badminton_mode(
                    event.get("mode") or (route_state.get("mode") if isinstance(route_state, dict) else "")
                )
                if event_mode == "duel":
                    anger_pressure_cap = _build_badminton_duel_anger_pressure_cap(
                        event,
                        route_state,
                        character_prompt=str(entry.get("character_prompt") or ""),
                        language=pool.entry_locale(entry),
                    )
                    if anger_pressure_cap:
                        event = dict(event)
                        event["mode"] = "duel"
                        event["angerPressureCap"] = anger_pressure_cap

            # Format events as text for the LLM.
            import json as _json

            llm_visible_event = _build_game_llm_visible_event(game_type, event)
            if isinstance(llm_visible_event, dict):
                event_payload = _json.dumps(llm_visible_event, ensure_ascii=False)
            else:
                event_payload = str(llm_visible_event)
            event_text = get_game_chat_event_user_prompt(pool.entry_locale(entry)).format(event=event_payload)
            options, aim_current = {}, None
            if (
                not allow_postgame
                and game_type == "badminton"
                and isinstance(event, dict)
                and event.get("kind") in ("long_aim", "very_long_aim")
            ):
                options, aim_current = await aim_options_fn(game_type, session_id, character_name, event)

            llm_started_at = clock()
            try:
                await asyncio.wait_for(
                    session.stream_text(event_text, **options),
                    timeout=15.0,
                )
            except asyncio.TimeoutError:
                log.warning("🎮 游戏 LLM 响应超时: game=%s sid=%s", game_type, session_id)
                debug_event_fn(
                    game_type,
                    session_id,
                    character_name=character_name,
                    level="warning",
                    category="llm",
                    event="game_chat_timeout",
                    message="小游戏主 LLM 响应超时，返回空台词",
                    details={"timeout_seconds": 15.0},
                )
                err_result: Dict[str, Any] = {"error": "LLM 响应超时", "line": "", "control": {}}
                if allow_postgame:
                    err_result["_postgame_entry"] = entry
                    err_result["_postgame_cache_session_id"] = chat_session_id
                return err_result
            except Exception as e:
                log.error("🎮 游戏 LLM 调用失败: %s", type(e).__name__)
                debug_event_fn(
                    game_type,
                    session_id,
                    character_name=character_name,
                    level="error",
                    category="llm",
                    event="game_chat_exception",
                    message="小游戏主 LLM 调用失败",
                    details={"error_type": type(e).__name__},
                )
                err_result = {"error": f"LLM 调用失败: {e}", "line": "", "control": {}}
                if allow_postgame:
                    err_result["_postgame_entry"] = entry
                    err_result["_postgame_cache_session_id"] = chat_session_id
                return err_result

            llm_elapsed_ms = int((clock() - llm_started_at) * 1000)
            if not allow_postgame:
                post_state = pool.find_route(
                    game_type,
                    session_id,
                    character_name,
                )
                if expected_route_state is not None and (
                    post_state is not expected_route_state
                    or (
                        expected_route_instance_id
                        and str((post_state or {}).get("_sdk_route_instance_id") or "")
                        != expected_route_instance_id
                    )
                ):
                    reply_chunks.clear()
                    return {
                        "line": "",
                        "control": {},
                        "skipped": "route_superseded",
                    }
                if isinstance(post_state, dict) and (
                    post_state.get("_exit_flow_started") or post_state.get("game_route_active") is False
                ):
                    reply_chunks.clear()
                    return {
                        "line": "",
                        "control": {},
                        "skipped": "route_inactive",
                    }
                if aim_current is not None and not aim_current():
                    reply_chunks.clear()
                    return {"line": "", "control": {}, "skipped": "aim_superseded", "suppress_fallback": True}
            full_reply = "".join(reply_chunks)

    if short_circuit_route_inactive:
        # Close the orphan session OUTSIDE entry['lock'] to avoid
        # deadlocking against any future caller that takes the same
        # lock. ``orphan_session_to_close`` is None when a peer beat us
        # to the eviction.
        if orphan_session_to_close is not None:
            try:
                await orphan_session_to_close.close()
            except Exception as e:
                log.debug(
                    "🎮 关闭短路 game session 失败: game=%s sid=%s err=%s",
                    game_type,
                    session_id,
                    type(e).__name__,
                )
        return {"line": "", "control": {}, "skipped": "route_inactive"}

    result = parse_control_fn(full_reply, game_type=game_type)
    if game_type == "soccer" and isinstance(event, dict):
        result = _apply_soccer_anger_pressure_cap(result, event)
    elif (
        is_badminton_fn(game_type)
        and isinstance(event, dict)
        and _normalize_badminton_mode(event.get("mode")) == "duel"
    ):
        result = _apply_badminton_anger_pressure_cap(result, event)
    if isinstance(event, dict) and event.get("balanceHint"):
        result["balance_hint"] = event["balanceHint"]
    total_elapsed_ms = int((clock() - request_started_at) * 1000)
    result["metrics"] = {
        "llm_ms": llm_elapsed_ms,
        "total_ms": total_elapsed_ms,
    }
    result["llm_source"] = dict(entry.get("source") or {})
    if allow_postgame:
        # Why: postgame teardown owns the lifecycle of the entry it used.
        # Hand the caller the exact entry object (identity-gated close)
        # AND the private cache key it lives under so the bubble's
        # ``finally`` evicts the correct slot — a fresh ``/route/start``
        # cannot collide with this private slot.
        result["_postgame_entry"] = entry
        result["_postgame_cache_session_id"] = chat_session_id
    event_kind = event.get("kind") if isinstance(event, dict) else ""
    log.info(
        "🎮 [%s:%s] LLM耗时=%sms 后端总耗时=%sms 事件类型=%s 事件长度=%d 台词长度=%d",
        game_type,
        session_id,
        llm_elapsed_ms,
        total_elapsed_ms,
        event_kind or "-",
        len(event_text),
        len(str(result.get("line") or "")),
    )
    debug_event_fn(
        game_type,
        session_id,
        character_name=character_name,
        category="llm",
        event="game_chat_completed",
        message="小游戏主 LLM 返回完成",
        details={
            "llm_ms": llm_elapsed_ms,
            "total_ms": total_elapsed_ms,
            "line_length": len(result.get("line") or ""),
            "control_keys": sorted((result.get("control") or {}).keys())
            if isinstance(result.get("control"), dict)
            else [],
            "kind": event.get("kind") if isinstance(event, dict) else "",
            "round": event.get("round") if isinstance(event, dict) else None,
        },
    )
    return result


def _record_game_chat_result(
    state: dict | None,
    session_id: str,
    event: Any,
    result: Dict[str, Any],
    *,
    append_dialog_fn: Callable[[dict, dict], None],
) -> Dict[str, Any]:
    if not (
        state
        and state.get("session_id") == session_id
        and isinstance(event, dict)
        and not result.get("error")
        and not result.get("skipped")
    ):
        return result
    current_state = event.get("currentState")
    if isinstance(current_state, dict):
        state["last_state"] = current_state
    client_timeout_ms = event.get("client_timeout_ms")
    try:
        client_timeout_ms = int(float(client_timeout_ms))
    except (TypeError, ValueError):
        client_timeout_ms = 0
    metrics = result.get("metrics") if isinstance(result, dict) else {}
    try:
        total_ms = int(float(metrics.get("total_ms"))) if isinstance(metrics, dict) else 0
    except (TypeError, ValueError):
        total_ms = 0
    if client_timeout_ms > 0 and total_ms >= client_timeout_ms:
        result["skipped_memory"] = "client_timeout"
    else:
        append_dialog_fn(
            state,
            {
                "type": "game_event",
                "kind": event.get("kind"),
                "text": event.get("textRaw") or event.get("label") or "",
                "result_line": result.get("line", ""),
                "control": result.get("control", {}),
            },
        )
    return result


async def _run_author_managed_game_chat_request(
    game_type: str,
    data: dict,
    *,
    session_id: str,
    event: Any,
    author_prompt: Dict[str, Any],
    active_route_fn: Callable[..., tuple[str, str, dict | None, dict | None]],
    update_memory_fn: Callable[..., None],
    attach_memory_fn: Callable[..., Any],
    absorb_language_fn: Callable[..., Any],
    update_language_fn: Callable[..., None],
    resolve_locale_fn: Callable[..., str],
    run_chat_fn: Callable[..., Awaitable[dict]],
    record_chat_fn: Callable[..., dict],
) -> Dict[str, Any]:
    """Run the public SDK prompt path before any legacy game event adapters."""
    route_data = dict(data)
    route_data["session_id"] = session_id
    character_name, authoritative_session_id, state, route_error = active_route_fn(game_type, route_data)
    if route_error is not None:
        return {
            **route_error,
            "skipped": "route_inactive",
            "handled": False,
            "line": "",
            "control": {},
            "lanlan_name": character_name,
            "method": "game_chat",
        }
    if state is not None:
        update_memory_fn(state, route_data, game_type=game_type)
        if isinstance(event, dict):
            update_memory_fn(state, event, game_type=game_type)
            event = attach_memory_fn(event, state, game_type=game_type)
    absorb_language_fn(route_data, character_name)
    if state is not None:
        update_language_fn(state, route_data)
    prompt_locale = resolve_locale_fn(character_name, data=route_data)
    if isinstance(event, dict) and character_name:
        event = dict(event)
        event.setdefault("lanlan_name", character_name)
    result = await run_chat_fn(
        game_type,
        authoritative_session_id,
        event,
        prompt_locale=prompt_locale,
        character_name=character_name,
        author_prompt=author_prompt,
        expected_route_state=state,
        expected_route_instance_id=str((state or {}).get("_sdk_route_instance_id") or ""),
    )
    return record_chat_fn(state, authoritative_session_id, event, result)
