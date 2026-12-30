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
"""Live input streaming for ``LLMSessionManager``: screen/audio stream
intake, hot-swap cache flushes, and stream-time turn-end
bookkeeping.

Method-only mixin: every instance attribute is assigned in
``LLMSessionManager.__init__`` (``main_logic.core.manager``).
"""

import asyncio
import json
import time
from .reply_turn import ReplyTurnCoordinator, TextSubmissionSuperseded
from .session_records import AttachmentRequest, INPUT_DISPATCH_DEFERRED, SessionIdentity
from websockets import exceptions as web_exceptions
from config.ws_events import WsEventType
from utils.screenshot_utils import overlay_avatar_annotation
from main_logic.omni_realtime_client import OmniRealtimeClient
from main_logic.omni_offline_client import OmniOfflineClient
from main_logic.turn_context import prepare_duplex_cards, retract_notices_on_record, with_task_note
from main_logic.music_context import bind_listening_packet, reset_listening_packet
from main_logic.session_state import (
    ProactivePhase,
    SessionEvent,
    begin_manager_session_start,
    end_manager_session_start,
    rotate_manager_speech_id,
    session_reply_in_progress,
    set_manager_session_ready,
)
from services.chat_sync.source import is_chat_input_source, mark_turn_origin
from utils.external_route_registry import RouteClaim
from utils.language_utils import get_global_language_full
from uuid import uuid4
from ._shared import (
    _reply_observation_owner,
    _TEXT_SESSION_INPUT_TYPES,
    _MAX_CLIENT_STICKER_ITEMS,
    _MAX_QUEUED_STICKER_ITEMS,
    _INTERNAL_STICKER_BATCH_TOKEN,
    _RESERVED_TEXT_ORDER,
    _TEXT_SOURCE_SOCKET,
    _MAX_UNCAPTIONED_REQUESTS,
    _IMAGE_INPUT_TYPES,
    _LIVE_VISION_STREAM_INPUT_TYPES,
    _LIVE_VISION_RECENT_SECONDS,
    _is_live_share_frame,
    FRONTEND_START_SESSION_TIMEOUT_SECONDS,
    logger,
)

# Late-binding read point for symbols that tests rebind on the facade via
# ``monkeypatch.setattr("main_logic.core.<attr>", ...)``. Do NOT from-import
# those names here: a from-import snapshots the value at import time and the
# facade patch would no longer reach this module's methods.
from main_logic import core as _core_facade


class StreamingMixin:
    """Live input streaming methods (see module docstring)."""

    def _input_controller(self, message):
        """Preserve a server-captured grant across startup and pending-input replay."""
        if getattr(self, "_role_runtime", None) is None:
            return None
        from main_logic.role_runtime.action_confirm import Controller

        received = message.get("_local_controller")
        return received if isinstance(received, Controller) else Controller(self)

    @staticmethod
    def _user_input_ingress_time(message: dict) -> float:
        """Return the server-captured ingress time, or sample a safe fallback."""
        captured_at = message.get("_user_input_ingress_time")
        if isinstance(captured_at, (int, float)):
            return float(captured_at)
        return time.time()

    @staticmethod
    def _is_sticker_stream_message(message: dict) -> bool:
        """Whether a ``stream_data`` text frame represents user-sent chat stickers."""
        if not isinstance(message, dict) or message.get("input_type") != "text":
            return False
        if message.get("input_kind") == "sticker":
            return True
        raw_items = message.get("sticker_items")
        return isinstance(raw_items, list) and len(raw_items) > 0

    @staticmethod
    def _extract_sticker_items(message: dict, *, max_items: int | None = None) -> list[dict]:
        """Extract bounded sticker descriptors from a sticker ``stream_data`` frame."""
        raw_items = message.get("sticker_items")
        # Only our own replay contains already-normalized items from several
        # submissions. Never accept an attachment owner from a wire descriptor.
        if message.get("_internal_sticker_batch") is _INTERNAL_STICKER_BATCH_TOKEN:
            limit = _MAX_QUEUED_STICKER_ITEMS if max_items is None else max_items
            return raw_items[:limit]
        if max_items is None:
            max_items = _MAX_CLIENT_STICKER_ITEMS
        out: list[dict] = []
        if isinstance(raw_items, list):
            for entry in raw_items[:max_items]:
                if isinstance(entry, str) and entry.strip():
                    out.append({"id": entry.strip()})
                elif isinstance(entry, dict):
                    sid = str(entry.get("id") or entry.get("sticker_id") or "").strip()
                    label = str(entry.get("label") or "").strip()
                    desc = str(entry.get("description") or "").strip()
                    if sid or label or desc:
                        out.append({"id": sid, "label": label, "description": desc})
        if not out:
            fallback_label = str(message.get("memory_text") or "").strip()
            fallback_desc = str(message.get("data") or "").strip()
            if fallback_label or fallback_desc:
                out.append({"id": "", "label": fallback_label, "description": fallback_desc})
        owner = message.get("_attachment_request_id", message.get("request_id"))
        if owner:
            for item in out:
                item["_attachment_request_id"] = str(owner)
        return out

    @staticmethod
    def _sticker_owners(items: list[dict]) -> set[str]:
        return {owner for item in items if (owner := item.get("_attachment_request_id"))}

    def _limit_sticker_batch(self, items: list[dict]) -> None:
        """Keep photos with retained stickers, even for a partially clipped request."""
        if len(items) > _MAX_QUEUED_STICKER_ITEMS:
            clipped = items[_MAX_QUEUED_STICKER_ITEMS:]
            del items[_MAX_QUEUED_STICKER_ITEMS:]
            for owner in self._sticker_owners(clipped) - self._sticker_owners(items):
                self.discard_text_attachments(owner)

    def _is_speaking_for_sticker(
        self,
        *,
        in_own_setup: bool = False,
        own_reply_turn=None,
    ) -> bool:
        """True while the assistant is still generating text or TTS audio for a turn.

        Once TTS generation emits ``audio_done`` (or immediately at turn end when
        TTS is disabled / ``dummy_tts_worker`` / unused for the turn), the
        assistant is considered done speaking so queued stickers flush promptly
        without waiting for client speaker playback to drain.
        """
        if session_reply_in_progress(getattr(self, "session", None)):
            return True
        open_reply = getattr(self, "_open_reply_turn", None)
        if open_reply is not None and open_reply is not own_reply_turn:
            return True
        state = getattr(self, "state", None)
        proactive_phase = getattr(state, "phase", ProactivePhase.IDLE)
        if proactive_phase in (ProactivePhase.PHASE2, ProactivePhase.COMMITTING) or (
            proactive_phase is ProactivePhase.PHASE1
            and getattr(state, "proactive_sid", None) is not None
        ):
            return True
        setup_depth = int(getattr(self, "_reply_setup_depth", 0) or 0)
        if setup_depth > (1 if in_own_setup else 0):
            return True
        return self._is_tts_generating()

    def _is_tts_generating(self) -> bool:
        """True while TTS still owes audio for the current speech id."""
        tts_thread = getattr(self, "tts_thread", None)
        current_sid = getattr(self, "current_speech_id", None)
        pending_tts_chunks = getattr(self, "tts_pending_chunks", None) or ()
        has_pending_tts_for_sid = bool(current_sid) and (
            any(
                isinstance(entry, tuple) and len(entry) >= 1 and entry[0] == current_sid
                for entry in pending_tts_chunks
            )
            or bool(getattr(self, "_tts_done_pending_until_ready", False))
        )
        tts_active_for_sid = (
            getattr(self, "_tts_replay_speech_id", None) == current_sid
            or has_pending_tts_for_sid
        )
        return bool(
            bool(getattr(self, "use_tts", False))
            and bool(getattr(self, "_tts_completion_supported", True))
            and bool(getattr(self, "_tts_audio_output_supported", True))
            and tts_thread is not None
            and tts_thread.is_alive()
            and current_sid
            and tts_active_for_sid
            and getattr(self, "_tts_audio_done_speech_id", None) != current_sid
        )

    def _clear_pending_stickers(self) -> None:
        """Drop any queued non-interrupting stickers on session end or reset."""
        pending = getattr(self, "_pending_sticker_items", None)
        if isinstance(pending, list):
            for owner in self._sticker_owners(pending):
                self.discard_text_attachments(owner)
            pending.clear()
        self._pending_sticker_meta = None
        self._pending_sticker_flush_scheduled = False
        self._pending_sticker_epoch = int(getattr(self, "_pending_sticker_epoch", 0) or 0) + 1

    def _enqueue_deferred_stickers(self, message: dict, *, items: list[dict] | None = None) -> int:
        """Merge a sticker batch into the non-interrupting queue while she speaks."""
        pending = getattr(self, "_pending_sticker_items", None)
        if not isinstance(pending, list):
            pending = []
            self._pending_sticker_items = pending
        previous = len(pending)
        pending.extend(items if items is not None else self._extract_sticker_items(message))
        self._limit_sticker_batch(pending)
        if len(pending) == previous:
            return previous
        self._pending_sticker_meta = {
            "source": str(message.get("source") or "").strip(),
            "request_id": message.get("request_id"),
            "_user_input_ingress_time": self._user_input_ingress_time(message),
        }
        return len(pending)

    def _requeue_deferred_stickers_front(
        self,
        items: list[dict],
        message: dict,
        *,
        expected_epoch: int | None = None,
    ) -> int:
        """Return already-extracted sticker items to the front of the deferred queue."""
        if not getattr(self, "is_active", False) or not isinstance(
            getattr(self, "session", None), OmniOfflineClient
        ):
            return 0
        if (
            expected_epoch is not None
            and int(getattr(self, "_pending_sticker_epoch", 0) or 0) != expected_epoch
        ):
            return 0
        pending = getattr(self, "_pending_sticker_items", None)
        if not isinstance(pending, list):
            pending = []
            self._pending_sticker_items = pending
        if items:
            pending[:0] = items
            self._limit_sticker_batch(pending)
        if getattr(self, "_pending_sticker_meta", None) is None:
            self._pending_sticker_meta = {
                "source": str(message.get("source") or "").strip(),
                "request_id": message.get("request_id"),
                "_user_input_ingress_time": self._user_input_ingress_time(message),
            }
        return len(pending)

    async def _resolve_sticker_items_text(self, items: list[dict]) -> tuple[str, str, int]:
        """Resolve sticker items to ``(prompt_text, memory_text, count)`` off-loop."""
        if not items:
            return "", "", 0
        items = [{k: v for k, v in item.items() if k in ("id", "label", "description")} for item in items]
        language = getattr(self, "user_language", None)
        cm = getattr(self, "_config_manager", None)
        if cm is not None and getattr(cm, "user_stickers_dir", None) is not None:
            from utils.user_sticker_store import get_user_sticker_store

            store = get_user_sticker_store(cm)
            return await asyncio.to_thread(
                store.resolve_stickers_for_prompt,
                items,
                language=language,
            )
        from config.prompts.prompts_sticker import build_sticker_turn_text

        prompt_text, memory_text = build_sticker_turn_text(items, language=language)
        return prompt_text, memory_text, len(items) if prompt_text else 0

    def _note_tts_audio_generation_done(self, speech_id: str | None) -> None:
        """Mark TTS audio generation done for ``speech_id`` and release queued stickers."""
        if speech_id:
            self._tts_audio_done_speech_id = speech_id
        pending = getattr(self, "_pending_sticker_items", None)
        if pending and not self._is_speaking_for_sticker():
            self._schedule_deferred_sticker_flush()

    def _on_proactive_done_for_stickers(self, _event, _payload) -> None:
        """Release queued stickers once an active proactive delivery finishes."""
        if getattr(self, "_pending_sticker_items", None) and not self._is_speaking_for_sticker():
            self._schedule_deferred_sticker_flush()

    def _schedule_deferred_sticker_flush(self) -> None:
        """Schedule one GC-safe background task to flush merged queued stickers."""
        pending = getattr(self, "_pending_sticker_items", None)
        if (
            not pending
            or getattr(self, "_pending_sticker_flush_scheduled", False)
            or not getattr(self, "is_active", False)
            or not isinstance(getattr(self, "session", None), OmniOfflineClient)
        ):
            return
        self._pending_sticker_flush_scheduled = True
        epoch = getattr(self, "_pending_sticker_epoch", 0)
        fire = getattr(self, "_fire_task", None)
        if callable(fire):
            fire(self._flush_deferred_stickers(epoch))
        else:
            bg = getattr(self, "_bg_tasks", None)
            if not isinstance(bg, set):
                bg = set()
                self._bg_tasks = bg
            task = asyncio.create_task(self._flush_deferred_stickers(epoch))
            bg.add(task)
            task.add_done_callback(bg.discard)

    async def _flush_deferred_stickers(self, epoch: int | None = None) -> None:
        """Flush all stickers queued during the previous reply as one merged turn."""
        if epoch is None:
            epoch = getattr(self, "_pending_sticker_epoch", 0)
        merged_message = {}
        try:
            # Yield once so finalize/audio_done bookkeeping settles cleanly before starting.
            await asyncio.sleep(0)
            if epoch != getattr(self, "_pending_sticker_epoch", 0):
                return
            if not getattr(self, "is_active", False) or not isinstance(
                getattr(self, "session", None), OmniOfflineClient
            ):
                return
            if self._is_speaking_for_sticker():
                return
            from utils.external_route_registry import get_active_external_route
            from utils.theater_activity import is_theater_active

            character = getattr(self, "lanlan_name", "")
            if character and (is_theater_active(character) or get_active_external_route(character) is not None):
                self._clear_pending_stickers()
                return
            pending = getattr(self, "_pending_sticker_items", None)
            if not pending:
                return
            self._pending_sticker_flush_scheduled = True
            batch = list(pending)
            meta = dict(getattr(self, "_pending_sticker_meta", None) or {})
            pending.clear()
            self._pending_sticker_meta = None
            merged_message = {
                "action": "stream_data",
                "input_type": "text",
                "input_kind": "sticker",
                "no_interrupt": True,
                "_internal_sticker_batch": _INTERNAL_STICKER_BATCH_TOKEN,
                "sticker_items": batch,
                "data": "",
                **{k: v for k, v in meta.items() if v is not None and v != ""},
            }
            logger.debug("[%s] Flushing %d deferred stickers as one merged turn", character, len(batch))
            await self._process_stream_input(merged_message)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(
                "[%s] Failed to flush deferred stickers: %s",
                getattr(self, "lanlan_name", ""),
                type(exc).__name__,
            )
        finally:
            same_queue = epoch == getattr(self, "_pending_sticker_epoch", 0)
            if same_queue:
                self._pending_sticker_flush_scheduled = False
            # A failed batch waits for the next input or idle signal. Retrying
            # it in this finally block would spin on a persistent resolver error.
            if (
                same_queue and not merged_message.get("_stickers_restored")
                and getattr(self, "_pending_sticker_items", None)
                and getattr(self, "is_active", False)
                and isinstance(getattr(self, "session", None), OmniOfflineClient)
                and not self._is_speaking_for_sticker()
            ):
                self._schedule_deferred_sticker_flush()

    async def _send_sticker_status_ack(self, status_type: str, *, reason: str, request_id=None, queued_count: int = 0) -> None:
        """Best-effort WebSocket notice for deferred or voice-blocked stickers."""
        ws = getattr(self, "websocket", None)
        if not ws or not hasattr(ws, "client_state"):
            return
        try:
            if ws.client_state != ws.client_state.CONNECTED:
                return
            event = status_type if isinstance(status_type, WsEventType) else WsEventType(status_type)
            payload = event.frame(reason=reason)
            if request_id:
                payload["request_id"] = request_id
            if queued_count > 0:
                payload["queued_count"] = queued_count
            await ws.send_json(payload)
        except Exception as exc:
            # Best-effort WebSocket notice: a disconnected or closing socket must never break input handling.
            logger.debug(
                "[%s] Failed to send sticker status ack (%s): %s",
                getattr(self, "lanlan_name", ""),
                status_type,
                type(exc).__name__,
            )

    def note_stream_input_ingress(self, message: dict) -> bool:
        """Record nonblank text/image input before fallible staging."""
        input_type = message.get("input_type")
        if input_type == "text":
            if self._is_sticker_stream_message(message) and self._extract_sticker_items(message):
                self.note_user_engagement(at=self._user_input_ingress_time(message))
                return True
            memory_text = self._clean_frontend_memory_text(
                message.get("memory_text")
            )
            content = memory_text or message.get("data")
        elif input_type in {"avatar_drop_image", "user_image"}:
            content = message.get("data")
        else:
            return False

        if isinstance(content, str):
            has_content = bool(content.strip())
        elif isinstance(content, (bytes, bytearray)):
            has_content = bool(content)
        else:
            has_content = False
        if not has_content:
            return False

        self.note_user_engagement(
            at=self._user_input_ingress_time(message)
        )
        return True

    def _emit_cooldown_turn_end_if_needed(self):
        """Deduplicated turn_end emission during cooldown, at most once per second. Returns True when currently cooling down."""
        if not self._memory_error_retry_after or time.time() >= self._memory_error_retry_after:
            return False
        now = time.time()
        if now - self._last_cooldown_turn_end_time >= 1.0:
            self._last_cooldown_turn_end_time = now
            time_left = int(self._memory_error_retry_after - now)
            self._fire_task(self.send_status(json.dumps({
                "code": "MEMORY_SERVER_COOLDOWN",
                "details": {"wait_time": time_left}
            })))
            turn_end_msg = WsEventType.SYSTEM.frame(data='turn end')
            self._note_turn_toolkit_state(turn_end_msg)
            if self._close_turn_tool_state():
                turn_end_msg['acted_through_tools'] = True
            self.sync_message_queue.put(turn_end_msg)
            # Called unbound on objects that do not mix this class in (test doubles), so
            # reach the sender through the class when the instance does not carry it.
            sender = getattr(self, '_send_cooldown_turn_end', None)
            coro = (
                sender(turn_end_msg)
                if callable(sender)
                else StreamingMixin._send_cooldown_turn_end(self, turn_end_msg)
            )
            self._fire_task(coro)
        return True

    async def _send_cooldown_turn_end(self, turn_end_msg: dict) -> None:
        """Deliver a cooldown turn end through the session's output; failure never picks another one.

        A desktop output keeps the legacy frame (no request id), as before the output port existed.
        """
        try:
            await self._get_dialogue_output().send_turn_end(
                turn_end_msg, desktop_payload=WsEventType.SYSTEM.frame(data='turn end'),
            )
        except Exception as exc:
            logger.error("Cooldown turn-end delivery failed (exc_type=%s)", type(exc).__name__)
    
    async def _flush_pending_input_data(self):
        """Send the cached input data to the session"""
        # A realtime -> offline attachment handoff must stage the attachment
        # before inputs that arrived while the replacement session was
        # starting. ``start_session`` normally flushes as soon as the session
        # becomes ready; defer that nested flush until the owning attachment
        # finishes its one-shot ``stream_image`` call.
        if getattr(self, "_deferred_pending_input_flush_count", 0) > 0:
            return
        async with self.input_cache_lock:
            if getattr(self, "_pending_input_flush_active", False):
                return
            if not self.pending_input_data:
                return
            self._pending_input_flush_active = True
            idle_event = asyncio.Event()
            self._pending_input_flush_idle_event = idle_event

        def release_gate():
            if getattr(self, "_pending_input_flush_idle_event", None) is idle_event:
                self._pending_input_flush_active = False
                self._pending_input_flush_idle_event = None
            # Rollback precedes this signal, including on cancellation.
            idle_event.set()

        try:
            while True:
                async with self.input_cache_lock:
                    if not self.pending_input_data:
                        release_gate()
                        return
                    # Drain atomically, then process outside this lock. One-shot
                    # image attachments may need _ensure_offline_session_for_text_input(),
                    # whose handoff reacquires input_cache_lock; awaiting that
                    # path while still holding the lock would deadlock.
                    pending_messages = list(self.pending_input_data)
                    self.pending_input_data.clear()
                    self._pending_input_flush_batch = tuple(pending_messages)

                # Once detached from ``pending_input_data``, this local batch
                # owns every message until each item reaches a terminal handling
                # point. Cancellation/session teardown must put the untouched
                # suffix back ahead of live inputs queued while the flush was
                # active; otherwise startup cancellation silently loses input.
                next_unprocessed = 0
                try:
                    if not self.session or not self.is_active:
                        return

                    # Buffering (_stream_data_now) does not know whether the final session will be voice or
                    # text. If a voice session starts successfully, flushing buffered plain text directly
                    # into _process_stream_data_internal would switch the newly ready voice
                    # session to text; continue dropping plain text. avatar_drop_image/user_image,
                    # however, are explicit one-shot attachments and must retain their offline-vision contract. screen /
                    # camera continue using valid realtime paths. Audio never appears during buffering.
                    # Symmetrically, live share frames buffered while the session was rebuilt as text are
                    # stale environment frames, not attachments: a text session would keep them as the
                    # user's next message images and resend them on every later turn.
                    dropped_text_for_voice = 0
                    dropped_live_frames_for_text = 0
                    for index, message in enumerate(pending_messages):
                        msg_input_type = message.get("input_type")
                        # Keep the current item in the rollback window until
                        # the provider dispatch boundary is reached. Several
                        # text/image paths await preparation first (for
                        # example Focus scoring), so advancing this cursor at
                        # loop entry would lose an item when that await is
                        # cancelled.
                        def mark_dispatch_attempted() -> None:
                            nonlocal next_unprocessed
                            next_unprocessed = index + 1

                        try:
                            if msg_input_type == "audio":
                                # Queue admission is the audio dispatch
                                # boundary; the queue worker owns the later
                                # provider handoff.
                                mark_dispatch_attempted()
                                await self._enqueue_audio_stream_data(message)
                            else:
                                if (
                                    isinstance(self.session, OmniRealtimeClient)
                                    and msg_input_type == "text"
                                ):
                                    self.note_stream_input_ingress(message)
                                    dropped_text_for_voice += 1
                                    next_unprocessed = index + 1
                                    continue
                                if (
                                    _is_live_share_frame(message)
                                    and self._live_share_frame_targets_text_session()
                                ):
                                    dropped_live_frames_for_text += 1
                                    next_unprocessed = index + 1
                                    continue
                                result = await self._process_stream_input(
                                    message,
                                    on_dispatch_attempted=mark_dispatch_attempted,
                                )
                                if result is INPUT_DISPATCH_DEFERRED:
                                    return  # finally restores this item and its suffix.
                                # A normal early return (validation failure or
                                # an intentional drop) is terminal handling,
                                # even though it never reaches a provider.
                                next_unprocessed = index + 1
                        except asyncio.CancelledError:
                            raise
                        except Exception as e:
                            # The message was attempted and is now terminally
                            # failed. Retrying it at the queue head would block
                            # every later cached/live input indefinitely; drop
                            # only this item and preserve batch ordering.
                            next_unprocessed = index + 1
                            logger.error(
                                "💥 发送缓存的输入数据失败，丢弃当前消息: %s",
                                e,
                            )
                            continue
                    if dropped_text_for_voice:
                        logger.info(
                            "[%s] _flush_pending_input_data: dropped %d cached text "
                            "message(s) because final session is voice mode",
                            self.lanlan_name,
                            dropped_text_for_voice,
                        )
                    if dropped_live_frames_for_text:
                        logger.info(
                            "[%s] _flush_pending_input_data: dropped %d cached live share "
                            "frame(s) because final session is text mode",
                            self.lanlan_name,
                            dropped_live_frames_for_text,
                        )
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    logger.error(f"💥 发送缓存的输入数据失败: {e}")
                    return
                finally:
                    unprocessed = pending_messages[next_unprocessed:]
                    if unprocessed:
                        async with self.input_cache_lock:
                            # A generator: a comprehension in this finally breaks the Nuitka build.
                            self.pending_input_data[0:0] = (
                                item for item in unprocessed
                                if item.get("input_type") not in _IMAGE_INPUT_TYPES or "data" in item
                            )
                    self._pending_input_flush_batch = ()
        finally:
            async with self.input_cache_lock:
                release_gate()
    
    def _live_share_frame_targets_text_session(self) -> bool:
        """Whether a live share frame would land in the text session's attachment queue.

        Independent ASR stages live frames in Core even over an offline
        session (voice mode), so only the plain text mode counts here.
        """
        return (
            isinstance(self.session, OmniOfflineClient)
            and getattr(self, "_asr_route_mode", "blocked") != "independent"
        )

    def should_order_visual_attachment(self, message: dict) -> bool:
        """Identify manual attachments that must finish before their caption."""
        return (
            message.get("input_type") in _LIVE_VISION_STREAM_INPUT_TYPES
            and not _is_live_share_frame(message)
            and self._live_share_frame_targets_text_session()
        )

    def photo_restarts_session(self, message: dict) -> bool:
        """Whether this paired screenshot has to bring the text session back up.

        Like a pasted image it is then handled in wire order. In the background
        its caption would be buffered and replayed while it is still decoding.
        """
        return (
            message.get("input_type") in _LIVE_VISION_STREAM_INPUT_TYPES
            and message.get(AttachmentRequest) is not None
            and self.session is None
        )

    def _is_stale_live_share_frame(self, message: dict) -> bool:
        """A live share frame that reached the server before the last ``screen_share_stopped``."""
        if not _is_live_share_frame(message):
            return False
        captured_at = message.get("_visual_input_ingress_time")
        return (
            isinstance(captured_at, (int, float))
            and float(captured_at) <= getattr(self, "_live_share_stopped_at", 0.0)
        )

    def handle_screen_share_stopped(self) -> None:
        """Forget live share frames once the frontend reports that the share ended.

        Frames still buffered, replaying or validating carry an earlier
        router ingress time and are dropped by ``_is_stale_live_share_frame``;
        frames already cached for later turns are cleared here. A text
        session never holds live frames (they are dropped on arrival), and
        user attachments are not touched: live frames carry no
        ``request_id``, a screenshot the user attached does.

        Frames already owned by an independent-ASR turn in progress stay
        with it: they were captured while the share was on, during the
        user's own utterance. Stopping a share is not a consent revocation.
        """
        self._live_share_stopped_at = time.monotonic()
        # A screen read's evidence (frames, window list, snapshot ids) may
        # show the ended share; a share picked next can show another source.
        # Void it, as for an in-place tab switch, but leave consent and
        # proactive rounds alone: the revocation epoch does not move.
        # (Done here rather than with screen_inspection._void_captures, which
        # first resolves the current owner.)
        state = getattr(self, "_screen_inspection_state", None)
        if isinstance(state, dict) and isinstance(state.get("images"), dict):
            state["images"].clear()
        self._screen_inspection_scope_epoch = getattr(self, "_screen_inspection_scope_epoch", 0) + 1
        # Independent ASR keeps the latest live frame for the next voice turn.
        self._discard_independent_live_frames()
        discard = getattr(self.session, "discard_live_share_frames", None)
        if callable(discard):
            try:
                discard()
            except Exception:
                logger.warning(
                    "[%s] failed to discard cached live share frames",
                    self.lanlan_name,
                    exc_info=True,
                )

    def _live_vision_recent(self) -> bool:
        """Whether the session took in a live screen or camera frame moments ago.

        True while a share is on (frames keep arriving) and for a short
        while after the last one; false once the frontend reported the
        share stopped. Memory uses it only as a note on what the user said
        meanwhile: such a line may be about what was on the screen.
        """
        last = getattr(self, "_last_live_vision_frame_at", 0.0)
        return (
            last > getattr(self, "_live_share_stopped_at", 0.0)
            and time.monotonic() - last <= _LIVE_VISION_RECENT_SECONDS
        )

    def _should_drop_live_vision_stream(self, input_type: str | None) -> bool:
        """Deliberately checked at each stream boundary; callers may enter below stream_data."""
        return input_type in _LIVE_VISION_STREAM_INPUT_TYPES and self.is_goodbye_silent()

    def pair_visual_input(self, message: dict, *, waiting=None, websocket=None) -> AttachmentRequest | None:
        """Share a receipt between photos and their caption before scheduling either."""
        key = message.get("_attachment_request_id", message.get("request_id"))
        if not key or AttachmentRequest in message:
            return None
        if waiting is None:
            # Direct Core callers have no socket receive loop to pair their frames.
            waiting = self.__dict__.setdefault("_awaiting_caption", {})
        kind = message.get("input_type")
        if kind == "text":
            # A text can wait for an image_only upload without owning a photo.
            # Its notice still belongs to the socket that submitted the text.
            request = waiting.pop(key, None)
            if websocket is not None or request is not None:
                message.setdefault(_TEXT_SOURCE_SOCKET, websocket if websocket is not None else self.websocket)
            if request is not None:
                message[AttachmentRequest] = request
        elif (
            kind in _IMAGE_INPUT_TYPES and message.get("input_kind") != "image_only"
            and not _is_live_share_frame(message)
        ):
            request = message[AttachmentRequest] = waiting.setdefault(key, AttachmentRequest())
            if self._live_share_frame_targets_text_session():
                # The router can queue a photo as soon as the offline client
                # is installed, even before startup opens the input gate.
                request.schedule_image(self)
            if len(waiting) > _MAX_UNCAPTIONED_REQUESTS:
                oldest = next(iter(waiting))
                waiting.pop(oldest).retired = True
                self.discard_text_attachments(oldest)
        return message.get(AttachmentRequest)

    async def _abandon_photo_caption(
        self, message, *, session=None, context_job=None, reply_turn=None,
    ):
        key = message.get("_attachment_request_id", message.get("request_id"))
        request = message.get(AttachmentRequest)
        if request is not None:
            request.retired = True
            if request.client is not None:
                session = request.client()
        if key and session is not None:
            self._discard_request_staged_images(key, target_session=session)
        await ReplyTurnCoordinator.for_manager(self).abandon_superseded_input(
            message.get("request_id"), source_socket=message.get(_TEXT_SOURCE_SOCKET),
            context_job=context_job, reply_turn=reply_turn,
        )

    async def stream_after_attachments(
        self, message: dict, pending, session, *, source_socket=None,
    ):
        """Keep caption order while waiting for the client's outstanding photos."""
        caption = message.get("input_type") == "text"
        if caption and source_socket is not None:
            message = {**message, _TEXT_SOURCE_SOCKET: source_socket}
        if self.session is session and pending:
            if caption:
                coordinator = ReplyTurnCoordinator.for_manager(self)
                order = None
                if not self._is_sticker_stream_message(message):
                    order = coordinator.next_text_input()
                    message = {**message, _RESERVED_TEXT_ORDER: order}
                if not await coordinator.wait_for_photos(session, order, pending):
                    await self._abandon_photo_caption(message, session=session)
                    return
            else:
                # Preserve upload order without propagating cancellation.
                await asyncio.wait(pending)
        if self.session is session:
            await self.stream_data(message)
        elif caption:
            await self._abandon_photo_caption(message, session=session)
        elif (request := message.get(AttachmentRequest)) is not None:
            request.retired = True

    async def _discard_undelivered_attachment(self, message, *, on_dispatch_attempted=None):
        """Close a rejected photo or caption before dispatch, not a deferred replay."""
        request = message.get(AttachmentRequest)
        if message.get("input_type") in _IMAGE_INPUT_TYPES:
            # A direct Core call can hit the silence guard before pairing.
            if request is None:
                request = self.pair_visual_input(message.copy())
            if request is not None:
                request.retired = True
        elif request is not None and message.get("input_type") == "text":
            if callable(on_dispatch_attempted):
                on_dispatch_attempted()
            await self._abandon_photo_caption(message)

    async def _auto_start_stream_session(self, message, *, check_socket=False, on_dispatch_attempted=None):
        """Start for live or replayed input. Only the dispatch path checks the socket."""
        # A preceding picture may have been dropped while its caption waited
        # for the same cache lock. Check before starting another session.
        request = message.get(AttachmentRequest)
        if request is not None and not request.matches(self):
            return False
        input_type = message.get("input_type")
        # A paired screen/camera frame is a photo the user attached to a
        # message, never a live share frame. Starting for it keeps the photo
        # and its caption together, exactly like a pasted image.
        if input_type in _LIVE_VISION_STREAM_INPUT_TYPES and request is None:
            return False
        if self._emit_cooldown_turn_end_if_needed() or self._session_start_circuit_open:
            return False
        socket = self.websocket
        if check_socket:
            state = getattr(socket, "client_state", None)
            if socket is None or (state is not None and state != state.CONNECTED):
                logger.error("WebSocket 未连接，无法自动启动会话")
                self.sync_message_queue.put({"type": "system", "data": "websocket disconnected"})
                return False

        mode = "text" if input_type in _TEXT_SESSION_INPUT_TYPES or request is not None else "audio"
        logger.info(f"Session 不可用，根据输入类型 {input_type} 自动创建 session")
        try:
            await self.start_session(socket, new=False, input_mode=mode)
        except asyncio.CancelledError as exc:
            if self._consume_start_retirement_cancellation(exc):
                return False
            # An interrupted replay puts the current item back at the head.
            if not callable(on_dispatch_attempted) and input_type in _IMAGE_INPUT_TYPES:
                await self._discard_undelivered_attachment(message)
            raise
        except Exception:
            # A failed replay drops the attempted item rather than retrying it.
            if request is not None and input_type in _IMAGE_INPUT_TYPES:
                request.retired = True
            raise
        if not self.session or not self.is_active:
            logger.warning("⚠️ Session启动失败，放弃本次数据流")
            return False
        return True

    async def stream_data(self, message: dict):  # Send media data to Core API.
        input_type = message.get("input_type")
        if self._should_drop_live_vision_stream(input_type):
            await self._discard_undelivered_attachment(message)
            return
        if input_type == "audio":
            await self._enqueue_audio_stream_data(message)
            return
        await self._stream_data_now(message)

    def _buffer_stream_input(self, message: dict) -> None:
        self.pending_input_data.append(message)
        # Only a buffered image can follow its caption into a new session.
        request = message.get(AttachmentRequest)
        if request is not None and message.get("input_type") in _IMAGE_INPUT_TYPES:
            request.accept_image()

    async def _stream_data_now(self, message: dict):
        input_type = message.get("input_type")
        if self._should_drop_live_vision_stream(input_type):
            await self._discard_undelivered_attachment(message)
            return
        if input_type in _TEXT_SESSION_INPUT_TYPES:
            # Preserve when the user action reached the server. Session startup,
            # router task scheduling, mode rebuilds, and pending-input flushes
            # may delay actual handling. Preserve a router-provided timestamp;
            # direct/internal callers get a safe fallback sampled here.
            # Copy so callers cannot observe this internal transport metadata.
            message = {
                **message,
                "_user_input_ingress_time": self._user_input_ingress_time(message),
            }
            if input_type == "text" and (controller := self._input_controller(message)) is not None:
                message["_local_controller"] = controller
            # Genuine one-shot input must reset unanswered evidence even if a
            # circuit breaker, failed startup, or final voice-mode flush drops
            # it before the normal text/image processing branches are reached.
            self.note_stream_input_ingress(message)
        elif input_type in _LIVE_VISION_STREAM_INPUT_TYPES:
            # Preserve router ingress ordering across the independent screen /
            # camera tasks and their threaded validation. Direct/internal
            # callers receive a monotonic fallback sampled before any await.
            captured_at = message.get("_visual_input_ingress_time")
            message = {
                **message,
                "_visual_input_ingress_time": (
                    float(captured_at)
                    if isinstance(captured_at, (int, float))
                    else time.monotonic()
                ),
            }
        self.pair_visual_input(message)
        request = message.get(AttachmentRequest)
        if request is not None and not request.matches(self):
            if input_type == "text":
                await self._abandon_photo_caption(message)
            return
        # Slash mini-game shortcuts (/一起看, /足球, etc.) need no LLM session; handle before session-readiness
        # checks, automatic creation, and realtime→offline handoff. Otherwise creation failure
        # disables commands, and typing /一起看 in a voice session would first tear it down.
        text_order = None
        if input_type == "text" and not self._is_sticker_stream_message(message):
            # Reserve live order before the first await. A buffered batch
            # instead owns the dispatch order until its FIFO replay completes.
            message.pop("_text_input_order", None)
            text_order = message.get(_RESERVED_TEXT_ORDER)
            if text_order is None:
                text_order = ReplyTurnCoordinator.for_manager(self).next_text_input()
                message[_RESERVED_TEXT_ORDER] = text_order
            if await self._maybe_handle_mini_game_magic_command(message):
                return
            message.pop(_RESERVED_TEXT_ORDER, None)
        # Check whether session is ready.
        async with self.input_cache_lock:
            if request is not None and input_type in _IMAGE_INPUT_TYPES and not request.matches(self):
                return
            if (
                getattr(self, "_pending_input_flush_active", False)
                or getattr(self, "_pending_input_flush_scheduled", None) is not None
                or getattr(self, "_deferred_pending_input_flush_count", 0) > 0
            ):
                # Replay owns ordering until its current batch finishes. Queue
                # live input behind it instead of racing the same offline
                # session's stream_text/stream_image call.
                self._buffer_stream_input(message)
                return
            if not self.session_ready:
                # Check whether session is starting; buffer only during startup.
                if self._starting_session_count > 0:
                    if input_type == "audio":
                        return
                    # Session starting: buffer input data.
                    self._buffer_stream_input(message)
                    if len(self.pending_input_data) == 1:
                        logger.info("Session正在启动中，开始缓存输入数据...")
                    else:
                        logger.debug(f"继续缓存输入数据 (总计: {len(self.pending_input_data)} 条)...")
                    return

        # Check whether a new session is needed outside the lock (creating under lock risks deadlock).
        if not self.session_ready and self._starting_session_count == 0:
            if not self.session or not self.is_active:
                # External audio routes have first refusal, before the normal
                # session cooldown. Share frames never start a session.
                if input_type not in _TEXT_SESSION_INPUT_TYPES and input_type not in _LIVE_VISION_STREAM_INPUT_TYPES:
                    # A route replaced while deciding is re-asked inside the
                    # registry; an owner that keeps changing drops this frame.
                    claim, _route = await _core_facade.route_external_start_session(
                        self.lanlan_name, {'input_type': 'audio'},
                    )
                    if claim is not RouteClaim.UNCLAIMED:
                        return
                    # The claim check may have suspended: another frame can
                    # have started a session meanwhile. Audio arriving during a
                    # start is dropped, as above; a session that came up is used.
                    if self._starting_session_count > 0:
                        return
                    if self.session_ready or (self.session and self.is_active):
                        await self._process_stream_data_internal(message)
                        return
                if not await self._auto_start_stream_session(message):
                    await self._discard_undelivered_attachment(message)
                    return

        # Only the private live copy carries a reservation into dispatch.
        if text_order is not None:
            message["_text_input_order"] = text_order
        await self._process_stream_input(message)

    async def _ensure_offline_session_for_text_input(
        self,
        input_type: str,
        *,
        request: AttachmentRequest | None = None,
    ) -> bool:
        """Move text/attachment input onto its offline-session contract."""
        if isinstance(self.session, OmniOfflineClient):
            return True
        # Share the gate with _handoff_to_offline_vlm_and_submit. Both replace the current
        # session in place with an offline client, each with an await interval spanning end_session +
        # start_session. Without a shared gate, concurrent handoffs tear down each other's
        # newly created offline session: the later arrival destroys the first one's result, then the first
        # submits to a retired client. Lock order matches lifecycle (handoff gate outside,
        # swap gate inside), without inversion.
        lock = getattr(self, '_multimodal_handoff_lock', None)
        if lock is None:
            lock = asyncio.Lock()
            self._multimodal_handoff_lock = lock
        try:
            await asyncio.wait_for(
                lock.acquire(),
                # Gate holder is rebuilding a session; use the session-startup budget while waiting.
                timeout=FRONTEND_START_SESSION_TIMEOUT_SECONDS,
            )
        except asyncio.TimeoutError:
            # Timeout must not bypass the gate and rebuild independently, exactly the concurrency this gate prevents. Succeed only if the other
            # task already replaced the session with offline (doing the work for us).
            if isinstance(self.session, OmniOfflineClient):
                return request is None or request.matches(self)
            logger.error(
                "💥 %s 等待 offline handoff 闸超时，放弃本次数据流",
                input_type,
            )
            return False
        try:
            # A queued photo must not take over a different live connection
            # or inherit an unrelated offline client that won the gate.
            if request is not None and not request.matches(self):
                return False
            return await self._rebuild_offline_session_for_text_input(input_type, request=request)
        finally:
            lock.release()

    async def _rebuild_offline_session_for_text_input(
        self,
        input_type: str,
        *,
        request: AttachmentRequest | None = None,
    ) -> bool:
        """The handoff body itself; runs holding ``_multimodal_handoff_lock``."""
        # Reread after acquiring the gate: an earlier handoff may already have switched to offline;
        # another teardown would needlessly interrupt a newly built session.
        if isinstance(self.session, OmniOfflineClient):
            return True
        if self.session_start_failure_count >= self.session_start_max_failures:
            logger.error(
                "💥 %s 需要文本模式，但失败次数过多，已停止自动重建",
                input_type,
            )
            return False

        logger.info(
            "%s 需要 OmniOfflineClient，但当前是 %s. 自动重建 session。",
            input_type,
            type(self.session).__name__,
        )
        # Hold the startup guard across end_session's await window. Without
        # this, concurrent microphone work can recreate an audio session before
        # the attachment/text handoff starts its offline replacement.
        async with self.input_cache_lock:
            if request is not None and not request.matches(self):
                return False
            set_manager_session_ready(self, False)
        begin_manager_session_start(self, "text")
        try:
            if self.session:
                # preserve_pending_input: this teardown is a step in replacing the session in place with offline,
                # not ending it. session_ready is already False above, so concurrent text / attachment
                # tasks buffer messages throughout the teardown await interval
                # into pending_input_data. end_session clears this queue by default, silently
                # losing those inputs. After reconstruction,
                # _flush_pending_input_data releases them normally.
                await self.end_session(
                    # by_server=True: this is an internal in-place Realtime → Offline replacement, not
                    # the end of a user session. Default cleanup pushes CHARACTER_LEFT to the frontend;
                    # sending text or dragging an image would make users see character departure before session restart,
                    # potentially triggering frontend chat cleanup. The existing internal idle_session_reset path
                    # suppresses this notification with by_server=True, using the same criterion.
                    by_server=True,
                    reset_starting_count=False,
                    preserve_pending_input=True,
                )
        finally:
            end_manager_session_start(self, reset_count=False)
        # A newer start or promotion during end_session owns the slot.
        if request is not None and (
            request.retired or request.generation != getattr(self, "_session_generation", None)
            or (self.session is not None and not request.matches(self))
        ):
            return False
        # Do not await between releasing the guard and entering start_session;
        # its synchronous prologue reacquires the startup ownership.
        try:
            await self.start_session(
                self.websocket,
                new=False,
                input_mode="text",
            )
        except asyncio.CancelledError as exc:
            if not self._consume_start_retirement_cancellation(exc):
                raise
            return False
        if (
            not self.session
            or not self.is_active
            or not isinstance(self.session, OmniOfflineClient)
        ):
            logger.error("💥 文本模式Session重建失败，放弃本次数据流")
            return False
        if request is not None:
            # Bind only to the client created by this handoff. The controller
            # socket may have changed without replacing the conversation.
            if request.retired:
                return False
            operation = getattr(self, "_start_operation", None)
            if operation is not None:
                record = self._connection_record(self.session)
                if (
                    operation.task is not asyncio.current_task() or not operation.valid
                    or operation.generation != self._session_generation
                    or record is None or record.retired or record.closed or record.operation is not operation
                ):
                    return False
            request.bind(SessionIdentity.capture(self))
        return True

    async def _process_stream_input(self, message: dict, *, on_dispatch_attempted=None):
        """Process one ready input; a typed text input holds an owed wrap-up.

        A typed input interrupts the offline reply and then starts its own,
        with several awaits in between. The interrupted reply's owed wrap-up
        is not paid in that gap (a final swap would start right before the
        new reply, even if the interrupted task ends first): the new reply's
        completion pays it, or, when none ran (a command, an abandoned input,
        a failure, a reply interrupted in turn), the settle once this input
        has been handled. An input deferred back to the pending queue
        (``INPUT_DISPATCH_DEFERRED``) has not been handled: no settle then,
        its replay settles. Returns what ``_process_stream_data_internal``
        returned.
        """
        if message.get("input_type") != "text" or (
            not isinstance(message.get("data"), str)
            and not self._is_sticker_stream_message(message)
        ):
            return await self._process_stream_data_internal(
                message, on_dispatch_attempted=on_dispatch_attempted,
            )
        return await self._with_owed_wrap_up_held(
            self._process_stream_data_internal(
                message, on_dispatch_attempted=on_dispatch_attempted,
            ),
            skip_settle_if=INPUT_DISPATCH_DEFERRED,
        )

    async def _process_stream_data_internal(
        self,
        message: dict,
        *,
        on_dispatch_attempted=None,
    ):
        """Internal method: the actual stream_data processing logic"""
        data = message.get("data")
        input_type = message.get("input_type")
        # The cache lock or an entire startup replay may have intervened.
        request = message.get(AttachmentRequest)
        if request is not None and not request.matches(self):
            if input_type == "text":
                if callable(on_dispatch_attempted):
                    on_dispatch_attempted()
                await self._abandon_photo_caption(message)
            return
        if input_type == "text":
            coordinator = ReplyTurnCoordinator.for_manager(self)
            if not self._is_sticker_stream_message(message):
                # Internal callers can enter here without passing through stream_data.
                text_order = message.get("_text_input_order") or coordinator.next_text_input()
        if input_type in _IMAGE_INPUT_TYPES and "data" not in message:
            return  # This buffered attachment was retired after the batch detached.
        controller = self._input_controller(message) if input_type == "text" else None
        if input_type == "audio" and any(
            not retirement.handoff_safe.is_set()
            for retirement in getattr(self, "_session_retirements", ())
        ):
            # A detached old session is inactive before its ASR and output
            # producers finish. PCM already in flight must not treat that gap
            # as an auto-start request. After handoff the ordinary startup and
            # microphone lease guards decide whether new audio is admissible.
            return
        if self._should_drop_live_vision_stream(input_type):
            await self._discard_undelivered_attachment(message)
            return
        # Check for fatal session errors (e.g. 1011, Response timeout).
        if (
            input_type != "audio"
            and self.session
            and isinstance(self.session, OmniRealtimeClient)
        ):
            if hasattr(self.session, '_fatal_error_occurred') and self.session._fatal_error_occurred:
                logger.warning("⚠️ Session已发生致命错误，忽略新的输入数据")
                await self._discard_undelivered_attachment(message, on_dispatch_attempted=on_dispatch_attempted)
                return
        
        # A new start can be reserved while the previous client is still ready.
        if self._starting_session_count > 0:
            operation = self._current_start_request()
            owns_ready_flush = (
                operation is not None
                and operation is getattr(self, "_start_operation", None)
                and operation.valid
                and self.session_ready
                and self.is_active
                and self.session is not None
                and getattr(self, "_pending_input_flush_active", False)
            )
            if not owns_ready_flush:
                logger.debug("Session正在启动中，跳过...")
                if callable(on_dispatch_attempted):
                    return INPUT_DISPATCH_DEFERRED
                await self._discard_undelivered_attachment(message)
                return

        if not self.session or not self.is_active:
            if not await self._auto_start_stream_session(
                message, check_socket=True, on_dispatch_attempted=on_dispatch_attempted,
            ):
                await self._discard_undelivered_attachment(message, on_dispatch_attempted=on_dispatch_attempted)
                return

        defer_pending_flush = False
        # The pending-input flush restores a cancelled item until dispatch.
        replay_on_cancel = callable(on_dispatch_attempted)
        attachment_id = message.get("_attachment_request_id", message.get("request_id"))
        # Track the pictures still owed to this turn until dispatch or requeue.
        attachment_ids = set() if input_type == "text" else None
        # The input cache owns its frame. Only the separate sticker queue
        # needs rollback while the frame is being prepared.
        borrowed_stickers = None
        stream_owner = SessionIdentity.capture(self) if input_type in _TEXT_SESSION_INPUT_TYPES else None
        if request is not None and input_type in _IMAGE_INPUT_TYPES and (
            stream_owner is not None or self.should_order_visual_attachment(message)
        ):
            request.bind(stream_owner or SessionIdentity.capture(self))
        try:
            validated_one_shot_image_b64 = None
            is_sticker_msg = self._is_sticker_stream_message(message)
            if input_type == "text" and not is_sticker_msg and attachment_id:
                attachment_ids.add(str(attachment_id))
            if input_type == "text" and is_sticker_msg and data is None:
                data = ""
            if input_type == "text" and not isinstance(data, str):
                logger.error(f"💥 Stream: Invalid text data type: {type(data)}")
                return
            if is_sticker_msg and isinstance(self.session, OmniRealtimeClient):
                # Stickers must never tear down an active live voice session.
                logger.debug("[%s] Sticker skipped while realtime voice session is active", self.lanlan_name)
                await self._send_sticker_status_ack(
                    WsEventType.STICKER_DEFERRED,
                    reason="voice_session_active",
                    request_id=message.get("request_id"),
                )
                return
            if input_type in {"avatar_drop_image", "user_image"}:
                if self._should_drop_magic_command_image(attachment_id):
                    return
                # Validate one-shot attachments before the destructive realtime
                # -> offline handoff. A malformed/oversized attachment must not
                # tear down an otherwise healthy voice session only to be
                # rejected a few lines later.
                try:
                    validated_one_shot_image_b64 = (
                        await _core_facade.process_screen_data(data)
                    )
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    logger.error(f"💥 Stream: Error processing image data: {e}")
                    return
                # Validation precedes this input's own intentional offline handoff.
                # An unrelated promotion during validation must not inherit the photo.
                if (not stream_owner.is_current(self) or "data" not in message
                        or (request is not None and request.retired)
                        or self._should_drop_magic_command_image(attachment_id)):
                    return
                if not validated_one_shot_image_b64:
                    logger.error("💥 Stream: 图像数据验证失败")
                    return

                if not isinstance(self.session, OmniOfflineClient):
                    self._deferred_pending_input_flush_count = (
                        getattr(self, "_deferred_pending_input_flush_count", 0)
                        + 1
                    )
                    defer_pending_flush = True

            if input_type == "text" and not isinstance(self.session, OmniOfflineClient):
                # Plain text also initiates this handoff and needs the same owner-before-flush
                # lock. end_session now preserves inputs buffered during teardown
                # (preserve_pending_input), while start_session flushes them before finishing;
                # this message **initiating** handoff is submitted only later in this function. Without blocking
                # flush, a later message enters history and generates first, then this earlier message interrupts it,
                # reversing the user's two messages.
                self._deferred_pending_input_flush_count = (
                    getattr(self, "_deferred_pending_input_flush_count", 0) + 1
                )
                defer_pending_flush = True

            if input_type in _TEXT_SESSION_INPUT_TYPES:
                if request is not None and request.client is not None and not isinstance(self.session, OmniOfflineClient):
                    # Either a valid photo or the caption of a rejected photo
                    # can initiate the move from voice to text.
                    ready = await self._ensure_offline_session_for_text_input(input_type, request=request)
                    if not request.matches(self):
                        if input_type == "text":
                            if callable(on_dispatch_attempted):
                                on_dispatch_attempted()
                            await self._abandon_photo_caption(message)
                        return
                else:
                    ready = await self._ensure_offline_session_for_text_input(input_type)
                if not ready:
                    return
                stream_owner = SessionIdentity.capture(self)

            if input_type == 'text':
                # Text mode: send text directly.
                if isinstance(data, str):
                    memory_text = self._clean_frontend_memory_text(message.get("memory_text"))
                    combined_items: list[dict] = []
                    sticker_epoch = int(getattr(self, "_pending_sticker_epoch", 0) or 0)

                    def requeue_stickers(items, meta):
                        nonlocal borrowed_stickers
                        borrowed_stickers = None
                        count = self._requeue_deferred_stickers_front(items, meta, expected_epoch=sticker_epoch)
                        if count:
                            attachment_ids.difference_update(self._sticker_owners(items))
                        return count

                    def restore_borrowed_stickers(*, failed=False):
                        nonlocal borrowed_stickers
                        if not borrowed_stickers:
                            return
                        if message.get("_internal_sticker_batch") is _INTERNAL_STICKER_BATCH_TOKEN:
                            message["_stickers_restored"] = True
                        items, meta = borrowed_stickers
                        if failed:
                            # A bad sticker or photo must not break every future
                            # text. Only count preparation failures, per queued item.
                            items = [dict(item, _prepare_retry=True) for item in items
                                     if not item.get("_prepare_retry")]
                            if not items:
                                borrowed_stickers = None
                                return
                        requeue_stickers(items, meta)

                    def finish_cached_input():
                        # Once the input has failed or been abandoned, cancellation
                        # of its notice cannot replay it without its discarded photos.
                        nonlocal replay_on_cancel
                        if replay_on_cancel and any(
                            item is message for item in getattr(self, "_pending_input_flush_batch", ())
                        ):
                            on_dispatch_attempted()
                            replay_on_cancel = False

                    async def acknowledge_queued(count):
                        nonlocal replay_on_cancel
                        # The sticker queue already owns this input, even if
                        # the acknowledgement is cancelled during startup.
                        if replay_on_cancel:
                            on_dispatch_attempted()
                            replay_on_cancel = False
                        await self._send_sticker_status_ack(
                            WsEventType.STICKER_QUEUED, reason="assistant_speaking",
                            request_id=message.get("request_id"), queued_count=count,
                        )

                    def _sticker_turn_invalidated() -> bool:
                        # Explicit session end / pause / new dialog bumps _pending_sticker_epoch;
                        # same-conversation hot swap replaces self.session with another active
                        # OmniOfflineClient without bumping epoch and must keep processing.
                        return (
                            not getattr(self, "is_active", False)
                            or not isinstance(self.session, OmniOfflineClient)
                            or int(getattr(self, "_pending_sticker_epoch", 0) or 0) != sticker_epoch
                        )

                    pending_stickers = getattr(self, "_pending_sticker_items", None)
                    if is_sticker_msg:
                        incoming = self._extract_sticker_items(message)
                        if not incoming:
                            # An empty caption ends its own request without taking
                            # photos still owned by a queued sticker on this socket.
                            if attachment_id and str(attachment_id) not in self._sticker_owners(pending_stickers or []):
                                attachment_ids.add(str(attachment_id))
                            return
                        if self._is_speaking_for_sticker(in_own_setup=True):
                            await acknowledge_queued(self._enqueue_deferred_stickers(message, items=incoming))
                            return

                    absorbed = list(pending_stickers or ())
                    if absorbed:
                        borrowed_stickers = (absorbed, getattr(self, "_pending_sticker_meta", None) or {})
                        pending_stickers.clear()
                        self._pending_sticker_meta = None
                        attachment_ids.update(self._sticker_owners(absorbed))

                    if is_sticker_msg:
                        combined_items = absorbed + incoming
                        # An automatic flush already took this batch out of
                        # the queue. A new client frame, by contrast, is not
                        # part of the previously queued prefix.
                        if message.get("_internal_sticker_batch") is _INTERNAL_STICKER_BATCH_TOKEN:
                            borrowed_stickers = (combined_items, message)
                        self._limit_sticker_batch(combined_items)
                        attachment_ids.update(self._sticker_owners(combined_items))

                    # Standalone batches and stickers borrowed by ordinary text
                    # share the same per-item preparation retry budget.
                    to_resolve = combined_items if is_sticker_msg else absorbed
                    if to_resolve:
                        try:
                            sticker_prompt, sticker_memory, sticker_count = await self._resolve_sticker_items_text(
                                to_resolve,
                            )
                        except Exception as exc:
                            finish_cached_input()
                            restore_borrowed_stickers(failed=not isinstance(exc, TextSubmissionSuperseded))
                            raise
                        if _sticker_turn_invalidated():
                            logger.debug(
                                "[%s] Session ended or sticker queue reset during resolution; discarding %d item(s)",
                                self.lanlan_name,
                                len(to_resolve),
                            )
                            return
                        if is_sticker_msg:
                            if self._is_speaking_for_sticker(in_own_setup=True):
                                await acknowledge_queued(requeue_stickers(combined_items, message))
                                return
                            if sticker_count > 0 and sticker_prompt:
                                data = sticker_prompt
                                if sticker_memory:
                                    memory_text = self._clean_frontend_memory_text(sticker_memory)
                        elif sticker_count > 0 and sticker_prompt:
                            # Keep earlier stickers ahead of the text that absorbed them.
                            raw_user_text = data
                            data = f"{sticker_prompt}\n{raw_user_text}" if raw_user_text.strip() else sticker_prompt
                            clean_sticker_mem = self._clean_frontend_memory_text(sticker_memory)
                            if clean_sticker_mem:
                                user_mem_part = memory_text or raw_user_text.strip()
                                memory_text = (
                                    f"{clean_sticker_mem}\n{user_mem_part}"
                                    if user_mem_part
                                    else clean_sticker_mem
                                )
                    if is_sticker_msg and not data.strip():
                        # Resolution completed, but no valid stickers remain.
                        borrowed_stickers = None
                        return

                    _turn_context_job = None
                    if not is_sticker_msg:
                        async def abandon_text(reply=None):
                            finish_cached_input()
                            # Only the stickers are reusable. Discard this request's
                            # attachments, including any still being validated.
                            restore_borrowed_stickers()
                            if request is not None and not request.matches(self):
                                await self._abandon_photo_caption(
                                    message, context_job=_turn_context_job, reply_turn=reply,
                                )
                                return
                            # The caption has already popped its receipt from the
                            # waiting table. A direct upload may still hold it.
                            if request is not None:
                                request.retired = True
                            if str(attachment_id) in attachment_ids and stream_owner.is_current(self):
                                self.discard_text_attachments(attachment_id)
                            source = message.get(_TEXT_SOURCE_SOCKET)
                            if source is None and controller is not None and controller.scope:
                                # Direct Core dispatch can skip the socket's attachment pairing.
                                source = controller.socket
                            await coordinator.abandon_superseded_input(
                                message.get("request_id"), context_job=_turn_context_job, reply_turn=reply,
                                source_socket=source,
                            )

                        # Resolving stickers can yield to a later submission.
                        # Do not interrupt its role work or start a stale retrieval.
                        if coordinator.text_superseded(text_order):
                            await abandon_text()
                            return

                    message_source = str(message.get("source") or "").strip()
                    record_data = memory_text or data
                    local_read = False
                    role_session = self.session
                    owner = getattr(self, "_role_runtime", None)
                    if (owner is not None and record_data.strip() and is_chat_input_source(message_source)):
                        from main_logic.role_runtime.runtime import interrupt

                        # A local original is a system card, not a prompt. Keep mixed
                        # submissions on the normal path so their attachments are consumed.
                        can_read_locally = (
                            not is_sticker_msg and not absorbed
                            and message.get("input_kind") in (None, "", "text")
                            and record_data == data and data == message.get("data")
                            and not message.get("attachments")
                            and isinstance(self.session, OmniOfflineClient)
                            and not getattr(self.session, "_pending_images", None)
                            and not getattr(self.session, "_pending_plugin_images", None)
                            and (owner.component("work") is not None or owner.component("games") is not None)
                        )
                        if (can_read_locally and controller is not None and controller.scope
                                and not controller.current(self)):
                            # Reject a retired local request before advancing the role's
                            # input revision or withdrawing the new controller's question.
                            from main_logic.role_runtime import work_note

                            desk = owner.component("work")
                            if desk is not None and work_note.handles_locally(desk, record_data):
                                await abandon_text()
                                return

                        interrupt(self)
                        if can_read_locally:
                            from main_logic.role_runtime.install_work import try_local_read

                            revision = owner.input_revision

                            def _same_read_turn():
                                # A retired local command must not interrupt the next
                                # controller's reply, even if the session is unchanged.
                                return (self.session is role_session and owner.current()
                                        and owner.input_revision == revision
                                        and (not local_read or controller is None or not controller.scope
                                             or controller.current(self)))

                            local_read = await try_local_read(
                                owner, record_data, controller=controller,
                                on_dispatch_attempted=on_dispatch_attempted,
                            )
                            if not local_read and _same_read_turn():
                                from main_logic.role_runtime import install_game
                                local_read = await install_game.try_local_read(
                                    owner, record_data, on_dispatch_attempted=on_dispatch_attempted,
                                )
                            if not _same_read_turn():
                                if local_read:
                                    await abandon_text()
                                return
                    # Additional turn context (knowledge/corpus/memory): start parallel retrieval as soon as original user text arrives,
                    # alongside interruption, TTS cleanup, and focused-cognition checks below; retrieve results before model submission,
                    # sharing one time budget. Query with visible original user text (record_data),
                    # not data that may contain hidden scaffolding.
                    _turn_context_job = None if local_read else self._start_turn_context(
                        record_data, ingress_time=self._user_input_ingress_time(message),
                    )
                    role_reader = None
                    if (
                        not local_read and not is_sticker_msg and is_chat_input_source(message_source)
                        and isinstance(role_session, OmniOfflineClient)
                        and getattr(self, "_role_runtime", None) is not None
                    ):
                        from main_logic.role_runtime import expression

                        role_reader = expression.begin(self._role_runtime, record_data, "text")
                    # Update user activity timestamp (symmetric with handle_input_transcript / _record_external_user_input).
                    # The idle-reset loop uses this field for silence duration; omitting it for text
                    # would make text-only sessions always appear silent ≥ 30 min and reset incorrectly.
                    _user_input_time = self._user_input_ingress_time(message)
                    _last_activity_time = getattr(
                        self,
                        "last_user_activity_time",
                        None,
                    )
                    self.last_user_activity_time = (
                        max(float(_last_activity_time), _user_input_time)
                        if isinstance(_last_activity_time, (int, float))
                        else _user_input_time
                    )
                    # Real-message timestamp: refresh only for nonempty stripped input, symmetric with voice-path
                    # `if transcript_text:`; whitespace is not a real response and must not wrongly
                    # advance mini-game invitation implicit dismissal (CodeRabbit). Note
                    # last_user_activity_time still refreshes unconditionally for idle reset, measuring
                    # whether a request arrived, distinct from whether it contains a real message.
                    if record_data.strip():
                        _last_message_time = getattr(
                            self,
                            "last_user_message_time",
                            None,
                        )
                        self.last_user_message_time = (
                            max(float(_last_message_time), _user_input_time)
                            if isinstance(_last_message_time, (int, float))
                            else _user_input_time
                        )
                        self.note_user_engagement(at=_user_input_time)

                    # Update word limit (user may have changed settings during the conversation).
                    if hasattr(self.session, 'update_max_response_length'):
                        self.session.update_max_response_length(self._get_text_guard_max_length())

                    if not is_sticker_msg:
                        if local_read:
                            if await coordinator.interrupt_for_text_input(still_owned=_same_read_turn):
                                await self._emit_agent_callback_turn_end(message.get("request_id"))
                            else:
                                await abandon_text()
                            return

                        new_user_sid = await coordinator.interrupt_and_claim_text(text_order, stream_owner)
                        if new_user_sid is None:
                            await abandon_text()
                            return
                    else:
                        async with self.lock:
                            if _sticker_turn_invalidated():
                                logger.debug(
                                    "[%s] Session ended or sticker queue reset before claiming speech_id; discarding",
                                    self.lanlan_name,
                                )
                                return
                            busy = self._is_speaking_for_sticker(in_own_setup=True)
                            if busy:
                                if combined_items:
                                    requeue_stickers(combined_items, message)
                            else:
                                new_user_sid = coordinator.claim_user_speech()
                        if busy:
                            queued_count = len(getattr(self, "_pending_sticker_items", None) or ())
                            logger.debug(
                                "[%s] Assistant became busy before claiming speech_id; re-queued (queued=%d)",
                                self.lanlan_name,
                                queued_count,
                            )
                            await acknowledge_queued(queued_count)
                            return
                    # State machine: text-mode stream_text must emit USER_INPUT too.
                    # handle_new_message runs only in voice mode; this is its text-mode counterpart.
                    await self.state.fire(SessionEvent.USER_INPUT, sid=new_user_sid)
                    # Activity tracker: real text-mode user input. Deliberately avoid placing it in handle_new_message,
                    # which proactive-abort cleanup also calls (see
                    # main_routers/system_router.py), not representing user activity.
                    # Buffer text for emotion-tier.
                    self._note_user_turn(text=record_data)
                    # Telemetry: D1 funnel, first user message in this process (lazy import avoids cycles).
                    try:
                        from utils.token_tracker import TokenTracker as _TT
                        _tt = _TT.get_instance()
                        _tt.note_first_user_message("text")
                        # Every user message: user_message_sent counter + per-session turn count.
                        # Sole text-side on_user_message entry, exactly once per real message.
                        _tt.note_user_message("text")
                    except Exception:
                        # Telemetry is best effort and never blocks message handling; note_first_user_message
                        # is idempotent itself, so losing one call does not affect D1 funnel statistics.
                        pass
                    # Symmetric with on_user_message: publish original user text to plugin bus user-context
                    # bucket. Voice publishes in handle_input_transcript; cover only text here
                    # to avoid duplicate publication with the voice entry.
                    self._publish_user_utterance_to_plugin_bus(
                        record_data,
                        is_voice_source=False,
                        **({"input_id": message["_conversation_input_id"]}
                           if message.get("_conversation_input_id") else {}),
                    )

                    # Ban-topic directives are confirmed by the memory server after a turn ends and
                    # written to the shared directive file. If anything new landed since this process
                    # last looked (typically the previous turn's request), update the next-session
                    # cache's ban block to catch the warming hot swap (warmup already finalized its
                    # prompt, swap awaits next turn end, otherwise directives saved in between are
                    # missed). Do not write current session: original text remains visible in
                    # _conversation_history. Voice has a symmetric site in handle_input_transcript.
                    await self._inject_pending_user_directives()

                    # Mini-game invitation keyword fallback for text (PR #1141 follow-up E2).
                    # User types during a pending invitation instead of using ChoicePrompt's three buttons:
                    # matching keywords trigger the corresponding state transition, sharing the same method as
                    # voice transcription (handle_input_transcript); see logic in
                    # _dispatch_mini_game_invite_keyword。
                    await self._dispatch_mini_game_invite_keyword(
                        record_data,
                    )

                    # Text mode: **prefix this user message's content in place** with pending agent-task
                    # callbacks. LLM treats them as additional context accompanying the user's current utterance,
                    # naturally mentioning them in the same answer instead of starting an independent
                    # turn (issue #1033). Drained strings already include
                    # ``======[系统通知] 来自xxx的xxx======`` frame, letting the LLM
                    # distinguish system notices from original user text.
                    #
                    # Symmetric with voice mode: ``prime_context(skipped=False)`` on
                    # GPT/GLM/Step also uses ``create_response`` to inject callbacks
                    # as user-role messages. Inlining into offline user
                    # content preserves those semantics; callback text is persisted in transcript with the user message
                    # (the issue's old 'persistence contamination' concern is obsolete;
                    # passive callbacks remain in history with user input for later AI
                    # reference).
                    #
                    # Drain also removes hot-swap mirrors. Keep every drained
                    # callback retryable until this turn reaches history.
                    _agent_cb_ctx = ""
                    _agent_cb_images = []
                    _agent_cb_drained = []
                    _agent_cb_extra_snapshot = []
                    # Warning: bind **before** the outer try: rollback can occur at any await after
                    # drain, including awaits preceding the assignment below. Defining inside try
                    # leaves the name unbound in finally on early cancellation, silently breaking rollback.
                    _cb_turn_committed = False
                    if self.pending_agent_callbacks:
                        callbacks_snapshot = self._claim_agent_callbacks_for_llm()
                        try:
                            _passive_media_outcome = await self._stage_passive_callback_media(
                                callbacks_snapshot,
                                self.session,
                            )
                            _agent_cb_extra_snapshot = list(
                                getattr(self, "pending_extra_replies", None) or []
                            )
                            # Taken after the media await and before the
                            # synchronous drain: a callback another path
                            # dequeued during that await is not this drain's.
                            _queued_before_drain = {
                                id(cb) for cb in self.pending_agent_callbacks
                            }
                            _agent_cb_ctx = (
                                self.drain_agent_callbacks_for_llm(
                                    callbacks_snapshot
                                )
                                or ""
                            )
                            if _agent_cb_ctx:
                                _agent_cb_images = list(
                                    _passive_media_outcome.get(
                                        "system_prefix_images",
                                        [],
                                    )
                                )
                                # Track only callbacks this drain consumed;
                                # deferred entries must retain their queue order.
                                _still_queued = {
                                    id(cb) for cb in self.pending_agent_callbacks
                                }
                                _agent_cb_drained = [
                                    cb
                                    for cb in callbacks_snapshot
                                    if isinstance(cb, dict)
                                    and id(cb) in _queued_before_drain
                                    and id(cb) not in _still_queued
                                ]
                        except Exception as _cb_err:
                            logger.warning(f"⚠️ Agent callback drain failed: {_cb_err}")
                            _agent_cb_ctx = ""
                        finally:
                            self._release_agent_callback_prompt_claims(
                                callbacks_snapshot
                            )

                    # Like _cb_turn_committed: bind before try so finally can read it.
                    reply_turn = None
                    try:
                        text_request_id = message.get("request_id")
                        if not is_sticker_msg and not coordinator.can_submit_text(text_order, new_user_sid):
                            await abandon_text()
                            return
                        # Bind completion and transcript callbacks to this input even
                        # when a later input is already preparing its own reply.
                        if is_sticker_msg:
                            self._active_text_request_id = text_request_id
                            reply_turn = self._begin_reply_turn(
                                speech_id=new_user_sid, request_id=text_request_id,
                            )
                        else:
                            reply_turn = coordinator.prepare_text_reply(text_order, new_user_sid, text_request_id)
                        reply_turn.observation_input_id = message.get("_conversation_input_id")
                        reply_turn.user_input_text = record_data if is_chat_input_source(message_source) else ""
                        reply_turn.observation_audio_expected = bool(self.use_tts)
                        reply_turn.observation_origin = {
                            "kind": "user_interaction" if is_chat_input_source(message_source) else "system",
                            "is_proactive": False,
                            "plugin_id": None,
                            "task_id": None,
                        }
                        # A reply to synthetic input (not typed into the chat
                        # box) is never stored as a chat original.
                        if not is_chat_input_source(message_source):
                            mark_turn_origin(self, new_user_sid, 'system')
                        # Path A (inline) focused cognition: score this user message and, if
                        # over the bar, run THIS reply thinking-on. Scored on
                        # ``record_data`` (= memory_text or data) — the user-VISIBLE
                        # text that also feeds the activity tracker / cadence baseline
                        # and history replacement. Scoring raw ``data`` instead would
                        # read a hidden scaffold prompt (e.g. avatar-drop file
                        # contents) the user never typed, mismatching the cadence
                        # signal and entering Focus on evidence the user didn't author.
                        _focus_thinking = await self._focus_inline_decision(record_data)
                        # Retrieve this turn's additional context until the budget expires; discard entirely if a newer message superseded
                        # the turn (rotated speech id) or session changed (captured at task start,
                        # see _collect_turn_context).
                        _turn_context = await self._collect_turn_context(
                            _turn_context_job,
                            still_current=lambda: (
                                self.current_speech_id == new_user_sid if is_sticker_msg
                                # An announcement yields to this text, so what
                                # was looked up for it still answers it.
                                else coordinator.can_submit_text(text_order, new_user_sid)
                            ),
                        )

                        card_reader = None
                        if not is_sticker_msg and is_chat_input_source(message_source):
                            card_reader = await prepare_duplex_cards(self, self.session)

                        async def response_discarded_callback(
                            reason: str,
                            attempt: int,
                            max_attempts: int,
                            will_retry: bool,
                            discard_message: str | None = None,
                            *,
                            _request_id=text_request_id,
                            _reply_turn=reply_turn,
                        ) -> None:
                            await self.handle_response_discarded(
                                reason,
                                attempt,
                                max_attempts,
                                will_retry,
                                discard_message,
                                request_id=_request_id,
                                reply_turn=_reply_turn,
                            )

                        async def response_done_callback(
                            *,
                            _reply_turn=reply_turn,
                        ) -> None:
                            await self.handle_response_complete(reply_turn=_reply_turn)

                        transcript_metadata = {"source": message_source} if memory_text and message_source else None

                        async def input_transcript_callback(
                            _transcript: str,
                            *,
                            _memory_text: str = record_data,
                            _message_source: str = message_source if memory_text else '',
                            _transcript_metadata: dict | None = transcript_metadata,
                            _request_id=text_request_id,
                            _original_text: str = record_data,
                            _original_source: str = message_source,
                        ) -> None:
                            # Keep complete visible input; the provider strips its callback argument.
                            # Raw origin is separate so ordinary memory metadata stays unchanged.
                            await self.handle_input_transcript(
                                _memory_text,
                                is_voice_source=False,
                                source=_message_source,
                                metadata=_transcript_metadata,
                                chat_original_text=_original_text,
                                chat_request_id=_request_id,
                                chat_input_source=_original_source,
                            )

                        def _release_deferred_pending_flush(*, schedule_async: bool) -> None:
                            nonlocal defer_pending_flush
                            if not defer_pending_flush:
                                return
                            defer_pending_flush = False
                            self._deferred_pending_input_flush_count = max(
                                0,
                                getattr(self, "_deferred_pending_input_flush_count", 1) - 1,
                            )
                            if (
                                schedule_async
                                and self._deferred_pending_input_flush_count == 0
                                and self.is_active
                                and isinstance(self.session, OmniOfflineClient)
                                and self.pending_input_data
                                and getattr(self, "_pending_input_flush_scheduled", None) is None
                            ):
                                scheduler = getattr(self, "_schedule_session_input_flush", None)
                                if (
                                    callable(scheduler)
                                    and hasattr(self, "_bg_tasks")
                                    and hasattr(self, "_connection_records")
                                ):
                                    reservation = object()
                                    self._pending_input_flush_scheduled = reservation
                                    scheduler(reservation)
                                else:
                                    self._fire_task(self._flush_pending_input_data())

                        stream_text_kwargs = {
                            "system_prefix": _agent_cb_ctx or None,
                            "thinking_on": _focus_thinking,
                            "response_discarded_callback": response_discarded_callback,
                            "response_done_callback": response_done_callback,
                            "reply_owner": reply_turn,
                        }
                        if defer_pending_flush:
                            stream_text_kwargs["on_generation_started"] = (
                                lambda: _release_deferred_pending_flush(schedule_async=True)
                            )
                        def _mark_turn_committed() -> None:
                            nonlocal _cb_turn_committed, borrowed_stickers
                            _cb_turn_committed = True
                            borrowed_stickers = None

                        if _agent_cb_images:
                            stream_text_kwargs["system_prefix_images"] = _agent_cb_images
                        if _agent_cb_drained or borrowed_stickers:
                            # Only this request's history insertion commits its
                            # callbacks and borrowed stickers. Image preparation can yield.
                            stream_text_kwargs["on_turn_committed"] = _mark_turn_committed
                        if input_transcript_callback:
                            stream_text_kwargs["input_transcript_callback"] = input_transcript_callback
                        if memory_text:
                            stream_text_kwargs["history_replacement_text"] = memory_text
                        if _turn_context is not None:
                            stream_text_kwargs["turn_context"] = _turn_context
                        if is_sticker_msg and _sticker_turn_invalidated():
                            logger.debug(
                                "[%s] Session ended or sticker queue reset before dispatch; discarding %d item(s)",
                                self.lanlan_name,
                                len(combined_items),
                            )
                            return
                        if is_sticker_msg and (
                            self.current_speech_id != new_user_sid
                            or self._is_speaking_for_sticker(
                                in_own_setup=True,
                                own_reply_turn=reply_turn,
                            )
                        ):
                            if combined_items:
                                requeue_stickers(combined_items, message)
                            logger.debug(
                                "[%s] Sticker turn superseded before dispatch; re-queued %d item(s)",
                                self.lanlan_name,
                                len(combined_items),
                            )
                            return
                        if not is_sticker_msg and not coordinator.can_submit_text(text_order, new_user_sid):
                            await abandon_text(reply_turn)
                            return
                        superseded = False
                        try:
                            if _focus_thinking:
                                # Focused-cognition turns enable thinking: pulse the frontend in advance so
                                # the bubble shows up the instant the turn starts
                                # (immediate feedback), before any reasoning chunk
                                # arrives. Idempotent and harmless — a non-Focus turn
                                # instead pulses lazily from
                                # OmniOfflineClient.on_thinking_active on its first
                                # reasoning chunk (handle_thinking_active). Either way
                                # the bubble clears on the first visible token
                                # (send_character_response) or in the finally below.
                                #
                                # Warning: set True **inside** try; this call itself awaits
                                # WebSocket lock / send_json. Cancellation here during teardown leaves
                                # _focus_thinking_active set and notification queued,
                                # but skips cleanup forever, leaving the bubble lit until some later turn happens to clear it.
                                await self._push_focus_thinking(True)
                            if is_sticker_msg and _sticker_turn_invalidated():
                                logger.debug(
                                    "[%s] Session ended or sticker queue reset before stream_text; discarding %d item(s)",
                                    self.lanlan_name,
                                    len(combined_items),
                                )
                                return
                            if is_sticker_msg and (
                                self.current_speech_id != new_user_sid
                                or self._is_speaking_for_sticker(
                                    in_own_setup=True,
                                    own_reply_turn=reply_turn,
                                )
                            ):
                                if combined_items:
                                    requeue_stickers(combined_items, message)
                                logger.debug(
                                    "[%s] Sticker turn superseded before stream_text; re-queued %d item(s)",
                                    self.lanlan_name,
                                    len(combined_items),
                                )
                                return
                            # The thinking indicator can yield one last time. A stale
                            # input never advances the pending-input dispatch cursor.
                            if not is_sticker_msg:
                                async with self.lock:
                                    # A carried speech ID keeps the reply alive but
                                    # cannot transfer its pictures to the new client.
                                    superseded = (
                                        not coordinator.can_submit_text(text_order, new_user_sid)
                                        or (request is not None and not request.matches(self))
                                    )
                                    if not superseded:
                                        # Preparing text inputs may claim in either order.
                                        # Give the one actually submitting its own reserved
                                        # speech id, never the pending input's id.
                                        if coordinator.same_reply_speech(new_user_sid):
                                            reply_turn.speech_id = self.current_speech_id
                                        else:
                                            rotate_manager_speech_id(self, reply_turn.speech_id)
                                            coordinator.note_text_speech(text_order, reply_turn.speech_id)
                                if superseded:
                                    await abandon_text(reply_turn)
                                    return
                            if callable(on_dispatch_attempted):
                                on_dispatch_attempted()
                                replay_on_cancel = False
                            # Several awaits (thinking bubble, etc.) follow context collection; recheck immediately before the actual call,
                            # without further awaits, and omit context if session changed or this turn was superseded.
                            if "turn_context" in stream_text_kwargs and not (
                                self.session is getattr(_turn_context_job, "session", None)
                                and self.current_speech_id == new_user_sid
                            ):
                                stream_text_kwargs.pop("turn_context")
                            if (
                                role_reader is not None and self.session is role_session
                                and self.current_speech_id == new_user_sid
                            ):
                                expression.attach(stream_text_kwargs, role_reader)
                            if not is_sticker_msg and is_chat_input_source(message_source):
                                # Last, for the session that really takes this turn.
                                _noted_context = with_task_note(
                                    self, stream_text_kwargs.get("turn_context"), self.session,
                                    record_data, speech_id=new_user_sid, card_reader=card_reader,
                                    ingress_time=_user_input_time,
                                )
                                if _noted_context is not None:
                                    stream_text_kwargs["turn_context"] = _noted_context
                            if retract_notices_on_record(self.session, self.pending_agent_callbacks):
                                self._purge_undeliverable_callbacks()
                            # No await before the following call: this captures the actual client receiving this turn.
                            reply_turn.session = self.session
                            stream_owner = SessionIdentity.capture(self, reply_turn.session)
                            if is_chat_input_source(message_source):
                                from main_logic.reply_tail import reply_tail_registry

                                reply_tail_registry.prepare_reply(self, reply_turn, user_text=record_data)
                            # Another input can still be preparing its text. Never let
                            # this invocation take those images from the shared queue.
                            staged = tuple(getattr(self, "_request_staged_images", ()) or ())
                            reserved = frozenset(
                                id(image) for rid, image in staged if rid not in attachment_ids
                            )
                            if reserved:
                                stream_text_kwargs["reserved_image_ids"] = reserved
                            if staged and attachment_ids:
                                def reserve_restored_images():
                                    # The client may await retirement of an old model
                                    # before propagating the error. Protect rolled-back
                                    # photos immediately, including borrowed sticker photos.
                                    if not stream_owner.is_current(self):
                                        return
                                    pending = {id(image) for image in self.session._pending_images}
                                    tracked = {id(image) for _, image in self._request_staged_images}
                                    for rid, image in staged:
                                        if rid in attachment_ids and id(image) in pending and id(image) not in tracked:
                                            self._record_request_staged_image(rid, image)
                                            tracked.add(id(image))

                                stream_text_kwargs["on_attachments_restored"] = reserve_restored_images
                            observation_token = _reply_observation_owner.set(reply_turn)
                            # The page's listening observation for this message,
                            # read only if the reply calls toolkit music.status.
                            listening_token = bind_listening_packet(message)
                            try:
                                if not is_sticker_msg:
                                    stream_text_kwargs["check_submission"] = coordinator.note_text_submission(
                                        text_order, reply_turn,
                                    )
                                await self.session.stream_text(data, **stream_text_kwargs)
                                borrowed_stickers = None
                                attachment_ids.clear()
                            except (asyncio.CancelledError, Exception) as exc:
                                restore_borrowed_stickers(
                                    failed=not isinstance(exc, (asyncio.CancelledError, TextSubmissionSuperseded)),
                                )
                                # A failed vision switch restores dequeued images. Drop
                                # this request's originals before yielding, even if a
                                # concurrent prune removed them from the live ledger.
                                if staged and stream_owner.is_current(self):
                                    for owner_id in attachment_ids:
                                        self._discard_request_staged_images(owner_id, staged=staged)
                                    # A reset queue may already contain a fresh batch
                                    # under the same request id. Leave its new photos alone.
                                    attachment_ids.difference_update(self._sticker_owners(
                                        getattr(self, "_pending_sticker_items", None) or []
                                    ))
                                if isinstance(exc, TextSubmissionSuperseded):
                                    superseded = True
                                    await abandon_text(reply_turn)
                                    return
                                raise
                            finally:
                                reset_listening_packet(listening_token)
                                _reply_observation_owner.reset(observation_token)
                        finally:
                            # stream_text claims the staged attachments (or puts them
                            # back on failure); release ledger entries for claimed ones.
                            self._prune_request_staged_images()
                            # Clear unconditionally: a non-Focus turn may have pulsed the
                            # bubble True via the reasoning callback, so gating the clear
                            # on _focus_thinking would leave it stuck on tool-only / empty
                            # / error turns. _push_focus_thinking is idempotent, so a no-op
                            # clear when nothing pulsed costs nothing.
                            if not superseded:
                                await self._push_focus_thinking(False)
                    finally:
                        # Cover **every** await between drain and history insertion,
                        # not just stream_text: teardown can cancel this input task inside
                        # _focus_inline_decision / _push_focus_thinking(True), after callback dequeue
                        # and successful-delivery reporting, permanently losing
                        # both text and image.
                        #
                        # Still roll back only if **this turn never entered history**: failures after commit
                        # belong to the existing best-effort contract (the model already sees the content),
                        # and rollback would duplicate delivery.
                        if _agent_cb_drained and not _cb_turn_committed:
                            self._requeue_undelivered_callbacks(
                                _agent_cb_drained, _agent_cb_extra_snapshot
                            )
                        if reply_turn is not None:
                            try:
                                if reply_turn.reply_tail is not None:
                                    await reply_turn.reply_tail.registry.finish(reply_turn.reply_tail)
                            finally:
                                self._end_reply_turn(reply_turn)
                else:
                    logger.error(f"💥 Stream: Invalid text data type: {type(data)}")
                return
            
            if input_type in _IMAGE_INPUT_TYPES:
                try:
                    if self._should_drop_magic_command_image(attachment_id):
                        return
                    target_session = self.session
                    image_arrival_time = (
                        self._user_input_ingress_time(message)
                        if input_type in {"avatar_drop_image", "user_image"}
                        else None
                    )
                    # Process data with unified image utilities (validate only, no resizing).
                    image_b64 = (
                        validated_one_shot_image_b64
                        if input_type in {"avatar_drop_image", "user_image"}
                        else await _core_facade.process_screen_data(data)
                    )

                    if image_b64:
                        image_accepted = False
                        # Overlay Avatar text annotations only when this message includes position metadata.
                        # Do not fall back to self._avatar_position: absent frontend position means no overlay on this image
                        # (e.g. window screenshots or mobile camera).
                        av_pos = message.get('avatar_position') if input_type in {"screen", "camera"} else None
                        if av_pos and isinstance(av_pos, dict):
                            try:
                                image_b64 = await asyncio.to_thread(
                                    overlay_avatar_annotation,
                                    image_b64, av_pos, self.lanlan_name,
                                    get_global_language_full(),
                                )
                            except Exception as ann_err:
                                logger.warning("[%s] avatar annotation failed, sending original: %s",
                                               self.lanlan_name, ann_err)

                        if not self.is_active or self.session is not target_session:
                            return
                        # A caption can be retired during background validation.
                        if ("data" not in message or (request is not None and not request.matches(self))
                                or self._should_drop_magic_command_image(attachment_id)):
                            return
                        # Checked after validation: the share may have stopped
                        # while this frame was still being decoded.
                        if self._is_stale_live_share_frame(message):
                            return

                        independent_live_frame = (
                            input_type in _LIVE_VISION_STREAM_INPUT_TYPES
                            and getattr(self, "_asr_route_mode", "blocked")
                            == "independent"
                        )
                        if independent_live_frame:
                            captured_at = message.get("_visual_input_ingress_time")
                            image_accepted = self._stage_independent_visual_frame(
                                image_b64,
                                source=input_type,
                                request_id=message.get("request_id"),
                                captured_at=captured_at,
                                consent_epoch=message.get(
                                    "_visual_input_consent_epoch"
                                ),
                            )
                            if image_accepted:
                                self._last_live_vision_frame_at = time.monotonic()
                            # Keep the active Realtime adapter's provider-neutral
                            # latest-frame cache warm for proactive observation,
                            # without sending the image to the provider. Once a
                            # handoff promotes Offline, Core remains the sole owner
                            # of live frames and they never leak into its attachment
                            # queue.
                            stage_session_frame = getattr(
                                self.session,
                                "stage_multimodal_frame",
                                None,
                            )
                            if image_accepted and callable(stage_session_frame):
                                try:
                                    stage_session_frame(
                                        image_b64,
                                        source=input_type,
                                        request_id=message.get("request_id"),
                                        captured_at=captured_at,
                                    )
                                except asyncio.CancelledError:
                                    raise
                                except Exception as stage_error:
                                    logger.warning(
                                        "[%s] Realtime multimodal frame cache update failed: %s",
                                        self.lanlan_name,
                                        stage_error,
                                    )

                        # In text mode (OmniOfflineClient), store images without sending immediately.
                        elif isinstance(target_session, OmniOfflineClient):
                            # A live share frame is not something the user chose
                            # to attach. Queued here it would ride the next text
                            # message and stay in history for later turns. Same
                            # rule as the pending-input replay.
                            if (
                                _is_live_share_frame(message)
                                and self._live_share_frame_targets_text_session()
                            ):
                                return
                            # Add only to pending queue for sending with text.
                            if callable(on_dispatch_attempted):
                                on_dispatch_attempted()
                            await target_session.stream_image(image_b64)
                            if not self.is_active or self.session is not target_session:
                                return
                            image_accepted = True
                            # An image-only submission has no matching text frame.
                            # Keep its existing next-message behavior.
                            if message.get("input_kind") != "image_only":
                                self._record_request_staged_image(attachment_id, image_b64)
                            image_data = (
                                ""
                                if input_type in {"avatar_drop_image", "user_image"}
                                else f"data:image/jpeg;base64,{image_b64}"
                            )
                            image_message = {
                                "input_type": input_type,
                                "data": image_data,
                                "mime_type": "image/jpeg",
                            }
                            message_source = str(message.get("source") or "").strip()
                            if message_source:
                                image_message["source"] = message_source
                            if message.get("request_id"):
                                image_message["request_id"] = message.get("request_id")
                            self.sync_message_queue.put({
                                "type": "user",
                                "data": image_message,
                            })

                        # In voice mode (OmniRealtimeClient), check vision support and send directly.
                        elif isinstance(target_session, OmniRealtimeClient):
                            # Check WebSocket connection.
                            if not hasattr(target_session, 'ws') or not target_session.ws:
                                logger.error("💥 Stream: Session websocket not available")
                                return

                            # screen/camera are live environmental frames. The
                            # Realtime session owns whether they are delivered
                            # natively or staged for external vision, and needs
                            # their source/request identity to bind a fixed
                            # generation to the matching independent-ASR turn.
                            # One-shot avatar/chat attachments retain the
                            # pre-existing text/offline contract above.
                            if input_type in _LIVE_VISION_STREAM_INPUT_TYPES:
                                if callable(on_dispatch_attempted):
                                    on_dispatch_attempted()
                                stage_result = await target_session.stream_image(
                                    image_b64,
                                    source=input_type,
                                    request_id=message.get("request_id"),
                                    captured_at=message.get(
                                        "_visual_input_ingress_time"
                                    ),
                                )
                                if (
                                    not self.is_active
                                    or self.session is not target_session
                                ):
                                    return
                                image_accepted = bool(
                                    getattr(stage_result, "accepted", False)
                                )
                                if image_accepted:
                                    self._last_live_vision_frame_at = time.monotonic()
                            else:
                                logger.info(
                                    "[%s] one-shot image kept out of realtime "
                                    "visual staging: input_type=%s",
                                    self.lanlan_name,
                                    input_type,
                                )
                        if (
                            image_accepted
                            and image_arrival_time is not None
                        ):
                            self.note_user_engagement(at=image_arrival_time)
                    else:
                        logger.error("💥 Stream: 图像数据验证失败")
                        return
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    logger.error(f"💥 Stream: Error processing image data: {e}")
                    return

        except asyncio.CancelledError:
            # Keep the slot of an interrupted replay. A voice takeover during
            # preparation must still win after the flush is restarted.
            if replay_on_cancel and input_type == "text" and not is_sticker_msg and any(
                item is message for item in getattr(self, "_pending_input_flush_batch", ())
            ):
                message["_text_input_order"] = text_order
            if replay_on_cancel and attachment_ids and attachment_id:
                attachment_ids.discard(str(attachment_id))
            raise
        except web_exceptions.ConnectionClosedError as e:
            # A retired client may surface its close after the replacement has
            # already taken over, including while sending the diagnostic.
            if stream_owner is None or not stream_owner.is_current(self):
                return
            logger.error(f"💥 Stream: Error sending data to session: {e}")
            if '1011' in str(e):
                await self.send_status(json.dumps({"code": "ERROR_1011_MIC_CHECK"}))
            if '1007' in str(e) and stream_owner.is_current(self):
                await self.send_status(json.dumps({"code": "ERROR_1007_ARREARS"}))
            if stream_owner.is_current(self):
                await self.disconnected_by_server(expected_session=stream_owner.session)
            return
        except Exception as e:
            error_message = f"Stream: Error sending data to session: {e}"
            logger.error(f"💥 {error_message}")
            await self.send_status(json.dumps({"code": "API_UNKNOWN_ERROR", "details": {"msg": error_message}}))
        finally:
            if borrowed_stickers:
                restore_borrowed_stickers()
            if attachment_ids and stream_owner is not None and stream_owner.is_current(self):
                if request is not None and str(attachment_id) in attachment_ids:
                    request.retired = True
                for owner_id in attachment_ids:
                    self.discard_text_attachments(owner_id)
            if defer_pending_flush:
                defer_pending_flush = False
                self._deferred_pending_input_flush_count = max(
                    0,
                    getattr(self, "_deferred_pending_input_flush_count", 1) - 1,
                )
                if (
                    self._deferred_pending_input_flush_count == 0
                    and self.is_active
                    and isinstance(self.session, OmniOfflineClient)
                ):
                    try:
                        await self._flush_pending_input_data()
                    except asyncio.CancelledError:
                        raise
                    except Exception as flush_error:
                        logger.error(
                            "💥 deferred attachment input flush failed: %s",
                            flush_error,
                        )
