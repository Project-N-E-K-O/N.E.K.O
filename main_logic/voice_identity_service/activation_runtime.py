"""Runtime coordinator for Owner-activated voice sessions."""

from __future__ import annotations

import asyncio
from collections import Counter, deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
import logging
import math
import os
import time
import uuid
from itertools import islice

from main_logic.voice_input.activation import (
    ActivationDecision,
    ActivationGeneration,
    ActivationState,
    AudioFrame,
    OutputCommit,
    VerificationRequest,
    VerificationResultKind,
    VoiceActivationController,
    WakeWordDetector,
    WakeWordBatchResult,
)

from .activation_scoring import (
    ActivationScoreIdentity,
    ActivationScoreStatus,
    CampPlusActivationScorer,
)
from main_logic.voice_input.wake_word.errors import safe_wake_word_reason


ActivationOutput = Callable[[AudioFrame], Awaitable[OutputCommit]]
ActivationStatusCallback = Callable[[ActivationDecision], None]


logger = logging.getLogger(__name__)

_OUTPUT_RETRY_DELAY_SECONDS = 0.25
_WAKE_BATCH_SAMPLES = 640
_WAKE_DIRECT_SAMPLES = 512
_WAKE_BATCH_FRAMES = 16
_WAKE_BATCH_WAIT = 0.030


@dataclass(frozen=True, slots=True)
class _WakeQueuedFrame:
    frame: AudioFrame
    epoch: int
    enqueued_at: float


@dataclass(slots=True)
class _CandidateTail:
    start_sequence: int
    start_sample: int
    end_sequence: int
    sample_rate: int
    voice_samples: int
    last_voice_end_at: float



@dataclass(frozen=True, slots=True)
class VoiceSessionActivationRuntimeConfig:
    owner_similarity_threshold: float = 0.40
    first_checkpoint_seconds: float = 1.5
    second_checkpoint_seconds: float = 3.0
    candidate_silence_seconds: float = 0.5
    shutdown_timeout_seconds: float = 1.0
    wake_queue_bytes: int = 256_000
    wake_batching_enabled: bool = True

    def __post_init__(self) -> None:
        if (
            not math.isfinite(self.owner_similarity_threshold)
            or not -1.0 <= self.owner_similarity_threshold <= 1.0
        ):
            raise ValueError("owner_similarity_threshold must be within [-1, 1]")
        if self.first_checkpoint_seconds <= 0:
            raise ValueError("first_checkpoint_seconds must be positive")
        if self.second_checkpoint_seconds <= self.first_checkpoint_seconds:
            raise ValueError("second checkpoint must follow first checkpoint")
        if self.candidate_silence_seconds <= 0:
            raise ValueError("candidate_silence_seconds must be positive")
        if self.shutdown_timeout_seconds <= 0:
            raise ValueError("shutdown_timeout_seconds must be positive")
        if type(self.wake_batching_enabled) is not bool:
            raise TypeError("wake_batching_enabled must be bool")
        if type(self.wake_queue_bytes) is not int or self.wake_queue_bytes <= 0:
            raise ValueError("wake_queue_bytes must be a positive integer")


class VoiceSessionActivationRuntime:
    """Drive scoring and the single output writer around the pure controller."""

    def __init__(
        self,
        generation: ActivationGeneration,
        scorer: CampPlusActivationScorer,
        output: ActivationOutput,
        *,
        controller: VoiceActivationController | None = None,
        config: VoiceSessionActivationRuntimeConfig | None = None,
        status_callback: ActivationStatusCallback | None = None,
        enabled: bool = True,
        wake_detector: WakeWordDetector | None = None,
    ) -> None:
        if not callable(output):
            raise TypeError("output must be callable")
        if status_callback is not None and not callable(status_callback):
            raise TypeError("status_callback must be callable or None")
        if type(enabled) is not bool:
            raise TypeError("enabled must be bool")
        self._generation = generation
        self._scorer = scorer
        self._output = output
        self._controller = controller or VoiceActivationController()
        self._config = config or VoiceSessionActivationRuntimeConfig()
        self._status_callback = status_callback
        self._status_callback_failure_logged = False
        self._enabled = enabled
        self._lock = asyncio.Lock()
        self._verification_task: asyncio.Task[None] | None = None
        self._pending_verification_request: VerificationRequest | None = None
        self._wake_detector = wake_detector
        self._wake_ready = False
        self._wake_close_complete = False
        self._wake_task: asyncio.Task[None] | None = None
        self._wake_queue: deque[_WakeQueuedFrame] = deque()
        self._wake_changed = asyncio.Event()
        self._wake_queue_bytes = 0
        self._wake_inflight_bytes = 0
        # Frames received while the scorer / wake detector is preparing must
        # still be offered to the detector once the runtime enters WAITING.
        # Keep a separate bounded copy because the controller's buffer is also
        # the source for speaker verification and replay.
        self._wake_prepare_backlog: deque[tuple[AudioFrame, float]] = deque()
        self._wake_prepare_backlog_bytes = 0
        self._wake_epoch: int | None = None
        self._output_task: asyncio.Task[None] | None = None
        self._output_retry_task: asyncio.Task[None] | None = None
        self._output_retry_requested = False
        self._output_retry_attempted = False
        self._output_pause_owner: object | None = None
        self._output_resumed_owner: object | None = None
        self._output_failure_reason: str | None = None
        self._capture_progress_provider: Callable[[], float | None] | None = None
        self._capture_blocked_since: float | None = None
        self._capture_progress_failure: ActivationDecision | None = None
        self._idle_task: asyncio.Task[None] | None = None
        # Wakes the idle timer when it must look again (state left active, closing, or a
        # first voice frame gave it a deadline to sleep until).
        self._idle_wake = asyncio.Event()
        self._idle_waiting_indefinitely = False
        self._close_completion: asyncio.Future[None] | None = None
        self._close_recovery_task: asyncio.Task[None] | None = None
        self._shutdown_tasks: tuple[asyncio.Task[None], ...] = ()
        self._scorer_close_complete = False
        self._closed = False
        self._candidate_start_sequence: int | None = None
        self._candidate_start_sample: int | None = None
        self._candidate_end_sequence: int | None = None
        self._candidate_voice_samples = 0
        self._candidate_sample_rate: int | None = None
        self._candidate_retry_tail: _CandidateTail | None = None
        self._last_voice_end_at: float | None = None
        self._attempted_checkpoints: set[float] = set()
        self._waiting_reason: str | None = None
        self._candidate_diagnostic_id = uuid.uuid4().hex[:12]
        self._candidate_diagnostic_next_at = 0.0
        self._candidate_diagnostic_totals: Counter[str] = Counter()
        self._controller.start(generation, enabled=enabled)

    @property
    def state(self) -> ActivationState:
        return self._controller.state

    @property
    def generation(self) -> ActivationGeneration:
        return self._generation

    @property
    def pending_output_bytes(self) -> int:
        return self._controller.pending_output_bytes

    @property
    def verification_inflight(self) -> bool:
        return self._controller.verification_inflight

    @property
    def last_voice_at(self) -> float | None:
        return self._controller.last_voice_at

    @property
    def idle_deadline(self) -> float | None:
        return self._controller.idle_deadline

    @property
    def output_inflight(self) -> bool:
        return self._output_task is not None and not self._output_task.done()

    @property
    def output_paused(self) -> bool:
        return self._output_pause_owner is not None

    def set_capture_progress_provider(
        self, callback: Callable[[], float | None]
    ) -> None:
        """Read the oldest input still awaiting local capture-ordered processing."""
        if not callable(callback):
            raise TypeError("capture progress provider must be callable")
        self._capture_progress_provider = callback

    async def pause_output(self, owner: object, *, deadline: float) -> bool:
        """Stop new claims, then settle the existing writer outside the lock.

        Cancellation/timeout leaves the barrier owned by the caller. It never
        cancels an uncertain network write or implicitly rolls it back.
        """
        if owner is None or not math.isfinite(deadline):
            raise ValueError("valid output owner and deadline required")
        async with self._lock:
            if self._closed or self.state in {
                ActivationState.DISABLED,
                ActivationState.CLOSED,
                ActivationState.UNAVAILABLE,
            }:
                return False
            if (
                self._output_pause_owner is not None
                and self._output_pause_owner is not owner
            ):
                return False
            self._output_pause_owner = owner
            self._output_resumed_owner = None
            task = self._output_task
        if task is not None and not task.done():
            remaining = max(0.0, deadline - asyncio.get_running_loop().time())
            done, _ = await asyncio.wait({task}, timeout=remaining)
            if not done:
                return False
            self._consume_task_result(task)
        async with self._lock:
            return (
                not self._closed
                and self._output_pause_owner is owner
                and self.state
                not in {ActivationState.UNAVAILABLE, ActivationState.CLOSED}
                and not self.output_inflight
                and asyncio.get_running_loop().time() <= deadline
            )

    async def resume_output(self, owner: object) -> bool:
        async with self._lock:
            if (
                owner is None
                or self._output_pause_owner is not owner
                or self._closed
                or self.output_inflight
                or self.state in {ActivationState.UNAVAILABLE, ActivationState.CLOSED}
            ):
                return False
            self._output_pause_owner = None
            self._output_resumed_owner = owner
            self._ensure_output_task_locked()
            return True

    def complete_output_handoff(self, owner: object) -> bool:
        """Release a successful Core ticket in the same event-loop commit step."""
        if (
            owner is None
            or self._closed
            or self._output_pause_owner is not None
            or self._output_resumed_owner is not owner
        ):
            return False
        self._output_resumed_owner = None
        return True

    async def fail_output(self, owner: object, reason: str) -> None:
        async with self._lock:
            if (
                owner is None
                or self._closed
                or not (
                    self._output_pause_owner is owner
                    or (
                        self._output_pause_owner is None
                        and self._output_resumed_owner is owner
                    )
                )
            ):
                return
            # Core may discover an expired/revoked ticket immediately after
            # resume. Keep that exact owner revocable until its final commit,
            # without granting older tickets authority over the next pause.
            self._output_pause_owner = owner
            self._output_resumed_owner = None
            self._output_failure_reason = reason or "output_handoff_failed"
            self._publish(
                self._controller.mark_unavailable(
                    self._generation, self._output_failure_reason
                )
            )

    def _qualification_now_locked(self, now: float | None = None) -> float:
        self._capture_progress_failure = None
        current = self._controller.monotonic_now() if now is None else float(now)
        provider = self._capture_progress_provider
        deadline = self._controller.idle_deadline
        if provider is None or deadline is None:
            self._capture_blocked_since = None
            return current
        try:
            pending = provider()
            if pending is not None and not math.isfinite(pending):
                raise ValueError("invalid capture watermark")
        except Exception:
            self._capture_progress_failure = self._controller.mark_unavailable(
                self._generation, "capture_progress_invalid"
            )
            return current
        if pending is None or pending >= deadline or current < deadline:
            self._capture_blocked_since = None
            return current
        if self._capture_blocked_since is None:
            self._capture_blocked_since = current
        if current - self._capture_blocked_since >= 5.0:
            self._capture_progress_failure = self._controller.mark_unavailable(
                self._generation, "capture_progress_timeout"
            )
            return current
        return min(current, pending)

    async def prepare(self) -> ActivationDecision:
        if not self._enabled:
            return self._publish(self._controller.disable())
        status = await self._scorer.prepare()
        wake_error = None
        if status is ActivationScoreStatus.READY and self._wake_detector is not None:
            async with self._lock:
                if self._closed:
                    return self._publish(self._controller.close())
            try:
                await self._wake_detector.prepare()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                reason = safe_wake_word_reason(exc)
                wake_error = "wake_word_prepare_failed" if reason == "WAKE_WORD_WORKER_FAILED" else reason
        async with self._lock:
            if self._closed:
                return self._publish(self._controller.close())
            if self._output_failure_reason is not None:
                return self._publish(
                    self._controller.mark_unavailable(
                        self._generation, self._output_failure_reason
                    )
                )
            if status is ActivationScoreStatus.READY:
                if wake_error:
                    self._wake_ready = False
                    self._clear_wake_prepare_backlog_locked()
                    return self._publish(
                        self._controller.mark_unavailable(
                            self._generation,
                            wake_error,
                        )
                    )
                self._wake_ready = self._wake_detector is not None
                decision = self._controller.mark_ready(self._generation)
                if self._wake_ready and not self._flush_wake_prepare_backlog_locked():
                    self._wake_ready = False
                    return self._publish(
                        self._controller.mark_unavailable(
                            self._generation,
                            "wake_word_queue_overflow",
                        )
                    )
                return self._publish(decision)
            return self._publish(
                self._controller.mark_unavailable(
                    self._generation,
                    status.value,
                )
            )

    async def mark_unavailable(self, reason: str) -> ActivationDecision:
        """Publish a terminal preparation failure before retiring the runtime."""
        async with self._lock:
            if self._closed:
                return self._publish(self._controller.close())
            self._clear_wake_prepare_backlog_locked()
            return self._publish(
                self._controller.mark_unavailable(self._generation, reason)
            )

    async def feed(
        self,
        frame: AudioFrame,
        *,
        voice_activity: bool,
    ) -> ActivationDecision:
        request: VerificationRequest | None = None
        async with self._lock:
            if self._closed:
                return self._publish(self._controller.close())
            decision = self._controller.ingest(frame, voice_activity=voice_activity)
            buffered_frame = decision.reason == "frame_buffered"
            if decision.state is ActivationState.UNAVAILABLE:
                self._clear_wake_prepare_backlog_locked()
            if (
                decision.reason == "frame_buffered"
                and decision.state is ActivationState.PREPARING
            ):
                if not self._queue_wake_prepare_frame_locked(frame):
                    return self._publish(
                        self._controller.mark_unavailable(
                            self._generation,
                            "wake_word_queue_overflow",
                        )
                    )
                self._advance_candidate(
                    frame,
                    voice_activity=voice_activity,
                    allow_verification=False,
                )
            elif decision.reason == "frame_buffered" and decision.state in {
                ActivationState.WAITING,
                ActivationState.VERIFYING,
            }:
                if not self._enqueue_wake_locked(frame):
                    return self._publish(
                        self._controller.mark_unavailable(
                            self._generation,
                            "wake_word_queue_overflow",
                        )
                    )
                candidate_decision = self._advance_candidate(frame, voice_activity=voice_activity)
                if candidate_decision is not None:
                    decision = candidate_decision
                    request = decision.verification_request
            elif decision.state in {ActivationState.ACTIVE, ActivationState.REPLAYING}:
                self._clear_candidate()
            if (
                decision.state is ActivationState.WAITING
                and decision.reason == "frame_buffered"
                and self._waiting_reason is not None
            ):
                decision = replace(decision, reason=self._waiting_reason)
            if buffered_frame:
                self._log_candidate_progress(frame, voice_activity, request is not None)
            decision = self._publish(decision)
            self._ensure_output_task_locked()
            self._ensure_idle_task_locked()
            if request is not None:
                self._ensure_verification_task_locked(request)
            return decision

    async def tick(self, *, now: float | None = None) -> ActivationDecision:
        async with self._lock:
            current = self._qualification_now_locked(now)
            decision = self._capture_progress_failure or self._controller.tick(current)
            if decision.state is ActivationState.UNAVAILABLE:
                self._clear_wake_prepare_backlog_locked()
            if decision.state is ActivationState.WAITING:
                self._clear_candidate()
            return self._publish(decision)

    async def close(self) -> None:
        completion = self._close_completion
        if completion is not None:
            await asyncio.shield(completion)
            return

        completion = asyncio.get_running_loop().create_future()
        self._close_completion = completion
        try:
            await self._close()
        except asyncio.CancelledError:
            self._close_recovery_task = asyncio.create_task(
                self._recover_close(completion),
                name="voice-session-activation-close-recovery",
            )
            raise
        except BaseException as error:
            completion.set_exception(error)
            completion.exception()
            raise
        else:
            completion.set_result(None)

    async def _recover_close(self, completion: asyncio.Future[None]) -> None:
        try:
            await self._close()
        except BaseException as error:
            completion.set_exception(error)
            completion.exception()
            try:
                logger.warning("Voice activation cleanup recovery failed")
            except Exception:
                pass
        else:
            completion.set_result(None)

    async def _close(self) -> None:
        async with self._lock:
            if not self._closed:
                self._closed = True
                self._idle_wake.set()
                self._output_pause_owner = None
                self._output_resumed_owner = None
                self._publish(self._controller.close())
                self._shutdown_tasks = tuple(
                    task
                    for task in (
                        self._verification_task,
                        self._output_task,
                        self._output_retry_task,
                        self._idle_task,
                        self._wake_task,
                    )
                    if task is not None
                )
            shutdown_tasks = self._shutdown_tasks
            self._clear_wake_queue_locked()
            self._clear_wake_prepare_backlog_locked()
            self._pending_verification_request = None
        for task in shutdown_tasks:
            if not task.done():
                task.cancel()
        close_error: BaseException | None = None
        if self._wake_detector is not None and not self._wake_close_complete:
            try:
                await self._wake_detector.close()
            except asyncio.CancelledError:
                raise
            except BaseException as error:
                close_error = error
            else:
                self._wake_close_complete = True
        if not self._scorer_close_complete:
            try:
                await self._scorer.close()
            except asyncio.CancelledError:
                raise
            except BaseException as error:
                close_error = error
            else:
                self._scorer_close_complete = True
        await self._join_tasks(
            shutdown_tasks,
            timeout_seconds=self._config.shutdown_timeout_seconds,
        )
        if close_error is not None:
            raise close_error

    def _advance_candidate(
        self,
        frame: AudioFrame,
        *,
        voice_activity: bool,
        allow_verification: bool = True,
    ) -> ActivationDecision | None:
        if voice_activity:
            if (
                self._last_voice_end_at is not None
                and frame.captured_at - self._last_voice_end_at
                >= self._config.candidate_silence_seconds
            ):
                self._clear_candidate("capture_gap")
            if self._candidate_start_sequence is None:
                self._candidate_start_sequence = frame.sequence
                self._candidate_start_sample = frame.sample_start
                self._candidate_sample_rate = frame.sample_rate
                self._attempted_checkpoints.clear()
            self._candidate_voice_samples += frame.sample_end - frame.sample_start
            self._last_voice_end_at = frame.captured_end_at
            if self._config.second_checkpoint_seconds in self._attempted_checkpoints:
                tail = self._candidate_retry_tail
                if tail is None:
                    self._candidate_retry_tail = _CandidateTail(
                        frame.sequence, frame.sample_start, frame.sequence,
                        frame.sample_rate, frame.sample_end - frame.sample_start,
                        frame.captured_end_at,
                    )
                else:
                    tail.voice_samples += frame.sample_end - frame.sample_start
                    tail.last_voice_end_at = frame.captured_end_at
        elif (
            self._last_voice_end_at is not None
            and frame.captured_end_at - self._last_voice_end_at
            >= self._config.candidate_silence_seconds
        ):
            self._clear_candidate("speech_gap")
            return None

        if self._candidate_start_sequence is not None:
            self._candidate_end_sequence = frame.sequence
        if self._candidate_retry_tail is not None:
            self._candidate_retry_tail.end_sequence = frame.sequence
        if not allow_verification:
            return None
        return self._request_candidate_verification()

    def _request_candidate_verification(self) -> ActivationDecision | None:
        start_sequence = self._candidate_start_sequence
        start_sample = self._candidate_start_sample
        end_sequence = self._candidate_end_sequence
        sample_rate = self._candidate_sample_rate
        if start_sequence is None or start_sample is None or end_sequence is None or sample_rate is None:
            return None
        duration = self._candidate_voice_samples / sample_rate
        checkpoint = next(
            (
                value
                for value in (
                    self._config.first_checkpoint_seconds,
                    self._config.second_checkpoint_seconds,
                )
                if duration >= value and value not in self._attempted_checkpoints
            ),
            None,
        )
        if checkpoint is None:
            return None
        decision = self._controller.request_verification(
            candidate_start_sequence=start_sequence,
            candidate_end_sequence=end_sequence,
        )
        if decision.reason == "candidate_unavailable":
            # Cold preparation can outlast the bounded PCM cache. Start a new
            # candidate on subsequent speech; evicted evidence cannot consume
            # either scoring checkpoint or contribute to the new duration.
            self._clear_candidate("candidate_unavailable")
        elif decision.reason in {"verification_started", "verification_queued"}:
            self._attempted_checkpoints.add(checkpoint)
        return decision

    def _ensure_verification_task_locked(self, request: VerificationRequest) -> None:
        if not self._controller.verification_is_current(request):
            return
        task = self._verification_task
        if task is not None and not task.done():
            # The old backend call may still hold the scorer's lock. Keep just
            # one current request, not an unbounded collection of waiters.
            self._pending_verification_request = request
            return
        self._pending_verification_request = None
        self._verification_task = asyncio.create_task(
            self._verify(request),
            name="voice-session-activation-verify",
        )

    async def _verify(self, request: VerificationRequest) -> None:
        current_task = asyncio.current_task()
        try:
            await self._score_and_apply(request)
        finally:
            async with self._lock:
                if self._verification_task is current_task:
                    self._verification_task = None
                    pending = self._pending_verification_request
                    self._pending_verification_request = None
                    if pending is not None and not self._closed:
                        self._ensure_verification_task_locked(pending)

    async def _score_and_apply(self, request: VerificationRequest) -> None:
        async with self._lock:
            verification_input = self._controller.claim_verification_input(request)
        if verification_input is None:
            return
        score_identity = ActivationScoreIdentity(
            self._scorer.profile_generation,
            self._scorer.scorer_generation,
            request.request_id,
        )
        try:
            score = await self._scorer.score(
                score_identity,
                verification_input.pcm,
                sample_rate_hz=verification_input.sample_rate,
            )
            score_status = score.status
        except asyncio.CancelledError:
            raise
        except Exception:
            score_status = ActivationScoreStatus.FAILED
        if score_status is ActivationScoreStatus.READY:
            kind = (
                VerificationResultKind.OWNER
                if float(score.similarity) >= self._config.owner_similarity_threshold
                else VerificationResultKind.NOT_OWNER
            )
        elif score_status is ActivationScoreStatus.INVALID_AUDIO:
            kind = VerificationResultKind.INSUFFICIENT
        else:
            kind = VerificationResultKind.FAILED

        next_request: VerificationRequest | None = None
        async with self._lock:
            if self._closed or not self._controller.verification_is_current(request):
                return
            current = self._qualification_now_locked()
            decision = (
                self._capture_progress_failure
                or self._controller.apply_verification_result(
                    request, kind, now=current
                )
            )
            if decision.state is ActivationState.WAITING:
                deadline = self._controller.idle_deadline
                if (
                    self._candidate_start_sequence == request.candidate.start_sequence
                    and self._config.second_checkpoint_seconds in self._attempted_checkpoints
                ):
                    # Retain only speech after the second checkpoint. Its PCM
                    # stays in the controller's bounded cache; metadata cannot
                    # authorize evicted audio or erase a successor candidate.
                    tail = self._candidate_retry_tail
                    self._clear_candidate("verification_retry")
                    self._waiting_reason = None
                    if tail is not None and deadline is not None and current < deadline:
                        self._candidate_start_sequence = tail.start_sequence
                        self._candidate_start_sample = tail.start_sample
                        self._candidate_end_sequence = tail.end_sequence
                        self._candidate_voice_samples = tail.voice_samples
                        self._candidate_sample_rate = tail.sample_rate
                        self._last_voice_end_at = tail.last_voice_end_at
                if decision.reason in {"owner_not_confirmed", "verification_insufficient"}:
                    self._waiting_reason = decision.reason
                # Releasing scoring capacity is an eligibility trigger too: a
                # successor may have reached its checkpoint while the old queue
                # was full, and must not depend on another input frame arriving.
                if deadline is not None and current < deadline:
                    candidate_decision = self._request_candidate_verification()
                    if candidate_decision is not None:
                        decision = candidate_decision
            if decision.reason == "verification_failed":
                logger.warning(
                    "Voice activation verification failed: status=%s request=%s "
                    "pcm_bytes=%s sample_rate=%s audio_seconds=%.3f",
                    score_status.value,
                    request.request_id,
                    len(verification_input.pcm),
                    verification_input.sample_rate,
                    len(verification_input.pcm) / (2 * verification_input.sample_rate),
                )
            self._publish(decision)
            next_request = decision.verification_request
            self._ensure_output_task_locked()
            self._ensure_idle_task_locked()
            if next_request is not None:
                self._ensure_verification_task_locked(next_request)

    def _clear_wake_queue_locked(self) -> None:
        self._wake_queue.clear()
        self._wake_queue_bytes = 0
        self._wake_changed.set()

    def _clear_wake_prepare_backlog_locked(self) -> None:
        self._wake_prepare_backlog.clear()
        self._wake_prepare_backlog_bytes = 0

    def _queue_wake_prepare_frame_locked(self, frame: AudioFrame) -> bool:
        """Bound audio captured before the wake detector becomes ready."""
        if self._wake_detector is None:
            return True
        projected = self._wake_prepare_backlog_bytes + len(frame.pcm)
        if projected > self._config.wake_queue_bytes:
            self._clear_wake_prepare_backlog_locked()
            return False
        self._wake_prepare_backlog.append((frame, self._wake_now()))
        self._wake_prepare_backlog_bytes = projected
        return True

    def _flush_wake_prepare_backlog_locked(self) -> bool:
        """Feed preparation-time frames before accepting new live frames."""
        if self._wake_detector is None or not self._wake_prepare_backlog:
            self._clear_wake_prepare_backlog_locked()
            return True
        frames = tuple(self._wake_prepare_backlog)
        self._clear_wake_prepare_backlog_locked()
        for frame, enqueued_at in frames:
            if not self._enqueue_wake_locked(frame, enqueued_at=enqueued_at):
                self._clear_wake_queue_locked()
                return False
        return True

    def _enqueue_wake_locked(
        self, frame: AudioFrame, *, enqueued_at: float | None = None
    ) -> bool:
        if self._wake_detector is None or not self._wake_ready:
            return True
        epoch = self._controller.standby_epoch
        if self._wake_epoch != epoch:
            self._clear_wake_queue_locked()
            self._wake_epoch = epoch
        if (
            self._wake_queue_bytes + self._wake_inflight_bytes + len(frame.pcm)
            > self._config.wake_queue_bytes
        ):
            self._clear_wake_queue_locked()
            return False
        self._wake_queue.append(_WakeQueuedFrame(
            frame, epoch, self._wake_now() if enqueued_at is None else enqueued_at
        ))
        self._wake_changed.set()
        self._wake_queue_bytes += len(frame.pcm)
        self._ensure_wake_task_locked()
        return True

    def _ensure_wake_task_locked(self) -> None:
        if not self._wake_is_current() or not self._wake_queue:
            return
        if self._wake_task is None or self._wake_task.done():
            self._wake_task = asyncio.create_task(
                self._run_wake_detector(), name="voice-wake-word"
            )

    def _wake_now(self) -> float:
        return asyncio.get_running_loop().time()

    def _wake_is_current(self, epoch: int | None = None) -> bool:
        return (
            not self._closed and self._wake_ready
            and self.state in {ActivationState.WAITING, ActivationState.VERIFYING}
            and (epoch is None or epoch == self._controller.standby_epoch)
        )

    def _select_wake_batch_locked(self) -> tuple[int, float, str]:
        """Inspect without claiming; caller clears the event under the same lock."""
        first = self._wake_queue[0]
        if not self._config.wake_batching_enabled:
            return 1, 0.0, "disabled"
        samples = first.frame.sample_end - first.frame.sample_start
        if samples >= _WAKE_DIRECT_SAMPLES:
            return 1, 0.0, "large_frame"
        count = 1
        previous = first
        for item in islice(self._wake_queue, 1, _WAKE_BATCH_FRAMES + 1):
            if count >= _WAKE_BATCH_FRAMES:
                return count, 0.0, "frame_limit"
            frame = item.frame
            size = frame.sample_end - frame.sample_start
            if (item.epoch != first.epoch or frame.generation != first.frame.generation
                    or frame.sample_start != previous.frame.sample_end
                    or frame.sequence != previous.frame.sequence + 1):
                return count, 0.0, "boundary"
            if size >= _WAKE_DIRECT_SAMPLES or samples + size > _WAKE_BATCH_SAMPLES:
                return count, 0.0, "next_frame"
            count += 1
            samples += size
            previous = item
            if samples == _WAKE_BATCH_SAMPLES:
                return count, 0.0, "target"
        if count == _WAKE_BATCH_FRAMES:
            return count, 0.0, "frame_limit"
        wait = max(0.0, first.enqueued_at + _WAKE_BATCH_WAIT - self._wake_now())
        return count, wait, "deadline"

    async def _wait_wake_changed(self, timeout: float) -> None:
        try:
            async with asyncio.timeout(timeout):
                await self._wake_changed.wait()
        except TimeoutError:
            pass

    @staticmethod
    def _validate_wake_batch_result(result, frames, epoch) -> None:
        if not isinstance(result, WakeWordBatchResult):
            raise ValueError("wake batch result invalid")
        count = result.consumed_frames
        if type(count) is not int or not 1 <= count <= len(frames):
            raise ValueError("wake consumed count invalid")
        detection = result.detection
        if detection is None:
            if count != len(frames):
                raise ValueError("wake incomplete acknowledgement")
        elif (detection.generation != frames[0].generation or detection.epoch != epoch
              or detection.sample_end > frames[count - 1].sample_end):
            raise ValueError("wake evidence identity or future range invalid")

    async def _run_wake_detector(self) -> None:
        current_task = asyncio.current_task()
        diagnostics = os.getenv("NEKO_WAKE_WORD_DIAGNOSTICS") == "1"
        tail: tuple[_WakeQueuedFrame, ...] = ()
        deadline = 0.0
        reason = "tail"
        retire_detector = False
        try:
            while True:
                wait = 0.0
                async with self._lock:
                    if not self._wake_is_current():
                        self._clear_wake_queue_locked()
                        return
                    if tail and not self._wake_is_current(tail[0].epoch):
                        tail = ()
                        self._wake_inflight_bytes = 0
                    if not tail:
                        while self._wake_queue and not self._wake_is_current(self._wake_queue[0].epoch):
                            self._wake_queue_bytes -= len(self._wake_queue.popleft().frame.pcm)
                        if not self._wake_queue:
                            return
                        count, wait, reason = self._select_wake_batch_locked()
                        if wait:
                            self._wake_changed.clear()
                        else:
                            tail = tuple(self._wake_queue.popleft() for _ in range(count))
                            size = sum(len(item.frame.pcm) for item in tail)
                            self._wake_queue_bytes -= size
                            self._wake_inflight_bytes = size
                            deadline = 0.0
                if wait:
                    await self._wait_wake_changed(wait)
                    continue
                frames = tuple(item.frame for item in tail)
                epoch = tail[0].epoch
                failed = False
                started = self._wake_now()
                try:
                    if not deadline:
                        budget = self._wake_detector.inference_timeout_seconds
                        if not math.isfinite(budget) or budget <= 0:
                            raise ValueError("wake inference budget invalid")
                        deadline = self._wake_now() + budget
                    if self._wake_now() >= deadline:
                        raise TimeoutError("wake batch deadline expired")
                    async with asyncio.timeout_at(deadline):
                        result = await self._wake_detector.feed_batch(frames, epoch)
                    self._validate_wake_batch_result(result, frames, epoch)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    failed = True
                async with self._lock:
                    if not self._wake_is_current(epoch):
                        tail = ()
                        self._wake_inflight_bytes = 0
                        if diagnostics:
                            self._log_wake_diagnostic("stale_request", epoch)
                        continue
                    if failed:
                        retire_detector = True
                        self._wake_ready = False
                        self._clear_wake_queue_locked()
                        self._publish(self._controller.mark_unavailable(
                            self._generation, "wake_word_runtime_failed"))
                        return
                    oldest = tail[0].enqueued_at
                    tail = tail[result.consumed_frames:]
                    self._wake_inflight_bytes = sum(len(item.frame.pcm) for item in tail)
                    if diagnostics:
                        self._log_wake_batch(frames, epoch, reason, oldest, started, result)
                    detection = result.detection
                    if detection is not None:
                        self._qualification_now_locked()
                        decision = self._capture_progress_failure or self._controller.apply_wake_word(
                            detection, now=self._controller.monotonic_now())
                        self._publish(decision)
                        if diagnostics:
                            self._log_wake_diagnostic(decision.reason, epoch)
                        if decision.reason == "wake_word_detected":
                            self._pending_verification_request = None
                            self._clear_candidate()
                            self._clear_wake_queue_locked()
                            self._ensure_output_task_locked()
                            self._ensure_idle_task_locked()
                    reason = "tail"
        finally:
            try:
                if retire_detector:
                    try:
                        async with asyncio.timeout(self._config.shutdown_timeout_seconds):
                            await self._wake_detector.close()
                        self._wake_close_complete = True
                    except Exception:
                        # Session close retries unresolved resource retirement.
                        logger.warning("Wake detector retirement incomplete")
            finally:
                # Session teardown may cancel the bounded retirement await.
                # Bookkeeping must settle even when resource close is retried.
                async with self._lock:
                    if self._wake_task is current_task:
                        self._wake_inflight_bytes = 0
                        self._wake_task = None
                        self._ensure_wake_task_locked()

    def _log_wake_batch(self, frames, epoch, reason, oldest, started, result) -> None:
        try:
            logger.info(
                "Wake batch epoch=%s batch_frames=%s batch_samples=%s flush_reason=%s "
                "queue_wait_ms=%.3f scheduling_overrun_ms=%.3f ipc_elapsed_ms=%.3f "
                "consumed_frames=%s remaining_frames=%s queued_bytes=%s inflight_bytes=%s",
                epoch, len(frames), sum(len(frame.pcm) // 2 for frame in frames), reason,
                (started - oldest) * 1000, max(0.0, started - oldest - _WAKE_BATCH_WAIT) * 1000,
                (self._wake_now() - started) * 1000, result.consumed_frames,
                len(frames) - result.consumed_frames, self._wake_queue_bytes, self._wake_inflight_bytes)
        except Exception:
            pass

    def _log_wake_diagnostic(self, reason: str, epoch: int) -> None:
        try:
            logger.info("Wake word decision reason=%s state=%s epoch=%s queued_bytes=%s",
                        reason, self.state.value, epoch, self._wake_queue_bytes)
        except Exception:
            pass

    def _ensure_output_task_locked(self) -> None:
        if self._closed or self._output_pause_owner is not None:
            return
        task = self._output_task
        if task is not None and not task.done():
            # Preserve the existing edge-triggered retry contract: input that
            # arrives during an uncertain attempt may resume the retained
            # lease immediately once that attempt reports NOT_SENT.
            self._output_retry_requested = True
            return
        retry_task = self._output_retry_task
        if retry_task is not None:
            self._output_retry_task = None
            if retry_task is not asyncio.current_task() and not retry_task.done():
                retry_task.cancel()
        lease = self._controller.claim_output()
        if lease is None:
            return
        # claim_output is exclusive. Release this speculative lease as NOT_SENT
        # so the actual writer task can claim it after this synchronous check.
        self._controller.complete_output(lease, OutputCommit.NOT_SENT)
        self._output_task = asyncio.create_task(
            self._drain_output(),
            name="voice-session-activation-output",
        )

    async def _drain_output(self) -> None:
        while True:
            async with self._lock:
                if self._closed or self._output_pause_owner is not None:
                    self._output_task = None
                    return
                lease = self._controller.claim_output()
                if lease is None:
                    self._output_task = None
                    return
            try:
                # Carry the exact lease provenance without rewriting capture
                # time, samples or the buffered frame owned by the controller.
                commit = await self._output(replace(lease.frame, output_origin=lease.origin))
            except asyncio.CancelledError:
                async with self._lock:
                    if not self._closed:
                        self._publish(
                            self._controller.complete_output(
                                lease,
                                OutputCommit.UNKNOWN,
                            )
                        )
                raise
            except Exception:
                commit = OutputCommit.UNKNOWN
            async with self._lock:
                if self._closed:
                    return
                current = self._qualification_now_locked()
                decision = (
                    self._capture_progress_failure
                    or self._controller.complete_output(lease, commit, now=current)
                )
                self._publish(decision)
                self._ensure_idle_task_locked()
                if commit is OutputCommit.NOT_SENT:
                    self._output_task = None
                    if self._output_retry_attempted:
                        self._output_retry_requested = False
                        self._publish(
                            self._controller.mark_unavailable(
                                self._generation,
                                "output_not_sent",
                            )
                        )
                    else:
                        self._output_retry_attempted = True
                    if self.state is ActivationState.UNAVAILABLE:
                        return
                    if self._output_pause_owner is not None:
                        self._output_retry_requested = True
                    elif self._output_retry_requested:
                        self._output_retry_requested = False
                        self._ensure_output_task_locked()
                    else:
                        self._schedule_output_retry_locked()
                    return
                elif commit is OutputCommit.UNKNOWN:
                    self._output_task = None
                    return
                else:
                    self._output_retry_requested = False
                    self._output_retry_attempted = False

    def _schedule_output_retry_locked(self) -> None:
        task = self._output_retry_task
        if task is None or task.done():
            self._output_retry_task = asyncio.create_task(
                self._retry_output_once(),
                name="voice-session-activation-output-retry",
            )

    async def _retry_output_once(self) -> None:
        current = asyncio.current_task()
        try:
            await asyncio.sleep(_OUTPUT_RETRY_DELAY_SECONDS)
            async with self._lock:
                if self._output_retry_task is not current:
                    return
                self._output_retry_task = None
                if self._closed or self._output_pause_owner is not None:
                    return
                self._ensure_output_task_locked()
        finally:
            if self._output_retry_task is current:
                self._output_retry_task = None

    def _ensure_idle_task_locked(self) -> None:
        if self._closed or self._controller.state not in {
            ActivationState.REPLAYING,
            ActivationState.ACTIVE,
        }:
            return
        task = self._idle_task
        if task is None or task.done():
            self._idle_task = asyncio.create_task(
                self._run_idle_timer(),
                name="voice-session-activation-idle",
            )
        elif self._idle_waiting_indefinitely and self._controller.idle_deadline is not None:
            # The timer had no deadline to sleep until; a voice frame has just given it one.
            self._idle_wake.set()

    async def _run_idle_timer(self) -> None:
        """Expire the activation after its idle deadline, sleeping exactly until then."""
        current = asyncio.current_task()
        active_states = {ActivationState.REPLAYING, ActivationState.ACTIVE}
        try:
            while True:
                wait_seconds: float | None
                async with self._lock:
                    if self._closed or self._controller.state not in active_states:
                        return
                    deadline = self._controller.idle_deadline
                    if deadline is None:
                        self._idle_wake.clear()
                        self._capture_blocked_since = None
                        self._idle_waiting_indefinitely = True
                        wait_seconds = None
                    else:
                        self._idle_waiting_indefinitely = False
                        wall_now = self._controller.monotonic_now()
                        if wall_now < deadline:
                            self._idle_wake.clear()
                            # The old per-second tick cleared a stale block origin here; a
                            # deadline extended in the meantime must not inherit it.
                            self._capture_blocked_since = None
                            wait_seconds = deadline - wall_now
                        else:
                            current_time = self._qualification_now_locked(wall_now)
                            decision = self._capture_progress_failure or self._controller.tick(
                                current_time
                            )
                            self._publish(decision)
                            if decision.state not in active_states:
                                if decision.state is ActivationState.WAITING:
                                    self._clear_candidate()
                                return
                            # Still active: unprocessed capture input is holding the deadline
                            # back. Look again soon; the stall fails on its own after 5 seconds.
                            self._idle_wake.clear()
                            blocked_since = self._capture_blocked_since
                            if blocked_since is not None:
                                wait_seconds = max(0.05, min(1.0, blocked_since + 5.0 - wall_now))
                            else:
                                wait_seconds = max(0.05, deadline - current_time)
                if wait_seconds is None:
                    await self._idle_wake.wait()
                else:
                    try:
                        await asyncio.wait_for(self._idle_wake.wait(), timeout=wait_seconds)
                    except asyncio.TimeoutError:
                        # Timeout is the normal wake-up: look at the deadline again.
                        pass
        finally:
            self._idle_waiting_indefinitely = False
            if self._idle_task is current:
                self._idle_task = None

    def _clear_candidate(self, reason: str = "state_change") -> None:
        if reason in {"speech_gap", "capture_gap"} and (
            self.state is ActivationState.WAITING
            and self._candidate_sample_rate is not None
            and 0 < self._candidate_voice_samples
            < self._config.first_checkpoint_seconds * self._candidate_sample_rate
        ):
            self._waiting_reason = "speech_too_short"
        elif reason == "state_change":
            self._waiting_reason = None
        if self._candidate_start_sequence is not None:
            totals = self._candidate_diagnostic_totals
            totals["reset_" + reason] += 1
            totals["cleared_voice_samples"] += self._candidate_voice_samples
            totals["cleared_voice_max_samples"] = max(
                totals["cleared_voice_max_samples"], self._candidate_voice_samples,
            )
        self._candidate_start_sequence = None
        self._candidate_start_sample = None
        self._candidate_end_sequence = None
        self._candidate_voice_samples = 0
        self._candidate_sample_rate = None
        self._candidate_retry_tail = None
        self._last_voice_end_at = None
        self._attempted_checkpoints.clear()

    def _log_candidate_progress(
        self, frame: AudioFrame, voice_activity: bool, verification_requested: bool,
    ) -> None:
        totals = self._candidate_diagnostic_totals
        totals["chunks"] += 1
        totals["input_ms"] += frame.duration_seconds * 1000
        totals["matched_ms"] += frame.duration_seconds * 1000 if voice_activity else 0
        totals["verification_requests"] += int(verification_requested)
        now = time.monotonic()
        totals["capture_age_max_ms"] = max(
            totals["capture_age_max_ms"], max(0.0, now - frame.captured_at) * 1000,
        )
        if now < self._candidate_diagnostic_next_at and not verification_requested:
            return
        summary = {key: round(value, 3) for key, value in totals.items()}
        summary.update(
            sequence=frame.sequence,
            audio_end_sample=frame.sample_end,
            candidate_start_sequence=self._candidate_start_sequence,
            candidate_voice_ms=self._candidate_voice_samples * 1000 / frame.sample_rate,
            first_checkpoint_ms=self._config.first_checkpoint_seconds * 1000,
            reset_gap_ms=self._config.candidate_silence_seconds * 1000,
            checkpoints_attempted=len(self._attempted_checkpoints),
        )
        try:
            logger.debug(
                "[voice-activation-evidence] scope=%s microphone=%s route=%s "
                "epoch=%s state=%s stats=%s",
                self._candidate_diagnostic_id, self._generation.microphone,
                self._generation.route, self._controller.standby_epoch,
                self.state.value, summary,
            )
        except Exception:
            pass
        self._candidate_diagnostic_next_at = now + 2.0
        totals.clear()

    def _publish(self, decision: ActivationDecision) -> ActivationDecision:
        if decision.state not in {ActivationState.REPLAYING, ActivationState.ACTIVE}:
            # The idle timer has nothing left to wait for.
            self._idle_wake.set()
        # Every controller transition wakes the sole collector. It rechecks
        # identity/state under the lock before claiming or sending more PCM.
        if self._wake_detector is not None:
            self._wake_changed.set()
            if self.state not in {ActivationState.WAITING, ActivationState.VERIFYING,
                                  ActivationState.PREPARING}:
                self._clear_wake_queue_locked()
        if self._status_callback is not None:
            try:
                self._status_callback(decision)
            except Exception:
                if not self._status_callback_failure_logged:
                    self._status_callback_failure_logged = True
                    try:
                        logger.warning("Voice activation status callback failed")
                    except Exception:
                        pass
        return decision

    @classmethod
    async def _join_tasks(
        cls,
        tasks: tuple[asyncio.Task[None], ...],
        *,
        timeout_seconds: float,
    ) -> None:
        if not tasks:
            return
        done, pending = await asyncio.wait(set(tasks), timeout=timeout_seconds)
        for task in done:
            cls._consume_task_result(task)
        for task in pending:
            task.add_done_callback(cls._consume_task_result)

    @staticmethod
    def _consume_task_result(task: asyncio.Task[None]) -> None:
        if task.cancelled():
            return
        try:
            task.exception()
        except BaseException:
            pass


__all__ = [
    "ActivationOutput",
    "ActivationStatusCallback",
    "VoiceSessionActivationRuntime",
    "VoiceSessionActivationRuntimeConfig",
]
