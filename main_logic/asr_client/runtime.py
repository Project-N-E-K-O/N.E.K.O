"""Provider-neutral independent-ASR runtime with explicit Core callbacks."""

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

        if factory is not None and not callable(factory):
            raise TypeError("factory must be callable or None")
        if (
            type(activation_generation) is not str
            or not activation_generation.strip()
        ):
            raise ValueError("activation_generation must be a non-empty string")
        self._ensure_asr_runtime_state()
        async with self._speaker_verifier_lock:
            return await self._set_speaker_verifier_factory_locked(
                factory,
                activation_generation=activation_generation,
            )

    async def _set_speaker_verifier_factory_locked(
        self,
        factory: SpeakerShadowFactory | None,
        *,
        activation_generation: str,
    ) -> bool:
        old_factory = self._speaker_verifier_factory
        if (
            factory is old_factory
            and activation_generation
            == self._speaker_verifier_activation_generation
            and not self._speaker_verifier_degraded
        ):
            return True

        # Revocation is a logical authority barrier, not a cleanup result.
        # Publish it before yielding so every callback from the old observer
        # becomes stale even if physical detector replacement later fails.
        revoking = factory is None
        if revoking:
            self._speaker_verifier_factory = None
            self._speaker_verifier_activation_generation = activation_generation
            # A failed physical detach must not look idempotently complete on
            # retry. The old callbacks are already stale, while this flag
            # keeps the next revocation call driving detector cleanup again.
            self._speaker_verifier_degraded = True
            if old_factory is not None:
                self._close_speaker_verifier_factory(old_factory)

        detector = self._asr_detector
        if detector is not None:
            new_shadow: SpeakerShadowObserver | None = None
            if factory is not None:
                try:
                    new_shadow = factory()
                except Exception:
                    return False
                if new_shadow is None:
                    return False
            try:
                await detector.replace_speaker_verifier(new_shadow)
            except asyncio.CancelledError:
                await self._close_created_speaker_shadow(new_shadow)
                raise
            except Exception:
                await self._close_created_speaker_shadow(new_shadow)
                return False
            if self._asr_detector is not detector:
                # The detached detector owns and closes ``new_shadow``. Apply
                # the same activation to the replacement, if one appeared.
                replacement = self._asr_detector
                if replacement is not None:
                    replacement_shadow: SpeakerShadowObserver | None = None
                    if factory is not None:
                        try:
                            replacement_shadow = factory()
                        except Exception:
                            return False
                        if replacement_shadow is None:
                            return False
                    try:
                        await replacement.replace_speaker_verifier(
                            replacement_shadow
                        )
                    except asyncio.CancelledError:
                        await self._close_created_speaker_shadow(
                            replacement_shadow
                        )
                        raise
                    except Exception:
                        await self._close_created_speaker_shadow(
                            replacement_shadow
                        )
                        return False
                    if self._asr_detector is not replacement:
                        return False

        if not revoking:
            self._speaker_verifier_factory = factory
            self._speaker_verifier_activation_generation = activation_generation
            if old_factory is not None and old_factory is not factory:
                self._close_speaker_verifier_factory(old_factory)
        self._speaker_verifier_degraded = False
        return True

    def request_speaker_candidate_rejection(
        self,
        candidate: SpeakerShadowCandidateKey,
        *,
        activation_generation: str,
    ) -> bool:
        """Schedule one advisory rejection while retaining task ownership."""

        if (
            type(candidate) is not SpeakerShadowCandidateKey
            or type(activation_generation) is not str
            or not activation_generation.strip()
            or activation_generation
            != self._speaker_verifier_activation_generation
        ):
            return False
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return False
        task = loop.create_task(
            self._reject_speaker_candidate(
                candidate,
                activation_generation=activation_generation,
            ),
            name="owner-voice-candidate-rejection",
        )
        self._asr_rejection_tasks.add(task)
        task.add_done_callback(self._reap_rejection_task)
        return True

    def _mark_speaker_verifier_degraded(self) -> None:
        """Expose Owner verifier health without changing ASR transport flow."""

        self._ensure_asr_runtime_state()
        self._speaker_verifier_degraded = True

    def _mark_speaker_verifier_healthy(self) -> None:
        """Clear transient Owner verifier health degradation after recovery."""

        self._ensure_asr_runtime_state()
        self._speaker_verifier_degraded = False

    @staticmethod
    def _close_speaker_verifier_factory(factory: SpeakerShadowFactory) -> None:
        close = getattr(factory, "close", None)
        if not callable(close):
            return
        try:
            close()
        except Exception:
            return

    def _reap_rejection_task(
        self,
        task: asyncio.Task[CandidateRejectionOutcome | None],
    ) -> None:
        self._asr_rejection_tasks.discard(task)
        if task.cancelled():
            return
        try:
            task.exception()
        except Exception:
            return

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
        logger.error(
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

        smart_turn_task = asyncio.create_task(
            self._ensure_smart_turn_ready(lifecycle, epoch),
            name="independent-asr-prewarm-smart-turn",
        )
        transport_task = asyncio.create_task(
            self._restart_transport(),
            name="independent-asr-prewarm-transport",
        )
        smart_turn_ready, _transport_result = await asyncio.gather(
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
            logger.debug(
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
                logger.info(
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
        logger.debug(
            "[voice-chain] stage=asr_audio_activate session_epoch=%s turn_id=%s activated=%s bytes=%d",
            getattr(turn_token.ingress, "session_epoch", ""),
            getattr(turn_token, "turn_id", ""),
            activated,
            len(payload),
        )
        return activated

    @staticmethod
    def _observe_provider_speaker_shadow(
        detector: DetectorRuntime,
        pcm16: bytes,
        *,
        sample_rate_hz: int,
    ) -> None:
        try:
            detector.observe_provider_audio(
                pcm16,
                sample_rate_hz=sample_rate_hz,
            )
        except Exception:
            # Observation never participates in ASR acceptance or failure.
            return

    async def _ensure_smart_turn_ready(
        self,
        lifecycle: VoiceInputLifecycleController,
        epoch: int,
    ) -> bool:
        if epoch != self._asr_session_epoch or self._asr_lifecycle is not lifecycle:
            return False
        if not _uses_smart_turn_endpointing(lifecycle.provider_policy):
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
            self._asr_smart_turn_prepare_lock = asyncio.Lock()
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
            and not _uses_smart_turn_endpointing(lifecycle.provider_policy)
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
                        except asyncio.CancelledError:
                            raise
                        except Exception:
                            logger.warning(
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
                        logger.warning(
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
                    logger.warning(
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
        """Construct one lightweight observer without risking ASR startup."""

        if factory is None:
            return None
        try:
            # Model/process creation remains lazy inside the observer's first
            # accepted submission.
            shadow = factory()
        except Exception:
            self._speaker_verifier_degraded = True
            logger.warning(
                "[%s] speaker shadow factory failed; continuing without observer",
                self.display_name,
            )
            return None
        if shadow is None:
            self._speaker_verifier_degraded = True
            return None
        return shadow

    @staticmethod
    async def _close_created_speaker_shadow(
        shadow: SpeakerShadowObserver | None,
    ) -> None:
        if shadow is None:
            return
        try:
            await shadow.close()
        except Exception:
            return

    async def _reject_speaker_candidate(
        self,
        shadow_candidate: SpeakerShadowCandidateKey,
        *,
        activation_generation: str,
    ) -> CandidateRejectionOutcome:
        """Prepare authority asynchronously, then commit without awaiting."""

        detector = self._asr_detector
        lifecycle = self._asr_lifecycle
        if (
            detector is None
            or lifecycle is None
            or activation_generation
            != self._speaker_verifier_activation_generation
        ):
            return CandidateRejectionOutcome.STALE
        initial_snapshot = lifecycle.snapshot
        initial_session_epoch = self._asr_session_epoch
        initial_audio_generation = self._asr_audio_generation
        try:
            lease = await detector.prepare_candidate_rejection(shadow_candidate)
        except asyncio.CancelledError:
            raise
        except Exception:
            return CandidateRejectionOutcome.STALE
        if lease is None:
            return CandidateRejectionOutcome.STALE

        request = CandidateRejectionRequest(
            session_epoch=initial_session_epoch,
            audio_generation=initial_audio_generation,
            transport_generation=initial_snapshot.transport_generation,
            turn_id=initial_snapshot.turn_id,
            candidate=lease.candidate,
            activation_generation=activation_generation,
        )

        asr_session: Any = None
        smart_turn_lease: SmartTurnLease | None = None
        suppression: _CandidateRejectionSuppression | None = None
        async with self._asr_final_lock:
            lifecycle = self._asr_lifecycle
            detector = self._asr_detector
            if (
                request.session_epoch != self._asr_session_epoch
                or request.audio_generation != self._asr_audio_generation
                or request.activation_generation
                != self._speaker_verifier_activation_generation
                or lifecycle is None
                or detector is None
                or not lease.belongs_to(detector)
                or self._asr_session is None
                or self._asr_candidate_rejection is not None
            ):
                return CandidateRejectionOutcome.STALE
            snapshot = lifecycle.snapshot
            turn_token = lease.turn_token
            final_key = FinalKey.from_turn(turn_token)
            if (
                request.transport_generation != snapshot.transport_generation
                or request.turn_id != snapshot.turn_id
                or snapshot.state is not VoiceLifecycleState.ACTIVE
                or self._asr_sealed_turn_token is not None
                or self._asr_provider_candidate_fence is not None
                or self._asr_partial_turn_token != turn_token
                or not self._ingress_token_matches(turn_token.ingress)
                or not self._asr_turn_prepared
                or self._asr_audio_dispatcher.active_turn != turn_token
                or self._asr_reserved_final_key != final_key
                or final_key in self._asr_accepted_final_keys
            ):
                return CandidateRejectionOutcome.STALE
            smart_turn_lease = self._asr_smart_turn_lease
            if (
                smart_turn_lease is not None
                and smart_turn_lease.token != turn_token
            ):
                return CandidateRejectionOutcome.STALE
            if not lease.commit():
                return CandidateRejectionOutcome.STALE

            self._asr_transcript_dispatcher.release(final_key)
            self._asr_reserved_final_key = None
            lifecycle.invalidate_transport()
            self._asr_audio_dispatcher.abort(turn_token)
            asr_session, self._asr_session = self._asr_session, None
            if smart_turn_lease is not None:
                self._asr_smart_turn_lease = None
            self._asr_turn_prepared = False
            self._asr_received_audio = False
            self._asr_audio_sequence = 0
            self._asr_partial_turn_token = None
            # The promise passes to the suppression below, settled either by
            # _complete_candidate_rejection or, if a teardown clears the
            # suppression first, by _reset_asr_turn_state adopting it back.
            self._asr_prepared_turn_token = None
            self._asr_sealed_turn_token = None
            self._asr_provider_candidate_fence = None
            self._asr_turn_endpointed_at = None
            final_watchdog = self._asr_final_watchdog_task
            self._asr_final_watchdog_task = None
            if (
                final_watchdog is not None
                and final_watchdog is not asyncio.current_task()
            ):
                final_watchdog.cancel()
            suppression = _CandidateRejectionSuppression(
                request=request,
                turn_token=turn_token,
                final_key=final_key,
                lifecycle=lifecycle,
                detector=detector,
            )
            self._asr_candidate_rejection = suppression
            self._schedule_candidate_rejection_watchdog(suppression)

        cleanup_degraded = False
        try:
            if smart_turn_lease is not None:
                try:
                    await smart_turn_lease.release()
                except Exception:
                    cleanup_degraded = True
            assert asr_session is not None
            try:
                await asr_session.close()
            except Exception:
                cleanup_degraded = True
            async with self._asr_final_lock:
                if self._asr_candidate_rejection is not suppression:
                    return CandidateRejectionOutcome.APPLIED_CLEANUP_DEGRADED
            try:
                await detector.reset()
            except Exception:
                # Keep suppression until the bounded watchdog detaches the
                # verifier and retries recovery. The rejected text remains
                # dropped; only cleanup quality is degraded.
                return CandidateRejectionOutcome.APPLIED_CLEANUP_DEGRADED
            await self._complete_candidate_rejection(suppression)
        except asyncio.CancelledError:
            await asyncio.shield(self._complete_candidate_rejection(suppression))
            raise
        return (
            CandidateRejectionOutcome.APPLIED_CLEANUP_DEGRADED
            if cleanup_degraded
            else CandidateRejectionOutcome.APPLIED
        )

    def _schedule_candidate_rejection_watchdog(
        self,
        suppression: _CandidateRejectionSuppression,
    ) -> None:
        old_watchdog = self._asr_rejection_watchdog_task
        if old_watchdog is not None and old_watchdog is not asyncio.current_task():
            old_watchdog.cancel()

        async def recover() -> None:
            current = asyncio.current_task()

            async def close_shadow(shadow: SpeakerShadowObserver | None) -> None:
                try:
                    await asyncio.wait_for(
                        self._close_created_speaker_shadow(shadow),
                        timeout=_CANDIDATE_REJECTION_RECOVERY_STEP_TIMEOUT_SECONDS,
                    )
                except asyncio.CancelledError:
                    if current is not None and current.cancelling():
                        raise
                except Exception:
                    pass

            try:
                await asyncio.sleep(_CANDIDATE_REJECTION_WATCHDOG_SECONDS)
                if self._asr_candidate_rejection is not suppression:
                    return
                async with self._speaker_verifier_lock:
                    try:
                        await asyncio.wait_for(
                            suppression.detector.replace_speaker_verifier(None),
                            timeout=(
                                _CANDIDATE_REJECTION_RECOVERY_STEP_TIMEOUT_SECONDS
                            ),
                        )
                    except asyncio.CancelledError:
                        if current is not None and current.cancelling():
                            raise
                        logger.warning(
                            "[%s] rejection watchdog verifier detach was "
                            "cancelled by the detector",
                            self.display_name,
                        )
                    except Exception as exc:
                        logger.warning(
                            "[%s] rejection watchdog verifier detach failed: %s",
                            self.display_name,
                            exc,
                        )
                    reset_succeeded = False
                    try:
                        await asyncio.wait_for(
                            suppression.detector.reset(),
                            timeout=(
                                _CANDIDATE_REJECTION_RECOVERY_STEP_TIMEOUT_SECONDS
                            ),
                        )
                        reset_succeeded = True
                    except asyncio.CancelledError:
                        if current is not None and current.cancelling():
                            raise
                        logger.warning(
                            "[%s] rejection watchdog reset was cancelled by "
                            "the detector; speaker verification stays detached",
                            self.display_name,
                        )
                    except Exception as exc:
                        logger.warning(
                            "[%s] rejection watchdog reset failed; "
                            "speaker verification stays detached: %s",
                            self.display_name,
                            exc,
                        )
                    factory = self._speaker_verifier_factory
                    if (
                        reset_succeeded
                        and factory is not None
                        and self._asr_detector is suppression.detector
                    ):
                        reinstalled = False
                        for _attempt in range(
                            _CANDIDATE_REJECTION_REINSTALL_ATTEMPTS
                        ):
                            shadow = self._create_speaker_shadow(factory)
                            if shadow is None:
                                break
                            try:
                                await asyncio.wait_for(
                                    suppression.detector.replace_speaker_verifier(
                                        shadow
                                    ),
                                    timeout=(
                                        _CANDIDATE_REJECTION_RECOVERY_STEP_TIMEOUT_SECONDS
                                    ),
                                )
                            except asyncio.CancelledError:
                                if current is not None and current.cancelling():
                                    raise
                                await close_shadow(shadow)
                            except Exception as exc:
                                logger.warning(
                                    "[%s] rejection watchdog verifier reinstall "
                                    "failed: %s",
                                    self.display_name,
                                    exc,
                                )
                                await close_shadow(shadow)
                            else:
                                reinstalled = True
                                break
                            await asyncio.sleep(0)
                        self._speaker_verifier_degraded = not reinstalled
                    elif (
                        factory is not None
                        and self._asr_detector is suppression.detector
                    ):
                        self._speaker_verifier_degraded = True
                await self._complete_candidate_rejection(suppression)
            except asyncio.CancelledError:
                return

        task = asyncio.create_task(
            recover(),
            name="owner-voice-rejection-watchdog",
        )
        self._asr_rejection_watchdog_task = task
        self._asr_rejection_tasks.add(task)
        task.add_done_callback(self._reap_rejection_task)

    async def _complete_candidate_rejection(
        self,
        suppression: _CandidateRejectionSuppression,
    ) -> bool:
        should_restart = False
        async with self._asr_final_lock:
            if self._asr_candidate_rejection is not suppression:
                return False
            self._asr_candidate_rejection = None
            watchdog = self._asr_rejection_watchdog_task
            self._asr_rejection_watchdog_task = None
            if watchdog is not None and watchdog is not asyncio.current_task():
                watchdog.cancel()
            if (
                suppression.request.session_epoch == self._asr_session_epoch
                and suppression.request.audio_generation
                == self._asr_audio_generation
                and self._asr_lifecycle is suppression.lifecycle
                and self._asr_detector is suppression.detector
            ):
                suppression.lifecycle.invalidate_audio()
                should_restart = True
        await self._notify_asr_turn_abandoned(suppression.turn_token)
        if should_restart:
            self._ensure_transport_restart_task()
        return True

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
        if watchdog is not None and watchdog is not asyncio.current_task():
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

        if turn_token is None:
            return
        task = asyncio.create_task(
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

        try:
            await self._callbacks.on_turn_abandoned(turn_token)
        except Exception:
            logger.debug(
                "[%s] independent ASR turn abandonment callback failed",
                self.display_name,
            )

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
        if byte_count > lifecycle.prefix_capacity_bytes:
            return False
        preparation_deadline = time.monotonic() + _READY_TIMEOUT_SECONDS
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
                async with asyncio.timeout_at(deadline):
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

        async with asyncio.timeout_at(deadline):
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
                    await asyncio.sleep(0.005)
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
        async with asyncio.timeout_at(deadline):
            while self._asr_sealed_turn_token is not None or self._asr_turn_prepared:
                if not self._ingress_token_matches(ingress_token):
                    raise RuntimeError("ASR_INPUT_BOUNDARY_STALE")
                await asyncio.sleep(0.005)
            await self.wait_transcript_idle()
            if not self._ingress_token_matches(ingress_token):
                raise RuntimeError("ASR_INPUT_BOUNDARY_STALE")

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
        if max_attempts is not None and max_attempts <= 0:
            raise ValueError("max_attempts must be positive")
        recovery = self._asr_recovery
        if recovery is not None and (recovery.failed or not recovery.connect_allowed):
            assert recovery.task is not None
            return recovery.task
        task = self._asr_transport_task
        if task is not None and not task.done():
            operation = getattr(self, "_asr_connect_operation", None)
            if operation is not None and operation.task is task and not operation.joined:
                operation.joined = True
                logger.info("[%s] ASR connect joined operation=%s",
                            self.display_name, operation.sequence)
            return task
        lifecycle = self._asr_lifecycle
        policy = lifecycle.provider_policy if lifecycle is not None else None
        attempts = max_attempts or (policy.connect_max_attempts if policy else 1)
        backoff = sum(
            min(policy.connect_retry_cap_seconds,
                policy.connect_retry_base_seconds * (2 ** attempt))
            for attempt in range(attempts - 1)
        ) if policy is not None else 0.0
        sequence = getattr(self, "_asr_connect_sequence", 0) + 1
        self._asr_connect_sequence = sequence
        operation = _AsrConnectOperation(
            sequence=sequence,
            deadline=time.monotonic() + attempts * _READY_TIMEOUT_SECONDS + backoff,
            max_attempts=attempts,
            request_identity=self._capture_runtime_identity(),
            recovery=recovery,
        )
        if recovery is not None:
            operation.deadline = min(operation.deadline, recovery.deadline)
            operation.max_attempts = min(operation.max_attempts, 2)
        task = asyncio.create_task(
            self._run_transport_connect_operation(operation),
            name="independent-asr-transport-restart",
        )
        task.add_done_callback(self._log_asr_background_task_failure)
        operation.task = task
        self._asr_transport_task = task
        operation.identity = self._capture_runtime_identity()
        operation.original_identity = operation.identity
        self._asr_connect_operation = operation
        logger.info("[%s] ASR connect started operation=%s attempts=%s epoch=%s",
                    self.display_name, sequence, attempts, self._asr_session_epoch)
        return task

    def _refresh_connect_adopted_identity(
        self, identity: _AsrRuntimeIdentity,
    ) -> _AsrRuntimeIdentity | None:
        """Allow only this operation's adoption across an in-flight detector await."""
        operation = getattr(self, "_asr_connect_operation", None)
        if operation is None or operation.task is not self._asr_transport_task:
            return None
        requested = operation.request_identity
        if requested is not None and identity.transport_task is requested.transport_task:
            # Prewarm may install the shared owner during detector admission,
            # before a candidate exists. Only its task reference may differ.
            installed = replace(identity, transport_task=operation.task)
            if self._runtime_identity_matches(installed):
                return installed
        adopted = operation.adopted_identity
        if adopted is None or not self._runtime_identity_matches(adopted):
            return None
        if identity.ingress_token is not None and (
            identity.ingress_token != self._asr_current_ingress_token
            or not self._ingress_token_matches(identity.ingress_token)
        ):
            return None
        fields = (
            "start_generation", "session_epoch", "audio_generation", "provider",
        )
        if any(getattr(identity, field) != getattr(adopted, field) for field in fields):
            return None
        if any(getattr(identity, field) is not getattr(adopted, field) for field in (
            "lifecycle", "detector", "session_factory", "transport_selection",
        )):
            return None
        if not any(
            prior is not None
            and identity.session is prior.session
            and identity.transport_generation == prior.transport_generation
            for prior in (operation.original_identity, operation.identity)
        ):
            return None
        if identity.turn_token is not None and (
            self._asr_lifecycle is None
            or self._asr_lifecycle.snapshot.turn_id != identity.turn_token.turn_id
        ):
            return None
        return self._capture_runtime_identity(
            ingress_token=identity.ingress_token, turn_token=identity.turn_token,
        )

    async def _run_transport_connect_operation(
        self, operation: _AsrConnectOperation,
    ) -> None:
        async def notify_waiting() -> None:
            try:
                await asyncio.wait_for(asyncio.Event().wait(), timeout=1.0)
            except TimeoutError:
                pass
            identity = operation.identity
            if identity is not None and self._runtime_identity_matches(identity):
                await self._send_asr_status(
                    "ASR_INPUT_CONNECTING", identity.provider or "unknown",
                    session_epoch=identity.session_epoch, expected_identity=identity,
                )

        cleanup_epoch = (
            operation.identity.session_epoch
            if operation.identity is not None
            else self._asr_session_epoch
        )
        notification = asyncio.create_task(notify_waiting())
        try:
            identity = operation.identity
            if identity is None or not self._runtime_identity_matches(identity):
                return
            cleanup_epoch = identity.session_epoch
            blocked = self._connect_cleanup_tasks_for_epoch(cleanup_epoch)
            if any(not task.done() for task in blocked):
                await self._handle_independent_asr_error(
                    identity.session_epoch, identity.provider or "unknown",
                    status_code="ASR_INPUT_DELIVERY_FAILED", expected_identity=identity,
                )
                return
            await self._execute_transport_restart(operation)
        finally:
            notification.cancel()
            done, _ = await asyncio.wait(
                {notification}, timeout=_CONNECT_CLEANUP_TIMEOUT_SECONDS,
            )
            if not done:
                self._track_connect_cleanup_task(
                    notification, epoch=cleanup_epoch,
                )
            notification.add_done_callback(self._log_asr_background_task_failure)
            notify_capacity = getattr(self, "_notify_prefix_capacity", None)
            if notify_capacity is not None:
                notify_capacity()

    async def _close_connect_candidate(self, candidate: Any) -> bool:
        """Bound coordination; retain stubborn cleanup and block new workers."""
        task = asyncio.create_task(candidate.close())
        self._track_connect_cleanup_task(task)
        task.add_done_callback(self._log_asr_background_task_failure)
        done, _ = await asyncio.wait({task}, timeout=_CONNECT_CLEANUP_TIMEOUT_SECONDS)
        if not done:
            task.cancel()
            return False
        if task.cancelled():
            return False
        return task.exception() is None

    async def _connect_candidate(
        self, candidate: Any, operation: _AsrConnectOperation,
    ) -> None:
        pending = self._connect_cleanup_tasks_for_epoch()
        task = asyncio.create_task(candidate.connect())
        try:
            done, _ = await asyncio.wait(
                {task}, timeout=max(0.0, min(
                    _READY_TIMEOUT_SECONDS, operation.deadline - time.monotonic(),
                )),
            )
            if not done:
                raise TimeoutError("ASR ready deadline exceeded")
            await task
        finally:
            if not task.done():
                task.cancel()
                self._track_connect_cleanup_task(task, pending=pending)
                task.add_done_callback(self._log_asr_background_task_failure)

                def close_late_connection(completed: asyncio.Task[None]) -> None:
                    if not completed.cancelled() and completed.exception() is None:
                        cleanup = asyncio.create_task(candidate.close())
                        self._track_connect_cleanup_task(cleanup, pending=pending)
                        cleanup.add_done_callback(self._log_asr_background_task_failure)
                    pending.discard(completed)

                task.add_done_callback(close_late_connection)

    def _log_asr_background_task_failure(self, task: asyncio.Task[None]) -> None:
        if task.cancelled():
            return
        error = task.exception()
        if error is not None:
            logger.error(
                "[%s] independent ASR background task %s failed",
                self.display_name,
                task.get_name(),
                exc_info=(type(error), error, error.__traceback__),
            )

    async def _restart_transport(self, *, max_attempts: int | None = None) -> None:
        if max_attempts is not None and max_attempts <= 0:
            raise ValueError("max_attempts must be positive")
        operation = getattr(self, "_asr_connect_operation", None)
        owner = self._asr_transport_task
        if (operation is not None and operation.task is owner
                and owner is not None and not owner.done()):
            await asyncio.shield(owner)
            return
        session = self._asr_session
        if session is not None and getattr(session, "is_ready", True):
            return
        task = self._ensure_transport_restart_task(max_attempts=max_attempts)
        await asyncio.shield(task)

    async def _execute_transport_restart(self, operation: _AsrConnectOperation) -> None:
        max_attempts = operation.max_attempts
        async with self._asr_transport_lock:
            if operation.task is not self._asr_transport_task:
                return
            lifecycle = self._asr_lifecycle
            if lifecycle is None:
                return
            existing = self._asr_session
            if existing is not None and getattr(existing, "is_ready", True):
                return
            if existing is not None:
                self._asr_session = None
                detached_identity = self._capture_runtime_identity()
                if not await self._close_connect_candidate(existing):
                    if self._runtime_identity_matches(detached_identity):
                        await self._handle_independent_asr_error(
                            detached_identity.session_epoch,
                            detached_identity.provider or "unknown",
                            status_code="ASR_INPUT_DELIVERY_FAILED",
                            expected_identity=detached_identity,
                        )
                    return
                if not self._runtime_identity_matches(detached_identity):
                    return
            lifecycle = self._asr_lifecycle
            factory = self._asr_session_factory
            selection = self._asr_transport_selection
            identity = self._capture_runtime_identity()
            operation.identity = identity
            if factory is None or selection is None or lifecycle is None:
                await self._handle_independent_asr_error(
                    identity.session_epoch,
                    identity.provider or "unknown",
                    expected_identity=identity,
                )
                return
            # Mirror initial startup: the active provider policy decides the
            # attempt budget and backoff ladder unless the caller overrides it.
            policy = lifecycle.provider_policy
            if max_attempts is None:
                max_attempts = policy.connect_max_attempts

            # The provider's own code from the latest failed attempt, if any.
            last_failure_reason = ""
            for attempt in range(max_attempts):
                if not self._runtime_identity_matches(identity):
                    return
                if time.monotonic() >= operation.deadline:
                    break
                if operation.recovery is not None and (
                    operation.recovery.failed
                    or not self._recovery_is_current(operation.recovery)
                    or not self._asr_recovery_budget.claim_attempt(time.monotonic())
                ):
                    break
                if lifecycle.snapshot.state is VoiceLifecycleState.BACKOFF:
                    lifecycle.transition(VoiceLifecycleEvent.RETRY)
                    lifecycle.metrics.reconnect_count += 1
                    identity = self._capture_runtime_identity()
                    operation.identity = identity
                    await self._send_asr_lifecycle_state(
                        VoiceLifecycleState.PREWARMING,
                        provider=identity.provider or "unknown",
                        session_epoch=identity.session_epoch,
                        expected_identity=identity,
                    )
                    if not self._runtime_identity_matches(identity):
                        return
                candidate = None
                try:
                    connect_started_at = time.monotonic()
                    candidate = factory(selection)
                    await self._connect_candidate(candidate, operation)
                    if not self._runtime_identity_matches(identity) or (
                        operation.recovery is not None and operation.recovery.failed
                    ):
                        try:
                            await self._close_connect_candidate(candidate)
                        except Exception:
                            pass
                        return
                    self._asr_session = candidate
                    logger.info("[%s] ASR connect adopted operation=%s attempt=%s epoch=%s "
                                "transport_trace=%s",
                                self.display_name, operation.sequence, attempt + 1,
                                identity.session_epoch,
                                getattr(candidate, "transport_delivery_trace_id", None))
                    self._asr_last_provider_wire_audio_ms = 0
                    lifecycle.invalidate_transport()
                    connected_identity = self._capture_runtime_identity()
                    operation.adopted_identity = connected_identity
                    lifecycle.metrics.connect_latency_ms = int(
                        (time.monotonic() - connect_started_at) * 1_000
                    )
                    await self._send_asr_status(
                        "ASR_INDEPENDENT_READY",
                        connected_identity.provider or "unknown",
                        session_epoch=connected_identity.session_epoch,
                        expected_identity=connected_identity,
                    )
                    if not self._runtime_identity_matches(connected_identity):
                        return
                    if not await self._announce_provider_preparing(
                        candidate,
                        connected_identity.provider or "unknown",
                        session_epoch=connected_identity.session_epoch,
                        expected_identity=connected_identity,
                    ):
                        return
                    if (
                        self._asr_pending_speech_confirmed
                        and lifecycle.snapshot.state is VoiceLifecycleState.PREWARMING
                    ):
                        detector = self._asr_detector
                        turn_token = self._capture_turn_token(lifecycle)
                        if detector is None or not self._asr_endpointing_ready(
                            lifecycle,
                            detector,
                            turn_token,
                        ):
                            await self._handle_independent_asr_error(
                                connected_identity.session_epoch,
                                connected_identity.provider or "unknown",
                                status_code="ASR_BLOCKED_ENDPOINTING",
                                expected_identity=connected_identity,
                            )
                            return
                        lifecycle.transition(VoiceLifecycleEvent.SPEECH_CONFIRMED)
                        self._asr_turn_onset_at = (
                            self._asr_pending_speech_onset_at
                            if self._asr_pending_speech_onset_at is not None
                            else time.monotonic()
                        )
                        self._asr_pending_speech_confirmed = False
                        self._asr_pending_speech_onset_at = None
                        self._asr_turn_audio_started_at = time.monotonic()
                        self._asr_first_partial_recorded = False
                        await self._send_asr_lifecycle_state(
                            VoiceLifecycleState.ACTIVE,
                            provider=connected_identity.provider or "unknown",
                            session_epoch=connected_identity.session_epoch,
                            expected_identity=connected_identity,
                        )
                        if not self._runtime_identity_matches(connected_identity):
                            return
                        await self._prepare_independent_asr_turn(
                            connected_identity.session_epoch
                        )
                        if not self._runtime_identity_matches(connected_identity):
                            return
                        if not self._activate_asr_audio_dispatcher(
                            lifecycle,
                            turn_token,
                        ):
                            await self._handle_independent_asr_error(
                                connected_identity.session_epoch,
                                connected_identity.provider or "unknown",
                                status_code="ASR_AUDIO_ORDERING_FAILED",
                                expected_identity=connected_identity,
                            )
                            return
                    return
                except asyncio.CancelledError:
                    if candidate is not None and self._asr_session is candidate:
                        adopted_identity = self._capture_runtime_identity()
                        await self._handle_independent_asr_error(
                            adopted_identity.session_epoch,
                            adopted_identity.provider or "unknown",
                            status_code="ASR_INDEPENDENT_FAILED",
                            expected_identity=adopted_identity,
                        )
                    elif candidate is not None:
                        try:
                            await self._close_connect_candidate(candidate)
                        except Exception:
                            pass
                    raise
                except Exception as exc:
                    logger.info(
                        "[voice-recovery] transport_failed attempt=%s "
                        "session_epoch=%s reason=ASR_INDEPENDENT_FAILED",
                        attempt + 1,
                        identity.session_epoch,
                    )
                    last_failure_reason = _provider_failure_reason(str(exc))
                    if candidate is not None and self._asr_session is candidate:
                        adopted_identity = self._capture_runtime_identity()
                        await self._handle_independent_asr_error(
                            adopted_identity.session_epoch,
                            adopted_identity.provider or "unknown",
                            status_code="ASR_INDEPENDENT_FAILED",
                            expected_identity=adopted_identity,
                            failure_reason=last_failure_reason,
                        )
                        return
                    failure_code = candidate.last_failure_code if candidate is not None else None
                    if candidate is not None:
                        try:
                            cleaned = await self._close_connect_candidate(candidate)
                        except Exception:
                            cleaned = False
                        if not cleaned or any(
                            not task.done()
                            for task in self._connect_cleanup_tasks_for_epoch(
                                identity.session_epoch
                            )
                        ):
                            break
                    if (operation.recovery is not None or failure_code is not None) and classify_failure(
                        failure_code or "ASR_INDEPENDENT_FAILED", source=FailureSource.CONNECT,
                    ) is not RecoveryDisposition.RETRY_CONNECT:
                        break
                    if not self._runtime_identity_matches(identity):
                        return
                    if lifecycle.snapshot.state is VoiceLifecycleState.PREWARMING:
                        lifecycle.transition(VoiceLifecycleEvent.CONNECT_FAILED)
                        identity = self._capture_runtime_identity()
                        await self._send_asr_lifecycle_state(
                            VoiceLifecycleState.BACKOFF,
                            provider=identity.provider or "unknown",
                            session_epoch=identity.session_epoch,
                            expected_identity=identity,
                        )
                        if not self._runtime_identity_matches(identity):
                            return
                    if attempt + 1 < max_attempts:
                        await asyncio.sleep(
                            min(
                                max(0.0, operation.deadline - time.monotonic()),
                                policy.connect_retry_cap_seconds,
                                policy.connect_retry_base_seconds * (2**attempt),
                            )
                        )
                        if not self._runtime_identity_matches(identity):
                            return
                        continue
            if not self._runtime_identity_matches(identity):
                return
            if lifecycle.snapshot.state is VoiceLifecycleState.BACKOFF:
                lifecycle.transition(VoiceLifecycleEvent.RETRIES_EXHAUSTED)
            await self._handle_independent_asr_error(
                identity.session_epoch,
                identity.provider or "unknown",
                status_code="ASR_RECOVERY_EXHAUSTED" if operation.recovery is not None else "ASR_INDEPENDENT_FAILED",
                expected_identity=identity,
                failure_reason=last_failure_reason,
            )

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
        """Retire detached resources under one budget, even if abort is cancelled.

        Lease release and transport close own different resources. Starting
        both ensures a stuck close cannot prevent the detector lease release.
        Every task remains in the runtime's cleanup registry until it finishes.
        """
        tasks: set[asyncio.Task[Any]] = set()
        if lease is not None:
            tasks.add(
                self._schedule_owned_cleanup(
                    lease.release(), name="independent-asr-abort-lease-release"
                )
            )
        if asr_session is not None:
            tasks.add(
                self._schedule_owned_cleanup(
                    asr_session.close(), name="independent-asr-abort-session-close"
                )
            )
        if not tasks:
            return
        try:
            await asyncio.wait(tasks, timeout=max(0.0, timeout))
        finally:
            pending = {task for task in tasks if not task.done()}
            for task in pending:
                task.cancel()
            if pending:
                _, remaining = await asyncio.wait(pending, timeout=0.1)
                for task in remaining:
                    # A provider may use its first cancellation to unwind a
                    # close handshake. Do not await a second unbounded join.
                    task.cancel()
                    logger.warning(
                        "[%s] detached ASR cleanup resisted cancellation: %s",
                        self.display_name,
                        task.get_name(),
                    )

    async def _close_transport_only(self) -> None:
        """Enter deep sleep while preserving microphone detection."""

        epoch = self._asr_session_epoch
        provider = self._asr_provider or "unknown"
        warm_task = self._asr_warm_expiry_task
        if warm_task is not None and warm_task is not asyncio.current_task():
            warm_task.cancel()
        self._asr_warm_expiry_task = None
        asr_session, self._asr_session = self._asr_session, None
        session_close_task = None
        if asr_session is not None:
            async def close_transport() -> None:
                try:
                    await asr_session.close()
                except Exception:
                    logger.warning(
                        "[%s] independent ASR transport-only close failed",
                        self.display_name,
                    )

            session_close_task = self._schedule_owned_cleanup(
                close_transport(),
                name="independent-asr-transport-close",
            )
        lifecycle = self._asr_lifecycle
        if lifecycle is not None:
            lifecycle.invalidate_transport()
            if lifecycle.snapshot.state in {
                VoiceLifecycleState.LOCAL_LISTEN,
                VoiceLifecycleState.WARM_IDLE,
            }:
                lifecycle.transition(VoiceLifecycleEvent.WARM_EXPIRED)
                identity = self._capture_runtime_identity()
                await self._send_asr_lifecycle_state(
                    VoiceLifecycleState.DEEP_SLEEP,
                    provider=provider,
                    session_epoch=epoch,
                    expected_identity=identity,
                )
        if session_close_task is not None:
            await asyncio.shield(session_close_task)

    def _schedule_transport_warm_expiry(
        self,
        epoch: int,
        *,
        expected_state: VoiceLifecycleState,
    ) -> None:
        task = self._asr_warm_expiry_task
        if task is not None:
            task.cancel()
        lifecycle = self._asr_lifecycle
        if lifecycle is None or not self._voice_input_resource_optimization_enabled:
            return
        if expected_state is VoiceLifecycleState.WARM_IDLE:
            ttl_ms = lifecycle.provider_policy.warm_transport_ms
        elif expected_state in {
            VoiceLifecycleState.LOCAL_LISTEN,
            VoiceLifecycleState.PREWARMING,
        }:
            ttl_ms = lifecycle.config.default_warm_transport_ms
        else:
            raise ValueError(
                "transport expiry requires local-listen, prewarming, or warm-idle"
            )
        session_ref = self._asr_session
        detector_ref = self._asr_detector
        transport_generation = lifecycle.snapshot.transport_generation

        def timer_is_current() -> bool:
            return bool(
                epoch == self._asr_session_epoch
                and self._asr_lifecycle is lifecycle
                and self._asr_session is session_ref
                and self._asr_detector is detector_ref
                and lifecycle.snapshot.transport_generation
                == transport_generation
            )

        async def expire() -> None:
            try:
                await asyncio.sleep(ttl_ms / 1_000)
                if (
                    not timer_is_current()
                    or lifecycle.snapshot.state is not expected_state
                ):
                    return
                if expected_state is VoiceLifecycleState.PREWARMING:
                    lease, self._asr_smart_turn_lease = (
                        self._asr_smart_turn_lease,
                        None,
                    )
                    if lease is not None:
                        await lease.release()
                    if not timer_is_current():
                        return
                    if detector_ref is not None:
                        await detector_ref.reset()
                    if (
                        not timer_is_current()
                        or lifecycle.snapshot.state
                        is not VoiceLifecycleState.PREWARMING
                    ):
                        return
                    lifecycle.transition(VoiceLifecycleEvent.PREWARM_EXPIRED)
                    self._asr_pending_speech_confirmed = False
                    self._asr_pending_speech_onset_at = None
                    self._asr_pending_detector_candidate = None
                    identity = self._capture_runtime_identity()
                    delivered = await self._send_asr_lifecycle_state(
                        VoiceLifecycleState.LOCAL_LISTEN,
                        provider=identity.provider or "unknown",
                        session_epoch=identity.session_epoch,
                        expected_identity=identity,
                    )
                    if (
                        not delivered
                        or not timer_is_current()
                        or lifecycle.snapshot.state
                        is not VoiceLifecycleState.LOCAL_LISTEN
                    ):
                        return
                await self._close_transport_only()
            except asyncio.CancelledError:
                return
            finally:
                if self._asr_warm_expiry_task is asyncio.current_task():
                    self._asr_warm_expiry_task = None

        warm_task = asyncio.create_task(
            expire(),
            name="independent-asr-warm-expiry",
        )
        warm_task.add_done_callback(self._log_asr_background_task_failure)
        self._asr_warm_expiry_task = warm_task

    def _schedule_provider_final_watchdog(
        self,
        epoch: int,
        lifecycle: VoiceInputLifecycleController,
        sealed_token: VoiceTransportToken,
    ) -> None:
        task = self._asr_final_watchdog_task
        if task is not None:
            task.cancel()
        timeout_s = lifecycle.provider_policy.provider_final_timeout_ms / 1_000
        warmup_timeout_s = (
            lifecycle.provider_policy.provider_warmup_timeout_ms / 1_000
        )

        def is_stale() -> bool:
            return bool(
                epoch != self._asr_session_epoch
                or self._asr_lifecycle is not lifecycle
                or self._asr_sealed_turn_token != sealed_token
                or lifecycle.snapshot.state is not VoiceLifecycleState.DRAINING
            )

        async def expire() -> None:
            try:
                sealed_at = time.monotonic()
                deadline = sealed_at + timeout_s
                status_code = "ASR_PROVIDER_FINAL_TIMEOUT"
                while True:
                    await asyncio.sleep(max(0.0, deadline - time.monotonic()))
                    if is_stale():
                        return
                    if warmup_timeout_s <= 0:
                        break
                    # One-off provider preparation (a local model loading or
                    # downloading) is not recognition time: wait it out within
                    # its own budget, then count the final timeout from the
                    # moment the provider became ready.
                    warmup_pending, completed_at = _provider_warmup_snapshot(
                        self._asr_session
                    )
                    now = time.monotonic()
                    if warmup_pending:
                        warmup_deadline = sealed_at + warmup_timeout_s
                        if now >= warmup_deadline:
                            # A decode queued behind another session's is
                            # not model preparation: its advice (download
                            # the model) would not apply.
                            kind = getattr(
                                self._asr_session, "provider_warmup_kind", "model"
                            )
                            if not kind:
                                # Ended since the snapshot: look again.
                                continue
                            status_code = (
                                "ASR_PROVIDER_QUEUE_TIMEOUT"
                                if kind == "queue"
                                else "ASR_PROVIDER_WARMUP_TIMEOUT"
                            )
                            break
                        deadline = min(
                            now + _PROVIDER_WARMUP_POLL_SECONDS,
                            warmup_deadline,
                        )
                        continue
                    if (
                        completed_at is not None
                        and completed_at + timeout_s > now
                    ):
                        deadline = completed_at + timeout_s
                        continue
                    break
                await self._handle_independent_asr_error(
                    epoch,
                    self._asr_provider or "unknown",
                    status_code=status_code,
                    expected_identity=self._capture_runtime_identity(
                        ingress_token=sealed_token.turn.ingress,
                        turn_token=sealed_token.turn,
                    ),
                )
            except asyncio.CancelledError:
                return

        watchdog_task = asyncio.create_task(
            expire(),
            name="independent-asr-provider-final-watchdog",
        )
        watchdog_task.add_done_callback(self._log_asr_background_task_failure)
        self._asr_final_watchdog_task = watchdog_task

    def _sync_provider_wire_metrics(
        self,
        asr_session: Any,
        *,
        fallback_audio_bytes: int = 0,
    ) -> None:
        lifecycle = self._asr_lifecycle
        if lifecycle is None:
            return
        cumulative_ms = getattr(asr_session, "provider_wire_audio_ms", None)
        if isinstance(cumulative_ms, int) and not isinstance(cumulative_ms, bool):
            delta_ms = max(0, cumulative_ms - self._asr_last_provider_wire_audio_ms)
            self._asr_last_provider_wire_audio_ms = max(
                self._asr_last_provider_wire_audio_ms,
                cumulative_ms,
            )
            if delta_ms:
                lifecycle.record_provider_wire_audio(delta_ms)
            return
        if (
            lifecycle.provider_policy.transport == "streaming"
            and fallback_audio_bytes > 0
        ):
            lifecycle.record_provider_wire_audio(
                fallback_audio_bytes * 1_000 // (16_000 * 2)
            )

    async def _forward_provider_local_activity(
        self, event: SpeechActivityEvent, epoch: int,
        *, wait_for_delivery: bool = True,
    ) -> bool:
        lifecycle = self._asr_lifecycle
        session = self._asr_session
        ingress = self._asr_current_ingress_token
        if (
            epoch != self._asr_session_epoch or lifecycle is None
            or not lifecycle.provider_policy.observes_local_activity
            or session is None or not getattr(session, "is_ready", False)
            or ingress is None or not self._ingress_token_matches(ingress)
        ):
            return False
        identity = self._capture_runtime_identity(ingress_token=ingress)
        try:
            if event is SpeechActivityEvent.CANDIDATE_PAUSE:
                # Place pause inside the audio FIFO: earlier PCM determines
                # its position, while later PCM cannot move that boundary.
                if not await self._asr_audio_dispatcher.signal_pause_after_audio(
                    session, wait_for_delivery=wait_for_delivery,
                ):
                    return False
            else:
                self._asr_audio_dispatcher.cancel_pending_pause_hints()
                active = event in {
                    SpeechActivityEvent.SPEECH_STARTED, SpeechActivityEvent.SPEECH_RESUMED,
                }
                if wait_for_delivery:
                    await session.signal_local_activity(speech_active=active)
                else:
                    session.signal_local_activity_nowait(speech_active=active)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            expected = isinstance(exc, RuntimeError) and str(exc) in {
                "ASR_ACTIVITY_HINT_BACKPRESSURE",
                "ASR_SESSION_NOT_READY: session is not ready",
            }
            logger.warning(
                "[%s] local ASR activity hint failed: category=%s type=%s",
                self.display_name,
                "backpressure_or_not_ready" if expected else "session_error",
                type(exc).__name__,
            )
            # The boolean below checks runtime ownership, not observer
            # delivery. An optional hint failure must not suppress detector
            # state changes or the following PCM frame.
        return self._runtime_identity_matches(identity)
    def _log_candidate_audio_failure(self, lifecycle, start_sample, end_sample) -> None:
        logger.warning(
            "ASR candidate audio rejected epoch=%s turn=%s reason=%s "
            "requested_start=%s requested_end=%s sealed_turn_boundary=%s ranges=%s",
            self._asr_session_epoch, lifecycle.snapshot.turn_id,
            lifecycle.admission_failure_reason, start_sample, end_sample,
            self._asr_committed_sample_end, lifecycle.admission_range_diagnostics,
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
                logger.warning(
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
                logger.warning(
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
            if not _uses_smart_turn_endpointing(lifecycle.provider_policy):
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
                except asyncio.CancelledError:
                    raise
                except Exception:
                    provider_fence = None
                    logger.warning(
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
            logger.debug(
                "[%s] independent ASR preview delivery failed",
                self.display_name,
            )

    async def _handle_independent_asr_final(
        self,
        text: str,
        epoch: int,
        provider: str,
    ) -> None:
        clean = str(text or "").strip()
        logger.info(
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
                if not _uses_smart_turn_endpointing(lifecycle_ref.provider_policy):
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
                        except asyncio.CancelledError:
                            raise
                        except Exception:
                            completion = None
                            logger.warning(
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
                    if watchdog is not None and watchdog is not asyncio.current_task():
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
            except asyncio.CancelledError:
                # Session shutdown may cancel this callback mid-release; the
                # pinned slot must not outlive it.
                await self._settle_pinned_final(
                    transcript_dispatcher, envelope, final_key, accepted_turn_token
                )
                raise
            except Exception:
                # The final is already accepted; a failed release must not
                # skip transcript delivery or pending-turn activation below.
                logger.warning(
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
        except asyncio.CancelledError:
            raise
        except Exception:
            await self._send_asr_status(
                "ASR_INDEPENDENT_INJECTION_FAILED",
                envelope.provider,
                session_epoch=ingress_token.session_epoch,
                expected_identity=identity,
            )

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
        try:
            await asr_session.close()
        except Exception:
            logger.warning(
                "[%s] independent ASR background close failed",
                self.display_name,
            )

    async def _announce_provider_preparing(
        self,
        asr_session: Any,
        provider: str,
        *,
        session_epoch: int,
        expected_identity: _AsrRuntimeIdentity,
    ) -> bool:
        """Tell the client a connected provider is still preparing.

        A provider may connect before it can recognize speech (a local model
        loading, or downloading on first use). Returns whether the runtime
        identity still matches, like ``_send_asr_status``; True with nothing
        sent when the provider is ready.
        """

        if not _provider_warmup_snapshot(asr_session)[0]:
            if getattr(self, "_asr_preparing_announced_epoch", None) == session_epoch:
                # PREPARING went out for this epoch, but its session was
                # replaced before PREPARED could: close that notice now.
                self._asr_preparing_announced_epoch = None
                return await self._send_asr_status(
                    "ASR_INDEPENDENT_PREPARED",
                    provider,
                    session_epoch=session_epoch,
                    expected_identity=expected_identity,
                )
            return self._runtime_identity_matches(expected_identity)
        delivered = await self._send_asr_status(
            "ASR_INDEPENDENT_PREPARING",
            provider,
            session_epoch=session_epoch,
            expected_identity=expected_identity,
            reason=_provider_warmup_reason(asr_session),
        )
        if delivered:
            self._asr_preparing_announced_epoch = session_epoch
            self._watch_provider_warmup(
                asr_session,
                provider,
                session_epoch=session_epoch,
                expected_identity=expected_identity,
            )
        return delivered

    def _watch_provider_warmup(
        self,
        asr_session: Any,
        provider: str,
        *,
        session_epoch: int,
        expected_identity: _AsrRuntimeIdentity,
    ) -> None:
        """Send ASR_INDEPENDENT_PREPARED once the announced warm-up ends.

        The client keeps its "preparing" notice up until then. Nothing is
        sent if the session or route changes first (its failure or teardown
        tells the client instead).
        """

        previous = self._asr_warmup_watch_task
        if previous is not None and not previous.done():
            previous.cancel()

        def still_this_session() -> bool:
            # The route moves on after start (lifecycle / route generations),
            # so this only asks whether the same provider session is current.
            return (
                self._asr_session is asr_session
                and self._asr_session_epoch == session_epoch
            )

        async def watch() -> None:
            try:
                while _provider_warmup_snapshot(asr_session)[0]:
                    await asyncio.sleep(_PROVIDER_WARMUP_POLL_SECONDS)
                    if not still_this_session():
                        return
                if not still_this_session():
                    return
                current = self._capture_runtime_identity()
                if current.session_epoch != session_epoch:
                    return
                if await self._send_asr_status(
                    "ASR_INDEPENDENT_PREPARED",
                    provider,
                    session_epoch=session_epoch,
                    expected_identity=current,
                ):
                    if self._asr_preparing_announced_epoch == session_epoch:
                        self._asr_preparing_announced_epoch = None
            except asyncio.CancelledError:
                return
            finally:
                if self._asr_warmup_watch_task is asyncio.current_task():
                    self._asr_warmup_watch_task = None

        task = asyncio.create_task(
            watch(), name="independent-asr-warmup-watch"
        )
        task.add_done_callback(self._log_asr_background_task_failure)
        self._asr_warmup_watch_task = task
    def _recovery_is_current(self, operation: _AsrRecoveryOperation) -> bool:
        identity = operation.identity
        return bool(
            self._asr_recovery is operation
            and identity.start_generation == self._asr_start_generation
            and identity.session_epoch == self._asr_session_epoch
            and identity.audio_generation == self._asr_audio_generation
            and self._asr_lifecycle is identity.lifecycle
            and self._asr_detector is identity.detector
            and self._asr_session_factory is identity.session_factory
            and self._asr_current_ingress_token == operation.ingress
            and self._ingress_token_matches(operation.ingress)
        )

    async def _emit_recovery_status(self, operation: _AsrRecoveryOperation, code: str) -> None:
        if not self._recovery_is_current(operation):
            return
        event = AsrStatusEvent(
            code=code, provider=operation.identity.provider or "unknown",
            session_epoch=operation.identity.session_epoch,
            recovery_id=operation.sequence,
            recovery_session_epoch=operation.ingress.session_epoch,
            lease_generation=operation.ingress.lease_generation,
            route_generation=operation.ingress.route_generation,
            buffering=True,
        )
        logger.info("[asr-recovery] recovery_id=%s session_epoch=%s failure_code=%s "
                    "status=%s attempt=%s",
                    operation.sequence, operation.ingress.session_epoch,
                    operation.failure_code, code, self._asr_recovery_budget.attempts_used)
        try:
            async with asyncio.timeout(1.0):
                await self._callbacks.on_status(event)
        except Exception:
            logger.warning("[asr-recovery] recovery_id=%s status_delivery_failed=true", operation.sequence)

    def _stop_recovery_input(self, operation: _AsrRecoveryOperation) -> None:
        operation.failed = True
        operation.connect_allowed = False
        self._asr_audio_dispatcher.abort()
        connect = getattr(self, "_asr_connect_operation", None)
        if connect is not None and connect.recovery is operation:
            if connect.task is not None and connect.task is not asyncio.current_task():
                connect.task.cancel()

    async def _begin_asr_recovery(
        self, epoch: int, provider: str, code: str,
        expected_identity: _AsrRuntimeIdentity | None,
        source: FailureSource,
    ) -> bool:
        boundary = time.monotonic()
        failure_started = (
            self._asr_session.failure_started_at
            if source is FailureSource.PROVIDER and self._asr_session is not None
            else None
        )
        if source is FailureSource.PROVIDER and isinstance(failure_started, (float, int)):
            boundary = min(boundary, failure_started)
        deadline = boundary + self._asr_recovery_budget.total_seconds
        try:
            async with asyncio.timeout(max(0.0, deadline - time.monotonic())):
                return await self._claim_asr_recovery(
                    epoch, provider, code, expected_identity, source, deadline,
                )
        except TimeoutError:
            return False

    async def _claim_asr_recovery(
        self, epoch: int, provider: str, code: str,
        expected_identity: _AsrRuntimeIdentity | None,
        source: FailureSource, deadline: float,
    ) -> bool:
        async with self._asr_final_lock:
            if epoch != self._asr_session_epoch or (
                expected_identity is not None and not self._runtime_identity_matches(expected_identity)
            ):
                return True
            if source is FailureSource.RUNTIME and code == "ASR_PROVIDER_FINAL_TIMEOUT" and (
                self._asr_lifecycle is None
                or self._asr_lifecycle.snapshot.state is not VoiceLifecycleState.DRAINING
                or self._asr_sealed_turn_token is None
            ):
                return True  # The accepted final won the same settlement lock.
            if self._asr_recovery is not None:
                # A new adopted transport failing before READY is a failed
                # replacement, never permission to start another retry budget.
                return False
            ingress = self._asr_current_ingress_token
            lifecycle = self._asr_lifecycle
            if (ingress is None or not self._ingress_token_matches(ingress)
                    or lifecycle is None or self._asr_detector is None
                    or self._asr_session_factory is None
                    or lifecycle.snapshot.state in {VoiceLifecycleState.BLOCKED, VoiceLifecycleState.SUSPENDED}):
                return False
            self._asr_recovery_sequence += 1
            operation = _AsrRecoveryOperation(
                sequence=self._asr_recovery_sequence,
                identity=self._capture_runtime_identity(ingress_token=ingress),
                ingress=ingress, old_session=self._asr_session,
                deadline=deadline,
                failure_code=code, quiet=asyncio.Event(), input_ready=asyncio.Event(),
            )
            self._asr_recovery_budget.begin(deadline - self._asr_recovery_budget.total_seconds)
            self._asr_recovery = operation
            logger.info("[asr-recovery] recovery_id=%s failure_code=%s failure_stage=%s "
                        "endpoint_received=%s uploaded_audio_ms=%s pending_audio_bytes=%s",
                        operation.sequence, code, source.value,
                        self._asr_sealed_turn_token is not None,
                        getattr(operation.old_session, "provider_wire_audio_ms", 0),
                        lifecycle.pending_connect_bytes)
            # A connection callback can no longer adopt its old final. The
            # accepted final queue keeps its ingress identity until drained.
            self._asr_session = None
            self._asr_audio_dispatcher.abort()
            self._asr_detector_dispatcher.invalidate_all()
            for name in ("_asr_transport_task", "_asr_final_watchdog_task", "_asr_warm_expiry_task"):
                task = getattr(self, name, None)
                setattr(self, name, None)
                if task is not None and task is not asyncio.current_task():
                    task.cancel()
            if getattr(self._asr_detector, "recovery_boundary_ready", False):
                operation.quiet.set()
            operation.task = asyncio.create_task(
                self._run_asr_recovery(operation), name="independent-asr-fault-recovery",
            )
            operation.task.add_done_callback(self._log_asr_background_task_failure)
            return True

    async def _observe_recovery_input(
        self, operation: _AsrRecoveryOperation, frame: ProcessedVoiceFrame,
        ingress: VoiceIngressToken,
    ) -> AsrSubmitResult:
        if not self._recovery_is_current(operation) or ingress != operation.ingress:
            return AsrSubmitResult(AsrSubmitStatus.STALE)
        if operation.failed:
            # Failure was already made visible; never retain or upload frames
            # racing the frontend's pause while accepted Core delivery finishes.
            return AsrSubmitResult(AsrSubmitStatus.ACCEPTED)
        # Keep local VAD alive to observe the end of the failed sentence. Its
        # already-uploaded prefix and remaining tail must not become a new turn.
        if not operation.quiet.is_set():
            result = await operation.identity.detector.feed(
                frame.pcm16, speech_probability=frame.speech_probability,
                rnnoise_available=frame.rnnoise_available,
                rnnoise_evidence=frame.rnnoise_evidence, ingress_token=ingress,
            )
            if not self._recovery_is_current(operation):
                return AsrSubmitResult(AsrSubmitStatus.STALE)
            if not result.throttle_available or not result.endpointing_available:
                await self._handle_independent_asr_error(
                    ingress.session_epoch, self._asr_provider or "unknown",
                    status_code="ASR_ENDPOINTING_FAILED", allow_recovery=False,
                )
                return AsrSubmitResult(AsrSubmitStatus.UNAVAILABLE)
            if getattr(operation.identity.detector, "recovery_boundary_ready", False):
                operation.quiet.set()
            return AsrSubmitResult(AsrSubmitStatus.ACCEPTED)
        # Serialize the first fresh frame behind detector reset. The existing
        # upstream PCM queue remains bounded; no second recovery audio queue.
        try:
            async with asyncio.timeout(max(0.0, operation.deadline - time.monotonic())):
                await operation.input_ready.wait()
        except TimeoutError:
            return AsrSubmitResult(AsrSubmitStatus.UNAVAILABLE)
        if not self._recovery_is_current(operation):
            if not (
                operation.completed and self._asr_recovery is None
                and self._asr_start_generation == operation.identity.start_generation
                and self._asr_lifecycle is operation.identity.lifecycle
                and self._ingress_token_matches(ingress)
            ):
                return AsrSubmitResult(AsrSubmitStatus.STALE)
        return await self.submit(frame, ingress_token=ingress)

    async def _run_asr_recovery(self, operation: _AsrRecoveryOperation) -> None:
        started = time.monotonic()
        old_closed = False
        try:
            async with asyncio.timeout(max(0.0, operation.deadline - time.monotonic())):
                await self._emit_recovery_status(operation, "ASR_RECOVERY_STARTED")
                if not self._recovery_is_current(operation):
                    return
                await self._asr_transcript_dispatcher.wait_idle()
                if not self._recovery_is_current(operation):
                    return
                # Final acceptance and recovery retirement share the same lock.
                # Only an unaccepted reservation may be released here.
                async with self._asr_final_lock:
                    if not self._recovery_is_current(operation):
                        return
                    reserved = self._asr_reserved_final_key
                    if reserved is not None:
                        self._asr_transcript_dispatcher.release(reserved)
                    operation.abandoned = self._reset_asr_turn_state()
                    self._asr_current_ingress_token = operation.ingress
                    operation.identity.lifecycle.invalidate_audio()
                    operation.identity.lifecycle.invalidate_transport()
                if operation.abandoned is not None:
                    await self._notify_asr_turn_abandoned(operation.abandoned)
                    if not self._recovery_is_current(operation):
                        return
                    await self._emit_recovery_status(operation, "ASR_TURN_INCOMPLETE")
                if not self._recovery_is_current(operation):
                    return
                if operation.old_session is not None:
                    old_closed = await self._close_connect_candidate(operation.old_session)
                    if not old_closed:
                        raise RuntimeError("ASR_RECOVERY_RETIRE_FAILED")
                if not self._recovery_is_current(operation):
                    return
                await operation.quiet.wait()
                if not self._recovery_is_current(operation):
                    return
                lease, self._asr_smart_turn_lease = self._asr_smart_turn_lease, None
                if lease is not None:
                    await lease.release()
                    if not self._recovery_is_current(operation):
                        return
                await operation.identity.detector.reset()
                if not self._recovery_is_current(operation):
                    return
                operation.identity.lifecycle.transition(VoiceLifecycleEvent.SOFT_WAKE)
                operation.connect_allowed = True
                operation.input_ready.set()
                connect_task = self._ensure_transport_restart_task(max_attempts=2)
                await asyncio.shield(connect_task)
                if not self._recovery_is_current(operation):
                    return
                if self._asr_session is None or not getattr(self._asr_session, "is_ready", False):
                    raise RuntimeError("ASR_RECOVERY_NOT_READY")
                await self._emit_recovery_status(operation, "ASR_RECOVERY_READY")
                if not self._recovery_is_current(operation):
                    return
                logger.info("[asr-recovery] recovery_id=%s attempt=%s elapsed_ms=%s result=ready",
                            operation.sequence, self._asr_recovery_budget.attempts_used,
                            int((time.monotonic() - started) * 1000))
                operation.completed = True
                self._asr_recovery = None
        except asyncio.CancelledError:
            raise
        except Exception:
            if self._recovery_is_current(operation):
                self._stop_recovery_input(operation)
                await self._emit_recovery_status(operation, "ASR_RECOVERY_FAILED")
                if not self._recovery_is_current(operation):
                    return
                # Recovery has ended at its deadline. An already accepted
                # Core delivery is a different operation and must keep its
                # existing lifetime, including its normal failure handling.
                # Do not extend the recovery or start any replacement worker.
                if self._asr_transcript_dispatcher.has_pending_delivery:
                    def finalize_failed_route() -> None:
                        if self._recovery_is_current(operation):
                            identity = self._capture_runtime_identity(ingress_token=operation.ingress)
                            self._schedule_owned_cleanup(
                                self._handle_independent_asr_error(
                                    operation.ingress.session_epoch,
                                    operation.identity.provider or "unknown",
                                    status_code="ASR_RECOVERY_EXHAUSTED", allow_recovery=False,
                                    expected_identity=identity,
                                ), name="asr-recovery-final-delivery-settled",
                            )
                    self._asr_transcript_dispatcher.when_idle(finalize_failed_route)
                    return
                await self._handle_independent_asr_error(
                    operation.ingress.session_epoch, operation.identity.provider or "unknown",
                    status_code="ASR_RECOVERY_EXHAUSTED", allow_recovery=False,
                )
        finally:
            operation.input_ready.set()
            if not old_closed and operation.old_session is not None:
                self._schedule_owned_cleanup(
                    self._close_asr_session(operation.old_session),
                    name="asr-recovery-retired-transport",
                )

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
        if code == "ASR_INDEPENDENT_READY" and self._asr_recovery is not None:
            return self._runtime_identity_matches(expected_identity)
        if (
            session_epoch != expected_identity.session_epoch
            or not self._runtime_identity_matches(expected_identity)
        ):
            return False
        try:
            await self._callbacks.on_status(
                AsrStatusEvent(
                    code=code,
                    provider=provider,
                    session_epoch=session_epoch,
                    ingress_token=ingress_token,
                    reason=reason,
                )
            )
        except Exception:
            logger.debug(
                "[%s] independent ASR status delivery failed",
                self.display_name,
            )
        return self._runtime_identity_matches(expected_identity)

    async def _send_asr_lifecycle_state(
        self,
        state: VoiceLifecycleState,
        *,
        provider: str,
        session_epoch: int,
        expected_identity: _AsrRuntimeIdentity,
        reason: str = "",
    ) -> bool:
        if (
            session_epoch != expected_identity.session_epoch
            or not self._runtime_identity_matches(expected_identity)
        ):
            return False
        try:
            recovery = self._asr_recovery_failure_notice if state is VoiceLifecycleState.BLOCKED else None
            await self._callbacks.on_lifecycle(
                AsrLifecycleNotification(
                    state=state.value,
                    provider=provider,
                    session_epoch=session_epoch,
                    reason=reason,
                    recovery_id=recovery.sequence if recovery else None,
                    recovery_session_epoch=recovery.ingress.session_epoch if recovery else None,
                    lease_generation=recovery.ingress.lease_generation if recovery else None,
                    route_generation=recovery.ingress.route_generation if recovery else None,
                )
            )
        except Exception:
            logger.debug(
                "[%s] ASR lifecycle status delivery failed",
                self.display_name,
            )
        return self._runtime_identity_matches(expected_identity)
