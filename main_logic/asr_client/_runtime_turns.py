"""Independent-ASR turn activity, overlap replay, endpointing, and transcript dispatch helpers.

Internal helper module for ``main_logic.asr_client.runtime``.
Patchable symbols on ``runtime`` are resolved lazily through function-local
``from . import runtime as _rt`` imports.
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from main_logic.voice_turn.admission import AdmissionDecision
import time
from main_logic.voice_turn.contracts import SpeechActivityEvent, VoicePartialEvent, VoiceTranscriptEvent
from .lifecycle import FinalKey, VoiceLifecycleEvent, VoiceLifecycleState
from .transcript import TranscriptEnvelope

if TYPE_CHECKING:
    from main_logic.voice_turn.contracts import VoiceTurnToken
    from .endpointing.detector_runtime import DetectorRuntime
    from .lifecycle import VoiceInputLifecycleController
    from .transcript import TranscriptDispatcher
    from .runtime import _AsrRuntimeIdentity


def _reset_asr_turn_state(self) -> VoiceTurnToken | None:
    """Reset per-turn bookkeeping shared by close/abort/error teardown.

    Returns the prepared turn whose Core-side dispatch pause this reset
    discards, if there is one. Preparation promises Core that a final or
    an abandon will follow, and this is where the local state naming that
    promise disappears -- so it is the last place able to identify who is
    owed a settlement. Callers are async and must hand the token to
    ``_notify_asr_turn_abandoned``: dropping it leaves Core paused for a
    turn that no longer exists anywhere, and the dispatch barrier it
    blocks is reached before anything is sent, so nothing downstream
    would ever report the stall.
    """
    from . import runtime as _rt


    self._asr_admission_evidence.clear()
    self._asr_candidate_evidence = None
    self._asr_overlap_onset_proof = None
    self._asr_overlap_completed_proofs.clear()
    self._asr_pending_admission_evidence = None
    self._asr_previously_sent_turns.clear()

    abandoned = self._asr_prepared_turn_token
    self._asr_prepared_turn_token = None
    self._asr_turn_prepared = False
    self._asr_received_audio = False
    self._asr_pending_speech_confirmed = False
    self._asr_pending_speech_onset_at = None
    self._asr_pending_detector_candidate = None
    self._asr_overlap_onset_token = None
    self._asr_overlap_onset_at = None
    self._asr_overlap_completed_token = None
    self._asr_overlap_completed_onsets.clear()
    self._asr_overlap_completed_turns = 0
    self._asr_audio_sequence = 0
    self._asr_current_ingress_token = None
    self._asr_pending_activation_turn = None
    self._asr_partial_turn_token = None
    self._asr_accepted_final_keys.clear()
    self._asr_reserved_final_key = None
    rejection = self._asr_candidate_rejection
    self._asr_candidate_rejection = None
    if abandoned is None and rejection is not None:
        # The rejection path clears the prepared token before awaiting its
        # own cleanup and leaves the debt with the suppression. Taking it
        # back here is what makes the promise above true: clearing the
        # suppression makes _complete_candidate_rejection return without
        # notifying, so this reset is now the only settler left.
        abandoned = rejection.turn_token
    self._asr_sealed_turn_token = None
    self._asr_provider_candidate_fence = None
    self._asr_turn_endpointed_at = None
    self._asr_turn_audio_started_at = None
    self._asr_turn_onset_at = None
    self._asr_pending_turn_onset_at = None
    self._asr_first_partial_recorded = False
    watchdog = self._asr_rejection_watchdog_task
    self._asr_rejection_watchdog_task = None
    if watchdog is not None and watchdog is not _rt.asyncio.current_task():
        watchdog.cancel()
    return abandoned


def _settle_discarded_prepared_turn(
    self,
    turn_token: VoiceTurnToken | None,
) -> None:
    """Settle a promise ``_reset_asr_turn_state`` discarded, off the path.

    Detached on purpose. Every caller is mid-teardown, holding a runtime
    that is briefly inconsistent while sessions, lifecycles and detectors
    are being swapped out; awaiting the Core callback there would publish
    that window to whatever runs next. The settlement is keyed to the
    turn id on the Core side, so arriving late costs nothing and arriving
    never is the failure this exists to prevent.
    """
    from . import runtime as _rt


    if turn_token is None:
        return
    task = _rt.asyncio.create_task(
        self._notify_asr_turn_abandoned(turn_token),
        name="independent-asr-prepared-turn-settle",
    )
    self._asr_close_tasks.add(task)
    task.add_done_callback(self._asr_close_tasks.discard)


async def _notify_asr_turn_abandoned(
    self,
    turn_token: VoiceTurnToken,
) -> None:
    """Release the Core-side pause keyed to an abandoned prepared turn."""
    from . import runtime as _rt


    try:
        await self._callbacks.on_turn_abandoned(turn_token)
    except Exception:
        _rt.logger.debug(
            "[%s] independent ASR turn abandonment callback failed",
            self.display_name,
        )


async def _handle_independent_asr_activity(
    self,
    event: SpeechActivityEvent,
    epoch: int,
    *,
    synthetic: bool = False,
    forward_local_hint: bool = True,
    wait_for_local_hint: bool = True,
    evidence=None,
    audio_start_sample: int | None = None,
    audio_already_sent: bool = False,
) -> None:
    # As above: onset is receipt of this speech-activity event.
    from . import runtime as _rt

    detected_at = time.monotonic()
    if epoch != self._asr_session_epoch:
        return
    recovery = self._asr_recovery
    if recovery is not None and (recovery.failed or not recovery.input_ready.is_set()):
        if getattr(self._asr_detector, "recovery_boundary_ready", False):
            recovery.quiet.set()
        return
    if getattr(self._asr_detector, "admission_enabled", False) and event in {
        SpeechActivityEvent.SPEECH_STARTED, SpeechActivityEvent.SPEECH_RESUMED,
    }:
        if evidence is None or evidence.decision is not AdmissionDecision.ADMIT:
            return
        lifecycle = self._asr_lifecycle
        if lifecycle is None or audio_start_sample is None:
            return
        if not audio_already_sent and not lifecycle.retain_admitted_candidate(start_sample=audio_start_sample):
            _rt.logger.warning(
                "ASR candidate range rejected epoch=%s turn=%s candidate=%s reason=%s "
                "sealed_turn_boundary=%s ranges=%s",
                epoch, lifecycle.snapshot.turn_id, evidence.candidate_id,
                lifecycle.admission_failure_reason,
                self._asr_committed_sample_end, lifecycle.admission_range_diagnostics,
            )
            await self._handle_independent_asr_error(
                epoch, self._asr_provider or "unknown", status_code="ASR_INGRESS_BACKPRESSURE",
                expected_identity=self._capture_runtime_identity(),
            )
            return
        self._asr_candidate_evidence = evidence
    provider = self._asr_provider or "unknown"
    lifecycle = self._asr_lifecycle
    ingress_token = self._asr_current_ingress_token
    if (
        not synthetic and lifecycle is not None
        and lifecycle.provider_policy.observes_local_activity
        and ingress_token is not None and not self._ingress_token_matches(ingress_token)
    ):
        return
    if (
        not synthetic
        and forward_local_hint
        and ingress_token is not None
        and lifecycle is not None
        and lifecycle.provider_policy.observes_local_activity
        and self._asr_session is not None
        and getattr(self._asr_session, "is_ready", False)
    ):
        if not await self._forward_provider_local_activity(
            event, epoch, wait_for_delivery=wait_for_local_hint,
        ):
            return
    if (
        lifecycle is not None
        and lifecycle.snapshot.state is VoiceLifecycleState.DRAINING
        and event
        in {
            SpeechActivityEvent.SPEECH_STARTED,
            SpeechActivityEvent.SPEECH_RESUMED,
        }
    ):
        lifecycle.mark_pending_turn_speech()
        self._asr_pending_admission_evidence = evidence
        if self._asr_pending_turn_onset_at is None:
            self._asr_pending_turn_onset_at = detected_at
        return
    if (
        lifecycle is not None
        and lifecycle.snapshot.state is VoiceLifecycleState.WARM_IDLE
        and lifecycle.has_pending_turn
        and not audio_already_sent
        and event
        in {
            SpeechActivityEvent.SPEECH_STARTED,
            SpeechActivityEvent.SPEECH_RESUMED,
        }
    ):
        # The DRAINING path already confirmed this pending turn. Re-marking
        # it after PROVIDER_FINAL reaches WARM_IDLE violates the lifecycle
        # guard and can fail the replacement turn during activation.
        return
    if lifecycle is not None and event in {
        SpeechActivityEvent.SPEECH_STARTED,
        SpeechActivityEvent.SPEECH_RESUMED,
    }:
        ingress_token = self._asr_current_ingress_token
        if ingress_token is None or not self._ingress_token_matches(
            ingress_token
        ):
            # An idle ingress-backpressure bump keeps the provider session
            # adopted, so a trailing session-side speech event can still
            # reach this handler with a stale audio generation. The wake
            # path below cannot mint a turn token without a current
            # ingress token, so drop the stale event cleanly instead of
            # raising into the provider adapter. Genuinely new speech
            # re-arms the current token through submit() first.
            return
        previous_state = lifecycle.snapshot.state
        state = previous_state
        if state in {
            VoiceLifecycleState.LOCAL_LISTEN,
            VoiceLifecycleState.DEEP_SLEEP,
            VoiceLifecycleState.WARM_IDLE,
        }:
            warm_task = self._asr_warm_expiry_task
            if warm_task is not None:
                warm_task.cancel()
                self._asr_warm_expiry_task = None
            if state is VoiceLifecycleState.WARM_IDLE:
                lifecycle.metrics.warm_hit_count += 1
            lifecycle.transition(VoiceLifecycleEvent.SOFT_WAKE)
            state = lifecycle.snapshot.state
        if state is VoiceLifecycleState.PREWARMING:
            if not await self._ensure_smart_turn_ready(lifecycle, epoch):
                return
            asr_session = self._asr_session
            if asr_session is not None and getattr(asr_session, "is_ready", True):
                lifecycle.transition(VoiceLifecycleEvent.SPEECH_CONFIRMED)
                # After initially unready session becomes ready, actual onset remains recorded
                # pending onset; current clock misclassifies reconnect wait,
                # excluding captured frames from turn (CodeRabbit Major).
                self._asr_turn_onset_at = (
                    self._asr_pending_speech_onset_at
                    if self._asr_pending_speech_onset_at is not None
                    else detected_at
                )
                self._asr_pending_speech_confirmed = False
                self._asr_pending_speech_onset_at = None
            else:
                self._asr_pending_speech_confirmed = True
                if self._asr_pending_speech_onset_at is None:
                    self._asr_pending_speech_onset_at = detected_at
        if lifecycle.snapshot.state is not previous_state:
            identity = self._capture_runtime_identity(
                ingress_token=self._asr_current_ingress_token,
            )
            delivered = await self._send_asr_lifecycle_state(
                lifecycle.snapshot.state,
                provider=provider,
                session_epoch=epoch,
                expected_identity=identity,
            )
            if not delivered:
                return
        if (
            lifecycle.snapshot.state is VoiceLifecycleState.ACTIVE
            and previous_state is not VoiceLifecycleState.ACTIVE
        ):
            self._asr_turn_audio_started_at = time.monotonic()
            self._asr_first_partial_recorded = False
    if event not in {
        SpeechActivityEvent.SPEECH_STARTED,
        SpeechActivityEvent.SPEECH_RESUMED,
    }:
        if event is SpeechActivityEvent.CANDIDATE_PAUSE:
            # Once local VAD observes a pause, a later provider final may
            # simply be the current utterance ending, so replaying the
            # remembered onset at that final would wake a ghost turn. The
            # onset must not be dropped outright either: when the pause
            # closes a genuine overlapping utterance, its provider endpoint
            # and final are still queued in the ordered FIFO behind the
            # previous turn's final. Convert the onset into a
            # completed-overlap credit; only a provider endpoint arriving
            # in WARM_IDLE proves a queued turn exists and redeems it.
            onset_token = self._asr_overlap_onset_token
            onset_at = self._asr_overlap_onset_at
            onset_proof = self._asr_overlap_onset_proof
            self._asr_overlap_onset_proof = None
            self._asr_overlap_onset_token = None
            self._asr_overlap_onset_at = None
            if onset_token is not None:
                self._asr_overlap_completed_proofs.append(onset_proof)
                # One timestamp per credit, queued in redemption order.
                self._asr_overlap_completed_onsets.append(
                    onset_at if onset_at is not None else detected_at
                )
                if onset_token == self._asr_overlap_completed_token:
                    # Each additional onset+pause cycle observed while the
                    # first turn stays ACTIVE queues one more provider
                    # endpoint/final pair, so count credits per cycle.
                    self._asr_overlap_completed_turns += 1
                else:
                    # Ingress identity changed: invalidate old queue, retain this credit only.
                    last = self._asr_overlap_completed_onsets.pop()
                    self._asr_overlap_completed_onsets.clear()
                    self._asr_overlap_completed_onsets.append(last)
                    last_proof = self._asr_overlap_completed_proofs.pop()
                    self._asr_overlap_completed_proofs.clear()
                    self._asr_overlap_completed_proofs.append(last_proof)
                    self._asr_overlap_completed_token = onset_token
                    self._asr_overlap_completed_turns = 1
            # Qwen keeps server VAD as the authority.  A local pause is
            # only a bounded fallback trigger: the Qwen worker waits for
            # the provider endpoint and sends session.finish only when
            # the provider remains silent.  Other provider-VAD routes
            # retain their existing no-op behavior here.
        return
    if self._asr_turn_prepared:
        if (
            lifecycle is not None
            and lifecycle.snapshot.state is VoiceLifecycleState.ACTIVE
            and lifecycle.provider_policy.endpoint_authority == "provider"
        ):
            # Provider-VAD endpoints ride the ordered callback FIFO right
            # before their own final, so a genuine next-turn onset can
            # reach Core while the previous turn is still ACTIVE and
            # prepared. Remember the onset (ingress-fenced) so the delayed
            # final can replay it instead of dropping the next turn.
            self._asr_overlap_onset_token = self._asr_current_ingress_token
            self._asr_overlap_onset_at = detected_at
            self._asr_overlap_onset_proof = (evidence, audio_start_sample)
        return
    if (
        lifecycle is not None
        and lifecycle.snapshot.state is not VoiceLifecycleState.ACTIVE
    ):
        return

    await self._prepare_independent_asr_turn(epoch, evidence=evidence, audio_already_sent=audio_already_sent)


async def _prepare_independent_asr_turn(self, epoch: int, *, evidence=None, audio_already_sent: bool = False) -> None:
    """Prepare an identified turn without deciding its endpoint."""
    from . import runtime as _rt


    if epoch != self._asr_session_epoch or self._asr_turn_prepared:
        return

    lifecycle = self._asr_lifecycle
    if (
        lifecycle is None
        or lifecycle.snapshot.state is not VoiceLifecycleState.ACTIVE
    ):
        return
    turn_token = self._capture_turn_token(lifecycle)
    final_key = FinalKey.from_turn(turn_token)
    if getattr(self._asr_detector, "admission_enabled", False):
        evidence = evidence or self._asr_candidate_evidence
        if evidence is None or evidence.decision is not AdmissionDecision.ADMIT:
            return
        self._asr_admission_evidence[turn_token] = evidence
        if audio_already_sent:
            self._asr_previously_sent_turns.add(turn_token)
    transcript_dispatcher = self._asr_transcript_dispatcher
    if not transcript_dispatcher.try_reserve(final_key):
        await self._handle_independent_asr_error(
            epoch,
            self._asr_provider or "unknown",
            status_code="ASR_CORE_TRANSCRIPT_BACKPRESSURE",
        )
        return
    self._asr_reserved_final_key = final_key
    self._asr_turn_prepared = True
    # Recorded before the callback, not after it succeeds: Core arms its
    # pause inside on_prepare_turn, so a teardown landing on that await
    # must still be able to name this turn.
    self._asr_prepared_turn_token = turn_token
    identity = self._capture_runtime_identity(
        ingress_token=turn_token.ingress,
        turn_token=turn_token,
    )
    try:
        accepted = await self._callbacks.on_prepare_turn(turn_token)
    except Exception:
        accepted = False
        if self._runtime_identity_matches(identity):
            _rt.logger.warning(
                "[%s] independent ASR turn preparation failed",
                self.display_name,
            )
    if accepted and self._runtime_identity_matches(identity):
        # The provider callback carries text only. Pin the source identity
        # at the ordered prepare boundary; partial delivery later validates
        # this exact token instead of relabeling text with whatever turn
        # happens to be current at callback time.
        self._asr_partial_turn_token = turn_token
        self._notify_prefix_capacity()
        return
    transcript_dispatcher.release(final_key)
    if not self._runtime_identity_matches(identity):
        return
    if (
        self._asr_transcript_dispatcher is transcript_dispatcher
        and self._asr_reserved_final_key == final_key
    ):
        self._asr_reserved_final_key = None
        self._asr_turn_prepared = False
        if self._asr_prepared_turn_token == turn_token:
            self._asr_prepared_turn_token = None
        if self._asr_partial_turn_token == turn_token:
            self._asr_partial_turn_token = None
    self._notify_prefix_capacity()


def _consume_overlap_completed_credit(self) -> None:
    """Retire one redeemed completed-overlap credit and its onset."""

    self._asr_overlap_completed_turns -= 1
    if self._asr_overlap_completed_onsets:
        self._asr_overlap_completed_onsets.popleft()
    if self._asr_overlap_completed_proofs:
        self._asr_overlap_completed_proofs.popleft()
    if self._asr_overlap_completed_turns == 0:
        self._asr_overlap_completed_token = None
        self._asr_overlap_completed_onsets.clear()
        self._asr_overlap_completed_proofs.clear()


async def _handle_independent_asr_endpoint(self, epoch: int) -> None:
    """Seal the current turn immediately at its semantic endpoint."""
    from . import runtime as _rt


    if epoch != self._asr_session_epoch:
        return
    provider = self._asr_provider or "unknown"
    lifecycle = self._asr_lifecycle
    if lifecycle is None:
        return
    if (
        lifecycle.snapshot.state is VoiceLifecycleState.WARM_IDLE
        and self._asr_overlap_completed_turns > 0
    ):
        completed_token = self._asr_overlap_completed_token
        if (
            completed_token is None
            or lifecycle.provider_policy.endpoint_authority != "provider"
            or completed_token != self._asr_current_ingress_token
            or not self._ingress_token_matches(completed_token)
        ):
            # The credit belongs to a superseded ingress generation (hard
            # mute, abort, or route swap rotated the token), so drop it
            # instead of waking a stale replacement turn.
            self._asr_overlap_completed_token = None
            self._asr_overlap_completed_turns = 0
            self._asr_overlap_completed_proofs.clear()
            self._asr_overlap_completed_onsets.clear()
            return
        # A provider endpoint reaching Core in WARM_IDLE means the ordered
        # FIFO holds a turn whose local onset and pause both happened while
        # the previous turn was still ACTIVE (its endpoint was queued
        # behind that turn's delayed final). Redeem one completed-overlap
        # credit: replay the onset so the lifecycle is ACTIVE and prepared,
        # then fall through to seal immediately, letting the queued final
        # right behind this endpoint find a DRAINING turn.
        # ⚠️ Replay, verify actual wake, then account. Replay may fail waking turn
        # (session unavailable, stuck PREWARMING); consuming credit then prevents its
        # endpoint sealing, discards following final entirely,
        # and passes popped onset to later unrelated turns with wrong visual window.
        replay_onset_at = (
            self._asr_overlap_completed_onsets[0]
            if self._asr_overlap_completed_onsets
            else None
        )
        # Pass real onset into replay: direct confirmation prefers pending onset,
        # stamping SPEECH_CONFIRMED at original speech time, never replay time.
        _lent_pending_onset = False
        if (
            replay_onset_at is not None
            and self._asr_pending_speech_onset_at is None
        ):
            self._asr_pending_speech_onset_at = replay_onset_at
            _lent_pending_onset = True
        pending_before = self._asr_pending_speech_confirmed
        credit_consumed = False
        replay_proof = (self._asr_overlap_completed_proofs[0]
                        if self._asr_overlap_completed_proofs else None) or (None, None)
        await self._handle_independent_asr_activity(
            SpeechActivityEvent.SPEECH_RESUMED,
            epoch,
            synthetic=True,
            evidence=replay_proof[0], audio_start_sample=replay_proof[1], audio_already_sent=True,
        )
        if (
            epoch != self._asr_session_epoch
            or self._asr_lifecycle is not lifecycle
        ):
            return
        if (
            not pending_before
            and self._asr_pending_speech_confirmed
            and lifecycle.snapshot.state is VoiceLifecycleState.PREWARMING
        ):
            # Transport-unready blocks replay at PREWARMING with pending confirmation.
            # (Under provider authority, after SOFT_WAKE→PREWARMING the blocker is
            # asr_session.is_ready; _ensure_smart_turn_ready returns True without await
            # there. Undelivered PREWARMING lifecycle broadcast is another cause of same state,
            # so never claim only one cause in comments.)
            #
            # This turn needs no transport: audio crossed wire while preceding turn was ACTIVE;
            # endpoint/own final already await delivery in ordered FIFO.
            # Reaching here also proves old session still adopted: _restart_transport
            # and _close_transport_only set _asr_session=None before closing,
            # after which is_adopted_candidate() discards callbacks. Thus reconnect
            # has not started; final is queued behind. Waiting reconnect cannot save it:
            # reconnect replaces session, causing old queued final rejection by
            # is_adopted_candidate(). Complete confirmation locally so following final finds DRAINING turn.
            #
            # Deliberately avoid _handle_independent_asr_error: it bumps epoch,
            # destroys session, cancels reconnect and fails voice routing closed
            # until session end. Killing whole voice session for recoverable utterance
            # violates never-lose-user-sentences. True missing finals use provider-final watchdog
            # installed at seal below, hard 10s cap independent of
            # _voice_input_resource_optimization_enabled, which makes
            # _schedule_transport_warm_expiry return early, unsuitable here.
            #
            # not pending_before deliberately compensates only confirmation suspended by this replay,
            # never another operation's pending state.
            #
            # Deliberately omit _activate_asr_audio_dispatcher /
            # drain_active_start_audio (reconnect confirmation uses them, but this turn audio already
            # crossed wire, no local pending buffer); omit _schedule_transport_warm_expiry
            # (watchdog above bounds busy window). If this path later handles unsent PCM,
            # restore first operation.
            lifecycle.transition(VoiceLifecycleEvent.SPEECH_CONFIRMED)
            self._asr_turn_onset_at = (
                self._asr_pending_speech_onset_at
                if self._asr_pending_speech_onset_at is not None
                else time.monotonic()
            )
            # Same order as _restart_transport confirmation repair: clear pending state immediately
            # after confirmation. Real onset is already in _asr_turn_onset_at,
            # unaffected by await outcome below.
            self._asr_pending_speech_confirmed = False
            self._asr_pending_speech_onset_at = None
            # This confirmation redeems this credit; accounting must happen together. Delaying
            # until below lets identity-drift return skip it: turn seals on replacement
            # transport while stale credit/onset remain queued. Later genuine
            # overlap receives wrong onset, and excess credit replays an endpoint
            # into unrelated turn, losing a final.
            self._consume_overlap_completed_credit()
            credit_consumed = True
            self._asr_turn_audio_started_at = time.monotonic()
            self._asr_first_partial_recorded = False
            confirm_identity = self._capture_runtime_identity(
                ingress_token=self._asr_current_ingress_token,
            )
            delivered = await self._send_asr_lifecycle_state(
                VoiceLifecycleState.ACTIVE,
                provider=provider,
                session_epoch=epoch,
                expected_identity=confirm_identity,
            )
            if (
                not delivered
                or epoch != self._asr_session_epoch
                or self._asr_lifecycle is not lifecycle
            ):
                # delivered=False can only mean runtime identity drift: _send_asr_lifecycle_state
                # swallows callback errors then returns _runtime_identity_matches.
                # _restart_transport / _close_transport_only replace _asr_session and
                # transport_generation without _reset_asr_turn_state, leaving pending state
                # uncollected. transition(SPEECH_CONFIRMED) already redeemed it into
                # _asr_turn_onset_at; both redemption sites gate PREWARMING and skip
                # ACTIVE. Residue supplies later unrelated turns stale onset and makes
                # not pending_before permanently false, silently disabling future overlap compensation.
                return
        if lifecycle.snapshot.state is not VoiceLifecycleState.ACTIVE:
            # Did not wake: retain credit for next redemption, reclaim borrowed onset,
            # preventing unrelated later turns taking it as their own start.
            # ⚠️ Reclaim only without pending confirmation. Unready sessions make
            # _handle_independent_asr_activity stay PREWARMING, set
            # _asr_pending_speech_confirmed and deliberately retain onset for post-reconnect
            # confirmation. Reclaiming then forces new detected_at,
            # excluding all frames since actual user onset.
            if (
                _lent_pending_onset
                and not self._asr_pending_speech_confirmed
                and self._asr_pending_speech_onset_at == replay_onset_at
            ):
                self._asr_pending_speech_onset_at = None
            return
        # Account only after confirming ACTIVE (repair path already accounted above).
        if not credit_consumed:
            self._consume_overlap_completed_credit()
    if lifecycle.snapshot.state is VoiceLifecycleState.ACTIVE:
        if not self._asr_turn_prepared:
            # A rejected preparation keeps the lifecycle ACTIVE so the
            # utterance can retry (SPEECH_RESUMED re-prepares), but Core
            # never ran the interruption/external-turn pause for this
            # turn. Re-prepare before sealing; without a successful
            # preparation the final must never reach Core, so fail
            # closed instead of sealing an unprepared turn.
            await self._prepare_independent_asr_turn(epoch)
            if (
                epoch != self._asr_session_epoch
                or self._asr_lifecycle is not lifecycle
                or lifecycle.snapshot.state is not VoiceLifecycleState.ACTIVE
            ):
                return
            if not self._asr_turn_prepared:
                await self._handle_independent_asr_error(
                    epoch,
                    provider,
                    status_code="ASR_CORE_TURN_REJECTED",
                )
                return
        turn_token = self._capture_turn_token(lifecycle)
        detector = self._asr_detector
        if not self._asr_endpointing_ready(lifecycle, detector, turn_token):
            await self._handle_independent_asr_error(
                epoch,
                self._asr_provider or "unknown",
                status_code="ASR_BLOCKED_ENDPOINTING",
            )
            return
        final_key = FinalKey.from_turn(turn_token)
        transcript_dispatcher = self._asr_transcript_dispatcher
        if not transcript_dispatcher.try_reserve(final_key):
            await self._handle_independent_asr_error(
                epoch,
                self._asr_provider or "unknown",
                status_code="ASR_CORE_TRANSCRIPT_BACKPRESSURE",
            )
            return
        self._asr_reserved_final_key = final_key
        if not _rt._uses_smart_turn_endpointing(lifecycle.provider_policy):
            endpoint_identity = self._capture_runtime_identity(
                ingress_token=turn_token.ingress,
                turn_token=turn_token,
            )
            try:
                if getattr(detector, "admission_enabled", False):
                    def committed_boundary() -> int:
                        # Called synchronously under the detector lock. A
                        # submit can commit more old-turn PCM while seal
                        # waits for that lock, so freeze only here.
                        if not self._runtime_identity_matches(endpoint_identity):
                            raise RuntimeError("stale_candidate_identity")
                        return self._asr_committed_sample_end

                    provider_fence = await detector.seal_provider_candidate(
                        preserve_admission=turn_token in self._asr_previously_sent_turns,
                        admission_boundary=committed_boundary,
                    )
                else:
                    provider_fence = await detector.seal_provider_candidate()
            except _rt.asyncio.CancelledError:
                raise
            except Exception:
                provider_fence = None
                _rt.logger.warning(
                    "[%s] provider candidate seal failed",
                    self.display_name,
                )
            if not self._runtime_identity_matches(endpoint_identity):
                transcript_dispatcher.release(final_key)
                self._asr_reserved_final_key = None
                return
            if provider_fence is None:
                transcript_dispatcher.release(final_key)
                self._asr_reserved_final_key = None
                await self._handle_independent_asr_error(
                    epoch,
                    provider,
                    status_code="ASR_ENDPOINTING_FAILED",
                    expected_identity=endpoint_identity,
                )
                return
            self._asr_provider_candidate_fence = provider_fence
        lifecycle.transition(VoiceLifecycleEvent.TURN_SEALED)
        self._asr_sealed_turn_token = self._capture_transport_token(lifecycle)
        self._asr_turn_endpointed_at = time.monotonic()
        self._asr_last_turn_endpointed_at = self._asr_turn_endpointed_at
        # Same shape as Core record.turn_id (asr_runtime.py's
        # external_turn_id = f"asr-{token.ingress.session_epoch}-{token.turn_id}"），
        # allowing freeze to test whether sealing belongs to this record directly.
        self._asr_last_turn_endpointed_key = (
            f"asr-{turn_token.ingress.session_epoch}-{turn_token.turn_id}"
        )
        self._schedule_provider_final_watchdog(
            epoch,
            lifecycle,
            self._asr_sealed_turn_token,
        )
        identity = self._capture_runtime_identity(
            ingress_token=turn_token.ingress,
            turn_token=turn_token,
        )
        await self._send_asr_lifecycle_state(
            VoiceLifecycleState.DRAINING,
            provider=provider,
            session_epoch=epoch,
            expected_identity=identity,
        )


async def _activate_pending_independent_turn(self, epoch: int) -> None:
    """Start the pending turn after the previous final completes."""

    if epoch != self._asr_session_epoch:
        return
    if (getattr(self._asr_detector, "admission_enabled", False)
            and self._asr_overlap_completed_turns > 0
            and self._asr_overlap_completed_token == self._asr_current_ingress_token):
        # Already-uploaded turns own earlier positions in the provider FIFO.
        # Leave the buffered successor and its proof intact until they settle.
        return
    lifecycle = self._asr_lifecycle
    if lifecycle is None or not lifecycle.has_pending_turn:
        # has_pending_turn also requires actual pending audio; speech arriving first or
        # discarded PCM reaches here. Clear onset or next real pending turn reuses it,
        # shifting start to prior turn and misbinding visual frames.
        self._asr_pending_turn_onset_at = None
        if lifecycle is not None:
            lifecycle.discard_unconfirmed_pending_audio()
        return
    if lifecycle.snapshot.state is not VoiceLifecycleState.WARM_IDLE:
        lifecycle.discard_pending_turn()
        self._asr_pending_turn_onset_at = None
        self._asr_pending_detector_candidate = None
        return
    pending_evidence = self._asr_pending_admission_evidence
    self._asr_pending_admission_evidence = None
    payload = lifecycle.begin_pending_turn()
    if payload:
        self._asr_pending_activation_turn = self._capture_turn_token(lifecycle)
    # begin_pending_turn() transitions SPEECH_CONFIRMED internally (lifecycle.py), fifth
    # transition site missed when stamping other four because guard scanned only local
    # literals. Without it, _asr_turn_onset_at retains previous turn's value
    # (cleared only on close/abort/error); Core uses prior onset as current started_at,
    # making retained prior sealing current cutoff, rejecting every current frame
    # via accepts() and degrading whole turn to text-only.
    self._asr_turn_onset_at = (
        self._asr_pending_turn_onset_at
        if self._asr_pending_turn_onset_at is not None
        else time.monotonic()
    )
    self._asr_pending_turn_onset_at = None
    if not payload:
        return
    turn_token = self._capture_turn_token(lifecycle)
    pending_candidate = self._asr_pending_detector_candidate
    self._asr_pending_detector_candidate = None
    identity = self._capture_runtime_identity(
        ingress_token=turn_token.ingress,
        turn_token=turn_token,
    )
    self._asr_turn_audio_started_at = time.monotonic()
    self._asr_first_partial_recorded = False
    if not await self._ensure_smart_turn_ready(lifecycle, epoch):
        return
    if not self._runtime_identity_matches(identity):
        return
    delivered = await self._send_asr_lifecycle_state(
        VoiceLifecycleState.ACTIVE,
        provider=identity.provider or "unknown",
        session_epoch=epoch,
        expected_identity=identity,
    )
    if not delivered:
        return
    await self._prepare_independent_asr_turn(epoch, evidence=pending_evidence)
    if not self._runtime_identity_matches(identity):
        return
    asr_session = identity.session
    if asr_session is None or not getattr(asr_session, "is_ready", True):
        await self._handle_independent_asr_error(
            identity.session_epoch,
            identity.provider or "unknown",
            expected_identity=identity,
        )
        return
    detector = identity.detector
    if not self._asr_endpointing_ready(lifecycle, detector, turn_token):
        await self._handle_independent_asr_error(
            identity.session_epoch,
            identity.provider or "unknown",
            status_code="ASR_BLOCKED_ENDPOINTING",
            expected_identity=identity,
        )
        return
    if pending_candidate is not None:
        assert detector is not None
        bound = await detector.bind_candidate(pending_candidate, turn_token)
        if not self._runtime_identity_matches(identity):
            return
        if bound is None:
            await self._handle_independent_asr_error(
                identity.session_epoch,
                identity.provider or "unknown",
                status_code="ASR_ENDPOINTING_FAILED",
                expected_identity=identity,
            )
            return
    elif not self._runtime_identity_matches(identity):
        return
    if not self._activate_asr_audio_dispatcher(
        lifecycle,
        turn_token,
    ):
        await self._handle_independent_asr_error(
            identity.session_epoch,
            identity.provider or "unknown",
            status_code="ASR_AUDIO_ORDERING_FAILED",
            expected_identity=identity,
        )
        return
    if not self._runtime_identity_matches(identity):
        return
    self._asr_received_audio = True
    self._asr_audio_bytes += len(payload)


async def _send_independent_asr_preview(self, text: str, epoch: int) -> None:
    """Send display-only ASR partials without writing conversation history."""
    from . import runtime as _rt


    clean = str(text or "").strip()
    if not clean or epoch != self._asr_session_epoch:
        return
    lifecycle = self._asr_lifecycle
    turn_token = self._asr_partial_turn_token
    if (
        lifecycle is None
        or turn_token is None
        or not self._asr_turn_prepared
        or lifecycle.snapshot.state is not VoiceLifecycleState.ACTIVE
        or not self._ingress_token_matches(turn_token.ingress)
        or lifecycle.snapshot.turn_id != turn_token.turn_id
        or self._asr_audio_dispatcher.active_turn != turn_token
    ):
        return
    if (
        not self._asr_first_partial_recorded
        and self._asr_turn_audio_started_at is not None
    ):
        lifecycle.metrics.first_partial_latency_ms = int(
            (time.monotonic() - self._asr_turn_audio_started_at) * 1_000
        )
        self._asr_first_partial_recorded = True
    try:
        evidence = self._asr_admission_evidence.get(turn_token)
        preview = VoicePartialEvent(turn_token=turn_token, text=clean, evidence=evidence)
        await self._callbacks.on_partial(
            preview
        )
    except Exception:
        _rt.logger.debug(
            "[%s] independent ASR preview delivery failed",
            self.display_name,
        )


async def _handle_independent_asr_final(
    self,
    text: str,
    epoch: int,
    provider: str,
) -> None:
    from . import runtime as _rt

    clean = str(text or "").strip()
    _rt.logger.info(
        "[voice-chain] stage=asr_final session_epoch=%s provider=%s text_len=%d",
        epoch,
        provider,
        len(clean),
    )
    if epoch != self._asr_session_epoch:
        return

    lifecycle_ref: VoiceInputLifecycleController | None = None
    detector_ref: DetectorRuntime | None = None
    has_pending_turn = False
    envelope: TranscriptEnvelope | None = None
    accepted_turn_token: VoiceTurnToken | None = None
    transcript_dispatcher: TranscriptDispatcher | None = None
    final_key: FinalKey | None = None
    final_identity: _AsrRuntimeIdentity | None = None
    ordering_failure_identity: _AsrRuntimeIdentity | None = None
    provider_failure_identity: _AsrRuntimeIdentity | None = None
    successor_present = False
    async with self._asr_final_lock:
        if epoch != self._asr_session_epoch:
            return
        if self._asr_candidate_rejection is not None:
            return
        asr_session = self._asr_session
        if asr_session is not None:
            # Segmented sessions advance the cumulative wire counter at
            # the seal-time physical-segment commit, which runs after the
            # dispatcher's last per-chunk sample. Re-sample here so the
            # sealed turn's provider wire audio reaches lifecycle metrics;
            # the monotonic delta keeps streaming providers unaffected.
            self._sync_provider_wire_metrics(asr_session)
        lifecycle_ref = self._asr_lifecycle
        sealed_token = self._asr_sealed_turn_token
        if (
            lifecycle_ref is None
            or sealed_token is None
            or lifecycle_ref.snapshot.state is not VoiceLifecycleState.DRAINING
            or not self._transport_token_matches(sealed_token, lifecycle_ref)
        ):
            return
        final_key = FinalKey.from_turn(sealed_token.turn)
        if final_key in self._asr_accepted_final_keys:
            return
        transcript_dispatcher = self._asr_transcript_dispatcher
        if not transcript_dispatcher.try_reserve(final_key):
            ordering_failure_identity = self._capture_runtime_identity(
                ingress_token=sealed_token.turn.ingress,
                turn_token=sealed_token.turn,
            )
        if ordering_failure_identity is None:
            has_pending_turn = lifecycle_ref.has_pending_turn
            detector_ref = self._asr_detector
            if not _rt._uses_smart_turn_endpointing(lifecycle_ref.provider_policy):
                provider_fence = self._asr_provider_candidate_fence
                if provider_fence is None or detector_ref is None:
                    provider_failure_identity = self._capture_runtime_identity(
                        ingress_token=sealed_token.turn.ingress,
                        turn_token=sealed_token.turn,
                    )
                else:
                    try:
                        completion = (
                            await detector_ref.complete_provider_candidate(
                                provider_fence
                            )
                        )
                    except _rt.asyncio.CancelledError:
                        raise
                    except Exception:
                        completion = None
                        _rt.logger.warning(
                            "[%s] provider candidate completion failed",
                            self.display_name,
                        )
                    completion_identity = self._capture_runtime_identity(
                        ingress_token=sealed_token.turn.ingress,
                        turn_token=sealed_token.turn,
                    )
                    if (
                        self._asr_lifecycle is not lifecycle_ref
                        or self._asr_detector is not detector_ref
                        or not self._runtime_identity_matches(
                            completion_identity
                        )
                    ):
                        transcript_dispatcher.release(final_key)
                        return
                    if completion is None:
                        provider_failure_identity = completion_identity
                    else:
                        successor_present = completion
                        self._asr_provider_candidate_fence = None
            if provider_failure_identity is None:
                if not self._accept_final_key(final_key):
                    return
                if self._asr_turn_endpointed_at is not None:
                    lifecycle_ref.metrics.final_latency_ms = int(
                        (time.monotonic() - self._asr_turn_endpointed_at) * 1_000
                    )
                accepted_turn_token = sealed_token.turn
                if self._asr_partial_turn_token == accepted_turn_token:
                    self._asr_partial_turn_token = None
                if self._asr_prepared_turn_token == accepted_turn_token:
                    # The promise passes to the transcript dispatch below.
                    # Its own exits settle it explicitly; a rejected
                    # envelope is settled instead by the voice-input
                    # registry cancelling this route, which abandons the
                    # turn through the Core-chat consumer.
                    self._asr_prepared_turn_token = None
                lifecycle_ref.transition(VoiceLifecycleEvent.PROVIDER_FINAL)
                self._asr_turn_prepared = False
                self._asr_received_audio = False
                self._asr_sealed_turn_token = None
                self._asr_provider_candidate_fence = None
                self._asr_turn_endpointed_at = None
                self._asr_reserved_final_key = None
                watchdog = self._asr_final_watchdog_task
                self._asr_final_watchdog_task = None
                if watchdog is not None and watchdog is not _rt.asyncio.current_task():
                    watchdog.cancel()
                envelope = TranscriptEnvelope(
                    turn_token=sealed_token.turn,
                    provider=provider,
                    text=clean,
                    evidence=self._asr_admission_evidence.pop(sealed_token.turn, None),
                )
                self._asr_previously_sent_turns.discard(sealed_token.turn)
                if not clean:
                    lifecycle_ref.metrics.false_wake_count += 1
                if successor_present and not has_pending_turn:
                    lifecycle_ref.preserve_unconfirmed_pending_audio()
                if not has_pending_turn:
                    self._schedule_transport_warm_expiry(
                        epoch,
                        expected_state=VoiceLifecycleState.WARM_IDLE,
                    )
                final_identity = self._capture_runtime_identity(
                    ingress_token=sealed_token.turn.ingress,
                    turn_token=sealed_token.turn,
                )

    if ordering_failure_identity is not None:
        await self._handle_independent_asr_error(
            ordering_failure_identity.session_epoch,
            ordering_failure_identity.provider or provider,
            status_code="ASR_AUDIO_ORDERING_FAILED",
            expected_identity=ordering_failure_identity,
        )
        return

    if provider_failure_identity is not None:
        assert transcript_dispatcher is not None
        assert final_key is not None
        transcript_dispatcher.release(final_key)
        await self._handle_independent_asr_error(
            provider_failure_identity.session_epoch,
            provider_failure_identity.provider or provider,
            status_code="ASR_ENDPOINTING_FAILED",
            expected_identity=provider_failure_identity,
        )
        return

    assert lifecycle_ref is not None
    assert accepted_turn_token is not None
    assert transcript_dispatcher is not None
    assert final_key is not None
    assert final_identity is not None
    lease = self._asr_smart_turn_lease
    if lease is not None and lease.token == accepted_turn_token:
        self._asr_smart_turn_lease = None
        # Keep the accepted final visible to Core while the release
        # awaits: ingress backpressure retires only unaccepted turns.
        transcript_dispatcher.mark_accepted(final_key, accepted_turn_token)
        try:
            await lease.release()
        except _rt.asyncio.CancelledError:
            # Session shutdown may cancel this callback mid-release; the
            # pinned slot must not outlive it.
            await self._settle_pinned_final(
                transcript_dispatcher, envelope, final_key, accepted_turn_token
            )
            raise
        except Exception:
            # The final is already accepted; a failed release must not
            # skip transcript delivery or pending-turn activation below.
            _rt.logger.warning(
                "[%s] SmartTurn lease release failed after accepted final",
                self.display_name,
            )
        if not self._runtime_identity_matches(final_identity):
            # Lifecycle follow-up belongs to whoever moved identity.
            await self._settle_pinned_final(
                transcript_dispatcher, envelope, final_key, accepted_turn_token
            )
            return
    elif not self._runtime_identity_matches(final_identity):
        transcript_dispatcher.release(final_key)
        await self._notify_asr_turn_abandoned(accepted_turn_token)
        return
    if envelope is not None:
        try:
            transcript_dispatcher.submit(envelope)
        except RuntimeError:
            await self._handle_independent_asr_error(
                final_identity.session_epoch,
                final_identity.provider or provider,
                status_code="ASR_AUDIO_ORDERING_FAILED",
                expected_identity=final_identity,
            )
            return
    delivered = await self._send_asr_lifecycle_state(
        VoiceLifecycleState.WARM_IDLE,
        provider=provider,
        session_epoch=epoch,
        expected_identity=final_identity,
    )
    if not delivered:
        return

    await self._activate_pending_independent_turn(epoch)
    overlap_token = self._asr_overlap_onset_token
    overlap_proof = self._asr_overlap_onset_proof or (None, None)
    overlap_onset_at = self._asr_overlap_onset_at
    if overlap_token is not None and self._asr_overlap_completed_turns > 0:
        # Single-slot onset coexisting with completed credits: credits go first.
        # Provider FIFO delivers those cycles' endpoints/finals before current live
        # onset. Direct replay now lets earlier endpoint seal record made from this onset,
        # pairing old transcript with new visual window; new endpoint then has
        # no credit left and loses its entire final.
        #
        # Leave both untouched: onset in slot, credits in queue, each redeemed FIFO.
        # After credits exhausted, final reaching here sees _asr_overlap_completed_turns
        # zero and can replay this onset. Identity rotation (hard mute/abort/route change)
        # clears both via _reset_asr_turn_state, never leaving one half.
        overlap_token = None
    else:
        self._asr_overlap_onset_token = None
        self._asr_overlap_onset_at = None
        self._asr_overlap_onset_proof = None
    if (
        detector_ref is not None
        and self._asr_lifecycle is lifecycle_ref
        and self._asr_detector is detector_ref
    ):
        identity = self._capture_runtime_identity(
            ingress_token=self._asr_current_ingress_token,
        )
        try:
            await detector_ref.release_deferred_turn()
        except Exception:
            if not self._runtime_identity_matches(identity):
                return
            await self._handle_independent_asr_error(
                identity.session_epoch,
                identity.provider or "unknown",
                status_code="ASR_ENDPOINTING_FAILED",
                expected_identity=identity,
            )
            return
        if not self._runtime_identity_matches(identity):
            return
    if (
        overlap_token is None
        or self._asr_lifecycle is not lifecycle_ref
        or lifecycle_ref.snapshot.state is not VoiceLifecycleState.WARM_IDLE
        or overlap_token != self._asr_current_ingress_token
        or not self._ingress_token_matches(overlap_token)
    ):
        return
    # An onset recorded while the finished turn was still ACTIVE means the
    # provider had already ended that turn but its ordered endpoint was
    # delayed behind this final. Replay the onset now that the lifecycle
    # reached WARM_IDLE so the next turn's ordered endpoint and final find
    # an ACTIVE, prepared turn instead of discarding the utterance.
    #
    # Pass true onset into replay as credit path does; otherwise direct replay uses
    # current clock as successor start, misclassifying prior drain/delayed-final interval
    # and excluding every frame since user resumed speech.
    _lent_pending_onset = False
    if (
        overlap_onset_at is not None
        and self._asr_pending_speech_onset_at is None
    ):
        self._asr_pending_speech_onset_at = overlap_onset_at
        _lent_pending_onset = True
    pending_before = self._asr_pending_speech_confirmed
    await self._handle_independent_asr_activity(
        SpeechActivityEvent.SPEECH_RESUMED,
        epoch,
        synthetic=True,
        evidence=overlap_proof[0], audio_start_sample=overlap_proof[1], audio_already_sent=True,
    )
    if (
        epoch != self._asr_session_epoch
        or self._asr_lifecycle is not lifecycle_ref
    ):
        return
    if (
        not pending_before
        and self._asr_pending_speech_confirmed
        and lifecycle_ref.snapshot.state is VoiceLifecycleState.PREWARMING
    ):
        # Same handling as credit redemption (_handle_independent_asr_endpoint):
        # transport-unready replay stuck PREWARMING gets confirmation completed locally.
        #
        # Retaining onset alone insufficient: provider endpoint/final already queued FIFO,
        # but PREWARMING cannot seal and _handle_independent_asr_final requires
        # DRAINING, discarding final entirely with no watchdog.
        # Reconnect cannot rescue: replacing session makes is_adopted_candidate()
        # discard all old callbacks (_restart_transport / _close_transport_only
        # first set _asr_session=None, then close). Reaching here proves old session
        # remains adopted, so reconnect has not begun.
        #
        # This turn needs no transport: audio crossed wire while prior turn ACTIVE.
        lifecycle_ref.transition(VoiceLifecycleEvent.SPEECH_CONFIRMED)
        self._asr_turn_onset_at = (
            self._asr_pending_speech_onset_at
            if self._asr_pending_speech_onset_at is not None
            else time.monotonic()
        )
        # Same order as credit path (_handle_independent_asr_endpoint):
        # clear pending immediately on confirmation; real onset already lives in _asr_turn_onset_at.
        self._asr_pending_speech_confirmed = False
        self._asr_pending_speech_onset_at = None
        self._asr_turn_audio_started_at = time.monotonic()
        self._asr_first_partial_recorded = False
        confirm_identity = self._capture_runtime_identity(
            ingress_token=self._asr_current_ingress_token,
        )
        delivered = await self._send_asr_lifecycle_state(
            VoiceLifecycleState.ACTIVE,
            provider=self._asr_provider or "unknown",
            session_epoch=epoch,
            expected_identity=confirm_identity,
        )
        if (
            not delivered
            or epoch != self._asr_session_epoch
            or self._asr_lifecycle is not lifecycle_ref
        ):
            # delivered=False can only mean runtime identity drift: _send_asr_lifecycle_state
            # swallows callback errors then returns _runtime_identity_matches.
            # _restart_transport / _close_transport_only replace _asr_session and
            # transport_generation without _reset_asr_turn_state; leftover pending state
            # remains uncollected. transition(SPEECH_CONFIRMED) already redeemed into
            # _asr_turn_onset_at, while both redemption sites require PREWARMING,
            # skipping ACTIVE. Residue becomes unrelated later onset and
            # makes not pending_before permanently false, silently disabling overlap repair.
            return
    if lifecycle_ref.snapshot.state is not VoiceLifecycleState.ACTIVE:
        # Failed wake (Smart Turn lease unready / lifecycle undelivered): reclaim borrowed
        # onset, or later unrelated speech takes stale start,
        # shifting visual ownership window to include unrelated frames or
        # reject genuine current frames as expired.
        #
        # ⚠️ Reclaim only without pending confirmation, identical criterion to credit redemption:
        # unready sessions make _handle_independent_asr_activity stay PREWARMING,
        # set _asr_pending_speech_confirmed, deliberately retaining onset for later
        # confirmation. Reclaiming forces new detected_at, excluding frames since actual
        # user onset.
        if (
            _lent_pending_onset
            and not self._asr_pending_speech_confirmed
            and self._asr_pending_speech_onset_at == overlap_onset_at
        ):
            self._asr_pending_speech_onset_at = None


async def _settle_pinned_final(
    self,
    transcript_dispatcher: TranscriptDispatcher,
    envelope: TranscriptEnvelope | None,
    final_key: FinalKey,
    turn_token: VoiceTurnToken,
) -> None:
    """Deliver or retire an accepted final whose follow-up was interrupted."""

    if (
        envelope is not None
        and transcript_dispatcher.holds_accepted(final_key)
        and turn_token.ingress.session_epoch == self._asr_session_epoch
    ):
        # No purge retired the pinned slot, so the final is still owed to
        # Core, the same rule as for a queued envelope.
        transcript_dispatcher.submit(envelope)
        return
    transcript_dispatcher.release(final_key)
    # The accepted final can no longer be delivered, so release the
    # Core-side pause keyed to this turn.
    await self._notify_asr_turn_abandoned(turn_token)


async def _dispatch_asr_transcript_envelope(
    self,
    envelope: TranscriptEnvelope,
) -> None:
    from . import runtime as _rt

    ingress_token = envelope.turn_token.ingress
    # Only the session epoch retires an accepted final here. Ingress
    # backpressure bumps the audio generation to retire the interrupted
    # turn, and every other retirement purges this queue synchronously.
    if ingress_token.session_epoch != self._asr_session_epoch:
        # Neither on_final nor a teardown path will run for this turn.
        # Release the Core-side pause keyed to it instead of leaking the
        # pause until the next turn.
        await self._notify_asr_turn_abandoned(envelope.turn_token)
        return
    identity = self._capture_runtime_identity(
        ingress_token=ingress_token,
        turn_token=envelope.turn_token,
    )
    try:
        accepted = await self._callbacks.on_final(
            VoiceTranscriptEvent(
                turn_token=envelope.turn_token,
                provider=envelope.provider,
                text=envelope.text,
                evidence=envelope.evidence,
            )
        )
        if (accepted is True and envelope.text.strip()
                and self._asr_recovery is None
                and self._ingress_token_matches(ingress_token)):
            self._asr_recovery_budget.mark_completed_turn()
    except _rt.asyncio.CancelledError:
        raise
    except Exception:
        await self._send_asr_status(
            "ASR_INDEPENDENT_INJECTION_FAILED",
            envelope.provider,
            session_epoch=ingress_token.session_epoch,
            expected_identity=identity,
        )
