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

"""Lifecycle, session events, and task endpoints for the agent server.

Tasks are commissions of the NekoPower host (``nekopower/host``). This module
connects the host to the rest of the process: the two requests the main
dialogue's task tools make (dispatch, query), the list a new session is told,
the check of a turn in which she called no task tool, and the task endpoints
the HUD uses.
"""

import math
import sqlite3
import threading
from collections import OrderedDict

from fastapi import Request
from utils.shutdown_steps import ShutdownCancellationBudget, run_shutdown_step

from .api_console import build_console_router
from .api_shared import (  # noqa: F401
    AgentServerEventBridge,
    Any,
    Dict,
    HTTPException,
    HUD_ACTIVE,
    List,
    Modules,
    Optional,
    ThrottledLogger,
    USER_PLUGIN_SERVER_PORT,
    _bump_state_revision,
    _close_browser,
    _create_tracked_task,
    _emit_agent_status_update,
    _emit_main_event,
    _ensure_plugin_lifecycle_started,
    _ensure_plugin_lifecycle_stopped,
    _set_capability,
    _capability_ticket_now,
    _start_embedded_user_plugin_server,
    _stop_embedded_user_plugin_server,
    app,
    asyncio,
    builtin_provider,
    get_config_manager,
    httpx,
    hud,
    ledger_exists,
    logger,
    mount_nekopower_host,
    nekopower_on,
    os,
    peek_host,
    ready_host,
    restore_hud,
    shutdown_nekopower_host,
    time,
    uuid,
)


def _plugin_list_change_token() -> tuple[tuple[int, int], tuple[str, ...]]:
    """Cheap in-process change signal for the host's cached plugin list.

    The plugin server is embedded in this process. Its lifecycle bus revision
    is bumped on every start/stop/reload/delete/load event, but a plugin
    process that dies on its own emits no event — so the set of hosts whose
    process is still alive (the same check ``GET /plugins`` uses to report
    ``running``) is part of the token too.

    Called synchronously on the event loop, so it must never wait on the
    plugin-hosts read/write lock: the read facade takes non-blocking snapshots
    and evaluates ``host.is_alive()`` internally, returning immutable tuples
    only. When no snapshot is available without blocking, the facade raises
    ``RuntimeError`` so the host refetches ``/plugins`` asynchronously.

    A live process whose plugin ``GET /plugins`` would no longer report as
    ``running`` (``runtime_source_missing`` / ``runtime_load_state == "failed"``,
    see ``_resolve_plugin_status``) is left out of the alive set, so marking
    it moves the token and a failed refresh cannot keep offering it.

    The handlers revision covers dynamic entry register/unregister (e.g.
    ``disable_entry``), which changes ``/plugins`` without a lifecycle event.
    """
    from plugin.core.read_facade import get_plugin_host_read_facade

    return get_plugin_host_read_facade().get_alive_plugins_and_revision_nowait()


def _check_agent_api_gate() -> Dict[str, Any]:
    """Unified agent API gate check."""
    try:
        cm = get_config_manager()
        ok, reasons = cm.is_agent_api_ready()
        return {"ready": ok, "reasons": reasons, "is_free_version": cm.is_agent_free()}
    except Exception as e:
        return {"ready": False, "reasons": [f"Agent API check failed: {e}"], "is_free_version": False}


def _agent_master_enabled() -> bool:
    return bool(Modules.analyzer_enabled)


def _user_plugins_enabled() -> bool:
    return bool((Modules.agent_flags or {}).get("user_plugin_enabled", False))


def _voice_transcript_plugin_gate_reason() -> str:
    if not _agent_master_enabled():
        return "agent_disabled"
    if not _user_plugins_enabled():
        return "user_plugin_disabled"
    return ""


async def _handle_voice_transcript_request(event: Dict[str, Any]) -> None:
    event_id = str((event or {}).get("event_id") or "")
    character_name = (event or {}).get("lanlan_name")

    try:
        from plugin.server.application.plugins import voice_transcript_bridge

        if not voice_transcript_bridge.voice_transcript_event_has_text(event):
            logger.debug("[VoiceBridge] observed transcript skipped: empty event_id=%s", event_id)
        elif gate_reason := _voice_transcript_plugin_gate_reason():
            if gate_reason == "agent_disabled":
                logger.debug("[VoiceBridge] observed transcript skipped: agent disabled event_id=%s", event_id)
            else:
                logger.debug(
                    "[VoiceBridge] observed transcript skipped: user plugins disabled event_id=%s",
                    event_id,
                )
        else:
            lifecycle_ready = bool(Modules.plugin_lifecycle_started)
            if not lifecycle_ready:
                lifecycle_ready = await _ensure_plugin_lifecycle_started()

            if not lifecycle_ready:
                logger.debug(
                    "[VoiceBridge] observed transcript skipped: plugin lifecycle unavailable event_id=%s",
                    event_id,
                )
            else:
                result = await voice_transcript_bridge.resolve_voice_transcript_request(
                    event,
                    timeout=voice_transcript_bridge.VOICE_TRANSCRIPT_DISPATCH_TIMEOUT_SECONDS,
                )
                logger.debug(
                    "[VoiceBridge] observed transcript dispatched: event_id=%s lanlan=%s action=%s",
                    event_id,
                    character_name,
                    result.get("action") if isinstance(result, dict) else "",
                )
    except Exception as exc:
        logger.debug(
            "[VoiceBridge] plugin dispatch failed: event_id=%s lanlan=%s err=%s",
            event_id,
            character_name,
            exc,
        )


def _forward_provider_frame(event: Dict[str, Any]) -> bool:
    """Copy one already-delivered provider frame into the plugin ``frames`` store.

    main_server owns the session and cannot write to the message plane (the
    ingest credential is process-local to the plugin server, which is embedded
    here), so the frame arrives over the existing session PUB channel and this
    is its only hop into the bus.

    Gated on user plugins being enabled because ``frames`` exists for plugins
    and nothing else: with them off there is no reader, and copying the user's
    screen into a resident deque would be retention that buys nothing. Not
    gated on the master switch -- that governs task dispatch, and the frames
    bus is not part of it.

    Synchronous on purpose. ``publish_frame`` only packs the record and does a
    ``put_nowait``; a task per frame would cost more than the work it defers.
    """
    if not _user_plugins_enabled():
        return False
    image_b64 = (event or {}).get("image_base64")
    if not isinstance(image_b64, str) or not image_b64:
        return False
    try:
        from plugin.server.messaging.plane_bridge import build_frame_record, publish_frame

        generation = (event or {}).get("generation")
        record = build_frame_record(
            image_base64=image_b64,
            source=str((event or {}).get("source") or "unknown"),
            captured_at=(event or {}).get("captured_at"),
            turn_id=(event or {}).get("turn_id"),
            generation=int(generation) if isinstance(generation, (int, float)) else None,
            mime=str((event or {}).get("mime") or "image/jpeg"),
            lanlan_name=(event or {}).get("lanlan_name"),
            # The publisher's event_id is the frame's identity end to end, so a
            # puller can correlate a bus record with the session-side log line.
            frame_id=(event or {}).get("event_id"),
            metadata=(event or {}).get("metadata"),
        )
        return bool(publish_frame(record))
    except Exception as exc:
        logger.debug("[FrameBus] forward failed: %s", exc)
        return False


def _resolve_conversation_ts(event: Dict[str, Any]) -> float:
    """Prefer the producer's message time; fall back to the forward time."""
    raw = (event or {}).get("ts")
    if raw is None:
        return time.time()
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return time.time()
    # Keep non-finite producer times out of consumer-side display sorting.
    return value if math.isfinite(value) else time.time()


def _forward_user_context(event: Dict[str, Any]) -> None:
    """Project user turns into the embedded plugin runtime's recent context.

    Main and agent can be separate processes. Only update the plugin bucket:
    redispatching all utterance sinks here would repeat memory side effects.
    The local write and this relay share identity and producer time so merged
    mode and repeated delivery cannot duplicate or refresh a user utterance.
    """
    if not _user_plugins_enabled() or event.get("turn_type") != "user_message":
        return
    content = event.get("content")
    metadata = event.get("metadata")
    if not isinstance(content, str) or not content.strip():
        return
    if not isinstance(metadata, dict) or not isinstance(metadata.get("is_voice"), bool):
        return
    # Do not convert a malformed or missing producer time into fresh activity.
    timestamp = event.get("ts")
    if isinstance(timestamp, bool) or not isinstance(timestamp, (int, float)) or not math.isfinite(timestamp):
        return
    try:
        from plugin.core.read_facade import get_plugin_host_read_facade

        character = event.get("lanlan_name")
        payload = {
            "type": "user_message",
            "event_id": event.get("event_id"),
            "_ts": timestamp,
            "content": content.strip(),
            "lanlan": character,
            "is_voice": metadata["is_voice"],
            "source": str(event.get("source") or "unknown"),
        }
        facade = get_plugin_host_read_facade()
        for bucket in dict.fromkeys(("default", character)):
            if isinstance(bucket, str) and bucket:
                facade.record_user_context_event(bucket, payload)
    except Exception:
        # This observer must not interrupt the conversation bus or log text.
        logger.debug("[UserContext] projection failed")


def _forward_conversation_turn(event: Dict[str, Any]) -> bool:
    """Copy one already-handled conversation message into the ``conversations`` store.

    The text dual of :func:`_forward_provider_frame`, and it exists for the same
    reason: main_server owns the session but cannot write to the message plane,
    so the record arrives over the session PUB channel and this is its only hop
    onto the bus.

    Gated on user plugins being enabled, exactly like the frame hop: the store
    exists for plugins, and with them off a resident deque of what she said is
    retention that buys nothing.

    The record shape is dictated by ``ConversationRecord.from_raw`` /
    ``from_index`` on the reading side -- ``content`` at the top level,
    ``conversation_id`` / ``turn_type`` / ``lanlan_name`` / ``message_count``
    inside ``metadata``. ``conversation_id`` in particular has to be in
    ``metadata``: that is the only place ``TopicStore._extract_index`` looks
    for it, so putting it at the top level would drop it from the index a
    ``light=True`` read hands back.

    Synchronous on purpose, like the frame hop: ``publish_record`` only packs
    the record and does a ``put_nowait``.
    """
    if not _user_plugins_enabled():
        return False
    content = (event or {}).get("content")
    if not isinstance(content, str) or not content.strip():
        return False
    try:
        from plugin.message_plane.stores import (
            CONVERSATIONS_STORE_NAME,
            CONVERSATIONS_TOPIC,
        )
        from plugin.server.messaging.plane_bridge import publish_record

        metadata_in = (event or {}).get("metadata")
        metadata: Dict[str, Any] = dict(metadata_in) if isinstance(metadata_in, dict) else {}
        # Absent stays absent rather than becoming ``""``: the reader turns an
        # empty string into an empty ``conversation_id``, which reads as "this
        # record belongs to a conversation whose id is blank" instead of "no id".
        conversation_id = str((event or {}).get("conversation_id") or "")
        if conversation_id:
            metadata["conversation_id"] = conversation_id
        metadata["turn_type"] = str((event or {}).get("turn_type") or "unknown")
        character_name = (event or {}).get("lanlan_name")
        if character_name:
            metadata["lanlan_name"] = str(character_name)
        message_count = (event or {}).get("message_count")
        metadata["message_count"] = (
            int(message_count) if isinstance(message_count, (int, float)) else 0
        )
        metadata["ts"] = _resolve_conversation_ts(event)
        record: Dict[str, Any] = {
            "kind": "conversation",
            "type": "conversation_turn",
            "source": str((event or {}).get("source") or "unknown"),
            # The SDK cursor follows arrival time; producer time is display-only.
            "timestamp": time.time(),
            "content": content,
            "metadata": metadata,
        }
        for key in ("input_id", "reply_id"):
            value = (event or {}).get(key, metadata.get(key))
            if isinstance(value, str) and value:
                record[key] = value
        origin = (event or {}).get("origin", metadata.get("origin"))
        if isinstance(origin, dict):
            record["origin"] = dict(origin)
        producer_time = (event or {}).get("ts")
        if not isinstance(producer_time, bool):
            try:
                occurred_at = float(producer_time)
            except (TypeError, ValueError):
                pass
            else:
                if math.isfinite(occurred_at):
                    record["occurred_at"] = occurred_at
        # The publisher's event_id is this message's identity end to end, so a
        # puller can dedupe without unpacking, same as a frame.
        event_id = str((event or {}).get("event_id") or "")
        record["id"] = event_id or uuid.uuid4().hex
        publish_record(
            store=CONVERSATIONS_STORE_NAME,
            record=record,
            topic=CONVERSATIONS_TOPIC,
        )
        return True
    except Exception as exc:
        logger.debug("[ConversationBus] forward failed: %s", exc)
        return False


def _note_turn_for_task_agents(event: Dict[str, Any]) -> bool:
    """Keep one message of the main dialogue in memory for the excerpt a new task agent session is handed.

    A commission comes with one dispatched sentence and the user's last
    words; what they refer to was said a few messages earlier. The NekoPower
    host hands a commission that opens a new session the last few messages
    as background, and takes them from here: this process is told of every
    message anyway, so a dispatch asks the main server for nothing more.

    Gated on NekoPower being on, as the plugin stores are gated on user
    plugins: with it off nothing is dispatched, and a resident copy of what
    was said would be retention that buys nothing. Memory only (a few
    messages for each character, ``nekopower/host/conversation.py``); a
    synchronous append, like the hops above. Nothing said is logged.
    """
    try:
        from nekopower.host.conversation import recent_conversation

        if not nekopower_on():
            # Nothing is kept while it is off, and what was kept before it
            # was switched off goes with the first message that comes by:
            # switched on again, a commission is handed nothing from then.
            recent_conversation().forget()
            return False
        return bool(recent_conversation().note_event(event))
    except Exception:
        logger.debug("[NekoPower] keeping a message for task agents failed")
        return False


def forget_turns_for_task_agents() -> None:
    """Drop what was kept of the main dialogue for task agents: called when NekoPower is switched off.

    Without this what was kept would stay until a message comes by
    while it is off (``_note_turn_for_task_agents``), and switched on
    again before one did, a commission would be handed what was said
    before it was switched off.
    """
    try:
        from nekopower.host.conversation import recent_conversation

        recent_conversation().forget()
    except Exception:
        # Seen: with this failed, what was said before NekoPower was
        # switched off is handed to a task agent once it is on again.
        logger.warning("[NekoPower] dropping the messages kept for task agents failed", exc_info=True)


def forget_turns_if_nekopower_is_off() -> None:
    """Drop what was kept for task agents if NekoPower is off now: called the moment a capability switch goes off.

    NekoPower is on with the master switch alone (``nekopower_on``), so a
    capability switch going off drops nothing while the master switch is
    on; with the master switch off, what was kept goes. A capability
    switch goes off by the user's hand and by itself (a model that
    cannot be reached, a tool that is not there any more); every
    such place puts it off by ``_shared._put_switch_off``, which
    calls this before anything is waited for.
    """
    if not nekopower_on():
        forget_turns_for_task_agents()


def _forward_conversation_fact(event: Dict[str, Any]) -> bool:
    """Forward an observed fact; never run plugin callbacks in this receive path."""
    if not _user_plugins_enabled():
        return False
    try:
        from plugin.server.lifecycle import get_conversation_service
        from plugin.server.messaging.bus_subscriptions import bus_subscription_manager

        payload = event.get("payload")
        if get_conversation_service(require_ready=False) is None or not isinstance(payload, dict):
            return False
        payload = dict(payload)
        payload["character"] = event.get("lanlan_name")
        payload["observed_at"] = time.time()
        bus_subscription_manager.accept_raw_conversation_fact(event.get("fact"), payload)
        return True
    except Exception:
        logger.debug("[ConversationBus] fact forwarding failed", exc_info=True)
        return False


def _resolve_session_language(session_language: Optional[str]) -> str:
    """Language for what the host writes for her: session locale first, process global as fallback.

    ``session_language`` rides the request from main_server and carries the
    frontend i18n truth as a full code (``zh-CN`` / ``zh-TW`` / ``ja`` …). It wins
    because this process cannot see it any other way: agent_server talks to
    main_server over ZeroMQ and HTTP, and its own ``get_global_language()`` only
    derives NEKO_LANGUAGE / Steam / system locale, which is simply wrong whenever
    the user's UI language differs from the machine's.

    Unvalidated input is fenced out first: the normalizers silently map anything
    unrecognized to ``'en'``, so a garbage value would look like a deliberate
    English choice and beat the (correct) fallback.

    Returns the code as given (the host maps it to a prompt-table key itself,
    keeping Traditional Chinese apart), or the process global's short code.
    """
    if session_language:
        try:
            from utils.language_utils import is_supported_language_code
            if is_supported_language_code(session_language):
                return str(session_language)
            logger.debug("[NekoPower] ignoring unsupported session language: %r", session_language)
        except Exception:
            logger.debug("[NekoPower] session language check failed", exc_info=True)
    from utils.result_parser import _get_lang
    return _get_lang(None)


# Turn-check requests already taken, by event id. The main server sends one
# again when its acknowledgement was slow; the check must not run twice.
_TURN_CHECKS_REMEMBERED = 256
_turn_checks_seen: "OrderedDict[str, None]" = OrderedDict()
_turn_check_fallbacks_seen: "OrderedDict[str, None]" = OrderedDict()
# The 256-entry history can roll over during a slow check. Keep one ID per
# live handler, separate from the history so new work never loses a slot.
_turn_checks_active: set[str] = set()
_turn_check_fallbacks_active: set[str] = set()


def _remember_turn_check(event_id: str, seen: OrderedDict[str, None]) -> None:
    seen[event_id] = None
    seen.move_to_end(event_id)
    while len(seen) > _TURN_CHECKS_REMEMBERED:
        seen.popitem(last=False)


def _release_turn_check(
    event_id: str, active: set[str], seen: OrderedDict[str, None], *, started: bool,
) -> None:
    if not event_id:
        return
    active.discard(event_id)
    if not active:
        active.clear()  # Release the backing table after a burst.
    if started:
        # A slow check may have fallen out of the recent-ID window before
        # completing. Keep it covered for a delayed retry after it settles.
        _remember_turn_check(event_id, seen)
    else:
        # Host acquisition failed before a business operation existed. Let a
        # resend retry it. After dispatch, an error may follow side effects.
        seen.pop(event_id, None)


async def _handle_turn_check_request(event: Dict[str, Any]) -> None:
    """Check a finished turn in which she called no task tool (design section 6.4).

    The host decides whether the turn is worth a model call at all, and what
    follows from the verdict. Nothing she or the user said is written to the log.
    """
    character_name = event.get("lanlan_name")
    event_id = str(event.get("event_id") or "")
    if event_id:
        _create_tracked_task(_emit_main_event("turn_check_ack", character_name, event_id=event_id))
        if event_id in _turn_checks_seen or event_id in _turn_checks_active:
            return
        _remember_turn_check(event_id, _turn_checks_seen)
    if not nekopower_on() or not character_name:
        return
    user_text = event.get("user_text")
    reply_text = event.get("reply_text")
    if not isinstance(user_text, str) or not isinstance(reply_text, str):
        return
    external_intent = event.get("external_intent")
    if isinstance(external_intent, bool) or not isinstance(external_intent, (int, float)):
        external_intent = None
    raw_write_gen = event.get("settings_write_generation")
    settings_write_generation = (
        raw_write_gen
        if isinstance(raw_write_gen, int) and not isinstance(raw_write_gen, bool)
        else None
    )
    raw_turn_serial = event.get("user_turn_serial")
    user_turn_serial = (
        raw_turn_serial
        if isinstance(raw_turn_serial, int) and not isinstance(raw_turn_serial, bool)
        else None
    )
    if event_id:
        _turn_checks_active.add(event_id)
    operation = None
    try:
        host = await ready_host()
        operation = host.check_turn(
            lanlan_name=str(character_name),
            user_text=user_text,
            reply_text=reply_text,
            conversation_id=event.get("conversation_id"),
            source_message_ref=event.get("source_message_ref"),
            lang=_resolve_session_language(event.get("language")),
            external_intent=external_intent,
            event_id=event_id or None,
            settings_write_generation=settings_write_generation,
            user_turn_serial=user_turn_serial,
            builtin_toolkit=event.get("builtin_toolkit") is not False,
            before_text=str(event.get("before_text") or ""),
        )
        result = await operation
        logger.info(
            "[TurnCheck] lanlan=%s verdict=%s scope=%s skipped=%s action=%s model_calls=%d",
            character_name,
            result.verdict,
            getattr(result, "scope", "") or "-",
            result.skipped or "-",
            result.action or "-",
            result.model_calls,
        )
    except Exception as e:
        logger.warning("[TurnCheck] failed (exc_type=%s)", type(e).__name__)
    finally:
        _release_turn_check(
            event_id, _turn_checks_active, _turn_checks_seen, started=operation is not None,
        )


async def _handle_turn_check_external_fallback(event: Dict[str, Any]) -> None:
    """Finish a one-way external turn-check fallback bounced back from main_server."""
    character_name = event.get("lanlan_name")
    event_id = str(event.get("event_id") or "")
    if event_id:
        _create_tracked_task(_emit_main_event("turn_check_ack", character_name, event_id=event_id))
        if event_id in _turn_check_fallbacks_seen or event_id in _turn_check_fallbacks_active:
            return
        _remember_turn_check(event_id, _turn_check_fallbacks_seen)
    if not nekopower_on() or not character_name:
        return
    verdict = str(event.get("verdict") or "").strip()
    user_text = event.get("user_text")
    task = event.get("task")
    if verdict not in ("unable", "promised", "claimed_done") or not isinstance(user_text, str):
        return
    raw_gen = event.get("dispatch_generation")
    try:
        dispatch_generation = int(raw_gen) if raw_gen is not None else None
    except (TypeError, ValueError):
        dispatch_generation = None
    raw_created = event.get("created_at")
    try:
        created_at = float(raw_created) if raw_created is not None else None
    except (TypeError, ValueError):
        created_at = None
    if event_id:
        _turn_check_fallbacks_active.add(event_id)
    operation = None
    try:
        host = await ready_host()
        operation = host.complete_external_turn_check(
            lanlan_name=str(character_name),
            verdict=verdict,
            task=task if isinstance(task, str) else "",
            user_text=user_text,
            reply_text=event.get("reply_text") if isinstance(event.get("reply_text"), str) else "",
            conversation_id=event.get("conversation_id"),
            source_message_ref=event.get("source_message_ref"),
            lang=_resolve_session_language(event.get("language")),
            dispatch_generation=dispatch_generation,
            looked_up_status=bool(event.get("looked_up_status")),
            created_at=created_at,
        )
        result = await operation
        logger.info(
            "[TurnCheckFallback] lanlan=%s verdict=%s skipped=%s action=%s model_calls=%d",
            character_name,
            result.verdict,
            result.skipped or "-",
            result.action or "-",
            result.model_calls,
        )
    except Exception as e:
        logger.warning("[TurnCheckFallback] failed (exc_type=%s)", type(e).__name__)
    finally:
        _release_turn_check(
            event_id, _turn_check_fallbacks_active, _turn_check_fallbacks_seen, started=operation is not None,
        )


async def _on_session_event(event: Dict[str, Any]) -> asyncio.Task | None:
    """Dispatch immediately and return delegated turn checks for direct delivery to drain."""
    event_type = (event or {}).get("event_type")
    if event_type == "agent_intent_restore_signal":
        # First-real-client-session signal from main_server (sent on
        # ``greeting_check``). Restore persisted agent runtime intent now
        # — agent_server is fully ready (we're already receiving events),
        # but we delayed restore to here so we don't trigger the switch
        # replay and plugin lifecycle startup during the cold-start window
        # before the user actually opens a session. The restore helper
        # has its own once-flag, so this is safe to spam.
        # Late import avoids the runtime -> routes initialization cycle while
        # preserving the original call point and shared restore-state owner.
        from .api_routes import _maybe_restore_agent_intent
        await _maybe_restore_agent_intent()
        return
    if event_type in {"voice_transcript_observed", "voice_transcript_request"}:
        _create_tracked_task(_handle_voice_transcript_request(event))
        return
    if event_type == "provider_frame_observed":
        _forward_provider_frame(event)
        return
    if event_type == "conversation_turn_observed":
        _forward_user_context(event)
        _forward_conversation_turn(event)
        _note_turn_for_task_agents(event)
        return
    if event_type == "conversation_fact_observed":
        _forward_conversation_fact(event)
        return
    if event_type == "turn_check_request":
        return _create_tracked_task(_handle_turn_check_request(event))
    if event_type == "turn_check_external_fallback":
        return _create_tracked_task(_handle_turn_check_external_fallback(event))


async def _settle_region() -> None:
    """Let the region check finish in the background.

    The decision model and task agents read their endpoints from the
    configuration each time they are used, so nothing here has to wait for
    the region before it is built. A standalone agent_server does not get
    main_server's warmup, so it is started here; it must not hold up startup.
    """
    try:
        if not await get_config_manager().awarmup_region_check():
            logger.warning("[GeoIP] Agent 进程启动后区域判定仍未落定，暂按大陆线路")
    except Exception as e:
        logger.warning(f"[GeoIP] Agent 进程区域判定失败，按当前配置继续: {e}")


# Stall watchdog for this process's event loop. In merged mode the loop is
# shared with main_server, which has usually started it already; the start
# helper then hands back that same watchdog instead of a second one.
_loop_stall_watchdog = None


@app.on_event("startup")
async def startup():
    global _loop_stall_watchdog
    # Started first so the rest of startup is covered; returns immediately.
    if _loop_stall_watchdog is None:
        try:
            from utils.event_loop_watchdog import start_loop_stall_watchdog_from_env

            _loop_stall_watchdog = start_loop_stall_watchdog_from_env(
                asyncio.get_running_loop(), logger=logger, label="agent_server"
            )
        except Exception as e:
            logger.warning(f"[loop-stall] watchdog start failed: {e}")

    # Install token tracking hooks for this process
    try:
        from utils.token_tracker import TokenTracker, install_hooks
        install_hooks()
        TokenTracker.get_instance().start_periodic_save()
        # Include process in session_start/session_end dimensions to distinguish processes during diagnostics
        TokenTracker.get_instance().record_app_start(process="agent_server")
    except Exception as e:
        logger.warning(f"[Agent] Token tracker init failed: {e}")

    # Note: main_server triggers all module warming after runtime initialization (see the end of
    # _ensure_main_server_runtime_initialized). In merged mode all three apps share a process,
    # so that site covers all lazy modules; do not start another warmup here and compete for the startup GIL.

    os.environ["NEKO_PLUGIN_HOSTED_BY_AGENT"] = "true"
    Modules.throttled_logger = ThrottledLogger(logger, interval=30.0)
    _region_task = asyncio.create_task(_settle_region())
    Modules._persistent_tasks.add(_region_task)
    _region_task.add_done_callback(Modules._persistent_tasks.discard)

    # Whether the main page shows the task HUD: read once here, off the event loop, so that the
    # status snapshot (built synchronously) only reads memory afterwards.
    try:
        from app.agent_task_hud import get_visible as _task_hud_visible

        await asyncio.to_thread(_task_hud_visible)
    except Exception as e:  # noqa: BLE001 - the snapshot reads it again when asked
        logger.warning("[Agent] Failed to read the task HUD setting at start (exc_type=%s)", type(e).__name__)

    try:
        await _start_embedded_user_plugin_server()
    except Exception as e:
        logger.warning(f"[Agent] Failed to start embedded user plugin server: {e}")
    # No browser is found or started here: that happens when a task agent
    # first calls a browser tool.

    # The keyboard-and-mouse and browser tools: "not ready" with no reason
    # until the master switch comes on, which works out whether they can be
    # used (``_refresh_tool_capabilities``). That only reads the
    # configuration and looks for input and a browser; the agent model is
    # never sent anything to see whether it answers. A model that does not
    # shows when a task agent first uses it, and is reported with its reason.
    _set_capability("computer_use", False, "")
    _set_capability("browser_use", False, "")
    _set_capability("headless_browser", False, "")
    # Plugin capability = ready (embedded HTTP server is always up), but lifecycle
    # is NOT started here — it syncs with user_plugin_enabled (default OFF).
    # The lifecycle starts on-demand when the user toggles the plugin flag ON.
    _set_capability("user_plugin", True, "")

    # NekoPower host (task brain, task agents, capability gateway). This only tells
    # it how to read this process's switches and what to call back; it is built
    # on the first dispatch. Must stay free of I/O: see the startup path rules.
    mount_nekopower_host(_plugin_list_change_token)

    # Start ZeroMQ bridge for main_server events
    try:
        Modules.agent_bridge = AgentServerEventBridge(on_session_event=_on_session_event)
        await Modules.agent_bridge.start()
    except Exception as e:
        logger.warning(f"[Agent] Event bridge startup failed: {e}")
    # Free Agent daily quota exhausted → throttle frontend prompts to at most once every 10 seconds.
    # consume_agent_daily_quota invokes this callback from a worker; run_coroutine_threadsafe schedules
    # asynchronous ZeroMQ emission on agent_server's event loop without .result(), preserving nonblocking execution.
    try:
        _quota_notify_loop = asyncio.get_running_loop()

        def _notify_agent_quota_exceeded(used: int, limit: int, reason: str = "requests") -> None:
            try:
                asyncio.run_coroutine_threadsafe(
                    _emit_main_event(
                        "agent_quota_exceeded",
                        None,
                        used=used,
                        limit=limit,
                        reason=reason,
                    ),
                    _quota_notify_loop,
                )
            except Exception as e:
                logger.debug("[Agent] schedule agent_quota_exceeded emit failed: %s", e)

        get_config_manager().register_quota_exceeded_notifier(_notify_agent_quota_exceeded)
    except Exception as e:
        logger.warning(f"[Agent] register quota-exceeded notifier failed: {e}")
    # Push initial server status so frontend can render Agent popup without waiting.
    _bump_state_revision()


def _kill_browser_at_last() -> None:
    """Kill the browser the tools started: the last resort of a shutdown; never raises. Runs on a thread of its own."""
    try:
        builtin_provider.kill_browser()
    except Exception as e:
        logger.warning(f"[Agent] Killing the browser failed: {e}")


@app.on_event("shutdown")
async def shutdown():
    """Gracefully stop running tasks and release async resources."""
    global _loop_stall_watchdog
    logger.info("[Agent] Shutdown initiated — stopping running tasks")
    from config.nekopower_settings import (
        BROWSER_CLOSE_AT_SHUTDOWN_SECONDS,
        BROWSER_KILL_AT_SHUTDOWN_SECONDS,
        KEYS_RETRY_UNTIL_SHUTDOWN_SECONDS,
    )

    keys_retry_until = asyncio.get_running_loop().time() + KEYS_RETRY_UNTIL_SHUTDOWN_SECONDS
    # Set first: whatever the steps below take, and whether or not the event
    # loop gets round to them, the browser the tools started does not outlive
    # this process (see ``BROWSER_KILL_AT_SHUTDOWN_SECONDS``). Cancelled once
    # the browser has been closed.
    browser_killed_at = asyncio.get_running_loop().time() + BROWSER_KILL_AT_SHUTDOWN_SECONDS
    # Set by the timer before it kills, and read below instead of the loop's
    # clock alone: the timer and the loop keep time apart, and the timer may
    # fire a clock tick (about 15.6 ms on Windows) before the loop's clock
    # reaches ``browser_killed_at``.
    browser_last_resort_fired = threading.Event()

    def browser_last_resort_kill() -> None:
        browser_last_resort_fired.set()
        _kill_browser_at_last()

    browser_last_resort = threading.Timer(BROWSER_KILL_AT_SHUTDOWN_SECONDS, browser_last_resort_kill)
    browser_last_resort.daemon = True
    browser_last_resort.start()
    # And no call of the built-in tools is carried out from here on. The
    # browser is closed (or killed) once, further down; a task agent whose
    # runtime is not stopped by then (the host is only waited for for a few
    # seconds) would have its next browser call start another, with nobody
    # left to close it.
    builtin_provider.shut_down()
    # Release first so the synchronous cleanup below is not reported as stalls.
    if _loop_stall_watchdog is not None:
        try:
            _loop_stall_watchdog.stop()
        except Exception as e:
            logger.debug(f"[loop-stall] watchdog stop failed: {e}")
        _loop_stall_watchdog = None

    cancellation = None
    # Keep the launcher's last-resort budget: Main/Memory/Agent have 20/12/8
    # seconds, leaving three seconds of cancellation grace below its 45 s cap.
    cancellation_budget = ShutdownCancellationBudget(3.0)

    async def step(factory, what, *, deadline_monotonic: float | None = None):
        nonlocal cancellation
        cancellation = await run_shutdown_step(
            factory,
            what=what,
            deadline_monotonic=deadline_monotonic,
            pending_cancellation=cancellation,
            cancelled_budget_seconds=3.0,
            cancellation_budget=cancellation_budget,
            logger=logger,
        )

    # The host first, while the plugin server it cancels runs on and the
    # bridge it reports through are still up. Bounded: see
    # HOST_SHUTDOWN_BUDGET_SECONDS. A no-op when nothing ever built the host.
    await step(shutdown_nekopower_host, "Agent host cleanup")
    # Keys can only be held by calls the host has just stopped. Release them
    # now, local and quick, ahead of the steps that may spend the cancellation
    # budget; like ``aclose``, keys first and the browser afterwards.
    keys_released = False
    keys_tried = False

    async def release_held_keys():
        nonlocal keys_released, keys_tried
        keys_tried = True
        keys_released = await asyncio.wait_for(builtin_provider.release_keys(), timeout=2.0)

    await step(release_held_keys, "Agent held keys release")
    if not keys_tried:
        # The host's cleanup took all of the cancellation budget, so the step
        # was skipped. Releasing the keys must not be: it is handed to a
        # thread of its own and not waited for, like queueing the final save.
        builtin_provider.release_keys_unwaited()

    for t in list(Modules._persistent_tasks):
        if not t.done():
            t.cancel()

    await step(_ensure_plugin_lifecycle_stopped, "Agent plugin lifecycle cleanup")
    await step(_stop_embedded_user_plugin_server, "Agent embedded plugin server cleanup")

    bridge = Modules.agent_bridge
    if bridge is not None:
        async def stop_bridge():
            await bridge.stop()
            Modules.agent_bridge = None
            logger.debug("[Agent] ✅ ZMQ event bridge cleaned up")
        await step(stop_bridge, "Agent ZMQ event bridge cleanup")

    all_tasks = list(Modules._persistent_tasks) + list(Modules._background_tasks)
    tasks_to_await = [t for t in all_tasks if not t.done()]
    for t in tasks_to_await:
        t.cancel()
    if tasks_to_await:
        async def drain_tasks():
            await asyncio.wait_for(
                asyncio.gather(*tasks_to_await, return_exceptions=True),
                timeout=5.0,
            )
        await step(drain_tasks, "Agent background task cleanup")
    Modules._persistent_tasks.clear()
    Modules._background_tasks.clear()

    async def close_builtin_tools():
        # The browser the tools started stays open between tasks; it is closed
        # at service shutdown. The host's shutdown above has cancelled every
        # call that was under way.
        # The launcher ends this process a few seconds after it began to shut
        # down, and a browser that is still closing then would run on with
        # nobody to close it. It is asked to close within what is left before
        # the time it is killed at, and killed when it has not; with nothing
        # left (the steps above took it all) it is not asked at all, and
        # neither once the last resort has fired, whatever the loop's clock
        # says is left: that browser is killed (or being killed) already.
        left = min(BROWSER_CLOSE_AT_SHUTDOWN_SECONDS, browser_killed_at - asyncio.get_running_loop().time())
        closed_in_time = False
        last_resort_fired = browser_last_resort_fired.is_set()
        if left > 0 and not last_resort_fired:
            try:
                await asyncio.wait_for(_close_browser(), timeout=left)
                closed_in_time = True
            except asyncio.TimeoutError:
                pass  # Killed just below, like one there was no time left to ask.
        if last_resort_fired:
            logger.warning("[Agent] The browser was killed by the shutdown's last resort; killing it once more")
        elif not closed_in_time:
            logger.warning("[Agent] The browser did not close in time; killing it")
        elif builtin_provider.browser_unclosed():
            # It was asked in time and closing it failed. The browser is then
            # kept to be closed the next time, and at a shutdown there is none.
            closed_in_time = False
            logger.warning("[Agent] The browser could not be closed; killing it")
        if not closed_in_time:
            try:
                await asyncio.to_thread(builtin_provider.kill_browser)
            except Exception as e:
                logger.warning(f"[Agent] Killing the browser failed: {e}")
        browser_last_resort.cancel()
        # Keys were released right after the host stopped (see above). Not
        # ``aclose``: a browser that was just killed would be waited for again.

    await step(close_builtin_tools, "Agent built-in tools cleanup")
    if not keys_released:
        # Something was still held (a key that would not come up, or a call
        # whose thread was still at the keyboard): one more try, within what
        # is left before ``KEYS_RETRY_UNTIL_SHUTDOWN_SECONDS`` (the shared
        # budget only starts once the launcher cancels, which is after it has
        # already given up on this process) and the cancellation budget. Not when the
        # first one let go of everything. What is left is read in the retry
        # itself, when it gets to run, not when it is scheduled.
        async def retry_held_keys():
            nonlocal keys_released
            now = asyncio.get_running_loop().time()
            deadline = min(now + 2.0, keys_retry_until)
            if deadline <= now:
                logger.warning("[Agent] Held keys release retry skipped: no time left before the launcher ends the process")
                return
            # Awaited in this task (no ``wait_for`` child that could start
            # after the deadline and still hand the release to a thread).
            async with asyncio.timeout_at(deadline):
                keys_released = await builtin_provider.release_keys()

        await step(retry_held_keys, "Agent held keys release retry")

    try:
        from utils.token_tracker import TokenTracker

        # Submitting must survive an already exhausted cancellation budget.
        token_save = TokenTracker.get_instance().submit_save(report_timeout=1.0)

        async def save_stats():
            await asyncio.shield(asyncio.wrap_future(token_save))

        await step(save_stats, "Agent token usage save")
    except Exception as exc:
        logger.warning("[Agent] Token usage save failed during shutdown: %s", exc)

    try:
        from utils.http.pool_utils import is_loop_pool_cleanup_deferred

        defer_pool_cleanup = is_loop_pool_cleanup_deferred()
    except Exception:
        defer_pool_cleanup = False

    if not defer_pool_cleanup:
        try:
            from utils.llm_client.warm_pool import close_warm_chat_llms

            await step(
                close_warm_chat_llms,
                "Agent LLM warm pool cleanup",
                deadline_monotonic=time.monotonic() + 2.0,
            )
        except Exception as exc:
            logger.debug("[Agent] llm_warm_pool cleanup failed: %s", exc)
        try:
            from utils.decision_client.adapters import aclose_decision_http_clients

            await step(
                aclose_decision_http_clients,
                "Agent decision HTTP client cleanup",
                deadline_monotonic=time.monotonic() + 2.0,
            )
        except Exception as exc:
            logger.debug("[Agent] decision_http_client cleanup failed: %s", exc)

    logger.info("[Agent] Shutdown cleanup complete")
    await step(_emit_agent_status_update, "Agent final status")
    if cancellation is not None:
        raise cancellation


@app.get("/health")
async def health():
    from utils.port_utils import build_health_response
    from config import INSTANCE_ID
    return build_health_response(
        "agent",
        instance_id=INSTANCE_ID,
        extra={"agent_flags": Modules.agent_flags},
    )


# ---------------------------------------------------------------------------
# The main dialogue's task tools
# ---------------------------------------------------------------------------
# main_server and this server are separate event loops (separate processes in
# a source run), so her two tools reach the host through these routes.


def _disabled_receipt(lang: str) -> Dict[str, Any]:
    from nekopower.host.task_brain import Receipt

    receipt = Receipt(kind="no_capability", reason="disabled")
    return {
        "success": True,
        "kind": receipt.kind,
        "reason": receipt.reason,
        "text": receipt.text(lang),
        "commission_id": None,
        "model_calls": 0,
    }


@app.post("/nekopower/dispatch")
async def nekopower_dispatch(payload: Dict[str, Any]):
    """Hand one sentence of hers to the task brain and return the receipt of its first round."""
    text = (payload or {}).get("text")
    character_name = (payload or {}).get("lanlan_name")
    if not isinstance(text, str) or not text.strip():
        raise HTTPException(400, "text required")
    if not isinstance(character_name, str) or not character_name:
        raise HTTPException(400, "lanlan_name required")
    lang = _resolve_session_language((payload or {}).get("language"))
    if not nekopower_on():
        # Nothing is built for a switch that is off.
        return _disabled_receipt(lang)
    user_text = (payload or {}).get("user_text")
    conversation_id = (payload or {}).get("conversation_id")
    input_mode = (payload or {}).get("input_mode")
    host = await ready_host()
    receipt = await host.dispatch(
        text,
        lanlan_name=character_name,
        user_text=user_text if isinstance(user_text, str) else "",
        conversation_id=conversation_id if isinstance(conversation_id, str) and conversation_id else None,
        source_message_ref=payload.get("source_message_ref"),
        lang=lang,
        source="dispatch",
        input_mode=input_mode if isinstance(input_mode, str) else "",
    )
    logger.info(
        "[NekoPower] dispatch: lanlan=%s kind=%s reason=%s model_calls=%d",
        character_name, receipt.kind, receipt.reason or "-", receipt.model_calls,
    )
    return {
        "success": True,
        "kind": receipt.kind,
        "reason": receipt.reason,
        "text": receipt.text(lang),
        "commission_id": receipt.commission_id,
        "model_calls": receipt.model_calls,
    }


@app.post("/nekopower/query")
async def nekopower_query(payload: Dict[str, Any]):
    """Answer what is going on, or whether something can be done. No model is asked."""
    character_name = (payload or {}).get("lanlan_name")
    if not isinstance(character_name, str) or not character_name:
        raise HTTPException(400, "lanlan_name required")
    text = (payload or {}).get("text")
    task_id = (payload or {}).get("id")
    lang = _resolve_session_language((payload or {}).get("language"))
    if not nekopower_on():
        return {"success": True, "text": _disabled_receipt(lang)["text"], "can_do": False}
    host = await ready_host()
    answer = await host.query(
        text if isinstance(text, str) else "",
        lanlan_name=character_name,
        lang=lang,
        commission_id=task_id if isinstance(task_id, str) else "",
    )
    return {"success": True, "text": answer.text, "can_do": answer.can_do}


@app.post("/nekopower/ask_session")
async def nekopower_ask_session(payload: Dict[str, Any]):
    """Have one session answer the main dialogue's question, read-only (``ask_task_agent``).

    ``target`` is the session's id, its name or a few words describing it;
    the host finds it (``nekopower/host/main_ask.py``). Nothing is dispatched
    and the session is not woken: a copy of its record answers, with no
    tools. Every outcome is a text for her; the log carries no question or
    answer.
    """
    character_name = (payload or {}).get("lanlan_name")
    if not isinstance(character_name, str) or not character_name:
        raise HTTPException(400, "lanlan_name required")
    target = (payload or {}).get("target")
    question = (payload or {}).get("question")
    lang = _resolve_session_language((payload or {}).get("language"))
    if not nekopower_on():
        return {"success": True, "status": "disabled", "text": _disabled_receipt(lang)["text"]}
    host = await ready_host()
    try:
        answer = await host.ask_task_agent(
            target if isinstance(target, str) else "",
            question if isinstance(question, str) else "",
            lang=lang,
            lanlan_name=character_name,
        )
    except RuntimeError as exc:
        # The host's own HostShuttingDown, checked by name as the console routes do.
        if type(exc).__name__ == "HostShuttingDown":
            raise HTTPException(503, "host shutting down") from exc
        raise
    return {
        "success": True,
        "status": answer.status,
        "reason": answer.reason,
        "text": answer.text,
        "session_id": answer.session_id,
        "model_calls": answer.model_calls,
        "external": answer.external,
    }


@app.get("/nekopower/brief")
async def nekopower_brief(lanlan_name: str, language: Optional[str] = None):
    """Return what is under way, one line each, for a new session's opening prompt.

    Called whenever a session starts, so it stays cheap: with the switch off,
    or with no ledger file and no host built yet, nothing is built and nothing
    is opened.
    """
    if not nekopower_on() or not lanlan_name:
        return {"success": True, "lines": []}
    if peek_host() is None and not await ledger_exists():
        return {"success": True, "lines": []}
    host = await ready_host()
    lines = await host.brief(lanlan_name=lanlan_name, lang=_resolve_session_language(language))
    return {"success": True, "lines": lines}


def _dialogue_fallback(reason: str, *, session_id: Optional[str] = None) -> Dict[str, Any]:
    return {
        "ok": False,
        "fallback": True,
        "text": "",
        "tool_used": False,
        "tools_called": [],
        "session_id": session_id,
        "reason": reason,
    }


async def _run_dialogue_quota_check(
    checker: Any,
    commission_id: str,
    *,
    notify_if_exceeded: bool,
) -> bool:
    """Invoke ``_check_task_agent_quota`` forwarding ``notify_if_exceeded`` when supported."""
    import inspect

    try:
        params = inspect.signature(checker).parameters
    except (TypeError, ValueError):
        params = {}
    if "notify_if_exceeded" in params or any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
    ):
        return bool(await checker(commission_id, notify_if_exceeded=notify_if_exceeded))
    return bool(await checker(commission_id))


async def _probe_dialogue_model_caps(
    *,
    character_name: str,
    channel_kind: str,
    session_key: str,
) -> Dict[str, Any]:
    """Probe Messenger model readiness/image/billing status without lazily building NekoPowerHost."""
    from nekopower.host.channel import probe_cold_dialogue_capabilities

    host = peek_host()
    if host is not None:
        return await host.dialogue_capabilities(
            lanlan_name=character_name,
            channel_kind=channel_kind,
            session_key=session_key,
        )
    return await probe_cold_dialogue_capabilities(
        lanlan_name=character_name,
        channel_kind=channel_kind,
        session_key=session_key,
    )


@app.get("/nekopower/dialogue/capabilities")
async def nekopower_dialogue_capabilities(
    lanlan_name: str = "",
    session_key: str = "main",
    channel_kind: str = "main",
):
    """Return read-only readiness and image-input capability for the Messenger task agent.

    Never constructs ``NekoPowerHost`` lazily. Checks readiness and free-tier
    quota against the resolved Messenger model (honoring paid preset/session
    model-slot overrides even when the global Agent model is free or unready).
    """
    from app import agent_server as _agent_server_facade

    from .nekopower_mount import _check_task_agent_quota

    if not nekopower_on():
        return {"ready": False, "supports_images": False, "reason": "nekopower_disabled"}

    clean_name = str(lanlan_name or "").strip()
    clean_key = str(session_key or "main").strip() or "main"
    clean_channel = str(channel_kind or "main").strip() or "main"

    gate = _agent_server_facade._check_agent_api_gate()
    gate_ready = isinstance(gate, dict) and bool(gate.get("ready"))
    gate_is_free = isinstance(gate, dict) and bool(gate.get("is_free_version"))

    try:
        caps = await _probe_dialogue_model_caps(
            character_name=clean_name,
            channel_kind=clean_channel,
            session_key=clean_key,
        )
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 - fail closed on capability lookup error
        return {"ready": False, "supports_images": False, "reason": "runtime_error"}

    custom_slot = bool(caps.get("custom_slot"))
    if not caps.get("ready"):
        return {
            "ready": False,
            "supports_images": False,
            "reason": str(caps.get("reason") or "agent_api_not_ready"),
        }
    if not gate_ready and not custom_slot:
        return {"ready": False, "supports_images": False, "reason": "agent_api_not_ready"}

    needs_free_quota = bool(caps.get("free")) if custom_slot else bool(caps.get("free") or gate_is_free)
    if needs_free_quota:
        try:
            quota_ok = await _run_dialogue_quota_check(
                _check_task_agent_quota, "dialogue:proactive", notify_if_exceeded=False
            )
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - fail closed when quota cannot be checked
            quota_ok = False
        if not quota_ok:
            return {"ready": False, "supports_images": False, "reason": "quota_exhausted"}

    return {
        "ready": True,
        "supports_images": bool(caps.get("supports_images")),
        "reason": "",
    }


@app.post("/nekopower/dialogue/proactive_turn")
async def nekopower_dialogue_proactive_turn(payload: Dict[str, Any]):
    """Run one bounded silent dialogue turn on the 1:1 Messenger task agent for proactive chat.

    Pre-checks NekoPower enabled state, resolved Messenger model readiness, and
    free daily quota (when the resolved Messenger model uses free-tier access)
    before constructing the host or invoking any model. Any unavailability, quota
    exhaustion, timeout, or runtime failure returns HTTP 200 with ``fallback=True``
    so ``main_logic/proactive_chat`` degrades seamlessly to legacy single-shot Phase 2.
    """
    from app import agent_server as _agent_server_facade
    from config import nekopower_settings as np_settings

    from .nekopower_mount import _check_task_agent_quota

    handler_started = time.monotonic()

    body = payload if isinstance(payload, dict) else {}
    character_name = body.get("lanlan_name")
    prompt_text = body.get("prompt_text")
    if not isinstance(character_name, str) or not character_name.strip():
        raise HTTPException(400, "lanlan_name required")
    if not isinstance(prompt_text, str) or not prompt_text.strip():
        raise HTTPException(400, "prompt_text required")

    if not nekopower_on():
        return _dialogue_fallback("nekopower_disabled")

    raw_timeout = body.get("timeout_seconds", np_settings.DIALOGUE_TURN_DEFAULT_TIMEOUT_SECONDS)
    try:
        parsed_timeout = (
            float(raw_timeout)
            if not isinstance(raw_timeout, bool)
            else float(np_settings.DIALOGUE_TURN_DEFAULT_TIMEOUT_SECONDS)
        )
    except (TypeError, ValueError, OverflowError):
        parsed_timeout = float(np_settings.DIALOGUE_TURN_DEFAULT_TIMEOUT_SECONDS)
    if not math.isfinite(parsed_timeout):
        parsed_timeout = float(np_settings.DIALOGUE_TURN_DEFAULT_TIMEOUT_SECONDS)
    total_budget = max(
        float(np_settings.DIALOGUE_TURN_MIN_TIMEOUT_SECONDS),
        min(parsed_timeout, float(np_settings.DIALOGUE_TURN_MAX_TIMEOUT_SECONDS)),
    )
    deadline = handler_started + total_budget

    clean_name = character_name.strip()
    session_key = body.get("session_key")
    channel_kind = body.get("channel_kind")
    clean_key = session_key.strip() if isinstance(session_key, str) and session_key.strip() else "main"
    clean_channel = channel_kind.strip() if isinstance(channel_kind, str) and channel_kind.strip() else "main"

    gate = _agent_server_facade._check_agent_api_gate()
    gate_ready = isinstance(gate, dict) and bool(gate.get("ready"))
    gate_is_free = isinstance(gate, dict) and bool(gate.get("is_free_version"))

    remaining_for_probe = deadline - time.monotonic()
    if remaining_for_probe <= 0:
        return _dialogue_fallback("timeout")
    try:
        caps = await asyncio.wait_for(
            _probe_dialogue_model_caps(
                character_name=clean_name,
                channel_kind=clean_channel,
                session_key=clean_key,
            ),
            timeout=max(0.05, remaining_for_probe),
        )
    except asyncio.TimeoutError:
        return _dialogue_fallback("timeout")
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 - fail closed without building NekoPowerHost on capability lookup error
        return _dialogue_fallback("runtime_error")

    custom_slot = bool(caps.get("custom_slot"))
    if not caps.get("ready"):
        return _dialogue_fallback(str(caps.get("reason") or "agent_api_not_ready"))
    if not gate_ready and not custom_slot:
        return _dialogue_fallback("agent_api_not_ready")

    needs_free_quota = bool(caps.get("free")) if custom_slot else bool(caps.get("free") or gate_is_free)
    if needs_free_quota:
        remaining_for_quota = deadline - time.monotonic()
        if remaining_for_quota <= 0:
            return _dialogue_fallback("timeout")
        try:
            quota_ok = await asyncio.wait_for(
                _run_dialogue_quota_check(
                    _check_task_agent_quota, "dialogue:proactive", notify_if_exceeded=True
                ),
                timeout=max(0.05, remaining_for_quota),
            )
        except asyncio.TimeoutError:
            return _dialogue_fallback("timeout")
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - fail safe to legacy fallback on quota check error
            quota_ok = False
        if not quota_ok:
            return _dialogue_fallback("quota_exhausted")

    system_context = body.get("system_context")
    images = body.get("images")
    memory_scope = body.get("memory_scope")
    subjects = body.get("subjects")
    context_tier = body.get("context_tier")
    max_output_tokens = body.get("max_output_tokens", np_settings.DIALOGUE_TURN_DEFAULT_OUTPUT_TOKENS)
    max_requests = body.get("max_requests", np_settings.DIALOGUE_TURN_MAX_REQUESTS)
    lang = _resolve_session_language(body.get("language"))

    try:
        remaining_for_host = deadline - time.monotonic()
        if remaining_for_host <= 0:
            return _dialogue_fallback("timeout")
        try:
            host = await asyncio.wait_for(ready_host(), timeout=max(0.05, remaining_for_host))
        except asyncio.TimeoutError:
            return _dialogue_fallback("timeout")
        remaining_for_turn = deadline - time.monotonic()
        if remaining_for_turn <= 0:
            return _dialogue_fallback("timeout")
        # Let ChannelService enforce its own turn deadline without an outer wait_for so
        # timeout cleanup drains queued model_capability events and preserves session metadata.
        result = await host.run_dialogue_turn(
            lanlan_name=clean_name,
            prompt_text=prompt_text.strip(),
            session_key=clean_key,
            channel_kind=clean_channel,
            system_context=system_context if isinstance(system_context, str) else "",
            images=images if isinstance(images, list) else (),
            timeout_seconds=remaining_for_turn,
            memory_scope=memory_scope if isinstance(memory_scope, str) and memory_scope.strip() else "main",
            subjects=subjects if isinstance(subjects, list) else (),
            context_tier=context_tier.strip() if isinstance(context_tier, str) and context_tier.strip() else "screen",
            language=lang,
            max_output_tokens=max_output_tokens,
            max_requests=max_requests,
        )
        return result.to_dict()
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - never break proactive chat; fall back cleanly
        logger.warning(
            "[NekoPower] dialogue proactive_turn failed: lanlan=%s exc_type=%s",
            clean_name,
            type(exc).__name__,
        )
        return _dialogue_fallback("runtime_error")


@app.post("/nekopower/system_resume")
async def nekopower_system_resume(payload: Optional[Dict[str, Any]] = None):
    """Notify schedulers and external HTTP pool that the OS just resumed from sleep/lock.

    Never builds the host lazily if it is not yet initialized; detaches the
    shared external HTTP pool so subsequent outbound calls open fresh sockets.
    """
    from utils.http.external_client import areset_external_http_client

    raw_buf = (payload or {}).get("buffer_seconds") if isinstance(payload, dict) else None
    buffer_seconds: Optional[float] = None
    if raw_buf is not None:
        if isinstance(raw_buf, bool) or not isinstance(raw_buf, (int, float)):
            raise HTTPException(400, "buffer_seconds must be a number")
        buffer_seconds = max(0.0, min(float(raw_buf), 600.0))

    host = peek_host()
    if host is not None:
        info = await host.notify_system_resume(buffer_seconds=buffer_seconds)
        return {"success": True, "host_active": True, **info}
    await areset_external_http_client()
    return {"success": True, "host_active": False}


def _refuse_browser_internal_request(request: Request) -> None:
    if any(header in request.headers for header in ("origin", "referer", "sec-fetch-site")):
        raise HTTPException(403, "untrusted_origin")


async def _peek_owner_inbox_readonly(character_name: str, *, limit: int) -> List[Dict[str, Any]]:
    """Read pending ``for_owner`` notes straight from the ledger file without building a host."""
    from nekopower.host import mount

    def work() -> List[Dict[str, Any]]:
        path = mount.ledger_path()
        if not path.exists():
            return []
        conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=1.0)
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                "SELECT id, lanlan_name, source_kind, source_channel, source_label, body, "
                "created_at, expires_at, view_count, max_views "
                "FROM owner_inbox_messages "
                "WHERE lanlan_name = ? AND acked_at IS NULL AND expires_at > ? "
                "ORDER BY id ASC LIMIT ?",
                (character_name, time.time(), limit),
            ).fetchall()
        except sqlite3.Error:
            return []
        finally:
            conn.close()
        return [
            {
                "id": int(r["id"]),
                "lanlan_name": str(r["lanlan_name"]),
                "source_kind": str(r["source_kind"]),
                "source_channel": str(r["source_channel"]),
                "source_label": str(r["source_label"]),
                "body": str(r["body"]),
                "created_at": float(r["created_at"]),
                "expires_at": float(r["expires_at"]),
                "view_count": int(r["view_count"]),
                "max_views": int(r["max_views"]),
            }
            for r in rows
        ]

    try:
        return await asyncio.to_thread(work)
    except Exception as exc:  # noqa: BLE001 - a peek must never fail the proactive turn
        logger.warning("[Agent] read-only owner inbox peek failed (exc_type=%s)", type(exc).__name__)
        return []


@app.post("/internal/messenger/owner_inbox/peek")
async def internal_messenger_owner_inbox_peek(request: Request, payload: Dict[str, Any]):
    """Peek pending ``for_owner`` inbox notes for ``proactive_turn`` without building an idle host."""
    _refuse_browser_internal_request(request)
    body = payload if isinstance(payload, dict) else {}
    character_name = str(body.get("lanlan_name") or "").strip()
    if not character_name:
        raise HTTPException(400, "lanlan_name required")
    raw_limit = body.get("limit", 5)
    try:
        limit = max(1, min(int(raw_limit), 10))
    except (TypeError, ValueError):
        limit = 5
    host = peek_host()
    if host is None:
        if not nekopower_on():
            return {"ok": True, "items": []}
        if not await ledger_exists():
            return {"ok": True, "items": []}
        items = await _peek_owner_inbox_readonly(character_name, limit=limit)
        return {"ok": True, "items": items}
    items = await host.ledger.peek_owner_inbox(character_name, limit=limit)
    return {"ok": True, "items": items}


@app.post("/internal/messenger/owner_inbox/ack")
async def internal_messenger_owner_inbox_ack(request: Request, payload: Dict[str, Any]):
    """Acknowledge/dequeue surfaced ``for_owner`` notes ONLY after a non-[PASS] proactive delivery."""
    _refuse_browser_internal_request(request)
    body = payload if isinstance(payload, dict) else {}
    character_name = str(body.get("lanlan_name") or "").strip()
    raw_ids = body.get("item_ids")
    if not character_name or not isinstance(raw_ids, list):
        raise HTTPException(400, "lanlan_name and item_ids required")
    host = peek_host()
    if host is None:
        if not nekopower_on():
            return {"ok": True, "acked": 0}
        if not await ledger_exists():
            return {"ok": True, "acked": 0}
        host = await ready_host()
    acked = await host.ledger.ack_owner_inbox(character_name, raw_ids)
    return {"ok": True, "acked": acked}


# ---------------------------------------------------------------------------
# Tasks, as the HUD sees them
# ---------------------------------------------------------------------------


@app.get("/tasks/{task_id}")
async def get_task(task_id: str):
    await restore_hud()
    task = hud.get(task_id)
    if task is not None:
        return task
    raise HTTPException(404, "task not found")


@app.post("/tasks/{task_id}/cancel")
async def cancel_task(task_id: str):
    """Stop one task.

    The status is written first, so nothing that is still running can change
    it afterwards; then the plugin run is cancelled on the plugin server or
    the task agent's session is closed. She is told that it was stopped.
    """
    await restore_hud()
    host = peek_host()
    task = hud.get(task_id)
    if host is None or task is None:
        raise HTTPException(404, "task not found")
    if task.get("status") not in HUD_ACTIVE:
        # Include the real terminal status so the HUD's local fallback can
        # mirror it instead of mislabeling the card "cancelled".
        return {"success": False, "error": "task is not active", "status": task.get("status")}
    commission = await host.abort(task_id, reason="Cancelled by user")
    if commission is None:
        raise HTTPException(404, "task not found")
    current = hud.get(task_id) or task
    if commission.status != "cancelled":
        return {"success": False, "error": "task is not active", "status": current.get("status")}
    logger.info("[Agent] Task %s (%s) cancelled by user", task_id, task.get("type"))
    return {"success": True, "task_id": task_id, "status": "cancelled"}


def _console_token() -> str:
    """What the console routes ask for: the token of this launch, as the plugin server holds it."""
    from config import AUTOSTART_CSRF_TOKEN

    return AUTOSTART_CSRF_TOKEN


# One at a time: it is only shown, and takes the locks that what is used is counted under.
_console_quota_reading = asyncio.Semaphore(1)


async def _console_free_quota(metered: bool | None) -> Dict[str, Any]:
    """Where today's free quota stands, for the console: looked at only, and nobody is told that it is used up."""
    from utils.asyncio_executor import to_thread_through_cancellation
    from utils.config_manager import get_config_manager

    async with _console_quota_reading:
        return await to_thread_through_cancellation(get_config_manager().get_agent_quota_status, metered=metered)


async def _console_switches() -> Dict[str, Any]:
    """Where the switches stand, for the console. Unlike ``/agent/state``, the notification is left for the main page."""
    from app import agent_server as _agent_server_facade

    from app.agent_task_hud import get_visible as _task_hud_visible

    from .capabilities import _agent_flags_snapshot, _model_images_status

    return {
        "enabled": bool(Modules.analyzer_enabled),
        "flags": _agent_flags_snapshot(),
        "gate": _agent_server_facade._check_agent_api_gate(),
        "capabilities": dict(Modules.capability_cache or {}),
        "model_images": await _model_images_status(),
        # Never set here means shown, as the main page has it by default. Off the event loop:
        # the first read is from the file.
        "task_hud_visible": (await asyncio.to_thread(_task_hud_visible)) is not False,
    }


async def _console_character() -> Optional[str]:
    """The character the user is with now: whose task agent one made from the console is."""
    try:
        _, her_name, *_rest = await get_config_manager().aget_character_data()
    except Exception as exc:  # noqa: BLE001 - told as "no character", not as a failure of the page
        logger.warning("[Agent] reading the current character for the console failed (exc_type=%s)", type(exc).__name__)
        return None
    return her_name if isinstance(her_name, str) and her_name else None


async def _console_read_browser() -> Dict[str, Any]:
    return await get_browser_settings()


async def _console_write_browser(payload: Dict[str, Any]) -> Dict[str, Any]:
    return await set_browser_settings(payload)


async def _console_close_browser() -> Dict[str, Any]:
    return await close_visible_browser_route()


# What the console pages read and change of the task agents; the plugin
# server passes their requests on to here. Mounted at the end of the module,
# once the browser settings routes it leans on are defined.


@app.get("/builtin/activity")
async def builtin_activity():
    """Return which commission(s) are using the keyboard and mouse, and the browser, right now.

    The same payloads the ``builtin_activity`` events carry, for a display
    that starts late and missed them.
    """
    from nekopower.host.capabilities import BUILTIN_GROUP_HEADLESS_BROWSER, BUILTIN_GROUPS

    from .nekopower_builtins import activity_payload, occupants

    items = []
    for group in BUILTIN_GROUPS:
        if group == BUILTIN_GROUP_HEADLESS_BROWSER:
            continue
        for commission_id in occupants(group):
            items.append(activity_payload(group, "started", commission_id))
    return {"activity": items}


@app.post("/builtin/stop")
async def stop_builtin(payload: Optional[Dict[str, Any]] = None):
    """Stop the commission(s) using the keyboard and mouse or the browser.

    What the Esc key of the banner calls. ``group`` names one of the two;
    without it both are stopped. Stopping is what cancelling the task from
    the task window does: the status is written first, the call under way is
    cancelled, and the desktop or the browser is given back.

    ``commission_id`` names the commission the stop is meant for, the one
    the banner was up for (the ``builtin_activity`` events carry it). A
    request can be on its way for a while; when it arrives, that commission
    may have ended and another may be using the group. That one is left
    alone, and the answer says so: ``not_stopped`` lists each group that
    was asked about and is used by another commission, with the commission
    that uses it. Without ``commission_id`` (``null`` is taken as not
    given) whoever uses the group is stopped, as before, and the answer has
    no ``not_stopped``. Anything else that is not a non-empty string is
    refused.
    """
    from nekopower.host.capabilities import BUILTIN_GROUPS

    from .nekopower_builtins import occupants

    group = (payload or {}).get("group")
    if group is not None and group not in BUILTIN_GROUPS:
        raise HTTPException(400, "unknown group")
    meant = (payload or {}).get("commission_id")
    if meant is not None and (not isinstance(meant, str) or not meant):
        raise HTTPException(400, "commission_id must be a non-empty string")
    host = peek_host()
    stopped = []
    not_stopped = []
    # Each one is asked once, whether or not it could be ended: one that
    # holds both groups is not stopped twice.
    tried = set()
    for name in ([group] if group else list(BUILTIN_GROUPS)):
        active = occupants(name)
        if not active or host is None:
            continue
        if meant is not None:
            for other in active:
                if other != meant:
                    not_stopped.append({"group": name, "commission_id": other})
                    logger.info(
                        "[Agent] Esc was meant for task %s; %s is used by task %s, which is left alone",
                        meant,
                        name,
                        other,
                    )
            if meant not in active:
                continue
            targets = [meant]
        else:
            targets = active
        for commission_id in targets:
            if commission_id in tried:
                continue
            tried.add(commission_id)
            try:
                commission = await host.abort(commission_id, reason="Stopped with Esc")
            except Exception:  # noqa: BLE001 - one that cannot be ended does not keep the other groups going
                # (Its task agent could not be closed, say: it is not said to be
                # stopped, and the next Esc tries it again.)
                logger.warning("[Agent] Esc could not end task %s (%s)", commission_id, name, exc_info=True)
                continue
            if commission is not None and commission.status == "cancelled":
                stopped.append(commission_id)
                logger.info("[Agent] Task %s stopped with Esc (%s)", commission_id, name)
    answer: Dict[str, Any] = {"success": True, "stopped": stopped}
    if meant is not None:
        answer["not_stopped"] = not_stopped
    return answer


# Held while the browser settings are read, changed and saved: two requests
# that save at the same time must not each compare against what the other is
# about to replace (the later one would take its settings for unchanged and
# leave open a browser that was started with the other's). Taken in the
# worker thread, never on the event loop.
_browser_settings_lock = threading.Lock()


def _browser_settings_view() -> Dict[str, Any]:
    """Return the browser settings with the browsers found on this computer. Blocking (file checks)."""
    from nekopower.builtin.browser.fallback import fallback_configured
    from nekopower.builtin.browser.launcher import find_browsers
    from nekopower.builtin.browser.settings import MODES, BrowserSettingsStore

    store = BrowserSettingsStore()
    return {
        "settings": store.load().to_json(),
        "modes": list(MODES),
        "browsers": [
            {"kind": install.kind, "name": install.name, "executable": install.executable}
            for install in find_browsers()
        ],
        "status": builtin_provider.browser_status(),
        "fallback_available": fallback_configured(),
    }


@app.get("/builtin/browser/settings")
async def get_browser_settings():
    """Return which browser the browser tools use and how; for the settings page of the console."""
    return await asyncio.to_thread(_browser_settings_view)


@app.post("/builtin/browser/close")
async def close_visible_browser_route():
    """Close the N.E.K.O.-owned visible browser window manually, or detach if in attach mode."""
    result = await builtin_provider.close_visible_browser()
    return {"success": True, **result}


@app.post("/builtin/browser/settings")
async def set_browser_settings(payload: Dict[str, Any]):
    """Change which browser the browser tools use and how.

    ``mode`` is ``own_profile`` (the user's browser with a profile directory
    of its own) or ``attach`` (the browser the user is using, which they
    allow in that browser). The change applies to the next browser that is
    started: one that is open is closed, so the next call starts anew. When
    what is saved is what was there before, nothing changes for the browser
    that is open, and it is left alone.
    """
    from nekopower.builtin.browser.launcher import is_browser_executable
    from nekopower.builtin.browser.settings import MODES, BrowserSettings, BrowserSettingsStore

    payload = payload or {}

    def apply() -> tuple[Dict[str, Any], bool]:
        store = BrowserSettingsStore()
        current = store.load()
        mode = payload.get("mode", current.mode)
        if mode not in MODES:
            raise ValueError("unknown mode")
        executable = payload.get("executable", current.executable)
        if executable is not None and (not isinstance(executable, str) or not executable.strip()):
            executable = None
        if executable is not None and not os.path.isfile(executable):
            raise ValueError("executable not found")
        if executable is not None and not is_browser_executable(executable):
            # It is started with a debugging port: not any program will do.
            raise ValueError("executable is not a browser the tools can drive (Chrome, Edge, Brave or Chromium)")
        headless = payload.get("headless", current.headless)
        wanted = BrowserSettings(mode=mode, executable=executable, headless=headless is True)
        store.save(wanted)
        return _browser_settings_view(), wanted != current, wanted.executable != current.executable

    def apply_alone() -> tuple[Dict[str, Any], bool, bool]:
        with _browser_settings_lock:
            return apply()

    try:
        view, changed, executable_changed = await asyncio.to_thread(apply_alone)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    # A browser named in the settings may be one the search does not find,
    # or the one it found may have been set aside: looked for afresh.
    from .capabilities import _browser_tracks_availability, _forget_browser_search

    _forget_browser_search()
    if executable_changed:
        # Both everyday and headless tracks run the chosen executable; close both so
        # subsequent calls on either track start with the newly configured binary.
        builtin_provider.browser_no_longer_wanted(track="all")
        _create_tracked_task(_close_browser(track="all", update_capability=False))
    elif changed:
        # Only everyday settings (mode or legacy headless toggle) changed; keep headless untouched.
        builtin_provider.browser_no_longer_wanted()
        _create_tracked_task(_close_browser(track="browser", update_capability=False))
    # Whether there is a browser to drive may just have changed: said at
    # once. Left as it was (no browser found, from before one was named
    # here), the tools would stay refused until something asked again.
    # In a worker thread: it reads the configuration from the disk once for both tracks.
    started = _capability_ticket_now()
    (browser_ready, browser_reason), (headless_ready, headless_reason) = await asyncio.to_thread(
        _browser_tracks_availability
    )
    _set_capability("browser_use", browser_ready, browser_reason, started=started)
    _set_capability("headless_browser", headless_ready, headless_reason, started=started)
    _bump_state_revision()
    await _emit_agent_status_update()
    return {"success": True, **view}


@app.post("/api/agent/tasks/{task_id}/complete")
async def complete_deferred_task(task_id: str):
    """Callback for a plugin: its deferred work for this task is done.

    ``task_id`` is the ``agent_task_id`` the plugin was given through its
    ``bind_task`` entry.
    """
    if peek_host() is None and not await ledger_exists():
        raise HTTPException(status_code=404, detail="Task not found")
    host = await ready_host()
    commission = await host.ledger.get(task_id)
    if commission is None:
        raise HTTPException(status_code=404, detail="Task not found")
    if commission.status != "working":
        # Already ended: return idempotently
        return {"ok": True, "skipped": True, "status": (hud_status(commission.status))}
    if commission.route != "plugin":
        raise HTTPException(status_code=403, detail="Only plugin tasks can be completed via this endpoint")
    if commission.deferred_until is None:
        raise HTTPException(status_code=400, detail="Not a deferred task - use normal completion flow")
    if not await host.complete_deferred(task_id):
        latest = await host.ledger.get(task_id)
        return {"ok": True, "skipped": True, "status": hud_status(latest.status if latest else "failed")}
    logger.info("[Deferred] Task %s marked completed via callback", task_id)
    return {"ok": True}


def hud_status(status: str) -> str:
    """Return a commission's status in the words the task endpoints have always used."""
    from .nekopower_mount import _HUD_STATUS

    return _HUD_STATUS.get(status, status)


app.include_router(build_console_router(
    ready_host, _console_token, character=_console_character,
    switches=_console_switches, read_browser=_console_read_browser, write_browser=_console_write_browser,
    close_browser=_console_close_browser, free_quota=_console_free_quota,
))
