"""Provider-neutral independent-ASR runtime with explicit Core callbacks.

Domain helpers are split into sibling internal modules
(``_runtime_speaker``, ``_runtime_detector``, ``_runtime_transport``,
``_runtime_turns``) while ``IndependentAsrRuntime`` remains a plain
composed object and test-patch facade. Extracted helpers resolve patchable
symbols lazily through function-local ``from . import runtime as _rt`` imports.
"""

from __future__ import annotations

from main_logic.voice_turn.admission import AdmissionDecision

import asyncio
import re
import time
from collections import OrderedDict, deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from enum import Enum
from typing import Any

from main_logic.asr_client import (
    AsrConfigRead,
    _attach_partial_callback,
    _create_asr_session_from_selection,
    _resolve_asr_selection,
)
from main_logic.voice_turn.contracts import (
    AsrFailureEvent,
    AsrLifecycleNotification,
    AsrStatusEvent,
    AsrSubmitResult,
    AsrSubmitStatus,
    PreserveUnsentPrefix,
    SpeechActivityEvent,
    VoiceIngressToken,
    VoicePartialEvent,
    VoiceTranscriptEvent,
    VoiceTurnToken,
)
from main_logic.voice_turn.audio_input import ProcessedVoiceFrame

from ._infra import logger, _READY_TIMEOUT_SECONDS
from .audio import AsrAudioDispatcher
from .audio_ranges import AudioSampleSpan
from .input_delivery import InputAudioDeliveryLedger
from .candidate_control import CandidateRejectionOutcome, CandidateRejectionRequest
from ._registry_meta import AsrProviderAvailability
from .endpointing.detector import (
    AsrDetectorDispatcher,
    CoreDetectorEventEnvelope,
    DetectorActivityEvent,
    DetectorCandidateKey,
    DetectorPrewarmEvent,
    DetectorRuntimeEvent,
    DetectorTransportPrewarmEvent,
    DetectorSubmitStatus,
    DetectorTurnEvent,
    ProviderCandidateFence,
)
from .endpointing.detector_runtime import (
    DetectorCandidateRejectionLease,
    DetectorRuntime,
    SmartTurnLease,
)
from .endpointing.throttle_policy import ThrottleAction
from .endpointing.admission_policy import resolve_admission_policy
from .lifecycle import (
    AudioDisposition,
    FinalKey,
    VoiceIngressToken,
    VoiceInputLifecycleController,
    VoiceLifecycleEvent,
    VoiceLifecycleState,
    VoiceRouteMode,
    VoiceTransportToken,
)
from .provider_policy import resolve_provider_policy
from .recovery import FailureSource, RecoveryBudget, RecoveryDisposition, classify_failure, decide_failure
from .speaker_shadow.contracts import (
    SpeakerShadowCandidateKey,
    SpeakerShadowObserver,
)
from .transcript import (
    TranscriptDispatcher,
    TranscriptEnvelope,
)
from . import _runtime_detector
from . import _runtime_speaker
from . import _runtime_transport
from . import _runtime_turns


# The frontend gives a voice start this long before it cancels and fires
# end_session (app-buttons.js, and the automatic-restart path in
# app-websocket.js use the same value). Mirrored here because
# _start_session_activate awaits the ASR connect loop BEFORE sending
# session_started: any retry budget that outlives this deadline cannot produce
# a verdict the client will still be listening for.
_FRONTEND_START_DEADLINE_SECONDS = 15.0

# Aggregate ceiling for the whole connect-and-retry phase. Deliberately under
# the deadline above, leaving room for the rest of the start (the ack send and
# the pending-input flush that follow it) so the fail-closed verdict lands
# BEFORE the client gives up rather than a second after.
_CONNECT_TOTAL_BUDGET_SECONDS = 12.0

# Public alias. The dedupe reroute in core/lifecycle.py runs a whole extra
# connect phase AFTER already spending part of the frontend deadline waiting,
# so it has to know this ceiling to tell whether its verdict can still land
# before the client gives up.
ASR_CONNECT_TOTAL_BUDGET_SECONDS = _CONNECT_TOTAL_BUDGET_SECONDS
_CANDIDATE_REJECTION_WATCHDOG_SECONDS = 10.0
_CANDIDATE_REJECTION_RECOVERY_STEP_TIMEOUT_SECONDS = 1.0
_CANDIDATE_REJECTION_REINSTALL_ATTEMPTS = 2
_CONNECT_CLEANUP_TIMEOUT_SECONDS = 2.0
# How often the provider-final watchdog re-checks a provider that is still
# warming up (see provider_warmup_timeout_ms).
_PROVIDER_WARMUP_POLL_SECONDS = 0.5

_PROVIDER_FAILURE_REASON_RE = re.compile(r"(ASR_[A-Z0-9_]+):")


_BLOCKED_DISPLAY_STATUS_CODES = frozenset(
    {"ASR_PROVIDER_WARMUP_TIMEOUT", "ASR_PROVIDER_QUEUE_TIMEOUT"}
)


def _provider_warmup_reason(asr_session: Any) -> str:
    reason = getattr(asr_session, "provider_warmup_reason", "")
    return reason if isinstance(reason, str) else ""


def _provider_warmup_snapshot(asr_session: Any) -> tuple[bool, float | None]:
    """``(pending, completed_at)`` of a provider session's warm-up, read at once.

    Sessions expose one locked snapshot; separate reads could straddle a wait
    that begins on a worker thread in between. Sessions without warm-up
    report none.
    """

    snapshot = getattr(asr_session, "provider_warmup_snapshot", None)
    if (
        isinstance(snapshot, tuple)
        and len(snapshot) == 2
        and isinstance(snapshot[0], bool)
    ):
        return snapshot
    return False, None


def _provider_failure_reason(message: str) -> str:
    """The provider's own failure code from a connection-error message.

    Sessions report ``"<ASR_CODE>: <sanitized message>"``; the code is passed
    on as an opaque reason for the client. Generic worker failures carry no
    extra information and are dropped.
    """

    match = _PROVIDER_FAILURE_REASON_RE.match(str(message or ""))
    if match is None or match.group(1) == "ASR_WORKER_FAILED":
        return ""
    return match.group(1)


def _uses_smart_turn_endpointing(provider_policy: Any) -> bool:
    """Honor the endpoint authority independently of transport shape."""

    return bool(provider_policy.endpoint_authority == "smart_turn")


class AsrStartStatus(Enum):
    READY = "ready"
    UNAVAILABLE = "unavailable"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class AsrStartResult:
    status: AsrStartStatus
    provider: str | None = None
    failure_code: str | None = None
    session_epoch: int = -1


@dataclass(frozen=True, slots=True)
class AsrRuntimeCallbacks:
    display_name: Callable[[], str]
    on_prepare_turn: Callable[[VoiceTurnToken], Awaitable[bool]]
    on_partial: Callable[[VoicePartialEvent], Awaitable[None]]
    on_final: Callable[[VoiceTranscriptEvent], Awaitable[bool | None]]
    on_turn_abandoned: Callable[[VoiceTurnToken], Awaitable[None]]
    on_failure: Callable[[AsrFailureEvent], Awaitable[None]]
    on_status: Callable[[AsrStatusEvent], Awaitable[None]]
    on_lifecycle: Callable[[AsrLifecycleNotification], Awaitable[None]]
    capture_ingress_token: Callable[[], VoiceIngressToken] | None = None


SpeakerShadowFactory = Callable[[], SpeakerShadowObserver | None]


@dataclass(frozen=True, slots=True)
class _AsrRuntimeIdentity:
    start_generation: int
    session_epoch: int
    audio_generation: int
    lifecycle: VoiceInputLifecycleController | None
    transport_generation: int | None
    detector: DetectorRuntime | None
    session: Any
    provider: str | None
    session_factory: Any
    transport_selection: Any
    transport_task: asyncio.Task[None] | None
    ingress_token: VoiceIngressToken | None = None
    turn_token: VoiceTurnToken | None = None


@dataclass(frozen=True, slots=True)
class _CandidateRejectionSuppression:
    request: CandidateRejectionRequest
    turn_token: VoiceTurnToken
    final_key: FinalKey
    lifecycle: VoiceInputLifecycleController
    detector: DetectorRuntime


@dataclass(slots=True)
class _AsrConnectOperation:
    sequence: int
    deadline: float
    max_attempts: int
    joined: bool = False
    task: asyncio.Task[None] | None = None
    identity: _AsrRuntimeIdentity | None = None
    original_identity: _AsrRuntimeIdentity | None = None
    adopted_identity: _AsrRuntimeIdentity | None = None
    request_identity: _AsrRuntimeIdentity | None = None
    recovery: _AsrRecoveryOperation | None = None


@dataclass(slots=True)
class _AsrRecoveryOperation:
    sequence: int
    identity: _AsrRuntimeIdentity
    ingress: VoiceIngressToken
    old_session: Any
    deadline: float
    failure_code: str
    quiet: asyncio.Event
    input_ready: asyncio.Event
    task: asyncio.Task[None] | None = None
    connect_allowed: bool = False
    completed: bool = False
    failed: bool = False
    abandoned: VoiceTurnToken | None = None


class IndependentAsrRuntime:
    """Own one independent ASR session without reading Core manager state."""

    def __init__(self, callbacks: AsrRuntimeCallbacks) -> None:
        self._callbacks = callbacks
        self._init_asr_runtime_state()

    @property
    def display_name(self) -> str:
        return self._callbacks.display_name()

    @property
    def supports_interception_delivery(self) -> bool:
        """Read the published route's capability, independent of warm transport.

        The lifecycle retains its policy between physical transport attempts;
        admission must not confuse a supported sleeping route with an
        unsupported route. No published lifecycle grants no capability.
        """
        lifecycle = self._asr_lifecycle
        return lifecycle is not None and lifecycle.provider_policy.supports_interception_delivery

    async def close(self) -> None:
        self._ensure_asr_runtime_state()
        close_task = self._asr_runtime_close_task
        if close_task is None:
            # Explicit close owns a different operation from start's detached
            # predecessor cleanup. Invalidate the in-flight start before
            # awaiting either cleanup, then wait for both under one explicit
            # close latch so cancellation/retry retains the same owner.
            operation_generation = self._begin_asr_start_operation()
            predecessor_cleanups = tuple(self._asr_owned_cleanup_tasks)
            cleanup = self._detach_independent_asr(
                operation_generation=operation_generation,
            )
            # Started HERE, not inside the joiner below. The resources this
            # close just detached are its own and independent of any retired
            # teardown; sequencing them behind a predecessor that never
            # returns -- a retired provider stuck in session.close(), say --
            # would keep this generation's detector and session physically
            # open for as long as that lasts.
            cleanup_task = (
                self._schedule_owned_cleanup(
                    cleanup,
                    name="independent-asr-close-detached",
                )
                if cleanup is not None
                else None
            )
            close_task = self._schedule_owned_cleanup(
                self._finish_explicit_asr_close(
                    predecessor_cleanups,
                    cleanup_task,
                ),
                name="independent-asr-close",
            )
            self._asr_runtime_close_task = close_task
        await asyncio.shield(close_task)

    @staticmethod
    async def _finish_explicit_asr_close(
        predecessor_cleanups: tuple[asyncio.Task[Any], ...],
        cleanup_task: "asyncio.Task[Any] | None",
    ) -> None:
        """Join both teardowns; ``cleanup_task`` is already running."""

        if predecessor_cleanups:
            await asyncio.gather(
                *predecessor_cleanups,
                return_exceptions=True,
            )
        if cleanup_task is not None:
            # Awaited last but NOT started last, and awaited bare so its
            # failure still reaches the owned-cleanup logger.
            await cleanup_task

    async def set_speaker_verifier_factory(
        self,
        factory: SpeakerShadowFactory | None,
        *,
        activation_generation: str,
    ) -> bool:
        """Hot-replace Owner verification without restarting independent ASR."""
        return await _runtime_speaker.set_speaker_verifier_factory(self, factory, activation_generation=activation_generation)

    async def _set_speaker_verifier_factory_locked(
        self,
        factory: SpeakerShadowFactory | None,
        *,
        activation_generation: str,
    ) -> bool:
        return await _runtime_speaker._set_speaker_verifier_factory_locked(self, factory, activation_generation=activation_generation)

    def request_speaker_candidate_rejection(
        self,
        candidate: SpeakerShadowCandidateKey,
        *,
        activation_generation: str,
    ) -> bool:
        """Schedule one advisory rejection while retaining task ownership."""
        return _runtime_speaker.request_speaker_candidate_rejection(self, candidate, activation_generation=activation_generation)

    def _mark_speaker_verifier_degraded(self) -> None:
        return _runtime_speaker._mark_speaker_verifier_degraded(self)

    def _mark_speaker_verifier_healthy(self) -> None:
        return _runtime_speaker._mark_speaker_verifier_healthy(self)

    @staticmethod
    def _close_speaker_verifier_factory(factory: SpeakerShadowFactory) -> None:
        return _runtime_speaker._close_speaker_verifier_factory(factory)

    def _reap_rejection_task(
        self,
        task: asyncio.Task[CandidateRejectionOutcome | None],
    ) -> None:
        return _runtime_speaker._reap_rejection_task(self, task)

    def _begin_asr_start_operation(self) -> int:
        recovery = getattr(self, "_asr_recovery", None)
        self._asr_recovery = None
        if recovery is not None and recovery.task is not None:
            if recovery.task is not asyncio.current_task():
                recovery.task.cancel()
        self._asr_start_generation += 1
        return self._asr_start_generation

    def _asr_start_operation_matches(self, operation_generation: int) -> bool:
        return operation_generation == self._asr_start_generation

    def _invalidate_asr_start(self) -> None:
        self._begin_asr_start_operation()

    def capture_ingress_token(
        self,
        *,
        connection_id: str,
        lease_generation: int,
        route_generation: int,
    ) -> VoiceIngressToken:
        return VoiceIngressToken(
            session_epoch=self._asr_session_epoch,
            connection_id=connection_id,
            lease_generation=lease_generation,
            route_generation=route_generation,
            audio_generation=self._asr_audio_generation,
        )

    async def suspend(self, reason: str) -> None:
        lifecycle = self._asr_lifecycle
        if lifecycle is not None and lifecycle.snapshot.state not in {
            VoiceLifecycleState.OFF,
            VoiceLifecycleState.BLOCKED,
            VoiceLifecycleState.SUSPENDED,
        }:
            lifecycle.transition(VoiceLifecycleEvent.GAME_TAKEOVER)
        await self.abort(reason)

    async def resume(self, reason: str) -> None:
        del reason
        epoch = self._asr_session_epoch
        provider = self._asr_provider or "unknown"
        lifecycle = self._asr_lifecycle
        if lifecycle is not None and (
            lifecycle.snapshot.state is VoiceLifecycleState.SUSPENDED
        ):
            lifecycle.transition(VoiceLifecycleEvent.GAME_RELEASED)
            identity = self._capture_runtime_identity()
            await self._send_asr_lifecycle_state(
                lifecycle.snapshot.state,
                provider=provider,
                session_epoch=epoch,
                expected_identity=identity,
            )

    def _asr_runtime_refs_match(
        self,
        epoch: int,
        lifecycle: VoiceInputLifecycleController | None,
        detector: DetectorRuntime | None,
    ) -> bool:
        return bool(
            epoch == self._asr_session_epoch
            and self._asr_lifecycle is lifecycle
            and self._asr_detector is detector
        )

    def _capture_runtime_identity(
        self,
        *,
        ingress_token: VoiceIngressToken | None = None,
        turn_token: VoiceTurnToken | None = None,
    ) -> _AsrRuntimeIdentity:
        lifecycle = self._asr_lifecycle
        return _AsrRuntimeIdentity(
            start_generation=self._asr_start_generation,
            session_epoch=self._asr_session_epoch,
            audio_generation=self._asr_audio_generation,
            lifecycle=lifecycle,
            transport_generation=(
                lifecycle.snapshot.transport_generation
                if lifecycle is not None
                else None
            ),
            detector=self._asr_detector,
            session=self._asr_session,
            provider=self._asr_provider,
            session_factory=self._asr_session_factory,
            transport_selection=self._asr_transport_selection,
            transport_task=self._asr_transport_task,
            ingress_token=ingress_token,
            turn_token=turn_token,
        )

    def _runtime_identity_matches(
        self,
        identity: _AsrRuntimeIdentity,
    ) -> bool:
        lifecycle = self._asr_lifecycle
        if (
            identity.start_generation != self._asr_start_generation
            or identity.session_epoch != self._asr_session_epoch
            or identity.audio_generation != self._asr_audio_generation
            or lifecycle is not identity.lifecycle
            or self._asr_detector is not identity.detector
            or self._asr_session is not identity.session
            or self._asr_provider != identity.provider
            or self._asr_session_factory is not identity.session_factory
            or self._asr_transport_selection is not identity.transport_selection
            or self._asr_transport_task is not identity.transport_task
        ):
            return False
        transport_generation = (
            lifecycle.snapshot.transport_generation if lifecycle is not None else None
        )
        if transport_generation != identity.transport_generation:
            return False
        if identity.ingress_token is not None and (
            self._asr_current_ingress_token != identity.ingress_token
            or not self._ingress_token_matches(identity.ingress_token)
        ):
            return False
        if identity.turn_token is not None and (
            lifecycle is None
            or identity.turn_token.ingress != identity.ingress_token
            or lifecycle.snapshot.turn_id != identity.turn_token.turn_id
        ):
            return False
        return True

    async def abort(
        self, reason: str, *, cleanup_timeout: float | None = None,
    ) -> frozenset[VoiceTurnToken]:
        """Abort input and return the turns whose final delivery is preserved."""
        if reason == "ingress_backpressure":
            token = self._asr_current_ingress_token
            if token is not None and self._ingress_token_matches(token):
                await self._handle_audio_ingress_backpressure(token)
                return self.pending_transcript_turn_tokens()
        epoch = self._asr_session_epoch
        lifecycle = self._asr_lifecycle
        detector = self._asr_detector
        provider = self._asr_provider or "unknown"
        if lifecycle is not None:
            lifecycle.invalidate_audio()
        preserve_accepted_finals = reason == "ingress_backpressure"
        cleanup_kwargs: dict[str, float | bool] = {
            "preserve_accepted_finals": preserve_accepted_finals,
        }
        if cleanup_timeout is not None:
            cleanup_kwargs["cleanup_timeout"] = cleanup_timeout
        post_detach = await self._abort_transport(reason, **cleanup_kwargs)
        if not self._runtime_identity_matches(
            post_detach
        ) or not self._asr_runtime_refs_match(epoch, lifecycle, detector):
            return frozenset()
        if reason == "ingress_backpressure":
            await self._send_asr_status(
                "ASR_INGRESS_BACKPRESSURE",
                provider,
                session_epoch=epoch,
                expected_identity=post_detach,
            )
        if detector is not None:
            try:
                await detector.reset()
            except Exception:
                logger.warning(
                    "[%s] detector reset failed during voice abort",
                    self.display_name,
                )
            if not self._runtime_identity_matches(
                post_detach
            ) or not self._asr_runtime_refs_match(epoch, lifecycle, detector):
                return frozenset()
        if lifecycle is not None:
            await self._send_asr_lifecycle_state(
                lifecycle.snapshot.state,
                provider=provider,
                session_epoch=epoch,
                expected_identity=post_detach,
            )
        return (
            self.pending_transcript_turn_tokens()
            if preserve_accepted_finals else frozenset()
        )

    async def wait_transcript_idle(self) -> None:
        await self._asr_transcript_dispatcher.wait_idle()

    def has_pending_transcript_delivery(self) -> bool:
        """Return whether an accepted final has not finished Core dispatch."""

        return self._asr_transcript_dispatcher.has_pending_delivery

    def pending_transcript_turn_tokens(self) -> frozenset[VoiceTurnToken]:
        """Return turns whose accepted final is still owed to Core."""

        tokens = set(self._asr_transcript_dispatcher.pending_turn_tokens())
        # A provider endpoint seals the current turn before its final arrives.
        # During DRAINING that final is still owed to Core even though the
        # dispatcher has not reserved its transcript slot yet.
        sealed_turn = self._asr_sealed_turn_token
        if sealed_turn is not None:
            tokens.add(sealed_turn.turn)
        return frozenset(tokens)

    def _init_asr_runtime_state(self) -> None:
        self._asr_recovery: _AsrRecoveryOperation | None = None
        self._asr_recovery_sequence = 0
        self._asr_recovery_budget = RecoveryBudget()
        self._asr_recovery_failure_notice: _AsrRecoveryOperation | None = None
        self._asr_admission_evidence = {}
        self._asr_candidate_evidence = None
        self._asr_overlap_onset_proof = None
        self._asr_overlap_completed_proofs = deque()
        self._asr_pending_admission_evidence = None
        self._asr_previously_sent_turns = set()
        self._asr_session = None
        self._asr_session_epoch = 0
        self._asr_start_generation = 0
        self._asr_provider = None
        self._asr_turn_prepared = False
        # The turn Core is holding a dispatch pause for. Preparation is a
        # promise that a final or an abandon will follow, and this names who
        # the promise is owed to, so teardown can still settle it after the
        # rest of the turn's bookkeeping is gone.
        self._asr_prepared_turn_token: VoiceTurnToken | None = None
        self._asr_final_lock = asyncio.Lock()
        self._asr_audio_bytes = 0
        self._asr_received_audio = False
        self._asr_close_tasks: set[asyncio.Task[None]] = set()
        self._asr_owned_cleanup_tasks: set[asyncio.Task[Any]] = set()
        # Connection cleanup belongs to the session epoch that created it.
        # A stubborn task from an invalidated epoch may finish later, but it
        # must not block a new session from attempting to connect.
        self._asr_connect_cleanup_tasks_by_epoch: dict[
            int, set[asyncio.Task[Any]]
        ] = {0: set()}
        # Compatibility/diagnostic view of every still-owned cleanup task.
        # Connection admission consults the epoch-specific ledgers instead.
        self._asr_connect_cleanup_tasks: set[asyncio.Task[Any]] = set()
        self._asr_runtime_close_task: asyncio.Task[None] | None = None
        self._asr_lifecycle: VoiceInputLifecycleController | None = None
        self._asr_detector: DetectorRuntime | None = None
        self._asr_smart_turn_lease: SmartTurnLease | None = None
        self._asr_smart_turn_prepare_lock = asyncio.Lock()
        self._asr_smart_turn_prepare_scope: tuple[int, int, int] | None = None
        self._asr_session_factory = None
        self._asr_transport_selection = None
        self._asr_transport_task: asyncio.Task[None] | None = None
        self._asr_transport_lock = asyncio.Lock()
        self._asr_warm_expiry_task: asyncio.Task[None] | None = None
        self._asr_final_watchdog_task: asyncio.Task[None] | None = None
        # Tells the client when a provider announced as preparing is ready.
        self._asr_warmup_watch_task: asyncio.Task[None] | None = None
        # Session epoch whose PREPARING has not been followed by PREPARED yet.
        self._asr_preparing_announced_epoch: int | None = None
        self._asr_pending_speech_confirmed = False
        self._asr_pending_speech_onset_at = None
        self._asr_pending_detector_candidate = None
        self._asr_overlap_onset_token: VoiceIngressToken | None = None
        # Actual onset of overlapping speech. Replay follows prior delayed final, much later than real user
        # onset; without passing timestamp, replay-time onset misclassifies the intervening interval
        # and excludes successor-speech frames captured before replay.
        self._asr_overlap_onset_at: float | None = None
        self._asr_overlap_completed_token: VoiceIngressToken | None = None
        # One onset per credit: multiple onset/pause cycles can queue behind one delayed final;
        # a single slot would make every replay share the last timestamp.
        self._asr_overlap_completed_onsets: deque[float] = deque()
        self._asr_overlap_completed_turns = 0
        self._asr_sealed_turn_token: VoiceTransportToken | None = None
        self._asr_provider_candidate_fence: ProviderCandidateFence | None = None
        self._asr_audio_sequence = 0
        self._asr_audio_generation = 0
        # Input positions belong to ingress, not a detector instance or turn.
        self._asr_sample_ingress: VoiceIngressToken | None = None
        self._asr_input_sample_end = 0
        self._asr_input_delivery = InputAudioDeliveryLedger()
        self._asr_inflight_sample_starts: list[tuple[VoiceIngressToken, int]] = []
        self._asr_committed_sample_end = 0
        self._asr_pending_activation_turn: VoiceTurnToken | None = None
        self._asr_current_ingress_token: VoiceIngressToken | None = None
        self._asr_partial_turn_token: VoiceTurnToken | None = None
        self._asr_accepted_final_keys: OrderedDict[FinalKey, None] = OrderedDict()
        self._asr_reserved_final_key: FinalKey | None = None
        self._speaker_verifier_factory: SpeakerShadowFactory | None = None
        self._speaker_verifier_activation_generation: str | None = None
        self._speaker_verifier_degraded = False
        self._speaker_verifier_lock = asyncio.Lock()
        self._asr_candidate_rejection: _CandidateRejectionSuppression | None = None
        self._asr_rejection_tasks: set[
            asyncio.Task[CandidateRejectionOutcome | None]
        ] = set()
        self._asr_rejection_watchdog_task: asyncio.Task[None] | None = None
        self._asr_transcript_dispatcher = TranscriptDispatcher(
            self._dispatch_asr_transcript_envelope,
        )
        self._asr_detector_dispatcher = AsrDetectorDispatcher(
            self._dispatch_asr_detector_event,
            on_failure=self._handle_asr_detector_dispatcher_failure,
        )
        self._asr_audio_dispatcher = AsrAudioDispatcher(
            validator=self._asr_audio_command_is_valid,
            on_wire_audio=self._record_asr_dispatcher_wire_audio,
            on_failure=self._handle_asr_audio_dispatcher_failure,
        )
        self._asr_last_provider_wire_audio_ms = 0
        self._asr_turn_audio_started_at: float | None = None
        # Semantic user-onset timestamp, distinguished by measurement point: taken at
        # SPEECH_CONFIRMED transition, before _send_asr_lifecycle_state() delivery
        # awaits. Earlier field is stamped after delivery in two paths, sufficient for latency metrics,
        # but as visual-ownership start would reject frames captured during delivery.
        self._asr_turn_onset_at: float | None = None
        # Record detected speech immediately if ASR session unready awaiting reconnect.
        # SPEECH_CONFIRMED cannot send before connect() succeeds; using that later
        # clock as onset misclassifies reconnect wait and rejects all frames captured
        # then as unrelated to this utterance.
        self._asr_pending_speech_onset_at: float | None = None
        # User continues while previous turn DRAINING: pending turn actual onset
        # is mark_pending_turn_speech(), not later begin_pending_turn() activation.
        # Lifecycle requires DRAINING for marking, so timestamp necessarily follows prior sealing.
        self._asr_pending_turn_onset_at: float | None = None
        self._asr_turn_endpointed_at: float | None = None
        # Same sealing timestamp as above, retained through PROVIDER_FINAL. Core freezes
        # multimodal turn only after transcript dispatch, when earlier field is already None;
        # consumers reject prior-turn residue by requiring later than current turn start.
        self._asr_last_turn_endpointed_at: float | None = None
        # Turn identity for retained sealing timestamp. Time alone cannot distinguish prior/current
        # sealing: Windows monotonic granularity ~15ms can make both equal successor-record
        # registration. Guessing prior loses current cutoff; guessing current applies prior cutoff
        # to successor. Carry identity instead.
        self._asr_last_turn_endpointed_key: str | None = None
        self._asr_first_partial_recorded = False
        self._voice_input_resource_optimization_enabled = True

    def _schedule_owned_cleanup(
        self,
        awaitable: Awaitable[Any],
        *,
        name: str,
    ) -> asyncio.Task[Any]:
        """Keep teardown running when its caller is cancelled."""

        task = asyncio.create_task(awaitable, name=name)
        self._asr_owned_cleanup_tasks.add(task)
        task.add_done_callback(self._owned_cleanup_done)
        return task

    def _owned_cleanup_done(self, task: asyncio.Task[Any]) -> None:
        self._asr_owned_cleanup_tasks.discard(task)
        self._log_asr_background_task_failure(task)

    def _connect_cleanup_tasks_for_epoch(
        self, epoch: int | None = None,
    ) -> set[asyncio.Task[Any]]:
        """Return the cleanup ledger for one ASR session epoch."""

        self._ensure_asr_runtime_state()
        ledgers = getattr(self, "_asr_connect_cleanup_tasks_by_epoch", None)
        if ledgers is None:
            ledgers = self._asr_connect_cleanup_tasks_by_epoch = {}
        if epoch is None:
            epoch = self._asr_session_epoch
        pending = ledgers.setdefault(epoch, set())
        return pending

    def _track_connect_cleanup_task(
        self,
        task: asyncio.Task[Any],
        *,
        epoch: int | None = None,
        pending: set[asyncio.Task[Any]] | None = None,
    ) -> None:
        """Retain a cleanup task in both its epoch ledger and diagnostics view."""

        if pending is None:
            pending = self._connect_cleanup_tasks_for_epoch(epoch)
        pending.add(task)
        self._asr_connect_cleanup_tasks.add(task)

        def discard(completed: asyncio.Task[Any]) -> None:
            pending.discard(completed)
            self._asr_connect_cleanup_tasks.discard(completed)

        task.add_done_callback(discard)

    def _advance_asr_session_epoch(self) -> int:
        """Invalidate callbacks and give the new epoch a fresh cleanup ledger."""

        self._ensure_asr_runtime_state()
        self._asr_session_epoch += 1
        pending = self._connect_cleanup_tasks_for_epoch(self._asr_session_epoch)
        # Completed historical ledgers are no longer needed.  Keep non-empty
        # ledgers until their callbacks remove the last owned task.
        ledgers = self._asr_connect_cleanup_tasks_by_epoch
        for epoch, tasks in list(ledgers.items()):
            if epoch != self._asr_session_epoch and not tasks:
                ledgers.pop(epoch, None)
        return self._asr_session_epoch

    def _ensure_asr_runtime_state(self) -> None:
        if not hasattr(self, "_asr_input_delivery"):
            self._asr_input_delivery = InputAudioDeliveryLedger()
        if not hasattr(self, "_asr_inflight_sample_starts"):
            self._asr_inflight_sample_starts = []
        if not hasattr(self, "_asr_admission_evidence"):
            self._asr_admission_evidence = {}
            self._asr_candidate_evidence = None
        # A number of focused unit tests intentionally construct the manager via
        # __new__. Keep those narrow lifecycle doubles compatible.
        if not hasattr(self, "_asr_session_epoch"):
            self._init_asr_runtime_state()
        elif not hasattr(self, "_asr_transcript_dispatcher"):
            self._asr_transcript_dispatcher = TranscriptDispatcher(
                self._dispatch_asr_transcript_envelope,
            )
        if not hasattr(self, "_asr_detector_dispatcher"):
            self._asr_detector_dispatcher = AsrDetectorDispatcher(
                self._dispatch_asr_detector_event,
                on_failure=self._handle_asr_detector_dispatcher_failure,
            )
        if not hasattr(self, "_asr_audio_dispatcher"):
            self._asr_audio_dispatcher = AsrAudioDispatcher(
                validator=self._asr_audio_command_is_valid,
                on_wire_audio=self._record_asr_dispatcher_wire_audio,
                on_failure=self._handle_asr_audio_dispatcher_failure,
            )
            self._asr_audio_sequence = 0
            self._asr_pending_detector_candidate = None
        if not hasattr(self, "_asr_overlap_onset_token"):
            self._asr_overlap_onset_token = None
        if not hasattr(self, "_asr_overlap_onset_at"):
            self._asr_overlap_onset_at = None
        if not hasattr(self, "_asr_overlap_completed_onsets"):
            self._asr_overlap_completed_onsets = deque()
        if not hasattr(self, "_asr_partial_turn_token"):
            self._asr_partial_turn_token = None
        if not hasattr(self, "_asr_prepared_turn_token"):
            self._asr_prepared_turn_token = None
        if not hasattr(self, "_asr_overlap_completed_token"):
            self._asr_overlap_completed_token = None
            self._asr_overlap_completed_turns = 0
        if not hasattr(self, "_asr_start_generation"):
            self._asr_start_generation = 0
        if not hasattr(self, "_asr_provider_candidate_fence"):
            self._asr_provider_candidate_fence = None
        if not hasattr(self, "_asr_owned_cleanup_tasks"):
            self._asr_owned_cleanup_tasks = set()
        if not hasattr(self, "_asr_runtime_close_task"):
            self._asr_runtime_close_task = None
        if not hasattr(self, "_asr_smart_turn_prepare_lock"):
            self._asr_smart_turn_prepare_lock = asyncio.Lock()
            self._asr_smart_turn_prepare_scope = None
        if not hasattr(self, "_speaker_verifier_factory"):
            self._speaker_verifier_factory = None
            self._speaker_verifier_activation_generation = None
            self._speaker_verifier_degraded = False
        elif not hasattr(self, "_speaker_verifier_degraded"):
            self._speaker_verifier_degraded = False
        if not hasattr(self, "_speaker_verifier_lock"):
            self._speaker_verifier_lock = asyncio.Lock()
        if not hasattr(self, "_asr_candidate_rejection"):
            self._asr_candidate_rejection = None
        if not hasattr(self, "_asr_rejection_tasks"):
            self._asr_rejection_tasks = set()
            self._asr_rejection_watchdog_task = None

    def _capture_turn_token(
        self,
        lifecycle: VoiceInputLifecycleController,
    ) -> VoiceTurnToken:
        ingress_token = self._asr_current_ingress_token
        if ingress_token is None or not self._ingress_token_matches(ingress_token):
            raise RuntimeError("ASR_INGRESS_TOKEN_REQUIRED")
        return VoiceTurnToken(
            ingress=ingress_token,
            turn_id=lifecycle.snapshot.turn_id,
        )

    def _capture_transport_token(
        self,
        lifecycle: VoiceInputLifecycleController,
    ) -> VoiceTransportToken:
        return VoiceTransportToken(
            turn=self._capture_turn_token(lifecycle),
            transport_generation=lifecycle.snapshot.transport_generation,
        )

    def _ingress_token_matches(self, token: VoiceIngressToken) -> bool:
        return bool(
            token.session_epoch == self._asr_session_epoch
            and token.audio_generation == self._asr_audio_generation
        )

    def _transport_token_matches(
        self,
        token: VoiceTransportToken,
        lifecycle: VoiceInputLifecycleController,
    ) -> bool:
        snapshot = lifecycle.snapshot
        return bool(
            self._asr_lifecycle is lifecycle
            and self._ingress_token_matches(token.turn.ingress)
            and token.turn.turn_id == snapshot.turn_id
            and token.transport_generation == snapshot.transport_generation
        )

    def _accept_final_key(self, key: FinalKey) -> bool:
        if key in self._asr_accepted_final_keys:
            return False
        self._asr_accepted_final_keys[key] = None
        while len(self._asr_accepted_final_keys) > 256:
            self._asr_accepted_final_keys.popitem(last=False)
        return True

    def _asr_audio_command_is_valid(
        self,
        turn_token: VoiceTurnToken,
        session_ref: Any,
    ) -> bool:
        lifecycle = self._asr_lifecycle
        detector = self._asr_detector
        return bool(
            lifecycle is not None
            and detector is not None
            and self._asr_session is session_ref
            and self._ingress_token_matches(turn_token.ingress)
            and lifecycle.snapshot.turn_id == turn_token.turn_id
            and self._asr_endpointing_ready(lifecycle, detector, turn_token)
        )

    def _asr_endpointing_ready(
        self,
        lifecycle: VoiceInputLifecycleController,
        detector: DetectorRuntime | None,
        turn_token: VoiceTurnToken,
    ) -> bool:
        """Accept provider authority without manufacturing a SmartTurn lease."""

        if detector is None:
            return False
        if not _uses_smart_turn_endpointing(lifecycle.provider_policy):
            return True
        return detector.endpointing_ready(turn_token)

    async def _record_asr_dispatcher_wire_audio(
        self,
        turn_token: VoiceTurnToken,
        session_ref: Any,
        byte_count: int,
    ) -> None:
        return await _runtime_detector._record_asr_dispatcher_wire_audio(self, turn_token, session_ref, byte_count)

    async def _handle_asr_audio_dispatcher_failure(
        self,
        turn_token: VoiceTurnToken,
        error: BaseException,
    ) -> None:
        return await _runtime_detector._handle_asr_audio_dispatcher_failure(self, turn_token, error)

    async def _handle_asr_detector_dispatcher_failure(
        self,
        envelope: CoreDetectorEventEnvelope,
        error: BaseException,
    ) -> None:
        return await _runtime_detector._handle_asr_detector_dispatcher_failure(self, envelope, error)

    def _detector_envelope_is_current(
        self,
        envelope: CoreDetectorEventEnvelope,
    ) -> bool:
        return _runtime_detector._detector_envelope_is_current(self, envelope)

    async def _dispatch_asr_detector_event(
        self,
        envelope: CoreDetectorEventEnvelope,
    ) -> None:
        return await _runtime_detector._dispatch_asr_detector_event(self, envelope)

    async def _handle_detector_prewarm_event(
        self,
        event: DetectorPrewarmEvent,
        detector: DetectorRuntime,
        lifecycle: VoiceInputLifecycleController,
        epoch: int,
    ) -> None:
        return await _runtime_detector._handle_detector_prewarm_event(self, event, detector, lifecycle, epoch)

    async def _handle_transport_prewarm_event(
        self,
        event: DetectorTransportPrewarmEvent,
        detector: DetectorRuntime,
        lifecycle: VoiceInputLifecycleController,
        epoch: int,
    ) -> None:
        return await _runtime_detector._handle_transport_prewarm_event(self, event, detector, lifecycle, epoch)

    async def _ensure_continuous_provider_wake(
        self,
        lifecycle: VoiceInputLifecycleController,
        epoch: int,
    ) -> bool:
        return await _runtime_detector._ensure_continuous_provider_wake(self, lifecycle, epoch)

    def _prune_asr_untagged_delivery(
        self,
        lifecycle: Any,
        ingress_token: VoiceIngressToken,
    ) -> None:
        return _runtime_detector._prune_asr_untagged_delivery(self, lifecycle, ingress_token)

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
        return _runtime_detector._enqueue_segmented_audio(self, turn_token, session_ref, payload, sample_rate_hz=sample_rate_hz, ranges=ranges, activate_first=activate_first)

    def _activate_asr_audio_dispatcher(
        self,
        lifecycle: VoiceInputLifecycleController,
        turn_token: VoiceTurnToken,
        *,
        buffered_pcm16: bytes | None = None,
        buffered_spans: tuple[AudioSampleSpan, ...] = (),
    ) -> bool:
        return _runtime_detector._activate_asr_audio_dispatcher(self, lifecycle, turn_token, buffered_pcm16=buffered_pcm16, buffered_spans=buffered_spans)

    @staticmethod
    def _observe_provider_speaker_shadow(
        detector: DetectorRuntime,
        pcm16: bytes,
        *,
        sample_rate_hz: int,
    ) -> None:
        return _runtime_speaker._observe_provider_speaker_shadow(detector, pcm16, sample_rate_hz=sample_rate_hz)

    async def _ensure_smart_turn_ready(
        self,
        lifecycle: VoiceInputLifecycleController,
        epoch: int,
    ) -> bool:
        return await _runtime_detector._ensure_smart_turn_ready(self, lifecycle, epoch)

    async def _ensure_smart_turn_ready_for_identity(
        self,
        detector: DetectorRuntime,
        turn_token: VoiceTurnToken,
        identity: _AsrRuntimeIdentity,
        *,
        epoch: int,
    ) -> bool:
        return await _runtime_detector._ensure_smart_turn_ready_for_identity(self, detector, turn_token, identity, epoch=epoch)

    async def _handle_audio_ingress_backpressure(
        self,
        token: VoiceIngressToken,
        *,
        observed_state: VoiceLifecycleState | None = None,
    ) -> None:
        return await _runtime_detector._handle_audio_ingress_backpressure(self, token, observed_state=observed_state)

    async def start(
        self,
        *,
        route_key: str,
        resource_optimization_enabled: bool,
        user_language: str | None = None,
        provider_preference: str | None = None,
        speaker_shadow_factory: SpeakerShadowFactory | None = None,
        asr_config: AsrConfigRead | None = None,
    ) -> AsrStartResult:
        """Resolve and start one independent-ASR route.

        ``user_language`` is the caller's normalized language preference; the
        session factory maps it onto each provider's accepted hints and falls
        back to automatic detection when it is unknown or unsupported.
        ``provider_preference`` is the persisted independent-ASR provider
        choice; the resolver honors it only for user-selectable providers on
        Core routes that allow independent ASR. ``asr_config`` is the core
        config read the caller already decided on (whether the slot
        overrides the Core); the resolver reuses it instead of reading again.
        """

        self._ensure_asr_runtime_state()
        # A new start owns a new runtime generation. Any predecessor close task
        # still owns only the resources it already detached; future close calls
        # must target this start instead of re-awaiting that retired teardown.
        self._asr_runtime_close_task = None
        operation_generation = self._begin_asr_start_operation()
        self._asr_recovery_budget = RecoveryBudget()
        self._asr_recovery_failure_notice = None
        cleanup = self._detach_independent_asr(
            operation_generation=operation_generation,
        )
        if cleanup is not None:
            cleanup_task = self._schedule_owned_cleanup(
                cleanup,
                name="independent-asr-start-predecessor-close",
            )
            await asyncio.shield(cleanup_task)
        if not self._asr_start_operation_matches(operation_generation):
            return AsrStartResult(
                AsrStartStatus.FAILED,
                failure_code="ASR_START_STALE",
            )
        epoch = self._asr_session_epoch
        audio_generation = self._asr_audio_generation

        def operation_is_current() -> bool:
            return bool(
                self._asr_start_operation_matches(operation_generation)
                and epoch == self._asr_session_epoch
                and audio_generation == self._asr_audio_generation
            )

        def stale_result(provider: str | None = None) -> AsrStartResult:
            return AsrStartResult(
                AsrStartStatus.FAILED,
                provider=provider,
                failure_code="ASR_START_STALE",
                session_epoch=epoch,
            )

        self._asr_audio_bytes = 0
        self._voice_input_resource_optimization_enabled = bool(
            resource_optimization_enabled
        )
        core_type = str(route_key or "").strip().lower()
        preference = str(provider_preference or "").strip().lower()
        # "auto" (the default) means "follow the Core route": resolve exactly
        # as if no preference had been persisted.
        resolver_kwargs: dict[str, Any] = (
            {"provider_preference": preference}
            if preference and preference != "auto"
            else {}
        )
        if asr_config is not None:
            resolver_kwargs["asr_config"] = asr_config

        try:
            # The resolver reads core config synchronously from disk; keep
            # that blocking read off the event loop.
            admission_policy = resolve_admission_policy()
            selection = await asyncio.to_thread(
                _resolve_asr_selection,
                core_type,
                **resolver_kwargs,
            )
            selected_provider = getattr(selection, "provider_key", None)
            if not isinstance(selected_provider, str) or not selected_provider.strip():
                raise ValueError("invalid ASR provider selection")
            provider = selected_provider.strip().lower()
            endpointing_mode = getattr(selection, "endpointing_mode", None)
            if endpointing_mode not in {"manual", "provider"}:
                raise ValueError("invalid ASR endpointing selection")
            availability = getattr(
                selection,
                "availability",
                AsrProviderAvailability.IMPLEMENTED,
            )
            if availability is not AsrProviderAvailability.IMPLEMENTED:
                if not operation_is_current():
                    return stale_result(provider)
                failure_code = (
                    "ASR_INDEPENDENT_DEPENDENCY_MISSING"
                    if availability is AsrProviderAvailability.MISSING_DEPENDENCY
                    else "ASR_INDEPENDENT_UNAVAILABLE"
                )
                status_identity = self._capture_runtime_identity()
                delivered = await self._send_asr_status(
                    failure_code,
                    provider,
                    session_epoch=epoch,
                    expected_identity=status_identity,
                )
                if not delivered or not operation_is_current():
                    return stale_result(provider)
                return AsrStartResult(
                    AsrStartStatus.UNAVAILABLE,
                    provider=provider,
                    failure_code=failure_code,
                    session_epoch=epoch,
                )
            policy = resolve_provider_policy(provider, endpointing_mode)
        except asyncio.CancelledError:
            raise
        except Exception:
            # Configuration errors must not abort the already-started Core
            # session. Keep the microphone fail-closed and report only the
            # fixed status code/provider category.
            if not operation_is_current():
                return stale_result()
            self._asr_session = None
            self._asr_provider = None
            failure_code = "ASR_INDEPENDENT_FAILED"
            status_identity = self._capture_runtime_identity()
            delivered = await self._send_asr_status(
                failure_code,
                core_type or "unknown",
                session_epoch=epoch,
                expected_identity=status_identity,
            )
            if not delivered or not operation_is_current():
                return stale_result()
            return AsrStartResult(
                AsrStartStatus.FAILED,
                failure_code=failure_code,
                session_epoch=epoch,
            )

        # Provider selection is immutable for this session epoch. Expose the
        # selected provider during connect retries, then clear it only if the
        # startup attempt ultimately fails.
        if not operation_is_current():
            return stale_result(provider)
        self._asr_provider = provider

        def create_candidate(candidate_selection: Any) -> Any:
            """Create one startup candidate with callbacks bound to its identity."""

            candidate_provider = candidate_selection.provider_key
            candidate_endpointing = candidate_selection.endpointing_mode
            candidate_policy = resolve_provider_policy(
                candidate_provider,
                candidate_endpointing,
            )
            candidate_session = None

            def is_adopted_candidate() -> bool:
                return (
                    candidate_session is not None
                    and self._asr_session is candidate_session
                    and epoch == self._asr_session_epoch
                )

            async def on_final(text: str) -> None:
                if not is_adopted_candidate():
                    return
                await self._handle_independent_asr_final(
                    text, epoch, candidate_provider
                )

            async def on_error(message: str) -> None:
                if not is_adopted_candidate():
                    return
                await self._handle_independent_asr_error(
                    epoch,
                    candidate_provider,
                    failure_reason=_provider_failure_reason(message),
                    status_code=candidate_session.last_failure_code
                    or message.partition(":")[0],
                    failure_source=FailureSource.PROVIDER,
                )

            async def on_status(_message: str) -> None:
                # Provider status strings are intentionally not forwarded verbatim.
                return None

            async def on_activity(event: SpeechActivityEvent) -> None:
                if not is_adopted_candidate():
                    return
                await self._handle_independent_asr_activity(event, epoch)

            async def on_endpoint() -> None:
                if not is_adopted_candidate():
                    return
                await self._handle_independent_asr_endpoint(epoch)

            async def on_partial(text: str) -> None:
                if not is_adopted_candidate():
                    return
                await self._send_independent_asr_preview(text, epoch)

            candidate_session = _create_asr_session_from_selection(
                core_type,
                selection=candidate_selection,
                on_input_transcript=on_final,
                on_connection_error=on_error,
                on_status_message=on_status,
                on_speech_activity=on_activity,
                on_turn_endpointed=on_endpoint,
                external_endpointing_runtime=(
                    _uses_smart_turn_endpointing(candidate_policy)
                ),
                user_language=user_language,
            )
            _attach_partial_callback(candidate_session, on_partial)
            return candidate_session

        asr_session = None
        detector_ref: DetectorRuntime | None = None
        connect_started_at = time.monotonic()
        try:
            max_attempts = policy.connect_max_attempts
            for attempt in range(max_attempts):
                if not operation_is_current():
                    return stale_result(provider)
                asr_session = create_candidate(selection)
                try:
                    await asr_session.connect()
                    if not operation_is_current():
                        await self._close_asr_session(asr_session)
                        asr_session = None
                        return stale_result(provider)
                    break
                except asyncio.CancelledError:
                    try:
                        await asr_session.close()
                    except Exception:
                        pass
                    asr_session = None
                    raise
                except Exception:
                    failure_code = asr_session.last_failure_code
                    try:
                        await asr_session.close()
                    except Exception:
                        pass
                    asr_session = None
                    if not operation_is_current():
                        return stale_result(provider)
                    if failure_code is not None and classify_failure(
                        failure_code, source=FailureSource.CONNECT,
                    ) is not RecoveryDisposition.RETRY_CONNECT:
                        raise
                    if attempt + 1 >= max_attempts:
                        raise
                    backoff = min(
                        policy.connect_retry_cap_seconds,
                        policy.connect_retry_base_seconds * (2**attempt),
                    )
                    # Aggregate retry budget (Codex P1). Each attempt can burn
                    # _READY_TIMEOUT_SECONDS before ASR_CONNECT_TIMEOUT, and
                    # _start_session_activate awaits this whole loop before it
                    # sends session_started -- while the frontend cancels the
                    # start and fires end_session at
                    # _FRONTEND_START_DEADLINE_SECONDS. So on a sustained
                    # provider outage a second attempt could not finish in time
                    # no matter what: the frontend always tore the session down
                    # mid-retry, and the user saw a generic start timeout
                    # instead of the fail-closed ASR verdict this code exists to
                    # produce. Only start another attempt when its worst case
                    # still fits.
                    elapsed = time.monotonic() - connect_started_at
                    if (
                        elapsed + backoff + _READY_TIMEOUT_SECONDS
                        > _CONNECT_TOTAL_BUDGET_SECONDS
                    ):
                        logger.warning(
                            "[asr] connect retry budget exhausted after %.1fs "
                            "(provider=%s attempt=%d/%d); failing closed so the "
                            "verdict reaches the client before its start deadline",
                            elapsed,
                            provider,
                            attempt + 1,
                            max_attempts,
                        )
                        raise
                    await asyncio.sleep(backoff)
                    if not operation_is_current():
                        return stale_result(provider)
            if asr_session is None:
                raise RuntimeError("ASR_CONNECT_FAILED")
            if not operation_is_current():
                await self._close_asr_session(asr_session)
                return stale_result(provider)
            self._asr_session = asr_session
            self._asr_last_provider_wire_audio_ms = 0
            self._asr_provider = provider
            self._asr_lifecycle = VoiceInputLifecycleController(
                provider_policy=policy,
                shadow_mode=False,
                resource_optimization_enabled=(
                    self._voice_input_resource_optimization_enabled
                ),
            )
            self._asr_lifecycle.open(route_mode=VoiceRouteMode.INDEPENDENT)
            self._asr_lifecycle.metrics.connect_latency_ms = int(
                (time.monotonic() - connect_started_at) * 1_000
            )
            lifecycle_ref = self._asr_lifecycle

            async def on_detector_endpointing_failure() -> None:
                if not self._asr_runtime_refs_match(
                    epoch,
                    lifecycle_ref,
                    detector_ref,
                ):
                    return
                identity = self._capture_runtime_identity(
                    ingress_token=self._asr_current_ingress_token,
                )
                await self._handle_independent_asr_error(
                    epoch,
                    provider,
                    status_code="ASR_ENDPOINTING_FAILED",
                    expected_identity=identity,
                )

            async def on_detector_event(event) -> None:
                current_lifecycle_ref = self._asr_lifecycle
                if (
                    detector_ref is None
                    or current_lifecycle_ref is None
                    or epoch != self._asr_session_epoch
                ):
                    return
                accepted = self._asr_detector_dispatcher.submit_nowait(
                    CoreDetectorEventEnvelope(
                        event=event,
                        detector_ref=detector_ref,
                        lifecycle_ref=current_lifecycle_ref,
                        session_epoch=epoch,
                    )
                )
                if not accepted:
                    raise RuntimeError("ASR_DETECTOR_CONTROL_BACKPRESSURE")

            async with self._speaker_verifier_lock:
                current_factory = (
                    speaker_shadow_factory
                    if self._speaker_verifier_activation_generation is None
                    else self._speaker_verifier_factory
                )
                speaker_shadow = self._create_speaker_shadow(current_factory)
                try:
                    detector_ref = DetectorRuntime(
                        resource_optimization_enabled=(
                            self._voice_input_resource_optimization_enabled
                        ),
                        provider_policy=policy,
                        on_endpointing_failure=(
                            on_detector_endpointing_failure
                            if _uses_smart_turn_endpointing(policy)
                            else None
                        ),
                        on_event=on_detector_event,
                        speaker_shadow=speaker_shadow,
                        admission_enabled=admission_policy.enabled,
                        admission_config=admission_policy.config,
                        admission_shadow_config=admission_policy.shadow_config,
                    )
                except Exception:
                    await self._close_created_speaker_shadow(speaker_shadow)
                    raise
                self._asr_detector = detector_ref
            self._asr_session_factory = create_candidate
            self._asr_transport_selection = selection
            self._schedule_transport_warm_expiry(
                epoch,
                expected_state=VoiceLifecycleState.LOCAL_LISTEN,
            )
            start_identity = self._capture_runtime_identity()
            delivered = await self._send_asr_lifecycle_state(
                VoiceLifecycleState.LOCAL_LISTEN,
                provider=provider,
                session_epoch=epoch,
                expected_identity=start_identity,
            )
            if (
                not delivered
                or not operation_is_current()
                or not self._runtime_identity_matches(start_identity)
            ):
                return stale_result(provider)
            delivered = await self._send_asr_status(
                "ASR_INDEPENDENT_READY",
                provider,
                session_epoch=epoch,
                expected_identity=start_identity,
            )
            if (
                not delivered
                or not operation_is_current()
                or not self._runtime_identity_matches(start_identity)
            ):
                return stale_result(provider)
            delivered = await self._announce_provider_preparing(
                self._asr_session,
                provider,
                session_epoch=epoch,
                expected_identity=start_identity,
            )
            if (
                not delivered
                or not operation_is_current()
                or not self._runtime_identity_matches(start_identity)
            ):
                return stale_result(provider)
            return AsrStartResult(
                AsrStartStatus.READY,
                provider=provider,
                session_epoch=epoch,
            )
        except asyncio.CancelledError:
            if detector_ref is not None and self._asr_detector is detector_ref:
                self._asr_detector = None
                try:
                    await detector_ref.close()
                except Exception:
                    pass
            if asr_session is not None:
                await self._close_asr_session(asr_session)
            raise
        except Exception as exc:
            if detector_ref is not None and self._asr_detector is detector_ref:
                self._asr_detector = None
                try:
                    await detector_ref.close()
                except Exception:
                    pass
            if asr_session is not None:
                await self._close_asr_session(asr_session)
            if operation_is_current():
                self._asr_session = None
                self._asr_provider = None
                failure_code = (
                    "ASR_INDEPENDENT_PROVIDER_UNAVAILABLE"
                    if policy.connect_max_attempts > 1
                    else "ASR_INDEPENDENT_FAILED"
                )
                failure_identity = self._capture_runtime_identity()
                delivered = await self._send_asr_status(
                    failure_code,
                    provider,
                    session_epoch=epoch,
                    expected_identity=failure_identity,
                    # A provider that failed while connecting (e.g. its local
                    # model could not load) says why in the error it raised.
                    reason=_provider_failure_reason(str(exc)),
                )
                if not delivered or not operation_is_current():
                    return stale_result(provider)
                return AsrStartResult(
                    AsrStartStatus.UNAVAILABLE
                    if policy.connect_max_attempts > 1
                    else AsrStartStatus.FAILED,
                    provider=provider,
                    failure_code=failure_code,
                    session_epoch=epoch,
                )
            return stale_result(provider)

    def _create_speaker_shadow(
        self,
        factory: SpeakerShadowFactory | None,
    ) -> SpeakerShadowObserver | None:
        return _runtime_speaker._create_speaker_shadow(self, factory)

    @staticmethod
    async def _close_created_speaker_shadow(
        shadow: SpeakerShadowObserver | None,
    ) -> None:
        return await _runtime_speaker._close_created_speaker_shadow(shadow)

    async def _reject_speaker_candidate(
        self,
        shadow_candidate: SpeakerShadowCandidateKey,
        *,
        activation_generation: str,
    ) -> CandidateRejectionOutcome:
        return await _runtime_speaker._reject_speaker_candidate(self, shadow_candidate, activation_generation=activation_generation)

    def _schedule_candidate_rejection_watchdog(
        self,
        suppression: _CandidateRejectionSuppression,
    ) -> None:
        return _runtime_speaker._schedule_candidate_rejection_watchdog(self, suppression)

    async def _complete_candidate_rejection(
        self,
        suppression: _CandidateRejectionSuppression,
    ) -> bool:
        return await _runtime_speaker._complete_candidate_rejection(self, suppression)

    def _reset_asr_turn_state(self) -> VoiceTurnToken | None:
        return _runtime_turns._reset_asr_turn_state(self)

    def _settle_discarded_prepared_turn(
        self,
        turn_token: VoiceTurnToken | None,
    ) -> None:
        return _runtime_turns._settle_discarded_prepared_turn(self, turn_token)

    async def _notify_asr_turn_abandoned(
        self,
        turn_token: VoiceTurnToken,
    ) -> None:
        return await _runtime_turns._notify_asr_turn_abandoned(self, turn_token)

    async def _close_independent_asr(
        self,
        *,
        operation_generation: int | None = None,
    ) -> None:
        """Invalidate callbacks first, then release the detached provider session."""

        cleanup = self._detach_independent_asr(
            operation_generation=operation_generation,
        )
        if cleanup is not None:
            await cleanup

    def _detach_independent_asr(
        self,
        *,
        operation_generation: int | None = None,
    ) -> Awaitable[None] | None:
        """Synchronously seize one generation and return its owned cleanup."""

        self._ensure_asr_runtime_state()
        if operation_generation is None:
            operation_generation = self._begin_asr_start_operation()
        elif not self._asr_start_operation_matches(operation_generation):
            return None
        self._advance_asr_session_epoch()
        self._asr_audio_generation += 1
        transcript_dispatcher = self._asr_transcript_dispatcher
        detector_dispatcher = self._asr_detector_dispatcher
        audio_dispatcher = self._asr_audio_dispatcher
        transcript_dispatcher.invalidate_all()
        detector_dispatcher.invalidate_all()
        audio_dispatcher.abort()
        self._asr_transcript_dispatcher = TranscriptDispatcher(
            self._dispatch_asr_transcript_envelope,
        )
        self._asr_detector_dispatcher = AsrDetectorDispatcher(
            self._dispatch_asr_detector_event,
            on_failure=self._handle_asr_detector_dispatcher_failure,
        )
        self._asr_audio_dispatcher = AsrAudioDispatcher(
            validator=self._asr_audio_command_is_valid,
            on_wire_audio=self._record_asr_dispatcher_wire_audio,
            on_failure=self._handle_asr_audio_dispatcher_failure,
        )
        asr_session, self._asr_session = self._asr_session, None
        lifecycle, self._asr_lifecycle = self._asr_lifecycle, None
        detector, self._asr_detector = self._asr_detector, None
        lease, self._asr_smart_turn_lease = self._asr_smart_turn_lease, None
        detached_tasks: list[asyncio.Task[Any]] = []
        for task_name in (
            "_asr_transport_task",
            "_asr_warm_expiry_task",
            "_asr_final_watchdog_task",
            "_asr_warmup_watch_task",
        ):
            task = getattr(self, task_name, None)
            setattr(self, task_name, None)
            if task is not None and task is not asyncio.current_task():
                task.cancel()
                detached_tasks.append(task)
        close_tasks = tuple(self._asr_close_tasks)
        self._asr_close_tasks = set()
        rejection_tasks = tuple(
            task
            for task in self._asr_rejection_tasks
            if task is not asyncio.current_task()
        )
        self._asr_rejection_tasks = set()
        for task in rejection_tasks:
            task.cancel()
        self._asr_provider = None
        if lifecycle is not None:
            lifecycle.stop()
        self._settle_discarded_prepared_turn(self._reset_asr_turn_state())
        self._asr_session_factory = None
        self._asr_transport_selection = None

        async def finish_detached_cleanup() -> None:
            if detector is not None:
                try:
                    await detector.close()
                except Exception:
                    logger.warning(
                        "[%s] detector close failed during ASR close",
                        self.display_name,
                    )
            if lease is not None:
                try:
                    await lease.release()
                except Exception:
                    logger.warning(
                        "[%s] SmartTurn lease release failed during ASR close",
                        self.display_name,
                    )
            if asr_session is not None:
                try:
                    await asr_session.close()
                except Exception:
                    logger.warning(
                        "[%s] independent ASR close failed",
                        self.display_name,
                    )
            wait_tasks = (*detached_tasks, *close_tasks, *rejection_tasks)
            if wait_tasks:
                await asyncio.gather(*wait_tasks, return_exceptions=True)
            await detector_dispatcher.close()
            await audio_dispatcher.close()
            transcript_dispatcher.invalidate_all()

        return finish_detached_cleanup()

    def _notify_prefix_capacity(self) -> None:
        return _runtime_detector._notify_prefix_capacity(self)

    def _protected_delivery_failure_code(self) -> str:
        return _runtime_detector._protected_delivery_failure_code(self)

    def invalidate_protected_prefix(
        self, prefix: PreserveUnsentPrefix, *, stop: bool = True,
    ) -> bool:
        """Synchronously fence a revoked batch before asynchronous transport close."""
        return _runtime_detector.invalidate_protected_prefix(self, prefix, stop=stop)

    async def _wait_for_prefix_capacity(
        self, lifecycle: VoiceInputLifecycleController,
        ingress_token: VoiceIngressToken, byte_count: int,
    ) -> bool:
        return await _runtime_detector._wait_for_prefix_capacity(self, lifecycle, ingress_token, byte_count)

    async def discontinue_input(
        self, *, ingress_token: VoiceIngressToken, deadline: float,
    ) -> None:
        """Apply an explicit input hole/end without fabricating VAD silence.

        Manual endpointing can seal the accepted prefix and keep its final.
        Provider-VAD routes must supply a real boundary capability before they
        can support this operation; their no-op activity hint is insufficient.
        The Core writer serializes this operation with subsequent input.
        """
        return await _runtime_detector.discontinue_input(self, ingress_token=ingress_token, deadline=deadline)

    async def wait_input_settled(self, *, ingress_token: VoiceIngressToken, deadline: float) -> None:
        """Join an explicitly ended input's final before its lease is revoked."""
        return await _runtime_detector.wait_input_settled(self, ingress_token=ingress_token, deadline=deadline)

    async def submit(
        self,
        frame: ProcessedVoiceFrame,
        *,
        ingress_token: VoiceIngressToken,
        preserve_prefix: PreserveUnsentPrefix | None = None,
    ) -> AsrSubmitResult:
        """Submit one normalized frame to the independent-ASR hard route."""

        self._ensure_asr_runtime_state()
        if self._asr_lifecycle is None:
            return AsrSubmitResult(AsrSubmitStatus.UNAVAILABLE)
        if not self._ingress_token_matches(ingress_token):
            return AsrSubmitResult(AsrSubmitStatus.STALE)
        self._asr_current_ingress_token = ingress_token
        recovery = self._asr_recovery
        if recovery is not None and (recovery.failed or not recovery.input_ready.is_set()):
            recovery_result = await self._observe_recovery_input(recovery, frame, ingress_token)
            return AsrSubmitResult(recovery_result.status, recovery_result.delivery_stage)
        lifecycle = self._asr_lifecycle
        identity = self._capture_runtime_identity(ingress_token=ingress_token)
        if preserve_prefix is not None:
            if preserve_prefix.ingress != ingress_token:
                return AsrSubmitResult(AsrSubmitStatus.STALE)
            owned = getattr(self, "_asr_protected_prefix", None)
            if (owned is not None and owned.ingress == ingress_token
                    and owned != preserve_prefix and lifecycle.prefix_protected
                    and lifecycle.pending_connect_bytes):
                return AsrSubmitResult(AsrSubmitStatus.STALE)
            if owned != preserve_prefix:
                try:
                    lifecycle.protect_unsent_prefix()
                except RuntimeError as exc:
                    if str(exc) != "ASR_PROTECTED_PREFIX_OVERFLOW":
                        raise
                    await self._handle_independent_asr_error(
                        identity.session_epoch, identity.provider or "unknown",
                        status_code=self._protected_delivery_failure_code(),
                        expected_identity=identity,
                    )
                    return AsrSubmitResult(AsrSubmitStatus.UNAVAILABLE)
            self._asr_protected_prefix = preserve_prefix
        if lifecycle.prefix_protected and not await self._wait_for_prefix_capacity(
            lifecycle, ingress_token, len(frame.pcm16),
        ):
            if (self._asr_lifecycle is not lifecycle
                    or not self._ingress_token_matches(ingress_token)
                    or lifecycle.snapshot.route_mode is VoiceRouteMode.BLOCKED):
                return AsrSubmitResult(AsrSubmitStatus.STALE)
            await self._handle_independent_asr_error(
                self._asr_session_epoch, self._asr_provider or "unknown",
                status_code=self._protected_delivery_failure_code(),
                expected_identity=self._capture_runtime_identity(ingress_token=ingress_token),
            )
            return AsrSubmitResult(AsrSubmitStatus.UNAVAILABLE)
        if not self._runtime_identity_matches(identity):
            refreshed = self._refresh_connect_adopted_identity(identity)
            if refreshed is None:
                return AsrSubmitResult(AsrSubmitStatus.STALE)
            identity = refreshed

        pcm16 = frame.pcm16
        sample_rate_hz = frame.sample_rate_hz
        speech_probability = frame.speech_probability
        rnnoise_available = frame.rnnoise_available
        rnnoise_evidence = frame.rnnoise_evidence
        deferred_pause_revision: int | None = None
        submit_cancelled = False
        pause_audio_session = None
        inflight_entry: tuple[VoiceIngressToken, int] | None = None

        try:
            lifecycle = identity.lifecycle
            detector = identity.detector
            admission_enabled = bool(getattr(detector, "admission_enabled", False))
            source_start = source_end = None
            committed_before_detection = None
            if admission_enabled or frame.delivery is not None or self._asr_input_delivery.enabled:
                if self._asr_sample_ingress != ingress_token:
                    self._asr_sample_ingress = ingress_token
                    self._asr_input_sample_end = 0
                    self._asr_committed_sample_end = 0
                    self._asr_input_delivery = InputAudioDeliveryLedger()
                    self._asr_inflight_sample_starts = []
                    lifecycle.set_audio_discard_observer(self._asr_input_delivery.discard)
                if (frame.delivery is not None and not self._asr_input_delivery.enabled
                        and not lifecycle.begin_delivery_mapping()):
                    # No tagged PCM has been accepted. Keep a promised old
                    # prefix and its turn owner rather than silently dropping
                    # it or uploading it under another frame's delivery tag.
                    return AsrSubmitResult(AsrSubmitStatus.UNAVAILABLE)
                source_start = self._asr_input_sample_end
                source_end = source_start + len(pcm16) // 2
                self._asr_input_sample_end = source_end
                if frame.delivery is not None:
                    self._asr_input_delivery.register(source_start, source_end, frame.delivery)
                    lifecycle.set_audio_discard_observer(self._asr_input_delivery.discard)
                elif self._asr_input_delivery.enabled:
                    self._asr_input_delivery.register_untagged(source_start, source_end)
                inflight_entry = (ingress_token, source_start)
                self._asr_inflight_sample_starts.append(inflight_entry)
            buffered_before_detection = False
            buffered_for_activation = bool(
                admission_enabled
                and self._asr_pending_activation_turn == self._capture_turn_token(lifecycle)
            )
            pending_only = bool(admission_enabled and lifecycle.has_pending_turn and (
                self._asr_overlap_completed_turns > 0
                or self._capture_turn_token(lifecycle) in self._asr_previously_sent_turns
            ))
            if buffered_for_activation:
                buffered = lifecycle.buffer_active_start_audio(pcm16, start_sample=source_start)
                if buffered.disposition is AudioDisposition.BLOCK:
                    self._log_candidate_audio_failure(lifecycle, source_start, source_end)
                    await self._handle_independent_asr_error(
                        identity.session_epoch, identity.provider or "unknown",
                        status_code="ASR_INGRESS_BACKPRESSURE", expected_identity=identity,
                    )
                    return AsrSubmitResult(AsrSubmitStatus.UNAVAILABLE)
                buffered_before_detection = True
            elif admission_enabled and (lifecycle.snapshot.state is not VoiceLifecycleState.ACTIVE or pending_only):
                buffered = lifecycle.buffer_admission_audio(
                    pcm16, start_sample=source_start, through_sample=source_end,
                    confirmed=self._asr_pending_speech_confirmed,
                    pending_only=pending_only,
                )
                if buffered.disposition is AudioDisposition.BLOCK:
                    self._log_candidate_audio_failure(lifecycle, source_start, source_end)
                    await self._handle_audio_ingress_backpressure(
                        ingress_token, observed_state=lifecycle.snapshot.state,
                    )
                    return AsrSubmitResult(AsrSubmitStatus.UNAVAILABLE)
                buffered_before_detection = True

            # A confirmed streaming turn owns this complete block before model
            # inference yields. An endpoint arriving during inference can then
            # seal a precise queue boundary without losing or replaying PCM.
            if (admission_enabled and not buffered_before_detection
                    and not _uses_smart_turn_endpointing(lifecycle.provider_policy)
                    and self._asr_turn_prepared
                    and self._asr_session is not None
                    and getattr(self._asr_session, "is_ready", True)):
                turn = self._capture_turn_token(lifecycle)
                decision = lifecycle.accept_audio(
                    pcm16, sample_rate_hz=sample_rate_hz, start_sample=source_start,
                )
                payload = decision.pre_roll if decision.disposition is AudioDisposition.FORWARD_WITH_PRE_ROLL else pcm16
                if (decision.disposition not in {AudioDisposition.FORWARD, AudioDisposition.FORWARD_WITH_PRE_ROLL}
                        or not self._activate_asr_audio_dispatcher(lifecycle, turn)):
                    await self._handle_independent_asr_error(
                        identity.session_epoch, identity.provider or "unknown",
                        status_code="ASR_AUDIO_ORDERING_FAILED", expected_identity=identity,
                    )
                    return AsrSubmitResult(AsrSubmitStatus.UNAVAILABLE)
                if not self._enqueue_segmented_audio(
                    turn,
                    self._asr_session,
                    payload,
                    sample_rate_hz=sample_rate_hz,
                    ranges=(
                        decision.audio_spans
                        if decision.disposition is AudioDisposition.FORWARD_WITH_PRE_ROLL
                        else (AudioSampleSpan(source_start, len(payload) // 2),)
                    ),
                    activate_first=False,
                ):
                    await self._handle_independent_asr_error(
                        identity.session_epoch, identity.provider or "unknown",
                        status_code="ASR_AUDIO_ORDERING_FAILED", expected_identity=identity,
                    )
                    return AsrSubmitResult(AsrSubmitStatus.UNAVAILABLE)
                self._asr_committed_sample_end = source_end
                committed_before_detection = turn
                self._observe_provider_speaker_shadow(detector, payload, sample_rate_hz=sample_rate_hz)

            def ingress_is_current() -> bool:
                nonlocal identity
                if self._runtime_identity_matches(identity):
                    return True
                refreshed = self._refresh_connect_adopted_identity(identity)
                if refreshed is None:
                    return False
                identity = refreshed
                return True

            if lifecycle is not None and detector is not None:
                submit_audio = getattr(detector, "submit_audio", None)
                uses_smart_turn = _uses_smart_turn_endpointing(lifecycle.provider_policy)
                if uses_smart_turn and callable(submit_audio):
                    wait_capacity = getattr(detector, "wait_audio_capacity", None)
                    if callable(wait_capacity) and (
                        preserve_prefix is not None or lifecycle.prefix_protected
                    ):
                        deadline = self.transport_connect_deadline
                        if deadline is None:
                            deadline = time.monotonic() + _READY_TIMEOUT_SECONDS
                        has_capacity = await wait_capacity(
                            pcm16,
                            sample_rate_hz=sample_rate_hz,
                            deadline=deadline,
                            ingress_token=ingress_token,
                        )
                        if not ingress_is_current():
                            return AsrSubmitResult(AsrSubmitStatus.STALE)
                        if not has_capacity:
                            await self._handle_independent_asr_error(
                                identity.session_epoch, identity.provider or "unknown",
                                status_code=self._protected_delivery_failure_code(),
                                expected_identity=identity,
                            )
                            return AsrSubmitResult(AsrSubmitStatus.UNAVAILABLE)
                    detector_submit_started_at = time.perf_counter()
                    submitted = await submit_audio(
                        pcm16,
                        **({"source_end_sample": source_end} if admission_enabled else {}),
                        ingress_token=ingress_token,
                        sample_rate_hz=sample_rate_hz,
                        speech_probability=speech_probability,
                        rnnoise_available=bool(rnnoise_available),
                        rnnoise_evidence=rnnoise_evidence,
                        allow_baseline_update=(
                            lifecycle.snapshot.state
                            in {
                                VoiceLifecycleState.LOCAL_LISTEN,
                                VoiceLifecycleState.WARM_IDLE,
                            }
                        ),
                    )
                    if not ingress_is_current():
                        return AsrSubmitResult(AsrSubmitStatus.STALE)
                    lifecycle.metrics.detector_submit_latency_ms = int(
                        (time.perf_counter() - detector_submit_started_at) * 1_000
                    )
                    lifecycle.metrics.detector_queue_audio_ms = detector.queued_audio_ms
                    lifecycle.metrics.detector_queue_high_water_ms = max(
                        lifecycle.metrics.detector_queue_high_water_ms,
                        detector.queued_audio_ms,
                    )
                    lifecycle.metrics.smart_turn_inference_ms = (
                        detector.smart_turn_evaluation_ms
                    )
                    lifecycle.metrics.smart_turn_stale_result_count = (
                        detector.smart_turn_stale_result_count
                    )
                    lifecycle.metrics.smart_turn_coalesced_evaluation_count = (
                        detector.smart_turn_coalesced_evaluation_count
                    )
                    if (submitted.status is DetectorSubmitStatus.SKIPPED_QUIET
                            and not lifecycle.prefix_protected):
                        return AsrSubmitResult(AsrSubmitStatus.ACCEPTED)
                    if submitted.status is DetectorSubmitStatus.BACKPRESSURE:
                        lifecycle.metrics.detector_overflow_count += 1
                        if preserve_prefix is not None or lifecycle.prefix_protected:
                            failed_prefix = getattr(self, "_asr_protected_prefix", None)
                            await self._handle_independent_asr_error(
                                identity.session_epoch,
                                identity.provider or "unknown",
                                status_code=self._protected_delivery_failure_code(),
                                expected_identity=identity,
                            )
                            if getattr(self, "_asr_protected_prefix", None) is failed_prefix:
                                self._asr_protected_prefix = None
                            return AsrSubmitResult(AsrSubmitStatus.UNAVAILABLE)
                        await self._handle_audio_ingress_backpressure(
                            ingress_token,
                            observed_state=lifecycle.snapshot.state,
                        )
                        return AsrSubmitResult(AsrSubmitStatus.ACCEPTED)
                    if (
                        submitted.status
                        in {DetectorSubmitStatus.CLOSED, DetectorSubmitStatus.FAILED}
                        or not submitted.endpointing_available
                    ):
                        await self._handle_independent_asr_error(
                            identity.session_epoch,
                            identity.provider or "unknown",
                            status_code="ASR_ENDPOINTING_FAILED",
                            expected_identity=identity,
                        )
                        return AsrSubmitResult(AsrSubmitStatus.UNAVAILABLE)
                    if not submitted.throttle_available:
                        if admission_enabled:
                            await self._handle_independent_asr_error(
                                identity.session_epoch, identity.provider or "unknown",
                                status_code="ASR_ENDPOINTING_FAILED", expected_identity=identity,
                            )
                            return AsrSubmitResult(AsrSubmitStatus.UNAVAILABLE)
                        lifecycle.enable_independent_asr_fail_open()
                        if (
                            not submitted.control_event_emitted
                            and submitted.identity is not None
                            and submitted.candidate is not None
                        ):
                            accepted = self._asr_detector_dispatcher.submit_nowait(
                                CoreDetectorEventEnvelope(
                                    event=DetectorPrewarmEvent(
                                        ingress=submitted.identity,
                                        candidate=submitted.candidate,
                                        kind="continuous",
                                    ),
                                    detector_ref=detector,
                                    lifecycle_ref=lifecycle,
                                    session_epoch=identity.session_epoch,
                                )
                            )
                            if not accepted:
                                await self._handle_independent_asr_error(
                                    identity.session_epoch,
                                    identity.provider or "unknown",
                                    status_code="ASR_ENDPOINTING_FAILED",
                                    expected_identity=identity,
                                )
                                return AsrSubmitResult(AsrSubmitStatus.UNAVAILABLE)
                else:
                    detector_result = await detector.feed(
                        pcm16,
                        **({"source_end_sample": source_end} if admission_enabled else {}),
                        speech_probability=speech_probability,
                        rnnoise_available=rnnoise_available,
                        rnnoise_evidence=rnnoise_evidence,
                        ingress_token=ingress_token,
                        allow_baseline_update=(
                            lifecycle.snapshot.state
                            in {
                                VoiceLifecycleState.LOCAL_LISTEN,
                                VoiceLifecycleState.WARM_IDLE,
                            }
                        ),
                    )
                    if not ingress_is_current():
                        return AsrSubmitResult(AsrSubmitStatus.STALE)
                    if committed_before_detection is not None and (
                        lifecycle.snapshot.state is not VoiceLifecycleState.ACTIVE
                        or self._capture_turn_token(lifecycle) != committed_before_detection
                    ):
                        # This result describes the sealed owner's PCM. It must
                        # not prepare a successor after that owner's final.
                        return AsrSubmitResult(AsrSubmitStatus.ACCEPTED)
                    if not detector_result.endpointing_available:
                        await self._handle_independent_asr_error(
                            identity.session_epoch,
                            identity.provider or "unknown",
                            status_code="ASR_ENDPOINTING_FAILED",
                            expected_identity=identity,
                        )
                        return AsrSubmitResult(AsrSubmitStatus.UNAVAILABLE)
                    if (detector_result.throttle_action is ThrottleAction.SKIP_IDLE_PCM
                            and not lifecycle.prefix_protected):
                        return AsrSubmitResult(AsrSubmitStatus.ACCEPTED)
                    if not detector_result.throttle_available:
                        if admission_enabled:
                            await self._handle_independent_asr_error(
                                identity.session_epoch, identity.provider or "unknown",
                                status_code="ASR_ENDPOINTING_FAILED", expected_identity=identity,
                            )
                            return AsrSubmitResult(AsrSubmitStatus.UNAVAILABLE)
                        lifecycle.enable_independent_asr_fail_open()
                    else:
                        records = (
                            ((record.activity, record.evidence, record.audio_start_sample)
                             for record in detector_result.admission_records)
                            if admission_enabled else
                            ((event, None, None) for event in detector_result.events)
                        )
                        for event, evidence, start_sample in (() if buffered_for_activation else records):
                            defer_hint = (
                                event is SpeechActivityEvent.CANDIDATE_PAUSE
                                and lifecycle.provider_policy.observes_local_activity
                            )
                            pause_revision = (
                                self._asr_audio_dispatcher.pause_hint_revision
                                if defer_hint else None
                            )
                            await self._handle_independent_asr_activity(
                                event,
                                identity.session_epoch,
                                evidence=evidence,
                                audio_start_sample=start_sample,
                                audio_already_sent=committed_before_detection is not None,
                                forward_local_hint=not defer_hint,
                                wait_for_local_hint=False,
                            )
                            if defer_hint:
                                deferred_pause_revision = pause_revision
                            elif event in {
                                SpeechActivityEvent.SPEECH_STARTED,
                                SpeechActivityEvent.SPEECH_RESUMED,
                            }:
                                deferred_pause_revision = None
                            if not ingress_is_current():
                                return AsrSubmitResult(AsrSubmitStatus.STALE)
                    if not admission_enabled and (
                        not detector_result.throttle_available
                        or not self._voice_input_resource_optimization_enabled
                    ) and not await self._ensure_continuous_provider_wake(
                        lifecycle,
                        identity.session_epoch,
                    ):
                        if not ingress_is_current():
                            return AsrSubmitResult(AsrSubmitStatus.STALE)
                        return AsrSubmitResult(AsrSubmitStatus.UNAVAILABLE)
            if lifecycle is not None and not ingress_is_current():
                return AsrSubmitResult(AsrSubmitStatus.STALE)
            if buffered_for_activation:
                return AsrSubmitResult(AsrSubmitStatus.ACCEPTED)
            if committed_before_detection is not None:
                return AsrSubmitResult(AsrSubmitStatus.ACCEPTED)
            if buffered_before_detection:
                if pending_only:
                    return AsrSubmitResult(AsrSubmitStatus.ACCEPTED)
                if lifecycle.snapshot.state is VoiceLifecycleState.ACTIVE:
                    token = self._capture_turn_token(lifecycle)
                    if not self._activate_asr_audio_dispatcher(lifecycle, token):
                        await self._handle_independent_asr_error(
                            identity.session_epoch, identity.provider or "unknown",
                            status_code="ASR_AUDIO_ORDERING_FAILED", expected_identity=identity,
                        )
                        return AsrSubmitResult(AsrSubmitStatus.UNAVAILABLE)
                elif lifecycle.snapshot.state is VoiceLifecycleState.PREWARMING:
                    self._ensure_transport_restart_task()
                return AsrSubmitResult(AsrSubmitStatus.ACCEPTED)
            suppression = self._asr_candidate_rejection
            if (
                suppression is not None
                and identity.session_epoch == suppression.request.session_epoch
                and identity.audio_generation
                == suppression.request.audio_generation
                and identity.lifecycle is suppression.lifecycle
                and identity.detector is suppression.detector
            ):
                return AsrSubmitResult(AsrSubmitStatus.ACCEPTED)
            if (lifecycle is not None and self._asr_pending_speech_confirmed
                    and lifecycle.snapshot.state in {
                        VoiceLifecycleState.PREWARMING, VoiceLifecycleState.BACKOFF,
                    }):
                lifecycle.protect_unsent_prefix()
            if lifecycle is not None and lifecycle.prefix_protected:
                if not await self._wait_for_prefix_capacity(
                    lifecycle, ingress_token, len(pcm16),
                ):
                    if (self._asr_lifecycle is not lifecycle
                            or not self._ingress_token_matches(ingress_token)
                            or lifecycle.snapshot.route_mode is VoiceRouteMode.BLOCKED):
                        return AsrSubmitResult(AsrSubmitStatus.STALE)
                    await self._handle_independent_asr_error(
                        identity.session_epoch, identity.provider or "unknown",
                        status_code=self._protected_delivery_failure_code(),
                        expected_identity=self._capture_runtime_identity(ingress_token=ingress_token),
                    )
                    return AsrSubmitResult(AsrSubmitStatus.UNAVAILABLE)
                # Connection adoption is allowed during capacity waiting; the
                # detector result belongs to ingress, never resubmit that frame.
                if not ingress_is_current():
                    return AsrSubmitResult(AsrSubmitStatus.STALE)
            decision = (
                lifecycle.accept_audio(pcm16, sample_rate_hz=sample_rate_hz, start_sample=source_start)
                if lifecycle is not None
                else None
            )
            if decision is not None and decision.disposition is AudioDisposition.BLOCK:
                if decision.backpressure:
                    await self._handle_audio_ingress_backpressure(
                        ingress_token,
                        observed_state=lifecycle.snapshot.state,
                    )
                return AsrSubmitResult(AsrSubmitStatus.UNAVAILABLE)
            if decision is not None and decision.disposition in {
                AudioDisposition.BUFFER,
                AudioDisposition.SUPPRESS,
            }:
                if (
                    lifecycle is not None
                    and lifecycle.snapshot.state
                    in {
                        VoiceLifecycleState.PREWARMING,
                        VoiceLifecycleState.BACKOFF,
                    }
                    and (
                        self._asr_session is None
                        or not getattr(self._asr_session, "is_ready", True)
                    )
                ):
                    self._ensure_transport_restart_task()
                return AsrSubmitResult(AsrSubmitStatus.ACCEPTED)
            if lifecycle is None or detector is None:
                await self._handle_independent_asr_error(
                    identity.session_epoch,
                    identity.provider or "unknown",
                    status_code="ASR_BLOCKED_ENDPOINTING",
                    expected_identity=identity,
                )
                return AsrSubmitResult(AsrSubmitStatus.UNAVAILABLE)
            turn_token = self._capture_turn_token(lifecycle)
            if (
                lifecycle.snapshot.state is not VoiceLifecycleState.ACTIVE
                or not self._asr_endpointing_ready(lifecycle, detector, turn_token)
            ):
                await self._handle_independent_asr_error(
                    identity.session_epoch,
                    identity.provider or "unknown",
                    status_code="ASR_BLOCKED_ENDPOINTING",
                    expected_identity=identity,
                )
                return AsrSubmitResult(AsrSubmitStatus.UNAVAILABLE)
            asr_session = self._asr_session
            if asr_session is None or not getattr(asr_session, "is_ready", True):
                if preserve_prefix is not None or lifecycle.prefix_protected:
                    # ACTIVE audio was neither buffered nor enqueued. A restart
                    # cannot acknowledge this frame, and earlier writes may be
                    # uncertain. End protected delivery through the existing
                    # fenced failure path instead of silently dropping its tail.
                    failure_task = self._schedule_owned_cleanup(
                        self._handle_independent_asr_error(
                            identity.session_epoch, identity.provider or "unknown",
                            status_code=self._protected_delivery_failure_code(),
                            expected_identity=identity,
                        ),
                        name="asr-protected-not-ready-failure",
                    )
                    # The callback revokes activation and cancels this writer;
                    # it must still finish status delivery and resource cleanup.
                    await asyncio.shield(failure_task)
                    return AsrSubmitResult(AsrSubmitStatus.UNAVAILABLE)
                self._ensure_transport_restart_task()
                return AsrSubmitResult(AsrSubmitStatus.ACCEPTED)
            protect_delivery = getattr(asr_session, "protect_audio_delivery", None)
            if preserve_prefix is not None and callable(protect_delivery):
                protect_delivery()
            payload = (
                decision.pre_roll
                if decision is not None
                and decision.disposition is AudioDisposition.FORWARD_WITH_PRE_ROLL
                else pcm16
            )
            if not payload:
                return AsrSubmitResult(AsrSubmitStatus.ACCEPTED)
            if not ingress_is_current():
                return AsrSubmitResult(AsrSubmitStatus.STALE)
            if self._asr_audio_dispatcher.active_turn != turn_token:
                if not self._activate_asr_audio_dispatcher(lifecycle, turn_token):
                    await self._handle_independent_asr_error(
                        identity.session_epoch,
                        identity.provider or "unknown",
                        status_code="ASR_AUDIO_ORDERING_FAILED",
                        expected_identity=identity,
                    )
                    return AsrSubmitResult(AsrSubmitStatus.UNAVAILABLE)
            if not self._enqueue_segmented_audio(
                turn_token,
                asr_session,
                payload,
                sample_rate_hz=sample_rate_hz,
                ranges=(
                    decision.audio_spans
                    if decision.disposition is AudioDisposition.FORWARD_WITH_PRE_ROLL
                    else (AudioSampleSpan(source_start, len(payload) // 2),)
                ),
                activate_first=False,
            ):
                await self._handle_independent_asr_error(
                    identity.session_epoch,
                    identity.provider or "unknown",
                    status_code="ASR_AUDIO_ORDERING_FAILED",
                    expected_identity=identity,
                )
                return AsrSubmitResult(AsrSubmitStatus.UNAVAILABLE)
            self._observe_provider_speaker_shadow(
                detector,
                payload,
                sample_rate_hz=sample_rate_hz,
            )
            pause_audio_session = asr_session
            if admission_enabled:
                self._asr_committed_sample_end = max(self._asr_committed_sample_end, source_end)
        except asyncio.CancelledError:
            submit_cancelled = True
            raise
        except Exception as exc:
            if not self._runtime_identity_matches(identity):
                return AsrSubmitResult(AsrSubmitStatus.STALE)
            self._asr_received_audio = True
            status_code = (
                "ASR_STREAM_BACKPRESSURE"
                if str(exc).startswith("ASR_STREAM_BACKPRESSURE:")
                else "ASR_INDEPENDENT_STREAM_FAILED"
            )
            if (
                status_code == "ASR_STREAM_BACKPRESSURE"
                and identity.lifecycle is not None
            ):
                identity.lifecycle.metrics.queue_backpressure_count += 1
            await self._handle_independent_asr_error(
                identity.session_epoch,
                identity.provider or "unknown",
                status_code=status_code,
                expected_identity=identity,
            )
            return AsrSubmitResult(AsrSubmitStatus.UNAVAILABLE)
        finally:
            if inflight_entry is not None:
                try:
                    self._asr_inflight_sample_starts.remove(inflight_entry)
                except ValueError:
                    pass
                self._prune_asr_untagged_delivery(identity.lifecycle, ingress_token)
            if (
                deferred_pause_revision is not None and not submit_cancelled
                and pause_audio_session is not None
                and self._asr_session is pause_audio_session
                and self._asr_audio_dispatcher.pause_hint_revision == deferred_pause_revision
                and self._ingress_token_matches(ingress_token)
                and self._asr_lifecycle is identity.lifecycle
                and self._asr_session_epoch == identity.session_epoch
            ):
                await self._forward_provider_local_activity(
                    SpeechActivityEvent.CANDIDATE_PAUSE, identity.session_epoch,
                    wait_for_delivery=False,
                )

        return AsrSubmitResult(AsrSubmitStatus.ACCEPTED)

    @property
    def transport_connect_deadline(self) -> float | None:
        operation = getattr(self, "_asr_connect_operation", None)
        if (
            operation is not None
            and operation.task is self._asr_transport_task
            and operation.task is not None
            and not operation.task.done()
        ):
            return operation.deadline
        return None

    def _ensure_transport_restart_task(
        self, *, max_attempts: int | None = None,
    ) -> asyncio.Task[None]:
        return _runtime_transport._ensure_transport_restart_task(self, max_attempts=max_attempts)

    def _refresh_connect_adopted_identity(
        self, identity: _AsrRuntimeIdentity,
    ) -> _AsrRuntimeIdentity | None:
        return _runtime_transport._refresh_connect_adopted_identity(self, identity)

    async def _run_transport_connect_operation(
        self, operation: _AsrConnectOperation,
    ) -> None:
        return await _runtime_transport._run_transport_connect_operation(self, operation)

    async def _close_connect_candidate(self, candidate: Any) -> bool:
        return await _runtime_transport._close_connect_candidate(self, candidate)

    async def _connect_candidate(
        self, candidate: Any, operation: _AsrConnectOperation,
    ) -> None:
        return await _runtime_transport._connect_candidate(self, candidate, operation)

    def _log_asr_background_task_failure(self, task: asyncio.Task[None]) -> None:
        return _runtime_transport._log_asr_background_task_failure(self, task)

    async def _restart_transport(self, *, max_attempts: int | None = None) -> None:
        return await _runtime_transport._restart_transport(self, max_attempts=max_attempts)

    async def _execute_transport_restart(self, operation: _AsrConnectOperation) -> None:
        return await _runtime_transport._execute_transport_restart(self, operation)

    async def _abort_transport(
        self,
        reason: str,
        *,
        cleanup_timeout: float | None = None,
        preserve_accepted_finals: bool = False,
    ) -> _AsrRuntimeIdentity:
        """Invalidate provider I/O before closing a live transport.

        ``preserve_accepted_finals`` keeps queued and in-flight Core delivery
        of already accepted finals; only the interrupted turn is retired.
        """

        self._begin_asr_start_operation()
        self._asr_audio_generation += 1
        if preserve_accepted_finals:
            reserved_final_key = self._asr_reserved_final_key
            if reserved_final_key is not None:
                self._asr_transcript_dispatcher.release(reserved_final_key)
        else:
            self._asr_transcript_dispatcher.invalidate_all()
        self._asr_detector_dispatcher.invalidate_all()
        self._asr_audio_dispatcher.abort()
        self._settle_discarded_prepared_turn(self._reset_asr_turn_state())
        lease, self._asr_smart_turn_lease = self._asr_smart_turn_lease, None
        for task_name in (
            "_asr_transport_task",
            "_asr_warm_expiry_task",
            "_asr_final_watchdog_task",
            "_asr_warmup_watch_task",
        ):
            task = getattr(self, task_name, None)
            setattr(self, task_name, None)
            if task is not None and task is not asyncio.current_task():
                task.cancel()
        asr_session, self._asr_session = self._asr_session, None
        lifecycle = self._asr_lifecycle
        if lifecycle is not None:
            lifecycle.metrics.asr_abort_discarded_command_count = (
                self._asr_audio_dispatcher.asr_abort_discarded_command_count
            )
            lifecycle.invalidate_transport()
        post_detach = self._capture_runtime_identity()

        async def finish_abort() -> None:
            try:
                if lease is not None:
                    await lease.release()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.warning(
                    "[%s] SmartTurn lease release failed during ASR abort",
                    self.display_name,
                )
            finally:
                if asr_session is not None:
                    try:
                        await asr_session.close()
                    except Exception:
                        logger.warning(
                            "[%s] independent ASR abort failed reason=%s",
                            self.display_name,
                            reason,
                        )

        cleanup = (
            finish_abort()
            if cleanup_timeout is None
            else self._finish_bounded_abort_cleanup(
                lease, asr_session, timeout=cleanup_timeout
            )
        )
        cleanup_task = self._schedule_owned_cleanup(
            cleanup,
            name="independent-asr-abort-transport",
        )
        await asyncio.shield(cleanup_task)
        return post_detach

    async def _finish_bounded_abort_cleanup(
        self,
        lease: SmartTurnLease | None,
        asr_session: Any,
        *,
        timeout: float,
    ) -> None:
        return await _runtime_transport._finish_bounded_abort_cleanup(self, lease, asr_session, timeout=timeout)

    async def _close_transport_only(self) -> None:
        return await _runtime_transport._close_transport_only(self)

    def _schedule_transport_warm_expiry(
        self,
        epoch: int,
        *,
        expected_state: VoiceLifecycleState,
    ) -> None:
        return _runtime_transport._schedule_transport_warm_expiry(self, epoch, expected_state=expected_state)

    def _schedule_provider_final_watchdog(
        self,
        epoch: int,
        lifecycle: VoiceInputLifecycleController,
        sealed_token: VoiceTransportToken,
    ) -> None:
        return _runtime_transport._schedule_provider_final_watchdog(self, epoch, lifecycle, sealed_token)

    def _sync_provider_wire_metrics(
        self,
        asr_session: Any,
        *,
        fallback_audio_bytes: int = 0,
    ) -> None:
        return _runtime_transport._sync_provider_wire_metrics(self, asr_session, fallback_audio_bytes=fallback_audio_bytes)

    async def _forward_provider_local_activity(
        self, event: SpeechActivityEvent, epoch: int,
        *, wait_for_delivery: bool = True,
    ) -> bool:
        return await _runtime_transport._forward_provider_local_activity(self, event, epoch, wait_for_delivery=wait_for_delivery)
    def _log_candidate_audio_failure(self, lifecycle, start_sample, end_sample) -> None:
        return _runtime_transport._log_candidate_audio_failure(self, lifecycle, start_sample, end_sample)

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
        return await _runtime_turns._handle_independent_asr_activity(self, event, epoch, synthetic=synthetic, forward_local_hint=forward_local_hint, wait_for_local_hint=wait_for_local_hint, evidence=evidence, audio_start_sample=audio_start_sample, audio_already_sent=audio_already_sent)

    async def _prepare_independent_asr_turn(self, epoch: int, *, evidence=None, audio_already_sent: bool = False) -> None:
        return await _runtime_turns._prepare_independent_asr_turn(self, epoch, evidence=evidence, audio_already_sent=audio_already_sent)

    def _consume_overlap_completed_credit(self) -> None:
        return _runtime_turns._consume_overlap_completed_credit(self)

    async def _handle_independent_asr_endpoint(self, epoch: int) -> None:
        return await _runtime_turns._handle_independent_asr_endpoint(self, epoch)

    async def _activate_pending_independent_turn(self, epoch: int) -> None:
        return await _runtime_turns._activate_pending_independent_turn(self, epoch)

    async def _send_independent_asr_preview(self, text: str, epoch: int) -> None:
        return await _runtime_turns._send_independent_asr_preview(self, text, epoch)

    async def _handle_independent_asr_final(
        self,
        text: str,
        epoch: int,
        provider: str,
    ) -> None:
        return await _runtime_turns._handle_independent_asr_final(self, text, epoch, provider)

    async def _settle_pinned_final(
        self,
        transcript_dispatcher: TranscriptDispatcher,
        envelope: TranscriptEnvelope | None,
        final_key: FinalKey,
        turn_token: VoiceTurnToken,
    ) -> None:
        return await _runtime_turns._settle_pinned_final(self, transcript_dispatcher, envelope, final_key, turn_token)

    async def _dispatch_asr_transcript_envelope(
        self,
        envelope: TranscriptEnvelope,
    ) -> None:
        return await _runtime_turns._dispatch_asr_transcript_envelope(self, envelope)

    async def _handle_independent_asr_error(
        self,
        epoch: int,
        provider: str,
        *,
        status_code: str = "ASR_INDEPENDENT_FAILED",
        expected_identity: _AsrRuntimeIdentity | None = None,
        failure_reason: str = "",
        failure_source: FailureSource = FailureSource.RUNTIME,
        allow_recovery: bool = True,
    ) -> None:
        # What BLOCKED tells the client: the provider's own code, else a
        # runtime failure that has its own explanation. Delivery-failure codes
        # have their own once-only notice and must not ride along here.
        blocked_reason = failure_reason or (
            status_code if status_code in _BLOCKED_DISPLAY_STATUS_CODES else ""
        )
        if epoch != self._asr_session_epoch or (
            expected_identity is not None
            and not self._runtime_identity_matches(expected_identity)
        ):
            return
        prefix = getattr(self, "_asr_protected_prefix", None)
        delivery_risk = None
        if prefix is not None and self._ingress_token_matches(prefix.ingress):
            delivery_risk = self._protected_delivery_failure_code()
        decision = decide_failure(
            status_code, source=failure_source, delivery_risk=delivery_risk,
        )
        logger.warning(
            "[%s] ASR failure cause_code=%s failure_source=%s delivery_risk=%s "
            "recovery_disposition=%s epoch=%s transport_trace=%s",
            self.display_name, decision.cause_code, decision.failure_source.value,
            decision.delivery_risk, decision.recovery_disposition.value, epoch,
            getattr(self._asr_session, "transport_delivery_trace_id", None),
        )
        if allow_recovery and decision.recovery_disposition is RecoveryDisposition.RECOVER:
            recovery_identity = self._capture_runtime_identity()
            if await self._begin_asr_recovery(epoch, provider, decision.cause_code, expected_identity, failure_source):
                return
            if not self._runtime_identity_matches(recovery_identity):
                return
        status_code = decision.notification_code
        recovery = self._asr_recovery
        if recovery is not None:
            if self._recovery_is_current(recovery):
                if not recovery.failed:
                    self._stop_recovery_input(recovery)
                    await self._emit_recovery_status(recovery, "ASR_RECOVERY_FAILED")
                if not self._recovery_is_current(recovery):
                    return
                self._asr_recovery_failure_notice = recovery
            self._asr_recovery = None
            if recovery.task is not None and recovery.task is not asyncio.current_task():
                recovery.task.cancel()
        # The provider callback that reported failure must not be allowed to
        # deliver a queued final into the surviving Omni session.
        failure_epoch = self._advance_asr_session_epoch()
        self._asr_audio_generation += 1
        transcript_dispatcher = self._asr_transcript_dispatcher
        detector_dispatcher = self._asr_detector_dispatcher
        audio_dispatcher = self._asr_audio_dispatcher
        transcript_dispatcher.invalidate_all()
        detector_dispatcher.invalidate_all()
        audio_dispatcher.abort()
        self._asr_transcript_dispatcher = TranscriptDispatcher(
            self._dispatch_asr_transcript_envelope,
        )
        self._asr_detector_dispatcher = AsrDetectorDispatcher(
            self._dispatch_asr_detector_event,
            on_failure=self._handle_asr_detector_dispatcher_failure,
        )
        self._asr_audio_dispatcher = AsrAudioDispatcher(
            validator=self._asr_audio_command_is_valid,
            on_wire_audio=self._record_asr_dispatcher_wire_audio,
            on_failure=self._handle_asr_audio_dispatcher_failure,
        )
        asr_session, self._asr_session = self._asr_session, None
        lifecycle, self._asr_lifecycle = self._asr_lifecycle, None
        detector, self._asr_detector = self._asr_detector, None
        lease, self._asr_smart_turn_lease = self._asr_smart_turn_lease, None
        self._asr_provider = None
        self._asr_session_factory = None
        self._asr_transport_selection = None
        self._settle_discarded_prepared_turn(self._reset_asr_turn_state())
        for task_name in (
            "_asr_transport_task",
            "_asr_warm_expiry_task",
            "_asr_final_watchdog_task",
            "_asr_warmup_watch_task",
        ):
            task = getattr(self, task_name, None)
            setattr(self, task_name, None)
            if task is not None and task is not asyncio.current_task():
                task.cancel()
        if lifecycle is not None:
            lifecycle.stop()
        if detector is not None:
            task = asyncio.create_task(detector.close())
            self._asr_close_tasks.add(task)
            task.add_done_callback(self._asr_close_tasks.discard)
        if lease is not None:
            task = asyncio.create_task(lease.release())
            self._asr_close_tasks.add(task)
            task.add_done_callback(self._asr_close_tasks.discard)
        if asr_session is not None:
            task = asyncio.create_task(self._close_asr_session(asr_session))
            self._asr_close_tasks.add(task)
            task.add_done_callback(self._asr_close_tasks.discard)
        failure_identity = self._capture_runtime_identity()
        failure_ingress_token = None
        capture_ingress_token = self._callbacks.capture_ingress_token
        if capture_ingress_token is not None:
            failure_ingress_token = capture_ingress_token()
        try:
            delivered = await self._send_asr_lifecycle_state(
                VoiceLifecycleState.BLOCKED,
                provider=provider,
                session_epoch=failure_epoch,
                expected_identity=failure_identity,
                reason=blocked_reason,
            )
            if not delivered or not self._runtime_identity_matches(failure_identity):
                return
            try:
                await self._callbacks.on_failure(
                    AsrFailureEvent(
                        code=status_code,
                        provider=provider,
                        session_epoch=failure_epoch,
                        ingress_token=failure_ingress_token,
                        reason=failure_reason,
                    )
                )
            except Exception:
                logger.debug(
                    "[%s] independent ASR failure callback failed",
                    self.display_name,
                )
            if not self._runtime_identity_matches(failure_identity):
                return
            await self._send_asr_status(
                status_code,
                provider,
                session_epoch=failure_epoch,
                expected_identity=failure_identity,
                ingress_token=failure_ingress_token,
                reason=failure_reason,
            )
        finally:
            # A dispatcher can report its own failure from inside its worker.
            # Let lifecycle/failure/status delivery finish before closing that
            # worker, otherwise close() can cancel the authoritative callback.
            for dispatcher in (detector_dispatcher, audio_dispatcher):
                task = asyncio.create_task(dispatcher.close())
                self._asr_close_tasks.add(task)
                task.add_done_callback(self._asr_close_tasks.discard)

    async def _close_asr_session(self, asr_session: Any) -> None:
        return await _runtime_transport._close_asr_session(self, asr_session)

    async def _announce_provider_preparing(
        self,
        asr_session: Any,
        provider: str,
        *,
        session_epoch: int,
        expected_identity: _AsrRuntimeIdentity,
    ) -> bool:
        return await _runtime_transport._announce_provider_preparing(self, asr_session, provider, session_epoch=session_epoch, expected_identity=expected_identity)

    def _watch_provider_warmup(
        self,
        asr_session: Any,
        provider: str,
        *,
        session_epoch: int,
        expected_identity: _AsrRuntimeIdentity,
    ) -> None:
        return _runtime_transport._watch_provider_warmup(self, asr_session, provider, session_epoch=session_epoch, expected_identity=expected_identity)
    def _recovery_is_current(self, operation: _AsrRecoveryOperation) -> bool:
        return _runtime_transport._recovery_is_current(self, operation)

    async def _emit_recovery_status(self, operation: _AsrRecoveryOperation, code: str) -> None:
        return await _runtime_transport._emit_recovery_status(self, operation, code)

    def _stop_recovery_input(self, operation: _AsrRecoveryOperation) -> None:
        return _runtime_transport._stop_recovery_input(self, operation)

    async def _begin_asr_recovery(
        self, epoch: int, provider: str, code: str,
        expected_identity: _AsrRuntimeIdentity | None,
        source: FailureSource,
    ) -> bool:
        return await _runtime_transport._begin_asr_recovery(self, epoch, provider, code, expected_identity, source)

    async def _claim_asr_recovery(
        self, epoch: int, provider: str, code: str,
        expected_identity: _AsrRuntimeIdentity | None,
        source: FailureSource, deadline: float,
    ) -> bool:
        return await _runtime_transport._claim_asr_recovery(self, epoch, provider, code, expected_identity, source, deadline)

    async def _observe_recovery_input(
        self, operation: _AsrRecoveryOperation, frame: ProcessedVoiceFrame,
        ingress: VoiceIngressToken,
    ) -> AsrSubmitResult:
        return await _runtime_transport._observe_recovery_input(self, operation, frame, ingress)

    async def _run_asr_recovery(self, operation: _AsrRecoveryOperation) -> None:
        return await _runtime_transport._run_asr_recovery(self, operation)

    async def _send_asr_status(
        self,
        code: str,
        provider: str,
        *,
        session_epoch: int,
        expected_identity: _AsrRuntimeIdentity,
        ingress_token: VoiceIngressToken | None = None,
        reason: str = "",
    ) -> bool:
        return await _runtime_transport._send_asr_status(self, code, provider, session_epoch=session_epoch, expected_identity=expected_identity, ingress_token=ingress_token, reason=reason)

    async def _send_asr_lifecycle_state(
        self,
        state: VoiceLifecycleState,
        *,
        provider: str,
        session_epoch: int,
        expected_identity: _AsrRuntimeIdentity,
        reason: str = "",
    ) -> bool:
        return await _runtime_transport._send_asr_lifecycle_state(self, state, provider=provider, session_epoch=session_epoch, expected_identity=expected_identity, reason=reason)
