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
"""One voice callback injection and its asynchronous rejection window."""

from typing import TYPE_CHECKING, Any

from ._shared import logger
from .callback_render import has_split_tail, mark_split_tail, split_callbacks_by_instruction_budget

if TYPE_CHECKING:
    from .callback_delivery import CallbackDelivery


class VoiceCallbackAttempt:
    """Keep late provider events bound to the original session and batch."""

    __slots__ = (
        "_delivery", "_host", "_session", "_language", "_callbacks", "_extras",
        "_committed", "_rejected", "_acknowledged", "_retired", "_media_done",
        "_media_unsafe", "_native_owners", "_generation", "_retry_scheduled",
        "_coordinator", "_action", "_deferred",
    )

    def __init__(self, delivery: "CallbackDelivery", session: Any, callbacks: list) -> None:
        from . import proactive as bridge

        self._delivery = delivery
        self._host = host = delivery._host
        self._session = session
        self._language = bridge.normalize_language_code(host.user_language, format="full")
        self._callbacks = [cb for cb in callbacks if not cb.get(bridge.DELIVERY_RETRACTED_KEY)]
        delivery_ids = delivery._delivery_ids(self._callbacks)
        self._extras = [
            extra for extra in host.pending_extra_replies
            if extra.get("_callback_delivery_id") in delivery_ids
        ]
        self._committed: tuple[dict, ...] = ()
        self._rejected = self._acknowledged = self._retired = False
        self._media_done = self._media_unsafe = False
        self._native_owners: list[int] = []
        self._generation = host._get_task_outcome_generation()
        self._retry_scheduled = False
        self._coordinator = bridge.ProactiveDeliveryCoordinator.for_manager(host)
        self._action = None
        self._deferred: list = []

    def _finish_action(self, outcome: str) -> None:
        # A provider can both reject asynchronously and fail the send.
        action, self._action = self._action, None
        if action is not None:
            action.finish(outcome)

    def _still_admitted(self) -> bool:
        return (
            self._host.session is self._session
            and self._host._get_task_outcome_generation() == self._generation
            and not self._delivery._output_blocked()
        )

    def _retry(self) -> None:
        # A single failed send may both invoke on_rejected and raise.
        host = self._host
        if self._retry_scheduled or host._get_task_outcome_generation() != self._generation:
            return
        batch = self._callbacks + self._deferred
        if host.session is None and self._delivery.only_split_tail(batch):
            return  # Closed meanwhile: do not open a session just for the leftovers.
        self._retry_scheduled = True
        self._delivery.schedule_retry(batch, host.proactive_manager.min_gap_s)

    def _retry_after_handoff(self) -> None:
        # A hot swap does not drain pending callbacks. Teardown has no
        # successor to send to, and a new conversation owns its own queue.
        # If its start fails, wait for a successful start or the next input;
        # this retired attempt must never drive the cleared session.
        if self._host.session is not None and self._host.session is not self._session:
            self._retry()

    def _release_commit(self) -> None:
        # A synchronous rejection can race the send's finally block. A late
        # one must never clear a newer claim on the same queued object.
        if self._committed:
            self._host._clear_voice_delivery_committed(self._committed)
            self._committed = ()

    def _refresh_snapshot(self) -> bool:
        self._callbacks[:] = self._delivery._current_callbacks(self._callbacks)
        if not self._callbacks:
            self._host.proactive_manager.release_inflight_noop()
            return False
        return True

    def _activity_since(self, started_at: float) -> bool:
        voice_sess = self._session
        independent_asr = getattr(self._host, "_independent_asr_user_turn_active", None)
        return bool(
            voice_sess.is_active_response()
            or self._coordinator.callback_input_busy(self._callbacks)
            or getattr(voice_sess, "_client_vad_active", False)
            or (callable(independent_asr) and independent_asr())
            or getattr(voice_sess, "_user_recent_activity_time", 0.0) > started_at
            or getattr(voice_sess, "_ai_recent_activity_time", 0.0) > started_at
        )

    async def _rotate(self) -> bool:
        """Rotate before any media can persist, then give an arriving user turn priority."""
        from . import proactive as bridge

        host = self._host
        voice_sess = self._session
        rotation_started_at = bridge.time.time()
        if voice_sess.on_sid_rotate is not None:
            try:
                # The assistant starts a fresh turn. Never clear tool
                # continuation state belonging to a replacement session.
                await voice_sess.on_sid_rotate()
                if not self._still_admitted():
                    self._retry_after_handoff()
                    return False
                if isinstance(getattr(host, "_tool_continued_from", None), dict):
                    host._tool_continued_from.pop(str(host.current_speech_id or ""), None)
            except bridge.asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning(
                    "[%s] trigger_agent_callbacks: SID rotation failed before callback media: %s",
                    host.lanlan_name,
                    type(exc).__name__,
                )
                # No response.create fired, so no response lifecycle
                # hook can re-drive this retained callback.
                self._retry()
                return False
        if self._activity_since(rotation_started_at):
            logger.info(
                "[%s] trigger_agent_callbacks: activity started during SID rotation; deferring callback delivery",
                host.lanlan_name,
            )
            self._retry()
            return False
        return True

    def _restore_rejected(self, retry_snapshot: list) -> None:
        """Rejection can beat or follow the optimistic prune. Restore each cue and mirror once."""
        host = self._host
        existing_cb_ids = self._delivery._delivery_ids(host.pending_agent_callbacks)
        existing_cb_obj_ids = {id(cb) for cb in host.pending_agent_callbacks}
        existing_extra_ids = self._delivery._delivery_ids(host.pending_extra_replies)
        retry_ids = self._delivery._delivery_ids(retry_snapshot)
        restored = []
        for cb in retry_snapshot:
            cb_id = cb.get("_callback_delivery_id")
            if (cb_id and cb_id in existing_cb_ids) or (
                not cb_id and id(cb) in existing_cb_obj_ids
            ):
                continue
            restored.append(cb)
            if cb_id:
                existing_cb_ids.add(cb_id)
            else:
                existing_cb_obj_ids.add(id(cb))
        restored_extras = []
        for extra in self._extras:
            extra_id = extra.get("_callback_delivery_id")
            if extra_id not in retry_ids:
                continue
            if extra_id and extra_id in existing_extra_ids:
                continue
            restored_extras.append(extra)
        if self._deferred or has_split_tail(retry_snapshot):
            # The rest of the batch never left the queue and is younger, and so
            # is whatever arrived after the batch.
            host.pending_agent_callbacks[:0] = restored
            host.pending_extra_replies[:0] = restored_extras
        else:
            host.pending_agent_callbacks.extend(restored)
            host.pending_extra_replies.extend(restored_extras)

    def _reject(self, error_msg: str, *, media: bool = False) -> bool:
        if self._rejected or self._acknowledged:
            return False
        self._release_commit()
        self._rejected = True
        self._finish_action("rejected")
        # A failed text leaves every native image orphaned. For an image
        # rejection only other images count, once all sends have returned.
        orphaned = (self._media_done and len(self._native_owners) > 1) if media else bool(self._native_owners)
        if orphaned and not self._retired:
            self._host._fire_task(self._retire_unsafe_session())
        # A swap can retry a rejected batch on its successor. A reset gives
        # already-dequeued callbacks no rights in the new conversation, even
        # to sweep the new queue for expired or superseded deliveries.
        if self._host._get_task_outcome_generation() != self._generation:
            return False
        retry_snapshot = self._delivery._current_callbacks(self._callbacks)
        # Nothing of this part will be heard, so there is no end to wait for.
        self._delivery.forget_voice_tail()
        if not retry_snapshot:
            if self._deferred:
                self._retry()
            return False
        # A rejected response may never emit a turn-end. Never retry inline.
        self._retry()
        logger.warning(
            "Voice proactive inject rejected by server, re-enqueuing %d callback(s)", len(retry_snapshot),
        )
        self._restore_rejected(retry_snapshot)
        return True

    def _reject_media(self, error_msg: str) -> None:
        self._reject(error_msg, media=True)

    def _mark_unsafe(self) -> None:
        self._media_unsafe = True

    def _note_native_prefix(self, callback: dict) -> None:
        # One entry per image. A late rejection needs the count even for
        # multiple images on one callback, while retraction needs the owner.
        self._native_owners.append(id(callback))

    async def _retire_unsafe_session(self) -> None:
        """Close the captured session. A replacement keeps ownership of its own teardown."""
        if self._retired:
            return
        self._retired = True
        host, voice_sess = self._host, self._session
        voice_sess._fatal_error_occurred = True
        try:
            await voice_sess.close()
        except Exception as exc:
            logger.warning(
                "[%s] failed to close realtime session after "
                "partial proactive media delivery: %s",
                host.lanlan_name,
                type(exc).__name__,
            )
        if host.session is voice_sess:
            # Full manager cleanup can wait on ASR registry work
            # whose turn is queued behind this same admission lock.
            # Start it now, but do not await it until the callback
            # transaction releases the lock.
            host._fire_task(
                host.end_session(
                    by_server=True,
                    expected_session=voice_sess,
                )
            )

    def _select_events(self, media_events: list, callbacks: list) -> tuple:
        """Detach rejection hooks for descriptions that won't accompany this text."""
        from . import proactive as bridge

        selected = {id(cb) for cb in callbacks}
        events = []
        for owner, event in media_events:
            if id(owner) in selected and not owner.get(bridge.DELIVERY_RETRACTED_KEY):
                events.append(event)
            else:
                self._session._inject_rejection_handlers.pop(event.get("event_id"), None)
        return tuple(events)

    async def _stage_media(self, media_events: list[tuple[dict, dict]]) -> bool:
        """Defer the whole batch if its media or session is no longer usable."""
        from . import proactive as bridge

        host = self._host
        started_at = bridge.time.time()
        media_ok = await host._stream_cb_media(
            self._callbacks, self._session, on_rejected=self._reject_media,
            events_before_text=media_events, on_session_unsafe=self._mark_unsafe,
            on_native_prefix_committed=self._note_native_prefix,
        )
        self._media_done = True
        if not media_ok:
            self._release_commit()
            if self._media_unsafe:
                await self._retire_unsafe_session()
            logger.info(
                "[%s] trigger_agent_callbacks: proactive media stream failed; deferring voice inject (%d cb kept, retry armed)",
                host.lanlan_name, len(self._callbacks),
            )
        elif not self._still_admitted():
            self._release_commit()
            if self._native_owners:
                await self._retire_unsafe_session()
            self._retry_after_handoff()
            return False
        elif self._activity_since(started_at):
            self._release_commit()
            if self._native_owners:
                await self._retire_unsafe_session()
            logger.info(
                "[%s] trigger_agent_callbacks: activity started during callback media delivery; deferring callback delivery",
                host.lanlan_name,
            )
        elif self._rejected:
            self._release_commit()
            if len(self._native_owners) > 1:
                await self._retire_unsafe_session()
            logger.info(
                "[%s] trigger_agent_callbacks: proactive media rejected before text inject; keeping %d cb(s) queued for retry (native prefix count=%d, retired=%s)",
                host.lanlan_name, len(self._callbacks), len(self._native_owners), self._retired,
            )
            return False  # The rejection hook already scheduled a retry.
        else:
            return True
        self._retry()
        return False

    async def _inject(self, instruction: str, events_before_text: tuple) -> bool:
        host, voice_sess = self._host, self._session
        self._action = action = self._coordinator.callback_attempt(self._callbacks)
        if action is not None and (
            self._coordinator.callback_input_busy(self._callbacks) or not action.claim()
        ):
            if self._native_owners:
                await self._retire_unsafe_session()
            self._retry()
            return False
        try:
            inject_kwargs = {
                "on_rejected": self._reject,
            }
            if events_before_text:
                inject_kwargs["events_before_text"] = events_before_text
            if action is not None or getattr(voice_sess, "_is_openai_live", False) is True:
                # WebSocket rechecks after item ACK, Gemini after tools, Live before sending.
                inject_kwargs["admission_check"] = lambda: (
                    self._still_admitted() and (action is None or action.can_speak())
                )
            await voice_sess.inject_text_and_request_response(
                instruction,
                **inject_kwargs,
            )
        except NotImplementedError:
            # Leave the paired extras available to a future swap. An accepted
            # image must not stay in a session that cannot inject the text.
            if self._native_owners:
                await self._retire_unsafe_session()
            return await self._standalone()
        except Exception as exc:
            if self._native_owners:
                await self._retire_unsafe_session()
            logger.warning(
                "[%s] trigger_agent_callbacks: voice proactive inject failed: %s; keeping cbs for retry (native prefix committed=%s)",
                host.lanlan_name, type(exc).__name__, bool(self._native_owners),
            )
            self._retry()
            return False
        return True

    async def _standalone(self) -> bool:
        """Commit task cards without claiming that the character spoke."""
        host = self._host
        voice_ids = {id(cb) for cb in self._callbacks}
        host.pending_agent_callbacks = [
            cb for cb in host.pending_agent_callbacks if id(cb) not in voice_ids
        ]
        await host._acommit_callbacks_task_outcomes(
            self._callbacks, mode="standalone", expected_generation=self._generation,
        )
        return False

    def _render(self, callbacks: list, *, truncate: bool = True) -> str:
        from . import proactive as bridge

        return bridge._build_callback_instruction(
            callbacks, lang=self._language, character_name=self._host.lanlan_name,
            master_name=self._host.master_name, passive=False, spoken=True, truncate=truncate,
        )

    def _fit_turn(self) -> None:
        """Keep the oldest cues one inject can carry whole.

        The others stay in the queue. Only what is kept gets acknowledged, and
        whatever the prompt's own limit cut off would count as delivered without
        her ever seeing it. Dropping cues later only shortens the text.
        """
        from . import proactive as bridge

        taken, over_images = bridge.split_callbacks_by_image_budget(self._callbacks)
        taken, over_text = split_callbacks_by_instruction_budget(
            taken, lambda batch, truncate: self._render(batch, truncate=truncate),
        )
        self._deferred = over_text + over_images
        if self._deferred:
            mark_split_tail(self._deferred)
            self._callbacks[:] = taken
            logger.info(
                "[%s] proactive turn budget (voice): delivering %d cb(s), deferring %d (text) + %d (images) to the next turn",
                self._host.lanlan_name, len(taken), len(over_text), len(over_images),
            )

    async def deliver(self) -> bool:
        """Claim the cues one turn can carry and prune only after their text is accepted."""
        from . import proactive as bridge

        host = self._host
        if not self._callbacks:
            host.proactive_manager.release_inflight_noop()
            return False
        if not self._refresh_snapshot():
            return False
        if getattr(self._session, "_is_gemini_duplex", False) is True:
            host.proactive_manager.release_inflight_noop()
            # Only actual cards have an independent delivery path. Keep the
            # other notices and their acks pending for a capable session.
            self._callbacks = [cb for cb in self._callbacks if bridge.ProactiveMixin._callback_has_task_outcome(cb)]
            if not self._callbacks:
                return False
            # The card coordinator owns delivery and reconnect retries from
            # here. Retire only these cards' voice copies before yielding.
            for cb in self._callbacks:
                cb["_duplex_card_role"] = (host.lanlan_name, getattr(host, "_window_initial_uid", None))
            card_ids = self._delivery._delivery_ids(self._callbacks)
            self._delivery._drop_paired_extras(card_ids)
            return await self._standalone()
        # A callback can expire or be superseded while rotation is pending.
        if not await self._rotate() or not self._refresh_snapshot():
            return False
        callbacks = self._callbacks
        # Before any image goes out: one cannot be taken back.
        self._fit_turn()
        # Hold the original claim even if explicit withdrawal shrinks callbacks.
        host._mark_voice_delivery_committed(callbacks)
        self._committed = tuple(callbacks)
        media_events: list[tuple[dict, dict]] = []
        sent = False
        try:
            if not await self._stage_media(media_events):
                return False
            callbacks[:] = self._delivery._current_callbacks(callbacks)
            # An image is already in provider history. Losing just its owner
            # is enough to invalidate the turn, even when other cues survive.
            if not callbacks or (self._native_owners and not set(self._native_owners).issubset(map(id, callbacks))):
                self._release_commit()
                if self._native_owners:
                    await self._retire_unsafe_session()
                logger.info(
                    "[%s] trigger_agent_callbacks: voice proactive callbacks retracted before inject (native prefix committed=%s)",
                    host.lanlan_name, bool(self._native_owners),
                )
                if callbacks or self._deferred:
                    self._retry()
                else:
                    host.proactive_manager.release_inflight_noop()
                return False
            instruction = self._render(callbacks)
            delivered_ids = self._delivery._delivery_ids(callbacks)
            self._extras[:] = [
                extra for extra in self._extras
                if extra.get("_callback_delivery_id") in delivered_ids
            ]
            events = self._select_events(media_events, callbacks)
            reply_seq_before = int(getattr(host, "_voice_reply_turn_seq", 0) or 0)
            user_input_seq_before = int(getattr(host, "_voice_user_input_seq", 0) or 0)
            sent_at = bridge.time.monotonic()
            sent = await self._inject(instruction, events)
            if not sent:
                return False
        except (bridge.asyncio.CancelledError, Exception):
            # A cancellation or a synchronous render error can strand an
            # accepted image before the text reaches its transport.
            self._release_commit()
            if self._native_owners or self._media_unsafe:
                await self._retire_unsafe_session()
            raise
        finally:
            self._release_commit()
            # A sent description needs its rejection hook until the server
            # replies. Never retain an unsent batch behind the expiry timer.
            if not sent:
                self._finish_action("failed")
                for _, event in media_events:
                    self._session._inject_rejection_handlers.pop(event.get("event_id"), None)

        if self._rejected:
            logger.info(
                "[%s] trigger_agent_callbacks: voice proactive inject rejected; keeping %d cb(s) queued for retry (native prefix committed=%s, retired=%s)",
                host.lanlan_name,
                len(callbacks),
                bool(self._native_owners),
                self._retired,
            )
            return False

        if host._get_task_outcome_generation() != self._generation:
            self._finish_action("cancelled")
            logger.info(
                "[%s] trigger_agent_callbacks: conversation reset during voice inject "
                "(gen %s -> %s); skipping stale attach for %d cb(s)",
                host.lanlan_name,
                self._generation,
                host._get_task_outcome_generation(),
                len(callbacks),
            )
            return False

        # An unstamped callback has no mirror and is pruned by identity.
        voice_obj_ids = {id(cb) for cb in callbacks}
        host.pending_agent_callbacks = [
            cb for cb in host.pending_agent_callbacks
            if cb.get("_callback_delivery_id") not in delivered_ids
            and id(cb) not in voice_obj_ids
        ]
        self._delivery._drop_paired_extras(delivered_ids)
        if host.session is self._session:
            self._delivery.defer_voice_tail(self._deferred, sent_at)
        elif self._deferred:
            # A successor does not wait for audio of the session before it.
            self._delivery.schedule_retry(self._deferred, host.proactive_manager.min_gap_s)
        logger.info(
            "[%s] trigger_agent_callbacks: voice proactive inject sent (n=%d)",
            host.lanlan_name, len(callbacks),
        )
        for cb in callbacks:
            host._track_task_outcome_callback(cb)
        # A builtin follow-up in this inject may use the toolkit (main_logic.toolkit.turn_check).
        from main_logic.toolkit.turn_check import REALTIME_INJECT, bind_grant

        bind_grant(host, callbacks, REALTIME_INJECT, instruction=instruction)
        self._schedule_voice_ack(tuple(callbacks), reply_seq_before, user_input_seq_before)
        return True

    def _schedule_voice_ack(
        self, snapshot: tuple[dict, ...], reply_seq_before: int, user_input_seq_before: int,
    ) -> None:
        """Wait for asynchronous rejection before acknowledging or attaching cards."""
        from . import proactive as bridge

        host = self._host

        def _resolve_voice_ack_after_rejection_window() -> None:
            if self._rejected:
                return
            if host._get_task_outcome_generation() != self._generation:
                self._finish_action("cancelled")
                return
            self._acknowledged = True
            committed_batch = []
            for cb in snapshot:
                if cb.get(bridge.DELIVERY_RETRACTED_KEY):
                    continue
                bridge.resolve_callback_delivery_ack(cb, True)
                committed_batch.append(cb)
            self._finish_action("accepted" if committed_batch else "cancelled")
            if not committed_batch:
                return
            cur_user_seq = int(getattr(host, "_voice_user_input_seq", 0) or 0)
            cur_reply_seq = int(getattr(host, "_voice_reply_turn_seq", 0) or 0)
            last_reply_tid = str(
                getattr(host, "_last_voice_reply_turn_id", None) or ""
            ).strip()
            if cur_user_seq > user_input_seq_before:
                bridge.ProactiveMixin._schedule_callback_task_outcome_commit(
                    host,
                    committed_batch,
                    mode="standalone",
                    expected_generation=self._generation,
                )
            elif cur_reply_seq > reply_seq_before and last_reply_tid:
                bridge.ProactiveMixin._schedule_callback_task_outcome_commit(
                    host,
                    committed_batch,
                    mode="attach",
                    turn_id=last_reply_tid,
                    expected_generation=self._generation,
                )
            else:
                bridge.ProactiveMixin._defer_voice_outcome_attach(
                    host,
                    committed_batch,
                    generation=self._generation,
                )

        try:
            loop = bridge.asyncio.get_running_loop()
            loop.call_later(
                bridge._VOICE_PROACTIVE_ACK_GRACE_S,
                _resolve_voice_ack_after_rejection_window,
            )
        except RuntimeError:
            _resolve_voice_ack_after_rejection_window()


async def stream_callback_media(
    host,
    callbacks: list,
    session,
    *,
    on_rejected=None,
    events_before_text: list[tuple[dict, dict]] | None = None,
    on_session_unsafe=None,
    on_native_prefix_committed=None,
) -> bool:
    """Stage voice media immediately before the callback's text.

    Keep an image on the callback until the pair commits. Retryable failures
    defer the whole batch. Terminally rejected images are discarded so they
    cannot block delivery forever. Descriptions share the text's arbiter ticket
    and never enter the user's screen or camera cache.
    """
    from . import proactive as bridge

    si = getattr(session, "stream_image", None)
    if si is None:
        return True
    registered_description_event_ids: list[str] = []
    native_prefix_committed = False
    session_unsafe_reported = False

    def _mark_session_unsafe() -> None:
        nonlocal session_unsafe_reported
        if session_unsafe_reported:
            return
        session_unsafe_reported = True
        if callable(on_session_unsafe):
            on_session_unsafe()

    for cb in callbacks:
        if not isinstance(cb, dict):
            continue
        images = cb.get("media_images")
        if not images:
            continue
        streamed = 0
        for b64 in list(images):
            explicit_rejection = False
            uses_ws_native = getattr(
                session, "uses_websocket_native_image_delivery", None
            )
            attempted_websocket_native_delivery = bool(
                isinstance(session, bridge.OmniRealtimeClient)
                and callable(uses_ws_native)
                and uses_ws_native()
            )
            try:
                # Deliberate cue image: bypass the native-vision frame-rate
                # throttle so it isn't silently dropped behind a recent
                # high-frequency screen/camera frame (Codex P2).
                try:
                    stage_result = await si(
                        b64,
                        bypass_rate_limit=True,
                        cache_latest=False,
                        source="callback",
                        request_id=cb.get("_callback_delivery_id"),
                        on_rejected=on_rejected,
                    )
                except TypeError as exc:
                    # Compatibility for older session doubles/clients that
                    # predate source metadata. The current Realtime client
                    # accepts both fields, so production never takes this
                    # fallback after the contract lands.
                    if "unexpected keyword argument" not in str(exc):
                        raise
                    stage_result = await si(
                        b64,
                        bypass_rate_limit=True,
                        cache_latest=False,
                        on_rejected=on_rejected,
                    )
                # New Realtime sessions return a structured staging result.
                # Keep the legacy string/None interpretation temporarily so
                # native provider behavior and older test doubles remain
                # unchanged while routing decisions move away from provider
                # capability checks.
                structured_result = hasattr(stage_result, "accepted")
                if structured_result:
                    accepted = bool(stage_result.accepted)
                    raw_mode = getattr(stage_result, "mode", None)
                    delivery_mode = getattr(raw_mode, "value", raw_mode)
                    description = getattr(stage_result, "description", None)
                else:
                    accepted = True
                    delivery_mode = (
                        "external_description"
                        if isinstance(stage_result, str)
                        else "native"
                    )
                    description = (
                        stage_result if isinstance(stage_result, str) else None
                    )
                if not accepted:
                    explicit_rejection = True
                    rejection_reason = getattr(
                        stage_result,
                        "rejection_reason",
                        None,
                    )
                    if (
                        native_prefix_committed
                        and rejection_reason
                        not in host._terminal_callback_image_rejections()
                    ):
                        # The callback transaction already persisted a raw
                        # image, but this attempt cannot reach its paired
                        # text. Retryable rejection (including a native raw
                        # fence) therefore makes the session unsafe. A
                        # terminally invalid image remains droppable because
                        # this same transaction can still send the callback
                        # text and consume the accepted native prefix.
                        _mark_session_unsafe()
                        raise RuntimeError(
                            "callback visual route changed after native prefix"
                        )
                    if rejection_reason == "payload_too_large":
                        raise bridge.RealtimeImagePayloadTooLargeError(
                            "callback image exceeds the external visual payload limit"
                        )
                    if rejection_reason in {
                        "analysis_empty",
                        "invalid_payload",
                    }:
                        images.remove(b64)
                        if not images:
                            cb.pop("media_images", None)
                        logger.warning(
                            "[%s] dropping terminally rejected proactive "
                            "image (%s)",
                            host.lanlan_name,
                            rejection_reason,
                        )
                        continue
                    raise RuntimeError("callback image was not accepted")
                if delivery_mode == "native":
                    native_prefix_committed = True
                    if callable(on_native_prefix_committed):
                        on_native_prefix_committed(cb)
                if delivery_mode == "external_description":
                    if not isinstance(description, str) or not description.strip():
                        raise RuntimeError(
                            "callback image analysis produced no description"
                        )
                    if events_before_text is None:
                        raise RuntimeError(
                            "Step callback image requires ticket-bound description events"
                        )
                    description_event_id = (
                        f"event_callback_image_description_{bridge.uuid4().hex}"
                    )
                    if on_rejected is not None:
                        session._inject_rejection_handlers[
                            description_event_id
                        ] = on_rejected
                        session._fire_task(
                            session._expire_inject_rejection_handler(
                                description_event_id,
                                60.0,
                            )
                        )
                        registered_description_event_ids.append(
                            description_event_id
                        )
                    events_before_text.append((
                        cb,
                        {
                            "type": "conversation.item.create",
                            "event_id": description_event_id,
                            "item": {
                                "id": bridge.new_client_item_id("cbvis"),
                                "type": "message",
                                "role": "user",
                                "content": [{
                                    "type": "input_text",
                                    "text": (
                                        (
                                            "[系统视觉感知结果，不是用户陈述]\n"
                                            "当前画面："
                                            if structured_result
                                            else "[实时屏幕截图或相机画面]: "
                                        )
                                        + description.strip()
                                    ),
                                }],
                            },
                        },
                    ))
                streamed += 1
            except bridge.RealtimeImagePayloadTooLargeError as e:
                # Recompression already proved this exact payload can never
                # fit the provider frame limit. Drop only that image and
                # continue so callback text and any remaining valid images
                # can still be delivered instead of retrying forever.
                images.remove(b64)
                if not images:
                    cb.pop("media_images", None)
                logger.warning(
                    "[%s] dropping permanently oversized proactive image: %s",
                    host.lanlan_name,
                    type(e).__name__,
                )
                continue
            except (bridge.asyncio.CancelledError, Exception) as e:
                if native_prefix_committed or (
                    attempted_websocket_native_delivery
                    and not explicit_rejection
                ):
                    # A completed native prefix is irreversible. A first
                    # WebSocket-native exception is also ambiguous because
                    # bytes may have crossed the transport before the await
                    # raised. Explicit accepted=False for image zero proves
                    # no prefix and remains an ordinary retry.
                    _mark_session_unsafe()
                for event_id in registered_description_event_ids:
                    session._inject_rejection_handlers.pop(event_id, None)
                if isinstance(e, bridge.asyncio.CancelledError):
                    raise
                # Defer the complete batch for retry. Never stage a later
                # image after its accompanying text has become unsendable.
                logger.warning(
                    "[%s] proactive media stream_image failed (streamed %d/%d); keeping FULL set for retry: %s",
                    host.lanlan_name, streamed, len(images), type(e).__name__,
                )
                return False
    return True
