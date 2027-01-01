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

"""
WebSocket Router

Handles WebSocket endpoints including:
- Main WebSocket connection for chat
- Proactive chat
- Task notifications

URL convention: WebSocket routes (``@router.websocket('/ws/...')``) follow the
same no-trailing-slash rule as HTTP routes. See
``main_routers/characters_router.py`` docstring or
``.agent/rules/neko-guide.md`` (API URLs omit trailing slashes) for the rationale;
enforced by ``scripts/check_api_trailing_slash.py``.
"""

import array
import json
import math
import re
import struct
import sys
import uuid
import asyncio
import time
import weakref
from contextlib import nullcontext

from config.prompts._gender import set_prompt_character
from config.ws_events import WsEventType
from utils.conversation_settings_constants import (
    normalize_independent_asr_provider_preference_handshake,
)
from main_logic import nekopower_enable
from main_logic.role_runtime import window
from utils.logger_config import get_module_logger
from utils.chat_avatar_connections import register_chat_avatar_connection, unregister_chat_avatar_connection
from utils.language_utils import is_supported_language_code, normalize_language_code
from utils.new_character_greeting_state import has_pending as has_new_character_greeting_pending
from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from .shared_state import (
    get_session_manager, 
    get_config_manager,
    get_session_id,
)
# Importing game_router registers the ``game`` kind in the external-route
# registry; the hijack points below only talk to the registry.
from . import game_router as _game_router  # noqa: F401
from utils.external_route_registry import (
    RouteClaim,
    get_active_external_route,
    route_external_microphone_audio,
    route_external_page_signal,
    route_external_start_session,
    route_external_stream_message,
)
from utils.theater_activity import is_theater_active
from utils.external_route_registry import is_external_route_active
from utils.takeover_lease import get_takeover_lease_registry
from utils.visit_route_state import DISPLAY_SOCKET_CONNECTION, VISIT_ROUTE_KIND, VISIT_SOCKET_BOUND_ATTR
from utils.icebreaker_route_state import (
    finalize_icebreaker_route,
    get_active_icebreaker_route_session_id,
)
from main_logic.music_context import clear_music_playback_connection
from main_logic.music_playback import handle_music_playback_state
from . import terminal_control as _terminals


_VOICE_BINARY_MAGIC = b"NEKO"
_VOICE_BINARY_HEADER_BYTES = 8
# The browser worklet emits one fixed buffer per frame: 480 samples at 48 kHz
# (10 ms) or 512 at 16 kHz (32 ms) -- see ``bufferSize`` in
# static/audio-processor.js and the 1:1 wrap in static/app/app-audio-capture.js.
# The resampling branch is bounded by the same buffer size, so 120 ms leaves
# ~4x headroom over the binding 16 kHz frame. It is a drift gate, not a DoS
# control: the sibling JSON branch below carries the same materialization and
# is bounded separately (MIC_PCM_FRAME_TOO_LONG in the Core bridge).
_VOICE_BINARY_MAX_DURATION_MS = 120


def _is_unpatched_helper(fn, expected_module: str, expected_qualname: str) -> bool:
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


def _has_active_external_route(character_name: str) -> bool:
    """Return True only when a registered external route actually accepts input.

    Theater input guards must not be bypassed by a RESERVED lease (such as a
    visit awaiting local-account resolution) or a CHARACTER_MUTATION barrier
    where no external route dispatcher will consume text or PCM frames.
    """
    return bool(is_external_route_active(character_name))


async def _flush_reviewed_input_activity(websocket, manager, character_name, previous):
    """Keep only the newest trailing activity, without blocking the receive loop."""
    try:
        while previous.get("pending") is not None:
            remaining = 500 - (time.monotonic() * 1000 - previous.get("sent_at", float("-inf")))
            if remaining > 0:
                await asyncio.sleep(remaining / 1000)
            async with (getattr(manager, "websocket_lock", None) or nullcontext()):
                timestamp = previous.get("pending")
                now = time.time() * 1000
                if (manager.websocket is not websocket or timestamp is None
                        or not now - 5000 <= timestamp <= now):
                    previous.pop("pending", None)
                    return
                if time.monotonic() * 1000 - previous.get("sent_at", float("-inf")) < 500:
                    continue
                previous.pop("pending", None)
                if timestamp <= previous.get("timestamp", 0):
                    continue
                await websocket.send_json(WsEventType.REVIEWED_INPUT_ACTIVITY.frame(
                    lanlan_name=character_name, timestamp=timestamp,
                ))
                previous.update(timestamp=timestamp, sent_at=time.monotonic() * 1000)
    except asyncio.CancelledError:
        raise
    except Exception:
        previous.pop("pending", None)
        logger.debug("Input activity relay ended before its trailing notification")


async def _relay_reviewed_input_activity(websocket, manager, message, character_name, previous):
    """Echo bounded UI activity on the existing display socket, never into AI input."""
    timestamp = message.get("timestamp")
    now = time.time() * 1000
    if (message.get("lanlan_name") != character_name
            or type(timestamp) not in (int, float)
            or not now - 5000 <= timestamp <= now
            or timestamp <= max(previous.get("timestamp", 0), previous.get("pending", 0))):
        return
    async with (getattr(manager, "websocket_lock", None) or nullcontext()):
        now = time.time() * 1000
        if manager.websocket is not websocket or not now - 5000 <= timestamp <= now:
            return
        # A delayed sender may have won while this message waited for the lock.
        if timestamp <= max(previous.get("timestamp", 0), previous.get("pending", 0)):
            return
        if time.monotonic() * 1000 - previous.get("sent_at", float("-inf")) < 500:
            previous["pending"] = timestamp
            task = previous.get("task")
            if task is None or task.done():
                previous["task"] = asyncio.create_task(_flush_reviewed_input_activity(websocket, manager, character_name, previous))
            return
        previous.pop("pending", None)
        await websocket.send_json(WsEventType.REVIEWED_INPUT_ACTIVITY.frame(
            lanlan_name=character_name, timestamp=timestamp,
        ))
        previous.update(timestamp=timestamp, sent_at=time.monotonic() * 1000)



def _log_voice_lifecycle_request(message, *, connection_id, is_current):
    """Record control-message provenance without logging arbitrary client data."""
    action = message.get("action")
    if action not in ("start_session", "pause_session", "end_session"):
        return
    trace = message.get("lifecycle_trace")
    if not (
        isinstance(trace, str)
        and len(trace) <= 256
        and re.fullmatch(r"app-[a-z-]+\.js:\d{1,6}:\d{1,6}(;app-[a-z-]+\.js:\d{1,6}:\d{1,6}){0,3}", trace)
    ):
        trace = "unavailable"
    logger.info(
        "Voice lifecycle received action=%s connection=%s current=%s client_sites=%s",
        action, connection_id, is_current, trace,
    )


def _decode_binary_audio_frame(payload: bytes) -> dict[str, object]:
    """Decode and validate a frontend binary PCM frame."""

    if len(payload) <= _VOICE_BINARY_HEADER_BYTES:
        raise ValueError("VOICE_BINARY_FRAME_INVALID: frame is too short")
    magic, sample_rate_hz = struct.unpack_from("<4sI", payload)
    pcm = payload[_VOICE_BINARY_HEADER_BYTES:]
    if (
        magic != _VOICE_BINARY_MAGIC
        or sample_rate_hz not in {16_000, 48_000}
        or len(pcm) % 2
    ):
        raise ValueError("VOICE_BINARY_FRAME_INVALID: invalid header or PCM")
    max_pcm_bytes = sample_rate_hz * 2 * _VOICE_BINARY_MAX_DURATION_MS // 1_000
    if len(pcm) > max_pcm_bytes:
        raise ValueError("VOICE_BINARY_FRAME_INVALID: frame is too large")
    # The int-list materialization cannot be deferred past this point: the
    # Core ASR bridge's lease check runs downstream of stream_data and its
    # consumers require ``data`` to be a real ``list`` of PCM16 ints (see
    # main_logic/core/asr_runtime.py _QueuedMicFrame.from_message and the
    # hot-swap repack). array('h').tolist() builds the identical list ~20%
    # cheaper than list(struct.unpack(...)) for the worst-case 48k-sample
    # frame; the wire format is little-endian, so byteswap on big-endian.
    samples_array = array.array("h", pcm)
    if sys.byteorder == "big":
        samples_array.byteswap()
    samples = samples_array.tolist()
    return {
        "action": "stream_data",
        "input_type": "audio",
        "sample_rate_hz": sample_rate_hz,
        "data": samples,
    }

router = APIRouter(tags=["websocket"])
logger = get_module_logger(__name__, "Main")


async def _show_waiting_enable_card(websocket, character_name: str) -> None:
    """Show again the enable_nekopower card that waits, on a page that has just (re)connected.

    The card lives in this process, not the agent process: the page gets it whether
    or not the agent process's question list (/api/agent/questions) can be read.
    """
    enable_card = nekopower_enable.card_frame(character_name)
    if enable_card is None:
        return
    try:
        await websocket.send_json(enable_card)
    except Exception as e:
        logger.debug("[%s] enable_nekopower card not sent on connect: %s", character_name, type(e).__name__)

# Lock for session management
_lock = asyncio.Lock()

# Retain fire-and-forget tasks against Python 3.11+ garbage collection.
_ws_bg_tasks: set = set()
# A character can have more than one WebSocket at a time (for example the
# main page and /chat_full).  Each one sends its own greeting_check, so the
# router must coalesce the *scheduled* greeting before the core state machine
# is reached.  The state machine only protects an in-progress delivery; by
# then two tasks may already have independently completed their gap checks.
_greeting_tasks: dict[str, asyncio.Task] = {}
_SESSION_INPUT_TYPES = frozenset({"audio", "screen", "camera", "text", "avatar_drop_image", "user_image"})
_TEXT_SESSION_INPUT_TYPES = frozenset({"text", "avatar_drop_image", "user_image"})
_ORDERED_STREAM_INPUT_TYPES = frozenset({"audio", "avatar_drop_image", "user_image"})
_MAX_UNCAPTIONED_REQUESTS = 64
# The read normally takes milliseconds. Broken settings may not hold up a stop.
_DUPLEX_LOOKUP_WAIT_SECONDS = 0.5
_CAT_GREETING_MAX_DURATION_SECONDS = 7 * 24 * 3600
_CAT_GREETING_TIERS = frozenset({"cat1", "cat2", "cat3"})
_CAT_GREETING_EPISODE_KINDS = frozenset({"rest_after_activity", "rested", "activity"})
_CAT_GREETING_EPISODE_HIGHLIGHTS = frozenset({"played_yarn", "ate_snack", "small_move", "social_ping"})


def _fire_task(coro):
    """Create a background task with GC protection."""
    task = asyncio.create_task(coro)
    _ws_bg_tasks.add(task)
    task.add_done_callback(_ws_bg_tasks.discard)
    return task


async def _queue_visual_input(manager, message: dict, *, websocket=None, waiting=None) -> bool:
    """Dispatch manual images and their dependents without blocking socket reads."""
    pair = getattr(manager, "pair_visual_input", None)
    request = pair(message, waiting=waiting, websocket=websocket) if callable(pair) else None
    kind = message.get("input_type")
    manual = kind in {"screen", "camera"} and (
        callable(getattr(manager, "should_order_visual_attachment", None))
        and manager.should_order_visual_attachment(message)
    )
    # The offline attachment queue is shared across controller handovers.
    # Caption keys already include the socket id. Unpaired photos are for
    # the next text, so every prospective consumer must wait for them.
    pending = getattr(manager, "_pending_visual_uploads", None)
    if not manual and not pending:
        return False
    if pending is None:
        pending = manager._pending_visual_uploads = {}
    session = manager.session
    key = None if message.get("input_kind") == "image_only" else message.get("_attachment_request_id")
    uploads = [task for task, (target, owner, _) in pending.items()
               if target is session and not task.done() and owner in (None, key)]
    if kind == "text":
        if not uploads:
            return False
        _fire_task(manager.stream_after_attachments(
            message, uploads, session,
            source_socket=websocket if websocket is not None else manager.websocket,
        ))
        return True
    if not manual and (kind not in {"avatar_drop_image", "user_image"} or not uploads):
        return False

    # Keep images from one submission in wire order, including extra uploads.
    # Fall back to backpressure at the existing uncaptioned-request limit.
    if len(pending) >= _MAX_UNCAPTIONED_REQUESTS:
        await asyncio.wait(tuple(pending), return_when=asyncio.FIRST_COMPLETED)
        if manager.session is not session:
            if request is not None:
                request.retired = True
            return True
    task = _fire_task(manager.stream_after_attachments(message, uploads, session))
    pending[task] = (session, key, request)
    task.add_done_callback(pending.pop)
    return True


def _visit_owns_input(character_name: str) -> bool:
    """The visit route currently owns the character's input (registry lookup; no visit import)."""
    spec = get_active_external_route(character_name)
    return spec is not None and spec.kind == VISIT_ROUTE_KIND


def dispatch_studio(manager, websocket, message=None):
    """A settings rebuild can restore a requested subscription, never a previous action."""
    scope = getattr(websocket, "_neko_action_scope", None)
    if not scope:
        return
    name = manager.lanlan_name

    # Ordinary index and chat pages bind to receive visit updates too.
    # Only actual input ownership excludes studio traffic.
    def available():
        holder = _terminals.current_viewing_controller(manager)
        return (holder is not None and holder.websocket is websocket
                and getattr(websocket, "_neko_action_scope", None) == scope
                and not _visit_owns_input(name))

    if not available() or not window.matches(websocket, name, manager):
        return
    from main_logic.role_runtime import life_surface

    if message is None:
        grant, uid = getattr(websocket, "_neko_studio_subscription", (None, None))
        if grant != scope or not window.owns_uid(manager, name, uid):
            return
    elif message.get("op") == "sync":
        uid = window.unique_uid(getattr(manager, "character_basic_config", None), name)
        websocket._neko_studio_subscription = (scope, uid)

    async def deliver():
        if message is None:
            # An explicit sync may have reached the new manager first.
            owner = getattr(manager, "_role_runtime", None)
            studio = owner and owner.component("life")
            if studio and life_surface.visible(studio):
                return
        await life_surface.handle(manager, websocket, message or {"op": "sync"}, available=available)

    # Reading an original or settling work must never hold up microphone frames.
    _fire_task(deliver())


def _visit_socket_bound(websocket) -> bool:
    """This connection passed ``visit_bind`` (the mark lives on the connection object, design §4.5)."""
    return getattr(websocket, VISIT_SOCKET_BOUND_ATTR, False) is True


def _is_voice_path_message(message: dict) -> bool:
    """True for messages gated by the voice connection identity.

    Exactly the message classes MicLease owns: lease control events, PCM
    (JSON stream_data with audio input_type, or a decoded binary frame), and
    the recorder's own ``pause_session`` stop. Everything else — including an
    audio-mode start_session — stays on the newest-socket-wins global session
    identity.

    ``pause_session`` is here because it is the tail of ``stopRecording()``:
    the frontend emits the lease release and then the pause from the SAME
    socket. Classifying only the first half as voice-path left the second half
    to the global-identity check, which reads a superseded recorder as a
    character switch — closing the socket whose microphone the user just
    stopped, and losing the ``end_session`` the pause was carrying. The
    server-initiated teardowns dodge this with ``notifyServer: false``
    (app-websocket.js), but an ordinary user-initiated stop cannot.
    """
    action = message.get("action")
    if action in {"voice_input_control", "voice_identity_control", "pause_session"}:
        return True
    return action == "stream_data" and message.get("input_type") == "audio"


async def _dispatch_voice_identity_control(manager, websocket, message: dict, *,
                                           connection_id: str, owns_voice, remember_preview=None) -> None:
    """Reply only to the requesting producer, never the display socket."""
    details = {"event": message.get("event"), "request_id": message.get("request_id"),
               "ok": False, "reason": "preview_owner_changed"}
    if owns_voice():
        try:
            details = await manager._handle_voice_identity_control(message, connection_id=connection_id)
        except asyncio.CancelledError:
            if asyncio.current_task().cancelling():
                raise
            details["reason"] = "voice_control_cancelled"
        except Exception:
            details["reason"] = "voice_control_failed"
    if not owns_voice():
        # A completed begin for a retired producer cannot leave a reservation
        # or disclose its capability to a replacement window.
        token = details.get("token")
        if token:
            from main_logic.voice_input.preview import preview_isolation_registry
            preview_isolation_registry.release(token)
        details = {"event": message.get("event"), "request_id": message.get("request_id"),
                   "ok": False, "reason": "preview_owner_changed"}
    elif remember_preview is not None and details.get("token"):
        # A disconnect can cancel the acknowledgement, or it can resume
        # after another preview was granted. Record the grant before sending.
        remember_preview(details["token"])
    try:
        await websocket.send_text(json.dumps(WsEventType.STATUS.frame(message=json.dumps({
            "code": "VOICE_IDENTITY_CONTROL_RESULT", "details": details}))))
    except Exception:
        if details.get("token"):
            from main_logic.voice_input.preview import preview_isolation_registry
            preview_isolation_registry.release(details["token"])


def _is_music_playback_state_message(message: dict) -> bool:
    """True when the sender is the window currently hosting the local player."""
    return message.get("action") == "music_playback_state"


def _stamp_user_input_ingress(message: dict) -> dict:
    """Stamp ordered input before fire-and-forget task dispatch."""
    input_type = message.get("input_type")
    if input_type in {"screen", "camera"}:
        # Screen/camera processing runs in independent tasks and may complete
        # validation out of order. This server-owned monotonic timestamp keeps
        # provider staging aligned with arrival order. Always overwrite an
        # untrusted JSON-supplied private timestamp at this boundary.
        return {
            **message,
            "_visual_input_ingress_time": time.monotonic(),
        }
    if (
        input_type not in _TEXT_SESSION_INPUT_TYPES
        and message.get("action") != "avatar_interaction"
    ):
        return message
    # This is a client trust boundary: never preserve a JSON-supplied private
    # timestamp. A future-dated value would suppress idle/proactive behavior.
    # Downstream internal dispatch preserves this server-owned stamp.
    return {
        **message,
        "_user_input_ingress_time": time.time(),
    }


def _apply_session_language_message(manager, message: dict) -> str | None:
    """Apply explicit, render-only, and explicit-clear language signals.

    ``render_language`` is ordinary per-request evidence and must not clear a
    durable preference.  Only the literal JSON boolean ``true`` on
    ``clear_language_preference`` authorizes that state transition.
    """
    user_language = message.get("language")
    has_explicit_language = (
        "language" in message
        and is_supported_language_code(user_language)
    )
    if "language" in message:
        manager.set_user_language(user_language)
        logger.info(f"收到用户语言设置: {user_language}")

    render_language = message.get("render_language")
    if is_supported_language_code(render_language):
        render_language = normalize_language_code(
            render_language,
            format="full",
        )
    else:
        render_language = None

    if (
        message.get("clear_language_preference") is True
        and not has_explicit_language
    ):
        clear_preference = getattr(
            manager,
            "clear_user_language_preference",
            None,
        )
        if callable(clear_preference):
            clear_preference(render_language)
    elif render_language:
        render_language_setter = getattr(manager, "set_render_language", None)
        if callable(render_language_setter):
            render_language_setter(render_language)

    return render_language


def _is_captioned_photo(message: dict) -> bool:
    """A screenshot or camera photo attached to a message, not a live share frame.

    Like a pasted image it can start an ordinary text session.
    """
    return (
        message.get("input_type") in {"screen", "camera"}
        and bool(message.get("request_id"))
        and message.get("live_share") is not True
        and message.get("input_kind") != "image_only"
    )


async def _decline_ordinary_input_for_theater(websocket, character_name: str, input_type: str) -> None:
    """Tell the client an ordinary text/image/avatar turn was dropped because a theater is running.

    Server-side backstop for the frontend guards: another window (the Electron
    Pet window, a concurrent ``/chat_full`` window) whose own theater runtime
    is inactive could otherwise start an ordinary turn mid-performance, mixing
    its TTS with the theater dialogue and writing to the hidden ordinary
    history. Theater requests use their own HTTP routes and never reach here.
    """
    logger.info("[%s] theater session active: declining ordinary %s input", character_name, input_type)
    try:
        await websocket.send_text(json.dumps(WsEventType.STATUS.frame(
            message=json.dumps({
                "code": "THEATER_SESSION_ACTIVE",
                "details": {"reason": "theater_session_active", "input_type": input_type},
            }),
        )))
    except Exception as exc:
        logger.debug("[%s] theater input decline notice failed: %s", character_name, exc)


# character_name -> in-flight task ending an ordinary voice session because PCM
# kept arriving mid-theater; the frames that follow in the same burst must not
# schedule a second teardown.
_theater_voice_end_tasks: dict[str, asyncio.Task] = {}


def _drop_ordinary_audio_for_theater(websocket, manager, character_name: str) -> None:
    """Drop one ordinary PCM frame while a theater runs, ending a live voice session once.

    Server-side backstop for the frontend theater voice guard: a microphone
    opened before the performance in another window (the Electron Pet floating
    mic) keeps streaming after the theater starts, and those frames would
    still produce ordinary turns and TTS interleaved with the theater lines.
    The frame is dropped before it claims the voice connection or counts as
    engagement. If an ordinary audio session is still live it is ended the
    same way other server-side terminations end it, so the recorder that holds
    the microphone tears it down and the user sees the theater voice notice.
    The theater never sends PCM over this socket, so its own path is untouched.
    """
    pending = _theater_voice_end_tasks.get(character_name)
    if pending is not None and not pending.done():
        return
    if getattr(manager, "is_active", False) is not True or getattr(manager, "input_mode", None) != "audio":
        return
    logger.info("[%s] theater session active: ending ordinary voice session still streaming audio", character_name)
    expected_session = getattr(manager, "session", None)

    async def _end() -> None:
        try:
            # The task runs after the frame handler returns, so the session may
            # have been ended or replaced meanwhile. session_ended_by_server is not
            # scoped to a session and would make the client drop whatever session
            # is current, so notify only while the one seen above is still the live
            # ordinary voice session; no await separates this check from the send.
            if (
                getattr(manager, "session", None) is not expected_session
                or getattr(manager, "is_active", False) is not True
                or getattr(manager, "input_mode", None) != "audio"
            ):
                logger.info("[%s] ordinary voice session changed before the theater teardown; leaving it", character_name)
            else:
                notify_session_ended = getattr(manager, "send_session_ended_by_server", None)
                if callable(notify_session_ended):
                    await notify_session_ended()
                if expected_session is None:
                    await manager.end_session(by_server=True)
                else:
                    await manager.end_session(by_server=True, expected_session=expected_session)
        except Exception as exc:
            logger.warning("[%s] ending ordinary voice for theater failed: %s", character_name, exc)
        await _decline_ordinary_input_for_theater(websocket, character_name, "audio")

    task = _fire_task(_end())
    _theater_voice_end_tasks[character_name] = task

    def _forget(done: asyncio.Task) -> None:
        if _theater_voice_end_tasks.get(character_name) is done:
            _theater_voice_end_tasks.pop(character_name, None)

    task.add_done_callback(_forget)


def _reserve_avatar_interaction_ingress(
    manager,
    message: dict,
    *,
    character_name: str,
) -> bool:
    """Keep defensive ingress failures inside the current WS message."""
    try:
        return bool(manager.note_avatar_interaction_ingress(message))
    except Exception as exc:
        logger.warning(
            "[%s] note_avatar_interaction_ingress failed: %s",
            character_name,
            exc,
        )
        return False


def _record_stream_engagement_ingress(
    manager,
    message: dict,
    *,
    character_name: str,
) -> bool:
    """Expose genuine one-shot text/image engagement before stream routing."""
    if message.get("input_type") not in _TEXT_SESSION_INPUT_TYPES:
        return False
    try:
        return bool(manager.note_stream_input_ingress(message))
    except Exception as exc:
        logger.warning(
            "[%s] text/image ingress engagement failed: %s",
            character_name,
            exc,
        )
        return False


def _schedule_greeting_task(character_name: str, kind: str, coro_factory) -> bool:
    """Start at most one greeting-like task per character at a time.

    All greeting sources share this gate: ordinary reconnect/switch greetings,
    first-appearance greetings, and cat-return greetings.  Passing a factory
    rather than a ready coroutine is important: a coalesced request must not
    construct an unawaited coroutine merely to discard it.
    """
    existing = _greeting_tasks.get(character_name)
    if existing is not None and not existing.done():
        logger.info(
            "[%s] %s greeting request coalesced: another greeting task is in flight",
            character_name,
            kind,
        )
        return False

    task = _fire_task(coro_factory())
    # Unit-test task shims can intentionally return None after closing the
    # coroutine.  Production _fire_task always returns asyncio.Task.
    if task is None:
        return True

    _greeting_tasks[character_name] = task

    def _clear_if_current(completed_task):
        if _greeting_tasks.get(character_name) is completed_task:
            _greeting_tasks.pop(character_name, None)

    task.add_done_callback(_clear_if_current)
    return True


def _normalize_cat_greeting_check(message: dict) -> tuple[float, str, bool, dict | None]:
    """Reduce one untrusted cat-greeting check to canonical inputs.

    The reported duration is retained for diagnostics only; the greeting gate
    uses the server-observed goodbye cycle. Only the summary's already-bounded
    ``episode`` enum may cross this router; all other summary fields are
    intentionally ignored.
    """
    payload = message if isinstance(message, dict) else {}

    raw_duration = payload.get("cat_duration_seconds")
    duration = 0.0
    if not isinstance(raw_duration, bool) and isinstance(raw_duration, (int, float)):
        try:
            candidate = float(raw_duration)
        except (OverflowError, TypeError, ValueError):
            candidate = 0.0
        if math.isfinite(candidate):
            duration = max(0.0, min(candidate, _CAT_GREETING_MAX_DURATION_SECONDS))

    raw_tier = payload.get("tier")
    tier = raw_tier.strip().lower() if isinstance(raw_tier, str) else ""
    if tier not in _CAT_GREETING_TIERS:
        tier = ""

    was_auto = payload.get("was_auto") is True
    episode = None
    summary = payload.get("cat_memory_summary")
    if isinstance(summary, dict):
        raw_episode = summary.get("episode")
        if isinstance(raw_episode, dict):
            kind = raw_episode.get("kind")
            if isinstance(kind, str) and kind in _CAT_GREETING_EPISODE_KINDS:
                has_highlight = "highlight" in raw_episode
                highlight = raw_episode.get("highlight")
                if kind == "rested":
                    if not has_highlight:
                        episode = {"kind": kind}
                elif not has_highlight:
                    episode = {"kind": kind}
                elif isinstance(highlight, str) and highlight in _CAT_GREETING_EPISODE_HIGHLIGHTS:
                    episode = {"kind": kind, "highlight": highlight}

    return duration, tier, was_auto, episode


async def _publish_agent_intent_restore_signal(character_name: str, *, new_session: bool = False) -> None:
    """Tell agent_server (via ZMQ) that a real client session is alive,
    so it can restore persisted agent runtime intent (analyzer_enabled +
    5 sub flags). Agent-side once-flag means duplicate signals are cheap.
    Failures (e.g. agent_server not up yet) are swallowed silently —
    the next greeting_check will retry, and the user-facing UI doesn't
    depend on this restore succeeding.

    ``new_session`` is True only for a genuine new greeting (character switch or
    a real gap, NOT a refresh/reconnect within the 15s window). agent_server uses
    it to reset the per-session proactive-analyze budget, so a refresh can't farm
    a fresh budget mid-conversation."""
    try:
        from main_logic.agent_event_bus import publish_session_event
        await publish_session_event({
            "event_type": "agent_intent_restore_signal",
            "lanlan_name": character_name,
            "new_session": bool(new_session),
        })
    except Exception as exc:
        logger.debug("[Greeting] agent intent restore signal publish failed: %s", exc)


# Per-character WebSocket disconnection epoch distinguishes first connections from refresh/reconnect.
_ws_disconnect_time: dict[str, float] = {}
# Per-character active WebSocket counts include concurrent Pet and /chat_full windows. greeting_check uses
# them to identify genuinely new sessions: opening another window must not reset proactive budgets,
# allowing refresh/multiwindow farming. Increment/decrement within one loop has no await and is naturally atomic.
_ws_active_count: dict[str, int] = {}
# Per-character registry of the socket that last claimed the manager-wide
# voice connection identity: character_name -> (session uuid, websocket). Used
# at disconnect time so a departing current socket can hand the global
# identity (and the manager websocket) back to a still-open recording socket
# instead of tearing the shared session down under it. The owning socket
# removes its own entry in its finally block, so an entry can never outlive
# its socket; entries are additionally validated against the manager's
# _voice_lease_connection_id before any handover.
_voice_connection_sockets: dict[str, tuple[uuid.UUID, WebSocket]] = {}

# ---- Telemetry helpers ----

# Dimension-field safety: frontend input is untrusted; block:
# - High-cardinality dimensions, such as message content, polluting instrument counter maps.
# - Overlong keys/values wasting reporting bandwidth.
# 32-byte keys / 64-byte values suffice for reasonable enum labels. Truncate rather than discard excess,
# preserving prefixes for diagnostic slicing and identifying repeated bad dimensions' sources.
_TELEM_MAX_DIMS = 8
_TELEM_KEY_MAX = 32
_TELEM_VAL_MAX = 64
_TELEM_NAME_MAX = 64
# Event-field values allow 128 bytes versus 64 for counter dimensions, supporting hashes / short
# stack signatures in events without entering counter maps. Field count still obeys
# _TELEM_MAX_DIMS=8; events must not carry high-cardinality payloads either.
_TELEM_EVENT_VAL_MAX = 128


def _sanitize_dims(d, value_max: int) -> dict:
    """Filter the dims dict from the frontend into a form safe for instrument.

    Drops: non-dict input / non-string keys / values not (str/int/float/bool) / excess keys.
    Truncates: over-long string values.
    """
    out: dict = {}
    if not isinstance(d, dict):
        return out
    for k, v in d.items():
        if len(out) >= _TELEM_MAX_DIMS:
            break
        if not isinstance(k, str) or len(k) == 0 or len(k) > _TELEM_KEY_MAX:
            continue
        if isinstance(v, bool):
            out[k] = v
        elif isinstance(v, (int, float)):
            out[k] = v
        elif isinstance(v, str):
            out[k] = v[:value_max]
        # Discard other types: list / dict / None.
    return out


def _handle_ws_telemetry(message: dict, *, character_name: str) -> None:
    """Forward frontend WS telemetry messages to utils.instrument.

    The ``character_name`` parameter is kept only for logging / context and is **not**
    written as a telemetry dim — it is a user-defined character name; putting it
    in a dim would leak raw user strings into the telemetry DB and explode
    metric_key cardinality. If a character dimension is needed, the business side
    should define a bounded enum (e.g. is_default / character_class) and pass it
    explicitly as a dim.
    """
    try:
        kind = message.get("kind")
        name = message.get("name")
        if not isinstance(name, str) or not name:
            return
        name = name[:_TELEM_NAME_MAX]

        from utils.instrument import counter as _c, histogram as _h, event as _e

        # Frontend input is untrusted: Python JSON accepts NaN/Infinity tokens,
        # so reject nonfinite values here. Otherwise NaN poisons client in-memory counters
        # (nan+n=nan), and storage's isfinite guard silently drops the counter's
        # entire reporting window (Codex). Symmetric with storage validation.
        if kind == "counter":
            dims = _sanitize_dims(message.get("dims"), _TELEM_VAL_MAX)
            val = message.get("value", 1)
            if isinstance(val, bool) or not isinstance(val, (int, float)):
                val = 1  # Missing/nonnumeric values default to +1 because the event occurred.
            elif not math.isfinite(val):
                return  # Reject entire NaN/Inf entries without contaminating counters.
            elif isinstance(val, float):
                # Counters are integers; storage accepts integer-valued numbers (4.0 yes, 1.5 no).
                # Unguarded fractional floats aggregate in memory then silently lose the whole
                # window on upload (CodeRabbit). Normalize integral floats to int.
                if not val.is_integer():
                    return
                val = int(val)
            _c(name, val, **dims)
        elif kind == "histogram":
            val = message.get("value")
            if (not isinstance(val, (int, float)) or isinstance(val, bool)
                    or not math.isfinite(val)):
                return
            dims = _sanitize_dims(message.get("dims"), _TELEM_VAL_MAX)
            _h(name, val, **dims)
        elif kind == "event":
            fields = _sanitize_dims(message.get("fields"), _TELEM_EVENT_VAL_MAX)
            _e(name, **fields)
        # Silently discard other kinds.
    except Exception as e:
        logger.debug(f"WS telemetry handler error (non-critical): {e}")


@router.websocket("/ws/companion/visible")
async def visible_captions(websocket: WebSocket):
    from .browser_viewing import browser_host

    await browser_host.serve(websocket)


def _voice_owner_ref(manager):
    """Retain the recorder's cleanup target only for the duration of its grant."""
    try:
        return weakref.ref(manager)
    except TypeError:
        # Lightweight hosts without a weakref slot still support the lease API.
        return lambda: manager


@router.websocket("/ws/{lanlan_name}")
async def websocket_endpoint(websocket: WebSocket, lanlan_name: str):
    # Everything this connection renders, or starts as a task, is about this character.
    set_prompt_character(lanlan_name)
    _config_manager = get_config_manager()
    session_manager = get_session_manager()
    voice_control_tasks = set()
    voice_retirements = set()
    voice_input_claimed = False
    fixed_voice_owner = None
    await websocket.accept()
    # Telemetry: WebSocket connection count, without lanlan_name dimensions. Users control character names
    # through characters_router new_name; dimensions would leak raw strings to
    # remote telemetry databases and explode metric-key cardinality by
    # user count x character count. Knowing which character opened adds little D2-D7 retention insight,
    # not enough for either risk. Add explicit bounded-enum business dimensions if needed.
    try:
        from utils.instrument import counter as _instr_counter
        _instr_counter("ws_connect")
    except Exception:
        # Telemetry failures never block WebSocket business paths: losing one count is orders of magnitude less severe
        # than preventing connection. Import failures mainly arise from incomplete packaged utils.
        pass
    _ws_connect_ts = time.time()

    pinned = window.pin(websocket) is not None
    # Missing fixed roles are resolved by UID on the client, never redirected
    # to the default. Ordinary windows keep the existing switch notification.
    if lanlan_name not in session_manager:
        if pinned:
            await websocket.close(code=window.CHANGED)
            return
        logger.warning(f"❌ 角色 {lanlan_name} 不存在，当前可用角色: {list(session_manager.keys())}")
        if session_manager:
            try:
                from .characters_router.crud import current_catgirl_switch_snapshot
                current_catgirl, switch_revision = await current_catgirl_switch_snapshot(_config_manager)
                if current_catgirl in session_manager:
                    # Redirect only to the committed role, never an arbitrary live session.
                    await websocket.send_text(json.dumps(WsEventType.CATGIRL_SWITCHED.frame(
                        new_catgirl=current_catgirl,
                        old_catgirl=lanlan_name, switch_revision=switch_revision,
                    )))
                    logger.info(f"已通知前端切换到正确的角色: {current_catgirl}")
                    # Briefly allow client message handling so onclose cannot precede onmessage.
                    await asyncio.sleep(0.5)
            except Exception as e:
                logger.warning(f"通知前端失败: {e}")
        await websocket.close()
        return
    
    this_session_id = uuid.uuid4()
    # A socket can close between the image and caption. Once the caption
    # arrives, Core or the pairing guide owns cleanup, even after handover.
    awaiting_caption: dict[str, object] = {}

    def _discard_diverted_caption(message: dict) -> None:
        # A rejected or externally handled text will never reach the ordinary
        # pairing step. Never trust a client-supplied internal attachment key.
        if not awaiting_caption or message.get("action") != "stream_data" or message.get("input_type") != "text":
            return
        rid = message.get("request_id")
        if rid:
            key = f"{this_session_id}:{rid}"
            receipt = awaiting_caption.pop(key, None)
            if receipt is not None:
                mgr.discard_text_attachments(key, receipt=receipt)

    def _depart_studio() -> None:
        owner = getattr(session_manager.get(lanlan_name), "_role_runtime", None)
        studio = owner and owner.component("life_surface")
        if studio:
            studio.depart(websocket)

    def _depart_viewing() -> None:
        # A natural invitation can exist before the optional viewer is loaded.
        # Withdraw only this window's invitation, never its successor's.
        manager = session_manager.get(lanlan_name)
        owner = getattr(manager, "_role_runtime", None)
        view = owner and owner.component("viewing")
        if view and view.invitation and view.invitation.controller is websocket:
            view.withdraw_invitation()

        # The extension can have opened the viewer on a different connection.
        # Ordinary chat teardown must not import or construct that host.
        host = getattr(sys.modules.get(f"{__package__}.browser_viewing"), "browser_host", None)
        if host is not None:
            host.depart(websocket)

    waiting_start = None
    waiting_request_id = None
    waiting_handoff = False
    capture_handoff = None
    # Set once voice was over before this window could capture.
    capture_refused = False
    # The start this request joined instead of creating. Once its recorder is
    # gone, nobody else can clean it up, so a failure here may.
    joined_start = None

    def _voice_is_duplex(manager):
        """Waiting, handoff and scoped cleanup are Duplex rules. Ordinary voice has none."""
        operation = getattr(manager, "_start_operation", None)
        if operation is not None and not operation.finished.is_set():
            # The installed session may be the one that this start replaces.
            return operation.uses_duplex
        return (
            getattr(getattr(manager, "session", None), "_is_gemini_duplex", False) is True
            or getattr(operation, "uses_duplex", False) is True
        )

    async def _take_capture_handoff():
        """Consume the offer when this window captures. False if voice is already over.

        An offer can go stale while the browser opens the device: the recorder
        leaves, or the connection renews. The ordinary claim rules decide from
        there. A refusal lasts until this window starts voice again, so the
        frames it already sent cannot claim the microphone.
        """
        nonlocal capture_handoff, joined_start, capture_refused
        if capture_refused:
            return False
        offered, capture_handoff = capture_handoff, None
        if offered is None:
            return True
        # What a completed handoff owes the session when a later step fails
        # is still undecided. Leave that as it is.
        joined_start = None
        manager = session_manager[lanlan_name]
        if (
            (getattr(manager, "_starting_session_count", 0) > 0
             and (getattr(manager, "_starting_input_mode", None) or "audio") == "audio")
            or (manager.is_active and manager.session is not None and manager.input_mode == "audio")
        ):
            return True
        # The recorder stopped voice meanwhile. This page still believes it records.
        capture_refused = True
        await websocket.send_text(json.dumps(WsEventType.SESSION_ENDED_BY_SERVER.frame(input_mode="audio")))
        return False

    def _cancel_waiting_start():
        nonlocal waiting_start, waiting_request_id, waiting_handoff
        task, waiting_start = waiting_start, None
        waiting_request_id = None
        waiting_handoff = False
        if task is not None and not task.done():
            task.cancel()

    def _waiting_socket_current(manager):
        return (
            waiting_start is asyncio.current_task()
            and session_manager.get(lanlan_name) is manager
            and session_id.get(lanlan_name) == this_session_id
            and not getattr(manager, "_reload_pending", False)
            and not _terminals.is_readonly(_terminal)
            and not _terminals.input_blocked(_terminal)
        )

    async def _can_join_voice_start(manager, operation, request_id):
        """Silence a departed requester, but settle a live one's request."""
        if not _waiting_socket_current(manager):
            return False
        same_start = manager._start_operation is operation and operation.valid
        if same_start and operation.native_audio_only is not None:
            if not operation.finished.is_set() and manager._starting_session_count > 0:
                return True
            # A successful start remains joinable. A renewal can replace its
            # connection without changing the most recent start operation.
            if manager.session is not None and manager.is_active:
                record = manager._connection_record(manager.session)
                if record is not None and record.operation is operation and not record.retired:
                    if not operation.native_audio_only or manager._asr_route_mode == "native":
                        return True

        from main_logic.core.asr_pipeline import reject_duplicate_voice_start

        await reject_duplicate_voice_start(websocket, request_id, incompatible=False)
        return False

    async def _resume_voice_start(message, manager, operation, request_id, deadline):
        from main_logic.core.asr_pipeline import duplex_asr_conflict, reject_duplicate_voice_start
        from main_logic.core.session_start_guard import duplicate_response_deadline

        respond_by = duplicate_response_deadline(deadline, request_id)
        try:
            async with asyncio.timeout_at(respond_by):
                await operation.voice_target_ready.wait()
                if not await _can_join_voice_start(manager, operation, request_id):
                    return
                if operation.native_audio_only:
                    raw = message.get("independent_asr_enabled")
                    conflict = await duplex_asr_conflict(manager, raw if isinstance(raw, bool) else None)
                    if not await _can_join_voice_start(manager, operation, request_id):
                        return
                    if conflict:
                        await reject_duplicate_voice_start(websocket, request_id, incompatible=True)
                        return

                # Taking the recorder invalidates the previous owner's ASR
                # work. Let that owner finish before moving the lease, using
                # the *requester's* budget. A cancelled waiter owns nothing.
                recorder = getattr(manager, "_voice_lease_connection_id", None)
                if operation.native_audio_only or (recorder and not _owns_voice_connection()):
                    await operation.finished.wait()
        except TimeoutError:
            if _waiting_socket_current(manager):
                await reject_duplicate_voice_start(websocket, request_id, incompatible=False)
            return
        if await _can_join_voice_start(manager, operation, request_id):
            await _dispatch_start(message, manager, request_id, pending=operation, deadline=deadline)

    def _waiting_start_done(task):
        nonlocal waiting_start, waiting_request_id, waiting_handoff
        voice_control_tasks.discard(task)
        if waiting_start is task:
            waiting_start = waiting_request_id = None
            waiting_handoff = False
        if not task.cancelled() and task.exception() is not None:
            logger.warning("Deferred voice start stopped (%s)", type(task.exception()).__name__)

    def _detach_voice_registration(routed):
        """Drop only this socket's registration and preserve its actual recorder."""
        nonlocal voice_input_claimed, fixed_voice_owner
        recorder = fixed_voice_owner() if fixed_voice_owner is not None else routed
        voice_input_claimed = False
        fixed_voice_owner = None
        registration = _voice_connection_sockets.get(lanlan_name)
        departed = registration is not None and registration[0] == this_session_id
        if departed:
            _voice_connection_sockets.pop(lanlan_name, None)
            if getattr(recorder, "_voice_lease_connection_id", None) == str(this_session_id):
                clear = getattr(recorder, "_clear_voice_input_websocket", None)
                if callable(clear):
                    clear()
        return recorder, departed

    async def _revoke_voice_lease(manager):
        connection = str(this_session_id)
        revoke = getattr(manager, "_revoke_voice_input_connection", None)
        if not callable(revoke) or getattr(manager, "_voice_lease_connection_id", connection) != connection:
            return False
        try:
            return await revoke(connection)
        except Exception as exc:
            logger.warning("[%s] voice lease revoke failed: %s", lanlan_name, exc)
            return False

    async def _release_voice_bindings(recorder, routed):
        try:
            return await _revoke_voice_lease(recorder)
        finally:
            # A rebuild can inherit the same connection. Check its lease
            # after the old recorder yields, even when its cleanup is cancelled.
            if routed is not recorder and getattr(routed, "_voice_lease_connection_id", None) == str(this_session_id):
                await _revoke_voice_lease(routed)

    async def _settle_voice_tasks(*tasks):
        if tasks:
            from utils.asyncio_retirement import await_retirement
            await await_retirement(asyncio.gather(*tasks, return_exceptions=True))

    async def _on_terminal_demoted() -> None:
        # This socket just handed input control to another terminal: drop the
        # registrations that route microphone control and capture requests to
        # it, the same way a disconnect would.
        #
        # It also counts as never having engaged voice again. Its microphone
        # lease is revoked below (or already belongs to another socket), and
        # each page numbers its lease messages on its own. If this socket got
        # control back still marked as engaged, its passive snapshot would be
        # applied to a lease it does not hold and raise the generation past
        # what the next controller has counted to: that controller's controls
        # would then be rejected as stale until its page reloads. Starting
        # voice again claims the lease anew.
        nonlocal capture_handoff, joined_start
        capture_handoff = joined_start = None
        _cancel_waiting_start()
        demoted_manager = session_manager.get(lanlan_name)
        recorder, _ = _detach_voice_registration(demoted_manager)
        # The page stops its screen share once it is read-only, but that
        # screen_share_stopped is then a read-only frame and dropped: stop it
        # here, so frames it sent before do not reach the next controller's
        # session. Later frames and attached screenshots are kept. Done before
        # the first await below: the next controller is told its role once
        # this callback yields, and its own frames must come after this point.
        _depart_studio()
        _depart_viewing()
        stop_share = getattr(demoted_manager, "handle_screen_share_stopped", None)
        if callable(stop_share):
            try:
                stop_share()
            except Exception as exc:  # noqa: BLE001
                logger.debug("[%s] screen share stop on demotion failed: %s", lanlan_name, exc)
        # Before the first await too: a window capture asked meanwhile must not
        # pick this socket, which can no longer answer it.
        try:
            from utils.capture_bridge import unmark_capture_client
            unmark_capture_client(lanlan_name, expected_websocket=websocket)
        except Exception as exc:  # noqa: BLE001
            logger.debug("[capture_bridge] unmark on demotion failed: %s", exc)
        try:
            await _release_voice_bindings(recorder, demoted_manager)
        finally:
            await _settle_voice_tasks(*voice_retirements)

    async def _sync_action_state(manager) -> None:
        from config.session_settings import role_runtime_enabled

        if manager is not None and role_runtime_enabled():
            from main_logic.role_runtime.install_work import send_action_state

            await send_action_state(manager, websocket)

    async def _on_terminal_promoted() -> None:
        # This read-only socket just took input control. Agent results that
        # waited for a connection are delivered on accept, which a read-only
        # socket skipped: deliver them now. Looked up again because saving
        # settings rebuilds the manager.
        if lanlan_name not in session_manager:
            return
        promoted_mgr = session_manager[lanlan_name]
        if promoted_mgr.pending_agent_callbacks:
            logger.info(f"[{lanlan_name}] read-only terminal took control: "
                        f"{len(promoted_mgr.pending_agent_callbacks)} pending callbacks, scheduling delivery")
            _fire_task(promoted_mgr.trigger_agent_callbacks())
        # Promotion can end a reload without another accept. Recheck elapsed
        # pauses and re-arm any remaining wake on the newly bound socket.
        if promoted_mgr.websocket is websocket:
            await _sync_action_state(promoted_mgr)

    def _admit():
        terminal = _terminals.admit(
            lanlan_name,
            websocket,
            this_session_id,
            session_id_map=session_id,
            session_manager=session_manager,
            on_demoted=_on_terminal_demoted,
            on_promoted=_on_terminal_promoted,
        )
        if not _terminals.is_readonly(terminal):
            session_id[lanlan_name] = this_session_id
        return terminal

    # Ordinary reconnects retain their place in an ongoing handover, even
    # when the switch itself is already waiting on the manager lock.
    async with _lock:
        session_id = get_session_id()
        _terminal = None if pinned else _admit()

    # Fixed windows wait for the final manager before admission. Even a
    # transient grant by page ID could supersede another character's page.
    try:
        while True:
            candidate = session_manager.get(lanlan_name)
            ws_lock = getattr(candidate, "websocket_lock", None)
            async with (ws_lock or nullcontext()), _lock:
                mgr = session_manager.get(lanlan_name)
                if getattr(mgr, "websocket_lock", None) is not ws_lock:
                    continue
                if mgr is None or not window.matches(websocket, lanlan_name, mgr):
                    if session_id.get(lanlan_name) == this_session_id:
                        session_id.pop(lanlan_name, None)
                    mgr = None
                    break
                if _terminal is None:
                    _terminal = _admit()
                if session_id.get(lanlan_name) == this_session_id:
                    if getattr(mgr, "_reload_pending", False):
                        mgr._reload_pending = False
                    mgr.websocket = websocket
                break
        if mgr is None:
            _terminals.depart(_terminal)
            await websocket.close(code=window.CHANGED if pinned else 1000)
            return

        # The roster needs the shared map. Restrict only this connection's
        # lookups, including cleanup and actions resumed after an await.
        if pinned:
            session_manager = window.FixedSessions(session_manager, lanlan_name, websocket)
        _terminal_readonly = _terminals.is_readonly(_terminal)
        logger.info(f"⭐ WebSocket accepted: {websocket.client}, new session id: {this_session_id}, lanlan_name: {lanlan_name}"
                    + (" (read-only terminal)" if _terminal_readonly else ""))
        if not _terminal_readonly:
            logger.info(f"✅ 已设置 {lanlan_name} 的WebSocket连接")
        await _show_waiting_enable_card(websocket, lanlan_name)
        await _sync_action_state(mgr)
    except BaseException:
        # Not yet inside the try/finally below (the accept was cancelled or
        # failed): take this socket off the roster here, or a dead controller
        # would keep the next page read-only.
        _terminals.depart(_terminal)
        raise

    # Engagement-deferred voice-input claim. Claiming the manager-wide voice
    # connection identity at accept time would let a second socket for the
    # same character (the separate chat window, or a reconnect overlap) kill
    # an ongoing recording merely by opening: _begin_voice_input_connection
    # resets the lease owner to "none", drops queued PCM and suppresses
    # ingress. Instead the identity is claimed only when THIS socket first
    # engages voice input (voice_input_control — incl. the lease_sync the
    # frontend force-sends on open, unless it is stamped engaged: false as
    # a passive idle snapshot —, an audio-mode start_session, or audio
    # stream_data / a binary PCM frame). Until then the previous voice
    # socket's session continues undisturbed. Once a newer socket engages,
    # the takeover semantics are unchanged: newest engaging connection wins
    # and the superseded socket is closed on its next message by the
    # session-id check below. The two identities are deliberately separate:
    # the global session_id is the NON-VOICE identity (text sessions, UI
    # actions — newest socket always wins those), while voice-path messages
    # are gated against the voice connection identity, so a socket that lost
    # session_id but still holds the voice claim keeps its recording alive.
    def _claim_voice_input_connection() -> None:
        nonlocal voice_input_claimed, fixed_voice_owner
        voice_mgr = session_manager[lanlan_name]
        connection_id = str(this_session_id)
        has_manager_lease_identity = hasattr(
            voice_mgr,
            "_voice_lease_connection_id",
        )
        manager_lease_connection_id = getattr(
            voice_mgr,
            "_voice_lease_connection_id",
            None,
        )
        # ``voice_input_claimed`` means this socket engaged voice at least once;
        # it does not guarantee the manager still binds the lease to it. A text
        # session deliberately fail-closes the microphone route and vacates the
        # manager lease while keeping this WebSocket alive. The next audio
        # start on the same socket must therefore re-claim. Otherwise legacy
        # authorization rejects before start_session is dispatched, leaving the
        # frontend with no session_started/session_failed until its 15 s timeout.
        #
        # The global session-id guard above still prevents a superseded socket
        # from reaching this path and stealing voice back from a newer window.
        # Managers without the lease-identity field keep the historical
        # claim-once behavior used by lightweight integrations and test doubles.
        if voice_input_claimed and (
            not has_manager_lease_identity
            or manager_lease_connection_id == connection_id
        ):
            return
        voice_input_claimed = True
        begin_voice_input = getattr(
            voice_mgr,
            "_begin_voice_input_connection",
            None,
        )
        if callable(begin_voice_input):
            begin_voice_input(connection_id)
            if pinned:
                # FixedSessions deliberately hides the manager after a UID
                # mismatch. Only the original lease holder can release its turn.
                previous = fixed_voice_owner() if fixed_voice_owner is not None else None
                if previous is not None and previous is not voice_mgr:
                    # This page engaged voice again after a same-role rebuild.
                    # Retire its prior lease without delaying the new input.
                    task = _fire_task(_revoke_voice_lease(previous))
                    voice_retirements.add(task)
                    task.add_done_callback(voice_retirements.discard)
                fixed_voice_owner = _voice_owner_ref(voice_mgr)
            _voice_connection_sockets[lanlan_name] = (this_session_id, websocket)
            # Hand the socket to the manager too. mgr.websocket is reassigned
            # to every newly accepted socket, so it is the DISPLAY plane; the
            # microphone control plane (lifecycle/blocked/lease-resync notices,
            # and a text session_started) has to follow the lease instead, or a
            # recorder superseded by a newer chat window never hears that its
            # route died and keeps the hardware mic open.
            set_voice_ws = getattr(
                voice_mgr,
                "_set_voice_input_websocket",
                None,
            )
            if callable(set_voice_ws):
                set_voice_ws(connection_id, websocket)

    def _owns_voice_connection() -> bool:
        """True while this socket still holds the manager voice identity.

        Requires both that THIS socket engaged voice input and that no newer
        socket has re-claimed the identity since (a takeover moves
        _voice_lease_connection_id, immediately failing this check).
        Managers without the MicLease mixin never grant ownership.
        """
        if not voice_input_claimed:
            return False
        lease_connection_id = getattr(
            session_manager.get(lanlan_name),
            "_voice_lease_connection_id",
            None,
        )
        return lease_connection_id == str(this_session_id)

    def _voice_identity_vacated() -> bool:
        """True when this socket held voice and the lease is now unowned.

        Distinct from losing the identity to a NEWER claim, where
        newest-wins and closing this socket is the intended behaviour: here
        the lease id is empty because the backend revoked it on purpose.
        """
        if not voice_input_claimed:
            return False
        lease_connection_id = getattr(
            session_manager[lanlan_name],
            "_voice_lease_connection_id",
            None,
        )
        return lease_connection_id == ""

    preview_token = None

    def _remember_preview(token):
        nonlocal preview_token
        preview_token = token

    async def _start_voice_identity_control(manager, message):
        task = _fire_task(_dispatch_voice_identity_control(
            manager, websocket, message, connection_id=str(this_session_id),
            owns_voice=_owns_voice_connection, remember_preview=_remember_preview,
        ))
        voice_control_tasks.add(task)
        task.add_done_callback(voice_control_tasks.discard)
        await asyncio.sleep(0)  # Install the PCM fence before the next buffered frame.

    async def _dispatch_voice_message_while_superseded(message: dict) -> None:
        """Dispatch one voice-path message for the superseded voice socket.

        Deliberately narrower than the main dispatch loop: no engagement
        claim, no ingress stamping, no avatar-position writes and no manager
        state that belongs to the newer session_id owner — only MicLease
        control, PCM, and the recorder's own stop keep flowing.

        The stop is the one global write here, and deliberately so: the live
        session is the audio session THIS socket's microphone feeds, so ending
        it on the owner's stop is exactly the non-superseded behaviour. A
        newer socket that started its own text session would have revoked this
        lease, which routes the same message to the vacated-identity drop
        instead of here — but NOT promptly enough to rely on alone; see the
        input_mode fence below.
        """
        voice_mgr = session_manager[lanlan_name]
        if message.get("action") == "voice_identity_control":
            await _start_voice_identity_control(voice_mgr, message)
            return
        if message.get("action") == "pause_session":
            # Codex P2. Lease ownership alone does not prove the live session is
            # still ours. A newer socket's text start installs ``self.session``
            # (lifecycle.py start_session) well BEFORE
            # _start_independent_asr_if_enabled revokes this lease, so a pause
            # arriving inside that window still satisfies
            # _owns_voice_connection() and would fire an UNGATED end_session()
            # against the text session that was just installed — the exact
            # CHARACTER_LEFT teardown 7b56afa9 removed from the frontend.
            #
            # ``input_mode`` is the signal that moves early enough to close it:
            # start_session sets it in its first prepare phase, ahead of both
            # the session install and the revoke. Refusing to CALL end_session
            # matters more than any argument to it -- the call bumps
            # _user_session_abandon_epoch before its own stale-session guard
            # runs, and that bump alone can make an in-flight cross-mode restart
            # consider itself abandoned.
            #
            # Cost of the fence when it misfires (a text start that set the mode
            # and then failed): this recorder's audio session lingers to its
            # silence timeout instead of ending now. Strictly better than
            # tearing down a session that is not ours.
            if str(getattr(voice_mgr, "input_mode", "audio") or "audio").lower() != "audio":
                logger.info(
                    "[%s] superseded recorder pause dropped: the live session is no longer audio",
                    lanlan_name,
                )
                return
            logger.info(
                "[%s] superseded recorder requested pause_session; ending its audio session",
                lanlan_name,
            )
            voice_mgr.active_session_is_idle = True
            # expected_session pins the identity for the gap between this check
            # and the fired task actually running. getattr-guarded like the rest
            # of this helper: narrow manager doubles do not carry every field.
            voice_mgr.request_end_session(
                expected_session=getattr(voice_mgr, "session", None)
            )
            return
        if message.get("action") == "voice_input_control":
            handle_voice_input_control = getattr(
                voice_mgr,
                "_handle_voice_input_control",
                None,
            )
            if not callable(handle_voice_input_control):
                return
            control_applied = await handle_voice_input_control(
                message.get("event", ""),
                message.get("lease_generation", -1),
                owner=message.get("owner"),
                hard_muted=message.get("hard_muted"),
                focus_suppressed=message.get("focus_suppressed"),
            )
            if not control_applied:
                # manager.send_status targets manager.websocket, which the
                # newer socket now owns; the rejection belongs to THIS
                # socket, so send the same status envelope directly.
                # Best-effort like send_status.
                try:
                    await websocket.send_text(
                        json.dumps(
                            WsEventType.STATUS.frame(
                                message=json.dumps(
                                    {
                                        "code": "VOICE_INPUT_CONTROL_REJECTED",
                                        "details": {
                                            "reason": "invalid_or_stale_control"
                                        },
                                    }
                                ),
                            )
                        )
                    )
                except Exception:
                    pass
            return
        if await route_external_microphone_audio(lanlan_name):
            return
        await voice_mgr.stream_data(message)

    async def _dispatch_start(message, current_mgr, request_id, *, pending=None, deadline=None):
        """Keep ordinary starts in wire order. Recheck a delayed start after each handoff."""
        input_type = message.get("input_type", "audio")
        raw_handshake_override = message.get("independent_asr_enabled")
        current_mgr.active_session_is_idle = False
        current_mgr.set_goodbye_silent(False, "start_session")
        request_handshake_override = (
            raw_handshake_override
            if isinstance(raw_handshake_override, bool)
            else None
        )
        raw_optimization_override = message.get(
            "voice_input_resource_optimization_enabled"
        )
        request_optimization_override = (
            raw_optimization_override
            if isinstance(raw_optimization_override, bool)
            else None
        )
        # Absent -> None (persisted setting decides); malformed -> "auto".
        request_provider_preference_override = (
            normalize_independent_asr_provider_preference_handshake(
                message.get("independent_asr_provider_preference")
            )
        )
        # Handshake: the frontend rides its authoritative independent-ASR
        # toggle along on every start_session so the route decision cannot
        # use a stale persisted value (settings POST failed or still in
        # flight). Forward the raw field on every start_session — the
        # setter strictly type-checks (bool only) and an absent or
        # malformed field clears the override, keeping older frontends on
        # the persisted-setting behavior.
        handshake_setter = getattr(
            session_manager[lanlan_name],
            "set_independent_asr_handshake",
            None,
        )
        if callable(handshake_setter):
            handshake_setter(message.get("independent_asr_enabled"))
        optimization_handshake_setter = getattr(
            session_manager[lanlan_name],
            "set_voice_input_resource_optimization_handshake",
            None,
        )
        if callable(optimization_handshake_setter):
            optimization_handshake_setter(
                message.get("voice_input_resource_optimization_enabled")
            )
        provider_preference_handshake_setter = getattr(
            session_manager[lanlan_name],
            "set_independent_asr_provider_preference_handshake",
            None,
        )
        if callable(provider_preference_handshake_setter):
            provider_preference_handshake_setter(
                message.get("independent_asr_provider_preference")
            )

        recorder = getattr(current_mgr, "_voice_lease_connection_id", None)
        # A second window has to hear session_started before it can open
        # its device. Keep the existing recorder live until that happens.
        handoff = bool(
            pending is not None and pending.native_audio_only is True
            and request_id and recorder and not _owns_voice_connection()
            and getattr(current_mgr, "_asr_route_mode", None) == "native"
        )

        async def capture_ready():
            nonlocal capture_handoff
            from main_logic.core.asr_pipeline import reject_duplicate_voice_start
            from main_logic.core.session_records import SessionIdentity, VoiceHandoff
            from main_logic.core.session_start_guard import duplicate_response_deadline

            offer = VoiceHandoff(request_id, pending, SessionIdentity.capture(current_mgr), recorder)
            if not offer.current(current_mgr):
                # The recorder can leave during admission. Answer now, or the
                # window spins until its own start timeout.
                if _waiting_socket_current(current_mgr):
                    await reject_duplicate_voice_start(websocket, request_id, incompatible=False)
                return
            payload = WsEventType.SESSION_STARTED.frame(
                input_mode="audio", request_id=request_id,
                microphone_route=current_mgr._asr_route_mode,
                **({"duplex_handoff": True} if pending.native_audio_only is True else {}),
            )
            # A cancelled or failed write never gives this socket cleanup
            # rights. Capture setup only begins after receiving this reply.
            async with asyncio.timeout_at(duplicate_response_deadline(deadline, request_id)):
                await websocket.send_text(json.dumps(payload))
            if _waiting_socket_current(current_mgr):
                capture_handoff = offer

        async def dispatch(mode):
            options = dict(
                request_id=request_id,
                handshake_override=request_handshake_override,
                resource_optimization_override=request_optimization_override,
                provider_preference_override=request_provider_preference_override,
            )
            if pending is not None:
                await current_mgr.session_start_guard_coordinator.acknowledge_duplicate(
                    websocket, mode, inflight_operation=pending, deadline=deadline,
                    check_request=lambda: _can_join_voice_start(current_mgr, pending, request_id),
                    duplex_prechecked=pending.native_audio_only is True,
                    on_handoff_ready=capture_ready if handoff else None,
                    **options,
                )
                return
            _fire_task(session_manager[lanlan_name].start_session(
                websocket, message.get("new_session", False), mode,
                user_initiated=True, **options,
            ))

        if input_type in _SESSION_INPUT_TYPES:
            # The owning route decides this start (re-asked if it is
            # replaced while deciding); a decline, or no route, falls
            # through to the ordinary session path.
            entry = {"input_type": input_type, "request_id": request_id}
            if pending is None:
                claim, external_route = await route_external_start_session(lanlan_name, entry)
            else:
                from main_logic.core.asr_pipeline import reject_duplicate_voice_start
                from main_logic.core.session_start_guard import duplicate_response_deadline

                respond_by = duplicate_response_deadline(deadline, request_id)
                loop = asyncio.get_running_loop()
                if loop.time() >= respond_by:
                    await reject_duplicate_voice_start(websocket, request_id, incompatible=False)
                    return
                try:
                    async with asyncio.timeout_at(respond_by):
                        claim, external_route = await route_external_start_session(lanlan_name, entry)
                except TimeoutError:
                    if _waiting_socket_current(current_mgr):
                        await reject_duplicate_voice_start(websocket, request_id, incompatible=False)
                    return
                if claim is not RouteClaim.CLAIMED:
                    if not await _can_join_voice_start(current_mgr, pending, request_id):
                        return
                    if loop.time() >= respond_by or (
                        handoff and current_mgr._voice_lease_connection_id != recorder
                    ):
                        await reject_duplicate_voice_start(websocket, request_id, incompatible=False)
                        return
            if claim is RouteClaim.CLAIMED:
                return
            if session_id.get(lanlan_name) != this_session_id:
                # A newer window took the session while the route
                # decided; this socket must not start one. Its next
                # message hits the ownership check above and closes.
                logger.info("[%s] start_session dropped: connection superseded during route claim", lanlan_name)
                return
            if (
                lanlan_name not in session_manager
                or getattr(session_manager[lanlan_name], "_reload_pending", False)
            ):
                logger.info("[%s] start_session dropped: reload_page pending after route claim", lanlan_name)
                return
            if claim is RouteClaim.UNSETTLED:
                # The owner kept changing while deciding: give up and
                # tell the requester, so its preparing state resets.
                # Only an addressed failure is sent: without a request
                # id, send_session_failed would adopt the id of whatever
                # start is in flight and fail that one instead.
                logger.info("[%s] start_session failed: external route kept changing during its claim", lanlan_name)
                if request_id:
                    _fire_task(
                        session_manager[lanlan_name].send_session_failed(
                            'text' if input_type in _TEXT_SESSION_INPUT_TYPES else 'audio',
                            request_id=request_id,
                        )
                    )
                return
            if external_route is not None:
                # Default start handling for a route without
                # on_start_session (see ExternalRouteKind): text is
                # ack-only, audio starts ordinary realtime as the
                # route's STT provider.
                if input_type in _TEXT_SESSION_INPUT_TYPES:
                    logger.info("[%s] %s route active: acknowledging text entry without starting ordinary text session", lanlan_name, external_route.kind)
                    _fire_task(
                        session_manager[lanlan_name].send_session_started(
                            "text", request_id=request_id
                        )
                    )
                    return
                if input_type == "audio":
                    logger.info("[%s] %s route active: starting ordinary realtime as STT provider for route voice", lanlan_name, external_route.kind)
                    if not handoff:
                        _claim_voice_input_connection()
                    if pending is None and session_manager[lanlan_name]._starting_session_count == 0:
                        session_manager[lanlan_name].reset_session_start_circuit()
                    # Announced through the registry, so a route that
                    # ends or is replaced before this task runs is not
                    # notified in place of the current owner.
                    _fire_task(route_external_microphone_audio(lanlan_name))
                    await dispatch("audio")
                    return
            # Pass input_mode to tell the session manager which mode to use.
            # main_server preloads audio modules in the background; Python import locks wait for first import automatically.
            mode = 'text' if input_type in _TEXT_SESSION_INPUT_TYPES else 'audio'
            if mode == "audio" and _is_theater_blocking(lanlan_name):
                # Server-side backstop for the frontend theater voice guard:
                # decline before claiming the voice lease, then fail the
                # pending start on this socket so the client does not wait
                # for its start timeout.
                logger.info("[%s] theater session active: declining ordinary voice start", lanlan_name)
                try:
                    await websocket.send_text(json.dumps(WsEventType.SESSION_FAILED.frame(
                        input_mode="audio",
                    )))
                    await websocket.send_text(json.dumps(WsEventType.STATUS.frame(
                        message=json.dumps({
                            "code": "THEATER_SESSION_ACTIVE",
                            "details": {"reason": "theater_session_active"},
                        }),
                    )))
                except Exception as exc:
                    logger.debug("[%s] theater voice decline notice failed: %s", lanlan_name, exc)
                return
            if mode == "audio" and not handoff:
                _claim_voice_input_connection()
                ensure_voice_input_authorized = getattr(
                    session_manager[lanlan_name],
                    "_ensure_voice_input_session_authorized",
                    None,
                )
                if callable(ensure_voice_input_authorized):
                    authorized = await ensure_voice_input_authorized(
                        str(this_session_id)
                    )
                    if pending is not None and not await _can_join_voice_start(current_mgr, pending, request_id):
                        return
                    if not authorized:
                        if pending is not None:
                            from main_logic.core.asr_pipeline import reject_duplicate_voice_start

                            await reject_duplicate_voice_start(websocket, request_id, incompatible=False)
                            if not _waiting_socket_current(current_mgr):
                                return
                        await session_manager[lanlan_name].send_status(
                            json.dumps(
                                {
                                    "code": "VOICE_INPUT_LEASE_REQUIRED",
                                    "details": {
                                        "reason": (
                                            "voice_input_control_required"
                                        )
                                    },
                                }
                            )
                        )
                        return
                if (
                    lanlan_name not in session_manager
                    or session_id.get(lanlan_name) != this_session_id
                    or getattr(session_manager[lanlan_name], "_reload_pending", False)
                ):
                    logger.info("[%s] start_session dropped: reload_page pending after voice authorization", lanlan_name)
                    return
            # Explicit user start_session (refresh/retry) clears circuit breakers.
            # Internal recovery bypasses this; breakers clear only on this path.
            # Avoid clearing while a prior start_session still runs: resetting then makes
            # its failure count as first again, preventing breakers from ever opening.
            # Let that running attempt handle itself; the new start_session exits early
            # under _starting_session_count > 0.
            if pending is None and session_manager[lanlan_name]._starting_session_count == 0:
                session_manager[lanlan_name].reset_session_start_circuit()
            await dispatch(mode)
        else:
            await session_manager[lanlan_name].send_status(json.dumps({"code": "INVALID_INPUT_TYPE", "details": {"input_type": input_type}}))

    if mgr.pending_agent_callbacks and not _terminal_readonly:
        logger.info(f"[{lanlan_name}] websocket reconnect: {len(mgr.pending_agent_callbacks)} pending callbacks, scheduling delivery")
        _fire_task(mgr.trigger_agent_callbacks())

    # finally must read this variable on every path, including BaseException interrupting
    # try-else; SystemExit/KeyboardInterrupt bypass else.
    _ws_disconnect_reason = "unknown"
    _terminal_departure = None
    reviewed_input_activity = {}
    try:
        register_chat_avatar_connection(websocket)
        # Count active connections and always decrement in finally. greeting_check uses this to exclude
        # simultaneous second-window openings from new sessions.
        _ws_active_count[lanlan_name] = _ws_active_count.get(lanlan_name, 0) + 1
        malformed_frames = 0
        while True:
            malformed = False
            message = {}
            data = None
            receive = getattr(websocket, "receive", None)
            if callable(receive):
                ws_event = await receive()
                if ws_event.get("type") == "websocket.disconnect":
                    raise WebSocketDisconnect(ws_event.get("code", 1000))
                binary_payload = ws_event.get("bytes")
                if binary_payload is not None:
                    try:
                        message = _decode_binary_audio_frame(binary_payload)
                    except ValueError:
                        malformed = True
                else:
                    data = ws_event.get("text")
                    malformed = not isinstance(data, str)
            else:
                # Test doubles and production share exactly the same parser.
                data = await websocket.receive_text()
            if data is not None and not malformed:
                try:
                    message = json.loads(data)
                    malformed = not isinstance(message, dict)
                except json.JSONDecodeError:
                    malformed = True
            if malformed:
                message = {}
                malformed_frames += 1
                # Never log the raw frame or parser error (may include user data).
                if malformed_frames == 1:
                    logger.warning("[%s] dropping malformed websocket frame", lanlan_name)
            else:
                malformed_frames = 0
            _log_voice_lifecycle_request(
                message,
                connection_id=this_session_id,
                is_current=session_id.get(lanlan_name) == this_session_id,
            )
            # Security: lanlan_name may disappear after rename/deletion.
            if lanlan_name not in session_manager:
                logger.info(f"角色 {lanlan_name} 已被重命名或删除，关闭旧连接")
                if pinned:
                    raise window.RoleChanged(lanlan_name)
                await websocket.close(code=1000)
                break
            if _terminals.is_readonly(_terminal):
                # Read-only terminal (another terminal controls input): default
                # deny. Only connection-local actions, the control requests and
                # this page's own music player state pass; everything else,
                # including actions added later, is dropped without a reply.
                if malformed:
                    if malformed_frames >= 10:
                        await websocket.close(code=1008)
                        break
                    continue
                readonly_action = message.get("action")
                _discard_diverted_caption(message)
                if readonly_action == "ping":
                    await websocket.send_text(json.dumps(WsEventType.PONG.frame()))
                elif readonly_action == "telemetry":
                    _handle_ws_telemetry(message, character_name=lanlan_name)
                elif readonly_action == "reply_tail_capabilities":
                    try:
                        websocket.state.reply_tail_version = 1 if message.get("version") == 1 else 0
                    except Exception:
                        pass
                elif readonly_action == _terminals.CONTROL_TYPE:
                    await _terminals.handle_control(_terminal, message)
                elif _is_music_playback_state_message(message):
                    # A demoted page keeps playing the song it started. Its
                    # player state takes the same narrow path as a superseded
                    # socket's below: recorded as context, no session authority.
                    handle_music_playback_state(
                        session_manager[lanlan_name],
                        message,
                        websocket=websocket,
                    )
                continue
            if (session_id.get(lanlan_name) != this_session_id
                    and not (malformed and (_owns_voice_connection() or _voice_identity_vacated()))):
                # Separate connection identities: losing the global session_id
                # (a newer window opened, or the newer window since closed and
                # popped it) must not terminate an ongoing recording. While
                # this socket still owns the voice connection, its voice-path
                # messages keep dispatching through the narrow helper above;
                # any non-voice message from it, or any message once a newer
                # socket re-claims voice, closes it exactly as before.
                # Music playback ownership is also window-local: the socket
                # reporting a real player event may be older than the newest
                # chat window, so route only that narrow state message without
                # handing it any general session authority.
                if _is_music_playback_state_message(message):
                    handle_music_playback_state(
                        session_manager[lanlan_name],
                        message,
                        websocket=websocket,
                    )
                    continue
                if message.get("action") == "screen_share_stopped":
                    # stopRecording() tears the share down before its
                    # pause_session, so a superseded recorder sends this too:
                    # closing it here would lose that pause. Only the socket
                    # that still owns voice may clear frames (its own share);
                    # any other old socket's notice is dropped.
                    if _owns_voice_connection():
                        session_manager[lanlan_name].handle_screen_share_stopped()
                    continue
                if message.get("action") == "reviewed_input_activity":
                    # UI activity carries no authority and must not close an active recorder.
                    continue
                if message.get("action") == "life_surface":
                    # An old page's display receipt must not displace a voice recorder.
                    continue
                if message.get("action") == "screen_inspection_response":
                    # A late screen-read reply from a displaced window. Its
                    # request belonged to this socket and is already
                    # superseded; drop it instead of closing a live recorder.
                    continue
                if message.get("action") == "proactive_vision_invalidate":
                    # Every open window runs the switch sync, a superseded
                    # one included. Ending in-flight screen access only takes
                    # access away, so apply it; closing this socket over it
                    # would add a close (and a reconnect) to each toggle.
                    session_manager[lanlan_name].invalidate_proactive_vision_rounds()
                    continue
                if _is_voice_path_message(message) and _owns_voice_connection():
                    await _dispatch_voice_message_while_superseded(message)
                    continue
                if _is_voice_path_message(message) and _voice_identity_vacated():
                    # This socket held voice and the backend deliberately
                    # revoked the lease (fail-closed route, or a text session
                    # took over). One PCM frame already in flight across that
                    # teardown must not be treated as a character switch: the
                    # close below would amputate the socket, and its 3 s
                    # auto-reconnect would then re-steal currency from the
                    # window that legitimately owns it. Drop the frame; the
                    # teardown notice is already on its way to this socket.
                    continue
                if lanlan_name not in session_id:
                    logger.info(f"角色 {lanlan_name} 已被重命名或删除，关闭旧连接")
                    await websocket.close()
                    break
                # The moving-to-another-terminal notice belongs to this old displaced connection.
                # send_status uses mgr.websocket, already owned by the new window; sending there
                # wrongly tells the window that just acquired the character it is leaving. Use send_status's
                # format so frontend localization follows the same status path.
                try:
                    await websocket.send_text(json.dumps(WsEventType.STATUS.frame(
                        message=json.dumps({"code": "CHARACTER_SWITCHING_TERMINAL", "details": {"name": lanlan_name}}),
                    )))
                except Exception as send_err:
                    logger.debug(f"CHARACTER_SWITCHING_TERMINAL 未能送达旧连接: {send_err}")
                await websocket.close()
                break
            if malformed:
                if malformed_frames >= 10:
                    await websocket.close(code=1008)
                    break
                continue
            action = message.get("action")

            # A legacy or blocked route can claim the lease before the
            # authorization await. Keep fencing incoming controls through
            # that await, without muting an already recording requester.
            pending_handoff = (
                waiting_handoff and capture_handoff is None
                and waiting_start is not None and not waiting_start.done()
            )
            if waiting_start is not None and (
                action in ("start_session", "pause_session")
                or (action == "end_session" and message.get("failed_start_request_id", waiting_request_id) == waiting_request_id)
                or (action == "goodbye_state" and message.get("active"))
                # Muting is not giving up. The page keeps waiting, and its
                # first capture sends the mute state in full.
                or (action == "voice_input_control" and message.get("event") in ("capture_end", "game_takeover"))
            ):
                _cancel_waiting_start()
            if pending_handoff and (
                action == "voice_input_control"
                or (action == "stream_data" and message.get("input_type") == "audio")
            ):
                continue

            if action in ("start_session", "pause_session") or (action == "goodbye_state" and message.get("active")):
                capture_handoff = joined_start = None
            if action == "start_session" and message.get("input_type", "audio") == "audio":
                capture_refused = False

            if action in ("start_session", "stream_data", "avatar_interaction"):
                if _terminals.input_blocked(_terminal, message):
                    # Another terminal is queued and this one is finishing its
                    # turn before handing over: no new turn may start. Control
                    # messages (end, pause, microphone) keep flowing.
                    _discard_diverted_caption(message)
                    continue
                _terminals.note_input(_terminal, message)
            elif action == "cat_greeting_check" and _terminals.input_blocked(_terminal):
                # The return from cat form (goodbye_state) still goes through;
                # its greeting would start a new turn, so it is skipped. The
                # finished cat time is used up so no later return reuses it.
                session_manager[lanlan_name].consume_goodbye_cycle_duration()
                continue

            if action == "life_surface":
                dispatch_studio(session_manager[lanlan_name], websocket, message)
                continue

            if action == "browser_pairing":
                from .browser_viewing import browser_host

                await browser_host.control(session_manager[lanlan_name], websocket, message)
                continue

            if action == "reviewed_input_activity":
                await _relay_reviewed_input_activity(websocket, session_manager[lanlan_name],
                    message, lanlan_name, reviewed_input_activity)
                continue

            if action == "reply_tail_capabilities":
                websocket.state.reply_tail_version = 1 if message.get("version") == 1 else 0
                continue

            if action == "voice_identity_control":
                await _start_voice_identity_control(session_manager[lanlan_name], message)
                continue

            # Handle language settings, which may accompany any message.
            render_language = _apply_session_language_message(
                session_manager[lanlan_name],
                message,
            )

            # logger.debug(f"WebSocket received action: {action}") # Optional debug log

            # -- Telemetry dispatch for frontend counters / histograms / events --
            # static/app/app-telemetry.js sends action="telemetry";
            # forward to utils.instrument through the same reporting channel as Python metrics.
            # Return early without polluting business dispatch below; session_manager state is unnecessary.
            if action == "telemetry":
                _handle_ws_telemetry(message, character_name=lanlan_name)
                continue

            if action == "proactive_vision_consent":
                session_manager[lanlan_name].update_proactive_vision_consent(
                    message.get("enabled")
                )
                continue

            if action == "proactive_vision_invalidate":
                # Proactive Chat or its Screen Share option went off: rounds
                # already in flight must stop using the screen.
                session_manager[lanlan_name].invalidate_proactive_vision_rounds()
                continue

            if action == "screen_share_stopped":
                # The frontend's manual screen share ended (any way: stop
                # button, the browser/system ending the track, a capture
                # failure, the voice session ending). Forget its frames.
                session_manager[lanlan_name].handle_screen_share_stopped()
                continue

            if action == "goodbye_state":
                active = bool(message.get("active"))
                reason = str(message.get("reason") or ("goodbye" if active else "return")).strip().lower()[:64]
                goodbye_mgr = session_manager[lanlan_name]
                goodbye_mgr.set_goodbye_silent(active, reason)
                if active and _visit_owns_input(lanlan_name) and _visit_socket_bound(websocket):
                    # Global goodbye during visits finalizes them as goodbye (OD-25); outside visits do nothing here.
                    # Like other visit input, accept only visit_bind connections; ordinary goodbye behavior is unchanged.
                    from main_routers.visit_router import display_socket as _visit_display

                    _visit_display.finalize_on_goodbye(lanlan_name)
                if not active and goodbye_mgr.pending_agent_callbacks:
                    logger.info(
                        "[%s] goodbye_state cleared: retrying %d pending callback(s)",
                        lanlan_name, len(goodbye_mgr.pending_agent_callbacks),
                    )
                    _fire_task(goodbye_mgr.trigger_agent_callbacks())
                continue

            if action == "start_session":
                current_mgr = session_manager[lanlan_name]
                lookup = getattr(getattr(current_mgr, "_start_operation", None), "duplex_lookup", None)
                if message.get("input_type", "audio") == "audio" and lookup is not None and not lookup.done():
                    # Another voice start is still reading its settings. Taking
                    # the microphone now would cut off a Duplex recorder.
                    await asyncio.wait({lookup}, timeout=_DUPLEX_LOOKUP_WAIT_SECONDS)
                    if session_id.get(lanlan_name) != this_session_id:
                        continue
                if getattr(current_mgr, "_reload_pending", False):
                    # A reload_page notice was sent and the manager is waiting for the
                    # reloaded page to reconnect (which clears _reload_pending under
                    # websocket_lock before entering this receive loop). Drop start_session
                    # from the dying socket so it cannot rebind mgr.websocket before unload.
                    logger.info(
                        "[%s] start_session dropped: reload_page pending on dying connection",
                        lanlan_name,
                    )
                    continue
                input_type = message.get("input_type", "audio")
                # Echo each frontend start_session request's identifier unchanged into
                # session_started. Voice-lease fan-out may deliver acknowledgments to other windows,
                # making the identifier the recipient's sole way to determine whether it answers its request
                # (see core/notify.py send_session_started).
                request_id = message.get("request_id")
                if isinstance(request_id, str):
                    request_id = request_id.strip()[:128] or None
                else:
                    request_id = None
                raw_handshake_override = message.get("independent_asr_enabled")
                joining_duplex = (
                    input_type == "audio" and getattr(current_mgr, "is_active", False)
                    and getattr(getattr(current_mgr, "session", None), "_is_gemini_duplex", False) is True
                    and _voice_is_duplex(current_mgr)
                    and getattr(current_mgr, "_voice_lease_connection_id", None)
                    and not _owns_voice_connection()
                )
                overlapping = (
                    input_type == "audio"
                    and getattr(current_mgr, "_starting_session_count", 0) > 0
                    and (getattr(current_mgr, "_starting_input_mode", None) or "audio") == "audio"
                )
                operation = getattr(current_mgr, "_start_operation", None)
                if joining_duplex or overlapping:
                    joined_start = (request_id, operation)
                if joining_duplex or (overlapping and _voice_is_duplex(current_mgr)):
                    from main_logic.core.asr_pipeline import reject_duplicate_voice_start

                    # Model selection and recorder handoff must stay cancellable.
                    ready = getattr(operation, "voice_target_ready", None)
                    if joining_duplex and (ready is None or operation.native_audio_only is not True):
                        await reject_duplicate_voice_start(websocket, request_id, incompatible=False)
                        continue
                    if ready is not None:
                        # Pin the duplicate before route and mic admission, even
                        # when selection already finished. Neither an await here
                        # nor a late fresh start may outlive a stop on this socket.
                        from main_logic.core._shared import FRONTEND_START_SESSION_TIMEOUT_SECONDS

                        waiting_request_id = request_id
                        waiting_handoff = bool(
                            getattr(current_mgr, "_voice_lease_connection_id", None)
                            and not _owns_voice_connection()
                        )
                        deadline = asyncio.get_running_loop().time() + FRONTEND_START_SESSION_TIMEOUT_SECONDS
                        waiting_start = _fire_task(
                            _resume_voice_start(message, current_mgr, operation, request_id, deadline)
                        )
                        voice_control_tasks.add(waiting_start)
                        waiting_start.add_done_callback(_waiting_start_done)
                        continue
                    native_only = getattr(operation, "native_audio_only", None)
                    if native_only is None:
                        native_only = getattr(getattr(current_mgr, "session", None), "_is_gemini_duplex", False)
                    if native_only is True and raw_handshake_override is True:
                        await reject_duplicate_voice_start(websocket, request_id, incompatible=True)
                        continue
                await _dispatch_start(message, current_mgr, request_id)

            elif action == "stream_data":
                input_type = message.get("input_type")
                if (
                    (input_type in _TEXT_SESSION_INPUT_TYPES or _is_captioned_photo(message))
                    and _is_theater_blocking(lanlan_name)
                    and not _has_active_external_route(lanlan_name)
                ):
                    # Decline before stamping ingress so a dropped turn never
                    # counts as user engagement.
                    _discard_diverted_caption(message)
                    await _decline_ordinary_input_for_theater(websocket, lanlan_name, input_type)
                    continue
                if (
                    input_type == "audio"
                    and _is_theater_blocking(lanlan_name)
                    and not _has_active_external_route(lanlan_name)
                ):
                    # External routes own their own voice and are offered input
                    # before ordinary chat; only ordinary PCM is dropped here.
                    _drop_ordinary_audio_for_theater(websocket, session_manager[lanlan_name], lanlan_name)
                    continue
                if input_type == "audio":
                    # PCM (JSON or decoded binary frame) is a voice engagement:
                    # first audio frame on this socket claims the voice input
                    # connection identity.
                    # Legacy clients may send PCM without a lease sync. Apply
                    # their ordinary authorization before accepting any audio.
                    handed_off = capture_handoff is not None
                    if not await _take_capture_handoff():
                        continue
                    _claim_voice_input_connection()
                    if handed_off:
                        from main_logic.core.session_records import SessionIdentity

                        target = SessionIdentity.capture(session_manager[lanlan_name])
                        authorize = getattr(session_manager[lanlan_name], "_ensure_voice_input_session_authorized", None)
                        if callable(authorize) and not await authorize(str(this_session_id)):
                            continue
                        if not target.is_current(session_manager.get(lanlan_name)) or not _owns_voice_connection():
                            continue
                # Plain text is dispatched with create_task below. Stamp the
                # server-arrival time before yielding so an earlier user input
                # can never look newer than a proactive commit merely because
                # its task started later.
                message = _stamp_user_input_ingress(message)
                # A controller handover keeps the shared offline queue. Bind the
                # attachment pair to its admitting socket before any await, even
                # when startup delays replay. Keep the client's ID for receipts.
                if input_type in _TEXT_SESSION_INPUT_TYPES or input_type in {"screen", "camera"}:
                    rid = message.get("request_id")
                    message["_attachment_request_id"] = f"{this_session_id}:{rid}" if rid else None
                stream_mgr = session_manager[lanlan_name]
                local_controller = None
                if input_type == "text" and getattr(stream_mgr, "_role_runtime", None) is not None:
                    # A route may yield before declining this input. Capture the
                    # original grant but never pass it to the external route.
                    from main_logic.role_runtime.action_confirm import Controller

                    local_controller = Controller(stream_mgr)
                if input_type in {"screen", "camera"}:
                    # Screen consent at arrival, before validation awaits: a
                    # revocation meanwhile must still reach this frame.
                    # Server-owned, like the ingress time above.
                    message = {
                        **message,
                        "_visual_input_consent_epoch": getattr(
                            stream_mgr, "_screen_consent_revocation_epoch", 0
                        ),
                    }
                _record_stream_engagement_ingress(
                    stream_mgr,
                    message,
                    character_name=lanlan_name,
                )
                if (
                    input_type != "audio"
                    and _visit_owns_input(lanlan_name)
                    and not _visit_socket_bound(websocket)
                ):
                    # During visits, unbound connections go neither to visits nor ordinary chat (section 4.5).
                    # Microphone PCM still goes through routing: visits discard PCM and throttle voice-unavailable notices, without inspecting content.
                    from main_routers.visit_router import display_socket as _visit_display

                    _discard_diverted_caption(message)
                    await _visit_display.refuse(websocket, message.get("request_id"))
                    continue
                if input_type == "audio":
                    if await route_external_microphone_audio(lanlan_name):
                        continue
                else:
                    if (
                        input_type in _TEXT_SESSION_INPUT_TYPES
                        and str(message.get("source") or "").startswith(VISIT_ROUTE_KIND + ":")
                        and not _visit_owns_input(lanlan_name)
                    ):
                        # Visit-addressed text with input no longer visit-owned (missed end events / another route such as games took over):
                        # reject before generic dispatch so no other route claims it and it cannot leak into ordinary chat.
                        from main_routers.visit_router import display_socket as _visit_display

                        _discard_diverted_caption(message)
                        await _visit_display.refuse_orphan_line(websocket, message.get("request_id"))
                        continue
                    # Ownership can change during dispatch, with another route releasing as visits start. Pass the originating connection
                    # so visits reject unbound inputs and send authorization notices back to that connection.
                    connection_token = DISPLAY_SOCKET_CONNECTION.set(websocket)
                    try:
                        claim = await route_external_stream_message(lanlan_name, message)
                    finally:
                        DISPLAY_SOCKET_CONNECTION.reset(connection_token)
                    if claim in (RouteClaim.CLAIMED, RouteClaim.UNSETTLED):
                        _discard_diverted_caption(message)
                    if claim is RouteClaim.UNSETTLED:
                        # The owner kept changing: the input reached no route
                        # and must not leak into ordinary chat, but its request
                        # still needs a turn end or its bubble stays pending.
                        # Only an addressed one: an unaddressed turn end (e.g.
                        # for a screen frame) would seal an unrelated reply.
                        logger.info("[%s] stream_data dropped: external route kept changing while handling it", lanlan_name)
                        if message.get("request_id"):
                            await stream_mgr._emit_agent_callback_turn_end(message.get("request_id"))
                        continue
                    if claim is RouteClaim.CLAIMED:
                        continue
                    if (
                        input_type in _TEXT_SESSION_INPUT_TYPES
                        and str(message.get("source") or "").startswith(VISIT_ROUTE_KIND + ":")
                    ):
                        # Visit ownership released during dispatch and nobody claims the line: still exclude ordinary chat,
                        # rejecting as saying-goodbye; frontend request_id marks non-delivery and restores text.
                        from main_routers.visit_router import display_socket as _visit_display

                        _discard_diverted_caption(message)
                        await _visit_display.refuse_orphan_line(websocket, message.get("request_id"))
                        continue
                if (input_type == "text" and isinstance(message.get("data"), str)
                        and message["data"].strip() == "/neko watch"):
                    from .browser_viewing import browser_host
                    from services.chat_sync.source import is_chat_input_source

                    if is_chat_input_source(message.get("source")) and await browser_host.guide(
                        stream_mgr, websocket, message.get("request_id"),
                        attachment_id=message["_attachment_request_id"],
                    ):
                        awaiting_caption.pop(message["_attachment_request_id"], None)
                        continue
                # Only ordinary, selected text is observed here. Keep the original
                # request_id and message publication semantics untouched.
                if input_type == "text" and isinstance(message.get("data"), str) and message["data"].strip():
                    try:
                        from main_logic.agent_event_bus import schedule_conversation_fact_observed_best_effort
                        from services.chat_sync.source import is_chat_input_source

                        if is_chat_input_source(message.get("source")):
                            input_id = uuid.uuid4().hex
                            message = {**message, "_conversation_input_id": input_id}
                            schedule_conversation_fact_observed_best_effort(
                                lanlan_name, fact="input.submitted", payload={
                                    "input_id": input_id, "text": message["data"],
                                    "input_source": "text",
                                },
                            )
                    except Exception:
                        logger.debug("Conversation input observation failed", exc_info=True)
                    try:
                        from services.chat_sync.source import is_chat_input_source as _is_typed_source

                        if _is_typed_source(message.get("source")):
                            # Typed text is never echoed back to the page, so
                            # copy it to read-only terminals here, at the one
                            # place the controller's accepted input arrives.
                            _terminals.mirror_user_text(lanlan_name, websocket, message["data"])
                    except Exception:
                        logger.debug("read-only copy of typed text failed", exc_info=True)
                # [DIAG] Missing STT after character switches: verify frontend audio arrival.
                # _input_type_dbg = message.get("input_type")
                # _data = message.get("data")
                # _data_len = len(_data) if isinstance(_data, (str, bytes, bytearray)) else -1
                # Per-connection counts retain #1 after reconnect; logging every 50 packets proves the path is alive.
                # sd_log_counter += 1
                # if sd_log_counter == 1 or sd_log_counter % 50 == 0:
                #     logger.info(
                #         f"[{lanlan_name}] stream_data #{sd_log_counter} input_type={_input_type_dbg} data_len={_data_len}"
                #     )
                # Extract and store avatar position metadata (paired with screenshot)
                # Explicitly clear: absent frontend avatar_position means no overlay, preventing stale coordinates.
                av_pos = message.get("avatar_position")
                if av_pos and isinstance(av_pos, dict):
                    session_manager[lanlan_name]._avatar_position = av_pos
                else:
                    session_manager[lanlan_name]._avatar_position = None
                if local_controller is not None:
                    message = {**message, "_local_controller": local_controller}
                if input_type != "audio" and await _queue_visual_input(
                    stream_mgr, message, websocket=websocket, waiting=awaiting_caption,
                ):
                    continue
                restarts_session = getattr(stream_mgr, "photo_restarts_session", None)
                if input_type in _ORDERED_STREAM_INPUT_TYPES:
                    await stream_mgr.stream_data(message)
                elif callable(restarts_session) and restarts_session(message):
                    await stream_mgr.stream_data(message)
                else:
                    stream_task = _fire_task(stream_mgr.stream_data(message))
                    if input_type in {"screen", "camera"}:
                        track_validation = getattr(
                            stream_mgr,
                            "_track_independent_visual_validation_task",
                            None,
                        )
                        if callable(track_validation):
                            track_validation(
                                stream_task,
                                captured_at=message.get(
                                    "_visual_input_ingress_time"
                                ),
                            )

            elif action == "avatar_interaction":
                if _is_theater_blocking(lanlan_name):
                    await _decline_ordinary_input_for_theater(websocket, lanlan_name, "avatar_interaction")
                    continue
                message = _stamp_user_input_ingress(message)
                avatar_mgr = session_manager[lanlan_name]
                # Validate and expose genuine engagement synchronously, before
                # the background handler can lose a scheduling race to a ready
                # proactive commit. Reserve the interaction ID in that same
                # synchronous step so rapid retransmits cannot reset silence.
                reserved = _reserve_avatar_interaction_ingress(
                    avatar_mgr,
                    message,
                    character_name=lanlan_name,
                )
                message = {
                    **message,
                    "_avatar_interaction_ingress_reserved": reserved,
                }
                _fire_task(avatar_mgr.handle_avatar_interaction(message))

            elif action == "end_session":
                # A timed-out Duplex duplicate never owns the original session.
                # Only a confirmed device failure can consume a live handoff.
                # Ordinary voice has one start at a time, so it just ends.
                manager = session_manager[lanlan_name]
                expected = None
                if "failed_start_request_id" in message and _voice_is_duplex(manager):
                    failed_id = message["failed_start_request_id"]
                    if capture_handoff is not None and failed_id == capture_handoff.request_id:
                        offered, capture_handoff = capture_handoff, None
                        if message.get("capture_failed") is True and offered.current(manager):
                            manager.request_end_session(expected_session=offered.identity.session)
                            await manager.send_session_ended_by_server(handoff_failed=True)
                            continue
                    operation = getattr(manager, "_start_operation", None)
                    created = getattr(operation, "websocket", None) is websocket and operation.request_id == failed_id
                    # Only the newest window gets here, so with no other
                    # recorder nobody is left for this start to serve.
                    joined = (
                        joined_start is not None and joined_start[0] == failed_id
                        and joined_start[1] is operation
                        and (_owns_voice_connection() or not getattr(manager, "_voice_lease_connection_id", None))
                    )
                    if not (
                        isinstance(failed_id, str) and failed_id
                        and operation is not None and operation.valid
                        and operation.input_mode == "audio" and (created or joined)
                    ):
                        continue
                    # Renewal can replace the client without changing the last
                    # start. Only that start's own installed connection belongs
                    # to this cleanup. A pending start can also time out before
                    # it has installed any client.
                    expected = manager.session
                    if expected is None:
                        if operation.finished.is_set():
                            continue
                    else:
                        if expected is getattr(operation, "previous_session", None) and not operation.finished.is_set():
                            # The requester owns only the reservation. A plain
                            # end here would retire the previous session too.
                            manager.cancel_waiting_replacement(operation)
                            continue
                        record = manager._connection_record(expected)
                        if record is None or record.operation is not operation or record.retired:
                            continue
                manager.active_session_is_idle = False
                end_reason = str(message.get("reason") or "").strip().lower()[:64]
                logger.info(
                    "[%s] frontend requested end_session (reason=%s goodbye_active=%s)",
                    lanlan_name,
                    end_reason or "-",
                    bool(message.get("goodbye_active")),
                )
                if bool(message.get("goodbye_active")) or end_reason == "goodbye":
                    session_manager[lanlan_name].set_goodbye_silent(True, end_reason or "goodbye")
                if expected is None:
                    manager.request_end_session()
                else:
                    manager.request_end_session(expected_session=expected)

            elif action == "pause_session":
                logger.info("[%s] frontend requested pause_session", lanlan_name)
                session_manager[lanlan_name].active_session_is_idle = True
                session_manager[lanlan_name].request_end_session()

            elif action == "voice_input_control":
                # Any MicLease control message engages voice input for this
                # socket — except a provably-idle snapshot. The frontend
                # force-sends lease_sync on socket open even from a window
                # that merely opened (a second /chat_full window); such a
                # snapshot stamps engaged: false, and claiming on it would
                # let that auxiliary window reset the recording socket's
                # lease (invalidating the active ASR start and dropping
                # queued PCM). Absent or non-false `engaged` keeps the
                # historical claim-on-first-control behavior: older
                # frontends and mid-recording reconnects (engaged: true)
                # still claim the identity here immediately.
                # Every route using capture_handoff waits for actual device
                # capture. The frontend is already engaged during getUserMedia,
                # but owner=none cannot claim the mic or consume the offer.
                if (
                    message.get("event") == "lease_sync" and message.get("owner") == "none"
                    and not _owns_voice_connection()
                    and (
                        capture_handoff is not None
                        or (
                            getattr(session_manager[lanlan_name], "_voice_lease_connection_id", None)
                            and getattr(getattr(session_manager[lanlan_name], "session", None), "_is_gemini_duplex", False) is True
                        )
                    )
                ):
                    continue
                if message.get("engaged") is not False:
                    if not await _take_capture_handoff():
                        continue
                    _claim_voice_input_connection()
                if not voice_input_claimed:
                    # Never-engaged socket: applying its idle snapshot
                    # against the lease scope (owned by another socket, or
                    # by nobody) could still supersede the owner's
                    # generation and tear the recording down with owner
                    # "none", so drop it entirely. Once this socket
                    # engages, its later engaged: false controls (stopping
                    # its own recording) dispatch normally below.
                    continue
                # MicLease is the authoritative backend audio-routing control plane; process synchronously in
                # WebSocket message order so post-control PCM cannot enter the old turn early.
                # getattr guards match _begin_voice_input_connection /
                # _ensure_voice_input_session_authorized: manager doubles without the mixin
                # must noop rather than raise SERVER_ERROR.
                handle_voice_input_control = getattr(
                    session_manager[lanlan_name],
                    "_handle_voice_input_control",
                    None,
                )
                if not callable(handle_voice_input_control):
                    continue
                control_applied = await handle_voice_input_control(
                    message.get("event", ""),
                    message.get("lease_generation", -1),
                    owner=message.get("owner"),
                    hard_muted=message.get("hard_muted"),
                    focus_suppressed=message.get("focus_suppressed"),
                )
                if not control_applied:
                    await session_manager[lanlan_name].send_status(
                        json.dumps(
                            {
                                "code": "VOICE_INPUT_CONTROL_REJECTED",
                                "details": {
                                    "reason": "invalid_or_stale_control"
                                },
                            }
                        )
                    )

            elif action == "capture_bridge_status":
                from utils.capture_bridge import mark_capture_client
                mark_capture_client(lanlan_name, websocket, message)

            elif action == "capture_bridge_response":
                from utils.capture_bridge import resolve_capture_response
                resolve_capture_response(lanlan_name, message)

            elif action == "capture_bridge_computer_use_response":
                from utils.capture_bridge import resolve_capture_response
                resolve_capture_response(lanlan_name, message)

            elif action == "capture_bridge_region_response":
                from utils.capture_bridge import resolve_capture_response
                resolve_capture_response(lanlan_name, message)

            elif action == "screen_inspection_response":
                from main_logic.screen_inspection import resolve_response
                resolve_response(session_manager[lanlan_name], websocket, message)

            elif action == "screenshot_response":
                declined = message.get("declined") is True
                raw = "" if declined else message.get("data", "")
                b64 = raw.split(",", 1)[1] if "," in raw else raw
                # Extract and store avatar position metadata (paired with fresh screenshot)
                av_pos = message.get("avatar_position")
                if not (av_pos and isinstance(av_pos, dict)):
                    # Frontend explicitly forbids overlays for this image: window screenshot / camera / collapsed Avatar / multiple screens.
                    av_pos = None
                # Deliver coordinates with the image, never reading _avatar_position that other frames may overwrite.
                session_manager[lanlan_name].resolve_screenshot_request(
                    b64, av_pos, declined=declined,
                    request_id=message.get("request_id"),
                )

            elif action == "greeting_check":
                # On first connection or character switch, frontend asks whether proactive chat is needed.
                # is_switch=true always triggers; otherwise require >15s since disconnect, excluding refresh/reconnect.
                is_switch = message.get("is_switch", False)
                greeting_reason = str(message.get("reason") or "").strip().lower()[:64]
                last_disconnect = _ws_disconnect_time.get(lanlan_name, 0)
                since_disconnect = time.time() - last_disconnect if last_disconnect else float('inf')
                # Preserve greeting behavior: character switch or >15s since last disconnect.
                new_session = bool(is_switch or since_disconnect > 15)
                # Budget resets require the stricter condition of this being the character's sole active connection too,
                # excluding simultaneous second windows: absent disconnection timestamp gives since_disconnect=inf,
                # falsely simulating new sessions and enabling multiwindow budget farming. Counted at try entry, sole means
                # count=1. Greetings do not use this restriction, preserving existing behavior.
                # Read-only terminals are counted but never own a session.
                budget_new_session = new_session and (
                    _ws_active_count.get(lanlan_name, 1) - _terminals.readonly_count(lanlan_name)
                ) <= 1
                #
                # Also the first actual-user-entered-session signal after agent_server starts:
                # Use it to restore Agent runtime intent: analyzer_enabled and five subflags
                # from the previous session. Restore is a fire-and-forget ZMQ event;
                # agent_server uses a once flag to run it only once.
                _fire_task(_publish_agent_intent_restore_signal(lanlan_name, new_session=budget_new_session))
                # A freshly-connected window (notably the separate /chat_full
                # window, which has its own ws and misses any earlier Focus
                # enter) must land on the current edge-glow brightness — push the
                # live charge now. Best-effort; harmless when charge is 0.
                try:
                    _fire_task(session_manager[lanlan_name].resync_focus_for_new_window())
                except Exception:
                    # Best-effort cosmetic re-sync (missing manager / not-yet-ready
                    # session): the focus glow/indicator is non-essential and must
                    # never block or break greeting_check, so swallow and move on.
                    pass
                # The desktop already supplied the opener. Keep the session
                # restore and focus sync above, without a second greeting.
                if not is_switch and greeting_reason == "yui15-after-chat":
                    continue
                if new_session:
                    if await has_new_character_greeting_pending(_config_manager, lanlan_name):
                        logger.info(f"[{lanlan_name}] greeting_check: is_switch={is_switch} since_disconnect={since_disconnect:.1f}s reason={greeting_reason or '-'} → new character greeting")
                        _schedule_greeting_task(
                            lanlan_name,
                            "new-character",
                            (
                                lambda: session_manager[
                                    lanlan_name
                                ].trigger_new_character_greeting(
                                    render_language=render_language,
                                )
                            )
                            if render_language
                            else session_manager[
                                lanlan_name
                            ].trigger_new_character_greeting,
                        )
                    else:
                        logger.info(f"[{lanlan_name}] greeting_check: is_switch={is_switch} since_disconnect={since_disconnect:.1f}s reason={greeting_reason or '-'} → triggering")
                        _schedule_greeting_task(
                            lanlan_name,
                            "ordinary",
                            (
                                lambda: session_manager[lanlan_name].trigger_greeting(
                                    render_language=render_language,
                                )
                            )
                            if render_language
                            else session_manager[lanlan_name].trigger_greeting,
                        )
                else:
                    logger.info(f"[{lanlan_name}] greeting_check: since_disconnect={since_disconnect:.1f}s ≤15s reason={greeting_reason or '-'} → skip (refresh/reconnect)")

            elif action == "cat_greeting_check":
                # On returning from cat form to neko, frontend requests a dedicated greeting based on time spent as a cat.
                # Symmetric with greeting_check but timed independently: use the server-observed goodbye cycle as threshold;
                # frontend duration is diagnostic only and cannot increase it. Do not inspect conversation gaps.
                # Do not restore Agent intent; that signals first session entry, unlike returning to neko form.
                reported_duration, cat_tier, cat_was_auto, episode = _normalize_cat_greeting_check(message)
                cat_duration = session_manager[lanlan_name].consume_goodbye_cycle_duration()
                if cat_duration is None:
                    logger.info(
                        "[%s] cat_greeting_check: no completed server goodbye cycle, skipping",
                        lanlan_name,
                    )
                    continue
                raw_summary = message.get("cat_memory_summary") if isinstance(message, dict) else None
                raw_episode = raw_summary.get("episode") if isinstance(raw_summary, dict) else None
                logger.info(
                    "[%s] cat_greeting_check: server_duration=%.0fs reported_duration=%.0fs "
                    "tier=%s was_auto=%s "
                    "summary_object=%s episode_object=%s episode=%s",
                    lanlan_name,
                    cat_duration,
                    reported_duration,
                    cat_tier or "-",
                    cat_was_auto,
                    isinstance(raw_summary, dict),
                    isinstance(raw_episode, dict),
                    episode or "-",
                )
                _schedule_greeting_task(
                    lanlan_name,
                    "cat-return",
                    lambda: session_manager[lanlan_name].trigger_cat_greeting(
                        cat_duration,
                        cat_tier,
                        cat_was_auto,
                        episode=episode,
                        **(
                            {"render_language": render_language}
                            if render_language
                            else {}
                        ),
                    ),
                )

            elif action == "ping":
                # Heartbeat keepalive: reply pong.
                await websocket.send_text(json.dumps(WsEventType.PONG.frame()))
                # logger.debug(f"Received heartbeat ping; replied pong")

            elif action == "language_update":
                # Frontend i18next languageChanged sends pure language synchronization. The language
                # field was already handled by the shared handler at lines 136-139 through set_user_language;
                # noop here to avoid default dispatch sending UNKNOWN_ACTION to the frontend.
                pass

            elif action == "music_playback_state":
                handle_music_playback_state(
                    session_manager[lanlan_name],
                    message,
                    websocket=websocket,
                )

            elif action in ("voice_play_start", "voice_play_end"):
                # FRONTEND-reported real audio playback boundaries. start =
                # buffered audio actually began playing; end = the audio queue
                # fully drained (she truly stopped talking). This is strictly
                # later than the realtime API's response.done (generation),
                # so the proactive inject gate keys off THIS rather than
                # response.done to avoid self-interruption. Rides the same ws
                # path as every other frontend→backend action (incl. the
                # Electron chat.html WSProxy/IPC bridge → Pet real ws), so no
                # special proxy handling is needed.
                session_manager[lanlan_name].on_voice_playback_signal(
                    playing=(action == "voice_play_start"),
                    turn_id=message.get("turnId") or message.get("turn_id") or "",
                    source=message.get("source") or "audio_playback",
                )
                try:
                    from main_logic.agent_event_bus import schedule_conversation_fact_observed_best_effort

                    def optional_id(value):
                        return value if isinstance(value, str) and value.strip() else None

                    stop_reason = message.get("stopReason")
                    if stop_reason not in ("completed", "interrupted", "canceled", "error", "fallback", "unknown"):
                        stop_reason = "unknown"
                    schedule_conversation_fact_observed_best_effort(
                        lanlan_name,
                        fact="playback.started" if action == "voice_play_start" else "playback.stopped",
                        payload={
                            "character": lanlan_name,
                            "reply_id": optional_id(message.get("replyId")),
                            "presentation_id": optional_id(message.get("presentationId")),
                            "presenter_id": optional_id(message.get("presenterId")),
                            "turn_id": optional_id(message.get("turnId") or message.get("turn_id")),
                            "state": "playing" if action == "voice_play_start" else "stopped",
                            "stop_reason": None if action == "voice_play_start" else stop_reason,
                        },
                    )
                except Exception:
                    logger.debug("[plugin-bus] playback observation not published", exc_info=True)

            elif action == _terminals.CONTROL_TYPE:
                await _terminals.handle_control(_terminal, message)

            elif action == "visit_bind":
                from main_routers.visit_router import display_socket as _visit_display

                await _visit_display.handle_bind(websocket, lanlan_name, message)

            elif action == "visit_debrief_chip_ack":
                from main_routers.visit_router import display_socket as _visit_display

                await _visit_display.handle_chip_ack(websocket, lanlan_name, message)

            elif action == "visit_speech_progress":
                if not _visit_socket_bound(websocket):
                    # Accept only visit_bind connections, including homecoming ritual/debrief progress that determines plugin handback;
                    # reject unbound connections while visits own input, otherwise discard silently.
                    if _visit_owns_input(lanlan_name):
                        from main_routers.visit_router import display_socket as _visit_display

                        await _visit_display.refuse(websocket)
                    continue
                # Delegate to the registry; routes without on_page_signal, such as games, do not claim it and may be ignored.
                await route_external_page_signal(lanlan_name, message)

            else:
                logger.warning(f"Unknown action received: {action}")
                await session_manager[lanlan_name].send_status(json.dumps({"code": "UNKNOWN_ACTION", "details": {"action": action}}))

    except window.RoleChanged:
        # A reload may already have closed this page while a route was awaiting.
        await _terminals._close_quietly(websocket, code=window.CHANGED)
        _ws_disconnect_reason = "normal_break"
    except WebSocketDisconnect:
        logger.info(f"WebSocket disconnected: {websocket.client}")
        _ws_disconnect_reason = "client_disconnect"
    except Exception as e:
        error_message = f"WebSocket handler error: {e}"
        logger.error(f"💥 {error_message}")
        _ws_disconnect_reason = "handler_error"
        try:
            if lanlan_name in session_manager:
                await session_manager[lanlan_name].send_status(json.dumps({"code": "SERVER_ERROR"}))
        except Exception:
            # Best-effort error status send; the websocket may already be closed.
            pass
    else:
        # finally reached without disconnect/error means break from while True;
        # every break path above sets reason. This fallback prevents NameError.
        _ws_disconnect_reason = "normal_break"
    finally:
        # Synchronous, before any await: no frame is copied to this socket and
        # no handover picks it once it is closing.
        _terminal_departure = _terminals.depart(_terminal)
        if awaiting_caption:
            discard = getattr(session_manager.get(lanlan_name), "discard_text_attachments", None)
            if callable(discard):
                for key in awaiting_caption:
                    discard(key)
        _depart_studio()
        _depart_viewing()
        unregister_chat_avatar_connection(websocket)
        control_cancellation = None
        activity_task = reviewed_input_activity.get("task")
        if activity_task is not None:
            voice_control_tasks.add(activity_task)
        for task in tuple(voice_control_tasks):
            task.cancel()
        # A release scheduled by the final frame must run even on an
        # immediate disconnect. Only the control operations are cancellable.
        try:
            await _settle_voice_tasks(*voice_control_tasks, *voice_retirements)
        except asyncio.CancelledError as exc:
            control_cancellation = exc
        from main_logic.voice_input.preview import preview_isolation_registry
        if preview_token is not None:
            # A settings rebuild can replace either window's manager. Never
            # fall back to connection ID if HTTP already released this grant.
            preview_isolation_registry.release(preview_token)
        elif not pinned and lanlan_name in session_manager:
            # Legacy ordinary connections may have no grant receipt.
            preview_isolation_registry.release_connection(session_manager[lanlan_name], str(this_session_id))
        # Telemetry: connection lifecycle. reason is a low-cardinality enum; duration enters a histogram
        # measuring actual user dwell time, a key D2-D7 retention diagnostic.
        # Exclude lanlan_name dimensions for the same PII/cardinality reasons as ws_connect at accept.
        try:
            from utils.instrument import counter as _instr_counter, histogram as _instr_histogram
            _ws_dur = time.time() - _ws_connect_ts
            _instr_counter("ws_disconnect", reason=_ws_disconnect_reason)
            if _ws_dur > 0:
                _instr_histogram("ws_session_sec", _ws_dur)
        except Exception:
            # Never raise telemetry failures in finally, already on the cleanup path;
            # exceptions obscure the real WebSocket error in the call stack.
            pass
        logger.info(f"Cleaning up WebSocket resources: {websocket.client}")
        # Record disconnect time to distinguish refresh/reconnect next time.
        # A read-only terminal's reconnects must not make the next new page
        # look like a refresh.
        if _terminal_departure is None or not _terminal_departure.was_readonly:
            _ws_disconnect_time[lanlan_name] = time.time()
        # Release active-connection count, symmetric with +1 at try entry.
        _ws_active_count[lanlan_name] = max(0, _ws_active_count.get(lanlan_name, 1) - 1)
        # Release capture_bridge registration and resolve all pending futures with errors,
        # making /api/capture/health return 503 immediately.
        try:
            from utils.capture_bridge import unmark_capture_client
            unmark_capture_client(lanlan_name, expected_websocket=websocket)
        except Exception as exc:  # noqa: BLE001
            logger.debug("[capture_bridge] unmark on disconnect failed: %s", exc)
        # Security: lanlan_name may disappear after rename/deletion.
        async with _lock:
            routed = session_manager.get(lanlan_name)
            recorder, departed_voice_owner = _detach_voice_registration(routed)
            # A rebuild can keep the same UID but replace the manager object.
            detached = recorder is not routed
            if routed is not None:
                # The listening record belongs to the player behind this socket.
                clear_music_playback_connection(routed, websocket)
            session_id = get_session_id()
            is_current = session_id.get(lanlan_name) == this_session_id
            # A previous manager may still own the microphone while this page
            # already has a text session on the replacement. Capture it before
            # releasing the old lease can yield to another start or reconnect.
            binding = window.PageBinding.capture(routed, websocket) if detached and is_current else None
            registered_voice = _voice_connection_sockets.get(lanlan_name)
            # Current-socket disconnect while a DIFFERENT still-open socket
            # owns the manager voice connection (closing the chat window while
            # the pet window records): the manager-wide cleanup below would
            # end the very session the recording runs on. Hand the global
            # identity back to the voice-owning socket and defer teardown to
            # that socket's own disconnect. Validated against the manager
            # lease so a socket that already lost the voice identity (or a
            # manager without the MicLease mixin) never receives the handover.
            voice_handover = None
            if is_current and registered_voice is not None and lanlan_name in session_manager:
                manager_lease_id = getattr(
                    session_manager[lanlan_name],
                    "_voice_lease_connection_id",
                    None,
                )
                if (manager_lease_id == str(registered_voice[0])
                        and window.matches(registered_voice[1], lanlan_name, session_manager[lanlan_name])):
                    voice_handover = registered_voice
            icebreaker_session_id = ""
            if is_current and voice_handover is None and lanlan_name in session_manager:
                icebreaker_session_id = get_active_icebreaker_route_session_id(lanlan_name)
            if is_current:
                if voice_handover is not None:
                    # The voice-owning socket becomes the current socket: its
                    # later disconnect then performs the full teardown, and
                    # its non-voice messages work again (it is the only
                    # remaining window for this character).
                    session_id[lanlan_name] = voice_handover[0]
                else:
                    session_id.pop(lanlan_name, None)

        if is_current and icebreaker_session_id:
            try:
                finalize_icebreaker_route(
                    lanlan_name,
                    session_id=icebreaker_session_id,
                    reason="websocket_disconnect",
                )
            except Exception as exc:  # noqa: BLE001
                logger.debug("[icebreaker] finalize on ws disconnect failed: %s", exc)

        # A superseded socket that still held the manager voice identity (the
        # recording window is killed while a newer chat window is current):
        # nobody else will ever revoke that lease. Every branch below is gated
        # on is_current, and the current socket's own cleanup would end the
        # shared session. Left alone, the dead socket's turn keeps an armed
        # realtime dispatch pause (prepare_external_voice_turn -> arbiter
        # pause_dispatch, released only by that turn's final, which can no
        # longer arrive) and the arbiter worker parks before dequeuing with no
        # timeout, so every later response on the surviving session hangs; the
        # independent-ASR provider transport also stays connected mid-turn.
        # Release just the voice lease here -- abort the ASR turn and park the
        # lease at owner "none" -- and leave the shared session to the socket
        # that owns it. The manager re-validates the connection id, so a socket
        # that already lost the identity to a newer claim never clears the
        # winner's lease, and managers without the MicLease mixin no-op.
        if detached or (not is_current and departed_voice_owner):
            live = getattr(recorder, "session", None)
            try:
                if binding is not None and binding.before_bind and voice_handover is None:
                    # cleanup revokes this reservation before its first await.
                    # Otherwise prepare_runtime can overwrite a reconnect with
                    # the dead page while the old recorder is being released.
                    binding = None
                    await routed.cleanup(expected_websocket=websocket, expected_session=None)
            finally:
                released = await _release_voice_bindings(recorder, routed)
            # An expired fixed page may have lost its display binding while
            # its original call is still live. Revocation can yield to a
            # new controller, microphone claim or session on that manager.
            if (released and is_current and live is not None
                    and recorder.session is live and recorder.input_mode == "audio"
                    and not recorder._voice_lease_connection_id
                    and get_session_id().get(lanlan_name) is None
                    and (recorder.websocket is None or recorder.websocket is websocket)):
                await recorder.cleanup(expected_websocket=websocket, expected_session=live)

        if is_current and pinned and session_manager.detached_text is not None and voice_handover is None:
            # Vacancy recovery may still be waiting for the settings lock.
            # Do not block the departing endpoint or retire a reader's session.
            recovery = _terminal.expiry_recovery
            if recovery is not None and not recovery.done():
                recovery.add_done_callback(lambda _: _fire_task(session_manager.retire_detached_text(get_session_id())))
            else:
                await session_manager.retire_detached_text(get_session_id())
        elif is_current and routed is not None:
            if voice_handover is not None:
                # Deferred teardown: keep the session/ASR alive for the
                # recorder and repoint the manager websocket at it so
                # statuses and responses reach the only remaining window.
                # Guarded so a newer socket that already re-claimed the
                # manager reference is never clobbered (mirrors cleanup's
                # expected_websocket race protection).
                owner_id, owner_websocket = voice_handover
                async with (getattr(routed, "websocket_lock", None) or nullcontext()):
                    if (session_manager.get(lanlan_name) is routed
                            and get_session_id().get(lanlan_name) == owner_id
                            and _voice_connection_sockets.get(lanlan_name) is voice_handover
                            and routed._voice_lease_connection_id == str(owner_id)
                            and window.matches(owner_websocket, lanlan_name, routed)
                            and (routed.websocket is websocket or routed.websocket is None)):
                        routed.websocket = owner_websocket
                        logger.info("[%s] retained the recording window after display disconnect", lanlan_name)
            elif not detached:
                await routed.cleanup(expected_websocket=websocket)
            elif binding is not None:
                # An idle replacement inherited only the display. Do not
                # issue a manager-wide end for a connection it never started.
                lock = getattr(routed, "websocket_lock", None) if binding.idle else None
                async with (lock or nullcontext()):
                    if (get_session_id().get(lanlan_name) is None
                            and session_manager.get(lanlan_name) is routed
                            and binding.matches(routed, websocket)):
                        if binding.idle:
                            routed.websocket = None
                        else:
                            await routed.cleanup(expected_websocket=websocket, expected_session=routed.session)
        try:
            # The controller left while another terminal was queued: hand it
            # control now that the ordinary disconnect cleanup is done.
            await _terminals.finish_departure(_terminal_departure)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[%s] handing control after disconnect failed: %s", lanlan_name, exc)
        if control_cancellation is not None:
            raise control_cancellation
