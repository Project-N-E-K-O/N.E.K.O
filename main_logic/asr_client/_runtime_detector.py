"""Independent-ASR detector, audio dispatcher, prewarm, and backpressure helpers.

Internal helper module for ``main_logic.asr_client.runtime``.
Patchable symbols on ``runtime`` are resolved lazily through function-local
``from . import runtime as _rt`` imports.
"""

from __future__ import annotations

from typing import TYPE_CHECKING
import time
from main_logic.voice_turn.contracts import SpeechActivityEvent
from .endpointing.detector import (
    DetectorActivityEvent,
    DetectorPrewarmEvent,
    DetectorRuntimeEvent,
    DetectorTransportPrewarmEvent,
    DetectorTurnEvent,
)
from .lifecycle import VoiceLifecycleEvent, VoiceLifecycleState, VoiceRouteMode

if TYPE_CHECKING:
    from typing import Any
    from main_logic.voice_turn.contracts import PreserveUnsentPrefix, VoiceTurnToken
    from .audio_ranges import AudioSampleSpan
    from .endpointing.detector import CoreDetectorEventEnvelope
    from .endpointing.detector_runtime import DetectorRuntime
    from .lifecycle import VoiceIngressToken, VoiceInputLifecycleController
    from .runtime import _AsrRuntimeIdentity


async def _record_asr_dispatcher_wire_audio(
    self,
    turn_token: VoiceTurnToken,
    session_ref: Any,
    byte_count: int,
) -> None:
    if byte_count <= 0:
        return
    self._sync_provider_wire_metrics(
        session_ref,
        fallback_audio_bytes=byte_count,
    )
    if self._asr_session is session_ref:
        self._asr_received_audio = True
        self._asr_audio_bytes += byte_count
        lifecycle = self._asr_lifecycle
        if lifecycle is not None:
            lifecycle.metrics.provider_wire_sequence = (
                self._asr_audio_dispatcher.provider_wire_sequence
            )
            lifecycle.metrics.asr_audio_command_queue_ms = (
                self._asr_audio_dispatcher.asr_audio_command_queue_ms
            )


async def _handle_asr_audio_dispatcher_failure(
    self,
    turn_token: VoiceTurnToken,
    error: BaseException,
) -> None:
    if not self._ingress_token_matches(turn_token.ingress):
        return
    identity = self._capture_runtime_identity(
        ingress_token=turn_token.ingress,
        turn_token=turn_token,
    )
    status_code = (
        "ASR_STREAM_BACKPRESSURE"
        if "BACKPRESSURE" in str(error)
        else "ASR_INDEPENDENT_STREAM_FAILED"
    )
    await self._handle_independent_asr_error(
        identity.session_epoch,
        identity.provider or "unknown",
        status_code=status_code,
        expected_identity=identity,
    )


async def _handle_asr_detector_dispatcher_failure(
    self,
    envelope: CoreDetectorEventEnvelope,
    error: BaseException,
) -> None:
    from . import runtime as _rt

    detector = self._asr_detector
    lifecycle = self._asr_lifecycle
    event = envelope.event
    if (
        envelope.session_epoch != self._asr_session_epoch
        or detector is not envelope.detector_ref
        or lifecycle is not envelope.lifecycle_ref
        or detector is None
        or lifecycle is None
        or event.ingress.detector_epoch != detector.detector_epoch
        or not self._ingress_token_matches(event.ingress.ingress_token)
    ):
        return
    _rt.logger.error(
        "[%s] detector event dispatcher failed epoch=%s",
        self.display_name,
        envelope.session_epoch,
        exc_info=(type(error), error, error.__traceback__),
    )
    identity = self._capture_runtime_identity(
        ingress_token=event.ingress.ingress_token,
    )
    await self._handle_independent_asr_error(
        identity.session_epoch,
        identity.provider or "unknown",
        status_code="ASR_ENDPOINTING_FAILED",
        expected_identity=identity,
    )


def _detector_envelope_is_current(
    self,
    envelope: CoreDetectorEventEnvelope,
) -> bool:
    detector = self._asr_detector
    lifecycle = self._asr_lifecycle
    event = envelope.event
    return bool(
        envelope.session_epoch == self._asr_session_epoch
        and detector is envelope.detector_ref
        and lifecycle is envelope.lifecycle_ref
        and detector is not None
        and lifecycle is not None
        and event.ingress.detector_epoch == detector.detector_epoch
        and self._ingress_token_matches(event.ingress.ingress_token)
    )


async def _dispatch_asr_detector_event(
    self,
    envelope: CoreDetectorEventEnvelope,
) -> None:
    event = envelope.event
    detector = self._asr_detector
    lifecycle = self._asr_lifecycle
    if not self._detector_envelope_is_current(envelope):
        stale_metrics = getattr(envelope.lifecycle_ref, "metrics", None)
        if stale_metrics is not None:
            stale_metrics.detector_stale_event_count += 1
        return
    recovery = self._asr_recovery
    if recovery is not None and (recovery.failed or not recovery.input_ready.is_set()):
        if getattr(detector, "recovery_boundary_ready", False):
            recovery.quiet.set()
        return
    assert detector is not None
    assert lifecycle is not None
    lifecycle.metrics.smart_turn_inference_ms = detector.smart_turn_evaluation_ms
    lifecycle.metrics.smart_turn_stale_result_count = (
        detector.smart_turn_stale_result_count
    )
    lifecycle.metrics.smart_turn_coalesced_evaluation_count = (
        detector.smart_turn_coalesced_evaluation_count
    )
    if isinstance(event, DetectorRuntimeEvent):
        identity = self._capture_runtime_identity(
            ingress_token=event.ingress.ingress_token,
        )
        await self._handle_independent_asr_error(
            envelope.session_epoch,
            identity.provider or "unknown",
            status_code=(
                "ASR_INGRESS_BACKPRESSURE"
                if event.kind == "audio_backpressure"
                else "ASR_ENDPOINTING_FAILED"
            ),
            expected_identity=identity,
        )
        return
    if isinstance(event, DetectorTransportPrewarmEvent):
        await self._handle_transport_prewarm_event(
            event,
            detector,
            lifecycle,
            envelope.session_epoch,
        )
        return
    if isinstance(event, DetectorPrewarmEvent):
        await self._handle_detector_prewarm_event(
            event,
            detector,
            lifecycle,
            envelope.session_epoch,
        )
        return
    if isinstance(event, DetectorActivityEvent):
        await self._handle_independent_asr_activity(
            event.activity,
            envelope.session_epoch,
            evidence=event.evidence,
            audio_start_sample=event.audio_start_sample,
        )
        if not self._detector_envelope_is_current(envelope):
            return
        lifecycle = self._asr_lifecycle
        assert lifecycle is envelope.lifecycle_ref
        if event.activity not in {
            SpeechActivityEvent.SPEECH_STARTED,
            SpeechActivityEvent.SPEECH_RESUMED,
        }:
            return
        if lifecycle.snapshot.state is VoiceLifecycleState.DRAINING:
            self._asr_pending_detector_candidate = event.candidate
            return
        if lifecycle.snapshot.state not in {
            VoiceLifecycleState.PREWARMING,
            VoiceLifecycleState.ACTIVE,
        }:
            return
        turn_token = self._capture_turn_token(lifecycle)
        bound = await detector.bind_candidate(event.candidate, turn_token)
        if bound is None:
            return
        if not self._detector_envelope_is_current(envelope):
            return
        if lifecycle.snapshot.state is VoiceLifecycleState.ACTIVE:
            self._activate_asr_audio_dispatcher(lifecycle, turn_token)
        return
    if not isinstance(event, DetectorTurnEvent):
        return
    turn_token = event.bound_turn.turn_token
    if (
        not self._ingress_token_matches(turn_token.ingress)
        or lifecycle.snapshot.turn_id != turn_token.turn_id
        or not detector.endpointing_ready(turn_token)
    ):
        return
    await self._handle_independent_asr_endpoint(envelope.session_epoch)
    if not self._detector_envelope_is_current(envelope):
        return
    session_ref = self._asr_session
    if session_ref is None:
        return
    if not self._asr_audio_dispatcher.seal(
        turn_token,
        session_ref,
        after_sequence=self._asr_audio_sequence,
    ):
        identity = self._capture_runtime_identity(
            ingress_token=turn_token.ingress,
            turn_token=turn_token,
        )
        await self._handle_independent_asr_error(
            envelope.session_epoch,
            identity.provider or "unknown",
            status_code="ASR_AUDIO_ORDERING_FAILED",
            expected_identity=identity,
        )


async def _handle_detector_prewarm_event(
    self,
    event: DetectorPrewarmEvent,
    detector: DetectorRuntime,
    lifecycle: VoiceInputLifecycleController,
    epoch: int,
) -> None:
    """Prepare segmented endpointing and transport without final authority."""
    from . import runtime as _rt


    if getattr(detector, "admission_enabled", False) and event.kind == "continuous":
        return

    # User onset is handler entry, never completion of prewarm/transport
    # gather below. Visual ownership uses onset lower bound; later stamping misclassifies
    # prewarm/reconnect frames as outside this utterance.
    detected_at = time.monotonic()

    def event_is_current() -> bool:
        return bool(
            epoch == self._asr_session_epoch
            and detector is self._asr_detector
            and lifecycle is self._asr_lifecycle
            and event.ingress.detector_epoch == detector.detector_epoch
            and self._ingress_token_matches(event.ingress.ingress_token)
        )

    if not event_is_current():
        return
    state = lifecycle.snapshot.state
    if state is VoiceLifecycleState.DRAINING:
        if event.kind == "continuous":
            lifecycle.mark_pending_turn_speech()
            if self._asr_pending_turn_onset_at is None:
                self._asr_pending_turn_onset_at = detected_at
            self._asr_pending_detector_candidate = event.candidate
        return
    if state in {
        VoiceLifecycleState.LOCAL_LISTEN,
        VoiceLifecycleState.WARM_IDLE,
        VoiceLifecycleState.DEEP_SLEEP,
    }:
        warm_task = self._asr_warm_expiry_task
        if warm_task is not None:
            warm_task.cancel()
            self._asr_warm_expiry_task = None
        if state is VoiceLifecycleState.WARM_IDLE:
            lifecycle.metrics.warm_hit_count += 1
        lifecycle.transition(VoiceLifecycleEvent.SOFT_WAKE)
        prewarm_identity = self._capture_runtime_identity(
            ingress_token=event.ingress.ingress_token,
        )
        await self._send_asr_lifecycle_state(
            VoiceLifecycleState.PREWARMING,
            provider=prewarm_identity.provider or "unknown",
            session_epoch=prewarm_identity.session_epoch,
            expected_identity=prewarm_identity,
        )
        if not event_is_current():
            return
    if lifecycle.snapshot.state not in {
        VoiceLifecycleState.PREWARMING,
        VoiceLifecycleState.ACTIVE,
    }:
        return

    turn_token = self._capture_turn_token(lifecycle)
    bound = await detector.bind_candidate(event.candidate, turn_token)
    if bound is None or not event_is_current():
        return
    if lifecycle.snapshot.state is VoiceLifecycleState.ACTIVE:
        self._activate_asr_audio_dispatcher(lifecycle, turn_token)
        if event.kind == "continuous":
            await self._prepare_independent_asr_turn(epoch)
        return

    smart_turn_task = _rt.asyncio.create_task(
        self._ensure_smart_turn_ready(lifecycle, epoch),
        name="independent-asr-prewarm-smart-turn",
    )
    transport_task = _rt.asyncio.create_task(
        self._restart_transport(),
        name="independent-asr-prewarm-transport",
    )
    smart_turn_ready, _transport_result = await _rt.asyncio.gather(
        smart_turn_task,
        transport_task,
        return_exceptions=True,
    )
    if (
        smart_turn_ready is not True
        or not event_is_current()
        or lifecycle.snapshot.state is not VoiceLifecycleState.PREWARMING
    ):
        return
    if event.kind != "continuous":
        self._schedule_transport_warm_expiry(
            epoch,
            expected_state=VoiceLifecycleState.PREWARMING,
        )
        return
    session_ref = self._asr_session
    if session_ref is None or not getattr(session_ref, "is_ready", True):
        self._asr_pending_speech_confirmed = True
        if self._asr_pending_speech_onset_at is None:
            self._asr_pending_speech_onset_at = detected_at
        return
    lifecycle.transition(VoiceLifecycleEvent.SPEECH_CONFIRMED)
    # If session was unready then ready, actual onset is previously recorded timestamp.
    # pending onset; using current time misclassifies reconnect wait,
    # excluding every frame captured during it from this turn (CodeRabbit Major).
    self._asr_turn_onset_at = (
        self._asr_pending_speech_onset_at
        if self._asr_pending_speech_onset_at is not None
        else detected_at
    )
    # Direct confirmation also clears pending state: if session becomes ready after pending marking,
    # direct path may confirm first, leaving old flag/onset for next turn
    # to reuse (CodeRabbit Major).
    self._asr_pending_speech_confirmed = False
    self._asr_pending_speech_onset_at = None
    active_identity = self._capture_runtime_identity(
        ingress_token=event.ingress.ingress_token,
    )
    await self._send_asr_lifecycle_state(
        VoiceLifecycleState.ACTIVE,
        provider=active_identity.provider or "unknown",
        session_epoch=active_identity.session_epoch,
        expected_identity=active_identity,
    )
    if not event_is_current():
        return
    self._asr_turn_audio_started_at = time.monotonic()
    self._asr_first_partial_recorded = False
    self._activate_asr_audio_dispatcher(lifecycle, turn_token)
    await self._prepare_independent_asr_turn(epoch)


async def _handle_transport_prewarm_event(
    self,
    event: DetectorTransportPrewarmEvent,
    detector: DetectorRuntime,
    lifecycle: VoiceInputLifecycleController,
    epoch: int,
) -> None:
    """Preconnect a streaming transport without opening a logical turn."""

    def event_is_current() -> bool:
        return bool(
            epoch == self._asr_session_epoch
            and detector is self._asr_detector
            and lifecycle is self._asr_lifecycle
            and event.ingress.detector_epoch == detector.detector_epoch
            and self._ingress_token_matches(event.ingress.ingress_token)
        )

    if not event_is_current():
        return
    state = lifecycle.snapshot.state
    if state is VoiceLifecycleState.DRAINING:
        return
    if state in {
        VoiceLifecycleState.LOCAL_LISTEN,
        VoiceLifecycleState.WARM_IDLE,
        VoiceLifecycleState.DEEP_SLEEP,
    }:
        warm_task = self._asr_warm_expiry_task
        if warm_task is not None:
            warm_task.cancel()
            self._asr_warm_expiry_task = None
        if state is VoiceLifecycleState.WARM_IDLE:
            lifecycle.metrics.warm_hit_count += 1
        lifecycle.transition(VoiceLifecycleEvent.SOFT_WAKE)
        prewarm_identity = self._capture_runtime_identity(
            ingress_token=event.ingress.ingress_token,
        )
        await self._send_asr_lifecycle_state(
            VoiceLifecycleState.PREWARMING,
            provider=prewarm_identity.provider or "unknown",
            session_epoch=prewarm_identity.session_epoch,
            expected_identity=prewarm_identity,
        )
        if not event_is_current():
            return
    if lifecycle.snapshot.state is not VoiceLifecycleState.PREWARMING:
        return
    session_ref = self._asr_session
    if session_ref is None or not getattr(session_ref, "is_ready", True):
        await self._restart_transport()
    if (
        not event_is_current()
        or lifecycle.snapshot.state is not VoiceLifecycleState.PREWARMING
    ):
        return
    self._schedule_transport_warm_expiry(
        epoch,
        expected_state=VoiceLifecycleState.PREWARMING,
    )


async def _ensure_continuous_provider_wake(
    self,
    lifecycle: VoiceInputLifecycleController,
    epoch: int,
) -> bool:
    """Open a provider-owned streaming turn without fabricating VAD activity."""

    # As _handle_detector_prewarm_event, onset is function entry, not completion
    # of awaits below.
    detected_at = time.monotonic()
    detector = self._asr_detector
    ingress_token = self._asr_current_ingress_token

    def wake_is_current() -> bool:
        return bool(
            epoch == self._asr_session_epoch
            and lifecycle is self._asr_lifecycle
            and detector is self._asr_detector
            and ingress_token is not None
            and self._ingress_token_matches(ingress_token)
        )

    if not wake_is_current():
        return False
    state = lifecycle.snapshot.state
    if state is VoiceLifecycleState.DRAINING:
        lifecycle.mark_pending_turn_speech()
        if self._asr_pending_turn_onset_at is None:
            self._asr_pending_turn_onset_at = detected_at
        return wake_is_current()
    if state in {
        VoiceLifecycleState.LOCAL_LISTEN,
        VoiceLifecycleState.WARM_IDLE,
        VoiceLifecycleState.DEEP_SLEEP,
    }:
        warm_task = self._asr_warm_expiry_task
        if warm_task is not None:
            warm_task.cancel()
            self._asr_warm_expiry_task = None
        if state is VoiceLifecycleState.WARM_IDLE:
            lifecycle.metrics.warm_hit_count += 1
        lifecycle.transition(VoiceLifecycleEvent.SOFT_WAKE)
        prewarm_identity = self._capture_runtime_identity(
            ingress_token=ingress_token,
        )
        delivered = await self._send_asr_lifecycle_state(
            VoiceLifecycleState.PREWARMING,
            provider=prewarm_identity.provider or "unknown",
            session_epoch=prewarm_identity.session_epoch,
            expected_identity=prewarm_identity,
        )
        if not delivered or not wake_is_current():
            return False
    if lifecycle.snapshot.state is VoiceLifecycleState.ACTIVE:
        return True
    if lifecycle.snapshot.state is not VoiceLifecycleState.PREWARMING:
        return False
    session_ref = self._asr_session
    if session_ref is None or not getattr(session_ref, "is_ready", True):
        self._asr_pending_speech_confirmed = True
        if self._asr_pending_speech_onset_at is None:
            self._asr_pending_speech_onset_at = detected_at
        self._ensure_transport_restart_task()
        return wake_is_current()
    turn_token = self._capture_turn_token(lifecycle)
    if not self._asr_endpointing_ready(lifecycle, detector, turn_token):
        identity = self._capture_runtime_identity(
            ingress_token=ingress_token,
            turn_token=turn_token,
        )
        await self._handle_independent_asr_error(
            epoch,
            identity.provider or "unknown",
            status_code="ASR_BLOCKED_ENDPOINTING",
            expected_identity=identity,
        )
        return False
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
    active_identity = self._capture_runtime_identity(
        ingress_token=ingress_token,
        turn_token=turn_token,
    )
    delivered = await self._send_asr_lifecycle_state(
        VoiceLifecycleState.ACTIVE,
        provider=active_identity.provider or "unknown",
        session_epoch=active_identity.session_epoch,
        expected_identity=active_identity,
    )
    if not delivered or not wake_is_current():
        return False
    self._asr_turn_audio_started_at = time.monotonic()
    self._asr_first_partial_recorded = False
    await self._prepare_independent_asr_turn(epoch)
    if not wake_is_current():
        return False
    return self._activate_asr_audio_dispatcher(
        lifecycle,
        turn_token,
    )


def _prune_asr_untagged_delivery(
    self,
    lifecycle: Any,
    ingress_token: VoiceIngressToken,
) -> None:
    if self._asr_sample_ingress != ingress_token or not self._asr_input_delivery.enabled:
        return
    earliest_fn = getattr(lifecycle, "earliest_retained_sample", None)
    if not callable(earliest_fn):
        return
    candidates: list[int] = []
    retained = earliest_fn()
    if retained is not None:
        candidates.append(retained)
    inflight = [
        start for tok, start in self._asr_inflight_sample_starts if tok == ingress_token
    ]
    if inflight:
        candidates.append(min(inflight))
    floor = min(candidates) if candidates else self._asr_input_sample_end
    self._asr_input_delivery.prune_untagged_before(floor)


def _enqueue_segmented_audio(
    self,
    turn_token: VoiceTurnToken,
    session_ref: Any,
    payload: bytes,
    *,
    sample_rate_hz: int,
    ranges: tuple[AudioSampleSpan, ...],
    activate_first: bool,
) -> bool:
    segments = self._asr_input_delivery.partition_spans(ranges, len(payload) // 2)
    if activate_first:
        first_offset, first_count, first_spans = segments[0]
        first_bytes = payload[first_offset * 2 : (first_offset + first_count) * 2]
        if not self._asr_audio_dispatcher.activate(
            turn_token,
            session_ref,
            first_bytes,
            sample_rate_hz=sample_rate_hz,
            delivery_spans=first_spans,
        ):
            return False
        remaining = segments[1:]
    else:
        if not payload:
            return True
        remaining = segments
    for offset, count, seg_spans in remaining:
        if count <= 0:
            continue
        seg_bytes = payload[offset * 2 : (offset + count) * 2]
        self._asr_audio_sequence += 1
        if not self._asr_audio_dispatcher.enqueue_audio(
            turn_token,
            session_ref,
            seg_bytes,
            sample_rate_hz=sample_rate_hz,
            sequence_no=self._asr_audio_sequence,
            delivery_spans=seg_spans,
        ):
            return False
    return True


def _activate_asr_audio_dispatcher(
    self,
    lifecycle: VoiceInputLifecycleController,
    turn_token: VoiceTurnToken,
    *,
    buffered_pcm16: bytes | None = None,
    buffered_spans: tuple[AudioSampleSpan, ...] = (),
) -> bool:
    from . import runtime as _rt

    detector = self._asr_detector
    if getattr(detector, "admission_enabled", False) and not self._asr_turn_prepared:
        return False
    session_ref = self._asr_session
    if (
        session_ref is None
        or detector is None
        or not getattr(session_ref, "is_ready", True)
        or not self._asr_endpointing_ready(lifecycle, detector, turn_token)
    ):
        _rt.logger.debug(
            "[voice-chain] stage=asr_audio_activate session_epoch=%s turn_id=%s activated=false reason=not_ready",
            getattr(turn_token.ingress, "session_epoch", ""),
            getattr(turn_token, "turn_id", ""),
        )
        return False
    if self._asr_audio_dispatcher.active_turn == turn_token:
        return True
    self._asr_audio_sequence = 0
    prefix = getattr(self, "_asr_protected_prefix", None)
    protect_delivery = getattr(session_ref, "protect_audio_delivery", None)
    if prefix is not None and prefix.ingress == turn_token.ingress and callable(protect_delivery):
        protect_delivery()
    payload = (
        lifecycle.peek_active_start_audio()
        if buffered_pcm16 is None
        else buffered_pcm16
    )
    spans = (
        lifecycle.peek_active_start_spans()
        if buffered_pcm16 is None
        else buffered_spans
    )
    activated = self._enqueue_segmented_audio(
        turn_token,
        session_ref,
        payload,
        sample_rate_hz=16_000,
        ranges=spans,
        activate_first=True,
    )
    if activated:
        if spans and spans[-1].end is not None:
            self._asr_committed_sample_end = max(
                self._asr_committed_sample_end, spans[-1].end,
            )
        if buffered_pcm16 is None:
            lifecycle.drain_active_start_audio()
        if self._asr_pending_activation_turn == turn_token:
            self._asr_pending_activation_turn = None
        self._notify_prefix_capacity()
        prefix = getattr(self, "_asr_protected_prefix", None)
        if payload and prefix is not None:
            _rt.logger.info(
                "[%s] ASR protected prefix handed off batch=%s start_sequence=%s "
                "bytes=%s transport_trace=%s",
                self.display_name, prefix.batch_id, prefix.start_sequence,
                len(payload), getattr(session_ref, "transport_delivery_trace_id", None),
            )
        self._observe_provider_speaker_shadow(
            detector,
            payload,
            sample_rate_hz=16_000,
        )
    _rt.logger.debug(
        "[voice-chain] stage=asr_audio_activate session_epoch=%s turn_id=%s activated=%s bytes=%d",
        getattr(turn_token.ingress, "session_epoch", ""),
        getattr(turn_token, "turn_id", ""),
        activated,
        len(payload),
    )
    return activated


async def _ensure_smart_turn_ready(
    self,
    lifecycle: VoiceInputLifecycleController,
    epoch: int,
) -> bool:
    from . import runtime as _rt

    if epoch != self._asr_session_epoch or self._asr_lifecycle is not lifecycle:
        return False
    if not _rt._uses_smart_turn_endpointing(lifecycle.provider_policy):
        return True
    turn_token = self._capture_turn_token(lifecycle)
    detector = self._asr_detector
    identity = self._capture_runtime_identity(
        ingress_token=turn_token.ingress,
        turn_token=turn_token,
    )
    if detector is None:
        await self._handle_independent_asr_error(
            epoch,
            identity.provider or "unknown",
            status_code="ASR_BLOCKED_ENDPOINTING",
            expected_identity=identity,
        )
        return False
    prepare_scope = (epoch, id(lifecycle), id(detector))
    if self._asr_smart_turn_prepare_scope != prepare_scope:
        self._asr_smart_turn_prepare_scope = prepare_scope
        self._asr_smart_turn_prepare_lock = _rt.asyncio.Lock()
    prepare_lock = self._asr_smart_turn_prepare_lock
    async with prepare_lock:
        if not self._runtime_identity_matches(identity):
            return False
        return await self._ensure_smart_turn_ready_for_identity(
            detector,
            turn_token,
            identity,
            epoch=epoch,
        )


async def _ensure_smart_turn_ready_for_identity(
    self,
    detector: DetectorRuntime,
    turn_token: VoiceTurnToken,
    identity: _AsrRuntimeIdentity,
    *,
    epoch: int,
) -> bool:
    lease = self._asr_smart_turn_lease
    if (
        lease is not None
        and lease.token == turn_token
        and detector.endpointing_ready(turn_token)
    ):
        return True
    if lease is not None:
        await lease.release()
        if self._asr_smart_turn_lease is not lease:
            return False
        self._asr_smart_turn_lease = None
        if not self._runtime_identity_matches(identity):
            return False
    lease = await detector.prepare_endpointing(turn_token)
    if (
        not self._runtime_identity_matches(identity)
        or self._asr_smart_turn_lease is not None
    ):
        if lease is not None:
            await lease.release()
        return False
    if lease is None or not detector.endpointing_ready(turn_token):
        if lease is not None:
            await lease.release()
            if not self._runtime_identity_matches(identity):
                return False
        await self._handle_independent_asr_error(
            epoch,
            identity.provider or "unknown",
            status_code="ASR_BLOCKED_ENDPOINTING",
            expected_identity=identity,
        )
        return False
    self._asr_smart_turn_lease = lease
    return True


async def _handle_audio_ingress_backpressure(
    self,
    token: VoiceIngressToken,
    *,
    observed_state: VoiceLifecycleState | None = None,
) -> None:
    """Invalidate a whole candidate/turn instead of dropping middle PCM."""
    from . import runtime as _rt


    lifecycle = self._asr_lifecycle
    if lifecycle is None or not self._ingress_token_matches(token):
        return
    recovery = self._asr_recovery
    if recovery is not None:
        await self._emit_recovery_status(recovery, "ASR_TURN_INCOMPLETE")
        if self._recovery_is_current(recovery):
            await self._handle_independent_asr_error(
                token.session_epoch, self._asr_provider or "unknown",
                status_code="ASR_INGRESS_BACKPRESSURE", allow_recovery=False,
            )
        return
    epoch = self._asr_session_epoch
    detector = self._asr_detector
    provider = self._asr_provider or "unknown"
    state = observed_state or lifecycle.snapshot.state
    if (
        state is VoiceLifecycleState.DRAINING
        and not _rt._uses_smart_turn_endpointing(lifecycle.provider_policy)
    ):
        discard_failed = False
        discard_handled = False
        final_completed_before_discard = False
        async with self._asr_final_lock:
            if (
                self._asr_lifecycle is not lifecycle
                or self._asr_detector is not detector
                or epoch != self._asr_session_epoch
                or not self._ingress_token_matches(token)
            ):
                return
            state = lifecycle.snapshot.state
            lifecycle.discard_pending_turn()
            self._asr_pending_turn_onset_at = None
            self._asr_pending_speech_confirmed = False
            self._asr_pending_speech_onset_at = None
            self._asr_pending_detector_candidate = None
            if state is VoiceLifecycleState.DRAINING:
                sealed_token = self._asr_sealed_turn_token
                provider_fence = self._asr_provider_candidate_fence
                if (
                    detector is None
                    or sealed_token is None
                    or provider_fence is None
                    or not self._transport_token_matches(
                        sealed_token,
                        lifecycle,
                    )
                ):
                    discard_failed = True
                else:
                    try:
                        discard_handled = (
                            await detector.discard_provider_successor(
                                provider_fence
                            )
                        )
                    except _rt.asyncio.CancelledError:
                        raise
                    except Exception:
                        _rt.logger.warning(
                            "[%s] provider successor discard failed",
                            self.display_name,
                        )
                    discard_failed = not discard_handled
            elif state is VoiceLifecycleState.WARM_IDLE:
                final_completed_before_discard = True
        if discard_failed:
            identity = self._capture_runtime_identity(ingress_token=token)
            await self._handle_independent_asr_error(
                epoch,
                provider,
                status_code="ASR_ENDPOINTING_FAILED",
                expected_identity=identity,
            )
            return
        if discard_handled:
            identity = self._capture_runtime_identity(ingress_token=token)
            await self._send_asr_status(
                "ASR_INGRESS_BACKPRESSURE",
                provider,
                session_epoch=epoch,
                expected_identity=identity,
            )
            return
        if final_completed_before_discard:
            if detector is not None and detector is self._asr_detector:
                try:
                    await detector.reset()
                except Exception:
                    _rt.logger.warning(
                        "[%s] detector reset failed after pending overflow",
                        self.display_name,
                    )
            identity = self._capture_runtime_identity(ingress_token=token)
            await self._send_asr_status(
                "ASR_INGRESS_BACKPRESSURE",
                provider,
                session_epoch=epoch,
                expected_identity=identity,
            )
            return
        if state is VoiceLifecycleState.ACTIVE:
            await self._asr_transcript_dispatcher.wait_idle()
    if state is VoiceLifecycleState.DRAINING:
        lifecycle.discard_pending_turn()
        self._asr_pending_turn_onset_at = None
        self._asr_pending_speech_confirmed = False
        self._asr_pending_speech_onset_at = None
        self._asr_pending_detector_candidate = None
        if detector is not None:
            identity = self._capture_runtime_identity(ingress_token=token)
            await detector.reset()
            if not self._runtime_identity_matches(
                identity
            ) or not self._asr_runtime_refs_match(
                epoch,
                lifecycle,
                detector,
            ):
                return
        identity = self._capture_runtime_identity(ingress_token=token)
        await self._send_asr_status(
            "ASR_INGRESS_BACKPRESSURE",
            provider,
            session_epoch=epoch,
            expected_identity=identity,
        )
        return
    if state in {
        VoiceLifecycleState.LOCAL_LISTEN,
        VoiceLifecycleState.WARM_IDLE,
        VoiceLifecycleState.DEEP_SLEEP,
    }:
        self._asr_audio_generation += 1
        lifecycle.invalidate_audio()
        if detector is not None:
            identity = self._capture_runtime_identity()
            try:
                await detector.reset()
            except Exception:
                _rt.logger.warning(
                    "[%s] detector reset failed after ingress backpressure",
                    self.display_name,
                )
            if not self._runtime_identity_matches(
                identity
            ) or not self._asr_runtime_refs_match(
                epoch,
                lifecycle,
                detector,
            ):
                return
        identity = self._capture_runtime_identity()
        await self._send_asr_status(
            "ASR_INGRESS_BACKPRESSURE",
            provider,
            session_epoch=epoch,
            expected_identity=identity,
        )
        return
    if state in {
        VoiceLifecycleState.PREWARMING,
        VoiceLifecycleState.BACKOFF,
        VoiceLifecycleState.ACTIVE,
    }:
        # _abort_transport settles any prepared Core turn while it resets
        # ASR state, including when later status or detector work fails.
        # Notifying here as well sends the same abandon callback twice.
        lifecycle.invalidate_audio()
        post_detach = await self._abort_transport(
            "detector_audio_backpressure",
            preserve_accepted_finals=True,
        )
        if not self._runtime_identity_matches(
            post_detach
        ) or not self._asr_runtime_refs_match(
            epoch,
            lifecycle,
            detector,
        ):
            return
        if detector is not None:
            await detector.reset()
            if not self._runtime_identity_matches(
                post_detach
            ) or not self._asr_runtime_refs_match(
                epoch,
                lifecycle,
                detector,
            ):
                return
        await self._send_asr_status(
            "ASR_INGRESS_BACKPRESSURE",
            provider,
            session_epoch=epoch,
            expected_identity=post_detach,
        )
        if not self._runtime_identity_matches(post_detach):
            return
        await self._send_asr_lifecycle_state(
            VoiceLifecycleState.LOCAL_LISTEN,
            provider=provider,
            session_epoch=epoch,
            expected_identity=post_detach,
        )
        return
    identity = self._capture_runtime_identity()
    await self._send_asr_status(
        "ASR_INGRESS_BACKPRESSURE",
        provider,
        session_epoch=epoch,
        expected_identity=identity,
    )


def _notify_prefix_capacity(self) -> None:
    lifecycle = self._asr_lifecycle
    if lifecycle is not None:
        lifecycle.notify_prefix_capacity()


def _protected_delivery_failure_code(self) -> str:
    session = self._asr_session
    if session is None or getattr(session, "transport_write_attempted", None) is False:
        return "ASR_INPUT_DELIVERY_FAILED"
    return "ASR_INPUT_DELIVERY_UNCERTAIN"


def invalidate_protected_prefix(
    self, prefix: PreserveUnsentPrefix, *, stop: bool = True,
) -> bool:
    """Synchronously fence a revoked batch before asynchronous transport close."""
    owned = getattr(self, "_asr_protected_prefix", None)
    if owned != prefix or not self._ingress_token_matches(prefix.ingress):
        return False
    self._asr_protected_prefix = None
    lifecycle = self._asr_lifecycle
    if lifecycle is not None:
        if stop:
            lifecycle.stop()
        else:
            lifecycle.invalidate_audio()
            lifecycle.invalidate_transport()
    if not stop:
        self._asr_audio_generation += 1
        self._asr_transcript_dispatcher.invalidate_all()
        self._asr_detector_dispatcher.invalidate_all()
    self._asr_audio_dispatcher.abort()
    self._notify_prefix_capacity()
    return True


async def _wait_for_prefix_capacity(
    self, lifecycle: VoiceInputLifecycleController,
    ingress_token: VoiceIngressToken, byte_count: int,
) -> bool:
    """Hold the caller's frame, without locks or repeat detector submission."""
    from . import runtime as _rt

    if byte_count > lifecycle.prefix_capacity_bytes:
        return False
    preparation_deadline = time.monotonic() + _rt._READY_TIMEOUT_SECONDS
    operation_deadline = self.transport_connect_deadline
    while lifecycle.prefix_protected:
        if (self._asr_lifecycle is not lifecycle
                or not self._ingress_token_matches(ingress_token)
                or lifecycle.snapshot.route_mode is VoiceRouteMode.BLOCKED):
            return False
        event = lifecycle.prefix_capacity_event
        event.clear()
        if (lifecycle.snapshot.state is VoiceLifecycleState.ACTIVE
                and lifecycle.peek_active_start_audio()):
            turn = self._capture_turn_token(lifecycle)
            if self._asr_partial_turn_token == turn:
                if not self._activate_asr_audio_dispatcher(lifecycle, turn):
                    return False
        if lifecycle.has_prefix_capacity(byte_count):
            return True
        # Ready can precede an already queued detector confirmation. Keep
        # the original operation budget until that event hands off PCM;
        # task completion alone is not a failed preparation operation.
        if operation_deadline is None:
            operation_deadline = self.transport_connect_deadline
        deadline = operation_deadline
        if (deadline is None and self._asr_turn_prepared
                and lifecycle.snapshot.state is VoiceLifecycleState.ACTIVE):
            deadline = preparation_deadline
        if deadline is None or deadline <= time.monotonic():
            return False
        try:
            async with _rt.asyncio.timeout_at(deadline):
                await event.wait()
        except TimeoutError:
            return False
    return (self._asr_lifecycle is lifecycle
            and self._ingress_token_matches(ingress_token)
            and lifecycle.snapshot.route_mode is not VoiceRouteMode.BLOCKED)


async def discontinue_input(
    self, *, ingress_token: VoiceIngressToken, deadline: float,
) -> None:
    """Apply an explicit input hole/end without fabricating VAD silence.

    Manual endpointing can seal the accepted prefix and keep its final.
    Provider-VAD routes must supply a real boundary capability before they
    can support this operation; their no-op activity hint is insufficient.
    The Core writer serializes this operation with subsequent input.
    """
    from . import runtime as _rt

    self._ensure_asr_runtime_state()
    lifecycle, detector = self._asr_lifecycle, self._asr_detector
    if lifecycle is None or detector is None or not self._ingress_token_matches(ingress_token):
        raise RuntimeError("ASR_INPUT_BOUNDARY_STALE")
    if lifecycle.provider_policy.endpoint_authority != "smart_turn":
        raise RuntimeError("ASR_INPUT_BOUNDARY_UNSUPPORTED")
    identity = self._capture_runtime_identity(ingress_token=ingress_token)

    def check_current() -> None:
        if not self._runtime_identity_matches(identity):
            raise RuntimeError("ASR_INPUT_BOUNDARY_STALE")

    async with _rt.asyncio.timeout_at(deadline):
        await self._asr_detector_dispatcher.wait_idle()
        check_current()
        if (lifecycle.has_pending_turn
                or self._asr_pending_activation_turn is not None):
            # The preceding hole sealed an accepted prefix. Its final owns
            # the FIFO position ahead of this already-confirmed successor.
            # Wait for that real final to activate the successor before
            # sealing it; neither drop its PCM nor append across the hole.
            # Final handling may yield while preparing the next turn, so
            # ACTIVE alone is not proof that its writer owns the audio yet.
            while (
                lifecycle.snapshot.state is not VoiceLifecycleState.ACTIVE
                or not self._asr_turn_prepared
                or self._asr_audio_dispatcher.active_turn
                != self._capture_turn_token(lifecycle)
                or self._asr_pending_activation_turn is not None
            ):
                await _rt.asyncio.sleep(0.005)
                check_current()
                if lifecycle.snapshot.state is VoiceLifecycleState.BLOCKED:
                    raise RuntimeError("ASR_INPUT_BOUNDARY_STALE")
        state = lifecycle.snapshot.state
        if state is VoiceLifecycleState.ACTIVE:
            token = self._capture_turn_token(lifecycle)
            await self._handle_independent_asr_endpoint(identity.session_epoch)
            check_current()
            if lifecycle.snapshot.state is not VoiceLifecycleState.DRAINING:
                raise RuntimeError("ASR_INPUT_BOUNDARY_NOT_SEALED")
            dispatcher = self._asr_audio_dispatcher
            if dispatcher.sealed_turn != token and not dispatcher.seal(
                token, self._asr_session, after_sequence=self._asr_audio_sequence,
            ):
                raise RuntimeError("ASR_INPUT_BOUNDARY_ORDERING_FAILED")
            await dispatcher.wait_idle()
            check_current()
        elif state is VoiceLifecycleState.DRAINING:
            await self._asr_audio_dispatcher.wait_idle()
            check_current()
            lifecycle.discard_unconfirmed_pending_audio()
        else:
            # No prepared/accepted turn exists. These buffers are explicitly
            # local; discard observers settle their exact unsent ranges.
            lifecycle.invalidate_audio()
            self._asr_pending_speech_confirmed = False
            self._asr_pending_speech_onset_at = None
        await detector.reset()
        check_current()
        # Old semantic completions were invalidated by detector.reset().
        # A prepared prefix stays DRAINING until its real final callback.
        self._asr_pending_detector_candidate = None


async def wait_input_settled(self, *, ingress_token: VoiceIngressToken, deadline: float) -> None:
    """Join an explicitly ended input's final before its lease is revoked."""
    from . import runtime as _rt

    async with _rt.asyncio.timeout_at(deadline):
        while self._asr_sealed_turn_token is not None or self._asr_turn_prepared:
            if not self._ingress_token_matches(ingress_token):
                raise RuntimeError("ASR_INPUT_BOUNDARY_STALE")
            await _rt.asyncio.sleep(0.005)
        await self.wait_transcript_idle()
        if not self._ingress_token_matches(ingress_token):
            raise RuntimeError("ASR_INPUT_BOUNDARY_STALE")
