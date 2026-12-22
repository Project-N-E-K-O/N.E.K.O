# -- coding: utf-8 --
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
"""Ephemeral proactive speech turn orchestration (``prompt_ephemeral``).

Internal mixin composed by ``main_logic.omni_realtime_client._responses``.
Patchable symbols on ``_responses`` (including ``asyncio``, ``logger``,
``time``, ``uuid``, ``new_client_item_id``, ``VisualDeliveryMode``,
``_IMAGE_ANALYSIS_PENDING_DESCRIPTION``,
``_PROACTIVE_INJECT_DELIVERY_TIMEOUT_SECONDS``,
``_PROACTIVE_TICKET_CANCEL_OBSERVE_TIMEOUT_SECONDS``, and
``_proactive_text_instruction``) are resolved lazily via function-local
``from . import _responses as _responses_facade`` imports.
"""

from __future__ import annotations

from typing import Any, Callable, Dict, Optional


class _ResponseProactiveEphemeralMixin:
    async def prompt_ephemeral(
        self,
        instruction: str = "",
        *,
        language: str = "zh",
        user_turn_active: Optional[Callable[[], bool]] = None,
        session_owned: Optional[Callable[[], bool]] = None,
        vision_allowed: Optional[Callable[[], bool]] = None,
    ) -> bool:
        """Inject a text turn and explicitly request proactive speech.

        Realtime providers now all accept text input, so proactive turns no
        longer synthesize and upload a fake user WAV to trip server VAD.  This
        avoids bogus ASR transcripts in the UI and removes the pacing/race
        surface of a multi-chunk audio injection.

        Pending native visual context is sent immediately before the text turn.
        Standard StepFun remains the only non-native realtime provider: when a
        VISION_MODEL description is available, it is injected as text first.

        ``vision_allowed`` lets the caller withhold that visual context (screen
        source not enabled, or consent revoked). It is read again right before
        the frame is sent; an error reading it counts as not allowed.
        """
        from . import _responses as _responses_facade
        # ── Guard checks ──────────────────────────────────────────────
        if self._fatal_error_occurred:
            return False
        if self._proactive_inject_awaiting_outcome:
            _responses_facade.logger.debug("prompt_ephemeral: skipped — another proactive inject is pending")
            return False
        if self._is_gemini:
            if self._gemini_session is None:
                return False
        elif self.ws is None:
            return False
        if self.is_active_response():
            _responses_facade.logger.debug(
                "prompt_ephemeral: skipped — response arbiter is active or queued"
            )
            return False
        _now = _responses_facade.time.time()
        # ── AI-speech guard (symmetric with _user_recent_activity_time) ─────────
        # response.done / turn_complete set _is_responding False, but AI-side
        # content may continue trickling:
        #   1. Gemini turn_complete precedes final audio-frame delivery.
        #   2. Brief False between sub-turns of long Gemini responses.
        #   3. Gap from response.created to first content chunk (_is_responding True already
        #      covers this, but redundant protection is harmless).
        # A 3s window covers those premature-completion gaps, preventing proactive text from interrupting the AI's own tail.
        if _now - self._ai_recent_activity_time < self._ai_recent_activity_window:
            _responses_facade.logger.debug("prompt_ephemeral: skipped — AI recently active (%.2fs ago)",
                         _now - self._ai_recent_activity_time)
            return False
        # ── User-speech guards ───────────────────────────────────────
        # B: First check recent voice frames via independent _user_recent_activity_time;
        # signal is independent of sustain, covering first 500ms of user speech and between-sentence pauses.
        # Applies to every VAD source (RNNoise / server-VAD / RMS), no longer gated by
        # _rnnoise_vad_active. RMS threshold 500 is conservative; false positives are acceptable
        # compared with proactively interrupting user speech.
        if _now - self._user_recent_activity_time < self._user_recent_activity_window:
            _responses_facade.logger.debug("prompt_ephemeral: skipped — user recently active (%.2fs ago)",
                         _now - self._user_recent_activity_time)
            return False
        # A: Existing _client_vad_active + grace check (sustained VAD fallback).
        # Grace extended from 2s to 6s for natural pauses.
        # Gate: reliable VAD source available.
        #   - Server-VAD backends (Qwen/OpenAI): reliable speech_started/stopped,
        #     independent of RNNoise, covering 16kHz mobile utterances >8s (_user_recent_activity
        #     expires 8s after speech_started while user still speaks, requiring _client_vad_active fallback).
        #   - RNNoise client VAD (48kHz desktop + Gemini/lanlan.app+free).
        # RMS-only path (16kHz without server-VAD) is too noisy to trust; rely on _user_recent_activity.
        if self._has_server_vad or self._rnnoise_vad_active:
            if self._client_vad_active:
                _responses_facade.logger.debug("prompt_ephemeral: skipped — user speaking (VAD active)")
                return False
            if _now - self._client_vad_last_speech_time < self._client_vad_grace_period:
                _responses_facade.logger.debug("prompt_ephemeral: skipped — VAD grace period")
                return False
        if callable(user_turn_active) and user_turn_active():
            _responses_facade.logger.debug(
                "prompt_ephemeral: skipped — external user turn is active"
            )
            return False

        if getattr(self, "_is_openai_live", False) is True:
            connection = self.ws

            def still_owned():
                return (
                    self.ws is connection
                    and (not callable(session_owned) or session_owned())
                    and not (callable(user_turn_active) and user_turn_active())
                )

            text = instruction.strip() or _responses_facade._proactive_text_instruction(
                language, has_vision=False
            )
            return await connection.updates.announce(text, still_owned)

        outcome_observed = _responses_facade.asyncio.Event()
        delivery_rejected = False
        visual_delivery_rejected = False
        rejection_message = ""
        visual_event_id: str | None = None
        events_before_text: tuple[Dict[str, Any], ...] = ()
        # Whether this turn actually wrote raw frames into provider context; on race-related early returns,
        # use this to decide whether snapshot is consumed.
        _raw_frame_sent = False
        external_visual_delivery = getattr(
            self,
            "_visual_delivery_mode",
            _responses_facade.VisualDeliveryMode.NATIVE,
        ) == _responses_facade.VisualDeliveryMode.EXTERNAL_DESCRIPTION

        def _on_rejected(error_msg: str) -> None:
            nonlocal delivery_rejected, rejection_message
            delivery_rejected = True
            rejection_message = error_msg
            if (
                not visual_delivery_rejected
                and self._looks_like_response_conflict(error_msg)
            ):
                # A response-conflict rejection happens only after the arbiter
                # has persisted every event preceding response.create,
                # including this snapshot's native image or Step description.
                # The competing response can already see that context, so do
                # not offer it to the next scheduled proactive turn. Exact
                # visual-event rejection still re-arms it via
                # _on_visual_rejected instead.
                _mark_snapshot_consumed_if_current()
            _responses_facade.logger.warning("prompt_ephemeral: proactive text rejected: %s", error_msg)
            outcome_observed.set()

        def _on_visual_rejected(error_msg: str) -> None:
            nonlocal visual_delivery_rejected
            visual_delivery_rejected = True
            if (
                getattr(self, "_latest_image_generation", 0)
                == snapshot_image_generation
            ):
                self._proactive_image_consumed = False
            _on_rejected(error_msg)

        def _on_completed() -> None:
            outcome_observed.set()

        def _remove_visual_rejection_handler() -> None:
            if visual_event_id is not None:
                self._inject_rejection_handlers.pop(visual_event_id, None)

        # ── Resolve pending visual context ────────────────────────────
        # Native providers can consume an unconsumed raw frame immediately.
        # Standard StepFun cannot: stream_image() caches the frame before its
        # external VISION_MODEL analysis finishes. Defer that proactive
        # attempt until the matching description exists, or we would select a
        # screen-aware prompt without injecting any visual context and then
        # incorrectly mark the frame consumed.
        def _vision_permitted() -> bool:
            if vision_allowed is None:
                return True
            try:
                return bool(vision_allowed())
            except Exception:
                return False

        vision_permitted = _vision_permitted()
        has_pending_frame = (
            vision_permitted
            and self._latest_image_b64 is not None
            and not self._proactive_image_consumed
        )
        if (
            has_pending_frame
            and not external_visual_delivery
            and not self._supports_native_image
            and not self._image_recognized_this_turn
        ):
            _responses_facade.logger.debug(
                "prompt_ephemeral: skipped — StepFun visual analysis is pending"
            )
            return False
        # Independent ASR fenced raw frames: microphone routing belongs to Core and frames cannot use provider
        # connection, but stage_multimodal_frame still keeps observation cache warm. During fencing,
        # treating has_vision as true makes native injection below fail against the fence, losing the entire proactive
        # message including text. Screen-sharing frames continuously refill cache,
        # silencing the whole session. Treat fenced turns as no vision: degrade to text, leave frames unconsumed,
        # and use them in a later turn after the fence lifts.
        raw_delivery_fenced = (
            getattr(self, "_raw_visual_delivery_blocked", False)
            and not external_visual_delivery
        )
        has_vision = vision_permitted and (
            self._image_recognized_this_turn
            or (
                (self._supports_native_image or external_visual_delivery)
                and has_pending_frame
                and not raw_delivery_fenced
            )
        )
        # Snapshot the current image so concurrent stream_image() calls don't
        # cause us to mark a newer frame as consumed.
        snapshot_image_b64 = self._latest_image_b64 if has_vision else None
        snapshot_image_generation = (
            getattr(self, "_latest_image_generation", 0) if has_vision else None
        )

        def _mark_snapshot_consumed_if_current() -> None:
            if (
                has_vision
                and getattr(self, "_latest_image_generation", 0)
                == snapshot_image_generation
            ):
                self._proactive_image_consumed = True
                if not self._supports_native_image:
                    # The completed Step annotation belongs to the consumed
                    # generation. Rearm analysis only here; response.done may
                    # belong to an unrelated response while this frame is
                    # still waiting for its proactive delivery.
                    self._image_recognized_this_turn = False
                    self._image_description = _responses_facade._IMAGE_ANALYSIS_PENDING_DESCRIPTION

        # Text-triggered turns do not produce the server-VAD speech_stopped
        # event that normally starts a fresh external-TTS turn. Rotate before
        # persisting visual context so activity that wins while the callback
        # is blocked cannot consume an image from an abandoned proactive turn.
        if self._has_server_vad and self.on_sid_rotate is not None:
            try:
                await self.on_sid_rotate()
            except _responses_facade.asyncio.CancelledError:
                raise
            except Exception as exc:
                _responses_facade.logger.warning(
                    "prompt_ephemeral: SID rotation failed before visual inject: %s",
                    exc,
                )
                return False
            if (
                self.is_active_response()
                or self._client_vad_active
                or (callable(user_turn_active) and user_turn_active())
                or self._user_recent_activity_time > _now
                or self._ai_recent_activity_time > _now
            ):
                _responses_facade.logger.info(
                    "prompt_ephemeral: skipped — activity started during SID rotation"
                )
                return False

            # SID rotation can yield long enough for Core to reconcile an
            # independent/blocked visual route. A snapshot captured under the
            # old mode must not cross that boundary into a different ASR turn;
            # retry from the new route instead of sending it as either raw
            # media or an external description.
            current_external_visual_delivery = getattr(
                self,
                "_visual_delivery_mode",
                _responses_facade.VisualDeliveryMode.NATIVE,
            ) == _responses_facade.VisualDeliveryMode.EXTERNAL_DESCRIPTION
            if current_external_visual_delivery != external_visual_delivery:
                _responses_facade.logger.info(
                    "prompt_ephemeral: skipped — visual route changed during SID rotation"
                )
                return False
            external_visual_delivery = current_external_visual_delivery

        # Consent may be revoked while SID rotation yields. The prompt was
        # chosen with vision, so skip the turn instead of sending the frame.
        if has_vision and not _vision_permitted():
            _responses_facade.logger.info(
                "prompt_ephemeral: skipped — visual context no longer allowed"
            )
            return False

        if (
            has_vision
            and not self._is_gemini
            and (
                # One-shot description-mode cue images now use raw WebSocket events and may also be
                # rejected asynchronously, requiring this correlation handle too; otherwise
                # _on_visual_rejected() finds no owner and never rearms the snapshot.
                (self._supports_native_image and snapshot_image_b64)
                or (
                    not self._supports_native_image
                    and self._image_recognized_this_turn
                    and self._image_description
                )
            )
        ):
            # WebSocket-native image events can be rejected asynchronously
            # after the write succeeds. Correlate that exact error with this
            # proactive delivery before deciding the frame was consumed.
            # Gemini uses its SDK instead of client event IDs, so synchronous
            # SDK send failures are handled by stream_image() directly.
            visual_event_id = f"event_inject_image_{_responses_facade.uuid.uuid4().hex}"
            self._inject_rejection_handlers[visual_event_id] = _on_visual_rejected
            self._fire_task(
                self._expire_inject_rejection_handler(visual_event_id, 60.0)
            )

        if (
            has_vision
            and not external_visual_delivery
            and self._supports_native_image
            and snapshot_image_b64
        ):
            # ``bypass_rate_limit`` identifies this as one deliberate cue image.
            # stream_image also owns the provider-specific wire event, including
            # the dedicated free-service input_image_buffer.append route.
            try:
                stage_result = await self.stream_image(
                    snapshot_image_b64,
                    bypass_rate_limit=True,
                    cache_latest=False,
                    event_id=visual_event_id,
                    # Same basis as external-description below: this image accompanies a proactive/greeting
                    # turn unknown to the user. Omitting this parameter uses the default,
                    # making frame-copy plugins filtering 'proactive' miss native-provider
                    # delivery.
                    source="proactive",
                )
            except _responses_facade.asyncio.CancelledError:
                _remove_visual_rejection_handler()
                raise
            except Exception as exc:
                _remove_visual_rejection_handler()
                _responses_facade.logger.warning(
                    "prompt_ephemeral: native image inject failed; keeping visual context for retry: %s",
                    exc,
                )
                return False
            if hasattr(stage_result, "accepted"):
                raw_stage_mode = getattr(stage_result, "mode", None)
                stage_mode = getattr(raw_stage_mode, "value", raw_stage_mode)
                if not bool(stage_result.accepted) or stage_mode != "native":
                    _remove_visual_rejection_handler()
                    _responses_facade.logger.info(
                        "prompt_ephemeral: visual route changed during native image staging; keeping snapshot for retry"
                    )
                    return False
            if delivery_rejected:
                _remove_visual_rejection_handler()
                _responses_facade.logger.info(
                    "prompt_ephemeral: native image rejected before proactive text inject"
                )
                return False
        elif has_vision and external_visual_delivery and snapshot_image_b64:
            try:
                stage_result = await self.stream_image(
                    snapshot_image_b64,
                    source="proactive",
                    request_id=f"proactive-{snapshot_image_generation}",
                    bypass_rate_limit=True,
                    cache_latest=False,
                    event_id=visual_event_id,
                )
            except _responses_facade.asyncio.CancelledError:
                raise
            except Exception as exc:
                _responses_facade.logger.warning(
                    "prompt_ephemeral: external visual analysis failed: %s",
                    exc,
                )
                # A transient analysis failure is retryable. Keep the exact
                # generation unconsumed and do not downgrade this attempt to a
                # text-only nudge. Only an explicit empty analysis result below
                # is terminal for the selected frame.
                return False
            external_description = str(
                getattr(stage_result, "description", "") or ""
            ).strip()
            _raw_mode = getattr(stage_result, "mode", None)
            _stage_mode = getattr(_raw_mode, "value", _raw_mode)
            if (
                hasattr(stage_result, "accepted")
                and not bool(getattr(stage_result, "accepted", False))
                and _stage_mode == _responses_facade.VisualDeliveryMode.NATIVE.value
            ):
                # Raw cue image **never sent**: routing mode changed while waiting for send semaphore /
                # recompressing oversized images, or transport disconnected, and send_event returned False. This is not terminal
                # empty-analysis failure; treating it that way consumes an image that never reached provider
                # and degrades the turn to text. Match native delivery above:
                # detach correlation handle, retain armed snapshot, retry next proactive turn.
                _remove_visual_rejection_handler()
                _responses_facade.logger.info(
                    "prompt_ephemeral: raw cue image was not delivered; keeping snapshot for retry"
                )
                return False
            if (
                bool(getattr(stage_result, "accepted", False))
                and _stage_mode == _responses_facade.VisualDeliveryMode.NATIVE.value
            ):
                _raw_frame_sent = True
                if delivery_rejected:
                    # Provider rejected the image before this turn's text injection (raw image travels
                    # by WebSocket event; error.event_id may arrive before write returns).
                    # Sending text normally would describe an image absent from context. Match native
                    # delivery's `if delivery_rejected:` handling above.
                    _remove_visual_rejection_handler()
                    _responses_facade.logger.info(
                        "prompt_ephemeral: raw cue image rejected before proactive text inject"
                    )
                    return False
                # Image already delivered raw (description-mode one-shot cues use native channel).
                # Add only a brief explanation of what it is, avoiding a separate
                # VISION_MODEL annotation call, saving paid invocation and paraphrase distortion.
                # Same description policy as branch below: explicitly identify it as not user speech.
                events_before_text = ({
                    "type": "conversation.item.create",
                    "item": {
                        "id": _responses_facade.new_client_item_id("vis"),
                        "type": "message",
                        "role": "user",
                        "content": [{
                            "type": "input_text",
                            "text": (
                                "[系统视觉感知结果，不是用户陈述]\n"
                                "上面这张图是此刻的屏幕画面。"
                            ),
                        }],
                    },
                },)
            elif external_description:
                if not self._is_gemini:
                    visual_event_id = f"event_inject_image_{_responses_facade.uuid.uuid4().hex}"
                    self._inject_rejection_handlers[
                        visual_event_id
                    ] = _on_visual_rejected
                    self._fire_task(
                        self._expire_inject_rejection_handler(
                            visual_event_id,
                            60.0,
                        )
                    )
                visual_event = {
                    "type": "conversation.item.create",
                    "item": {
                        "id": _responses_facade.new_client_item_id("vis"),
                        "type": "message",
                        "role": "user",
                        "content": [{
                            "type": "input_text",
                            "text": (
                                "[系统视觉感知结果，不是用户陈述]\n"
                                f"当前画面：{external_description}"
                            ),
                        }],
                    },
                }
                if visual_event_id is not None:
                    visual_event["event_id"] = visual_event_id
                events_before_text = (visual_event,)
            else:
                # The selected generation reached a terminal empty/error
                # analysis result. Retire that exact snapshot so a proactive
                # retry cannot repeatedly spend vision calls on the same stale
                # frame; the generation fence preserves any newer arrival.
                _mark_snapshot_consumed_if_current()
                has_vision = False
        elif (
            has_vision
            and self._image_recognized_this_turn
            and self._image_description
        ):
            # Only standard StepFun reaches this path. Queue the description
            # in the same arbiter ticket as the proactive text/response so its
            # event id participates in the delivery outcome instead of being
            # an uncorrelated fire-and-forget conversation item.
            events_before_text = ({
                "type": "conversation.item.create",
                "event_id": visual_event_id,
                "item": {
                    "id": _responses_facade.new_client_item_id("vis"),
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": self._image_description}],
                },
            },)

        # Consent may also be revoked while the image is staged or analyzed
        # (external analysis can take seconds). Do not send the screen-aware
        # turn; account for a raw frame already in provider context exactly
        # like the activity race below.
        if has_vision and not _vision_permitted():
            if (
                snapshot_image_b64
                and self._supports_native_image
                and (not external_visual_delivery or _raw_frame_sent)
            ):
                _mark_snapshot_consumed_if_current()
            else:
                _remove_visual_rejection_handler()
            _responses_facade.logger.info(
                "prompt_ephemeral: skipped — visual context revoked during visual inject"
            )
            return False

        # Re-check activity after any image await. A user or AI turn that won
        # during the visual send must preempt this proactive response.create.
        # The manager can also replace this client during the await; a retired
        # session must never receive a nudge whose result would be discarded.
        if callable(session_owned) and not session_owned():
            _remove_visual_rejection_handler()
            _responses_facade.logger.info(
                "prompt_ephemeral: skipped — session ownership changed during visual inject"
            )
            return False
        if (
            self.is_active_response()
            or (callable(user_turn_active) and user_turn_active())
            or self._user_recent_activity_time > _now
            or self._ai_recent_activity_time > _now
        ):
            if (
                has_vision
                and snapshot_image_b64
                and self._supports_native_image
                and (not external_visual_delivery or _raw_frame_sent)
            ):
                # The raw frame is already persistent provider context and may
                # be consumed by the turn that won this race. Account for it
                # now to avoid resending duplicate/stale visual context. Keep
                # the exact rejection handler alive so a late provider error
                # can re-arm the snapshot.
                #
                # Criterion is whether raw frames actually sent this turn, not current delivery mode: description-mode
                # one-shot cues now also use raw channel, so mode checks miss them. That
                # image is already in provider context but snapshot stays armed, resending it
                # on the next proactive turn.
                _mark_snapshot_consumed_if_current()
            else:
                # Step's description is only queued below, so no visual event
                # was sent when activity won this pre-inject gate.
                _remove_visual_rejection_handler()
            _responses_facade.logger.info("prompt_ephemeral: skipped — activity started during visual inject")
            return False

        text = instruction.strip() or _responses_facade._proactive_text_instruction(
            language,
            has_vision=has_vision,
        )

        proactive_ticket = None
        # Captured before the inject so the timeout path below can tell a
        # still-ours generation from one a later user turn took over.
        ephemeral_scope = getattr(self, "_tool_scope_generation", 0)

        def _ephemeral_scope_still_ours() -> bool:
            return ephemeral_scope == getattr(self, "_tool_scope_generation", 0)

        try:
            inject_kwargs = {
                "on_rejected": _on_rejected,
                "on_completed": _on_completed,
            }
            if events_before_text:
                inject_kwargs["events_before_text"] = events_before_text
            if has_vision and vision_allowed is not None:
                # The visual context and screen-aware text can wait in the
                # response queue; re-check consent when they are dispatched.
                inject_kwargs["admission_check"] = _vision_permitted
            proactive_ticket = await self.inject_text_and_request_response(
                text,
                **inject_kwargs,
            )
        except _responses_facade.asyncio.CancelledError:
            # inject_text_and_request_response may discover that cancellation
            # lost to this exact ticket's successful terminal state while it
            # was still awaiting ticket.sent. Its completion callback is the
            # authoritative signal that the snapshot was delivered.
            if outcome_observed.is_set() and not delivery_rejected:
                _mark_snapshot_consumed_if_current()
            else:
                _remove_visual_rejection_handler()
            raise
        except Exception as exc:
            _remove_visual_rejection_handler()
            _responses_facade.logger.warning(
                "prompt_ephemeral: proactive text inject failed; keeping visual context for retry: %s",
                exc,
            )
            return False
        try:
            await _responses_facade.asyncio.wait_for(
                outcome_observed.wait(),
                timeout=_responses_facade._PROACTIVE_INJECT_DELIVERY_TIMEOUT_SECONDS,
            )
        except _responses_facade.asyncio.CancelledError:
            # The inject itself has already returned, so cancellation here
            # must target the retained ticket rather than leaving a response
            # alive whose visual snapshot this coroutine can no longer consume.
            cancellation_requested = True
            ticket_completed = False
            try:
                if proactive_ticket is not None:
                    cancellation_requested = await _responses_facade.asyncio.shield(
                        self._ensure_response_arbiter().cancel_ticket(
                            proactive_ticket
                        )
                    )
                elif not outcome_observed.is_set():
                    # Same fence as the timeout path below, and for the same
                    # reason: with no ticket this is a raw client_content
                    # interrupt aimed at whatever is generating NOW, so after
                    # a real user turn it would cancel THEIR response.
                    await _responses_facade.asyncio.shield(
                        self.cancel_response(
                            send_guard=_ephemeral_scope_still_ours,
                        )
                    )
            except Exception as cancel_exc:
                _responses_facade.logger.warning(
                    "prompt_ephemeral: cancellation cleanup failed: %s",
                    cancel_exc,
                )
            # The receive loop may have resolved this exact ticket just before
            # cancellation reached cancel_ticket(). Its terminal no-op is
            # authoritative: consume a successful delivery instead of
            # re-offering the same visual context to the scheduler.
            if proactive_ticket is not None and not cancellation_requested:
                ticket_done = getattr(proactive_ticket, "done", None)
                if ticket_done is not None:
                    try:
                        await _responses_facade.asyncio.wait_for(
                            _responses_facade.asyncio.shield(ticket_done),
                            timeout=(
                                _responses_facade._PROACTIVE_TICKET_CANCEL_OBSERVE_TIMEOUT_SECONDS
                            ),
                        )
                    except (_responses_facade.asyncio.CancelledError, _responses_facade.asyncio.TimeoutError):
                        pass
                    except Exception:
                        pass
                    else:
                        ticket_completed = True
                        _mark_snapshot_consumed_if_current()
            if not ticket_completed:
                _remove_visual_rejection_handler()
            raise
        except _responses_facade.asyncio.TimeoutError:
            # Gemini has no exact response ticket. Its turn_complete callback
            # may settle this outcome at the timeout boundary after wait_for
            # has already chosen the timeout branch. Observe that local gate
            # before issuing an unscoped client-content interruption, which
            # could otherwise cancel a newer turn.
            outcome_settled = outcome_observed.is_set()
            if outcome_settled:
                _responses_facade.logger.info(
                    "prompt_ephemeral: proactive outcome settled at delivery timeout boundary"
                )
            ticket_completed = False
            # ``response.done`` can resolve the exact ticket at the timeout
            # boundary before its observer gets a turn to set
            # ``outcome_observed``. Treat that completed result as the
            # authoritative delivery outcome; otherwise we would preserve an
            # already-consumed visual snapshot and resend it on the next
            # scheduler attempt.
            ticket_done = getattr(proactive_ticket, "done", None)
            if (
                not outcome_settled
                and ticket_done is not None
                and ticket_done.done()
            ):
                try:
                    ticket_done.result()
                except _responses_facade.asyncio.CancelledError:
                    pass
                except Exception:
                    pass
                else:
                    ticket_completed = True
            if not outcome_settled and ticket_completed:
                _responses_facade.logger.info(
                    "prompt_ephemeral: proactive ticket completed at delivery timeout boundary"
                )
            if not outcome_settled and not ticket_completed:
                # Keep this request quarantined until its own terminal
                # lifecycle arrives: clearing the shared maps here would let a
                # late response.done sweep handlers registered by a retry.
                # Ask the provider to terminate the hanging response so the
                # normal response.done/error path releases the gate promptly.
                # If even the cancel lifecycle never arrives, the existing 60s
                # TTL remains the conservative final backstop.
                cancellation_requested = True
                try:
                    if proactive_ticket is not None:
                        cancellation_requested = (
                            await self._ensure_response_arbiter().cancel_ticket(
                                proactive_ticket,
                                wait=False,
                            )
                        )
                    else:
                        # Gemini has no ticket to cancel, so this is a raw
                        # client_content interrupt aimed at whatever is
                        # generating now. Guard it: after a new user turn it
                        # would cancel THEIR response instead of ours.
                        await self.cancel_response(
                            send_guard=_ephemeral_scope_still_ours,
                        )
                except Exception as cancel_exc:
                    _responses_facade.logger.warning(
                        "prompt_ephemeral: timed-out response cancel failed; keeping inject quarantined: %s",
                        cancel_exc,
                    )
                # cancel_ticket() atomically reports a terminal/missing exact
                # request as a no-op. Its worker may still need one event-loop
                # turn to publish ticket.done, so consume that authoritative
                # result before classifying the timeout as failed.
                if proactive_ticket is not None and not cancellation_requested:
                    ticket_done = getattr(proactive_ticket, "done", None)
                    if ticket_done is not None:
                        try:
                            await _responses_facade.asyncio.shield(ticket_done)
                        except _responses_facade.asyncio.CancelledError:
                            pass
                        except Exception:
                            pass
                        else:
                            ticket_completed = True
                if ticket_completed:
                    _responses_facade.logger.info(
                        "prompt_ephemeral: proactive ticket completed while timeout cancellation no-op'd"
                    )
                    # Fall through to the normal success path so the matching
                    # visual snapshot is consumed exactly once.
                else:
                    _responses_facade.logger.warning(
                        "prompt_ephemeral: proactive text delivery timed out; keeping visual context for retry"
                    )
                    _remove_visual_rejection_handler()
                    return False
        if delivery_rejected:
            if visual_delivery_rejected and proactive_ticket is not None:
                try:
                    await self._ensure_response_arbiter().cancel_ticket(
                        proactive_ticket
                    )
                except Exception as cancel_exc:
                    _responses_facade.logger.warning(
                        "prompt_ephemeral: rejected visual response cleanup failed: %s",
                        cancel_exc,
                    )
            _remove_visual_rejection_handler()
            _responses_facade.logger.info(
                "prompt_ephemeral: proactive text delivery failed; keeping visual context for retry: %s",
                rejection_message,
            )
            return False
        _mark_snapshot_consumed_if_current()
        # Native image validation/filtering errors may arrive after the text
        # response has completed. Keep the exact image handler until rejection
        # or its TTL so a late error can re-arm this snapshot for retry.
        _responses_facade.logger.info(
            "prompt_ephemeral: proactive text injected (%s)",
            "vision" if has_vision else "general",
        )
        return True
