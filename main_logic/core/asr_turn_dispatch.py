"""Core ASR transcript dispatch, wake-name correction, preview, and failure helpers.

Owner submodule for ``main_logic.core.asr_runtime`` (outside the mixin MRO).
Patched symbols on ``asr_runtime`` and ``main_logic.core`` are resolved lazily
via function-local ``from . import asr_runtime as _asr_facade`` imports.
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from main_logic.voice_turn.transcript_admission import TranscriptDisposition
import asyncio
import json
from dataclasses import replace
from main_logic.asr_client.lifecycle import VoiceLifecycleState
from main_logic.turn_context import with_task_note
from main_logic.voice_input import VoiceInputDispatchResult
from main_logic.voice_input.activation import ActivationState
from main_logic.voice_input.wake_word.transcript import correct_wake_name_prefix
from main_logic.voice_turn.contracts import AsrStatusEvent, VoicePartialEvent, VoiceTurnToken
from main_logic.omni_realtime_client._response_arbiter import ResponseAdmissionRejected
from .multimodal_turn import multimodal_turn_after_revocation, multimodal_turn_consent_unrevoked

if TYPE_CHECKING:
    from main_logic.voice_input.consumers import CoreChatTurnContext
    from main_logic.voice_input.wake_word.transcript import _WakeNameCorrection
    from main_logic.voice_turn.contracts import AsrFailureEvent, AsrLifecycleNotification, VoiceTranscriptEvent


async def _handle_core_asr_turn_abandoned(self, token: VoiceTurnToken) -> None:
    self._clear_wake_name_correction(self._wake_name_correction_for_turn(token))
    try:
        await self._send_core_asr_preview_clear(
            f"asr-{token.ingress.session_epoch}-{token.turn_id}"
        )
    finally:
        # The token, rather than current preview ownership, owns the pause.
        # Even cancellation during notification must release that old debt.
        self._voice_input_registry.invalidate_utterance(
            token,
            reason="asr_turn_abandoned",
        )
    await self._voice_input_registry.wait_idle()


def _independent_asr_user_turn_active(self) -> bool:
    """Expose a provider-neutral user-turn gate to Core collaborators."""
    if getattr(self, "_asr_route_mode", "blocked") != "independent":
        return False
    runtime = getattr(self, "_asr_runtime", None)
    lifecycle = getattr(runtime, "_asr_lifecycle", None)
    state = getattr(getattr(lifecycle, "snapshot", None), "state", None)
    pending_delivery = getattr(
        runtime,
        "has_pending_transcript_delivery",
        None,
    )
    return (
        state
        in {
            VoiceLifecycleState.PREWARMING,
            VoiceLifecycleState.ACTIVE,
            VoiceLifecycleState.DRAINING,
        }
        or callable(pending_delivery)
        and pending_delivery()
    )


def _current_wake_name_correction(self) -> _WakeNameCorrection | None:
    ticket = self._wake_name_correction
    if ticket is None:
        return None
    if ticket.preserved_final:
        if (
            self._asr_route_mode == "independent"
            and ticket.turn_token is not None
            and ticket.turn_token.ingress.session_epoch == self._capture_ingress_token().session_epoch
            and self._ingress_token_matches(ticket.turn_token.ingress)
        ):
            return ticket
        self._clear_wake_name_correction(ticket)
        return None
    status = self._voice_session_activation_status
    if (
        self._asr_route_mode != "independent"
        or self._voice_session_activation_runtime is not ticket.runtime
        or self._voice_activation_delivery_revision != ticket.delivery_revision
        or self._capture_voice_session_activation_generation() != ticket.generation
        or status is None
        or status[0] != ticket.generation
        or status[1] not in {ActivationState.REPLAYING, ActivationState.ACTIVE}
    ):
        self._clear_wake_name_correction(ticket)
        return None
    return ticket


def _wake_name_correction_for_turn(
    self, token: VoiceTurnToken,
) -> _WakeNameCorrection | None:
    ticket = self._current_wake_name_correction()
    return ticket if ticket is not None and ticket.turn_token == token else None


def _clear_wake_name_correction(
    self, ticket: _WakeNameCorrection | None,
) -> None:
    # Cleanup after an await belongs only to the ticket captured before it.
    if ticket is not None and self._wake_name_correction is ticket:
        self._wake_name_correction = None


def _preserve_wake_name_correction_after_delivery_revision(self) -> None:
    """Keep a live wake ticket valid across an in-place session handoff."""
    ticket = self._wake_name_correction
    if ticket is not None and ticket.runtime is self._voice_session_activation_runtime:
        ticket.delivery_revision = self._voice_activation_delivery_revision


async def _prepare_voice_input_turn(self, token: VoiceTurnToken) -> bool:
    self._ensure_asr_runtime_state()
    # A lease transition activates its next consumer before waiting for
    # keyed cancellation callbacks and aborting the ASR transport. Reject
    # a prepare arriving in that window before it can pin an old ingress
    # token to the newly active consumer.
    if (
        not isinstance(token, VoiceTurnToken)
        or token.ingress != self._capture_ingress_token()
        or not self._voice_input_accepts_pcm()
    ):
        return False
    ticket = self._current_wake_name_correction()
    if ticket is not None and ticket.turn_token is None:
        ticket.turn_token = token
    else:
        ticket = None
    prepared = False
    try:
        if not self._voice_input_registry.begin_utterance(token):
            return False
        prepared = await self._voice_input_registry.prepare_utterance(token)
        return prepared
    finally:
        if not prepared:
            self._clear_wake_name_correction(ticket)


async def _dispatch_voice_input_partial(
    self,
    event: VoicePartialEvent,
) -> None:
    await self._voice_input_registry.dispatch_partial(event)


async def _dispatch_voice_input_final(
    self,
    event: VoiceTranscriptEvent,
) -> bool:
    from . import asr_runtime as _asr_facade

    ticket = self._wake_name_correction_for_turn(event.turn_token)
    try:
        result = await self._voice_input_registry.dispatch_final(event)
    finally:
        # Empty finals and non-Core consumers never enter Core's callback.
        self._clear_wake_name_correction(ticket)
    if result is VoiceInputDispatchResult.CALLBACK_FAILED:
        await self._send_core_asr_status(
            AsrStatusEvent(
                code="ASR_INDEPENDENT_INJECTION_FAILED",
                provider=event.provider,
                session_epoch=event.turn_token.ingress.session_epoch,
            )
        )
    elif result is VoiceInputDispatchResult.REJECTED:
        _asr_facade.logger.debug(
            "[%s] voice input final rejected turn=%s-%s",
            self.lanlan_name,
            event.turn_token.ingress.session_epoch,
            event.turn_token.turn_id,
        )
    return result is VoiceInputDispatchResult.DELIVERED


async def _cancel_core_chat_voice_turn(
    self,
    context: CoreChatTurnContext,
    reason: str,
) -> None:
    del reason
    self._clear_wake_name_correction(
        self._wake_name_correction_for_turn(context.token)
    )
    try:
        await self._send_core_asr_preview_clear(context.external_turn_id)
    finally:
        # Registry cancellation has already consumed the keyed route. Even
        # if websocket preview cleanup is itself cancelled, the response
        # arbiter pause must be released exactly once here.
        self._abandon_core_voice_turn(
            context.external_turn_id,
            session_ref=context.session_ref,
        )


async def _prepare_core_voice_turn(
    self,
    token: VoiceTurnToken,
    *,
    session_ref: object | None = None,
    abandon_on_failure: bool = True,
) -> bool:
    from . import asr_runtime as _asr_facade

    if not self._ingress_token_matches(token.ingress):
        return False
    if self._voice_lease_owner != "core":
        return False
    if session_ref is None:
        session_ref = getattr(self, "session", None)
    if session_ref is None:
        return False
    transition_generation = self._voice_input_transition_generation
    external_turn_id = f"asr-{token.ingress.session_epoch}-{token.turn_id}"
    _asr_facade.logger.info(
        "[voice-chain] stage=asr_turn_prepare turn_id=%s session_epoch=%s provider=independent_asr",
        external_turn_id,
        token.ingress.session_epoch,
    )
    self._begin_core_multimodal_turn(external_turn_id, token)
    previous_preview_turn_id = self._core_asr_preview_turn_id
    previous_preview_turn_token = self._core_asr_preview_turn_token
    previous_preview_text = self._core_asr_preview_text
    # Turn preparation is the ordered boundary between two turns' partial
    # streams, so every preview from here on belongs to this turn. Stamping
    # the owner here is what lets a previous turn's delayed clear be
    # recognized as stale by the frontend instead of erasing this bubble.
    self._core_asr_preview_turn_id = external_turn_id
    self._core_asr_preview_turn_token = token
    self._core_asr_preview_text = ""

    def operation_is_current() -> bool:
        return bool(
            transition_generation == self._voice_input_transition_generation
            and self._voice_lease_owner == "core"
            and session_ref is self.session
            and self._ingress_token_matches(token.ingress)
        )

    prepare = getattr(session_ref, "prepare_external_voice_turn", None)
    bind_pause_guard = getattr(session_ref, "bind_external_turn_pause_guard", None)
    clear_pause_guard = getattr(session_ref, "clear_external_turn_pause_guard", None)
    runtime = getattr(self, "_asr_runtime", None)
    capture_identity = getattr(runtime, "_capture_runtime_identity", None)
    identity = capture_identity(ingress_token=token.ingress, turn_token=token) if callable(capture_identity) else None
    pause_owner_alive = None
    if callable(bind_pause_guard):
        def pause_owner_alive(owner):
            lifecycle = getattr(runtime, "_asr_lifecycle", None)
            return bool(
                owner == external_turn_id
                and operation_is_current()
                and runtime is self._asr_runtime
                and identity is not None
                and runtime._runtime_identity_matches(identity)
                and lifecycle is not None
                and lifecycle.snapshot.state is VoiceLifecycleState.ACTIVE
                and lifecycle.snapshot.turn_id == token.turn_id
                and runtime._asr_turn_prepared
            )

        pause_owner_alive.pause_owner = external_turn_id
        if not bind_pause_guard(pause_owner_alive):
            pause_owner_alive = None
    preparation_succeeded = False
    try:
        if callable(prepare):
            reconnected = await prepare(turn_id=external_turn_id)
            if reconnected is True and not await (
                self._restart_message_handler_after_session_reconnect(
                    session_ref
                )
            ):
                if abandon_on_failure:
                    self._abandon_core_voice_turn(
                        external_turn_id,
                        session_ref=session_ref,
                    )
                return False
        else:
            # Offline: close the reply this voice turn interrupted before
            # handle_new_message clears its text buffer. Its wrap-up is
            # owed and held by this turn: paid by its reply's completion,
            # or settled when the turn ends without one
            # (_abandon_core_voice_turn), never while the user is still
            # speaking.
            self._hold_owed_wrap_up_for_voice_turn(external_turn_id)
            await self._interrupt_offline_reply(session_ref)
        if not operation_is_current():
            if abandon_on_failure:
                self._abandon_core_voice_turn(
                    external_turn_id,
                    session_ref=session_ref,
                )
            return False
        record = self._core_multimodal_turns.get(external_turn_id)
        if (record is not None and getattr(self, "_role_runtime", None) is not None
                and callable(getattr(session_ref, "resident_turn_context_ids", None))):
            await self.handle_new_message(asr_turn=record)
        else:
            await self.handle_new_message()
        if operation_is_current():
            preparation_succeeded = True
            _asr_facade.logger.info(
                "[voice-chain] stage=asr_turn_ready turn_id=%s session_epoch=%s",
                external_turn_id,
                token.ingress.session_epoch,
            )
            return True
        if abandon_on_failure:
            self._abandon_core_voice_turn(
                external_turn_id,
                session_ref=session_ref,
            )
        return False
    except asyncio.CancelledError:
        if abandon_on_failure:
            self._abandon_core_voice_turn(
                external_turn_id,
                session_ref=session_ref,
            )
        raise
    except Exception:
        if abandon_on_failure:
            self._abandon_core_voice_turn(
                external_turn_id,
                session_ref=session_ref,
            )
        if not operation_is_current():
            return False
        _asr_facade.logger.warning(
            "[%s] independent ASR turn preparation failed",
            self.lanlan_name,
        )
        _asr_facade.logger.info(
            "[voice-chain] stage=asr_turn_prepare_failed turn_id=%s session_epoch=%s",
            external_turn_id,
            token.ingress.session_epoch,
        )
        return False
    finally:
        if (
            not preparation_succeeded
            and pause_owner_alive is not None
            and callable(clear_pause_guard)
        ):
            clear_pause_guard(pause_owner_alive)
        if (
            not preparation_succeeded
            and self._core_asr_preview_turn_id == external_turn_id
            and self._core_asr_preview_turn_token == token
        ):
            self._core_asr_preview_turn_id = previous_preview_turn_id
            self._core_asr_preview_turn_token = previous_preview_turn_token
            self._core_asr_preview_text = previous_preview_text
        if not preparation_succeeded:
            record = self._core_multimodal_turns.pop(external_turn_id, None)
            if record is not None:
                record.invalidated.set()


async def _submit_core_voice_turn(
    self,
    text: str,
    *,
    turn_id: str,
    session_ref: object | None = None,
    turn_context=None,
) -> None:
    """Submit a completed ASR turn to the session that produced it.

    ``session_ref`` is the session the caller already validated. Re-reading
    ``self.session`` here instead would discard that validation: the caller
    awaits a preview restore between its check and this call, and a hot swap
    or a concurrent start landing in that window would make this inject one
    conversation's transcript into another. Defaults to the current session
    only for callers that have no captured reference of their own.
    """

    if session_ref is None:
        session_ref = self.session
    if getattr(self, "response_backend", "realtime") == "offline_vlm":
        # A failed promotion-time TTS initialization leaves the Offline
        # conversation/listener usable. Retry the external TTS lifecycle on
        # every later independent-ASR turn before asking it to generate;
        # never push this concern into the general Offline stream_text path.
        await self.ensure_tts_pipeline_alive()
    submit = getattr(session_ref, "submit_external_voice_turn", None)
    if callable(submit):
        turn_context = with_task_note(self, turn_context, session_ref, text)
        if turn_context is not None and hasattr(session_ref, "resident_turn_context_ids"):
            await submit(text, turn_id=turn_id, turn_context=turn_context)
        else:
            await submit(text, turn_id=turn_id)
    else:
        await session_ref.create_response(text)


async def _dispatch_core_asr_transcript(
    self,
    event: VoiceTranscriptEvent,
    *,
    session_ref: object | None = None,
    source_game_route_identity: tuple[str, str, str] | None = None,
) -> bool | None:
    from . import asr_runtime as _asr_facade

    token = event.turn_token.ingress
    external_turn_id = f"asr-{token.session_epoch}-{event.turn_token.turn_id}"
    _asr_facade.logger.info(
        "[voice-chain] stage=asr_transcript_dispatch turn_id=%s session_epoch=%s provider=%s text_len=%d",
        external_turn_id,
        token.session_epoch,
        event.provider,
        len(event.text.strip()),
    )
    if session_ref is None:
        session_ref = getattr(self, "session", None)
    prepared_session_ref = session_ref
    transition_generation = self._voice_input_transition_generation
    # Extra context for this turn (knowledge/corpus/memory) exists only when offline clients handle it;
    # realtime voice uses tools only. Bind before try so finally can clean up.
    turn_context_job = None
    turn_context = None
    try:
        if (
            not self._ingress_token_matches(token)
            or self._voice_lease_owner != "core"
            or session_ref is None
        ):
            return
        ticket = self._wake_name_correction_for_turn(event.turn_token)
        self._clear_wake_name_correction(ticket)
        # Admission judges the original ASR text and evidence. Correction
        # only changes an accepted turn's text, never its admission policy.
        admission = _asr_facade.assess_transcript(
            event.text, event.evidence, is_voice_source=True, final=True,
        )
        if admission.disposition is TranscriptDisposition.REJECT:
            _asr_facade.logger.info("[voice-admission] turn_id=%s decision=reject reason=%s",
                        external_turn_id, admission.reason)
        if not event.text.strip() or admission.disposition is TranscriptDisposition.REJECT:
            # An empty final still completed the turn provider-side (e.g.
            # the OpenAI/Step stalled-item timeouts): Core deliberately
            # injects no user_transcript for empty text, yet the frontend
            # removes the streaming preview bubble only on
            # user_transcript / fatal teardown / session stop. Tell it
            # explicitly, or the bubble lingers and gets reused by the
            # next turn.
            await self._send_core_asr_preview_clear(external_turn_id)
            return
        if ticket is not None:
            event = replace(event, text=correct_wake_name_prefix(event.text))
        # A normal pending hot-swap may already be caching the conversation.
        # Snapshot it before handle_input_transcript appends this final: the
        # handoff candidate receives the prior context here, while the raw
        # transcript itself is submitted exactly once with its image below.
        cached_turns_before_final = [
            dict(item)
            for item in (
                getattr(self, "message_cache_for_new_session", None) or []
            )
            if isinstance(item, dict)
        ]
        turn_record = self._core_multimodal_turns.get(external_turn_id)
        if turn_record is not None:
            # Until this function's finally removes it by turn_id through _abandon_core_voice_turn,
            # this record is dispatching and successor prepare must not evict it.
            turn_record.dispatch_started = True
            await self._await_independent_visual_validation_tasks(
                external_turn_id
            )
            if (
                self._core_multimodal_turns.get(external_turn_id)
                is not turn_record
                or transition_generation
                != self._voice_input_transition_generation
                or self._voice_lease_owner != "core"
                or not self._ingress_token_matches(token)
            ):
                return
        multimodal_turn = self._snapshot_core_multimodal_turn(
            external_turn_id,
            event.text,
        )
        transcript_kwargs = {
            "is_voice_source": True,
            "source": "independent_asr",
            "metadata": {"provider": event.provider},
        }
        transcript_kwargs["source_game_route_identity"] = (
            source_game_route_identity
        )
        role_reader = None
        role_owner = getattr(self, "_role_runtime", None)
        if (
            role_owner is not None
            and session_ref is self.session
            and callable(getattr(session_ref, "resident_turn_context_ids", None))
            and role_owner.current()
        ):
            def on_role_advice(reader):
                nonlocal role_reader
                role_reader = reader

            transcript_kwargs["on_role_advice"] = on_role_advice
            if turn_record is not None and turn_record.speech_rotation is not None:
                transcript_kwargs["role_speech_rotation"] = turn_record.speech_rotation

        accepted = await self.handle_input_transcript(
            event.text,
            **transcript_kwargs,
        )
        _asr_facade.logger.info(
            "[voice-chain] stage=asr_transcript_accepted turn_id=%s accepted=%s",
            external_turn_id,
            accepted,
        )
        def route_still_core() -> bool:
            """The route-identity half, re-checkable across an await.

            Deliberately excludes ``self.session is session_ref``: a hot
            swap promoting a new session is NOT a reason to drop this
            transcript, it is a reason to submit it to the session it was
            validated against -- which ``_submit_core_voice_turn`` does via
            ``session_ref``. Folding the session check in here would make a
            hot swap silently discard the user's finished utterance.
            """
            return (
                transition_generation
                == self._voice_input_transition_generation
                and self._voice_lease_owner == "core"
                and self._ingress_token_matches(token)
                and (
                    multimodal_turn is None
                    or turn_record is None
                    or self._core_multimodal_turns.get(external_turn_id)
                    is turn_record
                )
            )

        operation_still_current = route_still_core()
        if not accepted or not operation_still_current:
            if (
                not accepted
                and operation_still_current
                and self.session is session_ref
            ):
                # Rejected text (echo suppression, takeover routing) also
                # never produces a user_transcript; drop the preview so it
                # cannot linger. Guarded on an unchanged runtime identity:
                # when the world moved on, a newer turn may already own
                # the preview bubble and the clear must not remove it.
                await self._send_core_asr_preview_clear(external_turn_id)
            return
        # Transcript accepted: retrieve concurrently with preview restoration and swap locking below.
        turn_context_job = self._start_turn_context(event.text, session=session_ref)
        def visual_ownership_lost() -> bool:
            """Whether a successor has taken this turn's frames since the freeze.

            Deliberately kept out of ``route_still_core()``: losing the
            frames must downgrade this turn to text, never drop the user's
            sentence. Re-checkable, because every await between the freeze
            and the provider call is another chance for a successor to
            prepare -- the transcript send, preview restoration, the swap
            barrier, replacement-session preparation.
            """
            return turn_record is not None and turn_record.invalidated.is_set()

        def note_screen_consent_revoked() -> None:
            _asr_facade.logger.info(
                "[%s] independent ASR turn %s saw screen consent revoked "
                "after freeze; submitting transcript without its frames",
                self.lanlan_name,
                external_turn_id,
            )

        def note_visual_ownership_lost() -> None:
            _asr_facade.logger.info(
                "[%s] independent ASR turn %s superseded after freeze; "
                "submitting transcript without its frames",
                self.lanlan_name,
                external_turn_id,
            )

        if multimodal_turn is not None and visual_ownership_lost():
            note_visual_ownership_lost()
            multimodal_turn = None
        if getattr(self, "response_backend", "realtime") == "offline_vlm":
            # handle_input_transcript historically keys voice display off
            # the session class. After a main-session VLM promotion the
            # input is still voice/independent-ASR even though the answering
            # client is Offline, so preserve the same frontend event here.
            websocket_ref = getattr(self, "websocket", None)
            send_json = getattr(websocket_ref, "send_json", None)
            if callable(send_json):
                try:
                    await send_json({
                        "type": "user_transcript",
                        "text": event.text.strip(),
                    })
                except Exception:
                    _asr_facade.logger.warning(
                        "[%s] Offline VLM voice transcript delivery failed",
                        self.lanlan_name,
                    )
        await self._restore_core_asr_preview_after_final(
            external_turn_id,
            session_epoch=token.session_epoch,
        )
        # Re-fence: the restore above awaited a websocket send, and pinning
        # session_ref only protects the SESSION half of what was checked
        # before it. A game or text takeover landing inside that await moves
        # _voice_lease_owner / _voice_input_transition_generation without
        # necessarily replacing self.session, and this would still inject
        # the transcript and start an ordinary Core response after the route
        # had left Core (Codex P2). Same shape as the fence-notify-re-fence
        # order _fail_closed_voice_route owns.
        if not route_still_core():
            return
        # Await extra context within budget; discard if routing leaves Core meanwhile.
        turn_context = await self._collect_turn_context(
            turn_context_job, still_current=route_still_core,
        )
        # Synchronize with close+promotion itself, rather than sampling
        # final_swap_task once. A swap may begin during any awaited submit;
        # sharing this barrier means it cannot close the prepared session
        # until this final finishes, while a final arriving second observes
        # the promoted replacement. Bound the wait so the serial transcript
        # dispatcher cannot be held forever by a stuck swap.
        session_swap_lock = self._core_voice_session_swap_lock
        handoff_target = None
        try:
            await asyncio.wait_for(
                session_swap_lock.acquire(),
                timeout=self._core_voice_session_swap_barrier_timeout_s,
            )
        except asyncio.TimeoutError:
            _asr_facade.logger.warning(
                "[%s] Timed out waiting for Core voice hot-swap barrier; "
                "dropping final fail-closed",
                self.lanlan_name,
            )
            return
        try:
            if not route_still_core():
                return

            # Re-read only while close+promotion is excluded. An unchanged
            # transition/ingress means a replacement session is the endpoint
            # for this same conversation, not an unrelated start.
            target_session = getattr(self, "session", None)
            if target_session is None:
                return
            if target_session is not session_ref:
                session_ref = target_session
                prepare = getattr(
                    session_ref,
                    "prepare_external_voice_turn",
                    None,
                )
                if callable(prepare):
                    reconnected = await prepare(turn_id=external_turn_id)
                    if reconnected is True and not await (
                        self._restart_message_handler_after_session_reconnect(
                            session_ref
                        )
                    ):
                        return
                if not route_still_core() or self.session is not session_ref:
                    return
            if turn_context_job is not None and session_ref is not turn_context_job.session:
                # Replacement session selected: excluding knowledge resident in the old session no longer applies.
                turn_context = None
            elif (
                role_reader is not None
                and session_ref is prepared_session_ref
                and role_owner.current()
            ):
                # Reuse the accepted transcript's reader. Never prepare another turn.
                from main_logic.role_runtime import expression

                turn_context = expression.with_advice(turn_context, role_reader)
            if multimodal_turn is None:
                await self._submit_core_voice_turn(
                    event.text,
                    turn_id=external_turn_id,
                    session_ref=session_ref,
                    turn_context=turn_context,
                )
            else:
                get_delivery = getattr(
                    session_ref,
                    "get_multimodal_turn_delivery",
                    None,
                )
                delivery = (
                    get_delivery() if callable(get_delivery) else None
                )
                delivery_value = str(
                    getattr(delivery, "value", delivery) or "handoff_required"
                )
                if delivery_value == "direct_atomic":
                    submit_multimodal = getattr(
                        session_ref,
                        "submit_multimodal_turn",
                        None,
                    )
                    if not callable(submit_multimodal):
                        raise RuntimeError(
                            "DIRECT_MULTIMODAL_SUBMIT_UNAVAILABLE"
                        )
                    # Screen consent revoked since the freeze (e.g. during
                    # retrieval): only the user's own screenshots may go.
                    multimodal_turn = multimodal_turn_after_revocation(
                        multimodal_turn,
                        getattr(self, "_screen_consent_revocation_epoch", 0),
                    )
                    if multimodal_turn is None or visual_ownership_lost():
                        # Sending transcripts, restoring previews, and acquiring the swap gate all await after
                        # the earlier check. This is the final synchronous point
                        # before actually invoking the provider.
                        if multimodal_turn is not None:
                            note_visual_ownership_lost()
                        else:
                            note_screen_consent_revoked()
                        multimodal_turn = None
                        await self._submit_core_voice_turn(
                            event.text,
                            turn_id=external_turn_id,
                            session_ref=session_ref,
                            turn_context=turn_context,
                        )
                    else:
                        try:
                            await submit_multimodal(
                                multimodal_turn.transcript,
                                multimodal_turn.images,
                                turn_id=multimodal_turn.turn_id,
                                # The channel frozen with these frames,
                                # not the one the session is on now: a
                                # session-side read drifts to the next
                                # utterance's channel across the trim /
                                # queue / send awaits.
                                source=multimodal_turn.source,
                                # Gemini additionally awaits compression before sending,
                                # allowing successor speech to take frame ownership there.
                                # Same ownership criterion as offline handoff.
                                visual_still_owned=lambda: not visual_ownership_lost(),
                                # Screen consent is re-checked there too:
                                # a revocation during that compression
                                # keeps the live frames out, while the
                                # user's own screenshots (by request_id)
                                # still go.
                                screen_consent_holds=(
                                    lambda turn=multimodal_turn: (
                                        multimodal_turn_consent_unrevoked(
                                            turn,
                                            getattr(
                                                self,
                                                "_screen_consent_revocation_epoch",
                                                0,
                                            ),
                                        )
                                    )
                                ),
                                image_request_ids=tuple(
                                    multimodal_turn.image_request_ids or ()
                                ),
                            )
                        except ResponseAdmissionRejected:
                            # Provider supersession (successor prepared and arbiter admission
                            # rejected this ticket) is later and more authoritative than
                            # Core invalidated. Rejection guarantees submitted items were
                            # fully deleted, leaving no provider trace, but this turn's text
                            # must not disappear with frames. If routing left Core,
                            # stop here without resubmitting or clearing successor pauses.
                            if not route_still_core():
                                return
                            _asr_facade.logger.info(
                                "[%s] independent ASR turn %s lost its "
                                "provider admission window; submitting "
                                "transcript without its frames",
                                self.lanlan_name,
                                external_turn_id,
                            )
                            multimodal_turn = None
                            await self._submit_core_voice_turn(
                                event.text,
                                turn_id=external_turn_id,
                                session_ref=session_ref,
                                turn_context=turn_context,
                            )
                else:
                    # Candidate connect must happen outside the swap lock so
                    # the healthy Realtime session remains usable until the
                    # replacement is ready.
                    handoff_target = session_ref
        finally:
            session_swap_lock.release()
        if handoff_target is not None:
            # A turn left without frames by a screen-consent revocation
            # needs no switch to the offline VLM; it goes as text here.
            multimodal_turn = multimodal_turn_after_revocation(
                multimodal_turn,
                getattr(self, "_screen_consent_revocation_epoch", 0),
            )
        if handoff_target is not None and (
            multimodal_turn is None or visual_ownership_lost()
        ):
            # Handoff also connects candidate sessions, taking longer than direct submission. Recheck ownership
            # after releasing the swap gate or the whole handoff moves frames for a successor.
            if multimodal_turn is None:
                note_screen_consent_revoked()
            else:
                note_visual_ownership_lost()
            handoff_target = None
            multimodal_turn = None
            await self._submit_core_voice_turn(
                event.text,
                turn_id=external_turn_id,
                session_ref=session_ref,
                turn_context=turn_context,
            )
        if handoff_target is not None:
            delivered = await self._handoff_to_offline_vlm_and_submit(
                multimodal_turn,
                expected_session=handoff_target,
                prepared_session=prepared_session_ref,
                operation_is_current=route_still_core,
                cached_turns_before_final=cached_turns_before_final,
                # Present only on the fast path where this round already uses offline;
                # realtime-handoff candidate sessions do not exist at retrieval start, so None here.
                turn_context=turn_context,
                # Handoff awaits candidate connection, promotion, TTS startup, and tool synchronization.
                # Carry ownership checks inside, never merge into
                # operation_is_current, whose False abandons the whole turn; losing images should
                # merely degrade to text-only.
                visual_still_owned=lambda: not visual_ownership_lost(),
            )
            if not delivered and route_still_core():
                await self.send_status(json.dumps({
                    "code": "ASR_MULTIMODAL_TURN_FAILED",
                    "details": {"stage": "offline_vlm_handoff"},
                }))
            return bool(delivered)
        return True
    finally:
        if turn_context_job is not None:
            turn_context_job.cancel()
        self._abandon_core_voice_turn(
            external_turn_id,
            session_ref=session_ref,
        )


async def _send_core_asr_preview(
    self,
    event: VoicePartialEvent,
    *,
    remember: bool = True,
) -> None:
    from . import asr_runtime as _asr_facade

    admission = _asr_facade.assess_transcript(event.text, event.evidence, is_voice_source=True, final=False)
    if admission.disposition is TranscriptDisposition.HOLD:
        return
    preview_owner = self._core_asr_preview_turn_token
    if event.evidence is not None and preview_owner is not None and preview_owner != event.turn_token:
        return
    if (
        event.session_epoch != self._capture_ingress_token().session_epoch
        or self._voice_lease_owner != "core"
        or self._asr_route_mode != "independent"
        or not self._voice_input_accepts_pcm()
    ):
        return
    websocket_ref = getattr(self, "websocket", None)
    send_json = getattr(websocket_ref, "send_json", None)
    if not callable(send_json):
        return
    turn_id = str(
        getattr(self, "current_speech_id", None)
        or f"asr-preview-{event.session_epoch}"
    )
    payload = {
        "type": "user_transcript_preview",
        "text": event.text,
        "turn_id": turn_id,
    }
    # ``turn_id`` stays the Core speech id (unchanged legacy field). The
    # ASR turn identity travels in its own key so the frontend compares
    # like with like; it is omitted while no turn is prepared, which keeps
    # an unkeyed bubble on the pre-existing unconditional-removal path.
    preview_turn_id = self._core_asr_preview_turn_id
    if preview_turn_id:
        payload["asr_turn_id"] = preview_turn_id
    await send_json(payload)
    # ``remember=False`` is used by the repair re-send, which only mirrors
    # what the cache already holds: it must never write its own (possibly
    # older, since ``send_json`` above is awaited) text back over a partial
    # that landed in the meantime.
    if (
        remember
        and preview_turn_id
        and self._core_asr_preview_turn_id == preview_turn_id
    ):
        self._core_asr_preview_text = event.text


async def _restore_core_asr_preview_after_final(
    self,
    finalized_turn_id: str,
    *,
    session_epoch: int,
) -> None:
    """Re-render a newer turn's preview erased by a late user_transcript.

    ``user_transcript`` is emitted by the injection path and carries no
    turn identity, so the frontend cannot tell whether it belongs to the
    bubble on screen; it removes the singleton preview unconditionally.
    When the accepted final arrives through the transcript dispatcher
    worker after the next turn already started streaming partials, that
    removal erases the newer turn's bubble. Re-send the newer turn's last
    preview text right behind the transcript on the ordered websocket so
    the bubble comes back immediately instead of waiting for whichever
    partial happens to arrive next.

    Owner and text are read here, after the injection await, never
    snapshotted before it: the injection yields, so the newer turn can
    stream further partials (or hand the bubble to a turn newer still)
    while it is in flight. Re-sending a pre-await snapshot would push the
    visible preview backwards -- until the next partial, or forever if the
    turn has stopped producing them.
    """
    from . import asr_runtime as _asr_facade

    preview_owner_turn_id = self._core_asr_preview_turn_id
    preview_owner_turn_token = getattr(
        self,
        "_core_asr_preview_turn_token",
        None,
    )
    preview_owner_text = self._core_asr_preview_text
    if (
        not preview_owner_turn_id
        or preview_owner_turn_token is None
        or not preview_owner_text
        or preview_owner_turn_id == finalized_turn_id
    ):
        return
    try:
        await self._send_core_asr_preview(
            VoicePartialEvent(
                turn_token=preview_owner_turn_token,
                text=preview_owner_text,
            ),
            remember=False,
        )
    except Exception:
        _asr_facade.logger.debug(
            "[%s] independent ASR preview restore delivery failed",
            self.lanlan_name,
        )


async def _send_core_asr_preview_clear(self, turn_id: str) -> None:
    """Ask the frontend to drop the streaming ASR preview bubble.

    Reuses the existing ``user_transcript_preview`` message with empty
    text as the clear signal: genuine partials are never empty (the ASR
    runtime strips and drops blank partials before ``on_partial``), so
    the frontend can treat an empty preview as removal without a new
    protocol message type. Identity note: finals reach Core through the
    transcript dispatcher's own worker task, so this clear can trail the
    NEXT turn's partials on the ordered websocket. It therefore carries
    ``asr_turn_id`` and the frontend drops the bubble only while that id
    still matches the displayed preview, which makes a stale clear a
    no-op instead of erasing the newer turn's bubble.
    """
    from . import asr_runtime as _asr_facade

    websocket_ref = getattr(self, "websocket", None)
    send_json = getattr(websocket_ref, "send_json", None)
    if not callable(send_json):
        return
    if self._core_asr_preview_turn_id == turn_id:
        self._core_asr_preview_text = ""
        self._core_asr_preview_turn_token = None
    try:
        await send_json(
            {
                "type": "user_transcript_preview",
                "text": "",
                "turn_id": turn_id,
                "asr_turn_id": turn_id,
            }
        )
    except Exception:
        _asr_facade.logger.debug(
            "[%s] independent ASR preview clear delivery failed",
            self.lanlan_name,
        )


async def _handle_core_asr_failure(self, event: AsrFailureEvent) -> None:
    source_identity = self._capture_core_asr_operation_identity()
    route_operation_generation = self._asr_route_operation_generation

    def failure_is_current() -> bool:
        return self._voice_input_recovery_failure_is_current(
            source_identity,
            event.session_epoch,
            event.ingress_token,
        )

    async with self._asr_notification_lock:
        if not failure_is_current():
            return

    # Registry cancellation may execute consumer callbacks. Those
    # callbacks are allowed to publish status/lifecycle notifications,
    # which acquire _asr_notification_lock themselves. Keep the entire
    # cancellation path outside that lock, and re-fence after releasing it
    # in case a newer route operation landed while this task was queued.
    if not failure_is_current():
        return
    self._set_microphone_route("blocked")
    self._invalidate_voice_pcm_sync("independent_asr_failure")
    post_transition_identity = self._capture_core_asr_operation_identity()
    await self._voice_input_registry.wait_idle()
    # Fail-safe for clients that never receive or never honour the
    # teardown notice (an older build, a third-party client, a
    # throttled background tab). The route is fail-closed for the rest
    # of the session, so stop accepting the PCM at ingress too. The
    # game owner is exempt: the galgame route holds the lease through
    # its built-in Registry consumer and must not be collaterally
    # revoked.
    # No notice of its own -- the BLOCKED lifecycle event that produced
    # this failure already reached the client.
    #
    # Re-captured AFTER this handler's own mutations, and that is the
    # whole point: ``source_identity`` was taken while the route was
    # still "independent", and the identity tuple carries
    # ``_asr_route_mode`` (plus ``_microphone_route_generation``, inside
    # the ingress token). Handing that pre-transition tuple to
    # ``still_current`` made the predicate false on ENTRY -- against a
    # transition this handler had itself performed two lines up -- so
    # _fail_closed_voice_route returned before the revoke and left a
    # live hardware microphone uploading into a dead route. The fence
    # exists to reject a COMPETING newer operation, never our own step.
    #
    # The sibling predicates dodge this by testing the route mode
    # ABSOLUTELY (``_asr_route_mode == "blocked"``) rather than against
    # a captured value; a full-tuple comparison cannot, so it has to be
    # re-based here instead.
    await self._fail_closed_voice_route(
        "independent_asr_failure",
        operation_generation=route_operation_generation,
        still_current=lambda: self._core_asr_operation_identity_matches(
            post_transition_identity
        ),
        status=(
            AsrStatusEvent(
                code=event.code,
                provider=event.provider,
                session_epoch=event.session_epoch,
                reason=event.reason,
                # The failure token was validated before this handler's
                # own independent -> blocked transition. Rebase only its
                # route generation to that transition so the status still
                # carries the original lease/session identity while a
                # competing route change remains fenced.
                ingress_token=(
                    replace(
                        event.ingress_token,
                        route_generation=(
                            self._core_asr_identity_ingress_token(
                                post_transition_identity
                            ).route_generation
                        ),
                    )
                    if event.ingress_token is not None
                    else None
                ),
            )
            if event.code in {
                "ASR_INPUT_DELIVERY_FAILED",
                "ASR_INPUT_DELIVERY_UNCERTAIN",
                "ASR_INDEPENDENT_FAILED",
                "ASR_INDEPENDENT_PROVIDER_UNAVAILABLE",
            }
            else None
        ),
    )


async def _send_core_asr_lifecycle(
    self,
    event: AsrLifecycleNotification,
) -> None:
    source_identity = self._capture_core_asr_operation_identity()
    async with self._asr_notification_lock:
        if (
            not self._core_asr_operation_identity_matches(source_identity)
            or event.session_epoch
            != self._core_asr_identity_ingress_token(source_identity).session_epoch
        ):
            return
        if not self._asr_recovery_notice_is_current(event):
            return
        await self._send_voice_control_status(
            json.dumps(
                {
                    "code": "ASR_LIFECYCLE_STATE",
                    "details": {
                        "provider": event.provider,
                        "state": event.state,
                        "route_mode": self._asr_route_mode,
                        "session_epoch": event.session_epoch,
                        **({"reason": event.reason} if event.reason else {}),
                        **self._asr_recovery_notice_details(event),
                    },
                }
            ),
            still_current=lambda: (
                self._core_asr_operation_identity_matches(source_identity)
                and self._asr_recovery_notice_is_current(event)
            ),
        )


async def _wait_asr_transcript_dispatch_idle(self) -> None:
    """Test seam: await Core-side transcript dispatch quiescence.

    Production code never needs this; tests use it to order assertions
    after the serial dispatch worker drains. Delegates to the ASR
    component's allow-listed public API.
    """

    await self._asr_runtime.wait_transcript_idle()
    await self._voice_input_registry.wait_idle()
